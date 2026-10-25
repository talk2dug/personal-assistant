"""Watching prints for failure through the printers' cameras.

Ported from print-station's server/modules/print-monitor.js (2026-10-24; Jack: "we were working
on AI to detect bad prints and self adjust"). Its prompt and failure list carry over. What it
got wrong does not: it alerted on ONE bad frame (one blurry frame of a moving toolhead and he
was told the print had failed) and it never acted -- it watched spaghetti grow and sent a
message. Here:

- two bad frames in a row before anything happens;
- spaghetti or the print coming off the bed, seen twice at high confidence, PAUSES the printer
  (setting printers.auto_pause; pausing is reversible, a nest of plastic round the nozzle is not);
- anything else bad is a message, once per print per kind of fault.

- and it ADJUSTS the running print (Jack, 2026-10-24: "build that"): stringing -> nozzle down
  5 C, under-extrusion -> flow up 5%, warping -> bed up 5 C. Each step is bounded by the
  filament's safe range, at most three per setting per print, six minutes apart so the last one
  can show; every step is a message. A print that FINISHES carries its settled changes into the
  next slice for that printer and filament (print_farm.learn). Setting printers.self_adjust
  "0" = tell him, don't touch.

How often it looks: every 20 seconds while a print is young (first 20 minutes or first 10
layers -- where prints fail), every minute after (Jack: "increase how often jobs are looked at,
especially in the beginning").

Runs only while a printer is printing and has a camera (printers.py registers cameras as they
appear). The vision model is simrig's (gpu_bridge "vision"); while simrig is reserved for
racing the watch skips rather than queueing a backlog of stale frames.
"""
from __future__ import annotations

import base64
import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from . import db as core_db, printers

logger = logging.getLogger(__name__)

PROMPT = """You are a 3D print quality inspector analyzing a webcam image of an active 3D print.

Analyze the image and assess for these specific failure modes:

1. Spaghetti -- filament not adhering, creating a tangled mess of plastic strings
2. Layer Shift -- visible horizontal displacement where layers don't align
3. Warping -- corners or edges lifting from the print bed
4. Stringing -- thin strings of filament between parts that shouldn't be connected
5. Under-extrusion -- gaps, thin walls, or missing layers
6. Bed Adhesion Failure -- print detaching from the build plate
7. Blob/Zit -- excess material buildup in spots

For each issue, rate confidence 0.0 to 1.0 (0 = not present, 1 = clearly visible). If the image
shows no print yet (an empty bed, the first layer going down) every score is 0.

Also provide:
- overall_quality: 0.0 (total failure) to 1.0 (perfect print)
- needs_attention: true/false (should the operator check this print?)
- summary: one sentence describing the print status

Respond ONLY in this exact JSON format, no other text:
{"spaghetti":0.0,"layer_shift":0.0,"warping":0.0,"stringing":0.0,"under_extrusion":0.0,"bed_adhesion_failure":0.0,"blob":0.0,"overall_quality":0.0,"needs_attention":false,"summary":"description"}"""

EARLY_MIN, EARLY_LAYERS = 20, 10
EARLY_EVERY, LATER_EVERY = 20, 60               # seconds between looks at one printer

SELF_ADJUST_KEY = "printers.self_adjust"         # "0" = alerts only
# fault -> (setting, step). Nozzle and bed in C, flow in percentage points.
ADJUST = {"stringing": ("nozzle", -5), "under_extrusion": ("flow", 5), "warping": ("bed", 5)}
MAX_STEPS = 3
COOLDOWN_S = 6 * 60
NOZZLE_RANGE = {"PLA": (190, 230), "PETG": (220, 260), "ABS": (230, 260), "TPU": (205, 235)}
BED_MAX = {"PLA": 70, "PETG": 90, "ABS": 110, "TPU": 60}
FLOW_RANGE = (90, 115)

