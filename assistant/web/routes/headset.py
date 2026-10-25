"""What the Quest headset's desk UI reads and does (quest_app/), behind its paired-device token.

The headset shows the same things as the Command Center board -- agenda, Needs You, the
agents, the crypto desk, the house -- so rather than a second copy of each, /board calls
the board's own handlers (auth.require_user accepts a paired token on /api/headset/ paths
only) and trims what they return into one small payload a headset can parse in one go.
Each section fails on its own: a slow Home Assistant must not blank the agenda.
"""
import asyncio
import functools
import logging
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request, WebSocket

from ...core import touch_panel
from ..auth import require_owner
from . import agenda as agenda_route
from . import agents as agents_route
from . import command_center as command_center_route
from . import crypto as crypto_route
from . import needs as needs_route

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/headset", tags=["headset"])


async def _run(fn, *args, **kwargs):
    return await asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, *args, **kwargs))


async def _sections(request: Request, user: dict) -> dict:
    state = request.app.state
    cfg = state.cfg
    ha = getattr(state, "home_assistant", None)
    jobs = {
        "agenda": agenda_route.upcoming(request, days=2, back_days=0, start=None, end=None, exclude=None),
        "needs": _run(needs_route.board, request),
        "agents": agents_route.status(request),
        "crypto": crypto_route.dashboard(request, runs_limit=1, trades_limit=5),
        "snapshot": command_center_route.snapshot(request),
    }
    if ha is not None:
        jobs["rooms"] = _run(touch_panel.rooms, ha.mcp_client, ha.sensitive_domains)
        jobs["info"] = _run(touch_panel.info, ha.mcp_client, cfg.db_path, user["id"], cfg.timezone,
                            getattr(state, "calendar", None))
    names = list(jobs)
    results = await asyncio.gather(*(asyncio.wait_for(jobs[n], 20) for n in names), return_exceptions=True)
    out = {}
    for name, result in zip(names, results):
        if isinstance(result, Exception):
            logger.warning("headset board: %s failed: %s", name, result)
            out[name] = None
        else:
            out[name] = result
    return out


def _clip(text, n=90):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


@router.get("/board")
async def board(request: Request, raw: bool = False):
    user = require_owner(request)
    sections = await _sections(request, user)
    if raw:
        return sections
    tz = ZoneInfo(request.app.state.cfg.timezone)
    return {
        "time": datetime.now(tz).isoformat(),
        "info": _info(sections.get("info")),
        "agenda": _agenda(sections.get("agenda")),
        "needs": _needs(sections.get("needs")),
        "agents": _agents(sections.get("agents")),
        "crypto": _crypto(sections.get("crypto")),
        "home": _home(sections.get("rooms")),
        "readouts": _readouts(sections.get("snapshot")),
    }


@router.post("/home/control")
async def home_control(request: Request):
    """Same as the touch panels' /api/devices/home/control, for the headset's token."""
    require_owner(request)
    ha = request.app.state.home_assistant
    if ha is None:
        raise HTTPException(503, "Home Assistant is not configured")
    body = await request.json()
    try:
        if body.get("room_off"):
            return await _run(touch_panel.room_off, ha.mcp_client, body["room_off"], ha.sensitive_domains)
        return await _run(touch_panel.control, ha.mcp_client, body.get("entity_id"), body.get("service"),
                          body.get("data"), ha.sensitive_domains)
    except touch_panel.PanelError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"Home Assistant call failed: {e}")


# --- trimming each section to what the headset shows ----------------------------------------
# Written against the board handlers' real payloads; anything unexpected becomes an empty
# section rather than an error, because the headset renders whatever it gets.

def _info(info):
    if not isinstance(info, dict):
        return None
    w = info.get("weather") or {}
    nxt = info.get("next") or {}
    return {
        "weather": {"temp": w.get("temperature"), "unit": w.get("unit") or "°",
                    "condition": _clip(w.get("condition"), 24), "high": w.get("high"), "low": w.get("low")}
        if w else None,
        "next": {"title": _clip(nxt.get("title"), 60), "when": " ".join(x for x in (nxt.get("day"), nxt.get("time")) if x),
                 "detail": _clip(nxt.get("detail"), 40)} if nxt else None,
    }


