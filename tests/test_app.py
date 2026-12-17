"""v1 app: project file, manual edits, and the local server's API and safeguards.

Uses made-up photos (no ExifTool, no network): metadata is written straight into the project's
cache, the way a scan would leave it.
"""
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import pytest

from phototrail.cluster import TripClock, build_stops
from phototrail.edits import apply_group_edits, stale_edits
from phototrail.extract import MetaCache
from phototrail.models import Photo
from phototrail.project import Project, photo_id

T0 = datetime(2000, 1, 1, 9, 0)
# three places ~5 km apart, visited 9:00, 11:00, 13:00 (local, +02:00)
PLACES = [(48.8584, 2.2945), (48.8606, 2.3376), (48.8867, 2.3431)]


def _meta(tmp_path, n_per=6, with_nogps=True):
    """Fake files + the ExifTool output a scan would have cached."""
    files, meta = [], {}
    root = str(tmp_path / "photos")
    for k, (la, lo) in enumerate(PLACES):
        for i in range(n_per):
            p = f"{root}/IMG_{k}{i:02d}.HEIC"
            t = T0 + timedelta(hours=2 * k, minutes=5 * i)
            meta[p] = {"SourceFile": p, "Make": "Apple", "Model": "iPhone 15 Pro",
                       "DateTimeOriginal": t.strftime("%Y:%m:%d %H:%M:%S"), "OffsetTimeOriginal": "+02:00",
                       "GPSLatitude": la + i * 1e-4, "GPSLongitude": lo}
            files.append((root, p))
        if with_nogps:          # a camera shot without GPS during each visit
            p = f"{root}/DSC_{k}.JPG"
            t = T0 + timedelta(hours=2 * k, minutes=7)
            meta[p] = {"SourceFile": p, "Make": "Canon", "Model": "Canon EOS R7",
                       "DateTimeOriginal": t.strftime("%Y:%m:%d %H:%M:%S"), "OffsetTimeOriginal": "+02:00"}
            files.append((root, p))
    return files, meta


@pytest.fixture
def project(tmp_path):
    pr = Project(str(tmp_path / "trip.phototrail"))
    files, meta = _meta(tmp_path)
    c = MetaCache(pr.path)
    c.db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?,?,?)", [(p, 1, 0.0, json.dumps(m)) for p, m in meta.items()])
    c.db.commit()
    pr._set_kv("files", files)
    pr._set_kv("scan", {"at": 0, "files": len(files)})
    pr.update({"title": "Test trip", "folders": [str(tmp_path / "photos")]})
    pr._meta = None
    return pr


# ---------------------------------------------------------------- project
def test_settings_merge_and_persist(project):
    project.update({"cluster": {"dist_km": 1.2}})
    again = Project(project.path)
    assert again.settings["cluster"]["dist_km"] == 1.2
    assert again.settings["cluster"]["gap_min"] == 90           # untouched defaults survive a partial update
    assert again.settings["title"] == "Test trip"


def test_views_use_cached_metadata_without_the_files(project):
    s = project.scan_summary()                                  # the fake files don't exist on disk
    assert s["files"] == 21 and s["unique"] == 21 and s["with_gps"] == 18 and s["without_gps"] == 3


def test_pipeline_matches_three_places(project):
    it = project.itinerary()
    assert len(it["stops"]) == 3
    assert it["stats"]["located"] == 21                         # camera shots placed by the phone
    assert [s["name"] for s in it["stops"]] == ["Stop 1", "Stop 2", "Stop 3"]   # offline: numbered


def test_fill_rejects_are_honoured(project):
    rows = project.fill_preview()["photos"]
    assert len(rows) == 3 and all(r["src"] == "xdev" for r in rows)
    pid = rows[0]["id"]
    project.update({"fill": {"rejects": [pid]}})
    prev = project.fill_preview()
    assert prev["stats"]["unlocated"] == 1
    assert next(r for r in prev["photos"] if r["id"] == pid)["rejected"]


def test_clock_preview_does_not_save(project):
    d = project.devices(clocks={"Canon EOS R7": {"offset": "", "shift": "+1h"}})
    canon = next(x for x in d["devices"] if x["device"] == "Canon EOS R7")
    assert canon["setting"]["shift"] == "+1h"
    assert project.settings["clocks"] == {}


def test_edits_survive_reclustering(project):
    first = project.itinerary()["stops"]
    split_at = first[0]["photos"][3]["path"]
    project.add_edit({"op": "split", "at": split_at, "label": "split"})
    project.add_edit({"op": "rename", "photo": first[0]["photos"][0]["path"], "name": "Eiffel Tower"})
    it = project.itinerary()
    assert len(it["stops"]) == 4 and it["stops"][0]["name"] == "Eiffel Tower"
    assert it["stops"][0]["status"] == "manual"
    # a looser grouping changes everything else, but the manual split and name hold
    it = project.itinerary(cluster={"dist_km": 10, "hop_km": 10, "gap_min": 600})
    assert it["stops"][0]["name"] == "Eiffel Tower" and it["stops"][1]["photos"][0]["path"] == split_at
    # merge the last two, then undo it
    s = project.itinerary()["stops"]
    mid = project.add_edit({"op": "merge", "a": s[-2]["photos"][0]["path"], "b": s[-1]["photos"][0]["path"]})
    assert len(project.itinerary()["stops"]) == 3
    project.delete_edit(mid)
    assert len(project.itinerary()["stops"]) == 4


