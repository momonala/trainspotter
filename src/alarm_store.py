"""Alarms and reminders on disk, each stored as one JSON document."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from uuid import UUID

from .config import basedir
from .reminders import Alarm
from .reminders import Reminder

DB_PATH = basedir / "data" / "alarms.db"


@dataclass
class AlarmState:
    alarms: dict[UUID, Alarm] = field(default_factory=dict)
    reminders: dict[UUID, Reminder] = field(default_factory=dict)


@contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS alarms (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS reminders (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        yield conn


def _read(conn: sqlite3.Connection) -> AlarmState:
    alarms = [Alarm.model_validate_json(body) for (body,) in conn.execute("SELECT body FROM alarms")]
    reminders = [Reminder.model_validate_json(body) for (body,) in conn.execute("SELECT body FROM reminders")]
    return AlarmState({alarm.id: alarm for alarm in alarms}, {reminder.id: reminder for reminder in reminders})


def read_state() -> AlarmState:
    with _connect(DB_PATH) as conn:
        return _read(conn)


@contextmanager
def edit_state() -> Iterator[AlarmState]:
    """Lock the store, and save whatever the block leaves in the state. Nothing is saved if it raises."""
    with _connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        state = _read(conn)
        yield state
        conn.execute("DELETE FROM alarms")
        conn.execute("DELETE FROM reminders")
        conn.executemany(
            "INSERT INTO alarms VALUES (?, ?)", [(str(a.id), a.model_dump_json()) for a in state.alarms.values()]
        )
        conn.executemany(
            "INSERT INTO reminders VALUES (?, ?)", [(str(r.id), r.model_dump_json()) for r in state.reminders.values()]
        )
        conn.execute("COMMIT")
