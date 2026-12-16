import pytest

from phototrail.geocode import _english, choose_name, clean_place, photo_support
from phototrail.translit import has_greek, to_english


def cand(name, priority, lat, lon, bbox=None, kind="historic=archaeological_site"):
    return dict(name=name, local=name, priority=priority, kind=kind, lat=lat, lon=lon, bbox=bbox, wikidata=None,
                feature="poi", lines=None, polys=None)


# ---------- choosing the landmark that contains the photos ----------
def test_famous_neighbour_does_not_beat_where_you_were():
    # one photo at the apartment; a museum 120 m away has higher priority but no photos
    pts = [(41.00000, 19.00000)]
    hotel = cand("Example Family Apartments", 4, 41.00001, 19.00001, kind="tourism=apartment")
    museum = cand("Famous Museum", 9, 41.00100, 19.00030, kind="tourism=museum")
    best, share = choose_name([museum, hotel], pts)
    assert best is hotel and share == 1.0


def test_site_outline_containing_most_photos_wins():
    # 10 photos spread over a big site; a temple node inside has only 2 nearby
    pts = [(37.6380 + i * 0.0005, 21.6290) for i in range(10)]
    site = cand("Archaeological Site of Olympia", 10, 37.6420, 21.6300, bbox=(37.6370, 21.6270, 37.6440, 21.6320))
    temple = cand("Temple of Hera", 8, 37.6380, 21.6290)
    best, share = choose_name([temple, site], pts)
    assert best is site and share == 1.0


def test_small_share_is_ignored():
    pts = [(38.0, 23.0)] * 50 + [(38.01, 23.0)]
    far = cand("Some ruin", 7, 38.01, 23.0)
    assert choose_name([far], pts) == (None, 0.0)


def test_photo_support_point_and_outline():
    c = cand("x", 5, 40.0, 20.0)
    assert photo_support(c, [(40.0, 20.0), (40.0005, 20.0), (40.01, 20.0)]) == 2   # within 80 m
    c2 = cand("y", 5, 40.0, 20.0, bbox=(39.99, 19.99, 40.01, 20.01))
    assert photo_support(c2, [(40.0, 20.0), (40.0103, 20.0), (40.02, 20.0)]) == 2  # inside + pad


# ---------- English names ----------
def test_english_tag_preference():
    assert _english({"name": "Ναός Ήρας", "name:en": "Temple of Hera"}) == "Temple of Hera"
    assert _english({"name": "Ναός", "int_name": "Naos"}) == "Naos"
    assert _english({"name": "Μουζάκι"}) == "Μουζάκι"


def test_transliteration_and_glossary():
    assert to_english("Κάτω Καρβέλι") == "Kato Karveli"
    assert to_english("Θέατρο Αρχαίας Νικόπολης") == "Ancient Theatre of Nikopolis"
    assert to_english("Βυζαντινές οχυρώσεις") == "Byzantine Fortifications"
    assert to_english("Αρχαιολογικό Μουσείο Θήβας") == "Archaeological Museum of Thivas"
    assert to_english("Ευαγγελίστρια") == "Evangelistria"       # ευ before voiced -> ev
    assert to_english("Ευτυχία") == "Eftychia"                  # ευ before voiceless -> ef
    assert to_english("Μπενάκη") == "Benaki" and to_english("Ντόρα") == "Dora"
    assert to_english("Άγγελος") == "Angelos"
    assert to_english("Temple of Poseidon") == "Temple of Poseidon"
    assert not has_greek("Kalambaka") and has_greek("Καλαμπάκα")


def test_clean_place():
    assert clean_place("Municipal Unit of Mystras") == "Mystras"
    assert clean_place("Spata-Loutsa Municipal Unit") == "Spata-Loutsa"
    assert clean_place("Δημοτική Ενότητα Αλιάρτου") == "Aliartou"


def test_viewpoint_fallback_names_nearby_monastery():
    # photos from the road ~150 m outside the monastery outline; nothing contains them
    pts = [(39.7257, 21.6308)] * 20
    mon = cand("Varlaam Monastery", 10, 39.7240, 21.6310, bbox=(39.7235, 21.6300, 39.7244, 21.6320),
               kind="amenity=monastery")
    best, share = choose_name([mon], pts, anchor=(39.7257, 21.6308))
    assert best is mon and share == 0.0
    # ...but not when it is too far away
    assert choose_name([mon], pts, anchor=(39.7300, 21.6308))[0] is None


def test_center_from_bounds_only():
    from phototrail.geocode import _center, _near
    e = {"type": "relation", "bounds": {"minlat": 37.63, "minlon": 21.62, "maxlat": 37.65, "maxlon": 21.64}, "tags": {}}
    assert _center(e) == pytest.approx((37.64, 21.63))
    assert _near(e, 37.6384, 21.6291, 300)            # inside the outline even though centre is far


def test_short_names_for_route():
    from phototrail.render import short_name
    assert short_name("Ancient Agora of Athens") == "Athens"
    assert short_name("Archaeological Museum of Thebes") == "Thebes"
    assert short_name("Archaeological Site of Olympia") == "Olympia"
    assert short_name("Archaeological site of Sanctuary of Asclepius, Epidaurus") == "Epidaurus"
    assert short_name("The Holy Monastery of Varlaam") == "Varlaam"
    assert short_name("Ancient Theater of Nikopolis") == "Nikopolis"
    assert short_name("Ypsila Alonia, Patras") == "Patras"
    assert short_name("Delphi") == "Delphi"
    assert short_name("Temple of Poseidon") == "Temple of Poseidon"


def test_route_skips_respelled_repeats():
    from phototrail.models import Stop
    from phototrail.render import route_names
    stops = [Stop(id=i, name=n) for i, n in enumerate(["Ancient Theater of Nikopolis", "Nicopolis", "Patras"], 1)]
    assert route_names(stops) == ["Nikopolis", "Patras"]