def _agenda(agenda):
    """Today and tomorrow, not-done entries; timed events first within a day."""
    if not isinstance(agenda, dict):
        return []
    out = []
    for day in agenda.get("days") or []:
        for e in day.get("entries") or []:
            if e.get("done"):
                continue
            detail = e.get("detail") or ""
            time = detail.split(" · ")[0] if detail[:2].isdigit() else ""
            out.append({
                "date": day.get("date"), "time": time, "kind": e.get("kind") or "",
                "title": _clip(e.get("title"), 56), "urgent": bool(e.get("urgent")),
                "amount": e.get("amount"),
            })
    seen, unique = set(), []
    for x in out:                    # the same bill arrives from two emails
        key = (x["date"], x["title"].lower())
        if key not in seen:
            seen.add(key)
            unique.append(x)
    unique.sort(key=lambda x: (x["date"] or "", x["time"] == "", x["time"]))
    return unique[:12]


def _needs(needs):
    if not isinstance(needs, dict):
        return []
    out = []
    for group in needs.get("groups") or []:
        for item in group.get("items") or []:
            out.append({
                "id": item.get("id"),
                "title": _clip(item.get("title"), 60),
                "why": _clip(item.get("why"), 180),
                "from": item.get("agent_key") or "",
                "project": _clip(group.get("name"), 30),
            })
    return out[:10]


def _agents(status):
    if not isinstance(status, dict):
        return []
    return [{
        "key": a.get("key"),
        "name": _clip(a.get("title") or a.get("key"), 24),
        "role": _clip(a.get("role"), 20),
        "department": a.get("department") or "",
        "status": a.get("status") or "",
        "detail": _clip(a.get("detail"), 70),
        "ok": a.get("last_status") in (None, "ok"),
    } for a in (status.get("agents") or [])][:16]


def _crypto(dash):
    if not isinstance(dash, dict):
        return None
    book = dash.get("book") or {}
    desk = (dash.get("curves") or {}).get("desk") or []
    step = max(1, len(desk) // 80)
    pts = desk[::step]
    run = dash.get("run") or {}
    return {
        "equity": book.get("equity"),
        "return_pct": book.get("total_return_pct"),
        "start": book.get("starting_cash"),
        "win_rate_pct": book.get("win_rate_pct"),
        "positions": [{"code": p.get("code"), "pct": p.get("unrealized_pct"), "value": p.get("value")}
                      for p in (book.get("positions") or [])][:6],
        "curve": [round(float(p["equity"]), 2) for p in pts if isinstance(p.get("equity"), (int, float))],
        "hold": [round(float(p["hold_equity"]), 2) for p in pts if isinstance(p.get("hold_equity"), (int, float))],
        "run_note": _clip(run.get("note"), 80),
    }


def _home(rooms):
    if not isinstance(rooms, dict):
        return []
    out = []
    for room in rooms.get("rooms") or []:
        tiles = [{"entity_id": t.get("entity_id"), "name": _clip(t.get("name"), 22), "domain": t.get("domain"),
                  "on": t.get("state") == "on", "available": t.get("available", True)}
                 for t in room.get("tiles") or []]
        out.append({"name": room.get("name"), "on": room.get("on", 0), "tiles": tiles[:8]})
    return out[:10]


def _readouts(snapshot):
    if not isinstance(snapshot, dict):
        return []
    return [{"label": _clip(r.get("label"), 20), "value": _clip(r.get("value"), 12), "sub": _clip(r.get("sub"), 24),
             "k": r.get("k") or "base"}
            for r in (snapshot.get("readouts") or []) if isinstance(r, dict)][:8]


# --- the canvas: what Jarvis has been making ----------------------------------------------------
# The newest images under generated_media_path (the image pipeline's own output folder), shown
# on a floating frame in the headset. Working files (reveal-reel scratch, templates, backups)
# are skipped -- they're steps, not results. Served resized: a headset doesn't need 4K PNGs.

_IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
_SKIP_DIRS = {"work", "templates", "backup", "backup_ghostarm", "refs", "__pycache__"}
_canvas_cache: dict = {"at": 0.0, "root": None, "files": []}
_resized: dict = {}


def _recent_images(root, limit: int) -> list[dict]:
    import os
    import time as _time
    now = _time.monotonic()
    if _canvas_cache["root"] != str(root) or now - _canvas_cache["at"] > 60:
        found = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS and not d.lower().startswith("backup")]
            for name in filenames:
                if os.path.splitext(name)[1].lower() in _IMAGE_TYPES:
                    full = os.path.join(dirpath, name)
                    try:
                        found.append((os.path.getmtime(full), full))
                    except OSError:
                        pass
        found.sort(reverse=True)
        _canvas_cache.update(at=now, root=str(root), files=found[:200])
    out = []
    for mtime, full in _canvas_cache["files"][:limit]:
        rel = os.path.relpath(full, root).replace("\\", "/")
        out.append({"path": rel, "name": os.path.splitext(os.path.basename(full))[0],
                    "when": datetime.fromtimestamp(mtime).isoformat(timespec="minutes")})
    return out


