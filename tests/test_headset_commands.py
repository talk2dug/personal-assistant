"""headset_command: Jarvis runs the headset's own commands when the voice matcher missed them."""
import json

import pytest

from assistant.core import db, engine, headset_commands


@pytest.fixture(autouse=True)
def clean():
    headset_commands._sessions.clear()
    headset_commands._queued.clear()
    yield
    headset_commands._sessions.clear()
    headset_commands._queued.clear()


def test_only_while_hes_in_the_headset():
    r = headset_commands.queue(1, "mat_setup")
    assert r["ok"] is False and "isn't in the headset" in r["error"]
    headset_commands.connected(1)
    assert headset_commands.queue(1, "mat_setup", "build")["ok"] is True
    assert headset_commands.drain(1) == ["mat_setup:build"]
    assert headset_commands.drain(1) == []


def test_unknown_commands_and_stray_arguments_are_refused():
    headset_commands.connected(1)
    assert headset_commands.queue(1, "activate_mat")["ok"] is False
    assert headset_commands.queue(1, "mat_show", "2")["ok"] is False
    assert headset_commands.drain(1) == []


def test_leaving_the_headset_drops_what_was_queued():
    headset_commands.connected(1)
    headset_commands.queue(1, "mat_show")
    headset_commands.disconnected(1)
    headset_commands.connected(1)
    assert headset_commands.drain(1) == []


def test_two_sessions_one_closing_keeps_the_other():
    headset_commands.connected(1)
    headset_commands.connected(1)
    headset_commands.disconnected(1)
    assert headset_commands.queue(1, "mat_show")["ok"] is True


def test_the_tool_is_always_offered_and_dispatches(tmp_path):
    path = str(tmp_path / "t.db")
    db.init_db(path)
    assert [t["function"]["name"] for t in engine.HEADSET_TOOLS] == ["headset_command"]
    headset_commands.connected(7)
    out = json.loads(engine._dispatch_tool_call(path, "UTC", 7, "headset_command",
                                                {"command": "mat_forget"}, era=None, calendar=None))
    assert out["ok"] is True and headset_commands.drain(7) == ["mat_forget"]
