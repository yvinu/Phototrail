"""phototrail command line.

    phototrail run FOLDER [FOLDER ...] --out DIR [options]
    phototrail devices FOLDER [FOLDER ...]
"""
from __future__ import annotations

import argparse
import functools
import os
import sys
import time

from . import __version__
from .cluster import TripClock, build_stops
from .extract import MetaCache, discover, read_metadata
from .gapfill import (fill_cross_device, fill_from_stops, fill_from_track, fill_interpolate, load_gpx,
                      share_duplicate_locations)
from .models import fmt_offset
from .normalize import apply_clocks, build_photos, device_report, mark_duplicates, parse_offset, parse_shift
from .render import (make_thumbs, total_km, write_distinct_csv, write_gpx, write_html, write_markdown,
                     write_photos_csv, write_stops_csv)


def _kv(items, parser):
    out = {}
    for it in items or []:
        if "=" not in it:
            raise SystemExit(f"expected DEVICE=VALUE, got {it!r}")
        k, v = it.rsplit("=", 1)
        out[k.strip()] = parser(v.strip())
    return out


def _load(args, log):
    files = discover(args.folders, include_video=args.video)
    if not files:
        raise SystemExit("no supported image files found")
    log(f"Found {len(files)} files in {len(args.folders)} folder(s)")
    os.makedirs(args.out, exist_ok=True)
    cache = None if args.no_cache else MetaCache(os.path.join(args.out, ".phototrail-cache.db"))
    t0 = time.time()
    meta = read_metadata([p for _, p in files], cache, log=log, every=args.progress_every)
    log(f"Metadata ready in {time.time() - t0:.1f}s")
    photos = build_photos(meta, {p: r for r, p in files})
    apply_clocks(photos, _kv(args.offset, parse_offset), _kv(args.shift, parse_shift),
                 parse_offset(args.default_offset) if args.default_offset else None)
    return photos


def _print_devices(photos, log):
    log("\nDevices")
    for r in device_report(photos):
        offs = ", ".join(f"{fmt_offset(o)} {src}×{n}" for (src, o), n in r["offsets"].most_common())
        span = f"{r['first']:%Y-%m-%d %H:%M}Z → {r['last']:%Y-%m-%d %H:%M}Z" if r["first"] else "no dates"
        log(f"  {r['device']:<22} {r['photos']:>5} photos  {r['with_gps']:>5} GPS   {span}   offsets: {offs}"
            + (f"   ⚠ {r['warning']}" if r["warning"] else ""))
    log("")


def cmd_devices(args):
    args.out = args.out or os.path.join(os.getcwd(), "phototrail-out")
    photos = _load(args, functools.partial(print, flush=True))
    _print_devices(photos, print)


