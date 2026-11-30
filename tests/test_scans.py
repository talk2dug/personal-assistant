"""LiDAR scans from the iPhone (routes/scans.py): create, stream files in, list, fetch, delete."""
from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient

from assistant.config import UserConfig
from assistant.core import db, paired_devices
from assistant.web.app import create_app


@dataclass
class FakeConfig:
    db_path: str
    generated_media_path: str
    users: list = field(default_factory=list)
    timezone: str = "America/New_York"
    web_session_secret: str = "test-secret"
    device_api_key: str = "device-secret"


class FakeLLM:
    def chat(self, messages, tools=None, think=False):
        return {"role": "assistant", "content": "Sir."}


@pytest.fixture
def setup(tmp_path):
    path = str(tmp_path / "test.db")
    db.init_db(path)
    db.upsert_user(path, "111", "Dug", "owner")
    owner = db.get_user_by_chat_id(path, "111")["id"]
    cfg = FakeConfig(db_path=path, generated_media_path=str(tmp_path / "generated"), users=[
        UserConfig(telegram_chat_id="111", display_name="Dug", role="owner", web_password="ownerpass")])
    app = create_app(cfg, FakeLLM(), era=None, calendar=None, static_dir=None)
    token = paired_devices.issue_token(path, owner, "iPhone")
    return TestClient(app), {"Authorization": f"Bearer {token}"}, tmp_path


def test_a_room_scan_round_trips(setup):
    client, auth, tmp = setup
    r = client.post("/api/headset/scans", headers=auth,
                    json={"kind": "room", "name": "Garage", "files": ["map.png", "map.yaml"]})
    scan_id = r.json()["id"]
    assert scan_id.endswith("-room-garage")
    assert client.post(f"/api/headset/scans/{scan_id}/files/map.yaml", headers=auth,
                       content=b"image: map.png\nresolution: 0.05\n").json()["bytes"] > 0
    listed = client.get("/api/headset/scans", headers=auth).json()["scans"]
    assert listed[0]["id"] == scan_id and listed[0]["name"] == "Garage" and listed[0]["complete"] is False
    client.post(f"/api/headset/scans/{scan_id}/files/map.png", headers=auth, content=b"\x89PNG")
    assert client.get(f"/api/headset/scans/{scan_id}", headers=auth).json()["complete"] is True
    assert client.get(f"/api/headset/scans/{scan_id}/files/map.yaml", headers=auth).content.startswith(b"image:")
    assert client.get("/api/headset/scans?kind=object", headers=auth).json()["scans"] == []
    client.delete(f"/api/headset/scans/{scan_id}", headers=auth)
    assert not (tmp / "generated" / "scans" / scan_id).exists()


def test_bad_names_and_strangers_are_refused(setup):
    client, auth, _ = setup
    assert client.post("/api/headset/scans", json={"kind": "room"}).status_code == 401
    assert client.post("/api/headset/scans", headers=auth, json={"kind": "car"}).status_code == 400
    scan_id = client.post("/api/headset/scans", headers=auth, json={"kind": "object"}).json()["id"]
    for name in ("meta.json", "run.exe", "..%2Fx.png", ".hidden.png"):
        assert client.post(f"/api/headset/scans/{scan_id}/files/{name}", headers=auth,
                           content=b"x").status_code in (400, 404)
    assert client.post(f"/api/headset/scans/{scan_id}/files/model.stl", headers=auth,
                       content=b"").status_code == 400
    assert client.get("/api/headset/scans/..%2F..%2Fsecrets", headers=auth).status_code == 404


def _stl(size_mm: float = 20.0) -> bytes:
    """A binary STL tetrahedron."""
    import struct
    s = size_mm
    v = [(0, 0, 0), (s, 0, 0), (0, s, 0), (0, 0, s)]
    faces = [(0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3)]
    out = b"\0" * 80 + struct.pack("<I", len(faces))
    for f in faces:
        out += struct.pack("<3f", 0, 0, 0) + b"".join(struct.pack("<3f", *v[i]) for i in f) + b"\0\0"
    return out


def test_a_scanned_object_goes_into_the_print_queue(setup):
    from assistant.core import print_farm
    client, auth, tmp = setup
    scan_id = client.post("/api/headset/scans", headers=auth,
                          json={"kind": "object", "name": "Knob", "files": ["model.stl"]}).json()["id"]
    assert client.post("/api/headset/print", headers=auth, json={"source": f"scan:{scan_id}"}).status_code == 404
    client.post(f"/api/headset/scans/{scan_id}/files/model.stl", headers=auth, content=_stl())
    glb = client.get(f"/api/headset/print/scan/{scan_id}/glb", headers=auth)
    assert glb.status_code == 200 and glb.content[:4] == b"glTF"
    job = client.post("/api/headset/print", headers=auth,
                      json={"source": f"scan:{scan_id}", "material": "petg", "quality": "fine", "copies": 2}).json()
    assert job["name"] == "Knob" and job["material"] == "petg" and job["copies"] == 2 and job["status"] == "queued"
    assert job["source"].endswith("model.stl")
    assert [j["id"] for j in print_farm.jobs(str(tmp / "test.db"))] == [job["id"]]


def test_print_sources_are_checked(setup):
    client, auth, _ = setup
    for source, code in (("lib-999", 404), ("lib-abc", 404), ("design:nope", 404), ("design:../../x", 404),
                         ("scan:../../etc", 404), ("C:/Windows/win.ini", 400)):
        assert client.post("/api/headset/print", headers=auth, json={"source": source}).status_code == code, source
    assert client.post("/api/headset/print", json={"source": "lib-1"}).status_code == 401
