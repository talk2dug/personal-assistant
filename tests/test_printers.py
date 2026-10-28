"""His five Kobra 3s on Tailscale (2026-10-24): discovery, status, the end-of-print message,
cameras appearing, and the chat tools' confirmation for cancel/start."""
import json

import pytest

from assistant.core import business_db, db as core_db, engine, printers, vision


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "t.db")
    core_db.init_db(p)
    business_db.init_business_db(p)
    vision.init_vision_db(p)
    core_db.upsert_user(p, "chat-1", "Jack", "owner")
    return p


PEERS = [
    {"name": "kobra3-166", "host": "100.0.0.66", "dns": "kobra3-166.ts.net", "online": True, "os": "linux"},
    {"name": "kobra-1", "host": "100.0.0.1", "dns": "kobra-1.ts.net", "online": False, "os": "linux"},
    {"name": "jarvis-pi", "host": "100.0.0.9", "dns": "jarvis-pi.ts.net", "online": True, "os": "linux"},
    {"name": "iphone182", "host": "100.0.0.5", "dns": "", "online": True, "os": "iOS"},
]


@pytest.fixture
def tailnet(monkeypatch):
    infos = {"100.0.0.66": {"state": "ready", "device_type": "Anycubic Kobra 3"}}
    monkeypatch.setattr(printers, "info", lambda host, timeout=3: infos.get(host))
    return infos


def test_discovery_keeps_printers_and_ignores_other_devices(path, tailnet):
    changed = printers.discover(path, PEERS)
    names = {p["name"]: p for p in printers.all_printers(path)}
    assert set(names) == {"kobra3-166", "kobra-1"}, "a pi that doesn't answer Moonraker is not a printer"
    assert names["kobra3-166"]["online"] and names["kobra3-166"]["model"] == "Anycubic Kobra 3"
    assert names["kobra3-166"]["location"] == "home" and names["kobra-1"]["location"] == "office"
    assert not names["kobra-1"]["online"], "an office printer stays known while it's offline"
    assert {c["added"] for c in changed} == {"kobra3-166", "kobra-1"}


def test_a_new_printer_is_found_without_code(path, tailnet):
    tailnet["100.0.0.70"] = {"state": "ready", "device_type": "Anycubic Kobra 3 V2"}
    printers.discover(path, PEERS + [{"name": "garage-printer", "host": "100.0.0.70", "dns": "",
                                      "online": True, "os": "linux"}])
    assert printers.find(path, "garage printer")["model"] == "Anycubic Kobra 3 V2"


def test_find_understands_how_he_says_it(path, tailnet):
    printers.discover(path, PEERS)
    assert printers.find(path, "166")["name"] == "kobra3-166"
    assert printers.find(path, "Kobra 1")["name"] == "kobra-1"
    assert printers.find(path, "nothing") is None


def _moonraker(state="printing", progress=0.5, duration=3600, webhooks="ready"):
    return {"status": {
        "print_stats": {"state": state, "filename": "bracket.gcode", "print_duration": duration,
                        "info": {"current_layer": 40, "total_layer": 80}, "message": ""},
        "display_status": {"progress": progress},
        "virtual_sdcard": {"filament_type": "PETG"},
        "webhooks": {"state": webhooks, "state_message": "Printer is ready"},
        "extruder": {"temperature": 244.6, "target": 245}, "heater_bed": {"temperature": 80, "target": 80}}}


def test_status_reads_progress_time_left_and_temps(monkeypatch):
    monkeypatch.setattr(printers, "moonraker", lambda host, p, **kw: _moonraker())
    st = printers.status({"name": "kobra3-166", "host": "x", "location": "home"})
    assert st["state"] == "printing" and st["progress"] == 50.0 and st["remaining_min"] == 60
    assert st["layer"] == 40 and st["layers"] == 80 and st["nozzle"] == {"temp": 245, "target": 245}


def test_an_unreachable_printer_is_a_status_not_an_exception(monkeypatch):
    def boom(*a, **k):
        raise TimeoutError()
    monkeypatch.setattr(printers, "moonraker", boom)
    assert printers.status({"name": "kobra-1", "host": "x"})["state"] == "offline"


