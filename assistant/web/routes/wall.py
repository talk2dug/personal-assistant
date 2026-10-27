"""Wall art in the headset (core/wall_art.py), under /api/headset/wall.

The headset (WallArt.cs) polls /state while a piece is up and fetches each panel's picture from
/image/<render>.jpg (the token rides in the query: Unity's texture loader can't set headers). Drawing
the wall in the headset posts its size to /area. Designing itself happens by talking: the brain's
wall_art tool.
"""
import asyncio
import functools

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from ...core import wall_art
from ..auth import require_owner

router = APIRouter(prefix="/api/headset/wall", tags=["wall-art"])


async def _run(fn, *args, **kwargs):
    return await asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, *args, **kwargs))


@router.get("/state")
async def state(request: Request):
    require_owner(request)
    return await _run(wall_art.state, request.app.state.cfg.db_path)


@router.get("/image/{render_id}.jpg")
async def image(render_id: int, request: Request):
    require_owner(request)
    data = await _run(wall_art.web_image, request.app.state.cfg.db_path, render_id)
    if data is None:
        raise HTTPException(404, "no such picture")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@router.post("/area")
async def area(request: Request):
    """The wall he drew: {width_in, height_in}. Starts a project if none is open, and re-fits the layout."""
    require_owner(request)
    db_path = request.app.state.cfg.db_path
    try:
        body = await request.json()
    except Exception:
        body = {}

    def work():
        if wall_art.get(db_path) is None:
            wall_art.start(db_path, "Wall piece")
        p = wall_art.set_wall(db_path, None, float(body.get("width_in") or 0), float(body.get("height_in") or 0))
        if p.get("layout"):
            wall_art.refit(db_path)
        else:
            wall_art.set_layout(db_path, None, "single")
        return wall_art.state(db_path)

    try:
        return await _run(work)
    except (wall_art.WallArtError, ValueError) as e:
        raise HTTPException(400, str(e))


@router.post("/event")
async def event(request: Request):
    """The headset says what happened ({text}: the wall drawn, or why a drawing didn't take)."""
    require_owner(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    await _run(wall_art.note_event, request.app.state.cfg.db_path, str(body.get("text") or "")[:300])
    return {"ok": True}


@router.post("/choose")
async def choose(request: Request):
    """Browse rounds from the headset: {round} shows that round's pictures on the wall."""
    require_owner(request)
    db_path = request.app.state.cfg.db_path
    try:
        body = await request.json()
    except Exception:
        body = {}

    def work():
        wall_art.choose(db_path, None, int(body.get("round") or 0))
        return wall_art.state(db_path)

    try:
        return await _run(work)
    except (wall_art.WallArtError, ValueError) as e:
        raise HTTPException(400, str(e))
