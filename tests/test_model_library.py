"""His own 3D files (core/model_library.py): the index, search, the four readers, previews, and the
brain's tools that show them in the headset."""
import io
import json
import struct
import zipfile
from types import SimpleNamespace

import numpy as np
import pytest

from assistant.core import db as core_db, model_library as ml, models3d, personal_db, ui_content
from assistant.core.personal_tools import PersonalClient

CUBE_STL = None


def _box_tris(w=20.0, d=10.0, h=5.0) -> np.ndarray:
    """A closed box as 12 triangles, Z up, millimetres."""
    v = np.array([[0, 0, 0], [w, 0, 0], [w, d, 0], [0, d, 0], [0, 0, h], [w, 0, h], [w, d, h], [0, d, h]], np.float32)
    f = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6),
         (3, 0, 4), (3, 4, 7)]
    return v[np.array(f)]


def _stl(tris: np.ndarray, header=b"binary") -> bytes:
    out = bytearray(header.ljust(80, b" ") + struct.pack("<I", len(tris)))
    for t in tris:
        out += struct.pack("<3f", 0, 0, 0) + t.astype("<f4").tobytes() + b"\0\0"
    return bytes(out)


def _3mf(model_xml: str, extra: dict | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                  '<Relationship Target="/3D/3dmodel.model" Id="r0" '
                                  'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
        z.writestr("3D/3dmodel.model", model_xml)
        for name, text in (extra or {}).items():
            z.writestr(name, text)
    return buf.getvalue()


def _mesh_xml(tris: np.ndarray) -> str:
    pts, index = [], {}
    faces = []
    for t in tris:
        ids = []
        for p in t:
            key = tuple(float(x) for x in p)
            if key not in index:
                index[key] = len(pts)
                pts.append(key)
            ids.append(index[key])
        faces.append(ids)
    vs = "".join(f'<vertex x="{x:g}" y="{y:g}" z="{z:g}"/>' for x, y, z in pts)
    ts = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in faces)
    return f"<mesh><vertices>{vs}</vertices><triangles>{ts}</triangles></mesh>"


CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"


@pytest.fixture
def cfg(tmp_path):
    db = str(tmp_path / "j.db")
    core_db.init_db(db)
    root = tmp_path / "3D Models"
    (root / "Dice Holder").mkdir(parents=True)
    (root / "Dice Holder" / "Dice_Holder_16mm.stl").write_bytes(_stl(_box_tris()))
    (root / "Dice Holder" / "._Dice_Holder_16mm.stl").write_bytes(b"mac shadow")
    (root / "Dragon Lamp").mkdir()
    (root / "Dragon Lamp" / "dragon_skull.obj").write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    (root / "Dragon Lamp" / "lamp source.step").write_text("ISO-10303-21;")
    code = root / "some-firmware"
    code.mkdir()
    (code / "CMakeLists.txt").write_text("project(x)")
    (code / "main.obj").write_bytes(b"\x4c\x01\0\0 coff")
    (root / "compiled.obj").write_bytes(b"\x64\x86\0\0 coff object")
    return SimpleNamespace(db_path=db, generated_media_path=str(tmp_path / "gen"), model_library_paths=[str(root)])


# --- index + search -----------------------------------------------------------------------------

def test_the_index_skips_code_shadows_and_compiler_objects(cfg):
    counts = ml.scan(cfg)
    assert list(counts.values()) == [3]                     # stl, wavefront obj, step
    names = {r["file"] for r in ml.find(cfg, "dice dragon lamp", 10)["results"]}
    assert "._Dice_Holder_16mm.stl" not in names and "main.obj" not in names and "compiled.obj" not in names


def test_search_wants_every_word_and_ranks_names(cfg):
    found = ml.find(cfg, "dragon lamp")
    assert found["all_words_matched"] and [r["file"] for r in found["results"]][0] == "dragon_skull.obj"
    step = next(r for r in found["results"] if r["type"] == "step")
    assert step["viewable"] is False
    hit = ml.find(cfg, "the dice holder stl")["results"][0]       # filler words ignored
    assert hit["name"] == "Dice Holder › Dice_Holder_16mm" and hit["id"].startswith("lib-")
    assert ml.find(cfg, "")["folders"][0]["files"] >= 1            # no words: the folders