def test_he_hears_when_a_print_ends_and_only_then(path, tailnet, monkeypatch):
    printers.discover(path, PEERS)
    monkeypatch.setattr(printers, "discover", lambda db: [])
    monkeypatch.setattr(printers, "snapshot", lambda p: None)
    said = []
    say = lambda topic, body, prio: said.append(body)  # noqa: E731
    state = {"s": "printing"}

    def moonraker(host, p, **kw):
        if host != "100.0.0.66":
            raise TimeoutError()                   # the office printer is off
        return _moonraker(state["s"])
    monkeypatch.setattr(printers, "moonraker", moonraker)
    printers.watch_tick(path, say)                  # first look: nothing to report
    printers.watch_tick(path, say)                  # still printing
    assert said == []
    state["s"] = "complete"
    printers.watch_tick(path, say)
    assert len(said) == 1 and "kobra3-166" in said[0] and "finished" in said[0] and "bracket" in said[0]
    printers.watch_tick(path, say)
    assert len(said) == 1, "said once, not every tick"


def test_a_camera_is_registered_when_one_starts_working(path, tailnet, monkeypatch):
    printers.discover(path, PEERS)
    monkeypatch.setattr(printers, "discover", lambda db: [])
    monkeypatch.setattr(printers, "moonraker", lambda host, p, **kw: _moonraker("standby"))
    monkeypatch.setattr(printers, "snapshot", lambda p: b"\xff\xd8jpeg")
    printers.watch_tick(path)
    cam = vision.get_camera(path, "printer-kobra3-166")
    assert cam and cam["enabled"] and "action=stream" in cam["url"]
    assert not vision.watches_house(cam), "no person detection on a print bed"
    monkeypatch.setattr(printers, "snapshot", lambda p: None)
    printers.watch_tick(path)
    assert not vision.get_camera(path, "printer-kobra3-166")["enabled"]


def test_pause_happens_but_cancel_and_start_wait_for_his_yes(path, tailnet, monkeypatch):
    printers.discover(path, PEERS)
    done = []
    monkeypatch.setattr(printers, "act", lambda host, action, filename=None: done.append(action) or {"ok": True})
    out = json.loads(engine._printer_tool(path, 1, "printer_control", {"printer": "166", "action": "pause"}))
    assert out["ok"] and done == ["pause"]
    out = json.loads(engine._printer_tool(path, 1, "printer_control", {"printer": "166", "action": "cancel"}))
    assert out["status"] == "awaiting_confirmation" and done == ["pause"]
    pending = core_db.get_pending_batch(path, 1)
    assert pending and pending[0]["tool_name"] == "printer_control"
    engine.execute_pending_action(pending[0])
    assert done == ["pause", "cancel"]


def test_start_needs_a_file(path, tailnet):
    printers.discover(path, PEERS)
    out = json.loads(engine._printer_tool(path, 1, "printer_control", {"printer": "166", "action": "start"}))
    assert "file" in out["error"]


# --- bad-print detection (print_watch.py, ported from print-station's print-monitor.js) ---

from assistant.core import print_watch  # noqa: E402

OK = {"spaghetti": 0.05, "needs_attention": False, "summary": "Clean walls."}
SPAGHETTI = {"spaghetti": 0.92, "needs_attention": True, "summary": "Tangled filament over the part."}
STRINGY = {"stringing": 0.8, "needs_attention": True, "summary": "Fine strings between towers."}


@pytest.fixture
def watched(path, tailnet, monkeypatch):
    printers.discover(path, PEERS)
    p = printers.find(path, "166")
    monkeypatch.setattr(printers, "snapshot", lambda pr: b"\xff\xd8jpeg")
    acts = []
    monkeypatch.setattr(printers, "act", lambda host, action, filename=None: acts.append(action) or {"ok": True})
    frames = []
    monkeypatch.setattr(print_watch, "score", lambda bridge, jpeg, st=None: frames.pop(0))
    said = []
    say = lambda topic, body, prio: said.append(body)  # noqa: E731
    st = {"state": "printing", "file": "bracket.gcode"}

    def look(*scores):
        frames.extend(scores)
        return [print_watch.check(path, object(), p, st, say) for _ in scores]
    return look, acts, said


def test_one_bad_frame_does_nothing(watched):
    look, acts, said = watched
    look(OK, SPAGHETTI, OK)
    assert acts == [] and said == []


def test_spaghetti_twice_pauses_and_tells_him(watched):
    look, acts, said = watched
    look(SPAGHETTI, SPAGHETTI)
    assert acts == ["pause"] and len(said) == 1 and "Paused kobra3-166" in said[0]


