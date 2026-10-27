"""Room mockups of his metal art -- print-station's wall-art mockup tool, rebuilt for Jarvis.

Jack, 2026-10-27: "we made a really good tool for making mockups from my digital art... I
was able to choose a piece and put it on a wall. I could resize it, I could also make it
into a grid and choose how many rows and columns. We need this... in the web UI [choosing]
from the rooms we've created. This way I can start to teach Jarvis how to make mockups."

print-station's version (src/web/wall-art-mockup.html in talk2dug/CustomVinylRetail) put
CSS-transformed <img>s over an uploaded room photo, split art server-side into cols x rows
tiles, and exported a canvas. Here:

- the art is his design catalogue (design_assets), the rooms are the ones Jarvis already has
  tagged with a wall spot (promo_rooms -- Leonardo + simrig-generated);
- a placement is the layout (rows x cols of one standard metal size, gap) and the FOUR
  CORNERS of the whole piece in the room photo's pixels. The page draws exactly that quad
  (CSS matrix3d) and render() warps the flat piece onto exactly that quad, so what he saved
  is what the picture shows -- the old tool's rotateX/skew sliders had no such guarantee;
- every mockup he saves is a lesson: suggest() places a new piece the way he has placed
  pieces before in that kind of room (size against the room, where in the wall spot), and
  his good/bad verdicts decide which of his past placements count.
"""
import json
import logging
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import cv2
import numpy as np

from . import design_assets, promo_video, tiled_prints
from .tiled_prints import METAL_SIZES

logger = logging.getLogger(__name__)

WORK_DIR = r"D:\Jarvis Generated\mockups"
MAX_SIDE = 2400                     # longest side of a saved mockup
SHEEN_PEAK = 0.2                    # the white diagonal sheen print-station's metal preview had

TABLE = """
CREATE TABLE IF NOT EXISTS mockups (
    id INTEGER PRIMARY KEY AUTOINCREMENT, art_id INTEGER, art_path TEXT NOT NULL, room_path TEXT NOT NULL,
    room_type TEXT, rows INTEGER NOT NULL, cols INTEGER NOT NULL, size TEXT NOT NULL, landscape INTEGER NOT NULL,
    gap_in REAL NOT NULL, quad TEXT NOT NULL, file TEXT, source TEXT NOT NULL DEFAULT 'web',
    verdict TEXT, note TEXT, created_at TEXT NOT NULL);
"""


class MockupError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(TABLE)
    return conn


# --- what he picks from ---------------------------------------------------------------------

def _size_of(path: str) -> tuple[int, int] | None:
    from PIL import Image
    try:
        with Image.open(path) as im:
            return im.size
    except OSError:
        return None


def rooms(db_path: str, room_type: str | None = None) -> list[dict]:
    """Every room photo with a wall spot, best first. id is the promo_rooms rowid."""
    with closing(_conn(db_path)) as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT rowid AS id, path, room_type, style, quality, slot, slot_source FROM promo_rooms "
            "WHERE error IS NULL AND room_type IS NOT NULL AND room_type != 'not-a-room'"
            + (" AND room_type = ?" if room_type else "") + " ORDER BY quality DESC, rowid",
            (room_type,) if room_type else ())]
    out = []
    for r in rows:
        if not os.path.exists(r["path"]):
            continue
        r["slot"] = json.loads(r["slot"]) if r["slot"] else None
        r["name"] = os.path.splitext(os.path.basename(r["path"]))[0].replace("-", " ")[:80]
        out.append(r)
    return out


def room(db_path: str, room_id: int) -> dict:
    with closing(_conn(db_path)) as conn:
        r = conn.execute("SELECT rowid AS id, path, room_type, style, quality, slot, slot_source FROM promo_rooms "
                         "WHERE rowid = ?", (int(room_id),)).fetchone()
    if r is None or not os.path.exists(r["path"]):
        raise MockupError(f"no room {room_id}")
    r = dict(r)
    r["slot"] = json.loads(r["slot"]) if r["slot"] else None
    r["width"], r["height"] = _size_of(r["path"]) or (0, 0)
    return r


def art(db_path: str, owner_id: int, search: str | None = None, limit: int = 200) -> list[dict]:
    """His art to pick from (the design catalogue, minus what he retired), newest first."""
    rows = [r for r in design_assets.catalogue(db_path, owner_id, status=None, limit=100000)
            if r.get("status") != "retired" and r.get("path") and os.path.exists(r["path"])]
    if search:
        words = search.lower().split()
        rows = [r for r in rows if all(w in f"{r.get('title') or ''} {r.get('note') or ''}".lower() for w in words)]
    return [{k: r.get(k) for k in ("id", "title", "width", "height", "source", "orientation")} for r in rows[:limit]]


