"""The print farm: a queue of jobs spread across his five Kobra 3s.

Jack, 2026-10-24: "At the end, I want a fully working print farm that will self adjust the
prints as they are being printed." printers.py talks to each printer, print_watch.py watches
and adjusts running prints; this is the part that turns "print the paint cube handle in PETG"
into a print on whichever printer is free.

A job goes: queued -> preparing (slice, upload, heat, home, wipe, level) -> printing -> done /
failed / cancelled.

THE BED. A printer only takes a job when he has said its bed is clear (the page's button, or
"166 is clear"). Nothing can see whether last night's part is still sitting there, and starting
a print on top of one wrecks the part, the nozzle and possibly the bed. Every printer starts
NOT clear, and goes back to not clear the moment a job starts.

THE FILAMENT. A printer takes jobs for the filament family it has loaded (set_material; seeded
from the last file it printed). A job for PETG goes to a printer with PETG loaded and is
sliced with that printer's exact profile (Rapid PETG vs PETG).

SLICING is PrusaSlicer 2.9 (C:\\Tools\\PrusaSlicer) with print-station's Kobra profiles
(print_profiles/, fixed: per-material pressure advance, TOTAL_LAYER for "layer 40 of 80").
"Rapid" filaments on a Kobra print at print-station's high-speed values. Per printer + material
tuning (what print_watch's adjustments settled on in prints that finished) is applied as
temperature / flow offsets at slice time, so a printer that strings PETG at 240 gets 235 next time.

LEVELLING is the firmware's, at print start: Rinkhals sends the start through Anycubic's MQTT with
task_settings.auto_leveling from its "Auto leveling when starting prints" setting, and only that
probes (BED_MESH_CALIBRATE through the API saves without probing -- 2026-10-28). check_levelled
reads the start back from moonraker.log and cancels a start that won't level.
"""
from __future__ import annotations

import configparser
import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import threading
from contextlib import closing
from datetime import datetime, timezone

import numpy as np

from . import db as core_db, printers

logger = logging.getLogger(__name__)

SLICER = r"C:\Tools\PrusaSlicer\PrusaSlicer-2.9.6\prusa-slicer-console.exe"
SLICER_KEY = "printers.slicer_path"
PROFILES = os.path.join(os.path.dirname(__file__), "print_profiles")
OUT_DIR = r"D:\Jarvis Generated\gcode"

MATERIALS = ("pla", "pla_plus", "pla_silk", "rapid_pla", "petg", "rapid_petg", "abs", "tpu")
QUALITIES = ("draft", "standard", "fine")
BEDS = {"kobra3": (250, 250), "kobra3v2": (255, 255)}
JOB_STATES = ("queued", "preparing", "printing", "done", "failed", "cancelled")

# print-station slicer-service.js: a Kobra with a "rapid" filament runs at these (mm/s)
FAST = {"perimeter-speed": 200, "external-perimeter-speed": 150, "infill-speed": 300,
        "travel-speed": 500, "solid-infill-speed": 250, "top-solid-infill-speed": 150,
        "first-layer-speed": 30}
# Acceleration caps (mm/s^2) written into every Kobra file as M204. Without them the slicer wrote
# none and Klipper ran everything at its 20,000 max: the head jerked and shook the frame on every
# short move (kobra3-166, 2026-10-27). These keep most of the Rapid speed without the shaking.
ACCEL = {"default-acceleration": 4000, "external-perimeter-acceleration": 2500,
         "perimeter-acceleration": 3500, "infill-acceleration": 6000, "solid-infill-acceleration": 5000,
         "top-solid-infill-acceleration": 3000, "bridge-acceleration": 2000, "first-layer-acceleration": 800,
         "travel-acceleration": 7000}


TABLES = """
CREATE TABLE IF NOT EXISTS print_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, source TEXT NOT NULL,
    material TEXT, quality TEXT NOT NULL DEFAULT 'standard', copies INTEGER NOT NULL DEFAULT 1,
    location TEXT NOT NULL DEFAULT 'any', priority INTEGER NOT NULL DEFAULT 0,
    printer TEXT, status TEXT NOT NULL DEFAULT 'queued', step TEXT,
    gcode TEXT, printer_file TEXT, est_min INTEGER, filament_g REAL,
    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, error TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS print_tuning (
    printer TEXT NOT NULL, material TEXT NOT NULL, nozzle_offset INTEGER NOT NULL DEFAULT 0,
    bed_offset INTEGER NOT NULL DEFAULT 0, flow REAL NOT NULL DEFAULT 1.0, prints INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT, PRIMARY KEY (printer, material));
"""

_running: set[int] = set()            # job ids with a prep thread in this process
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _conn(db_path: str) -> sqlite3.Connection:
    conn = printers._conn(db_path)                 # printers table + its farm columns
    conn.executescript(TABLES)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(print_jobs)")}
    if "settings" not in cols:                     # 2026-10-26: per-job print settings (JSON)
        conn.execute("ALTER TABLE print_jobs ADD COLUMN settings TEXT")
        conn.commit()
    if "pin" not in cols:                          # 2026-10-27: "print this part on that printer"
        conn.execute("ALTER TABLE print_jobs ADD COLUMN pin TEXT")
        conn.commit()
    if "parts" not in cols:                        # 2026-10-27: several parts on one bed (JSON list of files)
        conn.execute("ALTER TABLE print_jobs ADD COLUMN parts TEXT")
        conn.commit()
    return conn


# --- materials ----------------------------------------------------------------------------

def norm_material(m: str | None) -> str | None:
    if not m:
        return None
    key = re.sub(r"[^a-z]+", "_", m.lower()).strip("_").replace("pla_plus", "pla_plus")
    key = {"pla": "pla", "pla+": "pla_plus", "plaplus": "pla_plus", "silk_pla": "pla_silk", "silk": "pla_silk",
           "rapid_pla": "rapid_pla", "pla_rapid": "rapid_pla", "petg": "petg", "rapid_petg": "rapid_petg",
           "petg_rapid": "rapid_petg", "high_speed_petg": "rapid_petg", "abs": "abs", "tpu": "tpu"}.get(key, key)
    return key if key in MATERIALS else None


def family(m: str | None) -> str | None:
    m = norm_material(m)
    if not m:
        return None
    return "PLA" if "pla" in m else m.replace("rapid_", "").upper()


def filament_profile(material: str) -> dict:
    cp = configparser.ConfigParser(interpolation=None)
    with open(os.path.join(PROFILES, "filaments", f"filament_{material}.ini"), encoding="utf-8") as fh:
        cp.read_string("[f]\n" + fh.read())
    return dict(cp["f"])


def profile_for(model: str | None) -> str:
    return "kobra3v2" if model and "v2" in model.lower() else "kobra3"


# --- slicing ------------------------------------------------------------------------------

def tuning(db_path: str, printer: str, material: str) -> dict:
    with closing(_conn(db_path)) as conn:
        row = conn.execute("SELECT * FROM print_tuning WHERE printer = ? AND material = ?",
                           (printer, material)).fetchone()
    return dict(row) if row else {"nozzle_offset": 0, "bed_offset": 0, "flow": 1.0, "prints": 0}