def test_lesser_faults_are_a_message_once_per_print(watched):
    look, acts, said = watched
    look(STRINGY, STRINGY, STRINGY, STRINGY)
    assert acts == [] and len(said) == 1 and "stringing" in said[0]


def test_auto_pause_can_be_turned_off(watched, path):
    core_db.set_setting(path, print_watch.AUTO_PAUSE_KEY, "0")
    look, acts, said = watched
    look(SPAGHETTI, SPAGHETTI)
    assert acts == [] and len(said) == 1 and "spaghetti" in said[0]


def test_the_start_workaround_for_a_stale_job(monkeypatch):
    import httpx
    calls = []

    def moonraker(host, path, method="GET", **kw):
        calls.append(path)
        if path == "/printer/print/start" and calls.count(path) == 1:
            req = httpx.Request("POST", "http://x")
            raise httpx.HTTPStatusError("400", request=req, response=httpx.Response(400, text="error 10101", request=req))
        if path.startswith("/printer/objects/query"):
            return {"status": {"print_stats": {"state": "standby"}}}
        return {}
    monkeypatch.setattr(printers, "moonraker", moonraker)
    monkeypatch.setattr("time.sleep", lambda s: None)
    out = printers.act("x", "start", "bracket.gcode")
    assert out["ok"] and "/printer/print/cancel" in calls and calls.count("/printer/print/start") == 2


def test_the_start_workaround_without_an_ace_hub(monkeypatch):
    import httpx
    sent = []

    def moonraker(host, path, method="GET", params=None, **kw):
        if path == "/printer/print/start":
            req = httpx.Request("POST", "http://x")
            raise httpx.HTTPStatusError("400", request=req,
                                        response=httpx.Response(400, text="11503 filament hub not exist", request=req))
        sent.append((path, params))
        return {}
    monkeypatch.setattr(printers, "moonraker", moonraker)
    out = printers.act("x", "start", "bracket.gcode")
    assert out["ok"] and sent == [("/printer/gcode/script", {"script": 'SDCARD_PRINT_BEGIN FILENAME="bracket.gcode"'})]


# --- self-adjusting (Jack 2026-10-24: "a print farm that will self adjust the prints") ---

from contextlib import closing  # noqa: E402

PRINTING = {"state": "printing", "file": "bracket_rapid_petg.gcode", "filament": "PETG",
            "nozzle": {"temp": 240, "target": 240}, "bed": {"temp": 80, "target": 80}, "flow": 1.0,
            "elapsed_min": 45, "layer": 60}


@pytest.fixture
def adjusting(path, tailnet, monkeypatch):
    printers.discover(path, PEERS)
    p = printers.find(path, "166")
    monkeypatch.setattr(printers, "snapshot", lambda pr: b"\xff\xd8jpeg")
    sent = []
    monkeypatch.setattr(printers, "gcode", lambda host, script, timeout=30: sent.append(script))
    frames = []
    monkeypatch.setattr(print_watch, "score", lambda bridge, jpeg, st=None: frames.pop(0))
    said = []

    def look(st, *scores):
        frames.extend(scores)
        for _ in scores:
            print_watch.check(path, object(), p, st, lambda t, b, pr: said.append(b))
    return look, sent, said


def test_stringing_twice_turns_the_nozzle_down_and_says_so(adjusting):
    look, sent, said = adjusting
    look(PRINTING, STRINGY, STRINGY)
    assert sent == ["M104 S235"] and "nozzle 240C -> 235C" in said[-1]


def test_adjustments_wait_between_steps_and_stop_at_three(adjusting, monkeypatch):
    look, sent, said = adjusting
    look(PRINTING, STRINGY, STRINGY, STRINGY)
    assert sent == ["M104 S235"], "six minutes between steps"
    monkeypatch.setattr(print_watch, "COOLDOWN_S", 0)
    for target in (235, 230, 225):
        look({**PRINTING, "nozzle": {"temp": target, "target": target}}, STRINGY)
    assert sent == ["M104 S235", "M104 S230", "M104 S225"], "three steps per print, no more"