def art_piece(db_path: str, owner_id: int, art_id: int) -> dict:
    a = design_assets.get(db_path, owner_id, int(art_id))
    if not a or not a.get("path") or not os.path.exists(a["path"]):
        raise MockupError(f"no art {art_id}")
    return a


def find_art(db_path: str, owner_id: int, ref) -> dict:
    """An id, or words from the title."""
    if str(ref).strip().isdigit():
        return art_piece(db_path, owner_id, int(ref))
    hits = art(db_path, owner_id, str(ref), limit=1)
    if not hits:
        raise MockupError(f"no art matching {ref!r}")
    return art_piece(db_path, owner_id, hits[0]["id"])


# --- the layout and where it hangs -------------------------------------------------------------

def layout(rows: int = 1, cols: int = 1, size: str = "16x20", gap_in: float = 1.5, landscape: bool = False) -> dict:
    rows, cols = int(rows), int(cols)
    if not (1 <= rows <= 8 and 1 <= cols <= 8):
        raise MockupError("rows and columns go from 1 to 8")
    key = "x".join(f"{v:g}" for v in sorted(float(x) for x in str(size).lower().replace(" ", "").split("x")))
    if key not in METAL_SIZES:
        raise MockupError(f"{size} isn't a metal size -- {', '.join(METAL_SIZES)}")
    lay = tiled_prints.grid(rows, cols, key, float(gap_in), landscape=bool(landscape))
    return {"rows": rows, "cols": cols, "size": key, "landscape": bool(landscape), "gap_in": float(gap_in),
            "width_in": lay.width, "height_in": lay.height, "name": lay.name,
            "tiles": [{"x": t.x, "y": t.y, "w": t.w, "h": t.h} for t in lay.tiles]}


def _rect_quad(cx: float, cy: float, w: float, h: float) -> list[list[float]]:
    return [[cx - w / 2, cy - h / 2], [cx + w / 2, cy - h / 2], [cx + w / 2, cy + h / 2], [cx - w / 2, cy + h / 2]]


def learned(db_path: str, room_type: str | None = None) -> dict | None:
    """How he places pieces, from the mockups he's kept: the piece's height as a share of the
    room photo's, and its centre as a share of the photo. A type with none of his yet falls back
    to all of them."""
    with closing(_conn(db_path)) as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT m.quad, m.room_type, m.room_path FROM mockups m WHERE m.source != 'jarvis' "
            "AND COALESCE(m.verdict, 'good') = 'good'")]
    typed = [r for r in rows if room_type and r["room_type"] == room_type]
    picks = typed or rows
    if not picks:
        return None
    hs, cxs, cys = [], [], []
    for r in picks:
        size = _size_of(r["room_path"])
        if not size:
            continue
        q = np.array(json.loads(r["quad"]), float)
        hs.append((np.linalg.norm(q[3] - q[0]) + np.linalg.norm(q[2] - q[1])) / 2 / size[1])
        cxs.append(q[:, 0].mean() / size[0])
        cys.append(q[:, 1].mean() / size[1])
    if not hs:
        return None
    return {"height": float(np.median(hs)), "cx": float(np.median(cxs)), "cy": float(np.median(cys)),
            "from": len(hs), "same_room_type": bool(typed)}


def suggest(db_path: str, room_row: dict, lay: dict) -> dict:
    """Where a piece first goes in a room: the way he's placed pieces before in that kind of room,
    kept inside the room's wall spot; with no lessons yet, centred in the wall spot at 75 %."""
    W, H = room_row["width"], room_row["height"]
    aspect = lay["width_in"] / lay["height_in"]
    slot = room_row.get("slot") or [W * 0.3, H * 0.2, W * 0.4, H * 0.35]
    sx, sy, sw, sh = slot
    lesson = learned(db_path, room_row.get("room_type"))
    if lesson:
        h = lesson["height"] * H
        cx, cy = lesson["cx"] * W, lesson["cy"] * H
        # it still has to be on the wall: pull it into the spot, never bigger than it
        h = min(h, sh, sw / aspect)
        cx = min(max(cx, sx + h * aspect / 2), sx + sw - h * aspect / 2)
        cy = min(max(cy, sy + h / 2), sy + sh - h / 2)
        how = f"placed the way you've placed {lesson['from']} before"
    else:
        h = min(sh * 0.75, sw * 0.75 / aspect)
        cx, cy = sx + sw / 2, sy + sh / 2
        how = "centred in the room's wall spot (no saved mockups to learn from yet)"
    return {"quad": [[round(x, 1), round(y, 1)] for x, y in _rect_quad(cx, cy, h * aspect, h)], "how": how}


