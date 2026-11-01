"""print_farm.guard_meshes: a print started from the printer's own screen gets the first-layer mesh hold
too (kobra3-166, 2026-10-27), once per printer. hold_mesh: nothing during the printer's own start, load
only on a true zero, never repeat a command that didn't answer (kobra3-164, 2026-11-01)."""
from assistant.core import print_farm as pf


def test_any_first_layer_gets_the_mesh_held_once(monkeypatch):
    fleet = [{"name": "a", "host": "h1", "online": 1}, {"name": "b", "host": "h2", "online": 1},
             {"name": "c", "host": "h3", "online": 0}]
    monkeypatch.setattr(pf.printers, "all_printers", lambda db: fleet)
    reads = {"h1": ("printing", 0.24, 0.0, 0.0), "h2": ("printing", 12.0, -0.2, 900.0)}
    monkeypatch.setattr(pf, "_mesh_adjust", lambda host, timeout=None: reads[host])
    held = []
    monkeypatch.setattr(pf, "hold_mesh", lambda host, name, z_offset=0.0: held.append(name))
    pf._holding.clear()
    pf._holding.add("h1")                      # already held: not started twice
    assert pf.guard_meshes("x") == []
    pf._holding.clear()
    assert pf.guard_meshes("x") == ["a"]       # first layer only, online only


def _run(monkeypatch, reads, gcode=None):
    """hold_mesh over a scripted series of (state, z, correction, filament) reads; returns gcode sent."""
    reads = iter(reads)
    sent = []

    def read(host, timeout=None):
        try:
            return next(reads)
        except StopIteration:
            return ("complete", 5.0, 0.0, 9999.0)
    monkeypatch.setattr(pf, "_mesh_adjust", read)
    monkeypatch.setattr(pf.printers, "gcode", gcode or (lambda host, script, timeout=30: sent.append(script)))
    monkeypatch.setattr("time.sleep", lambda s: None)
    pf.hold_mesh("h", "p", minutes=1)
    return sent


def test_nothing_is_sent_during_the_printers_own_start(monkeypatch):
    # levelling/heating: printing, low Z, zero correction -- but no filament laid yet
    start = [("printing", 0.0, 0.0, 0.0)] * 10
    on = [("printing", 0.24, 0.6, 50.0)] * 5 + [("printing", 1.2, 0.6, 400.0)]
    assert _run(monkeypatch, start + on) == []        # correction already on: nothing to load


def test_a_true_zero_on_the_first_layer_loads_once(monkeypatch):
    off = [("printing", 0.24, 0.0, 50.0)] * 8 + [("printing", 1.2, 0.0, 400.0)]
    assert _run(monkeypatch, off) == ["BED_MESH_PROFILE LOAD=default"]


def test_a_command_that_didnt_answer_is_not_repeated(monkeypatch):
    calls = []

    def stuck(host, script, timeout=30):
        calls.append(script)
        raise TimeoutError("klipper busy")
    off = [("printing", 0.24, 0.0, 50.0)] * 12
    _run(monkeypatch, off, gcode=stuck)
    assert calls == ["BED_MESH_PROFILE LOAD=default"]