def test_the_nozzle_never_goes_below_the_filaments_floor(adjusting):
    look, sent, said = adjusting
    look({**PRINTING, "nozzle": {"temp": 222, "target": 222}}, STRINGY, STRINGY)
    assert sent == ["M104 S220"]
    look({**PRINTING, "file": "other.gcode", "nozzle": {"temp": 220, "target": 220}}, STRINGY, STRINGY)
    assert sent == ["M104 S220"], "already at PETG's 220 floor"


def test_under_extrusion_raises_flow_and_warping_raises_the_bed(adjusting):
    look, sent, said = adjusting
    under = {"under_extrusion": 0.8, "needs_attention": True, "summary": "Gaps in walls."}
    warp = {"warping": 0.85, "needs_attention": True, "summary": "Corner lifting."}
    look(PRINTING, under, under)
    look({**PRINTING, "file": "b.gcode"}, warp, warp)
    assert sent == ["M221 S105", "M140 S85"]


def test_self_adjust_off_means_tell_only(adjusting, path):
    core_db.set_setting(path, print_watch.SELF_ADJUST_KEY, "0")
    look, sent, said = adjusting
    look(PRINTING, STRINGY, STRINGY)
    assert sent == [] and "stringing" in said[-1]


def test_young_prints_are_looked_at_three_times_as_often(path):
    from datetime import datetime, timedelta, timezone
    with closing(print_watch._conn(path)) as conn:
        conn.execute("INSERT INTO print_checks (printer, file, at) VALUES ('p', 'f', ?)",
                     ((datetime.now(timezone.utc) - timedelta(seconds=25)).isoformat(),))
        conn.commit()
    assert print_watch.due(path, "p", {"elapsed_min": 3, "layer": 2})
    assert not print_watch.due(path, "p", {"elapsed_min": 90, "layer": 120})


# --- the farm (print_farm.py) ---

from assistant.core import print_farm  # noqa: E402


@pytest.fixture
def farm(path, tailnet, tmp_path, monkeypatch):
    printers.discover(path, PEERS)
    stl = tmp_path / "bracket.stl"
    stl.write_bytes(b"solid x\nendsolid x\n")
    statuses = {"kobra3-166": {"name": "kobra3-166", "state": "idle"},
                "kobra-1": {"name": "kobra-1", "state": "offline"}}
    monkeypatch.setattr(printers, "fleet", lambda db: list(statuses.values()))
    return str(stl), statuses


def test_nothing_starts_until_he_says_the_bed_is_clear(path, farm):
    stl, _ = farm
    print_farm.set_material(path, "kobra3-166", "rapid petg")
    print_farm.add_job(path, stl, material="PETG")
    assert print_farm.plan(path) == []
    print_farm.set_bed_clear(path, "kobra3-166")
    (job, printer), = print_farm.plan(path)
    assert printer["name"] == "kobra3-166"


def test_a_job_only_goes_to_the_right_filament_and_place(path, farm):
    stl, _ = farm
    print_farm.set_material(path, "kobra3-166", "petg")
    print_farm.set_bed_clear(path, "kobra3-166")
    print_farm.add_job(path, stl, material="pla")
    print_farm.add_job(path, stl, material="petg", location="office")
    assert print_farm.plan(path) == [], "PLA job, PETG loaded; PETG job, but it wants the office"


def test_a_job_runs_slice_upload_level_start(path, farm, monkeypatch):
    stl, _ = farm
    print_farm.set_material(path, "kobra3-166", "rapid_petg")
    print_farm.set_bed_clear(path, "kobra3-166")
    job = print_farm.add_job(path, stl, material="petg")
    steps = []
    monkeypatch.setattr(print_farm, "slice_job", lambda db, j, p, m: steps.append(("slice", m)) or
                        {"gcode": stl, "est_min": 95, "filament_g": 40.0})
    monkeypatch.setattr(printers, "upload", lambda p, g: steps.append("upload") or "bracket.gcode")
    monkeypatch.setattr(print_farm, "prepare", lambda host: steps.append("prepare"))
    monkeypatch.setattr(printers, "act", lambda host, a, f=None: steps.append((a, f)) or {"ok": True})
    monkeypatch.setattr(print_farm, "start_hold", lambda *a: False)
    starts = iter([("old", {"auto_leveling": 0}), ("new", {"auto_leveling": 1})])
    monkeypatch.setattr(printers, "last_start_settings", lambda host: next(starts))
    said = []
    started = print_farm.dispatch(path, lambda t, b, p: said.append(b), run_async=False)
    assert started and steps == [("slice", "rapid_petg"), "upload", "prepare", ("start", "bracket.gcode")]
    j = print_farm.get_job(path, job["id"])
    assert j["status"] == "printing" and j["est_min"] == 95
    p = printers.find(path, "kobra3-166")
    assert p["job_id"] == job["id"] and not p["bed_clear"], "the bed is no longer clear once it prints"
    assert "Started" in said[0]


