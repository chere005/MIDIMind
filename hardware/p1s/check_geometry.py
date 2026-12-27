"""Independent geometric conformance check of p1s-box.step ("P1S Project Box").

Depends only on the STEP file next to this script and on the spec numbers below.
Prints one PASS/FAIL line per check with the measured value; exit code 1 if any
check fails, 0 otherwise.  Headless, deterministic, no files written.

Run:  .venv\\Scripts\\python.exe -B check_geometry.py [path-to-step]
"""
import math
import os
import re
import sys
import time

T0 = time.time()

from build123d import (Align, Axis, Box, Circle, Cone, Cylinder, GeomType, Location,
                       Plane, Pos, Rectangle, RectangleRounded, extrude,
                       import_step)
from nanocct.BRep import BRep_Tool
from nanocct.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from nanocct.BRepCheck import BRepCheck_Analyzer
from nanocct.BRepClass3d import BRepClass3d_SolidClassifier
from nanocct.BRepExtrema import BRepExtrema_DistShapeShape
from nanocct.GeomAbs import (GeomAbs_Circle, GeomAbs_Cone, GeomAbs_Cylinder,
                             GeomAbs_Plane)
from nanocct.TopAbs import TopAbs_IN, TopAbs_OUT, TopAbs_REVERSED
from nanocct.gp import gp_Pnt

STEP = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "p1s-box.step")

# ----------------------------------------------------------------- spec numbers
W, H, R_OUT = 255.0, 227.0, 12.0          # footprint, corner radius
T_PLATE = 2.0
Z_RIM, Z_TOP = 2.0, 78.2                  # box z range (76.2 = 3 in)
WALL, SLAB = 3.0, 3.0
Z_CEIL = Z_TOP - SLAB                     # 75.2
R_IN = R_OUT - WALL                       # 9
INSET = 8.0
D_CLEAR, D_CSK, Z_CSK = 3.4, 6.4, 1.5
BOSS_R, BOSS_Z = 4.0, 22.0                # full section up to z = 22
D_PILOT, Z_PILOT = 2.6, 18.0
D_TOP = 6.35
TOP_U = (32.25, 95.75, 159.25, 222.75)
TOP_V = (50.0, 113.5, 177.0)
SHIFT = (0.5, 28.5)
S2 = math.sqrt(0.5)
# (centre, inward unit normal, kind)
SCREWS = [
    ((8.0, 8.0), (S2, S2), "corner"),
    ((247.0, 8.0), (-S2, S2), "corner"),
    ((247.0, 219.0), (-S2, -S2), "corner"),
    ((8.0, 219.0), (S2, -S2), "corner"),
    ((127.5, 8.0), (0.0, 1.0), "mid"),
    ((127.5, 219.0), (0.0, -1.0), "mid"),
    ((8.0, 113.5), (1.0, 0.0), "mid"),
    ((247.0, 113.5), (-1.0, 0.0), "mid"),
]
CENTRES = [s[0] for s in SCREWS]
ARC_CENTRES = [(12.0, 12.0), (243.0, 12.0), (243.0, 215.0), (12.0, 215.0)]
TOP_HOLES = [(u, v) for u in TOP_U for v in TOP_V]

# ------------------------------------------------------------------ tolerances
TOL_BB = 0.01        # bounding boxes
TOL_LEN = 1e-3       # radii, axis locations, z extents
TOL_DIR = 1e-6       # axis direction components
TOL_VPLATE = 0.5     # mm3
TOL_VBOX = 5.0       # mm3
TOL_XOR = 0.5        # mm3 symmetric difference against my reference solids
TOL_AREA = 0.05      # mm2
TOL_OVERLAP = 1e-3   # mm3 interpenetration
EPS_PROBE = 1e-7     # classifier tolerance

FAILS = []


def check(name, ok, measured):
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {measured}")
    if not ok:
        FAILS.append(name)


# -------------------------------------------------------------------- helpers
def d2w(u, v, z):
    """design point -> world point: translate (+0.5, +28.5, 0), rotate X by -90."""
    return (u + SHIFT[0], z, -(v + SHIFT[1]))


def w2d(x, y, z):
    return (x - SHIFT[0], -z - SHIFT[1], y)


def wv2d(x, y, z):
    """world vector -> design vector."""
    return (x, -z, y)


def state(solid, u, v, z):
    c = BRepClass3d_SolidClassifier(solid.wrapped)
    c.Perform(gp_Pnt(*d2w(u, v, z)), EPS_PROBE)
    s = c.State()
    return "IN" if s == TopAbs_IN else ("OUT" if s == TopAbs_OUT else "ON")


def total_volume(shape):
    if shape is None:
        return 0.0
    try:
        return sum(s.volume for s in shape.solids())
    except AttributeError:
        return sum(total_volume(s) for s in shape)


