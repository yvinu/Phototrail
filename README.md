# Phototrail v0.3

Turns folders of photos (phones, DSLRs, mirrorless cameras, glasses, screenshots) into a trip itinerary. It writes a map-and-timeline web page, a Markdown itinerary, and CSV and GPX files.

## Requirements
- Python 3.9 or later. Only the standard library is used.
- `exiftool` on your PATH. On macOS: `brew install exiftool`.
- Thumbnails use `sips` on macOS, or Pillow (`pip install Pillow`) for JPGs elsewhere.

## The app (v1 preview)

A step-by-step app that runs on your Mac and opens in your browser. It walks through the same pipeline as the command line, and lets you check and correct each step:

| Step | What you do |
|---|---|
| 1. Sources | Name the trip; add folders (**Add folder…** opens the macOS folder picker); choose whether to use online place names and map tiles |
| 2. Scan | Read the photos' metadata, with live progress. Re-scans only read new or changed files |
| 3. Devices & clocks | See every camera and phone on one timeline. Fix a wrong clock with a time-zone offset or a shift, and preview the effect before saving |
| 4. Fill gaps | Choose how photos without GPS are placed, and untick any proposal you don't trust |
| 5. Itinerary | Linked map, day timeline and stop list. Adjust the grouping sliders; rename, merge and split stops; look up place names. Every change can be undone |
| 6. Export | Write the trip page, Markdown, CSVs and GPX to a folder |

Build the interface once (needs Node.js), then start the app:

```bash
npm --prefix ui install
npm --prefix ui run build
python3 -m phototrail app
```

- Projects are saved as `~/Documents/Phototrail/NAME.phototrail` (one SQLite file: folders, metadata, settings and your edits). Set `PHOTOTRAIL_PROJECTS` to use another folder. Project files contain your locations; `.gitignore` excludes them.
- Your changes to stops are stored against photos, not stop numbers, so they survive regrouping. A change whose photos are no longer in any stop is marked "no longer applies".
- After a scan, the app works from the saved metadata, so you can review a trip with the drive unplugged (only thumbnails need the originals).
- The app listens only on 127.0.0.1. It rejects requests addressed to any other host name, and API calls without its own header, so other web sites can't use it.
- macOS may ask whether Terminal (or Python) may access files on a removable volume the first time you scan an external drive.
- For interface development, run `npm --prefix ui run dev` alongside `python3 -m phototrail app --no-browser`; Vite forwards `/api` to the app.

## Usage
```bash
python3 -m phototrail run ~/Pictures/Trip/day1 ~/Pictures/Trip/day2 --out reports/my-trip --geocode --title "My trip"
```
```bash
python3 -m phototrail devices ~/Pictures/Trip/day1
```
To install the `phototrail` command:
```bash
pip install -e .
```

### Outputs (in `--out`)
Reports contain personal location data. Each report folder gets its own `.gitignore` (`*`), so it is never committed whatever it is called. `reports/` is also ignored.

| File | Contents |
|---|---|
| `trip.html` | Interactive route map, itinerary cards with thumbnails, and a day timeline, all linked. The data is embedded in the file; the map tiles and Leaflet load from the internet. |
| `itinerary.md` | The itinerary table and route summary |
| `stops.csv` | One row per stop: type (visit, pass-through or overnight), name, name status (`landmark`, `fallback` or `pending`), time window, position, radius, photo counts, devices |
| `distinct_locations.csv` | Distinct EXIF GPS points, rounded to about 11 m and to the minute |
| `photos.csv` | Every file: device, local time and UTC, camera clock and offset, location, location source, confidence, reason, stop, duplicate-of |
| `route.gpx` | Stops as waypoints and the route as a track |

## Pipeline
1. **Discover:** walks the folders recursively. `--video` also includes MOV and MP4 files.
2. **Extract:** reads the files with ExifTool in batches. Results are cached in `OUT/.phototrail-cache.db`, so a re-run only reads new or changed files.
   - Progress is reported every 100 files (`--progress-every N`), with percentage, elapsed time and estimated time left. A re-run first says how many files are cached and how many are new.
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
   - A new stop starts when a photo is:
     - more than `--dist-km` (default 0.75) from the current stop's median point, or
     - more than `--gap-min` (default 90) minutes after the previous photo, or
     - more than `--hop-km` (default 0.4) from the previous photo **and** more than `--hop-min` (default 20) minutes after it. This is a move, not a walk around the same place.
   - A stop's position is the medoid of its GPS photos (always a real photo location), so a few outliers can't pull the pin into a side street.
   - Consecutive stops at the same place on the same day are merged, and so are evening-plus-next-morning stops at the same place.
   - Each stop is classed as *visit*, *pass-through* (fewer than 3 photos in under 10 minutes) or *overnight*.
7. **Geocode** (`--geocode`, opt-in): OpenStreetMap Nominatim for the address; Overpass for nearby landmarks and for promenades, parks and squares.
   - Only coordinates (and Wikidata IDs) are sent.
   - Requests are spaced `--lookup-interval` seconds apart (default **3 s**).
   - Overpass servers are tried in order: maps.mail.ru, then overpass-api.de. A server that returns an HTML error page instead of data is skipped for the rest of the run. Use your own server(s) with `--overpass-url URL` (repeatable) or `PHOTOTRAIL_OVERPASS=url1,url2`.
   - Requests are kept small: two spots per request. Landmarks and street/park shapes are fetched separately, so one failing doesn't lose the other. Only walkable streets are fetched.
   - Results are cached in `~/.cache/phototrail/geocache.db`. Failed or truncated (timed-out) responses are never cached, so a re-run fetches only what's missing. `--retry-landmarks` retries busy servers up to 3 rounds, 30 s apart.
   - **Stop names follow where the photos were taken.** Candidates are:
     - landmarks (outline, or 80 m around a point)
     - promenades and pedestrian streets (photos within 30 m of the street). The OSM segments that share a name are merged, and only streets with a walkable part count, never ordinary roads.
     - parks and squares (photos inside the polygon)
   - Score: priority + 10 × share of photos on the feature; the feature must hold at least 5% of the photos. So your apartment beats a famous museum 100 m away.
   - Features larger than 4 km (routes, districts) are ignored.
   - A landmark on a promenade gives a combined name, e.g. "Triumphal Arch · Passeig de Lluís Companys". So do two landmarks that split the photos between them.
   - If nothing contains the photos (shots of a monastery from the road), the most important landmark within 250 m is used. Otherwise the name falls back to "street, town" (walkable street names only), then "neighbourhood, town".
   - If landmark data couldn't be fetched, the fallback name is marked **name pending** in every output, and the run ends with a list of the affected stops.
   - Large stops also list up to three highlight places, judged by the photos at each spot.
   - **English names:** the OSM `name:en` or `int_name` tag first, then the English label from Wikidata (only the ID is sent), then Greek transliteration (ELOT 743 style) with a glossary for common landmark words (Θέατρο Αρχαίας Νικόπολης → "Ancient Theatre of Nikopolis"). Other scripts are left as they are.
8. **Render:** writes the files listed above. The route line uses short stop names ("Archaeological Site of Olympia" → "Olympia"). It uses the town instead for lodging, for street or area fallback names, and for names that stay long.

## Tests
```bash
python3 -m pytest -q tests
```
