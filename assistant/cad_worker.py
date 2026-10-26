"""The studio's CAD-code worker: runs in C:/Tools/cadenv (OpenCascade via build123d), never in Jarvis's venv.

core/studio_code.py starts one of these and keeps it warm (importing build123d takes ~2.5 s; a part
then builds in tens of milliseconds). It reads one JSON job per line on stdin --
{"id", "script", "params", "tolerance", "out"} -- runs the script with build123d's names, math, mech and the
part's parameters as variables, takes `result`, tessellates it and writes vertices + triangles to
`out` (.npz). It answers one JSON line: {"id", "ok", "bbox", "volume"} or {"id", "ok": false, "error"}.

The script was written by the brain, so it gets a small set of builtins and no import beyond
build123d and math. studio_code.py has already refused anything else before it gets here (AST check);
this is the second fence, not the only one.
"""
import json
import math
import sys
import traceback

import numpy as np
import build123d as bd

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent / "cadlib"))
import mech  # noqa: E402  -- tested servo pockets, screw holes, bosses, board mounts (cadlib/mech.py)

SAFE_BUILTINS = {n: __builtins__[n] if isinstance(__builtins__, dict) else getattr(__builtins__, n) for n in (
    "abs", "all", "any", "bool", "dict", "enumerate", "repr", "filter", "float", "int", "isinstance", "len", "list",
    "map", "max", "min", "pow", "range", "reversed", "round", "set", "sorted", "str", "sum", "tuple", "zip",
    "ValueError", "Exception", "True", "False", "None", "print",
) if (isinstance(__builtins__, dict) and n in __builtins__) or hasattr(__builtins__, n)}


def _import(name, globals=None, locals=None, fromlist=(), level=0):
    if name in ("build123d", "math", "mech"):
        return {"build123d": bd, "math": math, "mech": mech}[name]
    raise ImportError(f"only build123d, math and mech can be imported (not {name})")


SAFE_BUILTINS["__import__"] = _import
BASE = {k: getattr(bd, k) for k in dir(bd) if not k.startswith("_")}


def run(job: dict) -> dict:
    if job.get("import"):
        return _import_step(job)
    env = {"__builtins__": SAFE_BUILTINS, "math": math, "mech": mech, **BASE}
    env.update(job.get("params") or {})
    exec(compile(job["script"], "<part>", "exec"), env)
    result = env.get("result")
    if result is None:
        raise ValueError("the script must assign the finished shape to `result`")
    if isinstance(result, (list, tuple)):
        result = bd.Compound(children=list(result))
    if hasattr(result, "part") and not isinstance(result, bd.Shape):       # a BuildPart context
        result = result.part
    if not isinstance(result, bd.Shape):
        raise ValueError(f"`result` must be a build123d shape, not {type(result).__name__}")
    return _mesh_out(result, job)


def _import_step(job: dict) -> dict:
    """A STEP file Jarvis saved from an import (core/studio_imports.py): OpenCascade reads the geometry,
    nothing in the file runs. An assembly comes back one mesh per named sub-assembly (v0/t0, v1/t1 ...)
    -- "Frame", "Leg", "ServoUnit" -- in its assembled position, so the robot lands on the bench put
    together and each piece can be moved, changed or printed on its own. Loose hardware (screws, nuts:
    under 30 mm^3) is left out."""
    shape = bd.import_step(job["import"])
    pieces = _named_pieces(shape)
    if len(pieces) > 400:
        raise ValueError(f"that STEP has {len(pieces)} separate pieces -- too many to lay out")
    tol = float(job.get("tolerance") or 0.05)
    arrays, names = {}, []
    for label, solids in pieces:
        vs, ts, base = [], [], 0
        for sol in solids:
            try:
                v, t = _tessellate(sol, tol)
            except AttributeError:          # a solid OpenCascade can't mesh at all (a stray connector pin):
                continue                    # leave it out rather than lose the whole file
            if len(t):
                vs.append(v)
                ts.append(t + base)
                base += len(v)
        if ts:
            arrays[f"v{len(names)}"], arrays[f"t{len(names)}"] = np.vstack(vs), np.vstack(ts)
            names.append(label[:80])
    if not names:
        raise ValueError("the STEP file has no solid geometry")
    np.savez(job["out"], **arrays)
    return {"names": names}


def _named_pieces(shape, min_volume: float = 30.0) -> list[tuple[str, list]]:
    """[(label, solids)]: the top-level children of an assembly (descending through single wrappers),
    or each solid of an unstructured file."""
    node = shape
    while len(getattr(node, "children", ()) or ()) == 1:
        node = node.children[0]
    kids = list(getattr(node, "children", ()) or ())
    groups = [(str(getattr(k, "label", "") or ""), list(k.solids())) for k in kids] if kids else         [("", [s]) for s in shape.solids()]
    return [(lbl, sols) for lbl, sols in groups if sols and sum(x.volume for x in sols) >= min_volume]


def _tessellate(result, tol: float):
    result.tessellate(tol, 0.2)                     # mesh the whole shape once so faces share edge points
    # ...then face by face, leaving out zero-area slivers: a fillet that lines up with an existing round
    # leaves one, and its triangles would double up the edges around it (the mesh stops being closed).
    pts, tris = [], []
    try:
        for face in result.faces():
            if abs(face.area) < 1e-6:
                continue
            fv, ft = face.tessellate(tol, 0.2)
            base = len(pts)
            pts += [(p.X, p.Y, p.Z) for p in fv]
            tris += [(a + base, b + base, c + base) for a, b, c in ft]
    except AttributeError:
        # A face OpenCascade couldn't triangulate on its own (seen in imported STEP assemblies): take the
        # whole-shape mesh instead.
        fv, ft = result.tessellate(tol, 0.2)
        pts, tris = [(p.X, p.Y, p.Z) for p in fv], [tuple(x) for x in ft]
    return np.array(pts, dtype=np.float64), np.array(tris, dtype=np.int64)


def _mesh_out(result, job: dict) -> dict:
    tol = float(job.get("tolerance") or 0.05)
    v, t = _tessellate(result, tol)
    if len(t) == 0:
        raise ValueError("the shape is empty")
    np.savez(job["out"], verts=v, tris=t)
    bb = result.bounding_box()
    return {"bbox": [bb.min.X, bb.min.Y, bb.min.Z, bb.max.X, bb.max.Y, bb.max.Z],
            "volume": float(getattr(result, "volume", 0.0) or 0.0)}


def main():
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        if not line.strip():
            continue
        job = json.loads(line)
        try:
            out = {"id": job.get("id"), "ok": True, **run(job)}
        except Exception as exc:                                     # noqa: BLE001
            tb = traceback.extract_tb(exc.__traceback__)
            where = next((f"line {f.lineno}" for f in reversed(tb) if f.filename == "<part>"), "")
            out = {"id": job.get("id"), "ok": False, "error": f"{type(exc).__name__}: {exc}" + (f" ({where})" if where else "")}
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
