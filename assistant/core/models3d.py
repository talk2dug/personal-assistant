"""3D models Jarvis makes, for the headset's model viewer (ModelView.cs) and for printing.

Jack, 2026-10-11: "write the document view and the 3d designer and viewer". The designer writes
OpenSCAD -- precise, parametric, in millimetres: brackets, enclosures, mounts, Multiboard parts --
which this PC renders (OpenSCAD with the Manifold backend; a simple part takes a fraction of a
second) to an STL for the printer and a GLB for the headset. Every design keeps its code, so "make
it 5 mm thicker" edits the last version instead of starting over.

Library: <generated_media_path>/3d-models/<id>.{scad,stl,glb,json} (generated/models already holds
the vision ML models).

OpenSCAD can read files (import, include, use, surface); designs written by the brain may not --
the code is checked before it runs.
"""
import json
import logging
import re
import struct
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

OPENSCAD_DEFAULT = r"C:\Tools\OpenSCAD-2026.10.05-x86-64\openscad.exe"
RENDER_TIMEOUT = 180
_FILE_ACCESS = re.compile(r"\b(?:import|include|use|surface)\s*[(<]", re.I)


class DesignError(ValueError):
    """Why a design didn't render -- fed back to the brain so it can fix the code."""


def library(cfg) -> Path:
    root = Path(getattr(cfg, "generated_media_path", None) or "generated") / "3d-models"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _openscad(cfg) -> str:
    path = getattr(cfg, "openscad_path", None) or OPENSCAD_DEFAULT
    if not Path(path).is_file():
        found = sorted(Path(r"C:\Tools").glob("OpenSCAD*/openscad.exe"))
        if not found:
            raise DesignError("OpenSCAD isn't installed on Jarvis's PC")
        path = str(found[-1])
    return path


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "design").lower()).strip("-")[:40] or "design"


# --- STL -> GLB ---------------------------------------------------------------------------------

