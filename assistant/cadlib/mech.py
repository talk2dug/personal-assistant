"""`mech`: tested mechanical features for studio code parts, so the designer builds from parts that
fit instead of inventing geometry each time.

Jack, 2026-10-26: "I wanted the minority report and I got the Flintstones ... they look like tinker
toys." The brain had been stacking boxes and drilling at numbers it half-remembered (the SG90 ear
holes went in 4 mm apart from reality). A real servo leg is a pocket the servo drops into, ears
screwed down, a horn bolted to the next link -- these functions are those features, each built once
from the datasheet numbers below and exposed by name inside a code part (`mech.servo_pocket("sg90")`).

Runs inside cad_worker.py (C:/Tools/cadenv, build123d 0.13), never in Jarvis's venv. Pure geometry:
no file access beyond loading core/studio_components.py's tables at import.

Conventions, all millimetres:
  - Positive features (bodies, bosses, mounts, trays) sit with their footprint centred on the origin
    and their base on z 0 unless the docstring says otherwise.
  - CUTTERS (servo_pocket, horn_cut, screw_hole, nut_trap) start at z 0 -- the surface they are cut
    into -- and go DOWN into the part (-z). Put them where the surface is, then subtract:
        result = plate - Pos(20, 0, 4) * mech.servo_pocket("sg90")
  - A servo's case is centred on the origin, long axis on x, output shaft toward +x, pointing up.
"""
import importlib.util
import math
from pathlib import Path

from build123d import Align, Axis, Box, Cone, Cylinder, Part, Plane, Polygon, Pos, RegularPolygon, extrude, fillet

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("_studio_components", _HERE.parent / "core" / "studio_components.py")
_comps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_comps)

FASTENERS = _comps.FASTENERS
BOARDS = _comps.COMPONENTS

# Self-tapping pilot for a screw going straight into printed plastic (no insert, no nut).
TAP = {"M2": 1.7, "M2.5": 2.1, "M3": 2.5, "M4": 3.4}
# Socket/pan head (diameter, height) for counterbores.
HEAD = {"M2": (3.8, 2.0), "M2.5": (4.5, 2.5), "M3": (5.5, 3.0), "M4": (7.0, 4.0)}

# Micro/standard servos. Datasheet numbers (TowerPro SG90 / MG90S / MG996R drawings) cross-checked
# against the retailer measurements in Jarvis's parts library; clones vary by a few tenths, which is
# what `fit` is for -- calipers on HIS servos win over this table.
#   case: L x W x H of the body, H from the bottom to the top face (shaft boss excluded)
#   ear_len: tip to tip across both ears; ear_t: ear thickness; ear_z: ear UNDERSIDE above the bottom
#   holes: centre-to-centre of the two ear screw holes; hole_d: their diameter
#   shaft_x: output shaft axis from the case centre along +x; boss: (dia, height) of the boss on top
#   spline: output spline (dia, height above the boss); wire: (width, height) of the cable exit at -x
_MICRO_HORN = {"hub_d": 7.0, "arm_len": 17.0, "arm_w0": 5.6, "arm_w1": 3.8, "t": 1.6, "screw_d": 2.0,
               "first_hole": 7.0, "hole_pitch": 5.0}
SERVOS = {
    "sg90": {"name": "TowerPro SG90 (9 g)", "case": (22.8, 12.2, 22.7), "ear_len": 32.3, "ear_t": 2.5,
             "ear_z": 15.9, "holes": 27.8, "hole_d": 2.0, "shaft_x": 5.5, "boss": (11.8, 4.0),
             "spline": (4.8, 3.2), "wire": (4.0, 3.0), "screw": "M2", "horn": _MICRO_HORN},
    "mg90s": {"name": "TowerPro MG90S (metal gear)", "case": (22.8, 12.2, 22.5), "ear_len": 32.5, "ear_t": 2.5,
              "ear_z": 15.9, "holes": 27.8, "hole_d": 2.0, "shaft_x": 5.5, "boss": (11.8, 6.0),
              "spline": (4.8, 3.2), "wire": (4.0, 3.0), "screw": "M2", "horn": _MICRO_HORN},
    "mg996r": {"name": "TowerPro MG996R (standard)", "case": (40.7, 19.7, 37.0), "ear_len": 54.0, "ear_t": 2.8,
               "ear_z": 26.5, "holes": 48.0, "hole_d": 4.4, "shaft_x": 10.0, "boss": (19.7, 2.0),
               "spline": (5.9, 4.0), "wire": (6.0, 4.0), "screw": "M4",
               "horn": {"hub_d": 9.5, "arm_len": 25.0, "arm_w0": 8.0, "arm_w1": 5.5, "t": 2.5, "screw_d": 3.0,
                        "first_hole": 10.0, "hole_pitch": 6.0}},
}
SERVO_ALIASES = {"9g": "sg90", "sg-90": "sg90", "sg92r": "sg90", "mg90": "mg90s", "mg-90s": "mg90s",
                 "mg995": "mg996r", "mg996": "mg996r"}

