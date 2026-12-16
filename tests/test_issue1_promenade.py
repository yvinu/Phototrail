"""Regression tests for issue #1: a stop along a promenade was named after the district
("Ciutat Vella") and its pin was pulled off the promenade by far-away photos."""
import time
from datetime import datetime, timedelta, timezone

from phototrail.cluster import TripClock, build_stops
from phototrail.geo import dist_to_polyline_m, point_in_polygon
from phototrail.geocode import (Geocoder, compose_name, elements_to_candidates, good_road_name, name_stops,
                                supported)
from phototrail.models import Photo

UTC = timezone.utc
T0 = datetime(2000, 1, 1, 17, 31, tzinfo=UTC)            # 19:31 local (+02:00)

# a straight stand-in for Passeig de Lluís Companys: Arc de Triomf (NW end) -> Ciutadella (SE end)
PROMENADE = [(41.3913, 2.1800), (41.3886, 2.1837)]
ARC = (41.3910, 2.1804)
MONUMENT = (41.3891, 2.1832)
FAR = (41.3795, 2.1762)                                  # ~1.2 km away, an hour later


def photo(i, minutes, lat, lon):
    p = Photo(path=f"/p/IMG_{i}.HEIC", make="Apple", model="iPhone 15 Pro", ext=".heic")
    p.offset, p.offset_src = timedelta(hours=2), "exif"
    p.t_utc = T0 + timedelta(minutes=minutes)
    p.t_local = (p.t_utc + p.offset).replace(tzinfo=None)
    p.lat, p.lon, p.loc_src, p.loc_conf = lat, lon, "gps", "high"
    return p


def stop8_photos():
    ps, i = [], 0
    for m in range(0, 4):                       # 19:31-19:34 at the arch
        for k in range(3):
            ps.append(photo(i, m, ARC[0] + k * 1e-5, ARC[1] + k * 1e-5)); i += 1
    for m in range(14, 20):                     # 19:45-19:50 at the monument (11 min later, ~330 m)
        for k in range(2):
            ps.append(photo(i, m, MONUMENT[0] + k * 1e-5, MONUMENT[1])); i += 1
    for k in range(4):                          # 19:55 back at the arch
        ps.append(photo(i, 24, ARC[0], ARC[1] + k * 2e-5)); i += 1
    ps += [photo(i, 82, *FAR), photo(i + 1, 82, FAR[0] + 1e-5, FAR[1])]   # 20:53, far away
    return ps


# ------------------------------------------------------------------ clustering
def test_far_photos_an_hour_later_start_a_new_stop():
    ps = stop8_photos()
    stops = build_stops(ps, TripClock(ps))
    assert [len(s.photos) for s in stops] == [len(ps) - 2, 2]


def test_stop_position_stays_on_the_promenade():
    ps = stop8_photos()
    s = build_stops(ps, TripClock(ps))[0]
    assert dist_to_polyline_m(s.lat, s.lon, PROMENADE) < 30
    assert s.radius_km < 0.5


def test_short_walk_does_not_split():
    # 330 m to the monument after 11 minutes is a walk within the stop, not a move
    ps = stop8_photos()[:-2]
    assert len(build_stops(ps, TripClock(ps))) == 1


# ------------------------------------------------------------------ naming candidates
def _geom(*pts):
    return [{"lat": a, "lon": b} for a, b in pts]


OVERPASS_ELEMENTS = [
    # the promenade is many OSM ways sharing a name: road + footways
    {"type": "way", "id": 1, "tags": {"name": "Passeig de Lluís Companys", "highway": "tertiary"},
     "geometry": _geom(*PROMENADE), "bounds": {"minlat": 41.3886, "minlon": 2.18, "maxlat": 41.3913, "maxlon": 2.1837}},
    {"type": "way", "id": 2, "tags": {"name": "Passeig de Lluís Companys", "highway": "footway"},
     "geometry": _geom((41.3912, 2.1802), (41.3900, 2.1818)), "bounds": {"minlat": 41.39, "minlon": 2.1802, "maxlat": 41.3912, "maxlon": 2.1818}},
    # a nearby ordinary road: not walkable, never a candidate
    {"type": "way", "id": 3, "tags": {"name": "Carrer del Comerç", "highway": "residential"},
     "geometry": _geom((41.3890, 2.1810), (41.3880, 2.1800))},
    {"type": "way", "id": 4, "tags": {"name": "Triumphal Arch", "historic": "monument"},
     "bounds": {"minlat": 41.39095, "minlon": 2.18030, "maxlat": 41.39105, "maxlon": 2.18050}},
    {"type": "node", "id": 5, "lat": MONUMENT[0], "lon": MONUMENT[1],
     "tags": {"name": "Monument a Rius i Taulet", "historic": "monument"}},
    {"type": "node", "id": 6, "lat": 41.3889, "lon": 2.1850, "tags": {"name": "Laboratori de Natura", "tourism": "museum"}},
    # a city-wide route relation "contains" everything: must be ignored
    {"type": "relation", "id": 7, "tags": {"name": "Ruta del Modernisme", "historic": "yes", "type": "route"},
     "bounds": {"minlat": 41.35, "minlon": 2.10, "maxlat": 41.42, "maxlon": 2.22}},
    {"type": "relation", "id": 8, "tags": {"name": "Barcelona heritage", "historic": "yes"},
     "bounds": {"minlat": 41.35, "minlon": 2.10, "maxlat": 41.42, "maxlon": 2.22}},
]


