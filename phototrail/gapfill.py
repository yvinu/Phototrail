"""Optional strategies that propose a location for photos without GPS.

Every filled photo records loc_src, loc_conf and a human-readable loc_reason.
Order of application (first that succeeds wins):
  1. track   - a user-supplied GPX track
  2. interp  - interpolation between the same device's own GPS fixes
  3. xdev    - nearest-in-time GPS fix from any device
  4. stop    - membership of an itinerary stop's time window (applied after clustering)
"""
from __future__ import annotations

import bisect
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from .geo import haversine_km
from .models import Photo


def _needs(p: Photo) -> bool:
    return p.t_utc is not None and not p.has_loc and p.dup_of is None


def _set(p: Photo, lat, lon, src, conf, reason):
    p.lat, p.lon, p.loc_src, p.loc_conf, p.loc_reason = lat, lon, src, conf, reason


def _mins(td: timedelta) -> int:
    return int(round(abs(td.total_seconds()) / 60))


# ---------- 1. GPX track ----------
def load_gpx(paths: list[str]) -> list[tuple[datetime, float, float]]:
    pts = []
    for path in paths:
        root = ET.parse(path).getroot()
        for el in root.iter():
            if not el.tag.endswith("trkpt") and not el.tag.endswith("rtept") and not el.tag.endswith("wpt"):
                continue
            t = next((c.text for c in el if c.tag.endswith("time")), None)
            if not t:
                continue
            t = t.strip().replace("Z", "+00:00")
            try:
                dt = datetime.fromisoformat(t)
            except ValueError:
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            pts.append((dt.astimezone(timezone.utc), float(el.get("lat")), float(el.get("lon"))))
    pts.sort()
    return pts


def fill_from_track(photos: list[Photo], track, max_gap_min: float = 10) -> int:
    if not track:
        return 0
    ts = [t for t, _, _ in track]
    n = 0
    for p in photos:
        if not _needs(p):
            continue
        i = bisect.bisect(ts, p.t_utc)
        a = track[i - 1] if i > 0 else None
        b = track[i] if i < len(track) else None
        lim = timedelta(minutes=max_gap_min)
        if a and b and (p.t_utc - a[0]) <= lim and (b[0] - p.t_utc) <= lim:
            span = (b[0] - a[0]).total_seconds() or 1
            f = (p.t_utc - a[0]).total_seconds() / span
            _set(p, a[1] + f * (b[1] - a[1]), a[2] + f * (b[2] - a[2]), "track", "high", "interpolated on GPX track")
            n += 1
        else:
            near = min((x for x in (a, b) if x), key=lambda x: abs(x[0] - p.t_utc), default=None)
            if near and abs(near[0] - p.t_utc) <= lim:
                _set(p, near[1], near[2], "track", "high", f"GPX point {_mins(near[0] - p.t_utc)} min away")
                n += 1
    return n


# ---------- 2. same-device interpolation ----------
def fill_interpolate(photos: list[Photo], window_min: float = 30, max_speed_kmh: float = 150) -> int:
    by_dev = defaultdict(list)
    for p in photos:
        if p.t_utc and p.has_loc and p.loc_src == "gps" and p.dup_of is None:
            by_dev[p.device].append(p)
    for v in by_dev.values():
        v.sort(key=lambda p: p.t_utc)
    lim = timedelta(minutes=window_min)
    n = 0
    for p in photos:
        if not _needs(p) or p.device not in by_dev:
            continue
        anchors = by_dev[p.device]
        ts = [a.t_utc for a in anchors]
        i = bisect.bisect(ts, p.t_utc)
        if i == 0 or i == len(anchors):
            continue
        a, b = anchors[i - 1], anchors[i]
        if p.t_utc - a.t_utc > lim or b.t_utc - p.t_utc > lim:
            continue
        hours = max((b.t_utc - a.t_utc).total_seconds() / 3600, 1 / 3600)
        if haversine_km(a.lat, a.lon, b.lat, b.lon) / hours > max_speed_kmh:
            continue
        f = (p.t_utc - a.t_utc).total_seconds() / (hours * 3600)
        worst = max(p.t_utc - a.t_utc, b.t_utc - p.t_utc)
        conf = "high" if worst <= timedelta(minutes=10) else "medium"
        _set(p, a.lat + f * (b.lat - a.lat), a.lon + f * (b.lon - a.lon), "interp", conf,
             f"between own GPS fixes {_mins(p.t_utc - a.t_utc)} min before and {_mins(b.t_utc - p.t_utc)} min after")
        n += 1
    return n


# ---------- 3. cross-device nearest fix ----------
def fill_cross_device(photos: list[Photo], window_min: float = 20) -> int:
    anchors = sorted((p for p in photos if p.t_utc and p.loc_src == "gps" and p.dup_of is None),
                     key=lambda p: p.t_utc)
    ts = [a.t_utc for a in anchors]
    lim = timedelta(minutes=window_min)
    n = 0
    for p in photos:
        if not _needs(p):
            continue
        i = bisect.bisect(ts, p.t_utc)
        cands = [anchors[j] for j in (i - 1, i) if 0 <= j < len(anchors)]
        if not cands:
            continue
        best = min(cands, key=lambda a: abs(a.t_utc - p.t_utc))
        d = abs(best.t_utc - p.t_utc)
        if d > lim:
            continue
        conf = "high" if d <= timedelta(minutes=5) else "medium"
        _set(p, best.lat, best.lon, "xdev", conf, f"{_mins(d)} min from a {best.device} GPS fix")
        n += 1
    return n


# ---------- 4. stop membership (after clustering) ----------
def fill_from_stops(photos: list[Photo], stops, margin_min: float = 0) -> int:
    m = timedelta(minutes=margin_min)
    n = 0
    spans = sorted(((s.start - m, s.end + m, s) for s in stops), key=lambda x: x[0])
    starts = [x[0] for x in spans]
    for p in photos:
        if not _needs(p):
            continue
        i = bisect.bisect(starts, p.t_utc) - 1
        if i >= 0 and spans[i][0] <= p.t_utc <= spans[i][1]:
            s = spans[i][2]
            _set(p, s.lat, s.lon, "stop", "medium", f"taken during stop {s.id} ({s.name or 'unnamed'})")
            p.stop_id = s.id
            s.photos.append(p)
            s.photos.sort(key=lambda q: q.t_utc)
            n += 1
    return n


def share_duplicate_locations(photos: list[Photo]) -> None:
    """Duplicates (HEIC/JPG pairs) take the primary's final location and stop."""
    by_path = {p.path: p for p in photos}
    for p in photos:
        if p.dup_of and p.dup_of in by_path:
            q = by_path[p.dup_of]
            if not p.has_loc and q.has_loc:
                p.lat, p.lon = q.lat, q.lon
                p.loc_src, p.loc_conf = q.loc_src, q.loc_conf
                p.loc_reason = f"copy of {q.path.rsplit('/', 1)[-1]} ({q.loc_reason})"
            p.stop_id = q.stop_id
