"""The master off switch for outgoing texts (cellular.OUTBOUND_ENABLED, 2026-12-29)."""
import sqlite3

import pytest

from assistant.core import cellular


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    cellular.init_cellular_db(path)
    monkeypatch.setattr(cellular, "OUTBOUND_ENABLED", False)
    return path


def statuses(db):
    return sqlite3.connect(db).execute("select text, status from sms_messages order by id").fetchall()


def test_off_blocks_new_and_already_queued_texts(db, monkeypatch):
    monkeypatch.setattr(cellular, "OUTBOUND_ENABLED", True)
    cellular.queue_outbound(db, "+15550001111", "queued before the switch")
    monkeypatch.setattr(cellular, "OUTBOUND_ENABLED", False)
    cellular.queue_outbound(db, "+15550001111", "Wake up now")
    assert cellular.pending_outbound(db) == []          # the Pi gets nothing to send
    assert statuses(db) == [("queued before the switch", "blocked"), ("Wake up now", "blocked")]


def test_off_is_the_default():
    import importlib
    assert importlib.reload(cellular).OUTBOUND_ENABLED is False


def test_on_sends(db, monkeypatch):
    monkeypatch.setattr(cellular, "OUTBOUND_ENABLED", True)
    cellular.queue_outbound(db, "+15550001111", "hello")
    assert [m["text"] for m in cellular.pending_outbound(db)] == ["hello"]
