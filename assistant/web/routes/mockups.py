"""Room mockups of his metal art (core/mockups.py), under /api/mockups -- the web page's API.

Every picture is served by id from a database row (a room, a design, a saved mockup), never by a
path from the request."""
import asyncio
import functools

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from ...core import mockups
from ...core.tiled_prints import METAL_SIZES
from ..auth import require_owner

router = APIRouter(prefix="/api/mockups", tags=["mockups"])


async def _run(fn, *args, **kwargs):
    try:
        return await asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, *args, **kwargs))
    except mockups.MockupError as exc:
        raise HTTPException(400, str(exc))


def _jpeg(data: bytes) -> Response:
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@router.get("/rooms")
async def rooms(request: Request, type: str | None = None):
    require_owner(request)
    rows = await _run(mockups.rooms, request.app.state.cfg.db_path)
    types: dict = {}
    for r in rows:
        types[r["room_type"]] = types.get(r["room_type"], 0) + 1
    return {"rooms": [r for r in rows if not type or r["room_type"] == type],
            "types": dict(sorted(types.items()))}


@router.get("/rooms/{room_id}")
async def room(room_id: int, request: Request):
    require_owner(request)
    return await _run(mockups.room, request.app.state.cfg.db_path, room_id)


@router.get("/rooms/{room_id}/image.jpg")
async def room_image(room_id: int, request: Request, thumb: bool = False):
    require_owner(request)
    r = await _run(mockups.room, request.app.state.cfg.db_path, room_id)
    return _jpeg(await _run(mockups.jpeg, r["path"], 420 if thumb else None))


@router.get("/art")
async def art(request: Request, search: str | None = None, limit: int = 200):
    owner = require_owner(request)
    return {"art": await _run(mockups.art, request.app.state.cfg.db_path, owner["id"], search, min(limit, 1000))}


@router.get("/art/{art_id}/image.jpg")
async def art_image(art_id: int, request: Request, thumb: bool = False):
    owner = require_owner(request)
    a = await _run(mockups.art_piece, request.app.state.cfg.db_path, owner["id"], art_id)
    return _jpeg(await _run(mockups.jpeg, a["path"], 360 if thumb else 1600))


@router.get("/sizes")
async def sizes(request: Request):
    require_owner(request)
    return {"sizes": list(METAL_SIZES)}


class Layout(BaseModel):
    rows: int = 1
    cols: int = 1
    size: str = "16x20"
    gap_in: float = 1.5
    landscape: bool = False


class Suggest(BaseModel):
    room_id: int
    layout: Layout


@router.post("/suggest")
async def suggest(body: Suggest, request: Request):
    require_owner(request)
    db = request.app.state.cfg.db_path
    lay = await _run(mockups.layout, **body.layout.model_dump())
    r = await _run(mockups.room, db, body.room_id)
    return {"layout": lay, **await _run(mockups.suggest, db, r, lay)}


@router.post("/layout")
async def layout(body: Layout, request: Request):
    require_owner(request)
    return await _run(mockups.layout, **body.model_dump())


class Save(BaseModel):
    art_id: int
    room_id: int
    layout: Layout
    quad: list[list[float]]
    note: str | None = None


@router.post("")
async def save(body: Save, request: Request):
    owner = require_owner(request)
    db = request.app.state.cfg.db_path
    lay = await _run(mockups.layout, **body.layout.model_dump())
    return await _run(mockups.save, db, owner["id"], body.art_id, body.room_id, lay, body.quad, "web", body.note)


@router.get("")
async def listing(request: Request, limit: int = 60):
    require_owner(request)
    return {"mockups": await _run(mockups.listing, request.app.state.cfg.db_path, min(limit, 500))}


@router.get("/{mockup_id}/image.jpg")
async def image(mockup_id: int, request: Request, thumb: bool = False):
    require_owner(request)
    m = await _run(mockups.get, request.app.state.cfg.db_path, mockup_id)
    if not m or not m.get("file"):
        raise HTTPException(404, "no such mockup")
    return _jpeg(await _run(mockups.jpeg, m["file"], 420 if thumb else None))


class Verdict(BaseModel):
    verdict: str | None = None
    note: str | None = None


@router.post("/{mockup_id}/verdict")
async def verdict(mockup_id: int, body: Verdict, request: Request):
    require_owner(request)
    return await _run(mockups.set_verdict, request.app.state.cfg.db_path, mockup_id, body.verdict, body.note)


@router.delete("/{mockup_id}")
async def drop(mockup_id: int, request: Request):
    require_owner(request)
    await _run(mockups.delete, request.app.state.cfg.db_path, mockup_id)
    return {"ok": True}
