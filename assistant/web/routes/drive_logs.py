"""Drive logs from the iPhone's turn-by-turn directions (ios_app/Jarvis/DriveLog.swift).

One JSON-lines file per drive: the route's steps (instructions and geometry), then every GPS
fix with what the guidance made of it, and every prompt spoken. The phone keeps its own copy
and posts it here when the drive ends, so a drive that went wrong can be replayed through
Guidance.swift on the Mac (ios_app/tools/drive_sim) instead of guessed at.

Saved to <generated>/drive_logs/<name>.jsonl.
"""
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from ..auth import require_owner

router = APIRouter(prefix="/api/headset/drive-logs", tags=["headset"])

MAX_BYTES = 64 * 1024 ** 2
_NAME = re.compile(r"^\d{8}-\d{6}(-[a-z0-9-]{1,40})?$")


def folder(cfg) -> Path:
    return Path(getattr(cfg, "generated_media_path", None) or "generated") / "drive_logs"


@router.post("/{name}")
async def upload(name: str, request: Request):
    require_owner(request)
    if not _NAME.match(name):
        raise HTTPException(400, "bad name")
    target = folder(request.app.state.cfg)
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{name}.jsonl"
    partial = path.with_suffix(".part")
    size = 0
    with partial.open("wb") as out:
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_BYTES:
                out.close()
                partial.unlink(missing_ok=True)
                raise HTTPException(413, "too big")
            out.write(chunk)
    partial.replace(path)
    return {"ok": True, "name": name, "bytes": size}


@router.get("")
async def list_logs(request: Request):
    require_owner(request)
    target = folder(request.app.state.cfg)
    files = sorted(target.glob("*.jsonl"), reverse=True) if target.is_dir() else []
    return {"logs": [{"name": f.stem, "bytes": f.stat().st_size} for f in files[:50]]}