def _canvas_root(request: Request):
    import pathlib
    return pathlib.Path(request.app.state.cfg.generated_media_path or "generated").resolve()


@router.get("/canvas")
async def canvas(request: Request, limit: int = 16):
    require_owner(request)
    root = _canvas_root(request)
    return {"images": await _run(_recent_images, root, max(1, min(limit, 60)))}


# --- documents and 3D models (core/documents.py, core/models3d.py) ----------------------------

@router.post("/docs/open")
async def docs_open(request: Request):
    from ...core import documents
    require_owner(request)
    body = await request.json()
    try:
        return await _run(documents.open_url, str(body.get("url") or ""), body.get("title"))
    except documents.DocumentError as e:
        raise HTTPException(400, str(e))


@router.get("/docs/{doc_id}")
async def docs_describe(doc_id: str, request: Request):
    from ...core import documents
    require_owner(request)
    try:
        return documents.describe(doc_id)
    except documents.DocumentError as e:
        raise HTTPException(404, str(e))


@router.get("/docs/{doc_id}/page/{page}")
async def docs_page(doc_id: str, page: int, request: Request, w: int = 1400):
    from fastapi.responses import Response
    from ...core import documents
    require_owner(request)
    try:
        data = await _run(documents.page_jpeg, doc_id, page, w)
    except documents.DocumentError as e:
        raise HTTPException(404, str(e))
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/models")
async def models_list(request: Request, limit: int = 30, q: str = ""):
    """The viewer's shelf: his designs, then library models he's looked at -- or, with q, a search
    of his library (core/model_library.py)."""
    from ...core import model_library, models3d
    require_owner(request)
    cfg, limit = request.app.state.cfg, max(1, min(limit, 100))
    if q.strip():
        found = await _run(model_library.find, cfg, q, limit, True)
        return {"models": found["results"], "total": found["total"]}
    designs = await _run(models3d.models, cfg, limit)
    return {"models": designs + await _run(model_library.recent, cfg, limit)}


@router.get("/models/{model_id}/glb")
async def models_glb(model_id: str, request: Request):
    from fastapi.responses import FileResponse
    from ...core import model_library, models3d
    require_owner(request)
    cfg = request.app.state.cfg
    headers = {"Cache-Control": "no-store"}
    if model_id.startswith("lib-"):
        try:
            path, info = await _run(model_library.preview, cfg, model_id)
        except model_library.LibraryError as e:
            raise HTTPException(422, str(e))
        headers["X-Model-Size-Mm"] = ",".join(f"{x:g}" for x in info["size_mm"])
        if info.get("simplified"):
            headers["X-Model-Note"] = f"preview simplified from {info['triangles']:,} triangles"
        return FileResponse(path, media_type="model/gltf-binary", headers=headers)
    path = models3d.glb_path(cfg, model_id)
    if path is None:
        raise HTTPException(404, "no such model")
    return FileResponse(path, media_type="model/gltf-binary", headers=headers)


