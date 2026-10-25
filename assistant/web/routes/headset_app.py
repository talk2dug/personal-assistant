"""Over-the-air updates for the Quest app, under /api/headset/app.

The headset reaches Jarvis over Tailscale from anywhere, so the same path that carries its voice
carries its new builds: JarvisBuild writes the APK plus a jarvis.apk.json sidecar (version code,
size, sha256) once a build succeeds, the app asks /latest, and if the build is newer than its own
it downloads /apk, checks the hash and installs itself. A build in progress is never offered: the
sidecar is written last, and the file's size has to match it.
"""
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ..auth import require_owner

router = APIRouter(prefix="/api/headset/app", tags=["headset"])

DEFAULT_APK = "C:/Android/builds/jarvis.apk"


def _apk(cfg) -> Path:
    return Path(getattr(cfg, "quest_apk_path", None) or DEFAULT_APK)


def latest(apk: Path) -> dict | None:
    """The finished build on disk, or None while there isn't one (or one is being written)."""
    try:
        info = json.loads(apk.with_name(apk.name + ".json").read_text(encoding="utf-8"))
        if apk.stat().st_size != int(info["size"]):
            return None
        return {"version_code": int(info["version_code"]), "version_name": str(info.get("version_name", "")),
                "built": str(info.get("built", "")), "size": int(info["size"]), "sha256": str(info["sha256"]),
                "dev": bool(info.get("dev", False))}
    except (OSError, ValueError, KeyError, TypeError):
        return None


@router.get("/latest")
async def get_latest(request: Request):
    require_owner(request)
    info = latest(_apk(request.app.state.cfg))
    if info is None:
        raise HTTPException(404, "no finished build")
    return info


@router.get("/apk")
async def get_apk(request: Request):
    require_owner(request)
    apk = _apk(request.app.state.cfg)
    if latest(apk) is None:
        raise HTTPException(404, "no finished build")
    return FileResponse(apk, media_type="application/vnd.android.package-archive", filename="jarvis.apk")
