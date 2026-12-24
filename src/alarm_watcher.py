"""Follows the trains that have alarms, and picks trains for reminders."""

import logging
import threading
import time
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from uuid import uuid4

from .alarm_store import AlarmState
from .alarm_store import edit_state
from .alarm_store import read_state
from .board import BOARD_STATIONS
from .board import DISPLAY
from .board import group_board
from .board import load_departures
from .board import station_id
from .config import config
from .datamodels import Departure
from .push import send_push
from .push import wake_hub
from .quadrants import QuadrantData
from .reminders import BERLIN
from .reminders import GONE_AFTER
from .reminders import MISSING_FOR
from .reminders import MOVED_BY
from .reminders import Alarm
from .reminders import Train
from .vbb_api import VBBAPIError

logger = logging.getLogger(__name__)

CHECK_EVERY_SEC = 30
LOOK_AHEAD_MIN = 60
"""Past the end of any reminder's window, and far enough to still see a train that is running late."""
CATCHABLE = timedelta(minutes=config["min_departure_time_min"])
"""Reminders don't pick trains closer than this."""
LEAVES_FEED_AT = timedelta(minutes=1)
"""Trains closer than this can drop out of VBB's list without being cancelled."""
SAME_STOP_WITHIN = timedelta(minutes=45)
"""A ring line trip stops at the same station again an hour later. That is not a delay."""
STATION_BY_GROUP = {quadrant["key"]: station_id(quadrant) for quadrant in DISPLAY["quadrants"]}


@dataclass(frozen=True)
class Message:
    title: str
    body: str = ""


def start_alarm_watcher() -> None:
    threading.Thread(target=_run, name="alarm-watcher", daemon=True).start()


def _run() -> None:
    while True:
        try:
            check(datetime.now(UTC))
        except VBBAPIError as error:
            logger.warning("Alarm check skipped: %s", error)
        except Exception:
            logger.exception("Alarm check failed")
        time.sleep(CHECK_EVERY_SEC)


def check(now: datetime) -> None:
    """Do what doesn't need VBB first, so a failing VBB can't hold it up, then bring everything up to date."""
    state = read_state()
    if not _needs_check(state, now):
        return
    stations = _stations_to_load(state, now)
    with edit_state() as state:
        messages = leave_alerts(state, now)
        has_departed = remove_finished(state, now)
    _send(messages)
    if has_departed:
        wake_hub()

    if not stations:
        return
    departures = load_departures(stations, duration_min=LOOK_AHEAD_MIN)
    board = group_board(departures, now, min_minutes=0) if stations >= BOARD_STATIONS else []
    with edit_state() as state:
        before = _countdowns(state)
        messages = [*follow_trains(state, departures, now), *pick_trains(state, board, now), *leave_alerts(state, now)]
        has_moved = _countdowns(state) != before
    _send(messages)
    if has_moved and not messages:
        wake_hub()


def _countdowns(state: AlarmState) -> list[datetime]:
    """Departures the phone is counting down to since their alarms rang."""
    return [alarm.departs_at for alarm in state.alarms.values() if alarm.leave_sent]


def _needs_check(state: AlarmState, now: datetime) -> bool:
    is_expired = any(r.next_day(now) is None for r in state.reminders.values())
    return bool(state.alarms) or is_expired or any(r.is_due(now) for r in state.reminders.values())


def _stations_to_load(state: AlarmState, now: datetime) -> set[str]:
    """Where the trains with alarms stop, and the whole board while a reminder needs it."""
    stations = {alarm.station_id for alarm in state.alarms.values()}
    has_reminder_alarm = any(alarm.reminder_id for alarm in state.alarms.values())
    if has_reminder_alarm or any(r.is_due(now) for r in state.reminders.values()):
        stations |= BOARD_STATIONS
    return stations


def _send(messages: list[Message]) -> None:
    for message in messages:
        send_push(message.title, message.body)


def leave_alerts(state: AlarmState, now: datetime) -> list[Message]:
    messages = []
    for alarm in state.alarms.values():
        if not alarm.leave_sent and alarm.rings_at <= now < alarm.train.when:
            alarm.leave_sent = True
            minutes = (alarm.train.when - now) // timedelta(minutes=1)
            messages.append(Message(f"Leave now · {minutes}m", _describe(alarm.arrow, alarm.train)))
    return messages