# --- the day as a wall timeline -------------------------------------------------------------
# DayWall.cs: a long strip he hangs on a wall -- the day's hours left to right, timed entries placed
# at their hour, everything else (bills, tasks, reminders without a time) in an all-day lane.

_TIME = re.compile(r"^\s*(\d{1,2}):(\d{2})(?:\s*[\u2013\u2014-]\s*(\d{1,2}):(\d{2}))?")


def _day_entries(agenda: dict, day: str) -> tuple[list[dict], list[dict]]:
    timed, allday, seen = [], [], set()
    for d in (agenda or {}).get("days") or []:
        if d.get("date") != day:
            continue
        for e in d.get("entries") or []:
            title = _clip(e.get("title"), 60)
            key = title.lower()
            if key in seen:                      # the same bill arrives from two emails
                continue
            seen.add(key)
            item = {"title": title, "kind": e.get("kind") or "", "urgent": bool(e.get("urgent")),
                    "done": bool(e.get("done")), "amount": e.get("amount")}
            m = _TIME.match(e.get("detail") or "")
            if m:
                start = int(m.group(1)) * 60 + int(m.group(2))
                end = int(m.group(3)) * 60 + int(m.group(4)) if m.group(3) else None
                where = (e.get("detail") or "").split(" \u00b7 ", 1)
                timed.append({**item, "start": start, "end": end if end and end > start else start + 60,
                              "where": _clip(where[1], 40) if len(where) > 1 else ""})
            else:
                allday.append(item)
    timed.sort(key=lambda x: x["start"])
    return timed, allday


@router.get("/day")
async def day(request: Request, date: str | None = None):
    """One day for the wall timeline: timed entries with their minutes, the rest all-day."""
    user = require_owner(request)
    tz = ZoneInfo(request.app.state.cfg.timezone)
    now = datetime.now(tz)
    try:
        which = datetime.strptime(date, "%Y-%m-%d").date() if date else now.date()
    except ValueError:
        raise HTTPException(400, "date is YYYY-MM-DD")
    agenda = await agenda_route.upcoming(request, days=1, back_days=0, start=which.isoformat(),
                                         end=which.isoformat(), exclude=None)
    timed, allday = _day_entries(agenda, which.isoformat())
    delta = (which - now.date()).days
    label = {0: "Today", 1: "Tomorrow", -1: "Yesterday"}.get(delta, which.strftime("%A"))
    return {"date": which.isoformat(), "label": f"{label}, {which.strftime('%a %b')} {which.day}",
            "now": now.hour * 60 + now.minute if delta == 0 else None,
            "timed": timed, "allday": allday[:12]}


# --- renders landing on the canvas as they happen -------------------------------------------
# generate_media(canvas=true) renders as agent "canvas"; the headset polls this to open the canvas
# with "Rendering..." while one runs and show the picture the moment it's saved. The store's own art
# pipeline renders as other agents and never pops up here.
CANVAS_AGENT = "canvas"
_canvas_landed = {"id": None}


def _canvas_jobs(request: Request) -> dict:
    import json as _json
    import os
    from datetime import timezone as _tz
    bridge = getattr(request.app.state, "bridge", None)
    if bridge is None:
        return {"rendering": [], "latest": None, "failed": None}
    jobs = [j for j in bridge.jobs(limit=60) if j["agent"] == CANVAS_AGENT and j["task_type"] == "image_generation"]
    now = datetime.now(_tz.utc)

    def age(stamp):
        try:
            return int((now - datetime.fromisoformat(stamp)).total_seconds())
        except (TypeError, ValueError):
            return None

    rendering = [{"id": j["id"], "prompt": j["prompt"], "status": j["status"],
                  "seconds": age(j["started_at"] or j["queued_at"])}
                 for j in reversed(jobs) if j["status"] in ("queued", "running")]
    latest = failed = None
    root = _canvas_root(request)
    for j in jobs:                                          # newest first
        if j["status"] == "done" and latest is None:
            files = (_json.loads(j["result"] or "{}").get("files") or [])
            if files:
                try:
                    rel = os.path.relpath(files[0], root).replace("\\", "/")
                except ValueError:
                    rel = None
                if rel and not rel.startswith(".."):
                    latest = {"id": j["id"], "path": rel, "prompt": j["prompt"]}
                    if _canvas_landed["id"] != j["id"]:
                        _canvas_landed["id"] = j["id"]
                        _canvas_cache["at"] = 0.0           # the listing should include it now
        if j["status"] == "failed" and failed is None:
            failed = {"id": j["id"], "error": (j["error"] or "")[:160], "prompt": j["prompt"]}
    return {"rendering": rendering, "latest": latest, "failed": failed}


