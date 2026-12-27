"""Independent conformity check of p1s-box.step ("P1S Project Box": Floor Plate + Box).

Depends only on the exported STEP file next to this script and on the numbers of the
design spec (repeated below).  It never imports the generator script.

Run:  .venv\\Scripts\\python.exe -B check_assembly.py [path-to-step]
Prints one PASS/FAIL line per check with the measured value; exit code 1 if any FAIL.
Headless: no viewer, no temporary files.
"""
import math
import os
import random
import sys
import time
import warnings

warnings.filterwarnings("ignore")

from build123d import (  # noqa: E402
    Axis, Box, Circle, Cone, Cylinder, GeomType, Location, Plane, Pos, Rectangle,
    RectangleRounded, Align, extrude, import_step,
)
from nanocct.BRepAdaptor import BRepAdaptor_Surface  # noqa: E402
from nanocct.BRepCheck import BRepCheck_Analyzer  # noqa: E402
from nanocct.IntCurvesFace import IntCurvesFace_ShapeIntersector  # noqa: E402
from nanocct.gp import gp_Dir, gp_Lin, gp_Pnt  # noqa: E402

T0 = time.time()
STEP = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "p1s-box.step")

# ----------------------------------------------------------------------------- spec
W, H, R_OUT = 255.0, 227.0, 12.0          # footprint and outer corner radius
PLATE_T = 2.0
BOX_Z0, BOX_Z1 = 2.0, 78.2                # box 76.2 tall
WALL, SLAB = 3.0, 3.0
CAV_Z1 = BOX_Z1 - SLAB                    # 75.2
S = math.sqrt(0.5)
SCREWS = [  # (name, (u, v), n)
    ("corner(8,8)", (8.0, 8.0), (+S, +S)),
    ("corner(247,8)", (247.0, 8.0), (-S, +S)),
    ("corner(247,219)", (247.0, 219.0), (-S, -S)),
    ("corner(8,219)", (8.0, 219.0), (+S, -S)),
    ("mid(127.5,8)", (127.5, 8.0), (0.0, +1.0)),
    ("mid(127.5,219)", (127.5, 219.0), (0.0, -1.0)),
    ("mid(8,113.5)", (8.0, 113.5), (+1.0, 0.0)),
    ("mid(247,113.5)", (247.0, 113.5), (-1.0, 0.0)),
]
HOLE_D, CSK_D, CSK_Z = 3.4, 6.4, 1.5      # plate through hole, countersink
BOSS_R, BOSS_FULL_Z = 4.0, 22.0           # boss disc radius, end of full section
PILOT_D, PILOT_Z1 = 2.6, 18.0
TOP_D, PITCH = 6.35, 63.5
TOP_U = [32.25, 95.75, 159.25, 222.75]
TOP_V = [50.0, 113.5, 177.0]
OFFSET = (0.5, 28.5, 0.0)                 # placement translate, then rotate X -90
MIN_WALL = 1.2                            # flag anything thinner around a pilot hole

# tolerances
TOL_POS = 0.01      # axis positions / coaxiality
TOL_DIM = 0.005     # radii, lengths, bounding boxes
TOL_ANG = 0.01      # degrees
TOL_AREA = 0.01     # mm^2 on section areas (~3250 mm^2)
TOL_VOL = 0.05      # mm^3 on boolean differences / interpenetration

# -------------------------------------------------------------------------- reporting
FAILS = []


def chk(name, ok, measured):
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {measured}")
    if not ok:
        FAILS.append(name)
    return ok


def info(name, measured):
    print(f"INFO  {name}: {measured}")


def near(a, b, tol):
    return abs(a - b) <= tol


# -------------------------------------------------------------- frame conversion
def D(v):
    """world point -> design (u, v, z)"""
    return (v.X - OFFSET[0], -v.Z - OFFSET[1], v.Y)


def Wp(u, v, z):
    """design point -> world tuple"""
    return (u + OFFSET[0], z, -(v + OFFSET[1]))


def Wd(du, dv, dz):
    """design direction -> world tuple"""
    return (du, dz, -dv)


def Dd(vec):
    """world direction -> design (du, dv, dz)"""
    return (vec.X, -vec.Z, vec.Y)


def zrange(shape):
    bb = shape.bounding_box()
    return bb.min.Y, bb.max.Y


def surf_cyl(face):
    c = BRepAdaptor_Surface(face.wrapped).Cylinder()
    loc, d = c.Location(), c.Axis().Direction()
    return (loc.X() - OFFSET[0], -loc.Z() - OFFSET[1]), (d.X(), -d.Z(), d.Y()), c.Radius()


def surf_cone(face):
    c = BRepAdaptor_Surface(face.wrapped).Cone()
    loc, d = c.Location(), c.Axis().Direction()
    return (loc.X() - OFFSET[0], -loc.Z() - OFFSET[1]), (d.X(), -d.Z(), d.Y()), abs(c.SemiAngle())


def nearest_screw(uv):
    best = min(range(len(SCREWS)), key=lambda i: math.dist(uv, SCREWS[i][1]))
    return best, math.dist(uv, SCREWS[best][1])


