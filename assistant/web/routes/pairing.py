"""Pairing personal devices (the Quest headset) to the owner -- see core/paired_devices.py.

The device-side calls take no login, because the device has nothing to log in with yet:
/request opens a ten-minute request and returns the code to show, /poll collects the token
once the owner has approved. Approving, listing and revoking are owner-session only.
"""
import ipaddress

from fastapi import APIRouter, HTTPException, Request

from ...core import paired_devices
from ..auth import require_owner

router = APIRouter(prefix="/api/pair", tags=["pairing"])


# Only devices already on Jack's tailnet (or this machine) may even ask: a guest on the home
# Wi-Fi can't put a code in front of him. The tailnet's access rules decide who reaches us there.
_ALLOWED = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("127.0.0.0/8"),
            ipaddress.ip_network("fd7a:115c:a1e0::/48"), ipaddress.ip_network("::1/128")]


def _from_tailnet(request: Request) -> bool:
    try:
        ip = ipaddress.ip_address(request.client.host)
    except (AttributeError, ValueError):
        return False
    return any(ip in net for net in _ALLOWED)


@router.post("/request")
async def request_pairing(request: Request):
    if not _from_tailnet(request):
        raise HTTPException(403, "pairing is only offered over Tailscale")
    body = await request.json()
    try:
        return paired_devices.request_pairing(request.app.state.cfg.db_path, body.get("name") or "")
    except paired_devices.PairingError as e:
        raise HTTPException(429, str(e))


@router.post("/poll")
async def poll(request: Request):
    body = await request.json()
    try:
        request_id = int(body.get("request_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "request_id is required")
    return paired_devices.poll(request.app.state.cfg.db_path, request_id, body.get("poll_secret") or "")


@router.get("/pending")
async def pending(request: Request):
    require_owner(request)
    return {"requests": paired_devices.pending_requests(request.app.state.cfg.db_path)}


@router.post("/approve")
async def approve(request: Request):
    user = require_owner(request)
    body = await request.json()
    name = paired_devices.approve(request.app.state.cfg.db_path, body.get("code"), user["id"])
    if name is None:
        raise HTTPException(404, "no pairing request with that code (they last ten minutes)")
    return {"ok": True, "name": name}


@router.get("/devices")
async def devices(request: Request):
    user = require_owner(request)
    return {"devices": paired_devices.list_devices(request.app.state.cfg.db_path, user["id"])}


@router.delete("/devices/{device_id}")
async def revoke(device_id: int, request: Request):
    user = require_owner(request)
    if not paired_devices.revoke(request.app.state.cfg.db_path, user["id"], device_id):
        raise HTTPException(404, "no such device")
    return {"ok": True}
