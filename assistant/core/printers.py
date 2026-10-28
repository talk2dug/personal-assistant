"""Jack's 3D printers: five Anycubic Kobra 3s running Rinkhals, each on Tailscale.

2026-10-24: three at home (kobra3-164/166/168, joined that day) and two at his office
(kobra-1 and "rockchip" -- Rinkhals' default hostname), each with Tailscale running ON THE
PRINTER (Rinkhals Tailscale app). Not a subnet router: jarvisbox's accept-routes stays off
(see the simrig private-instance note), so every printer is its own tailnet node.

Each one runs Moonraker on :7125 -- Anycubic's "gklib" Klipper fork behind Rinkhals -- and a
web UI on :80/:4408/:4409 with an mjpeg webcam at /webcam/?action=snapshot|stream (503 until a
camera is plugged in; he is adding them).

Discovery is by tailnet: any linux peer that answers Moonraker's /printer/info is a printer,
so a sixth one needs no code. A printer that has been seen stays known while it's offline
(the office closes for the weekend).
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone

import cv2
import numpy as np

logger = logging.getLogger(__name__)

TAILSCALE = r"C:\Program Files\Tailscale\tailscale.exe"
MOONRAKER_PORT = 7125
WEB_PORT = 80
TIMEOUT = 6

# Where each one lives, from Jack (2026-10-24). Discovery fills in anything not listed here.
KNOWN = {
    "kobra3-164": "home", "kobra3-166": "home", "kobra3-168": "home",
    "kobra-1": "office", "rockchip": "office",
}

TABLE = """CREATE TABLE IF NOT EXISTS printers (
    name TEXT PRIMARY KEY,          -- tailnet hostname, lower case
    host TEXT NOT NULL,             -- Tailscale IP
    dns TEXT,
    model TEXT,
    location TEXT,                  -- home | office | ...
    online INTEGER NOT NULL DEFAULT 0,
    camera INTEGER NOT NULL DEFAULT 0,
    state TEXT,                     -- last seen print state
    filename TEXT,
    last_seen TEXT,
    updated_at TEXT)"""

# Moonraker print_stats.state -> what Jarvis says
STATES = {"standby": "idle", "printing": "printing", "paused": "paused", "complete": "finished",
          "cancelled": "cancelled", "error": "error"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# print_farm.py's columns: the filament loaded, whether he has said the bed is clear, the job on it
FARM_COLUMNS = {"material": "TEXT", "bed_clear": "INTEGER NOT NULL DEFAULT 0", "job_id": "INTEGER",
                # how far to turn its camera picture, degrees clockwise (168's is mounted on its side)
                "cam_rotate": "INTEGER NOT NULL DEFAULT 0",
                # first-layer Z offset in mm (negative = nozzle closer), applied by print_farm.hold_mesh
                "z_offset": "REAL NOT NULL DEFAULT 0"}


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(TABLE)
    have = {r[1] for r in conn.execute("PRAGMA table_info(printers)")}
    for col, decl in FARM_COLUMNS.items():
        if col not in have:
            conn.execute(f"ALTER TABLE printers ADD COLUMN {col} {decl}")
    return conn


def all_printers(db_path: str) -> list[dict]:
    with closing(_conn(db_path)) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM printers ORDER BY location, name")]


def find(db_path: str, ref: str | None) -> dict | None:
    """A printer from how he'd say it: "kobra3-166", "166", "kobra 1", "rockchip"."""
    if not ref:
        return None
    want = "".join(ch for ch in ref.lower() if ch.isalnum())
    printers = all_printers(db_path)
    for p in printers:
        if "".join(ch for ch in p["name"] if ch.isalnum()) == want:
            return p
    hits = [p for p in printers if want and want in "".join(ch for ch in p["name"] if ch.isalnum())]
    if len(hits) == 1:
        return hits[0]
    digits = "".join(ch for ch in want if ch.isdigit())
    hits = [p for p in printers if digits and p["name"].endswith(digits)]
    return hits[0] if len(hits) == 1 else None


# --- talking to one printer ---------------------------------------------------------------

