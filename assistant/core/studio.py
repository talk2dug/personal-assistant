"""The Quest Design Studio (v0): one design document that his hands, his voice and the brain all edit.

Jack, 2026-10-25: "I want to build anything my heart can think of" -- Tinkercad in the headset,
voice edits ("add a brace where the two pieces meet", "on the floor of this box add mounting for a
Raspberry Pi 5"), and print whatever we make on the fleet. Plan: vault 02-Projects/Quest Design
Studio.md. This is the v0 slice he tests first.

The document. A design is JSON: parts (primitives and generators, each with a size, a position, a
rotation, and a role -- solid, hole, or ghost for reference objects), and groups. Like Tinkercad, a
group is one printable body: its solids unioned, its holes cut out. Ungrouped holes stay as red
see-through ghosts. Every edit is an op; each commit stores the whole document (they're small),
so undo/redo is a pointer move.

Frame: millimetres, Z up, X right, Y away from him; the bench's centre is the origin and its
surface is z 0. A part's position is the centre of its footprint at its base, in its own frame
before rotation. Rotations are degrees about X, then Y, then Z.

The brain never invents coordinates: placing things is relative ("on the box's floor, USB toward
the back", "a hole in the top face, 10 mm left of centre") and contact/brace geometry is computed
here. v0 limit: contact and braces assume parts at multiples of 90 degrees (boxes, plates, frames)
-- an arbitrary angle gets an honest refusal, not a guess.

Geometry is Manifold (mesh booleans, a few ms per edit). Fillets/chamfers (OpenCascade via
build123d) come in a later phase.
"""
import hashlib
import json
import logging
import math
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from manifold3d import CrossSection, Manifold

from . import studio_code
from . import studio_imports
from . import studio_components as comps

logger = logging.getLogger(__name__)

SCHEMA = "jarvis.cad/1"
BENCH = (600, 400)
BED = (250, 250, 260)            # Kobra 3
SEG = 48                          # circle segments for printable round things
KINDS = ("box", "cylinder", "cone", "sphere", "wedge", "tube", "plate", "project_box", "lid",
         "standoff", "gusset", "cradle", "board", "code", "mesh")
PRIMITIVES = ("box", "cylinder", "cone", "sphere", "wedge", "tube", "plate")
DEFAULT_SIZE = {"box": [20, 20, 20], "cylinder": [20, 20, 20], "cone": [20, 20, 20], "sphere": [20, 20, 20],
                "wedge": [20, 20, 20], "tube": [20, 20, 20], "plate": [60, 40, 3]}
PALETTE = [(0.95, 0.55, 0.18), (0.30, 0.62, 0.95), (0.40, 0.80, 0.45), (0.85, 0.35, 0.60),
           (0.95, 0.80, 0.25), (0.55, 0.45, 0.90), (0.20, 0.75, 0.75)]
HOLE_COMP_DEFAULT = 0.2           # mm added to printed hole diameters until the coupon calibrates it

_lock = threading.RLock()
_body_cache: dict[str, Manifold] = {}
_mesh_cache: dict[str, Manifold] = {}


_last_poll = 0.0


def mark_open() -> None:
    """The headset's bench polls /state twice a second while it's open (routes/studio.py)."""
    global _last_poll
    _last_poll = time.monotonic()


def is_open(within: float = 4.0) -> bool:
    return time.monotonic() - _last_poll < within


class StudioError(ValueError):
    """An edit that can't be done, said plainly -- goes back to the headset or the brain."""


# --- storage --------------------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS studio_designs (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, head INTEGER NOT NULL DEFAULT 0,
            top INTEGER NOT NULL DEFAULT 0, rev INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS studio_versions (
            design_id TEXT NOT NULL, version INTEGER NOT NULL, doc TEXT NOT NULL, ops TEXT,
            source TEXT, created_at TEXT NOT NULL, PRIMARY KEY (design_id, version));
        CREATE TABLE IF NOT EXISTS studio_state (key TEXT PRIMARY KEY, value TEXT);
    """)
    return conn


def _state_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM studio_state WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row and row["value"] is not None else default


def _state_set(conn, key, value):
    conn.execute("INSERT INTO studio_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, json.dumps(value)))


def _empty_doc(name: str) -> dict:
    return {"schema": SCHEMA, "name": name, "units": "mm", "bench": list(BENCH), "next": 1,
            "parts": [], "groups": {}, "material": "PETG"}


def new_design(cfg, name: str = "Untitled design") -> dict:
    with _lock, closing(_conn(cfg.db_path)) as conn:
        did = f"d-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        now = _now()
        conn.execute("INSERT INTO studio_designs (id, name, head, top, rev, created_at, updated_at) VALUES (?,?,0,0,1,?,?)",
                     (did, name or "Untitled design", now, now))
        conn.execute("INSERT INTO studio_versions (design_id, version, doc, ops, source, created_at) VALUES (?,0,?,?,?,?)",
                     (did, json.dumps(_empty_doc(name)), "[]", "new", now))
        _state_set(conn, "current", did)
        _state_set(conn, "selection", [])
        conn.commit()
    return {"id": did, "name": name}


def designs(cfg, limit: int = 30) -> list[dict]:
    with closing(_conn(cfg.db_path)) as conn:
        cur = _state_get(conn, "current")
        rows = conn.execute("SELECT id, name, head, updated_at FROM studio_designs ORDER BY updated_at DESC LIMIT ?",
                            (limit,)).fetchall()
    return [{"id": r["id"], "name": r["name"], "steps": r["head"], "updated": r["updated_at"], "current": r["id"] == cur}
            for r in rows]


def open_design(cfg, design_id: str) -> dict:
    with _lock, closing(_conn(cfg.db_path)) as conn:
        row = conn.execute("SELECT id, name FROM studio_designs WHERE id = ? OR lower(name) = lower(?) "
                           "ORDER BY updated_at DESC LIMIT 1", (design_id, design_id)).fetchone()
        if not row:
            raise StudioError(f"no design {design_id!r}")
        _state_set(conn, "current", row["id"])
        _state_set(conn, "selection", [])
        conn.execute("UPDATE studio_designs SET rev = rev + 1 WHERE id = ?", (row["id"],))
        conn.commit()
    return {"id": row["id"], "name": row["name"]}


def _current(conn, cfg) -> sqlite3.Row:
    did = _state_get(conn, "current")
    row = conn.execute("SELECT * FROM studio_designs WHERE id = ?", (did,)).fetchone() if did else None
    return row


def load(cfg) -> tuple[dict, dict]:
    """(design row as dict, document) for the current design, creating one if there's none."""
    studio_code.configure(Path(getattr(cfg, "generated_media_path", None) or "generated") / "studio")
    studio_imports.configure(Path(getattr(cfg, "generated_media_path", None) or "generated") / "studio")
    with closing(_conn(cfg.db_path)) as conn:
        row = _current(conn, cfg)
    if row is None:
        new_design(cfg)
        with closing(_conn(cfg.db_path)) as conn:
            row = _current(conn, cfg)
    with closing(_conn(cfg.db_path)) as conn:
        doc = json.loads(conn.execute("SELECT doc FROM studio_versions WHERE design_id = ? AND version = ?",
                                      (row["id"], row["head"])).fetchone()["doc"])
    return dict(row), doc


def selection(cfg) -> list[str]:
    with closing(_conn(cfg.db_path)) as conn:
        return _state_get(conn, "selection", []) or []


def set_selection(cfg, ids: list[str]) -> None:
    with closing(_conn(cfg.db_path)) as conn:
        _state_set(conn, "selection", [str(i) for i in (ids or [])][:50])
        conn.commit()