def test_rescan_keeps_ids_and_drops_deleted_files(cfg, tmp_path):
    ml.scan(cfg)
    before = ml.find(cfg, "dice")["results"][0]["id"]
    (tmp_path / "3D Models" / "Dragon Lamp" / "dragon_skull.obj").unlink()
    ml.scan(cfg)
    assert ml.find(cfg, "dice")["results"][0]["id"] == before
    assert not any(r["file"] == "dragon_skull.obj" for r in ml.find(cfg, "dragon")["results"])


# --- readers ------------------------------------------------------------------------------------

def test_stl_binary_with_a_solid_header_is_still_binary():
    tris = _box_tris()
    assert np.allclose(models3d.read_stl(_stl(tris, header=b"solid exported by a slicer")), tris)


def test_3mf_components_transforms_and_units():
    part = _box_tris(10, 10, 10)
    root = (f'<model unit="centimeter" xmlns="{CORE}" xmlns:p="{PROD}"><resources>'
            f'<object id="2" type="model"><components>'
            f'<component objectid="7" p:path="/3D/Objects/part.model" transform="1 0 0 0 1 0 0 0 1 5 0 0"/>'
            f'</components></object></resources>'
            f'<build><item objectid="2" transform="2 0 0 0 2 0 0 0 2 0 0 1"/></build></model>')
    part_model = f'<model unit="centimeter" xmlns="{CORE}"><resources><object id="7">{_mesh_xml(part)}</object></resources></model>'
    tris = ml.read_3mf(_3mf(root, {"3D/Objects/part.model": part_model}))
    # x: (0..10 + 5) * 2 = 10..30 cm; z: 0..10 * 2 + 1 = 1..21 cm -- in millimetres.
    pts = tris.reshape(-1, 3)
    assert pts.min(axis=0) == pytest.approx([100, 0, 10]) and pts.max(axis=0) == pytest.approx([300, 200, 210])


def test_3mf_fast_and_careful_parsers_agree_and_bad_prefixes_are_tolerated():
    box = _box_tris()
    xml = f'<model unit="millimeter" xmlns="{CORE}"><resources><object id="1">{_mesh_xml(box)}</object></resources><build><item objectid="1"/></build></model>'
    fast = ml.read_3mf(_3mf(xml))
    careful = ml._parse_3mf_careful(xml.encode())
    assert len(fast) == 12 and len(careful[0]["1"][1]) == 12
    # Attributes in another order: the fast path declines, the careful one reads it.
    odd = xml.replace('<triangle v1=', '<triangle p1="0" v1=').replace('<vertex x="', '<vertex z="0" q="').replace(' q="', ' x="')
    assert ml._parse_3mf_fast(odd.encode()) is None
    # A slicer's undeclared prefix (not valid XML) still opens.
    sloppy = xml.replace("<build>", '<build><slic3rpe:metadata type="x"/>')
    assert len(ml.read_3mf(_3mf(sloppy))) == 12


def test_obj_quads_and_negative_indices():
    obj = b"v 0 0 0\nv 10 0 0\nv 10 10 0\nv 0 10 0\nf 1/1/1 2/2/2 3/3/3 4/4/4\nf -4 -2 -1\n"
    tris = ml.read_obj(obj)
    assert len(tris) == 3 and tris.reshape(-1, 3).max(axis=0) == pytest.approx([10, 10, 0])


def test_glb_round_trip_comes_back_z_up_millimetres():
    box = _box_tris(40, 20, 5)
    back = ml.read_glb(models3d.triangles_to_glb(box))
    assert back.reshape(-1, 3).min(axis=0) == pytest.approx([0, 0, 0], abs=1e-3)
    assert back.reshape(-1, 3).max(axis=0) == pytest.approx([40, 20, 5], abs=1e-3)


