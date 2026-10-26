"""The studio's parts library: real things, researched, with the dimensions needed to design around them.

Jack, 2026-10-25: "Give Jarvis the ability to research parts. Gather required knowledge and then help
me design what I want." A design is only as good as its numbers -- the 2026-10-25 hexapod guessed a
servo pocket and got it wrong. So every real thing a design touches (a servo, his phone, a rail, a
bearing, a motor, a battery, an extrusion) becomes a library part, researched from datasheets and
retailer listings, saved with where each number came from and how sure it is.

A part spec, in the part's own frame (origin = centre of its footprint, z 0 = its underside as it's
normally installed, +Z up, X along its length):
  name, category, summary, dims {label: mm},
  envelope:  [{kind: box|cylinder, size:[w,d,h], at:[x,y,z], rot?, label}] -- what it looks like
             (a see-through ghost on the bench to design around),
  cutout:    [{kind, size, at, rot?, label}] -- what to REMOVE from a part to mount it, clearances
             included (body pocket, screw ears, cable exit, shaft/horn clearance),
  mount_holes: [{at, d, screw, axis}], attach_points: [{name, at, axis}] (a servo's output shaft...),
  how_to_mount, sources [{title, url}], confidence: datasheet|retailer|measured|estimated,
  uncertain: [...], ask_jack: [things only he can measure].

Research runs in the background (a Claude research call with web search, a couple of minutes per
batch) so a voice turn never hangs; results land here and on the design project that asked.
"""
import json
import logging
import re
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

CONFIDENCE = ("measured", "datasheet", "retailer", "estimated")
KINDS = ("box", "cylinder")

TABLE = """
CREATE TABLE IF NOT EXISTS studio_parts (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT, aliases TEXT, spec TEXT NOT NULL,
    confidence TEXT, status TEXT NOT NULL DEFAULT 'ready', error TEXT, project_id INTEGER,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL)
"""

