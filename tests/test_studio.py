"""The Design Studio core (core/studio.py): ops, generators, braces, holes, undo, print plan."""
from types import SimpleNamespace

import pytest

from assistant.core import studio


@pytest.fixture
def cfg(tmp_path):
    c = SimpleNamespace(db_path=str(tmp_path / "j.db"), generated_media_path=str(tmp_path / "gen"))
    studio.new_design(c, "test")
    return c


def _doc(cfg):
    return studio.load(cfg)[1]


def _part(cfg, pid):
    return next(p for p in _doc(cfg)["parts"] if p["id"] == pid)


def test_add_move_resize_undo_redo(cfg):
    r = studio.edit(cfg, [{"op": "add", "kind": "box", "size": [30, 20, 10]}])
    pid = r["results"][0]["added"]
    studio.edit(cfg, [{"op": "move", "ids": [pid], "by": [10, 5, 0]}])
    assert _part(cfg, pid)["pos"] == [10, 5, 0]
    studio.edit(cfg, [{"op": "resize", "id": pid, "axis": "height", "by": 5}])
    assert _part(cfg, pid)["size"] == [30, 20, 15]
    studio.undo(cfg)
    assert _part(cfg, pid)["size"] == [30, 20, 10]
    studio.undo(cfg, redo=True)
    assert _part(cfg, pid)["size"] == [30, 20, 15]
    with pytest.raises(studio.StudioError):
        studio.undo(cfg, redo=True)


def test_state_meshes_and_since(cfg):
    studio.edit(cfg, [{"op": "add", "kind": "cylinder"}])
    st = studio.state(cfg)
    assert st["meshes"] and st["meshes"][0]["role"] == "solid"
    key = st["meshes"][0]["url"].split("h=")[1]
    assert studio.mesh_path(cfg, st["design"]["id"], key).exists()
    assert studio.state(cfg, since=st["design"]["version"])["unchanged"] is True
    studio.edit(cfg, [{"op": "add", "kind": "box", "at": [40, 0]}])
    assert "meshes" in studio.state(cfg, since=st["design"]["version"])


def test_hole_and_group_cut(cfg):
    a = studio.edit(cfg, [{"op": "add", "kind": "box", "size": [40, 40, 10]}])["results"][0]["added"]
    h = studio.edit(cfg, [{"op": "add", "kind": "cylinder", "size": [10, 10, 20], "hole": True, "at": [0, 0, -5]}])["results"][0]["added"]
    st = studio.state(cfg)
    assert {m["role"] for m in st["meshes"]} == {"solid", "hole"}
    g = studio.edit(cfg, [{"op": "group", "ids": [a, h]}])["results"][0]["group"]
    st = studio.state(cfg)
    assert [m["role"] for m in st["meshes"]] == ["body"]
    body = next(b for b in studio.bodies(_doc(cfg)) if b["id"] == g)
    vol = studio.body_geom(body).volume()
    assert vol == pytest.approx(40 * 40 * 10 - 3.1416 * 25 * 10, rel=0.02)
    studio.edit(cfg, [{"op": "ungroup", "ids": [g]}])
    assert len(studio.state(cfg)["meshes"]) == 2


def test_project_box_with_pi5_mount(cfg):
    r = studio.edit(cfg, [{"op": "project_box", "inner": [110, 95, 45], "wall": 2.5}])["results"][0]
    assert r["outside_mm"] == [115, 100, 47.5]
    m = studio.edit(cfg, [{"op": "mount", "component": "pi 5", "toward": "back"}])["results"][0]
    assert m["mounted"] == "Raspberry Pi 5"
    assert set(m["cutouts"]) >= {"Ethernet", "USB-A pair (upper)", "USB-A pair (lower)"}
    doc = _doc(cfg)
    standoffs = [p for p in doc["parts"] if p["kind"] == "standoff"]
    assert len(standoffs) == 4
    xs = sorted({round(p["pos"][0], 2) for p in standoffs})
    ys = sorted({round(p["pos"][1], 2) for p in standoffs})
    # rotated 90 degrees (USB edge to the back): the 49 mm hole pitch runs along x, 58 mm along y
    assert round(xs[1] - xs[0], 2) == 49.0 and round(ys[1] - ys[0], 2) == 58.0
    ghost = next(p for p in doc["parts"] if p["role"] == "ghost")
    assert ghost["pos"][2] == pytest.approx(2.5 + 5)
    # the box + standoffs + cut-outs is one printable body, and it's one piece
    assert not [w for w in studio.state(cfg)["warnings"] if "separate pieces" in w]
    plan = studio.print_plan(cfg, material="PETG")
    assert len(plan["parts"]) == 2       # box body + lid
    assert all(p["size_mm"][2] <= 260 for p in plan["parts"])


