"""His 3D printers on the board (core/printers.py has the story)."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from ...core import print_farm, print_watch, printers
from ..auth import require_owner

router = APIRouter(prefix="/api/printers", tags=["printers"])


def _printer(request: Request, name: str) -> dict:
    printer = printers.find(request.app.state.cfg.db_path, name)
    if printer is None:
        raise HTTPException(404, "no such printer")
    return printer


def _farm_view(db_path: str, row: dict) -> dict:
    job = print_farm.get_job(db_path, row["job_id"]) if row.get("job_id") else None
    checks = print_watch.recent(db_path, row["name"], limit=1)
    return {"camera": bool(row.get("camera")), "last_seen": row.get("last_seen"),
            "filament": row.get("material"), "bed_clear": bool(row.get("bed_clear")),
            "job": ({k: job[k] for k in ("id", "name", "status", "step", "est_min", "filament_g")} if job else None),
            "watch": checks[0] if checks else None}


@router.get("")
def fleet(request: Request):
    require_owner(request)
    db_path = request.app.state.cfg.db_path
    known = {p["name"]: p for p in printers.all_printers(db_path)}
    return {"printers": [st | _farm_view(db_path, known.get(st["name"], {"name": st["name"]}))
                         for st in printers.fleet(db_path)],
            "materials": list(print_farm.MATERIALS)}


@router.get("/queue")
def queue(request: Request, recent: bool = False):
    require_owner(request)
    return {"jobs": print_farm.jobs(request.app.state.cfg.db_path, active_only=not recent, limit=40)}


class NewJob(BaseModel):
    model: str
    material: str | None = None
    quality: str = "standard"
    copies: int = 1
    where: str = "any"
    priority: int = 0
    printer: str | None = None
    settings: dict | None = None


@router.post("/queue")
def add_to_queue(body: NewJob, request: Request):
    require_owner(request)
    db_path = request.app.state.cfg.db_path
    found = print_farm.resolve_model(db_path, body.model)
    if found is None:
        raise HTTPException(404, f"no model matching {body.model!r}")
    try:
        return print_farm.add_job(db_path, found["path"], name=found["name"], material=body.material,
                                  quality=body.quality, copies=body.copies, location=body.where,
                                  priority=body.priority, printer=body.printer, settings=body.settings)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class JobSettings(BaseModel):
    job_ids: list[int] = []
    all_queued: bool = False
    settings: dict = {}
    material: str | None = None
    quality: str | None = None
    printer: str | None = None


@router.post("/queue/settings")
def queue_settings(body: JobSettings, request: Request):
    """Change how queued jobs will print (print_farm.set_job_settings)."""
    require_owner(request)
    db_path = request.app.state.cfg.db_path
    ids = body.job_ids or ([j["id"] for j in print_farm.jobs(db_path) if j["status"] == "queued"] if body.all_queued else [])
    try:
        return {"jobs": print_farm.set_job_settings(db_path, ids, body.settings, body.material, body.quality, body.printer)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/defaults")
def defaults(request: Request):
    require_owner(request)
    return {"defaults": print_farm.print_defaults(request.app.state.cfg.db_path), "base": print_farm.BASE_SETTINGS,
            "choices": {"adhesion": print_farm.ADHESION, "supports": print_farm.SUPPORTS, "orient": print_farm.ORIENTS,
                        "quality": print_farm.QUALITIES, "materials": print_farm.MATERIALS}}


class NewDefaults(BaseModel):
    material: str = "*"
    settings: dict = {}


@router.post("/defaults")
def set_defaults(body: NewDefaults, request: Request):
    require_owner(request)
    try:
        return {"defaults": print_farm.set_print_defaults(request.app.state.cfg.db_path, body.material, body.settings)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.delete("/queue/{job_id}")
def drop_job(job_id: int, request: Request):
    require_owner(request)
    try:
        return print_farm.cancel_job(request.app.state.cfg.db_path, job_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/{name}/bed-clear")
def bed_clear(name: str, request: Request):
    """He has taken the part off: the farm may start the next job on it."""
    require_owner(request)
    printer = _printer(request, name)
    if printer.get("job_id") or printer.get("state") in ("printing", "paused"):
        raise HTTPException(409, f"{printer['name']} is busy")
    print_farm.set_bed_clear(request.app.state.cfg.db_path, printer["name"])
    return {"ok": True}


class Filament(BaseModel):
    material: str


@router.post("/{name}/filament")
def filament(name: str, body: Filament, request: Request):
    require_owner(request)
    printer = _printer(request, name)
    try:
        return {"filament": print_farm.set_material(request.app.state.cfg.db_path, printer["name"], body.material)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/{name}/snapshot")
def snapshot(name: str, request: Request):
    require_owner(request)
    jpeg = printers.snapshot(_printer(request, name))
    if jpeg is None:
        raise HTTPException(404, "no camera on this printer yet")
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


class Action(BaseModel):
    action: str


@router.post("/{name}/action")
def action(name: str, body: Action, request: Request):
    """The board's pause / resume / cancel buttons (cancel asks "are you sure" in the page).
    Starting a print stays in chat, where Jarvis asks for his yes and names the file."""
    require_owner(request)
    if body.action not in ("pause", "resume", "cancel"):
        raise HTTPException(400, "pause, resume or cancel")
    printer = _printer(request, name)
    try:
        return printers.act(printer["host"], body.action)
    except Exception as exc:                                        # noqa: BLE001
        raise HTTPException(502, f"{printer['name']} didn't take it: {exc}")
