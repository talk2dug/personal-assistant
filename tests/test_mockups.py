"""Room mockups (core/mockups.py): a placement is four corners; render() hangs the piece on exactly them;
saved mockups teach suggest() where he hangs things."""
import json
import sqlite3

import cv2
import numpy as np
import pytest

from assistant.core import db, design_assets, mockups


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(mockups, "WORK_DIR", str(tmp_path / "mk"))
    p = str(tmp_path / "m.db")
    db.init_db(p)
    design_assets.init_design_assets(p)
    owner = 1
    room = str(tmp_path / "Interior-office-room.png")
    cv2.imwrite(room, np.full((600, 1000, 3), 200, np.uint8))
    art = str(tmp_path / "art.png")
    img = np.zeros((300, 400, 3), np.uint8)
    img[:, :200] = (0, 0, 255)
    cv2.imwrite(art, img)
    with sqlite3.connect(p) as c:
        c.execute("CREATE TABLE IF NOT EXISTS promo_rooms (path TEXT PRIMARY KEY, room_type TEXT, style TEXT, "
                  "quality INTEGER, slot TEXT, slot_source TEXT, error TEXT, tagged_at TEXT)")
        c.execute("INSERT INTO promo_rooms VALUES (?, 'office', 'modern', 4, ?, 'vision', NULL, '')",
                  (room, json.dumps([300, 100, 400, 250])))
    art_id = design_assets.add(p, owner, art, title="Red Half")
    return p, owner, art_id


def test_a_grid_is_rows_by_cols_of_one_real_size():
    lay = mockups.layout(2, 3, "12x12", 1.5)
    assert (lay["width_in"], lay["height_in"], len(lay["tiles"])) == (39, 25.5, 6)
    with pytest.raises(mockups.MockupError):
        mockups.layout(1, 1, "13x13")


def test_the_piece_lands_on_exactly_its_corners(world):
    p, owner, art_id = world
    room = mockups.room(p, mockups.rooms(p)[0]["id"])
    lay = mockups.layout(1, 1, "16x20", 0, landscape=True)
    quad = [[400, 150], [600, 150], [600, 310], [400, 310]]
    out = mockups.render(room["path"], design_assets.get(p, owner, art_id)["path"], lay, quad)
    assert out[230, 450].tolist() != [200, 200, 200]          # inside: the art
    assert out[50, 50].tolist() == [200, 200, 200]             # far away: the room untouched


def test_his_saved_placements_teach_the_next_one(world):
    p, owner, art_id = world
    rid = mockups.rooms(p)[0]["id"]
    room = mockups.room(p, rid)
    lay = mockups.layout(1, 1, "16x20")
    first = mockups.suggest(p, room, lay)
    assert "no saved mockups" in first["how"]
    mockups.save(p, owner, art_id, rid, lay, [[320, 110], [400, 110], [400, 210], [320, 210]])
    nxt = mockups.suggest(p, room, lay)
    assert "placed the way you've placed 1" in nxt["how"]
    q = np.array(nxt["quad"])
    assert abs(q[:, 1].mean() - 160) < 2 and abs((q[3][1] - q[0][1]) - 100) < 2
    m = mockups.listing(p)[0]
    mockups.set_verdict(p, m["id"], "bad")
    assert "no saved mockups" in mockups.suggest(p, room, lay)["how"]   # a bad one isn't learned from
