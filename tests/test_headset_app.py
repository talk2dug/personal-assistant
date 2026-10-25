import json

from assistant.web.routes.headset_app import latest


def _build(tmp_path, size=10, **over):
    apk = tmp_path / "jarvis.apk"
    apk.write_bytes(b"x" * size)
    info = {"version_code": 427000, "version_name": "0.261025.1600", "built": "2026-10-25T16:00:00Z",
            "size": size, "sha256": "ab" * 32, "dev": True, **over}
    (tmp_path / "jarvis.apk.json").write_text(json.dumps(info), encoding="utf-8")
    return apk


def test_finished_build_is_offered(tmp_path):
    info = latest(_build(tmp_path))
    assert info["version_code"] == 427000 and info["size"] == 10 and info["dev"] is True


def test_build_in_progress_is_not_offered(tmp_path):
    apk = _build(tmp_path)
    apk.write_bytes(b"x" * 4)                       # Unity rewriting the APK: size no longer matches
    assert latest(apk) is None


def test_no_sidecar_no_build(tmp_path):
    apk = tmp_path / "jarvis.apk"
    apk.write_bytes(b"x")
    assert latest(apk) is None


def test_bad_sidecar(tmp_path):
    apk = _build(tmp_path)
    (tmp_path / "jarvis.apk.json").write_text("{not json", encoding="utf-8")
    assert latest(apk) is None
