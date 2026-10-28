"""print_farm.guard_meshes: a print started from the printer's own screen gets the first-layer mesh hold
too (kobra3-166, 2026-10-27), once per printer."""
from assistant.core import print_farm as pf


def test_any_first_layer_gets_the_mesh_held_once(monkeypatch):
    fleet = [{"name": "a", "host": "h1", "online": 1}, {"name": "b", "host": "h2", "online": 1},
             {"name": "c", "host": "h3", "online": 0}]
    monkeypatch.setattr(pf.printers, "all_printers", lambda db: fleet)
    reads = {"h1": ("printing", 0.24, 0.0), "h2": ("printing", 12.0, -0.2)}
    monkeypatch.setattr(pf, "_mesh_adjust", lambda host, timeout=None: reads[host])
    held = []
    monkeypatch.setattr(pf, "hold_mesh", lambda host, name: held.append(name))
    pf._holding.clear()
    pf._holding.add("h1")                      # already held: not started twice
    assert pf.guard_meshes("x") == []
    pf._holding.clear()
    assert pf.guard_meshes("x") == ["a"]       # first layer only, online only
