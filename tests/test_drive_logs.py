"""Drive logs from the phone's directions (routes/drive_logs.py)."""
from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient

from assistant.config import UserConfig
from assistant.core import db, paired_devices
from assistant.web.app import create_app


@dataclass
class FakeConfig:
    db_path: str
    generated_media_path: str
    users: list = field(default_factory=list)
    timezone: str = "America/New_York"
    web_session_secret: str = "test-secret"
    device_api_key: str = "device-secret"


class FakeLLM:
    def chat(self, messages, tools=None, think=False):
        return {"role": "assistant", "content": "Sir."}


@pytest.fixture
def setup(tmp_path):
    path = str(tmp_path / "test.db")
    db.init_db(path)
    db.upsert_user(path, "111", "Dug", "owner")
    owner = db.get_user_by_chat_id(path, "111")["id"]
    cfg = FakeConfig(db_path=path, generated_media_path=str(tmp_path / "generated"), users=[
        UserConfig(telegram_chat_id="111", display_name="Dug", role="owner", web_password="ownerpass")])
    app = create_app(cfg, FakeLLM(), era=None, calendar=None, static_dir=None)
    token = paired_devices.issue_token(path, owner, "iPhone")
    return TestClient(app), {"Authorization": f"Bearer {token}"}, tmp_path


def test_saves_and_lists_a_drive(setup):
    client, auth, tmp = setup
    body = b'{"type":"route"}\n{"type":"fix","lat":37.5}\n'
    r = client.post("/api/headset/drive-logs/20261201-085835-work", content=body, headers=auth)
    assert r.status_code == 200 and r.json()["bytes"] == len(body)
    assert (tmp / "generated" / "drive_logs" / "20261201-085835-work.jsonl").read_bytes() == body
    assert client.get("/api/headset/drive-logs", headers=auth).json()["logs"] == [
        {"name": "20261201-085835-work", "bytes": len(body)}]


def test_refuses_strangers_and_bad_names(setup):
    client, auth, _ = setup
    assert client.post("/api/headset/drive-logs/20261201-085835", content=b"x").status_code == 401
    for name in ("..%2Fx", "drive", "20261201-085835-Work!"):
        assert client.post(f"/api/headset/drive-logs/{name}", content=b"x", headers=auth).status_code in (400, 404), name