def read_stl(data: bytes) -> np.ndarray:
    """Triangles as an (n, 3, 3) float array, from binary or ASCII STL. (Plenty of binary STLs start
    their header with "solid" too; a binary one's length is exactly 84 + 50 per triangle.)"""
    binary = len(data) >= 84 and 84 + struct.unpack_from("<I", data, 80)[0] * 50 == len(data)
    if not binary and data[:5].lower() == b"solid":
        nums = re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data)
        if nums:
            return np.array(nums, dtype=np.float32)[:len(nums) // 3 * 3].reshape(-1, 3, 3)
    count = min(struct.unpack_from("<I", data, 80)[0], (len(data) - 84) // 50)
    rec = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    return np.frombuffer(data, dtype=rec, count=count, offset=84)["v"].astype(np.float32)


# The Meta SDK's loader (ModelView.cs) builds each glTF mesh as one Unity mesh with 16-bit indices
# (it never asks for 32-bit), so a mesh over 65,535 vertices breaks. Flat shading gives every corner
# its own vertex: at most 21,845 triangles per mesh, and bigger models become several meshes.
CHUNK_TRIANGLES = 65535 // 3
# What the headset shows comfortably; a bigger model's preview is simplified (the file isn't).
PREVIEW_TRIANGLES = 200_000


def triangles_to_glb(tris: np.ndarray, color=(0.62, 0.66, 0.72), scale: float = 0.001) -> bytes:
    """A flat-shaded GLB: OpenSCAD's Z-up millimetres -> glTF's Y-up metres (a rotation, so the
    winding -- which side is outside -- is kept). Indexed, though every corner is its own vertex:
    the Meta loader reads the index buffer unconditionally, and without one it takes the positions
    as indices and draws garbage. Split into meshes of CHUNK_TRIANGLES."""
    v = tris.reshape(-1, 3) * scale
    v = np.stack([v[:, 0], v[:, 2], -v[:, 1]], axis=1).astype(np.float32)
    t = v.reshape(-1, 3, 3)
    normals = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.where(lengths > 0, normals / np.maximum(lengths, 1e-12), [0, 1, 0]).astype(np.float32)
    normals = np.repeat(normals, 3, axis=0)
    gltf = {
        "asset": {"version": "2.0", "generator": "Jarvis models3d"},
        "scene": 0, "scenes": [{"nodes": []}], "nodes": [], "meshes": [], "bufferViews": [], "accessors": [],
        "materials": [{"pbrMetallicRoughness": {"baseColorFactor": [*color, 1.0], "metallicFactor": 0.1,
                                                "roughnessFactor": 0.6}, "doubleSided": False}],
    }
    binary = bytearray()

    def view(data: bytes, target: int) -> int:
        gltf["bufferViews"].append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(data), "target": target})
        binary.extend(data)
        binary.extend(b"\0" * (-len(binary) % 4))
        return len(gltf["bufferViews"]) - 1

    for start in range(0, max(len(t), 1), CHUNK_TRIANGLES):
        cv = v[start * 3:(start + CHUNK_TRIANGLES) * 3]
        cn = normals[start * 3:(start + CHUNK_TRIANGLES) * 3]
        if len(cv) == 0:
            break
        a = len(gltf["accessors"])
        gltf["accessors"] += [
            {"bufferView": view(cv.tobytes(), 34962), "componentType": 5126, "count": len(cv), "type": "VEC3",
             "min": cv.min(axis=0).tolist(), "max": cv.max(axis=0).tolist()},
            {"bufferView": view(cn.tobytes(), 34962), "componentType": 5126, "count": len(cn), "type": "VEC3"},
            {"bufferView": view(np.arange(len(cv), dtype="<u2").tobytes(), 34963), "componentType": 5123,
             "count": len(cv), "type": "SCALAR"},
        ]
        gltf["meshes"].append({"primitives": [{"attributes": {"POSITION": a, "NORMAL": a + 1}, "indices": a + 2,
                                               "material": 0}]})
        gltf["nodes"].append({"mesh": len(gltf["meshes"]) - 1, "name": f"part{len(gltf['nodes'])}"})
        gltf["scenes"][0]["nodes"].append(len(gltf["nodes"]) - 1)
    gltf["buffers"] = [{"byteLength": len(binary)}]
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    binary = bytes(binary)
    total = 12 + 8 + len(js) + 8 + len(binary)
    return (struct.pack("<4sII", b"glTF", 2, total) + struct.pack("<I4s", len(js), b"JSON") + js
            + struct.pack("<I4s", len(binary), b"BIN\0") + binary)


def simplify(tris: np.ndarray, target: int = PREVIEW_TRIANGLES) -> tuple[np.ndarray, bool]:
    """Fewer triangles for a preview, by vertex clustering: corners in the same grid cell merge,
    triangles that collapse are dropped. Crude next to real decimation, but fast (numpy only) and
    fine for looking at a model; returns (triangles, simplified?)."""
    if len(tris) <= target:
        return tris, False
    pts = tris.reshape(-1, 3).astype(np.float64)
    lo = pts.min(axis=0)
    span = max(float((pts.max(axis=0) - lo).max()), 1e-9)
    n = max(16, int(np.sqrt(target) * 3))
    best = None
    for _ in range(8):
        cells = np.minimum(np.floor((pts - lo) / (span / n)).astype(np.int64), n)
        keys = (cells[:, 0] * (n + 1) + cells[:, 1]) * (n + 1) + cells[:, 2]
        _, inverse = np.unique(keys, return_inverse=True)
        inverse = inverse.ravel()
        t = inverse.reshape(-1, 3)
        t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])]
        _, first = np.unique(np.sort(t, axis=1), axis=0, return_index=True)
        t = t[np.sort(first)]
        best = (t, inverse)
        if len(t) <= target or n <= 16:
            break
        # Surface triangles scale with the square of the grid's resolution.
        n = max(16, int(n * np.sqrt(target / len(t)) * 0.95))
    t, inverse = best
    count = np.bincount(inverse)
    centres = np.stack([np.bincount(inverse, weights=pts[:, k]) / count for k in range(3)], axis=1)
    return centres[t].astype(np.float32), True