# --- the picture ----------------------------------------------------------------------------------

def _flat(art_img: np.ndarray, lay: dict, px_per_in: float) -> np.ndarray:
    """The piece face-on, BGRA: metal-graded panels with edge light and the diagonal sheen, gaps clear."""
    L = tiled_prints.grid(lay["rows"], lay["cols"], lay["size"], lay["gap_in"], landscape=lay["landscape"])
    flat = tiled_prints.render(art_img, L, px_per_in=px_per_in)
    h, w = flat.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    diag = (xx / w + yy / h) / 2
    alpha = flat[..., 3].astype(np.float32) / 255
    sheen = SHEEN_PEAK * np.clip(1 - np.abs(diag - 0.5) * 2, 0, 1) * alpha
    flat[..., :3] = np.clip(promo_video._overlay_white(flat[..., :3], sheen), 0, 255).astype(np.uint8)   # noqa: SLF001
    return flat


def render(room_path: str, art_path: str, lay: dict, quad: list, slot: list | None = None,
           slot_source: str | None = None) -> np.ndarray:
    """The room with the piece hung on exactly `quad` (TL, TR, BR, BL in the photo's pixels)."""
    room_img = cv2.imread(room_path)
    art_img = cv2.imread(art_path)
    if room_img is None or art_img is None:
        raise MockupError("couldn't read the room or the art")
    if slot and slot_source == "panel":
        # The exact blank panel a simrig room was generated with is painted out, as in the reels. Not a
        # 'vision' spot: painting out a panel the tagger only guessed at smeared the room (2026-10-27).
        room_img, _ = promo_video.hang(room_img, promo_video.Box(*[int(v) for v in slot]), 1.0)
    q = np.array(quad, np.float32).reshape(4, 2)
    side = max(np.linalg.norm(q[1] - q[0]), np.linalg.norm(q[3] - q[0]))
    ppi = float(np.clip(side * 1.5 / max(lay["width_in"], lay["height_in"]), 4, 60))
    flat = _flat(art_img, lay, ppi)
    fh, fw = flat.shape[:2]
    M = cv2.getPerspectiveTransform(np.float32([[0, 0], [fw, 0], [fw, fh], [0, fh]]), q)
    H, W = room_img.shape[:2]
    warped = cv2.warpPerspective(flat, M, (W, H), flags=cv2.INTER_AREA, borderMode=cv2.BORDER_CONSTANT)
    alpha = warped[..., 3].astype(np.float32) / 255
    # a soft shadow down and to the right: it hangs an inch off the wall
    off = max(2, int(side * 0.012))
    shadow = np.zeros_like(alpha)
    shadow[off:, off:] = alpha[:-off, :-off] * 0.45
    shadow = cv2.GaussianBlur(shadow, (0, 0), max(2, side * 0.015))
    out = room_img.astype(np.float32) * (1 - shadow[..., None])
    out = out * (1 - alpha[..., None]) + warped[..., :3].astype(np.float32) * alpha[..., None]
    out = np.clip(out, 0, 255).astype(np.uint8)
    s = MAX_SIDE / max(W, H)
    if s < 1:
        out = cv2.resize(out, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    return out


# --- saved mockups (his lessons) ---------------------------------------------------------------

def save(db_path: str, owner_id: int, art_id: int, room_id: int, lay: dict, quad: list,
         source: str = "web", note: str | None = None) -> dict:
    a = art_piece(db_path, owner_id, art_id)
    r = room(db_path, room_id)
    if len(quad) != 4 or any(len(p) != 2 for p in quad):
        raise MockupError("a placement is four corners")
    img = render(r["path"], a["path"], lay, quad, r.get("slot"), r.get("slot_source"))
    with closing(_conn(db_path)) as conn:
        cur = conn.execute(
            "INSERT INTO mockups (art_id, art_path, room_path, room_type, rows, cols, size, landscape, gap_in, quad, "
            "source, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (a["id"], a["path"], r["path"], r.get("room_type"), lay["rows"], lay["cols"], lay["size"],
             int(lay["landscape"]), lay["gap_in"], json.dumps(quad), source, note, _now()))
        mid = cur.lastrowid
        os.makedirs(WORK_DIR, exist_ok=True)
        path = os.path.join(WORK_DIR, f"mockup_{mid}.jpg")
        cv2.imwrite(path, img, [cv2.IMWRITE_JPEG_QUALITY, 90])
        conn.execute("UPDATE mockups SET file = ? WHERE id = ?", (path, mid))
        conn.commit()
    return get(db_path, mid)


