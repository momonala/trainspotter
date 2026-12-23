from datetime import UTC
from datetime import datetime
from datetime import timedelta
from uuid import uuid4

import pytest

from src import alarm_watcher
from src.alarm_store import edit_state
from src.alarm_store import read_state
from src.quadrants import DepartureSlot
from src.quadrants import QuadrantData
from src.reminders import Alarm
from src.reminders import Reminder
from src.reminders import Train
from src.vbb_api import VBBAPIError

NOW = datetime(2026, 12, 23, 8, 30, tzinfo=UTC)
"""09:30 in Berlin, a Wednesday."""


class World:
    """The trains VBB lists, and the pushes the phone got."""

    def __init__(self):
        self.now = NOW
        self.trains: dict[str, datetime] = {}
        self.pushes: list[tuple[str, str]] = []
        self.loads = 0
        self.wakes = 0
        self.is_down = False

    def load_board(self, now, duration_min, min_minutes):
        self.loads += 1
        if self.is_down:
            raise VBBAPIError("down")
        slots = [DepartureSlot(trip, when, "S1", "") for trip, when in self.trains.items()]
        return [QuadrantData(key="s1_26_up", label="S1/26", arrow="↑", departures=slots)]

    def wake_hub(self):
        self.wakes += 1

    def check(self, after: timedelta = timedelta()) -> list[tuple[str, str]]:
        """The pushes sent by a check this much later."""
        self.now += after
        self.pushes = []
        alarm_watcher.check(self.now)
        return self.pushes


@pytest.fixture
def world(monkeypatch) -> World:
    world = World()
    monkeypatch.setattr(alarm_watcher, "load_board", world.load_board)
    monkeypatch.setattr(alarm_watcher, "send_push", lambda title, body: world.pushes.append((title, body)))
    monkeypatch.setattr(alarm_watcher, "wake_hub", world.wake_hub)
    return world


def minutes(count: float) -> timedelta:
    return timedelta(minutes=count)


def set_alarm(when: datetime) -> None:
    alarm = Alarm(id=uuid4(), group_key="s1_26_up", train=Train(tripId="a", line="S1", when=when))
    with edit_state() as state:
        state.alarms[alarm.id] = alarm


def add_reminder(**fields) -> None:
    """For 10:05 in Berlin, 35 minutes after NOW."""
    defaults = {"id": uuid4(), "group_key": "s1_26_up", "target_minute": 605, "tolerance_min": 4}
    reminder = Reminder(**defaults | fields)
    with edit_state() as state:
        state.reminders[reminder.id] = reminder


def test_vbb_is_left_alone_until_something_is_due(world):
    add_reminder(weekdays={3})
    world.check(-minutes(1))
    assert world.loads == 0
    world.check(minutes(1))
    assert world.loads == 1


def test_leave_alert_is_sent_once_even_when_vbb_is_down(world):
    set_alarm(NOW + minutes(10))
    world.trains = {"a": NOW + minutes(10)}
    assert world.check(minutes(2)) == []
    world.is_down = True
    with pytest.raises(VBBAPIError):
        world.check(minutes(0.5))
    assert world.pushes == [("Leave now · 7m", "S1 ↑ 09:40")]
    world.is_down = False
    assert world.check(minutes(0.5)) == []


def test_only_real_changes_are_announced(world):
    set_alarm(NOW + minutes(20))
    world.trains = {"a": NOW + minutes(21)}
    assert world.check() == []
    world.trains = {"a": NOW + minutes(22)}
    assert world.check() == [("S1 ↑ 09:50 now 09:52", "Leave 09:44")]


def test_small_delay_while_walking_updates_the_countdown_silently(world):
    set_alarm(NOW + minutes(7))
    world.trains = {"a": NOW + minutes(7)}
    world.check()
    [before] = read_state().alarms.values()
    world.trains = {"a": NOW + minutes(8)}
    assert world.check(minutes(4)) == []
    assert world.wakes == 1
    [alarm] = read_state().alarms.values()
    assert (alarm.departs_at, alarm.rings_at) == (NOW + minutes(8), before.rings_at)
    assert world.check(minutes(0.5)) == []
    assert world.wakes == 1