def total_area(shape):
    if shape is None:
        return 0.0
    try:
        return sum(f.area for f in shape.faces())
    except AttributeError:
        return sum(total_area(s) for s in shape)


def zrange(face):
    bb = face.bounding_box()
    return bb.min.Y, bb.max.Y          # design z == world Y


def census(solid):
    cyl, cone, plane, other = [], [], [], []
    for f in solid.faces():
        a = BRepAdaptor_Surface(f.wrapped)
        t = a.GetType()
        z0, z1 = zrange(f)
        if t == GeomAbs_Cylinder:
            c = a.Cylinder()
            ax = c.Axis()
            d, p = ax.Direction(), ax.Location()
            u, v, _ = w2d(p.X(), p.Y(), p.Z())
            cyl.append(dict(r=c.Radius(), dir=wv2d(d.X(), d.Y(), d.Z()), uv=(u, v),
                            z0=z0, z1=z1, area=f.area))
        elif t == GeomAbs_Cone:
            c = a.Cone()
            d, ap = c.Axis().Direction(), c.Apex()
            au, av, az = w2d(ap.X(), ap.Y(), ap.Z())
            cone.append(dict(semi=math.degrees(c.SemiAngle()),
                             dir=wv2d(d.X(), d.Y(), d.Z()), uv=(au, av), apex_z=az,
                             z0=z0, z1=z1, area=f.area))
        elif t == GeomAbs_Plane:
            pl = a.Plane()
            d, p = pl.Axis().Direction(), pl.Location()
            n = wv2d(d.X(), d.Y(), d.Z())
            if f.wrapped.Orientation() == TopAbs_REVERSED:
                n = tuple(-c for c in n)
            plane.append(dict(n=n, p=w2d(p.X(), p.Y(), p.Z()), z0=z0, z1=z1,
                              area=f.area, face=f))
        else:
            other.append(str(t))
    return cyl, cone, plane, other


def circles(solid):
    """Distinct circular edges as (radius, u, v, z) in the design frame."""
    seen = {}
    for e in solid.edges():
        a = BRepAdaptor_Curve(e.wrapped)
        if a.GetType() != GeomAbs_Circle:
            continue
        c = a.Circle()
        p = c.Location()
        u, v, z = w2d(p.X(), p.Y(), p.Z())
        seen[(round(c.Radius(), 4), round(u, 4), round(v, 4), round(z, 4))] = 1
    return list(seen)


def axis_is_z(c):
    d = c["dir"]
    return abs(d[0]) < TOL_DIR and abs(d[1]) < TOL_DIR and abs(abs(d[2]) - 1) < TOL_DIR


def match_centres(found, expected):
    """Largest distance when each expected centre is paired with its nearest found
    centre, plus whether the pairing is one-to-one."""
    if len(found) != len(expected):
        return float("inf"), False
    used, worst = set(), 0.0
    for e in expected:
        i = min(range(len(found)), key=lambda k: math.dist(found[k], e))
        used.add(i)
        worst = max(worst, math.dist(found[i], e))
    return worst, len(used) == len(expected)


def cyl_group(name, cyls, r, centres, z0, z1):
    g = [c for c in cyls if abs(c["r"] - r) < TOL_LEN]
    worst, one2one = match_centres([c["uv"] for c in g], centres)
    rdev = max((abs(c["r"] - r) for c in g), default=float("inf"))
    zdev = max((max(abs(c["z0"] - z0), abs(c["z1"] - z1)) for c in g), default=float("inf"))
    ok = (len(g) == len(centres) and one2one and worst < TOL_LEN and zdev < TOL_LEN
          and all(axis_is_z(c) for c in g))
    check(name, ok, f"n={len(g)} (want {len(centres)}), max |dr|={rdev:.2e}, "
                    f"max axis offset={worst:.2e}, max z-extent dev from [{z0},{z1}]={zdev:.2e}, "
                    f"axes parallel to design Z={all(axis_is_z(c) for c in g)}")
    return g


def taper_z(p, c, n):
    """z of the 45 degree trim plane above planform point p."""
    pin = (c[0] + BOSS_R * n[0], c[1] + BOSS_R * n[1])
    return BOSS_Z - ((p[0] - pin[0]) * n[0] + (p[1] - pin[1]) * n[1])


def sgn(x):
    return 1.0 if x > 0 else -1.0


# ------------------------------------------------------- closed-form expectations
A_OUT = W * H - (4 - math.pi) * R_OUT ** 2
A_CAV = (W - 2 * WALL) * (H - 2 * WALL) - (4 - math.pi) * R_IN ** 2
V_PLATE = A_OUT * T_PLATE - 8 * (
    math.pi * (D_CLEAR / 2) ** 2 * (T_PLATE - Z_CSK)
    + math.pi * Z_CSK / 3 * ((D_CSK / 2) ** 2 + (D_CSK / 2) * (D_CLEAR / 2) + (D_CLEAR / 2) ** 2))
