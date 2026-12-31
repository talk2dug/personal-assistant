"""The rover fleet console link (core/fleet_link.py, routes/fleet.py, core/fleet_tools.py).

The console dials out to /api/fleet/ws and Jarvis's fleet tools are requests down that
socket. What matters: only a holder of the device key gets a socket; a tool call made on a
worker thread reaches the console and comes back with its answer or its error; no console
means an honest "not connected", never a hang; and a camera frame reaches the model as an
image, not as 30 KB of base64 text.
"""
import base64
import json
import os
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from assistant.core import business_db, db, fleet_tools
from assistant.core.fleet_link import hub
from assistant.web.app import create_app

KEY = "device-key"
JPEG = b"\xff\xd8\xff\xe0fakejpeg"


@dataclass
class FakeConfig:
    db_path: str
    claude_tools_api_key: str | None = "secret-token"
    device_api_key: str | None = KEY
    users: list = field(default_factory=list)
    timezone: str = "America/New_York"
    web_session_secret: str = "test-secret"
    ha_conversation_api_key: str | None = None


class FakeLLM:
    def chat(self, messages, tools=None, think=False):
        return {"role": "assistant", "content": "hi"}


@pytest.fixture
def client(tmp_path):
    path = str(tmp_path / "test.db")
    db.init_db(path)
    business_db.init_business_db(path)
    db.upsert_user(path, "111", "Dug", "owner")
    return TestClient(create_app(FakeConfig(db_path=path), FakeLLM(), era=None, calendar=None, static_dir=None))


def _answer(ws, results: dict):
    """Play the console: answer one request with results[op] (an Exception means an error)."""
    req = ws.receive_json()
    assert req["type"] == "req"
    r = results[req["op"]]
    if isinstance(r, Exception):
        ws.send_json({"type": "res", "id": req["id"], "ok": False, "error": str(r)})
    else:
        ws.send_json({"type": "res", "id": req["id"], "ok": True, "result": r(req["args"]) if callable(r) else r})
    return req


def _in_thread(fn):
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("v", fn()), daemon=True)
    t.start()
    return t, box


