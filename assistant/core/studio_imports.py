"""Proven designs brought into the Design Studio: STL / 3MF / STEP files (or zips of them) become
mesh parts on the bench that can be moved, cut, drilled and printed like anything designed there.

Jack, 2026-10-26, after the hexapod came out as floating sticks: start from designs that already
work (an SG90 12-servo hexapod is a solved problem) and adapt them -- add his battery tray, his
Pi Zero, change a mount -- instead of inventing every part from zero.

Where files come from:
  - a URL Jarvis can fetch itself: GitHub (a file, or a folder via the contents API), GitLab /
    Codeberg raw links, or any direct https link to a model file or zip;
  - an upload from the web bench (routes/studio.py /import) -- MakerWorld, Printables and
    Thingiverse all need a login to download, so for those he grabs the zip and drops it in.

The files are untrusted data: parsed here as numbers only (STL/3MF are plain triangle lists; STEP is
handed to OpenCascade in the CAD worker, which reads geometry and runs nothing). Zips are read in
memory with size caps and no paths written from inside them. Each file becomes an asset in
generated/studio/imports/<id>.npz (+ .json with its source and licence) -- the design document only
stores the asset id, so the bench rebuilds from the cache.
"""
import io
import json
import logging
import re
import struct
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import httpx
import numpy as np
from manifold3d import Manifold

from . import studio_code

logger = logging.getLogger(__name__)

MODEL_EXT = (".stl", ".3mf", ".step", ".stp")
MAX_DOWNLOAD = 150 * 1024 * 1024      # one download (a zip of a whole robot is ~20-80 MB)
MAX_FILE = 120 * 1024 * 1024          # one model file, after unzipping
MAX_FILES = 60                        # model files taken from one import
MAX_TRIS = 2_000_000

_root: Path | None = None
_geom: dict[str, tuple[Manifold, list[float]]] = {}


class StudioImportError(ValueError):
    pass


def configure(root: Path) -> None:
    global _root
    _root = Path(root) / "imports"
    _root.mkdir(parents=True, exist_ok=True)


def _dir() -> Path:
    if _root is None:
        raise StudioImportError("the studio isn't configured yet")
    return _root


# ---- parsing (numbers only) --------------------------------------------------------------------

def parse_stl(data: bytes) -> tuple[np.ndarray, np.ndarray]:
    """(verts, tris) from a binary or ASCII STL."""
    if len(data) >= 84:
        n = struct.unpack_from("<I", data, 80)[0]
        if 84 + n * 50 == len(data):
            if n > MAX_TRIS:
                raise StudioImportError(f"that STL has {n:,} triangles -- too many to work with")
            rec = np.frombuffer(data, dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]),
                                count=n, offset=84)
            v = rec["v"].reshape(-1, 3).astype(np.float64)
            return v, np.arange(len(v), dtype=np.int64).reshape(-1, 3)
    text = data.decode("ascii", errors="ignore")
    nums = re.findall(r"vertex\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)", text)
    if not nums or len(nums) % 3:
        raise StudioImportError("that isn't a readable STL")
    if len(nums) // 3 > MAX_TRIS:
        raise StudioImportError("that STL has too many triangles to work with")
    v = np.array(nums, dtype=np.float64)
    return v, np.arange(len(v), dtype=np.int64).reshape(-1, 3)


