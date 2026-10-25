"""The studio's instant voice lane: simple edits without a model turn.

"Make it 5 mm taller", "move it left 10", "rotate it", "make it a hole", "group these", "undo" --
said while the studio bench is open, these become studio ops directly (well under a second) instead
of a 3-8 s brain turn. Anything that needs judgement ("add a brace where the two pieces meet",
"mount a Pi 5 on the floor") doesn't match here and goes to the brain as usual. Only fires while
the headset is actually polling the bench (studio.is_open), so "undo" elsewhere means what it did.
"""
import re

_NUM = r"(\d+(?:\.\d+)?|a|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|thirty|forty|fifty)"
_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
          "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}
_UNIT = r"\s*(?:mm|millimet(?:er|re)s?|mil|cm|centimet(?:er|re)s?|in(?:ch(?:es)?)?)?"
_IT = r"(?:it|this|that|these|them|the (?:part|piece|box|selection))"


def _n(s: str) -> float:
    return float(_WORDS.get(s, s)) if s in _WORDS else float(s)


def _unit_scale(text: str) -> float:
    if re.search(r"\b(cm|centimet)", text):
        return 10.0
    if re.search(r"\b(inch|inches|in)\b", text):
        return 25.4
    return 1.0


_GROW = {"taller": ("z", 1), "higher": ("z", 1), "shorter": ("z", -1), "lower": ("z", -1),
         "wider": ("x", 1), "narrower": ("x", -1), "skinnier": ("x", -1),
         "longer": ("long", 1), "deeper": ("y", 1), "shallower": ("y", -1),
         "thicker": ("thin", 1), "thinner": ("thin", -1), "bigger": ("all", 1), "smaller": ("all", -1)}
_SET = {"tall": "z", "high": "z", "wide": "x", "long": "long", "deep": "y", "thick": "thin"}
# Same words as the box walls: "back" is the far side of the bench (+y), "front"/"forward" is toward him.
_MOVE = {"left": (-1, 0, 0), "right": (1, 0, 0), "back": (0, 1, 0), "backward": (0, 1, 0), "away": (0, 1, 0),
         "further": (0, 1, 0), "forward": (0, -1, 0), "to the front": (0, -1, 0), "closer": (0, -1, 0),
         "toward me": (0, -1, 0), "towards me": (0, -1, 0), "up": (0, 0, 1), "down": (0, 0, -1)}
_SHAPES = ("box", "cube", "cylinder", "cone", "sphere", "ball", "wedge", "tube", "plate")