def _commit(cfg, design_id: str, base_head: int, doc: dict, ops: list, source: str) -> None:
    with closing(_conn(cfg.db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT head FROM studio_designs WHERE id = ?", (design_id,)).fetchone()
        if row["head"] != base_head:
            conn.rollback()
            raise StudioError("the design changed while that edit was being made -- try again")
        v = base_head + 1
        conn.execute("DELETE FROM studio_versions WHERE design_id = ? AND version >= ?", (design_id, v))
        conn.execute("INSERT INTO studio_versions (design_id, version, doc, ops, source, created_at) VALUES (?,?,?,?,?,?)",
                     (design_id, v, json.dumps(doc), json.dumps(ops), source, _now()))
        conn.execute("UPDATE studio_designs SET head = ?, top = ?, rev = rev + 1, name = ?, updated_at = ? WHERE id = ?",
                     (v, v, doc.get("name") or "Untitled design", _now(), design_id))
        conn.commit()


def undo(cfg, redo: bool = False) -> dict:
    with _lock, closing(_conn(cfg.db_path)) as conn:
        row = _current(conn, cfg)
        if row is None:
            raise StudioError("there's no design open")
        if redo:
            if row["head"] >= row["top"]:
                raise StudioError("nothing to redo")
            head = row["head"] + 1
        else:
            if row["head"] <= 0:
                raise StudioError("nothing to undo")
            head = row["head"] - 1
        conn.execute("UPDATE studio_designs SET head = ?, rev = rev + 1, updated_at = ? WHERE id = ?",
                     (head, _now(), row["id"]))
        conn.commit()
    return {"ok": True, "step": head}


# --- maths ----------------------------------------------------------------------------------------
def _rot_matrix(rot) -> np.ndarray:
    a, b, c = (math.radians(float(x)) for x in (list(rot) + [0, 0, 0])[:3])
    rx = np.array([[1, 0, 0], [0, math.cos(a), -math.sin(a)], [0, math.sin(a), math.cos(a)]])
    ry = np.array([[math.cos(b), 0, math.sin(b)], [0, 1, 0], [-math.sin(b), 0, math.cos(b)]])
    rz = np.array([[math.cos(c), -math.sin(c), 0], [math.sin(c), math.cos(c), 0], [0, 0, 1]])
    return rz @ ry @ rx


def _euler(m: np.ndarray) -> list[float]:
    b = math.asin(max(-1.0, min(1.0, -m[2, 0])))
    if abs(m[2, 0]) < 0.999999:
        a = math.atan2(m[2, 1], m[2, 2])
        c = math.atan2(m[1, 0], m[0, 0])
    else:
        a = math.atan2(-m[1, 2], m[1, 1])
        c = 0.0
    return [_clean(math.degrees(x)) for x in (a, b, c)]


def _clean(x: float) -> float:
    r = round(float(x), 3)
    return 0.0 if r == 0 else r


def _axis_aligned(rot) -> bool:
    return all(abs(float(x) / 90 - round(float(x) / 90)) < 1e-3 for x in rot)


# --- geometry -------------------------------------------------------------------------------------
def _rounded_rect(w: float, d: float, h: float, r: float) -> Manifold:
    r = max(0.0, min(r, w / 2 - 0.01, d / 2 - 0.01))
    if r <= 0.05:
        return Manifold.cube((w, d, h)).translate((-w / 2, -d / 2, 0))
    cyls = [Manifold.cylinder(h, r, r, SEG).translate((x, y, 0))
            for x in (-w / 2 + r, w / 2 - r) for y in (-d / 2 + r, d / 2 - r)]
    return Manifold.batch_hull(cyls)


def _hole_d(kind: str, screw: str | None, d: float | None, comp: float) -> float:
    f = comps.FASTENERS.get((screw or "").upper().replace("MM", "")) if screw else None
    if kind == "insert":
        if not f:
            raise StudioError(f"no insert size for {screw!r} -- one of {', '.join(comps.FASTENERS)}")
        return f["insert_hole"]
    if kind == "tap":
        if not f:
            raise StudioError(f"no screw size {screw!r}")
        return round(float(screw.upper().lstrip("M")) * 0.8, 2)
    if kind == "clearance" and f:
        return f["clearance"] + comp
    if d:
        return float(d) + comp
    raise StudioError("a hole needs a screw size (M2/M2.5/M3/M4) or a diameter")


def _local_geom(p: dict) -> Manifold:
    """The part in its own frame: footprint centred on the origin, base at z 0."""
    k = p["kind"]
    w, d, h = (float(x) for x in p["size"])
    q = p.get("params") or {}
    if min(w, d, h) <= 0:
        raise StudioError(f"{p['name']} has a zero or negative size")
    if k == "code":
        # The script's own shape, footprint centred and base on z 0 like every other part, then
        # stretched if he resized it by hand (its natural size is what the script makes).
        try:
            m, bb = studio_code.build(q.get("script", ""), q.get("vars") or {})
        except studio_code.CodeError as e:
            raise StudioError(f"{p['name']}: {e}") from None
        nat = [bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]]
        m = m.translate((-(bb[0] + bb[3]) / 2, -(bb[1] + bb[4]) / 2, -bb[2]))
        scale = [w / nat[0] if nat[0] > 1e-6 else 1, d / nat[1] if nat[1] > 1e-6 else 1, h / nat[2] if nat[2] > 1e-6 else 1]
        if any(abs(s_ - 1) > 1e-4 for s_ in scale):
            m = m.scale(tuple(scale))
        return m
    if k == "mesh":
        # An imported design (studio_imports.py) -- placed and stretched exactly like a code part.
        try:
            m, bb = studio_imports.load(q.get("asset", ""))
        except studio_imports.StudioImportError as e:
            raise StudioError(f"{p['name']}: {e}") from None
        nat = [bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]]
        m = m.translate((-(bb[0] + bb[3]) / 2, -(bb[1] + bb[4]) / 2, -bb[2]))
        scale = [w / nat[0] if nat[0] > 1e-6 else 1, d / nat[1] if nat[1] > 1e-6 else 1, h / nat[2] if nat[2] > 1e-6 else 1]
        if any(abs(s_ - 1) > 1e-4 for s_ in scale):
            m = m.scale(tuple(scale))
        return m
    if k in ("box", "plate", "board"):
        return _rounded_rect(w, d, h, float(q.get("corner_r", 0)))
    if k == "cylinder":
        return Manifold.cylinder(h, w / 2, w / 2, SEG).scale((1, d / w, 1))
    if k == "cone":
        top = float(q.get("top_d", 0)) / 2
        return Manifold.cylinder(h, w / 2, max(top, 0.0), SEG).scale((1, d / w, 1))
    if k == "sphere":
        return Manifold.sphere(0.5, SEG).scale((w, d, h)).translate((0, 0, h / 2))
    if k == "tube":
        wall = float(q.get("wall", 2))
        outer = Manifold.cylinder(h, w / 2, w / 2, SEG)
        inner = Manifold.cylinder(h + 2, max(w / 2 - wall, 0.1), max(w / 2 - wall, 0.1), SEG).translate((0, 0, -1))
        return (outer - inner).scale((1, d / w, 1))
    if k == "wedge":
        tri = CrossSection([[(-w / 2, 0), (w / 2, 0), (-w / 2, h)]])
        return tri.extrude(d).rotate((90, 0, 0)).translate((0, d / 2, 0))
    if k == "gusset":
        # right triangle with legs along +x (size[0]) and +z (size[2]), thickness along y
        tri = CrossSection([[(0, 0), (w, 0), (0, h)]])
        return tri.extrude(d).rotate((90, 0, 0)).translate((0, d / 2, 0))
    if k == "standoff":
        return Manifold.cylinder(h, w / 2, w / 2, SEG)
    if k == "project_box":
        wall, floor, r = float(q.get("wall", 2.5)), float(q.get("floor", 2.5)), float(q.get("corner_r", 3))
        outer = _rounded_rect(w, d, h, r)
        inner = _rounded_rect(w - 2 * wall, d - 2 * wall, h, max(r - wall, 0.5)).translate((0, 0, floor))
        body = outer - inner
        if q.get("lid", True):
            f = comps.FASTENERS["M3"]
            boss_r = f["boss_od"] / 2
            ix, iy = w / 2 - wall - boss_r + 0.6, d / 2 - wall - boss_r + 0.6
            for sx in (-1, 1):
                for sy in (-1, 1):
                    body += Manifold.cylinder(h - floor + 0.3, boss_r, boss_r, SEG).translate((sx * ix, sy * iy, floor - 0.3))
            depth = f["insert_len"] + 1
            for sx in (-1, 1):
                for sy in (-1, 1):
                    body -= Manifold.cylinder(depth + 0.01, f["insert_hole"] / 2, f["insert_hole"] / 2, SEG).translate(
                        (sx * ix, sy * iy, h - depth))
        return body
    if k == "lid":
        wall, r, t = float(q.get("wall", 2.5)), float(q.get("corner_r", 3)), h
        plate = _rounded_rect(w, d, t, r)
        lip_t, lip_h = 1.2, 3.0
        lip_o = _rounded_rect(w - 2 * wall - 0.6, d - 2 * wall - 0.6, lip_h, max(r - wall, 0.5))
        lip_i = _rounded_rect(w - 2 * wall - 0.6 - 2 * lip_t, d - 2 * wall - 0.6 - 2 * lip_t, lip_h + 1,
                              max(r - wall - lip_t, 0.3)).translate((0, 0, -0.5))
        lid = plate + (lip_o - lip_i).scale((1, 1, (lip_h + 0.3) / lip_h)).translate((0, 0, t - 0.3))
        f = comps.FASTENERS["M3"]
        boss_r = f["boss_od"] / 2
        ix, iy = w / 2 - wall - boss_r + 0.6, d / 2 - wall - boss_r + 0.6
        comp = float(q.get("hole_comp", HOLE_COMP_DEFAULT))
        hole_r = (f["clearance"] + comp) / 2
        for sx in (-1, 1):
            for sy in (-1, 1):
                lid -= Manifold.cylinder(t + lip_h + 2, hole_r, hole_r, SEG).translate((sx * ix, sy * iy, -1))
                # countersink on the outside (the printed lid lies outside-face down at z 0)
                lid -= Manifold.cylinder(f["csk_head"] / 2 - hole_r + 0.01, f["csk_head"] / 2 + 0.2, hole_r, SEG).translate(
                    (sx * ix, sy * iy, -0.01))
        # the lid is cut for clearance where the box's bosses rise into the lip
        for sx in (-1, 1):
            for sy in (-1, 1):
                lid -= Manifold.cylinder(lip_h + 1, boss_r + 0.4, boss_r + 0.4, SEG).translate((sx * ix, sy * iy, t))
        return lid
    if k == "cradle":
        rim, lift = float(q.get("rim", 1.6)), float(q.get("lift", 9))
        bw, bd, bt = float(q["board_w"]), float(q["board_d"]), float(q.get("board_t", 1.6))
        frame = _rounded_rect(w, d, h, 1) - Manifold.cube((bw, bd, h + 2)).translate((-bw / 2, -bd / 2, -1))
        ledge = 3.0
        for sx in (-1, 1):   # ledges under the short ends, where dev boards have no pins
            frame += Manifold.cube((ledge, bd, lift)).translate((sx * (bw / 2 - ledge / 2) - ledge / 2, -bd / 2, 0))
        gap = q.get("open_side")
        if gap in ("-x", "+x"):
            s = -1 if gap == "-x" else 1
            frame -= Manifold.cube((rim + 2, bd, h + 2)).translate((s * (w / 2) - (rim + 2) / 2, -bd / 2, lift + bt * 0.5))
        return frame
    raise StudioError(f"unknown kind {k!r}")


def _part_key(p: dict) -> str:
    keep = {k: p.get(k) for k in ("kind", "size", "pos", "rot", "params")}
    return hashlib.sha1(json.dumps(keep, sort_keys=True).encode()).hexdigest()[:16]


def part_geom(p: dict) -> Manifold:
    key = _part_key(p)
    m = _mesh_cache.get(key)
    if m is None:
        local = _local_geom(p)
        r = _rot_matrix(p.get("rot") or [0, 0, 0])
        mat = np.hstack([r, np.array(p["pos"], dtype=float).reshape(3, 1)])
        m = local.transform(mat)
        if len(_mesh_cache) > 4000:
            _mesh_cache.clear()
        _mesh_cache[key] = m
    return m


def _bbox(m: Manifold) -> list[list[float]]:
    b = m.bounding_box()
    return [[_clean(b[0]), _clean(b[1]), _clean(b[2])], [_clean(b[3]), _clean(b[4]), _clean(b[5])]]


def bodies(doc: dict) -> list[dict]:
    """What gets drawn: one entry per group, per loose solid, per loose hole, per ghost."""
    out, groups = [], {}
    for p in doc["parts"]:
        if p.get("group") and p["role"] != "ghost":
            groups.setdefault(p["group"], []).append(p)
        else:
            out.append({"id": p["id"], "role": "ghost" if p["role"] == "ghost" else ("hole" if p["role"] == "hole" else "solid"),
                        "parts": [p], "color": p.get("color")})
    for gid, members in groups.items():
        g = doc["groups"].get(gid) or {}
        out.append({"id": gid, "role": "body", "parts": members, "color": g.get("color") or members[0].get("color"),
                    "name": g.get("name")})
    return out


def _body_key(b: dict) -> str:
    return hashlib.sha1(("|".join(_part_key(p) + p["role"] for p in b["parts"]) + b["role"]).encode()).hexdigest()[:16]


def body_geom(b: dict) -> Manifold:
    key = _body_key(b)
    m = _body_cache.get(key)
    if m is None:
        m = _body_geom(b)
        if len(_body_cache) > 1000:
            _body_cache.clear()
        _body_cache[key] = m
    return m


def _body_geom(b: dict) -> Manifold:
    solids = [part_geom(p) for p in b["parts"] if p["role"] != "hole"]
    holes = [part_geom(p) for p in b["parts"] if p["role"] == "hole"]
    if b["role"] in ("hole", "ghost", "solid"):
        return part_geom(b["parts"][0])
    if not solids:
        return Manifold()
    from manifold3d import OpType
    m = Manifold.batch_boolean(solids, OpType.Add) if len(solids) > 1 else solids[0]
    if holes:
        m = m - (Manifold.batch_boolean(holes, OpType.Add) if len(holes) > 1 else holes[0])
    return m


