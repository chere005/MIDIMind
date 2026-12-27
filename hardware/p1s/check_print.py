"""check_print.py - FDM printability check of p1s-box.step (Bambu Lab P1S, 0.4 mm nozzle).

Measures ONLY the exported STEP file against the spec numbers below.  Headless.
Usage:  python -B check_print.py [path-to-step]
Prints one PASS/FAIL line per check (WARN/INFO lines do not affect the exit code)
and exits 1 if any check FAILs.

Design frame used for all reported coordinates: mm, Z up, (u, v) = footprint.
World (STEP) -> design:  x = X - 0.5,  y = -Z - 28.5,  z = Y.
Print orientations: Box upside down (top slab on the bed, print-up = design -Z);
Floor Plate flat, both flat orientations are examined.
"""
import math
import os
import sys
import time

from build123d import import_step, Solid

from nanocct.gp import gp_Pnt, gp_Dir, gp_Vec, gp_Lin, gp_Ax1, gp_Trsf, gp_Pnt2d
from nanocct.BRep import BRep_Tool
from nanocct.BRepAdaptor import BRepAdaptor_Surface, BRepAdaptor_Curve
from nanocct.BRepAlgoAPI import BRepAlgoAPI_Common
from nanocct.BRepBuilderAPI import BRepBuilderAPI_Transform
from nanocct.BRepCheck import BRepCheck_Analyzer
from nanocct.BRepClass3d import BRepClass3d_SolidClassifier
from nanocct.BRepExtrema import BRepExtrema_DistShapeShape
from nanocct.BRepGProp import BRepGProp
from nanocct.BRepMesh import BRepMesh_IncrementalMesh
from nanocct.BRepTopAdaptor import BRepTopAdaptor_FClass2d
from nanocct.GProp import GProp_GProps
from nanocct.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone
from nanocct.IntCurvesFace import IntCurvesFace_ShapeIntersector
from nanocct.ShapeAnalysis import ShapeAnalysis_Surface
from nanocct.TopAbs import TopAbs_IN, TopAbs_OUT, TopAbs_REVERSED
from nanocct.TopLoc import TopLoc_Location
from nanocct.TopoDS import Solid as topods_solid

# ----------------------------------------------------------------------------- spec
HERE = os.path.dirname(os.path.abspath(__file__))
STEP = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "p1s-box.step")

FOOT_U, FOOT_V, R_OUT = 255.0, 227.0, 12.0
WALL = 3.0
PLATE_T = 2.0
BOX_Z0, BOX_Z1 = 2.0, 78.2
SLAB_T = 3.0
PLACE_DX, PLACE_DY = 0.5, 28.5
SCREWS = [  # centre (u, v), inward unit direction n
    ((8.0, 8.0), (+1, +1)), ((247.0, 8.0), (-1, +1)),
    ((247.0, 219.0), (-1, -1)), ((8.0, 219.0), (+1, -1)),
    ((127.5, 8.0), (0, +1)), ((127.5, 219.0), (0, -1)),
    ((8.0, 113.5), (+1, 0)), ((247.0, 113.5), (-1, 0)),
]
SCREWS = [(c, (n[0] / math.hypot(*n), n[1] / math.hypot(*n))) for c, n in SCREWS]
BOSS_R = 4.0
BOSS_FULL_Z = 22.0          # taper plane passes through (c + 4 n, z = 22)
PILOT_D = 2.6
CLEAR_D, CSK_D, CSK_DEPTH = 3.4, 6.4, 1.5
TOP_HOLE_D = 6.35

# printer / process
BED_X = (0.5, 255.5)        # usable placement window on the P1S plate
BED_Y = (28.5, 255.5)
BED_Z_MAX = 256.0
BED_XY_MAX = 256.0          # physical plate size
EXCL_X, EXCL_Y = 18.0, 28.0  # front-left exclusion corner
MAX_OVERHANG = 45.0         # degrees from vertical
OVERHANG_TOL = 0.5
TAPER_TOL = 0.01            # the boss tapers must be exactly 45 deg
MIN_THICK = 0.8             # 2 perimeters of a 0.4 nozzle
MIN_GAP = 0.8
MIN_EDGE_ANGLE = 45.0       # material angle below this = knife edge

# sampling (deterministic)
AREA_SAMPLE_EDGE = 10.0     # max triangle edge for area samples
EDGE_SAMPLE_STEP = 1.5      # spacing of near-edge samples
EDGE_INSET = 0.05           # near-edge samples sit this far inside the face
RAY_START = 1e-4
COARSE_G = 2.0              # support-scan grid over the whole footprint (offset 0.25 so no ray grazes a face)
FINE_G = 0.25               # support-scan grid in a window around each screw

results = []


def report(ok, name, measured):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {measured}")


def note(kind, name, measured):
    print(f"{kind}  {name}: {measured}")