class Caster:
    """Ray caster on one solid (design-frame inputs)."""

    def __init__(self, solid):
        self.i = IntCurvesFace_ShapeIntersector()
        self.i.Load(solid.wrapped, 1e-7)

    def hits(self, p, d, tmax=500.0):
        n = math.sqrt(sum(x * x for x in d))
        d = tuple(x / n for x in d)
        self.i.Perform(gp_Lin(gp_Pnt(*Wp(*p)), gp_Dir(*Wd(*d))), 0.0, tmax)
        ts = sorted(self.i.WParameter(k) for k in range(1, self.i.NbPnt() + 1))
        out = []
        for t in ts:
            if not out or t - out[-1] > 1e-6:
                out.append(t)
        return out


def inside(solid, u, v, z):
    return solid.is_inside(Wp(u, v, z), 1e-6)


# ------------------------------------------------------- analytic spec predicates
def in_outline(u, v, inset):
    if not (inset <= u <= W - inset and inset <= v <= H - inset):
        return False
    cu = min(max(u, R_OUT), W - R_OUT)
    cv = min(max(v, R_OUT), H - R_OUT)
    return math.hypot(u - cu, v - cv) <= R_OUT - inset


def in_planform(i, u, v):
    _, c, n = SCREWS[i]
    if math.hypot(u - c[0], v - c[1]) <= BOSS_R:
        return True
    if abs(n[0]) > 0.1 and abs(n[1]) > 0.1:      # corner: distances from the two faces
        au = u if n[0] > 0 else W - u
        av = v if n[1] > 0 else H - v
        return (0 <= au <= 12 and 0 <= av <= 8) or (0 <= au <= 8 and 0 <= av <= 12)
    du, dv = u - c[0], v - c[1]
    along = du * n[0] + dv * n[1]                # towards interior
    across = -du * n[1] + dv * n[0]
    return abs(across) <= 4 and -8 <= along <= 0


def box_spec(u, v, z):
    if not (BOX_Z0 <= z <= BOX_Z1) or not in_outline(u, v, 0):
        return False
    if z >= CAV_Z1:
        return all(math.hypot(u - a, v - b) > TOP_D / 2 for a in TOP_U for b in TOP_V)
    solid = not in_outline(u, v, WALL)
    if not solid:
        for i, (_, c, n) in enumerate(SCREWS):
            pin = (c[0] + BOSS_R * n[0], c[1] + BOSS_R * n[1])
            if in_planform(i, u, v) and z + (u - pin[0]) * n[0] + (v - pin[1]) * n[1] <= BOSS_FULL_Z:
                solid = True
                break
    if solid and z <= PILOT_Z1:
        for _, c, _n in SCREWS:
            if math.hypot(u - c[0], v - c[1]) < PILOT_D / 2:
                return False
    return solid


def plate_spec(u, v, z):
    if not (0 <= z <= PLATE_T) or not in_outline(u, v, 0):
        return False
    for _, c, _n in SCREWS:
        r = math.hypot(u - c[0], v - c[1])
        rr = HOLE_D / 2 if z >= CSK_Z else CSK_D / 2 - z   # 90 deg cone: r shrinks 1:1
        if r < rr:
            return False
    return True


def sample_compare(solid, spec, boxes, per_box, seed, delta=0.02):
    """Classify deterministic pseudo-random points; skip those within ~delta of a spec boundary."""
    rnd = random.Random(seed)
    tested = bad = 0
    first = None
    for (u0, u1, v0, v1, z0, z1) in boxes:
        for _ in range(per_box):
            u, v, z = rnd.uniform(u0, u1), rnd.uniform(v0, v1), rnd.uniform(z0, z1)
            s = spec(u, v, z)
            if any(spec(u + a, v + b, z + c) != s for a, b, c in (
                    (delta, 0, 0), (-delta, 0, 0), (0, delta, 0), (0, -delta, 0),
                    (0, 0, delta), (0, 0, -delta), (delta, delta, delta), (-delta, -delta, -delta),
                    (delta, -delta, 0), (-delta, delta, 0))):
                continue
            tested += 1
            if inside(solid, u, v, z) != s:
                bad += 1
                first = first or (round(u, 3), round(v, 3), round(z, 3), "spec says " + ("solid" if s else "void"))
    return tested, bad, first


