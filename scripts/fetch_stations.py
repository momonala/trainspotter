"""Download VBB station data and save as a local JSON snapshot.

Uses GET /locations/nearby on a grid over Berlin. The circles searched around
the grid points overlap, so no stop between them is missing from the file.

Run after changing grid constants, or when VBB adds or moves stops:
    python scripts/fetch_stations.py
"""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from src.config import VBB_API_BASE

OUTPUT_PATH = Path(__file__).resolve().parent.parent / "assets" / "vbb_stations.json"

# Bounding box ~greater Berlin.
MIN_LAT = 52.38
MAX_LAT = 52.68
MIN_LON = 13.05
MAX_LON = 13.65
GRID_STEP = 0.06
# v6.vbb.transport.rest allows ~100 requests a minute. The whole grid is fewer.
PARALLEL_REQUESTS = 3

# The API only searches 2 km unless told otherwise. The middle of a grid cell is 3.9 km from its corners.
SEARCH_RADIUS_M = 5000
RESULTS_PER_POINT = 2000
TIMEOUT = 30

session = requests.Session()
retries = HTTPAdapter(max_retries=Retry(total=3, backoff_factor=1, status_forcelist=[500, 502, 503, 504]))
session.mount("http://", retries)
session.mount("https://", retries)

_SNAPSHOT_FIELDS = frozenset({"type", "id", "name", "location", "products", "stationDHID"})


def _grid_axis(min_v: float, max_v: float, step: float) -> list[float]:
    """Inclusive axis from min_v to max_v in step increments (both ends on-grid)."""
    n = int(round((max_v - min_v) / step))
    return [round(min_v + i * step, 5) for i in range(n + 1)]


def berlin_grid_anchor_points() -> list[tuple[float, float]]:
    """Lat/lon anchors for staggered /locations/nearby calls."""
    lats = _grid_axis(MIN_LAT, MAX_LAT, GRID_STEP)
    lons = _grid_axis(MIN_LON, MAX_LON, GRID_STEP)
    return [(lat, lon) for lat in lats for lon in lons]


def fetch_nearby(lat: float, lon: float) -> list[dict]:
    """GET /locations/nearby for one anchor point."""
    resp = session.get(
        f"{VBB_API_BASE}/locations/nearby",
        params={"latitude": lat, "longitude": lon, "results": RESULTS_PER_POINT, "distance": SEARCH_RADIUS_M},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


def _trim_stop_for_snapshot(stop: dict) -> dict | None:
    """Return a minimal stop dict for the snapshot, or None if the payload is unusable."""
    stop_id = stop.get("id")
    if not stop_id or "location" not in stop or "products" not in stop:
        return None
    row = {k: stop[k] for k in _SNAPSHOT_FIELDS if k in stop}
    row.setdefault("stationDHID", "")
    return row


def _collect_unique_stops() -> list[dict]:
    """Merge the grid's fetches. Raises if any of them fails, because that would leave a gap."""
    stations: dict[str, dict] = {}
    grid = berlin_grid_anchor_points()
    with ThreadPoolExecutor(max_workers=PARALLEL_REQUESTS) as pool:
        for i, stops in enumerate(pool.map(lambda anchor: fetch_nearby(*anchor), grid), start=1):
            for stop in stops:
                trimmed = _trim_stop_for_snapshot(stop.get("station", stop))
                if trimmed is not None:
                    stations.setdefault(trimmed["id"], trimmed)
            print(f"[{i}/{len(grid)}] {len(stations)} stations")
    return sorted(stations.values(), key=lambda station: station["id"])


def main() -> None:
    stations = _collect_unique_stops()
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(stations, indent=2, ensure_ascii=False) + "\n")
    print(f"\n✅ Saved {len(stations)} stations → {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
