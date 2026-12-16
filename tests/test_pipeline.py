from datetime import datetime, timedelta, timezone

import pytest

from phototrail.cluster import TripClock, build_stops, segment
from phototrail.gapfill import (fill_cross_device, fill_from_stops, fill_from_track, fill_interpolate, load_gpx,
                                share_duplicate_locations)
from phototrail.models import Photo, device_label
from phototrail.normalize import apply_clocks, build_photos, mark_duplicates, parse_dt, parse_offset, parse_shift

UTC = timezone.utc
T0 = datetime(2025, 5, 27, 9, 0, tzinfo=UTC)


def ph(path, minutes, lat=None, lon=None, make="Apple", model="iPhone 15 Pro", off=3):
    t = T0 + timedelta(minutes=minutes)
    p = Photo(path=path, make=make, model=model, ext="." + path.rsplit(".", 1)[-1].lower())
    p.offset, p.offset_src = timedelta(hours=off), "exif"
    p.t_local = (t + timedelta(hours=off)).replace(tzinfo=None)
    p.t_utc = t
    if lat is not None:
        p.lat, p.lon, p.loc_src, p.loc_conf = lat, lon, "gps", "high"
    return p


# ---------- normalize ----------
def test_parse_offset_and_shift():
    assert parse_offset("+03:00") == timedelta(hours=3)
    assert parse_offset("-05:00") == timedelta(hours=-5)
    assert parse_offset("Z") == timedelta(0)
    assert parse_offset("bogus") is None
    assert parse_shift("+3h") == timedelta(hours=3)
    assert parse_shift("-1h30m") == -timedelta(hours=1, minutes=30)
    assert parse_shift("+03:00") == timedelta(hours=3)
    with pytest.raises(ValueError):
        parse_shift("soon")


def test_parse_dt_drops_zone_and_subsec():
    assert parse_dt("2025:05:27 08:54:37.036+03:00") == datetime(2025, 5, 27, 8, 54, 37, 36000)
    assert parse_dt("0000:00:00 00:00:00") is None


def test_device_label():
    assert device_label("Canon", "Canon EOS R7") == "Canon EOS R7"
    assert device_label("Apple", "iPhone 15 Pro") == "iPhone 15 Pro"
    assert device_label("", "") == "Unknown"


def test_camera_on_home_timezone_converts_to_same_utc():
    meta = {
        "/a/canon.jpg": {"Make": "Canon", "Model": "Canon EOS R7", "DateTimeOriginal": "2025:05:27 03:17:29",
                         "OffsetTimeOriginal": "-05:00"},
        "/a/phone.heic": {"Make": "Apple", "Model": "iPhone 15 Pro", "DateTimeOriginal": "2025:05:27 11:17:29",
                          "OffsetTimeOriginal": "+03:00", "GPSLatitude": 37.97, "GPSLongitude": 23.72},
        "/a/screen.png": {"DateTimeOriginal": "2025:05:27 11:20:00"},
    }
    ps = {p.path: p for p in build_photos(meta, {})}
    apply_clocks(list(ps.values()), {}, {}, None)
    assert ps["/a/canon.jpg"].t_utc == ps["/a/phone.heic"].t_utc
    # PNG with no offset inherits the phone's offset
    assert ps["/a/screen.png"].offset == timedelta(hours=3)
    assert ps["/a/screen.png"].offset_src == "inferred"
    assert ps["/a/phone.heic"].has_gps


def test_offset_override_and_shift():
    meta = {"/a/c.jpg": {"Make": "Canon", "Model": "Canon EOS R7", "DateTimeOriginal": "2025:05:27 12:00:00",
                         "OffsetTimeOriginal": "-05:00"}}
    ps = build_photos(meta, {})
    apply_clocks(ps, {"Canon EOS R7": timedelta(hours=3)}, {"Canon EOS R7": timedelta(minutes=-2)}, None)
    assert ps[0].t_utc == datetime(2025, 5, 27, 8, 58, tzinfo=UTC)


def test_zero_gps_is_ignored():
    ps = build_photos({"/x.jpg": {"DateTimeOriginal": "2025:05:27 12:00:00", "GPSLatitude": 0, "GPSLongitude": 0}}, {})
    assert not ps[0].has_loc


