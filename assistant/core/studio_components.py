"""Verified component footprints and fastener sizes for the Design Studio (core/studio.py).

Every number here came from an official mechanical drawing or datasheet, researched 2026-10-25 --
sources and the full table (with V/D/U verification tags) are in the vault note
"Quest Design Studio - Research", sections J and L. Where a value is unverified the entry says so
in `notes`, and `status` is "measure me first".

Board frame: millimetres, origin at the PCB's bottom-left corner seen from the component side,
x along the long edge. A port's `side` is the edge it sits on (bottom = y 0, top = y W, left = x 0,
right = x L), `off` its centre along that edge, `z` the connector's top above the PCB, and `cut`
the suggested box opening (width along the edge x height) with room for the plug.
"""

# Insert sizes are CNC Kitchen's (hole Ø, insert length, boss OD); clearance is ISO 273 "medium".
FASTENERS = {
    "M2":   {"clearance": 2.4, "insert_hole": 3.2, "insert_len": 3.0, "boss_od": 5.8, "nut_af": 4.0,
             "csk_head": 3.8},
    "M2.5": {"clearance": 2.9, "insert_hole": 4.0, "insert_len": 4.0, "boss_od": 7.2, "nut_af": 5.0,
             "csk_head": 4.7},
    "M3":   {"clearance": 3.4, "insert_hole": 4.0, "insert_len": 5.7, "boss_od": 7.2, "nut_af": 5.5,
             "csk_head": 5.5},
    "M4":   {"clearance": 4.5, "insert_hole": 5.7, "insert_len": 8.1, "boss_od": 9.9, "nut_af": 7.0,
             "csk_head": 8.4},
}

# A port with no measured opening gets one by type.
PORT_CUTS = {"usb-c": (12, 7), "microusb": (10, 6), "miniusb": (10, 7), "uhdmi": (9, 6),
             "minihdmi": (13, 7), "hdmi": (17, 8), "usb-a": (15.5, 17.5), "rj45": (17, 15),
             "audio": (8, 8), "dc": (11, 11), "usb-b": (14, 13)}


def _pi_holes(L, W):
    return [(3.5, 3.5), (61.5, 3.5), (3.5, W - 3.5), (61.5, W - 3.5)]