# ----------------------------------------------------------------------------- vectors
def vsub(a, b): return (a[0] - b[0], a[1] - b[1], a[2] - b[2])
def vadd(a, b): return (a[0] + b[0], a[1] + b[1], a[2] + b[2])
def vmul(a, s): return (a[0] * s, a[1] * s, a[2] * s)
def vdot(a, b): return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
def vcross(a, b): return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
def vlen(a): return math.sqrt(vdot(a, a))


def vunit(a):
    L = vlen(a)
    return (a[0] / L, a[1] / L, a[2] / L) if L > 1e-12 else (0.0, 0.0, 0.0)


def angle_deg(a, b):
    return math.degrees(math.acos(max(-1.0, min(1.0, vdot(vunit(a), vunit(b))))))


def fmt(p, nd=3):
    return "(" + ", ".join(f"{x:.{nd}f}" for x in p) + ")"


# ----------------------------------------------------------------------------- kernel helpers
def to_design(solid):
    """World (STEP, Y-up) -> design frame, baked into the geometry (no location)."""
    rot = gp_Trsf()
    rot.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), math.pi / 2)
    tr = gp_Trsf()
    tr.SetTranslation(gp_Vec(-PLACE_DX, -PLACE_DY, 0))
    shp = BRepBuilderAPI_Transform(solid.wrapped, rot, True).Shape()
    shp = BRepBuilderAPI_Transform(shp, tr, True).Shape()
    return Solid(topods_solid(shp))


def volume_of(shape):
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    return g.Mass()


class FaceInfo:
    def __init__(self, idx, face):
        self.idx = idx
        self.b3d = face
        self.w = face.wrapped
        self.ad = BRepAdaptor_Surface(self.w)
        self.kind = self.ad.GetType()
        self.rev = self.w.Orientation() == TopAbs_REVERSED
        self.sas = ShapeAnalysis_Surface(BRep_Tool.Surface_s(self.w))
        self.cls = BRepTopAdaptor_FClass2d(self.w, 1e-7)
        self.area = face.area
        self.samples = []       # (point, outward normal, is_edge_sample)

    def kind_name(self):
        return {GeomAbs_Plane: "plane", GeomAbs_Cylinder: "cylinder", GeomAbs_Cone: "cone"}.get(self.kind, "other")

    def eval(self, u, v):
        p, d1, d2 = gp_Pnt(), gp_Vec(), gp_Vec()
        self.ad.D1(u, v, p, d1, d2)
        n = vunit(vcross((d1.X(), d1.Y(), d1.Z()), (d2.X(), d2.Y(), d2.Z())))
        if self.rev:
            n = vmul(n, -1.0)
        return (p.X(), p.Y(), p.Z()), n

    def uv_of(self, p):
        uv = self.sas.ValueOfUV(gp_Pnt(*p), 1e-6)
        return uv.X(), uv.Y()

    def inside(self, u, v):
        return self.cls.Perform(gp_Pnt2d(u, v), True) == TopAbs_IN


def area_samples(fi):
    """Centroids of the face triangulation, long triangles bisected (uses UV nodes only)."""
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(fi.w, loc)
    if tri is None:
        return
    uvs = [None] + [(tri.UVNode(i).X(), tri.UVNode(i).Y()) for i in range(1, tri.NbNodes() + 1)]
    stack = []
    for i in range(1, tri.NbTriangles() + 1):
        a, b, c = tri.Triangle(i).Get()
        stack.append((uvs[a], uvs[b], uvs[c]))
    while stack:
        t = stack.pop()
        pts = [fi.eval(*uv)[0] for uv in t]
        lens = [vlen(vsub(pts[(k + 1) % 3], pts[k])) for k in range(3)]
        k = max(range(3), key=lambda j: lens[j])
        if lens[k] > AREA_SAMPLE_EDGE:
            a, b, c = t[k], t[(k + 1) % 3], t[(k + 2) % 3]
            m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            stack.append((a, m, c))
            stack.append((m, b, c))
            continue
        cu = (t[0][0] + t[1][0] + t[2][0]) / 3
        cv = (t[0][1] + t[1][1] + t[2][1]) / 3
        p, n = fi.eval(cu, cv)
        fi.samples.append((p, n, False))


