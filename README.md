# Trainspotter

[![CI](https://github.com/momonala/trainspotter/actions/workflows/ci.yml/badge.svg)](https://github.com/momonala/trainspotter/actions/workflows/ci.yml)

Flask web app that shows departure boards for nearby Berlin VBB stops, colour-coded by whether you have time to walk there. A second, fixed-station display renders a landscape 2×2 quadrant board for an always-on iPad mini.

---

## Screenshots

![Departure boards](static/img/screenshot.png)

![Grid view for a wall-mounted iPad](static/img/grid.png)

## Module layout

```
trainspotter/
├── src/
│   ├── app.py                  # Flask server, endpoint handlers, threading
│   ├── vbb_api.py              # Station snapshot loading, haversine ranking, VBB departures client
│   ├── utils.py                # Walk time lookup, threshold calc, provenance cleansing, Google Maps cache
│   ├── directions.py           # Bearing math + per-line direction arrow heuristics (S41/S42 ring etc)
│   ├── datamodels.py           # Pydantic models: Station, Departure, Line, Location, Products
│   ├── board.py                # Loads the fixed-station board from VBB, for the display page and the alarms
│   ├── alarms_api.py           # /api/alarms endpoints for the Hub app
│   ├── alarm_store.py          # Alarms and reminders in SQLite (data/alarms.db)
│   ├── alarm_watcher.py        # Background thread: follows trains with alarms, picks trains for reminders
│   ├── reminders.py            # Alarm and reminder models and matching rules, no I/O
│   ├── push.py                 # Push notifications to Hub through Apple (APNs)
│   ├── quadrants.py            # Filter departures by quadrant config, group into QuadrantData
│   ├── config.py               # Single config loader (config.json + pyproject metadata); exposes FLASK_PORT etc
│   └── env.py                  # Secrets loaded from .env (copy .env.example); GMAPS_API_KEY and the APNs key
├── assets/
│   └── vbb_stations.json       # Static stop snapshot (~thousands of stops); regenerate with scripts/fetch_stations.py
├── scripts/
│   └── fetch_stations.py       # Builds vbb_stations.json via VBB /locations/nearby grid sweep
├── static/
│   ├── app.js                  # Main dashboard: geolocation, polling, departure rendering, filter controls
│   ├── display-state.js        # Display page pure state: fetch status, render planning, zoom/alarm machine (node --test)
│   ├── display.js              # Display page: quadrant rendering, polling, zoom modal, alarm, schedule matcher
│   ├── styles.css              # BVG/VBB line colours and main dashboard styles
│   └── display.css             # Display page: Apple Liquid Glass aesthetic, landscape 2×2 grid
├── templates/
│   ├── index.html              # Main dashboard page
│   └── display.html            # iPad display page
├── install/
│   ├── install.sh              # Raspberry Pi deployment: uv install + systemd + optional Cloudflare tunnel
│   └── projects_trainspotter.service  # systemd unit file
└── config.json                 # User configuration (see Configuration reference below)
```

---

## Architecture

Stops come from a **bundled JSON snapshot** (`assets/vbb_stations.json`), not from live VBB location queries on each request. At runtime, the server ranks them by haversine distance, filters by `max_nearby_straightline_m`, then calls VBB only for departures.

### Build-time: stop snapshot

Run when the fetch grid changes or stop metadata needs refreshing (new platforms, renames):

```bash
uv run python scripts/fetch_stations.py
```

```mermaid
flowchart LR
  subgraph buildSnapshot [Build snapshot]
    Script[fetch_stations.py]
    VBBnear[VBB GET locations nearby]
    JsonFile[(assets/vbb_stations.json)]
    Script -->|grid of lat/lon anchors| VBBnear
    VBBnear -->|stop metadata| Script
    Script -->|write| JsonFile
  end
```

### Runtime: component relationships

```mermaid
flowchart TB
  subgraph disk [On disk]
    Config[config.json]
    Snapshot[(vbb_stations.json)]
  end

  subgraph server [Flask server]
    Api[app.py endpoints]
    VbbMod[vbb_api.py]
    Utils[utils.py]
    Quadrants[quadrants.py]
  end

  subgraph external [Network]
    VBBdep[VBB GET stops/id/departures]
    GMaps[Google Directions]
  end

  subgraph client [Browser]
    Dashboard[app.js / index.html]
    Display[display.js / display.html]
    LocalStore[(localStorage)]
  end

  Config --> Api
  Config --> Utils
  Snapshot -->|loaded at import| VbbMod
  Dashboard -->|GET stations lat/lon| Api
  Display -->|GET display/data| Api
  Display <-->|schedules, mute| LocalStore
  Api --> VbbMod
  Api --> Utils
  Api --> Quadrants
  VbbMod --> VBBdep
  Utils -->|walk time if not in config| GMaps
  Api -->|JSON| Dashboard
  Api -->|JSON| Display
```

---

## Data flow

### Dashboard request flow

1. Browser resolves geolocation once on load.
2. Every `GET /api/stations?lat=..&lon=..` resolves nearby stops from the snapshot — stateless, no coords or stop list held server-side (no params → `config.json` location fallback).
3. Each stop's departures are fetched in parallel (one thread per stop via `ThreadPoolExecutor`).
4. Within 200 m of the configured `location`, walk time comes from `config.json["stations"]` if the station name matches; otherwise Google Maps (joblib disk cache in `.cache/`, coords rounded to 3 decimals for stable cache keys).

```mermaid
sequenceDiagram
  participant Browser
  participant Flask as FlaskApi
  participant Snapshot as vbb_stations.json
  participant VBB as VBB departures
  participant GMaps as Google Directions

  loop Initial load and toolbar refresh
    Browser->>Flask: GET /api/stations?lat=..&lon=..
    Flask->>Snapshot: haversine rank within max_nearby_straightline_m
    loop Each selected stop (up to max_dashboard_stations)
      Flask->>GMaps: walking duration (unless at home and stop in config.stations; disk-cached)
      Flask->>VBB: GET /stops/{id}/departures
    end
    Flask-->>Browser: {stations}
  end
```

### Display request flow

`GET /display` serves a full-viewport landscape HTML page. JavaScript polls `GET /api/display/data` every 30 seconds and re-evaluates scheduled reminders every 1 second (clock tick). The endpoint uses the fixed `station_id` from `config.json["display"]`, fetches departures from VBB, groups them into four quadrants, and returns JSON. The page renders a 2×2 quadrant grid with Apple Liquid Glass styling optimised for iPad mini in landscape mode.

The display header uses a green timer with no badge for live VBB data, and a red timer + red badge when a fetch fails — the quadrant grid is replaced by a full-screen error card until the next successful poll.

```mermaid
sequenceDiagram
  participant User
  participant Display as display.js
  participant LS as localStorage
  participant Flask as GET /api/display/data
  participant VBB as VBB departures

  User->>Display: tap +, pick time ± tolerance + direction + line, Save
  Display->>LS: write displaySchedules[]
  Display->>Display: unlockAudio (iOS gesture)

  loop Every 30s
    Display->>Flask: fetch quadrant data
    Flask->>VBB: departures for display.station_id
    Flask-->>Display: quadrants with key, when, line
    Display->>Display: renderQuadrants + evaluateSchedules
  end

  loop Every 1s
    Display->>Display: clock tick + evaluateSchedules
  end

  alt first train appears in window [target − tolerance, target + tolerance]
    Display->>Display: lock + openZoom(dep) — same path as manual tap
    Note over Display: closer train later → non-blocking switch toast, no auto-switch
  end
```

### Display page interactions

Tapping a departure badge opens a full-screen zoom modal with a live countdown, direction arrow, and BVG line chip. The alarm sounds (Web Audio API + red pulse) at ≤7 min, the modal auto-dismisses at ≤5 min, and the alarm auto-stops 60s after it starts. Badges at ≤7 min also pulse red on the main grid (visual only, no sound). A header speaker icon mutes/unmutes the alarm (persisted in `localStorage`). iOS Safari suspends `AudioContext` until a user gesture, so `unlockAudio()` runs on schedule-modal open/save and on manual badge taps.

### Hub alarms

The Hub iOS app sets alarms and reminders through `/api/alarms`. They are separate from the display page's own reminders below, which stay in the browser.

An alarm is one train at one station, which can be any station, not only those on the board. It rings when its countdown reaches `leave_before_min`, which Hub sets to the walk time plus any extra time. A reminder covers the board's stations only, and its alarms ring at 7m, as on the display page. It looks for a train from 35 minutes before its target time, picks the closest one inside its window, and creates an alarm. While anything is due, `alarm_watcher.py` checks VBB every 30 seconds, looking 60 minutes ahead, and pushes a notification when:

- a reminder picks a train
- a train moves by 2 minutes or more
- a train is missing from the feed for 2 minutes (the reminder then looks for another)
- a train closer to the reminder's target appears
- it is time to leave

Smaller moves wake Hub silently once the alarm has rung, so the lock screen countdown stays right without a notification. They never change when the alarm rings.

A minute after a train departs, its alarm is removed and Hub is woken silently to take the countdown off the lock screen.

The endpoints accept only Hub, which sends its Cloudflare Access secret as a bearer token. `HUB_SECRET_SHA256` in `.env` is that secret's SHA-256 hash; without it, every request is refused. Notifications need `APNS_KEY`, `APNS_KEY_ID` and `APNS_TEAM_ID` in `.env`. Hub is development-signed, so they go through Apple's sandbox host.

### Scheduled train reminders

A client-side feature in `display.js`, persisted only in `localStorage` (`displaySchedules`) — no server involvement. The user picks a target departure time, a ±tolerance window (0–25 min, default 4), and a direction+line (validated against the live quadrant list). When a departure first appears inside that window, the zoom modal opens and **locks** onto it (same alarm/countdown as a manual tap); it holds that train until it departs, at which point the next-closest candidate locks. If a closer train appears while one is locked, a non-blocking toast offers a switch — it never switches automatically. Evaluation (`evaluateSchedules`) runs on every poll and every 1s clock tick against the live quadrant departures.

Limits: `localStorage`-only (not synced across devices, cleared with site data), a practical ~24h horizon (schedules can roll to "tomorrow" but not further), and each schedule evaluated independently with one shared zoom modal / switch toast (first match wins). `walk_time` is exposed on `/api/display/data` for dashboard parity but unused by the scheduler.

---

## Configuration reference

`config.json` — user-facing runtime configuration.

| Field | Required | Type | Description |
|-------|----------|------|-------------|
| `flask_port` | Yes | int | Port the Flask server listens on. |
| `spyglass_host` | Yes | str | Spyglass host for logs/metrics (`host:port`). |
| `vbb_api_base` | Yes | str | VBB Transport REST base URL. Self-hosted default: `http://localhost:3000`; public mirror: `https://v6.vbb.transport.rest`. |
| `stations.<name>.walk_time` | No | int (minutes) | Hardcoded walk time; `<name>` is a substring matched against the station's display name (lowercase). Overrides Google Maps within 200 m of `location`. |
| `walk_time_buffer` | Yes | int (minutes) | Half-width of the yellow zone around walk time. |
| `location.latitude` / `.longitude` | Yes | float | Home. Where `stations.<name>.walk_time` applies, and the fallback when no geolocation is available. |
| `max_nearby_straightline_m` | No | int (meters) | Radius filter for stop selection from snapshot. Default: `1500`. |
| `max_dashboard_stations` | No | int | Caps the number of stops shown on the dashboard. No limit if absent. |
| `update_interval_min` | Yes | int (minutes) | VBB `duration` query param — fetch departures within this window. |
| `min_departure_time_min` | Yes | int (minutes) | Hide departures with fewer than this many minutes remaining (threshold is exclusive — a departure exactly at this value is shown). |
| `display.station_id` | Yes (display) | str | VBB stop ID used by `GET /api/display/data`. |
| `display.station_name` | Yes (display) | str | Display name shown in the header of the display page. |
| `display.quadrants` | Yes (display) | list[4] | Exactly 4 entries. Each: `key` (str), `label` (str), `lines` (list[str]), `direction` (arrow symbol). Order: top-left, top-right, bottom-left, bottom-right. |

**Direction symbols** for quadrant `direction`: `↑ ↓ ← → ↻ ↺` (↻/↺ map to S41/S42 ring direction logic in `directions.compute_direction`).

---

## Setup & run

**Prerequisites:** Python 3.12+, [uv](https://astral.sh/uv), Google Maps API key with Directions API enabled.

```bash
# Install uv if needed
curl -LsSf https://astral.sh/uv/install.sh | sh

uv sync
```

Copy and fill in secrets:

```bash
cp .env.example .env
# Set GMAPS_API_KEY in .env, and the APNS_* values for Hub notifications
```

Start the server:

```bash
uv run app
# http://localhost:5007
```

Flask port, Spyglass host, and VBB API base URL are set in `config.json`.

---

## API reference

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | Main dashboard page |
| `/display` | GET | iPad landscape display page (2×2 quadrant board) |
| `/api/stations` | GET | Nearby stops with live departures. `?lat=..&lon=..` sets the user location; omitted → `config.json` fallback. |
| `/api/display/data` | GET | Quadrant departure data for the fixed display station. Returns 502 if VBB fails. |
| `/api/alarms` | GET | Alarms and reminders. The PUT and DELETE endpoints below return the same. |
| `/api/alarms/trains/<uuid>` | PUT, DELETE | Set an alarm, change its train or `leave_before_min`, or cancel it. |
| `/api/alarms/reminders/<uuid>` | PUT, DELETE | Save or delete a reminder. |
| `/api/alarms/push-token` | POST | The phone's push token. |
| `/observability` | GET | Redirect to the Spyglass dashboard for this project |

### Observability (Spyglass)

Metrics and logs are sent to a [Spyglass](https://github.com/momonala/spyglass) server (`spyglass_host` in `config.json`). Dashboard: `/observability` → `{spyglass_host}/dashboard/trainspotter`.

Stat names are prefixed as `trainspotter.{caller_function}.{stat}`.

| Stat | Type | When |
|------|------|------|
| `stations` | timing | `GET /api/stations` handler latency |
| `display_data` | timing | `GET /api/display/data` handler latency |
| `response.502` | counter | Display hard error (`tags: {route: display_data}`) |

VBB upstream errors are logged at WARNING with `error.kind` for log search in Spyglass.

### `GET /api/stations` response shape

```json
{
  "stations": [
    {
      "id": "900007102",
      "name": "S Gesundbrunnen",
      "distance": 450,
      "walkTime": 15,
      "departures": [
        {
          "tripId": "1|123|0|80|1012025",
          "transport_type": "S-Bahn",
          "line": "S41",
          "when": "2025-01-01T12:30:00+01:00",
          "direction_symbol": "↻",
          "provenance": "Ringbahn",
          "wait_time": 8
        }
      ],
      "timeConfig": {
        "buffer": 13,
        "yellowThreshold": 17
      }
    }
  ]
}
```

### `GET /api/display/data` response shape

```json
{
  "station_name": "Bornholmerstr",
  "walk_time": 7,
  "timestamp": "2026-05-21T10:36:00+02:00",
  "min_departure_min": 5,
  "leave_before_min": 7,
  "quadrants": [
    {
      "key": "s1_26_up",
      "label": "S1/26",
      "arrow": "↑",
      "station_id": "900110011",
      "lines": ["S1", "S2", "S25", "S26"],
      "departures": [
        { "tripId": "1|123|0|80|1012025", "when": "2026-05-21T10:43:00+02:00", "line": "S1",  "provenance": "Oranienburg" },
        { "tripId": "1|456|0|80|1012025", "when": "2026-05-21T10:50:00+02:00", "line": "S26", "provenance": "Teltow Stadt" }
      ]
    },
    {
      "key": "s1_26_down",
      "label": "S1/26",
      "arrow": "↓",
      "departures": []
    },
    {
      "key": "s8_up",
      "label": "S8/85",
      "arrow": "↑",
      "departures": [{ "tripId": "1|789|0|80|1012025", "when": "2026-05-21T10:47:00+02:00", "line": "S8", "provenance": "Birkenwerder" }]
    },
    {
      "key": "s8_clockwise",
      "label": "S8/85",
      "arrow": "↻",
      "departures": []
    }
  ]
}
```

| Field | Used by |
|-------|---------|
| `quadrants[].key` | Schedule matcher — ties a reminder to a quadrant (`display.quadrants[].key` in config). |
| `quadrants[].departures[].tripId` | VBB/HAFAS trip identity — schedule lock and zoom rebind across polls/delays. |
| `quadrants[].departures[].when` | ISO departure timestamp; the client derives displayed minutes from it on every clock tick. |
| `walk_time` | Dashboard parity only; scheduler does not use it (leave-home is the zoom alarm). |

### `transport_type` normalisation

VBB `product` → displayed type:

| VBB product | `transport_type` |
|-------------|------------------|
| `suburban` | `S-Bahn` |
| `subway` | `U-Bahn` |
| `tram` | `Tram` |
| `bus` | `Bus` |
| `regional` / `express` | `DB` |

---

## Data models

Pydantic models over the VBB payloads, keeping only the fields the app consumes (extras ignored):

```
Station
├── id: str                    # VBB stop ID
├── name: str                  # "(Berlin)" suffix stripped on parse
├── location: Location         # lat/lon
├── products: Products         # suburban: bool (S-Bahn-first sorting)
└── distance: int              # meters from user (set at query time)

Departure
├── tripId: str
├── stop: Station | None
├── when: datetime             # actual departure (delay applied); null → cancelled trip, skipped
├── line: Line                 # name (e.g. "S41"), product (e.g. "suburban")
├── destination: Station | None
└── provenance: str | None     # raw destination name from VBB (cleansed in utils.cleanse_provenance)
```

---

## External dependencies

### VBB Transport REST API
- Base URL: `vbb_api_base` in `config.json`. Default: `http://localhost:3000`; for the public mirror use `https://v6.vbb.transport.rest`.
- No auth required; unofficial API, no SLA.
- `/locations/nearby` — build-time only (`scripts/fetch_stations.py`)
- `/stops/{id}/departures` — live departures; retried up to 3× on 5xx, 5 s timeout per attempt
- Regenerate the local stop list: `uv run python scripts/fetch_stations.py`

### Google Maps Directions API
- Walking mode only; used when a station has no `walk_time` in `config.json`.
- Results are joblib disk-cached in `.cache/` (keyed by origin + destination coordinates).
- Requires `GMAPS_API_KEY` in `.env`.

---

## License

MIT