COMPONENTS = {
    "rpi5": {
        "name": "Raspberry Pi 5", "L": 85, "W": 56, "t": 1.6, "height": 17,
        "holes": _pi_holes(85, 56), "hole_d": 2.7, "screw": "M2.5", "standoff": 5,
        "ports": [
            {"n": "USB-C power", "side": "bottom", "off": 11.2, "z": 3.2, "cut": (12, 7)},
            {"n": "micro-HDMI 0", "side": "bottom", "off": 25.8, "z": 3.4, "cut": (9, 6)},
            {"n": "micro-HDMI 1", "side": "bottom", "off": 39.2, "z": 3.4, "cut": (9, 6)},
            {"n": "USB-A pair (upper)", "side": "right", "off": 47.0, "z": 16, "cut": (15.5, 17.5)},
            {"n": "USB-A pair (lower)", "side": "right", "off": 29.1, "z": 16, "cut": (15.5, 17.5)},
            {"n": "Ethernet", "side": "right", "off": 10.2, "z": 13.5, "cut": (17, 15)},
        ],
        "overhang": {"right": 3},
        "status": "from drawing",
        "notes": "RP-008347. Connector heights are read from side views (Pi 4 values as a check); "
                 "PCB thickness unstated. Active Cooler adds 13.7 mm.",
        "aliases": ["pi 5", "pi5", "raspberry pi 5", "raspberry pi"],
    },
    "rpi4b": {
        "name": "Raspberry Pi 4 Model B", "L": 85, "W": 56, "t": 1.6, "height": 16,
        "holes": _pi_holes(85, 56), "hole_d": 2.7, "screw": "M2.5", "standoff": 5,
        "ports": [
            {"n": "USB-C power", "side": "bottom", "off": 11.2, "z": 3.2, "cut": (12, 7)},
            {"n": "micro-HDMI 0", "side": "bottom", "off": 26.0, "z": 3.0, "cut": (9, 6)},
            {"n": "micro-HDMI 1", "side": "bottom", "off": 39.5, "z": 3.0, "cut": (9, 6)},
            {"n": "Audio", "side": "bottom", "off": 54.0, "z": 6.0, "cut": (8, 8)},
            {"n": "USB-A pair", "side": "right", "off": 9.0, "z": 16, "cut": (15.5, 17.5)},
            {"n": "USB-A pair", "side": "right", "off": 27.0, "z": 16, "cut": (15.5, 17.5)},
            {"n": "Ethernet", "side": "right", "off": 45.75, "z": 13.5, "cut": (17, 15)},
        ],
        "overhang": {"right": 2.8},
        "status": "from drawing", "notes": "RP-008343.",
        "aliases": ["pi 4", "pi4", "raspberry pi 4"],
    },
    "rpi3bplus": {
        "name": "Raspberry Pi 3B+", "L": 85, "W": 56, "t": 1.6, "height": 16,
        "holes": _pi_holes(85, 56), "hole_d": 2.75, "screw": "M2.5", "standoff": 5,
        "ports": [
            {"n": "micro-USB power", "side": "bottom", "off": 10.6, "z": 3, "cut": (10, 6)},
            {"n": "HDMI", "side": "bottom", "off": 32.0, "z": 6.5, "cut": (17, 8)},
            {"n": "Audio", "side": "bottom", "off": 53.5, "z": 6, "cut": (8, 8)},
            {"n": "USB-A pair", "side": "right", "off": 29.0, "z": 16, "cut": (15.5, 17.5)},
            {"n": "USB-A pair", "side": "right", "off": 47.0, "z": 16, "cut": (15.5, 17.5)},
            {"n": "Ethernet", "side": "right", "off": 10.25, "z": 13.5, "cut": (17, 15)},
        ],
        "status": "from drawing", "aliases": ["pi 3", "pi3", "raspberry pi 3"],
    },
    "rpizero2w": {
        "name": "Raspberry Pi Zero 2 W", "L": 65, "W": 30, "t": 1.0, "height": 5,
        "holes": [(3.5, 3.5), (61.5, 3.5), (3.5, 26.5), (61.5, 26.5)], "hole_d": 2.7, "screw": "M2.5",
        "standoff": 4,
        "ports": [
            {"n": "mini-HDMI", "side": "bottom", "off": 12.4, "z": 3.3, "cut": (13, 7)},
            {"n": "micro-USB data", "side": "bottom", "off": 41.4, "z": 2.6, "cut": (10, 6)},
            {"n": "micro-USB power", "side": "bottom", "off": 54.0, "z": 2.6, "cut": (10, 6)},
        ],
        "status": "from drawing", "notes": "Thickness unverified.",
        "aliases": ["pi zero", "zero 2", "pi zero 2"],
    },
    "pico": {
        "name": "Raspberry Pi Pico / Pico 2", "L": 51, "W": 21, "t": 1.0, "height": 4,
        "holes": [(2.0, 4.8), (2.0, 16.2), (49.0, 4.8), (49.0, 16.2)], "hole_d": 2.1, "screw": "M2",
        "standoff": 4,
        "ports": [{"n": "micro-USB", "side": "left", "off": 10.5, "z": 3, "cut": (10, 6)}],
        "overhang": {"left": 1.3},
        "status": "from drawing", "aliases": ["pico", "pico 2", "pico w"],
    },
    "esp32-devkitc-v4": {
        "name": "ESP32-DevKitC V4", "L": 54.3, "W": 27.94, "t": 1.6, "height": 4, "holes": [],
        "ports": [{"n": "micro-USB", "side": "left", "off": 13.97, "z": 3, "cut": (10, 6)}],
        "status": "from drawing",
        "notes": "No mounting holes -> cradle. 48.26 mm PCB plus a 6.04 mm antenna overhang. Pin rows 25.4 mm apart.",
        "aliases": ["esp32 devkitc", "devkitc", "esp32 wroom"],
    },
    "esp32-s3-devkitc-1": {
        "name": "ESP32-S3-DevKitC-1", "L": 62.74, "W": 25.4, "t": 1.6, "height": 4, "holes": [],
        "ports": [{"n": "USB-UART", "side": "left", "off": 5.9, "z": 3.2, "cut": (12, 7)},
                  {"n": "USB native", "side": "left", "off": 19.0, "z": 3.2, "cut": (12, 7)}],
        "status": "from drawing", "notes": "No mounting holes -> cradle. Pin rows 22.86 mm apart.",
        "aliases": ["esp32 s3", "s3 devkit", "esp32-s3"],
    },
    "esp32-devkit-v1-30pin": {
        "name": "ESP32 DevKit V1 (30-pin clone)", "L": 51.5, "W": 28.3, "t": 1.6, "height": 4, "holes": [],
        "ports": [{"n": "micro-USB", "side": "left", "off": 14.15, "z": 3, "cut": (10, 6)}],
        "status": "measure me first",
        "notes": "Clones vary: 25.4 or 22.86 mm row spacing, size approximate. No mounting holes -> cradle.",
        "aliases": ["esp32", "esp32 devkit", "30 pin esp32", "devkit v1", "esp32 30 pin"],
    },
    "xiao-esp32": {
        "name": "Seeed XIAO ESP32 (S3/C3)", "L": 21, "W": 17.8, "t": 1.2, "height": 4, "holes": [],
        "ports": [{"n": "USB-C", "side": "left", "off": 8.9, "z": 3.2, "cut": (10, 5)}],
        "status": "from drawing", "notes": "Castellated, no holes -> cradle.",
        "aliases": ["xiao", "xiao esp32", "seeed xiao"],
    },
    "arduino-uno": {
        "name": "Arduino Uno (R3/R4)", "L": 68.58, "W": 53.34, "t": 1.6, "height": 12,
        "holes": [(13.97, 2.54), (15.24, 50.80), (66.04, 7.62), (66.04, 35.56)], "hole_d": 3.2, "screw": "M3",
        "standoff": 5,
        "ports": [{"n": "USB", "side": "left", "off": 38, "z": 11, "cut": (14, 13)},
                  {"n": "DC jack", "side": "left", "off": 7.6, "z": 11, "cut": (11, 11)}],
        "overhang": {"left": 6.3},
        "status": "from drawing", "notes": "Port positions unverified (R4 drawing is a raster).",
        "aliases": ["uno", "arduino uno", "arduino"],
    },
    "arduino-nano": {
        "name": "Arduino Nano", "L": 43.2, "W": 18.0, "t": 1.6, "height": 8,
        "holes": [(1.28, 1.38), (41.92, 1.38), (1.28, 16.62), (41.92, 16.62)], "hole_d": 1.8, "screw": "M2",
        "standoff": 4,
        "ports": [{"n": "mini-USB", "side": "right", "off": 9.0, "z": 4, "cut": (10, 7)}],
        "status": "from drawing", "notes": "Holes are 1.8 mm (M1.6); M2 inserts will not fit the board holes -- use pins or M1.6.",
        "aliases": ["nano", "arduino nano"],
    },
    "pca9685": {
        "name": "Adafruit PCA9685 16-ch servo driver", "L": 62.23, "W": 25.4, "t": 1.6, "height": 12,
        "holes": [(3.30, 3.30), (59.18, 3.30), (3.30, 22.35), (59.18, 22.35)], "hole_d": 2.5, "screw": "M2",
        "standoff": 4, "ports": [],
        "status": "from drawing", "notes": "Clones may move the holes. Holes are tight for M2.5 -- M2.",
        "aliases": ["pca9685", "servo driver", "servo board"],
    },
    "lm2596": {
        "name": "LM2596 buck converter module", "L": 43.18, "W": 21.08, "t": 1.6, "height": 14,
        "holes": [(6.60, 18.54), (36.58, 2.54)], "hole_d": 3.0, "screw": "M2.5", "standoff": 4, "ports": [],
        "status": "measure me first", "notes": "Vendor drawing; hole positions vary by maker. ~3 A: not a servo supply.",
        "aliases": ["lm2596", "buck converter", "buck"],
    },
    "pi-camera-3": {
        "name": "Raspberry Pi Camera Module 3", "L": 25, "W": 23.862, "t": 1.12, "height": 11.3,
        "holes": [(2.0, 2.0), (23.0, 2.0), (2.0, 14.5), (23.0, 14.5)], "hole_d": 2.2, "screw": "M2", "standoff": 3,
        "ports": [], "status": "from drawing", "notes": "Lens at (12.5, 14.5); needs a >= 8 mm opening.",
        "aliases": ["pi camera", "camera module 3", "camera module"],
    },
}


def find(name: str) -> tuple[str, dict] | None:
    """A component by id, name or spoken alias ("pi 5", "esp32 devkit")."""
    if not name:
        return None
    key = name.strip().lower()
    if key in COMPONENTS:
        return key, COMPONENTS[key]
    words = key.replace("raspberry pi", "pi").replace("-", " ")
    best = None
    for cid, c in COMPONENTS.items():
        names = [cid.replace("-", " "), c["name"].lower()] + [a.lower() for a in c.get("aliases", [])]
        for n in names:
            n2 = n.replace("raspberry pi", "pi")
            if words == n2:
                return cid, c
            if n2 in words or words in n2:
                score = len(n2)
                if best is None or score > best[0]:
                    best = (score, cid)
    return (best[1], COMPONENTS[best[1]]) if best else None


def catalog() -> list[dict]:
    return [{"id": cid, "name": c["name"], "size": [c["L"], c["W"], c.get("height", 0)],
             "has_holes": bool(c.get("holes")), "screw": c.get("screw"), "status": c["status"],
             "notes": c.get("notes", "")} for cid, c in COMPONENTS.items()]