def parse(text: str) -> dict | None:
    """-> {"undo": bool} | {"redo": True} | {"ops": [...], "needs_selection": bool, "say": str} | None."""
    t = re.sub(r"[^\w\s.]", " ", (text or "").lower()).strip()
    t = re.sub(r"^(?:jarvis\s+)?(?:please\s+|can you\s+|could you\s+|now\s+)*", "", t)
    t = re.sub(r"\s+(?:please|for me|jarvis)$", "", t).strip()
    t = re.sub(r"\s+", " ", t)
    if re.fullmatch(r"undo(?: that| it| the last (?:change|one|step))?", t):
        return {"undo": True, "say": "Undone."}
    if re.fullmatch(r"redo(?: that| it)?", t):
        return {"redo": True, "say": "Redone."}
    scale = _unit_scale(t)
    m = re.fullmatch(rf"make {_IT} {_NUM}{_UNIT} ({'|'.join(_GROW)})", t)
    if m:
        axis, sign = _GROW[m.group(2)]
        return {"ops": [{"op": "_grow", "axis": axis, "by": sign * _n(m.group(1)) * scale}], "needs_selection": True,
                "say": f"{m.group(1)} {'mm' if scale == 1 else ''} {m.group(2)}.".replace("  ", " ")}
    m = re.fullmatch(rf"make {_IT} {_NUM}{_UNIT} ({'|'.join(_SET)})", t)
    if m:
        return {"ops": [{"op": "_grow", "axis": _SET[m.group(2)], "to": _n(m.group(1)) * scale}], "needs_selection": True,
                "say": f"{m.group(1)} {m.group(2)}."}
    m = re.fullmatch(rf"move {_IT} ({'|'.join(sorted(_MOVE, key=len, reverse=True))})(?: by)? {_NUM}{_UNIT}", t) or \
        re.fullmatch(rf"move {_IT}(?: by)? {_NUM}{_UNIT} ({'|'.join(sorted(_MOVE, key=len, reverse=True))})", t)
    if m:
        a, b = m.group(1), m.group(2)
        direction, amount = (a, b) if a in _MOVE else (b, a)
        d = _MOVE[direction]
        n = _n(amount) * scale
        return {"ops": [{"op": "move", "by": [d[0] * n, d[1] * n, d[2] * n]}], "needs_selection": True,
                "say": f"Moved {amount} {direction}."}
    m = re.fullmatch(rf"(?:rotate|turn|spin) {_IT}(?: (?:by )?{_NUM}(?: degrees?)?)?(?: (left|right|clockwise|counter ?clockwise|over))?", t)
    if m:
        deg = _n(m.group(1)) if m.group(1) else 90
        how = m.group(2) or ""
        if how == "over":
            return {"ops": [{"op": "rotate", "axis": "x", "deg": 90}], "needs_selection": True, "say": "Turned over."}
        if how in ("right", "clockwise"):
            deg = -deg
        return {"ops": [{"op": "rotate", "axis": "z", "deg": deg}], "needs_selection": True, "say": f"Rotated {abs(deg):g}."}
    if re.fullmatch(rf"make {_IT} (?:a |into a )?hole", t):
        return {"ops": [{"op": "hole", "on": True}], "needs_selection": True, "say": "It's a hole."}
    if re.fullmatch(rf"make {_IT} (?:a )?solid(?: again)?", t):
        return {"ops": [{"op": "hole", "on": False}], "needs_selection": True, "say": "Solid."}
    if re.fullmatch(rf"group {_IT}(?: together)?|group (?:them|these) up", t):
        return {"ops": [{"op": "group"}], "needs_selection": True, "say": "Grouped."}
    if re.fullmatch(rf"ungroup {_IT}", t):
        return {"ops": [{"op": "ungroup"}], "needs_selection": True, "say": "Ungrouped."}
    if re.fullmatch(rf"(?:delete|remove|get rid of) {_IT}", t):
        return {"ops": [{"op": "delete"}], "needs_selection": True, "say": "Deleted."}
    if re.fullmatch(rf"(?:duplicate|copy) {_IT}", t):
        return {"ops": [{"op": "duplicate"}], "needs_selection": True, "say": "Copied."}
    m = re.fullmatch(rf"(?:add|give me|drop in|put down) (?:a |an |another )?({'|'.join(_SHAPES)})(?: hole)?", t)
    if m:
        kind = {"cube": "box", "ball": "sphere"}.get(m.group(1), m.group(1))
        return {"ops": [{"op": "add", "kind": kind, "hole": t.endswith(" hole")}], "needs_selection": False,
                "say": f"{kind.title()}{' hole' if t.endswith(' hole') else ''} added."}
    return None


def resolve(parsed: dict, doc: dict, selected: list[str]) -> list[dict]:
    """Turn the parser's selection-relative ops into concrete studio ops."""
    from . import studio
    ops = []
    for op in parsed["ops"]:
        if op["op"] != "_grow":
            ops.append(op)
            continue
        parts = studio._expand(doc, selected)
        if len(parts) != 1:
            raise studio.StudioError("select one part to resize" if parts else "select something first")
        p = parts[0]
        axis = op["axis"]
        if axis == "all":
            for i, ax in enumerate("xyz"):
                ops.append({"op": "resize", "id": p["id"], "axis": ax, "by": op["by"], "keep_round": False})
            continue
        if axis == "long":
            axis = "x" if p["size"][0] >= p["size"][1] else "y"
        elif axis == "thin":
            axis = "xyz"[min(range(3), key=lambda i: p["size"][i])]
        ops.append({"op": "resize", "id": p["id"], "axis": axis, **({"to": op["to"]} if "to" in op else {"by": op["by"]})})
    return ops


def handle(cfg, text: str) -> str | None:
    """If this is an instant studio edit and the bench is open, do it and return what to say."""
    from . import studio
    if not studio.is_open():
        return None
    parsed = parse(text)
    if parsed is None:
        return None
    try:
        if parsed.get("undo") or parsed.get("redo"):
            studio.undo(cfg, redo=bool(parsed.get("redo")))
            return parsed["say"]
        selected = studio.selection(cfg)
        if parsed.get("needs_selection") and not selected:
            return "Select it first -- tap the part on the bench."
        _, doc = studio.load(cfg)
        r = studio.edit(cfg, resolve(parsed, doc, selected), source="voice")
        say = parsed["say"]
        if r.get("warnings"):
            say += " " + r["warnings"][0]
        return say
    except studio.StudioError as e:
        return str(e)[0].upper() + str(e)[1:] + "."
