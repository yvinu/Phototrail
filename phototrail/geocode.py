"""Reverse geocoding (opt-in, online) with a persistent cache.

* Nominatim gives the address and the object at the spot where the photos were taken.
* Overpass lists named landmarks nearby (with outlines), plus promenades, parks and squares
  (with their real geometry).
* Wikidata supplies English labels for landmarks without an English name in OpenStreetMap.

A stop is named after the feature that actually contains its photos (photo support), not
the most important feature nearby. When landmark data could not be fetched, the stop gets a
provisional street-based name and is flagged `name_status = "pending"`.

Only coordinates and Wikidata ids are sent. Requests are spaced `interval` seconds apart
(default 3 s) and cached in ~/.cache/phototrail/geocache.db; failed or truncated responses
are never cached, so a re-run fetches exactly what is missing.
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from collections import defaultdict

from .geo import dist_to_polyline_m, haversine_km, point_in_polygon
from .translit import has_greek, to_english

UA = "phototrail/0.3 (offline-first photo itinerary tool)"
NOMINATIM = "https://nominatim.openstreetmap.org/reverse"
WIKIDATA = "https://www.wikidata.org/w/api.php"
# Public Overpass servers, healthiest first (checked Dec 2026). kumi.systems and private.coffee were
# dropped: they answer every query with an HTML error page (missing database). Override with
# --overpass-url or the PHOTOTRAIL_OVERPASS environment variable (comma-separated).
OVERPASS_MIRRORS = ["https://maps.mail.ru/osm/tools/overpass/api/interpreter",
                    "https://overpass-api.de/api/interpreter"]
CACHE_VERSION = "ovp5"          # per spot: "ovp5p:" landmarks, "ovp5g:" street/park/square shapes
LEGACY_KEYS = ("ovp4",)         # older combined entries are still used when present

# landmark preference: higher is better
PRIORITY = {
    ("historic", "archaeological_site"): 10, ("historic", "monastery"): 10, ("amenity", "monastery"): 10,
    ("historic", "castle"): 9, ("historic", "city_gate"): 8, ("tourism", "museum"): 9,
    ("historic", "monument"): 8, ("historic", "ruins"): 6, ("tourism", "attraction"): 7,
    ("tourism", "viewpoint"): 7, ("amenity", "theatre"): 7, ("historic", "theatre"): 8,
    ("amenity", "place_of_worship"): 6, ("historic", "memorial"): 3, ("leisure", "park"): 5,
    ("leisure", "garden"): 5, ("natural", "beach"): 7, ("natural", "peak"): 7, ("place", "square"): 5,
    ("tourism", "hotel"): 4, ("tourism", "apartment"): 4, ("tourism", "guest_house"): 4,
    ("tourism", "hostel"): 4, ("tourism", "camp_site"): 4,
    ("building", "monastery"): 10, ("building", "cathedral"): 7,
}
STREET_PRIORITY = 5                      # a named promenade / pedestrian street
WALKABLE = {"pedestrian", "footway", "living_street", "steps"}
LODGING = {"hotel", "apartment", "guest_house", "hostel", "camp_site"}

POINT_RADIUS_M = 80      # a photo "belongs" to a point landmark within this distance
OUTLINE_PAD_M = 40       # ... or inside a landmark's outline, padded by this much
STREET_RADIUS_M = 30     # ... or within this distance of a promenade's centre line
AREA_PAD_M = 25          # ... or inside a park/square polygon, padded by this much
MAX_FEATURE_KM = 4.0     # outlines larger than this (routes, districts) are ignored


# ---------------------------------------------------------------- pure helpers
def _english(tags: dict, lang: str = "en") -> str:
    """Best English-ish name from OSM tags (without Wikidata)."""
    for k in (f"name:{lang}", "int_name", "name:en", "official_name:en", "alt_name:en"):
        if tags.get(k):
            return tags[k]
    return tags.get("name", "")


def _priority(tags: dict) -> tuple[int, str]:
    best, kind = 0, ""
    for k in ("historic", "tourism", "amenity", "natural", "leisure", "place", "building"):
        if k in tags:
            pr = PRIORITY.get((k, tags[k]), 2 if k == "historic" else 0)
            if pr > best:
                best, kind = pr, f"{k}={tags[k]}"
    return best, kind


def _bbox_km(bb) -> float:
    return haversine_km(bb[0], bb[1], bb[2], bb[3]) if bb else 0.0


def supported(cand: dict, pts: list[tuple[float, float]]) -> set[int]:
    """Indices of photo positions that lie on/in the feature."""
    out = set()
    lines, polys, bb = cand.get("lines"), cand.get("polys"), cand.get("bbox")
    if lines:                                         # promenade: near the centre line
        for i, (la, lo) in enumerate(pts):
            if any(dist_to_polyline_m(la, lo, ln) <= STREET_RADIUS_M for ln in lines):
                out.add(i)
        return out
    if polys:                                         # park / square polygon
        for i, (la, lo) in enumerate(pts):
            if any(point_in_polygon(la, lo, pg) or dist_to_polyline_m(la, lo, pg) <= AREA_PAD_M for pg in polys):
                out.add(i)
        return out
    if bb and _bbox_km(bb) * 1000 >= POINT_RADIUS_M:  # outline known only as a bounding box
        minlat, minlon, maxlat, maxlon = bb
        dlat = OUTLINE_PAD_M / 111_320
        dlon = OUTLINE_PAD_M / (111_320 * max(0.2, math.cos(math.radians((minlat + maxlat) / 2))))
        for i, (la, lo) in enumerate(pts):
            if minlat - dlat <= la <= maxlat + dlat and minlon - dlon <= lo <= maxlon + dlon:
                out.add(i)
        return out
    for i, (la, lo) in enumerate(pts):
        if haversine_km(la, lo, cand["lat"], cand["lon"]) * 1000 <= POINT_RADIUS_M:
            out.add(i)
    return out


def photo_support(cand: dict, pts) -> int:
    return len(supported(cand, pts))


def edge_distance_m(cand, lat, lon):
    """Distance from a point to a feature (0 if inside)."""
    if cand.get("lines"):
        return min(dist_to_polyline_m(lat, lon, ln) for ln in cand["lines"])
    if cand.get("polys"):
        if any(point_in_polygon(lat, lon, pg) for pg in cand["polys"]):
            return 0.0
        return min(dist_to_polyline_m(lat, lon, pg) for pg in cand["polys"])
    bb = cand.get("bbox")
    if bb:
        cla = min(max(lat, bb[0]), bb[2])
        clo = min(max(lon, bb[1]), bb[3])
        return haversine_km(lat, lon, cla, clo) * 1000
    return haversine_km(lat, lon, cand["lat"], cand["lon"]) * 1000


def notability(c) -> float:
    """Small tie-break bonus (worth at most a 15% share): a Wikidata entry and a real outline
    (the Arc de Triomf, not a plaque on it)."""
    bonus = 1.0 if c.get("wikidata") else 0.0
    if c.get("lines") or c.get("polys") or (c.get("bbox") and _bbox_km(c["bbox"]) * 1000 >= 20):
        bonus += 0.5
    return bonus


def _contain(cands, pts, min_frac):
    scored = []
    for c in cands:
        idx = supported(c, pts)
        share = len(idx) / len(pts)
        if not idx or share < min_frac:
            continue
        scored.append((c["priority"] + 10 * share + notability(c), share, idx, c))
    scored.sort(key=lambda x: -x[0])
    return scored


def choose_name(cands: list[dict], pts: list[tuple[float, float]], min_frac: float = 0.05,
                anchor: tuple[float, float] | None = None, near_m: float = 250, near_min_priority: int = 8):
    """Pick the feature that contains the photos.

    Tier 1 - containment: score = priority + 10 * share_of_photos_on_it. A feature must hold
    at least one photo and min_frac of them, so a famous place next door never wins over where
    you actually were (your apartment beats a museum 100 m away).
    Tier 2 - viewpoint: if nothing contains the photos (shots of a monastery from the road),
    take the most important landmark (priority >= near_min_priority) within near_m of the anchor.
    Returns (candidate, share) or (None, 0).
    """
    if not pts:
        return None, 0.0
    scored = _contain(cands, pts, min_frac)
    if scored:
        return scored[0][3], scored[0][1]
    if anchor is None:
        return None, 0.0
    near = [(c["priority"] - edge_distance_m(c, *anchor) / 50, c) for c in cands
            if c["priority"] >= near_min_priority and c.get("feature") == "poi"
            and edge_distance_m(c, *anchor) <= near_m]
    if near:
        return max(near, key=lambda x: x[0])[1], 0.0
    return None, 0.0


def compose_name(cands, pts, anchor, english=lambda c: c["name"], min_frac=0.05):
    """Like choose_name, but may combine two features:

    * a landmark on a promenade/park/square -> "Arc de Triomf · Passeig de Lluís Companys"
    * two landmarks that split the photos   -> "A · B"
    Returns (label, primary candidate or None).
    """
    if not pts:
        return "", None
    scored = _contain(cands, pts, min_frac)
    if not scored:
        best, _ = choose_name(cands, pts, min_frac, anchor)
        return (english(best), best) if best else ("", None)
    _, s1, i1, c1 = scored[0]
    n1 = english(c1)
    if c1.get("feature") in ("street", "area"):
        pois = [x for x in scored[1:] if x[3].get("feature") == "poi" and x[3]["priority"] >= 7 and x[1] >= 0.3]
        if pois:
            return f"{english(pois[0][3])} · {n1}", c1
        return n1, c1
    for _, s2, i2, c2 in scored[1:]:
        if c2.get("feature") != "poi" or s2 < 0.3 or c2["priority"] < 6:
            continue
        n2 = english(c2)
        if n2 == n1 or len(i1 & i2) > 0.2 * len(i2):
            continue
        return f"{n1} · {n2}", c1
    return n1, c1


_PREFIX = ("Municipal Unit of ", "Municipality of ", "Community of ", "Regional Unit of ",
           "Δημοτική Ενότητα ", "Κοινότητα ", "Δήμος ", "Περιφερειακή Ενότητα ")
_HIGHWAY_NAME = re.compile(
    r"( - |^[A-Z]{1,3}-?\d|^(Autopista|Autov[ií]a|Autoroute|Autobahn|Autostrada|Auto-estrada|Motorway|Highway|"
    r"Expressway|Carretera|Route nationale|Εθνική|Νέα Εθνική)\b)", re.I)


def clean_place(x: str) -> str:
    x = (x or "").strip()
    for p in _PREFIX:
        if x.startswith(p):
            x = x[len(p):]
    for suf in (" Municipal Unit", " Municipality", " Regional Unit"):
        if x.endswith(suf):
            x = x[: -len(suf)]
    return to_english(x)


def good_road_name(road: str) -> bool:
    """A street worth naming a stop after (not 'Sparti - Kalamata' or 'E65')."""
    return bool(road) and not road.isdigit() and not _HIGHWAY_NAME.search(road)


# ---------------------------------------------------------------- element -> candidates
def _center(e):
    """Overpass gives nodes lat/lon, and ways/relations a centre and/or bounds."""
    c = e.get("center") or (e if "lat" in e else None)
    if c:
        return c["lat"], c["lon"]
    b = e.get("bounds")
    if b:
        return (b["minlat"] + b["maxlat"]) / 2, (b["minlon"] + b["maxlon"]) / 2
    g = e.get("geometry")
    if g:
        return sum(p["lat"] for p in g) / len(g), sum(p["lon"] for p in g) / len(g)
    return None


def _bounds(e):
    b = e.get("bounds")
    return (b["minlat"], b["minlon"], b["maxlat"], b["maxlon"]) if b else None


def _near(e, lat, lon, radius_m):
    b = e.get("bounds")
    if b:
        cla = min(max(lat, b["minlat"]), b["maxlat"])
        clo = min(max(lon, b["minlon"]), b["maxlon"])
        if haversine_km(lat, lon, cla, clo) * 1000 <= radius_m:
            return True
    c = _center(e)
    return bool(c) and haversine_km(lat, lon, c[0], c[1]) * 1000 <= radius_m


def elements_to_candidates(elements, lang="en"):
    """Turn Overpass elements into naming candidates.

    Point/outline landmarks become 'poi'. Named highway segments are merged by name into one
    'street' and kept only if part of it is walkable (a promenade, not a road). Parks, gardens
    and squares with geometry become 'area'. Oversized features (routes, districts) are dropped.
    """
    cands, streets = [], defaultdict(lambda: dict(lines=[], walkable=False, tags={}))
    seen = set()
    for e in elements:
        key = (e.get("type"), e.get("id"))
        if key in seen:
            continue
        seen.add(key)
        t = e.get("tags", {})
        if not t.get("name") or t.get("type") == "route":
            continue
        bb = _bounds(e)
        if bb and _bbox_km(bb) > MAX_FEATURE_KM:
            continue
        geom = [(p["lat"], p["lon"]) for p in e.get("geometry") or [] if p]
        hw = t.get("highway")
        if hw:
            if hw in ("motorway", "trunk", "motorway_link", "trunk_link"):
                continue
            s = streets[t["name"]]
            if geom:
                s["lines"].append(geom)
            s["walkable"] |= hw in WALKABLE
            s["tags"] = s["tags"] or t
            continue
        c = _center(e)
        if not c:
            continue
        pr, kind = _priority(t)
        if pr <= 0:
            continue
        closed = len(geom) > 3 and geom[0] == geom[-1]
        is_area = kind in ("leisure=park", "leisure=garden", "place=square") and closed
        cands.append(dict(name=_english(t, lang), local=t["name"], wikidata=t.get("wikidata"), priority=pr,
                          kind=kind, lat=c[0], lon=c[1], bbox=bb, feature="area" if is_area else "poi",
                          polys=[geom] if is_area else None, lines=None))
    for name, s in streets.items():
        if not s["walkable"] or not s["lines"]:
            continue
        allp = [p for ln in s["lines"] for p in ln]
        cands.append(dict(name=_english(s["tags"], lang), local=name, wikidata=s["tags"].get("wikidata"),
                          priority=STREET_PRIORITY, kind="highway=promenade", feature="street",
                          lat=sum(p[0] for p in allp) / len(allp), lon=sum(p[1] for p in allp) / len(allp),
                          bbox=None, polys=None, lines=s["lines"]))
    return cands


# ---------------------------------------------------------------- network + cache
class BrokenMirror(Exception):
    """The server answered, but with an HTML error page instead of JSON (e.g. missing database)."""


class Geocoder:
    def __init__(self, cache_path: str | None = None, lang: str = "en", verbose=print,
                 interval: float = 3.0, patient: bool = False, overpass_urls: list[str] | None = None,
                 offline: bool = False):
        cache_path = cache_path or os.path.expanduser("~/.cache/phototrail/geocache.db")
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        self.db = sqlite3.connect(cache_path)
        self.db.execute("CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, json TEXT)")
        self.lang = lang
        self.interval = interval          # minimum seconds between any two requests
        self.patient = patient            # --retry-landmarks: more rounds, longer waits
        self._last = 0.0
        self.calls = 0
        self.log = verbose
        env = [u.strip() for u in os.environ.get("PHOTOTRAIL_OVERPASS", "").split(",") if u.strip()]
        self.mirrors = list(overpass_urls or env or OVERPASS_MIRRORS)
        self.overpass_fails = {u: 0 for u in self.mirrors}
        self.dead: set[str] = set()       # mirrors that returned error pages: skipped for this run
        self.offline = offline            # cache only: never touch the network (used by the app's views)
        self.misses = 0                   # lookups that were needed but not answered

    def _get(self, key):
        row = self.db.execute("SELECT json FROM cache WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _put(self, key, data):
        self.db.execute("INSERT OR REPLACE INTO cache VALUES (?,?)", (key, json.dumps(data)))
        self.db.commit()

    def _cached(self, key, fetch):
        data = self._get(key)
        if data is None:
            data = fetch()
            if data is not None:
                self._put(key, data)
        return data

    def _throttle(self):
        wait = self.interval - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def _http(self, url, data=None, timeout=40, attempts=4):
        if self.offline:
            self.misses += 1
            return None
        for attempt in range(attempts):
            self._throttle()
            try:
                req = urllib.request.Request(url, data=data, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    self.calls += 1
                    return json.load(r)
            except Exception as e:     # transient 5xx / timeouts
                if attempt == attempts - 1:
                    self.log(f"  request failed ({url.split('/')[2]}): {e}")
                    return None
                time.sleep(4 * (attempt + 1))

    # --- Nominatim
    def reverse(self, lat, lon, zoom=18):
        key = f"nom2:{zoom}:{self.lang}:{lat:.4f},{lon:.4f}"
        q = urllib.parse.urlencode(dict(format="jsonv2", lat=f"{lat:.5f}", lon=f"{lon:.5f}", zoom=zoom,
                                        namedetails=1, extratags=1, **{"accept-language": self.lang}))
        return self._cached(key, lambda: self._http(f"{NOMINATIM}?{q}")) or {}

    # --- Overpass
    @staticmethod
    def _poi_clauses(lat, lon, r=300):
        at = f"(around:{r},{lat:.5f},{lon:.5f})"
        return (f'nwr{at}[name][historic];nwr{at}[name][tourism~"museum|attraction|viewpoint|hotel|apartment|guest_house|hostel"];'
                f'nwr{at}[name][amenity~"monastery|place_of_worship|theatre"];nwr{at}[name][natural~"beach|peak"];'
                f'nwr{at}[name][building~"^(monastery|cathedral)$"];relation{at}[name][leisure~"^(park|garden)$"];'
                f'relation{at}[name][place=square];')

    @staticmethod
    def _geom_clauses(lat, lon, r=120):
        # walkable ways only (promenades, pedestrian streets): ordinary roads are never stop names,
        # and leaving them out keeps the response small enough for busy servers
        at = f"(around:{r},{lat:.5f},{lon:.5f})"
        return (f'way{at}[name][highway~"^(pedestrian|footway|living_street|steps)$"];'
                f'way{at}[name][leisure~"^(park|garden)$"];way{at}[name][place=square];')

    def _query(self, spots, part):
        if part == "p":
            return "[out:json][timeout:60];(" + "".join(self._poi_clauses(a, b) for a, b in spots) + ");out center bb tags;"
        return "[out:json][timeout:60];(" + "".join(self._geom_clauses(a, b) for a, b in spots) + ");out geom tags;"

    def _overpass_post(self, url, body, timeout=120):
        self._throttle()
        req = urllib.request.Request(url, data=body, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        if not raw.lstrip()[:1] == b"{":
            text = re.sub(rb"<[^>]+>", b" ", raw).decode("utf-8", "replace")
            m = re.search(r"Error\s*:?(.{0,90})", text)
            raise BrokenMirror((m.group(1) if m else text[:90]).strip())
        self.calls += 1
        return json.loads(raw)

    def _overpass(self, query):
        if self.offline:
            self.misses += 1
            return None
        body = urllib.parse.urlencode({"data": query}).encode()
        rounds = 3 if self.patient else 1
        for rnd in range(rounds):
            live = [u for u in self.mirrors if u not in self.dead and (self.patient or self.overpass_fails[u] < 2)]
            if not live:
                break
            for u in live:
                host = u.split("/")[2]
                try:
                    r = self._overpass_post(u, body)
                except BrokenMirror as e:
                    self.dead.add(u)
                    self.log(f"  {host} returned an error page ({e}); skipping it for this run")
                    continue
                except Exception as e:      # 502 at capacity, 504 timeout, network errors
                    self.overpass_fails[u] += 1
                    self.log(f"  request failed ({host}): {e}")
                    continue
                remark = r.get("remark") or ""
                if "elements" in r and "error" not in remark.lower():
                    return r
                self.overpass_fails[u] += 1
                self.log(f"  {host} returned a partial result ({remark[:60]}…); not cached")
            if rnd < rounds - 1:
                self.log("  Overpass busy; waiting 30 s before retrying")
                time.sleep(30)
        return None

    @staticmethod
    def _lkey(lat, lon, part="p"):
        return f"{CACHE_VERSION}{part}:{lat:.4f},{lon:.4f}"

    def _legacy(self, lat, lon):
        for v in LEGACY_KEYS:
            d = self._get(f"{v}:{lat:.4f},{lon:.4f}")
            if d is not None:
                return d.get("elements", [])
        return None

    def _missing(self, spot, part):
        return self._legacy(*spot) is None and self._get(self._lkey(*spot, part)) is None

    def prefetch_landmarks(self, points, chunk=2):
        """Fetch landmark data for many spots: landmarks and street shapes in separate, small requests,
        so one failing does not lose the other. Returns the number of spots still incomplete."""
        spots = list(dict.fromkeys((round(la, 4), round(lo, 4)) for la, lo in points))
        for part in ("p", "g"):
            todo = [sp for sp in spots if self._missing(sp, part)]
            for i in range(0, len(todo), chunk):
                grp = todo[i:i + chunk]
                data = self._overpass(self._query(grp, part))
                if data is None:
                    continue
                els = data.get("elements", [])
                for la, lo in grp:
                    self._put(self._lkey(la, lo, part), {"elements": [e for e in els if _near(e, la, lo, 330)]})
        failed = sum(1 for sp in spots if self._missing(sp, "p") or self._missing(sp, "g"))
        if failed:
            self.log(f"  landmark data incomplete for {failed} of {len(spots)} spots (Overpass busy)")
        return failed

    def landmarks_raw(self, lat, lon):
        """(elements near a spot, complete). complete is False if any part could not be fetched."""
        sp = (round(lat, 4), round(lon, 4))
        legacy = self._legacy(*sp)
        if legacy is not None:
            return legacy, True
        els, complete = [], True
        for part in ("p", "g"):
            d = self._cached(self._lkey(*sp, part), lambda: self._overpass(self._query([sp], part)))
            if d is None:
                complete = False
            else:
                els += d.get("elements", [])
        return els, complete

    # --- Wikidata English labels
    def wikidata_labels(self, qids):
        out, todo = {}, []
        for q in dict.fromkeys(qids):
            v = self._get(f"wd:{self.lang}:{q}")
            if v is None:
                todo.append(q)
            else:
                out[q] = v.get("label", "")
        for i in range(0, len(todo), 50):
            part = todo[i:i + 50]
            url = WIKIDATA + "?" + urllib.parse.urlencode(dict(action="wbgetentities", ids="|".join(part),
                                                                props="labels", languages=self.lang, format="json"))
            data = self._http(url) or {}
            for q in part:
                lab = data.get("entities", {}).get(q, {}).get("labels", {}).get(self.lang, {}).get("value", "")
                if data:
                    self._put(f"wd:{self.lang}:{q}", {"label": lab})
                out[q] = lab
        return out

    # --- candidates for one spot
    def candidates(self, lat, lon):
        """(candidates, complete) - complete is False when landmark data could not be fetched."""
        raw, complete = self.landmarks_raw(lat, lon)
        cands = elements_to_candidates(raw, self.lang)
        r = self.reverse(lat, lon)
        if r.get("name"):
            pr = PRIORITY.get((r.get("category"), r.get("type")), 0)
            if pr > 0:
                nd = r.get("namedetails") or {}
                bb = r.get("boundingbox")
                bbox = (float(bb[0]), float(bb[2]), float(bb[1]), float(bb[3])) if bb else None
                if not bbox or _bbox_km(bbox) <= MAX_FEATURE_KM:
                    cands.append(dict(name=_english(nd, self.lang) or r["name"], local=nd.get("name", r["name"]),
                                      wikidata=(r.get("extratags") or {}).get("wikidata"), priority=pr,
                                      kind=f"{r.get('category')}={r.get('type')}", feature="poi",
                                      lat=float(r["lat"]), lon=float(r["lon"]), bbox=bbox, polys=None, lines=None))
        return cands, complete

    def english_name(self, cand) -> str:
        """name:en / int_name > Wikidata English label > translated / transliterated local name."""
        name = cand["name"]
        if name and name != cand.get("local") and not has_greek(name):
            return name                                  # a real English tag
        if cand.get("wikidata"):
            lab = self.wikidata_labels([cand["wikidata"]]).get(cand["wikidata"], "")
            if lab:
                return lab
        return to_english(name or cand.get("local", ""))

    def place(self, lat, lon):
        """Road / area / locality / region / address around a point, in English where possible."""
        r = self.reverse(lat, lon)
        a = r.get("address", {}) if r else {}
        r14 = self.reverse(lat, lon, zoom=14)
        a14 = r14.get("address", {}) if r14 else {}
        locality = clean_place(a.get("village") or a.get("town") or a.get("city") or a14.get("village")
                               or a14.get("town") or a14.get("city") or a.get("municipality") or "")
        area = clean_place(a.get("suburb") or a.get("neighbourhood") or a.get("quarter") or "")
        if area == locality:
            area = ""
        road = a.get("pedestrian") or a.get("road") or a.get("square") or ""
        return dict(road=to_english(road), area=area, locality=locality,
                    region=clean_place(a.get("state") or a.get("state_district") or ""),
                    address=(r or {}).get("display_name", ""))


# ---------------------------------------------------------------- stop naming
def _pts(photos):
    gps = [(p.lat, p.lon) for p in photos if p.has_gps]
    return gps or [(p.lat, p.lon) for p in photos if p.has_loc]


def name_stops(stops, geocoder: Geocoder, highlight_radius_km: float = 0.4, log=print):
    """Set name, locality, region, address, highlights and name_status on each stop.

    name_status: "landmark" (named after a feature), "fallback" (no feature here, named after
    the street or area), or "pending" (landmark data could not be fetched; re-run later).
    """
    from .cluster import dense_spots
    plan = []
    for s in stops:
        spots = dense_spots(s.photos, k=4) if s.radius_km > highlight_radius_km else dense_spots(s.photos, k=1)
        plan.append((s, spots))
    geocoder.prefetch_landmarks([(la, lo) for _, sp in plan for la, lo, _, _ in sp] +
                                [(s.anchor_lat, s.anchor_lon) for s in stops])
    for s, spots in plan:
        pts = _pts(s.photos)
        cands, seen, complete = [], set(), True
        for la, lo in [(s.anchor_lat, s.anchor_lon)] + [(la, lo) for la, lo, _, _ in spots]:
            cs, ok = geocoder.candidates(la, lo)
            complete &= ok
            for c in cs:
                k = (c["local"], c["feature"], round(c["lat"], 3), round(c["lon"], 3))
                if k not in seen:
                    seen.add(k)
                    cands.append(c)
        label, best = compose_name(cands, pts, (s.anchor_lat, s.anchor_lon), geocoder.english_name)
        before = getattr(geocoder, "misses", 0)
        pl = geocoder.place(s.anchor_lat, s.anchor_lon)
        complete &= getattr(geocoder, "misses", 0) == before
        s.locality = ", ".join(x for x in (pl["area"], pl["locality"]) if x)
        s.region, s.address = pl["region"], pl["address"]
        s.name_feature = best["feature"] if best else ""
        if best:
            s.name, s.name_status = label, "landmark"
            if best["kind"].split("=")[-1] in LODGING and s.kind != "pass-through":
                s.name += " (lodging)"
        else:
            road = pl["road"] if good_road_name(pl["road"]) and s.kind != "pass-through" else ""
            s.name = ", ".join(x for x in (road, pl["locality"] or pl["area"]) if x) \
                or ", ".join(x for x in (pl["area"], pl["locality"]) if x) or "Unnamed place"
            s.name_status = "fallback" if complete else "pending"
        s.highlights = []
        for la, lo, n, cell in spots[1:]:
            h, _ = choose_name(cands, _pts(cell), min_frac=0.2, anchor=(la, lo))
            hn = geocoder.english_name(h) if h else ""
            if hn and hn not in s.name and hn not in s.highlights:
                s.highlights.append(hn)
        flag = "  [name pending: landmark lookup failed]" if s.name_status == "pending" else ""
        log(f"  stop {s.id:>2}: {s.name} — {s.locality}" +
            (f"  (also: {'; '.join(s.highlights)})" if s.highlights else "") + flag)
