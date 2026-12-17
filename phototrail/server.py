"""Local web server for the Phototrail app (`phototrail app`).

Standard library only. Listens on 127.0.0.1. Requests must carry a Host header naming this
server (blocks DNS-rebinding), and every /api/ call except thumbnails must carry the header
`X-Phototrail: 1`, which other web sites cannot send without a CORS preflight this server never
grants. Photos are served only by opaque id, and only photos that belong to the open project.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import subprocess
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .project import SUFFIX, Project, list_projects, projects_dir, slug
from .render import THUMB_CACHE, thumbnail

WEB_DIR = os.path.join(os.path.dirname(__file__), "web")
THUMB_DIR = THUMB_CACHE

NOT_BUILT = """<!doctype html><meta charset=utf-8><title>Phototrail</title>
<body style="font:15px system-ui;margin:40px;max-width:640px">
<h2>The app's interface hasn't been built yet</h2>
<p>From the repository folder, run:</p>
<pre style="background:#f3f4f6;padding:12px;border-radius:8px">npm --prefix ui install
npm --prefix ui run build</pre><p>then reload this page.</p></body>"""


class Job:
    def __init__(self, kind):
        self.id = uuid.uuid4().hex[:10]
        self.kind = kind
        self.status = "running"
        self.lines: list[str] = []
        self.progress = None
        self.result = None
        self.error = None
        self.started = time.time()

    def log(self, *parts):
        self.lines.append(" ".join(str(p) for p in parts))
        del self.lines[:-400]

    def as_dict(self):
        return dict(id=self.id, kind=self.kind, status=self.status, lines=self.lines[-200:],
                    progress=self.progress, result=self.result, error=self.error,
                    elapsed=round(time.time() - self.started, 1))


class App:
    def __init__(self, project_path: str | None = None):
        self.project: Project | None = Project(project_path) if project_path else None
        self.jobs: dict[str, Job] = {}
        self.busy: Job | None = None
        self.lock = threading.Lock()

    def need(self) -> Project:
        if not self.project:
            raise ApiError(409, "no project is open")
        return self.project

    def start(self, kind, fn) -> Job:
        with self.lock:
            if self.busy and self.busy.status == "running":
                raise ApiError(409, f"busy: {self.busy.kind} is still running")
            job = Job(kind)
            self.jobs[job.id] = self.busy = job

        def run():
            try:
                job.result = fn(job)
                job.status = "done"
            except Exception as e:      # report to the UI instead of killing the server
                job.error = str(e) or e.__class__.__name__
                job.log(traceback.format_exc(limit=3))
                job.status = "error"
        threading.Thread(target=run, daemon=True).start()
        return job


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def pick_folder(prompt="Choose a folder") -> str | None:
    """Native macOS folder chooser (the browser can't reveal real paths)."""
    script = f'POSIX path of (choose folder with prompt "{prompt.replace(chr(34), "")}")'
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:          # cancelled
        return None
    return r.stdout.strip().rstrip("/") or None


def make_handler(app: App, port: int):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class H(BaseHTTPRequestHandler):
        server_version = "phototrail"

        def log_message(self, *a):      # quiet
            pass

        # ---- plumbing
        def _send(self, code, body: bytes, ctype="application/json", extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, default=str).encode())

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n))
            except json.JSONDecodeError:
                raise ApiError(400, "invalid JSON")

        def _guard(self, api: bool, header_required: bool):
            if self.headers.get("Host") not in hosts:
                raise ApiError(403, "forbidden host")
            if api and header_required and self.headers.get("X-Phototrail") != "1":
                raise ApiError(403, "missing X-Phototrail header")

        def _dispatch(self, method):
            url = urlparse(self.path)
            path = url.path
            api = path.startswith("/api/")
            try:
                self._guard(api, not path.startswith("/api/thumb/"))
                if not api:
                    if method != "GET":
                        raise ApiError(405, "method not allowed")
                    return self._static(path)
                out = route(app, method, path, parse_qs(url.query), self._body if method != "GET" else dict)
                if isinstance(out, tuple) and out and out[0] == "file":
                    return self._file(out[1], out[2])
                return self._json(out)
            except ApiError as e:
                self._json({"error": str(e)}, e.status)
            except (ValueError, KeyError) as e:
                self._json({"error": str(e)}, 400)
            except Exception as e:
                self._json({"error": f"{e.__class__.__name__}: {e}"}, 500)

        def _static(self, path):
            if not os.path.isfile(os.path.join(WEB_DIR, "index.html")):
                return self._send(200, NOT_BUILT.encode(), "text/html; charset=utf-8")
            rel = os.path.normpath(path.lstrip("/")) if path != "/" else "index.html"
            full = os.path.join(WEB_DIR, rel)
            if rel.startswith("..") or not os.path.isfile(full):
                full = os.path.join(WEB_DIR, "index.html")
            return self._file(full, mimetypes.guess_type(full)[0] or "application/octet-stream")

        def _file(self, full, ctype):
            with open(full, "rb") as fh:
                data = fh.read()
            cache = "max-age=31536000, immutable" if "/assets/" in full else "no-cache"
            self._send(200, data, ctype, {"Cache-Control": cache})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PATCH(self):
            self._dispatch("PATCH")

        def do_DELETE(self):
            self._dispatch("DELETE")

    return H


