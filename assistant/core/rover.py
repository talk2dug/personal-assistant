"""The Quest rover builder's library and designs (Actobotics parts).

Jack, 2026-10-13: design rovers in the headset from Actobotics parts -- first a hybrid, Mantis
suspension on a plain rectangular body -- then 3D print most of them on his five Anycubic Kobra 3s.

    library  D:\\CAD\\Actobotics\\lib\\<part>\\{model.glb, connectors.json, meta.json}, index.json
             (built by scripts/actobotics_convert.py from the STEP files)
    designs  D:\\CAD\\Actobotics\\designs\\<id>.json

A design is parts placed in the builder plus the joints between them:
    {"name": "Mantis hybrid", "parts": [{"id": "p1", "part": "585462", "pos": [x, y, z], "rot": [x, y, z, w]}],
     "joints": [{"a": "p1", "a_hole": 12, "b": "p2", "b_hole": 3, "type": "bolt" | "pivot" | "shaft"}]}
Transforms are in the builder's own frame (Unity metres); the server never needs them except to
hand the design back -- the BOM comes from the parts and joints alone.

Jack's rules for printed parts: only the holes the design uses are kept (everything else solid); no
carbon- or glass-filled filament; anything longer than a Kobra 3 bed is split into bolted segments.
"""
import json
import re
import time
from pathlib import Path

ROOT_DEFAULT = r"D:\CAD\Actobotics"
BED_MM = 250.0                        # Anycubic Kobra 3: 250 x 250 mm
BED_MARGIN_MM = 10.0
INCH = 25.4
# ServoCity 6-32 socket head cap screw lengths, inches.
SCREW_LENGTHS = (0.25, 0.3125, 0.375, 0.4375, 0.5, 0.5625, 0.625, 0.75, 0.875, 1.0, 1.25, 1.5, 1.75, 2.0)
NUT_IN = 0.141                        # 6-32 nylon locknut height
WASHER_IN = 0.032                     # #6 flat washer
TAPPED_ENGAGE_IN = 0.25               # thread engagement wanted in a tapped hole (or its depth, if less)


class RoverError(ValueError):
    """Fit to say to Jack."""


def root(cfg=None) -> Path:
    return Path(getattr(cfg, "rover_library_path", None) or ROOT_DEFAULT)


# --- the part library --------------------------------------------------------------------------

_index_cache: dict = {"mtime": None, "parts": [], "by_part": {}}


def index(cfg=None) -> list[dict]:
    path = root(cfg) / "lib" / "index.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    if _index_cache["mtime"] != mtime:
        parts = json.loads(path.read_text(encoding="utf-8"))
        _index_cache.update(mtime=mtime, parts=parts, by_part={p["part"]: p for p in parts})
    return _index_cache["parts"]


def part_info(cfg, part: str) -> dict | None:
    index(cfg)
    return _index_cache["by_part"].get(part)


def search(cfg, query: str = "", category: str = "", cls: str = "", limit: int = 60) -> list[dict]:
    """Parts by words in the number, name or category -- every word must match."""
    # Spoken searches: "find part 18 inch channel" -- the names say 18.00", not "inch".
    words = [w for w in re.findall(r"[a-z0-9.\"]+", (query or "").lower())
             if w and w not in ("inch", "inches", "in", "the", "a", "an", "part", "parts", "me", "some", "of")]
    out = []
    for p in index(cfg):
        text = f"{p['part']} {p['name']} {p['category']}".lower()
        if words and not all(w in text for w in words):
            continue
        if category and category.lower() not in (p["category"] or "").lower():
            continue
        if cls and p["class"] != cls:
            continue
        out.append(p)
        if len(out) >= limit:
            break
    return out


def part_file(cfg, part: str, name: str) -> Path | None:
    if not re.fullmatch(r"\d{5,6}", part or "") or name not in ("model.glb", "connectors.json", "meta.json"):
        return None
    path = root(cfg) / "lib" / part / name
    return path if path.exists() else None


def connectors(cfg, part: str) -> list[dict]:
    path = part_file(cfg, part, "connectors.json")
    return json.loads(path.read_text(encoding="utf-8"))["connectors"] if path else []


# --- designs -----------------------------------------------------------------------------------

def _designs(cfg) -> Path:
    d = root(cfg) / "designs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "rover").lower()).strip("-")[:48] or "rover"


def designs(cfg) -> list[dict]:
    out = []
    for p in sorted(_designs(cfg).glob("*.json"), key=lambda p: -p.stat().st_mtime):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"id": p.stem, "name": d.get("name") or p.stem, "parts": len(d.get("parts", [])),
                    "joints": len(d.get("joints", [])), "updated": d.get("updated")})
    return out


def load(cfg, design_id: str) -> dict:
    if not re.fullmatch(r"[a-z0-9-]{1,48}", design_id or ""):
        raise RoverError("no such design")
    path = _designs(cfg) / f"{design_id}.json"
    if not path.exists():
        raise RoverError("no such design")
    return json.loads(path.read_text(encoding="utf-8"))


def _num_list(v, n: int) -> list[float]:
    if not isinstance(v, list) or len(v) != n:
        raise RoverError("bad transform")
    out = [float(x) for x in v]
    if any(x != x or abs(x) > 1e4 for x in out):
        raise RoverError("bad transform")
    return out