# 18650 Li-ion cell: 18.3-18.6 mm across, 65-65.2 mm long bare; protected cells reach 69 mm.
CELL_18650 = {"d": 18.6, "len": 65.5, "len_protected": 69.5}

_CMIN = (Align.CENTER, Align.CENTER, Align.MIN)


def servo(model: str) -> dict:
    """The table row for a servo model (case-insensitive, common aliases accepted)."""
    k = str(model).lower().replace(" ", "")
    k = SERVO_ALIASES.get(k, k)
    if k not in SERVOS:
        raise ValueError(f"unknown servo {model!r} -- known: {', '.join(SERVOS)}")
    return SERVOS[k]


def _cyl(d, h, z0=0.0):
    """Cylinder of diameter d from z0 up to z0+h."""
    return Pos(0, 0, z0) * Cylinder(d / 2, h, align=_CMIN)


def _box(l, w, h, z0=0.0):
    """Box centred on x/y from z0 up to z0+h."""
    return Pos(0, 0, z0) * Box(l, w, h, align=_CMIN)


def rounded_box(l: float, w: float, h: float, r: float = 2.0, edge_r: float = 0.0) -> Part:
    """A box with rounded vertical corners (r) and optionally rounded top and bottom edges (edge_r)."""
    b = _box(l, w, h)
    if r > 0:
        b = fillet(b.edges().filter_by(Axis.Z), min(r, l / 2 - 0.01, w / 2 - 0.01))
    if edge_r > 0:
        b = fillet(b.edges().group_by(Axis.Z)[-1] + b.edges().group_by(Axis.Z)[0], min(edge_r, h / 2 - 0.01))
    return b


# ---- fasteners ---------------------------------------------------------------------------------

def screw_hole(size: str = "M3", depth: float = 10.0, kind: str = "clearance", head: str = "none",
               head_depth: float | None = None, comp: float = 0.2) -> Part:
    """CUTTER for one screw, axis on z, from z 0 down to -depth.
    kind: "clearance" (screw passes freely), "tap" (self-tapping into plastic), "insert" (heat-set brass
    insert; depth becomes at least the insert length + 1). head: "none", "cap" (counterbore for a socket or
    pan head) or "csk" (90 deg countersink). comp widens round holes for FDM shrinkage."""
    f = FASTENERS[size]
    if kind == "clearance":
        d = f["clearance"] + comp
    elif kind == "tap":
        d = TAP[size] + comp
    elif kind == "insert":
        d = f["insert_hole"]
        depth = max(depth, f["insert_len"] + 1.0)
    else:
        raise ValueError("kind is clearance, tap or insert")
    cut = _cyl(d, depth + 0.02, -depth)
    if head == "cap":
        hd, hh = HEAD[size]
        hh = head_depth if head_depth is not None else hh + 0.2
        cut = cut + _cyl(hd + 0.6, hh + 0.01, -hh)
    elif head == "csk":
        r_top = f["csk_head"] / 2 + 0.2
        h = r_top - d / 2
        cut = cut + Pos(0, 0, -h) * Cone(d / 2, r_top, h + 0.01, align=_CMIN)
    return cut


def nut_trap(size: str = "M3", depth: float = 2.6, slot: float = 0.0) -> Part:
    """CUTTER for a hex nut pocket from z 0 down to -depth. slot>0 extends it along +x so the nut slides in
    from the side."""
    af = FASTENERS[size]["nut_af"] + 0.3
    r = af / 2 / math.cos(math.pi / 6)
    trap = extrude(Plane.XY.offset(-depth) * RegularPolygon(r, 6), depth + 0.01)
    if slot > 0:
        trap = trap + Pos(slot / 2, 0, 0) * _box(slot, af, depth + 0.01, -depth)
    return trap


def boss(size: str = "M3", height: float = 6.0, kind: str = "insert", od: float | None = None) -> Part:
    """A round screw boss (positive), base on z 0, with its hole already cut from the top."""
    od = od or FASTENERS[size]["boss_od"]
    return _cyl(od, height) - Pos(0, 0, height) * screw_hole(size, height + 0.5, kind)


# ---- servos ------------------------------------------------------------------------------------

