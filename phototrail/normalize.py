"""Turn raw metadata into Photo objects with UTC times; clock fixes; duplicate pairing."""
from __future__ import annotations

import os
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from .extract import VIDEO_EXT
from .models import Photo, is_phone

_OFF_RE = re.compile(r"^([+-])(\d{1,2}):?(\d{2})$")
_SHIFT_RE = re.compile(r"^([+-]?)(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")


def parse_offset(s: str) -> Optional[timedelta]:
    if not s:
        return None
    s = str(s).strip()
    if s in ("Z", "UTC"):
        return timedelta(0)
    m = _OFF_RE.match(s)
    if not m:
        return None
    sign = -1 if m.group(1) == "-" else 1
    return sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))


def parse_shift(s: str) -> timedelta:
    """'+3h', '-1h30m', '+45s', or an offset form '+03:00'."""
    s = s.strip()
    off = parse_offset(s)
    if off is not None:
        return off
    m = _SHIFT_RE.match(s)
    if not m or not any(m.groups()[1:]):
        raise ValueError(f"bad time shift: {s!r} (use e.g. +3h, -1h30m, +45s)")
    sign = -1 if m.group(1) == "-" else 1
    h, mi, se = (int(x or 0) for x in m.groups()[1:])
    return sign * timedelta(hours=h, minutes=mi, seconds=se)


def parse_dt(s) -> Optional[datetime]:
    """ExifTool date 'YYYY:MM:DD HH:MM:SS[.ss][+HH:MM|Z]' -> naive datetime (tz dropped)."""
    if not s or not isinstance(s, str) or s.startswith("0000"):
        return None
    s = s.strip()
    s = re.sub(r"(Z|[+-]\d{2}:\d{2})$", "", s)
    for fmt in ("%Y:%m:%d %H:%M:%S.%f", "%Y:%m:%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f


def build_photos(meta: dict[str, dict], roots: dict[str, str]) -> list[Photo]:
    photos = []
    for path, d in meta.items():
        ext = os.path.splitext(path)[1].lower()
        p = Photo(path=path, root=roots.get(path, ""), ext=ext,
                  make=str(d.get("Make", "") or "").strip(),
                  model=str(d.get("Model", "") or "").strip(),
                  serial=str(d.get("SerialNumber") or d.get("InternalSerialNumber") or ""))
        raw_t = d.get("DateTimeOriginal") or d.get("CreateDate")
        p.t_local = parse_dt(raw_t)
        off = parse_offset(d.get("OffsetTimeOriginal") or d.get("OffsetTime") or "")
        if ext in VIDEO_EXT and not d.get("DateTimeOriginal") and d.get("CreateDate"):
            off = timedelta(0)      # QuickTime CreateDate is UTC by spec
        if off is not None:
            p.offset, p.offset_src = off, "exif"
        gt = parse_dt(d.get("GPSDateTime"))
        p.gps_time = gt.replace(tzinfo=timezone.utc) if gt else None
        lat, lon = _num(d.get("GPSLatitude")), _num(d.get("GPSLongitude"))
        if lat is not None and lon is not None and not (lat == 0 and lon == 0) \
                and -90 <= lat <= 90 and -180 <= lon <= 180:
            p.lat, p.lon, p.alt = lat, lon, _num(d.get("GPSAltitude"))
            p.loc_src, p.loc_conf, p.loc_reason = "gps", "high", "EXIF GPS"
        photos.append(p)
    return photos


def apply_clocks(photos: list[Photo], offsets: dict[str, timedelta], shifts: dict[str, timedelta],
                 default_offset: Optional[timedelta]) -> None:
    """Compute t_utc for each photo.

    offsets: per-device UTC offset to *replace* the recorded one (clock showed local time of that zone).
    shifts:  per-device correction added after conversion (clock was simply wrong by that much).
    Photos with no offset get the offset of the nearest-in-time phone photo, else default_offset.
    """
    def match(dev_map, p):
        for k, v in dev_map.items():
            if k.lower() in (p.device.lower(), f"{p.make} {p.model}".strip().lower()):
                return v
        return None

    for p in photos:
        o = match(offsets, p)
        if o is not None:
            p.offset, p.offset_src = o, "override"

    # reference timeline of phone offsets (phones follow the local time zone automatically)
    ref = sorted((p.t_local - p.offset, p.offset) for p in photos
                 if p.t_local and p.offset is not None and p.offset_src == "exif" and is_phone(p.make))
    if not ref:
        ref = sorted((p.t_local - p.offset, p.offset) for p in photos if p.t_local and p.offset is not None)
    fallback = default_offset if default_offset is not None else (
        Counter(o for _, o in ref).most_common(1)[0][0] if ref else timedelta(0))

    for p in photos:
        if p.t_local is None:
            continue
        if p.offset is None:
            p.offset = _nearest_offset(ref, p.t_local - fallback) if ref else fallback
            p.offset_src = "inferred"
        t = (p.t_local - p.offset).replace(tzinfo=timezone.utc)
        s = match(shifts, p)
        if s:
            t += s
        p.t_utc = t


def _nearest_offset(ref, t_naive_utc):
    import bisect
    keys = [r[0] for r in ref]
    i = bisect.bisect(keys, t_naive_utc)
    cands = [ref[j] for j in (i - 1, i) if 0 <= j < len(ref)]
    return min(cands, key=lambda r: abs(r[0] - t_naive_utc))[1]


_EXT_RANK = {".heic": 0, ".heif": 0, ".cr3": 1, ".cr2": 1, ".nef": 1, ".arw": 1, ".dng": 1, ".raf": 1,
             ".jpg": 2, ".jpeg": 2}


def mark_duplicates(photos: list[Photo]) -> int:
    """Pair copies of the same shot (e.g. IMG_1.HEIC + IMG_1.jpg, RAW + JPG).

    Same device + same file stem + same capture second -> one primary, the rest dup_of.
    GPS from any copy is shared with the primary.
    """
    groups = defaultdict(list)
    for p in photos:
        if p.t_local is None:
            continue
        stem = os.path.splitext(os.path.basename(p.path))[0].lower()
        groups[(p.device, stem, p.t_local.replace(microsecond=0))].append(p)
    n = 0
    for g in groups.values():
        if len(g) < 2:
            continue
        g.sort(key=lambda p: (not p.has_loc, _EXT_RANK.get(p.ext, 3), p.path))
        primary = g[0]
        for other in g[1:]:
            other.dup_of = primary.path
            n += 1
    return n


def device_report(photos: list[Photo]) -> list[dict]:
    """Per-device stats and a clock sanity check against the device's own GPS timestamps."""
    by = defaultdict(list)
    for p in photos:
        by[p.device].append(p)
    rows = []
    for dev, ps in sorted(by.items(), key=lambda kv: -len(kv[1])):
        diffs = [(p.t_utc - p.gps_time).total_seconds() for p in ps
                 if p.t_utc and p.gps_time and p.has_gps]
        med = statistics.median(diffs) if diffs else None
        offs = Counter((str(p.offset_src), p.offset) for p in ps if p.offset is not None)
        ts = [p.t_utc for p in ps if p.t_utc]
        rows.append(dict(
            device=dev, photos=len(ps), with_gps=sum(p.has_gps for p in ps),
            first=min(ts) if ts else None, last=max(ts) if ts else None,
            offsets=offs, gps_clock_diff_s=med,
            warning=("clock differs from GPS time by %+.0f min" % (med / 60)) if med is not None and abs(med) > 900 else "",
        ))
    return rows