def test_big_models_become_meshes_the_loader_can_hold():
    rng = np.random.default_rng(1)
    tris = rng.random((50_000, 3, 3), dtype=np.float32) * 100
    glb = models3d.triangles_to_glb(tris)
    gltf = json.loads(glb[20:20 + struct.unpack_from("<I", glb, 12)[0]])
    counts = [gltf["accessors"][m["primitives"][0]["attributes"]["POSITION"]]["count"] for m in gltf["meshes"]]
    assert len(counts) == 3 and sum(counts) == 150_000 and max(counts) <= 65535
    assert len(ml.read_glb(glb)) == 50_000


def test_simplify_shrinks_a_dense_mesh_and_keeps_its_size():
    # A finely tessellated sphere: ~80k triangles.
    u, v = np.meshgrid(np.linspace(0, np.pi, 201), np.linspace(0, 2 * np.pi, 201))
    p = np.stack([np.sin(u) * np.cos(v), np.sin(u) * np.sin(v), np.cos(u)], axis=-1) * 50
    a, b, c, d = p[:-1, :-1], p[1:, :-1], p[1:, 1:], p[:-1, 1:]
    tris = np.concatenate([np.stack([a, b, c], -2).reshape(-1, 3, 3), np.stack([a, c, d], -2).reshape(-1, 3, 3)])
    small, simplified = models3d.simplify(tris.astype(np.float32), 10_000)
    assert simplified and 1_000 < len(small) <= 10_000
    assert np.ptp(small.reshape(-1, 3), axis=0) == pytest.approx([100, 100, 100], rel=0.05)
    assert models3d.simplify(tris[:100])[1] is False


# --- previews + tools ---------------------------------------------------------------------------

def test_preview_is_made_once_and_remembers_the_size(cfg):
    ml.scan(cfg)
    item = ml.find(cfg, "dice")["results"][0]
    path, info = ml.preview(cfg, item["id"])
    assert info["size_mm"] == [20, 10, 5] and not info["simplified"]
    stamp = path.stat().st_mtime_ns
    assert ml.preview(cfg, item["id"])[0].stat().st_mtime_ns == stamp
    assert ml.get(cfg, item["id"])["size_mm"] == [20, 10, 5]
    assert ml.recent(cfg)[0]["id"] == item["id"]
    step = next(r for r in ml.find(cfg, "lamp source")["results"])
    with pytest.raises(ml.LibraryError, match="can't open .step"):
        ml.preview(cfg, step["id"])


@pytest.fixture
def client(tmp_path, cfg, monkeypatch):
    personal_db.init_personal_db(cfg.db_path)
    ui_content.init_ui_content_db(cfg.db_path)
    core_db.upsert_user(cfg.db_path, "111", "Dug", "owner")
    owner = core_db.get_user_by_chat_id(cfg.db_path, "111")["id"]
    monkeypatch.setattr(ml, "DEFAULT_ROOTS", cfg.model_library_paths)
    return PersonalClient(cfg.db_path, owner, generated_media_path=cfg.generated_media_path)


def test_show_3d_model_by_query_puts_the_matches_on_the_shelf(client):
    found = client.call_tool("find_3d_models", {"query": "dragon"})
    assert found["ok"] and found["results"][0]["file"] == "dragon_skull.obj"
    out = client.call_tool("show_3d_model", {"query": "dice holder"})
    assert out["ok"] and out["path"].endswith("Dice_Holder_16mm.stl")
    card = ui_content.pop_pending_content(client.db_path, client.owner_user_id)
    assert card["kind"] == "model" and card["model"].startswith("lib-") and card["shelf"][0]["id"] == card["model"]
    assert client.call_tool("show_3d_model", {"query": "unicorn"})["ok"] is False
    step = client.call_tool("find_3d_models", {"query": "lamp source"})["results"][0]
    refused = client.call_tool("show_3d_model", {"id": step["id"]})
    assert refused["ok"] is False and refused["path"].endswith(".step")