@router.get("/canvas/status")
async def canvas_status(request: Request):
    require_owner(request)
    return await _run(_canvas_jobs, request)


@router.post("/canvas/again")
async def canvas_again(request: Request):
    """Another take of a canvas render: same prompt, a new seed."""
    require_owner(request)
    bridge = getattr(request.app.state, "bridge", None)
    if bridge is None:
        raise HTTPException(503, "the GPU bridge isn't configured")
    body = await request.json()
    job = await _run(bridge.job, int(body.get("job_id") or 0))
    if job is None or job["agent"] != CANVAS_AGENT:
        raise HTTPException(404, "no such canvas render")
    return {"job_id": await _run(bridge.submit, CANVAS_AGENT, "image_generation", job["prompt"])}


@router.get("/canvas/image")
async def canvas_image(request: Request, path: str, max_px: int = 1280):
    import io
    import pathlib
    from fastapi.responses import Response
    require_owner(request)
    root = _canvas_root(request)
    full = (root / path).resolve()
    if root not in full.parents or full.suffix.lower() not in _IMAGE_TYPES or not full.is_file():
        raise HTTPException(404, "no such image")
    key = (str(full), full.stat().st_mtime, max_px)

    def render():
        from PIL import Image
        if key in _resized:
            return _resized[key]
        with Image.open(full) as img:
            img = img.convert("RGB")
            img.thumbnail((max_px, max_px))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=86)
        data = buf.getvalue()
        if len(_resized) > 64:
            _resized.clear()
        _resized[key] = data
        return data

    return Response(content=await _run(render), media_type="image/jpeg")


# --- the desktop: this PC's screen in the headset ---------------------------------------------
# Relayed to the desktop agent (assistant/desktop_agent.py), which runs in his logged-on Windows
# session on 127.0.0.1 -- a service can't see the screen. Relaying keeps the headset's only
# route into this machine Jarvis's own port, behind its paired token.

DESKTOP_AGENT_PORT = 8131


@router.websocket("/desktop")
async def desktop(ws: WebSocket):
    from websockets.asyncio.client import connect

    from .live import UNAUTHORIZED, _owner_id

    user_id, who = _owner_id(ws)
    if user_id is None:
        await ws.close(code=UNAUTHORIZED)
        return
    await ws.accept()
    port = getattr(ws.app.state.cfg, "desktop_agent_port", DESKTOP_AGENT_PORT)
    try:
        upstream = await connect(f"ws://127.0.0.1:{port}", max_size=None, open_timeout=5, compression=None)
    except Exception as e:  # noqa: BLE001
        logger.warning("headset desktop: agent unreachable on %s: %s", port, e)
        await ws.send_json({"type": "error", "message": "The desktop agent isn't running on the PC (is Jack logged in?)."})
        await ws.close()
        return
    logger.info("headset desktop: %s connected", who)

    async def down():
        async for msg in upstream:
            if isinstance(msg, bytes):
                await ws.send_bytes(msg)
            else:
                await ws.send_text(msg)

    async def up():
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("bytes") is not None:
                await upstream.send(msg["bytes"])
            elif msg.get("text") is not None:
                await upstream.send(msg["text"])

    tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except Exception:  # noqa: BLE001
        pass
    finally:
        for t in tasks:
            t.cancel()
        await upstream.close()
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass
        logger.info("headset desktop: %s disconnected", who)


# --- media: Plex libraries and live TV ---------------------------------------------------------
# See core/media_hub.py for why playback is plain (fragmented) MP4 rather than HLS.

