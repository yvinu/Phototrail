"""Issue #2: report scan progress every 100 files, with elapsed time, ETA and cache hits."""
import json
import subprocess

from phototrail import extract
from phototrail.extract import MetaCache, fmt_duration, progress_line, read_metadata


def test_fmt_duration():
    assert fmt_duration(4.4) == "4 s"
    assert fmt_duration(70) == "1 min 10 s"
    assert fmt_duration(3720) == "1 h 02 min"


def test_progress_line():
    assert progress_line(300, 1967, 12.4) == \
        "read metadata 300/1967 (15%) · 12 s elapsed · ~1 min 09 s left"
    assert progress_line(1967, 1967, 80) == "read metadata 1967/1967 (100%) · 1 min 20 s elapsed"


def _fake_exiftool(monkeypatch):
    batches = []

    def run(cmd, capture_output, text):
        files = open(cmd[cmd.index("-@") + 1]).read().split("\n")
        batches.append(len(files))
        return subprocess.CompletedProcess(cmd, 0, json.dumps([{"SourceFile": f, "Make": "Apple"} for f in files]), "")
    monkeypatch.setattr(extract, "exiftool_path", lambda: "exiftool")
    monkeypatch.setattr(extract.subprocess, "run", run)
    return batches


def _files(tmp_path, n):
    out = []
    for i in range(n):
        f = tmp_path / f"IMG_{i:04d}.jpg"
        f.write_bytes(b"x")
        out.append(str(f))
    return out


def test_progress_every_100_files(tmp_path, monkeypatch):
    batches = _fake_exiftool(monkeypatch)
    lines = []
    meta = read_metadata(_files(tmp_path, 250), MetaCache(str(tmp_path / "c.db")), log=lines.append)
    assert len(meta) == 250 and batches == [100, 100, 50]
    assert lines[0].strip() == "0 cached, 250 to read"
    assert [l.split(" (")[0].strip() for l in lines[1:]] == \
        ["read metadata 100/250", "read metadata 200/250", "read metadata 250/250"]
    assert "left" in lines[1] and "left" not in lines[-1]


def test_rerun_reports_cache_hits_and_reads_only_new_files(tmp_path, monkeypatch):
    batches = _fake_exiftool(monkeypatch)
    files = _files(tmp_path, 120)
    cache = MetaCache(str(tmp_path / "c.db"))
    read_metadata(files, cache)
    batches.clear()
    (tmp_path / "IMG_new.jpg").write_bytes(b"y")
    lines = []
    read_metadata(files + [str(tmp_path / "IMG_new.jpg")], cache, log=lines.append)
    assert lines[0].strip() == "120 cached, 1 to read" and batches == [1]


def test_custom_interval(tmp_path, monkeypatch):
    batches = _fake_exiftool(monkeypatch)
    lines = []
    read_metadata(_files(tmp_path, 60), None, log=lines.append, every=25)
    assert batches == [25, 25, 10] and len(lines) == 3          # no cache line without a cache
