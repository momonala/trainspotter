"""The fixed-station board: live departures from every configured stop, grouped by line and direction."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial

from .config import config
from .quadrants import QuadrantData
from .quadrants import filter_and_group
from .vbb_api import get_departures

DISPLAY = config["display"]
ARROW_BY_GROUP = {quadrant["key"]: quadrant["direction"] for quadrant in DISPLAY["quadrants"]}


def station_id(quadrant_config: dict) -> str:
    return quadrant_config.get("station_id", DISPLAY["station_id"])


def load_board(
    now: datetime,
    duration_min: int = config["update_interval_min"],
    min_minutes: int = config["min_departure_time_min"],
) -> list[QuadrantData]:
    """Fetch the board in config order. Raises VBBAPIError if any stop can't be loaded."""
    quadrants_by_station: dict[str, list[dict]] = {}
    for quadrant in DISPLAY["quadrants"]:
        quadrants_by_station.setdefault(station_id(quadrant), []).append(quadrant)

    with ThreadPoolExecutor(max_workers=len(quadrants_by_station)) as pool:
        departures_by_station = dict(
            zip(
                quadrants_by_station,
                pool.map(partial(get_departures, duration_min=duration_min), quadrants_by_station),
                strict=True,
            )
        )
    grouped = {
        group.key: group
        for station, station_quadrants in quadrants_by_station.items()
        for group in filter_and_group(
            departures_by_station[station],
            now,
            quadrants_config=station_quadrants,
            min_minutes=min_minutes,
        )
    }
    return [grouped[quadrant["key"]] for quadrant in DISPLAY["quadrants"]]
