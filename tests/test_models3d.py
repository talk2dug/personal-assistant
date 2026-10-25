"""3D designs (core/models3d.py): OpenSCAD -> STL for printing + GLB for the headset viewer, and
the brain's tools that stage them for the headset."""
import json
import struct
from types import SimpleNamespace

import numpy as np
import pytest

from assistant.core import db as core_db, models3d, personal_db, ui_content
from assistant.core.personal_tools import PERSONAL_TOOLS, PersonalClient

needs_openscad = pytest.mark.skipif(
    not __import__("pathlib").Path(models3d.OPENSCAD_DEFAULT).is_file()
    and not list(__import__("pathlib").Path(r"C:\Tools").glob("OpenSCAD*/openscad.exe")),
    reason="OpenSCAD isn't installed")

BRACKET = "difference() { cube([40, 20, 5]); translate([10, 10, -1]) cylinder(d=4, h=7, $fn=24); }"


def _glb_json(data: bytes) -> dict:
    magic, version, total = struct.unpack_from("<4sII", data, 0)
    assert magic == b"glTF" and version == 2 and total == len(data)
    length, kind = struct.unpack_from("<I4s", data, 12)
    assert kind == b"JSON"
    return json.loads(data[20:20 + length])


def test_glb_is_y_up_metres_with_the_winding_kept():
    # One triangle in OpenSCAD's frame: Z up, millimetres, counter-clockwise seen from +Z.
    tri = np.array([[[0, 0, 0], [10, 0, 0], [0, 10, 0]]], dtype=np.float32)
    glb = models3d.triangles_to_glb(tri)
    gltf = _glb_json(glb)
    pos = gltf["accessors"][0]
    assert pos["count"] == 3
    # The Meta SDK loader reads indices unconditionally -- without them it draws garbage -- and
    # builds 16-bit meshes, so each chunk's indices are 16-bit too.
    indices = gltf["accessors"][gltf["meshes"][0]["primitives"][0]["indices"]]
    assert indices["componentType"] == 5123 and indices["count"] == 3
    assert pos["max"] == pytest.approx([0.01, 0.0, 0.0])
    assert pos["min"] == pytest.approx([0.0, 0.0, -0.01])
    # Its normal pointed up (+Z) in OpenSCAD, so it must point up (+Y) in glTF.
    start = 20 + struct.unpack_from("<I", glb, 12)[0] + 8
    normals = np.frombuffer(glb, dtype="<f4", count=9, offset=start + gltf["bufferViews"][1]["byteOffset"])
    assert normals[:3] == pytest.approx([0, 1, 0])


def test_ascii_and_binary_stl_read_the_same():
    ascii_stl = b"""solid t
facet normal 0 0 1
 outer loop
  vertex 0 0 0
  vertex 1 0 0
  vertex 0 1 0
 endloop
endfacet
endsolid t
"""
    binary = b"\0" * 80 + struct.pack("<I", 1) + struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0)
    assert models3d.read_stl(ascii_stl).tolist() == models3d.read_stl(binary).tolist()


def test_designs_cannot_read_files(tmp_path):
    cfg = SimpleNamespace(generated_media_path=str(tmp_path))
    for code in ['import("C:/secret.stl");', "include <x.scad>", "use <lib.scad>", 'surface(file="a.dat");']:
        with pytest.raises(models3d.DesignError, match="can't read files"):
            models3d.design(cfg, "x", code)
    with pytest.raises(models3d.DesignError, match="no code"):
        models3d.design(cfg, "x", "   ")


@needs_openscad
def test_a_design_renders_into_the_library(tmp_path):
    cfg = SimpleNamespace(generated_media_path=str(tmp_path))
    meta = models3d.design(cfg, "Test bracket", BRACKET)
    assert meta["size_mm"] == pytest.approx([40, 20, 5], abs=0.01)
    assert meta["triangles"] > 12
    _glb_json(models3d.glb_path(cfg, meta["id"]).read_bytes())
    assert models3d.models(cfg)[0]["id"] == meta["id"]
    got = models3d.get(cfg)                                # the newest
    assert got["id"] == meta["id"] and got["scad"] == BRACKET and got["stl_path"].endswith(".stl")


