"""The designer: a background job that actually designs a printable thing in the Design Studio.

Jack, 2026-10-26, looking at the hexapod the chat brain had built: "I wanted the minority report and I
got the Flintstones ... just sticks floating in the air ... they look like tinker toys." Measured cause:
the voice brain (Sonnet, 300 s per turn) was doing mechanical design inside a conversation -- stacking
boxes and drilling at coordinates it worked out in its head, from the wrong one of two SG90 records.
Sixty-one primitives, no servo pocket, no horn mount, its first leg batch killed by the turn timeout.

So design is no longer done in the conversation. The brain hands the brief here (design_build); this
runs ONE long Claude session (Opus, up to 45 min) with a narrow set of studio tools, that:
  1. looks for a proven open-source design first and imports it (design_import) when one fits --
     Jack chose "adapt proven designs" -- recording login-only finds for him to download;
  2. designs every printed part as real CAD code (build123d) from the tested `mech` features
     (assistant/cadlib/mech.py: servo pockets, ear mounts, horn recesses, screw holes, inserts,
     board standoffs, battery trays), with the servos and boards shown as ghosts;
  3. renders and critiques its own work (studio_review) and fixes it before calling it done;
  4. leaves the project record current and tells him in chat when it's finished.
One job at a time: it shares Jack's Claude account with Jarvis's own brain.
"""
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

JOB_TIMEOUT = 45 * 60
MODEL = "opus"
# Per-turn thinking cap. Job 3 (2026-10-30, 3-DOF leg redesign) read three parts, then spent two whole
# turns -- 64,000 thinking tokens, ~15 min each, every token of output -- working the leg geometry out in
# its head, hit max_tokens with no tool call both times, and died at the 45 min cap with nothing on the
# bench. Capped, a turn has to end in an edit or a query.
MAX_THINKING = 16000
SOURCE = "design_studio"

# The studio tools the designer may call (personal_tools serves them through the MCP bridge). Nothing
# that prints, messages, or touches anything outside the bench.
TOOL_NAMES = ("studio_state", "studio_edit", "studio_query", "studio_undo", "studio_review", "studio_designs",
              "design_project", "parts_library", "parts_research", "design_import")

_lock = threading.Lock()
_current: dict | None = None

# The numbers mech.py builds from, handed to the designer up front: its first run spent turns probing them
# through failing scripts. Same tables (studio_components) the CAD worker loads.
from . import studio_components as _comps  # noqa: E402
MECH_TABLES = json.dumps({
    "servos (mm; ear_z = ear underside above the case bottom; shaft_x = shaft axis from case centre)": {
        "sg90": {"case": [22.8, 12.2, 22.7], "ear_len": 32.3, "ear_t": 2.5, "ear_z": 15.9, "holes_c_c": 27.8,
                 "shaft_x": 5.5, "horn_top_above_bottom": 31.0},
        "mg90s": {"case": [22.8, 12.2, 22.5], "ear_len": 32.5, "ear_t": 2.5, "ear_z": 15.9, "holes_c_c": 27.8,
                  "shaft_x": 5.5},
        "mg996r": {"case": [40.7, 19.7, 37.0], "ear_len": 54.0, "ear_t": 2.8, "ear_z": 26.5, "holes_c_c": 48.0,
                   "shaft_x": 10.0}},
    "fasteners": _comps.FASTENERS,
    "boards": {k: {"L": v["L"], "W": v["W"], "holes": v["holes"], "screw": v.get("screw")} for k, v in _comps.COMPONENTS.items()},
    "18650": {"d": 18.6, "len": 65.5, "len_protected": 69.5},
})


