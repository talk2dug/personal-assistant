"""His own 3D files -- the STLs, 3MFs and OBJs he's collected and printed -- found by the brain and
shown on the headset's 3D viewer (ModelView.cs) beside the designs Jarvis makes (models3d.py).

Jack, 2026-10-11: "We already have a ton of 3D files and models we should make sure is accessible".
Most live in D:\\Side Hustle\\3D Models (the drive consolidation's 3D bucket: ~3,400 files, 26 GB);
more in E:\\Projects (cookie cutters, print mounts, medals) and on the Desktop.

The files are never moved or changed. The index (table model_files) holds paths; a preview GLB is
made the first time one is viewed, into <generated>/3d-models/cache, simplified if the model is huge
(the original stays the file to print). Not indexed: code projects (their .obj files are compiler
output and three.js examples), macOS "._" shadow files, Google Drive (G: streams -- reading a file
downloads it) and the copies on the NAS.
"""
import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import struct
import threading
import time
import zipfile
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import models3d

logger = logging.getLogger(__name__)

DEFAULT_ROOTS = [r"D:\Side Hustle\3D Models", r"E:\Projects", str(Path.home() / "Desktop")]
VIEWABLE = {".stl", ".3mf", ".obj", ".glb"}
# Listed so the brain can find them (CAD sources, slicer files), though the viewer can't open them.
LISTED = VIEWABLE | {".step", ".stp", ".f3d", ".scad", ".blend", ".fbx", ".ply", ".gltf", ".lys"}
SKIP_DIRS = {"node_modules", "_to_delete", "__MACOSX", "AppData", "site-packages", ".venv", "venv"}
# A folder holding one of these is a code project: its .obj files are compiler output, not models.
CODE_MARKERS = {"package.json", "CMakeLists.txt", "sdkconfig", "platformio.ini", "Cargo.toml", "pyproject.toml",
                "setup.py", "Makefile"}
