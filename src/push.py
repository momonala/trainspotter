"""Push notifications to the Hub app through the Apple Push Notification service (APNs)."""

import logging
import re
import time

import httpx
import jwt

from .config import basedir
from .env import APNS_KEY
from .env import APNS_KEY_ID
from .env import APNS_TEAM_ID

logger = logging.getLogger(__name__)

# Development-signed builds get sandbox tokens; a TestFlight build needs api.push.apple.com.
APNS_HOST = "https://api.sandbox.push.apple.com"
HUB_BUNDLE_ID = "org.mnalavadi.Hub"
DEVICE_TOKEN_PATH = basedir / "data" / "push_device_token"
EXPIRY_SEC = 10 * 60


def save_device_token(token: str) -> None:
    """Store the phone's push token, replacing the previous one. Raises ValueError if it isn't hex."""
    if not re.fullmatch(r"[0-9a-fA-F]+", token):
        raise ValueError("device token must be a hex string")
    DEVICE_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEVICE_TOKEN_PATH.write_text(token)


def send_push(title: str, body: str = "", transport: httpx.BaseTransport | None = None) -> None:
    """Alert the phone and wake Hub to update its alarms. Failures are only logged."""
    aps = {
        "alert": {"title": title, "body": body},
        "sound": "default",
        "interruption-level": "time-sensitive",
        "content-available": 1,
        "mutable-content": 1,
    }
    _send(aps, {"apns-push-type": "alert", "apns-priority": "10"}, transport)


def wake_hub(transport: httpx.BaseTransport | None = None) -> None:
    """Have Hub update its alarms without alerting. Failures are only logged."""
    _send({"content-available": 1}, {"apns-push-type": "background", "apns-priority": "5"}, transport)


def _send(aps: dict, headers: dict[str, str], transport: httpx.BaseTransport | None) -> None:
    try:
        _post({"aps": aps, "app": "trainspotter"}, headers, transport)
    except (OSError, ValueError, httpx.HTTPError, jwt.PyJWTError) as error:
        logger.error("Failed to push %s: %s", aps, error)


def _post(payload: dict, headers: dict[str, str], transport: httpx.BaseTransport | None) -> None:
    device_token = DEVICE_TOKEN_PATH.read_text()
    now = int(time.time())
    provider_token = jwt.encode(
        {"iss": APNS_TEAM_ID, "iat": now}, APNS_KEY, algorithm="ES256", headers={"kid": APNS_KEY_ID}
    )
    headers = headers | {
        "authorization": f"bearer {provider_token}",
        "apns-topic": HUB_BUNDLE_ID,
        "apns-expiration": str(now + EXPIRY_SEC),
    }
    with httpx.Client(http2=True, timeout=10, transport=transport) as client:
        response = client.post(f"{APNS_HOST}/3/device/{device_token}", json=payload, headers=headers)
    if response.status_code != 200:
        logger.error("APNs refused %s: %s %s", payload["aps"], response.status_code, response.text)
