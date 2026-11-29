"""LiDAR scans from the iPhone app (ios_app/Jarvis/Scan*.swift), under /api/headset/scans.

Three kinds, all captured and processed on the phone:
  room    RoomPlan floor plan (model.usdz, room.json) plus a rover map
  area    ARKit LiDAR mesh of a yard or trail (mesh.ply, model.usdz) plus a rover map
  object  Object Capture model for printing (model.usdz, model.stl in millimetres, Z up)

The rover map is a ROS map_server pair (map.png + map.yaml): white free, black occupied, grey
unknown, metres, x = east and y = north when the scan was heading-aligned (meta.json says which).
Any planner (Nav2, a hand-rolled A* on the Pi) can load it as is.

Each scan is a folder <generated>/scans/<id>/ with meta.json (what the phone said about it) and
the files. The phone creates the scan, then streams each file as a raw body, so big meshes never
sit in memory here.
"""
import datetime
import json
import re
import shutil
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ..auth import require_owner

router = APIRouter(prefix="/api/headset/scans", tags=["headset"])

KINDS = {"room", "area", "object"}
ALLOWED = {".usdz", ".ply", ".obj", ".stl", ".png", ".jpg", ".yaml", ".json"}
MAX_BYTES = 2 * 1024 ** 3
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_ID = re.compile(r"^\d{8}-\d{6}-(room|area|object)(-[a-z0-9-]{1,40})?$")


def folder(cfg) -> Path:
    return Path(getattr(cfg, "generated_media_path", None) or "generated") / "scans"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40].strip("-")


def _scan_dir(cfg, scan_id: str) -> Path:
    if not _ID.match(scan_id):
        raise HTTPException(404, "no such scan")
    path = folder(cfg) / scan_id
    if not path.is_dir():
        raise HTTPException(404, "no such scan")
    return path


def _describe(path: Path) -> dict:
    try:
        meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    files = sorted(({"name": f.name, "bytes": f.stat().st_size} for f in path.iterdir()
                    if f.is_file() and f.suffix.lower() in ALLOWED and f.name != "meta.json"),
                   key=lambda f: f["name"])
    expected = set(meta.get("files") or [])
    have = {f["name"] for f in files}
    return {**meta, "id": path.name, "files": files, "complete": bool(expected) and expected <= have}


@router.post("")
async def create(request: Request):
    require_owner(request)
    body = await request.json()
    kind = body.get("kind")
    if kind not in KINDS:
        raise HTTPException(400, f"kind must be one of {sorted(KINDS)}")
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = _slug(body.get("name", ""))
    scan_id = f"{stamp}-{kind}" + (f"-{slug}" if slug else "")
    path = folder(request.app.state.cfg) / scan_id
    path.mkdir(parents=True, exist_ok=True)
    meta = {k: v for k, v in body.items() if k not in {"id", "uploaded"}}
    meta["received"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    (path / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return {"id": scan_id}


@router.post("/{scan_id}/files/{filename}")
async def upload_file(scan_id: str, filename: str, request: Request):
    require_owner(request)
    path = _scan_dir(request.app.state.cfg, scan_id)
    if not _NAME.match(filename) or filename == "meta.json" or Path(filename).suffix.lower() not in ALLOWED:
        raise HTTPException(400, "bad file name")
    dest = path / filename
    part = path / (filename + ".part")
    size = 0
    try:
        with open(part, "wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, "file too large")
                f.write(chunk)
        if size == 0:
            raise HTTPException(400, "empty file")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    return {"name": filename, "bytes": size}


@router.get("")
async def list_scans(request: Request, kind: str = ""):
    require_owner(request)
    root = folder(request.app.state.cfg)
    if not root.is_dir():
        return {"scans": []}
    scans = [_describe(p) for p in sorted(root.iterdir(), reverse=True) if p.is_dir() and _ID.match(p.name)]
    if kind:
        scans = [s for s in scans if s.get("kind") == kind]
    return {"scans": scans}


@router.get("/{scan_id}")
async def get_scan(scan_id: str, request: Request):
    require_owner(request)
    return _describe(_scan_dir(request.app.state.cfg, scan_id))


@router.get("/{scan_id}/files/{filename}")
async def get_file(scan_id: str, filename: str, request: Request):
    require_owner(request)
    path = _scan_dir(request.app.state.cfg, scan_id)
    if not _NAME.match(filename) or not (path / filename).is_file():
        raise HTTPException(404, "no such file")
    return FileResponse(path / filename, filename=filename)


@router.delete("/{scan_id}")
async def delete_scan(scan_id: str, request: Request):
    require_owner(request)
    shutil.rmtree(_scan_dir(request.app.state.cfg, scan_id))
    return {"deleted": scan_id}