def test_a_failed_prep_gives_the_bed_back_and_cools_the_printer(path, farm, monkeypatch):
    stl, _ = farm
    print_farm.set_material(path, "kobra3-166", "petg")
    print_farm.set_bed_clear(path, "kobra3-166")
    job = print_farm.add_job(path, stl)
    monkeypatch.setattr(print_farm, "slice_job", lambda db, j, p, m: {"gcode": stl, "est_min": 1, "filament_g": 1})
    monkeypatch.setattr(printers, "upload", lambda p, g: "x.gcode")
    sent = []
    monkeypatch.setattr(printers, "gcode", lambda host, script, timeout=30: sent.append(script))

    def boom(host):
        raise RuntimeError("probe failed")
    monkeypatch.setattr(print_farm, "prepare", boom)
    print_farm.dispatch(path, None, run_async=False)
    assert print_farm.get_job(path, job["id"])["status"] == "failed"
    p = printers.find(path, "kobra3-166")
    assert p["bed_clear"] and not p["job_id"] and "M104 S0\nM140 S0" in sent


def test_a_finished_job_closes_and_teaches_the_next_slice(path, farm):
    stl, _ = farm
    print_farm.set_material(path, "kobra3-166", "petg")
    job = print_farm.add_job(path, stl)
    with closing(print_farm._conn(path)) as conn:
        conn.execute("UPDATE printers SET job_id = ? WHERE name = 'kobra3-166'", (job["id"],))
        conn.execute("UPDATE print_jobs SET status = 'printing', printer = 'kobra3-166' WHERE id = ?", (job["id"],))
        conn.commit()
    with closing(print_watch._conn(path)) as conn:
        conn.execute("INSERT INTO print_adjustments (printer, file, job_id, at, fault, setting, before, after) "
                     "VALUES ('kobra3-166', 'f', ?, 'now', 'stringing', 'nozzle', 240, 235)", (job["id"],))
        conn.commit()
    extra = print_farm.on_print_end(path, printers.find(path, "kobra3-166"), "finished")
    assert print_farm.get_job(path, job["id"])["status"] == "done" and "nozzle -5C" in extra
    args = print_farm.slice_args(stl, "kobra3", "petg", "standard", 1, print_farm.tuning(path, "kobra3-166", "petg"))
    assert args[args.index("--temperature") + 1] == str(int(print_farm.filament_profile("petg")["temperature"]) - 5)


def test_rapid_filament_slices_at_kobra_speed(path, farm):
    stl, _ = farm
    args = print_farm.slice_args(stl, "kobra3v2", "rapid_petg", "standard", 1, {})
    assert args[args.index("--infill-speed") + 1] == "300" and "--center" in args
    assert "--duplicate" in print_farm.slice_args(stl, "kobra3v2", "petg", "standard", 4, {})


def test_the_queue_finds_models_by_name(path, tmp_path):
    import sqlite3 as _sq
    f = tmp_path / "Paint_Cube_Handle.STL"
    f.write_bytes(b"x")
    with closing(_sq.connect(path)) as conn:
        conn.execute("CREATE TABLE model_files (id INTEGER PRIMARY KEY, path TEXT, root TEXT, folder TEXT, "
                     "name TEXT, ext TEXT)")
        conn.execute("INSERT INTO model_files VALUES (175, ?, 'D:', 'Paint Cubes', 'Paint_Cube_Handle', '.STL')",
                     (str(f),))
        conn.commit()
    assert print_farm.resolve_model(path, "paint cube handle")["path"] == str(f)
    assert print_farm.resolve_model(path, "lib-175")["path"] == str(f)


