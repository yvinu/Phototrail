import math


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _xy(lat, lon, lat0):
    """Local equirectangular projection in metres (fine over a few km)."""
    return lon * 111_320 * math.cos(math.radians(lat0)), lat * 110_540


def dist_to_polyline_m(lat, lon, line):
    """Shortest distance (m) from a point to a polyline given as [(lat, lon), ...]."""
    if not line:
        return float("inf")
    px, py = _xy(lat, lon, lat)
    best = float("inf")
    pts = [_xy(a, b, lat) for a, b in line]
    if len(pts) == 1:
        return math.hypot(pts[0][0] - px, pts[0][1] - py)
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        t = 0.0 if L == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L))
        best = min(best, math.hypot(ax + t * dx - px, ay + t * dy - py))
    return best


def point_in_polygon(lat, lon, poly):
    """Ray casting; poly is [(lat, lon), ...] (closed or not)."""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        yi, xi = poly[i]
        yj, xj = poly[j]
        if (yi > lat) != (yj > lat):
            x_cross = xi + (lat - yi) * (xj - xi) / ((yj - yi) or 1e-12)
            if lon < x_cross:
                inside = not inside
        j = i
    return inside


def medoid(points):
    """The input point with the smallest total distance to the others (O(n^2), capped sample)."""
    if not points:
        return None
    sample = points if len(points) <= 300 else points[:: max(1, len(points) // 300)]
    return min(sample, key=lambda p: sum(haversine_km(p[0], p[1], q[0], q[1]) for q in sample))