RESEARCH_SYSTEM = """You are the parts researcher for a 3D-design studio. The owner designs and 3D prints
mounts, enclosures and robots; the designer needs EXACT physical dimensions of real parts to design
around. Use web search: manufacturer datasheets and mechanical drawings first, then reputable retailer
listings (Pololu, Adafruit, SparkFun, ServoCity, Digikey, Mouser, the maker's own store), then
well-documented community measurements. Never invent a number: if sources disagree, say so in
`uncertain` and use the most authoritative; if no source gives it, mark confidence "estimated" and
list it in `ask_jack` so the owner can measure it with calipers.

Answer with ONE JSON object and nothing else, in this exact shape (all lengths in millimetres):
{
 "id": "short-kebab-id e.g. feetech-sts3215",
 "name": "human name",
 "category": "servo|motor|board|battery|phone|rail|extrusion|bearing|fastener|sensor|wheel|other",
 "aliases": ["other names people use"],
 "summary": "one or two sentences: what it is, key specs (torque, voltage, weight...)",
 "dims": {"label": number, ...},
 "envelope": [{"kind": "box|cylinder", "size": [w, d, h], "at": [x, y, z], "rot": [rx, ry, rz], "label": "body"}],
 "cutout": [{"kind": "box|cylinder", "size": [w, d, h], "at": [x, y, z], "rot": [rx, ry, rz], "label": "body pocket"}],
 "mount_holes": [{"at": [x, y, z], "d": number, "screw": "M2|M2.5|M3|M4|#2|...", "axis": "x|y|z"}],
 "attach_points": [{"name": "output shaft", "at": [x, y, z], "axis": "x|y|z"}],
 "how_to_mount": "how this part is normally mounted (ears + screws, clamp, standoffs, press fit...)",
 "sources": [{"title": "...", "url": "..."}],
 "confidence": "datasheet|retailer|estimated",
 "uncertain": ["anything sources disagree on"],
 "ask_jack": ["anything he should measure before printing"]
}
Frame for envelope/cutout/holes/attach points: origin at the centre of the part's footprint, z = 0 on
its underside as normally installed, +Z up, X along its longest horizontal dimension. Boxes and
cylinders are placed by the centre of their footprint at their base (`at` = [x, y, z_of_bottom]);
cylinders stand along Z unless rotated (rot in degrees about X then Y then Z). The envelope should look
like the real thing from a metre away (main body, mounting ears/flanges, shaft or connector bumps).
The cutout is what to subtract from a printed part to seat it: the body plus about 0.3 mm clearance per
side, ear or flange recesses, screw pilot holes, and room for cables/connectors/moving parts. Typical
servo: body box, ear tabs box, output-shaft cylinder on top, cable exit box on one end."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(TABLE)
    return conn


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:60] or "part"


def _row(r) -> dict:
    d = dict(r)
    if d.get("status") == "researching" and d["id"] not in _running:
        # Research runs in a thread of whichever service took the call; a restart kills it mid-way.
        d["status"], d["error"] = "failed", "interrupted (Jarvis restarted) -- research it again"
    d["spec"] = json.loads(d["spec"] or "{}")
    d["aliases"] = json.loads(d["aliases"] or "[]")
    return d


def get(db_path: str, ref: str) -> dict | None:
    """By id, exact name, or alias."""
    ref_s = slug(ref)
    with closing(_conn(db_path)) as conn:
        r = conn.execute("SELECT * FROM studio_parts WHERE id = ?", (ref_s,)).fetchone()
        if r is None:
            for row in conn.execute("SELECT * FROM studio_parts").fetchall():
                names = [slug(row["name"])] + [slug(a) for a in json.loads(row["aliases"] or "[]")]
                if ref_s in names:
                    r = row
                    break
        if r is None and ref_s:
            # Same words in another order ("SG90 9g micro servo" / "9g micro servo SG90") is the same part --
            # on 2026-10-26 that slipped through and the servo got researched twice, with two different
            # ear-hole spacings, and the brain drilled at the wrong one.
            words = set(ref_s.split("-"))
            for row in conn.execute("SELECT * FROM studio_parts").fetchall():
                for n in [row["id"], slug(row["name"])] + [slug(a) for a in json.loads(row["aliases"] or "[]")]:
                    if set(n.split("-")) == words:
                        r = row
                        break
                if r is not None:
                    break
    return _row(r) if r else None


def find(db_path: str, query: str = "", limit: int = 20) -> list[dict]:
    words = [w for w in re.split(r"\W+", (query or "").lower()) if w]
    with closing(_conn(db_path)) as conn:
        rows = [_row(r) for r in conn.execute("SELECT * FROM studio_parts ORDER BY updated_at DESC").fetchall()]
    out = []
    for r in rows:
        hay = " ".join([r["id"], r["name"], r.get("category") or "", " ".join(r["aliases"]),
                        r["spec"].get("summary") or ""]).lower()
        if all(w in hay for w in words):
            out.append(brief(r))
    return out[:limit]


def brief(r: dict) -> dict:
    s = r["spec"]
    return {"id": r["id"], "name": r["name"], "category": r.get("category"), "status": r["status"],
            "confidence": r.get("confidence"), "summary": s.get("summary"), "dims": s.get("dims"),
            "ask_jack": s.get("ask_jack") or [], "error": r.get("error")}


def _num3(v, what) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) < 2:
        raise ValueError(f"{what} must be [x, y(, z)]")
    out = [float(x) for x in v[:3]]
    return out + [0.0] * (3 - len(out))


def validate(spec: dict) -> dict:
    """Clean a researched spec; raises ValueError on anything that would break the bench."""
    if not isinstance(spec, dict) or not spec.get("name"):
        raise ValueError("spec needs a name")
    clean = {k: spec.get(k) for k in ("name", "category", "summary", "how_to_mount")}
    clean["aliases"] = [str(a) for a in spec.get("aliases") or []][:10]
    clean["dims"] = {str(k): float(v) for k, v in (spec.get("dims") or {}).items()
                     if isinstance(v, (int, float))}
    for key in ("envelope", "cutout"):
        prims = []
        for p in spec.get(key) or []:
            kind = p.get("kind", "box")
            if kind not in KINDS:
                raise ValueError(f"{key}: kind must be box or cylinder, not {kind!r}")
            size = _num3(p.get("size"), f"{key} size")
            if min(size) <= 0 or max(size) > 2000:
                raise ValueError(f"{key}: a size of {size} mm can't be right")
            prims.append({"kind": kind, "size": size, "at": _num3(p.get("at") or [0, 0, 0], f"{key} at"),
                          "rot": _num3(p.get("rot") or [0, 0, 0], f"{key} rot"), "label": str(p.get("label") or kind)})
        clean[key] = prims
    if not clean["envelope"]:
        raise ValueError("spec needs an envelope (at least the main body)")
    clean["mount_holes"] = [{"at": _num3(h.get("at"), "hole at"), "d": float(h.get("d") or 0),
                             "screw": h.get("screw"), "axis": h.get("axis") or "z"}
                            for h in spec.get("mount_holes") or [] if h.get("at")]
    clean["attach_points"] = [{"name": str(a.get("name")), "at": _num3(a.get("at"), "attach at"),
                               "axis": a.get("axis") or "z"} for a in spec.get("attach_points") or [] if a.get("at")]
    clean["sources"] = [{"title": str(s.get("title") or ""), "url": str(s.get("url") or "")}
                        for s in spec.get("sources") or [] if isinstance(s, dict)][:12]
    conf = spec.get("confidence")
    clean["confidence"] = conf if conf in CONFIDENCE else "estimated"
    clean["uncertain"] = [str(x) for x in spec.get("uncertain") or []]
    clean["ask_jack"] = [str(x) for x in spec.get("ask_jack") or []]
    return clean


def save(db_path: str, spec: dict, part_id: str | None = None, project_id: int | None = None,
         status: str = "ready") -> dict:
    spec = validate(spec)
    pid = slug(part_id or spec.get("id") or spec["name"])
    now = _now()
    with closing(_conn(db_path)) as conn:
        conn.execute(
            "INSERT INTO studio_parts (id, name, category, aliases, spec, confidence, status, error, project_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
            "category = excluded.category, aliases = excluded.aliases, spec = excluded.spec, confidence = excluded.confidence, "
            "status = excluded.status, error = NULL, project_id = COALESCE(excluded.project_id, studio_parts.project_id), "
            "updated_at = excluded.updated_at",
            (pid, spec["name"], spec.get("category"), json.dumps(spec["aliases"]), json.dumps(spec),
             spec["confidence"], status, project_id, now, now))
        conn.commit()
    return get(db_path, pid)


def set_dims(db_path: str, ref: str, dims: dict, note: str | None = None) -> dict:
    """He measured something: those numbers win, and the part counts as measured.
    Only dims change -- envelope/cutout are re-derived by re-research or by the designer."""
    r = get(db_path, ref)
    if r is None:
        raise ValueError(f"no part {ref!r} in the library")
    spec = r["spec"]
    spec["dims"] = {**spec.get("dims", {}), **{str(k): float(v) for k, v in dims.items()}}
    spec["measured"] = sorted(set(spec.get("measured", [])) | set(dims))
    spec["ask_jack"] = [a for a in spec.get("ask_jack", []) if not any(k.lower() in a.lower() for k in dims)]
    if note:
        spec.setdefault("notes", []).append(note)
    if set(spec["measured"]) >= set(spec["dims"]):
        spec["confidence"] = "measured"
    return save(db_path, spec, r["id"], r.get("project_id"))


# --- research ------------------------------------------------------------------------------------

_llm = None
_running: set[str] = set()
_run_lock = threading.Lock()
_slots = threading.BoundedSemaphore(2)     # two researches at once: they share his Claude account with Jarvis


def _get_llm():
    global _llm
    if _llm is None:
        from .. import config
        from .setup import build_llm
        _llm = build_llm(config.load_config())
    return _llm


def _extract_json(text: str) -> dict:
    text = text or ""
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    raw = m.group(1) if m else text[text.find("{"): text.rfind("}") + 1]
    return json.loads(raw)


def _placeholder(db_path: str, pid: str, name: str, project_id: int | None) -> None:
    now = _now()
    with closing(_conn(db_path)) as conn:
        conn.execute(
            "INSERT INTO studio_parts (id, name, spec, status, project_id, created_at, updated_at) VALUES (?, ?, '{}', 'researching', ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET status = 'researching', error = NULL, updated_at = excluded.updated_at",
            (pid, name, project_id, now, now))
        conn.commit()


def _fail(db_path: str, pid: str, error: str) -> None:
    with closing(_conn(db_path)) as conn:
        conn.execute("UPDATE studio_parts SET status = 'failed', error = ?, updated_at = ? WHERE id = ?", (error[:500], _now(), pid))
        conn.commit()


def research_one(db_path: str, request: dict, project_id: int | None = None, llm=None) -> dict:
    """Blocking: research one part and save it. request = {name, details?, purpose?}."""
    name = str(request.get("name") or "").strip()
    pid = slug(request.get("id") or name)
    prompt = (f"Research this part: {name}\n"
              + (f"Details from the owner: {request['details']}\n" if request.get("details") else "")
              + (f"What it's for in his design: {request['purpose']}\n" if request.get("purpose") else "")
              + "Return the JSON object only.")
    llm = llm or _get_llm()
    raw = llm.research(prompt, system_prompt=RESEARCH_SYSTEM, timeout=600)
    spec = _extract_json(raw)
    try:
        return save(db_path, spec, pid, project_id)
    except ValueError as e:
        # One retry with the reason: the researcher usually just got the shape wrong.
        raw = llm.research(prompt + f"\n\nYour last answer was rejected: {e}. Fix it and return the JSON only.\n"
                           f"Last answer:\n{raw[:6000]}", system_prompt=RESEARCH_SYSTEM, timeout=600)
        return save(db_path, _extract_json(raw), pid, project_id)


def research(db_path: str, requests: list[dict], project_id: int | None = None, on_done=None) -> list[dict]:
    """Start researching parts in the background; returns their library ids (status 'researching').
    Parts already in the library are skipped unless refresh:true."""
    started = []
    for req in requests:
        name = str(req.get("name") or "").strip()
        if not name:
            continue
        pid = slug(req.get("id") or name)
        existing = get(db_path, pid) or get(db_path, name)
        if existing and existing["status"] == "ready" and not req.get("refresh"):
            started.append({"id": existing["id"], "name": existing["name"], "status": "already in the library"})
            continue
        with _run_lock:
            if pid in _running:
                started.append({"id": pid, "name": name, "status": "already researching"})
                continue
            _running.add(pid)
        _placeholder(db_path, pid, name, project_id)

        def work(req=req, pid=pid, name=name):
            try:
                with _slots:
                    part = research_one(db_path, req, project_id)
                logger.info("studio_parts: researched %s (%s)", part["id"], part.get("confidence"))
                if on_done:
                    on_done(part, None)
            except Exception as exc:                                   # noqa: BLE001
                logger.warning("studio_parts: research of %s failed: %s", name, exc)
                _fail(db_path, pid, f"{type(exc).__name__}: {exc}")
                if on_done:
                    on_done({"id": pid, "name": name}, str(exc))
            finally:
                with _run_lock:
                    _running.discard(pid)

        threading.Thread(target=work, name=f"part-research-{pid}", daemon=True).start()
        started.append({"id": pid, "name": name, "status": "researching (a minute or two)"})
    return started