def route(app: App, method: str, path: str, query: dict, body):
    m = lambda pattern: re.fullmatch(pattern, path)      # noqa: E731

    # ---- projects
    if path == "/api/projects" and method == "GET":
        return dict(folder=projects_dir(), projects=list_projects(),
                    current=app.project.path if app.project else None)
    if path == "/api/projects" and method == "POST":
        b = body()
        title = (b.get("title") or "").strip()
        if not title:
            raise ApiError(400, "give the project a name")
        base = os.path.join(projects_dir(), slug(title))
        p, i = base + SUFFIX, 2
        while os.path.exists(p):
            p, i = f"{base}-{i}{SUFFIX}", i + 1
        app.project = Project(p)
        app.project.update({"title": title})
        return project_state(app.project)
    if path == "/api/open" and method == "POST":
        p = body().get("path", "")
        if not p.endswith(SUFFIX) or not os.path.isfile(p):
            raise ApiError(404, "not a Phototrail project file")
        app.project = Project(p)
        return project_state(app.project)
    if path == "/api/project" and method == "GET":
        return project_state(app.project) if app.project else {"open": False}
    if path == "/api/settings" and method == "PATCH":
        pr = app.need()
        pr.update(body())
        return project_state(pr)
    if path == "/api/pick-folder" and method == "POST":
        return {"path": pick_folder(body().get("prompt") or "Choose a folder")}

    pr = app.need()
    # ---- 1. sources / 2. scan
    if path == "/api/sources" and method == "GET":
        return {"folders": pr.sources_summary()}
    if path == "/api/scan" and method == "POST":
        def scan(job):
            def prog(done, total, cached):
                job.progress = dict(done=done, total=total, cached=cached)
            return pr.scan(log=job.log, progress=prog)
        return app.start("scan", scan).as_dict()
    if path == "/api/scan" and method == "GET":
        return pr.scan_summary() if pr.scanned else {"files": 0}
    # ---- 3. devices
    if path == "/api/devices" and method == "GET":
        return pr.devices()
    if path == "/api/devices/preview" and method == "POST":
        return pr.devices(clocks=body().get("clocks"))
    # ---- 4. fill
    if path == "/api/fill/preview" and method == "POST":
        return pr.fill_preview(fill=body().get("fill"))
    # ---- 5. itinerary
    if path == "/api/itinerary" and method == "GET":
        return pr.itinerary()
    if path == "/api/itinerary/preview" and method == "POST":
        return pr.itinerary(cluster=body().get("cluster"))
    if path == "/api/edits" and method == "POST":
        return {"id": pr.add_edit(body()), "edits": pr.edits}
    if (mm := m(r"/api/edits/(\d+)")) and method == "DELETE":
        pr.delete_edit(int(mm.group(1)))
        return {"edits": pr.edits}
    if path == "/api/lookup" and method == "POST":
        patient = bool(body().get("patient"))
        return app.start("lookup", lambda job: pr.lookup_names(log=job.log, patient=patient)).as_dict()
    # ---- 6. export
    if path == "/api/export" and method == "POST":
        b = body()
        return app.start("export", lambda job: pr.export(b.get("out"), b.get("outputs"), log=job.log)).as_dict()
    if path == "/api/open-output" and method == "POST":
        out = pr.settings["export"]["out"]
        name = body().get("file") or ""
        target = os.path.join(out, os.path.basename(name)) if name else out
        if not out or not os.path.exists(target):
            raise ApiError(404, "nothing exported yet")
        subprocess.run(["open", target] if name else ["open", out], check=False)
        return {"opened": target}
    # ---- jobs, photos
    if (mm := m(r"/api/jobs/(\w+)")) and method == "GET":
        job = app.jobs.get(mm.group(1))
        if not job:
            raise ApiError(404, "no such job")
        return job.as_dict()
    if (mm := m(r"/api/thumb/(\w{12})")) and method == "GET":
        src = pr.photo_path(mm.group(1))
        if not src:
            raise ApiError(404, "not a photo of this project")
        size = min(1600, max(120, int((query.get("s") or ["400"])[0])))
        t = thumbnail(src, THUMB_DIR, size)
        if not t:
            raise ApiError(415, "no preview for this file")
        return ("file", t, "image/jpeg")
    raise ApiError(404, f"no route for {method} {path}")


def project_state(pr: Project) -> dict:
    return dict(open=True, path=pr.path, settings=pr.settings, scanned=pr.scanned, edits=pr.edits)


def serve(project: str | None = None, port: int = 8765, open_browser: bool = True):
    app = App(project)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app, port))
    url = f"http://127.0.0.1:{port}/"
    print(f"Phototrail app on {url}  (Ctrl-C to stop)", flush=True)
    if open_browser:
        threading.Timer(0.5, lambda: subprocess.run(["open", url], check=False)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