def test_queue_print_and_bed_clear_from_chat(path, farm, tmp_path):
    import json as _json
    stl, _ = farm
    out = _json.loads(engine._printer_tool(path, 1, "queue_print", {"model": stl, "material": "petg"}))
    assert out["queued"]["status"] == "queued" and out["printers_with_clear_beds"] == []
    out = _json.loads(engine._printer_tool(path, 1, "printer_bed_clear", {"printer": "166"}))
    assert out["ok"] and out["jobs_waiting"] == 1
    out = _json.loads(engine._printer_tool(path, 1, "set_printer_filament", {"printer": "166", "material": "Rapid PETG"}))
    assert out["filament"] == "rapid_petg"
    q = _json.loads(engine._printer_tool(path, 1, "print_queue", {}))
    assert q["jobs"][0]["material"] == "petg" and any(p["bed_clear"] for p in q["printers"])
    out = _json.loads(engine._printer_tool(path, 1, "cancel_print_job", {"job_id": q["jobs"][0]["id"]}))
    assert out["cancelled"]["status"] == "cancelled"


def test_a_job_caught_mid_prep_by_a_restart_is_released(path, farm, monkeypatch):
    stl, _ = farm
    print_farm.set_material(path, "kobra3-166", "petg")
    job = print_farm.add_job(path, stl)
    with closing(print_farm._conn(path)) as conn:
        conn.execute("UPDATE printers SET job_id = ? WHERE name = 'kobra3-166'", (job["id"],))
        conn.execute("UPDATE print_jobs SET status = 'preparing', step = 'levelling', printer = 'kobra3-166' WHERE id = ?",
                     (job["id"],))
        conn.commit()
    monkeypatch.setattr(printers, "status", lambda p: {"state": "idle"})
    sent, said = [], []
    monkeypatch.setattr(printers, "gcode", lambda host, script, timeout=30: sent.append(script))
    assert print_farm.recover(path, lambda t, b, p: said.append(b)) == [job["id"]]
    j = print_farm.get_job(path, job["id"])
    assert j["status"] == "failed" and "restart" in j["error"]
    p = printers.find(path, "kobra3-166")
    assert not p["job_id"] and not p["bed_clear"] and sent == ["M104 S0\nM140 S0"] and "interrupted" in said[0]


# --- print settings (2026-10-26: bed adhesion, parts sliced the way he chooses) ----------------------

def _stl(path, verts, faces):
    import struct
    with open(path, "wb") as fh:
        fh.write(b" " * 80 + struct.pack("<I", len(faces)))
        for f in faces:
            fh.write(struct.pack("<3f", 0, 0, 0) + b"".join(struct.pack("<3f", *verts[i]) for i in f) + b"\0\0")


