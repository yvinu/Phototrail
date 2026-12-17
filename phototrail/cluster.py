"""Group located photos into itinerary stops."""
from __future__ import annotations

import bisect
import statistics
from collections import Counter, defaultdict
from datetime import timedelta, timezone

from .geo import haversine_km, medoid
from .models import Photo, Stop, is_phone


class TripClock:
    """Local time of the trip at a given UTC instant, following the phones' time zones."""

    def __init__(self, photos: list[Photo]):
        ref = sorted((p.t_utc, p.offset) for p in photos
                     if p.t_utc and p.offset is not None and p.offset_src == "exif" and is_phone(p.make))
        if not ref:
            ref = sorted((p.t_utc, p.offset) for p in photos if p.t_utc and p.offset is not None)
        self.ref = ref
        self.keys = [r[0] for r in ref]
        self.default = Counter(o for _, o in ref).most_common(1)[0][0] if ref else timedelta(0)

    def offset(self, t_utc):
        if not self.ref:
            return self.default
        i = bisect.bisect(self.keys, t_utc)
        cands = [self.ref[j] for j in (i - 1, i) if 0 <= j < len(self.ref)]
        return min(cands, key=lambda r: abs(r[0] - t_utc))[1]

    def local(self, t_utc):
        return t_utc.astimezone(timezone(self.offset(t_utc)))


def _centroid(ps):
    return sum(p.lat for p in ps) / len(ps), sum(p.lon for p in ps) / len(ps)


def _median(ps):
    return statistics.median(p.lat for p in ps), statistics.median(p.lon for p in ps)


def segment(photos: list[Photo], dist_km: float = 0.75, gap_min: float = 90,
            hop_km: float = 0.4, hop_min: float = 20) -> list[list[Photo]]:
    """Time-ordered segmentation. A photo starts a new stop when it is
    * more than dist_km from the current stop's median point, or
    * more than gap_min after the previous photo, or
    * more than hop_km from the previous photo AND more than hop_min after it (you moved on).
    """
    pts = sorted((p for p in photos if p.has_loc and p.t_utc and p.dup_of is None), key=lambda p: p.t_utc)
    groups: list[list[Photo]] = []
    gap, hop_t = timedelta(minutes=gap_min), timedelta(minutes=hop_min)
    for p in pts:
        if groups:
            g = groups[-1]
            prev = g[-1]
            dt = p.t_utc - prev.t_utc
            mlat, mlon = _median(g)
            jump = haversine_km(prev.lat, prev.lon, p.lat, p.lon) > hop_km and dt > hop_t
            if haversine_km(mlat, mlon, p.lat, p.lon) <= dist_km and dt <= gap and not jump:
                g.append(p)
                continue
        groups.append([p])
    return groups


def merge_revisits(groups, clock: TripClock, dist_km: float = 0.75, overnight_max_h: float = 16):
    """Merge consecutive groups at the same place: same local day, or across one night."""
    out = []
    for g in groups:
        if out:
            a = out[-1]
            la, lo = _median(a)
            lb, lob = _median(g)
            if haversine_km(la, lo, lb, lob) <= dist_km:
                ea, sb = clock.local(a[-1].t_utc), clock.local(g[0].t_utc)
                same_day = ea.date() == sb.date()
                night = (sb.date() - ea.date()).days == 1 and (g[0].t_utc - a[-1].t_utc) <= timedelta(hours=overnight_max_h)
                if same_day or night:
                    a.extend(g)
                    continue
        out.append(g)
    return out


def _anchor(ps, cell_deg=0.0025):
    """Medoid of the densest ~250 m grid cell (favours where most photos were taken)."""
    src = [p for p in ps if p.has_gps] or ps
    cells = defaultdict(list)
    for p in src:
        cells[(round(p.lat / cell_deg), round(p.lon / cell_deg))].append(p)
    ranked = sorted(cells.values(), key=len, reverse=True)
    return ranked


def dense_spots(ps, k=4, min_sep_km=0.3, min_photos=4):
    out = []
    for cell in _anchor(ps):
        if len(cell) < min_photos and out:
            break
        la, lo = _centroid(cell)
        if all(haversine_km(la, lo, a, b) >= min_sep_km for a, b, _, _ in out):
            out.append((la, lo, len(cell), cell))
        if len(out) >= k:
            break
    return out


def make_stop(i: int, g: list[Photo], clock: TripClock) -> Stop:
    """A stop from a group of located photos: position, radius, naming anchor, kind."""
    g.sort(key=lambda p: p.t_utc)
    s = Stop(id=i, photos=g)
    # position = medoid of the GPS photos: always a real photo location, never pulled
    # off a promenade into a side street by a few outliers (an average can be)
    src = [(p.lat, p.lon) for p in g if p.has_gps] or [(p.lat, p.lon) for p in g]
    s.lat, s.lon = medoid(src)
    s.radius_km = max(haversine_km(s.lat, s.lon, p.lat, p.lon) for p in g)
    spots = dense_spots(g, k=1)
    s.anchor_lat, s.anchor_lon = (spots[0][0], spots[0][1]) if spots else (s.lat, s.lon)
    ls, le = clock.local(s.start), clock.local(s.end)
    if ls.date() != le.date():
        s.kind = "overnight"
    elif len(g) < 3 and (s.end - s.start) < timedelta(minutes=10):
        s.kind = "pass-through"
    for p in g:
        p.stop_id = i
    return s


def build_stops(photos: list[Photo], clock: TripClock, dist_km: float = 0.75, gap_min: float = 90,
                hop_km: float = 0.4, hop_min: float = 20, edits=None) -> list[Stop]:
    """Cluster photos into stops. `edits` (split/merge, see edits.py) are applied to the groups
    before the stops are built, so manual changes survive re-clustering."""
    groups = merge_revisits(segment(photos, dist_km, gap_min, hop_km, hop_min), clock, dist_km)
    if edits:
        from .edits import apply_group_edits
        groups = apply_group_edits(groups, edits)
    return [make_stop(i, g, clock) for i, g in enumerate(groups, 1)]