def test_small_delays_add_up_to_an_announcement(world):
    set_alarm(NOW + minutes(20))
    world.trains = {"a": NOW + minutes(21)}
    assert world.check() == []
    assert world.wakes == 0
    world.trains = {"a": NOW + minutes(22)}
    assert world.check() == [("S1 ↑ 09:50 now 09:52", "Leave 09:44")]
    world.trains = {"a": NOW + minutes(23)}
    assert world.check() == []


def test_train_cancelled_while_walking_is_announced(world):
    set_alarm(NOW + minutes(5))
    world.check()
    assert world.check(minutes(2)) == [("S1 ↑ 09:35 no longer listed", "")]


def test_reminder_leaves_out_trains_too_close_to_catch(world):
    add_reminder(weekdays={3})
    world.trains = {"a": NOW + minutes(35)}
    assert world.check(minutes(31)) == []


def test_train_delayed_after_the_leave_alert_alerts_again(world):
    set_alarm(NOW + minutes(7))
    world.trains = {"a": NOW + minutes(7)}
    assert world.check() == [("Leave now · 7m", "S1 ↑ 09:37")]
    world.trains = {"a": NOW + minutes(17)}
    assert world.check() == [("S1 ↑ 09:37 now 09:47", "Leave 09:39")]
    assert world.check(minutes(10)) == [("Leave now · 7m", "S1 ↑ 09:47")]


def test_a_brief_gap_in_the_feed_is_not_a_cancellation(world):
    set_alarm(NOW + minutes(20))
    assert world.check() == []
    world.trains = {"a": NOW + minutes(20)}
    assert world.check(minutes(1)) == []
    world.trains = {}
    assert world.check(minutes(1)) == []
    assert world.check(minutes(2)) == [("S1 ↑ 09:50 no longer listed", "")]
    assert read_state().alarms == {}


def test_train_leaving_the_board_keeps_its_alarm_until_it_has_gone(world):
    set_alarm(NOW + minutes(5))
    world.trains = {"a": NOW + minutes(5)}
    world.check()
    world.trains = {}
    assert world.check(minutes(4.5)) == []
    assert world.check(minutes(1)) == []
    assert len(read_state().alarms) == 1
    assert world.wakes == 0
    world.check(minutes(0.5))
    assert read_state().alarms == {}
    assert world.wakes == 1


def test_departed_train_is_cleared_even_when_vbb_is_down(world):
    set_alarm(NOW + minutes(1))
    world.is_down = True
    with pytest.raises(VBBAPIError):
        world.check(minutes(2))
    assert read_state().alarms == {}
    assert world.wakes == 1


def test_reminder_picks_the_closest_train_once(world):
    add_reminder(weekdays={3})
    world.trains = {"early": NOW + minutes(32), "close": NOW + minutes(36), "outside": NOW + minutes(45)}
    assert world.check() == [("S1 ↑ 10:06", "Leave 09:58")]
    assert world.check(minutes(0.5)) == []


def test_closer_train_is_offered_once_and_never_taken(world):
    add_reminder(weekdays={3})
    world.trains = {"first": NOW + minutes(32)}
    world.check()
    world.trains["closer"] = NOW + minutes(35)
    assert world.check() == [("Closer train", "S1 ↑ 10:05")]
    assert world.check() == []
    [alarm] = read_state().alarms.values()
    assert (alarm.train.tripId, alarm.closer.tripId) == ("first", "closer")


def test_reminder_picks_again_when_its_train_disappears(world):
    add_reminder(weekdays={3})
    world.trains = {"first": NOW + minutes(35)}
    world.check()
    world.trains = {"second": NOW + minutes(37)}
    world.check()
    assert world.check(minutes(2)) == [("S1 ↑ 10:05 no longer listed", ""), ("S1 ↑ 10:07", "Leave 09:59")]


def test_one_time_reminder_goes_when_its_train_has_left(world):
    add_reminder(day=NOW.date())
    world.trains = {"a": NOW + minutes(35)}
    world.check()
    world.check(minutes(34))
    assert len(read_state().reminders) == 1
    world.check(minutes(2))
    assert read_state().reminders == {}


def test_one_time_reminder_without_a_train_expires(world):
    add_reminder(day=NOW.date())
    world.check(minutes(40))
    assert read_state().reminders == {}
