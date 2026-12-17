"""A Phototrail project: one SQLite file (`NAME.phototrail`) that holds the source folders, the
metadata cache, every setting chosen in the app's six steps, and the manual edits.

The pipeline is recomputed from cached metadata whenever a view needs it (seconds, no network),
so changing a clock, a gap-fill threshold or a clustering slider never needs a rescan.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from collections import Counter

from .cluster import TripClock, build_stops
from .edits import apply_renames, stale_edits
from .extract import VIDEO_EXT, MetaCache, discover, read_metadata
from .gapfill import (fill_cross_device, fill_from_stops, fill_from_track, fill_interpolate, load_gpx,
                      share_duplicate_locations)
from .models import fmt_offset, is_phone
from .normalize import apply_clocks, build_photos, device_report, mark_duplicates, parse_offset, parse_shift
from .render import DAY_COLORS, OUTPUTS, SRC_LABEL, group_days, route_names, total_km, write_report

SUFFIX = ".phototrail"
RAW_EXT = {".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2"}

DEFAULTS = {
    "title": "",
    "folders": [],
    "include_video": False,
    "online": False,          # place-name lookups and map tiles (sends coordinates to OpenStreetMap)
    "lang": "en",
    "clocks": {},             # device -> {"offset": "+03:00", "shift": "-1h"}  (either may be "")
    "default_offset": "",
    "fill": {"enabled": True, "track": [], "track_window": 10, "interp": True, "interp_window": 30,
             "max_speed": 150, "xdev": True, "xdev_window": 20, "stop": True, "rejects": []},
    "cluster": {"dist_km": 0.75, "gap_min": 90, "hop_km": 0.4, "hop_min": 20},
    "export": {"out": "", "outputs": list(OUTPUTS), "thumbs": 4},
    "step": "sources",
}


def projects_dir() -> str:
    return os.environ.get("PHOTOTRAIL_PROJECTS") or os.path.expanduser("~/Documents/Phototrail")


def slug(title: str) -> str:
    s = re.sub(r"[^\w\- ]+", "", title).strip().replace(" ", "-")
    return s or "trip"


def photo_id(path: str) -> str:
    return hashlib.sha1(path.encode()).hexdigest()[:12]


def _merge(base, patch):
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def list_projects(folder: str | None = None) -> list[dict]:
    folder = folder or projects_dir()
    out = []
    if os.path.isdir(folder):
        for f in os.listdir(folder):
            if f.endswith(SUFFIX):
                p = os.path.join(folder, f)
                try:
                    db = sqlite3.connect(p, timeout=5)
                    row = db.execute("SELECT json FROM kv WHERE key='settings'").fetchone()
                    db.close()
                    title = json.loads(row[0]).get("title") if row else ""
                except sqlite3.Error:
                    continue
                out.append(dict(path=p, title=title or f[:-len(SUFFIX)], modified=os.path.getmtime(p)))
    return sorted(out, key=lambda r: -r["modified"])


class Result:
    """Everything one pipeline run produces."""

    def __init__(self, photos, stops, clock, stats, filled, stale, lookups_missing):
        self.photos, self.stops, self.clock = photos, stops, clock
        self.stats, self.filled, self.stale, self.lookups_missing = stats, filled, stale, lookups_missing


class Project:
    def __init__(self, path: str):
        self.path = os.path.abspath(os.path.expanduser(path))
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        # One connection, shared by the app's request threads. sqlite3 connections are not safe
        # to use from several threads at once, so every use goes through self.lock. WAL lets the
        # scan's separate metadata connection write while views read; a 30 s busy timeout covers
        # the rest.
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, json TEXT)")
            self.db.execute("CREATE TABLE IF NOT EXISTS edits(id INTEGER PRIMARY KEY AUTOINCREMENT, json TEXT, "
                            "created REAL)")
            self.db.execute("CREATE TABLE IF NOT EXISTS meta(path TEXT PRIMARY KEY, size INT, mtime REAL, json TEXT)")
            self.db.commit()
        self._meta = None          # (files, {path: exiftool dict}) loaded from the cache

    # ------------------------------------------------------------ storage
    def _kv(self, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT json FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def _set_kv(self, key, value):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, json.dumps(value)))
            self.db.commit()

    @property
    def settings(self) -> dict:
        return _merge(copy.deepcopy(DEFAULTS), self._kv("settings", {}))

    def update(self, patch: dict) -> dict:
        with self.lock:
            stored = self._kv("settings", {})
            _merge(stored, patch)
            self._set_kv("settings", stored)
            if "folders" in patch or "include_video" in patch:
                self._meta = None
        return self.settings

    @property
    def edits(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT id, json FROM edits ORDER BY id").fetchall()
        return [dict(json.loads(j), id=i) for i, j in rows]

    def add_edit(self, edit: dict) -> int:
        if edit.get("op") not in ("split", "merge", "rename"):
            raise ValueError(f"unknown edit: {edit.get('op')!r}")
        edit = {k: v for k, v in edit.items() if k != "id"}
        with self.lock:
            cur = self.db.execute("INSERT INTO edits(json, created) VALUES (?,?)", (json.dumps(edit), time.time()))
            self.db.commit()
            return cur.lastrowid

    def delete_edit(self, edit_id: int) -> None:
        with self.lock:
            self.db.execute("DELETE FROM edits WHERE id=?", (edit_id,))
            self.db.commit()

    # ------------------------------------------------------------ 1. sources
    def sources_summary(self) -> list[dict]:
        st = self.settings
        rows = []
        for folder in st["folders"]:
            f = os.path.abspath(os.path.expanduser(folder))
            if not os.path.isdir(f):
                rows.append(dict(folder=folder, exists=False, total=0, kinds={}))
                continue
            kinds = Counter()
            for _, p in discover([f], include_video=st["include_video"]):
                ext = os.path.splitext(p)[1].lower()
                kinds["video" if ext in VIDEO_EXT else "raw" if ext in RAW_EXT else "image"] += 1
            rows.append(dict(folder=folder, exists=True, total=sum(kinds.values()), kinds=dict(kinds)))
        return rows

    # ------------------------------------------------------------ 2. scan
    def scan(self, log=print, progress=None) -> dict:
        st = self.settings
        folders = [os.path.abspath(os.path.expanduser(f)) for f in st["folders"]]
        if not folders:
            raise ValueError("add at least one folder first")
        files = discover(folders, include_video=st["include_video"])
        log(f"Found {len(files):,} files in {len(folders)} folder(s)")
        cache = MetaCache(self.path)
        try:
            meta = read_metadata([p for _, p in files], cache, log=log, progress=progress)
        finally:
            cache.close()
        with self.lock:
            self._set_kv("files", files)
            self._set_kv("scan", {"at": time.time(), "files": len(files)})
            self._meta = (files, meta)
        return self.scan_summary()

    @property
    def scanned(self) -> bool:
        return self._kv("scan") is not None

    def _load_meta(self):
        with self.lock:
            if self._meta is None:
                # metadata as of the last scan; files aren't touched, so a trip can be reviewed
                # with the drive unplugged (only thumbnails need the originals)
                files = [tuple(x) for x in self._kv("files", [])]
                cache = MetaCache(self.path)
                try:
                    self._meta = (files, cache.load_all(p for _, p in files))
                finally:
                    cache.close()
            return self._meta

    def photos(self, clocks=None):
        """Fresh Photo objects with clocks applied and duplicates paired (no gap-fill yet)."""
        st = self.settings
        files, meta = self._load_meta()
        photos = build_photos(meta, {p: r for r, p in files})
        clocks = st["clocks"] if clocks is None else clocks
        offsets = {d: parse_offset(c["offset"]) for d, c in clocks.items() if c.get("offset")}
        shifts = {d: parse_shift(c["shift"]) for d, c in clocks.items() if c.get("shift")}
        apply_clocks(photos, {k: v for k, v in offsets.items() if v is not None}, shifts,
                     parse_offset(st["default_offset"]) if st["default_offset"] else None)
        mark_duplicates(photos)
        return photos

    def scan_summary(self) -> dict:
        files, meta = self._load_meta()
        photos = self.photos()
        uniq = [p for p in photos if p.dup_of is None]
        by_dev = Counter(p.device for p in uniq)
        gps_dev = Counter(p.device for p in uniq if p.has_gps)
        return dict(files=len(files), read=len(meta), missing=len(files) - len(meta),
                    unique=len(uniq), duplicates=len(photos) - len(uniq),
                    with_gps=sum(p.has_gps for p in uniq), without_gps=sum(not p.has_gps for p in uniq),
                    undated=sum(p.t_utc is None for p in uniq),
                    devices=[dict(device=d, photos=n, gps=gps_dev[d]) for d, n in by_dev.most_common()],
                    scanned_at=(self._kv("scan") or {}).get("at"))

    # ------------------------------------------------------------ 3. devices & clocks
    def devices(self, clocks=None) -> dict:
        photos = self.photos(clocks)
        clock = TripClock(photos)
        st_clocks = self.settings["clocks"] if clocks is None else clocks
        rows = []
        for r in device_report(photos):
            ps = [p for p in photos if p.device == r["device"] and p.dup_of is None and p.t_utc]
            offs = Counter((p.offset_src, fmt_offset(p.offset)) for p in ps)
            main_src, main_off = offs.most_common(1)[0][0] if offs else ("", "")
            phone = any(is_phone(p.make) for p in ps)
            trip_offs = Counter(fmt_offset(clock.offset(p.t_utc)) for p in ps)
            trip_off = trip_offs.most_common(1)[0][0] if trip_offs else ""
            sugg = []
            if r["gps_clock_diff_s"] is not None and abs(r["gps_clock_diff_s"]) > 900:
                mins = -round(r["gps_clock_diff_s"] / 60)
                sugg.append(dict(kind="shift", value=f"{'+' if mins >= 0 else '-'}{abs(mins) // 60}h{abs(mins) % 60}m",
                                 text=f"Its clock differs from its own GPS time by {-mins:+d} min. "
                                      f"Shift it by {mins:+d} min?"))
            if main_src == "inferred" and not phone:
                sugg.append(dict(kind="info", text=f"No time zone recorded; using the phones' zone "
                                                   f"({trip_off}). Set an offset if the camera was on another zone."))
            zones = [(o, n) for (src, o), n in offs.most_common() if src == "exif"]
            if len(zones) > 1 and not phone:
                sugg.append(dict(kind="info", text="Its time zone setting changed during the trip ("
                                 + ", ".join(f"UTC{o} on {n} photos" for o, n in zones)
                                 + "). Times are converted per photo, so this is fine if the zone was "
                                   "changed on purpose; otherwise set one offset."))
            elif main_src == "exif" and main_off and trip_off and main_off != trip_off and not phone:
                sugg.append(dict(kind="info", text=f"Clock set to UTC{main_off} while the trip was on UTC{trip_off} "
                                                   f"(home time?). Its photos are still placed correctly because "
                                                   f"the camera recorded its zone."))
            rows.append(dict(
                device=r["device"], photos=r["photos"], with_gps=r["with_gps"], phone=phone,
                first=r["first"].isoformat() if r["first"] else None,
                last=r["last"].isoformat() if r["last"] else None,
                offsets=[dict(src=s, offset=o, n=n) for (s, o), n in offs.most_common()],
                trip_offset=trip_off, gps_clock_diff_min=None if r["gps_clock_diff_s"] is None
                else round(r["gps_clock_diff_s"] / 60, 1),
                setting=st_clocks.get(r["device"], {"offset": "", "shift": ""}), suggestions=sugg,
                lane=[[int(p.t_utc.timestamp() * 1000), 1 if p.has_gps else 0] for p in ps]))
        days = sorted({clock.local(p.t_utc).date() for p in photos if p.t_utc})
        return dict(devices=rows, zones=[[int(t.timestamp() * 1000), fmt_offset(o)] for t, o in _zone_changes(clock)],
                    days=[d.isoformat() for d in days])

    # ------------------------------------------------------------ pipeline (4 + 5)
    def run(self, geocoder=None, log=lambda *_: None, fill=None, cluster=None) -> Result:
        """Full pipeline on cached metadata. `geocoder` None = name stops from the cache only."""
        st = self.settings
        f = _merge(copy.deepcopy(st["fill"]), fill or {})
        c = _merge(copy.deepcopy(st["cluster"]), cluster or {})
        photos = self.photos()
        uniq = [p for p in photos if p.dup_of is None]
        filled = {}
        if f["enabled"]:
            if f["track"]:
                filled["track"] = fill_from_track(photos, load_gpx(f["track"]), f["track_window"])
            if f["interp"]:
                filled["interp"] = fill_interpolate(photos, f["interp_window"], f["max_speed"])
            if f["xdev"]:
                filled["xdev"] = fill_cross_device(photos, f["xdev_window"])
        rejects = set(f["rejects"])
        for p in photos:
            if photo_id(p.path) in rejects and not p.has_gps and p.has_loc:
                filled[p.loc_src] = filled.get(p.loc_src, 0) - 1
                p.lat = p.lon = None
                p.loc_src = p.loc_conf = p.loc_reason = ""
        clock = TripClock(photos)
        edits = self.edits
        stops = build_stops(photos, clock, c["dist_km"], c["gap_min"], c["hop_km"], c["hop_min"], edits=edits)
        missing = 0
        if st["online"] or geocoder is not None:
            from .geocode import Geocoder, name_stops
            g = geocoder or Geocoder(lang=st["lang"], verbose=log, offline=True)
            name_stops(stops, g, log=log)
            missing = sum(1 for s in stops if s.name_status == "pending")
            for s in stops:            # nothing cached for this spot yet (e.g. a stop made by a split)
                if s.name_status == "pending" and s.name == "Unnamed place":
                    s.name = f"Stop {s.id}"
        else:
            for s in stops:
                s.name = f"Stop {s.id}"
        if f["enabled"] and f["stop"]:
            filled["stop"] = fill_from_stops(photos, stops)
            for p in photos:
                if photo_id(p.path) in rejects and p.loc_src == "stop":
                    p.lat = p.lon = None
                    p.loc_src = p.loc_conf = p.loc_reason = ""
                    p.stop_id = None
                    filled["stop"] -= 1
            for s in stops:
                s.photos = [p for p in s.photos if p.has_loc]
        share_duplicate_locations(photos)
        apply_renames(stops, edits)
        gps = sum(1 for p in uniq if p.has_gps)
        located = sum(1 for p in uniq if p.has_loc)
        stats = dict(photos=len(uniq), devices=len({p.device for p in uniq}), gps=gps, located=located,
                     filled=located - gps, unlocated=len(uniq) - located, duplicates=len(photos) - len(uniq),
                     km=total_km(stops))
        return Result(photos, stops, clock, stats, {k: v for k, v in filled.items() if v}, stale_edits(stops, edits),
                      missing)

    # ------------------------------------------------------------ 4. fill gaps
    def fill_preview(self, fill=None) -> dict:
        r = self.run(fill=fill)
        rejects = set(_merge(copy.deepcopy(self.settings["fill"]), fill or {})["rejects"])
        rows = []
        for p in r.photos:
            pid = photo_id(p.path)
            if p.dup_of is None and p.t_utc and (p.loc_src not in ("", "gps") or pid in rejects):
                rows.append(dict(id=pid, file=os.path.basename(p.path), device=p.device,
                                 time=r.clock.local(p.t_utc).strftime("%Y-%m-%d %H:%M"),
                                 src=p.loc_src, label=SRC_LABEL.get(p.loc_src, ""), conf=p.loc_conf,
                                 reason=p.loc_reason, lat=p.lat, lon=p.lon, stop=p.stop_id,
                                 rejected=pid in rejects))
        rows.sort(key=lambda x: x["time"])
        return dict(stats=r.stats, filled=r.filled, photos=rows)

    # ------------------------------------------------------------ 5. itinerary
    def itinerary(self, cluster=None) -> dict:
        r = self.run(cluster=cluster)
        days = group_days(r.stops, r.clock)
        day_of = {s.id: i for i, (_, ss) in enumerate(days.items()) for s in ss}
        stops = []
        for s in r.stops:
            ls, le = r.clock.local(s.start), r.clock.local(s.end)
            stops.append(dict(
                id=s.id, name=s.name, status=s.name_status, kind=s.kind, locality=s.locality, region=s.region,
                highlights=s.highlights, lat=round(s.lat, 6), lon=round(s.lon, 6), radius=round(s.radius_km, 2),
                start=ls.isoformat(), end=le.isoformat(), day=day_of[s.id],
                startMin=ls.hour * 60 + ls.minute,
                endMin=(le.date() - ls.date()).days * 1440 + le.hour * 60 + le.minute,
                photos=[dict(id=photo_id(p.path), file=os.path.basename(p.path), path=p.path,
                             time=r.clock.local(p.t_utc).strftime("%H:%M"), src=p.loc_src, device=p.device)
                        for p in s.photos if p.dup_of is None],
                gps=s.n_gps, devices=dict(Counter(p.device for p in s.photos if p.dup_of is None))))
        pts = [[round(p.lat, 5), round(p.lon, 5), 1 if p.has_gps else 0, p.stop_id or 0]
               for p in r.photos if p.has_loc and p.dup_of is None]
        return dict(stops=stops, points=pts, stats=r.stats, route=route_names(r.stops),
                    days=[dict(label=f"{d:%a %d %b}", date=d.isoformat(), color=DAY_COLORS[i % len(DAY_COLORS)],
                               stops=[s.id for s in ss]) for i, (d, ss) in enumerate(days.items())],
                    edits=self.edits, stale=[e["id"] for e in r.stale], lookups_missing=r.lookups_missing,
                    online=self.settings["online"])

    def lookup_names(self, log=print, patient=False) -> dict:
        """Online lookups for every stop (fills the shared geocode cache); views then name from cache."""
        from .geocode import Geocoder
        st = self.settings
        g = Geocoder(lang=st["lang"], verbose=log, patient=patient)
        r = self.run(geocoder=g, log=log)
        log(f"{g.calls} network requests")
        return dict(pending=r.lookups_missing, requests=g.calls)

    # ------------------------------------------------------------ 6. export
    def export(self, out=None, outputs=None, log=print) -> dict:
        st = self.settings
        out = os.path.abspath(os.path.expanduser(out or st["export"]["out"] or
                                                 os.path.join(os.path.dirname(self.path), slug(st["title"]))))
        r = self.run(log=log)
        files = write_report(out, r.photos, r.stops, r.clock, st["title"] or "Trip itinerary", r.stats,
                             outputs=outputs or st["export"]["outputs"], thumbs=st["export"]["thumbs"], log=log)
        self.update({"export": {"out": out}})
        return dict(out=out, files=files)

    def photo_path(self, pid: str) -> str | None:
        """Only photos that belong to this project can be served (by their opaque id)."""
        files, _ = self._load_meta()
        if getattr(self, "_ids_for", None) is not files:
            self._ids = {photo_id(p): p for _, p in files}
            self._ids_for = files
        return self._ids.get(pid)


def _zone_changes(clock: TripClock):
    out, last = [], None
    for t, o in clock.ref:
        if o != last:
            out.append((t, o))
            last = o
    return out


__all__ = ["Project", "list_projects", "projects_dir", "photo_id", "slug", "DEFAULTS", "SUFFIX"]
