"""Actobotics STEP library -> what the Quest rover builder needs, one folder per part.

Run with the CAD environment (OpenCascade lives there, not in Jarvis's own venv):
    C:\\Tools\\cadenv\\Scripts\\python.exe scripts\\actobotics_convert.py            all parts (skips done ones)
    C:\\Tools\\cadenv\\Scripts\\python.exe scripts\\actobotics_convert.py 585444     one part, verbose

For each D:\\CAD\\Actobotics\\step\\<part>\\*.step it writes D:\\CAD\\Actobotics\\lib\\<part>\\:
    model.glb        the part for the headset (simplified past PREVIEW_TRIANGLES, chunked for the
                     Meta loader; glTF frame: metres, Y up)
    connectors.json  every round hole and bore: where it is, its axis, its size class
                     (clearance / midpoint / tapped / bore / quarter / other), how deep, whether it goes
                     through -- in the same frame as model.glb. These are the builder's snap points,
                     and the record of which holes a printed copy actually needs.
    meta.json        name, category, buy-or-print class, size, volume, mass in aluminium and PETG
and D:\\CAD\\Actobotics\\lib\\index.json for the whole library.

Hole sizes measured from ServoCity's STEP files (research report section 14): 6-32 clearance 0.140",
shared midpoint 0.160", tapped 6-32 0.1065", centre bore 0.501", 1/4" bore.
"""
import csv
import json
import math
import sys
import time
import traceback
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assistant.core import models3d  # noqa: E402  (GLB writer + simplifier shared with Jarvis)

from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Surface  # noqa: E402
from OCP.BRepBndLib import BRepBndLib  # noqa: E402
from OCP.BRepGProp import BRepGProp  # noqa: E402
from OCP.BRepMesh import BRepMesh_IncrementalMesh  # noqa: E402
from OCP.Bnd import Bnd_Box  # noqa: E402
from OCP.GProp import GProp_GProps  # noqa: E402
from OCP.GeomAbs import GeomAbs_Cylinder  # noqa: E402
from OCP.IFSelect import IFSelect_RetDone  # noqa: E402
from OCP.STEPControl import STEPControl_Reader  # noqa: E402
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID  # noqa: E402
from OCP.TopExp import TopExp_Explorer  # noqa: E402
from OCP.TopLoc import TopLoc_Location  # noqa: E402
from OCP.TopoDS import TopoDS, TopoDS_Compound  # noqa: E402
from OCP.BRep import BRep_Builder  # noqa: E402

ROOT = Path(r"D:\CAD\Actobotics")
STEP_DIR, LIB = ROOT / "step", ROOT / "lib"
INCH = 25.4
MAX_TRIANGLES = 40_000              # per part in the headset: a rover has dozens of parts on screen
THREAD_GAP = 1.0                    # mm: coaxial hole pieces this close are one hole
DENSITY = {"aluminium": 2.70e-3, "petg": 1.27e-3}     # g per mm^3

# Hole classes by diameter (inches), from ServoCity's own models.
HOLE_CLASSES = [
    ("tapped", 0.100, 0.112),       # 6-32 tapped (#36 tap drill 0.1065")
    ("m3", 0.114, 0.1365),          # M3 clearance (motor faces: 3.2-3.4 mm)
    ("clearance", 0.1365, 0.146),   # 6-32 clearance 0.140"
    ("midpoint", 0.154, 0.166),     # the shared hole between bores 0.160"
    ("quarter", 0.245, 0.262),      # 1/4" shaft / D-bore
    ("bore", 0.495, 0.512),         # 0.501" centre bore (1/2" flanged bearings)
]

BUY_WORDS = ("motor", "servo", "bearing", "shaft", "screw", "nut", "washer", "wheel", "tire", "tyre", "spring",
             "shock", "gear", "sprocket", "chain", "belt", "pulley", "coupler", "battery", "switch", "cable",
             "encoder", "bushing", "spacer", "collar", "set screw", "grommet", "rim", "tube", "linear", "rod")
STRUCT_WORDS = ("channel", "plate", "bracket", "beam", "mount", "connector", "pattern", "block", "gusset",
                "x-rail", "frame", "adaptor", "adapter", "hub")


def classify(name: str, category: str) -> str:
    """'print' for structure, 'buy' for components; 'print?' when it could go either way."""
    text = f"{name} {category}".lower()
    buy = any(w in text for w in BUY_WORDS)
    struct = any(w in text for w in STRUCT_WORDS)
    if struct and not buy:
        return "print"
    if buy and not struct:
        return "buy"
    return "print?"