def slice_args(src: str, printer_profile: str, material: str, quality: str, copies: int, tune: dict,
               extra: list[str] | None = None) -> list[str]:
    fil = filament_profile(material)
    args = ["--export-gcode", "--ensure-on-bed",
            "--load", os.path.join(PROFILES, "printers", f"printer_{printer_profile}.ini"),
            "--load", os.path.join(PROFILES, "filaments", f"filament_{material}.ini"),
            "--load", os.path.join(PROFILES, "prints", f"print_{quality}.ini")]
    if copies > 1:
        args += ["--duplicate", str(copies)]                         # arranged by PrusaSlicer
    else:
        w, h = BEDS[printer_profile]
        args += ["--center", f"{w / 2},{h / 2}"]
    if material.startswith("rapid_"):
        for k, v in FAST.items():
            args += [f"--{k}", str(v)]
    for k, v in ACCEL.items():
        args += [f"--{k}", str(v)]
    if tune.get("nozzle_offset"):
        off = int(tune["nozzle_offset"])
        args += ["--temperature", str(int(fil["temperature"]) + off),
                 "--first-layer-temperature", str(int(fil["first_layer_temperature"]) + off)]
    if tune.get("bed_offset"):
        off = int(tune["bed_offset"])
        args += ["--bed-temperature", str(int(fil["bed_temperature"]) + off),
                 "--first-layer-bed-temperature", str(int(fil["first_layer_bed_temperature"]) + off)]
    if tune.get("flow") and abs(float(tune["flow"]) - 1.0) > 0.001:
        args += ["--extrusion-multiplier", f"{float(tune['flow']):.3f}"]
    return args + list(extra or [])


def _estimates(gcode_path: str) -> tuple[int | None, float | None]:
    """PrusaSlicer's own estimate and filament weight, from the gcode's closing comments."""
    with open(gcode_path, "rb") as fh:
        fh.seek(max(0, os.path.getsize(gcode_path) - 200_000))
        tail = fh.read().decode("utf-8", "replace")
    est = grams = None
    m = re.search(r"estimated printing time \(normal mode\) = ([^\n]+)", tail)
    if m:
        parts = dict((u, int(n)) for n, u in re.findall(r"(\d+)([dhms])", m.group(1)))
        est = round(parts.get("d", 0) * 1440 + parts.get("h", 0) * 60 + parts.get("m", 0) + parts.get("s", 0) / 60)
    m = re.search(r"total filament used \[g\] = ([\d.]+)", tail)
    if m:
        grams = float(m.group(1))
    return est, grams


def slice_job(db_path: str, job: dict, printer: dict, material: str) -> dict:
    """Gcode for this job on this printer (cached: same model, settings and tuning = same file)."""
    src = job["source"]
    if src.lower().endswith(".gcode"):
        est, grams = _estimates(src)
        return {"gcode": src, "est_min": est, "filament_g": grams}
    prof = profile_for(printer.get("model"))
    tune = tuning(db_path, printer["name"], material)
    settings = effective_settings(db_path, job, material)
    turned, info = "", None
    try:
        parts = json.loads(job.get("parts") or "null")
    except (ValueError, TypeError):
        parts = None
    if parts and len(parts) > 1:
        return _slice_plate(db_path, job, prof, material, tune, settings, parts)
    if settings.get("orient") == "auto" and src.lower().endswith((".stl", ".3mf")):
        src, info = oriented_source(src)
        turned = (f"laid on its best face ({info['contact_mm2']:.0f} mm2 on the bed); " if info.get("turned")
                  else "already on its best face; ")
    adhesion, why = adhesion_for(settings, src)
    why = turned + why
    if settings.get("supports") == "auto":
        st = info or (model_stats(src) if src.lower().endswith((".stl", ".3mf")) else None)
        sup = "plate" if st and st["overhang_mm2"] > SUPPORT_AUTO_MM2 else "off"
        settings = {**settings, "supports": sup}
        if st:
            why += f"; supports {sup} ({st['overhang_mm2']:.0f} mm2 overhang)"
    return _run_slicer(db_path, job, src, prof, material, tune, settings, adhesion, why)


def _slice_plate(db_path: str, job: dict, prof: str, material: str, tune: dict, settings: dict,
                 parts: list[str]) -> dict:
    """Several parts on one bed: each judged on its own for brim and supports, then sliced together."""
    orient = settings.get("orient") or "auto"
    laid_parts = [laid(p, orient)[0] for p in parts]
    adhesion, why = "skirt", f"{len(parts)} parts on one bed"
    if settings.get("adhesion") == "auto":
        needs = [(os.path.basename(p), w) for p, (a, w) in zip(parts, (adhesion_for(settings, lp) for lp in laid_parts))
                 if a == "brim"]
        if needs:
            adhesion, why = "brim", f"{why}; brim because {needs[0][1]} ({needs[0][0][-40:]})"
    else:
        adhesion, why = adhesion_for(settings, laid_parts[0])
        why = f"{len(parts)} parts on one bed; {why}"
    if settings.get("supports") == "auto":
        worst = max((model_stats(lp) or {}).get("overhang_mm2", 0) for lp in laid_parts)
        sup = "plate" if worst > SUPPORT_AUTO_MM2 else "off"
        settings = {**settings, "supports": sup}
        why += f"; supports {sup} (worst part {worst:.0f} mm2 overhang)"
    src = build_plate(parts, orient, BEDS[prof])
    return _run_slicer(db_path, job, src, prof, material, tune, settings, adhesion, why)


# 2026-11-01: kobra3-164 (V2) shut down "MCU 'nozzle_mcu' shutdown: Timer too close" at the same point
# twice, layer 15 of the Earth globe, with nothing else talking to it. Its first 15 layers held 1,500 fan
# commands: the sphere's underside is all "Overhang perimeter", which PrusaSlicer cools at
# bridge_fan_speed (100 %) and every short segment after at max_fan_speed (60 %) -- M106 S255 / S153
# several times a second, every one of them a message to the toolhead board the part fan hangs off.
# Per layer, the fan now only goes UP: once it rises it stays there until the next layer, so a layer
# changes it about twice instead of a hundred times. Overhangs still get full cooling.
FAN_PASS = "calm-fan-v1"
_M106 = re.compile(r"^M106\s+(?:P\d+\s+)?S(\d+(?:\.\d+)?)")


def calm_fan(src: str, dst: str) -> int:
    """Copy gcode src to dst without the part fan's back-and-forth inside a layer; returns how many
    fan commands were dropped. M107 (fan off) and anything before the first layer are left alone."""
    dropped, speed, in_layers = 0, None, False
    with open(src, encoding="utf-8", errors="surrogateescape", newline="") as fin, \
            open(dst, "w", encoding="utf-8", errors="surrogateescape", newline="") as fout:
        for line in fin:
            if line.startswith(";LAYER_CHANGE"):
                in_layers, speed = True, None
            elif in_layers and line.startswith("M106"):
                m = _M106.match(line)
                if m:
                    s = float(m.group(1))
                    if speed is not None and s <= speed:
                        dropped += 1
                        continue
                    speed = s
            elif line.startswith("M107"):
                speed = None
            fout.write(line)
    return dropped


