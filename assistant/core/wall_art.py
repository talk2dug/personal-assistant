"""Wall art: metal prints designed for a real wall, in the headset, by talking it through.

Jack, 2026-10-26: "I'm going to look at a wall. I will explain to Jarvis the type of art I want to
create for this space ... the size by drawing out the area, or a multi picture piece -- a grid or
several of the same type of thing in various sized prints ... go through iterations until the piece
looks perfect. Once it's done, we will either send it to the customer I'm designing this for, or it
will go into the pipeline to be sold." First at home, then at his work to land customers.

A project is: who it's for, the wall (inches, drawn in the headset or said), a layout of real metal
print sizes (tiled_prints: Lumaprints' table, his press up to 12x18), and rounds of renders. Two kinds
of multi-piece:
  * split -- ONE picture across all the panels (lines run straight across the gaps);
  * set   -- a separate picture per panel, a coherent series ("several of the same type of thing").
The brain writes the prompts from the conversation; this module sizes them to each panel's shape,
renders on simrig through the GPU bridge (so a reserved simrig waits), keeps every round so "go back
to the second one" works, and at the end makes print files: RealESRGAN x4 on simrig (downloaded
2026-10-26, sha256 4fa0d389...), then resized to 150 px per inch and cut per panel.

The headset (WallArt.cs) polls state() and hangs each panel 1 inch off the wall as a glossy
white-base metal print (his default finish, 2026-10-26).
"""
import json
import logging
import math
import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone

import cv2
import numpy as np

from . import tiled_prints
from .tiled_prints import METAL_SIZES, Layout, Tile

logger = logging.getLogger(__name__)

WORK_DIR = r"D:\Jarvis Generated\wall_art"
PRINT_PPI = 150                      # metal prints look sharp at arm's length from 150 ppi
RENDER_MP = 1.6e6                    # what the Z-Image model renders well in one go
FINISHES = ("gloss", "matte", "brushed")
DEFAULT_FINISH = "gloss"             # Jack, 2026-10-26: glossy, white base
STANDOFF_IN = 1.0                    # "an inch off the wall"
ACTIVE_KEY = "wall_art.active"
FILL_W, FILL_H = 0.85, 0.8           # how much of the drawn wall a layout may take

TABLES = """
CREATE TABLE IF NOT EXISTS wall_projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, client TEXT, purpose TEXT NOT NULL DEFAULT 'customer',
    status TEXT NOT NULL DEFAULT 'scoping', wall_w_in REAL, wall_h_in REAL, layout TEXT, mode TEXT NOT NULL DEFAULT 'single',
    brief TEXT NOT NULL DEFAULT '{}', finish TEXT NOT NULL DEFAULT 'gloss', round INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wall_renders (
    id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL, round INTEGER NOT NULL, panel INTEGER NOT NULL,
    prompt TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'rendering', job_id INTEGER, file TEXT, width INTEGER,
    height INTEGER, chosen INTEGER NOT NULL DEFAULT 0, error TEXT, created_at TEXT NOT NULL);
"""

_lock = threading.Lock()


class WallArtError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(TABLES)
    return conn


# --- projects -------------------------------------------------------------------------------------

def _row(r) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    d["brief"] = json.loads(d.get("brief") or "{}")
    d["layout"] = json.loads(d["layout"]) if d.get("layout") else None
    return d


def active_id(db_path: str) -> int | None:
    from . import db
    try:
        v = db.get_setting(db_path, ACTIVE_KEY)
    except sqlite3.OperationalError:
        return None
    return int(v) if v and str(v).isdigit() else None


def get(db_path: str, pid: int | None = None) -> dict | None:
    pid = pid or active_id(db_path)
    if not pid:
        return None
    with closing(_conn(db_path)) as conn:
        return _row(conn.execute("SELECT * FROM wall_projects WHERE id = ?", (pid,)).fetchone())


def _need(db_path: str, pid: int | None) -> dict:
    p = get(db_path, pid)
    if p is None:
        raise WallArtError("no wall-art project open -- start one (wall_art action 'start')")
    return p


def _touch(conn, pid: int, **fields) -> None:
    fields["updated_at"] = _now()
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE wall_projects SET {sets}, version = version + 1 WHERE id = ?", (*fields.values(), pid))
    conn.commit()


