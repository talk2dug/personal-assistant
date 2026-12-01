"""Vault notes for the phone's teleprompter (routes/vault_notes.py)."""
import os
from dataclasses import dataclass, field
from types import SimpleNamespace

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
    vault = tmp_path / "vault"
    (vault / "02-Projects").mkdir(parents=True)
    (vault / "04-Journal").mkdir()
    (vault / "02-Projects" / "Q4 Review Talk.md").write_text(
        "---\ntags: [talk]\ncreated: 2026-11-30\n---\n# Q4 Review\n\n- Revenue up 12%\n", encoding="utf-8")
    (vault / "04-Journal" / "Monday.md").write_text("Prepped the Q4 slides.\n", encoding="utf-8")
    (vault / "02-Projects" / "_Index.md").write_text("index\n", encoding="utf-8")
    os.utime(vault / "02-Projects" / "Q4 Review Talk.md", (1, 1))     # oldest
    (tmp_path / "secret.md").write_text("outside the vault\n", encoding="utf-8")
    cfg = FakeConfig(db_path=path, generated_media_path=str(tmp_path / "generated"), users=[
        UserConfig(telegram_chat_id="111", display_name="Dug", role="owner", web_password="ownerpass")])
    obsidian = SimpleNamespace(mcp_client=SimpleNamespace(vault_path=str(vault)))
    app = create_app(cfg, FakeLLM(), era=None, calendar=None, static_dir=None, obsidian=obsidian)
    token = paired_devices.issue_token(path, owner, "iPhone")
    return TestClient(app), {"Authorization": f"Bearer {token}"}


def test_lists_recent_and_searches(setup):
    client, auth = setup
    notes = client.get("/api/headset/notes", headers=auth).json()["notes"]
    assert [n["path"] for n in notes] == ["04-Journal/Monday", "02-Projects/Q4 Review Talk"]   # newest first, no _Index
    hits = client.get("/api/headset/notes?q=q4", headers=auth).json()["notes"]
    assert [n["title"] for n in hits] == ["Q4 Review Talk", "Monday"]        # title matches before text matches


def test_reads_a_note_without_frontmatter(setup):
    client, auth = setup
    note = client.get("/api/headset/notes/read", params={"path": "02-Projects/Q4 Review Talk"}, headers=auth).json()
    assert note["text"] == "# Q4 Review\n\n- Revenue up 12%\n" and note["folder"] == "02-Projects"


def test_refuses_strangers_and_escapes(setup):
    client, auth = setup
    assert client.get("/api/headset/notes").status_code == 401
    for path in ("../secret", "02-Projects/../../secret", "02-Projects/_Index", "nope"):
        assert client.get("/api/headset/notes/read", params={"path": path}, headers=auth).status_code == 404, path