def _run_slicer(db_path: str, job: dict, src: str, prof: str, material: str, tune: dict, settings: dict,
                adhesion: str, why: str) -> dict:
    args = slice_args(src, prof, material, job["quality"], int(job["copies"] or 1), tune,
                      settings_args(settings, adhesion, material, tune))
    logger.info("print_farm: job %s slices with %s (%s), supports %s", job.get("id"), adhesion, why, settings.get("supports"))
    st = os.stat(src)
    # The profiles' contents count too: a fixed start gcode must not be served a stale cached slice.
    loaded = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--load"]
    prof_stamp = [(f, os.stat(f).st_mtime) for f in loaded if os.path.exists(f)]
    key = hashlib.sha256(json.dumps([src, st.st_size, st.st_mtime, args, prof_stamp, FAN_PASS]).encode()).hexdigest()[:12]
    base = re.sub(r"[^A-Za-z0-9]+", "_", job["name"]).strip("_")[:40] or "job"
    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, f"{base}_{prof}_{material}_{job['quality']}_{key}.gcode")
    if not os.path.exists(out):
        exe = core_db.get_setting(db_path, SLICER_KEY) or SLICER
        raw = out + ".raw"
        proc = subprocess.run([exe, *args, "--output", raw, src], capture_output=True, text=True, timeout=900,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode != 0 or not os.path.exists(raw):
            raise RuntimeError(f"PrusaSlicer failed: {(proc.stderr or proc.stdout)[-400:]}")
        dropped = calm_fan(raw, out)
        os.remove(raw)
        if dropped:
            logger.info("print_farm: job %s -- dropped %d back-and-forth fan changes", job.get("id"), dropped)
    est, grams = _estimates(out)
    return {"gcode": out, "est_min": est, "filament_g": grams, "adhesion": adhesion, "why": why}


# --- which way up -------------------------------------------------------------------------
#
# Measured 2026-10-26 on the queued HexaPod: the studio exported every part as it sits in the robot, so
# each leg stood on its foot tip -- 6 mm2 on the bed -- and each hip bracket on 230 mm2. No brim saves
# that. "auto" tries the part on each of its big flat faces (and the six axis directions) and keeps the
# pose with the most on the bed and the least overhang that would need support.

def _mesh(src: str):
    from . import studio_imports
    with open(src, "rb") as fh:
        data = fh.read()
    if src.lower().endswith(".stl"):
        return studio_imports.parse_stl(data)
    objs = studio_imports.parse_3mf(data)
    v = np.vstack([o[1] for o in objs])
    base, ts = 0, []
    for o in objs:
        ts.append(o[2] + base)
        base += len(o[1])
    return v, np.vstack(ts)


def _down_rotation(n: np.ndarray) -> np.ndarray:
    """The rotation that turns unit vector n to point straight down (-z)."""
    target = np.array([0.0, 0.0, -1.0])
    c = float(np.dot(n, target))
    if c > 0.999999:
        return np.eye(3)
    if c < -0.999999:
        return np.diag([1.0, -1.0, -1.0])                    # half turn about x
    ax = np.cross(n, target)
    s = np.linalg.norm(ax)
    ax /= s
    k = np.array([[0, -ax[2], ax[1]], [ax[2], 0, -ax[0]], [-ax[1], ax[0], 0]])
    return np.eye(3) + s * k + (1 - c) * (k @ k)


def _faces(v: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(unit normals, areas) of the triangles."""
    tri = v[t]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(n, axis=1) / 2
    nu = np.zeros_like(n)
    keep = area > 1e-9
    nu[keep] = n[keep] / (2 * area[keep])[:, None]
    return nu, area


def pose_stats(v: np.ndarray, t: np.ndarray, nu: np.ndarray, area: np.ndarray, r: np.ndarray) -> dict:
    """Turned by r: how much lies flat on the bed, how much overhangs beyond 45 deg above it, how tall."""
    z = (v @ r.T)[:, 2]
    rn = nu @ r.T
    zmin, zmax = z.min(), z.max()
    tz = z[t]
    on_bed = (rn[:, 2] < -0.98) & (tz.max(axis=1) < zmin + 0.15)
    return {"contact_mm2": round(float(area[on_bed].sum()), 1),
            "overhang_mm2": round(float(area[(rn[:, 2] < -0.7) & ~on_bed & (tz.min(axis=1) > zmin + 0.3)].sum()), 1),
            "height_mm": round(float(zmax - zmin), 1)}


def best_orientation(v: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, dict]:
    nu, area = _faces(v, t)
    keep = area > 1e-9
    # Candidate "down" directions: as designed first, then the biggest flat faces (normals binned) and
    # the six axes.
    bins: dict[tuple, float] = {}
    for key, a in zip(map(tuple, np.round(nu[keep] / 0.05).astype(int)), area[keep]):
        bins[key] = bins.get(key, 0.0) + float(a)
    cands = [np.array([0.0, 0.0, -1.0])]
    cands += [np.array(k, dtype=float) for k, _ in sorted(bins.items(), key=lambda kv: -kv[1])[:10]]
    cands += [np.array(d, dtype=float) for d in ((0, 0, 1), (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0))]
    best = designed = None
    for i, c in enumerate(cands):
        if np.linalg.norm(c) < 1e-6:
            continue
        r = _down_rotation(c / np.linalg.norm(c))
        st = pose_stats(v, t, nu, area, r)
        # Overhang costs as much as contact earns, and height costs too (a tall part wobbles and takes
        # longer); the designed pose gets a 25 % head start -- the designer usually meant it.
        score = st["contact_mm2"] - st["overhang_mm2"] - 2.0 * st["height_mm"]
        if i == 0:
            score = score + abs(score) * 0.25 if score > 0 else score * 0.75
            designed = st
        elif designed["contact_mm2"] >= 300 and st["height_mm"] > 2 * designed["height_mm"]:
            # Don't stand a part on end that already sits on the bed properly (the HexaPod's domed shell
            # went 28 -> 117 mm tall to dodge its inside ceiling, which supports handle better).
            continue
        if best is None or score > best[0]:
            best = (score, r, {**st, "turned": i != 0})
    return best[1], best[2]


def model_stats(src: str) -> dict | None:
    """pose_stats for the model as it lies in its file."""
    try:
        v, t = _mesh(src)
    except Exception:                                                # noqa: BLE001 -- a guess, not a gate
        return None
    nu, area = _faces(v, t)
    return pose_stats(v, t, nu, area, np.eye(3))


def _write_stl(path: str, v: np.ndarray, t: np.ndarray) -> None:
    tri = v[t].astype(np.float32)
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    rec = np.zeros(len(t), dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    rec["n"], rec["v"] = n, tri
    with open(path, "wb") as fh:
        fh.write(b"Jarvis print farm: auto-oriented".ljust(80, b" "))
        fh.write(np.uint32(len(t)).tobytes())
        fh.write(rec.tobytes())


def oriented_source(src: str) -> tuple[str, dict]:
    """A copy of the model turned to print on its best face (cached by the source's size and time)."""
    st = os.stat(src)
    key = hashlib.sha256(json.dumps([src, st.st_size, st.st_mtime, "orient-v3"]).encode()).hexdigest()[:12]
    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, f"oriented_{key}.stl")
    meta = out + ".json"
    if os.path.exists(out) and os.path.exists(meta):
        with open(meta, encoding="utf-8") as fh:
            return out, json.load(fh)
    v, t = _mesh(src)
    r, info = best_orientation(v, t)
    _write_stl(out, v @ r.T, t)
    with open(meta, "w", encoding="utf-8") as fh:
        json.dump(info, fh)
    return out, info


# --- plates -------------------------------------------------------------------------------
#
# 2026-10-27, Jack: six brackets that all fit on one bed were printing one at a time. A job can hold
# several parts; they're laid on their faces and packed onto one bed here. PrusaSlicer can't do it:
# 2.9.6's --merge crashes (0xC0000005), and without it several inputs slice to the same file in turn.

PLATE_GAP = 12        # mm between parts: a 5 mm brim each side and room to spare
# mm kept clear round the bed's edge, outside the brim. 8 put kobra3-164's 12-part plate from X 5 to
# X 250 with its brims; the head ran out of room near the ends and the plate shifted (2026-10-27).
PLATE_MARGIN = 20


def laid(src: str, orient: str) -> tuple[str, dict | None]:
    """The part as it will sit on the bed: on its best face when orient is auto."""
    if orient == "auto" and src.lower().endswith((".stl", ".3mf")):
        return oriented_source(src)
    return src, None


def _xy_size(src: str) -> tuple[float, float]:
    v, _ = _mesh(src)
    span = v.max(axis=0) - v.min(axis=0)
    return float(span[0]), float(span[1])


def pack(sizes: list[tuple[float, float]], bed: tuple[float, float]) -> list[list[tuple[int, float, float, bool]]]:
    """Shelf-pack part footprints onto as few beds as possible. Each plate is a list of
    (index, x, y, turned 90 degrees) with x, y the footprint's corner from the bed's corner."""
    W, H = bed[0] - 2 * PLATE_MARGIN, bed[1] - 2 * PLATE_MARGIN
    items = []
    for i, (w, d) in enumerate(sizes):
        turn = d > w and d <= W                       # long side across the bed: shallower shelves
        items.append((i, d if turn else w, w if turn else d, turn))
    items.sort(key=lambda it: -it[2])
    plates: list[list] = []
    shelves: list[list[dict]] = []                    # per plate: shelves {y, h, x}
    for i, w, d, turn in items:
        placed = False
        for p, plate in enumerate(plates):
            for sh in shelves[p]:
                if sh["x"] + w <= W and d <= sh["h"]:
                    plate.append((i, sh["x"], sh["y"], turn))
                    sh["x"] += w + PLATE_GAP
                    placed = True
                    break
            if placed:
                break
            top = shelves[p][-1]["y"] + shelves[p][-1]["h"] + PLATE_GAP
            if top + d <= H and w <= W:
                shelves[p].append({"y": top, "h": d, "x": w + PLATE_GAP})
                plate.append((i, 0.0, top, turn))
                placed = True
                break
        if not placed:                                # a new bed (a part too big for any bed still gets one)
            plates.append([(i, 0.0, 0.0, turn)])
            shelves.append([{"y": 0.0, "h": d, "x": w + PLATE_GAP}])
    return plates


def plan_plates(srcs: list[str], orient: str, bed: tuple[float, float]) -> list[list[str]]:
    """Which parts print together: groups of source files, one group per bed."""
    sizes = [_xy_size(laid(s, orient)[0]) for s in srcs]
    return [[srcs[i] for i, *_ in sorted(plate)] for plate in pack(sizes, bed)]


def build_plate(srcs: list[str], orient: str, bed: tuple[float, float]) -> str:
    """One model file holding every part, each on its face, packed with room for brims."""
    stats = [(s, os.stat(s).st_size, os.stat(s).st_mtime) for s in srcs]
    key = hashlib.sha256(json.dumps([stats, orient, list(bed), PLATE_GAP, PLATE_MARGIN, "plate-v1"]).encode()).hexdigest()[:12]
    out = os.path.join(OUT_DIR, f"plate_{key}.stl")
    if os.path.exists(out):
        return out
    meshes = []
    for s in srcs:
        v, t = _mesh(laid(s, orient)[0])
        meshes.append((v - v.min(axis=0), t))
    plates = pack([(float(v[:, 0].max()), float(v[:, 1].max())) for v, _ in meshes], bed)
    if len(plates) > 1:
        raise ValueError(f"{len(srcs)} parts don't fit on one {bed[0]:.0f} mm bed")
    vs, ts, base = [], [], 0
    for i, x, y, turn in plates[0]:
        v, t = meshes[i]
        if turn:                                      # 90 degrees about Z, back into the positive quadrant
            v = np.column_stack([v[:, 1], v[:, 0].max() - v[:, 0], v[:, 2]])
        vs.append(v + np.array([x, y, 0.0]))
        ts.append(t + base)
        base += len(v)
    os.makedirs(OUT_DIR, exist_ok=True)
    _write_stl(out, np.vstack(vs), np.vstack(ts))
    return out


# --- the queue ----------------------------------------------------------------------------

def resolve_model(db_path: str, ref: str) -> dict | None:
    """A file to print from how he names it: a path, a library id ("lib-175"), or words."""
    ref = (ref or "").strip().strip('"')
    if ref and os.path.exists(ref):
        return {"path": ref, "name": os.path.splitext(os.path.basename(ref))[0]}
    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        try:
            if ref.lower().startswith("lib-") and ref[4:].isdigit():
                row = conn.execute("SELECT * FROM model_files WHERE id = ?", (int(ref[4:]),)).fetchone()
                return {"path": row["path"], "name": row["name"]} if row else None
            words = [w for w in re.findall(r"[a-z0-9]+", ref.lower()) if len(w) > 1]
            if not words:
                return None
            cond = " AND ".join(["lower(folder || '/' || name) LIKE ?"] * len(words))
            rows = conn.execute(f"SELECT * FROM model_files WHERE ({cond}) AND lower(ext) IN ('.stl', '.3mf', '.obj')",
                                [f"%{w}%" for w in words]).fetchall()
        except sqlite3.OperationalError:
            return None
    if not rows:
        return None
    rows = sorted(rows, key=lambda r: (sum(w in r["name"].lower() for w in words), -len(r["path"])), reverse=True)
    return {"path": rows[0]["path"], "name": rows[0]["name"], "others": len(rows) - 1}


def add_job(db_path: str, source: str, name: str | None = None, material: str | None = None,
            quality: str = "standard", copies: int = 1, location: str = "any", priority: int = 0,
            settings: dict | None = None, printer: str | None = None, parts: list[str] | None = None) -> dict:
    """parts: several model files printed together on one bed (source is then the first)."""
    for f in parts or []:
        if not os.path.exists(f) or not f.lower().endswith((".stl", ".3mf", ".obj")):
            raise ValueError(f"a plate part must be an .stl, .3mf or .obj file: {f}")
    if not os.path.exists(source):
        raise ValueError(f"no file at {source}")
    if os.path.splitext(source)[1].lower() not in (".stl", ".3mf", ".obj", ".gcode"):
        raise ValueError("a job is an .stl, .3mf, .obj or .gcode file")
    mat = norm_material(material) if material else None
    if material and not mat:
        raise ValueError(f"unknown filament {material!r} -- one of {', '.join(MATERIALS)}")
    quality = quality if quality in QUALITIES else "standard"
    location = (location or "any").lower()
    own = validate_settings(settings)
    pin = pin_printer(db_path, printer)
    with closing(_conn(db_path)) as conn:
        cur = conn.execute("""INSERT INTO print_jobs (name, source, material, quality, copies, location, priority, created_at, settings, pin, parts)
                              VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                           (name or os.path.splitext(os.path.basename(source))[0], source, mat, quality,
                            max(1, int(copies or 1)), location, int(priority or 0), _now(),
                            json.dumps(own) if own else None, pin,
                            json.dumps(parts) if parts and len(parts) > 1 else None))
        conn.commit()
        return get_job(db_path, cur.lastrowid)


def pin_printer(db_path: str, ref: str | None) -> str | None:
    """The printer a job must print on, from how he'd say it ("166", "kobra 1"); None = any that fits."""
    if not ref or str(ref).strip().lower() in ("any", "auto", ""):
        return None
    p = printers.find(db_path, str(ref))
    if p is None:
        names = ", ".join(x["name"] for x in printers.all_printers(db_path))
        raise ValueError(f"no printer {ref!r} -- one of {names}")
    return p["name"]


def get_job(db_path: str, job_id: int) -> dict | None:
    with closing(_conn(db_path)) as conn:
        row = conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def jobs(db_path: str, active_only: bool = True, limit: int = 50) -> list[dict]:
    where = "WHERE status IN ('queued','preparing','printing')" if active_only else ""
    with closing(_conn(db_path)) as conn:
        rows = conn.execute(f"SELECT * FROM print_jobs {where} ORDER BY "
                            "CASE status WHEN 'printing' THEN 0 WHEN 'preparing' THEN 1 WHEN 'queued' THEN 2 ELSE 3 END, "
                            "priority DESC, id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def _update_job(db_path: str, job_id: int, **fields) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    with closing(_conn(db_path)) as conn:
        conn.execute(f"UPDATE print_jobs SET {sets} WHERE id = ?", (*fields.values(), job_id))
        conn.commit()


def cancel_job(db_path: str, job_id: int) -> dict:
    """A queued job is dropped. One that's preparing or printing is cancelled on the printer by
    the caller (printer_control cancel, which waits for his yes) -- this only takes queued ones."""
    job = get_job(db_path, job_id)
    if job is None:
        raise ValueError(f"no job {job_id}")
    if job["status"] != "queued":
        raise ValueError(f"job {job_id} is {job['status']} -- cancel the print on {job['printer']} instead")
    _update_job(db_path, job_id, status="cancelled", finished_at=_now())
    return get_job(db_path, job_id)


def set_bed_clear(db_path: str, name: str, clear: bool = True) -> None:
    with closing(_conn(db_path)) as conn:
        conn.execute("UPDATE printers SET bed_clear = ? WHERE name = ?", (int(clear), name))
        conn.commit()
    if clear:
        # A print that ended in an error leaves print_stats at 'error', which isn't a free state, so
        # the farm never used the printer again (kobra3-168, 2026-10-27). Clearing the bed clears it.
        p = printers.find(db_path, name)
        try:
            st = printers.moonraker(p["host"], "/printer/objects/query?print_stats=state&webhooks=state",
                                    timeout=4).get("status", {})
            if st.get("print_stats", {}).get("state") == "error" and st.get("webhooks", {}).get("state") == "ready":
                printers.gcode(p["host"], "SDCARD_RESET_FILE")
        except Exception:                                           # noqa: BLE001
            logger.warning("print farm: couldn't clear %s's last print error", name, exc_info=True)


def set_material(db_path: str, name: str, material: str) -> str:
    mat = norm_material(material)
    if not mat:
        raise ValueError(f"unknown filament {material!r} -- one of {', '.join(MATERIALS)}")
    with closing(_conn(db_path)) as conn:
        conn.execute("UPDATE printers SET material = ? WHERE name = ?", (mat, name))
        conn.commit()
    return mat


# --- how a part is printed ----------------------------------------------------------------
#
# Jack, 2026-10-26: "allow me to choose how I want the parts printed so they can be sliced correctly.
# We currently have bed adhesive issues." The imported print-station profiles all had brim_width = 0
# and nothing to change per part, and the first HexaPod bracket came off the bed. Each job now carries
# its own settings on top of the profiles; his per-filament defaults fill in what a job doesn't say;
# and adhesion "auto" measures the part: a small contact patch, or a tall part on a small one, gets a
# brim. Settings change the slicer arguments, so they change the cached gcode's key too.

ADHESION = ("auto", "none", "skirt", "brim", "raft")
SUPPORTS = ("auto", "off", "plate", "everywhere")
SUPPORT_AUTO_MM2 = 1500                           # "auto" supports: overhang beyond 45 deg over this much
SETTING_KEYS = ("adhesion", "brim_mm", "supports", "infill", "walls", "first_layer", "orient")
ORIENTS = ("auto", "as_is")
BASE_SETTINGS = {"adhesion": "auto", "brim_mm": 5, "supports": "auto", "infill": None, "walls": None,
                 "first_layer": "gentle", "orient": "as_is"}
DEFAULTS_KEY = "printers.print_defaults"          # settings table: {material: {setting: value}}
BRIM_CONTACT_MM2 = 900                            # less touching the bed than a 30 x 30 mm square
BRIM_TALL_RATIO = 2.0                             # taller than 2x the side of its contact patch


def validate_settings(s: dict | None) -> dict:
    """Only known settings, with sane values; raises ValueError with what's wrong."""
    out = {}
    for k, v in (s or {}).items():
        if v is None or v == "":
            continue
        if k == "adhesion":
            v = str(v).lower()
            if v not in ADHESION:
                raise ValueError(f"adhesion is one of {', '.join(ADHESION)}")
        elif k == "supports":
            v = {"none": "off", "no": "off", "buildplate": "plate", "build_plate": "plate", "all": "everywhere",
                 "on": "everywhere"}.get(str(v).lower(), str(v).lower())
            if v not in SUPPORTS:
                raise ValueError(f"supports is one of {', '.join(SUPPORTS)}")
        elif k == "brim_mm":
            v = float(v)
            if not 1 <= v <= 20:
                raise ValueError("a brim is 1-20 mm wide")
        elif k == "infill":
            v = int(str(v).rstrip("%"))
            if not 0 <= v <= 100:
                raise ValueError("infill is 0-100 %")
        elif k == "walls":
            v = int(v)
            if not 1 <= v <= 10:
                raise ValueError("walls is 1-10")
        elif k == "first_layer":
            v = str(v).lower()
            if v not in ("gentle", "normal"):
                raise ValueError("first_layer is gentle or normal")
        elif k == "orient":
            v = {"as_designed": "as_is", "asis": "as_is", "flat": "auto", "best": "auto"}.get(str(v).lower(), str(v).lower())
            if v not in ORIENTS:
                raise ValueError("orient is auto (lay it on its best face) or as_is")
        else:
            raise ValueError(f"unknown print setting {k!r} -- {', '.join(SETTING_KEYS)}")
        out[k] = v
    return out


def print_defaults(db_path: str) -> dict:
    """His defaults per filament: {material: {setting: value}} ('*' for every filament)."""
    try:
        return json.loads(core_db.get_setting(db_path, DEFAULTS_KEY) or "{}")
    except (ValueError, TypeError, sqlite3.OperationalError):     # no settings table yet: no defaults
        return {}


def set_print_defaults(db_path: str, material: str | None, settings: dict) -> dict:
    mat = "*" if not material or material == "*" else norm_material(material)
    if not mat:
        raise ValueError(f"unknown filament {material!r} -- one of {', '.join(MATERIALS)}")
    allp = print_defaults(db_path)
    allp[mat] = {**allp.get(mat, {}), **validate_settings(settings)}
    core_db.set_setting(db_path, DEFAULTS_KEY, json.dumps(allp))
    return allp


def effective_settings(db_path: str, job: dict, material: str | None) -> dict:
    """What this job prints with: the base, then his defaults (all filaments, then this one), then the job."""
    d = print_defaults(db_path)
    try:
        own = json.loads(job.get("settings") or "{}")
    except (ValueError, TypeError):
        own = {}
    return {**BASE_SETTINGS, **d.get("*", {}), **d.get(norm_material(material) or "", {}), **own}


def footprint(src: str) -> dict | None:
    """How much of the part touches the bed and how tall it stands, from the model file (as it lies)."""
    if not src.lower().endswith((".stl", ".3mf")):
        return None
    try:
        v, t = _mesh(src)
    except Exception:                                                # noqa: BLE001 -- a guess, not a gate
        return None
    tri = v[t]
    zmin, zmax = float(v[:, 2].min()), float(v[:, 2].max())
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area2 = np.linalg.norm(n, axis=1)
    down = (n[:, 2] < -0.9 * np.maximum(area2, 1e-12)) & (tri[:, :, 2].max(axis=1) < zmin + 0.3)
    contact = float(area2[down].sum() / 2)
    xy = v[:, :2]
    box = float(np.prod(xy.max(axis=0) - xy.min(axis=0)))
    return {"contact_mm2": round(contact, 1), "height_mm": round(zmax - zmin, 1), "box_mm2": round(box, 1)}


def adhesion_for(settings: dict, src: str) -> tuple[str, str]:
    """(adhesion actually used, why) -- 'auto' decided from the part's footprint."""
    if settings.get("adhesion") != "auto":
        return settings.get("adhesion") or "skirt", "as chosen"
    fp = footprint(src)
    if fp is None:
        return "brim", "couldn't measure the part, so a brim to be safe"
    side = max(fp["contact_mm2"], 1.0) ** 0.5
    if fp["contact_mm2"] < BRIM_CONTACT_MM2:
        return "brim", f"only {fp['contact_mm2']:.0f} mm2 touches the bed"
    if fp["height_mm"] > BRIM_TALL_RATIO * side:
        return "brim", f"{fp['height_mm']:.0f} mm tall on a {side:.0f} mm footprint"
    return "skirt", f"{fp['contact_mm2']:.0f} mm2 flat on the bed"


def settings_args(settings: dict, adhesion: str, material: str, tune: dict) -> list[str]:
    """PrusaSlicer arguments for these settings (added after the profiles, so they win)."""
    a: list[str] = []
    if adhesion == "none":
        a += ["--skirts", "0", "--brim-width", "0"]
    elif adhesion == "skirt":
        a += ["--skirts", "1", "--brim-width", "0"]
    elif adhesion == "brim":
        a += ["--skirts", "0", "--brim-type", "outer_only", "--brim-width", f"{float(settings.get('brim_mm') or 5):g}"]
    elif adhesion == "raft":
        a += ["--raft-layers", "2", "--brim-width", "0"]
    sup = settings.get("supports") or "off"
    if sup not in ("off", "auto"):
        a += ["--support-material", "--support-material-auto"]
        if sup == "plate":
            a += ["--support-material-buildplate-only"]
    if settings.get("infill") is not None:
        a += ["--fill-density", f"{int(settings['infill'])}%"]
    if settings.get("walls"):
        a += ["--perimeters", str(int(settings["walls"]))]
    if settings.get("first_layer") == "gentle":
        # Slow first layer, bed 5 C warmer for it: what holds PETG/PLA down on the Kobra's PEI sheet.
        fil = filament_profile(material)
        bed = int(fil["first_layer_bed_temperature"]) + int(tune.get("bed_offset") or 0) + 5
        a += ["--first-layer-speed", "15", "--first-layer-bed-temperature", str(min(bed, 110))]
    return a


def set_job_settings(db_path: str, job_ids: list[int], settings: dict, material: str | None = None,
                     quality: str | None = None, printer: str | None = None) -> list[dict]:
    """Change how queued jobs will print (they're sliced when they start, so this takes effect).
    printer pins them to one printer; "any" unpins them."""
    changes = validate_settings(settings)
    pin = pin_printer(db_path, printer) if printer else None
    mat = norm_material(material) if material else None
    if material and not mat:
        raise ValueError(f"unknown filament {material!r} -- one of {', '.join(MATERIALS)}")
    if quality and quality not in QUALITIES:
        raise ValueError(f"quality is one of {', '.join(QUALITIES)}")
    out = []
    for jid in job_ids:
        job = get_job(db_path, int(jid))
        if job is None:
            raise ValueError(f"no job {jid}")
        if job["status"] != "queued":
            raise ValueError(f"job {jid} is already {job['status']} -- only queued jobs can change")
        try:
            own = json.loads(job.get("settings") or "{}")
        except (ValueError, TypeError):
            own = {}
        fields = {"settings": json.dumps({**own, **changes})}
        if mat:
            fields["material"] = mat
        if quality:
            fields["quality"] = quality
        if printer:
            fields["pin"] = pin
        _update_job(db_path, int(jid), **fields)
        out.append(get_job(db_path, int(jid)))
    return out


# --- dispatch -----------------------------------------------------------------------------

FREE_STATES = ("idle", "finished", "cancelled")


def _fits(job: dict, printer: dict) -> bool:
    if job.get("pin"):                              # a pinned job goes there or nowhere; where it is doesn't matter
        if job["pin"] != printer["name"]:
            return False
    elif job["location"] not in ("any", "", None) and (printer.get("location") or "") != job["location"]:
        return False
    if job.get("material") and family(job["material"]) != family(printer.get("material")):
        return False
    return bool(printer.get("material"))


def plan(db_path: str, statuses: dict[str, dict] | None = None) -> list[tuple[dict, dict]]:
    """Which queued job goes on which free printer, now. A printer is free when it's online,
    idle, not already running a job, and he has said its bed is clear."""
    queued = [j for j in jobs(db_path) if j["status"] == "queued"]
    ready = [p for p in printers.all_printers(db_path) if p.get("bed_clear") and not p.get("job_id")]
    if not queued or not ready:
        return []                                    # nothing to place: don't ask the printers
    statuses = statuses if statuses is not None else {s["name"]: s for s in printers.fleet(db_path)}
    free = [p for p in printers.all_printers(db_path)
            if p.get("bed_clear") and not p.get("job_id")
            and statuses.get(p["name"], {}).get("state") in FREE_STATES]
    pairs = []
    for job in sorted([j for j in jobs(db_path) if j["status"] == "queued"],
                      key=lambda j: (-int(j["priority"] or 0), j["id"])):
        match = next((p for p in free if _fits(job, p)), None)
        if match is not None:
            pairs.append((job, match))
            free.remove(match)
    return pairs


_recovered = False


def recover(db_path: str, say=None) -> list[int]:
    """After a restart: a job left 'preparing' lost its prep thread (the 04:00 update reboot is
    enough). It can't be picked up mid-levelling, so it is failed, its printer released and
    cooled, and he's told. The bed stays NOT clear -- nobody knows what the printer did."""
    with closing(_conn(db_path)) as conn:
        stuck = [dict(r) for r in conn.execute("SELECT * FROM print_jobs WHERE status = 'preparing'")]
    out = []
    for job in stuck:
        with _lock:
            if job["id"] in _running:
                continue
        _update_job(db_path, job["id"], status="failed", step=None, finished_at=_now(),
                    error=f"interrupted by a Jarvis restart while {job.get('step') or 'preparing'}")
        printer = printers.find(db_path, job.get("printer") or "")
        if printer is not None:
            with closing(_conn(db_path)) as conn:
                conn.execute("UPDATE printers SET job_id = NULL, bed_clear = 0 WHERE name = ?", (printer["name"],))
                conn.commit()
            if printers.status(printer).get("state") not in ("printing", "paused"):
                try:
                    printers.gcode(printer["host"], "M104 S0\nM140 S0")
                except Exception:                                   # noqa: BLE001
                    pass
        out.append(job["id"])
        if say:
            say("printer", f"{job['name']} on {job.get('printer')} was interrupted by a restart while "
                           f"{job.get('step') or 'preparing'} -- I've cooled it down. Check the bed, mark it "
                           "clear, and queue it again.", "normal")
    return out


def dispatch(db_path: str, say=None, run_async: bool = True) -> list[dict]:
    """Start whatever can start. Claims the printer (job_id, bed no longer clear) before the
    prep thread runs, so the next tick can't hand it a second job."""
    global _recovered
    if not _recovered:
        _recovered = True
        try:
            recover(db_path, say)
        except Exception:                                           # noqa: BLE001
            logger.exception("print farm: recovery after restart failed")
    started = []
    for job, printer in plan(db_path):
        with _lock:
            if job["id"] in _running:
                continue
            _running.add(job["id"])
        with closing(_conn(db_path)) as conn:
            conn.execute("UPDATE printers SET job_id = ?, bed_clear = 0 WHERE name = ?", (job["id"], printer["name"]))
            conn.execute("UPDATE print_jobs SET status = 'preparing', step = 'slicing', printer = ? WHERE id = ?",
                         (printer["name"], job["id"]))
            conn.commit()
        started.append({"job": job["id"], "name": job["name"], "printer": printer["name"]})
        if run_async:
            threading.Thread(target=run_job, args=(db_path, job["id"], say), daemon=True,
                             name=f"print-job-{job['id']}").start()
        else:
            run_job(db_path, job["id"], say)
    return started


def _alive(host: str, after: str) -> None:
    """Rinkhals answers 200 to gcode even once Klipper has shut down (kobra-1, 2026-10-27: it died
    on the first heat command and every later step still said OK) -- so ask Klipper itself."""
    hooks = printers.moonraker(host, "/printer/objects/query?webhooks").get("status", {}).get("webhooks", {})
    if hooks.get("state") != "ready":
        msg = (hooks.get("state_message") or hooks.get("state") or "not ready").strip().splitlines()[0]
        raise RuntimeError(f"Klipper is {hooks.get('state')} after {after}: {msg} -- power-cycle the printer "
                           "(a firmware restart doesn't clear this)")


def prepare(host: str) -> None:
    """Levelling is the FIRMWARE's job at print start, not Jarvis's: only check Klipper is alive.

    2026-10-28 at the office: BED_MESH_CALIBRATE through the API -- alone, after G28, in one script
    with it (print-station's runBedLeveling), after BED_MESH_CLEAR or SDCARD_RESET_FILE -- heated,
    wiped, saved and reported success without probing (rockchip: 5 runs, map identical to 3 decimals;
    home printers the same after their first run). The touchscreen's levelling probed at once. What
    probes is Anycubic's own levelling, which a print start runs when its task_settings.auto_leveling
    is 1 -- see check_levelled. Every farm start on 10-27 went out with auto_leveling 0."""
    _alive(host, "uploading")


def check_levelled(host: str, before: tuple[str, dict] | None) -> None:
    """Raise unless the start just made went out through Anycubic's print start with auto_leveling on.
    `before` is printers.last_start_settings from just before starting."""
    after = printers.last_start_settings(host)
    if after is None or (before is not None and after[0] == before[0]):
        raise RuntimeError("the print didn't start through Anycubic's own start, so the bed won't be levelled")
    if str(after[1].get("auto_leveling")) != "1":
        raise RuntimeError("the printer won't level first -- turn on Rinkhals' \"Auto leveling when starting "
                           "prints\" (Apps > Moonraker on the touchscreen)")


def _wait_idle(host: str, timeout: float) -> None:
    """Until the printer has finished every queued command (print-station's waitForReady): the API can
    answer before the macro's own steps are done."""
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            st = printers.moonraker(host, "/printer/objects/query?idle_timeout=state&webhooks=state",
                                    timeout=4).get("status", {})
            if st.get("webhooks", {}).get("state") == "ready" and st.get("idle_timeout", {}).get("state") != "Printing":
                return
        except Exception:                                           # noqa: BLE001
            pass                                                    # Klipper restarting after SAVE_CONFIG
        time.sleep(3)
    raise RuntimeError(f"levelling didn't finish within {timeout / 60:.0f} min")


def _probed(host: str) -> list[float]:
    """The live mesh's probed points, flattened (empty if none)."""
    bm = printers.moonraker(host, "/printer/objects/query?bed_mesh=probed_matrix").get("status", {}).get("bed_mesh", {})
    return [v for row in (bm.get("probed_matrix") or []) for v in row]


def _homed(host: str) -> str:
    return printers.moonraker(host, "/printer/objects/query?toolhead=homed_axes").get("status", {}) \
        .get("toolhead", {}).get("homed_axes") or ""


def _mesh_adjust(host: str, timeout: float = printers.TIMEOUT) -> tuple[str, float, float, float]:
    """(print state, gcode Z, how far the bed mesh is moving the nozzle right now, mm of filament laid)."""
    st = printers.moonraker(host, "/printer/objects/query?print_stats=state,filament_used"
                                  "&gcode_move=gcode_position,homing_origin&toolhead=position",
                            timeout=timeout).get("status", {})
    gz = st["gcode_move"]["gcode_position"][2]
    # the printer's own Z offset (z_offset below) isn't the mesh, so it's taken out
    return (st["print_stats"]["state"], gz, st["toolhead"]["position"][2] - gz - st["gcode_move"]["homing_origin"][2],
            st["print_stats"].get("filament_used") or 0.0)


def hold_mesh(host: str, name: str, minutes: float = 20, z_offset: float = 0.0) -> None:
    """Keep the full bed mesh on through the first layer.

    kobra-1, 2026-10-27: a print started through Rinkhals/Anycubic's print task runs with mesh
    compensation OFF -- the nozzle got exactly 0.000 correction on a bed 2 mm out of level, and
    BED_MESH_PROFILE LOAD=default inside the gcode file didn't stick. The same command sent through the
    API once the print was running turned it on at once (-0.27..-0.49 mm on the low side). So: once it's
    printing low down, load it -- but only when the correction reads exactly zero three times running.
    Done when the first layer is behind it.

    2026-11-01, 164 died "MCU 'nozzle_mcu' shutdown: Timer too close" 16 min into a print. This used to
    load once unconditionally the moment print_stats said printing -- which is DURING Anycubic's start
    (levelling, heating), when Klipper holds every API command until it's done. Each try timed out here
    after 30 s but stayed queued in Moonraker, and ~7 loads (up to 9 min old) hit the printer in one burst
    on the first layer. Since the 10-28 auto_leveling fix the correction was already on both times
    (+0.98 on 164, +0.40 on rockchip). So now: nothing until filament is actually being laid, load only
    on a true zero, and one try -- a command that didn't answer is never repeated.

    z_offset is the printer's own first-layer offset (printers.z_offset; kobra3-164 needed -0.1 mm on
    2026-10-27). It's nudged once, on the first layer, on top of Anycubic's own automatic offset."""
    import time
    deadline, loaded, nudged, zero = time.time() + minutes * 60, False, False, 0
    while time.time() < deadline:
        time.sleep(4)
        try:
            state, gz, adj, laid = _mesh_adjust(host)
        except Exception:                                           # noqa: BLE001
            continue
        if state not in ("printing", "paused"):
            if laid:
                return                                              # finished or cancelled
            continue
        if not laid:
            continue                                                # still the printer's own start
        if gz > 1.0:
            return                                                  # past the first layer
        try:
            if not nudged and z_offset:
                # Once, and only as a nudge (Z_ADJUST): an absolute SET_GCODE_OFFSET Z=0 wiped Anycubic's own
                # automatic Z offset, and 164, 166 and 168 all laid their first layers too high (2026-10-27
                # 22:12-22:16). Only the difference to what's already set: an offset survives from one print
                # to the next, and a plain -0.1 nudge put 164 at -0.2 (2026-10-27 22:25).
                nudged = True
                now = printers.moonraker(host, "/printer/objects/query?gcode_move=homing_origin").get(
                    "status", {}).get("gcode_move", {}).get("homing_origin", [0, 0, 0])[2]
                if abs(float(z_offset) - now) > 0.001:
                    printers.gcode(host, f"SET_GCODE_OFFSET Z_ADJUST={float(z_offset) - now:.3f} MOVE=1", timeout=120)
                    logger.info("print farm: %s -- Z offset nudged to %+.2f", name, float(z_offset))
            zero = zero + 1 if abs(adj) < 0.0005 else 0
            if zero >= 3 and not loaded:
                loaded = True
                printers.gcode(host, "BED_MESH_PROFILE LOAD=default", timeout=120)
                logger.info("print farm: %s -- mesh correction was off at Z %.2f; loaded the full bed mesh", name, gz)
        except Exception:                                           # noqa: BLE001
            logger.exception("print farm: %s -- a first-layer command didn't answer; not repeating it", name)
            return
    logger.warning("print farm: %s -- gave up holding the bed mesh after %.0f min", name, minutes)


_holding: set[str] = set()
_holding_lock = threading.Lock()


def start_hold(host: str, name: str, z_offset: float = 0.0) -> bool:
    """hold_mesh in the background, once per printer at a time."""
    with _holding_lock:
        if host in _holding:
            return False
        _holding.add(host)

    def run():
        try:
            hold_mesh(host, name, z_offset=z_offset)
        finally:
            with _holding_lock:
                _holding.discard(host)
    threading.Thread(target=run, daemon=True, name=f"print-mesh-{name}").start()
    return True


def guard_meshes(db_path: str) -> list[str]:
    """Every few seconds: any printer on its first layer gets the bed mesh held on, however the print
    was started. 2026-10-27 kobra3-166 re-printed a file from its own screen, so the farm's hold never ran,
    and its first layer went down up to 1 mm high at the back of a bed that sags 1 mm there -- adhesion
    failed on clean, glued plates."""
    started = []
    for p in printers.all_printers(db_path):
        if not p.get("online") or p["host"] in _holding:
            continue
        try:
            state, gz, _, _ = _mesh_adjust(p["host"], timeout=2)
        except Exception:                                           # noqa: BLE001
            continue
        if state == "printing" and gz <= 1.0 and start_hold(p["host"], p["name"], p.get("z_offset") or 0.0):
            started.append(p["name"])
    return started


def run_job(db_path: str, job_id: int, say=None) -> None:
    job = get_job(db_path, job_id)
    printer = printers.find(db_path, job["printer"]) if job else None
    step = "slicing"
    printed = False
    try:
        if printer is None:
            raise RuntimeError("its printer has gone")
        material = printer["material"]
        sliced = slice_job(db_path, job, printer, material)
        _update_job(db_path, job_id, gcode=sliced["gcode"], est_min=sliced["est_min"],
                    filament_g=sliced["filament_g"], step="uploading",
                    note=f"{sliced.get('adhesion', 'skirt')}: {sliced.get('why', '')}"[:200])
        step = "uploading"
        remote = printers.upload(printer, sliced["gcode"])
        _update_job(db_path, job_id, printer_file=remote, step="levelling")
        step = "levelling"
        prepare(printer["host"])
        step = "starting"
        _update_job(db_path, job_id, step="starting")
        before = printers.last_start_settings(printer["host"])
        printers.act(printer["host"], "start", remote)
        try:
            check_levelled(printer["host"], before)
        except Exception:
            printers.act(printer["host"], "cancel")              # never print on an old bed map
            raise
        start_hold(printer["host"], printer["name"], printer.get("z_offset") or 0.0)
        printed = True
        _update_job(db_path, job_id, status="printing", step=None, started_at=_now())
        with closing(_conn(db_path)) as conn:
            conn.execute("UPDATE printers SET state = 'printing', filename = ? WHERE name = ?", (remote, printer["name"]))
            conn.commit()
        if say:
            eta = f", about {sliced['est_min'] // 60}h {sliced['est_min'] % 60}m" if sliced.get("est_min") else ""
            say("printer", f"Started {job['name']} on {printer['name']} ({printer.get('location')}){eta}.", "normal")
    except Exception as exc:                                        # noqa: BLE001
        logger.exception("print job %s failed while %s", job_id, step)
        _update_job(db_path, job_id, status="failed", step=None, error=f"{step}: {exc}"[:500], finished_at=_now())
        with closing(_conn(db_path)) as conn:
            # nothing was printed on it: the bed is as clear as he said it was
            conn.execute("UPDATE printers SET job_id = NULL, bed_clear = ? WHERE name = ?",
                         (0 if printed else 1, (printer or {}).get("name") or (job or {}).get("printer")))
            conn.commit()
        if step in ("levelling", "starting") and printer is not None:
            try:
                printers.gcode(printer["host"], "M104 S0\nM140 S0")      # don't leave it heating
            except Exception:                                       # noqa: BLE001
                pass
        if say:
            say("printer", f"Couldn't start {job['name'] if job else job_id} on {(printer or {}).get('name')}: "
                           f"{step} failed -- {exc}", "normal")
    finally:
        with _lock:
            _running.discard(job_id)


def on_print_end(db_path: str, printer: dict, outcome: str) -> str:
    """printers.watch_tick saw a print end. Close its job, learn from what print_watch adjusted,
    and say what's next. Returns extra words for the end-of-print message."""
    job_id = printer.get("job_id")
    if not job_id:
        # Started from the printer's own screen: no job to close, but the part is on the bed all the same.
        # 2026-10-27 kobra3-166's cancelled reprint left bed_clear=1 and the farm nearly printed over it.
        with closing(_conn(db_path)) as conn:
            conn.execute("UPDATE printers SET bed_clear = 0 WHERE name = ?", (printer["name"],))
            conn.commit()
        return ""
    job = get_job(db_path, job_id)
    if job and job["status"] != "printing":
        # the print that ended isn't this job's: the job was handed this (cleared) printer before the
        # watcher noticed the old print end. 2026-10-28 job 57 was closed as rockchip's cancelled test.
        return ""
    status = {"finished": "done", "cancelled": "cancelled"}.get(outcome, "failed")
    _update_job(db_path, job_id, status=status, finished_at=_now(), step=None)
    with closing(_conn(db_path)) as conn:
        conn.execute("UPDATE printers SET job_id = NULL, bed_clear = 0 WHERE name = ?", (printer["name"],))
        conn.commit()
    extra = ""
    if status == "done":
        learned = learn(db_path, printer["name"], printer.get("material"), job_id)
        if learned:
            extra += f" Next {printer.get('material')} print on it starts from {learned}."
    waiting = [j for j in jobs(db_path) if j["status"] == "queued"]
    if waiting:
        extra += f" {len(waiting)} job(s) waiting -- clear the bed and tell me."
    return extra


def learn(db_path: str, printer: str, material: str | None, job_id: int) -> str | None:
    """Carry what print_watch had to change in a print that then FINISHED into the next slice for
    this printer and filament (bounded: +-15 C nozzle, +-10 C bed, 0.9-1.15 flow)."""
    if not material:
        return None
    from . import print_watch
    changes = print_watch.adjustments_for_job(db_path, job_id)
    if not changes:
        return None
    t = tuning(db_path, printer, material)
    nozzle = max(-15, min(15, int(t["nozzle_offset"]) + changes.get("nozzle", 0)))
    bed = max(-10, min(10, int(t["bed_offset"]) + changes.get("bed", 0)))
    flow = max(0.9, min(1.15, round(float(t["flow"]) * changes.get("flow", 1.0), 3)))
    with closing(_conn(db_path)) as conn:
        conn.execute("""INSERT INTO print_tuning (printer, material, nozzle_offset, bed_offset, flow, prints, updated_at)
                        VALUES (?,?,?,?,?,1,?)
                        ON CONFLICT(printer, material) DO UPDATE SET nozzle_offset = excluded.nozzle_offset,
                            bed_offset = excluded.bed_offset, flow = excluded.flow,
                            prints = print_tuning.prints + 1, updated_at = excluded.updated_at""",
                     (printer, material, nozzle, bed, flow, _now()))
        conn.commit()
    bits = []
    if nozzle:
        bits.append(f"nozzle {nozzle:+d}C")
    if bed:
        bits.append(f"bed {bed:+d}C")
    if abs(flow - 1) > 0.001:
        bits.append(f"flow {flow:.0%}")
    return ", ".join(bits) or None
