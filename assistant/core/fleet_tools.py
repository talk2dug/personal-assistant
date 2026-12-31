"""Chat tools over the rover fleet console (core/fleet_link.py, Rover_Jarvis/fleetdeck on touch2).

What the owner asked for, 2026-12-30: Jarvis on the fleet console's 7" screen to help "with
mapping areas, identifying things, troubleshooting". The powers he picked: status and
troubleshooting, look and identify, missions, stop/disarm. Driving by voice was deliberately
left out -- there is no tool here that moves a wheel directly. A mission only moves a rover
once fleet_mission(action="start") is called, and the note below asks for a spoken yes first.

Each tool forwards to an op on the console. The console does the work on the field LAN
(rover HTTP/HUD, camera gateway, the sensor map it builds from telemetry) and puts what Jarvis
did on its screen, so the owner sees the survey draft, the mark, the camera frame.

fleet_look returns the camera frame as an image for the model to see. Tool results are text
through the MCP bridge, so the frame travels as {"_image_ref": key} in the text; routes/tools.py
swaps that for the stored JPEG and mcp_bridge.py hands it to the CLI as an MCP image block.
"""
import json
import threading
import time
import uuid
from collections import OrderedDict

from .fleet_link import FleetUnavailable, hub

_VEHICLE = {"type": "string", "description": "Vehicle id or name. Omit for the one in focus on the console."}