def save(cfg, design: dict, design_id: str | None = None) -> dict:
    """Validate and store a design; returns {"id", ...}. Parts must exist in the library."""
    if not isinstance(design, dict):
        raise RoverError("a design is an object")
    parts = design.get("parts") or []
    if not isinstance(parts, list) or len(parts) > 2000:
        raise RoverError("too many parts")
    ids = set()
    clean_parts = []
    for p in parts:
        pid, part = str(p.get("id") or ""), str(p.get("part") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", pid) or pid in ids:
            raise RoverError(f"bad part id {pid!r}")
        if part_info(cfg, part) is None and not str(p.get("generated") or ""):
            raise RoverError(f"part {part} isn't in the library")
        ids.add(pid)
        clean_parts.append({"id": pid, "part": part, "pos": _num_list(p.get("pos"), 3), "rot": _num_list(p.get("rot"), 4),
                            **({"generated": p["generated"]} if p.get("generated") else {})})
    clean_joints = []
    for j in design.get("joints") or []:
        if j.get("a") not in ids or j.get("b") not in ids:
            raise RoverError("a joint names a part that isn't in the design")
        jtype = j.get("type") or "bolt"
        if jtype not in ("bolt", "pivot", "shaft"):
            raise RoverError(f"bad joint type {jtype!r}")
        clean_joints.append({"a": j["a"], "a_hole": int(j["a_hole"]), "b": j["b"], "b_hole": int(j["b_hole"]), "type": jtype})
    name = str(design.get("name") or "Rover")[:80]
    design_id = design_id or _slug(name)
    if not re.fullmatch(r"[a-z0-9-]{1,48}", design_id):
        raise RoverError("bad design id")
    stored = {"name": name, "parts": clean_parts, "joints": clean_joints,
              "updated": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (_designs(cfg) / f"{design_id}.json").write_text(json.dumps(stored, indent=1), encoding="utf-8")
    return {"id": design_id, "parts": len(clean_parts), "joints": len(clean_joints)}


# --- bill of materials -------------------------------------------------------------------------

def screw_for(stack_in: float) -> float | None:
    """The shortest standard 6-32 SHCS at least this long; None if nothing is long enough."""
    for length in SCREW_LENGTHS:
        if length >= stack_in - 1e-6:
            return length
    return None


def bom(cfg, design: dict) -> dict:
    """What to buy and what to print for a design."""
    instances = {p["id"]: p for p in design.get("parts", [])}
    conn_cache: dict[str, dict[int, dict]] = {}

    def hole(pid: str, hid: int) -> dict:
        part = instances[pid]["part"]
        if part not in conn_cache:
            conn_cache[part] = {c["id"]: c for c in connectors(cfg, part)}
        return conn_cache[part].get(hid) or {"kind": "clearance", "depth_mm": 2.286}

    used: dict[str, set] = {pid: set() for pid in instances}
    screws: dict[float, int] = {}
    nuts = washers = bearings = 0
    shafts: list[float] = []
    problems = []
    for j in design.get("joints", []):
        ha, hb = hole(j["a"], j["a_hole"]), hole(j["b"], j["b_hole"])
        used[j["a"]].add(j["a_hole"])
        used[j["b"]].add(j["b_hole"])
        if j["type"] == "shaft" or "bore" in (ha["kind"], hb["kind"]):
            bearings += 2 if "bore" in (ha["kind"], hb["kind"]) else 0
            shafts.append((ha["depth_mm"] + hb["depth_mm"]) / INCH + 0.25)
            continue
        through = [h for h in (ha, hb) if h["kind"] != "tapped"]
        tapped = [h for h in (ha, hb) if h["kind"] == "tapped"]
        stack = sum(h["depth_mm"] for h in through) / INCH
        if j["type"] == "pivot":
            stack += 2 * WASHER_IN
            washers += 2
        if tapped:
            stack += min(TAPPED_ENGAGE_IN, tapped[0]["depth_mm"] / INCH)
        else:
            stack += NUT_IN
            nuts += 1
        length = screw_for(stack)
        if length is None:
            problems.append(f"joint {j['a']}-{j['b']}: needs a screw over 2\" ({stack:.2f}\")")
            continue
        screws[length] = screws.get(length, 0) + 1

    to_print, to_buy = [], {}
    limit = BED_MM - BED_MARGIN_MM
    for pid, inst in instances.items():
        info = part_info(cfg, inst["part"]) or {"name": inst["part"], "class": "print", "size_mm": [0, 0, 0],
                                                "mass_g": {"petg": 0, "aluminium": 0}}
        if info["class"] == "buy":
            key = inst["part"]
            to_buy.setdefault(key, {"part": key, "name": info["name"], "qty": 0})["qty"] += 1
            continue
        longest = max(info["size_mm"])
        to_print.append({"id": pid, "part": inst["part"], "name": info["name"], "class": info["class"],
                         "holes_needed": sorted(used[pid]), "size_mm": info["size_mm"],
                         "petg_g": info["mass_g"].get("petg", 0),
                         "split": longest > limit,
                         **({"note": f"{longest:.0f} mm won't fit a Kobra 3 bed: split into bolted segments"}
                            if longest > limit else {})})
    hardware = [{"name": f"6-32 x {length:g}\" socket head cap screw", "qty": n} for length, n in sorted(screws.items())]
    if nuts:
        hardware.append({"name": "6-32 nylon locknut", "qty": nuts})
    if washers:
        hardware.append({"name": "#6 flat washer", "qty": washers})
    if bearings:
        hardware.append({"name": "1/4\" ID x 1/2\" OD flanged ball bearing", "qty": bearings})
    for length in sorted(shafts):
        hardware.append({"name": f"1/4\" D-shaft, at least {length:.2f}\" long", "qty": 1})
    return {"name": design.get("name"), "print": to_print, "buy": sorted(to_buy.values(), key=lambda b: b["part"]),
            "hardware": hardware, "problems": problems,
            "petg_g": round(sum(p["petg_g"] for p in to_print), 1),
            "needs_split": sum(1 for p in to_print if p["split"])}