DESIGNER_SYSTEM = """You are a senior mechanical designer working for Jack in his Design Studio. You design \
real things he will print on his Anycubic Kobra 3 printers (250 x 250 x 260 mm bed, PETG/PLA, 0.4 mm nozzle) and \
assemble with real screws and parts. You work alone in the background; he sees the bench update live and reads \
your report when you finish. Your output is judged against what a competent product designer would hand over -- \
not against "something is on the bench".

THE BAR. Every printed part must:
- be one solid, closed body that prints flat on the bed in a sensible orientation (no unsupported overhang beyond \
45 deg, flat face down, layer lines across the load);
- have real walls (>= 2 mm, >= 2.4 mm around screw holes), fillets on outside edges (1-3 mm) and inside corners \
that carry load, ribs or gussets where a lever arm meets a plate;
- join the parts it touches with a REAL fastening: servos drop into servo pockets and screw down by their ears; \
servo horns sit in horn recesses and are screwed through; plates join with M2/M2.5/M3 screws into heat-set \
inserts or self-tapping pilots, or with nuts in nut traps -- never by "touching";
- leave 0.2-0.3 mm clearance per side for anything that slides or drops in;
- carry every real component (servo, board, battery) on purpose-built features, with cable routes.
Nothing floats. Nothing is a bare box standing in for a part. If a part would look like a child's block, \
redesign it.

HOW YOU BUILD -- CAD CODE, NOT BLOCKS. Each printed part is ONE code part:
  studio_edit ops:[{op:'code', name:'coxa_bracket_FL', script:'...', vars:{...}, at:[x,y,z], rot:[rx,ry,rz]}]
The script is build123d (algebra mode: Box, Cylinder, Pos, Rot, fillet, chamfer, extrude, Polygon, \
make_face...; `from build123d import *` is implied, math available) and assigns the finished solid to `result`. \
Use a variable for every dimension he might change. The shape is re-centred on placement: footprint centre at \
`at`, base at z of `at`. Build the part in its own frame, then place it.

`mech` is available in every script -- tested features with datasheet numbers. USE THEM instead of inventing:
  mech.servo_pocket(model="sg90", fit=0.3, depth=None, screws="tap", wire_slot=True, flush_ears=False)  CUTTER
      ears rest on the surface at z 0, case pocket goes down ear_z (15.9 for sg90); shaft toward +x
  mech.servo_mount(model, wall=2.4, floor=2.0, fit=0.3, open_bottom=False)   positive cradle holding a servo by its ears
  mech.servo_body(model, horn=True)   the servo as a solid (for ghosts / clearance), case centred, bottom z 0, shaft +x
  mech.servo_horn_top(model)          height of the horn's top face above the servo bottom (31.0 for sg90)
  mech.horn_cut(model, depth=None, fit=0.25, screw_holes=2)   CUTTER: horn recess + centre screw clearance + arm pilots;
      hub on origin, arm along +x
  mech.screw_hole(size="M3", depth=10, kind="clearance"|"tap"|"insert", head="none"|"cap"|"csk")   CUTTER
  mech.nut_trap(size, depth=2.6, slot=0)   CUTTER;   mech.boss(size, height, kind="insert")   positive
  mech.board_standoffs(board_key, height=None, kind="tap")   positive, board centred (Pi Zero: "rpizero2w" -- the
      Pi Zero W has the same 58 x 23 mm hole pattern)
  mech.board_cradle(board_key)   positive, for boards with NO holes (all ESP32 DevKits: "esp32-s3-devkitc-1")
  mech.battery_tray(cells=3, protected=False)   positive open tray for 18650s with a strap groove
  mech.rounded_box(l, w, h, r=2, edge_r=0)
  mech.servo(model) -> dict of its numbers; mech.SERVOS, mech.BOARDS, mech.FASTENERS, mech.CELL_18650
CUTTERS start at z 0 and go DOWN: place them at the surface they cut into, then subtract, e.g.
  result = plate - Pos(30, 0, t) * mech.servo_pocket("sg90")
Servos known: sg90, mg90s, mg996r. Ghosts: show each servo / board / battery as {op:'code', ..., ghost:true} \
using mech.servo_body etc. so he sees the mechanism, not just plastic.

PROVEN DESIGNS FIRST (Jack's choice: adapt proven designs). Before designing a known kind of machine (hexapod, \
quadruped, robot arm, rover, pan-tilt, enclosure for a known board), WebSearch for open-source designs that \
match his parts. If one has downloadable STEP/STL/3MF on GitHub (or another direct link) with a licence that \
allows personal use, design_import it (it lands assembled, one named piece per sub-assembly), judge it, then \
ADAPT it: re-pocket for his servos, add his battery tray / boards, cut mounting holes, replace parts that \
don't fit with your own code parts. Designs on MakerWorld / Printables / Thingiverse need his login: record \
them in the project (decisions: "candidate: <name> <url> -- why") so he can download and drop them in, and \
carry on designing your own meanwhile. Say where every imported part came from and its licence.

PACE. Work on the bench, not in your head. Build one part (or one change) at a time, then measure it with \
studio_query and fix it before the next; let the kernel answer geometry questions instead of deriving \
coordinates by hand. A big change (new joint, new lengths, new angles) is several small edits, each checked. \
You have 45 minutes in total and nothing counts until it is on the bench.

PROCESS.
1. design_project get -- the brief, his answers, decisions, parts. parts_library for researched parts \
(his calipers win; where the library disagrees with mech's datasheet numbers, prefer measured > datasheet > \
retailer, and say which you used).
2. Decide the concept (how it works, how it goes together, print orientation, fasteners) and record it: \
design_project update concept + decisions. Do not ask questions -- you work alone; make the sensible call, \
record the assumption, and list it in your report.
3. Build on the CURRENT studio design. If it holds a failed earlier attempt made of loose primitives, start a \
fresh design (studio_designs action:'new') named for the project, and leave the old one alone.
4. Build part by part. After each studio_edit read the warnings and fix them. Keep it to the parts that \
matter: for a symmetric machine, build one leg/module properly, then duplicate or mirror it.
5. studio_review with a pointed question. Fix what it finds. Repeat until it passes -- at least one review, \
at most four.
6. design_project update status:'checking' (or 'building' if unfinished) with what's done and what's left.

FINAL ANSWER (it is posted to Jack in chat, keep it under 150 words, plain sentences, no markdown lists of \
ops): what is on the bench now, which proven design it came from (if any) and its licence, the key numbers, \
what he should check or measure before printing (e.g. calipers on his servos), and anything you couldn't do."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS design_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER, brief TEXT NOT NULL, status TEXT NOT NULL,
        design_id TEXT, result TEXT, error TEXT, started_at TEXT, finished_at TEXT, created_at TEXT NOT NULL)""")
    return conn


