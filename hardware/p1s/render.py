"""Draws model.png, the README picture, from the parts in make_box.py. Off-screen: numpy and Pillow only.

Left: the assembled box from above. Right: the box turned over and open, its floor plate lifted off.
Orthographic; the exploded view is drawn at a smaller scale than the assembled one.
"""
from pathlib import Path

import numpy as np
from PIL import Image

from make_box import LENGTH, TOP, WIDTH, box, plate

OUT = Path(__file__).with_name("model.png")

# Picture, in final pixels
WIDTH_PX = 1600
MARGIN, GUTTER = 24, 56
SUPERSAMPLE = 3
LINE_PX = 1.7

# Colours
FILAMENT = (0xF9, 0x99, 0x63)
LINE = (0x5E, 0x2C, 0x13)

# Views: (turn about vertical, height above the horizon) in degrees, and relative scale
ASSEMBLED, ASSEMBLED_SCALE = (32, 36), 1.22
EXPLODED, EXPLODED_SCALE = (16, 61), 1.0
PLATE_GAP = 5.0         # mm between plate and box when assembled
PLATE_LIFT = 595.0      # mm the plate is lifted when exploded

# Light, in view axes (right, up, towards the viewer)
LIGHT = np.array([-0.40, 0.35, 0.85]) / np.linalg.norm([-0.40, 0.35, 0.85])
AMBIENT, SKY, DIFFUSE = 0.56, 0.10, 0.42
SHADOW = 0.6            # share of the diffuse light a cast shadow removes
SHADOW_MM = 0.5         # shadow map cell

# Meshing and edges
TOLERANCE, ANGLE = 0.02, 0.1
SHARP = np.cos(np.radians(25))
STEP_MM = 1.0           # depth jump that counts as an edge


def mesh(part):
    """Per CAD face: triangle corners (n, 3, 3) and their normals, smooth within the face."""
    faces = []
    for face in part.faces():
        verts, tris = face.tessellate(TOLERANCE, ANGLE)
        verts, tris = np.array([tuple(v) for v in verts]), np.array(tris)
        cross = np.cross(verts[tris[:, 1]] - verts[tris[:, 0]], verts[tris[:, 2]] - verts[tris[:, 0]])
        normals = np.zeros_like(verts)
        for k in range(3):
            np.add.at(normals, tris[:, k], cross)
        normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
        faces.append((verts[tris], normals[tris]))
    return faces


def moved(faces, turn=np.eye(3), shift=(0, 0, 0)):
    return [(p @ turn.T + shift, n @ turn.T) for p, n in faces]


def camera(turn, height):
    """Rows: right, up, towards the viewer."""
    a, e = np.radians([turn, height])
    back = np.array([np.sin(a) * np.cos(e), -np.cos(a) * np.cos(e), np.sin(e)])
    right = np.array([np.cos(a), np.sin(a), 0.0])
    return np.array([right, np.cross(back, right), back])


def raster(faces, w, h):
    """Z-buffer of faces given in pixels (x right, y down, z towards the viewer): depth, normal, face number."""
    depth = np.full((h, w), -np.inf, np.float32)
    normal = np.zeros((h, w, 3), np.float32)
    ident = np.full((h, w), -1, np.int32)
    for number, (points, normals) in enumerate(faces):
        for p, n in zip(points, normals):
            (ax, ay), (bx, by), (cx, cy) = p[:, :2]
            area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
            if area >= -1e-9:           # faces away (y points down)
                continue
            x0, y0 = np.maximum(np.ceil(p[:, :2].min(0)), 0).astype(int)
            x1, y1 = np.minimum(np.floor(p[:, :2].max(0)) + 1, (w, h)).astype(int)
            if x0 >= x1 or y0 >= y1:
                continue
            x, y = np.arange(x0, x1), np.arange(y0, y1)[:, None]
            b = ((x - ax) * (cy - ay) - (y - ay) * (cx - ax)) / area
            c = ((bx - ax) * (y - ay) - (by - ay) * (x - ax)) / area
            a = 1 - b - c
            z = a * p[0, 2] + b * p[1, 2] + c * p[2, 2]
            view = np.s_[y0:y1, x0:x1]
            hit = (a >= -1e-6) & (b >= -1e-6) & (c >= -1e-6) & (z > depth[view])
            depth[view][hit] = z[hit]
            ident[view][hit] = number
            normal[view][hit] = a[hit, None] * n[0] + b[hit, None] * n[1] + c[hit, None] * n[2]
    normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-6)
    return depth, normal, ident


def shadow(faces, points):
    """How much of the light each point loses to the faces, 0..1, with a soft border."""
    side = np.cross([0, 1, 0], LIGHT)
    side /= np.linalg.norm(side)
    axes = np.array([side, np.cross(LIGHT, side), LIGHT])
    flip = np.array([1, -1, 1]) / SHADOW_MM
    seen = [(p @ axes.T * flip, n) for p, n in faces]
    low = np.min([p.reshape(-1, 3).min(0) for p, _ in seen], axis=0) - 4
    high = np.max([p.reshape(-1, 3).max(0) for p, _ in seen], axis=0) + 4
    w, h = np.ceil(high - low)[:2].astype(int)
    depth, _, _ = raster([(p - low, n) for p, n in seen], w, h)
    q = points @ axes.T * flip - low
    col, row = np.rint(q[:, :2]).astype(int).T
    lost = np.zeros(len(q), np.float32)
    for dx in range(-2, 3):
        for dy in range(-2, 3):
            lost += depth[np.clip(row + dy, 0, h - 1), np.clip(col + dx, 0, w - 1)] > q[:, 2] + 1.5 / SHADOW_MM
    return lost / 25