class Part:
    def __init__(self, name, solid_world):
        self.name = name
        self.world = solid_world
        self.solid = to_design(solid_world)
        self.w = self.solid.wrapped
        BRepMesh_IncrementalMesh(self.w, 0.05, False, 0.3, False)
        self.faces = [FaceInfo(i, f) for i, f in enumerate(self.solid.faces())]
        self.edge_faces = {}
        for fi in self.faces:
            for e in fi.b3d.edges():
                self.edge_faces.setdefault(e, []).append(fi)
        self.isect = IntCurvesFace_ShapeIntersector()
        self.isect.Load(self.w, 1e-7)
        self.classifier = BRepClass3d_SolidClassifier(self.w)
        bb = self.solid.bounding_box()
        self.bbmin = (bb.min.X, bb.min.Y, bb.min.Z)
        self.bbmax = (bb.max.X, bb.max.Y, bb.max.Z)
        self.ray_max = vlen(vsub(self.bbmax, self.bbmin)) + 1.0
        self.edge_recs = []     # per shared edge: dict(material, kind, faces, p, edge)
        self._sample()
        self._edges()

    # -- sampling ------------------------------------------------------------
    def _sample(self):
        for fi in self.faces:
            area_samples(fi)
        for e, flist in self.edge_faces.items():
            if BRep_Tool.Degenerated_s(e.wrapped):
                continue
            cv = BRepAdaptor_Curve(e.wrapped)
            t0, t1 = cv.FirstParameter(), cv.LastParameter()
            n_seg = max(3, int(math.ceil(e.length / EDGE_SAMPLE_STEP)))
            for k in range(n_seg):
                t = t0 + (t1 - t0) * (k + 0.5) / n_seg
                pp, tv = gp_Pnt(), gp_Vec()
                cv.D1(t, pp, tv)
                p = (pp.X(), pp.Y(), pp.Z())
                tan = vunit((tv.X(), tv.Y(), tv.Z()))
                for fi in flist:
                    _, n0 = fi.eval(*fi.uv_of(p))
                    d = vunit(vcross(n0, tan))
                    for sgn in (1.0, -1.0):
                        q = vadd(p, vmul(d, sgn * EDGE_INSET))
                        u, v = fi.uv_of(q)
                        if fi.inside(u, v):
                            ps, ns = fi.eval(u, v)
                            fi.samples.append((ps, ns, True))

    # -- dihedral angles -----------------------------------------------------
    def state(self, p):
        self.classifier.Perform(gp_Pnt(*p), 1e-7)
        return self.classifier.State()

    def _edges(self):
        for e, flist in self.edge_faces.items():
            if len(flist) != 2 or BRep_Tool.Degenerated_s(e.wrapped):
                continue
            cv = BRepAdaptor_Curve(e.wrapped)
            t0, t1 = cv.FirstParameter(), cv.LastParameter()
            worst = None
            for frac in (0.2, 0.5, 0.8):
                pp = cv.Value(t0 + (t1 - t0) * frac)
                p = (pp.X(), pp.Y(), pp.Z())
                n1 = flist[0].eval(*flist[0].uv_of(p))[1]
                n2 = flist[1].eval(*flist[1].uv_of(p))[1]
                ang = angle_deg(n1, n2)
                if ang < 1.0:
                    rec = dict(material=180.0, kind="smooth")
                else:
                    b = vunit(vsub(n1, n2))
                    s1 = self.state(vadd(p, vmul(b, 0.01)))
                    s2 = self.state(vadd(p, vmul(b, -0.01)))
                    if s1 == TopAbs_OUT and s2 == TopAbs_OUT:
                        rec = dict(material=180.0 - ang, kind="convex")
                    elif s1 == TopAbs_IN and s2 == TopAbs_IN:
                        rec = dict(material=180.0 + ang, kind="concave")
                    else:
                        rec = dict(material=float("nan"), kind="ambiguous")
                rec.update(p=p, faces=flist, edge=e)
                if worst is None or rec["kind"] == "ambiguous" or (
                        worst["kind"] != "ambiguous" and rec["material"] < worst["material"]):
                    worst = rec
            self.edge_recs.append(worst)

    # -- rays ----------------------------------------------------------------
    def first_hit(self, p, d):
        self.isect.Perform(gp_Lin(gp_Pnt(*p), gp_Dir(*d)), RAY_START, self.ray_max)
        n = self.isect.NbPnt()
        if n == 0:
            return None
        return min(self.isect.WParameter(i) for i in range(1, n + 1))

    def columns(self, us, vs):
        """Vertical (design Z) ray per (u, v); returns {(i, j): [(z_in, z_out), ...]} and #odd."""
        out, odd = {}, 0
        z0 = self.bbmin[2] - 1.0
        for i, u in enumerate(us):
            for j, v in enumerate(vs):
                self.isect.Perform(gp_Lin(gp_Pnt(u, v, z0), gp_Dir(0, 0, 1)), 0.0, self.bbmax[2] - z0 + 1.0)
                n = self.isect.NbPnt()
                if n == 0:
                    out[(i, j)] = []
                    continue
                zs = sorted(z0 + self.isect.WParameter(k) for k in range(1, n + 1))
                if n % 2:
                    odd += 1
                    out[(i, j)] = None
                    continue
                out[(i, j)] = [(zs[k], zs[k + 1]) for k in range(0, n, 2)]
        return out, odd


def grid(lo, hi, g, off):
    n = int(math.floor((hi - lo - off) / g)) + 1
    return [lo + off + k * g for k in range(n)]