def _hub(request: Request):
    from ...core import media_hub
    return media_hub, media_hub.plex(request.app.state.cfg), media_hub.dispatcharr(request.app.state.cfg)


# --- the private library (core/private_media.py) ------------------------------------------------------
# While this headset is locked, the private libraries don't exist as far as these routes go: they're
# left out of every listing and their items, thumbnails and streams 404, as if they weren't there.

def _headset_device(request: Request) -> int | None:
    """The paired headset making this request (None for a web session)."""
    from ...core import paired_devices
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or request.query_params.get("token", "")
    if not token:
        return None
    device = paired_devices.resolve_token(request.app.state.cfg.db_path, token)
    return device["device_id"] if device else None


async def _private_sections(request: Request, plex) -> set[str]:
    from ...core import media_hub, private_media
    if plex is None:
        return set()
    return await _run(plex.sections_titled, private_media.private_titles(media_hub._tv(request.app.state.cfg)))


def _unlocked(request: Request) -> bool:
    from ...core import private_media
    return private_media.locks.unlocked(_headset_device(request))


async def _guard_plex_item(request: Request, plex, rating_key: str | None) -> bool:
    """404 unless this item may be seen now; returns whether it's private."""
    section = await _run(plex.section_of, rating_key) if rating_key else None
    private = section is None or section in await _private_sections(request, plex)   # unknown = private
    if private and not _unlocked(request):
        raise HTTPException(404, "nothing there")
    return private


@router.get("/media/private")
async def media_private_status(request: Request):
    from ...core import private_media
    require_owner(request)
    device = _headset_device(request)
    return {"pin_set": await _run(private_media.pin_is_set, request.app.state.cfg.db_path),
            "unlocked": private_media.locks.unlocked(device, touch=False),
            "wait_s": int(private_media.locks.wait(device)) if device is not None else 0}