# ------------------------------------------------------------ reference from the spec
def build_reference():
    outline = Pos(W / 2, H / 2) * RectangleRounded(W, H, R_OUT)
    al = (Align.CENTER, Align.CENTER, Align.MIN)
    plate = extrude(outline, PLATE_T)
    for _, c, _n in SCREWS:
        plate -= Pos(c[0], c[1], 0) * Cylinder(HOLE_D / 2, PLATE_T, align=al)
        plate -= Pos(c[0], c[1], 0) * Cone(CSK_D / 2, HOLE_D / 2, CSK_Z, align=al)
    outer = Pos(0, 0, BOX_Z0) * extrude(outline, BOX_Z1 - BOX_Z0)
    cav = Pos(0, 0, BOX_Z0) * extrude(
        Pos(W / 2, H / 2) * RectangleRounded(W - 2 * WALL, H - 2 * WALL, R_OUT - WALL), CAV_Z1 - BOX_Z0)
    box = outer - cav
    for _, c, n in SCREWS:
        sk = Pos(c[0], c[1]) * Circle(BOSS_R)
        if abs(n[0]) > 0.1 and abs(n[1]) > 0.1:
            su, sv = (1 if n[0] > 0 else -1), (1 if n[1] > 0 else -1)
            u0, v0 = c[0] - 8 * su, c[1] - 8 * sv
            sk += Pos(u0 + 6 * su, v0 + 4 * sv) * Rectangle(12, 8)
            sk += Pos(u0 + 4 * su, v0 + 6 * sv) * Rectangle(8, 12)
        else:
            sk += Pos(c[0] - 4 * n[0], c[1] - 4 * n[1]) * Rectangle(8, 8)
        boss = (Pos(0, 0, BOX_Z0) * extrude(sk, 45)) & outer
        pin = (c[0] + BOSS_R * n[0], c[1] + BOSS_R * n[1], BOSS_FULL_Z)
        cutter = Plane(origin=pin, z_dir=(n[0], n[1], 1)) * Box(120, 120, 80, align=al)
        box += boss - cutter
    for _, c, _n in SCREWS:
        box -= Pos(c[0], c[1], BOX_Z0) * Cylinder(PILOT_D / 2, PILOT_Z1 - BOX_Z0, align=al)
    for a in TOP_U:
        for b in TOP_V:
            box -= Pos(a, b, CAV_Z1 - 1) * Cylinder(TOP_D / 2, SLAB + 2, align=al)

    def place(s):
        return s.moved(Location(OFFSET)).rotate(Axis.X, -90)
    return place(plate), place(box)


def vol(x):
    if x is None:
        return 0.0
    try:
        return sum(s.volume for s in x.solids())
    except AttributeError:
        return sum(s.volume for item in x for s in item.solids())


def xor_volume(a, b):
    return vol(a - b) + vol(b - a)