# boss part inside the cavity: region A with height 20 - s, s = (p - p_in).n <= 0
#   mid-side: rectangle 8 x 5 (wall inner face to c) + half disc r4
A_MID = 8 * (INSET - WALL) + math.pi * BOSS_R ** 2 / 2
S_MID = 8 * (INSET - WALL) * ((WALL + INSET) / 2 - (INSET + BOSS_R)) \
    + (math.pi * BOSS_R ** 2 / 2) * (4 * BOSS_R / (3 * math.pi) - BOSS_R)
V_MID = (BOSS_Z - Z_RIM) * A_MID - S_MID
#   corner: quarter disc r9 (centre 12,12) - square [8,12]^2 + quarter disc r4 (centre 8,8)
_pin = INSET + BOSS_R * S2
_q9, _c9 = math.pi * R_IN ** 2 / 4, R_OUT - 4 * R_IN / (3 * math.pi)
_sq, _csq = (R_OUT - INSET) ** 2, (R_OUT + INSET) / 2
_q4, _c4 = math.pi * BOSS_R ** 2 / 4, INSET + 4 * BOSS_R / (3 * math.pi)
A_COR = _q9 - _sq + _q4
S_COR = math.sqrt(2) * (_q9 * (_c9 - _pin) - _sq * (_csq - _pin) + _q4 * (_c4 - _pin))
V_COR = (BOSS_Z - Z_RIM) * A_COR - S_COR
V_BOX = (A_OUT * (Z_TOP - Z_RIM) - A_CAV * (Z_CEIL - Z_RIM) + 4 * V_MID + 4 * V_COR
         - 8 * math.pi * (D_PILOT / 2) ** 2 * (Z_PILOT - Z_RIM)
         - 12 * math.pi * (D_TOP / 2) ** 2 * SLAB)
A_RIM = A_OUT - A_CAV + 4 * A_MID + 4 * A_COR - 8 * math.pi * (D_PILOT / 2) ** 2
A_PLATE_TOP = A_OUT - 8 * math.pi * (D_CLEAR / 2) ** 2
A_CONTACT = A_RIM - 8 * math.pi * ((D_CLEAR / 2) ** 2 - (D_PILOT / 2) ** 2)


# -------------------------------------------- independent reference solids (design)
def outline_prism(z0, z1, inset=0.0):
    sk = RectangleRounded(W - 2 * inset, H - 2 * inset, R_OUT - inset)
    return Pos(W / 2, H / 2, z0) * extrude(sk, z1 - z0)


def ref_plate():
    p = outline_prism(0, T_PLATE)
    for (u, v) in CENTRES:
        p -= Pos(u, v, 0) * Cylinder(D_CLEAR / 2, T_PLATE, align=(Align.CENTER, Align.CENTER, Align.MIN))
        # 90 degree frustum: d 6.4 on z = 0 narrowing to d 3.4 at z = 1.5
        p -= Pos(u, v, 0) * Cone(D_CSK / 2, D_CLEAR / 2, Z_CSK,
                                 align=(Align.CENTER, Align.CENTER, Align.MIN))
    return p


def ref_box():
    outer = outline_prism(Z_RIM, Z_TOP)
    b = outer - outline_prism(Z_RIM, Z_CEIL, WALL)
    for (c, n, kind) in SCREWS:
        if kind == "mid":
            t = (-n[1], n[0])
            mid = (c[0] - INSET / 2 * n[0], c[1] - INSET / 2 * n[1])
            w = 8 * abs(t[0]) + INSET * abs(n[0])
            h = 8 * abs(t[1]) + INSET * abs(n[1])
            web = Pos(*mid) * Rectangle(w, h)
        else:
            sx, sy = sgn(n[0]), sgn(n[1])
            x0 = c[0] - sx * INSET          # the outer face in u
            y0 = c[1] - sy * INSET
            web = (Pos(x0 + sx * 6, y0 + sy * 4) * Rectangle(12, 8)
                   + Pos(x0 + sx * 4, y0 + sy * 6) * Rectangle(8, 12))
        plan = Pos(*c) * Circle(BOSS_R) + web
        boss = (Pos(0, 0, Z_RIM) * extrude(plan, 45)) & outer
        pin = (c[0] + BOSS_R * n[0], c[1] + BOSS_R * n[1], BOSS_Z)
        remover = Plane(origin=pin, z_dir=(n[0], n[1], 1)) * Box(
            300, 300, 150, align=(Align.CENTER, Align.CENTER, Align.MIN))
        b += boss - remover
    for (c, n, kind) in SCREWS:
        b -= Pos(c[0], c[1], Z_RIM) * Cylinder(D_PILOT / 2, Z_PILOT - Z_RIM,
                                               align=(Align.CENTER, Align.CENTER, Align.MIN))
    for (u, v) in TOP_HOLES:
        b -= Pos(u, v, Z_CEIL - 1) * Cylinder(D_TOP / 2, SLAB + 2,
                                              align=(Align.CENTER, Align.CENTER, Align.MIN))
    return b


