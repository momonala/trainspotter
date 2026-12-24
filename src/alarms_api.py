"""Alarms and reminders for the Hub app, the only caller allowed."""

import hashlib
import hmac
from datetime import UTC
from datetime import datetime
from uuid import UUID

from flask import Blueprint
from flask import Response
from flask import abort
from flask import jsonify
from flask import request
from pydantic import BaseModel
from pydantic import Field
from pydantic import ValidationError

from .alarm_store import AlarmState
from .alarm_store import edit_state
from .alarm_store import read_state
from .board import DISPLAY
from .env import HUB_SECRET_SHA256
from .push import save_device_token
from .reminders import Alarm
from .reminders import Reminder
from .reminders import Train
from .reminders import first_day

alarms_api = Blueprint("alarms", __name__, url_prefix="/api/alarms")

LINES_BY_GROUP = {group["key"]: group["lines"] for group in DISPLAY["quadrants"]}


class AlarmRequest(BaseModel):
    station_id: str = Field(pattern=r"^[0-9]+$")
    arrow: str
    train: Train
    leave_before_min: int = Field(ge=0, le=60)


@alarms_api.before_request
def _require_hub() -> None:
    """Accept only Hub's Cloudflare Access secret. With no hash configured, nobody gets in."""
    secret = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if not hmac.compare_digest(hashlib.sha256(secret.encode()).hexdigest(), HUB_SECRET_SHA256):
        abort(403)


@alarms_api.errorhandler(ValidationError)
def _invalid(error: ValidationError) -> tuple[Response, int]:
    first = error.errors()[0]
    return jsonify({"error": f"{'.'.join(map(str, first['loc']))}: {first['msg']}"}), 400


def _state_json(state: AlarmState) -> Response:
    alarms = sorted(state.alarms.values(), key=lambda alarm: alarm.train.when)
    reminders = sorted(state.reminders.values(), key=lambda reminder: reminder.target_minute)
    return jsonify(
        {
            "alarms": [
                {
                    "id": str(alarm.id),
                    "station_id": alarm.station_id,
                    "arrow": alarm.arrow,
                    "train": alarm.train.model_copy(update={"when": alarm.departs_at}).model_dump(mode="json"),
                    "closer": alarm.closer.model_dump(mode="json") if alarm.closer else None,
                    "leave_before_min": alarm.leave_before_min,
                    "rings_at": alarm.rings_at.isoformat(),
                }
                for alarm in alarms
            ],
            "reminders": [reminder.model_dump(mode="json", exclude={"picked_for"}) for reminder in reminders],
        }
    )


def _require_group(key: str, line: str | None) -> None:
    if key not in LINES_BY_GROUP or (line is not None and line not in LINES_BY_GROUP[key]):
        abort(400)


@alarms_api.get("")
def get_alarms() -> Response:
    return _state_json(read_state())


@alarms_api.put("/trains/<uuid:alarm_id>")
def set_alarm(alarm_id: UUID) -> Response:
    """Create an alarm, or change an existing one's train or leave time."""
    wanted = AlarmRequest.model_validate(request.get_json())
    with edit_state() as state:
        existing = state.alarms.get(alarm_id)
        state.alarms[alarm_id] = Alarm(
            id=alarm_id,
            station_id=wanted.station_id,
            arrow=wanted.arrow,
            train=wanted.train,
            leave_before_min=wanted.leave_before_min,
            reminder_id=existing.reminder_id if existing else None,
        )
    return _state_json(state)


@alarms_api.delete("/trains/<uuid:alarm_id>")
def delete_alarm(alarm_id: UUID) -> Response:
    with edit_state() as state:
        state.alarms.pop(alarm_id, None)
    return _state_json(state)


@alarms_api.put("/reminders/<uuid:reminder_id>")
def set_reminder(reminder_id: UUID) -> Response:
    """Create or replace a reminder. Replacing one drops the train it had picked."""
    reminder = Reminder.model_validate({**request.get_json(), "id": reminder_id, "day": None, "picked_for": None})
    _require_group(reminder.group_key, reminder.line)
    if not reminder.weekdays:
        reminder.day = first_day(reminder.target_minute, datetime.now(UTC))
    with edit_state() as state:
        _remove_reminder(state, reminder_id)
        state.reminders[reminder_id] = reminder
    return _state_json(state)


@alarms_api.delete("/reminders/<uuid:reminder_id>")
def delete_reminder(reminder_id: UUID) -> Response:
    with edit_state() as state:
        _remove_reminder(state, reminder_id)
    return _state_json(state)


def _remove_reminder(state: AlarmState, reminder_id: UUID) -> None:
    state.reminders.pop(reminder_id, None)
    state.alarms = {id: alarm for id, alarm in state.alarms.items() if alarm.reminder_id != reminder_id}


@alarms_api.post("/push-token")
def set_push_token() -> tuple[Response, int] | Response:
    try:
        save_device_token(request.get_json()["token"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "token must be a hex string"}), 400
    return jsonify({"ok": True})
