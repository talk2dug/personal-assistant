"""Pictures of the studio design, so the brain can SEE what it built.

Jack's 2026-10-25 hexapod was "just a round plate" and the brain never knew: it edits blind, from
numbers. This draws the design from four sides (a 3/4 view, front, side, top) with a millimetre grid,
each body in its bench colour and reference ghosts see-through, into one JPEG. studio_review() hands
that picture plus the brief to Claude for an honest look ("does this do what he asked? what's wrong?").

A small numpy z-buffer rasteriser with flat shading -- no GPU, no display, ~0.2 s for a typical design.
"""
import io
import math

import numpy as np
from PIL import Image, ImageDraw, ImageFont

VIEW = 560                     # pixels per view
BG = (24, 28, 34)
GRID = (52, 60, 70)
TEXT = (210, 220, 230)
LIGHT = np.array([0.35, -0.55, 0.75])


def _rot(yaw: float, pitch: float) -> np.ndarray:
    """World (Z up) -> camera (x right, y up, z toward the viewer)."""
    cy, sy, cp, sp = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch)
    rz = np.array([[cy, -sy, 0], [sy, cy, 0], [0, 0, 1]])
    # look along +Y in world, Z up -> camera y up; then tilt down by pitch
    base = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]])
    rx = np.array([[1, 0, 0], [0, cp, -sp], [0, sp, cp]])
    return rx @ base @ rz


VIEWS = [("3/4 view", _rot(math.radians(-35), math.radians(30))),
         ("front (from his side)", _rot(0, 0)),
         ("right side", _rot(math.radians(-90), 0)),
         ("top", _rot(0, math.radians(90)))]


def _raster(tris: np.ndarray, colors: np.ndarray, alphas: np.ndarray, rot: np.ndarray, centre: np.ndarray,
            scale: float) -> np.ndarray:
    img = np.zeros((VIEW, VIEW, 3), dtype=np.float32)
    img[:] = np.array(BG, dtype=np.float32) / 255
    depth = np.full((VIEW, VIEW), -np.inf, dtype=np.float32)
    if len(tris) == 0:
        return img
    cam = (tris - centre) @ rot.T                                  # (n, 3, 3)
    n = np.cross(cam[:, 1] - cam[:, 0], cam[:, 2] - cam[:, 0])
    ln = np.linalg.norm(n, axis=1)
    ok = ln > 1e-9
    n[ok] /= ln[ok, None]
    light = LIGHT / np.linalg.norm(LIGHT)
    shade = 0.35 + 0.65 * np.abs(n @ light)
    zmin = float(cam[:, :, 2].min())                               # nearer is brighter: floors read below rims
    span = max(float(cam[:, :, 2].max()) - zmin, 1e-6)
    px = cam[:, :, 0] * scale + VIEW / 2
    py = VIEW / 2 - cam[:, :, 1] * scale
    pz = cam[:, :, 2]
    opaque = np.where(alphas >= 1.0)[0]
    clear = np.where(alphas < 1.0)[0]
    for idx_set, blend in ((opaque, False), (clear, True)):
        for i in idx_set:
            if not ok[i]:
                continue
            x0, x1 = int(max(0, math.floor(px[i].min()))), int(min(VIEW - 1, math.ceil(px[i].max())))
            y0, y1 = int(max(0, math.floor(py[i].min()))), int(min(VIEW - 1, math.ceil(py[i].max())))
            if x1 < x0 or y1 < y0:
                continue
            ax, ay, bx, by, cx, cy = px[i, 0], py[i, 0], px[i, 1], py[i, 1], px[i, 2], py[i, 2]
            den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(den) < 1e-9:
                continue
            xs, ys = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
            w0 = ((by - cy) * (xs - cx) + (cx - bx) * (ys - cy)) / den
            w1 = ((cy - ay) * (xs - cx) + (ax - cx) * (ys - cy)) / den
            w2 = 1 - w0 - w1
            inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
            if not inside.any():
                continue
            z = w0 * pz[i, 0] + w1 * pz[i, 1] + w2 * pz[i, 2]
            region = depth[y0:y1 + 1, x0:x1 + 1]
            vis = inside & (z > region)
            if not vis.any():
                continue
            fog = (0.62 + 0.38 * (z[vis] - zmin) / span)[:, None]
            c = colors[i] * shade[i] * fog
            block = img[y0:y1 + 1, x0:x1 + 1]
            if blend:
                a = alphas[i]
                block[vis] = block[vis] * (1 - a) + c * a
            else:
                region[vis] = z[vis]
                block[vis] = c
    return img


def render(items: list[tuple[np.ndarray, tuple, float]], title: str = "") -> bytes:
    """items: (triangles (n,3,3) in mm, rgb 0-1, alpha). Returns a JPEG of the four views."""
    tris = np.concatenate([t for t, _, _ in items]) if items else np.zeros((0, 3, 3))
    colors = np.concatenate([np.tile(np.array(c, dtype=np.float32), (len(t), 1)) for t, c, _ in items]) if items else np.zeros((0, 3))
    alphas = np.concatenate([np.full(len(t), a, dtype=np.float32) for t, _, a in items]) if items else np.zeros(0)
    if len(tris):
        lo, hi = tris.reshape(-1, 3).min(axis=0), tris.reshape(-1, 3).max(axis=0)
    else:
        lo, hi = np.array([-50, -50, 0.0]), np.array([50, 50, 50.0])
    centre = (lo + hi) / 2
    radius = max(float(np.linalg.norm(hi - lo)) / 2, 5.0)
    scale = (VIEW * 0.42) / radius                                 # px per mm, same in every view
    sheet = Image.new("RGB", (VIEW * 2, VIEW * 2 + 40), BG)
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("arial.ttf", 16)
    except OSError:
        font = ImageFont.load_default()
    # a grid step that gives a handful of lines
    step = next(s for s in (1, 2, 5, 10, 20, 50, 100, 200, 500) if s * scale >= 40)
    for k, (name, rot) in enumerate(VIEWS):
        img = _raster(tris, colors, alphas, rot, centre, scale)
        tile = Image.fromarray((np.clip(img, 0, 1) * 255).astype(np.uint8))
        td = ImageDraw.Draw(tile)
        if name != "3/4 view":
            for g in range(-20, 21):
                off = g * step * scale
                for p in (VIEW / 2 + off,):
                    if 0 <= p < VIEW:
                        td.line([(p, 0), (p, VIEW)], fill=GRID)
                        td.line([(0, p), (VIEW, p)], fill=GRID)
            # redraw the model over the grid
            mask = (np.abs(img - np.array(BG, dtype=np.float32) / 255).sum(axis=2) > 1e-3)
            arr = np.array(tile)
            arr[mask] = (np.clip(img, 0, 1) * 255).astype(np.uint8)[mask]
            tile = Image.fromarray(arr)
            td = ImageDraw.Draw(tile)
        td.text((10, 8), name, fill=TEXT, font=font)
        if name != "3/4 view":
            td.text((10, VIEW - 24), f"grid {step} mm", fill=TEXT, font=font)
        sheet.paste(tile, ((k % 2) * VIEW, 40 + (k // 2) * VIEW))
    size = hi - lo if len(tris) else np.zeros(3)
    draw.text((12, 10), f"{title}   overall {size[0]:.1f} x {size[1]:.1f} x {size[2]:.1f} mm (W x D x H)",
              fill=TEXT, font=font)
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=85)
    return buf.getvalue()
