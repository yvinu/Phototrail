"""Core data structures."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional


@dataclass
class Photo:
    path: str
    root: str = ""                 # source folder the photo was found under
    make: str = ""
    model: str = ""
    serial: str = ""
    ext: str = ""
    t_local: Optional[datetime] = None   # naive camera clock time
    offset: Optional[timedelta] = None   # camera's UTC offset
    offset_src: str = ""                 # exif | inferred | override | none
    t_utc: Optional[datetime] = None
    gps_time: Optional[datetime] = None  # GPSDateTime (UTC), if present
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt: Optional[float] = None
    loc_src: str = ""      # gps | track | interp | xdev | stop | ""
    loc_conf: str = ""     # high | medium | low
    loc_reason: str = ""
    dup_of: Optional[str] = None   # path of the primary copy if this is a duplicate
    stop_id: Optional[int] = None

    @property
    def device(self) -> str:
        return device_label(self.make, self.model)

    @property
    def has_loc(self) -> bool:
        return self.lat is not None and self.lon is not None

    @property
    def has_gps(self) -> bool:
        return self.loc_src == "gps"


@dataclass
class Stop:
    id: int
    photos: list = field(default_factory=list)   # list[Photo]
    lat: float = 0.0
    lon: float = 0.0
    anchor_lat: float = 0.0    # densest spot, used for naming
    anchor_lon: float = 0.0
    radius_km: float = 0.0
    kind: str = "visit"        # visit | pass-through | overnight
    name: str = ""
    locality: str = ""
    region: str = ""
    address: str = ""
    highlights: list = field(default_factory=list)   # list[str]
    name_feature: str = ""     # poi | street | area: what the name's main feature is
    name_status: str = ""      # landmark | fallback | pending (lookup failed) | "" (not geocoded)
    thumbs: list = field(default_factory=list)       # data: URIs

    @property
    def start(self) -> datetime:
        return self.photos[0].t_utc

    @property
    def end(self) -> datetime:
        return self.photos[-1].t_utc

    @property
    def n_gps(self) -> int:
        return sum(1 for p in self.photos if p.has_gps)


_PREFIXES = ("Apple ", "Canon ", "NIKON CORPORATION ", "SONY ", "FUJIFILM ", "OLYMPUS ", "Google ", "samsung ")


def device_label(make: str, model: str) -> str:
    make, model = (make or "").strip(), (model or "").strip()
    if not make and not model:
        return "Unknown"
    if model and make and model.lower().startswith(make.split()[0].lower()):
        return model
    label = f"{make} {model}".strip()
    for p in _PREFIXES:
        if label.startswith(p) and len(label) > len(p):
            return label[len(p):]
    return label


PHONE_MAKES = {"apple", "google", "samsung", "xiaomi", "oneplus", "huawei", "oppo", "vivo", "motorola", "nothing", "honor", "realme"}


def is_phone(make: str) -> bool:
    return (make or "").strip().lower() in PHONE_MAKES


def fmt_offset(td: Optional[timedelta]) -> str:
    if td is None:
        return ""
    mins = int(td.total_seconds() // 60)
    sign = "+" if mins >= 0 else "-"
    mins = abs(mins)
    return f"{sign}{mins // 60:02d}:{mins % 60:02d}"


def to_local(t_utc: datetime, offset: timedelta) -> datetime:
    return t_utc.astimezone(timezone(offset))
