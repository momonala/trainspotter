"""The fixed-station board: live departures from every configured stop, grouped by line and direction."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial

from .config import config
from .datamodels import Departure
from .quadrants import QuadrantData
from .quadrants import filter_and_group
from .vbb_api import get_departures

DISPLAY = config["display"]


def station_id(quadrant_config: dict) -> str:
    return quadrant_config.get("station_id", DISPLAY["station_id"])


BOARD_STATIONS = {station_id(quadrant) for quadrant in DISPLAY["quadrants"]}


def load_departures(stations: set[str], duration_min: int) -> dict[str, list[Departure]]:
    """Fetch several stops at once. Raises VBBAPIError if any of them can't be loaded."""
    with ThreadPoolExecutor(max_workers=len(stations)) as pool:
        return dict(zip(stations, pool.map(partial(get_departures, duration_min=duration_min), stations), strict=True))


def group_board(
    departures_by_station: dict[str, list[Departure]], now: datetime, min_minutes: int
) -> list[QuadrantData]:
    """The board in config order, from the departures of at least BOARD_STATIONS."""
    grouped = {
        group.key: group
        for station in BOARD_STATIONS
        for group in filter_and_group(
            departures_by_station[station],
            now,
            quadrants_config=[quadrant for quadrant in DISPLAY["quadrants"] if station_id(quadrant) == station],
            min_minutes=min_minutes,
        )
    }
    return [grouped[quadrant["key"]] for quadrant in DISPLAY["quadrants"]]


def load_board(now: datetime) -> list[QuadrantData]:
    """Raises VBBAPIError if any stop can't be loaded."""
    departures = load_departures(BOARD_STATIONS, duration_min=config["update_interval_min"])
    return group_board(departures, now, min_minutes=config["min_departure_time_min"])
