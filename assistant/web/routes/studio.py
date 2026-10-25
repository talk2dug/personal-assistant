"""The Design Studio's headset API (core/studio.py), under /api/headset/studio.

The headset polls /state?since=<version> twice a second while the bench is open, so edits the
brain makes by voice appear live; its own edits come in as ops. The paired token is the owner here.
"""
import asyncio
import functools

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ...core import studio
from ..auth import require_owner

router = APIRouter(prefix="/api/headset/studio", tags=["studio"])


async def _run(fn, *args, **kwargs):
    return await asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, *args, **kwargs))


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


async def _guard(fn, *args, **kwargs):
    try:
        return await _run(fn, *args, **kwargs)
    except studio.StudioError as e:
        raise HTTPException(400, str(e))


@router.get("/state")
async def state(request: Request, since: int | None = None):
    require_owner(request)
    studio.mark_open()
    return await _guard(studio.state, request.app.state.cfg, since)


@router.post("/ops")
async def ops(request: Request):
    require_owner(request)
    cfg = request.app.state.cfg
    body = await _body(request)
    result = await _guard(studio.edit, cfg, body.get("ops") or [], "headset")
    st = await _run(studio.state, cfg)
    return {**st, "results": result["results"]}


@router.post("/undo")
async def undo(request: Request):
    require_owner(request)
    cfg = request.app.state.cfg
    await _guard(studio.undo, cfg, False)
    return await _run(studio.state, cfg)


@router.post("/redo")
async def redo(request: Request):
    require_owner(request)
    cfg = request.app.state.cfg
    await _guard(studio.undo, cfg, True)
    return await _run(studio.state, cfg)


@router.post("/select")
async def select(request: Request):
    require_owner(request)
    body = await _body(request)
    await _run(studio.set_selection, request.app.state.cfg, body.get("ids") or [])
    return {"ok": True}


@router.post("/print")
async def print_(request: Request):
    require_owner(request)
    cfg = request.app.state.cfg
    body = await _body(request)
    if body.get("confirm"):
        return await _guard(studio.print_confirm, cfg, body["confirm"])
    return await _guard(studio.print_plan, cfg, body.get("material"), body.get("location") or "home")


@router.get("/designs")
async def designs(request: Request):
    require_owner(request)
    return {"designs": await _run(studio.designs, request.app.state.cfg)}


@router.post("/new")
async def new(request: Request):
    require_owner(request)
    cfg = request.app.state.cfg
    body = await _body(request)
    await _guard(studio.new_design, cfg, body.get("name") or "Untitled design")
    return await _run(studio.state, cfg)


@router.post("/open")
async def open_(request: Request):
    require_owner(request)
    cfg = request.app.state.cfg
    body = await _body(request)
    await _guard(studio.open_design, cfg, str(body.get("id") or ""))
    return await _run(studio.state, cfg)


@router.get("/catalog")
async def catalog(request: Request):
    require_owner(request)
    return studio.catalog()


@router.get("/mesh/{design_id}/{mesh}.glb")
async def mesh(design_id: str, mesh: str, request: Request, h: str = ""):
    require_owner(request)
    path = studio.mesh_path(request.app.state.cfg, design_id, h)
    if path is None:
        raise HTTPException(404, "no such mesh")
    return FileResponse(path, media_type="model/gltf-binary", headers={"Cache-Control": "max-age=86400"})