def start(db_path: str, title: str, client: str = "", purpose: str = "customer") -> dict:
    from . import db
    purpose = purpose if purpose in ("customer", "store", "home") else "customer"
    with closing(_conn(db_path)) as conn:
        cur = conn.execute("INSERT INTO wall_projects (title, client, purpose, finish, created_at, updated_at) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (title or "Wall piece", client or "", purpose, DEFAULT_FINISH,
                                                          _now(), _now()))
        conn.commit()
        pid = cur.lastrowid
    db.set_setting(db_path, ACTIVE_KEY, str(pid))
    return get(db_path, pid)


def open_project(db_path: str, ref) -> dict:
    from . import db
    with closing(_conn(db_path)) as conn:
        r = conn.execute("SELECT * FROM wall_projects WHERE id = ? OR lower(title) LIKE lower(?) OR lower(client) LIKE lower(?) "
                         "ORDER BY updated_at DESC LIMIT 1", (ref if str(ref).isdigit() else -1, f"%{ref}%", f"%{ref}%")).fetchone()
    if r is None:
        raise WallArtError(f"no wall-art project matching {ref!r}")
    db.set_setting(db_path, ACTIVE_KEY, str(r["id"]))
    return _row(r)


def listing(db_path: str, limit: int = 20) -> list[dict]:
    with closing(_conn(db_path)) as conn:
        return [{k: r[k] for k in ("id", "title", "client", "purpose", "status", "round", "updated_at")}
                for r in conn.execute("SELECT * FROM wall_projects ORDER BY updated_at DESC LIMIT ?", (limit,))]


def direct(db_path: str, pid: int | None, notes: str | None = None, client: str | None = None,
           title: str | None = None, finish: str | None = None, purpose: str | None = None) -> dict:
    """Record the direction he's given (who it's for, style, colours, feel) -- the brief grows."""
    p = _need(db_path, pid)
    brief = p["brief"]
    if notes:
        brief.setdefault("notes", []).append({"at": _now(), "text": notes.strip()[:1000]})
    fields = {"brief": json.dumps(brief)}
    if client is not None:
        fields["client"] = client
    if title:
        fields["title"] = title
    if finish:
        if finish not in FINISHES:
            raise WallArtError(f"finish is one of {', '.join(FINISHES)}")
        fields["finish"] = finish
    if purpose in ("customer", "store", "home"):
        fields["purpose"] = purpose
    with closing(_conn(db_path)) as conn:
        _touch(conn, p["id"], **fields)
    return get(db_path, p["id"])


# --- the wall and the layout ----------------------------------------------------------------------

def note_event(db_path: str, text: str) -> None:
    """Something the headset reports (the wall drawn, or why drawing failed) -- shown to the brain in get."""
    p = get(db_path)
    if p is None:
        return
    brief = p["brief"]
    brief["last_event"] = {"at": _now(), "text": text[:300]}
    with closing(_conn(db_path)) as conn:
        _touch(conn, p["id"], brief=json.dumps(brief))


def set_wall(db_path: str, pid: int | None, width_in: float, height_in: float) -> dict:
    p = _need(db_path, pid)
    w, h = float(width_in), float(height_in)
    if not (6 <= w <= 400 and 6 <= h <= 200):
        raise WallArtError("that wall size looks wrong -- inches, between 6 and 400 wide")
    with closing(_conn(db_path)) as conn:
        _touch(conn, p["id"], wall_w_in=round(w, 1), wall_h_in=round(h, 1))
    return get(db_path, p["id"])


def _sizes(landscape: bool | None = None) -> list[tuple]:
    """Every standard size as (w, h) in inches, both ways round unless asked for one."""
    out = []
    for key in METAL_SIZES:
        a, b = sorted(float(v) for v in key.split("x"))
        if landscape is not False:
            out.append((b, a))
        if landscape is not True and a != b:
            out.append((a, b))
    return out


def _std(size: str) -> str:
    """'7x5' / '5X7' -> '5x7', the METAL_SIZES key."""
    return "x".join(f"{v:g}" for v in sorted(float(x) for x in size.lower().split("x")))