def follow_trains(state: AlarmState, departures: dict[str, list[Departure]], now: datetime) -> list[Message]:
    messages = []
    for alarm in list(state.alarms.values()):
        if train := _latest(alarm, departures.get(alarm.station_id, [])):
            alarm.missing_since = None
            alarm.moved_to = train.when
            if abs(train.when - alarm.train.when) >= MOVED_BY:
                messages.append(_move(alarm, train, now))
        elif alarm.departs_at - now > LEAVES_FEED_AT:
            alarm.missing_since = alarm.missing_since or now
            if now - alarm.missing_since >= MISSING_FOR:
                _drop(state, alarm)
                messages.append(Message(f"{_describe(alarm.arrow, alarm.train)} no longer listed"))
    return messages


def _latest(alarm: Alarm, departures: list[Departure]) -> Train | None:
    """The alarm's train as VBB lists it now, or None if it doesn't."""
    times = [departure.when for departure in departures if departure.tripId == alarm.train.tripId]
    closest = min(times, key=lambda when: abs(when - alarm.departs_at), default=None)
    if closest is None or abs(closest - alarm.departs_at) > SAME_STOP_WITHIN:
        return None
    return alarm.train.model_copy(update={"when": closest})


def _move(alarm: Alarm, train: Train, now: datetime) -> Message:
    before = _describe(alarm.arrow, alarm.train)
    alarm.train = train
    if alarm.rings_at > now:
        alarm.leave_sent = False
    return Message(f"{before} now {_clock(train.when)}", _leave_time(alarm))


def _drop(state: AlarmState, alarm: Alarm) -> None:
    """Remove a train that disappeared, and let its reminder look for another."""
    del state.alarms[alarm.id]
    if alarm.reminder_id in state.reminders:
        state.reminders[alarm.reminder_id].picked_for = None


def pick_trains(state: AlarmState, board: list[QuadrantData], now: datetime) -> list[Message]:
    groups = {group.key: group for group in board}
    alarm_by_reminder = {alarm.reminder_id: alarm for alarm in state.alarms.values()}
    messages = []
    for reminder in state.reminders.values():
        group = groups.get(reminder.group_key)
        if group is None:
            continue
        slots = [slot for slot in group.departures if slot.when - now >= CATCHABLE]
        if alarm := alarm_by_reminder.get(reminder.id):
            if not alarm.leave_sent:
                closest = next(iter(reminder.candidates(slots, reminder.picked_for)), None)
                messages += _offer(alarm, closest)
        elif reminder.is_due(now):
            day = reminder.next_day(now)
            if trains := reminder.candidates(slots, day):
                alarm = Alarm(
                    id=uuid4(),
                    station_id=STATION_BY_GROUP[group.key],
                    arrow=group.arrow,
                    train=trains[0],
                    reminder_id=reminder.id,
                )
                state.alarms[alarm.id] = alarm
                reminder.picked_for = day
                messages.append(Message(_describe(alarm.arrow, alarm.train), _leave_time(alarm)))
    return messages


def _offer(alarm: Alarm, closest: Train | None) -> list[Message]:
    """Suggest a closer train, once per train. Never switches by itself."""
    if closest is None or closest.tripId == alarm.train.tripId:
        alarm.closer = None
        return []
    is_new = alarm.closer is None or alarm.closer.tripId != closest.tripId
    alarm.closer = closest
    return [Message("Closer train", _describe(alarm.arrow, closest))] if is_new else []


def remove_finished(state: AlarmState, now: datetime) -> bool:
    """Returns whether any train has departed."""
    waiting = {id: alarm for id, alarm in state.alarms.items() if alarm.departs_at + GONE_AFTER > now}
    has_departed = len(waiting) < len(state.alarms)
    state.alarms = waiting
    in_use = {alarm.reminder_id for alarm in state.alarms.values()}
    state.reminders = {
        id: reminder for id, reminder in state.reminders.items() if id in in_use or reminder.next_day(now) is not None
    }
    return has_departed


def _describe(arrow: str, train: Train) -> str:
    return f"{train.line} {arrow} {_clock(train.when)}"


def _leave_time(alarm: Alarm) -> str:
    return f"Leave {_clock(alarm.rings_at)}"


def _clock(moment: datetime) -> str:
    return moment.astimezone(BERLIN).strftime("%H:%M")
