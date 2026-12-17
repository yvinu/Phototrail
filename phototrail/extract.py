"""Discover image/video files and read their metadata with ExifTool (cached)."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from typing import Callable, Iterable

IMAGE_EXT = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".tif", ".tiff", ".dng",
             ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2", ".webp"}
VIDEO_EXT = {".mov", ".mp4", ".m4v"}

TAGS = ["Make", "Model", "SerialNumber", "InternalSerialNumber",
        "DateTimeOriginal", "CreateDate", "OffsetTimeOriginal", "OffsetTime",
        "GPSLatitude", "GPSLongitude", "GPSAltitude", "GPSDateTime"]

PROGRESS_EVERY = 100   # files per ExifTool batch, and between progress lines (issue #2)


def discover(folders: Iterable[str], include_video: bool = False) -> list[tuple[str, str]]:
    """Return (root, path) for every supported file under the folders."""
    exts = IMAGE_EXT | (VIDEO_EXT if include_video else set())
    out = []
    for root in folders:
        root = os.path.abspath(os.path.expanduser(root))
        for d, dirs, files in os.walk(root):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            for f in sorted(files):
                if f.startswith("."):
                    continue
                if os.path.splitext(f)[1].lower() in exts:
                    out.append((root, os.path.join(d, f)))
    return out


class MetaCache:
    """SQLite cache of ExifTool output keyed by path + size + mtime."""

    def __init__(self, db_path: str):
        self.db = sqlite3.connect(db_path, timeout=30)    # waits for other writers to the same file
        self.db.execute("CREATE TABLE IF NOT EXISTS meta(path TEXT PRIMARY KEY, size INT, mtime REAL, json TEXT)")

    def get(self, path: str):
        st = os.stat(path)
        row = self.db.execute("SELECT size, mtime, json FROM meta WHERE path=?", (path,)).fetchone()
        if row and row[0] == st.st_size and abs(row[1] - st.st_mtime) < 1e-3:
            return json.loads(row[2])
        return None

    def close(self):
        self.db.close()

    def load_all(self, paths) -> dict:
        """Stored metadata for these paths without checking the files (fast; works offline)."""
        want = set(paths)
        return {p: json.loads(j) for p, j in self.db.execute("SELECT path, json FROM meta") if p in want}

    def put_many(self, items: list[tuple[str, dict]]):
        rows = []
        for path, meta in items:
            st = os.stat(path)
            rows.append((path, st.st_size, st.st_mtime, json.dumps(meta)))
        self.db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?,?,?)", rows)
        self.db.commit()


def exiftool_path() -> str:
    p = shutil.which("exiftool")
    if not p:
        raise SystemExit("exiftool not found. Install it (macOS: `brew install exiftool`).")
    return p


def fmt_duration(sec: float) -> str:
    sec = max(0, int(round(sec)))
    if sec < 60:
        return f"{sec} s"
    m, s_ = divmod(sec, 60)
    if m < 60:
        return f"{m} min {s_:02d} s"
    h, m = divmod(m, 60)
    return f"{h} h {m:02d} min"


def progress_line(done: int, total: int, elapsed: float) -> str:
    """'read metadata 300/1967 (15%) · 12 s elapsed · ~1 min 10 s left'"""
    pct = 100 * done // total if total else 100
    line = f"read metadata {done}/{total} ({pct}%) · {fmt_duration(elapsed)} elapsed"
    if 0 < done < total:
        line += f" · ~{fmt_duration(elapsed / done * (total - done))} left"
    return line


def read_metadata(paths: list[str], cache: MetaCache | None, log: Callable[[str], None] | None = None,
                  every: int = PROGRESS_EVERY,
                  progress: Callable[[int, int, int], None] | None = None) -> dict[str, dict]:
    """Return {path: exiftool-json-dict}.

    Cached files (unchanged size and mtime) are reused; the rest are read with ExifTool in
    batches of `every` files, logging a progress line after each batch. `progress(done, total,
    cached)` is also called after each batch (done/total count only the files being read).
    """
    log = log or (lambda *_: None)
    every = max(1, int(every))
    result: dict[str, dict] = {}
    todo = []
    for p in paths:
        m = cache.get(p) if cache else None
        if m is None:
            todo.append(p)
        else:
            result[p] = m
    cached = len(paths) - len(todo)
    if cache:
        log(f"  {cached:,} cached, {len(todo):,} to read" + (" (nothing new)" if not todo else ""))
    if progress:
        progress(0, len(todo), cached)
    if todo:
        et = exiftool_path()
        args = ["-json", "-n", "-q", "-q", "-fast2"] + [f"-{t}" for t in TAGS]
        t0 = time.time()
        for i in range(0, len(todo), every):
            chunk = todo[i:i + every]
            with tempfile.NamedTemporaryFile("w", suffix=".args", delete=False) as fh:
                fh.write("\n".join(chunk))
                argfile = fh.name
            try:
                proc = subprocess.run([et, *args, "-@", argfile], capture_output=True, text=True)
            finally:
                os.unlink(argfile)
            data = json.loads(proc.stdout or "[]")
            got = []
            for d in data:
                src = d.get("SourceFile")
                if src:
                    result[src] = d
                    got.append((src, d))
            for p in chunk:       # files exiftool could not read: remember as empty
                if p not in result:
                    result[p] = {"SourceFile": p}
                    got.append((p, result[p]))
            if cache:
                cache.put_many(got)
            log("  " + progress_line(min(i + every, len(todo)), len(todo), time.time() - t0))
            if progress:
                progress(min(i + every, len(todo)), len(todo), cached)
    return result