def _shape(n: int) -> tuple[int, int]:
    """n panels as rows x cols, wider than tall: 8 -> 2x4, 6 -> 2x3, 9 -> 3x3."""
    rows = max(r for r in range(1, int(math.sqrt(n)) + 1) if n % r == 0)
    return rows, n // rows


def _single(w: float, h: float) -> Layout:
    return Layout(f"single {min(w, h):g}x{max(w, h):g}", [Tile(0, 0, w, h)])


def candidates(kind: str, rows: int = 2, cols: int = 3, gap: float | None = None) -> list[Layout]:
    """Every way to make this kind of layout from real sizes."""
    out = []
    if kind == "single":
        out = [_single(w, h) for w, h in _sizes()]
    elif kind == "grid":
        g = 1.5 if gap is None else gap
        for key in METAL_SIZES:
            for land in (False, True):
                out.append(tiled_prints.grid(rows, cols, key, g, landscape=land))
    elif kind in ("triptych", "cross"):
        fn = tiled_prints.triptych if kind == "triptych" else tiled_prints.cross
        g = 2.0 if gap is None else gap
        keys = list(METAL_SIZES)
        for c in keys:
            for s in keys:
                ca, sa = (sorted(float(v) for v in k.split("x")) for k in (c, s))
                if sa[0] * sa[1] < ca[0] * ca[1] and sa[1] <= ca[1]:
                    out.append(fn(c, s, g))
    elif kind == "stepped":
        g = 1.5 if gap is None else gap
        for short in (8, 10, 12, 16, 20, 24):
            ladder = [k for k in METAL_SIZES if sorted(float(v) for v in k.split("x"))[0] == short]
            ladder.sort(key=lambda k: sorted(float(v) for v in k.split("x"))[1])
            if len(ladder) >= 3:
                out.append(tiled_prints.stepped((ladder[0], ladder[1], ladder[2], ladder[1], ladder[0]), g))
                out.append(tiled_prints.stepped((ladder[0], ladder[2], ladder[0]), g))
    else:
        raise WallArtError("layout kind is single, grid, triptych, cross or stepped")
    return out