def horn_shape(model: str = "sg90", z0: float = 0.0) -> Part:
    """The single-arm horn as a solid: hub on the origin, arm along +x, from z0 up by its thickness."""
    h = servo(model)["horn"]
    arm = extrude(Plane.XY.offset(z0) * Polygon((0, -h["arm_w0"] / 2), (h["arm_len"], -h["arm_w1"] / 2),
                                                 (h["arm_len"], h["arm_w1"] / 2), (0, h["arm_w0"] / 2)), h["t"])
    return _cyl(h["hub_d"], h["t"], z0) + arm + Pos(h["arm_len"], 0, 0) * _cyl(h["arm_w1"], h["t"], z0)


def servo_body(model: str = "sg90", horn: bool = True) -> Part:
    """The servo itself, as a solid -- for ghosts and clearance checks. Case centred on the origin, bottom on
    z 0, shaft toward +x pointing up."""
    s = servo(model)
    L, W, H = s["case"]
    sx = s["shaft_x"]
    body = _box(L, W, H) + _box(s["ear_len"], W, s["ear_t"], s["ear_z"])
    body = body + Pos(sx, 0, 0) * _cyl(min(s["boss"][0], W), s["boss"][1], H)
    body = body + Pos(sx, 0, 0) * _cyl(s["spline"][0], s["spline"][1], H + s["boss"][1])
    if horn:
        body = body + Pos(sx, 0, 0) * horn_shape(model, H + s["boss"][1] + s["spline"][1] - 0.5)
    for sgn in (-1, 1):
        body = body - Pos(sgn * s["holes"] / 2, 0, 0) * _cyl(s["hole_d"], s["ear_t"] + 1, s["ear_z"] - 0.5)
    return body


def servo_horn_top(model: str = "sg90") -> float:
    """Height of the horn's top face above the servo's bottom -- where the next link sits."""
    s = servo(model)
    return s["case"][2] + s["boss"][1] + s["spline"][1] - 0.5 + s["horn"]["t"]


def servo_pocket(model: str = "sg90", fit: float = 0.3, depth: float | None = None, screws: str = "tap",
                 screw_depth: float = 8.0, wire_slot: bool = True, flush_ears: bool = False) -> Part:
    """CUTTER: the pocket a servo drops into from above, its ears resting ON the surface at z 0 (or sunk
    flush with flush_ears=True). The case pocket goes ear_z deep (or `depth`), the ear screw holes are pilots
    for the servo's own screws, and the wire slot lets the cable out at -x. Place it so z 0 is the mounting
    surface; the shaft ends up toward +x, sticking up out of the part."""
    s = servo(model)
    L, W, H = s["case"]
    below = depth if depth is not None else s["ear_z"]
    seat = s["ear_t"] if flush_ears else 0.0
    cut = _box(L + 2 * fit, W + 2 * fit, below + seat + 0.02, -below - seat)
    if seat:
        cut = cut + _box(s["ear_len"] + 2 * fit, W + 2 * fit, seat + 0.02, -seat)
    if screws:
        for sgn in (-1, 1):
            cut = cut + Pos(sgn * s["holes"] / 2, 0, -seat) * screw_hole(s["screw"], screw_depth, screws)
    if wire_slot:
        ww = s["wire"][0]
        cut = cut + Pos(-(L / 2 + fit) - 2.5, 0, 0) * _box(6.0, ww + 2 * fit, below + seat + 0.02, -below - seat)
    return cut


def servo_mount(model: str = "sg90", wall: float = 2.4, floor: float = 2.0, fit: float = 0.3,
                open_bottom: bool = False, screws: str = "tap", corner_r: float = 2.0) -> Part:
    """A complete printable cradle holding one servo by its ears: a walled tub the case drops into, its top
    rim at the ear underside so the ears screw down onto it. Footprint centred on the origin, base z 0,
    shaft toward +x. Join it to whatever carries the servo."""
    s = servo(model)
    L, W, _ = s["case"]
    depth = s["ear_z"]
    top = depth + (0.0 if open_bottom else floor)
    ol, ow = s["ear_len"] + 2 * fit + 2.0, W + 2 * fit + 2 * wall
    body = rounded_box(ol, ow, top, r=min(corner_r, ow / 2 - 0.1))
    body = body - Pos(0, 0, top) * servo_pocket(model, fit=fit, depth=depth + 0.5 if open_bottom else depth, screws=screws)
    return body


