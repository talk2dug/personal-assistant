"""Apple push notifications to the Jarvis iPhone app (ios_app/).

The app registers its APNs device token with /api/headset/push/register (routes/push.py),
tied to its paired-device row, so revoking the pairing stops its pushes too. Jarvis's own
notifications (setup.build_notifier) then reach the phone as a real notification, which the
Meta glasses also show when Meta AI mirrors the app's notifications to them.

Sending is HTTP/2 to Apple with a token signed by the account's APNs key (a .p8 from the
Apple developer site), so it needs `h2` (httpx's HTTP/2) and `cryptography`. Either one
missing, or no key configured, makes push quietly unavailable rather than breaking notify.

Config (config.json):
  apns_key_path   the AuthKey_XXXXXXXXXX.p8 file, kept outside the synced repo
  apns_key_id     the key's 10-character ID
  apns_team_id    the Apple developer team ID
  apns_topic      the app's bundle ID (default com.talk2dug.jarvis)
"""
from __future__ import annotations

import base64
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS push_devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL,
    token TEXT NOT NULL UNIQUE,
    environment TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_error TEXT
);
"""

HOSTS = {"sandbox": "https://api.sandbox.push.apple.com", "production": "https://api.push.apple.com"}
# Apple refuses a provider token older than an hour and throttles minting new ones too often.
TOKEN_LIFETIME_S = 50 * 60
# Reasons that mean the token is dead for good: forget it rather than retry it forever.
DEAD_TOKEN = {"BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"}


class Unavailable(RuntimeError):
    pass


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def register(db_path: str, device_id: int, token: str, environment: str) -> None:
    """Remember (or refresh) a phone's APNs token. A token moves to whichever device sent it."""
    token = (token or "").strip().lower()
    if not token or len(token) > 200 or any(c not in "0123456789abcdef" for c in token):
        raise ValueError("not an APNs device token")
    if environment not in HOSTS:
        raise ValueError("environment is sandbox or production")
    now = _now()
    with closing(_connect(db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO push_devices (device_id, token, environment, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(token) DO UPDATE SET device_id = excluded.device_id, "
            "environment = excluded.environment, updated_at = excluded.updated_at, last_error = NULL",
            (device_id, token, environment, now, now))


def targets(db_path: str, device_id: int | None = None) -> list[dict]:
    """Registered tokens whose pairing is still live (optionally just one device's)."""
    from .paired_devices import SCHEMA as PAIRING_SCHEMA
    with closing(_connect(db_path)) as conn:
        conn.executescript(PAIRING_SCHEMA)
        rows = conn.execute(
            "SELECT p.token, p.environment, p.device_id FROM push_devices p "
            "JOIN paired_devices d ON d.id = p.device_id WHERE d.revoked_at IS NULL"
            + (" AND p.device_id = ?" if device_id is not None else ""),
            (device_id,) if device_id is not None else ()).fetchall()
    return [dict(r) for r in rows]


def _forget(db_path: str, token: str) -> None:
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("DELETE FROM push_devices WHERE token = ?", (token,))


def _note_error(db_path: str, token: str, error: str) -> None:
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("UPDATE push_devices SET last_error = ? WHERE token = ?", (error[:200], token))


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Sender:
    """Signs provider tokens with the .p8 key and sends over one HTTP/2 connection."""

    def __init__(self, key_path: str, key_id: str, team_id: str, topic: str):
        try:
            import h2  # noqa: F401  (httpx's http2=True needs it)
            import httpx
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        except ImportError as e:
            raise Unavailable(f"push needs the h2 and cryptography packages ({e.name} is missing)") from e
        try:
            with open(key_path, "rb") as fh:
                self._key = serialization.load_pem_private_key(fh.read(), password=None)
        except OSError as e:
            raise Unavailable(f"can't read the APNs key at {key_path}: {e}") from e
        self._sign = lambda data: decode_dss_signature(self._key.sign(data, ec.ECDSA(hashes.SHA256())))
        self._key_id, self._team_id, self.topic = key_id, team_id, topic
        self._client = httpx.Client(http2=True, timeout=10)
        self._lock = threading.Lock()
        self._token, self._token_at = "", 0.0

    def _provider_token(self) -> str:
        with self._lock:
            if time.time() - self._token_at > TOKEN_LIFETIME_S:
                header = _b64(json.dumps({"alg": "ES256", "kid": self._key_id}).encode())
                claims = _b64(json.dumps({"iss": self._team_id, "iat": int(time.time())}).encode())
                r, s = self._sign(f"{header}.{claims}".encode())
                signature = _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
                self._token, self._token_at = f"{header}.{claims}.{signature}", time.time()
            return self._token

    def send(self, token: str, environment: str, title: str, body: str, data: dict | None = None) -> str | None:
        """None when Apple accepted it, else Apple's reason."""
        payload = {"aps": {"alert": {"title": title, "body": body}, "sound": "default"}}
        if data:
            payload["jarvis"] = data
        response = self._client.post(
            f"{HOSTS[environment]}/3/device/{token}", content=json.dumps(payload).encode(),
            headers={"authorization": f"bearer {self._provider_token()}", "apns-topic": self.topic,
                     "apns-push-type": "alert", "apns-priority": "10"})
        if response.status_code == 200:
            return None
        try:
            return response.json().get("reason") or str(response.status_code)
        except ValueError:
            return str(response.status_code)


_sender: Sender | None = None
_sender_failed = ""


def _get_sender(cfg) -> Sender:
    global _sender, _sender_failed
    if _sender is not None:
        return _sender
    key_path, key_id, team_id = (getattr(cfg, "apns_key_path", None), getattr(cfg, "apns_key_id", None),
                                 getattr(cfg, "apns_team_id", None))
    if not (key_path and key_id and team_id):
        raise Unavailable("push isn't set up (apns_key_path, apns_key_id and apns_team_id in config.json)")
    if _sender_failed:
        raise Unavailable(_sender_failed)
    try:
        _sender = Sender(key_path, key_id, team_id, getattr(cfg, "apns_topic", None) or "com.talk2dug.jarvis")
    except Unavailable as e:
        _sender_failed = str(e)          # don't re-read a missing key on every notification
        logger.warning("push notifications unavailable: %s", e)
        raise
    return _sender


def diagnose(cfg, device_id: int) -> str | None:
    """Send one test push to a device; None if Apple took it, else the reason in plain words."""
    devices = targets(cfg.db_path, device_id)
    if not devices:
        return "This phone hasn't registered for push yet. Reopen the app and try again."
    try:
        sender = _get_sender(cfg)
    except Unavailable as e:
        return str(e)
    for d in devices:
        try:
            reason = sender.send(d["token"], d["environment"], "Jarvis", "Push notifications are working, sir.")
        except Exception as e:  # noqa: BLE001
            reason = f"{type(e).__name__}: {e}"
        if reason is None:
            return None
        if reason in DEAD_TOKEN:
            _forget(cfg.db_path, d["token"])
        return f"Apple refused it: {reason}"
    return None


def push(cfg, text: str, title: str = "Jarvis", device_id: int | None = None, data: dict | None = None) -> int:
    """Send `text` to every registered iPhone (or one device's). Returns how many took it.
    Never raises: push is an extra channel, and notify must carry on without it."""
    try:
        devices = targets(cfg.db_path, device_id)
        if not devices:
            return 0
        sender = _get_sender(cfg)
    except Unavailable:
        return 0
    except Exception:  # noqa: BLE001
        logger.exception("push: couldn't prepare")
        return 0
    body = text if len(text) <= 1800 else text[:1799] + "…"      # Apple's payload cap is 4 KB
    sent = 0
    for d in devices:
        try:
            reason = sender.send(d["token"], d["environment"], title, body, data)
        except Exception as e:  # noqa: BLE001
            reason = f"{type(e).__name__}: {e}"
        if reason is None:
            sent += 1
        elif reason in DEAD_TOKEN:
            logger.info("push: forgetting a dead token for device %s (%s)", d["device_id"], reason)
            _forget(cfg.db_path, d["token"])
        else:
            logger.warning("push: device %s refused: %s", d["device_id"], reason)
            _note_error(cfg.db_path, d["token"], reason)
    return sent
