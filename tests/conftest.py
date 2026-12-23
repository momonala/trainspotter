import pytest

from src import alarm_store
from src import push


@pytest.fixture(autouse=True)
def phone_data(tmp_path, monkeypatch):
    """Keeps alarms and the push token out of the real data folder."""
    monkeypatch.setattr(alarm_store, "DB_PATH", tmp_path / "alarms.db")
    monkeypatch.setattr(push, "DEVICE_TOKEN_PATH", tmp_path / "push_device_token")