def triangles(m: Manifold) -> np.ndarray:
    mesh = m.to_mesh()
    v = np.asarray(mesh.vert_properties, dtype=np.float32)[:, :3]
    t = np.asarray(mesh.tri_verts, dtype=np.int64)
    return v[t] if len(t) else np.zeros((0, 3, 3), dtype=np.float32)


def studio_dir(cfg, design_id: str) -> Path:
    root = Path(getattr(cfg, "generated_media_path", None) or "generated") / "studio" / design_id
    root.mkdir(parents=True, exist_ok=True)
    return root


def _write_mesh(cfg, design_id: str, b: dict, m: Manifold) -> str:
    from .models3d import triangles_to_glb
    key = hashlib.sha1(("|".join(_part_key(p) + p["role"] for p in b["parts"]) + str(b.get("color"))).encode()).hexdigest()[:16]
    path = studio_dir(cfg, design_id) / f"{key}.glb"
    if not path.exists():
        tris = triangles(m)
        color = tuple(b.get("color") or (0.7, 0.7, 0.75))
        if len(tris) == 0:
            tris = np.zeros((1, 3, 3), dtype=np.float32)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(triangles_to_glb(tris, color))
        tmp.replace(path)
    return key


# --- the state the headset and the brain see -------------------------------------------------------
def state(cfg, since: int | None = None) -> dict:
    row, doc = load(cfg)
    design = {"id": row["id"], "name": row["name"], "version": row["rev"], "step": row["head"]}
    if since is not None and int(since) == int(row["rev"]):
        return {"unchanged": True, "design": design}
    parts = []
    for p in doc["parts"]:
        try:
            bb = _bbox(part_geom(p))
        except StudioError:
            bb = None
        parts.append({"id": p["id"], "name": p["name"], "kind": p["kind"], "role": p["role"], "group": p.get("group"),
                      "pos": p["pos"], "rot": p.get("rot", [0, 0, 0]), "size": p["size"], "bbox": bb,
                      "feature": p.get("feature"), "params": p.get("params") or {}})
    meshes, warnings = [], list(_checks(doc))
    for b in bodies(doc):
        try:
            m = body_geom(b)
            key = _write_mesh(cfg, row["id"], b, m)
        except Exception as e:   # one bad part shouldn't blank the bench
            logger.exception("studio mesh %s", b["id"])
            warnings.append(f"{b['id']}: couldn't build ({e})")
            continue
        meshes.append({"id": b["id"], "role": b["role"], "parts": [p["id"] for p in b["parts"]],
                       "url": f"/api/headset/studio/mesh/{row['id']}/{b['id']}.glb?h={key}",
                       "color": list(b.get("color") or (0.7, 0.7, 0.75)), "bbox": _bbox(m) if not m.is_empty() else None,
                       "name": b.get("name") or (b["parts"][0]["name"] if len(b["parts"]) == 1 else None)})
    return {"design": design, "bench": {"w_mm": doc["bench"][0], "d_mm": doc["bench"][1]},
            "selection": selection(cfg), "parts": parts, "meshes": meshes, "groups": doc["groups"],
            "warnings": warnings, "material": doc.get("material", "PETG")}


def mesh_path(cfg, design_id: str, key: str) -> Path | None:
    if not key or not all(c in "0123456789abcdef" for c in key) or "/" in design_id or ".." in design_id:
        return None
    p = studio_dir(cfg, design_id) / f"{key}.glb"
    return p if p.exists() else None


def _checks(doc: dict) -> list[str]:
    out = []
    ghosts = [p for p in doc["parts"] if p["role"] == "ghost"]
    for i, g in enumerate(ghosts):        # two boards in the same space
        for h in ghosts[i + 1:]:
            if g.get("feature") and g.get("feature") == h.get("feature"):
                continue                      # pieces of one placed part (a servo's body and its shaft)
            a, b = part_geom(g).bounding_box(), part_geom(h).bounding_box()
            if all(min(a[k + 3], b[k + 3]) - max(a[k], b[k]) > 0.5 for k in range(2)) and                     min(a[5], b[5]) - max(a[2], b[2]) > -12:
                out.append(f"{g['name']} and {h['name']} overlap -- move one (or mount it toward another wall)")
    for b in bodies(doc):
        if b["role"] == "hole":
            out.append(f"{b['parts'][0]['name']} ({b['id']}) is a hole that isn't in any part's group, so it cuts "
                       "nothing -- add it with into:<part> or {op:'cut', target, ids}")
            continue
        if b["role"] == "body":
            solids = [part_geom(p) for p in b["parts"] if p["role"] != "hole"]
            if solids:
                from manifold3d import OpType
                union = Manifold.batch_boolean(solids, OpType.Add) if len(solids) > 1 else solids[0]
                for h in (p for p in b["parts"] if p["role"] == "hole" and not str(p.get("feature") or "").endswith("-cut")):
                    if (union ^ part_geom(h)).volume() < 0.01:
                        out.append(f"{h['name']} ({h['id']}) cuts nothing -- it doesn't overlap any solid in "
                                   f"{b.get('name') or b['id']}")
        if b["role"] not in ("body", "solid"):
            continue
        name = b.get("name") or b["parts"][0]["name"]
        try:
            m = body_geom(b)
        except StudioError as e:
            out.append(f"{name}: {e}")
            continue
        if m.is_empty():
            out.append(f"{name}: nothing left -- the holes remove the whole part")
            continue
        pieces = len(m.decompose())
        # An imported sub-assembly (a servo unit with its screws) is several solids by design -- the file says so.
        imported = all(p["kind"] == "mesh" for p in b["parts"] if p["role"] != "hole")
        if pieces > 1 and not imported:
            out.append(f"{name}: is {pieces} separate pieces (something is floating or not touching)")
        bb = m.bounding_box()
        if any(a > b + 0.01 for a, b in zip(sorted([bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]]), sorted(BED))):
            out.append(f"{name}: too big for a 250 mm bed ({bb[3]-bb[0]:.0f} x {bb[4]-bb[1]:.0f} x {bb[5]-bb[2]:.0f}) -- needs splitting")
    return out


def summary(cfg) -> dict:
    """Compact, for the brain's prompt: parts, groups, sizes, selection, warnings."""
    st = state(cfg)
    lines = []
    for p in st["parts"]:
        bb = p["bbox"]
        where = f"x {bb[0][0]:.0f}..{bb[1][0]:.0f}, y {bb[0][1]:.0f}..{bb[1][1]:.0f}, z {bb[0][2]:.0f}..{bb[1][2]:.0f}" if bb else "?"
        lines.append(f"{p['id']} {p['name']} [{p['kind']}, {p['role']}{', in ' + p['group'] if p['group'] else ''}] "
                     f"size {'x'.join(f'{s:g}' for s in p['size'])} mm, rot {p['rot']}, spans {where}"
                     + (f", vars {json.dumps((p.get('params') or {}).get('vars') or {})}" if p["kind"] == "code" else "")
                     + (f", library part {(p.get('params') or {}).get('part')} (feature {p.get('feature')})"
                        if (p.get("params") or {}).get("part") else ""))
    return {"design": st["design"], "bench_mm": [st["bench"]["w_mm"], st["bench"]["d_mm"]],
            "selected": st["selection"], "parts": lines,
            "groups": {g: v.get("name") for g, v in st["groups"].items()},
            "printable_bodies": [m["id"] for m in st["meshes"] if m["role"] in ("body", "solid")],
            "warnings": st["warnings"]}


# --- ops -------------------------------------------------------------------------------------------
def _new_id(doc: dict, prefix: str) -> str:
    n = doc.get("next", 1)
    doc["next"] = n + 1
    return f"{prefix}{n}"


def _find(doc: dict, pid: str) -> dict:
    for p in doc["parts"]:
        if p["id"] == pid:
            return p
    raise StudioError(f"no part {pid!r}")


def _expand(doc: dict, ids) -> list[dict]:
    """Part ids, group ids, or names -> parts (a group id means all its members)."""
    if isinstance(ids, str):
        ids = [ids]
    out, seen = [], set()
    for i in ids or []:
        i = str(i)
        hits = [p for p in doc["parts"] if p["id"] == i or p.get("group") == i]
        if not hits:
            hits = [p for p in doc["parts"] if p.get("feature") == i]
        if not hits:
            hits = [p for p in doc["parts"] if p["name"].lower() == i.lower()]
        if not hits:
            raise StudioError(f"no part or group {i!r}")
        for p in hits:
            if p["id"] not in seen:
                seen.add(p["id"])
                out.append(p)
    return out


def _color(doc: dict) -> list[float]:
    used = len({p["group"] or p["id"] for p in doc["parts"] if p["role"] == "solid"})
    return list(PALETTE[used % len(PALETTE)])


def _add_part(doc: dict, kind: str, size, pos, rot=None, role="solid", name=None, params=None, group=None,
              feature=None, color=None) -> dict:
    if kind not in KINDS:
        raise StudioError(f"unknown shape {kind!r} -- one of {', '.join(PRIMITIVES)}")
    p = {"id": _new_id(doc, "p"), "name": name or kind.replace("_", " ").title(), "kind": kind,
         "size": [round(float(s), 3) for s in size], "pos": [round(float(c), 3) for c in pos],
         "rot": [round(float(r), 3) for r in (rot or [0, 0, 0])], "role": role, "group": group,
         "params": params or {}, "color": color or (None if role != "solid" else _color(doc))}
    if feature:
        p["feature"] = feature
    doc["parts"].append(p)
    return p


def _group_of(doc: dict, parts: list[dict], name: str | None = None) -> str:
    """Put these parts (and everything already grouped with them) in one group; returns its id."""
    existing = [p["group"] for p in parts if p.get("group")]
    gid = existing[0] if existing else _new_id(doc, "g")
    merge = set(existing)
    for p in doc["parts"]:
        if p.get("group") in merge or p in parts:
            p["group"] = gid
    for old in merge - {gid}:
        doc["groups"].pop(old, None)
    g = doc["groups"].setdefault(gid, {})
    solid = next((p for p in parts if p["role"] == "solid"), None)
    g.setdefault("color", (solid or parts[0]).get("color") or _color(doc))
    if name:
        g["name"] = name
    else:
        g.setdefault("name", (solid or parts[0])["name"])
    return gid


def _union_bbox(parts: list[dict]) -> np.ndarray:
    bbs = np.array([part_geom(p).bounding_box() for p in parts], dtype=float)
    return np.array([*bbs[:, :3].min(axis=0), *bbs[:, 3:].max(axis=0)])


def _num(v, what) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        raise StudioError(f"{what} must be a number of millimetres") from None


AXES = {"x": 0, "y": 1, "z": 2, "w": 0, "width": 0, "d": 1, "depth": 1, "length": 0, "h": 2, "height": 2}