def test_esp32_gets_a_cradle(cfg):
    studio.edit(cfg, [{"op": "project_box", "inner": [90, 60, 30]}])
    m = studio.edit(cfg, [{"op": "mount", "component": "esp32 devkit", "toward": "left"}])["results"][0]
    assert m["fixing"].startswith("cradle")
    assert any(p["kind"] == "cradle" for p in _doc(cfg)["parts"])


def test_mount_refuses_a_board_that_does_not_fit(cfg):
    studio.edit(cfg, [{"op": "project_box", "inner": [110, 80, 45]}])
    with pytest.raises(studio.StudioError, match="fits facing (left or right|right or left)"):
        studio.edit(cfg, [{"op": "mount", "component": "rpi5", "toward": "back"}])
    studio.edit(cfg, [{"op": "mount", "component": "rpi5", "toward": "left"}])


def test_brace_where_two_pieces_meet(cfg):
    base = studio.edit(cfg, [{"op": "add", "kind": "plate", "size": [60, 40, 3]}])["results"][0]["added"]
    wall = studio.edit(cfg, [{"op": "add", "kind": "box", "size": [60, 3, 40], "at": [0, 18.5, 3]}])["results"][0]["added"]
    c = studio.contact(_doc(cfg), base, wall)
    assert c["touching"] and c["axis"] == "z"
    r = studio.edit(cfg, [{"op": "gusset"}])["results"][0]    # the only touching pair
    assert len(r["gussets"]) == 2 and r["leg_mm"] == 12
    gs = [p for p in _doc(cfg)["parts"] if p["kind"] == "gusset"]
    for g in gs:
        bb = studio.part_geom(g).bounding_box()
        assert bb[4] <= 17.31 and bb[1] >= 17 - 12.5      # in front of the wall, on the inside corner
        assert bb[2] >= 2.69 and bb[5] <= 3 + 12.01
    assert not [w for w in studio.state(cfg)["warnings"] if "separate" in w]


def test_drill_insert_and_through_holes(cfg):
    b = studio.edit(cfg, [{"op": "add", "kind": "box", "size": [40, 40, 12]}])["results"][0]["added"]
    r = studio.edit(cfg, [{"op": "drill", "target": b, "screw": "M3", "kind": "insert",
                           "at": {"face": "top", "offset": [10, 0]}}])["results"][0]
    assert r["diameter_mm"] == 4.0 and r["depth_mm"] == pytest.approx(6.7)
    r2 = studio.edit(cfg, [{"op": "drill", "target": b, "screw": "M3", "at": {"face": "front"}}])["results"][0]
    assert r2["diameter_mm"] == pytest.approx(3.6)
    body = studio.bodies(_doc(cfg))[0]
    assert studio.body_geom(body).volume() < 40 * 40 * 12


def test_selection_fills_ids(cfg):
    a = studio.edit(cfg, [{"op": "add", "kind": "box"}])["results"][0]["added"]
    studio.set_selection(cfg, [a])
    studio.edit(cfg, [{"op": "move", "by": [0, 0, 5]}])
    assert _part(cfg, a)["pos"][2] == 5


def test_rotate_keeps_on_bench_and_bad_ops_fail_cleanly(cfg):
    a = studio.edit(cfg, [{"op": "add", "kind": "box", "size": [40, 10, 10]}])["results"][0]["added"]
    studio.edit(cfg, [{"op": "rotate", "ids": [a], "axis": "y", "deg": 90}])
    bb = studio.part_geom(_part(cfg, a)).bounding_box()
    assert bb[2] == pytest.approx(0, abs=1e-6) and bb[5] - bb[2] == pytest.approx(40)
    with pytest.raises(studio.StudioError):
        studio.edit(cfg, [{"op": "resize", "id": a, "axis": "x", "to": -3}])
    with pytest.raises(studio.StudioError):
        studio.edit(cfg, [{"op": "explode"}])


def test_port_cutout_on_front_wall_and_board_overlap_warning(cfg):
    studio.edit(cfg, [{"op": "project_box", "inner": [130, 90, 45]}])
    m = studio.edit(cfg, [{"op": "mount", "component": "esp32", "toward": "front", "snug": "right"}])["results"][0]
    assert m["cutouts"] == ["micro-USB"]
    r = studio.edit(cfg, [{"op": "mount", "component": "esp32", "toward": "front", "snug": "right"}])
    assert any("overlap" in w for w in r["warnings"])
