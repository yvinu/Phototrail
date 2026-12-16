# Phototrail v0.1

Turns folders of photos (phones, DSLRs, mirrorless cameras, glasses, screenshots) into a trip itinerary. It writes a map-and-timeline web page, a Markdown itinerary, and CSV and GPX files.

## Requirements
- Python 3.9 or later. Only the standard library is used.
- `exiftool` on your PATH. On macOS: `brew install exiftool`.
- Thumbnails use `sips` on macOS, or Pillow (`pip install Pillow`) for JPGs elsewhere.

## Usage
```bash
python3 -m phototrail run ~/Pictures/Trip/day1 ~/Pictures/Trip/day2 --out trip-out --geocode --title "My trip"
```
```bash
python3 -m phototrail devices ~/Pictures/Trip/day1
```
To install the `phototrail` command:
```bash
pip install -e .
```

### Outputs (in `--out`)
| File | Contents |
|---|---|
| `trip.html` | Interactive route map, itinerary cards with thumbnails, and a day timeline, all linked. The data is embedded in the file; the map tiles and Leaflet load from the internet. |
| `itinerary.md` | The itinerary table and route summary |
| `stops.csv` | One row per stop: type (visit, pass-through or overnight), name, time window, centroid, radius, photo counts, devices |
| `distinct_locations.csv` | Distinct EXIF GPS points, rounded to about 11 m and to the minute |
| `photos.csv` | Every file: device, local time and UTC, camera clock and offset, location, location source, confidence, reason, stop, duplicate-of |
| `route.gpx` | Stops as waypoints and the route as a track |

## Pipeline
1. **Discover:** walks the folders recursively. `--video` also includes MOV and MP4 files.
2. **Extract:** reads the files with ExifTool in batches. Results are cached in `OUT/.phototrail-cache.db`, so a re-run only reads new or changed files.
3. **Normalize:**
   - Converts every photo's time to UTC using its recorded offset.
   - Photos with no offset get the offset of the nearest-in-time phone photo, since phones follow the local time zone.
   - `--offset "Canon EOS R7=+03:00"` overrides a device's offset.
   - `--shift "Canon EOS R7=-2m"` corrects a device clock that was simply wrong.
   - The `devices` command shows each device's offsets and warns when a device's clock disagrees with its own GPS time.
4. **Duplicates:** shots from the same device with the same file name and the same capture second (HEIC + JPG, RAW + JPG) count once. They share a location.
5. **Gap-fill** (on by default; turn off with `--no-fill`). Every filled photo records its source, confidence and reason. Strategies, in order:
   1. `track`: a GPX track passed with `--track`
   2. `interp`: interpolation between the same device's own GPS fixes (`--interp-window`, `--max-speed`)
   3. `xdev`: the nearest GPS fix from any device (`--fill-window`)
   4. `stop`: the photo was taken during a stop's time window (`--no-stop-fill` to skip)
6. **Cluster:**
   - A new stop starts when a photo is more than `--dist-km` (default 1.5) from the current stop, or more than `--gap-min` (default 90) minutes after the previous photo.
   - Consecutive stops at the same place on the same day are merged, and so are evening-plus-next-morning stops at the same place.
   - Each stop is classed as *visit*, *pass-through* (fewer than 3 photos in under 10 minutes) or *overnight*.
7. **Geocode** (`--geocode`, opt-in): OpenStreetMap Nominatim for the address, Overpass for the nearest named landmark.
   - Only coordinates are sent.
   - Requests are spaced at least 1.1 s apart, and Overpass falls back to mirror servers when one fails.
   - Results are cached in `~/.cache/phototrail/geocache.db`.
   - **Stop names follow where the photos were taken.** A stop is named after the landmark whose outline (or 80 m radius) contains the most of its photos. Score: priority + 10 × share of photos inside, and the landmark must contain at least 5% of the photos. So your apartment beats a famous museum 100 m away.
   - If no landmark contains the photos (shots of a monastery from the road), the most important landmark within 250 m is used. Otherwise the name falls back to "neighbourhood, town".
   - Large stops also list up to three highlight places, judged by the photos at each spot.
   - **English names:** the OSM `name:en` or `int_name` tag first, then the English label from Wikidata (only the ID is sent), then Greek transliteration (ELOT 743 style) with a glossary for common landmark words (Θέατρο Αρχαίας Νικόπολης → "Ancient Theatre of Nikopolis"). Other scripts are left as they are.
8. **Render:** writes the files listed above.

## Tests
```bash
python3 -m pytest -q tests
```