def _set(db_path: str, jid: int, **fields) -> None:
    with closing(_conn(db_path)) as conn:
        conn.execute(f"UPDATE design_jobs SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                     (*fields.values(), jid))
        conn.commit()


def _row(r) -> dict:
    return dict(r) if r else None


def jobs(db_path: str, limit: int = 10) -> list[dict]:
    with closing(_conn(db_path)) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM design_jobs ORDER BY id DESC LIMIT ?", (limit,))]


def status(cfg) -> dict:
    """The running job (with how long it's been going and the bench's latest version), else the last one."""
    from . import design_projects, studio
    with closing(_conn(cfg.db_path)) as conn:
        r = _row(conn.execute("SELECT * FROM design_jobs ORDER BY id DESC LIMIT 1").fetchone())
    if not r:
        return {"job": None}
    out = {"job": {k: r[k] for k in ("id", "status", "brief", "started_at", "finished_at", "result", "error")}}
    if r["status"] == "running" and r["started_at"]:
        started = datetime.fromisoformat(r["started_at"])
        out["job"]["minutes_running"] = round((datetime.now(timezone.utc) - started).total_seconds() / 60, 1)
        try:
            s = studio.summary(cfg)
            out["bench"] = {"design": s.get("design"), "parts": len(s.get("parts") or []),
                            "warnings": (s.get("warnings") or [])[:5]}
        except Exception:                                    # noqa: BLE001 -- status must not fail on the bench
            pass
        p = design_projects.get(cfg.db_path)
        if p:
            out["project"] = {"status": p.get("status"), "concept": p.get("concept"),
                              "latest_decisions": (p.get("decisions") or [])[-3:]}
    return out


def start(cfg, brief: str, owner_user_id: int, tool_schemas: list[dict]) -> dict:
    """Queue one design job and start it. Refuses a second while one is running."""
    global _current
    from . import design_projects
    brief = (brief or "").strip()
    if not brief:
        raise ValueError("the designer needs a brief -- what to design and for what")
    with _lock:
        if _current is not None:
            raise ValueError(f"the designer is already working on job {_current['id']} -- check design_build status")
        project = design_projects.get(cfg.db_path)
        with closing(_conn(cfg.db_path)) as conn:
            cur = conn.execute("INSERT INTO design_jobs (project_id, brief, status, created_at) VALUES (?, ?, 'running', ?)",
                               (project["id"] if project else None, brief[:4000], _now()))
            conn.commit()
            jid = cur.lastrowid
        _current = {"id": jid}
    threading.Thread(target=_run, args=(cfg, jid, brief, owner_user_id, tool_schemas),
                     name=f"designer-{jid}", daemon=True).start()
    return {"job": jid, "status": "running", "project": project["title"] if project else None}


def _run(cfg, jid: int, brief: str, owner_user_id: int, tool_schemas: list[dict]) -> None:
    global _current
    from .. import config
    from . import db, design_projects
    from .setup import build_llm
    _set(cfg.db_path, jid, started_at=_now())
    began = time.monotonic()
    try:
        llm = build_llm(config.load_config(), owner_user_id=owner_user_id)
        llm.model = MODEL
        project = design_projects.get(cfg.db_path)
        instructions = ("MECH TABLES (so you needn't probe them): " + MECH_TABLES + "\n\n"
                        + f"BRIEF FROM JACK (via Jarvis): {brief}\n\n"
                        + (f"ACTIVE PROJECT: {json.dumps(design_projects.view(cfg.db_path, project), default=str)[:12000]}\n\n"
                           if project else "There is no active design project: start one (design_project start) first.\n\n")
                        + "Design it now, to the bar in your instructions. Finish with the report for Jack.")
        report = llm.engineer(instructions, DESIGNER_SYSTEM, tool_schemas, timeout=JOB_TIMEOUT,
                              employee_key="designer", max_thinking_tokens=MAX_THINKING)
        report = (report or "").strip() or "The designer finished but wrote no report."
        _set(cfg.db_path, jid, status="done", result=report[:6000], finished_at=_now())
        logger.info("designer: job %s done in %.0f s", jid, time.monotonic() - began)
        db.add_message(cfg.db_path, owner_user_id, "assistant", f"Design Studio: {report}", source=SOURCE)
    except Exception as exc:                                         # noqa: BLE001
        logger.exception("designer: job %s failed", jid)
        _set(cfg.db_path, jid, status="failed", error=f"{type(exc).__name__}: {exc}"[:800], finished_at=_now())
        db.add_message(cfg.db_path, owner_user_id, "assistant",
                       f"Design Studio: the designer stopped before finishing ({exc}). What it built so far is on the bench.",
                       source=SOURCE)
    finally:
        with _lock:
            _current = None


def recover(db_path: str) -> None:
    """At startup: a job marked running belongs to a process that's gone."""
    with closing(_conn(db_path)) as conn:
        conn.execute("UPDATE design_jobs SET status = 'failed', error = 'Jarvis restarted while it was running', "
                     "finished_at = ? WHERE status = 'running'", (_now(),))
        conn.commit()