def hole_class(dia_mm: float) -> str:
    inches = dia_mm / INCH
    for name, lo, hi in HOLE_CLASSES:
        if lo <= inches <= hi:
            return name
    return "other"


def read_step(paths: list[Path]):
    builder, compound = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(compound)
    for p in paths:
        r = STEPControl_Reader()
        if r.ReadFile(str(p)) != IFSelect_RetDone:
            raise RuntimeError(f"unreadable STEP: {p.name}")
        r.TransferRoots()
        builder.Add(compound, r.OneShape())
    return compound


def faces(shape):
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        yield TopoDS.Face(ex.Current())
        ex.Next()


def triangles(shape) -> np.ndarray:
    """Every mesh triangle, outward winding, (n, 3, 3) in mm."""
    out = []
    for face in faces(shape):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        nodes = np.array([[p.X(), p.Y(), p.Z()] for p in
                          (tri.Node(i).Transformed(trsf) for i in range(1, tri.NbNodes() + 1))], dtype=np.float64)
        idx = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)], dtype=np.int64) - 1
        if face.Orientation() == TopAbs_REVERSED:
            idx = idx[:, ::-1]
        out.append(nodes[idx])
    return np.concatenate(out).astype(np.float32) if out else np.zeros((0, 3, 3), np.float32)


def holes(shape) -> list[dict]:
    """Round holes: reversed cylindrical faces, joined into one hole when coaxial and touching --
    CAD splits a hole into half-cylinders, models a thread as a drill cylinder plus a thread
    cylinder, a counterbore as a wide one over a narrow one. A hole is tapped if any piece is, and
    otherwise sized by its narrowest piece (what a screw must pass). mm, STEP frame."""
    found = []
    for face in faces(shape):
        if face.Orientation() != TopAbs_REVERSED:
            continue                                   # a boss or a shaft, not a hole
        s = BRepAdaptor_Surface(face)
        if s.GetType() != GeomAbs_Cylinder:
            continue
        cyl = s.Cylinder()
        ax = cyl.Axis()
        loc = np.array([ax.Location().X(), ax.Location().Y(), ax.Location().Z()])
        d = np.array([ax.Direction().X(), ax.Direction().Y(), ax.Direction().Z()])
        v0, v1 = s.FirstVParameter(), s.LastVParameter()
        if not (math.isfinite(v0) and math.isfinite(v1)):
            continue
        found.append({"r": cyl.Radius(), "loc": loc, "dir": d, "v": (min(v0, v1), max(v0, v1))})
    merged: list[dict] = []
    for h in sorted(found, key=lambda h: h["r"]):
        for m in merged:
            if abs(abs(np.dot(m["dir"], h["dir"])) - 1) > 1e-4:
                continue
            delta = h["loc"] - m["loc"]
            if np.linalg.norm(delta - np.dot(delta, m["dir"]) * m["dir"]) > 0.02:
                continue                               # parallel but not the same axis line
            shift = np.dot(delta, m["dir"])
            sign = 1.0 if np.dot(h["dir"], m["dir"]) > 0 else -1.0
            a, b = sorted((shift + sign * h["v"][0], shift + sign * h["v"][1]))
            # Threads are modelled as rings with gaps under a pitch (6-32: 0.79 mm) between them; a
            # separate hole on the same axis line (a channel's opposite wall) is 33 mm away.
            if a > m["v"][1] + THREAD_GAP or b < m["v"][0] - THREAD_GAP:
                continue
            m["v"] = (min(m["v"][0], a), max(m["v"][1], b))
            m["radii"].add(round(h["r"], 3))
            break
        else:
            merged.append({**h, "radii": {round(h["r"], 3)}})
    out = []
    for m in merged:
        p0 = m["loc"] + m["dir"] * m["v"][0]
        p1 = m["loc"] + m["dir"] * m["v"][1]
        dias = sorted(2 * r for r in m["radii"])
        kinds = {hole_class(d) for d in dias}
        kind = "tapped" if "tapped" in kinds else hole_class(dias[0])
        entry = {"dia_mm": round(dias[0], 3), "kind": kind, "p0": p0, "p1": p1,
                 "depth_mm": round(float(m["v"][1] - m["v"][0]), 3)}
        if kind != "tapped" and len(dias) > 1:
            entry["counterbore_mm"] = round(dias[-1], 3)
        out.append(entry)
    return out