FAULTS = ("spaghetti", "layer_shift", "warping", "stringing", "under_extrusion", "bed_adhesion_failure", "blob")
STOPPERS = ("spaghetti", "bed_adhesion_failure")   # pause for these
BAD = 0.7                                           # a fault this sure counts as seen
STOP = 0.8                                          # ...and this sure, twice, pauses
AUTO_PAUSE_KEY = "printers.auto_pause"              # "0" turns pausing off; alerts continue
NAMES = {"spaghetti": "spaghetti", "layer_shift": "a layer shift", "warping": "warping",
         "stringing": "stringing", "under_extrusion": "under-extrusion",
         "bed_adhesion_failure": "the print coming off the bed", "blob": "blobs"}

TABLE = """CREATE TABLE IF NOT EXISTS print_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, printer TEXT NOT NULL, file TEXT, at TEXT NOT NULL,
    scores TEXT, summary TEXT, bad TEXT, action TEXT)"""
ADJ_TABLE = """CREATE TABLE IF NOT EXISTS print_adjustments (
    id INTEGER PRIMARY KEY AUTOINCREMENT, printer TEXT NOT NULL, file TEXT, job_id INTEGER,
    at TEXT NOT NULL, fault TEXT, setting TEXT, before REAL, after REAL)"""
KEEP = 2000


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(TABLE)
    conn.execute(ADJ_TABLE)
    return conn


def context_line(st: dict) -> str:
    layer, layers, mins = st.get("layer"), st.get("layers"), st.get("elapsed_min")
    bits = []
    if layer:
        bits.append(f"layer {layer}" + (f" of {layers}" if layers else ""))
    if mins is not None:
        bits.append(f"{mins} minutes in")
    line = f"\n\nContext: this print is on {', '.join(bits)}." if bits else ""
    if young(st):
        line += (" These are the first layers: look hardest at whether the first layer is sticking "
                 "(bed_adhesion_failure) and whether corners are lifting (warping).")
    return line


def young(st: dict) -> bool:
    mins, layer = st.get("elapsed_min"), st.get("layer")
    return (mins is not None and mins < EARLY_MIN) or (layer is not None and 0 < layer <= EARLY_LAYERS)


def score(bridge, jpeg: bytes, st: dict | None = None) -> dict:
    job = bridge.run_sync("printers", "vision", PROMPT + context_line(st or {}), images=[base64.b64encode(jpeg).decode()],
                          options={"num_predict": 300, "num_ctx": 4096}, fmt="json", timeout=120)
    if job.get("status") != "done":
        raise RuntimeError(job.get("error") or f"vision job {job.get('status')}")
    out = json.loads(job.get("result") or "{}")
    if not isinstance(out, dict):
        raise ValueError("vision reply was not an object")
    return out


def bad_faults(scores: dict, at: float = BAD) -> list[str]:
    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0
    return [f for f in FAULTS if num(scores.get(f)) >= at]


def _last(db_path: str, printer: str, file: str | None) -> dict | None:
    with closing(_conn(db_path)) as conn:
        row = conn.execute("SELECT * FROM print_checks WHERE printer = ? ORDER BY id DESC LIMIT 1",
                           (printer,)).fetchone()
    if row is None or row["file"] != file:
        return None
    return {**dict(row), "scores": json.loads(row["scores"] or "{}"), "bad": json.loads(row["bad"] or "[]")}


def _already_said(db_path: str, printer: str, file: str | None, fault: str) -> bool:
    with closing(_conn(db_path)) as conn:
        return conn.execute("SELECT 1 FROM print_checks WHERE printer = ? AND file IS ? AND action LIKE ?",
                            (printer, file, f"%{fault}%")).fetchone() is not None