def apply_ops(doc: dict, ops: list[dict], cfg=None) -> tuple[dict, list]:
    """Apply ops to a copy of the document; returns (new doc, results). Raises StudioError."""
    doc = json.loads(json.dumps(doc))
    results = []
    sel = selection(cfg) if cfg else []
    for op in ops:
        if not isinstance(op, dict) or "op" not in op:
            raise StudioError("each op is an object with an 'op' field")
        name = op["op"]
        fn = OPS.get(name)
        if fn is None:
            raise StudioError(f"unknown op {name!r} -- one of {', '.join(sorted(OPS))}")
        if "ids" not in op and "id" not in op and name in SELECTION_OPS and sel:
            op = {**op, "ids": sel}
        if name in ("place_part", "pocket") and cfg is not None and op.get("part"):
            from . import studio_parts
            ref = str(op["part"])
            ghost = next((p for p in doc["parts"] if p.get("feature") == ref and (p.get("params") or {}).get("part")), None)
            lib = studio_parts.get(cfg.db_path, ghost["params"]["part"] if ghost else ref)
            if lib is not None:
                if lib["status"] != "ready":
                    raise StudioError(f"{lib['name']} is still {lib['status']} -- wait for its research to finish"
                                      + (f" ({lib['error']})" if lib.get("error") else ""))
                op = {**op, "_spec": lib["spec"], "_part_id": lib["id"]}
        results.append(fn(doc, op) or {"ok": True})
    return doc, results


def _op_add(doc, op):
    kind = op.get("kind", "box")
    if kind not in PRIMITIVES:
        raise StudioError(f"add makes basic shapes ({', '.join(PRIMITIVES)}); use project_box/mount/gusset/drill for the rest")
    size = op.get("size") or DEFAULT_SIZE[kind]
    if isinstance(size, (int, float)):
        size = [size, size, size]
    size = list(size) + DEFAULT_SIZE[kind][len(size):]
    at = op.get("at") or op.get("pos") or [0, 0]
    pos = [float(at[0]), float(at[1]), float(at[2]) if len(at) > 2 else 0.0]
    target = op.get("into") or (op.get("on") if op.get("hole") else None)
    if target is not None:
        # A hole cut INTO a part: Jack's 2026-10-25 hexapod came out a plain plate because the brain
        # put servo pockets "on" little pucks -- "on" stacks on top, and a hole only cuts its own
        # group -- so nothing reached the plate. A hole aimed at a part now sinks into it from its top
        # face (or right through) and joins its group, so it always cuts what was meant.
        tparts = _expand(doc, target)
        bb = _union_bbox(tparts)
        off = list(op.get("offset") or [0, 0]) + [0, 0]
        cx = float(at[0]) if op.get("at") else float((bb[0] + bb[3]) / 2) + float(off[0])
        cy = float(at[1]) if op.get("at") else float((bb[1] + bb[4]) / 2) + float(off[1])
        if op.get("through"):
            size[2] = float(bb[5] - bb[2]) + 0.4
            z = float(bb[2]) - 0.2
        elif op.get("at") and len(op["at"]) > 2:
            z = float(op["at"][2])
        else:
            z = float(bb[5]) - float(size[2]) + 0.01      # flush with the top face, cutting down
        params = dict(op.get("params") or {})
        for k in ("top_d", "wall", "corner_r"):
            if k in op:
                params[k] = op[k]
        p = _add_part(doc, kind, size, [cx, cy, z], op.get("rot"), "hole" if op.get("hole", True) else "solid",
                      op.get("name"), params)
        _group_of(doc, tparts + [p])
        return {"added": p["id"], "name": p["name"], "cuts_into": [t["id"] for t in tparts]}
    if "on" in op:   # stack on top of another part, optionally offset from its centre
        bb = _union_bbox(_expand(doc, op["on"]))
        off = list(op.get("offset") or [0, 0]) + [0, 0]
        pos = [float((bb[0] + bb[3]) / 2) + float(off[0]), float((bb[1] + bb[4]) / 2) + float(off[1]), float(bb[5]) - 0.2]
    params = dict(op.get("params") or {})
    for k in ("top_d", "wall", "corner_r"):
        if k in op:
            params[k] = op[k]
    p = _add_part(doc, kind, size, pos, op.get("rot"), "hole" if op.get("hole") else "solid", op.get("name"), params)
    return {"added": p["id"], "name": p["name"]}


def _op_set(doc, op):
    p = _find(doc, op.get("id") or (op.get("ids") or [None])[0])
    for k in ("size", "pos", "rot"):
        if k in op:
            v = [float(x) for x in op[k]]
            if len(v) != 3:
                raise StudioError(f"{k} needs three numbers")
            p[k] = v
    if "name" in op:
        p["name"] = str(op["name"])[:60]
    if "color" in op:
        p["color"] = [float(c) for c in op["color"]][:3]
        if p.get("group"):
            doc["groups"].setdefault(p["group"], {})["color"] = p["color"]
    if "params" in op:
        p.setdefault("params", {}).update(op["params"])
    if "role" in op:
        if op["role"] not in ("solid", "hole", "ghost"):
            raise StudioError("role is solid, hole or ghost")
        p["role"] = op["role"]
    return {"set": p["id"]}


def _op_move(doc, op):
    parts = _expand(doc, op.get("ids") or op.get("id"))
    if "to" in op:
        bb = _union_bbox(parts)
        cur = [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, bb[2]]
        to = [float(x) for x in op["to"]] + cur[len(op["to"]):]
        by = [to[i] - cur[i] for i in range(3)]
    else:
        by = [float(x) for x in (list(op.get("by") or [0, 0, 0]) + [0, 0, 0])[:3]]
    for p in parts:
        p["pos"] = [round(p["pos"][i] + by[i], 3) for i in range(3)]
    return {"moved": [p["id"] for p in parts], "by": [round(b, 2) for b in by]}


def _op_resize(doc, op):
    p = _find(doc, op.get("id") or (op.get("ids") or [None])[0])
    axis = AXES.get(str(op.get("axis", "x")).lower())
    if axis is None:
        raise StudioError("axis is x, y or z (width, depth, height)")
    new = _num(op["to"], "to") if "to" in op else p["size"][axis] + _num(op.get("by", 0), "by")
    if new <= 0.2:
        raise StudioError("that would make it thinner than 0.2 mm")
    p["size"][axis] = round(new, 3)
    if p["kind"] in ("cylinder", "cone", "tube", "standoff") and axis in (0, 1) and op.get("keep_round", True):
        p["size"][1 - axis] = round(new, 3)
    if p["kind"] == "sphere" and op.get("uniform"):
        p["size"] = [round(new, 3)] * 3
    return {"resized": p["id"], "size": p["size"]}