def get(db_path: str, mid: int) -> dict | None:
    with closing(_conn(db_path)) as conn:
        r = conn.execute("SELECT * FROM mockups WHERE id = ?", (int(mid),)).fetchone()
    if r is None:
        return None
    r = dict(r)
    r["quad"] = json.loads(r["quad"])
    return r


def listing(db_path: str, limit: int = 60) -> list[dict]:
    with closing(_conn(db_path)) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM mockups ORDER BY id DESC LIMIT ?", (int(limit),))]
    for r in rows:
        r["quad"] = json.loads(r["quad"])
    return rows


def set_verdict(db_path: str, mid: int, verdict: str | None, note: str | None = None) -> dict:
    """good = place like this again; bad = never learn from this one."""
    if verdict not in ("good", "bad", None):
        raise MockupError("verdict is good or bad")
    with closing(_conn(db_path)) as conn:
        conn.execute("UPDATE mockups SET verdict = ?, note = COALESCE(?, note) WHERE id = ?", (verdict, note, int(mid)))
        conn.commit()
    m = get(db_path, mid)
    if m is None:
        raise MockupError(f"no mockup {mid}")
    return m


def delete(db_path: str, mid: int) -> None:
    m = get(db_path, mid)
    if m is None:
        raise MockupError(f"no mockup {mid}")
    with closing(_conn(db_path)) as conn:
        conn.execute("DELETE FROM mockups WHERE id = ?", (int(mid),))
        conn.commit()
    if m.get("file") and os.path.exists(m["file"]):
        os.remove(m["file"])


def make(db_path: str, owner_id: int, art_ref, room_ref=None, rows: int = 1, cols: int = 1,
         size: str | None = None, gap_in: float = 1.5, landscape: bool | None = None) -> dict:
    """Jarvis makes one himself: the room he's told (an id or a room type), else the best room for the
    art's theme; placed the way Jack has placed pieces before (suggest)."""
    a = find_art(db_path, owner_id, art_ref)
    if landscape is None:
        landscape = (a.get("width") or 1) > (a.get("height") or 1) and rows * cols == 1
    lay = layout(rows, cols, size or ("24x36" if rows * cols == 1 else "12x12"), gap_in, landscape)
    if room_ref is not None and str(room_ref).strip().isdigit():
        r = room(db_path, int(room_ref))
    else:
        pool = rooms(db_path, str(room_ref) if room_ref else None)
        if not room_ref:
            from . import promo_catalog
            with closing(_conn(db_path)) as conn:
                t = conn.execute("SELECT theme FROM promo_art WHERE path = ?", (a["path"],)).fetchone()
            picks = promo_catalog.rooms_for(db_path, t["theme"], k=1) if t and t["theme"] else []
            pool = [x for x in pool if picks and x["path"] == picks[0]["path"]] or pool
        pool = [x for x in pool if x.get("slot")]
        if not pool:
            raise MockupError(f"no room{' of type ' + str(room_ref) if room_ref else ''} with a wall spot")
        r = room(db_path, pool[0]["id"])
    place = suggest(db_path, r, lay)
    m = save(db_path, owner_id, a["id"], r["id"], lay, place["quad"], source="jarvis",
             note=place["how"])
    return {**m, "how": place["how"]}


def jpeg(path: str, max_side: int | None = None) -> bytes:
    """A room or art file as JPEG, shrunk for the picker grids (cached beside the mockups)."""
    import hashlib
    key = hashlib.sha1(f"{path}|{os.path.getmtime(path)}|{max_side}".encode()).hexdigest()[:20]
    cache = os.path.join(WORK_DIR, "cache", f"{key}.jpg")
    if os.path.exists(cache):
        with open(cache, "rb") as f:
            return f.read()
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    if img is None:
        raise MockupError("couldn't read that picture")
    if max_side:
        s = max_side / max(img.shape[:2])
        if s < 1:
            img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 86])
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache, "wb") as f:
        f.write(buf.tobytes())
    return buf.tobytes()
