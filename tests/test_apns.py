"""Push to the iPhone app (core/apns.py): which tokens get a notification, and that a broken
or missing push setup never gets in the way of the notification itself."""
import pytest

from assistant.core import apns, paired_devices

TOKEN = "ab" * 32


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "jarvis.db")


def _device(db_path, name="Jarvis iPhone"):
    token = paired_devices.issue_token(db_path, 1, name)
    return paired_devices.resolve_token(db_path, token)["device_id"]


def test_a_registered_phone_is_a_target(db_path):
    device = _device(db_path)
    apns.register(db_path, device, TOKEN.upper(), "sandbox")
    assert apns.targets(db_path) == [{"token": TOKEN, "environment": "sandbox", "device_id": device}]


def test_registering_again_moves_the_token_instead_of_duplicating_it(db_path):
    first, second = _device(db_path), _device(db_path, "Other")
    apns.register(db_path, first, TOKEN, "sandbox")
    apns.register(db_path, second, TOKEN, "production")
    assert apns.targets(db_path) == [{"token": TOKEN, "environment": "production", "device_id": second}]


def test_a_revoked_pairing_gets_no_pushes(db_path):
    device = _device(db_path)
    apns.register(db_path, device, TOKEN, "sandbox")
    paired_devices.revoke(db_path, 1, device)
    assert apns.targets(db_path) == []


@pytest.mark.parametrize("token,env", [("not-hex!", "sandbox"), ("", "sandbox"), (TOKEN, "staging")])
def test_junk_is_refused(db_path, token, env):
    with pytest.raises(ValueError):
        apns.register(db_path, _device(db_path), token, env)


def test_push_without_a_key_is_zero_not_an_error(db_path, monkeypatch):
    monkeypatch.setattr(apns, "_sender", None)
    monkeypatch.setattr(apns, "_sender_failed", "")

    class Cfg:
        pass
    cfg = Cfg()
    cfg.db_path = db_path
    apns.register(db_path, _device(db_path), TOKEN, "sandbox")
    assert apns.push(cfg, "Bins go out tonight.") == 0


def test_a_dead_token_is_forgotten(db_path, monkeypatch):
    class Dead:
        def send(self, *a, **k):
            return "Unregistered"
    monkeypatch.setattr(apns, "_get_sender", lambda cfg: Dead())

    class Cfg:
        pass
    cfg = Cfg()
    cfg.db_path = db_path
    apns.register(db_path, _device(db_path), TOKEN, "sandbox")
    assert apns.push(cfg, "hello") == 0
    assert apns.targets(db_path) == []