def test_unknown_edit_is_refused(project):
    with pytest.raises(ValueError):
        project.add_edit({"op": "delete-everything"})


def test_group_edits_and_stale():
    def ph(i, path):
        return Photo(path=path, lat=0, lon=0, loc_src="gps", t_utc=datetime(2000, 1, 1) + timedelta(minutes=i))
    a, b = [ph(0, "a0"), ph(1, "a1"), ph(2, "a2")], [ph(10, "b0")]
    out = apply_group_edits([a, b], [{"op": "split", "at": "a1"}, {"op": "merge", "a": "a0", "b": "b0"}])
    assert [[p.path for p in g] for g in out] == [["a0", "a1", "a2", "b0"]]
    stops = build_stops(a + b, TripClock(a + b), gap_min=5)
    assert stale_edits(stops, [{"op": "split", "at": "gone"}, {"op": "rename", "photo": "a0", "name": "x"}]) == \
        [{"op": "split", "at": "gone"}]


# ---------------------------------------------------------------- server
@pytest.fixture
def server(project, monkeypatch, tmp_path):
    from http.server import ThreadingHTTPServer

    from phototrail import server as srv
    monkeypatch.setenv("PHOTOTRAIL_PROJECTS", str(tmp_path))
    app = srv.App(project.path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = srv.make_handler(app, port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield port, app
    httpd.shutdown()
    httpd.server_close()


def _call(port, path, method="GET", body=None, headers=None):
    h = {"X-Phototrail": "1", **(headers or {})}
    data = json.dumps(body).encode() if body is not None else None
    if data:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_api_roundtrip(server):
    port, app = server
    code, st = _call(port, "/api/project")
    assert code == 200 and st["settings"]["title"] == "Test trip"
    code, st = _call(port, "/api/settings", "PATCH", {"cluster": {"gap_min": 60}})
    assert st["settings"]["cluster"]["gap_min"] == 60
    code, it = _call(port, "/api/itinerary")
    assert code == 200 and len(it["stops"]) == 3
    p = it["stops"][1]["photos"][0]["path"]
    code, r = _call(port, "/api/edits", "POST", {"op": "rename", "photo": p, "name": "Louvre"})
    assert code == 200 and r["edits"][0]["name"] == "Louvre"
    assert _call(port, "/api/itinerary")[1]["stops"][1]["name"] == "Louvre"
    code, r = _call(port, "/api/edits/1", "DELETE")
    assert r["edits"] == []
    assert _call(port, "/api/edits", "POST", {"op": "nope"})[0] == 400
    assert _call(port, "/api/nowhere")[0] == 404


def test_api_requires_header_and_local_host(server):
    port, _ = server
    # another web site can't add the custom header without a CORS preflight, which is never granted
    assert _call(port, "/api/project", headers={"X-Phototrail": ""})[0] == 403
    # DNS rebinding: a request that reached us under some other host name
    assert _call(port, "/api/project", headers={"Host": "evil.example:80"})[0] == 403


def test_thumbnails_only_for_project_photos(server, project):
    port, _ = server
    assert _call(port, "/api/thumb/" + photo_id("/etc/hosts"))[0] == 404
    # a project photo whose file is gone (fake here): known id, but no preview can be made
    some = project._load_meta()[0][0][1]
    assert _call(port, "/api/thumb/" + photo_id(some))[0] == 415


def test_export_job_writes_report(server, tmp_path):
    import time
    port, _ = server
    out = tmp_path / "report"
    code, job = _call(port, "/api/export", "POST", {"out": str(out), "outputs": ["stops", "gpx", "markdown"]})
    assert code == 200
    for _ in range(100):
        job = _call(port, f"/api/jobs/{job['id']}")[1]
        if job["status"] != "running":
            break
        time.sleep(0.05)
    assert job["status"] == "done", job
    assert sorted(job["result"]["files"]) == ["itinerary.md", "route.gpx", "stops.csv"]
    assert (out / "stops.csv").exists() and (out / ".gitignore").read_text().strip().endswith("*")
    assert not (out / "trip.html").exists()


def test_concurrent_requests_and_scan_writes_do_not_lock_or_crash(tmp_path):
    """Regression (database is locked): the app's request threads share the project connection
    while a scan writes metadata through its own. Run in a child process: before the fix the
    shared connection could crash the interpreter outright."""
    import subprocess
    import sys
    import textwrap
    code = textwrap.dedent(f"""
        import threading
        from phototrail.project import Project
        from phototrail.extract import MetaCache
        P = {str(tmp_path / "stress.phototrail")!r}
        pr = Project(P)
        pr.update({{"title": "x", "folders": ["/tmp"]}})
        stop, errs = False, []
        def ui():
            i = 0
            while not stop:
                try:
                    pr.update({{"step": "scan" if i % 2 else "sources"}}); pr.settings; pr.scanned; pr.edits
                except Exception as e:
                    errs.append(repr(e))
                i += 1
        ts = [threading.Thread(target=ui) for _ in range(4)]
        [t.start() for t in ts]
        c = MetaCache(P)                       # what a scan does, on its own connection
        for k in range(30):
            c.db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?,?,?)",
                             [(f"/p{{k}}_{{i}}", 1, 0.0, "{{}}") for i in range(100)])
            c.db.commit()
        stop = True
        [t.join() for t in ts]
        assert not errs, errs[:3]
        print("ok", pr.settings["step"])
    """)
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, (r.returncode, r.stderr[-800:])
    assert r.stdout.startswith("ok")