def place(shape):
    return shape.moved(Location((SHIFT[0], SHIFT[1], 0))).rotate(Axis.X, -90)


# ============================================================== 1. structure
txt = open(STEP, "r", errors="replace").read()
check("STEP length unit is millimetre", "SI_UNIT(.MILLI.,.METRE.)" in txt,
      sorted(set(re.findall(r"SI_UNIT\(([^)]*METRE[^)]*)\)", txt))))
products = re.findall(r"PRODUCT\('([^']*)'", txt)
check("STEP PRODUCT names", sorted(products) == sorted(["P1S Project Box", "Floor Plate", "Box"]),
      products)

asm = import_step(STEP)
kids = [(k.label, type(k).__name__) for k in asm.children]
check("assembly label", asm.label == "P1S Project Box", repr(asm.label))
check("children labels (2 solids)", kids == [("Floor Plate", "Solid"), ("Box", "Solid")]
      or sorted(kids) == [("Box", "Solid"), ("Floor Plate", "Solid")], kids)
solids = asm.solids()
check("exactly 2 solids in file", len(solids) == 2, len(solids))
if len(solids) != 2:
    print("cannot continue without exactly two solids")
    sys.exit(1)
by_label = {k.label: k for k in asm.children if k.label in ("Floor Plate", "Box")}
if len(by_label) == 2:
    plate, box = by_label["Floor Plate"].solids()[0], by_label["Box"].solids()[0]
else:  # fall back: the thin one is the plate
    plate, box = sorted(solids, key=lambda s: s.bounding_box().size.Y)

for name, s in (("plate", plate), ("box", box)):
    valid = BRepCheck_Analyzer(s.wrapped).IsValid()
    shells = s.shells()
    closed = all(BRep_Tool.IsClosed_s(sh.wrapped) for sh in shells)
    check(f"{name} valid (BRepCheck_Analyzer)", valid, valid)
    check(f"{name} one closed manifold shell", len(shells) == 1 and closed and s.is_manifold,
          f"shells={len(shells)}, closed={closed}, manifold={s.is_manifold}")
    emin = min(e.length for e in s.edges())
    check(f"{name} no sliver edges (min edge length > 0.1)", emin > 0.1, f"{emin:.4f}")

# ============================================================ 2. bounding boxes
for name, s, exp in (("plate", plate, (0.5, 0.0, -255.5, 255.5, 2.0, -28.5)),
                     ("box", box, (0.5, 2.0, -255.5, 255.5, 78.2, -28.5))):
    bb = s.bounding_box()
    got = (bb.min.X, bb.min.Y, bb.min.Z, bb.max.X, bb.max.Y, bb.max.Z)
    dev = max(abs(a - b) for a, b in zip(got, exp))
    check(f"{name} bounding box", dev < TOL_BB,
          f"X {got[0]:.4f}..{got[3]:.4f}, Y {got[1]:.4f}..{got[4]:.4f}, "
          f"Z {got[2]:.4f}..{got[5]:.4f} (max dev {dev:.2e})")

# ================================================================= 3. volumes
check("plate volume vs closed form", abs(plate.volume - V_PLATE) < TOL_VPLATE,
      f"{plate.volume:.4f} vs {V_PLATE:.4f} (diff {plate.volume - V_PLATE:+.4f})")
check("box volume vs closed form", abs(box.volume - V_BOX) < TOL_VBOX,
      f"{box.volume:.4f} vs {V_BOX:.4f} (diff {box.volume - V_BOX:+.4f})")

rp, rb = place(ref_plate()), place(ref_box())
check("plate volume vs my reference solid", abs(plate.volume - rp.volume) < TOL_VPLATE,
      f"{plate.volume:.4f} vs {rp.volume:.4f} (diff {plate.volume - rp.volume:+.4f})")
check("box volume vs my reference solid", abs(box.volume - rb.volume) < TOL_VBOX,
      f"{box.volume:.4f} vs {rb.volume:.4f} (diff {box.volume - rb.volume:+.4f})")
for name, s, r in (("plate", plate, rp), ("box", box, rb)):
    extra, missing = total_volume(s - r), total_volume(r - s)
    check(f"{name} symmetric difference vs reference solid", extra + missing < TOL_XOR,
          f"extra material {extra:.5f} mm3, missing material {missing:.5f} mm3")

# ============================================================ 4. face census
pc, pk, pp, po = census(plate)
check("plate face census", (len(pc), len(pk), len(pp), len(po)) == (12, 8, 6, 0),
      f"cyl={len(pc)}, cone={len(pk)}, plane={len(pp)}, other={po} (want 12/8/6/0)")