def to_gltf(p) -> list[float]:
    """STEP mm -> the glTF frame model.glb uses (models3d.triangles_to_glb: (x, z, -y) metres)."""
    x, y, z = (float(c) for c in p)
    return [round(x / 1000, 6), round(z / 1000, 6), round(-y / 1000, 6)]


def convert(part: str, info: dict, verbose: bool = False) -> dict:
    started = time.monotonic()
    paths = sorted(p for p in (STEP_DIR / part).iterdir() if p.suffix.lower() in (".step", ".stp"))
    shape = read_step(paths)
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    lo, hi = box.CornerMin(), box.CornerMax()
    size = [hi.X() - lo.X(), hi.Y() - lo.Y(), hi.Z() - lo.Z()]
    biggest = max(size) or 1.0
    # Mesh detail scales with the part: ~0.05 mm on a small hub, ~0.3 mm on a 12" plate.
    BRepMesh_IncrementalMesh(shape, max(0.03, min(0.3, biggest / 1500)), False, 0.35, True)
    tris = triangles(shape)
    shown, simplified = models3d.simplify(tris, MAX_TRIANGLES)
    out = LIB / part
    out.mkdir(parents=True, exist_ok=True)
    (out / "model.glb").write_bytes(models3d.triangles_to_glb(shown, (0.72, 0.74, 0.78)))
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    volume = abs(props.Mass())
    solids = 0
    ex = TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        solids += 1
        ex.Next()
    hs = holes(shape)
    connectors = [{"id": i, "kind": h["kind"], "dia_mm": h["dia_mm"], "depth_mm": h["depth_mm"],
                   "p0": to_gltf(h["p0"]), "p1": to_gltf(h["p1"]),
                   **({"counterbore_mm": h["counterbore_mm"]} if "counterbore_mm" in h else {})}
                  for i, h in enumerate(hs)]
    (out / "connectors.json").write_text(json.dumps({"part": part, "frame": "gltf metres, Y up",
                                                     "connectors": connectors}), encoding="utf-8")
    kinds = {}
    for h in hs:
        kinds[h["kind"]] = kinds.get(h["kind"], 0) + 1
    meta = {"part": part, "name": info.get("name") or part, "category": info.get("category") or "",
            "class": classify(info.get("name") or "", info.get("category") or ""),
            "size_mm": [round(v, 2) for v in size], "volume_mm3": round(volume, 1),
            "mass_g": {k: round(volume * dens, 1) for k, dens in DENSITY.items()},
            "solids": solids, "files": [p.name for p in paths], "triangles": int(len(tris)),
            "shown_triangles": int(len(shown)), "simplified": simplified, "holes": kinds,
            "seconds": round(time.monotonic() - started, 2)}
    (out / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    if verbose:
        print(json.dumps(meta, indent=1))
        for c in connectors[:6]:
            print("  ", c)
    return meta


def main() -> None:
    names = {r["part_number"]: r for r in csv.DictReader((ROOT / "parts.csv").open(encoding="utf-8"))}
    parts = sys.argv[1:] or sorted(p.name for p in STEP_DIR.iterdir() if p.is_dir())
    verbose = len(sys.argv) > 1
    done = failed = 0
    for i, part in enumerate(parts, 1):
        if not verbose and (LIB / part / "meta.json").exists():
            continue
        try:
            convert(part, names.get(part, {}), verbose)
            done += 1
        except Exception as e:  # noqa: BLE001 -- one bad file mustn't stop the library
            failed += 1
            (LIB / part).mkdir(parents=True, exist_ok=True)
            (LIB / part / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
            print(f"FAILED {part}: {type(e).__name__}: {e}", flush=True)
        if i % 25 == 0:
            print(f"  {i}/{len(parts)}  converted {done}, failed {failed}", flush=True)
    index = []
    for meta_path in sorted(LIB.glob("*/meta.json")):
        m = json.loads(meta_path.read_text(encoding="utf-8"))
        index.append({k: m[k] for k in ("part", "name", "category", "class", "size_mm", "holes", "mass_g")})
    (LIB / "index.json").write_text(json.dumps(index), encoding="utf-8")
    print(f"done: converted {done}, failed {failed}; library index has {len(index)} parts", flush=True)


if __name__ == "__main__":
    main()