# ================================================================================ run
def main():
    asm = import_step(STEP)

    # ---------------------------------------------------------------- 1 structure
    kids = list(asm.children)
    labels = [k.label for k in kids]
    chk("assembly label", asm.label == "P1S Project Box", repr(asm.label))
    chk("children labels", sorted(labels) == ["Box", "Floor Plate"], labels)
    if sorted(labels) != ["Box", "Floor Plate"]:
        print("cannot continue without the two named parts")
        return
    plate = next(k for k in kids if k.label == "Floor Plate")
    box = next(k for k in kids if k.label == "Box")
    chk("separate solids (1 solid + 1 shell each, 2 in file)",
        len(plate.solids()) == 1 and len(box.solids()) == 1 and len(asm.solids()) == 2
        and len(plate.shells()) == 1 and len(box.shells()) == 1,
        f"plate {len(plate.solids())} solid/{len(plate.shells())} shell, box {len(box.solids())} solid/"
        f"{len(box.shells())} shell, file {len(asm.solids())} solids")
    v_ok = BRepCheck_Analyzer(plate.wrapped).IsValid() and BRepCheck_Analyzer(box.wrapped).IsValid()
    chk("BRepCheck valid, manifold", v_ok and plate.is_manifold and box.is_manifold,
        f"plate valid={BRepCheck_Analyzer(plate.wrapped).IsValid()} box valid={BRepCheck_Analyzer(box.wrapped).IsValid()}")
    me = min(e.length for e in list(plate.edges()) + list(box.edges()))
    mf = min(f.area for f in list(plate.faces()) + list(box.faces()))
    chk("no sliver faces/edges (min edge >= 0.3, min face >= 1)", me >= 0.3 and mf >= 1.0,
        f"min edge {me:.4f} mm, min face {mf:.4f} mm2; faces plate {len(plate.faces())}, box {len(box.faces())}")

    # ---------------------------------------------------------------- 2 placement
    def bbtxt(s):
        b = s.bounding_box()
        return (f"X {b.min.X:.4f}..{b.max.X:.4f} Y {b.min.Y:.4f}..{b.max.Y:.4f} Z {b.min.Z:.4f}..{b.max.Z:.4f}")

    def bbok(s, exp):
        b = s.bounding_box()
        got = (b.min.X, b.max.X, b.min.Y, b.max.Y, b.min.Z, b.max.Z)
        return all(near(g, e, TOL_DIM) for g, e in zip(got, exp))
    chk("plate bounding box", bbok(plate, (0.5, 255.5, 0, 2, -255.5, -28.5)), bbtxt(plate))
    chk("box bounding box", bbok(box, (0.5, 255.5, 2, 78.2, -255.5, -28.5)), bbtxt(box))
    info("volumes", f"plate {plate.volume:.3f} mm3, box {box.volume:.3f} mm3")

    # ---------------------------------------------------------------- 3 plate holes
    p_cyl, p_cone, p_other = {}, {}, []
    for f in plate.faces():
        if f.geom_type == GeomType.CYLINDER:
            uv, d, r = surf_cyl(f)
            if abs(abs(d[2]) - 1) > 1e-9:
                p_other.append(("cyl not vertical", uv, r))
                continue
            i, dist = nearest_screw(uv)
            if dist < 1.0:
                p_cyl.setdefault(i, []).append((uv, r, zrange(f), f))
            elif not near(r, R_OUT, TOL_DIM):
                p_other.append(("cyl", uv, r))
        elif f.geom_type == GeomType.CONE:
            uv, d, ang = surf_cone(f)
            i, dist = nearest_screw(uv)
            if dist < 1.0 and abs(abs(d[2]) - 1) < 1e-9:
                p_cone.setdefault(i, []).append((uv, ang, zrange(f), f))
            else:
                p_other.append(("cone", uv, ang))
        elif f.geom_type != GeomType.PLANE:
            p_other.append((str(f.geom_type),))
    chk("plate: 8 through holes + 8 countersinks, no stray curved faces",
        len(p_cyl) == 8 and len(p_cone) == 8 and not p_other
        and all(len(v) == 1 for v in p_cyl.values()) and all(len(v) == 1 for v in p_cone.values()),
        f"{len(p_cyl)} hole axes, {len(p_cone)} cone axes, stray {p_other}")

    pz0, pz1 = zrange(plate)
    hole_r, hole_z, hole_off = [], [], []
    cone_ang, cone_rbig, cone_rsmall, cone_zbig, cone_zsmall, cone_off = [], [], [], [], [], []
    for i in sorted(set(p_cyl) & set(p_cone)):
        uv, r, zr, _ = p_cyl[i][0]
        hole_r.append(r); hole_z.append(zr); hole_off.append(math.dist(uv, SCREWS[i][1]))
        uv, ang, zr, f = p_cone[i][0]
        cone_ang.append(math.degrees(ang)); cone_off.append(math.dist(uv, SCREWS[i][1]))
        circ = sorted(((e.radius, e.bounding_box().min.Y) for e in f.edges() if e.geom_type == GeomType.CIRCLE))
        cone_rsmall.append(circ[0][0]); cone_zsmall.append(circ[0][1])
        cone_rbig.append(circ[-1][0]); cone_zbig.append(circ[-1][1])
    if hole_r:
        chk("plate hole diameter 3.4", all(near(2 * r, HOLE_D, TOL_DIM) for r in hole_r),
            f"{2 * min(hole_r):.4f}..{2 * max(hole_r):.4f}")
        chk("plate hole centres at spec (tol 0.01)", max(hole_off) <= TOL_POS, f"max offset {max(hole_off):.5f}")
        chk("countersink half-angle 45 deg (90 included)", all(near(a, 45, TOL_ANG) for a in cone_ang),
            f"{min(cone_ang):.4f}..{max(cone_ang):.4f} deg")
        chk("countersink big diameter 6.4 on z=0 (face away from box)",
            all(near(2 * r, CSK_D, TOL_DIM) for r in cone_rbig) and all(near(z, pz0, TOL_DIM) for z in cone_zbig)
            and zrange(box)[0] >= pz1 - TOL_DIM,
            f"dia {2 * min(cone_rbig):.4f}..{2 * max(cone_rbig):.4f} at z {min(cone_zbig):.4f}; plate z {pz0:.4f}..{pz1:.4f}, box starts z {zrange(box)[0]:.4f}")
        chk("countersink small diameter 3.4 at z=1.5 (depth 1.5)",
            all(near(2 * r, HOLE_D, TOL_DIM) for r in cone_rsmall) and all(near(z, CSK_Z, TOL_DIM) for z in cone_zsmall),
            f"dia {2 * min(cone_rsmall):.4f}..{2 * max(cone_rsmall):.4f} at z {min(cone_zsmall):.4f}..{max(cone_zsmall):.4f}")
        land = [zr[1] - zr[0] for zr in hole_z]
        chk("straight land under countersink 0.5, hole reaches top face z=2",
            all(near(x, PLATE_T - CSK_Z, TOL_DIM) for x in land) and all(near(zr[1], pz1, TOL_DIM) for zr in hole_z),
            f"land {min(land):.4f}..{max(land):.4f} mm, hole z {hole_z[0][0]:.4f}..{hole_z[0][1]:.4f}")
        pc = Caster(plate)
        blocked = [SCREWS[i][0] for i in range(8) if pc.hits((SCREWS[i][1][0], SCREWS[i][1][1], -5), (0, 0, 1), 20)]
        chk("plate holes are through (axis ray hits nothing)", not blocked, f"blocked: {blocked or 'none'}")

    # ---------------------------------------------------------------- 4 box faces
    corner_c = [(a, b) for a in (R_OUT, W - R_OUT) for b in (R_OUT, H - R_OUT)]
    pilots, discs, tops, outer_cyl, cav_cyl, stray = {}, {}, {}, [], [], []
    tapers, horiz, vert = [], [], []
    all_faces = list(box.faces())      # one list: the same Python objects are reused below
    for f in all_faces:
        if f.geom_type == GeomType.CYLINDER:
            uv, d, r = surf_cyl(f)
            zr = zrange(f)
            if abs(abs(d[2]) - 1) > 1e-9:
                stray.append(("cyl not vertical", uv, r)); continue
            i, dist = nearest_screw(uv)
            if min(math.dist(uv, c) for c in corner_c) < 0.5 and r > 6:
                (outer_cyl if r > 10.5 else cav_cyl).append((uv, r, zr, f))
            elif zr[0] > 60:
                tops.setdefault((round(uv[0], 3), round(uv[1], 3)), []).append((uv, r, zr, f))
            elif dist < 1.0 and r < 2.5:
                pilots.setdefault(i, []).append((uv, r, zr, f))
            elif dist < 1.0:
                discs.setdefault(i, []).append((uv, r, zr, f))
            else:
                stray.append(("cyl", uv, r))
        elif f.geom_type == GeomType.PLANE:
            n = Dd(f.normal_at(f.center()))
            if abs(n[2]) > 1 - 1e-9:
                horiz.append((n[2], zrange(f)[0], f))
            elif abs(n[2]) < 1e-9:
                vert.append((n, f))
            else:
                tapers.append((n, f))
        else:
            stray.append((str(f.geom_type),))
    chk("box face inventory (8 pilots, 8 boss discs, 12 top holes, 8 tapers, 4+4 corners, no strays)",
        len(pilots) == 8 and len(discs) == 8 and len(tops) == 12 and len(tapers) == 8
        and len(outer_cyl) == 4 and len(cav_cyl) == 4 and not stray,
        f"pilots {len(pilots)}, discs {len(discs)}, top holes {len(tops)}, tapers {len(tapers)}, "
        f"outer corners {len(outer_cyl)}, cavity corners {len(cav_cyl)}, stray {stray}")
    chk("corner radii outer 12 / cavity 9",
        all(near(r, R_OUT, TOL_DIM) for _, r, _, _ in outer_cyl) and all(near(r, R_OUT - WALL, TOL_DIM) for _, r, _, _ in cav_cyl),
        f"outer {[round(r, 4) for _, r, _, _ in outer_cyl]}, cavity {[round(r, 4) for _, r, _, _ in cav_cyl]}")

    bc = Caster(box)
    # shell: walls, slab, cavity
    walls = []
    for p, d in (((W / 2 + 20, H / 2 + 20, 50), (1, 0, 0)), ((W / 2 + 20, H / 2 + 20, 50), (-1, 0, 0)),
                 ((W / 2 + 20, H / 2 + 20, 50), (0, 1, 0)), ((W / 2 + 20, H / 2 + 20, 50), (0, -1, 0))):
        h = bc.hits(p, d)
        walls.append(h[1] - h[0] if len(h) == 2 else float("nan"))
    h = bc.hits((W / 2, H / 2, 40), (0, 0, 1))
    slab = (40 + h[0], 40 + h[1]) if len(h) == 2 else (float("nan"),) * 2
    chk("shell: walls 3, top slab z 75.2..78.2, open at rim z=2",
        all(near(w, WALL, TOL_DIM) for w in walls) and near(slab[0], CAV_Z1, TOL_DIM) and near(slab[1], BOX_Z1, TOL_DIM)
        and not bc.hits((W / 2, H / 2, 40), (0, 0, -1)),
        f"walls {[round(w, 4) for w in walls]}, slab z {slab[0]:.4f}..{slab[1]:.4f}, "
        f"rays down from cavity centre hit {len(bc.hits((W / 2, H / 2, 40), (0, 0, -1)))} faces")

    # ---------------------------------------------------------------- 5 pilots + coaxiality
    pil_r, pil_z, pil_off, coax = [], [], [], []
    for i in sorted(pilots):
        uv = pilots[i][0][0]
        pil_r += [p[1] for p in pilots[i]]
        pil_z.append((min(p[2][0] for p in pilots[i]), max(p[2][1] for p in pilots[i])))
        pil_off.append(math.dist(uv, SCREWS[i][1]))
        if i in p_cyl and i in p_cone:
            a, b = p_cyl[i][0][0], p_cone[i][0][0]
            coax.append(max(math.dist(uv, a), math.dist(uv, b), math.dist(a, b)))
    if pil_r:
        chk(f"pilot diameter {PILOT_D:g}", all(near(2 * r, PILOT_D, TOL_DIM) for r in pil_r),
            f"{2 * min(pil_r):.4f}..{2 * max(pil_r):.4f}")
        chk("pilot centres at spec (tol 0.01)", max(pil_off) <= TOL_POS, f"max offset {max(pil_off):.5f}")
        chk("coaxial: plate hole / countersink / pilot, all 8 (tol 0.01)", len(coax) == 8 and max(coax) <= TOL_POS,
            f"{len(coax)} screws, max axis mismatch {max(coax) if coax else float('nan'):.6f} mm")
        chk("pilot z 2..18 (16 deep from rim)", all(near(a, BOX_Z0, TOL_DIM) and near(b, PILOT_Z1, TOL_DIM) for a, b in pil_z),
            f"z {min(a for a, _ in pil_z):.4f}..{max(b for _, b in pil_z):.4f}, depth {min(b - a for a, b in pil_z):.4f}..{max(b - a for a, b in pil_z):.4f}")
        blind = []
        for i, (_, c, _n) in enumerate(SCREWS):
            hh = bc.hits((c[0], c[1], 0.0), (0, 0, 1), 100)      # from below the rim, up the axis
            blind.append((hh[0], hh[1]) if len(hh) >= 2 else (float("nan"),) * 2)
        chk("pilot open at rim, blind end at z=18", all(near(b[0], PILOT_Z1, TOL_DIM) for b in blind),
            f"first material on axis at z {min(b[0] for b in blind):.4f}..{max(b[0] for b in blind):.4f}; "
            f"cover above blind end {min(b[1] - b[0] for b in blind):.3f}..{max(b[1] - b[0] for b in blind):.3f} mm")

    # ---------------------------------------------------------------- 6 bosses
    if discs:
        dr = [d[1] for v in discs.values() for d in v]
        doff = [math.dist(d[0], SCREWS[i][1]) for i, v in discs.items() for d in v]
        chk("boss disc radius 4 centred on screw", all(near(r, BOSS_R, TOL_DIM) for r in dr) and max(doff) <= TOL_POS,
            f"r {min(dr):.4f}..{max(dr):.4f}, max centre offset {max(doff):.5f}")
    t_ang, t_dir, t_off, t_z0, t_z1 = [], [], [], [], []
    for n, f in tapers:
        cuv = D(f.center())
        i, _ = nearest_screw(cuv[:2])
        _, c, sn = SCREWS[i]
        t_ang.append(math.degrees(math.acos(max(-1, min(1, n[2])))))
        t_dir.append(math.hypot(n[0] - sn[0] * S, n[1] - sn[1] * S))
        pin = (c[0] + BOSS_R * sn[0], c[1] + BOSS_R * sn[1], BOSS_FULL_Z)
        t_off.append(abs(sum(n[k] * (pin[k] - cuv[k]) for k in range(3))))
        zr = zrange(f)
        t_z0.append(zr[0]); t_z1.append(zr[1])
    if tapers:
        chk("taper planes: 45 deg, facing inward+up, through (c+4n, z=22)",
            all(near(a, 45, TOL_ANG) for a in t_ang) and max(t_dir) < 1e-6 and max(t_off) < 1e-5,
            f"angle {min(t_ang):.4f}..{max(t_ang):.4f} deg, normal dev {max(t_dir):.2e}, plane offset {max(t_off):.2e} mm")
        chk("boss full-section for 20 mm from rim (taper starts at z=22)", all(near(z, BOSS_FULL_Z, TOL_DIM) for z in t_z0),
            f"taper starts z {min(t_z0):.4f}..{max(t_z0):.4f} -> full length {min(t_z0) - BOX_Z0:.4f}; taper tops z {min(t_z1):.4f}..{max(t_z1):.4f}")

    # print orientation: upside down, so faces whose outward normal points to design +z overhang
    worst = 0.0
    for nz, z, f in horiz:
        if nz > 0 and not near(z, BOX_Z1, TOL_DIM):
            worst = 90.0
    for n, f in tapers:
        if n[2] > 0:
            worst = max(worst, math.degrees(math.asin(min(1, n[2]))))
    chk("printed upside down: worst overhang <= 45 deg from vertical", worst <= 45 + TOL_ANG, f"{worst:.4f} deg")

    # section areas: full section 2..22, then taper, plain ring above the bosses
    a_out = W * H - (4 - math.pi) * R_OUT ** 2
    a_in = (W - 2 * WALL) * (H - 2 * WALL) - (4 - math.pi) * (R_OUT - WALL) ** 2
    a_mid = 8 * 5 + math.pi * BOSS_R ** 2 / 2                               # web 8x5 + half disc
    a_cor = 65 + math.pi * BOSS_R ** 2 / 4 - 81 * (1 - math.pi / 4)        # L + quarter disc - corner fillet
    a_full = a_out - a_in + 4 * a_mid + 4 * a_cor
    a_pil = 8 * math.pi * (PILOT_D / 2) ** 2
    sect = {}
    for z in (2.01, 12.0, 17.99, 18.01, 21.99, 24.0, 31.01, 60.0):
        fs = box.intersect(Plane(origin=Wp(0, 0, z), z_dir=(0, 1, 0)))
        fs = list(fs.faces()) if fs is not None else []
        sect[z] = (len(fs), sum(f.area for f in fs), sum(len(f.inner_wires()) for f in fs))
    ok = True
    for z, exp_a, exp_w in ((2.01, a_full - a_pil, 9), (12.0, a_full - a_pil, 9), (17.99, a_full - a_pil, 9),
                            (18.01, a_full, 1), (21.99, a_full, 1), (31.01, a_out - a_in, 1), (60.0, a_out - a_in, 1)):
        n, a, w = sect[z]
        ok = ok and n == 1 and near(a, exp_a, TOL_AREA) and w == exp_w
    ok = ok and (a_out - a_in) < sect[24.0][1] < a_full and sect[24.0][0] == 1
    chk("sections: bosses fused to wall (1 face), full area z 2..22, tapering after, plain ring by z 31", ok,
        "; ".join(f"z{z:g}: {n} face, {a:.3f} mm2, {w} inner" for z, (n, a, w) in sect.items())
        + f" | expected full {a_full:.3f}, with pilots {a_full - a_pil:.3f}, ring {a_out - a_in:.3f}")

    # wall around each pilot: radial rays at several heights
    min_wall, where, r_first = 1e9, None, []
    for i, (name, c, _n) in enumerate(SCREWS):
        for z in (2.05, 6.0, 10.0, 14.0, 17.95):
            for k in range(72):
                a = math.radians(5 * k)
                hh = bc.hits((c[0], c[1], z), (math.cos(a), math.sin(a), 0), 60)
                if len(hh) < 2:
                    min_wall, where = 0.0, (name, z, 5 * k, "no exit found")
                    continue
                r_first.append(hh[0])
                if hh[1] - hh[0] < min_wall:
                    min_wall, where = hh[1] - hh[0], (name, z, 5 * k)
    chk("material around pilot >= 1.2 (radial rays, 8 bosses x 5 heights x 72 angles)",
        min_wall >= MIN_WALL and all(near(r, PILOT_D / 2, TOL_DIM) for r in r_first),
        f"min {min_wall:.4f} mm at {where}; pilot surface found at r {min(r_first):.4f}..{max(r_first):.4f}")

    # exact minimum distances: pilot faces -> every other surface except the rim plane
    rim = [f for nz, z, f in horiz if nz < 0 and near(z, BOX_Z0, TOL_DIM)]
    rim_ids = {id(f) for f in rim}
    taper_faces = [f for _, f in tapers]
    outer_faces = [f for _, _, _, f in outer_cyl] + [
        f for n, f in vert
        if (lambda b: near(b.min.X, 0.5, TOL_DIM) and near(b.max.X, 0.5, TOL_DIM)
            or near(b.min.X, 255.5, TOL_DIM) and near(b.max.X, 255.5, TOL_DIM)
            or near(b.min.Z, -255.5, TOL_DIM) and near(b.max.Z, -255.5, TOL_DIM)
            or near(b.min.Z, -28.5, TOL_DIM) and near(b.max.Z, -28.5, TOL_DIM))(f.bounding_box())]
    d_any, d_outer, d_taper = 1e9, 1e9, 1e9
    for i in sorted(pilots):
        c = SCREWS[i][1]
        mine = [p[3] for p in pilots[i]]
        mine += [f for nz, z, f in horiz if near(z, PILOT_Z1, TOL_DIM) and math.dist(D(f.center())[:2], c) < 0.5]
        mine_ids = {id(f) for f in mine}
        for g in all_faces:
            if id(g) in mine_ids or id(g) in rim_ids:
                continue
            b = g.bounding_box()
            cw = Wp(c[0], c[1], 0)
            if b.min.X - 15 > cw[0] or b.max.X + 15 < cw[0] or b.min.Z - 15 > cw[2] or b.max.Z + 15 < cw[2] or b.min.Y > 40:
                continue
            dmin = min(m.distance_to(g) for m in mine)
            d_any = min(d_any, dmin)
            if any(g is o for o in outer_faces):
                d_outer = min(d_outer, dmin)
            if any(g is t for t in taper_faces):
                d_taper = min(d_taper, dmin)
    chk("exact min distance pilot -> any other box surface >= 1.2", MIN_WALL <= d_any < 1e8, f"{d_any:.4f} mm")
    chk("pilot clear of outer wall and taper (>= 1.2)", MIN_WALL <= d_outer < 1e8 and MIN_WALL <= d_taper < 1e8,
        f"to outer face {d_outer:.4f} mm ({len(outer_faces)} outer faces), to taper plane {d_taper:.4f} mm")

    # ---------------------------------------------------------------- 7 top holes
    if tops:
        centres = sorted(tops)
        tr = [t[1] for v in tops.values() for t in v]
        tz = [(min(t[2][0] for t in v), max(t[2][1] for t in v)) for v in tops.values()]
        us = sorted({round(c[0], 3) for c in centres})
        vs = sorted({round(c[1], 3) for c in centres})
        pu = [b - a for a, b in zip(us, us[1:])]
        pv = [b - a for a, b in zip(vs, vs[1:])]
        chk("top holes: 12, diameter 6.35", len(tops) == 12 and all(near(2 * r, TOP_D, TOL_DIM) for r in tr),
            f"{len(tops)} holes, dia {2 * min(tr):.4f}..{2 * max(tr):.4f}")
        chk("top holes through the slab only (z 75.2..78.2, axis ray free)",
            all(near(a, CAV_Z1, TOL_DIM) and near(b, BOX_Z1, TOL_DIM) for a, b in tz)
            and not any(bc.hits((c[0], c[1], 40), (0, 0, 1), 100) for c in centres),
            f"z {min(a for a, _ in tz):.4f}..{max(b for _, b in tz):.4f}")
        chk("top hole grid 4 x 3, pitch 63.5 both ways",
            len(us) == 4 and len(vs) == 3 and all(near(p, PITCH, TOL_POS) for p in pu + pv)
            and all(any(math.dist(c, (a, b)) <= TOL_POS for c in centres) for a in TOP_U for b in TOP_V),
            f"u {us} pitch {[round(p, 4) for p in pu]}; v {vs} pitch {[round(p, 4) for p in pv]}")
        bb = box.bounding_box()
        top_c = ((bb.min.X + bb.max.X) / 2 - OFFSET[0], -(bb.min.Z + bb.max.Z) / 2 - OFFSET[1])
        gc = (sum(c[0] for c in centres) / len(centres), sum(c[1] for c in centres) / len(centres))
        chk("top hole grid centred on the top face (tol 0.01)", math.dist(gc, top_c) <= TOL_POS,
            f"grid centre ({gc[0]:.4f}, {gc[1]:.4f}) vs face centre ({top_c[0]:.4f}, {top_c[1]:.4f})")
        r = max(tr)
        info("top hole edge margins (hole edge -> outer face)",
             f"u {us[0] - r:.3f} / {W - us[-1] - r:.3f}, v {vs[0] - r:.3f} / {H - vs[-1] - r:.3f}; "
             f"hole edge -> cavity wall u {us[0] - r - WALL:.3f}, v {vs[0] - r - WALL:.3f}; "
             f"centre -> outer face u {us[0]:.3f}, v {vs[0]:.3f}; web between holes {PITCH - 2 * r:.3f}")
        boss_faces = taper_faces + [d[3] for v in discs.values() for d in v]
        boss_top = max([zrange(f)[1] for f in boss_faces] or [float("nan")])
        gap = min(t[3].distance_to(b) for v in tops.values() for t in v for b in boss_faces) if boss_faces else float("nan")
        chk("bosses clear of the 12 top holes", boss_top < CAV_Z1 - 1 and gap > 1,
            f"highest boss point z {boss_top:.4f} (slab underside {CAV_Z1}), min hole-to-boss distance {gap:.3f} mm")

    # ---------------------------------------------------------------- 8 plate vs box
    common = plate.intersect(box)
    cv = vol(common)
    dist = plate.distance_to(box)
    chk("plate and box do not interpenetrate, and touch at z=2", cv <= TOL_VOL and dist <= 1e-6
        and near(zrange(plate)[1], zrange(box)[0], TOL_DIM),
        f"common volume {cv:.6f} mm3, distance {dist:.6f} mm, plate top z {zrange(plate)[1]:.4f}, box rim z {zrange(box)[0]:.4f}")
    rim_area = sum(f.area for f in rim)
    chk("rim (contact face with plate) is one flat face with the 8 boss pads", len(rim) == 1 and near(rim_area, a_full - a_pil, TOL_AREA),
        f"{len(rim)} face, {rim_area:.3f} mm2 (expected {a_full - a_pil:.3f})")

    # ---------------------------------------------------------------- 9 whole-shape conformity
    boxes = []
    for _, c, _n in SCREWS:
        boxes.append((max(0, c[0] - 9), min(W, c[0] + 9), max(0, c[1] - 9), min(H, c[1] + 9), 2.0, 33.0))
    t, bad, first = sample_compare(box, box_spec, boxes, 380, 20261)
    t2, bad2, first2 = sample_compare(box, box_spec, [(0, W, 0, H, 73.0, 79.0), (-1, W + 1, -1, H + 1, 1.0, 79.5)], 600, 20262)
    chk("box point sampling vs analytic spec", bad + bad2 == 0,
        f"{t + t2} points classified, {bad + bad2} mismatches{'' if not (first or first2) else ' first ' + str(first or first2)}")
    pboxes = [(c[0] - 5, c[0] + 5, c[1] - 5, c[1] + 5, -0.3, 2.3) for _, c, _n in SCREWS]
    t, bad, first = sample_compare(plate, plate_spec, pboxes, 120, 20263)
    t2, bad2, first2 = sample_compare(plate, plate_spec, [(-1, W + 1, -1, H + 1, -0.5, 2.5)], 500, 20264)
    chk("plate point sampling vs analytic spec", bad + bad2 == 0,
        f"{t + t2} points classified, {bad + bad2} mismatches{'' if not (first or first2) else ' first ' + str(first or first2)}")

    try:
        ref_plate, ref_box = build_reference()
        xp, xb = xor_volume(ref_plate, plate), xor_volume(ref_box, box)
        chk("plate == reference rebuilt from spec (boolean XOR volume)", xp <= TOL_VOL and near(plate.volume, ref_plate.volume, TOL_VOL),
            f"XOR {xp:.6f} mm3, volume {plate.volume:.4f} vs {ref_plate.volume:.4f}")
        chk("box == reference rebuilt from spec (boolean XOR volume)", xb <= TOL_VOL and near(box.volume, ref_box.volume, TOL_VOL),
            f"XOR {xb:.6f} mm3, volume {box.volume:.4f} vs {ref_box.volume:.4f}")
    except Exception as exc:  # a reference failure must not look like a pass
        chk("reference rebuilt from spec", False, f"{type(exc).__name__}: {exc}")

    # ---------------------------------------------------------------- derived numbers
    info("screw fit", f"plate {PLATE_T:g} + pilot depth {PILOT_Z1 - BOX_Z0:g} -> longest flat-head screw that does not bottom: "
                      f"{PLATE_T + PILOT_Z1 - BOX_Z0:g} mm overall; M3x12 engages {12 - PLATE_T:g} mm, M3x16 engages {16 - PLATE_T:g} mm")
    info("pilot vs M3", f"radial thread bite at nominal size {(3.0 - PILOT_D) / 2:.3f} mm "
                        f"({(3.0 - PILOT_D) / 2 / 0.2706 * 100:.0f}% of the 0.271 mm M3x0.5 thread height)")


if __name__ == "__main__":
    main()
    print(f"---- {len(FAILS)} FAIL{'S' if len(FAILS) != 1 else ''}"
          + (": " + "; ".join(FAILS) if FAILS else "") + f"   ({time.time() - T0:.1f} s)")
    sys.exit(1 if FAILS else 0)
