"""Browser-side failures, written into the web log.

The board is a single-page app: when a component throws, React unmounts the tree and
the screen goes to its dark background with nothing on the server to say why. The page
(components/ErrorBoundary.jsx and the window error hooks in main.jsx) posts what broke
here so the next "it went black" comes with a stack trace instead of a guess.
"""
import logging

from fastapi import APIRouter, Request

from assistant.web.auth import require_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["client-log"])


def _clip(value, n: int) -> str:
    return str(value or "")[:n]


@router.post("/client-error")
async def client_error(request: Request):
    require_user(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    logger.warning(
        "client error [%s] %s | where=%s | url=%s | ua=%s\n%s",
        _clip(body.get("kind"), 40), _clip(body.get("message"), 500), _clip(body.get("where"), 200),
        _clip(body.get("url"), 300), _clip(request.headers.get("user-agent"), 200), _clip(body.get("stack"), 4000),
    )
    return {"ok": True}