def test_promenade_segments_merge_and_roads_are_skipped():
    cands = elements_to_candidates(OVERPASS_ELEMENTS)
    names = [c["name"] for c in cands]
    assert names.count("Passeig de Lluís Companys") == 1
    street = next(c for c in cands if c["feature"] == "street")
    assert len(street["lines"]) == 2
    assert "Carrer del Comerç" not in names
    assert "Ruta del Modernisme" not in names and "Barcelona heritage" not in names


def test_stop8_is_named_after_arch_and_promenade():
    pts = [(p.lat, p.lon) for p in stop8_photos()[:-2]]
    cands = elements_to_candidates(OVERPASS_ELEMENTS)
    label, best = compose_name(cands, pts, anchor=ARC)
    assert label == "Triumphal Arch · Passeig de Lluís Companys"
    assert best["feature"] == "street"


def test_two_landmarks_that_split_the_photos():
    pts = [ARC] * 10 + [MONUMENT] * 8
    cands = [c for c in elements_to_candidates(OVERPASS_ELEMENTS) if c["feature"] == "poi"]
    label, _ = compose_name(cands, pts, anchor=ARC)
    assert label == "Triumphal Arch · Monument a Rius i Taulet"


def test_area_polygon_support():
    sq = [(0.0, 0.0), (0.0, 0.001), (0.001, 0.001), (0.001, 0.0), (0.0, 0.0)]
    assert point_in_polygon(0.0005, 0.0005, sq) and not point_in_polygon(0.002, 0.0005, sq)
    cand = dict(name="Park", lat=0.0005, lon=0.0005, lines=None, polys=[sq], bbox=None, priority=5)
    assert supported(cand, [(0.0005, 0.0005), (0.0011, 0.0005), (0.01, 0.01)]) == {0, 1}   # inside, 11 m outside


# ------------------------------------------------------------------ fallback + pending status
class FakeGeocoder:
    """Landmark lookup always fails; Nominatim knows the street and district."""
    def prefetch_landmarks(self, points):
        return len(points)

    def candidates(self, lat, lon):
        return [], False

    def place(self, lat, lon):
        return dict(road="Passeig de Lluís Companys", area="Ciutat Vella", locality="Barcelona",
                    region="Catalonia", address="")

    def english_name(self, c):
        return c["name"]


def test_failed_lookup_gives_street_name_and_pending_flag():
    ps = stop8_photos()[:-2]
    stops = build_stops(ps, TripClock(ps))
    name_stops(stops, FakeGeocoder(), log=lambda *a: None)
    assert stops[0].name == "Passeig de Lluís Companys, Barcelona"
    assert stops[0].name_status == "pending"


def test_good_road_name():
    assert good_road_name("Passeig de Lluís Companys")
    assert not good_road_name("Σπάρτης - Καλαμάτας") and not good_road_name("E65") and not good_road_name("")


# ------------------------------------------------------------------ Overpass robustness + throttle
def _geocoder(tmp_path, **kw):
    return Geocoder(cache_path=str(tmp_path / "c.db"), interval=0, verbose=lambda *a: None, **kw)


def test_truncated_overpass_result_is_not_cached(tmp_path):
    g = _geocoder(tmp_path)
    g._overpass_post = lambda *a, **k: {"elements": [], "remark": "runtime error: Query timed out in \"query\""}
    els, complete = g.landmarks_raw(41.39, 2.18)
    assert els == [] and complete is False
    assert g._get(g._lkey(41.39, 2.18, "p")) is None and g._get(g._lkey(41.39, 2.18, "g")) is None


def test_broken_mirror_is_skipped_for_the_rest_of_the_run(tmp_path):
    from phototrail.geocode import BrokenMirror
    g = _geocoder(tmp_path, overpass_urls=["https://broken.example/api/interpreter", "https://ok.example/api/interpreter"])
    calls = []

    def post(url, body, timeout=120):
        calls.append(url.split("/")[2])
        if "broken" in url:
            raise BrokenMirror("runtime error: open64: No such file or directory")
        return {"elements": [{"type": "node", "id": 1, "lat": 41.39, "lon": 2.18,
                              "tags": {"name": "Arc", "historic": "monument"}}]}
    g._overpass_post = post
    assert g.prefetch_landmarks([(41.39, 2.18), (41.40, 2.17), (41.41, 2.16)]) == 0
    assert calls.count("broken.example") == 1          # tried once, then skipped
    els, complete = g.landmarks_raw(41.39, 2.18)
    assert complete and els[0]["tags"]["name"] == "Arc"


