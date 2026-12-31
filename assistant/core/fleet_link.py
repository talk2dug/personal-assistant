"""The rover fleet console's link to Jarvis (touch2, Rover_Jarvis/fleetdeck).

The console sits on the rover field network (JARVIS_Rovers, 192.168.8.0/24) behind whatever
uplink it has -- the house Wi-Fi, Starlink or a phone hotspot -- so Jarvis can't dial in to it.
It dials out instead: fleetdeck/jarvis_link.py opens a WebSocket to /api/fleet/ws with the
device key and keeps it open. Over that socket:

  console -> Jarvis  {"type":"hello","device":"touch2","name":"fleet console","ops":[...]}
                     {"type":"summary","fleet":{...}}           every ~5 s
                     {"type":"res","id":n,"ok":true,"result":{...}} | {"type":"res","id":n,"ok":false,"error":"..."}
  Jarvis -> console  {"type":"req","id":n,"op":"<op>","args":{...}}

FleetHub is the one process-wide holder of those sockets. Tool calls run on executor threads
(routes/tools.py, the Ollama hop loop), so call() is thread-safe and blocks the calling thread
on a future scheduled onto the event loop that owns the socket.
"""
import asyncio
import itertools
import json
import logging
import threading
import time

logger = logging.getLogger(__name__)

# A summary older than this means the console stopped talking even if the socket looks open.
SUMMARY_STALE_S = 30


class FleetUnavailable(RuntimeError):
    """No console is connected, or it didn't answer; the message is fit to say aloud."""


class _Console:
    def __init__(self, device: str, ws, loop: asyncio.AbstractEventLoop):
        self.device = device
        self.ws = ws
        self.loop = loop
        self.name = device
        self.ops: list[str] = []
        self.connected_at = time.time()
        self.summary: dict | None = None
        self.summary_at = 0.0
        self.pending: dict[int, asyncio.Future] = {}


class FleetHub:
    def __init__(self):
        self._lock = threading.Lock()
        self._consoles: dict[str, _Console] = {}
        self._ids = itertools.count(1)

    # ---- socket side (runs on the event loop) -------------------------------------------
    async def serve(self, ws, device: str) -> None:
        """Own one accepted console socket until it closes. ws is a Starlette WebSocket."""
        con = _Console(device, ws, asyncio.get_running_loop())
        with self._lock:
            old = self._consoles.get(device)
            self._consoles[device] = con
        if old is not None:
            self._fail_pending(old, "the console reconnected")
        logger.info("fleet console %s connected", device)
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    self._on_message(con, msg)
        finally:
            with self._lock:
                if self._consoles.get(device) is con:
                    del self._consoles[device]
            self._fail_pending(con, "the console disconnected")
            logger.info("fleet console %s disconnected", device)

    def _on_message(self, con: _Console, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "hello":
            con.name = str(msg.get("name") or con.device)
            con.ops = [str(o) for o in (msg.get("ops") or [])]
        elif kind == "summary":
            con.summary = msg.get("fleet") if isinstance(msg.get("fleet"), dict) else None
            con.summary_at = time.time()
        elif kind == "res":
            fut = con.pending.pop(msg.get("id"), None)
            if fut is not None and not fut.done():
                if msg.get("ok"):
                    fut.set_result(msg.get("result"))
                else:
                    fut.set_exception(FleetUnavailable(str(msg.get("error") or "the console reported an error")))

    @staticmethod
    def _fail_pending(con: _Console, why: str) -> None:
        def fail():
            for fut in con.pending.values():
                if not fut.done():
                    fut.set_exception(FleetUnavailable(why))
            con.pending.clear()
        try:
            con.loop.call_soon_threadsafe(fail)
        except RuntimeError:            # loop already closed
            pass

    async def _request(self, con: _Console, op: str, args: dict, timeout: float):
        rid = next(self._ids)
        fut = con.loop.create_future()
        con.pending[rid] = fut
        try:
            await con.ws.send_text(json.dumps({"type": "req", "id": rid, "op": op, "args": args}))
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise FleetUnavailable(f"the fleet console didn't answer {op} within {timeout:.0f} s") from None
        finally:
            con.pending.pop(rid, None)

    # ---- caller side (any thread except the console's loop) -----------------------------
    def console(self, device: str | None = None) -> _Console | None:
        with self._lock:
            if device:
                return self._consoles.get(device)
            if not self._consoles:
                return None
            return max(self._consoles.values(), key=lambda c: c.connected_at)

    def connected(self) -> bool:
        return self.console() is not None

    def status(self) -> dict:
        with self._lock:
            cons = list(self._consoles.values())
        now = time.time()
        return {"consoles": [{
            "device": c.device, "name": c.name, "ops": c.ops,
            "connected_s": round(now - c.connected_at),
            "summary_age_s": round(now - c.summary_at) if c.summary_at else None,
        } for c in cons]}

    def last_summary(self, device: str | None = None) -> dict | None:
        con = self.console(device)
        if con is None or con.summary is None or time.time() - con.summary_at > SUMMARY_STALE_S:
            return None
        return con.summary

    def call(self, op: str, args: dict | None = None, timeout: float = 20.0, device: str | None = None):
        con = self.console(device)
        if con is None:
            raise FleetUnavailable("the fleet console isn't connected to Jarvis -- it may be off, or has no "
                                   "internet uplink right now")
        if con.ops and op not in con.ops:
            raise FleetUnavailable(f"the fleet console doesn't support {op!r} (it offers: {', '.join(con.ops)})")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is con.loop:     # would deadlock: the loop can't serve the reply while we block it
            raise RuntimeError("FleetHub.call must not run on the console's event loop thread")
        cf = asyncio.run_coroutine_threadsafe(self._request(con, op, args or {}, timeout), con.loop)
        try:
            return cf.result(timeout + 2)
        except FleetUnavailable:
            raise
        except TimeoutError:
            cf.cancel()
            raise FleetUnavailable(f"the fleet console didn't answer {op}") from None


hub = FleetHub()