def _op_rotate(doc, op):
    parts = _expand(doc, op.get("ids") or op.get("id"))
    axis = str(op.get("axis", "z")).lower()
    deg = _num(op.get("deg", 90), "deg")
    r = _rot_matrix([deg if axis == "x" else 0, deg if axis == "y" else 0, deg if axis == "z" else 0])
    bb = _union_bbox(parts)
    c = np.array([(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, bb[2]])
    for p in parts:
        p["pos"] = [round(float(v), 3) for v in r @ (np.array(p["pos"], dtype=float) - c) + c]
        p["rot"] = _euler(r @ _rot_matrix(p.get("rot") or [0, 0, 0]))
    if axis in ("x", "y"):   # land back on the bench (or where it was)
        nb = _union_bbox(parts)
        for p in parts:
            p["pos"][2] = round(p["pos"][2] + (bb[2] - nb[2]), 3)
    return {"rotated": [p["id"] for p in parts]}


def _op_hole(doc, op):
    parts = _expand(doc, op.get("ids") or op.get("id"))
    on = bool(op.get("on", True))
    for p in parts:
        if p["role"] != "ghost":
            p["role"] = "hole" if on else "solid"
            if not on and not p.get("color"):
                p["color"] = _color(doc)
    return {"holes" if on else "solids": [p["id"] for p in parts]}


def _code_natural(script: str, variables: dict) -> list[float]:
    try:
        _, bb = studio_code.build(script, variables)
    except studio_code.CodeError as e:
        raise StudioError(str(e)) from None
    return [round(bb[3] - bb[0], 3), round(bb[4] - bb[1], 3), round(bb[5] - bb[2], 3)]


def _op_code(doc, op):
    """{op:'code', name, script, vars:{name: value}, at, rot, hole, into, on}: a part written as build123d code."""
    script, variables = op.get("script", ""), dict(op.get("vars") or {})
    size = _code_natural(script, variables)
    params = {"script": script, "vars": variables}
    if op.get("into") is not None:
        tparts = _expand(doc, op["into"])
        bb = _union_bbox(tparts)
        at = op.get("at")
        off = list(op.get("offset") or [0, 0]) + [0, 0]
        pos = [float(at[0]) if at else float((bb[0] + bb[3]) / 2) + float(off[0]),
               float(at[1]) if at else float((bb[1] + bb[4]) / 2) + float(off[1]),
               float(at[2]) if at and len(at) > 2 else float(bb[5]) - size[2] + 0.01]
        p = _add_part(doc, "code", size, pos, op.get("rot"), "hole" if op.get("hole", True) else "solid", op.get("name"), params)
        _group_of(doc, tparts + [p])
        return {"added": p["id"], "name": p["name"], "size": size, "cuts_into": [t["id"] for t in tparts]}
    at = op.get("at") or [0, 0]
    pos = [float(at[0]), float(at[1]), float(at[2]) if len(at) > 2 else 0.0]
    if op.get("on") is not None:
        bb = _union_bbox(_expand(doc, op["on"]))
        off = list(op.get("offset") or [0, 0]) + [0, 0]
        pos = [float((bb[0] + bb[3]) / 2) + float(off[0]), float((bb[1] + bb[4]) / 2) + float(off[1]), float(bb[5]) - 0.2]
    role = "hole" if op.get("hole") else "ghost" if op.get("ghost") else "solid"
    p = _add_part(doc, "code", size, pos, op.get("rot"), role, op.get("name"), params)
    return {"added": p["id"], "name": p["name"], "size": size}


def _op_import(doc, op):
    """{op:'import', asset, name, at, rot, scale}: put an imported design file (studio_imports) on the bench."""
    meta = studio_imports.meta(op.get("asset"))
    if meta is None:
        raise StudioError(f"no imported file {op.get('asset')!r} -- import it first (design_import)")
    bb = meta["bbox"]
    k = float(op.get("scale") or 1)
    size = [round((bb[3] - bb[0]) * k, 3), round((bb[4] - bb[1]) * k, 3), round((bb[5] - bb[2]) * k, 3)]
    at = op.get("at") or [0, 0]
    pos = [float(at[0]), float(at[1]), float(at[2]) if len(at) > 2 else 0.0]
    rot = [float(x) for x in (op.get("rot") or [0, 0, 0])]
    if op.get("flat") and any(rot):
        # Rotated about its own base centre: put the rotated footprint's centre on `at` and its bottom on the bench.
        w, d, h = size
        corners = np.array([[x, y, z] for x in (-w / 2, w / 2) for y in (-d / 2, d / 2) for z in (0, h)])
        rc = corners @ _rot_matrix(rot).T
        pos = [pos[0] - (rc[:, 0].min() + rc[:, 0].max()) / 2, pos[1] - (rc[:, 1].min() + rc[:, 1].max()) / 2,
               pos[2] - rc[:, 2].min()]
    # A file that isn't a closed solid only ever comes in as an envelope ghost (studio_imports.load).
    ghost = op.get("ghost") or not meta.get("closed", True)
    p = _add_part(doc, "mesh", size, pos, rot, "ghost" if ghost else "solid",
                  op.get("name") or meta["name"], {"asset": meta["id"], "source": meta.get("source", ""),
                                                   "license": meta.get("license", "")})
    return {"added": p["id"], "name": p["name"], "size": size}


def _flat_rot(size) -> list[float]:
    """For a plate-like file exported standing up (Y-up exports are common): the rotation that lays its thinnest
    side vertical, so it rests on its big face the way it prints. Chunky parts are left as the file has them."""
    w, d, h = size
    thin = min(w, d, h)
    if thin == h or thin > 0.5 * sorted(size)[1]:
        return [0, 0, 0]
    return [90, 0, 0] if thin == d else [0, 90, 0]


def place_imports(cfg, assets: list[dict], at=None) -> dict:
    """Put imported files on the bench. Pieces of one STEP assembly keep their places relative to each other (the
    robot lands put together); separate files -- each in its own coordinates, often overlapping -- are laid out as
    a kit in rows, each lying on its biggest flat face. Either way centred on `at` (default the bench centre)."""
    at = [float(x) for x in (list(at or [0, 0]) + [0, 0])[:2]]
    one_assembly = len({a.get("assembly") for a in assets}) == 1 and assets[0].get("assembly")
    ops = []
    if one_assembly or len(assets) == 1:
        bbs = np.array([a["bbox"] for a in assets], dtype=float)
        lo, hi = bbs[:, :3].min(axis=0), bbs[:, 3:].max(axis=0)
        off = np.array([at[0] - (lo[0] + hi[0]) / 2, at[1] - (lo[1] + hi[1]) / 2, -lo[2]])
        for a, bb in zip(assets, bbs):
            c = np.array([(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, bb[2]]) + off
            ops.append({"op": "import", "asset": a["id"], "name": a["name"], "at": [round(float(x), 3) for x in c]})
        size = hi - lo
    else:
        gap, row_w = 12.0, 480.0
        feet = []
        for a in assets:
            bb = a["bbox"]
            sz = [bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]]
            r = _flat_rot(sz)
            fw, fd = (sz[0], sz[2]) if r[0] else (sz[2], sz[1]) if r[1] else (sz[0], sz[1])
            feet.append((a, r, fw, fd, sz[1] if r[0] else sz[0] if r[1] else sz[2]))
        rows, row, x = [], [], 0.0
        for f in sorted(feet, key=lambda f: -f[3]):
            if row and x + f[2] > row_w:
                rows.append(row)
                row, x = [], 0.0
            row.append(f)
            x += f[2] + gap
        rows.append(row)
        total_d = sum(max(f[3] for f in r) for r in rows) + gap * (len(rows) - 1)
        total_w = max(sum(f[2] for f in r) + gap * (len(r) - 1) for r in rows)
        y = at[1] + total_d / 2
        top = 0.0
        for r in rows:
            depth = max(f[3] for f in r)
            x = at[0] - (sum(f[2] for f in r) + gap * (len(r) - 1)) / 2
            for a, rot, fw, fd, hz in r:
                ops.append({"op": "import", "asset": a["id"], "name": a["name"], "rot": rot, "flat": True,
                            "at": [round(x + fw / 2, 3), round(y - depth / 2, 3)]})
                x += fw + gap
                top = max(top, hz)
            y -= depth + gap
        size = np.array([total_w, total_d, top])
    r = edit(cfg, ops, source="brain")
    skipped = next((a.get("skipped") for a in assets if a.get("skipped")), None)
    return {"placed": [x.get("name") for x in r.get("results", [])], "size_mm": [round(float(x), 1) for x in size],
            "layout": "assembled" if (one_assembly or len(assets) == 1) else "kit (separate files, laid flat)",
            "warnings": r.get("warnings", []), **({"skipped": skipped} if skipped else {}),
            "source": assets[0].get("source"), "license": assets[0].get("license")}


def _op_vars(doc, op):
    """{op:'vars', id, set:{name: value}} (and optionally script): change a code part's variables and rebuild it."""
    parts = [p for p in _expand(doc, op.get("ids") or op.get("id")) if p["kind"] == "code"]
    if not parts:
        raise StudioError("vars changes a code part -- give its id")
    out = []
    for p in parts:
        q = dict(p["params"])
        q["vars"] = {**(q.get("vars") or {}), **dict(op.get("set") or {})}
        if op.get("script"):
            q["script"] = op["script"]
        old_size = p["size"]
        size = _code_natural(q["script"], q["vars"])
        # Keep its base and centre where they were; it grows or shrinks around them.
        p["params"], p["size"] = q, size
        out.append({"id": p["id"], "vars": q["vars"], "size": size, "was": old_size})
    return {"changed": out}


def _placement(doc, op) -> tuple[np.ndarray, np.ndarray, str | None]:
    """Where a library part goes: (rotation matrix, position, feature id of an already-placed ghost)."""
    ref = op.get("part")
    placed = [p for p in doc["parts"] if p.get("feature") == ref and (p.get("params") or {}).get("placement")]
    if placed:
        pl = placed[0]["params"]["placement"]
        return _rot_matrix(pl["rot"]), np.array(pl["at"], dtype=float), ref
    at = op.get("at") or [0, 0, 0]
    pos = np.array([float(at[0]), float(at[1]), float(at[2]) if len(at) > 2 else 0.0])
    if op.get("on") is not None:
        bb = _union_bbox(_expand(doc, op["on"]))
        off = list(op.get("offset") or [0, 0]) + [0, 0]
        pos = np.array([(bb[0] + bb[3]) / 2 + float(off[0]), (bb[1] + bb[4]) / 2 + float(off[1]), bb[5]])
    return _rot_matrix(op.get("rot") or [0, 0, 0]), pos, None


def _place_prims(doc, prims, R, P, role, name_prefix, feature, group=None, color=None, extra=None) -> list[dict]:
    made = []
    for prim in prims:
        Rl = _rot_matrix(prim.get("rot") or [0, 0, 0])
        pos = R @ np.array(prim["at"], dtype=float) + P
        p = _add_part(doc, prim["kind"], prim["size"], pos.tolist(), _euler(R @ Rl), role,
                      f"{name_prefix} {prim.get('label') or prim['kind']}", params=dict(extra or {}),
                      group=group, feature=feature, color=color)
        made.append(p)
    return made


def _op_place_part(doc, op):
    """{op:'place_part', part:<library id>, at|on, rot, name}: a see-through ghost of a real part to design around."""
    spec = op.get("_spec")
    if spec is None:
        raise StudioError(f"{op.get('part')!r} isn't in the parts library -- research it first (parts_research)")
    R, P, _ = _placement(doc, {k: v for k, v in op.items() if k != "part"})
    feature = f"{op['_part_id']}-{_new_id(doc, 'f')}"
    name = op.get("name") or spec["name"]
    extra = {"part": op["_part_id"], "placement": {"at": P.round(3).tolist(), "rot": _euler(R)}}
    made = _place_prims(doc, spec["envelope"], R, P, "ghost", name, feature, color=[0.2, 0.8, 0.9], extra=extra)
    pts = [{"name": a["name"], "at": (R @ np.array(a["at"]) + P).round(2).tolist()} for a in spec.get("attach_points", [])]
    return {"placed": spec["name"], "feature": feature, "ghosts": [p["id"] for p in made], "attach_points": pts,
            "note": "move/rotate it with ids:[feature]; pocket it into a part with {op:'pocket', part:<feature>, target}"}


def _op_pocket(doc, op):
    """{op:'pocket', part:<placed ghost feature, or library id + at/rot>, target}: cut what the part needs to sit
    in the target -- its researched cutout (body + clearance, ears, screw pilots, cable exit) -- as holes."""
    if not op.get("target"):
        raise StudioError("pocket needs a target: the part to cut the pocket into")
    spec = op.get("_spec")
    R, P, feature = _placement(doc, op)
    if spec is None and feature:
        raise StudioError("that part's library entry is missing -- re-research it")
    if spec is None:
        raise StudioError(f"{op.get('part')!r} isn't in the parts library or on the bench")
    if not spec.get("cutout"):
        raise StudioError(f"{spec['name']} has no cutout in its spec -- re-research it, or cut a pocket by hand")
    tparts = _expand(doc, op["target"])
    holes = _place_prims(doc, spec["cutout"], R, P, "hole", spec["name"] + " cut",
                         (feature or op["_part_id"]) + "-cut")
    gid = _group_of(doc, tparts + holes)
    return {"pocketed": spec["name"], "into": [t["id"] for t in tparts], "holes": [h["id"] for h in holes], "group": gid}


def _op_cut(doc, op):
    """{op:'cut', target, ids}: these parts become holes in the target (joined into its group)."""
    if not op.get("target"):
        raise StudioError("cut needs a target: the part the holes go into")
    tparts = _expand(doc, op["target"])
    tools = [p for p in _expand(doc, op.get("ids") or op.get("id")) if p not in tparts]
    if not tools:
        raise StudioError("cut needs the parts to cut with (ids)")
    for p in tools:
        p["role"] = "hole"
    return {"group": _group_of(doc, tparts + tools), "holes": [p["id"] for p in tools]}


def _op_group(doc, op):
    parts = _expand(doc, op.get("ids") or op.get("id"))
    parts = [p for p in parts if p["role"] != "ghost"]
    if len(parts) < 2 and not op.get("allow_single"):
        raise StudioError("pick at least two things to group")
    return {"group": _group_of(doc, parts, op.get("name"))}


def _op_ungroup(doc, op):
    parts = _expand(doc, op.get("ids") or op.get("id"))
    gids = {p.get("group") for p in parts if p.get("group")}
    for p in doc["parts"]:
        if p.get("group") in gids:
            p["group"] = None
            if p["role"] == "solid" and not p.get("color"):
                p["color"] = _color(doc)
    for g in gids:
        doc["groups"].pop(g, None)
    return {"ungrouped": sorted(gids)}


def _op_duplicate(doc, op):
    parts = _expand(doc, op.get("ids") or op.get("id"))
    bb = _union_bbox(parts)
    by = op.get("by") or [float(bb[3] - bb[0]) + 10, 0, 0]
    count = max(1, min(int(op.get("count", 1)), 50))
    made = []
    for n in range(1, count + 1):
        gmap = {}
        for p in parts:
            q = json.loads(json.dumps(p))
            q["id"] = _new_id(doc, "p")
            q["pos"] = [round(p["pos"][i] + float(by[i]) * n, 3) for i in range(3)]
            if p.get("group"):
                if p["group"] not in gmap:
                    gmap[p["group"]] = _new_id(doc, "g")
                    doc["groups"][gmap[p["group"]]] = dict(doc["groups"].get(p["group"], {}))
                q["group"] = gmap[p["group"]]
            doc["parts"].append(q)
            made.append(q["id"])
    return {"duplicated": made}


def _op_delete(doc, op):
    parts = _expand(doc, op.get("ids") or op.get("id"))
    ids = {p["id"] for p in parts}
    feature = op.get("feature")
    if feature:
        ids |= {p["id"] for p in doc["parts"] if p.get("feature") == feature}
    doc["parts"] = [p for p in doc["parts"] if p["id"] not in ids]
    live = {p.get("group") for p in doc["parts"]}
    doc["groups"] = {g: v for g, v in doc["groups"].items() if g in live}
    return {"deleted": sorted(ids)}


def _op_align(doc, op):
    parts = _expand(doc, op.get("ids") or op.get("id"))
    axis = AXES.get(str(op.get("axis", "x")).lower(), 0)
    mode = op.get("mode", "center")
    bbs = {p["id"]: part_geom(p).bounding_box() for p in parts}
    lo = min(b[axis] for b in bbs.values())
    hi = max(b[axis + 3] for b in bbs.values())
    for p in parts:
        b = bbs[p["id"]]
        if mode == "min":
            d = lo - b[axis]
        elif mode == "max":
            d = hi - b[axis + 3]
        else:
            d = (lo + hi) / 2 - (b[axis] + b[axis + 3]) / 2
        p["pos"][axis] = round(p["pos"][axis] + d, 3)
    return {"aligned": [p["id"] for p in parts]}


def _op_name(doc, op):
    if "design" in op:
        doc["name"] = str(op["design"])[:80]
    return {"name": doc["name"]}


def _op_bench(doc, op):
    doc["bench"] = [_num(op.get("w", doc["bench"][0]), "w"), _num(op.get("d", doc["bench"][1]), "d")]
    return {"bench": doc["bench"]}


def _op_material(doc, op):
    doc["material"] = str(op.get("material", "PETG")).upper()
    return {"material": doc["material"]}


# --- generators ------------------------------------------------------------------------------------
def _op_project_box(doc, op):
    inner = op.get("inner") or op.get("size") or [100, 70, 40]
    wall = _num(op.get("wall", 2.5), "wall")
    floor = _num(op.get("floor", wall), "floor")
    r = _num(op.get("corner_r", 3), "corner_r")
    w, d, h = (_num(inner[i], "inner size") + (2 * wall if i < 2 else floor) for i in range(3))
    at = op.get("at") or [0, 0]
    params = {"wall": wall, "floor": floor, "corner_r": r, "lid": bool(op.get("lid", True)),
              "inner": [float(x) for x in inner]}
    box = _add_part(doc, "project_box", [w, d, h], [at[0], at[1], 0], role="solid", name=op.get("name") or "Project box",
                    params=params)
    out = {"box": box["id"], "outside_mm": [round(w, 2), round(d, 2), round(h, 2)]}
    if params["lid"]:
        lid = _add_part(doc, "lid", [w, d, 2.0], [at[0] + w + 15, at[1], 0], role="solid", name=f"{box['name']} lid",
                        params={"wall": wall, "corner_r": r, "box": box["id"], "hole_comp": HOLE_COMP_DEFAULT},
                        color=box["color"])
        box["params"]["lid_part"] = lid["id"]
        out["lid"] = lid["id"]
        out["note"] = "lid prints outside-face down; 4 M3 heat-set inserts in the corner bosses, countersunk M3 screws"
    return out


SIDES = {"right": (1, 0), "left": (-1, 0), "top": (0, 1), "bottom": (0, -1)}
WALLS = {"back": (0, 1), "front": (0, -1), "right": (1, 0), "left": (-1, 0),
         "+y": (0, 1), "-y": (0, -1), "+x": (1, 0), "-x": (-1, 0)}


def _box_of(doc, op) -> dict:
    if op.get("box") or op.get("on"):
        hits = _expand(doc, op.get("box") or op.get("on"))
        box = next((p for p in hits if p["kind"] == "project_box"), None)
        if box is None:
            raise StudioError("mounting goes on a project box's floor (make one with project_box first)")
        return box
    boxes = [p for p in doc["parts"] if p["kind"] == "project_box"]
    if not boxes:
        raise StudioError("there's no project box to mount it in -- make one first")
    return boxes[-1]


def _op_mount(doc, op):
    """Mount a component on a project box's inner floor: standoffs + insert holes at its real hole
    pattern (or a cradle if it has no holes), a ghost of the board, and wall cut-outs for any ports
    that end up near a wall."""
    found = comps.find(op.get("component", ""))
    if not found:
        raise StudioError(f"I don't have {op.get('component')!r} in the parts library yet -- known: "
                          + ", ".join(c["name"] for c in comps.COMPONENTS.values()))
    cid, c = found
    box = _box_of(doc, op)
    if not _axis_aligned(box.get("rot") or [0, 0, 0]) or (box.get("rot") or [0, 0, 0])[0] or (box.get("rot") or [0, 0, 0])[1]:
        raise StudioError("the box has to be upright to mount things on its floor")
    q = box["params"]
    wall, floor = q["wall"], q["floor"]
    bw, bd = box["size"][0] - 2 * wall, box["size"][1] - 2 * wall
    box_r = _rot_matrix(box.get("rot") or [0, 0, 0])
    L, W, t = c["L"], c["W"], c.get("t", 1.6)
    has_holes = bool(c.get("holes"))
    screw = op.get("screw") or c.get("screw") or "M2.5"
    stand_h = _num(op.get("standoff", c.get("standoff", 5)), "standoff") if has_holes else _num(op.get("lift", 9), "lift")
    # which board edge carries the ports that matter most (by opening area)
    edge_area = {}
    for port in c.get("ports", []):
        cut = port.get("cut") or (12, 8)
        edge_area[port["side"]] = edge_area.get(port["side"], 0) + cut[0] * cut[1]
    main_edge = max(edge_area, key=edge_area.get) if edge_area else "right"
    toward = str(op.get("toward", "back")).lower().replace(" wall", "").replace("the ", "")
    if toward not in WALLS:
        raise StudioError("toward is back, front, left or right")
    # rotate the board (in the box frame) so main_edge's outward normal points at the wall
    ex, ey = SIDES[main_edge]
    wx, wy = WALLS[toward]
    ang = math.degrees(math.atan2(wy, wx) - math.atan2(ey, ex))
    ang = round(ang / 90) * 90 % 360
    ra = math.radians(ang)
    rz = np.array([[math.cos(ra), -math.sin(ra)], [math.sin(ra), math.cos(ra)]])
    # board corners in box frame, centred, then pushed toward the wall
    corners = np.array([[0, 0], [L, 0], [L, W], [0, W]]) - [L / 2, W / 2]
    rc = corners @ rz.T
    half = rc.max(axis=0)
    centre = np.array([0.0, 0.0])
    over = float((c.get("overhang") or {}).get(main_edge, 0))
    gap = 1.0 + over
    lim = np.array([bw / 2, bd / 2]) - half
    if (lim < -0.01).any():
        fits = [w for w, (nx, ny) in WALLS.items() if not w.startswith(("+", "-"))
                and (((abs(nx) if ex else abs(ny)) and (L <= bw and W <= bd)) or (not (abs(nx) if ex else abs(ny)) and (W <= bw and L <= bd)))]
        need = f"the box would need {max(L, W) + 2:.0f} mm inside along {'y (depth)' if half[1] > bd / 2 else 'x (width)'}"
        raise StudioError(f"a {c['name']} ({L}x{W} mm) doesn't fit inside this box ({bw:.0f}x{bd:.0f} mm inside) with its "
                          f"{main_edge}-edge ports toward the {toward} -- " + (f"it fits facing {' or '.join(fits)}, or " if fits else "")
                          + need)
    if wx:
        centre[0] = wx * (lim[0] - gap if lim[0] - gap > 0 else lim[0])
    if wy:
        centre[1] = wy * (lim[1] - gap if lim[1] - gap > 0 else lim[1])
    snug = op.get("snug")
    if snug:
        sx, sy = WALLS.get(str(snug).lower(), (0, 0))
        if sx:
            centre[0] = sx * (lim[0] - 1.0)
        if sy:
            centre[1] = sy * (lim[1] - 1.0)
    off = op.get("offset") or [0, 0]
    centre += [float(off[0]), float(off[1])]
    if (np.abs(centre) > lim + 0.01).any():
        raise StudioError("that offset pushes the board into a wall")

    def to_world(xy, z):
        local = np.array([xy[0], xy[1], z])
        return (box_r @ local + np.array(box["pos"], dtype=float)).tolist()

    def board_xy(bx, by):   # board-frame mm -> box frame
        return (np.array([bx - L / 2, by - W / 2]) @ rz.T + centre).tolist()

    feature = f"{cid}-{_new_id(doc, 'f')}"
    made = []
    comp = HOLE_COMP_DEFAULT
    board_z = floor + stand_h
    gid = _group_of(doc, [box])
    box_rot_z = (box.get("rot") or [0, 0, 0])[2]
    if has_holes:
        f = comps.FASTENERS.get(screw.upper())
        if not f:
            raise StudioError(f"no fastener data for {screw}")
        kind = op.get("fixing", "insert")
        for hx, hy in c["holes"]:
            xy = board_xy(hx, hy)
            s = _add_part(doc, "standoff", [f["boss_od"], f["boss_od"], stand_h + 0.4], to_world(xy, floor - 0.4),
                          role="solid", name=f"{c['name']} standoff", group=gid, feature=feature)
            if kind == "insert":
                dia, depth = f["insert_hole"], min(f["insert_len"] + 1, stand_h + floor - 0.8)
            else:
                dia, depth = round(float(screw.upper().lstrip("M")) * 0.8, 2), min(stand_h + floor - 0.8, 8)
            hole = _add_part(doc, "cylinder", [dia, dia, depth + 0.01], to_world(xy, board_z - depth), role="hole",
                             name=f"{screw} {'insert' if kind == 'insert' else 'pilot'} hole", group=gid, feature=feature)
            made += [s["id"], hole["id"]]
    else:
        rim, clear = 1.6, 0.3
        cw, cd = L + 2 * clear + 2 * rim, W + 2 * clear + 2 * rim
        h = stand_h + t + 1.5
        port_sides = {p["side"] for p in c.get("ports", [])}
        open_side = "-x" if "left" in port_sides else ("+x" if "right" in port_sides else None)
        cr = _add_part(doc, "cradle", [cw, cd, h], to_world(board_xy(L / 2, W / 2), floor - 0.2),
                       rot=[0, 0, box_rot_z + ang], role="solid", name=f"{c['name']} cradle", group=gid, feature=feature,
                       params={"board_w": L + 2 * clear, "board_d": W + 2 * clear, "board_t": t, "lift": stand_h + 0.2,
                               "rim": rim, "open_side": open_side})
        made.append(cr["id"])
    ghost = _add_part(doc, "board", [L, W, t], to_world(board_xy(L / 2, W / 2), board_z), rot=[0, 0, box_rot_z + ang],
                      role="ghost", name=c["name"], feature=feature, color=[0.2, 0.8, 0.9])
    made.append(ghost["id"])
    # port cut-outs where a port's edge is within 15 mm of a wall
    cuts, skipped = [], []
    if op.get("cutouts", True):
        for port in c.get("ports", []):
            sx, sy = SIDES[port["side"]]
            n = np.array([sx, sy]) @ rz.T     # outward normal in box frame
            if port["side"] in ("bottom", "top"):
                pb = (port["off"], 0 if port["side"] == "bottom" else W)
            else:
                pb = (0 if port["side"] == "left" else L, port["off"])
            pxy = np.array(board_xy(*pb))
            ax = 0 if abs(n[0]) > 0.5 else 1
            wall_pos = ([bw, bd][ax] / 2) * np.sign(n[ax])
            dist = abs(wall_pos - pxy[ax])
            if dist > 15:
                skipped.append(f"{port['n']} ({dist:.0f} mm from the wall)")
                continue
            cw_, ch_ = port.get("cut") or comps.PORT_CUTS.get(port["n"].lower(), (12, 8))
            zc = board_z + t + float(port.get("z", 6)) / 2
            centre_xy = pxy.copy()
            centre_xy[ax] = wall_pos + np.sign(n[ax]) * wall / 2
            size = [cw_, wall + 4, ch_] if ax == 1 else [wall + 4, cw_, ch_]
            hole = _add_part(doc, "box", size, to_world(centre_xy, zc - ch_ / 2), rot=[0, 0, box_rot_z], role="hole",
                             name=f"{port['n']} cut-out", group=gid, feature=feature, params={"corner_r": 0})
            made.append(hole["id"])
            cuts.append(port["n"])
    return {"mounted": c["name"], "feature": feature, "parts": made, "cutouts": cuts, "no_cutout": skipped,
            "fixing": ("cradle (board has no holes)" if not has_holes else f"{screw} heat-set standoffs, {stand_h:g} mm"),
            "status": c["status"], "notes": c.get("notes", ""), "group": gid}


def _faces_touch(a, b, tol=0.6):
    """Axis-aligned contact: returns (axis, a_is_below) where a's max face meets b's min face, or None."""
    best = None
    for k in range(3):
        o = [min(a[i + 3], b[i + 3]) - max(a[i], b[i]) for i in range(3) if i != k]
        if min(o) <= 0.5:
            continue
        for below, gap in ((True, b[k] - a[k + 3]), (False, a[k] - b[k + 3])):
            if -tol * 4 <= gap <= tol:
                if best is None or abs(gap) < abs(best[2]):
                    best = (k, below, gap)
    return best


def contact(doc: dict, a_ids, b_ids) -> dict:
    pa, pb = _expand(doc, a_ids), _expand(doc, b_ids)
    pa = [p for p in pa if p["role"] == "solid"] or pa
    pb = [p for p in pb if p["role"] == "solid"] or pb
    for p in pa + pb:
        if not _axis_aligned(p.get("rot") or [0, 0, 0]):
            raise StudioError(f"{p['name']} is at an angle; v0 can only find joints between square-on parts")
    a, b = _union_bbox(pa), _union_bbox(pb)
    t = _faces_touch(a, b)
    if t is None:
        inter = [max(a[i], b[i]) for i in range(3)] + [min(a[i + 3], b[i + 3]) for i in range(3)]
        if all(inter[i + 3] - inter[i] > 0 for i in range(3)):
            pen = [inter[i + 3] - inter[i] for i in range(3)]
            k = int(np.argmin(pen))
            below = (a[k] + a[k + 3]) < (b[k] + b[k + 3])
            t = (k, below, -pen[k])
        else:
            return {"touching": False}
    k, a_below, gap = t
    patch = [[max(a[i], b[i]) for i in range(3)], [min(a[i + 3], b[i + 3]) for i in range(3)]]
    plane = (a[k + 3] if a_below else a[k]) if gap >= 0 else (patch[1][k] if a_below else patch[0][k])
    return {"touching": True, "axis": "xyz"[k], "a_below": bool(a_below), "plane": round(float(plane), 3),
            "patch": [[round(v, 2) for v in patch[0]], [round(v, 2) for v in patch[1]]],
            "a_bbox": [round(v, 2) for v in a.tolist()], "b_bbox": [round(v, 2) for v in b.tolist()]}


def _op_gusset(doc, op):
    """A brace where two pieces meet: triangular gussets in the inside corner of their joint."""
    a_ids, b_ids = op.get("a"), op.get("b")
    if not a_ids or not b_ids:
        ids = op.get("ids") or []
        if len(ids) == 2:
            a_ids, b_ids = ids
        else:
            touching = []
            solids = [p for p in doc["parts"] if p["role"] == "solid"]
            for i, p in enumerate(solids):
                for q in solids[i + 1:]:
                    if p.get("group") and p.get("group") == q.get("group"):
                        continue
                    try:
                        if contact(doc, p["id"], q["id"]).get("touching"):
                            touching.append((p["id"], q["id"]))
                    except StudioError:
                        pass
            if len(touching) != 1:
                raise StudioError("which two pieces? select them (or name them) -- "
                                  + (f"{len(touching)} pairs touch" if touching else "nothing is touching"))
            a_ids, b_ids = touching[0]
    c = contact(doc, a_ids, b_ids)
    if not c.get("touching"):
        raise StudioError("those two pieces don't touch, so there's no joint to brace")
    k = "xyz".index(c["axis"])
    a, b = np.array(c["a_bbox"]), np.array(c["b_bbox"])
    base, stand = (a, b) if c["a_below"] else (b, a)   # 'stand' sits on 'base' along +k (or -k)
    up = 1 if c["a_below"] else -1
    plane = c["plane"]
    others = [i for i in range(3) if i != k]
    # the side to brace: across stand's thin direction, toward where base sticks out furthest
    cands = []
    for i in others:
        for s in (-1, 1):
            room = (base[i + 3] - stand[i + 3]) if s > 0 else (stand[i] - base[i])
            if room > 2:
                cands.append((room, i, s))
    if not cands:
        raise StudioError("the lower piece doesn't stick out past the upper one, so there's no inside corner to brace")
    thin = min(others, key=lambda i: stand[i + 3] - stand[i])
    pref = [x for x in cands if x[1] == thin] or cands
    side = op.get("side")
    if side in ("both",):
        chosen = [x for x in pref if x[0] >= 2]
    else:
        chosen = [max(pref)]
    t = _num(op.get("t", op.get("thickness", 3)), "t")
    stand_h = float(stand[k + 3] - stand[k])
    leg = op.get("leg")
    count = max(1, min(int(op.get("count", 2)), 10))
    made = []
    for room, i, s in chosen:
        L = _num(leg, "leg") if leg else round(max(8.0, min(25.0, room - 1, stand_h - 1, 4 * t)), 1)
        L = min(L, room, stand_h)
        j = [x for x in others if x != i][0]
        span_lo, span_hi = max(stand[j], base[j]), min(stand[j + 3], base[j + 3])
        span = span_hi - span_lo
        if span < t:
            continue
        inset = min(5.0, span / 4)
        n = count if span - 2 * inset > t * count else 1
        positions = [span_lo + inset + t / 2 + (span - 2 * inset - t) * (m / (n - 1) if n > 1 else 0.5) for m in range(n)]
        face = stand[i + 3] if s > 0 else stand[i]
        for pj in positions:
            # local gusset: legs along +x (size[0]) and +z (size[2]); thickness along y
            # orient local x -> world s*e_i, local z -> world up*e_k, local y -> the remaining axis
            ex = np.zeros(3); ex[i] = s
            ez = np.zeros(3); ez[k] = up
            ey = np.cross(ez, ex)
            r = np.column_stack([ex, ey, ez])
            pos = np.zeros(3)
            pos[i] = face
            pos[k] = plane
            pos[j] = pj
            pos[i] -= s * 0.3        # sink 0.3 mm into both pieces so the union is one solid
            pos[k] -= up * 0.3
            # the gusset's thickness runs along local y = ±e_j, centred on pj: fine either sign
            g = _add_part(doc, "gusset", [L, t, L], pos.tolist(), rot=_euler(r), role="solid", name="Gusset",
                          feature="brace")
            made.append(g)
    if not made:
        raise StudioError("the joint is too narrow for a gusset of that thickness")
    pa, pb = _expand(doc, a_ids), _expand(doc, b_ids)
    gid = _group_of(doc, pa + pb + made)
    leg_used = made[0]["size"][0]
    return {"gussets": [g["id"] for g in made], "leg_mm": leg_used, "thickness_mm": t, "group": gid,
            "note": "the two pieces and the braces are now one printed body"}


def _resolve_face(doc, target: dict, at) -> tuple[list[float], list[float]]:
    """A drill point + inward axis from {"face": "top", "offset": [u, v]} on the target's bbox, or a raw point."""
    bb = part_geom(target).bounding_box() if not target.get("group") else _union_bbox(
        [p for p in doc["parts"] if p.get("group") == target["group"] and p["role"] == "solid"])
    if isinstance(at, dict):
        face = str(at.get("face", "top")).lower()
        u, v = (list(at.get("offset") or [0, 0]) + [0, 0])[:2]
        cx, cy, cz = (bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2
        table = {"top": ([cx + u, cy + v, bb[5]], [0, 0, -1]), "bottom": ([cx + u, cy + v, bb[2]], [0, 0, 1]),
                 "front": ([cx + u, bb[1], cz + v], [0, 1, 0]), "back": ([cx + u, bb[4], cz + v], [0, -1, 0]),
                 "left": ([bb[0], cy + u, cz + v], [1, 0, 0]), "right": ([bb[3], cy + u, cz + v], [-1, 0, 0])}
        if face not in table:
            raise StudioError("face is top, bottom, front, back, left or right")
        return table[face]
    return [float(x) for x in at], [0, 0, -1]


def _op_drill(doc, op):
    target = _find(doc, op.get("target") or op.get("id") or (op.get("ids") or [None])[0])
    pt, axis = _resolve_face(doc, target, op.get("at") or {"face": "top"})
    if "axis" in op:
        axis = {"-z": [0, 0, -1], "z": [0, 0, 1], "+z": [0, 0, 1], "-x": [-1, 0, 0], "x": [1, 0, 0], "+x": [1, 0, 0],
                "-y": [0, -1, 0], "y": [0, 1, 0], "+y": [0, 1, 0]}.get(str(op["axis"]).lower(), axis)
    kind = op.get("kind", "clearance" if op.get("screw") else "plain")
    dia = _hole_d(kind, op.get("screw"), op.get("d"), HOLE_COMP_DEFAULT)
    bb = _union_bbox([target] if not target.get("group") else [p for p in doc["parts"] if p.get("group") == target["group"]])
    through = max(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]) + 2
    depth = through if op.get("depth", "through") == "through" else _num(op["depth"], "depth") + (0.0)
    if kind == "insert" and op.get("depth") is None:
        depth = comps.FASTENERS[op["screw"].upper()]["insert_len"] + 1
    ax = np.array(axis, dtype=float)
    # a cylinder runs along local +z from its base; orient local z to the drill axis, start 1 mm outside
    zf = ax / np.linalg.norm(ax)
    xf = np.array([1.0, 0, 0]) if abs(zf[0]) < 0.9 else np.array([0, 1.0, 0])
    yf = np.cross(zf, xf); xf = np.cross(yf, zf)
    r = np.column_stack([xf, yf, zf])
    start = np.array(pt) - zf * 1.0
    gid = _group_of(doc, [target])
    hole = _add_part(doc, "cylinder", [dia, dia, depth + 1], start.tolist(), rot=_euler(r), role="hole",
                     name=f"{op.get('screw', '') + ' ' if op.get('screw') else ''}{kind} hole".strip(), group=gid,
                     feature=op.get("feature") or "drill")
    made = [hole["id"]]
    if op.get("countersink") and op.get("screw"):
        f = comps.FASTENERS[op["screw"].upper()]
        cs = _add_part(doc, "cone", [f["csk_head"] + 0.4, f["csk_head"] + 0.4, (f["csk_head"] + 0.4 - dia) / 2 + 1],
                       (np.array(pt) - zf * 1.0).tolist(), rot=_euler(r), role="hole", name="countersink", group=gid,
                       params={"top_d": dia}, feature=hole.get("feature"))
        made.append(cs["id"])
    return {"holes": made, "diameter_mm": round(dia, 2), "depth_mm": round(depth, 2), "group": gid}


OPS = {"add": _op_add, "set": _op_set, "move": _op_move, "resize": _op_resize, "rotate": _op_rotate, "hole": _op_hole,
       "group": _op_group, "ungroup": _op_ungroup, "duplicate": _op_duplicate, "delete": _op_delete, "align": _op_align,
       "name": _op_name, "bench": _op_bench, "material": _op_material, "project_box": _op_project_box,
       "mount": _op_mount, "gusset": _op_gusset, "brace": _op_gusset, "drill": _op_drill, "cut": _op_cut,
       "code": _op_code, "vars": _op_vars, "import": _op_import, "place_part": _op_place_part, "pocket": _op_pocket}
SELECTION_OPS = {"move", "rotate", "hole", "cut", "group", "ungroup", "duplicate", "delete", "align", "resize", "set"}


def edit(cfg, ops: list[dict], source: str = "headset") -> dict:
    """Apply ops to the current design and commit one undo step. Returns results + warnings."""
    if not ops:
        raise StudioError("no ops")
    with _lock:
        row, doc = load(cfg)
        started = time.monotonic()
        try:
            new_doc, results = apply_ops(doc, ops, cfg)
            for p in new_doc["parts"]:      # build every touched part now: a bad size fails the edit, not the bench
                part_geom(p)
        except StudioError as e:
            # Logged so a designer job going round in circles on a bad script shows up in the web log.
            logger.info("studio %s: %d op(s) from %s refused: %s", row["id"], len(ops), source, str(e)[:300])
            raise
        _commit(cfg, row["id"], row["head"], new_doc, ops, source)
    warnings = _checks(new_doc)
    logger.info("studio %s: %d op(s) from %s in %.0f ms", row["id"], len(ops), source, (time.monotonic() - started) * 1000)
    return {"ok": True, "results": results, "warnings": warnings}


# --- printing --------------------------------------------------------------------------------------
_print_tokens: dict[str, dict] = {}


def _printables(cfg) -> tuple[dict, list[tuple[dict, Manifold]]]:
    row, doc = load(cfg)
    out = []
    for b in bodies(doc):
        if b["role"] in ("body", "solid"):
            m = body_geom(b)
            if not m.is_empty():
                out.append((b, m))
    return {"row": row, "doc": doc}, out


def print_plan(cfg, material: str | None = None, location: str = "home", parts: list[str] | None = None,
               quality: str | None = None, settings: dict | None = None, printer: str | None = None) -> dict:
    ctx, items = _printables(cfg)
    if parts:
        want = set(parts)
        items = [(b, m) for b, m in items if b["id"] in want or any(p["id"] in want for p in b["parts"])]
    if not items:
        raise StudioError("there's nothing printable on the bench yet")
    from . import print_farm, printers
    try:
        pin = print_farm.pin_printer(cfg.db_path, printer)
    except ValueError as e:
        raise StudioError(str(e)) from None
    loaded = (printers.find(cfg.db_path, pin) or {}).get("material") if pin else None
    # On a chosen printer, "which filament" defaults to what's on it rather than the design's.
    mat = print_farm.norm_material(material or loaded or ctx["doc"].get("material") or "PETG")
    if not mat:
        raise StudioError(f"unknown filament {material!r}")
    try:
        chosen = print_farm.validate_settings(settings)
    except ValueError as e:
        raise StudioError(str(e)) from None
    if quality and quality not in print_farm.QUALITIES:
        raise StudioError(f"quality is one of {', '.join(print_farm.QUALITIES)}")
    out_dir = studio_dir(cfg, ctx["row"]["id"]) / "print"
    out_dir.mkdir(exist_ok=True)
    lines, files, problems = [], [], []
    for b, m in items:
        name = b.get("name") or b["parts"][0]["name"]
        bb = m.bounding_box()
        size = (bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2])
        if sorted(size)[1] > BED[0] or min(size) > BED[2]:
            problems.append(f"{name} is too big for the bed ({size[0]:.0f}x{size[1]:.0f}x{size[2]:.0f})")
            continue
        if len(m.decompose()) > 1:
            problems.append(f"{name} is several separate pieces -- they'd print loose")
        flat = m.translate((-(bb[0] + bb[3]) / 2, -(bb[1] + bb[4]) / 2, -bb[2]))
        path = out_dir / f"{ctx['row']['id']}-{b['id']}-{_slug(name)}.stl"
        _write_stl(path, triangles(flat))
        grams = m.volume() / 1000 * 1.27 * 0.45   # PETG at a typical ~45 % effective fill
        files.append({"body": b["id"], "name": name, "path": str(path), "grams": round(grams, 1),
                      "size_mm": [round(s, 1) for s in size]})
        lines.append(f"{name}: {size[0]:.0f} x {size[1]:.0f} x {size[2]:.0f} mm, ~{grams:.0f} g")
    if not files:
        raise StudioError("; ".join(problems) or "nothing printable")
    eff = {**print_farm.BASE_SETTINGS, "orient": "auto", **print_farm.print_defaults(cfg.db_path).get("*", {}),
           **print_farm.print_defaults(cfg.db_path).get(mat, {}), **chosen}
    # Parts that fit together go on one bed (2026-10-27: six brackets were printing one at a time).
    # Packed for the chosen printer's bed, else the smallest in the fleet.
    bed = (print_farm.BEDS[print_farm.profile_for((printers.find(cfg.db_path, pin) or {}).get("model"))] if pin
           else min(print_farm.BEDS.values()))
    by_path = {f["path"]: f for f in files}
    plates = [[by_path[p] for p in group]
              for group in print_farm.plan_plates(list(by_path), eff["orient"], bed)]
    token = secrets.token_hex(4)
    _print_tokens[token] = {"plates": plates, "material": mat, "location": (location or "home").lower(), "printer": pin,
                            "design": ctx["row"]["id"], "name": ctx["row"]["name"], "at": time.time(),
                            "quality": quality or "standard", "settings": chosen}
    how = (f"{quality or 'standard'} quality, " + ("laid on their best faces" if eff["orient"] == "auto" else "as designed")
           + f", adhesion {eff['adhesion']}" + (f" ({eff['brim_mm']:g} mm brim)" if eff["adhesion"] == "brim" else "")
           + f", supports {eff['supports']}" + (f", {eff['infill']}% infill" if eff.get("infill") is not None else "")
           + (f", {eff['walls']} walls" if eff.get("walls") else "") + (", gentle first layer" if eff["first_layer"] == "gentle" else ""))
    if pin and loaded and print_farm.family(loaded) != print_farm.family(mat):
        problems.append(f"{pin} has {loaded} loaded, not {mat} -- it waits until you load {mat} and tell me")
    elif pin and not loaded:
        problems.append(f"I don't know what filament is on {pin} -- tell me before it can start")
    where = f"on {pin}" if pin else f"at {location}"
    beds = (f"all on one bed" if len(plates) == 1 else
            f"on {len(plates)} beds (" + ", ".join(str(len(p)) for p in plates) + " parts)")
    plan = (f"{len(files)} part{'s' if len(files) != 1 else ''} in {mat}, {beds}, {where} -- {how}: " + "; ".join(lines)
            + (f". Problems: {'; '.join(problems)}" if problems else "")
            + (f". {'Each bed prints' if len(plates) > 1 else 'It prints'} on {pin} only, once you mark its bed clear." if pin else
               f". {'Each bed prints' if len(plates) > 1 else 'It prints'} on whichever printer is idle with that filament "
               "once you mark its bed clear."))
    return {"plan": plan, "token": token, "parts": files, "problems": problems, "settings": eff,
            "quality": quality or "standard", "printer": pin, "material": mat,
            "plates": [[f["name"] for f in p] for p in plates]}


