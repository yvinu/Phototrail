"""Discover image/video files and read their metadata with ExifTool (cached)."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
from typing import Callable, Iterable

IMAGE_EXT = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".tif", ".tiff", ".dng",
             ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2", ".webp"}
VIDEO_EXT = {".mov", ".mp4", ".m4v"}

TAGS = ["Make", "Model", "SerialNumber", "InternalSerialNumber",
        "DateTimeOriginal", "CreateDate", "OffsetTimeOriginal", "OffsetTime",
        "GPSLatitude", "GPSLongitude", "GPSAltitude", "GPSDateTime"]

BATCH = 500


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
        self.db = sqlite3.connect(db_path)
        self.db.execute("CREATE TABLE IF NOT EXISTS meta(path TEXT PRIMARY KEY, size INT, mtime REAL, json TEXT)")

    def get(self, path: str):
        st = os.stat(path)
        row = self.db.execute("SELECT size, mtime, json FROM meta WHERE path=?", (path,)).fetchone()
        if row and row[0] == st.st_size and abs(row[1] - st.st_mtime) < 1e-3:
            return json.loads(row[2])
        return None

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


def read_metadata(paths: list[str], cache: MetaCache | None,
                  progress: Callable[[int, int], None] | None = None) -> dict[str, dict]:
    """Return {path: exiftool-json-dict}. Uncached files are read in batches."""
    result: dict[str, dict] = {}
    todo = []
    for p in paths:
        m = cache.get(p) if cache else None
        if m is None:
            todo.append(p)
        else:
            result[p] = m
    if todo:
        et = exiftool_path()
        args = ["-json", "-n", "-q", "-q", "-fast2"] + [f"-{t}" for t in TAGS]
        for i in range(0, len(todo), BATCH):
            chunk = todo[i:i + BATCH]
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
            if progress:
                progress(min(i + BATCH, len(todo)), len(todo))
    return result
