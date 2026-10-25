"""The studio's instant voice lane (core/studio_voice.py)."""
from types import SimpleNamespace

import pytest

from assistant.core import studio, studio_voice as sv


@pytest.mark.parametrize("text,check", [
    ("make it 5 mm taller", lambda r: r["ops"][0] == {"op": "_grow", "axis": "z", "by": 5.0}),
    ("Jarvis, make this 2 millimeters thinner please", lambda r: r["ops"][0]["axis"] == "thin" and r["ops"][0]["by"] == -2),
    ("make it 40 wide", lambda r: r["ops"][0] == {"op": "_grow", "axis": "x", "to": 40.0}),
    ("move it left 10", lambda r: r["ops"][0]["by"] == [-10, 0, 0]),
    ("move this back by 2 cm", lambda r: r["ops"][0]["by"] == [0, 20, 0]),
    ("move it 3 mm up", lambda r: r["ops"][0]["by"] == [0, 0, 3]),
    ("rotate it", lambda r: r["ops"][0] == {"op": "rotate", "axis": "z", "deg": 90}),
    ("turn it over", lambda r: r["ops"][0]["axis"] == "x"),
    ("make it a hole", lambda r: r["ops"][0] == {"op": "hole", "on": True}),
    ("group these", lambda r: r["ops"][0] == {"op": "group"}),
    ("undo", lambda r: r["undo"]),
    ("add a cylinder", lambda r: r["ops"][0]["kind"] == "cylinder" and not r["needs_selection"]),
])
def test_parse(text, check):
    r = sv.parse(text)
    assert r is not None and check(r)


@pytest.mark.parametrize("text", ["add a brace where the two pieces meet", "mount a pi 5 on the floor",
                                  "what's the weather", "undo my last email"])
def test_parse_leaves_judgement_to_the_brain(text):
    assert sv.parse(text) is None


def test_handle_only_when_open_and_selected(tmp_path):
    cfg = SimpleNamespace(db_path=str(tmp_path / "j.db"), generated_media_path=str(tmp_path / "g"))
    studio.new_design(cfg, "v")
    pid = studio.edit(cfg, [{"op": "add", "kind": "box", "size": [20, 20, 20]}])["results"][0]["added"]
    studio._last_poll = 0
    assert sv.handle(cfg, "make it 5 mm taller") is None          # bench not open
    studio.mark_open()
    assert "Select" in sv.handle(cfg, "make it 5 mm taller")
    studio.set_selection(cfg, [pid])
    assert sv.handle(cfg, "make it 5 mm taller").startswith("5")
    assert next(p for p in studio.load(cfg)[1]["parts"] if p["id"] == pid)["size"][2] == 25
    assert sv.handle(cfg, "undo") == "Undone."
    assert next(p for p in studio.load(cfg)[1]["parts"] if p["id"] == pid)["size"][2] == 20
