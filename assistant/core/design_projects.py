"""Design projects: what makes Jarvis a design specialist instead of a shape-placer.

Jack, 2026-10-25: "Maybe he needs to act more like a design specialist. Like I say let's create a
hexapod and he starts by asking some general questions. Then gathers all the right parts and their
sizes and shapes and mounts and anything needed to actually make the thing." And the same tool for a
single piece: "I need a mount that can hold my phone on this rail."

A project remembers, across days and conversations, everything a designer keeps in their head: the
goal, his requirements and constraints, the questions asked and his answers, the parts (from the
researched library, studio_parts.py), the decisions made and why, the concept, and which studio design
it's built in. The routine it follows -- scope, research, concept, build, check, refine -- lives in
DESIGN_NOTE (the brain's playbook); this module is the memory and the honest second look
(review(): a picture of the design judged against the brief).
"""
import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

STATUSES = ("scoping", "researching", "concept", "building", "checking", "refining", "done", "parked")

TABLE = """
CREATE TABLE IF NOT EXISTS design_projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'piece',
    status TEXT NOT NULL DEFAULT 'scoping', brief TEXT NOT NULL DEFAULT '{}', parts TEXT NOT NULL DEFAULT '[]',
    design_id TEXT, log TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)
"""

DESIGN_NOTE = (
    "\n\nDESIGN SPECIALIST (the Design Studio in his headset, and chat). When he wants to design or make a "
    "physical thing -- a whole machine (rover, hexapod, robot arm) or one piece (a mount, bracket, clamp, "
    "case, adapter) -- you are a mechanical design specialist working WITH him, not a shape placer:\n"
    "1. SCOPE first. design_project start, then ask 2-5 short questions that change the design (what it "
    "holds or attaches to and exactly which model, size/weight limits, loads, indoor/outdoor/heat, parts he "
    "already owns, how it should look or move). One small piece needs fewer questions than a whole robot. "
    "Record his answers (design_project update).\n"
    "2. RESEARCH every real thing it touches -- parts_research with exact model names (his phone model, the "
    "rail type, servo, motor, battery, board, bearing, extrusion). It runs in the background (a few minutes "
    "per part); say so, and carry on scoping meanwhile. Check parts_library first: researched parts are "
    "reused. Never guess a real part's dimensions. Anything only he can know (an unmarked rail, a printed "
    "part he already has) -> ask him to measure it with calipers and record it (parts_library measured). "
    "If he's looking at the thing in the headset, headset_command look can identify it, then research the "
    "standard it follows.\n"
    "3. CONCEPT before geometry: say in a few plain sentences how it will work (how it attaches, what holds "
    "what, how it's printed and assembled, screws/inserts, print orientation for strength) and get his OK.\n"
    "4. BUILD in the studio: place_part puts a researched part on the bench as a see-through ghost; design "
    "around it; pocket cuts exactly what that part needs into a printed part. Use primitives for blocky "
    "things and CODE parts (build123d) for anything shaped -- clamps, cradles, hinges, curves, fillets, "
    "lofts, text. Give code parts named variables for every dimension he might change so 'make it 10 mm "
    "longer' is one vars op. Holes go INTO the part they cut (into:<part> or cut).\n"
    "5. CHECK before you say it's done: fix every warning studio_edit returns, then studio_review -- look at "
    "the picture against the brief and fix what's wrong. Printability: 3+ perimeters' worth of wall (>=2 mm), "
    "no unsupported overhang beyond 45 deg in the print orientation, fits a 250 mm bed, heat-set inserts for "
    "screws that get re-tightened, 0.2-0.3 mm clearance per side for fits.\n"
    "6. REFINE live: he'll say 'longer', 'thicker', 'move that hole' -- change the variable or op, re-check.\n"
    "Keep the project current (status, decisions with the why). Speak like a designer: the key numbers and "
    "the reasons, not a list of ops."
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(TABLE)
    return conn


def _row(r) -> dict:
    d = dict(r)
    for k in ("brief", "parts", "log"):
        d[k] = json.loads(d[k] or ("{}" if k == "brief" else "[]"))
    return d


def _active_id(db_path: str) -> int | None:
    from . import studio
    with closing(studio._conn(db_path)) as conn:
        v = studio._state_get(conn, "design_project")
    return int(v) if v else None


def _set_active(db_path: str, pid: int | None) -> None:
    from . import studio
    with closing(studio._conn(db_path)) as conn:
        studio._state_set(conn, "design_project", pid or None)
        conn.commit()


def get(db_path: str, pid: int | None = None) -> dict | None:
    pid = pid or _active_id(db_path)
    if not pid:
        return None
    with closing(_conn(db_path)) as conn:
        r = conn.execute("SELECT * FROM design_projects WHERE id = ?", (int(pid),)).fetchone()
    return _row(r) if r else None


def find(db_path: str, ref) -> dict | None:
    if ref is None or ref == "":
        return get(db_path)
    if str(ref).isdigit():
        return get(db_path, int(ref))
    with closing(_conn(db_path)) as conn:
        r = conn.execute("SELECT * FROM design_projects WHERE lower(title) LIKE ? ORDER BY updated_at DESC",
                         (f"%{str(ref).lower()}%",)).fetchone()
    return _row(r) if r else None


def listing(db_path: str) -> list[dict]:
    with closing(_conn(db_path)) as conn:
        rows = conn.execute("SELECT id, title, scope, status, updated_at FROM design_projects ORDER BY updated_at DESC LIMIT 30").fetchall()
    active = _active_id(db_path)
    return [{**dict(r), "active": r["id"] == active} for r in rows]


def start(cfg, title: str, goal: str = "", scope: str = "piece") -> dict:
    """A new project, with its own studio design, made the active one."""
    from . import studio
    design = studio.new_design(cfg, title)
    now = _now()
    brief = {"goal": goal, "requirements": [], "constraints": [], "questions": [], "decisions": [], "concept": ""}
    with closing(_conn(cfg.db_path)) as conn:
        cur = conn.execute("INSERT INTO design_projects (title, scope, brief, design_id, log, created_at, updated_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (title, scope if scope in ("piece", "machine") else "piece", json.dumps(brief),
                            design.get("id"), json.dumps([{"at": now, "text": "started"}]), now, now))
        conn.commit()
        pid = cur.lastrowid
    _set_active(cfg.db_path, pid)
    return view(cfg.db_path, get(cfg.db_path, pid))