def _box(path, sx, sy, sz):
    v = [(x * sx, y * sy, z * sz) for x, y, z in
         [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]]
    f = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7),
         (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    _stl(path, v, f)


def test_settings_validate_and_map_to_slicer_args():
    from assistant.core import print_farm as pf
    s = pf.validate_settings({"adhesion": "brim", "brim_mm": "8", "supports": "buildplate", "infill": "30%", "walls": 4})
    assert s == {"adhesion": "brim", "brim_mm": 8.0, "supports": "plate", "infill": 30, "walls": 4}
    args = pf.settings_args({**pf.BASE_SETTINGS, **s}, "brim", "petg", {"bed_offset": 0})
    assert "--brim-width" in args and args[args.index("--brim-width") + 1] == "8"
    assert "--support-material-buildplate-only" in args and "--fill-density" in args and "--perimeters" in args
    assert "--first-layer-speed" in args                              # gentle by default
    import pytest
    with pytest.raises(ValueError):
        pf.validate_settings({"adhesion": "glue"})


def test_auto_adhesion_brims_a_tall_thin_part_not_a_flat_one(tmp_path):
    from assistant.core import print_farm as pf
    flat, tall = str(tmp_path / "flat.stl"), str(tmp_path / "tall.stl")
    _box(flat, 60, 60, 4)
    _box(tall, 10, 10, 50)
    assert pf.adhesion_for({"adhesion": "auto"}, flat)[0] == "skirt"
    assert pf.adhesion_for({"adhesion": "auto"}, tall)[0] == "brim"
    assert pf.adhesion_for({"adhesion": "raft"}, flat) == ("raft", "as chosen")


def test_auto_orient_lays_a_standing_plate_flat(tmp_path):
    from assistant.core import print_farm as pf
    src = str(tmp_path / "plate.stl")
    _box(src, 60, 3, 40)                                              # a plate standing on its 60 x 3 edge
    pf.OUT_DIR, old = str(tmp_path / "out"), pf.OUT_DIR
    try:
        out, info = pf.oriented_source(src)
    finally:
        pf.OUT_DIR = old
    assert info["turned"] and info["height_mm"] == pytest.approx(3, abs=0.01) and info["contact_mm2"] > 2000


def test_queued_job_settings_and_defaults(tmp_path):
    from assistant.core import db as core_db, print_farm as pf
    dbp = str(tmp_path / "j.db")
    core_db.init_db(dbp)
    src = str(tmp_path / "part.stl")
    _box(src, 20, 20, 20)
    job = pf.add_job(dbp, src, material="petg", settings={"adhesion": "brim"})
    pf.set_print_defaults(dbp, "petg", {"supports": "off", "infill": 25})
    eff = pf.effective_settings(dbp, pf.get_job(dbp, job["id"]), "petg")
    assert eff["adhesion"] == "brim" and eff["infill"] == 25 and eff["supports"] == "off"
    pf.set_job_settings(dbp, [job["id"]], {"adhesion": "raft"}, quality="fine")
    j = pf.get_job(dbp, job["id"])
    assert j["quality"] == "fine" and pf.effective_settings(dbp, j, "petg")["adhesion"] == "raft"



def _starts(monkeypatch, before, after):
    seq = iter([before, after])
    monkeypatch.setattr(printers, "last_start_settings", lambda host: next(seq))


def test_a_start_that_levels_passes(monkeypatch):
    _starts(monkeypatch, ("a", {"auto_leveling": 0}), ("b", {"auto_leveling": 1}))
    before = printers.last_start_settings("h")
    print_farm.check_levelled("h", before)


def test_a_start_with_auto_leveling_off_is_refused(monkeypatch):
    _starts(monkeypatch, ("a", {}), ("b", {"auto_leveling": 0}))
    with pytest.raises(RuntimeError, match="Auto leveling when starting"):
        print_farm.check_levelled("h", printers.last_start_settings("h"))


def test_a_start_that_skipped_anycubic_is_refused(monkeypatch):
    # SDCARD_PRINT_BEGIN fallback: no new MQTT start in the log, so the firmware never levels
    _starts(monkeypatch, ("a", {"auto_leveling": 1}), ("a", {"auto_leveling": 1}))
    with pytest.raises(RuntimeError, match="won't be levelled"):
        print_farm.check_levelled("h", printers.last_start_settings("h"))


def test_a_start_that_wont_level_is_cancelled(path, farm, monkeypatch):
    stl, _ = farm
    print_farm.set_material(path, "kobra3-166", "petg")
    print_farm.set_bed_clear(path, "kobra3-166")
    job = print_farm.add_job(path, stl)
    monkeypatch.setattr(print_farm, "slice_job", lambda db, j, p, m: {"gcode": stl, "est_min": 1, "filament_g": 1})
    monkeypatch.setattr(printers, "upload", lambda p, g: "x.gcode")
    monkeypatch.setattr(print_farm, "prepare", lambda host: None)
    monkeypatch.setattr(printers, "gcode", lambda host, script, timeout=30: None)
    acts = []
    monkeypatch.setattr(printers, "act", lambda host, a, f=None: acts.append(a) or {"ok": True})
    _starts(monkeypatch, ("a", {}), ("b", {"auto_leveling": 0}))
    print_farm.dispatch(path, None, run_async=False)
    assert acts == ["start", "cancel"] and print_farm.get_job(path, job["id"])["status"] == "failed"
    assert printers.find(path, "kobra3-166")["bed_clear"], "nothing printed, so the bed is still clear"


def test_an_old_print_ending_doesnt_close_the_job_being_prepared(path, farm):
    stl, _ = farm
    print_farm.set_bed_clear(path, "kobra3-166")
    job = print_farm.add_job(path, stl)
    print_farm._update_job(path, job["id"], status="preparing", step="uploading")
    with closing(printers._conn(path)) as conn:
        conn.execute("UPDATE printers SET job_id = ? WHERE name = 'kobra3-166'", (job["id"],))
        conn.commit()
    print_farm.on_print_end(path, printers.find(path, "kobra3-166"), "cancelled")
    assert print_farm.get_job(path, job["id"])["status"] == "preparing"
    assert printers.find(path, "kobra3-166")["job_id"] == job["id"]