cyl_group("plate clearance cylinders r=1.7", pc, D_CLEAR / 2, CENTRES, Z_CSK, T_PLATE)
cyl_group("plate corner arcs r=12", pc, R_OUT, ARC_CENTRES, 0.0, T_PLATE)
worst, one2one = match_centres([c["uv"] for c in pk], CENTRES)
semi = [c["semi"] for c in pk]
apex = [c["apex_z"] for c in pk]
zdev = max((max(abs(c["z0"]), abs(c["z1"] - Z_CSK)) for c in pk), default=float("inf"))
check("plate countersink cones", len(pk) == 8 and one2one and worst < TOL_LEN
      and all(abs(abs(a) - 45) < 1e-6 for a in semi)
      and all(abs(a - D_CSK / 2) < TOL_LEN for a in apex)
      and zdev < TOL_LEN and all(axis_is_z(c) for c in pk),
      f"n={len(pk)}, half angle={min(semi, default=0):.6f}..{max(semi, default=0):.6f} deg, "
      f"apex z={min(apex, default=0):.6f}..{max(apex, default=0):.6f} (want 3.2), "
      f"max axis offset={worst:.2e}, z-extent dev from [0,1.5]={zdev:.2e}")
pcirc = circles(plate)
for label, r, z in (("countersink mouth d=6.4 on z=0", D_CSK / 2, 0.0),
                    ("countersink throat d=3.4 at z=1.5", D_CLEAR / 2, Z_CSK),
                    ("hole exit d=3.4 on z=2", D_CLEAR / 2, T_PLATE)):
    g = [(c[1], c[2]) for c in pcirc if abs(c[0] - r) < TOL_LEN and abs(c[3] - z) < TOL_LEN]
    worst, one2one = match_centres(g, CENTRES)
    check(f"plate circles: {label}", len(g) == 8 and one2one and worst < TOL_LEN,
          f"n={len(g)}, max centre offset={worst:.2e}")
top = [p for p in pp if abs(p["n"][2] - 1) < TOL_DIR and abs(p["z0"] - T_PLATE) < TOL_LEN]
bot = [p for p in pp if abs(p["n"][2] + 1) < TOL_DIR and abs(p["z0"]) < TOL_LEN]
check("plate top face z=2 area", len(top) == 1 and abs(top[0]["area"] - A_PLATE_TOP) < TOL_AREA,
      f"n={len(top)}, area={sum(p['area'] for p in top):.4f} vs {A_PLATE_TOP:.4f}")
A_BOT = A_OUT - 8 * math.pi * (D_CSK / 2) ** 2
check("plate bottom face z=0 area", len(bot) == 1 and abs(bot[0]["area"] - A_BOT) < TOL_AREA,
      f"n={len(bot)}, area={sum(p['area'] for p in bot):.4f} vs {A_BOT:.4f}")

bc, bk, bp, bo = census(box)
check("box face census", (len(bc), len(bk), len(bp), len(bo)) == (36, 0, 43, 0),
      f"cyl={len(bc)}, cone={len(bk)}, plane={len(bp)}, other={bo} (want 36/0/43/0)")
cyl_group(f"box pilot cylinders r={D_PILOT / 2:g}", bc, D_PILOT / 2, CENTRES, Z_RIM, Z_PILOT)
cyl_group("box top-hole cylinders r=3.175", bc, D_TOP / 2, TOP_HOLES, Z_CEIL, Z_TOP)
cyl_group("box outer corner arcs r=12", bc, R_OUT, ARC_CENTRES, Z_RIM, Z_TOP)
# the corner boss covers the whole r=9 arc at the rim, so the visible arc face starts where
# the taper plane leaves the arc ends (12,3)/(3,12): z = 22 + 4.7059
z_arc0 = taper_z((R_OUT, WALL), (8.0, 8.0), (S2, S2))
cyl_group("box cavity corner arcs r=9 (above the corner boss)", bc, R_IN, ARC_CENTRES, z_arc0, Z_CEIL)
# boss discs: mid-side half disc reaches z = 22 + 4; corner quarter disc ends at (c + 4 e_u)
z_mid_top = BOSS_Z + BOSS_R
z_cor_top = taper_z((8.0 + BOSS_R, 8.0), (8.0, 8.0), (S2, S2))
cyl_group("box mid-side boss discs r=4", [c for c in bc if c["z1"] > z_cor_top + 1], BOSS_R,
          [s[0] for s in SCREWS if s[2] == "mid"], Z_RIM, z_mid_top)
cyl_group("box corner boss discs r=4", [c for c in bc if c["z1"] <= z_cor_top + 1], BOSS_R,
          [s[0] for s in SCREWS if s[2] == "corner"], Z_RIM, z_cor_top)