def open_project(cfg, ref) -> dict:
    from . import studio
    p = find(cfg.db_path, ref)
    if p is None:
        raise ValueError(f"no design project matching {ref!r}")
    _set_active(cfg.db_path, p["id"])
    if p.get("design_id"):
        try:
            studio.open_design(cfg, p["design_id"])
        except studio.StudioError:
            pass
    return view(cfg.db_path, p)


def update(db_path: str, pid: int | None, args: dict) -> dict:
    p = get(db_path, pid)
    if p is None:
        raise ValueError("no active design project -- start one (design_project action:'start')")
    b = p["brief"]
    log = p["log"]
    for k in ("goal", "concept"):
        if args.get(k):
            b[k] = str(args[k])
            log.append({"at": _now(), "text": f"{k}: {str(args[k])[:200]}"})
    for k, field in (("add_requirements", "requirements"), ("add_constraints", "constraints"), ("decisions", "decisions")):
        for item in args.get(k) or []:
            b.setdefault(field, []).append(str(item))
            log.append({"at": _now(), "text": f"{field[:-1]}: {str(item)[:200]}"})
    for q in args.get("questions") or []:
        b.setdefault("questions", []).append({"q": str(q), "a": None})
    for q, a in (args.get("answers") or {}).items():
        hit = next((x for x in b.get("questions", []) if x["q"].lower() == str(q).lower()), None)
        if hit:
            hit["a"] = str(a)
        else:
            b.setdefault("questions", []).append({"q": str(q), "a": str(a)})
        log.append({"at": _now(), "text": f"answer: {q} -> {a}"})
    parts = p["parts"]
    for item in args.get("parts") or []:
        pid_ = str(item.get("id") or item.get("part") or "")
        if not pid_:
            continue
        hit = next((x for x in parts if x["id"] == pid_), None)
        row = {"id": pid_, "qty": int(item.get("qty") or 1), "role": str(item.get("role") or "")}
        if hit:
            hit.update(row)
        else:
            parts.append(row)
    status = args.get("status")
    if status and status not in STATUSES:
        raise ValueError(f"status is one of {', '.join(STATUSES)}")
    with closing(_conn(db_path)) as conn:
        conn.execute("UPDATE design_projects SET brief = ?, parts = ?, log = ?, status = COALESCE(?, status), "
                     "title = COALESCE(?, title), updated_at = ? WHERE id = ?",
                     (json.dumps(b), json.dumps(parts), json.dumps(log[-200:]), status, args.get("title"), _now(), p["id"]))
        conn.commit()
    return view(db_path, get(db_path, p["id"]))