def fit(kind: str, wall_w: float | None, wall_h: float | None, **kw) -> Layout:
    """The biggest layout of this kind that fits the wall with room around it."""
    cands = candidates(kind, **kw)
    if wall_w and wall_h:
        ok = [l for l in cands if l.width <= wall_w * FILL_W and l.height <= wall_h * FILL_H]
        if not ok:
            raise WallArtError(f"no {kind} layout of real print sizes fits a {wall_w:g} x {wall_h:g} in wall")
        # biggest, then closest to the wall's own shape
        aspect = wall_w / wall_h
        return max(ok, key=lambda l: (round(l.width * l.height / 50), -abs(math.log(l.width / l.height / aspect))))
    pref = {"single": (24, 36), "grid": None, "triptych": None, "cross": None, "stepped": None}.get(kind)
    if pref:
        return _single(*pref)
    return sorted(cands, key=lambda l: l.width * l.height)[len(cands) // 2]


def _layout_json(l: Layout) -> dict:
    return {"name": l.name, "width_in": round(l.width, 2), "height_in": round(l.height, 2),
            "tiles": [{"i": i, "x": t.x, "y": t.y, "w": t.w, "h": t.h, "size": t.size} for i, t in enumerate(l.tiles)]}


def _layout_obj(d: dict) -> Layout:
    return Layout(d["name"], [Tile(t["x"], t["y"], t["w"], t["h"]) for t in d["tiles"]])


def set_layout(db_path: str, pid: int | None, kind: str = "single", mode: str | None = None, rows: int = 2,
               cols: int = 3, gap: float | None = None, sizes: list[str] | None = None) -> dict:
    """Lay out the piece. mode 'split' (one picture across the panels) or 'set' (one per panel);
    a single print is always 'single'. sizes: exact print sizes for a stepped/custom row."""
    p = _need(db_path, pid)
    sizes = [str(s).lower().replace(" ", "").replace("by", "x") for s in sizes or []] or None
    if sizes:
        bad = [s for s in sizes if _std(s) not in METAL_SIZES]
        if bad:
            raise WallArtError(f"not a size Lumaprints makes: {', '.join(bad)}")
    if sizes and kind == "grid":
        # "Eight 5x7s on a grid" is the size he named, rows x cols of it. 2026-10-27 it came back as
        # a stepped row of eight (sizes always meant a row) or as 24x24s (the biggest that fit).
        if len(set(map(_std, sizes))) > 1:
            raise WallArtError("a grid is one size of panel -- use kind 'stepped' for mixed sizes")
        if len(sizes) > 1 and rows * cols != len(sizes):
            rows, cols = _shape(len(sizes))
        a, b = (float(v) for v in sizes[0].split("x"))
        layout = tiled_prints.grid(rows, cols, _std(sizes[0]), 1.5 if gap is None else gap, landscape=a > b)
    elif sizes:
        layout = tiled_prints.stepped(tuple(sizes), 1.5 if gap is None else gap) if len(sizes) > 1 else \
            _single(*tiled_prints._dims(sizes[0], landscape=(p.get("wall_w_in") or 1) >= (p.get("wall_h_in") or 1)))   # noqa: SLF001
    else:
        layout = fit(kind, p.get("wall_w_in"), p.get("wall_h_in"), **({"rows": rows, "cols": cols} if kind == "grid" else {}),
                     **({"gap": gap} if gap is not None else {}))
    mode = "single" if len(layout.tiles) == 1 else (mode if mode in ("split", "set") else "set")
    # How it was asked for, so a re-drawn wall re-fits the same arrangement (refit()).
    spec = {"kind": kind, "rows": rows, "cols": cols, "gap": gap, "sizes": sizes, "mode": mode}
    with closing(_conn(db_path)) as conn:
        _touch(conn, p["id"], layout=json.dumps({**_layout_json(layout), "spec": spec}), mode=mode, status="designing")
    return get(db_path, p["id"])


def refit(db_path: str, pid: int | None = None) -> dict:
    """The wall changed: lay the same arrangement out again at the sizes that now fit."""
    p = _need(db_path, pid)
    spec = (p.get("layout") or {}).get("spec")
    if not spec:
        return p
    return set_layout(db_path, p["id"], spec["kind"], spec.get("mode"), spec.get("rows") or 2, spec.get("cols") or 3,
                      spec.get("gap"), spec.get("sizes"))


def options(db_path: str, pid: int | None = None) -> list[dict]:
    """A few layouts that fit his wall, priced -- to talk through."""
    p = _need(db_path, pid)
    out = []
    for kind, kw in (("single", {}), ("triptych", {}), ("grid", {"rows": 1, "cols": 3}), ("grid", {"rows": 2, "cols": 2}),
                     ("grid", {"rows": 3, "cols": 3}), ("cross", {}), ("stepped", {})):
        try:
            l = fit(kind, p.get("wall_w_in"), p.get("wall_h_in"), **kw)
        except WallArtError:
            continue
        q = tiled_prints.quote(l, tiled_prints.in_house_sizes(db_path))
        out.append({"kind": kind, **kw, "layout": l.summary(), "panels": q["panels"],
                    "price": f"${q['sell_cents'] / 100:,.0f}", "lumaprints_cost": f"${q['pod_cost_cents'] / 100:,.0f}"})
    return out


# --- rendering ------------------------------------------------------------------------------------

def _render_size(w_in: float, h_in: float) -> tuple[int, int]:
    aspect = w_in / h_in
    w = math.sqrt(RENDER_MP * aspect)
    h = w / aspect
    return max(256, int(round(w / 64)) * 64), max(256, int(round(h / 64)) * 64)


def _bridge(db_path: str):
    """A handle on the GPU job queue (jobs are DB rows; the worker running in Jarvis renders them)."""
    from .. import config
    from .gpu_bridge import GPUBridge
    cfg = config.load_config()
    return GPUBridge(db_path, cfg.gpu_bridge_host, task_models=cfg.gpu_task_models,
                     max_concurrent=cfg.gpu_max_concurrent, media_dir=cfg.generated_media_path)


def render(db_path: str, pid: int | None, prompt: str | None = None, prompts: list[str] | None = None,
           negative: str = "", bridge=None, wait: float = 8.0) -> dict:
    """Start a round: one render for a single print or a split layout (the whole outline's shape), or one
    per panel for a set (prompts[i] for panel i, else prompt for all). Renders finish in the background."""
    p = _need(db_path, pid)
    if not p.get("layout"):
        set_layout(db_path, p["id"], "single")
        p = get(db_path, p["id"])
    lay = p["layout"]
    jobs = []
    if p["mode"] in ("single", "split"):
        if not prompt and not prompts:
            raise WallArtError("what should it be? give a prompt")
        jobs.append((-1, prompt or prompts[0], lay["width_in"], lay["height_in"]))
    else:
        if not prompt and not prompts:
            raise WallArtError("what should the series be? give a prompt, or one per panel")
        for t in lay["tiles"]:
            text = prompts[t["i"]] if prompts and t["i"] < len(prompts) else (prompt or prompts[-1])
            jobs.append((t["i"], text, t["w"], t["h"]))
    if bridge is None:
        # 2026-10-26: simrig's ComfyUI was wedged (CUDA out of memory) and every render failed seconds after
        # being queued -- while Jarvis told him "it should be on your wall any moment". Refuse up front.
        why = render_blocker(db_path)
        if why:
            raise WallArtError(why)
    bridge = bridge or _bridge(db_path)
    rnd = p["round"] + 1
    started = []
    with closing(_conn(db_path)) as conn:
        for panel, text, w_in, h_in in jobs:
            w, h = _render_size(w_in, h_in)
            opts = {"width": w, "height": h}
            if negative:
                opts["negative"] = negative
            full = (f"{text.strip()}. Fine-art wall print, rich colour and contrast for a glossy metal print, "
                    "sharp detail, no text, no watermark, no frame, no border")
            job_id = bridge.submit("wall_art", "image_generation", full, options=opts)
            cur = conn.execute("INSERT INTO wall_renders (project_id, round, panel, prompt, job_id, width, height, created_at) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (p["id"], rnd, panel, text.strip()[:2000], job_id, w, h, _now()))
            started.append({"render": cur.lastrowid, "panel": panel, "size_px": [w, h], "job": job_id})
        _touch(conn, p["id"], round=rnd, status="designing")
    # A queue that fails a job does it within seconds: wait a moment so a failure is reported now, not
    # discovered when he walks over to an empty wall.
    deadline = time.monotonic() + wait
    failed = []
    while time.monotonic() < deadline:
        sync(db_path, bridge)
        rows = [r for r in renders(db_path, p["id"], rnd)]
        failed = [r for r in rows if r["status"] == "failed"]
        if failed or all(r["status"] == "done" for r in rows):
            break
        time.sleep(1.5)
    if failed:
        raise WallArtError(f"the render failed straight away: {failed[0]['error']}")
    return {"round": rnd, "renders": started, "status": "rendering",
            "note": ("QUEUED on simrig, not finished: about 30 s per picture. Do NOT tell him it's on his wall until "
                     "wall_art get shows an image on the panels.")}


def use_art(db_path: str, pid: int | None, pieces: list[dict]) -> dict:
    """Hang his EXISTING art instead of rendering (Jack 2026-10-27: print-station's mockup tool, in the
    headset). pieces are design_assets rows ({"path", "title"}): one for a single/split piece, or one per
    panel of a set (repeated in turn if there are fewer). It's a round like any other -- choose/Earlier
    work -- and it is on his wall at the next poll, no simrig involved."""
    p = _need(db_path, pid)
    if not pieces:
        raise WallArtError("which piece? none was found")
    if not p.get("layout"):
        set_layout(db_path, p["id"], "single")
        p = get(db_path, p["id"])
    if len(pieces) == 1 and p["mode"] == "set":
        # one piece on a grid is split across the panels, as print-station did -- not a copy on each
        with closing(_conn(db_path)) as conn:
            _touch(conn, p["id"], mode="split")
        p = get(db_path, p["id"])
    panels = [-1] if p["mode"] in ("single", "split") else [t["i"] for t in p["layout"]["tiles"]]
    rnd = p["round"] + 1
    out = os.path.join(WORK_DIR, str(p["id"]))
    os.makedirs(out, exist_ok=True)
    with closing(_conn(db_path)) as conn:
        for n, panel in enumerate(panels):
            piece = pieces[n % len(pieces)]
            img = cv2.imread(piece["path"], cv2.IMREAD_COLOR)
            if img is None:
                raise WallArtError(f"couldn't read {piece.get('title') or piece['path']}")
            s = 2400 / max(img.shape[:2])
            if s < 1:
                img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            cur = conn.execute("INSERT INTO wall_renders (project_id, round, panel, prompt, status, width, height, created_at) "
                               "VALUES (?, ?, ?, ?, 'done', ?, ?, ?)",
                               (p["id"], rnd, panel, f"his art: {piece.get('title') or os.path.basename(piece['path'])}",
                                img.shape[1], img.shape[0], _now()))
            file = os.path.join(out, f"art_{cur.lastrowid}.jpg")
            cv2.imwrite(file, img, [cv2.IMWRITE_JPEG_QUALITY, 92])
            conn.execute("UPDATE wall_renders SET file = ? WHERE id = ?", (file, cur.lastrowid))
        _touch(conn, p["id"], round=rnd, status="designing")
    return state(db_path, p["id"])


def render_blocker(db_path: str) -> str | None:
    """Why nothing can render right now (simrig reserved, or its image server not answering), else None."""
    from .gpu_bridge import simrig_reserved
    if simrig_reserved(db_path):
        return "simrig is reserved right now (racing/gaming), so renders would just wait -- tell him, or ask him to free it"
    from .. import config
    from .comfy_client import ComfyClient
    host = getattr(config.load_config(), "comfy_host", None)
    if host and not ComfyClient(host, timeout=10).reachable():
        return ("simrig's image server (ComfyUI) isn't responding, so nothing can render -- it needs restarting on simrig "
                "(tell him plainly; don't promise a picture)")
    return None


def sync(db_path: str, bridge=None) -> int:
    """Pick up finished renders from the GPU bridge. Called on every state() poll (cheap: DB reads)."""
    with closing(_conn(db_path)) as conn:
        waiting = conn.execute("SELECT * FROM wall_renders WHERE status = 'rendering'").fetchall()
        if not waiting:
            return 0
        bridge = bridge or _bridge(db_path)
        done = 0
        for r in waiting:
            job = bridge.job(r["job_id"]) if r["job_id"] else None
            if job is None:
                continue
            if job.get("status") == "done":
                files = json.loads(job.get("result") or "{}").get("files", [])
                if files:
                    conn.execute("UPDATE wall_renders SET status = 'done', file = ? WHERE id = ?", (files[0], r["id"]))
                    conn.execute("UPDATE wall_projects SET version = version + 1 WHERE id = ?", (r["project_id"],))
                    done += 1
            elif job.get("status") in ("failed", "cancelled", "error"):
                conn.execute("UPDATE wall_renders SET status = 'failed', error = ? WHERE id = ?",
                             ((job.get("error") or job.get("status"))[:300], r["id"]))
                conn.execute("UPDATE wall_projects SET version = version + 1 WHERE id = ?", (r["project_id"],))
        conn.commit()
    return done


def renders(db_path: str, pid: int, round_: int | None = None) -> list[dict]:
    with closing(_conn(db_path)) as conn:
        q = "SELECT * FROM wall_renders WHERE project_id = ?" + (" AND round = ?" if round_ else "") + " ORDER BY round, panel, id"
        return [dict(r) for r in conn.execute(q, (pid, round_) if round_ else (pid,))]


def choose(db_path: str, pid: int | None, round_: int | None = None, render_ids: list[int] | None = None) -> dict:
    """The keepers: a whole round ('go back to the second one'), or particular renders (one per panel)."""
    p = _need(db_path, pid)
    with closing(_conn(db_path)) as conn:
        if round_:
            ids = [r["id"] for r in conn.execute("SELECT id FROM wall_renders WHERE project_id = ? AND round = ? AND status = 'done'",
                                                 (p["id"], round_))]
        else:
            ids = list(render_ids or [])
        if not ids:
            raise WallArtError("nothing to choose -- that round has no finished renders")
        rows = [conn.execute("SELECT * FROM wall_renders WHERE id = ? AND project_id = ?", (i, p["id"])).fetchone() for i in ids]
        if any(r is None or r["status"] != "done" for r in rows):
            raise WallArtError("only finished renders of this project can be chosen")
        for r in rows:
            conn.execute("UPDATE wall_renders SET chosen = 0 WHERE project_id = ? AND panel = ?", (p["id"], r["panel"]))
            conn.execute("UPDATE wall_renders SET chosen = 1 WHERE id = ?", (r["id"],))
        _touch(conn, p["id"])
    return showing(db_path, p["id"])


def showing(db_path: str, pid: int) -> dict:
    """What's on each panel now: the chosen render for it, else the newest finished one."""
    p = get(db_path, pid)
    rs = [r for r in renders(db_path, pid) if r["status"] == "done"]
    def pick(panel):
        mine = [r for r in rs if r["panel"] == panel]
        chosen = [r for r in mine if r["chosen"]]
        return (chosen or mine or [None])[-1]
    out = {}
    if p["mode"] in ("single", "split"):
        r = pick(-1)
        if r:
            out[-1] = r
    else:
        for t in (p["layout"] or {}).get("tiles", []):
            r = pick(t["i"])
            if r:
                out[t["i"]] = r
    return out


def _cover_uv(img_w: int, img_h: int, lay: dict, t: dict) -> list[float]:
    """Where panel t sits in a picture cover-fitted over the whole layout: [u0, v0, u1, v1] (v from the top)."""
    W, H = lay["width_in"], lay["height_in"]
    s = max(W / img_w, H / img_h)                       # inches per pixel after cover fit
    vw, vh = img_w * s, img_h * s
    ox, oy = (vw - W) / 2, (vh - H) / 2
    return [round((ox + t["x"]) / vw, 5), round((oy + t["y"]) / vh, 5),
            round((ox + t["x"] + t["w"]) / vw, 5), round((oy + t["y"] + t["h"]) / vh, 5)]


def state(db_path: str, pid: int | None = None) -> dict:
    """Everything the headset draws: the wall, the panels (inches from the layout's top-left) and the
    picture on each, as an image URL plus the part of it that panel shows."""
    sync(db_path)
    p = get(db_path, pid)
    if p is None:
        return {"project": None}
    lay = p.get("layout")
    panels = []
    shown = showing(db_path, p["id"]) if lay else {}
    latest = renders(db_path, p["id"], p["round"]) if p["round"] else []
    rendering = any(r["status"] == "rendering" for r in latest)
    failed = [r for r in latest if r["status"] == "failed"]
    for t in (lay or {}).get("tiles", []):
        r = shown.get(-1) if p["mode"] in ("single", "split") else shown.get(t["i"])
        panel = {**t}
        if r:
            panel["image"] = f"/api/headset/wall/image/{r['id']}.jpg"
            panel["render"] = r["id"]
            panel["uv"] = _cover_uv(r["width"], r["height"], lay, t) if p["mode"] == "split" else _cover_uv(
                r["width"], r["height"], {"width_in": t["w"], "height_in": t["h"]}, {"x": 0, "y": 0, "w": t["w"], "h": t["h"]})
        panels.append(panel)
    q = None
    if lay:
        try:
            q = tiled_prints.quote(_layout_obj(lay), tiled_prints.in_house_sizes(db_path))
        except ValueError:
            q = None
    return {"project": {k: p[k] for k in ("id", "title", "client", "purpose", "status", "mode", "finish", "round", "version")},
            "wall_in": [p.get("wall_w_in"), p.get("wall_h_in")], "layout": {k: lay[k] for k in ("name", "width_in", "height_in")} if lay else None,
            "panels": panels, "rendering": rendering, "standoff_in": STANDOFF_IN,
            "last_round": {"round": p["round"], "rendering": rendering, "failed": len(failed),
                           "error": failed[0]["error"] if failed else None,
                           "done": sum(1 for r in latest if r["status"] == "done")} if p["round"] else None,
            "wall_drawn": bool(p.get("wall_w_in")),
            "price": f"${q['sell_cents'] / 100:,.0f}" if q else None, "brief": p["brief"]}


def image_file(db_path: str, render_id: int) -> str | None:
    with closing(_conn(db_path)) as conn:
        r = conn.execute("SELECT file FROM wall_renders WHERE id = ? AND status = 'done'", (render_id,)).fetchone()
    return r["file"] if r and r["file"] and os.path.exists(r["file"]) else None


def web_image(db_path: str, render_id: int) -> bytes | None:
    """A headset-sized JPEG (long side 2048) of a render."""
    path = image_file(db_path, render_id)
    if path is None:
        return None
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    if img is None:
        return None
    s = min(1.0, 2048 / max(img.shape[:2]))
    if s < 1:
        img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return buf.tobytes() if ok else None


# --- print files ----------------------------------------------------------------------------------

def _upscale(src: str, comfy_host: str) -> np.ndarray:
    """RealESRGAN x4 on simrig's ComfyUI (refuses while simrig is reserved for him)."""
    from .comfy_client import ComfyClient
    client = ComfyClient(comfy_host, timeout=900)
    name = client.upload_image(src)
    wf = {"1": {"class_type": "LoadImage", "inputs": {"image": name}},
          "2": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": "RealESRGAN_x4plus.pth"}},
          "3": {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]}},
          "4": {"class_type": "SaveImage", "inputs": {"filename_prefix": "wallart_up", "images": ["3", 0]}}}
    items = client.generate(wf)
    if not items:
        raise WallArtError("the upscaler returned nothing")
    data = np.frombuffer(client.download(items[0]), np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise WallArtError("couldn't read the upscaled picture")
    return img


def finalize(db_path: str, pid: int | None = None, comfy_host: str | None = None) -> dict:
    """Print-ready files: each panel at PRINT_PPI from the chosen (or latest) pictures, plus the quote."""
    from .gpu_bridge import simrig_reserved
    p = _need(db_path, pid)
    lay = p.get("layout")
    shown = showing(db_path, p["id"]) if lay else {}
    if not lay or not shown:
        raise WallArtError("nothing to print yet -- render the piece first")
    if p["mode"] != "set" and -1 not in shown or p["mode"] == "set" and len(shown) < len(lay["tiles"]):
        raise WallArtError("not every panel has a picture yet")
    if simrig_reserved(db_path):
        raise WallArtError("simrig is reserved right now -- the print files need its upscaler; try when it's free")
    if comfy_host is None:
        from .. import config
        cfg = config.load_config()
        comfy_host = getattr(cfg, "comfy_host", None) or "http://192.168.0.139:8188"
    out_dir = os.path.join(WORK_DIR, f"{p['id']}", f"round{p['round']}-print")
    os.makedirs(out_dir, exist_ok=True)
    files = []
    ups: dict[int, np.ndarray] = {}
    for t in lay["tiles"]:
        r = shown[-1] if p["mode"] != "set" else shown[t["i"]]
        if r["id"] not in ups:
            ups[r["id"]] = _upscale(r["file"], comfy_host)
        big = ups[r["id"]]
        u0, v0, u1, v1 = _cover_uv(big.shape[1], big.shape[0], lay, t) if p["mode"] == "split" else _cover_uv(
            big.shape[1], big.shape[0], {"width_in": t["w"], "height_in": t["h"]}, {"x": 0, "y": 0, "w": t["w"], "h": t["h"]})
        H, W = big.shape[:2]
        crop = big[max(0, int(v0 * H)):int(v1 * H), max(0, int(u0 * W)):int(u1 * W)]
        target = (int(t["w"] * PRINT_PPI), int(t["h"] * PRINT_PPI))
        art = cv2.resize(crop, target, interpolation=cv2.INTER_LANCZOS4 if target[0] > crop.shape[1] else cv2.INTER_AREA)
        path = os.path.join(out_dir, f"panel{t['i'] + 1}-{t['size']}{'-landscape' if t['w'] > t['h'] else ''}.png")
        cv2.imwrite(path, art)
        files.append({"panel": t["i"] + 1, "size": t["size"], "px": list(target), "file": path,
                      "native_ppi": round(min(crop.shape[1] / t["w"], crop.shape[0] / t["h"]))})
    q = tiled_prints.quote(_layout_obj(lay), tiled_prints.in_house_sizes(db_path))
    with closing(_conn(db_path)) as conn:
        _touch(conn, p["id"], status="final")
    return {"files": files, "folder": out_dir, "quote": q, "finish": p["finish"]}
