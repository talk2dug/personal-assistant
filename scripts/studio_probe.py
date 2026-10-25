"""End-to-end check of the Design Studio API as the headset sees it (core/studio.py, routes/studio.py).

Run on the Jarvis box with the services up: it pairs itself with a temporary device token (revoked
at exit), opens a NEW design called "studio probe" (so his own designs are untouched), builds a
project box with a Pi 5 mount and an L-bracket with a brace, checks the meshes download, undoes,
and asks for a print plan WITHOUT confirming it (nothing is queued).

    python scripts/studio_probe.py [--url http://127.0.0.1:8080] [--keep]
"""
import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from assistant.config import load_config  # noqa: E402
from assistant.core import db, paired_devices  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--keep", action="store_true", help="leave the probe design open on the bench")
    args = ap.parse_args()
    cfg = load_config("config.json")
    owner = next(u for u in cfg.users if u.role == "owner")
    owner_id = db.get_user_by_chat_id(cfg.db_path, owner.telegram_chat_id)["id"]
    token = paired_devices.issue_token(cfg.db_path, owner_id, "studio probe")
    device_id = paired_devices.resolve_token(cfg.db_path, token)["device_id"]

    def call(method, path, body=None):
        req = urllib.request.Request(args.url + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        t = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            raise SystemExit(f"{method} {path} -> {e.code}: {e.read().decode()[:300]}")
        ms = (time.monotonic() - t) * 1000
        return (json.loads(data) if data[:1] in (b"{", b"[") else data), ms

    previous = None
    try:
        st, _ = call("GET", "/api/headset/studio/state")
        previous = st["design"]["id"]
        st, ms = call("POST", "/api/headset/studio/new", {"name": "studio probe"})
        print(f"new design {st['design']['id']} ({ms:.0f} ms)")
        st, ms = call("POST", "/api/headset/studio/ops", {"ops": [
            {"op": "project_box", "inner": [110, 95, 45]},
            {"op": "mount", "component": "pi 5", "toward": "back"}]})
        print(f"box + Pi 5 mount: {len(st['parts'])} parts, {len(st['meshes'])} meshes, results {st['results'][1]['cutouts']} ({ms:.0f} ms)")
        st, ms = call("POST", "/api/headset/studio/ops", {"ops": [
            {"op": "add", "kind": "plate", "size": [60, 40, 3], "at": [0, -150]},
            {"op": "add", "kind": "box", "size": [60, 3, 40], "at": [0, -131.5, 3]}]})
        ids = [r["added"] for r in st["results"]]
        st, ms = call("POST", "/api/headset/studio/ops", {"ops": [{"op": "gusset", "a": ids[0], "b": ids[1]}]})
        print(f"brace: {st['results'][0]['gussets']} leg {st['results'][0]['leg_mm']} mm ({ms:.0f} ms)")
        for m in st["meshes"]:
            data, ms = call("GET", m["url"])
            assert data[:4] == b"glTF", m["url"]
        print(f"{len(st['meshes'])} meshes download as GLB; warnings: {st['warnings'] or 'none'}")
        v = st["design"]["version"]
        same, ms = call("GET", f"/api/headset/studio/state?since={v}")
        print(f"poll unchanged={same.get('unchanged')} ({ms:.0f} ms)")
        st, _ = call("POST", "/api/headset/studio/undo")
        print(f"undo -> {len(st['parts'])} parts")
        plan, ms = call("POST", "/api/headset/studio/print", {})
        print(f"print plan ({ms:.0f} ms, NOT confirmed): {plan['plan']}")
    finally:
        if previous and not args.keep:
            call("POST", "/api/headset/studio/open", {"id": previous})
        paired_devices.revoke(cfg.db_path, owner_id, device_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
