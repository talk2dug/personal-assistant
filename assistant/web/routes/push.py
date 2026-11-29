"""Push notification registration for the Jarvis iPhone app (core/apns.py).

Under /api/headset/ so the paired-device token authenticates it (web/auth.py), and tied to
the calling device, so revoking that pairing also stops its notifications.
"""
from fastapi import APIRouter, HTTPException, Request

from ...core import apns, paired_devices
from ..auth import require_owner

router = APIRouter(prefix="/api/headset/push", tags=["push"])


def _device_id(request: Request) -> int:
    require_owner(request)
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    device = paired_devices.resolve_token(request.app.state.cfg.db_path, token) if token else None
    if device is None:
        raise HTTPException(400, "register from a paired device")
    return device["device_id"]


@router.post("/register")
async def register(request: Request):
    device_id = _device_id(request)
    body = await request.json()
    try:
        apns.register(request.app.state.cfg.db_path, device_id, body.get("token") or "",
                      body.get("environment") or "production")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/test")
async def test(request: Request):
    """Send this phone one notification, to check the whole path end to end."""
    device_id = _device_id(request)
    cfg = request.app.state.cfg
    import asyncio
    why = await asyncio.get_running_loop().run_in_executor(None, apns.diagnose, cfg, device_id)
    if why:
        raise HTTPException(503, why)
    return {"ok": True}