def parse_3mf(data: bytes) -> list[tuple[str, np.ndarray, np.ndarray]]:
    """[(name, verts, tris)] -- one per build item (object meshes with their transforms applied)."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise StudioImportError("that isn't a readable 3MF") from None
    models = [n for n in z.namelist() if n.lower().endswith(".model")]
    if not models:
        raise StudioImportError("that 3MF has no model inside")
    objects: dict[tuple[str, str], dict] = {}
    builds = []
    for name in models:
        info = z.getinfo(name)
        if info.file_size > MAX_FILE:
            raise StudioImportError("that 3MF is too big")
        root = ElementTree.fromstring(z.read(name))
        ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
        for obj in root.iter(f"{ns}object"):
            mesh = obj.find(f"{ns}mesh")
            entry = {"name": obj.get("name") or f"object {obj.get('id')}", "mesh": None, "components": []}
            if mesh is not None:
                vs = [(float(e.get("x")), float(e.get("y")), float(e.get("z"))) for e in mesh.iter(f"{ns}vertex")]
                ts = [(int(e.get("v1")), int(e.get("v2")), int(e.get("v3"))) for e in mesh.iter(f"{ns}triangle")]
                if len(ts) > MAX_TRIS:
                    raise StudioImportError("that 3MF has too many triangles to work with")
                entry["mesh"] = (np.array(vs, dtype=np.float64), np.array(ts, dtype=np.int64))
            comps = obj.find(f"{ns}components")
            if comps is not None:
                for c in comps.iter(f"{ns}component"):
                    path = next((v for k, v in c.attrib.items() if k.endswith("path")), None)
                    entry["components"].append(((path or "/" + name).lstrip("/"), c.get("objectid"), c.get("transform")))
            objects[(name, obj.get("id"))] = entry
        for item in root.iter(f"{ns}item"):
            builds.append((name, item.get("objectid"), item.get("transform")))

    def mat(t):
        if not t:
            return np.eye(4)
        a = [float(x) for x in t.split()]
        m = np.eye(4)
        m[:3, :3] = np.array(a[:9]).reshape(3, 3).T      # 3MF stores row vectors: m00 m01 m02 m10 ...
        m[:3, 3] = a[9:12]
        return m

    def flatten(key, m, depth=0):
        e = objects.get(key)
        if e is None or depth > 8:
            return []
        out = []
        if e["mesh"] is not None and len(e["mesh"][1]):
            v = e["mesh"][0] @ m[:3, :3].T + m[:3, 3]
            out.append((v, e["mesh"][1]))
        for path, oid, t in e["components"]:
            out += flatten((path if (path, oid) in objects else key[0], oid), m @ mat(t), depth + 1)
        return out

    result = []
    for name, oid, t in builds or [(k[0], k[1], None) for k in objects]:
        pieces = flatten((name, oid), mat(t))
        if not pieces:
            continue
        vs, ts, base = [], [], 0
        for v, tr in pieces:
            vs.append(v)
            ts.append(tr + base)
            base += len(v)
        result.append((objects[(name, oid)]["name"], np.vstack(vs), np.vstack(ts)))
    if not result:
        raise StudioImportError("that 3MF has no printable objects")
    return result


def _step_meshes(data: bytes, stem: str) -> list[tuple[str, np.ndarray, np.ndarray]]:
    """[(name, verts, tris)] -- one per solid in the STEP file, meshed by OpenCascade in the CAD worker."""
    tmp = _dir() / f"_step_{int(time.time() * 1000)}_{abs(hash(stem)) % 10**6}.step"
    out = tmp.with_suffix(".npz")
    tmp.write_bytes(data)
    try:
        res = studio_code.run_import(str(tmp), str(out))
        if not res.get("ok"):
            raise StudioImportError(f"OpenCascade couldn't read that STEP file ({res.get('error')})")
        d = np.load(out)
        names = res.get("names") or []
        base = Path(stem).stem
        return [(n or (f"{base} {i + 1}" if len(names) > 1 else base), d[f"v{i}"], d[f"t{i}"])
                for i, n in enumerate(names)]
    finally:
        for f in (tmp, out):
            try:
                f.unlink()
            except OSError:
                pass


# ---- getting the files -------------------------------------------------------------------------

def _get(url: str, limit: int = MAX_DOWNLOAD) -> bytes:
    if not url.lower().startswith("https://"):
        raise StudioImportError("only https links can be imported")
    with httpx.Client(follow_redirects=True, timeout=60, headers={"User-Agent": "Jarvis-Design-Studio/1.0"}) as c:
        with c.stream("GET", url) as r:
            if r.status_code in (401, 403):
                raise StudioImportError(f"{httpx.URL(url).host} wants a login for that download -- download it yourself "
                                   "and drop the file into the Design Studio (Import file)")
            r.raise_for_status()
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > limit:
                    raise StudioImportError("that download is too big")
            return bytes(buf)


def _github_folder(owner: str, repo: str, ref: str, path: str) -> list[tuple[str, str]]:
    """(name, download url) of the model files in a GitHub folder and its direct subfolders."""
    out = []

    def walk(p, depth):
        api = f"https://api.github.com/repos/{owner}/{repo}/contents/{p}?ref={ref}"
        listing = json.loads(_get(api, 5 * 1024 * 1024))
        if isinstance(listing, dict):
            listing = [listing]
        for e in listing:
            if e.get("type") == "file" and e["name"].lower().endswith(MODEL_EXT + (".zip",)):
                out.append((e["path"], e["download_url"]))
            elif e.get("type") == "dir" and depth < 2:
                walk(e["path"], depth + 1)

    walk(path, 0)
    return out[:MAX_FILES]


def fetch(url: str) -> list[tuple[str, bytes]]:
    """The model files behind a link: [(name, bytes)]."""
    url = url.strip()
    m = re.match(r"https://github\.com/([^/]+)/([^/]+)/(blob|tree)/([^/]+)/?(.*)", url)
    if m:
        owner, repo, kind, ref, path = m.groups()
        if kind == "blob":
            url = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{path}"
        else:
            files = _github_folder(owner, repo, ref, path)
            if not files:
                raise StudioImportError("that GitHub folder has no STL, 3MF or STEP files in it")
            got = []
            for name, dl in files:
                got += unpack(name, _get(dl))
            return got[:MAX_FILES]
    if re.match(r"https://(www\.)?(makerworld\.com|printables\.com|thingiverse\.com|cults3d\.com)/", url):
        raise StudioImportError("that site needs a login to download -- download the files yourself and drop them into "
                           "the Design Studio (Import file)")
    name = httpx.URL(url).path.rsplit("/", 1)[-1] or "download"
    return unpack(name, _get(url))


def unpack(name: str, data: bytes) -> list[tuple[str, bytes]]:
    """A model file as-is, or the model files inside a zip (read in memory, nothing written)."""
    low = name.lower()
    if low.endswith(MODEL_EXT):
        return [(name, data)]
    if low.endswith(".zip") or data[:4] == b"PK\x03\x04":
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise StudioImportError(f"{name} isn't a readable zip") from None
        out = []
        for info in z.infolist():
            if info.is_dir() or not info.filename.lower().endswith(MODEL_EXT):
                continue
            if info.file_size > MAX_FILE:
                logger.warning("studio import: skipped %s (%d bytes)", info.filename, info.file_size)
                continue
            out.append((info.filename, z.read(info)))
            if len(out) >= MAX_FILES:
                break
        if not out:
            raise StudioImportError(f"{name} has no STL, 3MF or STEP files in it")
        return out
    raise StudioImportError(f"{name} isn't a model file -- STL, 3MF, STEP or a zip of them")


# ---- assets ------------------------------------------------------------------------------------

def _save(name: str, verts: np.ndarray, tris: np.ndarray, source: str, license_: str, assembly: str = "") -> dict:
    import hashlib
    aid = hashlib.sha1(verts.tobytes()[:2_000_000] + tris.tobytes()[:400_000]).hexdigest()[:12]
    d = _dir()
    np.savez_compressed(d / f"{aid}.npz", verts=verts.astype(np.float32), tris=tris.astype(np.int32))
    try:
        m = studio_code._to_manifold(verts, tris)          # noqa: SLF001 -- same welding the code parts use
        closed, bb = True, list(m.bounding_box())
    except studio_code.CodeError:
        closed = False
        bb = [*verts.min(axis=0).tolist(), *verts.max(axis=0).tolist()]
    meta = {"id": aid, "name": Path(name).stem[:80], "file": Path(name).name[:120], "source": source[:500],
            "license": license_[:120], "triangles": int(len(tris)), "bbox": [round(float(x), 3) for x in bb],
            "closed": closed, "assembly": assembly, "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (d / f"{aid}.json").write_text(json.dumps(meta))
    return meta


def ingest(files: list[tuple[str, bytes]], source: str = "", license_: str = "") -> list[dict]:
    """Parse model files into assets. Returns their metadata (one per object; a 3MF can hold several)."""
    out, errors = [], []
    for name, data in files[:MAX_FILES]:
        low = name.lower()
        try:
            if low.endswith(".stl"):
                v, t = parse_stl(data)
                out.append(_save(name, v, t, source, license_))
            elif low.endswith(".3mf"):
                objs = parse_3mf(data)
                for oname, v, t in objs:
                    out.append(_save(oname if len(objs) > 1 else name, v, t, source, license_,
                                     assembly=name if len(objs) > 1 else ""))
            elif low.endswith((".step", ".stp")):
                pieces = _step_meshes(data, name)
                for sname, v, t in pieces:
                    out.append(_save(sname, v, t, source, license_, assembly=name if len(pieces) > 1 else ""))
        except (StudioImportError, studio_code.CodeError, ValueError) as e:
            errors.append(f"{Path(name).name}: {e}")
    if not out:
        raise StudioImportError("nothing could be imported" + (" -- " + "; ".join(errors[:5]) if errors else ""))
    if errors:
        out[0]["skipped"] = errors[:10]
    return out


def meta(aid: str) -> dict | None:
    if not re.fullmatch(r"[0-9a-f]{12}", str(aid or "")):
        return None
    p = _dir() / f"{aid}.json"
    return json.loads(p.read_text()) if p.exists() else None


def listing(limit: int = 50) -> list[dict]:
    files = sorted(_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return [json.loads(p.read_text()) for p in files]


def load(aid: str) -> tuple[Manifold, list[float]]:
    """An imported asset as a Manifold in its file's own coordinates, plus its bbox."""
    hit = _geom.get(aid)
    if hit is not None:
        return hit
    m_ = meta(aid)
    if m_ is None:
        raise StudioImportError(f"no imported file {aid!r}")
    d = np.load(_dir() / f"{aid}.npz")
    if m_.get("closed"):
        m = studio_code._to_manifold(d["verts"].astype(np.float64), d["tris"].astype(np.int64))   # noqa: SLF001
    else:
        # A surface that isn't a closed solid (a PCB model, a sloppy export) can't be cut or printed; its
        # convex hull still shows where it is and what space it needs, so it comes in as an envelope ghost.
        m = Manifold.hull_points(d["verts"].astype(np.float64))
    bb = list(m.bounding_box())
    if len(_geom) > 200:
        _geom.clear()
    _geom[aid] = (m, bb)
    return m, bb
