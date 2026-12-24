import hashlib
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from uuid import uuid4

import pytest

from src import alarms_api
from src.alarm_store import edit_state
from src.alarm_store import read_state
from src.app import app
from src.reminders import Alarm
from src.reminders import Train

SOON = (datetime.now(UTC) + timedelta(minutes=20)).replace(microsecond=0)
REMINDER = {"group_key": "s1_26_up", "line": "S1", "target_minute": 605, "tolerance_min": 4, "weekdays": [3]}


SECRET = {"Authorization": "Bearer hub"}


@pytest.fixture
def stranger(monkeypatch):
    monkeypatch.setattr(alarms_api, "HUB_SECRET_SHA256", hashlib.sha256(b"hub").hexdigest())
    return app.test_client()


@pytest.fixture
def client(stranger):
    stranger.environ_base["HTTP_AUTHORIZATION"] = SECRET["Authorization"]
    return stranger


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_only_hub_is_let_in(stranger, headers):
    assert stranger.get("/api/alarms", headers=headers).status_code == 403
    assert stranger.put(f"/api/alarms/reminders/{uuid4()}", json=REMINDER, headers=headers).status_code == 403
    assert stranger.post("/api/alarms/push-token", json={"token": "ab"}, headers=headers).status_code == 403


def test_nobody_is_let_in_until_the_hash_is_configured(stranger, monkeypatch):
    monkeypatch.setattr(alarms_api, "HUB_SECRET_SHA256", "")
    assert stranger.get("/api/alarms").status_code == 403
    assert stranger.get("/api/alarms", headers=SECRET).status_code == 403


def train(trip: str, line: str = "S1") -> dict:
    return {
        "station_id": "900110011",
        "arrow": "↑",
        "train": {"tripId": trip, "line": line, "when": SOON.isoformat()},
        "leave_before_min": 7,
    }


def test_alarm_can_be_set_and_deleted(client):
    url = f"/api/alarms/trains/{uuid4()}"
    client.put(url, json=train("a"))
    [alarm] = client.get("/api/alarms").get_json()["alarms"]
    assert alarm["train"]["tripId"] == "a"
    assert datetime.fromisoformat(alarm["rings_at"]) == SOON - timedelta(minutes=7, seconds=59)
    assert client.delete(url).get_json()["alarms"] == []


def test_extra_time_moves_an_alarm_that_is_already_set(client):
    url = f"/api/alarms/trains/{uuid4()}"
    client.put(url, json=train("a"))
    [alarm] = client.put(url, json=train("a") | {"leave_before_min": 9}).get_json()["alarms"]
    assert alarm["leave_before_min"] == 9
    assert datetime.fromisoformat(alarm["rings_at"]) == SOON - timedelta(minutes=9, seconds=59)


@pytest.mark.parametrize("change", [{"station_id": "../stops"}, {"leave_before_min": -1}, {"leave_before_min": 61}])
def test_impossible_alarms_are_refused(client, change):
    assert client.put(f"/api/alarms/trains/{uuid4()}", json=train("a") | change).status_code == 400
    assert read_state().alarms == {}


def test_hub_gets_the_latest_departure_but_the_same_ring_time(client):
    alarm = Alarm(id=uuid4(), station_id="900110011", arrow="↑", train=Train(tripId="a", line="S1", when=SOON))
    alarm.moved_to = SOON + timedelta(minutes=1)
    with edit_state() as state:
        state.alarms[alarm.id] = alarm
    [sent] = client.get("/api/alarms").get_json()["alarms"]
    assert datetime.fromisoformat(sent["train"]["when"]) == SOON + timedelta(minutes=1)
    assert datetime.fromisoformat(sent["rings_at"]) == SOON - timedelta(minutes=7, seconds=59)


def test_switching_keeps_the_alarm_with_its_reminder(client):
    alarm_id, reminder_id = uuid4(), uuid4()
    client.put(f"/api/alarms/reminders/{reminder_id}", json=REMINDER)
    first, closer = Train(tripId="a", line="S1", when=SOON), Train(tripId="b", line="S1", when=SOON)
    with edit_state() as state:
        state.alarms[alarm_id] = Alarm(
            id=alarm_id,
            station_id="900110011",
            arrow="↑",
            train=first,
            reminder_id=reminder_id,
            closer=closer,
            leave_sent=True,
        )
    client.put(f"/api/alarms/trains/{alarm_id}", json=train("b"))

    alarm = read_state().alarms[alarm_id]
    assert (alarm.train.tripId, alarm.reminder_id, alarm.closer, alarm.leave_sent) == ("b", reminder_id, None, False)

    assert client.delete(f"/api/alarms/reminders/{reminder_id}").get_json() == {"alarms": [], "reminders": []}


def test_only_one_time_reminders_get_a_date(client):
    repeating = client.put(f"/api/alarms/reminders/{uuid4()}", json=REMINDER).get_json()["reminders"]
    assert [r["day"] for r in repeating] == [None]
    once = client.put(f"/api/alarms/reminders/{uuid4()}", json=REMINDER | {"weekdays": []}).get_json()["reminders"]
    assert any(r["day"] for r in once)


@pytest.mark.parametrize("change", [{"tolerance_min": 26}, {"group_key": "gone"}, {"line": "U8"}])
def test_impossible_reminders_are_refused(client, change):
    assert client.put(f"/api/alarms/reminders/{uuid4()}", json=REMINDER | change).status_code == 400
    assert read_state().reminders == {}


@pytest.mark.parametrize(("body", "status"), [({"token": "ab12"}, 200), ({"token": "../x"}, 400), ({}, 400)])
def test_push_token(client, body, status):
    assert client.post("/api/alarms/push-token", json=body).status_code == status