def test_duplicates_heic_jpg_pair():
    a, b = ph("/d/IMG_1.HEIC", 0, 37.9, 23.7), ph("/d/IMG_1.jpg", 0)
    c = ph("/d/IMG_2.jpg", 1)
    assert mark_duplicates([a, b, c]) == 1
    assert b.dup_of == a.path and a.dup_of is None and c.dup_of is None
    share_duplicate_locations([a, b, c])
    assert b.lat == a.lat


# ---------- gap fill ----------
def test_interpolation_same_device():
    a, b = ph("/a.heic", 0, 37.0, 23.0), ph("/b.heic", 20, 37.1, 23.1)
    mid = ph("/m.heic", 10)
    assert fill_interpolate([a, b, mid]) == 1
    assert mid.loc_src == "interp" and mid.loc_conf == "high"
    assert mid.lat == pytest.approx(37.05) and mid.lon == pytest.approx(23.05)


def test_interpolation_refuses_implausible_speed():
    a, b = ph("/a.heic", 0, 37.0, 23.0), ph("/b.heic", 10, 38.0, 24.0)   # ~140 km in 10 min
    mid = ph("/m.heic", 5)
    assert fill_interpolate([a, b, mid]) == 0


def test_cross_device_window_and_confidence():
    a = ph("/a.heic", 0, 37.0, 23.0)
    near = ph("/c1.jpg", 3, make="Canon", model="Canon EOS R7")
    mid = ph("/c2.jpg", 15, make="Canon", model="Canon EOS R7")
    far = ph("/c3.jpg", 60, make="Canon", model="Canon EOS R7")
    assert fill_cross_device([a, near, mid, far], window_min=20) == 2
    assert near.loc_conf == "high" and mid.loc_conf == "medium" and not far.has_loc
    assert "iPhone 15 Pro" in near.loc_reason


def test_gpx_track(tmp_path):
    gpx = tmp_path / "t.gpx"
    gpx.write_text("""<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>
      <trkpt lat="37.0" lon="23.0"><time>2025-05-27T09:00:00Z</time></trkpt>
      <trkpt lat="37.2" lon="23.2"><time>2025-05-27T09:10:00Z</time></trkpt>
    </trkseg></trk></gpx>""")
    track = load_gpx([str(gpx)])
    p = ph("/c.jpg", 5, make="Canon", model="Canon EOS R7")
    assert fill_from_track([p], track) == 1
    assert p.lat == pytest.approx(37.1) and p.loc_src == "track"


# ---------- clustering ----------
def test_segmentation_by_distance_and_gap():
    ps = [ph(f"/{i}.heic", i, 37.0 + i * 1e-4, 23.0) for i in range(5)]          # one place
    ps += [ph(f"/f{i}.heic", 30 + i, 38.0, 23.0) for i in range(3)]               # 110 km away
    ps += [ph(f"/g{i}.heic", 300 + i, 38.0, 23.0) for i in range(3)]              # same place, 4h later
    groups = segment(ps, dist_km=1.5, gap_min=90)
    assert [len(g) for g in groups] == [5, 3, 3]


def test_build_stops_merges_same_day_revisit_and_overnight():
    ps = [ph("/a1.heic", 0, 37.0, 23.0), ph("/a2.heic", 5, 37.0, 23.0), ph("/a3.heic", 8, 37.0, 23.0)]
    ps += [ph("/b.heic", 60, 37.5, 23.0)]                              # elsewhere
    # evening + next morning at the hotel (local 22:00 and 07:00 at +03:00)
    ps += [ph("/h1.heic", 10 * 60, 38.0, 23.0), ph("/h2.heic", 10 * 60 + 5, 38.0, 23.0),
           ph("/h3.heic", 19 * 60, 38.0, 23.0)]
    clock = TripClock(ps)
    stops = build_stops(ps, clock)
    assert len(stops) == 3
    assert stops[0].kind == "visit" and stops[1].kind == "pass-through" and stops[2].kind == "overnight"
    assert all(p.stop_id for p in ps)


def test_stop_window_fill():
    ps = [ph("/a1.heic", 0, 37.0, 23.0), ph("/a2.heic", 60, 37.0, 23.0)]
    stops = build_stops(ps, TripClock(ps))
    loose = ph("/c.jpg", 30, make="Canon", model="Canon EOS R7")
    assert fill_from_stops([loose], stops) == 1
    assert loose.loc_src == "stop" and loose.stop_id == stops[0].id