@needs_openscad
def test_openscad_errors_come_back_without_temp_paths(tmp_path):
    cfg = SimpleNamespace(generated_media_path=str(tmp_path))
    with pytest.raises(models3d.DesignError) as e:
        models3d.design(cfg, "broken", "cube([10, 10, 10]")
    assert "OpenSCAD" in str(e.value) and "jarvis-cad-" not in str(e.value)
    with pytest.raises(models3d.DesignError, match="no solid|empty"):
        models3d.design(cfg, "flat", "square([10, 10]);")


def test_ids_are_checked(tmp_path):
    cfg = SimpleNamespace(generated_media_path=str(tmp_path))
    assert models3d.get(cfg, "../../config") is None
    assert models3d.glb_path(cfg, "..\\x") is None
    assert models3d.get(cfg) is None                       # empty library


# --- the brain's tools ----------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path):
    path = str(tmp_path / "j.db")
    core_db.init_db(path)
    personal_db.init_personal_db(path)
    ui_content.init_ui_content_db(path)
    core_db.upsert_user(path, "111", "Dug", "owner")
    owner = core_db.get_user_by_chat_id(path, "111")["id"]
    return PersonalClient(path, owner, generated_media_path=str(tmp_path / "media"))


def test_the_tools_are_declared():
    declared = {t["function"]["name"] for t in PERSONAL_TOOLS}
    assert {"show_document", "design_3d", "get_3d_design", "show_3d_model"} <= declared


def test_show_document_stages_a_document_card(client, tmp_path, monkeypatch):
    import io
    from assistant.core import documents
    monkeypatch.setattr(documents, "_dir", tmp_path / "jarvis-docs")
    monkeypatch.setattr(documents, "_docs", {})
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument.new()
    for _ in range(4):
        pdf.new_page(612, 792)
    buf = io.BytesIO()
    pdf.save(buf)
    pdf.close()
    folder = tmp_path / "media"
    folder.mkdir()
    (folder / "wiring.pdf").write_bytes(buf.getvalue())
    out = client.call_tool("show_document", {"path": str(folder / "wiring.pdf"), "page": 9})
    assert out["ok"] and out["pages"] == 4
    card = ui_content.pop_pending_content(client.db_path, client.owner_user_id)
    assert card["kind"] == "document"                      # not the file's own kind ("pdf")
    assert card["doc_kind"] == "pdf" and card["pages"] == 4 and card["page"] == 3   # clamped, 0-based
    assert client.call_tool("show_document", {})["ok"] is False


@needs_openscad
def test_design_3d_stages_the_model_and_feeds_back_errors(client):
    out = client.call_tool("design_3d", {"name": "Hook", "scad": BRACKET})
    assert out["ok"] and out["shown_in_headset"]
    card = ui_content.pop_pending_content(client.db_path, client.owner_user_id)
    assert card == {"kind": "model", "model": out["id"], "name": "Hook", "size_mm": out["size_mm"]}
    bad = client.call_tool("design_3d", {"name": "Bad", "scad": "cube("})
    assert bad["ok"] is False and "design_3d again" in bad["next"]
    got = client.call_tool("get_3d_design", {})
    assert got["ok"] and got["scad"] == BRACKET
    assert client.call_tool("show_3d_model", {"id": "nope"})["ok"] is False


def test_web_chat_gets_text_cards_for_headset_viewers():
    doc = ui_content.as_text_card({"kind": "document", "title": "Manual", "pages": 12, "doc": "x"})
    assert doc == {"kind": "text", "title": "Manual", "body": doc["body"]} and "12 pages" in doc["body"]
    model = ui_content.as_text_card({"kind": "model", "name": "Hook", "size_mm": [40, 20, 5.5], "model": "x"})
    assert model["kind"] == "text" and model["body"].startswith("40 x 20 x 5.5 mm")
