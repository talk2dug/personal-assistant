"""The Quest rover builder's library, designs and bill of materials (core/rover.py)."""
import json
from types import SimpleNamespace

import pytest

from assistant.core import rover

CHANNEL, BEAM, MOUNT, MOTOR = "585462", "585412", "585598", "638280"


@pytest.fixture
def cfg(tmp_path):
    lib = tmp_path / "lib"
    parts = [
        {"part": CHANNEL, "name": 'U-Channel (23 Hole, 18.00" Length)', "category": "STRUCTURE > U-Channel",
         "class": "print", "size_mm": [38.1, 38.1, 457.2], "holes": {"clearance": 3}, "mass_g": {"aluminium": 210, "petg": 99}},
        {"part": BEAM, "name": 'Aluminum Flat Beam (13 Hole, 4.62" Length)', "category": "STRUCTURE > Beams",
         "class": "print", "size_mm": [126.9, 6.35, 9.53], "holes": {"clearance": 13}, "mass_g": {"aluminium": 13, "petg": 6}},
        {"part": MOUNT, "name": "90° Dual Side Mount D", "category": "STRUCTURE > Brackets",
         "class": "print", "size_mm": [33.5, 7.1, 9.0], "holes": {"tapped": 6}, "mass_g": {"aluminium": 4, "petg": 2}},
        {"part": MOTOR, "name": "313 RPM HD Premium Planetary Gear Motor", "category": "MOTION > Motors",
         "class": "buy", "size_mm": [32, 32, 90], "holes": {}, "mass_g": {"aluminium": 0, "petg": 0}},
    ]
    for p in parts:
        (lib / p["part"]).mkdir(parents=True)
    (lib / "index.json").write_text(json.dumps(parts))
    holes = {
        CHANNEL: [{"id": 0, "kind": "clearance", "dia_mm": 3.556, "depth_mm": 2.286},
                  {"id": 1, "kind": "clearance", "dia_mm": 3.556, "depth_mm": 2.286},
                  {"id": 2, "kind": "bore", "dia_mm": 12.73, "depth_mm": 2.286}],
        BEAM: [{"id": i, "kind": "clearance", "dia_mm": 3.556, "depth_mm": 6.35} for i in range(13)],
        MOUNT: [{"id": i, "kind": "tapped", "dia_mm": 2.71, "depth_mm": 5.0} for i in range(6)],
    }
    for part, conns in holes.items():
        (lib / part / "connectors.json").write_text(json.dumps({"connectors": conns}))
    rover._index_cache["mtime"] = None
    return SimpleNamespace(rover_library_path=str(tmp_path))


def test_search_wants_every_word(cfg):
    assert [p["part"] for p in rover.search(cfg, "18 channel")] == [CHANNEL]
    assert [p["part"] for p in rover.search(cfg, "beam 4.62")] == [BEAM]
    assert {p["part"] for p in rover.search(cfg, cls="buy")} == {MOTOR}
    assert rover.search(cfg, "unicorn") == []


def test_part_files_refuse_paths(cfg):
    assert rover.part_file(cfg, CHANNEL, "connectors.json") is not None
    assert rover.part_file(cfg, "../secrets", "model.glb") is None
    assert rover.part_file(cfg, CHANNEL, "../../config.json") is None


def design():
    t = {"pos": [0, 0, 0], "rot": [0, 0, 0, 1]}
    return {"name": "Mantis hybrid", "parts": [
        {"id": "chassis", "part": CHANNEL, **t}, {"id": "arm", "part": BEAM, **t},
        {"id": "block", "part": MOUNT, **t}, {"id": "motor", "part": MOTOR, **t}],
        "joints": [
            {"a": "arm", "a_hole": 0, "b": "block", "b_hole": 2, "type": "pivot"},       # beam into a tapped block
            {"a": "chassis", "a_hole": 1, "b": "arm", "b_hole": 12, "type": "bolt"},     # through and through: nut
        ]}


def test_designs_save_load_and_validate(cfg):
    saved = rover.save(cfg, design())
    assert saved == {"id": "mantis-hybrid", "parts": 4, "joints": 2}
    assert rover.load(cfg, "mantis-hybrid")["parts"][0]["part"] == CHANNEL
    assert rover.designs(cfg)[0]["name"] == "Mantis hybrid"
    bad = design()
    bad["joints"].append({"a": "chassis", "a_hole": 0, "b": "ghost", "b_hole": 0})
    with pytest.raises(rover.RoverError, match="isn't in the design"):
        rover.save(cfg, bad)
    bad = design()
    bad["parts"][0]["part"] = "999999"
    with pytest.raises(rover.RoverError, match="isn't in the library"):
        rover.save(cfg, bad)
    with pytest.raises(rover.RoverError):
        rover.load(cfg, "../config")


def test_bom_screws_prints_and_buys(cfg):
    b = rover.bom(cfg, design())
    hw = {h["name"]: h["qty"] for h in b["hardware"]}
    # Pivot: beam 0.25" + 2 washers 0.064" + 0.197" (5 mm) tapped engagement = 0.511" -> 0.5625".
    # Bolt: channel 0.09" + beam 0.25" + locknut 0.141" = 0.481" -> 0.5".
    assert hw == {'6-32 x 0.5" socket head cap screw': 1, '6-32 x 0.5625" socket head cap screw': 1,
                  "6-32 nylon locknut": 1, "#6 flat washer": 2}
    printed = {p["id"]: p for p in b["print"]}
    assert printed["arm"]["holes_needed"] == [0, 12]          # only the holes the design uses
    assert printed["chassis"]["split"] is True and "Kobra 3" in printed["chassis"]["note"]
    assert printed["arm"]["split"] is False
    assert b["buy"] == [{"part": MOTOR, "name": "313 RPM HD Premium Planetary Gear Motor", "qty": 1}]
    assert b["needs_split"] == 1 and b["petg_g"] == 107


def test_bearing_joints_and_screw_lengths():
    assert rover.screw_for(0.3) == 0.3125 and rover.screw_for(0.25) == 0.25
    assert rover.screw_for(2.5) is None


def test_spoken_searches_ignore_filler(cfg):
    assert [p["part"] for p in rover.search(cfg, "18 inch channel")] == [CHANNEL]
    assert [p["part"] for p in rover.search(cfg, "the 4.62 inch beam")] == [BEAM]
