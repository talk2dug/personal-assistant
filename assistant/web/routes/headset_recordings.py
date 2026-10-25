"""Headset recordings arrive here, under /api/headset/recordings.

The Quest records what Jack sees (HeadsetRecorder.cs: passthrough + Jarvis's panels, his voice and
Jarvis's) to an MP4 on the headset, then uploads it when he stops. It lands in
<generated>/recordings, named by when it was made. The headset never uploads a recording made
while the private library was open -- it throws those away itself.
"""
import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from ..auth import require_owner

router = APIRouter(prefix="/api/headset/recordings", tags=["headset"])

MAX_BYTES = 4 * 1024 ** 3


def folder(cfg) -> Path:
    return Path(getattr(cfg, "generated_media_path", None) or "generated") / "recordings"


@router.post("")
async def upload(request: Request):
    require_owner(request)
    out_dir = folder(request.app.state.cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = datetime.datetime.now().strftime("Quest %Y-%m-%d %H.%M.%S.mp4")
    dest = out_dir / name
    part = dest.with_suffix(".part")
    size = 0
    try:
        with open(part, "wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, "recording too large")
                f.write(chunk)
        if size == 0:
            raise HTTPException(400, "empty recording")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    return {"name": name, "path": str(dest.resolve()), "bytes": size}
