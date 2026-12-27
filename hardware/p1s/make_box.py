"""P1S Project Box: a screw-on floor plate and a box, written as one STEP assembly (mm).

Modelled Z-up in footprint coordinates, then placed on the P1S bed position and turned Y-up.
"""
from math import hypot
from pathlib import Path

from build123d import (
    Align, Axis, Box, Compound, Cone, Cylinder, Keep, Plane, Pos, RectangleRounded, export_step, extrude,
    import_step, split,
)

OUT = Path(__file__).with_name("p1s-box.step")

# Footprint
LENGTH, WIDTH = 255.0, 227.0
CORNER_R = 12.0

# Heights
PLATE_T = 2.0
BOX_H = 76.2            # 3 in
WALL = 3.0
TOP_T = 3.0

# M3 screws
SCREW_INSET = 8.0       # screw centre to outer faces
CLEAR_D = 3.4           # hole in the plate
SINK_D = 6.4            # countersink at the plate's bottom face
SINK_DEPTH = 1.5        # 90 degree countersink: (SINK_D - CLEAR_D) / 2
PILOT_D = 2.6           # hole in the boss; an M3 screw cuts its own thread
PILOT_DEPTH = 16.0
BOSS_R = 4.0
BOSS_LEN = 20.0         # full-section length, before the 45 degree taper into the wall

# Holes in the box top
TOP_HOLE_D = 6.35       # 1/4 in
TOP_PITCH = 63.5        # 2.5 in
TOP_COLS, TOP_ROWS = 4, 3

# Placement in the target CAD program
SHIFT = (0.5, 28.5, 0.0)
TURN_X = -90.0          # design Z becomes Y

RIM = PLATE_T                   # z where the box meets the plate
TOP = PLATE_T + BOX_H
CEILING = TOP - TOP_T
UP = (Align.CENTER, Align.CENTER, Align.MIN)
CORNER = (Align.MIN, Align.MIN, Align.MIN)


def screws():
    """(u, v, su, sv): screw centre, and the inward direction's sign along each axis."""
    us = [(SCREW_INSET, 1), (LENGTH / 2, 0), (LENGTH - SCREW_INSET, -1)]
    vs = [(SCREW_INSET, 1), (WIDTH / 2, 0), (WIDTH - SCREW_INSET, -1)]
    return [(u, v, su, sv) for u, su in us for v, sv in vs if su or sv]


def outline(z0, z1, inset=0.0):
    """The rounded footprint, offset inward by inset, from z0 to z1."""
    face = RectangleRounded(LENGTH - 2 * inset, WIDTH - 2 * inset, CORNER_R - inset)
    return Pos(LENGTH / 2, WIDTH / 2, z0) * extrude(face, z1 - z0)


def hole(u, v, z0, z1, d):
    return Pos(u, v, z0) * Cylinder(d / 2, z1 - z0, align=UP)


def block(u0, u1, v0, v1, z0, z1):
    return Pos(min(u0, u1), min(v0, v1), z0) * Box(abs(u1 - u0), abs(v1 - v0), z1 - z0, align=CORNER)


def plate():
    part = outline(0, PLATE_T)
    for u, v, *_ in screws():
        part -= hole(u, v, 0, PLATE_T, CLEAR_D)
        part -= Pos(u, v, 0) * Cone(SINK_D / 2, CLEAR_D / 2, SINK_DEPTH, align=UP)
    return part


def boss(u, v, su, sv):
    """Screw post joined to the wall, tapering back into it at 45 degrees above BOSS_LEN."""
    r, z1 = BOSS_R, CEILING
    wall_u, wall_v = u - su * SCREW_INSET, v - sv * SCREW_INSET     # outer faces behind the boss
    post = hole(u, v, RIM, z1, 2 * r)
    if su and sv:
        post += block(wall_u, u + su * r, wall_v, v, RIM, z1)
        post += block(wall_u, u, wall_v, v + sv * r, RIM, z1)
    elif su:
        post += block(wall_u, u, v - r, v + r, RIM, z1)
    else:
        post += block(u - r, u + r, wall_v, v, RIM, z1)
    n = hypot(su, sv)
    nu, nv = su / n, sv / n
    taper = Plane(origin=(u + nu * r, v + nv * r, RIM + BOSS_LEN), z_dir=(nu, nv, 1))
    return split(post, bisect_by=taper, keep=Keep.BOTTOM) & outline(RIM, z1)


def box():
    part = outline(RIM, TOP) - outline(RIM, CEILING, WALL)
    for s in screws():
        part += boss(*s)
    for u, v, *_ in screws():
        part -= hole(u, v, RIM, RIM + PILOT_DEPTH, PILOT_D)
    for i in range(TOP_COLS):
        for j in range(TOP_ROWS):
            u = LENGTH / 2 + (i - (TOP_COLS - 1) / 2) * TOP_PITCH
            v = WIDTH / 2 + (j - (TOP_ROWS - 1) / 2) * TOP_PITCH
            part -= hole(u, v, CEILING, TOP, TOP_HOLE_D)
    return part


def place(part, label):
    (solid,) = part.solids()        # each part must be exactly one solid
    solid = solid.translate(SHIFT).rotate(Axis.X, TURN_X)
    solid.label = label
    return solid


def report(name, s):
    b = s.bounding_box()
    print(f"{name}: X {b.min.X:.4f}..{b.max.X:.4f}  Y {b.min.Y:.4f}..{b.max.Y:.4f}  Z {b.min.Z:.4f}..{b.max.Z:.4f}"
          f"  volume {s.volume:.3f} mm3  is_valid {s.is_valid}")


def main():
    parts = [place(plate(), "Floor Plate"), place(box(), "Box")]
    for p in parts:
        report(p.label, p)
    common = parts[0].intersect(parts[1])
    print(f"overlap volume {sum(s.volume for s in common.solids()) if common else 0.0:.6f} mm3")

    export_step(Compound(label="P1S Project Box", children=parts), OUT)
    again = import_step(OUT)
    print(f"re-imported '{again.label}': children {[c.label for c in again.children]}, {len(again.solids())} solids")
    for i, s in enumerate(again.solids(), 1):
        report(f"  solid {i}", s)


if __name__ == "__main__":
    main()