pilot_d = sorted(2 * c["r"] for c in bc if abs(c["r"] - D_PILOT / 2) < 0.2)
top_d = sorted(2 * c["r"] for c in bc if abs(c["r"] - D_TOP / 2) < 0.2)
check("box hole diameters", len(pilot_d) == 8 and len(top_d) == 12
      and abs(pilot_d[0] - D_PILOT) < TOL_LEN and abs(pilot_d[-1] - D_PILOT) < TOL_LEN
      and abs(top_d[0] - D_TOP) < TOL_LEN and abs(top_d[-1] - D_TOP) < TOL_LEN,
      f"pilot {pilot_d[0] if pilot_d else None:.4f}..{pilot_d[-1] if pilot_d else None:.4f}, "
      f"top {top_d[0] if top_d else None:.4f}..{top_d[-1] if top_d else None:.4f}")
us = sorted({round(c["uv"][0], 4) for c in bc if abs(c["r"] - D_TOP / 2) < TOL_LEN})
vs = sorted({round(c["uv"][1], 4) for c in bc if abs(c["r"] - D_TOP / 2) < TOL_LEN})
pitch = [round(b - a, 4) for a, b in zip(us, us[1:])] + [round(b - a, 4) for a, b in zip(vs, vs[1:])]
check("top-hole grid 4 x 3, pitch 63.5, centred", len(us) == 4 and len(vs) == 3
      and all(abs(p - 63.5) < TOL_LEN for p in pitch)
      and abs(us[0] + us[-1] - W) < TOL_LEN and abs(vs[0] + vs[-1] - H) < TOL_LEN,
      f"u={us}, v={vs}, pitches={sorted(set(pitch))}")

# planes of the box
def horiz(z, nz):
    return [p for p in bp if abs(p["n"][2] - nz) < TOL_DIR
            and abs(p["z0"] - z) < TOL_LEN and abs(p["z1"] - z) < TOL_LEN]


rim = horiz(Z_RIM, -1)
check("box rim face z=2 (open side)", len(rim) == 1 and abs(rim[0]["area"] - A_RIM) < TOL_AREA,
      f"n={len(rim)}, area={sum(p['area'] for p in rim):.4f} vs {A_RIM:.4f}")
A_TOPF = A_OUT - 12 * math.pi * (D_TOP / 2) ** 2
topf = horiz(Z_TOP, 1)
check("box top face z=78.2", len(topf) == 1 and abs(topf[0]["area"] - A_TOPF) < TOL_AREA,
      f"n={len(topf)}, area={sum(p['area'] for p in topf):.4f} vs {A_TOPF:.4f}")
A_CEILF = A_CAV - 12 * math.pi * (D_TOP / 2) ** 2
ceil = horiz(Z_CEIL, -1)
check("box cavity ceiling z=75.2 (slab 3 thick)", len(ceil) == 1
      and abs(ceil[0]["area"] - A_CEILF) < TOL_AREA,
      f"n={len(ceil)}, area={sum(p['area'] for p in ceil):.4f} vs {A_CEILF:.4f}")
pil = horiz(Z_PILOT, -1)
check("box pilot hole floors z=18 (blind, 16 deep)", len(pil) == 8
      and all(abs(p["area"] - math.pi * (D_PILOT / 2) ** 2) < 1e-3 for p in pil),
      f"n={len(pil)}, areas={sorted({round(p['area'], 4) for p in pil})}")
walls = {}
for p in bp:
    n = p["n"]
    if abs(n[2]) < TOL_DIR and (abs(abs(n[0]) - 1) < TOL_DIR or abs(abs(n[1]) - 1) < TOL_DIR) \
            and p["z1"] > 40:
        key = ("u" if abs(n[0]) > 0.5 else "v", round(p["p"][0] if abs(n[0]) > 0.5 else p["p"][1], 4),
               int(round(n[0] + n[1])))
        walls[key] = walls.get(key, 0) + 1
want_walls = {("u", 0.0, -1), ("u", W, 1), ("v", 0.0, -1), ("v", H, 1),
              ("u", WALL, 1), ("u", W - WALL, -1), ("v", WALL, 1), ("v", H - WALL, -1)}
check("box wall planes (outer faces and cavity faces, 3 thick)", set(walls) == want_walls
      and all(c == 1 for c in walls.values()), sorted(walls))
tap = [p for p in bp if abs(abs(p["n"][2]) - S2) < 1e-6]
bad, matched = 0, set()
worst_off = worst_n = 0.0
for p in tap:
    best = None
    for i, (c, n, kind) in enumerate(SCREWS):
        nn = (n[0] * S2, n[1] * S2, S2)
        dn = math.dist(p["n"], nn)
        pin = (c[0] + BOSS_R * n[0], c[1] + BOSS_R * n[1], BOSS_Z)
        off = abs(sum(nn[k] * (p["p"][k] - pin[k]) for k in range(3)))
        if dn < 1e-6 and off < TOL_LEN:
            best = i
            worst_off, worst_n = max(worst_off, off), max(worst_n, dn)
    if best is None:
        bad += 1
    else:
        matched.add(best)
