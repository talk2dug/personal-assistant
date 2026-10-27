"""The Design Studio's API (core/studio.py), under /api/headset/studio.

Two benches share it: the headset, and the web Studio section (web/src/pages/Studio.jsx). Both poll
/state?since=<version> while open, so edits the brain makes by voice or chat appear live on either;
their own edits come in as ops. The paired token -- or the web session -- is the owner here.
The design specialist's side (projects, the parts library, the second look) is under /project,
/parts and /review, for the web bench.
"""
import asyncio
import functools

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from ...core import design_projects, studio, studio_imports, studio_parts, studio_voice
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
    result = await _guard(studio.edit, cfg, body.get("ops") or [], "web" if body.get("source") == "web" else "headset")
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
    return await _guard(studio.print_plan, cfg, body.get("material"), body.get("location") or "home",
                        body.get("parts"), body.get("quality"), body.get("settings"), body.get("printer"))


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


# --- the web bench: instant edits, the design project, the parts library, the second look ----------

@router.post("/say")
async def say(request: Request):
    """A typed instant edit ('make it 10 mm wider', 'undo'): done now if it is one, else said=None
    and the page hands the text to Jarvis."""
    require_owner(request)
    cfg = request.app.state.cfg
    body = await _body(request)
    studio.mark_open()
    said = await _run(studio_voice.handle, cfg, str(body.get("text") or ""))
    if said is None:
        return {"said": None}
    return {"said": said, **await _run(studio.state, cfg)}


@router.get("/project")
async def project(request: Request):
    require_owner(request)
    db_path = request.app.state.cfg.db_path

    def load():
        return {"active": design_projects.view(db_path, design_projects.get(db_path)),
                "projects": design_projects.listing(db_path)}
    return await _run(load)


@router.post("/project/open")
async def project_open(request: Request):
    require_owner(request)
    cfg = request.app.state.cfg
    body = await _body(request)
    try:
        await _run(design_projects.open_project, cfg, body.get("id"))
    except ValueError as e:
        raise HTTPException(404, str(e))
    return await project(request)


@router.get("/parts")
async def parts(request: Request, q: str = ""):
    require_owner(request)
    return {"parts": await _run(studio_parts.find, request.app.state.cfg.db_path, q, 50)}


@router.get("/parts/{part_id}")
async def part(part_id: str, request: Request):
    require_owner(request)
    r = await _run(studio_parts.get, request.app.state.cfg.db_path, part_id)
    if r is None:
        raise HTTPException(404, "not in the parts library")
    return r


@router.post("/review")
async def review(request: Request):
    """Render the design and have Claude critique it against the brief (takes a minute or three)."""
    require_owner(request)
    cfg = request.app.state.cfg
    body = await _body(request)
    try:
        r = await _run(design_projects.review, cfg, str(body.get("question") or ""))
    except studio.StudioError as e:
        raise HTTPException(400, str(e))
    row, _ = await _run(studio.load, cfg)
    return {"critique": r["critique"], "version": r["version"],
            "picture": f"/api/headset/studio/review/{row['id']}/{r['version']}.jpg"}


@router.get("/review/{design_id}/{rev}.jpg")
async def review_picture(design_id: str, rev: int, request: Request):
    require_owner(request)
    if "/" in design_id or ".." in design_id or "\\" in design_id:
        raise HTTPException(404, "no such picture")
    path = studio.studio_dir(request.app.state.cfg, design_id) / f"review-{int(rev)}.jpg"
    if not path.exists():
        raise HTTPException(404, "no such picture")
    return FileResponse(path, media_type="image/jpeg")


@router.post("/import")
async def import_files(request: Request, files: list[UploadFile] = File(...), source: str = Form(""),
                       license: str = Form("")):
    """Files he downloaded himself (MakerWorld / Printables / Thingiverse need his login): STL, 3MF, STEP or zips
    of them -> on the bench, assembled (core/studio_imports.py)."""
    require_owner(request)
    cfg = request.app.state.cfg
    got, total = [], 0
    for f in files[:20]:
        data = await f.read()
        total += len(data)
        if total > studio_imports.MAX_DOWNLOAD:
            raise HTTPException(413, "that's too much at once -- import the files a few at a time")
        try:
            got += studio_imports.unpack(f.filename or "upload", data)
        except studio_imports.StudioImportError as e:
            raise HTTPException(400, str(e))

    def work():
        studio.load(cfg)
        assets = studio_imports.ingest(got, source=source or ", ".join(f.filename or "" for f in files)[:300],
                                       license_=license)
        return studio.place_imports(cfg, assets)

    try:
        placed = await _run(work)
    except studio_imports.StudioImportError as e:
        raise HTTPException(400, str(e))
    except studio.StudioError as e:
        raise HTTPException(400, str(e))
    return {**placed, **(await _run(studio.state, cfg))}


@router.get("/designer")
async def designer_status(request: Request):
    """What the background designer (core/designer.py) is doing -- the web bench shows it as a banner."""
    require_owner(request)
    from ...core import designer
    return await _run(designer.status, request.app.state.cfg)
