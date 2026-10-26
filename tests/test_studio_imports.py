"""Proven designs into the studio (studio_imports), the mech feature library, and the parts-library
lookup that let the SG90 get researched twice. The STEP path and the CAD worker are exercised live."""
import io
import struct
import zipfile
from types import SimpleNamespace

import numpy as np
import pytest

from assistant.core import studio, studio_code, studio_imports, studio_parts


def _cube_stl(size=10.0) -> bytes:
    v = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float) * size
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7),
             (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    out = bytearray(b"\0" * 80) + struct.pack("<I", len(faces))
    for f in faces:
        out += struct.pack("<3f", 0, 0, 0) + b"".join(struct.pack("<3f", *v[i]) for i in f) + b"\0\0"
    return bytes(out)


def _scaled_stl(sx, sy, sz) -> bytes:
    v, t = studio_imports.parse_stl(_cube_stl(1))
    v = v * np.array([sx, sy, sz])
    out = bytearray(b"\0" * 80) + struct.pack("<I", len(t))
    for tri in t:
        out += struct.pack("<3f", 0, 0, 0) + b"".join(struct.pack("<3f", *v[i]) for i in tri) + b"\0\0"
    return bytes(out)


def _cube_3mf(size=10.0) -> bytes:
    verts = "".join(f'<vertex x="{x * size}" y="{y * size}" z="{z * size}"/>' for x, y, z in
                    [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)])
    tris = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in
                   [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7),
                    (2, 7, 6), (3, 0, 4), (3, 4, 7)])
    model = (f'<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources>'
             f'<object id="1" name="cube"><mesh><vertices>{verts}</vertices><triangles>{tris}</triangles></mesh></object>'
             f'</resources><build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 50 0 0"/></build></model>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("3D/3dmodel.model", model)
    return buf.getvalue()


@pytest.fixture
def cfg(tmp_path):
    c = SimpleNamespace(db_path=str(tmp_path / "t.db"), generated_media_path=str(tmp_path / "gen"))
    studio.new_design(c, "import test")
    studio.load(c)
    return c


def test_stl_binary_and_ascii_parse():
    v, t = studio_imports.parse_stl(_cube_stl(10))
    assert t.shape == (12, 3) and v.max() == pytest.approx(10)
    ascii_ = b"solid c\n facet normal 0 0 1\n outer loop\n vertex 0 0 0\n vertex 1 0 0\n vertex 0 1 0\n endloop\n endfacet\nendsolid"
    v, t = studio_imports.parse_stl(ascii_)
    assert len(t) == 1


def test_3mf_applies_the_build_transform():
    [(name, v, t)] = studio_imports.parse_3mf(_cube_3mf(10))
    assert name == "cube" and v[:, 0].min() == pytest.approx(50) and len(t) == 12


def test_zip_unpacks_only_model_files():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("legs/coxa.stl", _cube_stl())
        z.writestr("README.md", "hi")
        z.writestr("../evil.stl", _cube_stl())          # read in memory: the name is never used as a path
    got = studio_imports.unpack("bot.zip", buf.getvalue())
    assert sorted(n for n, _ in got) == ["../evil.stl", "legs/coxa.stl"]
    with pytest.raises(studio_imports.StudioImportError):
        studio_imports.unpack("notes.txt", b"hello")


def test_login_sites_are_refused_with_what_to_do():
    with pytest.raises(studio_imports.StudioImportError, match="drop them into"):
        studio_imports.fetch("https://makerworld.com/en/models/1822096")
    with pytest.raises(studio_imports.StudioImportError, match="https"):
        studio_imports.fetch("http://example.com/a.stl")


def test_separate_files_land_as_a_kit_and_print_like_any_part(cfg):
    assets = studio_imports.ingest([("a.stl", _cube_stl(10)), ("b.3mf", _cube_3mf(10))], source="test", license_="MIT")
    assert all(a["closed"] for a in assets)
    r = studio.place_imports(cfg, assets)
    assert r["placed"] == ["a", "b"] and r["layout"].startswith("kit") and r["size_mm"] == [32.0, 10.0, 10.0]
    _, doc = studio.load(cfg)
    a, b = doc["parts"]
    assert a["kind"] == b["kind"] == "mesh"
    assert studio._checks(doc) == []                              # laid out apart, nothing overlapping
    assert studio.part_geom(a).volume() == pytest.approx(1000, rel=1e-3)
    # an imported part can be drilled like anything else
    studio.edit(cfg, [{"op": "add", "kind": "cylinder", "size": [3, 3, 5], "into": a["id"], "through": True}], "test")
    _, doc = studio.load(cfg)
    body = next(x for x in studio.bodies(doc) if x["role"] == "body")
    assert studio.body_geom(body).volume() < 1000 - 60


def test_standing_plate_is_laid_flat(cfg):
    assets = studio_imports.ingest([("plate.stl", _scaled_stl(80, 3, 50)), ("cube.stl", _cube_stl(10))], source="t")
    studio.place_imports(cfg, assets)
    _, doc = studio.load(cfg)
    bb = studio.part_geom(doc["parts"][0]).bounding_box()
    assert bb[5] - bb[2] == pytest.approx(3, abs=0.01) and bb[2] == pytest.approx(0, abs=0.01)


def test_one_assembly_keeps_its_layout(cfg):
    assets = studio_imports.ingest([("a.stl", _cube_stl(10))], source="t")
    other = studio_imports.ingest([("b.stl", _cube_stl(10))], source="t")
    for x in assets + other:
        x["assembly"] = "bot.step"
    other[0]["bbox"] = [50, 0, 0, 60, 10, 10]
    r = studio.place_imports(cfg, assets + other)
    assert r["layout"] == "assembled" and r["size_mm"] == [60.0, 10.0, 10.0]


def test_open_surface_comes_in_as_an_envelope_ghost(cfg):
    v, t = studio_imports.parse_stl(_cube_stl(10))
    assets = studio_imports.ingest([("pcb.stl", _cube_stl(10)[:84 + 50 * 10].replace(
        struct.pack("<I", 12), struct.pack("<I", 10), 1))], source="t")
    assert assets[0]["closed"] is False
    studio.place_imports(cfg, assets)
    _, doc = studio.load(cfg)
    assert doc["parts"][0]["role"] == "ghost"
    assert studio.part_geom(doc["parts"][0]).volume() > 0          # its convex hull


def test_same_words_in_another_order_is_the_same_part(tmp_path):
    db = str(tmp_path / "p.db")
    studio_parts.save(db, {"name": "9g micro servo SG90", "category": "servo", "dims": {"x": 1}, "envelope": [
        {"kind": "box", "size": [22.8, 12.2, 22.7], "at": [0, 0, 0]}], "confidence": "datasheet"}, "9g-micro-servo-sg90")
    assert studio_parts.get(db, "SG90 9g micro servo")["id"] == "9g-micro-servo-sg90"
    assert studio_parts.get(db, "SG90 servo") is None


def test_code_check_allows_mech():
    studio_code.check("import mech\nresult = mech.servo_mount('sg90')")
    studio_code.check("result = mech.rounded_box(10, 10, 5)")
    with pytest.raises(studio_code.CodeError):
        studio_code.check("import os\nresult = 1")