# --- designs ------------------------------------------------------------------------------------

def design(cfg, name: str, scad: str, color=None, based_on: str | None = None) -> dict:
    """Render OpenSCAD code into the library. Raises DesignError with OpenSCAD's own message."""
    if not scad or not scad.strip():
        raise DesignError("the design has no code")
    if _FILE_ACCESS.search(scad):
        raise DesignError("designs can't read files (import/include/use/surface) -- build the shape from primitives")
    with tempfile.TemporaryDirectory(prefix="jarvis-cad-") as tmp:
        src, out = Path(tmp) / "design.scad", Path(tmp) / "design.stl"
        src.write_text(scad, encoding="utf-8")
        started = time.monotonic()
        try:
            run = subprocess.run([_openscad(cfg), "--export-format", "binstl", "-o", str(out), str(src)],
                                 capture_output=True, text=True, timeout=RENDER_TIMEOUT,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise DesignError(f"it took over {RENDER_TIMEOUT} s to render -- simplify it (fewer $fn, fewer booleans)") from None
        messages = [l.strip() for l in (run.stderr or "").splitlines() if l.strip()]
        problems = [re.sub(r"in file \S+design\.scad,", "in the design,", m)
                    for m in messages if m.startswith(("ERROR", "WARNING", "TRACE"))]
        if run.returncode != 0 or not out.exists() or out.stat().st_size < 100:
            raise DesignError("OpenSCAD: " + ("; ".join(problems[:6]) or "produced no solid (is there any 3D geometry?)"))
        stl = out.read_bytes()
    tris = read_stl(stl)
    if len(tris) == 0:
        raise DesignError("OpenSCAD produced an empty model")
    lo, hi = tris.reshape(-1, 3).min(axis=0), tris.reshape(-1, 3).max(axis=0)
    model_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{_slug(name)}"
    root = library(cfg)
    (root / f"{model_id}.scad").write_text(scad, encoding="utf-8")
    (root / f"{model_id}.stl").write_bytes(stl)
    rgb = [float(c) for c in color][:3] if color and len(color) >= 3 else [0.62, 0.66, 0.72]
    (root / f"{model_id}.glb").write_bytes(triangles_to_glb(simplify(tris)[0], tuple(rgb)))   # the STL stays exact
    meta = {"id": model_id, "name": name or "Design", "kind": "design", "created": datetime.now(timezone.utc).isoformat(),
            "size_mm": [round(float(x), 2) for x in (hi - lo)], "triangles": int(len(tris)), "color": rgb,
            "warnings": [p for p in problems if p.startswith("WARNING")][:5], "based_on": based_on,
            "seconds": round(time.monotonic() - started, 2)}
    (root / f"{model_id}.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    logger.info("3d design %s: %d triangles, %.2fs", model_id, len(tris), meta["seconds"])
    return {**meta, "stl_path": str(root / f"{model_id}.stl")}


def models(cfg, limit: int = 30) -> list[dict]:
    out = []
    for meta in sorted(library(cfg).glob("*.json"), reverse=True)[:limit]:
        try:
            out.append(json.loads(meta.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return out


def get(cfg, model_id: str | None = None) -> dict | None:
    """One model's metadata (the newest without an id), with its OpenSCAD code if it's a design."""
    if not model_id:
        latest = models(cfg, 1)
        if not latest:
            return None
        model_id = latest[0]["id"]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", model_id or ""):
        return None
    root = library(cfg)
    meta_path = root / f"{model_id}.json"
    if not meta_path.exists():
        return None
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    scad = root / f"{model_id}.scad"
    if scad.exists():
        meta["scad"] = scad.read_text(encoding="utf-8")
    meta["stl_path"] = str(root / f"{model_id}.stl")
    return meta


def glb_path(cfg, model_id: str) -> Path | None:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", model_id or ""):
        return None
    path = library(cfg) / f"{model_id}.glb"
    return path if path.exists() else None