def print_confirm(cfg, token: str) -> dict:
    job = _print_tokens.pop(token or "", None)
    if job is None or time.time() - job["at"] > 1800:
        raise StudioError("that print plan has expired -- ask for the plan again")
    from . import print_farm
    queued = []
    for plate in job["plates"]:
        # Studio parts come out posed as in the assembly (a leg standing on its toe): lay each on its
        # best face before slicing, unless he chose otherwise. One job per bed.
        names = [f["name"] for f in plate]
        label = names[0] if len(names) == 1 else f"{len(names)} parts ({', '.join(names)})"
        j = print_farm.add_job(cfg.db_path, plate[0]["path"], name=f"{job['name']}: {label}"[:200],
                               material=job["material"], location=job["location"],
                               quality=job.get("quality") or "standard",
                               settings={"orient": "auto", **(job.get("settings") or {})},
                               printer=job.get("printer"), parts=[f["path"] for f in plate])
        queued.append({"job": j["id"], "name": label})
    return {"ok": True, "queued": queued,
            "message": f"Queued {len(queued)} job{'s' if len(queued) != 1 else ''} ({job['material']}"
                       + (f", on {job['printer']} only). They start when its bed is marked clear." if job.get("printer") else
                          "). They start when a matching printer's bed is marked clear.")}


def _slug(s: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "-", (s or "part").lower()).strip("-")[:30] or "part"


def _write_stl(path: Path, tris: np.ndarray) -> None:
    import struct
    t = tris.astype(np.float32)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    n = np.where(ln > 0, n / np.maximum(ln, 1e-12), 0).astype(np.float32)
    rec = np.zeros(len(t), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec["n"], rec["v"] = n, t
    path.write_bytes(b"Jarvis studio".ljust(80, b" ") + struct.pack("<I", len(t)) + rec.tobytes())


def catalog() -> dict:
    return {"shapes": [{"kind": k, "name": k.title(), "size": DEFAULT_SIZE[k]} for k in PRIMITIVES],
            "generators": ["project_box", "mount", "gusset", "drill"],
            "components": comps.catalog(), "fasteners": comps.FASTENERS}
