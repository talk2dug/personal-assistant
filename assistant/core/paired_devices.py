"""Paired devices: personal clients (the Quest 3 headset first) that act as the owner.

Every other client authenticates as something shared: the web UI with a password session,
the Pi terminals with one static device key that any terminal in any room holds -- which is
why /api/devices/{id}/turn gates on camera presence before it treats a speaker as the owner.
A headset on Jack's face is a different thing: personal, carried anywhere, and it talks to
the full owner Jarvis. It gets its own credential, one per device, revocable on its own.

Pairing is a device flow, because typing on a headset is miserable:

1. the headset asks to pair (request_pairing) and shows a six-digit code;
2. Jack approves that code from somewhere he is already logged in (approve);
3. the headset, polling with a secret only it holds (poll), collects its token once.

Only a SHA-256 of a token is stored, so a copy of jarvis.db can't be replayed as a headset.
A pending request lives ten minutes, and the code is useless without the owner's approval.
"""
import hashlib
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS paired_devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS pairing_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    code TEXT NOT NULL,
    poll_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    approved_user_id INTEGER,
    device_id INTEGER
);
"""

REQUEST_TTL = timedelta(minutes=10)
# Unauthenticated callers can open requests, so cap how many may be waiting at once.
MAX_PENDING = 5


class PairingError(ValueError):
    pass


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _pending(conn, now: datetime):
    return conn.execute(
        "SELECT * FROM pairing_requests WHERE device_id IS NULL AND expires_at > ?",
        (now.isoformat(),)).fetchall()


def request_pairing(db_path: str, name: str) -> dict:
    """A device asks to be paired. Returns the code to show and the secret to poll with."""
    name = (name or "").strip()[:60] or "device"
    now = _now()
    with closing(_connect(db_path)) as conn:
        conn.execute("DELETE FROM pairing_requests WHERE expires_at <= ? AND device_id IS NULL",
                     (now.isoformat(),))
        pending = _pending(conn, now)
        if len(pending) >= MAX_PENDING:
            raise PairingError("too many pairing requests waiting; try again in a few minutes")
        taken = {row["code"] for row in pending}
        code = f"{secrets.randbelow(10 ** 6):06d}"
        while code in taken:
            code = f"{secrets.randbelow(10 ** 6):06d}"
        poll_secret = secrets.token_urlsafe(24)
        cur = conn.execute(
            "INSERT INTO pairing_requests (name, code, poll_hash, created_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (name, code, _hash(poll_secret), now.isoformat(), (now + REQUEST_TTL).isoformat()))
        conn.commit()
        return {"request_id": cur.lastrowid, "code": code, "poll_secret": poll_secret,
                "expires_in": int(REQUEST_TTL.total_seconds())}


def pending_requests(db_path: str) -> list[dict]:
    with closing(_connect(db_path)) as conn:
        return [{"code": r["code"], "name": r["name"], "expires_at": r["expires_at"]}
                for r in _pending(conn, _now()) if r["approved_user_id"] is None]


def approve(db_path: str, code: str, user_id: int) -> str | None:
    """The owner approves a code. Returns the device's name, or None for no such code."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    with closing(_connect(db_path)) as conn:
        row = next((r for r in _pending(conn, _now()) if r["code"] == code), None)
        if row is None:
            return None
        conn.execute("UPDATE pairing_requests SET approved_user_id = ? WHERE id = ?", (user_id, row["id"]))
        conn.commit()
        return row["name"]


def poll(db_path: str, request_id: int, poll_secret: str) -> dict:
    """The device checks on its request. Hands the token over exactly once, on approval."""
    now = _now()
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT * FROM pairing_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None or not secrets.compare_digest(row["poll_hash"], _hash(poll_secret or "")):
            return {"status": "unknown"}
        if row["device_id"] is not None:
            return {"status": "claimed"}
        if row["expires_at"] <= now.isoformat():
            return {"status": "expired"}
        if row["approved_user_id"] is None:
            return {"status": "pending"}
        token = secrets.token_urlsafe(32)
        cur = conn.execute(
            "INSERT INTO paired_devices (user_id, name, token_hash, created_at) VALUES (?, ?, ?, ?)",
            (row["approved_user_id"], row["name"], _hash(token), now.isoformat()))
        conn.execute("UPDATE pairing_requests SET device_id = ? WHERE id = ?", (cur.lastrowid, row["id"]))
        conn.commit()
        return {"status": "approved", "token": token, "device_id": cur.lastrowid}


def issue_token(db_path: str, user_id: int, name: str) -> str:
    """Pair without the device flow -- for test clients run on the server itself."""
    token = secrets.token_urlsafe(32)
    with closing(_connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO paired_devices (user_id, name, token_hash, created_at) VALUES (?, ?, ?, ?)",
            (user_id, name, _hash(token), _now().isoformat()))
        conn.commit()
    return token


def resolve_token(db_path: str, token: str) -> dict | None:
    """{"user_id", "device_id", "name"} for a live token, else None. Marks it seen."""
    if not token:
        return None
    with closing(_connect(db_path)) as conn:
        row = conn.execute(
            "SELECT * FROM paired_devices WHERE token_hash = ? AND revoked_at IS NULL",
            (_hash(token),)).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE paired_devices SET last_seen_at = ? WHERE id = ?", (_now().isoformat(), row["id"]))
        conn.commit()
        return {"user_id": row["user_id"], "device_id": row["id"], "name": row["name"]}


def list_devices(db_path: str, user_id: int) -> list[dict]:
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT id, name, created_at, last_seen_at FROM paired_devices"
            " WHERE user_id = ? AND revoked_at IS NULL ORDER BY id", (user_id,)).fetchall()
        return [dict(r) for r in rows]


def revoke(db_path: str, user_id: int, device_id: int) -> bool:
    with closing(_connect(db_path)) as conn:
        cur = conn.execute(
            "UPDATE paired_devices SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
            (_now().isoformat(), device_id, user_id))
        conn.commit()
        return cur.rowcount > 0
