# PhotoTrail: design and architecture proposal

A desktop app that takes any set of photo folders and produces what we built by hand for the Greece trip:
- a per-photo location table
- a list of distinct locations
- itinerary stops, clustered and named
- an interactive map and timeline of the trip
- an optional step that fills in locations for photos without GPS

---

## 1. Goals and non-goals

**Goals**
- Point it at one or more folders (local disk, external drive or NAS) and get an itinerary in minutes, with no command line.
- Handle mixed sources: phones (HEIC, JPG, ProRAW, MOV/MP4), DSLRs and mirrorless cameras (CR3, NEF, ARW, JPG), smart glasses, drones and screenshots.
- Correct camera clocks that are set to the wrong time zone or drift. (The Canon in this trip was set to UTC−5.)
- Never change originals unless the user explicitly asks to write GPS back into them.
- Work offline by default. Network lookups (place names, map tiles) are opt-in.

**Non-goals (for v1)**
- Photo editing or library management. This is not a Lightroom or Photos replacement.
- Cloud sync and multi-user use.

---

## 2. User workflow (the GUI)

```
┌────────────┐   ┌────────────┐   ┌──────────────┐   ┌──────────────┐   ┌──────────────┐   ┌────────────┐
│ 1. Sources │ → │ 2. Scan    │ → │ 3. Devices & │ → │ 4. Fill gaps │ → │ 5. Itinerary │ → │ 6. Export  │
│ add folders│   │ progress   │   │    clocks    │   │  (optional)  │   │ map+timeline │   │ CSV/MD/HTML│
└────────────┘   └────────────┘   └──────────────┘   └──────────────┘   └──────────────┘   └────────────┘
```

| Screen | What the user does | What the user sees |
|---|---|---|
| **Sources** | Drag in folders, choose recursion and file types, give the project a name ("Greece 2025") | Number of files found per folder and per type |
| **Scan** | Nothing; it runs in the background and can be cancelled | Progress bar; live counts: total, with GPS, without GPS, per device |
| **Devices & clocks** | Check each camera's time-zone or offset correction. The app suggests a fix, e.g. "Canon R7 is set to UTC−5; shift it to UTC+3?" | One swim-lane per device on a shared time axis, so misaligned clocks stand out |
| **Fill gaps** | Choose strategies and thresholds (see §5), then preview and accept or reject | Untagged photos with a proposed location, a confidence badge and the reason ("12 min from iPhone fix") |
| **Itinerary** | Adjust clustering sliders (distance, time gap); merge, split or rename stops; drag a stop's pin | Map, timeline, stop list and photo strip, all linked (see §4) |
| **Export** | Choose outputs | CSV, Markdown, a standalone HTML trip page, GPX/KML, and optionally write GPS into EXIF or XMP sidecars |

A project file (`.phototrail`, a SQLite database) saves every decision, so a re-run on the same folders is incremental and keeps manual edits.

---

## 3. Solution architecture

```
┌──────────────────────────── Desktop shell (Tauri) ─────────────────────────────┐
│  UI: React + TypeScript                                                        │
│   ├─ Wizard screens (Sources → Export)                                         │
│   ├─ Map view (MapLibre GL; offline vector tiles optional)                     │
│   ├─ Timeline view (vis-timeline or a custom D3 swim-lane)                     │
│   └─ Photo grid (thumbnails served by the engine)                              │
│                  ▲  JSON-RPC over localhost / stdio, with progress events      │
└──────────────────┼─────────────────────────────────────────────────────────────┘
                   │
┌──────────────────┴────────── Engine (Python, runs as a sidecar process) ───────┐
│  Pipeline stages, each idempotent and cached by file hash + mtime:             │
│                                                                                │
│  [1] Discover   → walk folders, filter by extension, hash, find duplicates     │
│  [2] Extract    → ExifTool in batch mode (-stay_open): time, offset,           │
│                   GPS, make/model, serial, subsec; video QuickTime GPS         │
│  [3] Normalize  → per-device clock model (offset + drift) → UTC;               │
│                   remove HEIC/JPG pairs and edited copies                      │
│  [4] Gap-fill   → strategy plug-ins (see §5), each returns location+confidence │
│  [5] Cluster    → time-ordered segmentation + ST-DBSCAN; merge/split rules     │
│  [6] Enrich     → reverse geocoding: offline GeoNames first, then optional     │
│                   Nominatim or Photon for POIs, then Overpass for landmarks;   │
│                   results cached                                               │
│  [7] Render     → CSV, Markdown, HTML trip page (Jinja + Leaflet), GPX, KML    │
│  [8] Write-back → optional: XMP sidecars or ExifTool -GPS* with backups        │
│                                                                                │
│  Storage: SQLite project database                                              │
│   photos(id, path, hash, device_id, t_local, t_utc, lat, lon, src, conf)       │
│   devices(id, make, model, serial, tz_offset, drift_s_per_day)                 │
│   stops(id, name, lat, lon, start, end, …), photo_stop(photo_id, stop_id)      │
│   geocache(lat_r, lon_r, provider, json)                                       │
│  Thumbnails: on-disk cache (libvips / pillow-heif)                             │
└────────────────────────────────────────────────────────────────────────────────┘
```