check("box 45 degree taper planes (outward normal (n,1)/sqrt2 through (p_in, z=22))",
      len(tap) == 8 and bad == 0 and len(matched) == 8,
      f"n={len(tap)}, unmatched={bad}, bosses covered={len(matched)}, "
      f"max plane offset={worst_off:.2e}, max normal dev={worst_n:.2e}")
check("box boss material stays below z=31.1 (taper done)",
      all(c["z1"] < 31.1 for c in bc if abs(c["r"] - BOSS_R) < TOL_LEN)
      and all(p["z1"] < 31.0 + TOL_LEN for p in tap),
      f"max z of taper faces={max((p['z1'] for p in tap), default=0):.4f} (want 31.0 mid, 29.34 corner)")

# ========================================================== 5. point probes
probes = []   # (label, solid, (u, v, z), expected)


def add(label, solid, p, exp):
    probes.append((label, solid, p, exp))


add("cavity centre z=40", box, (W / 2, H / 2, 40), "OUT")
add("cavity just under slab z=75.1", box, (W / 2 + 15, H / 2 + 15, 75.1), "OUT")
add("slab between holes z=76.7", box, (64.0, 113.5, 76.7), "IN")
add("slab just above ceiling z=75.3", box, (W / 2, H / 2 + 20, 75.3), "IN")
add("wall u=1.5 z=40", box, (1.5, 150.0, 40), "IN")
add("cavity side of wall u=3.1 z=40", box, (3.1, 150.0, 40), "OUT")
add("wall v=225.5 z=40", box, (60.0, 225.5, 40), "IN")
add("cavity side of wall v=223.9 z=40", box, (60.0, 223.9, 40), "OUT")
add("box does not occupy plate z=1", box, (60.0, 60.0, 1.0), "OUT")
add("box rim wall just above z=2", box, (1.5, 150.0, 2.05), "IN")
add("plate body centre z=1", plate, (W / 2, H / 2, 1.0), "IN")
add("plate does not occupy box wall z=2.05", plate, (1.5, 150.0, 2.05), "OUT")
for i, (c, n, kind) in enumerate(SCREWS):
    tag = f"{kind} boss {i} @({c[0]:g},{c[1]:g})"
    t = (-n[1], n[0])
    q = (c[0] + 2.5 * n[0], c[1] + 2.5 * n[1])              # in the disc, clear of the pilot
    add(f"{tag} disc z=10", box, (q[0], q[1], 10), "IN")
    add(f"{tag} beyond disc r=4.1 z=10", box, (c[0] + 4.1 * n[0], c[1] + 4.1 * n[1], 10), "OUT")
    add(f"{tag} disc r=3.9 z=10", box, (c[0] + 3.9 * n[0], c[1] + 3.9 * n[1], 10), "IN")
    if kind == "mid":
        webs = [((c[0] - 3 * n[0] + 3.9 * t[0], c[1] - 3 * n[1] + 3.9 * t[1]), "IN"),
                ((c[0] - 3 * n[0] - 3.9 * t[0], c[1] - 3 * n[1] - 3.9 * t[1]), "IN"),
                ((c[0] - 3 * n[0] + 4.1 * t[0], c[1] - 3 * n[1] + 4.1 * t[1]), "OUT"),
                ((c[0] - 3 * n[0] - 4.1 * t[0], c[1] - 3 * n[1] - 4.1 * t[1]), "OUT")]
        tp = [q, (c[0] - 4.5 * n[0], c[1] - 4.5 * n[1]), webs[0][0]]
    else:
        sx, sy = sgn(n[0]), sgn(n[1])
        webs = [((c[0] + sx * 3.9, c[1] - sy * 3), "IN"), ((c[0] + sx * 4.1, c[1] - sy * 3), "OUT"),
                ((c[0] - sx * 3, c[1] + sy * 3.9), "IN"), ((c[0] - sx * 3, c[1] + sy * 4.1), "OUT"),
                ((c[0] + sx * 3.5, c[1] + sy * 2), "OUT"), ((c[0] + sx * 2.5, c[1] + sy * 2.5), "IN")]
        tp = [q, c, webs[0][0], webs[2][0]]
    for (w, exp) in webs:
        add(f"{tag} web ({w[0]:.2f},{w[1]:.2f}) z=10", box, (w[0], w[1], 10), exp)
    for p in tp:
        zt = taper_z(p, c, n)
        add(f"{tag} below taper ({p[0]:.2f},{p[1]:.2f}) z={zt - 0.1:.3f}", box, (p[0], p[1], zt - 0.1), "IN")
        add(f"{tag} above taper ({p[0]:.2f},{p[1]:.2f}) z={zt + 0.1:.3f}", box, (p[0], p[1], zt + 0.1), "OUT")
    add(f"{tag} full section at z=21.9 (inner tip)", box,
        (c[0] + 3.95 * n[0], c[1] + 3.95 * n[1], 21.9), "IN")
    add(f"{tag} cavity above boss z=35", box, (q[0], q[1], 35), "OUT")
    add(f"{tag} pilot axis z=10", box, (c[0], c[1], 10), "OUT")
    add(f"{tag} pilot axis z=2.05 (open at rim)", box, (c[0], c[1], 2.05), "OUT")
    add(f"{tag} pilot axis z=17.9", box, (c[0], c[1], 17.9), "OUT")
    add(f"{tag} pilot axis z=18.1 (blind)", box, (c[0], c[1], 18.1), "IN")
    add(f"{tag} pilot axis z=19", box, (c[0], c[1], 19), "IN")
    for r, exp in ((D_PILOT / 2 - 0.05, "OUT"), (D_PILOT / 2 + 0.05, "IN")):
        add(f"{tag} pilot r={r:.2f} z=10", box, (c[0] + r * t[0], c[1] + r * t[1], 10), exp)
    add(f"plate hole {i} axis z=1", plate, (c[0], c[1], 1.0), "OUT")
    add(f"plate hole {i} axis z=1.75", plate, (c[0], c[1], 1.75), "OUT")
    add(f"plate hole {i} r=1.65 z=1.75", plate, (c[0] + 1.65, c[1], 1.75), "OUT")
    add(f"plate hole {i} r=1.75 z=1.75", plate, (c[0] + 1.75, c[1], 1.75), "IN")
    add(f"plate csk {i} r=3.10 z=0.05 (wide at bottom)", plate, (c[0], c[1] + 3.10, 0.05), "OUT")
    add(f"plate csk {i} r=3.20 z=0.05", plate, (c[0], c[1] + 3.20, 0.05), "IN")
    add(f"plate csk {i} r=2.40 z=0.75", plate, (c[0], c[1] + 2.40, 0.75), "OUT")
    add(f"plate csk {i} r=2.50 z=0.75", plate, (c[0], c[1] + 2.50, 0.75), "IN")
