"""The studio's CAD-code worker: runs in C:/Tools/cadenv (OpenCascade via build123d), never in Jarvis's venv.

core/studio_code.py starts one of these and keeps it warm (importing build123d takes ~2.5 s; a part
then builds in tens of milliseconds). It reads one JSON job per line on stdin --
{"id", "script", "params", "tolerance", "out"} -- runs the script with build123d's names, math and the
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

SAFE_BUILTINS = {n: __builtins__[n] if isinstance(__builtins__, dict) else getattr(__builtins__, n) for n in (
    "abs", "all", "any", "bool", "dict", "enumerate", "filter", "float", "int", "isinstance", "len", "list",
    "map", "max", "min", "pow", "range", "reversed", "round", "set", "sorted", "str", "sum", "tuple", "zip",
    "ValueError", "Exception", "True", "False", "None", "print",
) if (isinstance(__builtins__, dict) and n in __builtins__) or hasattr(__builtins__, n)}


def _import(name, globals=None, locals=None, fromlist=(), level=0):
    if name in ("build123d", "math"):
        return bd if name == "build123d" else math
    raise ImportError(f"only build123d and math can be imported (not {name})")


SAFE_BUILTINS["__import__"] = _import
BASE = {k: getattr(bd, k) for k in dir(bd) if not k.startswith("_")}


def run(job: dict) -> dict:
    env = {"__builtins__": SAFE_BUILTINS, "math": math, **BASE}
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
    tol = float(job.get("tolerance") or 0.05)
    result.tessellate(tol, 0.2)                     # mesh the whole shape once so faces share edge points
    # ...then face by face, leaving out zero-area slivers: a fillet that lines up with an existing round
    # leaves one, and its triangles would double up the edges around it (the mesh stops being closed).
    pts, tris = [], []
    for face in result.faces():
        if abs(face.area) < 1e-6:
            continue
        fv, ft = face.tessellate(tol, 0.2)
        base = len(pts)
        pts += [(p.X, p.Y, p.Z) for p in fv]
        tris += [(a + base, b + base, c + base) for a, b, c in ft]
    v = np.array(pts, dtype=np.float64)
    t = np.array(tris, dtype=np.int64)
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