def _http(method: str, url: str, timeout: float = TIMEOUT, **kw):
    import httpx
    return httpx.request(method, url, timeout=timeout, **kw)


def moonraker(host: str, path: str, method: str = "GET", timeout: float = TIMEOUT, **kw) -> dict:
    r = _http(method, f"http://{host}:{MOONRAKER_PORT}{path}", timeout=timeout, **kw)
    r.raise_for_status()
    return r.json().get("result", {})


def info(host: str, timeout: float = 3) -> dict | None:
    """Moonraker's /printer/info, or None if nothing printer-shaped answers."""
    try:
        res = moonraker(host, "/printer/info", timeout=timeout)
    except Exception:                                               # noqa: BLE001
        return None
    return res if isinstance(res, dict) and "state" in res else None


QUERY = "/printer/objects/query?print_stats&extruder&heater_bed&display_status&virtual_sdcard&webhooks&gcode_move"


def status(printer: dict) -> dict:
    """What it's doing right now. Never raises: an unreachable printer is a status too."""
    out = {"name": printer["name"], "location": printer.get("location"), "model": printer.get("model")}
    try:
        st = moonraker(printer["host"], QUERY).get("status", {})
    except Exception as exc:                                        # noqa: BLE001
        return {**out, "online": False, "state": "offline", "why": type(exc).__name__}
    ps, sd = st.get("print_stats", {}), st.get("virtual_sdcard", {})
    hooks = st.get("webhooks", {})
    state = STATES.get(ps.get("state"), ps.get("state") or "unknown")
    if hooks.get("state") not in (None, "ready"):
        state = "error" if hooks.get("state") in ("error", "shutdown") else "starting"
    progress = st.get("display_status", {}).get("progress")
    if progress is None:
        progress = sd.get("progress")
    progress = float(progress or 0)
    elapsed = float(ps.get("print_duration") or 0)
    remaining = None
    if state in ("printing", "paused") and progress > 0.01:
        remaining = max(0, round(elapsed / progress - elapsed))
    layer = (ps.get("info") or {})
    ext, bed = st.get("extruder", {}), st.get("heater_bed", {})
    move = st.get("gcode_move", {})
    return {**out, "flow": round(float(move.get("extrude_factor") or 1), 3),
            "speed": round(float(move.get("speed_factor") or 1), 3), "online": True, "state": state, "message": ps.get("message") or hooks.get("state_message"),
            "file": ps.get("filename") or None,
            "progress": 100.0 if state == "finished" else (
                round(progress * 100, 1) if state in ("printing", "paused") else None),
            "elapsed_min": round(elapsed / 60) if elapsed else None,
            "remaining_min": round(remaining / 60) if remaining is not None else None,
            "layer": layer.get("current_layer"), "layers": layer.get("total_layer") or None,
            "filament": sd.get("filament_type") or None,
            "nozzle": {"temp": round(ext.get("temperature", 0)), "target": round(ext.get("target", 0))},
            "bed": {"temp": round(bed.get("temperature", 0)), "target": round(bed.get("target", 0))}}


def fleet(db_path: str) -> list[dict]:
    """Every known printer's status, asked in parallel (an offline one costs its timeout once)."""
    printers = all_printers(db_path)
    if not printers:
        return []
    with ThreadPoolExecutor(max_workers=len(printers)) as pool:
        return list(pool.map(status, printers))


def files(printer: dict, limit: int = 30) -> list[dict]:
    res = moonraker(printer["host"], "/server/files/list?root=gcodes")
    res = sorted(res if isinstance(res, list) else [], key=lambda f: f.get("modified", 0), reverse=True)
    return [{"file": f["path"], "size_mb": round(f.get("size", 0) / 1e6, 1),
             "modified": datetime.fromtimestamp(f.get("modified", 0), timezone.utc).isoformat()}
            for f in res[:limit]]


def upload(printer: dict, path: str) -> str:
    """Send a gcode file to the printer's storage; returns its name there."""
    with open(path, "rb") as fh:
        res = moonraker(printer["host"], "/server/files/upload", method="POST", timeout=300,
                        files={"file": (os.path.basename(path), fh, "application/octet-stream")},
                        data={"root": "gcodes"})
    return (res.get("item") or {}).get("path") or os.path.basename(path)