def check(db_path: str, bridge, printer: dict, st: dict, say=None) -> dict | None:
    """One look at one printing printer. Returns what was recorded (None if it couldn't look)."""
    jpeg = printers.snapshot(printer)
    if jpeg is None:
        return None
    try:
        scores = score(bridge, jpeg, st)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("print watch: %s couldn't be scored: %s", printer["name"], exc)
        return None
    file = st.get("file")
    bad = bad_faults(scores) if scores.get("needs_attention") is not False else []
    prev = _last(db_path, printer["name"], file)
    twice = [f for f in bad if prev and f in prev["bad"]]           # seen on the last frame too
    action = []
    if twice:
        stoppers = [f for f in twice if f in STOPPERS and float(scores.get(f) or 0) >= STOP
                    and float(prev["scores"].get(f) or 0) >= STOP]
        auto = core_db.get_setting(db_path, AUTO_PAUSE_KEY) != "0"
        where = f"{printer['name']} ({printer.get('location') or '?'})"
        what = ", ".join(f"{NAMES[f]} {float(scores.get(f) or 0):.0%}" for f in twice)
        line = None
        if stoppers and auto and st.get("state") == "printing":
            try:
                printers.act(printer["host"], "pause")
                action.append("paused:" + ",".join(stoppers))
                line = (f"Paused {where}: the camera shows {what} on two looks in a row. "
                        f"{scores.get('summary') or ''} Resume or cancel from the 3D printers page.")
            except Exception as exc:                                # noqa: BLE001
                line = f"{where} looks like it has failed ({what}) and I couldn't pause it: {exc}"
                action.append("pause-failed:" + ",".join(stoppers))
        else:
            lines = []
            if core_db.get_setting(db_path, SELF_ADJUST_KEY) != "0" and st.get("state") == "printing":
                for f in [f for f in twice if f in ADJUST]:
                    done = adjust(db_path, printer, st, f)
                    if done:
                        action.append(f"adjusted:{f}:{done['setting']}")
                        lines.append(done["said"])
            fresh = [f for f in twice if f not in ADJUST or not any(a.endswith(f":{ADJUST[f][0]}") and f in a for a in action)]
            fresh = [f for f in fresh if not _already_said(db_path, printer["name"], file, f)]
            if fresh:
                action.append("told:" + ",".join(fresh))
                lines.append(f"{where} may have a problem -- "
                             + ", ".join(f"{NAMES[f]} {float(scores.get(f) or 0):.0%}" for f in fresh)
                             + f". {scores.get('summary') or ''}".rstrip())
            if lines:
                line = " ".join(lines)
        if line and say is not None:
            try:
                say("printer", line, "high" if action and action[0].startswith("paused") else "normal")
            except Exception:                                       # noqa: BLE001
                logger.exception("print watch: could not send %r", line)
    now = datetime.now(timezone.utc).isoformat()
    with closing(_conn(db_path)) as conn:
        conn.execute("INSERT INTO print_checks (printer, file, at, scores, summary, bad, action) VALUES (?,?,?,?,?,?,?)",
                     (printer["name"], file, now, json.dumps(scores), str(scores.get("summary") or "")[:300],
                      json.dumps(bad), ";".join(action) or None))
        conn.execute("DELETE FROM print_checks WHERE id <= (SELECT max(id) FROM print_checks) - ?", (KEEP,))
        conn.commit()
    return {"printer": printer["name"], "bad": bad, "twice": twice, "action": action, "scores": scores}


def _material_family(st: dict) -> str:
    from .print_farm import family
    return family(st.get("filament")) or "PETG"


def _steps_so_far(db_path: str, printer: str, file: str | None, setting: str) -> tuple[int, float | None]:
    with closing(_conn(db_path)) as conn:
        row = conn.execute("""SELECT count(*), max(strftime('%s', at)) FROM print_adjustments
                              WHERE printer = ? AND file IS ? AND setting = ?""", (printer, file, setting)).fetchone()
    return int(row[0] or 0), (float(row[1]) if row[1] else None)