def add_parts(db_path: str, pid: int | None, items: list[dict]) -> None:
    p = get(db_path, pid)
    if p is None:
        return
    update(db_path, p["id"], {"parts": items})


def view(db_path: str, p: dict | None) -> dict:
    """The project as the brain sees it, with each part's library status (researching / ready / failed)."""
    if p is None:
        return {"active": None}
    from . import studio_parts
    parts = []
    for item in p["parts"]:
        lib = studio_parts.get(db_path, item["id"])
        parts.append({**item, **(studio_parts.brief(lib) if lib else {"status": "not in the library"})})
    open_q = [q["q"] for q in p["brief"].get("questions", []) if not q.get("a")]
    return {"id": p["id"], "title": p["title"], "scope": p["scope"], "status": p["status"], "brief": p["brief"],
            "open_questions": open_q, "parts": parts, "studio_design": p.get("design_id"),
            "recent": [x["text"] for x in p["log"][-8:]]}


# --- the second look -----------------------------------------------------------------------------

REVIEW_SYSTEM = (
    "You are a senior mechanical designer reviewing a 3D-printable design for its owner. You get a picture of "
    "the design from four sides (a 3/4 view, front, right side, top; mm grid; see-through cyan = reference "
    "parts it must fit around, like a servo or phone), the design brief, and the part list. Judge it honestly "
    "against the brief: does it do the job; do the real parts fit and have clearance; is anything floating, "
    "missing, too thin (<2 mm walls), unprintable (big unsupported overhangs for its obvious print "
    "orientation), weak where it's loaded, or plain wrong? Be specific (which part, which side, roughly how "
    "many mm). If it's good, say so briefly. End with a short numbered list of fixes, most important first.")


def review(cfg, question: str = "", llm=None) -> dict:
    """Render the current studio design and have Claude look at it against the brief."""
    from . import studio, studio_parts, studio_render
    row, doc = studio.load(cfg)
    items = []
    for b in studio.bodies(doc):
        if b["role"] == "hole":
            continue
        m = studio.body_geom(b) if b["role"] == "body" else studio.part_geom(b["parts"][0])
        if m.is_empty():
            continue
        color = tuple(b.get("color") or (0.25, 0.8, 0.9))
        items.append((studio.triangles(m), color, 0.3 if b["role"] == "ghost" else 1.0))
    jpeg = studio_render.render(items, row["name"])
    path = studio.studio_dir(cfg, row["id"]) / f"review-{row['rev']}.jpg"
    path.write_bytes(jpeg)
    p = get(cfg.db_path)
    summary = studio.summary(cfg)
    prompt = ("DESIGN: " + json.dumps({"name": row["name"], "parts": summary.get("parts"), "warnings": summary.get("warnings")})[:12000]
              + "\n\nBRIEF: " + (json.dumps(view(cfg.db_path, p)["brief"]) if p else "(no project brief -- judge it as a general design)")
              + (f"\n\nWHAT HE OR THE DESIGNER WANTS CHECKED: {question}" if question else "")
              + "\n\nThe picture is image_1.jpg.")
    llm = llm or studio_parts._get_llm()
    critique = llm.research(prompt, system_prompt=REVIEW_SYSTEM, timeout=240, web_search=False, images=[jpeg])
    return {"critique": (critique or "").strip(), "picture": str(path), "version": row["rev"]}