ACTIONS = {"pause": "/printer/print/pause", "resume": "/printer/print/resume",
           "cancel": "/printer/print/cancel", "start": "/printer/print/start"}


def gcode(host: str, script: str, timeout: float = 30) -> None:
    moonraker(host, "/printer/gcode/script", method="POST", params={"script": script}, timeout=timeout)


def _start(host: str, filename: str) -> dict:
    """Start a print, with the two Rinkhals workarounds print-station learned the hard way
    (printer-service.js startPrint):
    - 10101 "已存在打印任务": a stale job blocks the start. If the printer is really idle,
      cancel it, wait, try again.
    - 11503 "filament hub not exist": Rinkhals routes print/start through the ACE hub and fails
      when none is attached. SDCARD_PRINT_BEGIN through Klipper goes round it.
    Either way the last resort is SDCARD_PRINT_BEGIN."""
    import time
    import httpx
    try:
        moonraker(host, ACTIONS["start"], method="POST", params={"filename": filename})
        return {"ok": True, "action": "start", "file": filename}
    except httpx.HTTPStatusError as exc:
        why = exc.response.text
    if "10101" in why or "已存在打印任务" in why:
        st = moonraker(host, "/printer/objects/query?print_stats").get("status", {}).get("print_stats", {})
        if st.get("state") in ("printing", "paused"):
            raise RuntimeError(f"it is already {st['state']} -- finish or cancel that first")
        moonraker(host, ACTIONS["cancel"], method="POST")
        time.sleep(1.5)
        try:
            moonraker(host, ACTIONS["start"], method="POST", params={"filename": filename})
            return {"ok": True, "action": "start", "file": filename, "note": "cleared a stale job first"}
        except httpx.HTTPStatusError as exc:
            why = exc.response.text
    elif "filament hub" not in why and "11503" not in why:
        raise RuntimeError(f"the printer refused: {why[:200]}")
    gcode(host, f'SDCARD_PRINT_BEGIN FILENAME="{filename}"')
    return {"ok": True, "action": "start", "file": filename, "note": "started through SDCARD_PRINT_BEGIN"}


def last_start_settings(host: str) -> tuple[str, dict] | None:
    """(log line, task_settings) of the last print Rinkhals started through Anycubic's MQTT, from the
    tail of moonraker.log. task_settings.auto_leveling is what makes the firmware probe the bed --
    it comes from Rinkhals' "Auto leveling when starting prints" (Moonraker app setting, off by default)."""
    import json
    r = _http("GET", f"http://{host}:{MOONRAKER_PORT}/server/files/logs/moonraker.log",
              headers={"Range": "bytes=-200000"}, timeout=30)
    r.raise_for_status()
    for line in reversed(r.text.splitlines()):
        if "[Kobra] print data :" in line:
            try:
                data = json.loads(line.split("[Kobra] print data :", 1)[1])
            except ValueError:
                return line, {}
            return line, data.get("task_settings") or {}
    return None


def act(host: str, action: str, filename: str | None = None) -> dict:
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {sorted(ACTIONS)}")
    if action == "start":
        if not filename:
            raise ValueError("start needs the file to print")
        return _start(host, filename)
    moonraker(host, ACTIONS[action], method="POST")
    return {"ok": True, "action": action, "file": filename}


# --- cameras ------------------------------------------------------------------------------

def snapshot_url(printer: dict) -> str:
    return f"http://{printer['host']}:{WEB_PORT}/webcam/?action=snapshot"


def stream_url(printer: dict) -> str:
    return f"http://{printer['host']}:{WEB_PORT}/webcam/?action=stream"


def snapshot(printer: dict) -> bytes | None:
    """A JPEG from the printer's camera, or None (503 until a camera is plugged in)."""
    try:
        r = _http("GET", snapshot_url(printer), timeout=TIMEOUT)
    except Exception:                                               # noqa: BLE001
        return None
    if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
        return rotated(r.content, printer.get("cam_rotate") or 0)
    return None