**Why these choices**
- **Python engine:** it reuses the prototype script, has a strong geo and data stack (pandas, scikit-learn, shapely, reverse_geocoder), and can also run headless as a CLI (`phototrail run ~/Pictures/Trip --out report/`).
- **ExifTool:** the only extractor that reliably reads CR3, NEF, ARW, HEIC and MOV, plus maker notes such as the Canon time zone. Running it in batch mode avoids starting a process per file.
- **Tauri rather than Electron:** smaller binary, and it bundles the Python sidecar (PyInstaller) and the exiftool binary. Electron is the fallback if the team prefers it.
- **SQLite:** a single-file project that can be resumed, queried and diffed.
- **Simpler alternative:** for a v0, put a Streamlit or NiceGUI front end over the same engine. It's a quicker path, but you lose the desktop experience.

---

## 4. Graphical trip itinerary

Three linked views. Selecting something in one highlights it in the other two.

1. **Route map:** numbered stop pins sized by photo count, joined by a polyline in time order. Each day's leg is a different colour. Inferred-location photos appear as hollow dots, and an optional heatmap layer shows photo density. Clicking a pin opens that stop's photo strip.
2. **Day timeline:** a Gantt-style strip, one row per day, with blocks for stops and thin lines for travel. Device swim-lanes underneath show who shot what and when.
3. **Itinerary cards:** for each stop, the name, time window, a hero photo (the sharpest or most "liked"), and counts of GPS versus inferred photos.

The **exported HTML trip page** is a single self-contained file (Leaflet with inline data and thumbnails) that can be shared or opened offline. A storyboard mode could later animate the route day by day.

---

## 5. Gap-filling (optional, explainable)

Each untagged photo goes through a set of strategies in order of confidence. Each strategy proposes `(lat, lon, confidence, reason)`, and the user can accept results in bulk above a confidence threshold.

| # | Strategy | How it works | Confidence |
|---|---|---|---|
| 1 | **Same-device interpolation** | Linear interpolation between this device's GPS fixes before and after the photo, if they're within N minutes and the implied speed is plausible | High |
| 2 | **Cross-device time match** | Nearest-in-time fix from any device in the project (what the prototype does, with a 20-minute window) | High at <5 min, medium at <20 min |
| 3 | **Track import** | Match against a GPX or KML track, or a Google Takeout location history (Timeline JSON), if the user provides one | High |
| 4 | **Stop membership** | If the photo falls inside a stop's time window, use that stop's centroid | Medium |
| 5 | **Burst / sequence** | Photos within a burst, or with consecutive file numbers and short gaps, inherit a tagged neighbour's location | Medium |
| 6 | **Visual similarity** *(advanced, opt-in)* | Compare CLIP or DINOv2 embeddings with tagged photos from the same trip, e.g. the same temple from another angle | Low to medium |
| 7 | **Landmark recognition** *(advanced, opt-in, may use a cloud service)* | Recognize a famous landmark and use its coordinates | Medium |
| 8 | **Manual** | Drag photos onto the map, or onto a stop | User-set |

**Safeguards**
- Every filled location stores its source and reason, and the itinerary marks it visually.
- Speed sanity check: reject any fill that implies faster than about 150 km/h by road, unless it's a flight.
- Write-back to files is a separate, explicit step that defaults to XMP sidecars, with a dry-run preview.

---

## 6. Clustering into an itinerary

- **Base algorithm:** time-ordered segmentation (as in the prototype). Start a new stop when the photo is more than D km from the running centroid or more than T minutes after the last one. Defaults are D = 1.5 km and T = 90 minutes, both adjustable with sliders.
- **Refinement:** use ST-DBSCAN to catch revisits, such as coming back to the hotel each evening. Detect overnight stays as the last cluster of the evening plus the first of the next morning at the same place.
- **Classify each stop** as *Visit*, *Pass-through* (fewer than 3 photos and under 10 minutes), *Overnight* or *Transit*. The itinerary hides pass-throughs by default.
- **Naming:** prefer an archaeological site, museum or viewpoint POI within 300 m, then the locality, then the municipality. Let the user rename.

---

## 7. Privacy and reliability
- Everything runs locally. Coordinates leave the machine only if the user turns on online geocoding or map tiles. Lookups are rate-limited (1 request per second for Nominatim) and cached.
- Originals are read-only by default. Any write-back makes backups.
- Scanning a NAS uses incremental hashing, and work resumes where it left off.

---

## 8. Delivery plan

| Phase | Scope | Effort |
|---|---|---|
| **v0 (CLI + HTML)** | Package the prototype as `phototrail` CLI: extract, normalize, gap-fill strategies 1–4, cluster, geocode, export a self-contained HTML map and timeline | ~1 week |
| **v1 (desktop app)** | Tauri UI with the wizard, clock-correction screen, linked map, timeline and stop list, plus manual edits | 3–4 weeks |
| ↳ *v1 status (Dec 2026)* | *Built first as a local web app (`phototrail app`): Python standard-library server plus a React UI, so it can be wrapped in Tauri or Electron later without a rewrite. All six screens work end to end, with a `.phototrail` project file and rename/merge/split edits that survive regrouping. Not yet: dragging a stop's pin, moving photos between stops, per-photo manual placement, native packaging.* | |
| **v1.1** | GPX and Google Timeline import, XMP write-back, offline map tiles | 1–2 weeks |
| **v2** | Visual-similarity and landmark gap-fill, storyboard animation, video support | later |