def horn_cut(model: str = "sg90", depth: float | None = None, fit: float = 0.25, screw_holes: int = 2,
             through: float = 10.0) -> Part:
    """CUTTER: the recess the servo's single-arm horn sits in (hub on the origin, arm along +x) so a link bolts
    flat onto the horn, plus clearance for the centre screw and its driver, and pilots for horn screws along
    the arm. From z 0 down by the horn thickness (or `depth`)."""
    h = servo(model)["horn"]
    t = depth if depth is not None else h["t"] + 0.1
    w0, w1 = h["arm_w0"] + 2 * fit, h["arm_w1"] + 2 * fit
    rec = extrude(Plane.XY.offset(-t) * Polygon((0, -w0 / 2), (h["arm_len"], -w1 / 2),
                                                 (h["arm_len"], w1 / 2), (0, w0 / 2)), t + 0.01)
    rec = rec + _cyl(h["hub_d"] + 2 * fit, t + 0.01, -t) + Pos(h["arm_len"], 0, 0) * _cyl(w1, t + 0.01, -t)
    rec = rec + _cyl(h["screw_d"] + 2.4, through, -t - through + 0.01)
    for i in range(screw_holes):
        x = h["first_hole"] + i * h["hole_pitch"]
        if x < h["arm_len"]:
            rec = rec + Pos(x, 0, -t) * screw_hole("M2", through, "tap")
    return rec


# ---- electronics -------------------------------------------------------------------------------

def board(key: str) -> dict:
    """A board's row from studio_components (key or alias)."""
    if key in BOARDS:
        return BOARDS[key]
    for v in BOARDS.values():
        if key.lower() in [a.lower() for a in v.get("aliases", [])]:
            return v
    raise ValueError(f"unknown board {key!r} -- known: {', '.join(BOARDS)}")


def board_standoffs(key: str, height: float | None = None, kind: str = "tap", od: float | None = None) -> Part:
    """Positive standoffs for a board with mounting holes, laid out around the origin (board centred), base
    z 0, holes cut from the top for its screws."""
    b = board(key)
    if not b["holes"]:
        raise ValueError(f"{b['name']} has no mounting holes -- use board_cradle")
    size = b.get("screw", "M2.5")
    hgt = height if height is not None else b.get("standoff", 5)
    od = od or FASTENERS[size]["boss_od"] - 1.2
    out = None
    for x, y in b["holes"]:
        p = Pos(x - b["L"] / 2, y - b["W"] / 2, 0) * boss(size, hgt, kind, od)
        out = p if out is None else out + p
    return out


def board_cradle(key: str, wall: float = 1.6, lift: float = 3.0, rim: float = 3.0, fit: float = 0.3,
                 open_end: bool = True) -> Part:
    """Positive cradle for a board with NO holes (ESP32 dev boards): a rim it presses into, ledges under the
    short ends (the long edges carry the pins) and the USB end (-x) left open. Centred, base z 0."""
    b = board(key)
    L, W, t = b["L"] + 2 * fit, b["W"] + 2 * fit, b.get("t", 1.6)
    h = lift + t + rim
    frame = rounded_box(L + 2 * wall, W + 2 * wall, h, r=1.5) - _box(L, W, h + 1, -0.5)
    for sgn in (-1, 1):
        frame = frame + Pos(sgn * (L / 2 - 2.0), 0, 0) * _box(4.0, W, lift)
    if open_end:
        frame = frame - Pos(-(L / 2 + wall / 2), 0, 0) * _box(wall + 1, W * 0.7, h, lift)
    return frame


def battery_tray(cells: int = 3, protected: bool = False, wall: float = 2.0, floor: float = 1.6,
                 strap: float = 12.0, fit: float = 0.4, height_frac: float = 0.55) -> Part:
    """Positive open-top tray for 18650 cells side by side (room at the ends for spring contacts), with a
    groove under it for a velcro strap. Centred, base z 0."""
    d = CELL_18650["d"] + 2 * fit
    ln = (CELL_18650["len_protected"] if protected else CELL_18650["len"]) + 2 * fit + 6.0
    inner_w = cells * d
    h = floor + d * height_frac
    tray = rounded_box(ln + 2 * wall, inner_w + 2 * wall, h, r=2.0) - _box(ln, inner_w, h, floor)
    if strap > 0:
        tray = tray - _box(strap, inner_w + 2 * wall + 2, 1.2, -0.01)
    return tray


def catalogue() -> str:
    """The known servos and boards, one line each -- what the designer is told it can use."""
    return ("servos: " + "; ".join(f"{k} = {v['name']}, case {v['case']}, ear holes {v['holes']} mm c-c"
                                   for k, v in SERVOS.items())
            + "\nboards: " + ", ".join(BOARDS))