def adjust(db_path: str, printer: dict, st: dict, fault: str) -> dict | None:
    """One bounded step on a running print for a fault seen twice. None when it can't or shouldn't
    (limit reached, too soon after the last step, out of the filament's range)."""
    setting, step = ADJUST[fault]
    file = st.get("file")
    n, last = _steps_so_far(db_path, printer["name"], file, setting)
    now = datetime.now(timezone.utc).timestamp()
    if n >= MAX_STEPS or (last and now - last < COOLDOWN_S):
        return None
    fam = _material_family(st)
    where = f"{printer['name']}"
    if setting == "nozzle":
        before = float((st.get("nozzle") or {}).get("target") or 0)
        lo, hi = NOZZLE_RANGE.get(fam, (190, 260))
        after = max(lo, min(hi, before + step))
        cmd, unit = f"M104 S{int(after)}", "C"
    elif setting == "bed":
        before = float((st.get("bed") or {}).get("target") or 0)
        after = min(BED_MAX.get(fam, 90), before + step)
        cmd, unit = f"M140 S{int(after)}", "C"
    else:
        before = round(float(st.get("flow") or 1) * 100)
        after = max(FLOW_RANGE[0], min(FLOW_RANGE[1], before + step))
        cmd, unit = f"M221 S{int(after)}", "%"
    if not before or after == before:
        return None                                  # not heating, or already at the limit
    printers.gcode(printer["host"], cmd)
    with closing(_conn(db_path)) as conn:
        conn.execute("""INSERT INTO print_adjustments (printer, file, job_id, at, fault, setting, before, after)
                        VALUES (?,?,?,?,?,?,?,?)""",
                     (printer["name"], file, printer.get("job_id"), datetime.now(timezone.utc).isoformat(),
                      fault, setting, before, after))
        conn.commit()
    return {"setting": setting, "before": before, "after": after,
            "said": f"Adjusted {where} for {NAMES[fault]}: {setting} {before:g}{unit} -> {after:g}{unit} "
                    f"(step {n + 1} of {MAX_STEPS})."}


def adjustments_for_job(db_path: str, job_id: int) -> dict:
    """What print_watch changed during one farm job, net: {"nozzle": -5, "bed": 5, "flow": 1.05}."""
    with closing(_conn(db_path)) as conn:
        rows = conn.execute("SELECT setting, before, after FROM print_adjustments WHERE job_id = ? ORDER BY id",
                            (job_id,)).fetchall()
    out: dict = {}
    first: dict = {}
    for setting, before, after in rows:
        first.setdefault(setting, before)
        out[setting] = after
    net = {}
    for setting, after in out.items():
        if setting == "flow":
            net["flow"] = round(after / first[setting], 3) if first[setting] else 1.0
        else:
            net[setting] = int(after - first[setting])
    return net


def due(db_path: str, printer: str, st: dict, now: datetime | None = None) -> bool:
    every = EARLY_EVERY if young(st) else LATER_EVERY
    with closing(_conn(db_path)) as conn:
        row = conn.execute("SELECT at FROM print_checks WHERE printer = ? ORDER BY id DESC LIMIT 1", (printer,)).fetchone()
    if row is None:
        return True
    last = datetime.fromisoformat(row[0])
    return ((now or datetime.now(timezone.utc)) - last).total_seconds() >= every - 3


def tick(db_path: str, bridge, say=None) -> list[dict]:
    """Every printing printer that has a camera gets a look when it's due."""
    if bridge is None:
        return []
    from .gpu_bridge import simrig_reserved
    if simrig_reserved(db_path):
        return []
    out = []
    for printer in printers.all_printers(db_path):
        if not printer.get("camera") or not printer.get("online"):
            continue
        st = printers.status(printer)
        if st.get("state") != "printing" or not due(db_path, printer["name"], st):
            continue
        res = check(db_path, bridge, printer, st, say)
        if res:
            out.append(res)
    return out


def recent(db_path: str, printer: str, limit: int = 10) -> list[dict]:
    with closing(_conn(db_path)) as conn:
        rows = conn.execute("SELECT at, file, summary, bad, action FROM print_checks WHERE printer = ? "
                            "ORDER BY id DESC LIMIT ?", (printer, limit)).fetchall()
    return [dict(r) for r in rows]