def rotated(jpeg: bytes, degrees: int) -> bytes:
    """A camera JPEG turned the way the camera is mounted (degrees clockwise: 0, 90, 180, 270)."""
    turn = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}.get(int(degrees) % 360)
    if turn is None:
        return jpeg
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return jpeg
    ok, buf = cv2.imencode(".jpg", cv2.rotate(img, turn), [cv2.IMWRITE_JPEG_QUALITY, 88])
    return buf.tobytes() if ok else jpeg


# ffmpeg -vf for the same turn, for the live stream (routes/cameras.py)
STREAM_TURN = {90: "transpose=1", 180: "hflip,vflip", 270: "transpose=2"}


def set_z_offset(db_path: str, name: str, mm: float) -> None:
    if not -1.0 <= float(mm) <= 1.0:
        raise ValueError("a first-layer Z offset is within +-1 mm")
    with closing(_conn(db_path)) as conn:
        conn.execute("UPDATE printers SET z_offset = ? WHERE name = ?", (round(float(mm), 3), name))
        conn.commit()


def set_cam_rotate(db_path: str, name: str, degrees: int) -> None:
    if int(degrees) % 360 not in (0, 90, 180, 270):
        raise ValueError("turn the camera by 0, 90, 180 or 270 degrees")
    with closing(_conn(db_path)) as conn:
        conn.execute("UPDATE printers SET cam_rotate = ? WHERE name = ?", (int(degrees) % 360, name))
        conn.commit()


CAMERA_PREFIX = "printer-"


def _sync_camera(db_path: str, printer: dict, has_camera: bool) -> None:
    """A printer's camera joins Jarvis's camera list the moment it works ("show me the 166
    camera"), and leaves it when it stops. Printer cameras are not house cameras: camera_watch
    skips the printer- prefix (no person detection on a print bed)."""
    from . import vision
    key = CAMERA_PREFIX + printer["name"]
    if has_camera:
        vision.add_camera(db_path, key, f"{printer['name']} printer", stream_url(printer), kind="mjpeg",
                          location=f"{printer['name']} printer", recordable=False)
    elif vision.get_camera(db_path, key):
        with closing(sqlite3.connect(db_path, timeout=10)) as conn:
            conn.execute("UPDATE cameras SET enabled = 0 WHERE key = ?", (key,))
            conn.commit()


# --- discovery ----------------------------------------------------------------------------

