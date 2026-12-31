"""The rover fleet console's socket (core/fleet_link.py).

/api/fleet/ws      the console dials out to here and holds the socket open (device key auth)
/api/fleet/status  which consoles are connected (device key auth)
"""
import secrets

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from ...core.fleet_link import hub

router = APIRouter(prefix="/api/fleet", tags=["fleet"])


def _key_ok(cfg, auth_header: str, query_key: str) -> bool:
    key = getattr(cfg, "device_api_key", None)
    supplied = (auth_header or "").removeprefix("Bearer ").strip() or (query_key or "")
    return bool(key and supplied and secrets.compare_digest(supplied, key))


@router.websocket("/ws")
async def console_socket(ws: WebSocket):
    cfg = ws.app.state.cfg
    if not _key_ok(cfg, ws.headers.get("authorization", ""), ws.query_params.get("key", "")):
        await ws.close(code=4401)
        return
    device = (ws.query_params.get("device") or "fleet").strip()[:40] or "fleet"
    await ws.accept()
    try:
        await hub.serve(ws, device)
    except WebSocketDisconnect:
        pass


@router.get("/status")
async def status(request: Request):
    if not _key_ok(request.app.state.cfg, request.headers.get("authorization", ""),
                   request.query_params.get("key", "")):
        raise HTTPException(401, "invalid device key")
    return hub.status()
