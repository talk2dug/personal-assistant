"""The design-specialist layer: holes that cut what they're in, code-part checks, the parts library,
design projects. No Claude and no CAD worker -- those are exercised live."""
from types import SimpleNamespace

import numpy as np
import pytest
from manifold3d import Manifold

from assistant.core import design_projects, studio, studio_code, studio_parts


def _doc():
    return {"schema": studio.SCHEMA, "name": "t", "units": "mm", "bench": [600, 400], "next": 1, "parts": [], "groups": {}}


def test_hole_into_cuts_the_target_from_its_top():
    d, r = studio.apply_ops(_doc(), [{"op": "add", "kind": "cylinder", "size": [120, 120, 8], "name": "plate"},
                                     {"op": "add", "kind": "box", "size": [23, 12, 5], "into": "p1", "offset": [40, 0]}])
    plate, hole = d["parts"]
    assert hole["role"] == "hole" and hole["group"] == plate["group"]
    assert hole["pos"][2] == pytest.approx(8 - 5 + 0.01)
    body = next(b for b in studio.bodies(d) if b["role"] == "body")
    assert studio.body_geom(body).volume() < studio.part_geom(plate).volume() - 23 * 12 * 4.9
    assert studio._checks(d) == []


def test_hole_on_a_part_cuts_into_it_and_hexapod_mistake_is_flagged():
    # 2026-10-25: pockets "on" pucks grouped with the puck only -- the plate was never cut.
    d, _ = studio.apply_ops(_doc(), [{"op": "add", "kind": "cylinder", "size": [120, 120, 8], "name": "plate"},
                                     {"op": "add", "kind": "cylinder", "size": [10, 10, 4], "at": [50, 0, 8], "name": "puck"},
                                     {"op": "add", "kind": "box", "size": [23, 12.5, 22], "on": "p2", "hole": True}])
    assert any("nothing left" in w for w in studio._checks(d))


def test_loose_hole_and_hole_that_misses_are_warned():
    d, _ = studio.apply_ops(_doc(), [{"op": "add", "kind": "box", "size": [20, 20, 5], "name": "block"},
                                     {"op": "add", "kind": "box", "size": [4, 4, 4], "at": [100, 0], "hole": True, "name": "stray"}])
    assert any("isn't in any part's group" in w for w in studio._checks(d))
    d, _ = studio.apply_ops(d, [{"op": "cut", "target": "p1", "ids": ["p2"]}])
    assert any("cuts nothing" in w for w in studio._checks(d))


@pytest.mark.parametrize("script, why", [
    ("import os\nresult = Box(1, 1, 1)", "imported"),
    ("result = open('x')", "open"),
    ("result = Box(1, 1, 1).__class__", "underscore"),
    ("x = Box(1, 1, 1)", "result"),
    ("result = eval('1')", "eval"),
    ("result = export_stl(Box(1,1,1), 'x')", "export_stl"),
])
def test_code_part_scripts_are_checked(script, why):
    with pytest.raises(studio_code.CodeError, match=why):
        studio_code.check(script)


def test_t_junctions_are_closed():
    # A unit cube whose top is split at an edge midpoint the side face doesn't have: a crack.
    v = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1], [0.5, 1, 1]], float)
    t = np.array([[0, 2, 1], [0, 3, 2], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6],
                  [3, 0, 4], [3, 4, 7], [4, 5, 6], [4, 6, 8], [4, 8, 7]])
    m = studio_code._to_manifold(v, t)
    assert m.volume() == pytest.approx(1.0, abs=1e-4)


SERVO = {"id": "test-servo", "name": "Test servo", "category": "servo", "summary": "a servo",
         "dims": {"length": 40, "width": 20, "height": 36},
         "envelope": [{"kind": "box", "size": [40, 20, 36], "at": [0, 0, 0], "label": "body"},
                      {"kind": "cylinder", "size": [6, 6, 4], "at": [10, 0, 36], "label": "shaft"}],
         "cutout": [{"kind": "box", "size": [40.6, 20.6, 36.6], "at": [0, 0, -0.3], "label": "pocket"}],
         "attach_points": [{"name": "shaft", "at": [10, 0, 40], "axis": "z"}],
         "sources": [{"title": "datasheet", "url": "https://example.com"}], "confidence": "datasheet"}


def test_parts_library_validate_save_find_and_measure(tmp_path):
    db = str(tmp_path / "t.db")
    part = studio_parts.save(db, SERVO)
    assert part["id"] == "test-servo" and part["status"] == "ready"
    assert studio_parts.find(db, "servo")[0]["id"] == "test-servo"
    with pytest.raises(ValueError):
        studio_parts.validate({**SERVO, "envelope": [{"kind": "torus", "size": [1, 1, 1]}]})
    with pytest.raises(ValueError):
        studio_parts.validate({**SERVO, "envelope": [{"kind": "box", "size": [0, 1, 1]}]})
    m = studio_parts.set_dims(db, "test-servo", {"length": 40.4, "width": 20.1, "height": 36.2})
    assert m["spec"]["dims"]["length"] == 40.4 and m["confidence"] == "measured"


def test_place_part_and_pocket(tmp_path):
    db = str(tmp_path / "t.db")
    studio_parts.save(db, SERVO)
    cfg = SimpleNamespace(db_path=db, generated_media_path=str(tmp_path))
    d, r = studio.apply_ops(_doc(), [{"op": "add", "kind": "box", "size": [70, 40, 20], "name": "bracket"},
                                     {"op": "place_part", "part": "test-servo", "at": [0, 0, 4]}], cfg)
    feat = r[1]["feature"]
    assert r[1]["attach_points"][0]["at"] == [10.0, 0.0, 44.0]
    assert all(p["role"] == "ghost" for p in d["parts"][1:])
    d, r = studio.apply_ops(d, [{"op": "pocket", "part": feat, "target": "p1"}], cfg)
    body = next(b for b in studio.bodies(d) if b["role"] == "body")
    assert studio.body_geom(body).volume() < 70 * 40 * 20 - 40 * 20 * 15
    assert studio._checks(d) == []
    d, _ = studio.apply_ops(d, [{"op": "move", "ids": [feat], "by": [5, 0, 0]}], cfg)
    assert [p["pos"][0] for p in d["parts"] if p.get("feature") == feat] == [5.0, 15.0]


def test_design_project_memory(tmp_path):
    db = str(tmp_path / "t.db")
    cfg = SimpleNamespace(db_path=db, generated_media_path=str(tmp_path))
    p = design_projects.start(cfg, "Phone mount", "hold my phone on the desk rail", "piece")
    assert p["status"] == "scoping" and p["studio_design"]
    p = design_projects.update(db, None, {"questions": ["Which phone?"], "add_requirements": ["one-handed release"]})
    assert p["open_questions"] == ["Which phone?"]
    p = design_projects.update(db, None, {"answers": {"Which phone?": "Pixel 8"}, "decisions": ["clamp, not adhesive: he moves it"],
                                          "status": "researching", "parts": [{"id": "pixel-8", "role": "the phone"}]})
    assert p["open_questions"] == [] and p["status"] == "researching"
    assert p["parts"][0]["status"] == "not in the library"
    with pytest.raises(ValueError):
        design_projects.update(db, None, {"status": "nonsense"})
    assert design_projects.listing(db)[0]["active"] is True
