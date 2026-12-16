"""Reverse geocoding (opt-in, online) with a persistent cache.

* Nominatim gives the address and the object at the spot where the photos were taken.
* Overpass lists named landmarks nearby, with their outlines' bounding boxes.
* Wikidata supplies English labels for landmarks that have no English name in OpenStreetMap.

A stop is named after the landmark that actually contains its photos (photo support),
not merely the most important landmark nearby. Only coordinates and Wikidata ids are sent.
Requests are spaced >= 1.1 s apart and cached in ~/.cache/phototrail/geocache.db.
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

from .geo import haversine_km
from .translit import has_greek, to_english

UA = "phototrail/0.1 (offline-first photo itinerary tool)"
NOMINATIM = "https://nominatim.openstreetmap.org/reverse"
WIKIDATA = "https://www.wikidata.org/w/api.php"
OVERPASS_MIRRORS = ["https://overpass-api.de/api/interpreter",
                    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
                    "https://overpass.kumi.systems/api/interpreter"]

# landmark preference: higher is better
PRIORITY = {
    ("historic", "archaeological_site"): 10, ("historic", "monastery"): 10, ("amenity", "monastery"): 10,
    ("historic", "castle"): 9, ("historic", "city_gate"): 8, ("tourism", "museum"): 9,
    ("historic", "monument"): 8, ("historic", "ruins"): 6, ("tourism", "attraction"): 7,
    ("tourism", "viewpoint"): 7, ("amenity", "theatre"): 7, ("historic", "theatre"): 8,
    ("amenity", "place_of_worship"): 6, ("historic", "memorial"): 3, ("leisure", "park"): 5,
    ("natural", "beach"): 7, ("natural", "peak"): 7, ("place", "square"): 5,
    ("tourism", "hotel"): 4, ("tourism", "apartment"): 4, ("tourism", "guest_house"): 4,
    ("tourism", "hostel"): 4, ("tourism", "camp_site"): 4,
    ("building", "monastery"): 10, ("building", "cathedral"): 7,
}
LODGING = {"hotel", "apartment", "guest_house", "hostel", "camp_site"}

POINT_RADIUS_M = 80      # a photo "belongs" to a point landmark within this distance
OUTLINE_PAD_M = 40       # ... or inside a landmark's outline, padded by this much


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


def photo_support(cand: dict, pts: list[tuple[float, float]]) -> int:
    """How many photo positions fall inside the landmark (outline + pad, or radius around a point)."""
    bb = cand.get("bbox")
    n = 0
    if bb:
        minlat, minlon, maxlat, maxlon = bb
        dlat = OUTLINE_PAD_M / 111_320
        dlon = OUTLINE_PAD_M / (111_320 * max(0.2, math.cos(math.radians((minlat + maxlat) / 2))))
        tiny = haversine_km(minlat, minlon, maxlat, maxlon) * 1000 < POINT_RADIUS_M
        if not tiny:
            for la, lo in pts:
                if minlat - dlat <= la <= maxlat + dlat and minlon - dlon <= lo <= maxlon + dlon:
                    n += 1
            return n
    for la, lo in pts:
        if haversine_km(la, lo, cand["lat"], cand["lon"]) * 1000 <= POINT_RADIUS_M:
            n += 1
    return n


def choose_name(cands: list[dict], pts: list[tuple[float, float]], min_frac: float = 0.05,
                anchor: tuple[float, float] | None = None, near_m: float = 250, near_min_priority: int = 8):
    """Pick the landmark that contains the photos.

    Tier 1 - containment: score = priority + 10 * share_of_photos_inside. A landmark must hold
    at least one photo and min_frac of them, so a famous place next door never wins over where
    you actually were (e.g. your apartment beats a museum 100 m away).
    Tier 2 - viewpoint: if no landmark contains the photos (shots of a monastery from the road),
    take the most important landmark (priority >= near_min_priority) within near_m of the anchor.
    Returns (candidate, share) or (None, 0).
    """
    if not pts:
        return None, 0.0
    best, share = _contain(cands, pts, min_frac)
    if best or anchor is None:
        return best, share
    near = [(c["priority"] - edge_distance_m(c, *anchor) / 50, c) for c in cands
            if c["priority"] >= near_min_priority and edge_distance_m(c, *anchor) <= near_m]
    if near:
        return max(near, key=lambda x: x[0])[1], 0.0
    return None, 0.0


def _contain(cands, pts, min_frac):
    best, best_score, best_share = None, -1e9, 0.0
    for c in cands:
        n = photo_support(c, pts)
        share = n / len(pts)
        if n == 0 or share < min_frac:
            continue
        score = c["priority"] + 10 * share
        if score > best_score:
            best, best_score, best_share = c, score, share
    return best, best_share


_PREFIX = ("Municipal Unit of ", "Municipality of ", "Community of ", "Regional Unit of ",
           "Δημοτική Ενότητα ", "Κοινότητα ", "Δήμος ", "Περιφερειακή Ενότητα ")


def clean_place(x: str) -> str:
    x = (x or "").strip()
    for p in _PREFIX:
        if x.startswith(p):
            x = x[len(p):]
    for suf in (" Municipal Unit", " Municipality", " Regional Unit"):
        if x.endswith(suf):
            x = x[: -len(suf)]
    return to_english(x)


# ---------------------------------------------------------------- network + cache
class Geocoder:
    def __init__(self, cache_path: str | None = None, lang: str = "en", verbose=print):
        cache_path = cache_path or os.path.expanduser("~/.cache/phototrail/geocache.db")
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        self.db = sqlite3.connect(cache_path)
        self.db.execute("CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, json TEXT)")
        self.lang = lang
        self._last = 0.0
        self.calls = 0
        self.log = verbose
        self.overpass_fails = {u: 0 for u in OVERPASS_MIRRORS}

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

    def _http(self, url, data=None, timeout=40, attempts=4):
        for attempt in range(attempts):
            wait = 1.1 - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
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
    def _clauses(lat, lon, r):
        at = f"(around:{r},{lat:.5f},{lon:.5f})"
        return (f'nwr{at}[name][historic];nwr{at}[name][tourism~"museum|attraction|viewpoint|hotel|apartment|guest_house|hostel"];'
                f'nwr{at}[name][amenity~"monastery|place_of_worship|theatre"];nwr{at}[name][natural~"beach|peak"];'
                f'nwr{at}[name][place=square];nwr{at}[name][building~"^(monastery|cathedral)$"];')

    def _overpass(self, query):
        body = urllib.parse.urlencode({"data": query}).encode()
        for u in OVERPASS_MIRRORS:            # a mirror that failed 2x in this run is skipped
            if self.overpass_fails[u] >= 2:
                continue
            r = self._http(u, body, timeout=90, attempts=1)
            if r is not None and "elements" in r:
                return r
            self.overpass_fails[u] += 1
        return None

    @staticmethod
    def _lkey(lat, lon, r):
        return f"ovp3:{r}:{lat:.4f},{lon:.4f}"

    def prefetch_landmarks(self, points, radius_m=300, chunk=8):
        """One Overpass request for many points (kind to busy servers); fills the per-point cache."""
        todo = list(dict.fromkeys((round(la, 4), round(lo, 4)) for la, lo in points
                                  if self._get(self._lkey(la, lo, radius_m)) is None))
        for i in range(0, len(todo), chunk):
            part = todo[i:i + chunk]
            q = "[out:json][timeout:60];(" + "".join(self._clauses(la, lo, radius_m) for la, lo in part) + ");out center bb tags;"
            data = self._overpass(q)
            if data is None:
                self.log(f"  landmark lookup unavailable for {len(part)} spots (Overpass busy); re-run later to fill in")
                continue
            els = data.get("elements", [])
            for la, lo in part:
                sub = [e for e in els if _near(e, la, lo, radius_m + 30)]
                self._put(self._lkey(la, lo, radius_m), {"elements": sub})

    def landmarks_raw(self, lat, lon, radius_m=300):
        q = "[out:json][timeout:30];(" + self._clauses(lat, lon, radius_m) + ");out center bb tags;"
        return (self._cached(self._lkey(round(lat, 4), round(lon, 4), radius_m), lambda: self._overpass(q)) or {}).get("elements", [])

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
    def candidates(self, lat, lon, radius_m=300):
        cands = []
        for e in self.landmarks_raw(lat, lon, radius_m):
            c = _center(e)
            t = e.get("tags", {})
            pr, kind = _priority(t)
            if pr <= 0 or not t.get("name") or not c:
                continue
            b = e.get("bounds")
            cands.append(dict(name=_english(t, self.lang), local=t.get("name", ""), wikidata=t.get("wikidata"),
                              priority=pr, kind=kind, lat=c[0], lon=c[1],
                              bbox=(b["minlat"], b["minlon"], b["maxlat"], b["maxlon"]) if b else None))
        r = self.reverse(lat, lon)
        if r.get("name"):
            pr = PRIORITY.get((r.get("category"), r.get("type")), 0)
            if pr > 0:
                nd = r.get("namedetails") or {}
                bb = r.get("boundingbox")
                cands.append(dict(name=_english(nd, self.lang) or r["name"], local=nd.get("name", r["name"]),
                                  wikidata=(r.get("extratags") or {}).get("wikidata"), priority=pr,
                                  kind=f"{r.get('category')}={r.get('type')}", lat=float(r["lat"]), lon=float(r["lon"]),
                                  bbox=(float(bb[0]), float(bb[2]), float(bb[1]), float(bb[3])) if bb else None))
        return cands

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
        """Area / locality / region / address around a point, in English where possible."""
        r = self.reverse(lat, lon)
        a = r.get("address", {}) if r else {}
        r14 = self.reverse(lat, lon, zoom=14)
        a14 = r14.get("address", {}) if r14 else {}
        locality = clean_place(a.get("village") or a.get("town") or a.get("city") or a14.get("village")
                               or a14.get("town") or a14.get("city") or a.get("municipality") or "")
        area = clean_place(a.get("suburb") or a.get("neighbourhood") or a.get("quarter") or "")
        if area == locality:
            area = ""
        return dict(area=area, locality=locality, region=clean_place(a.get("state") or a.get("state_district") or ""),
                    address=(r or {}).get("display_name", ""))


def _center(e):
    """Overpass gives nodes lat/lon, and ways/relations a centre and/or bounds."""
    c = e.get("center") or (e if "lat" in e else None)
    if c:
        return c["lat"], c["lon"]
    b = e.get("bounds")
    if b:
        return (b["minlat"] + b["maxlat"]) / 2, (b["minlon"] + b["maxlon"]) / 2
    return None


def edge_distance_m(cand, lat, lon):
    """Distance from a point to a landmark's outline (0 if inside), or to its centre."""
    bb = cand.get("bbox")
    if bb:
        cla = min(max(lat, bb[0]), bb[2])
        clo = min(max(lon, bb[1]), bb[3])
        return haversine_km(lat, lon, cla, clo) * 1000
    return haversine_km(lat, lon, cand["lat"], cand["lon"]) * 1000