def support_scan(cols, ni, nj, g, up, z_bed):
    """Print-height intervals per column; a start above the bed must have material in an
    8-neighbour column 0.98*g lower (true for any face <= 45 deg from vertical; fails for
    ceilings, bridges, mid-air islands and overhangs steeper than ~55 deg).
    Returns (#starts above bed, unsupported list[(i, j, h)])."""
    def to_h(iv):
        a, b = (iv[0] - z_bed) * up, (iv[1] - z_bed) * up
        return (min(a, b), max(a, b))
    hcols = {k: (None if v is None else [to_h(iv) for iv in v]) for k, v in cols.items()}
    starts, bad = 0, []
    for (i, j), ivs in hcols.items():
        if not ivs or i in (0, ni - 1) or j in (0, nj - 1):
            continue
        for (h0, h1) in ivs:
            if h0 <= 1e-6:
                continue
            starts += 1
            need = max(h0 - 0.98 * g, 0.0)
            ok = False
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    if di == 0 and dj == 0:
                        continue
                    nb = hcols.get((i + di, j + dj))
                    if nb and any(a <= need + 1e-9 and b >= need - 1e-9 for a, b in nb):
                        ok = True
                        break
                if ok:
                    break
            if not ok:
                bad.append((i, j, h0))
    return starts, bad


def overhang_census(part, down, bed_h_of):
    """Per face: steepest overhang (deg from vertical) over its samples.  0 = vertical or
    up-facing, 90 = flat ceiling.  Faces lying on the bed are skipped."""
    rows = []
    for fi in part.faces:
        if not fi.samples:
            rows.append((fi, None, False))
            continue
        worst, on_bed = 0.0, True
        for p, n, _ in fi.samples:
            c = vdot(n, down)
            ov = 90.0 - math.degrees(math.acos(max(-1.0, min(1.0, c)))) if c > 0 else 0.0
            worst = max(worst, ov)
            if not (c > 1.0 - 1e-9 and abs(bed_h_of(p)) < 1e-6):
                on_bed = False
        rows.append((fi, worst, on_bed))
    return rows


def thickness_scan(part):
    """Inward-normal ray thickness and outward-normal air gap at every sample."""
    thick, gap = [], []
    for fi in part.faces:
        for p, n, _ in fi.samples:
            t = part.first_hit(p, vmul(n, -1.0))
            if t is not None:
                thick.append((t, p, fi))
            gdist = part.first_hit(p, n)
            if gdist is not None:
                gap.append((gdist, p, fi))
    return thick, gap


def near_screw(p, radius):
    return any(math.hypot(p[0] - c[0], p[1] - c[1]) <= radius for c, _ in SCREWS)