STALE = 12 * 3600
LIBRARY_COLOR = (0.74, 0.77, 0.81)

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    root TEXT NOT NULL,
    folder TEXT NOT NULL,          -- its folder, relative to the root ('' at the top)
    name TEXT NOT NULL,            -- file name without the extension
    ext TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    mtime REAL NOT NULL,
    seen_at TEXT NOT NULL,
    size_mm TEXT,                  -- JSON [x, y, z], once previewed
    triangles INTEGER,
    viewed_at TEXT
);
CREATE TABLE IF NOT EXISTS model_groups (
    gid TEXT PRIMARY KEY,          -- hash of root + key
    root TEXT NOT NULL,
    key TEXT NOT NULL,             -- the project folder, relative to the root ('file:<name>' for a loose file)
    category TEXT NOT NULL,
    source TEXT NOT NULL,          -- 'words' | 'local model' | 'unsorted' | 'jack'
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_library_scans (
    root TEXT PRIMARY KEY,
    scanned_at REAL NOT NULL,
    files INTEGER NOT NULL
);
"""

_scan_lock = threading.Lock()


class LibraryError(ValueError):
    """Why a library model can't be shown; fit to say to Jack."""


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def roots(cfg) -> list[str]:
    return list(getattr(cfg, "model_library_paths", None) or DEFAULT_ROOTS)


# --- the index ----------------------------------------------------------------------------------

def _is_wavefront(path: str) -> bool:
    """A Wavefront .obj is text with vertex lines; a compiler's .obj is binary."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    return b"\0" not in head and re.search(rb"(?m)^\s*v\s", head) is not None


def _walk(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        if CODE_MARKERS & set(filenames) or any(f.endswith((".sln", ".vcxproj")) for f in filenames):
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if not d.startswith((".", "$")) and d not in SKIP_DIRS]
        for name in filenames:
            ext = os.path.splitext(name)[1].lower()
            if ext not in LISTED or name.startswith("._"):
                continue
            path = os.path.join(dirpath, name)
            if ext == ".obj" and not _is_wavefront(path):
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            yield path, ext, st.st_size, st.st_mtime


def scan(cfg, only: list[str] | None = None) -> dict:
    """Walk the library folders and bring the index up to date. Ids of unchanged files are kept."""
    counts = {}
    with _scan_lock, closing(_connect(cfg.db_path)) as conn:
        for root in only or roots(cfg):
            if not os.path.isdir(root):
                counts[root] = None
                continue
            started = time.monotonic()
            now = datetime.now(timezone.utc).isoformat()
            seen = 0
            for path, ext, size, mtime in _walk(root):
                folder = os.path.relpath(os.path.dirname(path), root)
                conn.execute(
                    """INSERT INTO model_files (path, root, folder, name, ext, bytes, mtime, seen_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(path) DO UPDATE SET
                           bytes = excluded.bytes, seen_at = excluded.seen_at, root = excluded.root,
                           size_mm = CASE WHEN model_files.mtime = excluded.mtime THEN model_files.size_mm END,
                           triangles = CASE WHEN model_files.mtime = excluded.mtime THEN model_files.triangles END,
                           mtime = excluded.mtime""",
                    (path, root, "" if folder == "." else folder, os.path.splitext(os.path.basename(path))[0], ext,
                     size, mtime, now))
                seen += 1
            conn.execute("DELETE FROM model_files WHERE root = ? AND seen_at < ?", (root, now))
            conn.execute("INSERT OR REPLACE INTO model_library_scans (root, scanned_at, files) VALUES (?, ?, ?)",
                         (root, time.time(), seen))
            conn.commit()
            counts[root] = seen
            logger.info("model library: %s -> %d files in %.1fs", root, seen, time.monotonic() - started)
    organize(cfg)
    return counts


def ensure_index(cfg) -> None:
    """Scan now if never scanned; refresh in the background when stale."""
    with closing(_connect(cfg.db_path)) as conn:
        scanned = {r["root"]: r["scanned_at"] for r in conn.execute("SELECT root, scanned_at FROM model_library_scans")}
    missing = [r for r in roots(cfg) if r not in scanned]
    if missing:
        scan(cfg, missing)
    stale = [r for r in roots(cfg) if r in scanned and time.time() - scanned[r] > STALE]
    if stale and not _scan_lock.locked():
        threading.Thread(target=scan, args=(cfg, stale), name="model-library-scan", daemon=True).start()


# --- finding ------------------------------------------------------------------------------------

_NOISE = {"the", "a", "an", "my", "of", "for", "and", "with", "file", "files", "model", "models", "stl", "3d",
          "print", "printed", "printable", "show", "me", "find", "that", "one", "some"}


def _title(row) -> str:
    folder = Path(row["folder"]).name if row["folder"] else ""
    name = row["name"]
    if folder and folder.lower() not in name.lower():
        return f"{folder} › {name}"
    return name


def _item(row) -> dict:
    return {"id": f"lib-{row['id']}", "name": _title(row), "file": os.path.basename(row["path"]),
            "folder": row["folder"], "type": row["ext"].lstrip("."), "mb": round(row["bytes"] / 1e6, 1),
            "viewable": row["ext"] in VIEWABLE, "path": row["path"],
            **({"size_mm": json.loads(row["size_mm"])} if row["size_mm"] else {})}


def find(cfg, query: str = "", limit: int = 20, viewable_only: bool = False) -> dict:
    """Search by words in the file and folder names. Every word must match; failing that, the
    files matching the most words."""
    ensure_index(cfg)
    words = [w for w in re.findall(r"[a-z0-9]+", (query or "").lower()) if w not in _NOISE and len(w) > 1]
    with closing(_connect(cfg.db_path)) as conn:
        total = conn.execute("SELECT COUNT(*) FROM model_files").fetchone()[0]
        if not words:
            return {"total": total, "results": [], "folders": folders(cfg, conn=conn)[:40]}
        cond = " OR ".join(["lower(folder || '/' || name) LIKE ?"] * len(words))
        rows = conn.execute(f"SELECT * FROM model_files WHERE {cond}", [f"%{w}%" for w in words]).fetchall()
    scored = []
    for r in rows:
        if viewable_only and r["ext"] not in VIEWABLE:
            continue
        name, folder = r["name"].lower(), r["folder"].lower()
        hits = sum(1 for w in words if w in name or w in folder)
        in_name = sum(1 for w in words if w in name)
        scored.append((hits, in_name, r["ext"] in VIEWABLE, -len(r["path"]), r))
    best = max((s[0] for s in scored), default=0)
    scored = [s for s in scored if s[0] == best] if best == len(words) else scored
    scored.sort(key=lambda s: s[:4], reverse=True)
    return {"total": total, "matched": len(scored), "all_words_matched": best == len(words),
            "results": [_item(s[4]) for s in scored[:max(1, min(limit, 60))]]}


PRINTABLE = (".stl", ".3mf", ".obj")


def printable_count(cfg) -> int:
    marks = ",".join("?" * len(PRINTABLE))
    with closing(_connect(cfg.db_path)) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM model_files WHERE lower(ext) IN ({marks})", PRINTABLE).fetchone()[0]


def folders(cfg, conn=None) -> list[dict]:
    """The top-level folders of the library, biggest first."""
    own = conn is None
    conn = conn or _connect(cfg.db_path)
    try:
        rows = conn.execute("SELECT root, folder, COUNT(*) AS n FROM model_files GROUP BY root, folder").fetchall()
    finally:
        if own:
            conn.close()
    tops: dict[tuple, int] = {}
    for r in rows:
        top = r["folder"].split(os.sep)[0] if r["folder"] else "(loose files)"
        tops[(r["root"], top)] = tops.get((r["root"], top), 0) + r["n"]
    return [{"root": k[0], "folder": k[1], "files": n} for k, n in sorted(tops.items(), key=lambda kv: -kv[1])]


def recent(cfg, limit: int = 30) -> list[dict]:
    """Library models he's looked at, newest first -- the viewer's shelf after his own designs."""
    with closing(_connect(cfg.db_path)) as conn:
        rows = conn.execute("SELECT * FROM model_files WHERE viewed_at IS NOT NULL ORDER BY viewed_at DESC LIMIT ?",
                            (limit,)).fetchall()
    return [_item(r) for r in rows]


def get(cfg, model_id: str) -> dict | None:
    m = re.fullmatch(r"lib-(\d+)", model_id or "")
    if not m:
        return None
    with closing(_connect(cfg.db_path)) as conn:
        row = conn.execute("SELECT * FROM model_files WHERE id = ?", (int(m.group(1)),)).fetchone()
    return _item(row) if row else None


# --- shelves: categories and groups -------------------------------------------------------------
# Jack, 2026-10-31: "organize them. By category and then grouped by related items. Like multi part
# pieces." A group is a project folder -- every part of a multi-part print lives in the one folder he
# downloaded -- and each group gets one category. Names decide most of them; the local model on
# simrig sorts the rest; whatever he moves himself stays where he put it.

CATEGORIES = ["Lamps & lighting", "Vases & planters", "Storage & organizers", "Desk & office", "Kitchen",
              "Characters & figures", "Toys & games", "Keychains & medals", "Holiday & decor",
              "Printer parts & tools", "Home & garden", "Other"]

# Folder names that say nothing about what's inside: the group is the folder below them.
_GENERIC_DIR = re.compile(r"^(stls?|stl[ _-]?files|3mf([ _-]?files)?|objs?|files?|prints?|parts|models?|archive|"
                          r"images|default|libraries|source)( ?\(\d+\))*$", re.I)

# First match wins, so the specific shelves come before the catch-alls. English, Spanish and
# Portuguese -- a lot of the collection came from Latin American designers.
_CATEGORY_WORDS = [
    ("Keychains & medals", r"keychain|key ?chain|llaver|chaveiro|medal|medalla"),
    ("Lamps & lighting", r"lamp|lampe|lámpara|lampara|luminaria|light|lantern|shade|lithophane|\bled\b|"
                         r"night ?light|candle|diffuser|vela"),
    ("Vases & planters", r"vase|vaso|planter|maceta|macetita|plant|\bpots?\b|flower ?pot|succulent|jarr[oó]n|"
                         r"florero|cachepot|robert|relaxito"),
    ("Kitchen", r"cookie|cutter|cortador|kitchen|cocina|spice|\bcups?\b|\bmugs?\b|taza|coaster|\bmate\b|bottle"),
    ("Storage & organizers", r"organi[sz]|drawer|storage|\bbox(es)?\b|\bbins?\b|tray|rack|shelf|gridfinity|"
                             r"multiboard|cubes?|dispenser|caddy|container|crate|caja|knoxhult|suporte|soporte|holder"),
    ("Desk & office", r"\bpen\b|pencil|desk|\bstand\b|phone ?stand|headphone|monitor|cable|lapiz|escritorio"),
    ("Characters & figures", r"figur|bust|statue|character|articulated|groot|yoda|mario|pok[eé]mon|dratini|"
                             r"weedle|ahsoka|star ?wars|avengers|batman|dragon|40k|warhammer|sororitas|nun |"
                             r"\bminis?\b|miniature|skull|alien|ghostbusters|stitch|robot|snoopy|flork|messi|"
                             r"simpsons|venom|mermaid|sirena|mask|emoji|kaido|elsa|minnie|disney|marvel"),
    ("Toys & games", r"dice|fidget|flexi|puzzle|\bgame|toy|spinner|lego|kit card|forklift|dynamech"),
    ("Holiday & decor", r"christmas|navidad|natal|halloween|ornament|xmas|easter|decor|wall ?art|\bsign|"
                        r"letters|dreamcatcher|frame|heart|coraz[oó]n"),
    ("Printer parts & tools", r"nozzle|mount|bracket|printer|prusa|bambu|spool|\btools?\b|clip|hook|hinge|"
                              r"adapter|enclosure|filament|calibra|fit test|broca|drill"),
    ("Home & garden", r"garden|sprinkler|bird|pajaro|turbine|door|bathroom|shoe"),
]
_CATEGORY_RX = [(c, re.compile(rx, re.I)) for c, rx in _CATEGORY_WORDS]
_LLM_BATCH = 40


def _group_key(folder: str, name: str) -> str:
    parts = [p for p in re.split(r"[\\/]", folder or "") if p]
    if not parts:
        return f"file:{name}"
    key = []
    for p in parts:
        key.append(p)
        if not _GENERIC_DIR.match(p):
            break
    return "/".join(key)


def _gid(root: str, key: str) -> str:
    return hashlib.sha1(f"{root}|{key}".encode("utf-8")).hexdigest()[:12]


def _group_title(key: str, names: list[str]) -> str:
    if key.startswith("file:"):
        return key[5:]
    parts = key.split("/")
    named = [p for p in parts if not _GENERIC_DIR.match(p)]
    title = named[-1] if named else (names[0] if names else parts[-1])
    title = re.sub(r"\s*-\s*files$|\s*-\s*\d{5,}$|_\d{6,}|@\w+$", "", title, flags=re.I)
    return re.sub(r"[_+]+", " ", title).strip() or parts[-1]


def _by_words(key: str, names: list[str]) -> str | None:
    text = " ".join([key, *names[:40]]).replace("_", " ").replace("+", " ")
    for cat, rx in _CATEGORY_RX:
        if rx.search(text):
            return cat
    return None


def _gather(conn) -> dict:
    """Every printable file, bucketed into its group: {gid: {root, key, rows}}."""
    marks = ",".join("?" * len(PRINTABLE))
    groups: dict[str, dict] = {}
    for r in conn.execute(f"SELECT * FROM model_files WHERE lower(ext) IN ({marks}) ORDER BY folder, name", PRINTABLE):
        key = _group_key(r["folder"], r["name"])
        g = groups.setdefault(_gid(r["root"], key), {"root": r["root"], "key": key, "rows": []})
        g["rows"].append(r)
    for g in groups.values():
        g["rows"] = _without_copies(g["rows"])
    return groups


_COPY = re.compile(r"^(.*?)(?: ?\(\d+\))+$")


def _without_copies(rows: list) -> list:
    """Drop a browser's re-download of a file already there -- 'base (2)' beside 'base', same folder,
    same size. Half the steampunk lamp's 350 'parts' were these; printing them all would print it twice."""
    have = {(r["folder"], r["name"], r["ext"], r["bytes"]) for r in rows}
    out = []
    for r in rows:
        m = _COPY.match(r["name"])
        if m and (r["folder"], m.group(1), r["ext"], r["bytes"]) in have:
            continue
        out.append(r)
    return out


_organize_lock = threading.Lock()


def organize(cfg) -> dict:
    """Give every group a category: by its names first, then (in the background) the local model
    for the ones names can't place. Never touches a group Jack moved himself."""
    with _organize_lock, closing(_connect(cfg.db_path)) as conn:
        groups = _gather(conn)
        known = {r["gid"]: r for r in conn.execute("SELECT gid, source, category FROM model_groups")}
        now = datetime.now(timezone.utc).isoformat()
        unsorted = 0
        for gid, g in groups.items():
            have = known.get(gid)
            if have and have["source"] in ("jack", "local model"):
                continue
            cat = _by_words(g["key"], [r["name"] for r in g["rows"]])
            source = "words" if cat else "unsorted"
            unsorted += not cat
            if have and have["category"] == (cat or "Other") and have["source"] == source:
                continue
            conn.execute("INSERT OR REPLACE INTO model_groups (gid, root, key, category, source, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (gid, g["root"], g["key"], cat or "Other", source, now))
        conn.executemany("DELETE FROM model_groups WHERE gid = ?", [(gid,) for gid in known if gid not in groups])
        conn.commit()
    if unsorted:
        threading.Thread(target=_sort_with_local_model, args=(cfg,), name="model-library-sort", daemon=True).start()
    return {"groups": len(groups), "unsorted": unsorted}


def _sort_with_local_model(cfg) -> None:
    """Ask simrig's warm local model to shelve what names couldn't. Skipped while simrig is lent out
    for a render (or racing); those groups stay in Other until the next scan tries again."""
    host = getattr(cfg, "local_llm_host", None)
    model = getattr(cfg, "local_llm_model", None)
    if not host or not model:
        return
    import httpx
    from . import gpu_bridge
    if gpu_bridge.simrig_reserved(cfg.db_path):
        return
    with closing(_connect(cfg.db_path)) as conn:
        pending = {r["gid"] for r in conn.execute("SELECT gid FROM model_groups WHERE source = 'unsorted'")}
        found = {gid: g for gid, g in _gather(conn).items() if gid in pending}
    batch_ids = list(found)
    shelves = [c for c in CATEGORIES if c != "Other"]
    for i in range(0, len(batch_ids), _LLM_BATCH):
        batch = batch_ids[i:i + _LLM_BATCH]
        listing = "\n".join(f'{n}. folder "{found[gid]["key"]}", files: '
                            f'{", ".join(r["name"] for r in found[gid]["rows"][:6])}'
                            for n, gid in enumerate(batch, 1))
        prompt = ("These are folders of 3D-printable files (names may be Spanish or Portuguese). Put each on one "
                  f"shelf from this list: {', '.join(shelves)}, Other. Use Other only when the names give no clue.\n"
                  f"{listing}\n\nAnswer JSON only: {{\"1\": \"<shelf>\", \"2\": \"<shelf>\", ...}}")
        try:
            res = httpx.post(f"{host.rstrip('/')}/api/chat", timeout=180, json={
                "model": model, "stream": False, "format": "json", "think": False,
                "options": {"temperature": 0}, "messages": [{"role": "user", "content": prompt}]})
            res.raise_for_status()
            answer = json.loads(res.json()["message"]["content"])
        except Exception as e:  # noqa: BLE001
            logger.warning("model library: local model couldn't sort %d groups: %s", len(batch), e)
            return
        now = datetime.now(timezone.utc).isoformat()
        with closing(_connect(cfg.db_path)) as conn:
            for n, gid in enumerate(batch, 1):
                cat = answer.get(str(n))
                if cat in CATEGORIES:
                    conn.execute("UPDATE model_groups SET category = ?, source = 'local model', updated_at = ? "
                                 "WHERE gid = ? AND source = 'unsorted'", (cat, now, gid))
            conn.commit()
        logger.info("model library: local model sorted %d groups", len(batch))


def _shelved(cfg) -> tuple[dict, dict]:
    """(groups, their model_groups rows), organizing first if nothing has been yet."""
    ensure_index(cfg)
    with closing(_connect(cfg.db_path)) as conn:
        empty = conn.execute("SELECT 1 FROM model_groups LIMIT 1").fetchone() is None
    if empty:
        organize(cfg)
    with closing(_connect(cfg.db_path)) as conn:
        cats = {r["gid"]: r for r in conn.execute("SELECT gid, category, source FROM model_groups")}
        return _gather(conn), cats


def shelves(cfg) -> list[dict]:
    """Each category with how many groups and files it holds, in CATEGORIES order."""
    found, cats = _shelved(cfg)
    tally = {c: {"category": c, "groups": 0, "files": 0} for c in CATEGORIES}
    for gid, g in found.items():
        cat = cats[gid]["category"] if gid in cats else "Other"
        t = tally.get(cat, tally["Other"])
        t["groups"] += 1
        t["files"] += len(g["rows"])
    return list(tally.values())


def _group_summary(gid: str, g: dict, cat) -> dict:
    rows = g["rows"]
    return {"id": f"grp-{gid}", "title": _group_title(g["key"], [r["name"] for r in rows]),
            "category": cat["category"] if cat else "Other", "sorted_by": cat["source"] if cat else "unsorted",
            "folder": g["key"], "root": g["root"], "parts": len(rows), "bytes": sum(r["bytes"] for r in rows),
            "newest": max(r["mtime"] for r in rows), "first": f"lib-{rows[0]['id']}"}


def groups(cfg, category: str = "", search: str = "", limit: int = 300, offset: int = 0) -> dict:
    """The groups on one shelf (or every shelf), newest first -- or, with search, the groups whose
    folder, file or shelf names hold all the words; failing that, the ones holding the most."""
    found, cats = _shelved(cfg)
    words = [w for w in re.findall(r"[a-z0-9]+", (search or "").lower()) if w not in _NOISE and len(w) > 1]
    scored = []
    for gid, g in found.items():
        shelf = cats[gid]["category"] if gid in cats else "Other"
        if category and shelf != category:
            continue
        hits = 0
        if words:
            text = " ".join([g["key"], shelf, *(r["name"] for r in g["rows"])]).lower()
            hits = sum(bool(re.search(rf"(?<![a-z]){re.escape(w)}", text)) for w in words)  # 'bin' isn't in 'cabinet'
            if not hits:
                continue
        scored.append((hits, sum(w in g["key"].lower() for w in words), _group_summary(gid, g, cats.get(gid))))
    if words and any(s[0] == len(words) for s in scored):
        scored = [s for s in scored if s[0] == len(words)]
    scored.sort(key=lambda s: (-s[0], -s[1], -s[2]["newest"]))
    out = [s[2] for s in scored]
    return {"total": len(out), "groups": out[offset:offset + limit]}


def group(cfg, group_id: str) -> dict | None:
    """One group with every part, labelled by its subfolder inside the project (variants, colours)."""
    gid = (group_id or "").removeprefix("grp-")
    with closing(_connect(cfg.db_path)) as conn:
        cat = conn.execute("SELECT * FROM model_groups WHERE gid = ?", (gid,)).fetchone()
        g = _gather(conn).get(gid)
    if not g:
        return None
    out = _group_summary(gid, g, cat)
    prefix = g["key"].replace("/", os.sep)
    out["files"] = [{**_item(r), "part": r["name"],
                     "variant": (r["folder"][len(prefix):] if r["folder"].startswith(prefix) else "")
                     .strip("\\/").replace(os.sep, " › ")} for r in g["rows"]]
    return out


def set_group_category(cfg, group_id: str, category: str) -> dict:
    """Jack moves a group to another shelf; it stays there through every rescan."""
    if category not in CATEGORIES:
        raise LibraryError(f"No shelf called {category!r}.")
    gid = (group_id or "").removeprefix("grp-")
    with closing(_connect(cfg.db_path)) as conn:
        n = conn.execute("UPDATE model_groups SET category = ?, source = 'jack', updated_at = ? WHERE gid = ?",
                         (category, datetime.now(timezone.utc).isoformat(), gid)).rowcount
        conn.commit()
    if not n:
        raise LibraryError("That group isn't in the library any more.")
    return {"id": f"grp-{gid}", "category": category}


# --- reading the formats ------------------------------------------------------------------------
# Everything comes out as an (n, 3, 3) array of triangles in a Z-up, millimetre frame -- the frame
# models3d.triangles_to_glb expects (STL and 3MF are already in it).

_3MF = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
_3MF_PATH = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}path"
_UNITS_MM = {"micron": 0.001, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4, "foot": 304.8, "meter": 1000.0}


def _matrix(text: str | None) -> np.ndarray:
    """A 3MF transform ('m00 m01 m02 m10 ... m32') as a 4x3 matrix: p' = [p 1] @ M."""
    if not text:
        return np.vstack([np.eye(3), np.zeros(3)])
    return np.array([float(x) for x in text.split()], dtype=np.float64).reshape(4, 3)


_MESH = re.compile(rb"<(?:\w+:)?mesh\b.*?</(?:\w+:)?mesh\s*>", re.S)
_OBJECT_OPEN = re.compile(rb"<(?:\w+:)?object\b[^>]*?\bid=\"([^\"]+)\"")
_VERTEX = re.compile(rb"<(?:\w+:)?vertex\s+x=\"([^\"]+)\"\s+y=\"([^\"]+)\"\s+z=\"([^\"]+)\"")
_TRIANGLE = re.compile(rb"<(?:\w+:)?triangle\s+v1=\"(\d+)\"\s+v2=\"(\d+)\"\s+v3=\"(\d+)\"")


def _unprefix(data: bytes) -> bytes:
    """Some slicers write namespace prefixes they never declare (not valid XML). Drop the prefixes
    from tags and attributes -- not from xmlns declarations -- so the parser can read the rest."""
    data = re.sub(rb"<(/?)[A-Za-z_][\w.-]*:", rb"<\1", data)
    return re.sub(rb"(\s)(?!xmlns)[A-Za-z_][\w.-]*:([A-Za-z_][\w.-]*=)", rb"\1\2", data)


def _attr(el, name: str):
    """A production-extension attribute (p:path), or the same attribute after _unprefix."""
    return el.get(_3MF_PATH) if el.get(_3MF_PATH) is not None else el.get(name)


def _parse_3mf_fast(data: bytes):
    """The meshes by regex, the numbers converted by numpy (a 12M-triangle lamp took 78 s element by
    element); the rest -- objects, components, build -- by parsing what's left with the meshes cut
    out. None when a mesh writes its attributes in an unusual order, so the careful parser takes over.
    (Profiled: np.fromstring and extra regex passes over the mesh were each slower than this.)"""
    import bisect
    opens = [(m.start(), m.group(1).decode()) for m in _OBJECT_OPEN.finditer(data)]
    starts = [p for p, _ in opens]
    meshes, kept, last = {}, [], 0
    for m in _MESH.finditer(data):
        owner = bisect.bisect_right(starts, m.start()) - 1
        if owner < 0:
            return None
        body = m.group(0)
        verts, tris = _VERTEX.findall(body), _TRIANGLE.findall(body)
        # Every vertex and triangle must have been read in x/y/z, v1/v2/v3 order.
        if len(verts) != body.count(b"vertex ") or len(tris) != body.count(b"triangle "):
            return None
        meshes[opens[owner][1]] = (
            np.array(verts, dtype="S32").astype(np.float64).reshape(-1, 3),
            np.array(tris, dtype="S12").astype(np.int64).reshape(-1, 3))
        kept.append(data[last:m.start()])
        last = m.end()
    kept.append(data[last:])
    stripped = b"".join(kept)
    try:
        skeleton = ET.fromstring(stripped)
    except ET.ParseError:
        skeleton = ET.fromstring(_unprefix(stripped))
    unit = skeleton.get("unit") or "millimeter"
    objects, build = {}, []
    for obj in skeleton.iter(_3MF + "object"):
        comps = [(c.get("objectid"), _attr(c, "path"), _matrix(c.get("transform")))
                 for c in obj.iter(_3MF + "component")]
        verts, tris = meshes.get(obj.get("id"), (np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)))
        objects[obj.get("id")] = (verts, tris, comps)
    for item in skeleton.iter(_3MF + "item"):
        build.append((item.get("objectid"), _attr(item, "path"), _matrix(item.get("transform"))))
    return objects, build, unit


def _parse_3mf_model(data: bytes):
    try:
        fast = _parse_3mf_fast(data)
    except (ET.ParseError, ValueError):
        fast = None
    if fast is not None:
        return fast
    try:
        return _parse_3mf_careful(data)
    except ET.ParseError:
        return _parse_3mf_careful(_unprefix(data))


def _parse_3mf_careful(data: bytes):
    """Element by element: slow on big meshes, but takes attributes in any order."""
    objects, build, unit = {}, [], "millimeter"
    current, verts, tris, comps = None, [], [], []
    for event, el in ET.iterparse(io.BytesIO(data), events=("start", "end")):
        tag = el.tag
        if event == "start":
            if tag == _3MF + "model":
                unit = el.get("unit") or "millimeter"
            elif tag == _3MF + "object":
                current, verts, tris, comps = el.get("id"), [], [], []
            continue
        if tag == _3MF + "vertex":
            verts.append((float(el.get("x")), float(el.get("y")), float(el.get("z"))))
            el.clear()
        elif tag == _3MF + "triangle":
            tris.append((int(el.get("v1")), int(el.get("v2")), int(el.get("v3"))))
            el.clear()
        elif tag == _3MF + "component":
            comps.append((el.get("objectid"), _attr(el, "path"), _matrix(el.get("transform"))))
        elif tag == _3MF + "object":
            objects[current] = (np.array(verts, dtype=np.float64).reshape(-1, 3),
                                np.array(tris, dtype=np.int64).reshape(-1, 3), comps)
            el.clear()
        elif tag == _3MF + "item":
            build.append((el.get("objectid"), _attr(el, "path"), _matrix(el.get("transform"))))
    return objects, build, unit


def read_3mf(data: bytes) -> np.ndarray:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise LibraryError("that 3MF file is damaged") from None
    names = {n.lower().lstrip("/"): n for n in z.namelist()}
    root = "3d/3dmodel.model"
    if "_rels/.rels" in names:
        m = re.search(rb'Target="([^"]+\.model)"', z.read(names["_rels/.rels"]), re.I)
        if m:
            root = m.group(1).decode().lower().lstrip("/")
    if root not in names:
        raise LibraryError("that 3MF file has no model in it")
    models: dict[str, tuple] = {}

    def model(path: str):
        key = path.lower().lstrip("/")
        if key not in models:
            if key not in names:
                raise LibraryError("that 3MF file refers to a part it doesn't contain")
            models[key] = _parse_3mf_model(z.read(names[key]))
        return models[key]

    out: list[np.ndarray] = []

    def place(path: str, object_id: str, m: np.ndarray, depth: int = 0):
        if depth > 16:
            return
        objects = model(path)[0]
        if object_id not in objects:
            return
        verts, tris, comps = objects[object_id]
        if len(tris):
            tris = tris[(tris >= 0).all(axis=1) & (tris < len(verts)).all(axis=1)]
            out.append(verts[tris] @ m[:3] + m[3])
        for child_id, child_path, cm in comps:
            # The child's transform first, then this one's.
            place(child_path or path, child_id, np.vstack([cm[:3] @ m[:3], cm[3] @ m[:3] + m[3]]), depth + 1)

    objects, build, unit = model(root)
    for object_id, path, m in build or [(oid, None, _matrix(None)) for oid in objects]:
        place(path or root, object_id, m)
    if not out:
        raise LibraryError("that 3MF file has no shapes in it")
    return (np.concatenate(out) * _UNITS_MM.get(unit, 1.0)).astype(np.float32)


def read_obj(data: bytes) -> np.ndarray:
    verts, faces = [], []
    for line in data.splitlines():
        if line[:2] == b"v ":
            p = line.split()
            verts.append((float(p[1]), float(p[2]), float(p[3])))
        elif line[:2] == b"f ":
            n = len(verts)
            idx = []
            for token in line.split()[1:]:
                i = int(token.split(b"/")[0])
                idx.append(i - 1 if i > 0 else n + i)
            for k in range(1, len(idx) - 1):
                faces.append((idx[0], idx[k], idx[k + 1]))
    v = np.array(verts, dtype=np.float32).reshape(-1, 3)
    f = np.array(faces, dtype=np.int64).reshape(-1, 3)
    f = f[(f >= 0).all(axis=1) & (f < len(v)).all(axis=1)]
    return v[f]


_COMPONENT = {5120: "b", 5121: "B", 5122: "h", 5123: "H", 5125: "I", 5126: "f"}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def read_glb(data: bytes) -> np.ndarray:
    """Triangles of a GLB's default scene, node transforms applied (textures aren't carried over).
    glTF is Y-up metres; out comes Z-up millimetres."""
    if data[:4] != b"glTF":
        raise LibraryError("that isn't a binary glTF file")
    length = struct.unpack_from("<I", data, 12)[0]
    gltf = json.loads(data[20:20 + length])
    offset = 20 + length
    binary = b""
    if offset + 8 <= len(data):
        blen = struct.unpack_from("<I", data, offset)[0]
        binary = data[offset + 8:offset + 8 + blen]
    if any(e in (gltf.get("extensionsRequired") or []) for e in ("KHR_draco_mesh_compression", "EXT_meshopt_compression")):
        raise LibraryError("that GLB is compressed (Draco/meshopt), which the viewer can't read yet")

    def accessor(i: int) -> np.ndarray:
        acc = gltf["accessors"][i]
        width, fmt = _WIDTH[acc["type"]], _COMPONENT[acc["componentType"]]
        count = acc["count"]
        if "bufferView" not in acc:
            return np.zeros((count, width))
        bv = gltf["bufferViews"][acc["bufferView"]]
        start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        item = struct.calcsize("<" + fmt) * width
        stride = bv.get("byteStride") or item
        dtype = np.dtype("<" + fmt)
        if stride == item:
            arr = np.frombuffer(binary, dtype=dtype, count=count * width, offset=start).reshape(count, width)
        else:
            rows = np.lib.stride_tricks.as_strided(np.frombuffer(binary, dtype=np.uint8, offset=start),
                                                   shape=(count, item), strides=(stride, 1))
            arr = np.frombuffer(rows.copy().tobytes(), dtype=dtype).reshape(count, width)
        return arr.astype(np.float64)

    def local(node: dict) -> np.ndarray:
        if "matrix" in node:
            return np.array(node["matrix"], dtype=np.float64).reshape(4, 4).T
        t = np.eye(4)
        x, y, z, w = node.get("rotation", [0, 0, 0, 1])
        r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                      [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                      [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
        t[:3, :3] = r * np.array(node.get("scale", [1, 1, 1]))
        t[:3, 3] = node.get("translation", [0, 0, 0])
        return t

    out: list[np.ndarray] = []

    def visit(i: int, parent: np.ndarray, depth: int = 0):
        if depth > 64:
            return
        node = gltf["nodes"][i]
        world = parent @ local(node)
        if "mesh" in node:
            for prim in gltf["meshes"][node["mesh"]].get("primitives", []):
                if prim.get("mode", 4) != 4 or "POSITION" not in prim.get("attributes", {}):
                    continue
                pos = accessor(prim["attributes"]["POSITION"])[:, :3]
                idx = accessor(prim["indices"]).astype(np.int64).ravel() if "indices" in prim else np.arange(len(pos))
                idx = idx[:len(idx) // 3 * 3].reshape(-1, 3)
                idx = idx[(idx < len(pos)).all(axis=1)]
                p = pos @ world[:3, :3].T + world[:3, 3]
                out.append(p[idx])
        for child in node.get("children", []):
            visit(child, world, depth + 1)

    scenes = gltf.get("scenes") or [{"nodes": list(range(len(gltf.get("nodes", []))))}]
    for i in scenes[gltf.get("scene", 0)].get("nodes", []):
        visit(i, np.eye(4))
    if not out:
        raise LibraryError("that GLB has no shapes in it")
    t = np.concatenate(out) * 1000.0
    return np.stack([t[..., 0], -t[..., 2], t[..., 1]], axis=-1).astype(np.float32)


READERS = {".stl": models3d.read_stl, ".3mf": read_3mf, ".obj": read_obj, ".glb": read_glb}
MAX_BYTES = 1_500_000_000


# --- previews -----------------------------------------------------------------------------------

def preview(cfg, model_id: str) -> tuple[Path, dict]:
    """The GLB the headset loads for a library file, made on first view. (path, info)."""
    m = re.fullmatch(r"lib-(\d+)", model_id or "")
    if not m:
        raise LibraryError("no such model")
    with closing(_connect(cfg.db_path)) as conn:
        row = conn.execute("SELECT * FROM model_files WHERE id = ?", (int(m.group(1)),)).fetchone()
    if row is None:
        raise LibraryError("no such model")
    if row["ext"] not in VIEWABLE:
        raise LibraryError(f"the viewer can't open .{row['ext'].lstrip('.')} files (STL, 3MF, OBJ and GLB only)")
    cache = models3d.library(cfg) / "cache"
    cache.mkdir(exist_ok=True)
    out = cache / f"lib-{row['id']}-{int(row['mtime'])}-{row['bytes']}.glb"
    info_path = out.with_suffix(".json")
    if not (out.exists() and info_path.exists()):
        if row["bytes"] > MAX_BYTES:
            raise LibraryError("that file is over 1.5 GB -- too big to preview")
        try:
            data = Path(row["path"]).read_bytes()
        except OSError:
            raise LibraryError("that file isn't there any more") from None
        started = time.monotonic()
        try:
            tris = READERS[row["ext"]](data)
        except LibraryError:
            raise
        except Exception as e:  # noqa: BLE001 -- a damaged file, in any of four formats
            raise LibraryError(f"that file wouldn't open ({type(e).__name__})") from None
        if len(tris) == 0:
            raise LibraryError("that file has no shapes in it")
        flat = tris.reshape(-1, 3)
        size = [round(float(x), 2) for x in flat.max(axis=0) - flat.min(axis=0)]
        shown, simplified = models3d.simplify(tris)
        out.write_bytes(models3d.triangles_to_glb(shown, LIBRARY_COLOR))
        info = {"size_mm": size, "triangles": int(len(tris)), "shown_triangles": int(len(shown)),
                "simplified": simplified, "seconds": round(time.monotonic() - started, 2)}
        info_path.write_text(json.dumps(info), encoding="utf-8")
        logger.info("model library preview lib-%s: %d triangles (%d shown) in %.1fs", row["id"], len(tris),
                    len(shown), info["seconds"])
    info = json.loads(info_path.read_text(encoding="utf-8"))
    with closing(_connect(cfg.db_path)) as conn:
        conn.execute("UPDATE model_files SET size_mm = ?, triangles = ?, viewed_at = ? WHERE id = ?",
                     (json.dumps(info["size_mm"]), info["triangles"], datetime.now(timezone.utc).isoformat(), row["id"]))
        conn.commit()
    return out, info
