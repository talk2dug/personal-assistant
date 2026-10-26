"""CAD-code parts for the studio: the brain writes a part as build123d code with named parameters.

Jack, 2026-10-25: "Focus on the mechanism that will allow me to design anything I want." Boxes and
cylinders can't make a rail clamp, a phone cradle with a lip, a hinge or a curved bracket. Real CAD
code can -- and LLMs write build123d well. So a part can be {kind: "code", params: {script, vars}}:
the script builds the shape from its variables (`result = ...`), and changing one variable ("make the
arm 10 mm longer") rebuilds just that part. Everything else -- moving, grouping, holes, printing --
treats it like any other part.

Running it: cad_worker.py in C:/Tools/cadenv (OpenCascade), kept warm in one subprocess. The script
comes from the brain, so it's checked here before it runs (only build123d/math imports, no dunder
access, no file/exec/eval names) and the worker gives it a cut-down set of builtins. Each build is
cached on disk by script + variables, so a restart doesn't rebuild the bench.
"""
import ast
import hashlib
import json
import logging
import subprocess
import threading
from pathlib import Path

import numpy as np
from manifold3d import Manifold, Mesh

logger = logging.getLogger(__name__)

CAD_PYTHON = "C:/Tools/cadenv/Scripts/python.exe"
WORKER = Path(__file__).resolve().parent.parent / "cad_worker.py"
TIMEOUT = 60
IMPORT_TIMEOUT = 600           # a whole robot's assembly STEP can take minutes to mesh
MAX_SCRIPT = 20000

BANNED_NAMES = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "getattr", "setattr",
                "delattr", "input", "breakpoint", "exit", "quit", "help", "memoryview", "export_stl", "export_step",
                "import_step", "import_stl", "import_svg", "export_svg", "Path", "os", "sys", "subprocess"}

_cache_dir: Path | None = None
_lock = threading.Lock()
_proc: subprocess.Popen | None = None
_seq = 0
_geom: dict[str, tuple[Manifold, list[float]]] = {}


class CodeError(ValueError):
    pass


def configure(root: Path) -> None:
    global _cache_dir
    _cache_dir = Path(root) / "_code"
    _cache_dir.mkdir(parents=True, exist_ok=True)


def check(script: str) -> None:
    """Refuse anything that isn't plain geometry code."""
    if not isinstance(script, str) or not script.strip():
        raise CodeError("a code part needs a script")
    if len(script) > MAX_SCRIPT:
        raise CodeError("that script is too long for one part -- split it into several parts")
    try:
        tree = ast.parse(script)
    except SyntaxError as e:
        raise CodeError(f"syntax error in the script, line {e.lineno}: {e.msg}") from None
    assigns_result = False
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            if any(m.split(".")[0] not in ("build123d", "math", "mech") for m in mods):
                raise CodeError("only build123d, math and mech can be imported")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise CodeError(f"no underscore attributes ({node.attr})")
        elif isinstance(node, ast.Name):
            if node.id in BANNED_NAMES or node.id.startswith("__"):
                raise CodeError(f"{node.id} isn't allowed in a part script")
            if node.id == "result" and isinstance(node.ctx, ast.Store):
                assigns_result = True
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.Await)):
            raise CodeError("keep the script to plain geometry code")
    if not assigns_result:
        raise CodeError("the script must assign the finished shape to `result`")


def key(script: str, variables: dict) -> str:
    return hashlib.sha1(json.dumps([script, variables], sort_keys=True).encode()).hexdigest()[:20]