# ============================================================================= main
def main():
    t_start = time.time()
    print(f"check_print.py  file={STEP}")
    asm = import_step(STEP)
    kids = list(asm.children)
    labels = [k.label for k in kids]
    report(asm.label == "P1S Project Box" and sorted(labels) == ["Box", "Floor Plate"],
           "structure: assembly 'P1S Project Box' with children 'Floor Plate' + 'Box'",
           f"assembly='{asm.label}', children={labels}")
    by = {k.label: k for k in kids}
    if "Box" not in by or "Floor Plate" not in by:
        print("FAIL  cannot continue without both parts")
        return 1
    n_solids = {k: len(by[k].solids()) for k in by}
    report(all(v == 1 for v in n_solids.values()), "each part is exactly one solid", str(n_solids))
    box_w, plate_w = by["Box"].solids()[0], by["Floor Plate"].solids()[0]
    valid = {k: BRepCheck_Analyzer(s.wrapped).IsValid() for k, s in (("Box", box_w), ("Floor Plate", plate_w))}
    report(all(valid.values()), "BRepCheck validity", str(valid))

    # ---- world placement / bed fit --------------------------------------------------
    exp = {"Floor Plate": ((0.5, 0.0, -255.5), (255.5, 2.0, -28.5)),
           "Box": ((0.5, 2.0, -255.5), (255.5, 78.2, -28.5))}
    for name, s in (("Floor Plate", plate_w), ("Box", box_w)):
        bb = s.bounding_box()
        mn, mx = (bb.min.X, bb.min.Y, bb.min.Z), (bb.max.X, bb.max.Y, bb.max.Z)
        dev = max(max(abs(mn[i] - exp[name][0][i]), abs(mx[i] - exp[name][1][i])) for i in range(3))
        report(dev <= 1e-3, f"world bbox {name}", f"min={fmt(mn)} max={fmt(mx)} max dev={dev:.2e} (tol 1e-3)")
        bx, by_ = (mn[0], mx[0]), (-mx[2], -mn[2])      # bed X = world X, bed Y = -world Z
        height = mx[1] - mn[1]
        margins = [round(m, 6) + 0.0 for m in
                   (bx[0] - BED_X[0], BED_X[1] - bx[1], by_[0] - BED_Y[0], BED_Y[1] - by_[1])]
        edge = [round(m, 6) + 0.0 for m in (bx[0], BED_XY_MAX - bx[1], by_[0], BED_XY_MAX - by_[1])]
        clear_excl = not (bx[0] < EXCL_X and by_[0] < EXCL_Y)
        ok = min(margins) >= -1e-3 and clear_excl and height <= BED_Z_MAX
        report(ok, f"bed fit {name} (usable X {BED_X[0]}..{BED_X[1]}, Y {BED_Y[0]}..{BED_Y[1]}, Z<={BED_Z_MAX:g})",
               f"bed X {bx[0]:.3f}..{bx[1]:.3f}, bed Y {by_[0]:.3f}..{by_[1]:.3f}, height {height:.3f}; "
               f"slack inside usable window L/R/front/back = {margins[0]:.3f}/{margins[1]:.3f}/{margins[2]:.3f}/{margins[3]:.3f}; "
               f"distance to the {BED_XY_MAX:g} mm plate edge L/R/front/back = {edge[0]:.3f}/{edge[1]:.3f}/{edge[2]:.3f}/{edge[3]:.3f}; "
               f"clear of exclusion corner={clear_excl}")
        if min(margins) < 3.0:
            note("WARN", f"bed margin {name} (design)",
                 f"slack {min(margins):.3f} mm in the usable window, {min(edge[0], edge[1], edge[3]):.3f} mm to the plate edge "
                 f"- one exact position only, no room for a skirt or brim")

    # ---- separate, touching, not interpenetrating -------------------------------------
    common = volume_of(BRepAlgoAPI_Common(box_w.wrapped, plate_w.wrapped).Shape())
    dist = BRepExtrema_DistShapeShape(box_w.wrapped, plate_w.wrapped).Value()
    report(abs(common) <= 1e-3 and dist <= 1e-6, "parts separate, touching, no interpenetration",
           f"common volume={common:.6f} mm3 (tol 1e-3), min distance={dist:.2e} mm")

    box, plate = Part("Box", box_w), Part("Floor Plate", plate_w)
    note("INFO", "volumes", f"Box {volume_of(box.w):.1f} mm3, Floor Plate {volume_of(plate.w):.1f} mm3; "
         f"faces {len(box.faces)}/{len(plate.faces)}; samples "
         f"{sum(len(f.samples) for f in box.faces)}/{sum(len(f.samples) for f in plate.faces)}")
    unsampled = [(p.name, f.idx) for p in (box, plate) for f in p.faces if not f.samples]
    report(not unsampled, "every face sampled", f"unsampled faces={unsampled}")

    # ================================================================== BOX overhangs
    down_box = (0.0, 0.0, 1.0)                  # print-up = design -Z

    def box_h(p): return BOX_Z1 - p[2]
    rows = overhang_census(box, down_box, box_h)
    bed_faces = [fi for fi, ov, on_bed in rows if on_bed]
    report(len(bed_faces) == 1 and bed_faces[0].kind == GeomAbs_Plane,
           "Box bed face (top slab outer face, design z=78.2)",
           f"{len(bed_faces)} face(s) on the bed, area={sum(f.area for f in bed_faces):.1f} mm2")
    steep = [(fi, ov) for fi, ov, on_bed in rows if ov is not None and not on_bed and ov > MAX_OVERHANG + OVERHANG_TOL]
    down_facing = [(fi, ov) for fi, ov, on_bed in rows if ov is not None and not on_bed and ov > 1e-6]
    worst = max([ov for _, ov in down_facing], default=0.0)
    desc = "; ".join(f"face#{fi.idx} {fi.kind_name()} {ov:.2f}deg at {fmt(fi.samples[0][0], 1)}" for fi, ov in steep[:6])
    report(not steep, f"Box overhang census (upside down): faces steeper than {MAX_OVERHANG}+{OVERHANG_TOL} deg",
           f"{len(steep)} of {len(box.faces)} faces; {len(down_facing)} down-facing faces, steepest {worst:.4f} deg"
           + (f" -> {desc}" if steep else ""))

    tapers = [(fi, ov) for fi, ov in down_facing if fi.kind == GeomAbs_Plane]
    dev = max([abs(ov - 45.0) for _, ov in tapers], default=float("nan"))
    report(len(tapers) == 8 and len(down_facing) == 8 and dev <= TAPER_TOL,
           "Box boss tapers: 8 planar faces at exactly 45 deg",
           f"{len(tapers)} inclined planar faces (of {len(down_facing)} down-facing), max |angle-45|={dev:.2e} deg (tol {TAPER_TOL})")

    # taper plane position + ends on a wall (lowest printed point lies on a concave wall edge)
    pos_dev, wall_dev, n_wall_ok, zmax_list = 0.0, 0.0, 0, []
    for fi, _ in tapers:
        cen = fi.b3d.center()
        c, n = min(SCREWS, key=lambda s: math.hypot(cen.X - s[0][0], cen.Y - s[0][1]))
        p_in = (c[0] + BOSS_R * n[0], c[1] + BOSS_R * n[1])
        for vtx in fi.b3d.vertices():
            val = vtx.Z + (vtx.X - p_in[0]) * n[0] + (vtx.Y - p_in[1]) * n[1]
            pos_dev = max(pos_dev, abs(val - BOSS_FULL_Z))
        z_top = max(e.bounding_box().max.Z for e in fi.b3d.edges())
        z_min = min(e.bounding_box().min.Z for e in fi.b3d.edges())
        zmax_list.append(z_top)
        pos_dev = max(pos_dev, abs(z_min - BOSS_FULL_Z))
        z_wall = None
        for rec in box.edge_recs:
            if fi in rec["faces"] and rec["kind"] == "concave" and abs(rec["material"] - 225.0) < 0.5:
                other = rec["faces"][0] if rec["faces"][1] is fi else rec["faces"][1]
                vertical = all(abs(nn[2]) < 1e-6 for _, nn, _ in other.samples)
                if vertical:
                    zz = rec["edge"].bounding_box().max.Z
                    z_wall = zz if z_wall is None else max(z_wall, zz)
        if z_wall is not None:
            n_wall_ok += 1
            wall_dev = max(wall_dev, abs(z_wall - z_top))
        else:
            wall_dev = float("inf")
    report(len(tapers) == 8 and pos_dev <= 1e-3, "Box taper planes pass through (c+4n, z=22): boss full-section z=2..22",
           f"max deviation {pos_dev:.2e} mm (tol 1e-3)")
    report(n_wall_ok == len(tapers) == 8 and wall_dev <= 1e-3,
           "Box tapers end on a wall (first printed point of each taper is on a concave 225 deg wall edge)",
           f"{n_wall_ok}/8 tapers, max gap between taper start and wall edge {wall_dev:.2e} mm; "
           f"taper tops at design z = {sorted(set(round(z, 4) for z in zmax_list))}")

    # ---- independent support scan (vertical rays) -------------------------------------
    us, vs = grid(0.0, FOOT_U, COARSE_G, 0.25), grid(0.0, FOOT_V, COARSE_G, 0.25)
    cols, odd = box.columns(us, vs)
    starts, bad = support_scan(cols, len(us), len(vs), COARSE_G, -1.0, BOX_Z1)
    n_cols, odd_tot, starts_tot, bad_tot = len(cols), odd, starts, [(us[i], vs[j], h) for i, j, h in bad]
    slab = [iv[-1][1] - iv[-1][0] for iv in cols.values() if iv and len(iv) >= 1 and iv[-1][1] > BOX_Z1 - 1e-6 and iv[-1][0] > BOX_Z0 + 1e-6]
    for c, _ in SCREWS:
        wu = [c[0] + (k + 0.5) * FINE_G for k in range(-30, 30)]
        wv = [c[1] + (k + 0.5) * FINE_G for k in range(-30, 30)]
        wc, wodd = box.columns(wu, wv)
        s, b = support_scan(wc, len(wu), len(wv), FINE_G, -1.0, BOX_Z1)
        n_cols += len(wc); odd_tot += wodd; starts_tot += s
        bad_tot += [(wu[i], wv[j], h) for i, j, h in b]
    report(not bad_tot and odd_tot == 0,
           f"Box support scan ({COARSE_G:g} mm grid + {FINE_G:g} mm grid at the 8 bosses): starts above the bed with nothing beneath",
           f"{len(bad_tot)} unsupported of {starts_tot} above-bed starts, {n_cols} columns, {odd_tot} ambiguous"
           + (f"; first at (u,v,print h)={fmt(bad_tot[0], 2)}" if bad_tot else ""))
    if slab:
        report(abs(min(slab) - SLAB_T) <= 1e-3 and abs(max(slab) - SLAB_T) <= 1e-3, "Box top slab thickness (vertical rays)",
               f"min {min(slab):.4f} max {max(slab):.4f} over {len(slab)} columns (spec {SLAB_T})")

    # ================================================================== PLATE overhangs
    for tag, down, hfun, bed_z in (("A: countersink face z=0 on the bed", (0.0, 0.0, -1.0), lambda p: p[2], 0.0),
                                   ("B: box-mating face z=2 on the bed", (0.0, 0.0, 1.0), lambda p: PLATE_T - p[2], PLATE_T)):
        rows = overhang_census(plate, down, hfun)
        bed_faces = [fi for fi, ov, on_bed in rows if on_bed]
        steep = [(fi, ov) for fi, ov, on_bed in rows if ov is not None and not on_bed and ov > MAX_OVERHANG + OVERHANG_TOL]
        dfc = [(fi, ov) for fi, ov, on_bed in rows if ov is not None and not on_bed and ov > 1e-6]
        worst = max([ov for _, ov in dfc], default=0.0)
        kinds = sorted(set(fi.kind_name() for fi, _ in dfc))
        report(not steep and len(bed_faces) == 1,
               f"Plate overhang census, orientation {tag}",
               f"{len(steep)} faces steeper than {MAX_OVERHANG}+{OVERHANG_TOL} deg; {len(dfc)} down-facing faces {kinds}, "
               f"steepest {worst:.4f} deg; bed face area {sum(f.area for f in bed_faces):.1f} mm2")
    cone_ov = [ov for fi, ov, _ in overhang_census(plate, (0.0, 0.0, -1.0), lambda p: p[2]) if fi.kind == GeomAbs_Cone]
    report(len(cone_ov) == 8 and all(abs(o - 45.0) <= TAPER_TOL for o in cone_ov),
           "Plate countersinks: 8 cones, 45 deg half-angle (support-free in either orientation)",
           f"{len(cone_ov)} cones, overhang in orientation A {min(cone_ov, default=0):.4f}..{max(cone_ov, default=0):.4f} deg")
    pn, podd, pbadA, pbadB, pstartsA, pstartsB = 0, 0, [], [], 0, 0
    scans = [(grid(0.0, FOOT_U, 2 * COARSE_G, 0.25), grid(0.0, FOOT_V, 2 * COARSE_G, 0.25), 2 * COARSE_G)]
    scans += [([c[0] + (k + 0.5) * FINE_G for k in range(-20, 20)], [c[1] + (k + 0.5) * FINE_G for k in range(-20, 20)], FINE_G)
              for c, _ in SCREWS]
    for su, sv, g in scans:
        pc, o = plate.columns(su, sv)
        pn += len(pc); podd += o
        s, b = support_scan(pc, len(su), len(sv), g, 1.0, 0.0)
        pstartsA += s; pbadA += b
        s, b = support_scan(pc, len(su), len(sv), g, -1.0, PLATE_T)
        pstartsB += s; pbadB += b
    report(not pbadA and not pbadB and podd == 0, "Plate support scan, both orientations",
           f"unsupported A={len(pbadA)} of {pstartsA} above-bed starts, B={len(pbadB)} of {pstartsB}; {pn} columns, {podd} ambiguous")

    # ================================================================== thickness / gaps
    bt, bg = thickness_scan(box)
    t_min = min(bt, key=lambda r: r[0])
    report(t_min[0] >= MIN_THICK, f"Box minimum thickness (inward-normal rays, {len(bt)} samples) >= {MIN_THICK}",
           f"min {t_min[0]:.4f} mm at {fmt(t_min[1], 2)} on face#{t_min[2].idx} {t_min[2].kind_name()}")
    walls = [t for t, p, fi in bt if fi.kind in (GeomAbs_Plane, GeomAbs_Cylinder) and abs(p[2] - 50.0) < 20.0
             and all(abs(nn[2]) < 1e-6 for _, nn, _ in fi.samples[:1])]
    ring = [t for t, p, fi in bt if fi.kind == GeomAbs_Cylinder and near_screw(p, PILOT_D / 2 + 0.01) and p[2] < 18.0]
    report(bool(walls) and abs(min(walls) - WALL) <= 1e-3, "Box wall thickness above the bosses (design z 30..70)",
           f"min {min(walls, default=float('nan')):.4f} mm over {len(walls)} samples (spec {WALL})")
    report(bool(ring) and min(ring) >= MIN_THICK, "Box plastic around each pilot hole",
           f"min {min(ring, default=float('nan')):.4f} mm over {len(ring)} samples (spec ring {BOSS_R - PILOT_D / 2:.2f})")
    g_min = min(bg, key=lambda r: r[0])
    report(g_min[0] >= MIN_GAP, f"Box minimum air gap (outward-normal rays) >= {MIN_GAP}",
           f"min {g_min[0]:.4f} mm at {fmt(g_min[1], 2)} on face#{g_min[2].idx} {g_min[2].kind_name()}")

    pt, pg = thickness_scan(plate)
    csk_zone = CSK_D / 2 + 0.1
    outside = [r for r in pt if not near_screw(r[1], csk_zone)]
    inside = [r for r in pt if near_screw(r[1], csk_zone)]
    o_min = min(outside, key=lambda r: r[0])
    report(o_min[0] >= MIN_THICK, f"Plate minimum thickness away from the countersinks ({len(outside)} samples) >= {MIN_THICK}",
           f"min {o_min[0]:.4f} mm at {fmt(o_min[1], 2)}")
    lands = [fi for fi in plate.faces if fi.kind == GeomAbs_Cylinder and abs(fi.ad.Cylinder().Radius() - CLEAR_D / 2) < 1e-6]
    land_h = [fi.b3d.bounding_box().max.Z - fi.b3d.bounding_box().min.Z for fi in lands]
    i_min = min(inside, key=lambda r: r[0])
    spec_land = PLATE_T - CSK_DEPTH
    ok_land = len(lands) == 8 and all(abs(h - spec_land) <= 1e-3 for h in land_h)
    report(ok_land, "Plate countersink land matches the spec (plate 2.0 - countersink 1.5)",
           f"{len(lands)} lands, height {min(land_h, default=0):.4f}..{max(land_h, default=0):.4f} mm; "
           f"thinnest ray thickness inside countersink zones {i_min[0]:.4f} mm at {fmt(i_min[1], 2)}")
    if min(land_h, default=1.0) < MIN_THICK or i_min[0] < MIN_THICK:
        thin = sum(1 for r in inside if r[0] < MIN_THICK)
        note("WARN", f"Plate countersink land thinner than {MIN_THICK} mm (spec-inherent, design)",
             f"land {min(land_h, default=0):.3f} mm under each screw head; {thin} samples below {MIN_THICK} mm, all within "
             f"{csk_zone:.1f} mm of a screw axis")
    pg_min = min(pg, key=lambda r: r[0])
    report(pg_min[0] >= MIN_GAP, f"Plate minimum air gap >= {MIN_GAP}",
           f"min {pg_min[0]:.4f} mm at {fmt(pg_min[1], 2)}")

    # ================================================================== knife edges / slivers
    for part in (box, plate):
        recs = part.edge_recs
        amb = [r for r in recs if r["kind"] == "ambiguous"]
        sharp = [r for r in recs if r["kind"] != "ambiguous" and r["material"] < MIN_EDGE_ANGLE - OVERHANG_TOL]
        mn = min((r for r in recs if r["kind"] != "ambiguous"), key=lambda r: r["material"])
        conc = sorted(set(round(r["material"], 2) for r in recs if r["kind"] == "concave"))
        conv = sorted(set(round(r["material"], 2) for r in recs if r["kind"] == "convex"))
        report(not sharp and not amb, f"{part.name} knife edges (material angle < {MIN_EDGE_ANGLE} deg)",
               f"{len(sharp)} sharp, {len(amb)} ambiguous of {len(recs)} shared edges; smallest material angle "
               f"{mn['material']:.2f} deg at {fmt(mn['p'], 2)}; convex angles {conv}; concave angles {conc}")
        e_len = min(e.length for e in part.edge_faces)
        f_area = min(fi.area for fi in part.faces)
        report(e_len >= 0.1 and f_area >= 0.1, f"{part.name} sliver faces/edges",
               f"shortest edge {e_len:.4f} mm, smallest face {f_area:.4f} mm2 (tol 0.1)")

    # ================================================================== holes relevant to printing
    def cyl_axes(part, radius):
        out = []
        for fi in part.faces:
            if fi.kind == GeomAbs_Cylinder and abs(fi.ad.Cylinder().Radius() - radius) < 1e-6:
                ax = fi.ad.Cylinder().Axis()
                bb = fi.b3d.bounding_box()
                out.append((ax.Location().X(), ax.Location().Y(), abs(ax.Direction().Z()), bb.min.Z, bb.max.Z))
        return out
    pil, clr, top = cyl_axes(box, PILOT_D / 2), cyl_axes(plate, CLEAR_D / 2), cyl_axes(box, TOP_HOLE_D / 2)
    coax = max((min(math.hypot(p[0] - q[0], p[1] - q[1]) for q in clr) for p in pil), default=float("inf")) if clr else float("inf")
    vertical = all(a[2] > 1.0 - 1e-9 for a in pil + clr + top)
    report(len(pil) == 8 and len(clr) == 8 and coax <= 1e-3 and vertical
           and all(abs(p[3] - BOX_Z0) < 1e-3 and abs(p[4] - 18.0) < 1e-3 for p in pil),
           f"screw holes: 8 pilots d{PILOT_D:g} (z 2..18) coaxial with 8 plate holes d3.4, all vertical in print",
           f"pilots={len(pil)}, plate holes={len(clr)}, max axis offset={coax:.2e} mm, "
           f"pilot z={sorted(set((round(p[3], 3), round(p[4], 3)) for p in pil))}")
    report(len(top) == 12 and all(abs(t[3] - (BOX_Z1 - SLAB_T)) < 1e-3 and abs(t[4] - BOX_Z1) < 1e-3 for t in top),
           "top slab: 12 vertical through holes d6.35", f"{len(top)} holes, z={sorted(set((round(t[3], 3), round(t[4], 3)) for t in top))}")
    if top:
        note("WARN", "1/4 in holes are modelled at nominal size on the first layer (design)",
             f"d={TOP_HOLE_D} mm exactly, no printing clearance")

    n_fail = results.count(False)
    print(f"SUMMARY  {len(results) - n_fail} passed, {n_fail} failed, {time.time() - t_start:.1f} s")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