FLEET_TOOLS = [
    {"type": "function", "function": {
        "name": "fleet_status",
        "description": (
            "The rover fleet as the field console sees it right now: every vehicle (online or not, "
            "battery, GPS fix and position, link quality, mission progress, last fault), who holds "
            "the stick cockpit, whether touch driving is armed, what the console screen shows, and "
            "the sensor map totals. Start here for 'how's the fleet', 'is Scout online', "
            "'why won't it drive', 'what's wrong with the rover'."),
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "fleet_vehicle",
        "description": (
            "Everything about one rover for troubleshooting: its beacon, live telemetry (sensors, "
            "range, heading, motor output, link round-trip, faults) and its stored mission plan."),
        "parameters": {"type": "object", "properties": {"vehicle": _VEHICLE}}}},
    {"type": "function", "function": {
        "name": "fleet_look",
        "description": (
            "Take a photo from a rover's camera and look at it yourself: use it to identify "
            "what's in front of the rover, read a sign, check for an obstacle, or see why it "
            "stopped. The frame is also shown on the console screen with your caption."),
        "parameters": {"type": "object", "properties": {
            "vehicle": _VEHICLE,
            "caption": {"type": "string", "description": "Short caption for the console screen."},
        }}}},
    {"type": "function", "function": {
        "name": "fleet_mission",
        "description": (
            "A rover's waypoint mission. action get = read the stored plan; set = store a new plan "
            "(waypoints [[lat,lon],...], max 200) -- it is stored stopped; start = begin driving "
            "it (optionally from waypoint idx); stop = halt it. Only start after the owner has said "
            "yes to that vehicle and plan."),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["get", "set", "start", "stop"]},
            "vehicle": _VEHICLE,
            "waypoints": {"type": "array", "items": {"type": "array", "items": {"type": "number"}},
                          "description": "For set: [[lat, lon], ...]."},
            "name": {"type": "string", "description": "For set: plan name."},
            "mode": {"type": "string", "enum": ["guide", "auto"],
                     "description": "For set: guide = rover follows the plan when started (default)."},
            "arrive_m": {"type": "number", "description": "For set: arrival radius in metres (default 3)."},
            "idx": {"type": "integer", "description": "For start: waypoint index to start from."},
        }, "required": ["action"]}}},
    {"type": "function", "function": {
        "name": "fleet_survey",
        "description": (
            "Plan a lawnmower survey route that covers an area, for mapping it. Give the area as "
            "a polygon [[lat,lon],...], or a center [lat,lon] with width_m/height_m, or just a "
            "vehicle to survey a box around where it is now. Without send it is a draft drawn on "
            "the console map; with send=true it is stored on the vehicle as its mission (stopped "
            "until fleet_mission start)."),
        "parameters": {"type": "object", "properties": {
            "vehicle": _VEHICLE,
            "polygon": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
            "center": {"type": "array", "items": {"type": "number"}},
            "width_m": {"type": "number"}, "height_m": {"type": "number"},
            "spacing_m": {"type": "number", "description": "Distance between passes (default 5)."},
            "angle_deg": {"type": "number", "description": "Pass direction, degrees from north (default 0)."},
            "send": {"type": "boolean"},
            "name": {"type": "string"},
        }}}},
    {"type": "function", "function": {
        "name": "fleet_map",
        "description": (
            "The sensor map the console builds from rover telemetry: tracks driven (distance, "
            "points), obstacle cells seen by the range sensor, and the marks placed "
            "(label, position, who placed it, whether it has a photo)."),
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "fleet_mark",
        "description": (
            "Put a labelled mark on the field map (a fallen tree, a gate, a wet patch), at lat/lon "
            "or where a vehicle is now, optionally with a photo from its camera; or delete one by id."),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["add", "delete"]},
            "label": {"type": "string"}, "note": {"type": "string"},
            "vehicle": _VEHICLE,
            "lat": {"type": "number"}, "lon": {"type": "number"},
            "photo": {"type": "boolean", "description": "Attach a camera photo from the vehicle."},
            "id": {"type": "string", "description": "For delete: the mark id."},
        }, "required": ["action"]}}},
    {"type": "function", "function": {
        "name": "fleet_sensor_cmd",
        "description": (
            "Send a whitelisted text command to a rover's sensor board and return its reply "
            "(e.g. VER for firmware version) -- for troubleshooting sensors."),
        "parameters": {"type": "object", "properties": {
            "vehicle": _VEHICLE, "cmd": {"type": "string"}}, "required": ["cmd"]}}},
    {"type": "function", "function": {
        "name": "fleet_stop_all",
        "description": (
            "STOP: disarm touch driving and the stick cockpit and halt every running mission. "
            "Use immediately, without asking, whenever the owner says stop, halt, freeze or "
            "anything like it about the rovers."),
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "fleet_show",
        "description": (
            "Put something on the fleet console's screen: a caption, a tab (fleet, drive, map, "
            "setup), a vehicle to focus, or a map position to center on."),
        "parameters": {"type": "object", "properties": {
            "caption": {"type": "string"},
            "tab": {"type": "string", "enum": ["fleet", "drive", "map", "setup"]},
            "vehicle": _VEHICLE,
            "lat": {"type": "number"}, "lon": {"type": "number"}, "zoom": {"type": "integer"},
        }}}},
    {"type": "function", "function": {
        "name": "fleet_network",
        "description": (
            "The console's internet uplink: which saved network it is on (home Wi-Fi, Starlink, "
            "phone), signal, IP and Tailscale address -- for 'why is Jarvis slow out here'."),
        "parameters": {"type": "object", "properties": {}}}},
]

FLEET_TOOL_NAMES = {t["function"]["name"] for t in FLEET_TOOLS}

FLEET_KEYWORDS = ("rover", "fleet", "scout", "mission", "waypoint", "survey", "mapping", "map the",
                  "field", "cockpit", "console", "obstacle", "disarm", "stop everything")

FLEET_SYSTEM_NOTE = (
    " You can reach the owner's rover fleet through its field console (a touchscreen Pi on the "
    "rover Wi-Fi): fleet_status for the overall picture, fleet_vehicle to troubleshoot one rover, "
    "fleet_look to see through a rover's camera and identify what is there, fleet_survey to plan a "
    "route that covers an area for mapping, fleet_map and fleet_mark for the field map, "
    "fleet_mission to store, start or stop a waypoint mission, fleet_sensor_cmd for the sensor "
    "board, fleet_show to put something on the console screen, fleet_network for its uplink. You "
    "cannot steer a rover directly. Before fleet_mission start, say which vehicle and plan and wait "
    "for a yes. If the owner says stop or halt about the rovers, call fleet_stop_all at once. When "
    "troubleshooting, read the telemetry first and say what it shows, not a guess. If a fleet tool "
    "says the console isn't connected, say so plainly."
)

