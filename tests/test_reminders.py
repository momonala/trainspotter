from datetime import UTC
from datetime import date
from datetime import datetime
from datetime import timedelta
from uuid import uuid4

import pytest

from src.quadrants import DepartureSlot
from src.reminders import Reminder
from src.reminders import first_day

WEDNESDAY = date(2026, 12, 23)


def berlin_winter(day: int, hour: int, minute: int) -> datetime:
    return datetime(2026, 12, day, hour - 1, minute, tzinfo=UTC)


def reminder(at: tuple[int, int] = (10, 5), **fields) -> Reminder:
    defaults = {"id": uuid4(), "group_key": "s1_26_up", "target_minute": at[0] * 60 + at[1], "tolerance_min": 4}
    return Reminder(**defaults | fields)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (berlin_winter(23, 10, 9), date(2026, 12, 23)),
        (berlin_winter(23, 10, 10), date(2026, 12, 25)),
        (berlin_winter(26, 9, 0), date(2026, 12, 30)),
    ],
)
def test_repeating_reminder_moves_on_when_its_window_closes(now, expected):
    assert reminder(weekdays={3, 5}).next_day(now) == expected


def test_a_day_that_has_its_train_is_skipped():
    now = berlin_winter(23, 9, 45)
    assert reminder(weekdays={3}, picked_for=WEDNESDAY).next_day(now) == date(2026, 12, 30)
    assert reminder(day=WEDNESDAY, picked_for=WEDNESDAY).next_day(now) is None


def test_window_stays_open_past_midnight():
    assert reminder(at=(23, 58), day=WEDNESDAY).next_day(berlin_winter(24, 1, 0) - timedelta(minutes=59)) == WEDNESDAY


@pytest.mark.parametrize(("minute", "due"), [(29, False), (30, True)])
def test_due_35_minutes_before_the_target(minute, due):
    assert reminder(day=WEDNESDAY).is_due(berlin_winter(23, 9, minute)) is due


def test_target_keeps_its_berlin_clock_time_when_summer_time_starts():
    morning = reminder(at=(8, 0))
    assert morning.target_on(date(2026, 3, 28)) == datetime(2026, 3, 28, 7, 0, tzinfo=UTC)
    assert morning.target_on(date(2026, 3, 29)) == datetime(2026, 3, 29, 6, 0, tzinfo=UTC)


def test_candidates_are_in_the_window_closest_first():
    slots = [
        DepartureSlot(tripId=f"{line}-{minute}", when=berlin_winter(23, 10, minute), line=line, provenance="")
        for line, minute in [("S1", 0), ("S1", 1), ("S26", 4), ("S1", 8), ("S1", 10)]
    ]
    any_line = reminder().candidates(slots, WEDNESDAY)
    assert [train.tripId for train in any_line] == ["S26-4", "S1-8", "S1-1"]
    assert [train.tripId for train in reminder(line="S1").candidates(slots, WEDNESDAY)] == ["S1-8", "S1-1"]


@pytest.mark.parametrize(("minute", "expected"), [(4, WEDNESDAY), (5, date(2026, 12, 24))])
def test_one_time_reminder_is_tomorrow_once_the_time_has_passed(minute, expected):
    assert first_day(10 * 60 + 5, berlin_winter(23, 10, minute)) == expected
