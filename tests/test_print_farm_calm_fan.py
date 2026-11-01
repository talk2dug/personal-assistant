"""print_farm.calm_fan: inside a layer the part fan only goes up (kobra3-164's nozzle_mcu shut down twice
under 362 fan changes a layer, 2026-11-01)."""
from assistant.core import print_farm as pf


def test_fan_only_rises_within_a_layer(tmp_path):
    src, dst = tmp_path / "in.gcode", tmp_path / "out.gcode"
    src.write_text("\n".join([
        "M106 S255", "M106 S0",                                    # start gcode: untouched
        ";LAYER_CHANGE", "M106 S153", "G1 X1", "M106 S255", "G1 X2", "M106 S153", "M106 S255", "M106 S153",
        ";LAYER_CHANGE", "M106 S153", "M107", "M106 S153",
    ]) + "\n")
    assert pf.calm_fan(str(src), str(dst)) == 3
    assert dst.read_text().splitlines() == [
        "M106 S255", "M106 S0",
        ";LAYER_CHANGE", "M106 S153", "G1 X1", "M106 S255", "G1 X2",
        ";LAYER_CHANGE", "M106 S153", "M107", "M106 S153",
    ]
