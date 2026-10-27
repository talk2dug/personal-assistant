"""Wall art (core/wall_art.py): layouts of real metal sizes fitted to a drawn wall, render rounds through
the GPU queue (faked here), choosing rounds, and where each panel sits in a split picture."""
import json

import cv2
import numpy as np
import pytest

from assistant.core import db, wall_art as wa


class FakeBridge:
    def __init__(self):
        self.jobs = {}
        self.n = 0

    def submit(self, agent, task_type, prompt, images=None, options=None, fmt=None):
        self.n += 1
        self.jobs[self.n] = {"id": self.n, "status": "queued", "prompt": prompt, "options": options}
        return self.n

    def job(self, job_id):
        return self.jobs.get(job_id)

    def finish(self, tmp_path, w=1536, h=1024):
        for j in self.jobs.values():
            if j["status"] == "queued":
                path = str(tmp_path / f"r{j['id']}.png")
                cv2.imwrite(path, np.full((h, w, 3), 120, np.uint8))
                j["status"], j["result"] = "done", json.dumps({"files": [path]})


@pytest.fixture
def dbp(tmp_path):
    p = str(tmp_path / "w.db")
    db.init_db(p)
    return p


def test_layouts_fit_the_wall_from_real_sizes(dbp):
    wa.start(dbp, "Lobby", "Acme")
    wa.set_wall(dbp, None, 96, 60)
    for kind, kw in (("single", {}), ("triptych", {}), ("grid", {"rows": 2, "cols": 3})):
        wa.set_layout(dbp, None, kind, "set", **kw)
        p = wa.get(dbp)
        lay = p["layout"]
        assert lay["width_in"] <= 96 * wa.FILL_W and lay["height_in"] <= 60 * wa.FILL_H
        for t in lay["tiles"]:
            assert t["size"] in wa.METAL_SIZES
    assert wa.get(dbp)["mode"] == "set"
    wa.set_layout(dbp, None, "single")
    assert wa.get(dbp)["mode"] == "single"
    with pytest.raises(wa.WallArtError):
        wa.set_wall(dbp, None, 2, 2)


def test_redrawn_wall_refits_the_same_arrangement(dbp):
    wa.start(dbp, "Lobby")
    wa.set_wall(dbp, None, 96, 60)
    wa.set_layout(dbp, None, "grid", "split", rows=2, cols=3)
    big = wa.get(dbp)["layout"]["width_in"]
    wa.set_wall(dbp, None, 60, 40)
    wa.refit(dbp)
    p = wa.get(dbp)
    assert len(p["layout"]["tiles"]) == 6 and p["mode"] == "split" and p["layout"]["width_in"] < big


def test_rounds_render_land_and_can_be_chosen(dbp, tmp_path):
    b = FakeBridge()
    wa.start(dbp, "Lobby")
    wa.set_wall(dbp, None, 96, 60)
    wa.set_layout(dbp, None, "triptych", "set")
    r1 = wa.render(dbp, None, prompt="blue ridge at dusk", bridge=b, wait=0)
    assert r1["round"] == 1 and len(r1["renders"]) == 3

    b.finish(tmp_path)
    assert wa.sync(dbp, bridge=b) == 3
    r2 = wa.render(dbp, None, prompts=["a", "b", "c"], bridge=b, wait=0)
    b.finish(tmp_path)
    wa.sync(dbp, bridge=b)
    shown = wa.showing(dbp, wa.get(dbp)["id"])
    assert all(r["round"] == 2 for r in shown.values())
    wa.choose(dbp, None, round_=1)
    shown = wa.showing(dbp, wa.get(dbp)["id"])
    assert all(r["round"] == 1 for r in shown.values())
    # a set renders each panel at its own shape
    sizes = {(j["options"]["width"], j["options"]["height"]) for j in b.jobs.values()}
    assert len(sizes) >= 2


def test_split_panels_cover_their_part_of_one_picture():
    lay = {"width_in": 60, "height_in": 30}
    left = wa._cover_uv(1536, 768, lay, {"x": 0, "y": 0, "w": 20, "h": 30})
    right = wa._cover_uv(1536, 768, lay, {"x": 40, "y": 0, "w": 20, "h": 30})
    assert left[0] == pytest.approx(0) and right[2] == pytest.approx(1)
    assert left[2] == pytest.approx(1 / 3, abs=1e-4)


def test_render_sizes_follow_the_panel_shape():
    w, h = wa._render_size(36, 24)
    assert w % 64 == 0 and h % 64 == 0 and w / h == pytest.approx(1.5, rel=0.05)
    assert w * h <= wa.RENDER_MP * 1.1


def test_a_render_that_fails_at_once_is_reported(dbp, tmp_path):
    class Failing(FakeBridge):
        def submit(self, *a, **k):
            n = super().submit(*a, **k)
            self.jobs[n].update(status="failed", error="ComfyUI is not responding")
            return n
    wa.start(dbp, "Lobby")
    wa.set_layout(dbp, None, "single")
    with pytest.raises(wa.WallArtError, match="failed straight away"):
        wa.render(dbp, None, prompt="icebergs", bridge=Failing(), wait=2)