def _near(e, lat, lon, radius_m):
    b = e.get("bounds")
    if b:
        cla = min(max(lat, b["minlat"]), b["maxlat"])
        clo = min(max(lon, b["minlon"]), b["maxlon"])
        if haversine_km(lat, lon, cla, clo) * 1000 <= radius_m:
            return True
    c = _center(e)
    return bool(c) and haversine_km(lat, lon, c[0], c[1]) * 1000 <= radius_m


# ---------------------------------------------------------------- stop naming
def _pts(photos):
    gps = [(p.lat, p.lon) for p in photos if p.has_gps]
    return gps or [(p.lat, p.lon) for p in photos if p.has_loc]


def name_stops(stops, geocoder: Geocoder, highlight_radius_km: float = 0.6, log=print):
    from .cluster import dense_spots
    plan = []
    for s in stops:
        spots = dense_spots(s.photos, k=4) if s.radius_km > highlight_radius_km else dense_spots(s.photos, k=1)
        plan.append((s, spots))
    geocoder.prefetch_landmarks([(la, lo) for _, sp in plan for la, lo, _, _ in sp] +
                                [(s.anchor_lat, s.anchor_lon) for s in stops])
    for s, spots in plan:
        pts = _pts(s.photos)
        # candidates from the anchor and every dense spot, judged against all of the stop's photos
        cands, seen = [], set()
        for la, lo in [(s.anchor_lat, s.anchor_lon)] + [(la, lo) for la, lo, _, _ in spots]:
            for c in geocoder.candidates(la, lo):
                k = (c["local"], round(c["lat"], 3), round(c["lon"], 3))
                if k not in seen:
                    seen.add(k)
                    cands.append(c)
        best, share = choose_name(cands, pts, anchor=(s.anchor_lat, s.anchor_lon))
        pl = geocoder.place(s.anchor_lat, s.anchor_lon)
        s.locality = ", ".join(x for x in (pl["area"], pl["locality"]) if x)
        s.region, s.address = pl["region"], pl["address"]
        if best:
            s.name = geocoder.english_name(best)
            if best["kind"].split("=")[-1] in LODGING and s.kind != "pass-through":
                s.name += " (lodging)"
        else:
            s.name = ", ".join(x for x in (pl["area"], pl["locality"]) if x) or "Unnamed place"
        # highlights: what each other dense spot was, by its own photos
        s.highlights = []
        for la, lo, n, cell in spots[1:]:
            h, _ = choose_name(cands, _pts(cell), min_frac=0.2, anchor=(la, lo))
            hn = geocoder.english_name(h) if h else ""
            if hn and hn != s.name and hn not in s.highlights:
                s.highlights.append(hn)
        log(f"  stop {s.id:>2}: {s.name} — {s.locality}" + (f"  (also: {'; '.join(s.highlights)})" if s.highlights else ""))