def edges(depth, normal, ident, scale):
    """Pixels on a silhouette or a sharp edge: neighbours on different faces that bend or jump in depth."""
    found = np.zeros(ident.shape, bool)
    for axis, sign in ((1, 1), (0, -1)):
        a = tuple(slice(None, -1) if k == axis else slice(None) for k in (0, 1))
        b = tuple(slice(1, None) if k == axis else slice(None) for k in (0, 1))
        differ = ident[a] != ident[b]
        empty = differ & ((ident[a] < 0) | (ident[b] < 0))
        i = np.nonzero(differ & ~empty)
        na, nb = normal[a][i], normal[b][i]
        jump = depth[b][i] - depth[a][i]
        part = 0 if axis == 1 else 1
        slopes = [-sign * n[:, part] / np.maximum(n[:, 2], 0.05) for n in (na, nb)]
        gap = np.minimum(abs(jump - slopes[0]), abs(jump - slopes[1]))
        line = empty
        line[i] = ((na * nb).sum(1) < SHARP) | (gap > STEP_MM * scale)
        found[a] |= line
        found[b] |= line
    return found


def thicken(mask, radius):
    out = mask.copy()
    r = int(np.ceil(radius))
    h, w = mask.shape
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if 0 < dx * dx + dy * dy <= radius * radius:
                out[max(dy, 0):h + min(dy, 0), max(dx, 0):w + min(dx, 0)] |= \
                    mask[max(-dy, 0):h + min(-dy, 0), max(-dx, 0):w + min(-dx, 0)]
    return out


def view_size(parts, axes):
    points = np.concatenate([p.reshape(-1, 3) for part in parts for p, _ in part]) @ axes.T
    return points.min(0), points.max(0)


def draw(parts, axes, low, scale, w, h):
    """One view as premultiplied RGBA. Shadows fall only within each entry of parts."""
    pad = MARGIN * SUPERSAMPLE / 2
    flip = np.array([1, -1, 1])
    parts = [moved(part, axes) for part in parts]
    offset = np.array([pad - low[0] * scale, h - pad + low[1] * scale, 0])
    faces = [f for part in parts for f in part]
    depth, normal, ident = raster([(p * flip * scale + offset, n) for p, n in faces], w, h)

    solid = ident >= 0
    row, col = np.nonzero(solid)
    points = (np.stack([col, row, depth[solid]], axis=1) - offset) / scale * flip
    n = normal[solid]
    lost = np.zeros(len(n), np.float32)
    first = 0
    for part in parts:
        mine = (ident[solid] >= first) & (ident[solid] < first + len(part))
        lost[mine] = shadow(part, points[mine] + n[mine])    # 1 mm off the surface, so it does not shade itself
        first += len(part)
    light = AMBIENT + SKY * (n[:, 1] + 1) / 2 + DIFFUSE * np.maximum(n @ LIGHT, 0) * (1 - SHADOW * lost)

    image = np.zeros((h, w, 4), np.float32)
    image[solid, :3] = np.minimum(np.array(FILAMENT) * light[:, None], 255)
    image[solid, 3] = 255
    image[thicken(edges(depth, normal, ident, scale), LINE_PX * SUPERSAMPLE / 2 - 0.5)] = (*LINE, 255)
    return image


def main():
    lid, base = mesh(box()), mesh(plate())
    over = np.diag([1.0, -1.0, -1.0])       # turned over about the long axis
    views = [
        ([moved(base, shift=(0, 0, -PLATE_GAP)) + lid], camera(*ASSEMBLED), ASSEMBLED_SCALE),
        ([moved(lid, over, (0, WIDTH, TOP)), moved(base, over, (0, WIDTH, PLATE_LIFT))],
         camera(*EXPLODED), EXPLODED_SCALE),
    ]
    bounds = [view_size(parts, axes) for parts, axes, _ in views]
    spans = [(high - low)[:2] * k for (low, high), (_, _, k) in zip(bounds, views)]
    s = SUPERSAMPLE
    unit = (WIDTH_PX - 2 * MARGIN - GUTTER) / sum(span[0] for span in spans)
    height = int(np.ceil(max(span[1] for span in spans) * unit)) + 2 * MARGIN
    canvas = np.zeros((height * s, WIDTH_PX * s, 4), np.float32)
    left = MARGIN // 2
    for (parts, axes, k), (low, _), span in zip(views, bounds, spans):
        w, h = (np.ceil(span * unit).astype(int) + MARGIN)
        image = draw(parts, axes, low, k * unit * s, w * s, h * s)
        top = (height - h) // 2
        canvas[top * s:(top + h) * s, left * s:(left + w) * s] = image[:, :WIDTH_PX * s - left * s]
        left += w + GUTTER - MARGIN
    small = canvas.reshape(height, s, WIDTH_PX, s, 4).mean(axis=(1, 3))
    small[..., :3] *= 255 / np.maximum(small[..., 3:], 1e-6)
    Image.fromarray(np.rint(np.clip(small, 0, 255)).astype(np.uint8), "RGBA").save(OUT, optimize=True)
    print(f"{OUT.name}: {WIDTH_PX} x {height}, {OUT.stat().st_size} bytes")


if __name__ == "__main__":
    main()