def _worker() -> subprocess.Popen:
    global _proc
    if _proc is not None and _proc.poll() is None:
        return _proc
    _proc = subprocess.Popen([CAD_PYTHON, "-u", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, bufsize=1,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    ready = _proc.stdout.readline()
    if '"ready"' not in ready:
        _proc.kill()
        _proc = None
        raise CodeError("the CAD engine didn't start")
    logger.info("studio_code: CAD worker started (pid %s)", _proc.pid)
    return _proc


def _kill() -> None:
    global _proc
    if _proc is not None:
        try:
            _proc.kill()
        except Exception:                                          # noqa: BLE001
            pass
    _proc = None


def _run(job: dict, timeout: float = TIMEOUT) -> dict:
    """One job through the warm worker, with a timeout (a runaway script kills the worker, not Jarvis)."""
    global _seq
    proc = _worker()
    _seq += 1
    job = {**job, "id": _seq}
    answer: list[str] = []

    def read():
        answer.append(proc.stdout.readline())

    proc.stdin.write(json.dumps(job) + "\n")
    proc.stdin.flush()
    t = threading.Thread(target=read, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive() or not answer or not answer[0]:
        _kill()
        raise CodeError(f"the CAD engine took longer than {int(timeout)} s (or crashed) -- simplify it")
    return json.loads(answer[0])


def run_import(step_path: str, out: str) -> dict:
    """Mesh a STEP file in the worker (studio_imports.py). Same warm process, same timeout."""
    with _lock:
        return _run({"import": step_path, "tolerance": 0.1, "out": out}, timeout=IMPORT_TIMEOUT)


def build(script: str, variables: dict | None = None) -> tuple[Manifold, list[float]]:
    """The shape the script makes, as a Manifold in the script's own coordinates, plus its bbox."""
    variables = dict(variables or {})
    check(script)
    for name in variables:
        if not str(name).isidentifier() or str(name).startswith("_") or name in BANNED_NAMES:
            raise CodeError(f"bad variable name {name!r}")
    k = key(script, variables)
    hit = _geom.get(k)
    if hit is not None:
        return hit
    if _cache_dir is None:
        raise CodeError("the studio isn't configured yet")
    out = _cache_dir / f"{k}.npz"
    meta = _cache_dir / f"{k}.json"
    with _lock:
        if not out.exists() or not meta.exists():
            res = _run({"script": script, "params": variables, "tolerance": 0.05, "out": str(out)})
            if not res.get("ok"):
                raise CodeError(res.get("error") or "the script failed")
            meta.write_text(json.dumps({"bbox": res["bbox"], "volume": res["volume"]}))
    data = np.load(out)
    bbox = json.loads(meta.read_text())["bbox"]
    m = _to_manifold(data["verts"], data["tris"])
    if len(_geom) > 500:
        _geom.clear()
    _geom[k] = (m, bbox)
    return m, bbox


def _to_manifold(verts: np.ndarray, tris: np.ndarray) -> Manifold:
    """OpenCascade tessellates face by face, so shared edges have duplicate vertices: weld them first."""
    q = np.round(verts / 1e-4).astype(np.int64)
    uniq, inverse = np.unique(q, axis=0, return_inverse=True)
    inverse = inverse.reshape(-1)
    welded = np.zeros((len(uniq), 3))
    np.add.at(welded, inverse, verts)
    welded /= np.bincount(inverse, minlength=len(uniq))[:, None]
    t = inverse[tris]
    t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])]
    m = Manifold(Mesh(vert_properties=welded.astype(np.float32), tri_verts=t.astype(np.uint32)))
    if m.is_empty():
        # Where faces meet along edges OpenCascade didn't share (e.g. a zero-area sliver left by a fillet
        # that lines up with an existing round), one side has extra points: T-junctions, so the mesh has
        # cracks. Split the triangles at those points and try again.
        t = _close_t_junctions(welded, t)
        m = Manifold(Mesh(vert_properties=welded.astype(np.float32), tri_verts=t.astype(np.uint32)))
    if m.is_empty():
        raise CodeError("the script's shape isn't a closed solid (open surfaces or self-intersections)")
    return m


def _open_edges(t: np.ndarray) -> dict:
    """Directed edges with no partner going the other way -> (triangle index, slot)."""
    edges = {}
    for i, (a, b, c) in enumerate(t):
        for k, (u, v) in enumerate(((a, b), (b, c), (c, a))):
            edges[(int(u), int(v))] = (i, k)
    return {e: where for e, where in edges.items() if (e[1], e[0]) not in edges}


def _close_t_junctions(v: np.ndarray, t: np.ndarray, tol: float = 1e-3, rounds: int = 50) -> np.ndarray:
    t = [list(map(int, x)) for x in t]
    for _ in range(rounds):
        open_ = _open_edges(np.array(t))
        if not open_:
            break
        verts = sorted({u for e in open_ for u in e})
        pts = v[verts]
        changed = False
        dead = set()
        for (a, b), (i, k) in open_.items():
            if i in dead:
                continue
            pa, pb = v[a], v[b]
            d = pb - pa
            L2 = float(d @ d)
            if L2 < 1e-12:
                continue
            s_ = (pts - pa) @ d / L2
            dist = np.linalg.norm(pts - (pa + np.outer(s_, d)), axis=1)
            inner = [(s_[j], verts[j]) for j in range(len(verts))
                     if 1e-6 < s_[j] < 1 - 1e-6 and dist[j] < tol and verts[j] not in (a, b)]
            if not inner:
                continue
            inner.sort()
            tri = t[i]
            c = tri[(k + 2) % 3]
            chain = [a] + [p for _, p in inner] + [b]
            t[i] = [chain[0], chain[1], c]
            for x, y in zip(chain[1:-1], chain[2:]):
                t.append([x, y, c])
            dead.add(i)
            changed = True
        if not changed:
            break
    return np.array(t, dtype=np.int64)
