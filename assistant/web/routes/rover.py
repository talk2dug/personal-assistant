"""The Quest rover builder's API (core/rover.py): the Actobotics part library and saved designs.

All under /api/headset/rover, where the headset's paired token is the owner.
"""
import asyncio
import functools

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ...core import rover
from ..auth import require_owner

router = APIRouter(prefix="/api/headset/rover", tags=["rover"])


async def _run(fn, *args, **kwargs):
    return await asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, *args, **kwargs))


@router.get("/parts")
async def parts(request: Request, q: str = "", category: str = "", cls: str = "", limit: int = 60):
    require_owner(request)
    cfg = request.app.state.cfg
    found = await _run(rover.search, cfg, q, category, cls, max(1, min(limit, 500)))
    return {"parts": found, "total": len(rover.index(cfg))}


@router.get("/parts/{part}/{name}")
async def part_file(part: str, name: str, request: Request):
    require_owner(request)
    path = rover.part_file(request.app.state.cfg, part, name)
    if path is None:
        raise HTTPException(404, "no such part file")
    media = "model/gltf-binary" if name.endswith(".glb") else "application/json"
    return FileResponse(path, media_type=media, headers={"Cache-Control": "max-age=3600"})


@router.get("/designs")
async def designs(request: Request):
    require_owner(request)
    return {"designs": await _run(rover.designs, request.app.state.cfg)}


@router.get("/designs/{design_id}")
async def design(design_id: str, request: Request):
    require_owner(request)
    try:
        return await _run(rover.load, request.app.state.cfg, design_id)
    except rover.RoverError as e:
        raise HTTPException(404, str(e))


@router.put("/designs/{design_id}")
async def save_design(design_id: str, request: Request):
    require_owner(request)
    body = await request.json()
    try:
        return await _run(rover.save, request.app.state.cfg, body, design_id)
    except (rover.RoverError, TypeError, ValueError, KeyError) as e:
        raise HTTPException(400, str(e))


@router.get("/designs/{design_id}/bom")
async def design_bom(design_id: str, request: Request):
    require_owner(request)
    cfg = request.app.state.cfg
    try:
        d = await _run(rover.load, cfg, design_id)
    except rover.RoverError as e:
        raise HTTPException(404, str(e))
    return await _run(rover.bom, cfg, d)