def test_wrong_key_gets_no_socket(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/fleet/ws?device=touch2", headers={"Authorization": "Bearer nope"}) as ws:
            ws.receive_text()
    assert not hub.connected()


def test_no_console_is_an_honest_error_not_a_hang():
    assert not hub.connected()
    out = json.loads(fleet_tools.handle("fleet_status", {}))
    assert "isn't connected" in out["error"]


def test_tool_call_round_trips_through_the_console(client):
    with client.websocket_connect("/api/fleet/ws?device=touch2", headers={"Authorization": f"Bearer {KEY}"}) as ws:
        ws.send_json({"type": "hello", "device": "touch2", "name": "fleet console",
                      "ops": ["fleet_status", "mission_active", "stop_all", "snapshot"]})
        ws.send_json({"type": "summary", "fleet": {"vehicles": [{"id": "scout1"}]}})
        t, box = _in_thread(lambda: fleet_tools.handle("fleet_status", {}))
        _answer(ws, {"fleet_status": {"vehicles": [{"id": "scout1", "battery": 12.4}]}})
        t.join(5)
        assert json.loads(box["v"])["vehicles"][0]["battery"] == 12.4
        assert hub.last_summary()["vehicles"][0]["id"] == "scout1"

        # start maps to mission_active with active=true; the console's error comes back as an error
        t, box = _in_thread(lambda: fleet_tools.handle("fleet_mission", {"action": "start", "vehicle": "scout1"}))
        req = _answer(ws, {"mission_active": RuntimeError("no mission stored")})
        t.join(5)
        assert req["args"] == {"vehicle": "scout1", "active": True}
        assert json.loads(box["v"])["error"] == "no mission stored"

        # an op the console didn't offer is refused before anything is sent
        out = json.loads(fleet_tools.handle("fleet_network", {}))
        assert "doesn't support" in out["error"]
    assert not hub.connected()


def test_disconnect_fails_a_waiting_call(client):
    with client.websocket_connect("/api/fleet/ws?device=touch2", headers={"Authorization": f"Bearer {KEY}"}) as ws:
        ws.send_json({"type": "hello", "device": "touch2", "ops": []})
        t, box = _in_thread(lambda: fleet_tools.handle("fleet_status", {}))
        assert ws.receive_json()["op"] == "fleet_status"
    t.join(5)
    assert "disconnected" in json.loads(box["v"])["error"]


def test_too_many_waypoints_never_reach_the_rover():
    out = json.loads(fleet_tools.handle("fleet_mission", {"action": "set", "waypoints": [[1, 2]] * 201}))
    assert "200" in out["error"]


def test_look_hands_the_frame_to_the_cli_as_an_image(client):
    with client.websocket_connect("/api/fleet/ws?device=touch2", headers={"Authorization": f"Bearer {KEY}"}) as ws:
        ws.send_json({"type": "hello", "device": "touch2", "ops": ["snapshot"]})
        b64 = base64.b64encode(JPEG).decode()
        t, box = _in_thread(lambda: client.post(
            "/api/tools/call", headers={"Authorization": "Bearer secret-token"},
            json={"name": "fleet_look", "arguments": {"vehicle": "scout1"}, "user_id": 1}).json())
        req = _answer(ws, {"snapshot": {"vehicle": "scout1", "jpeg_b64": b64, "position": [37.5, -77.4]}})
        t.join(10)
    assert req["args"]["show"] is True
    body = box["v"]
    assert body["image"] == {"data": b64, "mimeType": "image/jpeg"}
    text = json.loads(body["result"])
    assert text["position"] == [37.5, -77.4] and "_image_ref" not in text and "jpeg_b64" not in text


def test_small_model_routing_only_offers_fleet_tools_when_relevant():
    assert fleet_tools.select("what's the weather", route=True) == []
    assert fleet_tools.select("is the rover online", route=True) == fleet_tools.FLEET_TOOLS
    assert fleet_tools.select("what's the weather", route=False) == fleet_tools.FLEET_TOOLS


def test_engine_offers_and_dispatches_fleet_tools():
    from assistant.core import engine
    names = {t["function"]["name"] for t in engine.select_tools("hi", route=False)}
    assert fleet_tools.FLEET_TOOL_NAMES <= names
    out = json.loads(engine._dispatch_tool_call(":memory:", "America/New_York", 1, "fleet_stop_all", {}, None, None))
    assert "isn't connected" in out["error"]


BRIDGE = str(Path(__file__).resolve().parents[1] / "assistant" / "mcp_bridge.py")


def test_bridge_passes_an_image_through_as_an_mcp_image_block(tmp_path):
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            data = json.dumps({"result": "{\"vehicle\": \"scout1\"}",
                               "image": {"data": "QUJD", "mimeType": "image/jpeg"}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    schema = tmp_path / "tools.json"
    schema.write_text(json.dumps(fleet_tools.FLEET_TOOLS), encoding="utf-8")
    env = dict(os.environ, JARVIS_TOOLS_SCHEMA=str(schema), JARVIS_TOOLS_TOKEN="t", JARVIS_USER_ID="1",
               JARVIS_TOOLS_URL=f"http://127.0.0.1:{srv.server_port}/api/tools/call")
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "fleet_look", "arguments": {}}}
    proc = subprocess.run([sys.executable, BRIDGE], input=json.dumps(req) + "\n", capture_output=True,
                          text=True, env=env, timeout=60)
    srv.shutdown()
    content = json.loads(proc.stdout.splitlines()[0])["result"]["content"]
    assert content[0] == {"type": "text", "text": "{\"vehicle\": \"scout1\"}"}
    assert content[1] == {"type": "image", "data": "QUJD", "mimeType": "image/jpeg"}
