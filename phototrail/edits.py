"""Manual itinerary edits that survive re-clustering.

Edits refer to photos (by path), never to stop numbers, because stop numbers change whenever the
clustering settings change. Each edit is a dict:

    {"op": "split",  "at": PATH}            the stop holding PATH is cut so PATH starts a new stop
    {"op": "merge",  "a": PATH, "b": PATH}  the stops holding A and B, and any between, become one
    {"op": "rename", "photo": PATH, "name": TEXT}   the stop holding PATH gets this name

Edits whose photos are no longer in any stop are skipped (reported as "stale").
"""
from __future__ import annotations


def _index(groups):
    return {p.path: gi for gi, g in enumerate(groups) for p in g}


def apply_group_edits(groups: list[list], edits: list[dict]) -> list[list]:
    """Apply split and merge edits, in the order they were made."""
    groups = [sorted(g, key=lambda p: p.t_utc) for g in groups]
    for e in edits:
        idx = _index(groups)
        if e.get("op") == "split":
            gi = idx.get(e.get("at"))
            if gi is None:
                continue
            g = groups[gi]
            k = next(i for i, p in enumerate(g) if p.path == e["at"])
            if 0 < k < len(g):
                groups[gi:gi + 1] = [g[:k], g[k:]]
        elif e.get("op") == "merge":
            a, b = idx.get(e.get("a")), idx.get(e.get("b"))
            if a is None or b is None or a == b:
                continue
            lo, hi = min(a, b), max(a, b)
            merged = sorted((p for g in groups[lo:hi + 1] for p in g), key=lambda p: p.t_utc)
            groups[lo:hi + 1] = [merged]
    return groups


def apply_renames(stops, edits: list[dict]) -> None:
    """Later renames win. A rename sets name_status to "manual"."""
    where = {p.path: s for s in stops for p in s.photos}
    for e in edits:
        if e.get("op") == "rename" and e.get("photo") in where:
            s = where[e["photo"]]
            s.name, s.name_status = e["name"], "manual"


def stale_edits(stops, edits: list[dict]) -> list[dict]:
    paths = {p.path for s in stops for p in s.photos}
    need = {"split": ("at",), "merge": ("a", "b"), "rename": ("photo",)}
    return [e for e in edits if any(e.get(k) not in paths for k in need.get(e.get("op"), ()))]