def cmd_run(args):
    log = functools.partial(print, flush=True)
    photos = _load(args, log)
    _print_devices(photos, log)
    ndup = mark_duplicates(photos)
    uniq = [p for p in photos if p.dup_of is None]
    undated = sum(1 for p in uniq if p.t_utc is None)
    log(f"{len(uniq)} unique shots ({ndup} duplicate copies paired, e.g. HEIC+JPG); {undated} without a date")

    filled = {}
    if not args.no_fill:
        if args.track:
            filled["track"] = fill_from_track(photos, load_gpx(args.track), args.track_window)
        filled["interp"] = fill_interpolate(photos, args.interp_window, args.max_speed)
        filled["xdev"] = fill_cross_device(photos, args.fill_window)

    clock = TripClock(photos)
    stops = build_stops(photos, clock, args.dist_km, args.gap_min, args.hop_km, args.hop_min)
    log(f"{len(stops)} stops (spread {args.dist_km} km, gap {args.gap_min} min, "
        f"move {args.hop_km} km after {args.hop_min} min)")

    if args.geocode:
        from .geocode import Geocoder, name_stops
        log("Reverse geocoding (OpenStreetMap; only coordinates are sent; results cached)")
        g = Geocoder(lang=args.lang, verbose=log, interval=args.lookup_interval, patient=args.retry_landmarks,
                     overpass_urls=args.overpass_url)
        log(f"  landmark servers: {', '.join(u.split('/')[2] for u in g.mirrors)}")
        name_stops(stops, g, log=log)
        log(f"  {g.calls} network requests")
    else:
        for s in stops:
            s.name = f"Stop {s.id} ({s.lat:.4f}, {s.lon:.4f})"

    if not args.no_fill and not args.no_stop_fill:
        filled["stop"] = fill_from_stops(photos, stops)
    share_duplicate_locations(photos)

    gps = sum(1 for p in uniq if p.has_gps)
    located = sum(1 for p in uniq if p.has_loc)
    for k, v in filled.items():
        log(f"  gap-fill {k:<7} {v:>5} photos")
    stats = dict(photos=len(uniq), devices=len({p.device for p in uniq}), gps=gps, located=located,
                 filled=located - gps, unlocated=len(uniq) - located, duplicates=ndup, km=total_km(stops))
    log(f"Located {located}/{len(uniq)} shots ({gps} own GPS, {located - gps} filled, {len(uniq) - located} still unknown)")

    if not args.no_thumbs:
        make_thumbs(stops, per_stop=args.thumbs, log=log)

    title = args.title or "Trip itinerary"
    o = args.out
    # keep trip reports out of git whatever the folder is called (they hold personal locations)
    gi = os.path.join(o, ".gitignore")
    if not os.path.exists(gi):
        open(gi, "w").write("# phototrail report: personal location data\n*\n")
    write_photos_csv(os.path.join(o, "photos.csv"), photos, clock)
    nd = write_distinct_csv(os.path.join(o, "distinct_locations.csv"), photos, clock)
    write_stops_csv(os.path.join(o, "stops.csv"), stops, clock)
    write_markdown(os.path.join(o, "itinerary.md"), stops, photos, clock, title, stats)
    write_gpx(os.path.join(o, "route.gpx"), stops, clock)
    write_html(os.path.join(o, "trip.html"), stops, photos, clock, title, stats)
    log(f"\nWrote to {o}: trip.html, itinerary.md, stops.csv, distinct_locations.csv ({nd} rows), photos.csv, route.gpx")
    pending = [s for s in stops if s.name_status == "pending"]
    if pending:
        log(f"\n⚠ {len(pending)} stop(s) have provisional names because landmark data could not be fetched: "
            + ", ".join(str(s.id) for s in pending))
        log("  Re-run the same command later (only missing lookups are fetched), or add --retry-landmarks "
            "to wait and retry busy servers.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="phototrail", description="Build a trip itinerary from photo GPS metadata.")
    ap.add_argument("--version", action="version", version=f"phototrail {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("folders", nargs="+", help="folders to scan (recursively)")
        p.add_argument("--out", "-o", help="output folder")
        p.add_argument("--video", action="store_true", help="include .mov/.mp4 files")
        p.add_argument("--offset", action="append", metavar="DEVICE=+HH:MM",
                       help="device's clock showed local time of this UTC offset (replaces the recorded offset)")
        p.add_argument("--shift", action="append", metavar="DEVICE=±XhYm",
                       help="device's clock was wrong by this much; added after conversion to UTC")
        p.add_argument("--default-offset", metavar="+HH:MM", help="offset for photos with none (default: from phones)")
        p.add_argument("--no-cache", action="store_true", help="re-read all metadata")
        p.add_argument("--progress-every", type=int, default=100, metavar="N",
                       help="report scan progress every N files (default 100)")

    r = sub.add_parser("run", help="scan folders and write the itinerary")
    common(r)
    r.add_argument("--title", help="title for the itinerary")
    r.add_argument("--geocode", action="store_true", help="name stops via OpenStreetMap (sends coordinates online)")
    r.add_argument("--lang", default="en", help="language for place names (default en)")
    r.add_argument("--dist-km", type=float, default=0.75,
                   help="max distance of a photo from the stop's median point (default 0.75)")
    r.add_argument("--gap-min", type=float, default=90, help="idle minutes that start a new stop (default 90)")
    r.add_argument("--hop-km", type=float, default=0.4,
                   help="a move this far from the previous photo ... (default 0.4)")
    r.add_argument("--hop-min", type=float, default=20, help="... after this many minutes starts a new stop (default 20)")
    r.add_argument("--lookup-interval", type=float, default=3.0,
                   help="seconds between online lookup requests (default 3)")
    r.add_argument("--overpass-url", action="append", metavar="URL",
                   help="Overpass API endpoint(s) to use instead of the public ones, tried in order "
                        "(also: PHOTOTRAIL_OVERPASS env var, comma-separated)")
    r.add_argument("--retry-landmarks", action="store_true",
                   help="be patient with busy landmark servers: retry each request up to 3 rounds, 30 s apart")
    r.add_argument("--no-fill", action="store_true", help="do not infer locations for photos without GPS")
    r.add_argument("--no-stop-fill", action="store_true", help="skip the stop-time-window fill strategy")
    r.add_argument("--track", action="append", metavar="GPX", help="GPX track(s) to place untagged photos")
    r.add_argument("--track-window", type=float, default=10, help="minutes from a track point (default 10)")
    r.add_argument("--interp-window", type=float, default=30, help="minutes to a device's own fix (default 30)")
    r.add_argument("--fill-window", type=float, default=20, help="minutes to another device's fix (default 20)")
    r.add_argument("--max-speed", type=float, default=150, help="km/h above which interpolation is refused")
    r.add_argument("--no-thumbs", action="store_true", help="do not embed thumbnails in trip.html")
    r.add_argument("--thumbs", type=int, default=4, help="thumbnails per stop (default 4)")
    r.set_defaults(func=cmd_run)

    d = sub.add_parser("devices", help="list devices and clock offsets only")
    common(d)
    d.set_defaults(func=cmd_devices)

    args = ap.parse_args(argv)
    if args.cmd == "run" and not args.out:
        ap.error("run needs --out")
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