# ---- images handed to the CLI (see module docstring) ------------------------------------
_IMAGE_TTL_S = 300
_images: "OrderedDict[str, tuple[float, str]]" = OrderedDict()
_images_lock = threading.Lock()


def _stash_image(b64: str) -> str:
    key = uuid.uuid4().hex
    now = time.time()
    with _images_lock:
        _images[key] = (now, b64)
        while _images and (len(_images) > 8 or now - next(iter(_images.values()))[0] > _IMAGE_TTL_S):
            _images.popitem(last=False)
    return key


def take_image(key: str) -> str | None:
    """The base64 JPEG stashed under key, once (routes/tools.py)."""
    with _images_lock:
        hit = _images.pop(key, None)
    return hit[1] if hit else None


def _wants_fleet(user_text: str) -> bool:
    t = (user_text or "").lower()
    return any(k in t for k in FLEET_KEYWORDS)


def select(user_text: str, route: bool) -> list[dict]:
    """Agentic backend: always (a stable catalog keeps the prompt cache warm). Small-model
    routing: only when a console is connected or the message is about the rovers."""
    if not route or hub.connected() or _wants_fleet(user_text):
        return FLEET_TOOLS
    return []


def _strip(d: dict, *keys) -> dict:
    return {k: v for k, v in d.items() if k not in keys and v is not None}


def handle(name: str, arguments: dict) -> str:
    a = dict(arguments or {})
    try:
        if name == "fleet_status":
            return json.dumps(hub.call("fleet_status", {}), default=str)
        if name == "fleet_vehicle":
            return json.dumps(hub.call("vehicle_detail", a), default=str)
        if name == "fleet_look":
            r = hub.call("snapshot", {"vehicle": a.get("vehicle"), "caption": a.get("caption"), "show": True},
                         timeout=25)
            b64 = r.pop("jpeg_b64", None)
            if b64:
                r["_image_ref"] = _stash_image(b64)
                r["note"] = "The camera frame is attached and is on the console screen."
            return json.dumps(r, default=str)
        if name == "fleet_mission":
            action = a.pop("action", "get")
            if action == "get":
                return json.dumps(hub.call("mission_get", a), default=str)
            if action == "set":
                wps = a.get("waypoints") or []
                if not wps:
                    return json.dumps({"error": "set needs waypoints [[lat, lon], ...]"})
                if len(wps) > 200:
                    return json.dumps({"error": f"{len(wps)} waypoints; a rover holds at most 200"})
                return json.dumps(hub.call("mission_set", a), default=str)
            if action in ("start", "stop"):
                body = {"vehicle": a.get("vehicle"), "active": action == "start"}
                if action == "start" and a.get("idx") is not None:
                    body["idx"] = a["idx"]
                return json.dumps(hub.call("mission_active", body), default=str)
            return json.dumps({"error": f"unknown action {action!r}"})
        if name == "fleet_survey":
            r = hub.call("survey", a)
            # the route itself goes to the screen; the model needs the shape, not 200 coordinates
            wps = r.pop("waypoints", None) or []
            r["first_waypoints"] = wps[:3]
            r.pop("polygon", None)
            return json.dumps(r, default=str)
        if name == "fleet_map":
            return json.dumps(hub.call("map_summary", {}), default=str)
        if name == "fleet_mark":
            action = a.pop("action", "add")
            if action == "delete":
                return json.dumps(hub.call("delete_mark", {"id": a.get("id")}), default=str)
            m = hub.call("add_mark", _strip(a), timeout=25)
            return json.dumps(_strip(m, "photo_b64"), default=str)
        if name == "fleet_sensor_cmd":
            return json.dumps(hub.call("sensor_cmd", a), default=str)
        if name == "fleet_stop_all":
            return json.dumps(hub.call("stop_all", {}, timeout=10), default=str)
        if name == "fleet_show":
            return json.dumps(hub.call("show", _strip(a)), default=str)
        if name == "fleet_network":
            return json.dumps(hub.call("network", {}), default=str)
    except FleetUnavailable as e:
        return json.dumps({"error": str(e)})
    except Exception as e:      # an honest failure beats a dead turn
        return json.dumps({"error": f"fleet tool failed: {e}"})
    return json.dumps({"error": f"unknown fleet tool {name}"})
