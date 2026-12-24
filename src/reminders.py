"""Rules for train alarms and reminders. Pure: no clock, network or storage."""

from collections.abc import Iterable
from datetime import UTC
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime
from pydantic import BaseModel
from pydantic import Field

from .quadrants import DepartureSlot

BERLIN = ZoneInfo("Europe/Berlin")
LEAVE_AT_MIN = 7
PICK_BEFORE = timedelta(minutes=35)
MOVED_BY = timedelta(minutes=2)
MISSING_FOR = timedelta(minutes=2)
GONE_AFTER = timedelta(minutes=1)
"""How long after its departure time a train is sure to have left."""


class Train(BaseModel):
    tripId: str
    line: str
    when: AwareDatetime

    @classmethod
    def from_slot(cls, slot: DepartureSlot) -> "Train":
        return cls(tripId=slot.tripId, line=slot.line, when=slot.when)


class Alarm(BaseModel):
    """One train to leave for, chosen by a tap or by a reminder."""

    id: UUID
    station_id: str
    arrow: str
    train: Train
    leave_before_min: int = LEAVE_AT_MIN
    """The walk to the station, plus any extra time to get ready."""
    reminder_id: UUID | None = None
    closer: Train | None = None
    """A train nearer the reminder's target that has appeared since this one was picked."""
    missing_since: AwareDatetime | None = None
    leave_sent: bool = False
    moved_to: AwareDatetime | None = None
    """The latest departure time. `train` keeps the announced one, so small moves don't change when the alarm rings."""

    @property
    def departs_at(self) -> datetime:
        return self.moved_to or self.train.when

    @property
    def rings_at(self) -> datetime:
        """When the countdown first reads leave_before_min. It drops seconds, so that is almost a minute earlier."""
        return self.train.when - timedelta(minutes=self.leave_before_min, seconds=59)


class Reminder(BaseModel):
    """Finds a train near a target time, once or on chosen weekdays. All days and times are Berlin's."""

    id: UUID
    group_key: str
    line: str | None = None
    """One line of the group, or None for all of them."""
    target_minute: int = Field(ge=0, lt=24 * 60)
    tolerance_min: int = Field(ge=0, le=25)
    weekdays: set[int] = set()
    """ISO weekdays, 1 for Monday. Empty for a one-time reminder."""
    day: date | None = None
    """The date of a one-time reminder."""
    picked_for: date | None = None
    """The latest day that already has its train."""

    def target_on(self, day: date) -> datetime:
        wall_clock = time(self.target_minute // 60, self.target_minute % 60)
        return datetime.combine(day, wall_clock, BERLIN).astimezone(UTC)

    @property
    def tolerance(self) -> timedelta:
        return timedelta(minutes=self.tolerance_min)

    def next_day(self, now: datetime) -> date | None:
        """The first day whose window is still open and has no train yet, or None if there isn't one."""
        yesterday = now.astimezone(BERLIN).date() - timedelta(days=1)
        for day in (yesterday + timedelta(days=offset) for offset in range(10)):
            is_scheduled = day.isoweekday() in self.weekdays if self.weekdays else day == self.day
            is_picked = self.picked_for is not None and day <= self.picked_for
            if is_scheduled and not is_picked and now <= self.target_on(day) + self.tolerance:
                return day
        return None

    def is_due(self, now: datetime) -> bool:
        day = self.next_day(now)
        return day is not None and now >= self.target_on(day) - PICK_BEFORE

    def candidates(self, slots: Iterable[DepartureSlot], day: date) -> list[Train]:
        """Trains inside the window, closest to the target first."""
        target = self.target_on(day)
        matching = [
            Train.from_slot(slot)
            for slot in slots
            if self.line in (None, slot.line) and abs(slot.when - target) <= self.tolerance
        ]
        return sorted(matching, key=lambda train: abs(train.when - target))


def first_day(target_minute: int, now: datetime) -> date:
    """Today, or tomorrow if the time has already passed in Berlin."""
    local = now.astimezone(BERLIN)
    has_passed = target_minute <= local.hour * 60 + local.minute
    return local.date() + timedelta(days=int(has_passed))
