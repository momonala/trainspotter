import json
import logging

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from src import push

DEVICE_TOKEN = "ab12" * 16


@pytest.fixture
def signing_key(monkeypatch) -> ec.EllipticCurvePrivateKey:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    monkeypatch.setattr(push, "APNS_KEY", pem.decode())
    monkeypatch.setattr(push, "APNS_KEY_ID", "KEY1234567")
    monkeypatch.setattr(push, "APNS_TEAM_ID", "TEAM123456")
    return key


def test_push_matches_the_apns_contract(signing_key):
    push.save_device_token(DEVICE_TOKEN)
    requests: list[httpx.Request] = []

    def apple(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200)

    push.send_push("Leave now", "S1 ↑ 09:40", transport=httpx.MockTransport(apple))

    [request] = requests
    assert str(request.url) == f"https://api.sandbox.push.apple.com/3/device/{DEVICE_TOKEN}"
    assert request.headers["apns-topic"] == "org.mnalavadi.Hub"
    assert request.headers["apns-push-type"] == "alert"
    assert json.loads(request.content) == {
        "aps": {
            "alert": {"title": "Leave now", "body": "S1 ↑ 09:40"},
            "sound": "default",
            "interruption-level": "time-sensitive",
            "content-available": 1,
            "mutable-content": 1,
        },
        "app": "trainspotter",
    }
    token = request.headers["authorization"].removeprefix("bearer ")
    assert jwt.get_unverified_header(token)["kid"] == "KEY1234567"
    assert jwt.decode(token, signing_key.public_key(), algorithms=["ES256"])["iss"] == "TEAM123456"


def test_waking_hub_does_not_alert(signing_key):
    push.save_device_token(DEVICE_TOKEN)
    requests: list[httpx.Request] = []

    def apple(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200)

    push.wake_hub(transport=httpx.MockTransport(apple))

    [request] = requests
    assert (request.headers["apns-push-type"], request.headers["apns-priority"]) == ("background", "5")
    assert json.loads(request.content) == {"aps": {"content-available": 1}, "app": "trainspotter"}


def _refuse(request: httpx.Request) -> httpx.Response:
    return httpx.Response(410, json={"reason": "Unregistered"})


def _drop(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("offline")


@pytest.mark.parametrize("apple", [_refuse, _drop])
def test_push_problems_are_logged_not_raised(signing_key, caplog, apple):
    push.save_device_token(DEVICE_TOKEN)

    push.send_push("Leave now", transport=httpx.MockTransport(apple))

    assert [r.levelno for r in caplog.records if r.name == "src.push"] == [logging.ERROR]


def test_missing_key_or_phone_does_not_raise(monkeypatch):
    push.send_push("no phone registered")
    push.save_device_token(DEVICE_TOKEN)
    monkeypatch.setattr(push, "APNS_KEY", "")
    push.send_push("no key")