def test_landmarks_survive_when_street_shapes_fail(tmp_path):
    g = _geocoder(tmp_path)

    def post(url, body, timeout=120):
        if b"out+geom" in body or b"out%20geom" in body:
            raise OSError("HTTP Error 504: Gateway Time-out")
        return {"elements": [{"type": "node", "id": 1, "lat": 41.39, "lon": 2.18,
                              "tags": {"name": "Arc", "historic": "monument"}}]}
    g._overpass_post = post
    g.reverse = lambda *a, **k: {}
    cands, complete = g.candidates(41.39, 2.18)
    assert [c["name"] for c in cands] == ["Arc"] and complete is False


def test_mirror_configuration(tmp_path, monkeypatch):
    from phototrail.geocode import OVERPASS_MIRRORS
    assert not any("kumi" in u or "private.coffee" in u for u in OVERPASS_MIRRORS)
    assert "mail.ru" in OVERPASS_MIRRORS[0]
    monkeypatch.setenv("PHOTOTRAIL_OVERPASS", "https://a.example/api/interpreter, https://b.example/api/interpreter")
    assert [u.split("/")[2] for u in _geocoder(tmp_path).mirrors] == ["a.example", "b.example"]
    assert _geocoder(tmp_path, overpass_urls=["https://c.example/x"]).mirrors == ["https://c.example/x"]


def test_motorways_are_not_stop_names():
    for road in ("Autopista Zaragoza-Mediterrània", "Autovía del Sur", "AP-2", "A-4", "Εθνική Οδός"):
        assert not good_road_name(road), road


def test_route_uses_town_for_lodging_fallback_and_long_names():
    from phototrail.models import Stop
    from phototrail.render import route_names

    def st(i, name, status="landmark", locality="", kind="visit"):
        return Stop(id=i, name=name, name_status=status, locality=locality, kind=kind)
    stops = [st(1, "Camp Nou", locality="les Corts, Barcelona"),
             st(2, "Passeig de Lluís Companys, Barcelona", "pending", "Ciutat Vella, Barcelona"),
             st(3, "Hotel Bestprice Girona (lodging)", locality="la Devesa, Girona"),
             st(4, "Tapestry museum of the Cathedral of El Salvador in Zaragoza", locality="La Magdalena, Zaragoza"),
             st(5, "Aljafería", locality="La Almozara, Zaragoza"),
             st(6, "Barcelona", "pending", "Ciutat Vella, Barcelona", kind="pass-through")]
    assert route_names(stops) == ["Camp Nou", "Barcelona", "Girona", "Zaragoza", "Aljafería"]


def test_requests_are_throttled(tmp_path):
    g = Geocoder(cache_path=str(tmp_path / "c.db"), interval=0.3, verbose=lambda *a: None)
    t = time.time()
    g._throttle(); g._throttle(); g._throttle()
    assert time.time() - t >= 0.6
    assert Geocoder(cache_path=str(tmp_path / "d.db")).interval == 3.0       # default: one request per 3 s


def test_tie_goes_to_the_notable_landmark():
    pts = [ARC] * 15 + [MONUMENT] * 11
    arc = dict(name="Triumphal Arch", local="Arc de Triomf", priority=8, kind="historic=monument", feature="poi",
               lat=ARC[0], lon=ARC[1], wikidata="Q1", bbox=(41.39095, 2.18030, 41.39105, 2.18050), lines=None, polys=None)
    statue = dict(name="Pau Claris", local="Pau Claris", priority=8, kind="historic=monument", feature="poi",
                  lat=ARC[0], lon=ARC[1], wikidata=None, bbox=None, lines=None, polys=None)
    label, best = compose_name([statue, arc], pts, anchor=ARC)
    assert best is arc


def test_route_uses_landmark_part_and_town_for_streets():
    from phototrail.models import Stop
    from phototrail.render import route_names
    stops = [Stop(id=1, name="Triumphal Arch · Passeig de Lluís Companys", name_status="landmark",
                  name_feature="street", locality="Ciutat Vella, Barcelona"),
             Stop(id=2, name="Carrer del Bruc", name_status="landmark", name_feature="street",
                  locality="l'Eixample, Barcelona"),
             Stop(id=3, name="El Retiro Park", name_status="landmark", name_feature="area", locality="Retiro, Madrid")]
    assert route_names(stops) == ["Triumphal Arch", "Barcelona", "El Retiro Park"]