def tailnet_peers() -> list[dict]:
    out = subprocess.run([TAILSCALE, "status", "--json"], capture_output=True, text=True, timeout=20,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    data = json.loads(out.stdout or "{}")
    return [{"name": (p.get("HostName") or "").lower(), "host": (p.get("TailscaleIPs") or [None])[0],
             "dns": (p.get("DNSName") or "").rstrip("."), "online": bool(p.get("Online")), "os": p.get("OS")}
            for p in (data.get("Peer") or {}).values()]


def _looks_like_printer(name: str) -> bool:
    return name.startswith("kobra") or name == "rockchip" or name in KNOWN


def discover(db_path: str, peers: list[dict] | None = None) -> list[dict]:
    """Bring the printer list up to date from the tailnet. Returns what changed."""
    peers = tailnet_peers() if peers is None else peers
    known = {p["name"]: p for p in all_printers(db_path)}
    candidates = [p for p in peers if p.get("host") and p.get("os") == "linux"
                  and (p["online"] or p["name"] in known or _looks_like_printer(p["name"]))]
    with ThreadPoolExecutor(max_workers=max(1, len(candidates))) as pool:
        infos = list(pool.map(lambda p: info(p["host"]) if p["online"] else None, candidates))
    changed = []
    with closing(_conn(db_path)) as conn:
        for peer, inf in zip(candidates, infos):
            is_printer = inf is not None or peer["name"] in known or _looks_like_printer(peer["name"])
            if not is_printer:
                continue
            row = known.get(peer["name"], {})
            model = (inf or {}).get("device_type") or row.get("model")
            location = row.get("location") or KNOWN.get(peer["name"])
            online = int(inf is not None)
            conn.execute(
                """INSERT INTO printers (name, host, dns, model, location, online, last_seen, updated_at)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(name) DO UPDATE SET host = excluded.host, dns = excluded.dns,
                       model = COALESCE(excluded.model, printers.model),
                       location = COALESCE(printers.location, excluded.location),
                       online = excluded.online,
                       last_seen = CASE WHEN excluded.online = 1 THEN excluded.last_seen ELSE printers.last_seen END,
                       updated_at = excluded.updated_at""",
                (peer["name"], peer["host"], peer["dns"], model, location, online, _now(), _now()))
            if peer["name"] not in known:
                changed.append({"added": peer["name"], "model": model, "location": location})
            elif bool(row.get("online")) != bool(online):
                changed.append({"name": peer["name"], "online": bool(online)})
        conn.commit()
    return changed


def set_location(db_path: str, name: str, location: str) -> bool:
    with closing(_conn(db_path)) as conn:
        cur = conn.execute("UPDATE printers SET location = ? WHERE name = ?", (location.strip().lower(), name))
        conn.commit()
        return cur.rowcount > 0


# --- the watch: finished / failed prints, cameras appearing ------------------------------

DONE = {"finished": "finished", "cancelled": "was cancelled", "error": "stopped with an error"}


def _loaded_guess(st: dict) -> str | None:
    """The filament a printer probably has loaded, from the last file it printed (its name says
    rapid_petg / pla..., Moonraker says the type). He corrects it with set_material."""
    from .print_farm import MATERIALS, norm_material
    name = (st.get("file") or "").lower()
    for m in sorted(MATERIALS, key=len, reverse=True):
        if m in name:
            return m
    return norm_material(st.get("filament"))


def watch_tick(db_path: str, say=None) -> list[str]:
    """Every few minutes: refresh the list, note each printer's state, and tell him when a print
    ends (finished / cancelled / error) or a printer drops off mid-print. Returns what was said."""
    try:
        discover(db_path)
    except Exception:                                               # noqa: BLE001
        logger.exception("printers: tailnet discovery failed")
    said = []
    printers = {p["name"]: p for p in all_printers(db_path)}
    for st in fleet(db_path):
        p = printers[st["name"]]
        before, now = p.get("state"), st["state"]
        line = None
        if before in ("printing", "paused") and now in DONE:
            line = f"{p['name']} ({p.get('location') or '?'}) {DONE[now]}: {p.get('filename') or st.get('file') or 'its print'}"
            if now == "error" and st.get("message"):
                line += f" -- {st['message']}"
        elif before == "printing" and now == "offline":
            line = f"{p['name']} ({p.get('location') or '?'}) went offline in the middle of {p.get('filename') or 'a print'}"
        if line and before in ("printing", "paused") and now in DONE:
            try:
                from . import print_farm
                line += print_farm.on_print_end(db_path, p, now)
            except Exception:                                       # noqa: BLE001
                logger.exception("printers: closing the farm job on %s failed", p["name"])
        if line:
            said.append(line)
            if say is not None:
                try:
                    say("printer", line, "normal")
                except Exception:                                   # noqa: BLE001
                    logger.exception("printers: could not send %r", line)
        has_camera = False
        if st["online"]:
            has_camera = snapshot(p) is not None
            if has_camera != bool(p.get("camera")):
                try:
                    _sync_camera(db_path, p, has_camera)
                except Exception:                                   # noqa: BLE001
                    logger.exception("printers: camera sync failed for %s", p["name"])
        if not p.get("material") and st.get("online"):
            guess = _loaded_guess(st)
            if guess:
                with closing(_conn(db_path)) as conn:
                    conn.execute("UPDATE printers SET material = ? WHERE name = ? AND material IS NULL", (guess, p["name"]))
                    conn.commit()
        with closing(_conn(db_path)) as conn:
            conn.execute("UPDATE printers SET state = ?, filename = COALESCE(?, filename), online = ?, camera = ?, "
                         "updated_at = ? WHERE name = ?",
                         (now, st.get("file"), int(st["online"]), int(has_camera if st["online"] else p.get("camera") or 0),
                          _now(), p["name"]))
            conn.commit()
    return said
