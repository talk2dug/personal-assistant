"""Queue a print from the iPad's studio (ios_app/Jarvis/StudioView.swift), under /api/headset/print.

The app names what to print without knowing where its file lives on jarvisbox:
  lib-<n>          a file in his model library (core/model_library.py)
  design:<id>      a model Jarvis designed (core/models3d.py, <id>.stl)
  scan:<id>        an Object Capture scan from the phone (routes/scans.py, model.stl)
The job goes into the farm's queue (core/print_farm.py) like the board's "add to queue": the farm
starts it when a printer with a clear bed is free. Nothing here starts a printer directly.
"""
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ...core import models3d, print_farm
from ..auth import require_owner
from . import scans

router = APIRouter(prefix="/api/headset/print", tags=["headset"])

_DESIGN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


class PrintRequest(BaseModel):
    source: str
    material: str | None = None
    quality: str = "standard"
    copies: int = 1
    where: str = "any"
    printer: str | None = None
    name: str | None = None


def resolve(cfg, source: str) -> tuple[str, str]:
    """(path on jarvisbox, job name) for an app source reference, or HTTPException."""
    source = (source or "").strip()
    if source.startswith("lib-"):
        found = print_farm.resolve_model(cfg.db_path, source) if source[4:].isdigit() else None
        if found is None:
            raise HTTPException(404, "no such library model")
        return found["path"], found["name"]
    if source.startswith("design:"):
        model_id = source.removeprefix("design:")
        path = models3d.library(cfg) / f"{model_id}.stl"
        if not _DESIGN.match(model_id) or not path.is_file():
            raise HTTPException(404, "no such design")
        meta = models3d.get(cfg, model_id) or {}
        return str(path), meta.get("name") or model_id
    if source.startswith("scan:"):
        folder = scans._scan_dir(cfg, source.removeprefix("scan:"))
        path = folder / "model.stl"
        if not path.is_file():
            raise HTTPException(404, "that scan has no STL yet")
        return str(path), scans._describe(folder).get("name") or folder.name
    raise HTTPException(400, "source must be lib-<n>, design:<id> or scan:<id>")


@router.post("")
def queue_print(body: PrintRequest, request: Request):
    require_owner(request)
    cfg = request.app.state.cfg
    path, name = resolve(cfg, body.source)
    if not 1 <= body.copies <= 20:
        raise HTTPException(400, "copies must be 1-20")
    try:
        return print_farm.add_job(cfg.db_path, path, name=body.name or name, material=body.material,
                                  quality=body.quality, copies=body.copies, location=body.where,
                                  printer=body.printer)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/scan/{scan_id}/glb")
def scan_glb(scan_id: str, request: Request):
    """A scan's STL as a GLB, so the studio's viewer reads scans and library models the same way."""
    from fastapi.responses import Response
    require_owner(request)
    path = scans._scan_dir(request.app.state.cfg, scan_id) / "model.stl"
    if not path.is_file():
        raise HTTPException(404, "that scan has no STL")
    tris = models3d.read_stl(Path(path).read_bytes())
    tris, _ = models3d.simplify(tris)
    return Response(models3d.triangles_to_glb(tris), media_type="model/gltf-binary",
                    headers={"Cache-Control": "no-store"})