for (u, v) in TOP_HOLES:
    add(f"top hole ({u:g},{v:g}) axis z=76.7", box, (u, v, 76.7), "OUT")
    add(f"top hole ({u:g},{v:g}) r=3.12 z=75.25", box, (u + 3.12, v, 75.25), "OUT")
    add(f"top hole ({u:g},{v:g}) r=3.12 z=78.15", box, (u, v + 3.12, 78.15), "OUT")
    add(f"top hole ({u:g},{v:g}) r=3.23 z=76.7", box, (u - 3.23, v, 76.7), "IN")

groups = {}
for label, solid, p, exp in probes:
    got = state(solid, *p)
    g = re.sub(r"\(.*?\)|\d+(\.\d+)?", "#", label)       # collapse numbers for compact output
    ok_n, bad_list = groups.setdefault(g, [0, []])
    if got == exp:
        groups[g][0] += 1
    else:
        bad_list.append(f"{label}: got {got}, want {exp}")
n_ok = sum(v[0] for v in groups.values())
bad_all = [b for v in groups.values() for b in v[1]]
for g, (ok_n, bad_list) in groups.items():
    if bad_list:
        check(f"probe group '{g}'", False, "; ".join(bad_list))
check("point-in-solid probes", not bad_all, f"{n_ok}/{len(probes)} as expected")

# ================================================= 6. the two parts together
common = total_volume(plate & box)
check("interpenetration volume plate & box", common < TOL_OVERLAP, f"{common:.6f} mm3")
dist = BRepExtrema_DistShapeShape(plate.wrapped, box.wrapped)
check("solids touch (min distance 0)", dist.IsDone() and dist.Value() < 1e-6,
      f"{dist.Value():.3e}")
pt = plate.bounding_box().max.Y
bz = box.bounding_box().min.Y
check("contact plane is design z=2", abs(pt - 2) < 1e-6 and abs(bz - 2) < 1e-6 and len(top) == 1
      and len(rim) == 1, f"plate top Y={pt:.6f}, box rim Y={bz:.6f}")
if len(top) == 1 and len(rim) == 1:
    try:
        contact = total_area(top[0]["face"] & rim[0]["face"])
    except Exception as ex:                       # report, do not hide
        contact = float("nan")
        print("   (face boolean raised:", ex, ")")
    check("contact area on z=2 (rim on plate top)", abs(contact - A_CONTACT) < TOL_AREA,
          f"{contact:.4f} vs {A_CONTACT:.4f}")
check("assembled height / box height", abs(box.bounding_box().size.Y - 76.2) < TOL_BB,
      f"box alone {box.bounding_box().size.Y:.4f} (3 in = 76.2), "
      f"plate + box {box.bounding_box().max.Y - plate.bounding_box().min.Y:.4f}")

print(f"--- {len(FAILS)} failed check(s); {time.time() - T0:.1f} s")
if FAILS:
    for f in FAILS:
        print("    FAILED:", f)
sys.exit(1 if FAILS else 0)