async def _pin_attempt(request: Request, device: int, pin: str):
    """None when the PIN is right; otherwise the response to send."""
    from fastapi.responses import JSONResponse
    from ...core import private_media
    wait = private_media.locks.wait(device)
    if wait > 0:
        return JSONResponse({"ok": False, "wait_s": int(wait)}, status_code=429)
    if await _run(private_media.check_pin, request.app.state.cfg.db_path, pin):
        return None
    lockout = private_media.locks.failed(device)
    logger.warning("headset private library: wrong PIN from device %s%s", device,
                   " -- locked out for %d min" % (lockout // 60) if lockout else "")
    return JSONResponse({"ok": False, "wait_s": int(lockout)}, status_code=403 if not lockout else 429)


@router.post("/media/private/unlock")
async def media_private_unlock(request: Request):
    from ...core import private_media
    require_owner(request)
    device = _headset_device(request)
    if device is None:
        raise HTTPException(403, "only a paired headset can unlock it")
    body = await request.json()
    refused = await _pin_attempt(request, device, str(body.get("pin") or ""))
    if refused is not None:
        return refused
    private_media.locks.unlock(device)
    logger.info("headset private library: unlocked by device %s", device)
    return {"ok": True}


@router.post("/media/private/setup")
async def media_private_setup(request: Request):
    """Choose the PIN (the first time), or change it (with the current one)."""
    from ...core import private_media
    require_owner(request)
    device = _headset_device(request)
    if device is None:
        raise HTTPException(403, "only a paired headset can set it")
    body = await request.json()
    db_path = request.app.state.cfg.db_path
    if await _run(private_media.pin_is_set, db_path):
        refused = await _pin_attempt(request, device, str(body.get("current") or ""))
        if refused is not None:
            return refused
    pin = str(body.get("pin") or "")
    if not private_media.valid_pin(pin):
        raise HTTPException(400, "a PIN is 4 to 8 digits")
    await _run(private_media.set_pin, db_path, pin)
    private_media.locks.unlock(device)
    logger.info("headset private library: PIN set by device %s", device)
    return {"ok": True}


@router.post("/media/private/lock")
async def media_private_lock(request: Request):
    from ...core import private_media
    require_owner(request)
    private_media.locks.lock(_headset_device(request))
    return {"ok": True}


@router.get("/media/home")
async def media_home(request: Request):
    require_owner(request)
    _, plex, disp = _hub(request)
    libraries, recent, live_groups = [], [], []
    if plex is not None:
        try:
            private = await _private_sections(request, plex)
            unlocked = _unlocked(request)
            libraries = [dict(s, private=s["id"] in private) for s in await _run(plex.sections)
                         if s["count"] and (unlocked or s["id"] not in private)]
            recent = [r for r in await _run(plex.recent, 12) if r["section"] is not None and r["section"] not in private]
        except Exception as e:  # noqa: BLE001
            logger.warning("media home: plex failed: %s", e)
    if disp is not None:
        try:
            counts: dict = {}
            for c in await _run(disp.channels):
                counts[c["group"] or "Other"] = counts.get(c["group"] or "Other", 0) + 1
            live_groups = [{"group": g, "count": n} for g, n in sorted(counts.items(), key=lambda x: -x[1])]
        except Exception as e:  # noqa: BLE001
            logger.warning("media home: dispatcharr failed: %s", e)
    return {"libraries": libraries, "recent": recent, "live_groups": live_groups}


@router.get("/media/library/{key}")
async def media_library(key: str, request: Request, start: int = 0, size: int = 24):
    require_owner(request)
    _, plex, _ = _hub(request)
    if plex is None:
        raise HTTPException(503, "Plex isn't configured")
    if str(key) in await _private_sections(request, plex) and not _unlocked(request):
        raise HTTPException(404, "no such library")
    return await _run(plex.items, key, max(0, start), max(1, min(size, 60)))


@router.get("/media/children/{key}")
async def media_children(key: str, request: Request):
    require_owner(request)
    _, plex, _ = _hub(request)
    await _guard_plex_item(request, plex, key)
    return {"items": await _run(plex.children, key)}


@router.get("/media/live")
async def media_live(request: Request, group: str | None = None, start: int = 0, size: int = 24):
    require_owner(request)
    _, _, disp = _hub(request)
    if disp is None:
        raise HTTPException(503, "live TV isn't configured")
    chans = await _run(disp.channels)
    if group:
        chans = [c for c in chans if (c["group"] or "Other") == group]
    return {"total": len(chans), "channels": chans[max(0, start):max(0, start) + max(1, min(size, 60))]}


_thumbs: dict = {}


@router.get("/media/thumb")
async def media_thumb(request: Request, path: str, w: int = 320, h: int = 180):
    from fastapi.responses import Response
    require_owner(request)
    hub, plex, _ = _hub(request)
    await _guard_plex_item(request, plex, hub.thumb_item(path))
    key = (path, w, h)
    if key not in _thumbs:
        if len(_thumbs) > 400:
            _thumbs.clear()
        try:
            _thumbs[key] = await _run(plex.thumb, path, max(40, min(w, 800)), max(40, min(h, 800)))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"thumbnail failed: {e}")
    return Response(content=_thumbs[key], media_type="image/jpeg")


@router.get("/media/play/plex/{key}")
async def media_play_plex(key: str, request: Request):
    """How the headset should play an item: a direct, seekable file or a converted stream."""
    require_owner(request)
    hub, plex, _ = _hub(request)
    private = await _guard_plex_item(request, plex, key)
    part = await _run(plex.part, key)
    if part is None:
        raise HTTPException(404, "nothing playable there")
    direct = hub.playable_directly(part)
    kind = "file" if direct else "stream"
    return {"title": part["title"], "duration_ms": part["duration_ms"], "mode": "direct" if direct else "convert",
            "private": private, "url": f"/api/headset/media/{kind}/plex/{key}"}


@router.get("/media/play/live/{uuid}")
async def media_play_live(uuid: str, request: Request):
    require_owner(request)
    _, _, disp = _hub(request)
    chan = next((c for c in await _run(disp.channels) if c["id"] == uuid), None)
    if chan is None:
        raise HTTPException(404, "no such channel")
    return {"title": f"{chan['number']}  {chan['name']}", "duration_ms": None, "mode": "live",
            "url": f"/api/headset/media/stream/live/{uuid}"}


@router.get("/media/file/plex/{key}")
async def media_file_plex(key: str, request: Request):
    """The file itself, Range and all, so the headset's player can seek."""
    import httpx
    from fastapi.responses import StreamingResponse
    require_owner(request)
    _, plex, _ = _hub(request)
    await _guard_plex_item(request, plex, key)
    part = await _run(plex.part, key)
    if part is None:
        raise HTTPException(404, "nothing playable there")
    client = httpx.AsyncClient(timeout=httpx.Timeout(30, read=120))
    headers = {"Range": request.headers["range"]} if "range" in request.headers else {}
    upstream = await client.send(client.build_request("GET", part["url"], headers=headers), stream=True)
    passthrough = {k: v for k, v in upstream.headers.items()
                   if k.lower() in ("content-length", "content-range", "accept-ranges", "content-type")}
    passthrough.setdefault("accept-ranges", "bytes")

    async def body():
        try:
            async for chunk in upstream.aiter_bytes(256 * 1024):
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(body(), status_code=upstream.status_code, headers=passthrough,
                             media_type=passthrough.get("content-type", "video/mp4"))


def _range_start(request: Request) -> int:
    """Where a `Range: bytes=N-` request starts (0 without one)."""
    value = request.headers.get("range", "")
    if value.startswith("bytes="):
        first = value[6:].split("-", 1)[0].strip()
        if first.isdigit():
            return int(first)
    return 0


def _stream_response(request: Request, args: list, what: str):
    """Serve an ffmpeg run as MPEG-TS. The player reconnects mid-stream (media_hub.StreamSession),
    so a Range request picks the same run up where it left off."""
    from fastapi.responses import Response, StreamingResponse
    from ...core import media_hub
    offset = _range_start(request)
    key = request.url.path + "?start=" + request.query_params.get("start", "0")
    session = media_hub.sessions.open(key, args, offset)
    if session is None:
        logger.info("headset media stream %s: can't resume at byte %d", what, offset)
        return Response(status_code=416, headers={"Content-Range": "bytes */*"})
    started = time.monotonic()
    logger.info("headset media stream %s: %s at byte %d", what, "resumed" if offset else "opened", offset)
    session.attach()

    async def body():
        loop = asyncio.get_running_loop()
        at = offset
        try:
            while True:
                chunk = await loop.run_in_executor(None, session.read, at)
                if not chunk:
                    break
                if at == offset and not offset:
                    logger.info("headset media stream %s: first bytes after %.2fs", what, time.monotonic() - started)
                at += len(chunk)
                yield chunk
        finally:
            session.detach()
            logger.info("headset media stream %s: connection closed after %.1fs, %d bytes", what,
                        time.monotonic() - started, at - offset)

    headers = {"Cache-Control": "no-store"}
    if offset:
        # Android's MediaPlayer insists on 206 for a reconnect; the total is unknown.
        headers["Content-Range"] = f"bytes {offset}-{offset + 10**12}/*"
        return StreamingResponse(body(), status_code=206, media_type="video/mp2t", headers=headers)
    return StreamingResponse(body(), media_type="video/mp2t", headers=headers)


@router.get("/media/stream/plex/{key}")
async def media_stream_plex(key: str, request: Request, start: float = 0.0):
    require_owner(request)
    hub, plex, _ = _hub(request)
    await _guard_plex_item(request, plex, key)
    part = await _run(plex.part, key)
    if part is None:
        raise HTTPException(404, "nothing playable there")
    return _stream_response(request, hub.ffmpeg_args(part["url"], live=False, start=max(0.0, start),
                                                     reencode_video=part["video"] not in hub.DIRECT_VIDEO),
                            "convert")


@router.get("/media/stream/live/{uuid}")
async def media_stream_live(uuid: str, request: Request):
    require_owner(request)
    hub, _, disp = _hub(request)
    return _stream_response(request, hub.ffmpeg_args(disp.stream_url(uuid), live=True), "live")
