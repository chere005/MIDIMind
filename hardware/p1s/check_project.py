r"""Independent check of the Bambu Studio print project p1s-box.3mf (units: mm).

Measures the delivered file only: container, scene, meshes, resolved transforms, stored settings.
Then lets the installed Bambu Studio CLI (a) write a reference project from two trivial cubes, to compare
the structure against, and (b) slice the delivered project, to prove it is usable, and compares that
g-code with the delivered folder "sliced".

Usage:  .venv\Scripts\python.exe -B check_project.py
Prints one PASS/FAIL line per check with the measured value; exit code 1 if any check fails.
NOTE lines are measurements about the required setup itself (it is followed, but it does not do all it is
meant to); they never change the exit code.  The required setup is the table OBJECTS and the constants below.

Frames: the project and the slicer work in bed coordinates.  The P1S preset has extruder_offset 0x2, and
Bambu Studio writes g-code coordinates = bed coordinates - extruder offset, so g-code Y is 2 less than bed Y.
The start g-code's purge line is written in g-code coordinates.
Scratch files go to _check_project_tmp next to this script and are removed permanently at the end.
"""
import hashlib
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
HERE = Path(__file__).resolve().parent
PROJECT = HERE / "p1s-box.3mf"
SLICED = HERE / "sliced"
TMP = HERE / "_check_project_tmp"

STUDIO = Path(r"C:\Program Files\Bambu Studio")
EXE = STUDIO / "bambu-studio.exe"
PROFILES = STUDIO / "resources" / "profiles" / "BBL"

# ---- spec numbers -------------------------------------------------------------------------------
PRINTER = "Bambu Lab P1S 0.4 nozzle"
PROCESS = "0.20mm Standard @BBL X1C"
FILAMENT = "Bambu PLA Matte @BBL P1S 0.4 nozzle"
COLOUR = "#F99963"
BED_TYPE = "Textured PEI Plate"
BED = 256.0

LENGTH, WIDTH, CORNER_R = 255.0, 227.0, 12.0
BOX_H, PLATE_T, TOP_T = 76.2, 2.0, 3.0
TOP_HOLE_D, TOP_PITCH, TOP_COLS, TOP_ROWS = 6.35, 63.5, 4, 3
SCREW_INSET, PILOT_D, PILOT_DEPTH = 8.0, 2.6, 16.0
CLEAR_D, SINK_D, SINK_DEPTH = 3.4, 6.4, 1.5
X0, X1, Y0, Y1 = 0.5, 255.5, 28.5, 255.5          # required footprint, bed-local
CX, CY = 128.0, 142.0
PURGE_HALF_WIDTH = 0.4                              # purge lines are about 0.8 wide
EXCLUDE = (18.0, 28.0)                              # excluded front-left corner X 0..18, Y 0..28

# name, height, volume, required per-object settings (besides the filament number "extruder")
OBJECTS = [
    ("Box", BOX_H, 388820.2, {"wall_loops": "4", "brim_type": "no_brim"}),
    ("Floor Plate", PLATE_T, 115253.1, {"sparse_infill_density": "100%", "brim_type": "no_brim"}),
]

# ---- tolerances ---------------------------------------------------------------------------------
TOL_POS = 1e-3          # footprint position / size of the mesh
TOL_VOL = 0.002         # volume, relative
TOL_AREA = 0.0005       # flat face areas, relative
TOL_R = 0.002           # hole vertex radius: spread and deviation from nominal
TOL_SAG = 0.01          # largest chord sagitta on a hole
MIN_SIDES = 32          # facets round a hole
TOL_DET = 1e-9          # determinant / orthonormality of transforms
TOL_GCODE_EDGE = 0.05   # extruded edge (centreline + half line width) against the footprint
TOL_GCODE_CMP = 1e-3    # my g-code against the delivered g-code: bounds and max Z
TOL_GCODE_VOL = 1e-4    # my g-code against the delivered g-code: extruded volume, relative
BOSS_REACH = 9.5        # sparse infill this close to a screw axis belongs to a screw boss

CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
PROD = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}"
PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
PKG_CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
REL_MODEL = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"

results = []


def check(name, ok, measured):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {measured}")
    return bool(ok)


def note(name, measured):
    print(f"NOTE  {name}: {measured}")


def guarded(section, fn, *args):
    """A crash inside a section is one failed check, not a silent abort."""
    try:
        return fn(*args)
    except Exception as exc:        # noqa: BLE001
        check(f"{section}: ran to completion", False, f"{type(exc).__name__}: {exc}")
        return None


# ---- small helpers ------------------------------------------------------------------------------
def outline_area():
    return LENGTH * WIDTH - (4 - math.pi) * CORNER_R ** 2


def top_holes():
    return [(CX + (i - (TOP_COLS - 1) / 2) * TOP_PITCH, CY + (j - (TOP_ROWS - 1) / 2) * TOP_PITCH)
            for i in range(TOP_COLS) for j in range(TOP_ROWS)]


def screws():
    us = [X0 + SCREW_INSET, CX, X1 - SCREW_INSET]
    vs = [Y0 + SCREW_INSET, CY, Y1 - SCREW_INSET]
    return [(u, v) for u in us for v in vs if not (u == CX and v == CY)]


def parse_transform(text):
    """3MF transform 'm00 m01 m02 m10 .. m32' -> (3 rows of the linear part, translation); row vectors."""
    m = [float(v) for v in text.split()]
    if len(m) != 12:
        raise ValueError(f"transform has {len(m)} numbers")
    return (m[0:3], m[3:6], m[6:9]), m[9:12]


def apply(tr, p):
    (a, b, c), t = tr
    return (p[0] * a[0] + p[1] * b[0] + p[2] * c[0] + t[0],
            p[0] * a[1] + p[1] * b[1] + p[2] * c[1] + t[1],
            p[0] * a[2] + p[1] * b[2] + p[2] * c[2] + t[2])


def det(tr):
    (a, b, c), _ = tr
    return (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0]))


def ortho_error(tr):
    rows, _ = tr
    return max(abs(sum(rows[i][k] * rows[j][k] for k in range(3)) - (1.0 if i == j else 0.0))
               for i in range(3) for j in range(3))


def is_identity_linear(tr):
    rows, _ = tr
    return all(abs(rows[i][j] - (1.0 if i == j else 0.0)) < 1e-12 for i in range(3) for j in range(3))


def plate_cols(count):
    """Bambu Studio lays plates out in a grid of ceil(sqrt(count)) columns."""
    return max(1, math.ceil(math.sqrt(count) - 1e-9))


def flat_preset(kind, name):
    """A system preset with parents and includes merged (parent, then includes, then own values)."""
    own = json.loads((PROFILES / kind / f"{name}.json").read_text("utf-8"))
    merged = flat_preset(kind, own["inherits"]) if own.get("inherits") else {}
    for include in own.get("include", []):
        merged.update(flat_preset(kind, include))
    merged.update(own)
    return merged


def norm_value(v):
    """Config values compare equal when they only differ in number formatting ('1.0'/'1', '100'/'100%', '0.5x0.5'/'0.5,0.5')."""
    if isinstance(v, list):
        return [norm_value(x) for x in v]
    if isinstance(v, str):
        parts = re.split(r"[x,]", v) if re.fullmatch(r"-?[\d.]+([x,]-?[\d.]+)+", v) else [v]
        out = []
        for part in parts:
            try:
                out.append(repr(float(part[:-1] if part.endswith("%") else part)))
            except ValueError:
                out.append(part)
        return ",".join(out)
    return v


def studio(outdir, *args):
    """Run the Bambu Studio CLI headless (always with explicit arguments). Returns (exit code, result.json or None)."""
    outdir.mkdir(parents=True, exist_ok=True)
    run = subprocess.run([str(EXE), *args, "--arrange", "0", "--orient", "0", "--outputdir", str(outdir)],
                         stdin=subprocess.DEVNULL, capture_output=True, cwd=str(outdir), timeout=1800, creationflags=NO_WINDOW)
    result = outdir / "result.json"
    return run.returncode, (json.loads(result.read_text("utf-8")) if result.exists() else None)


# ---- reading a project --------------------------------------------------------------------------
class Mesh:
    def __init__(self, xml_bytes):
        root = ET.fromstring(xml_bytes)
        objects = root.findall(f"{CORE}resources/{CORE}object")
        self.object_count = len(objects)
        self.object_ids = [o.get("id") for o in objects]
        mesh = objects[0].find(f"{CORE}mesh")
        self.v = [(float(e.get("x")), float(e.get("y")), float(e.get("z"))) for e in mesh.iter(f"{CORE}vertex")]
        self.t = [(int(e.get("v1")), int(e.get("v2")), int(e.get("v3"))) for e in mesh.iter(f"{CORE}triangle")]
        self.extra_tri_attrs = sorted({k for e in mesh.iter(f"{CORE}triangle") for k in e.keys()} - {"v1", "v2", "v3"})


def mesh_topology(mesh):
    """Counts that describe closedness, orientation and topology of a triangle mesh."""
    n = len(mesh.v)
    bad_index = sum(1 for t in mesh.t if min(t) < 0 or max(t) >= n)
    repeated = sum(1 for a, b, c in mesh.t if a == b or b == c or a == c)
    directed = Counter(e for a, b, c in mesh.t for e in ((a, b), (b, c), (c, a)))
    dup_directed = sum(1 for k in directed.values() if k != 1)
    unpaired = sum(1 for (a, b) in directed if (b, a) not in directed)
    undirected = Counter((min(a, b), max(a, b)) for (a, b), k in directed.items() for _ in range(k))
    not_two = sum(1 for k in undirected.values() if k != 2)
    used = {i for t in mesh.t for i in t}
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for a, b, c in mesh.t:
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[find(rc)] = ra
    shells = len({find(i) for i in used})
    duplicate_points = len(mesh.v) - len(set(mesh.v))
    euler = len(used) - len(undirected) + len(mesh.t)
    return dict(bad_index=bad_index, repeated=repeated, dup_directed=dup_directed, unpaired=unpaired, not_two=not_two,
                unused=n - len(used), shells=shells, duplicate_points=duplicate_points, euler=euler)


def tri_area(a, b, c):
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    return 0.5 * math.sqrt((uy * vz - uz * vy) ** 2 + (uz * vx - ux * vz) ** 2 + (ux * vy - uy * vx) ** 2)


def signed_volume(points, tris):
    total = 0.0
    for a, b, c in tris:
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = points[a], points[b], points[c]
        total += ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)
    return total / 6.0


def flat_area(points, tris, z):
    """Area of the triangles lying in the plane Z = z, and the sign of their normals' Z (+1 up, -1 down, 0 mixed)."""
    area, up, down = 0.0, 0, 0
    for a, b, c in tris:
        pa, pb, pc = points[a], points[b], points[c]
        if abs(pa[2] - z) < 1e-4 and abs(pb[2] - z) < 1e-4 and abs(pc[2] - z) < 1e-4:
            area += tri_area(pa, pb, pc)
            nz = (pb[0] - pa[0]) * (pc[1] - pa[1]) - (pb[1] - pa[1]) * (pc[0] - pa[0])
            up += nz > 0
            down += nz < 0
    return area, (1 if up and not down else -1 if down and not up else 0)


def ring(points, cx, cy, r_nom, band=0.15):
    """The mesh vertices on a hole of radius r_nom round (cx, cy): sides, radius range, largest sagitta, Z levels."""
    sel = [(math.hypot(p[0] - cx, p[1] - cy), math.atan2(p[1] - cy, p[0] - cx), p[2]) for p in points
           if abs(math.hypot(p[0] - cx, p[1] - cy) - r_nom) <= band]
    if not sel:
        return dict(sides=0, rmin=float("nan"), rmax=float("nan"), sagitta=float("inf"), zs=())
    angles = sorted({round(a, 5) for _, a, _ in sel})
    gaps = [b - a for a, b in zip(angles, angles[1:])] + [angles[0] + 2 * math.pi - angles[-1]]
    radii = [r for r, _, _ in sel]
    return dict(sides=len(angles), rmin=min(radii), rmax=max(radii), sagitta=r_nom * (1 - math.cos(max(gaps) / 2)),
                zs=tuple(sorted({round(z, 3) for _, _, z in sel})))


def rings_summary(points, centres, r_nom):
    rs = [ring(points, cx, cy, r_nom) for cx, cy in centres]
    return dict(found=sum(1 for r in rs if r["sides"]), sides=min(r["sides"] for r in rs),
                rmin=min(r["rmin"] for r in rs), rmax=max(r["rmax"] for r in rs), sagitta=max(r["sagitta"] for r in rs),
                zs=sorted({r["zs"] for r in rs}))


def check_rings(label, s, count, r_nom, zs):
    ok = (s["found"] == count and s["sides"] >= MIN_SIDES and s["rmax"] - s["rmin"] <= TOL_R
          and abs(s["rmin"] - r_nom) <= TOL_R and abs(s["rmax"] - r_nom) <= TOL_R and s["sagitta"] <= TOL_SAG)
    check(f"{label}: {count} round holes r {r_nom:g} at the expected centres (>= {MIN_SIDES} sides, radius +-{TOL_R}, "
          f"sagitta <= {TOL_SAG})", ok,
          f"{s['found']} found, min sides {s['sides']}, vertex radius {s['rmin']:.5f}..{s['rmax']:.5f} "
          f"(spread {s['rmax'] - s['rmin']:.5f}), max sagitta {s['sagitta']:.5f}")
    check(f"{label}: hole r {r_nom:g} vertices only at Z {list(zs)}", s["zs"] == [tuple(zs)], f"Z levels {s['zs']}")


def settings_shape(root):
    """Which keys the model_settings.config carries at each level."""
    def keys(parent):
        return sorted({m.get("key") or "@" + "+".join(sorted(m.keys())) for m in parent.findall("metadata")})
    shape = {"root children": sorted({c.tag for c in root}),
             "object attrs": sorted({k for o in root.findall("object") for k in o.keys()}),
             "object children": sorted({c.tag for o in root.findall("object") for c in o}),
             "object keys": sorted({k for o in root.findall("object") for k in keys(o)}),
             "part attrs": sorted({k for p in root.iter("part") for k in p.keys()}),
             "part children": sorted({c.tag for p in root.iter("part") for c in p}),
             "part keys": sorted({k for p in root.iter("part") for k in keys(p)}),
             "mesh_stat attrs": sorted({k for p in root.iter("mesh_stat") for k in p.keys()}),
             "plate children": sorted({c.tag for p in root.findall("plate") for c in p}),
             "plate keys": sorted({k for p in root.findall("plate") for k in keys(p)}),
             "model_instance keys": sorted({k for p in root.iter("model_instance") for k in keys(p)})}
    return shape


def model_shape(root):
    comp = [c for c in root.iter(f"{CORE}component")]
    return {"root attrs": sorted(root.keys()),
            "metadata names": sorted(m.get("name") for m in root.findall(f"{CORE}metadata")),
            "root children": [c.tag for c in root if c.tag != f"{CORE}metadata"],
            "object attrs": sorted({k for o in root.iter(f"{CORE}object") for k in o.keys()}),
            "object children": sorted({c.tag for o in root.iter(f"{CORE}object") for c in o}),
            "component attrs": sorted({k for c in comp for k in c.keys()}),
            "build attrs": sorted(root.find(f"{CORE}build").keys()),
            "item attrs": sorted({k for i in root.iter(f"{CORE}item") for k in i.keys()})}


def numbered(name):
    return re.sub(r"_\d+", "_N", name)


def canonical(data, name):
    """A small part reduced to what it says, whatever the order of its entries (relationship ids aside)."""
    if name.endswith(".json"):
        return json.loads(data.decode("utf-8"))
    return sorted((e.tag, tuple(sorted((k, v) for k, v in e.attrib.items() if k != "Id")), (e.text or "").strip())
                  for e in ET.fromstring(data).iter())


# ---- g-code -------------------------------------------------------------------------------------
def arc_box(x0, y0, x1, y1, i, j, clockwise):
    cx, cy = x0 + i, y0 + j
    r = math.hypot(i, j)
    a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
    if clockwise:
        a0, a1 = a1, a0
    sweep = (a1 - a0) % (2 * math.pi)
    if sweep < 1e-12 and (abs(x0 - x1) < 1e-9 and abs(y0 - y1) < 1e-9):
        sweep = 2 * math.pi
    xs, ys = [x0, x1], [y0, y1]
    for k in range(4):
        a = k * math.pi / 2
        if (a - a0) % (2 * math.pi) <= sweep:
            xs.append(cx + r * math.cos(a))
            ys.append(cy + r * math.sin(a))
    return min(xs), min(ys), max(xs), max(ys)


WORD = re.compile(r"([A-Z])(-?\d*\.?\d+)")


def gcode_stats(text):
    """Extrusion of the object part (between the machine start and end g-code) and of the start g-code."""
    lines = text.splitlines()
    header = {}
    for line in lines:
        m = re.match(r"; ([A-Za-z_0-9]+) = (.*)$", line)
        if m:
            header.setdefault(m.group(1), m.group(2).strip())
        elif line.startswith("; ") and ":" in line and "EXECUTABLE_BLOCK_START" not in header:
            k, _, v = line[2:].partition(":")
            header.setdefault(k.strip(), v.strip())
        if line.startswith("; EXECUTABLE_BLOCK_START"):
            header["EXECUTABLE_BLOCK_START"] = "1"
            break
    x = y = z = 0.0
    relative_e, e_abs = True, 0.0
    section = "start"                                   # start -> object -> end
    feature = None
    big = float("inf")
    obj = dict(box=[big, big, -big, -big], zmin=big, zmax=-big, e=0.0, by_feature=defaultdict(float),
               sparse_e_above=defaultdict(float), layers=0, z_levels=set())
    start = dict(box=[big, big, -big, -big], e=0.0)
    end_e = 0.0
    for line in lines:
        if line.startswith(";"):
            if line.startswith("; MACHINE_START_GCODE_END"):
                section = "object"
            elif line.startswith("; MACHINE_END_GCODE_START"):
                section = "end"
            elif line.startswith("; FEATURE: "):
                feature = line[11:].strip()
            elif line.startswith("; CHANGE_LAYER"):
                obj["layers"] += 1
            continue
        code = line.split(";", 1)[0]
        if not code.strip():
            continue
        head = code.split(None, 1)[0]
        if head in ("G0", "G1", "G2", "G3"):
            w = {k: float(v) for k, v in WORD.findall(code[len(head):])}
            nx, ny, nz = w.get("X", x), w.get("Y", y), w.get("Z", z)
            de = 0.0
            if "E" in w:
                de = w["E"] if relative_e else w["E"] - e_abs
                e_abs = e_abs + de if relative_e else w["E"]
            moved = (nx != x or ny != y)
            if de > 0 and moved:
                if head in ("G2", "G3"):
                    bx = arc_box(x, y, nx, ny, w.get("I", 0.0), w.get("J", 0.0), head == "G2")
                else:
                    bx = (min(x, nx), min(y, ny), max(x, nx), max(y, ny))
                if section == "object":
                    b = obj["box"]
                    b[0], b[1], b[2], b[3] = min(b[0], bx[0]), min(b[1], bx[1]), max(b[2], bx[2]), max(b[3], bx[3])
                    obj["zmin"], obj["zmax"] = min(obj["zmin"], nz), max(obj["zmax"], nz)
                    obj["z_levels"].add(round(nz, 3))
                    obj["e"] += de
                    obj["by_feature"][feature] += de
                elif section == "start":
                    b = start["box"]
                    b[0], b[1], b[2], b[3] = min(b[0], bx[0]), min(b[1], bx[1]), max(b[2], bx[2]), max(b[3], bx[3])
                    start["e"] += de
                else:
                    end_e += de
            x, y, z = nx, ny, nz
        elif head == "G92":
            w = {k: float(v) for k, v in WORD.findall(code[len(head):])}
            if "E" in w:
                e_abs = w["E"]
        elif head == "M82":
            relative_e = False
        elif head == "M83":
            relative_e = True
    fil_area = math.pi * (float(header.get("filament_diameter", "1.75").split(",")[0]) / 2) ** 2
    obj["volume"] = obj["e"] * fil_area
    obj["feature_volume"] = {k: v * fil_area for k, v in obj["by_feature"].items()}
    first = next((i for i, s in enumerate(lines) if s.startswith("; EXECUTABLE_BLOCK_START")), 0)
    moves = "\n".join(s for s in lines[first:] if s and not s.startswith((";", "M73")))     # M73 = progress/time left
    return dict(header=header, obj=obj, start=start, end_e=end_e, body_md5=hashlib.md5(moves.encode()).hexdigest())


def sparse_above(text, z_from, offset):
    """'Sparse infill' extruded above z_from in the object section, split into screw bosses and elsewhere.

    Returns filament lengths (boss, elsewhere), the Z range, the number of bosses touched and, for the layers
    that hold the pilot holes, the smallest distance from a sparse infill path to a pilot axis."""
    axes = screws()
    x = y = z = 0.0
    feature, inside = None, False
    boss = other = 0.0
    zs, touched, nearest = [], set(), float("inf")
    for line in text.splitlines():
        if line.startswith(";"):
            if line.startswith("; MACHINE_START_GCODE_END"):
                inside = True
            elif line.startswith("; MACHINE_END_GCODE_START"):
                inside = False
            elif line.startswith("; FEATURE: "):
                feature = line[11:].strip()
            continue
        if line[:2] not in ("G0", "G1", "G2", "G3"):
            continue
        w = {k: float(v) for k, v in WORD.findall(line.split(";", 1)[0][2:])}
        nx, ny, nz = w.get("X", x), w.get("Y", y), w.get("Z", z)
        if inside and feature == "Sparse infill" and nz > z_from and w.get("E", 0.0) > 0 and (nx != x or ny != y):
            mx, my = (x + nx) / 2 + offset[0], (y + ny) / 2 + offset[1]
            d, k = min((math.hypot(mx - u, my - v), i) for i, (u, v) in enumerate(axes))
            if d <= BOSS_REACH:
                boss += w["E"]
                touched.add(k)
                zs.append(nz)
                if nz >= BOX_H - PILOT_DEPTH + 0.6:
                    u, v = axes[k]
                    nearest = min(nearest, math.hypot(x + offset[0] - u, y + offset[1] - v),
                                  math.hypot(nx + offset[0] - u, ny + offset[1] - v))
            else:
                other += w["E"]
        x, y, z = nx, ny, nz
    return dict(boss=boss, other=other, zmin=min(zs, default=0.0), zmax=max(zs, default=0.0), bosses=len(touched),
                nearest=nearest)


# =================================================================================================
def part_container(z):
    names = z.namelist()
    bad = z.testzip()
    dup = [n for n, k in Counter(names).items() if k > 1]
    check("zip: opens, CRCs good, no duplicate or odd entry names", bad is None and not dup
          and all(not n.startswith("/") and "\\" not in n and ".." not in n for n in names),
          f"{len(names)} entries, first bad CRC {bad}, duplicates {dup}")
    gcode_like = [n for n in names if "gcode" in n.lower() or n.lower().endswith((".md5", ".gco", ".bgcode"))]
    check("no g-code: no g-code/md5 entries in the zip", not gcode_like, f"{gcode_like}")
    required = ["[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model", "3D/_rels/3dmodel.model.rels",
                "Metadata/project_settings.config", "Metadata/model_settings.config", "Metadata/slice_info.config"]
    missing = [n for n in required if n not in names]
    check("project parts present (content types, rels, 3dmodel, model rels, project/model settings, slice_info)",
          not missing, f"missing {missing}")
    unexpected = [n for n in names if not re.fullmatch(
        r"\[Content_Types\]\.xml|_rels/\.rels|3D/3dmodel\.model|3D/_rels/3dmodel\.model\.rels|3D/Objects/object_\d+\.model|"
        r"Metadata/(project_settings\.config|model_settings\.config|slice_info\.config|cut_information\.xml|"
        r"filament_sequence\.json|(plate|plate_no_light|top|pick)_\d+\.png|plate_\d+_small\.png)", n)]
    check("no parts that add scene content or per-layer data (layer ranges, custom g-code, height profiles, auxiliaries)",
          not unexpected, f"unexpected entries {unexpected}")

    # well-formedness
    broken = []
    for n in names:
        try:
            if n.endswith((".xml", ".rels", ".model")) or n in ("Metadata/model_settings.config", "Metadata/slice_info.config"):
                ET.fromstring(z.read(n))
            elif n.endswith(".json") or n == "Metadata/project_settings.config":
                json.loads(z.read(n).decode("utf-8"))
            elif n.endswith(".png"):
                d = z.read(n)
                if d[:8] != b"\x89PNG\r\n\x1a\n" or d[12:16] != b"IHDR" or min(struct.unpack(">II", d[16:24])) < 1:
                    raise ValueError("not a PNG")
        except Exception as exc:        # noqa: BLE001
            broken.append(f"{n}: {type(exc).__name__}")
    check("every XML part is well-formed, every JSON part parses, every PNG has a valid header", not broken,
          f"{len(names)} parts read, broken {broken}")
    if missing or broken:
        return False

    # content types
    ct = ET.fromstring(z.read("[Content_Types].xml"))
    defaults = {d.get("Extension").lower(): d.get("ContentType") for d in ct.findall(f"{PKG_CT}Default")}
    overrides = {o.get("PartName"): o.get("ContentType") for o in ct.findall(f"{PKG_CT}Override")}
    need = {"rels": "application/vnd.openxmlformats-package.relationships+xml",
            "model": "application/vnd.ms-package.3dmanufacturing-3dmodel+xml", "png": "image/png"}
    wrong = {k: defaults.get(k) for k, v in need.items() if defaults.get(k) != v}
    uncovered = sorted({n.rsplit(".", 1)[-1].lower() for n in names if n != "[Content_Types].xml"
                        and "/" + n not in overrides and n.rsplit(".", 1)[-1].lower() not in defaults})
    check("content types: rels, model and png declared with the 3MF/OPC types", not wrong,
          f"defaults {sorted(defaults)}, wrong {wrong}; extensions without a declared type "
          f"(Bambu Studio writes these undeclared too, see the reference comparison): {uncovered}")

    # relationships
    rels = ET.fromstring(z.read("_rels/.rels")).findall(f"{PKG_REL}Relationship")
    start = [r.get("Target") for r in rels if r.get("Type") == REL_MODEL]
    dangling = [r.get("Target") for r in rels if r.get("Target").lstrip("/") not in names]
    ids = [r.get("Id") for r in rels]
    check("root relationships: exactly one 3D-model start part = /3D/3dmodel.model, all targets exist, ids unique",
          start == ["/3D/3dmodel.model"] and not dangling and len(ids) == len(set(ids)),
          f"start part {start}, {len(rels)} relationships, dangling {dangling}")
    mrels = ET.fromstring(z.read("3D/_rels/3dmodel.model.rels")).findall(f"{PKG_REL}Relationship")
    targets = sorted(r.get("Target") for r in mrels)
    model = ET.fromstring(z.read("3D/3dmodel.model"))
    paths = sorted(c.get(f"{PROD}path") for c in model.iter(f"{CORE}component"))
    object_files = sorted("/" + n for n in names if n.startswith("3D/Objects/"))
    check("model relationships: one per component file, typed 3dmodel, equal to the object files in the zip",
          targets == paths == object_files and all(r.get("Type") == REL_MODEL for r in mrels),
          f"rels {targets}, component paths {paths}, files {object_files}")
    return True


def part_scene(z):
    """Scene structure. Returns the per-object data the later parts need."""
    model = ET.fromstring(z.read("3D/3dmodel.model"))
    settings = ET.fromstring(z.read("Metadata/model_settings.config"))
    meta = {m.get("name"): (m.text or "") for m in model.findall(f"{CORE}metadata")}
    check("3dmodel: unit millimeter, Bambu Studio 3mf version 1, written as BambuStudio-02.09.01.70, needs extension p",
          model.get("unit") == "millimeter" and meta.get("BambuStudio:3mfVersion") == "1"
          and meta.get("Application") == "BambuStudio-02.09.01.70" and model.get("requiredextensions") == "p",
          f"unit {model.get('unit')}, 3mfVersion {meta.get('BambuStudio:3mfVersion')}, Application {meta.get('Application')}, "
          f"requiredextensions {model.get('requiredextensions')}")

    resources = model.findall(f"{CORE}resources/{CORE}object")
    items = model.findall(f"{CORE}build/{CORE}item")
    other_resources = [c.tag for c in model.find(f"{CORE}resources") if c.tag != f"{CORE}object"]
    check("scene: exactly 2 objects in resources and 2 build items, each object built once, all printable",
          len(resources) == 2 and len(items) == 2 and not other_resources
          and sorted(i.get("objectid") for i in items) == sorted(o.get("id") for o in resources)
          and all(i.get("printable") == "1" for i in items),
          f"{len(resources)} objects ids {[o.get('id') for o in resources]}, {len(items)} items for objects "
          f"{[i.get('objectid') for i in items]}, printable {[i.get('printable') for i in items]}, other resources {other_resources}")

    names = {o.get("id"): (o.find("metadata[@key='name']").get("value") if o.find("metadata[@key='name']") is not None else None)
             for o in settings.findall("object")}
    check("model settings: exactly the objects 'Box' and 'Floor Plate', one entry per build object",
          sorted(names.values(), key=str) == ["Box", "Floor Plate"] and sorted(names) == sorted(o.get("id") for o in resources),
          f"{names}")

    scene = []
    for item in items:
        oid = item.get("objectid")
        res = next((o for o in resources if o.get("id") == oid), None)
        comps = res.findall(f"{CORE}components/{CORE}component") if res is not None else []
        cfg = next((o for o in settings.findall("object") if o.get("id") == oid), None)
        parts = cfg.findall("part") if cfg is not None else []
        scene.append(dict(id=oid, name=names.get(oid), item=item, comps=comps, cfg=cfg, parts=parts,
                          direct_mesh=res is not None and res.find(f"{CORE}mesh") is not None))
    check("each object is one mesh component with one 'normal_part' (no modifiers, negative or support parts)",
          all(len(s["comps"]) == 1 and len(s["parts"]) == 1 and s["parts"][0].get("subtype") == "normal_part"
              and not s["direct_mesh"] and s["parts"][0].get("id") == s["comps"][0].get("objectid") for s in scene),
          "; ".join(f"{s['name']}: {len(s['comps'])} components, parts {[(p.get('id'), p.get('subtype')) for p in s['parts']]}"
                    for s in scene))
    part_names = [s["parts"][0].find("metadata[@key='name']").get("value") if s["parts"] else None for s in scene]
    check("part names equal the object names", part_names == [s["name"] for s in scene], f"{part_names}")

    plates = settings.findall("plate")
    plate_objects = []
    for p in plates:
        inst = [(m.find("metadata[@key='object_id']").get("value"), m.find("metadata[@key='instance_id']").get("value"))
                for m in p.findall("model_instance")]
        plate_objects.append(inst)
    pid = [p.find("metadata[@key='plater_id']").get("value") for p in plates]
    held = [[names.get(o) for o, _ in inst] for inst in plate_objects]
    check("exactly 2 plates (ids 1, 2); plate 1 holds only 'Box', plate 2 only 'Floor Plate' (instance 0)",
          pid == ["1", "2"] and held == [["Box"], ["Floor Plate"]] and all(i == "0" for inst in plate_objects for _, i in inst),
          f"plate ids {pid}, objects per plate {held}")
    plate_meta = [{m.get("key"): m.get("value") for m in p.findall("metadata")} for p in plates]
    check("plates: unlocked, no g-code file attached, bed type 'Textured PEI Plate' on both",
          all(m.get("locked") == "false" and m.get("gcode_file") == "" and m.get("bed_type") == BED_TYPE for m in plate_meta),
          "; ".join(f"plate {m.get('plater_id')}: locked {m.get('locked')}, gcode_file '{m.get('gcode_file')}', bed_type "
                    f"{m.get('bed_type')}, name '{m.get('plater_name')}'" for m in plate_meta))
    thumbs = [v for m in plate_meta for k, v in m.items() if k.endswith("_file") and k != "gcode_file"]
    lost = [t for t in thumbs if t not in z.namelist()]
    check("plates: every referenced thumbnail exists in the zip", not lost, f"{len(thumbs)} referenced, missing {lost}")
    sinfo = ET.fromstring(z.read("Metadata/slice_info.config"))
    check("slice_info: header only, no sliced-plate records", sinfo.findall("plate") == [],
          f"{len(sinfo.findall('plate'))} plate records")
    assemble = settings.find("assemble")
    check("no assembly items", assemble is None or len(assemble) == 0, f"{0 if assemble is None else len(assemble)} items")
    return scene, len(plates)


def part_meshes(z, scene, plate_count, stride):
    """Mesh quality and resolved placement. stride = X distance between plates (None: 1.2 x bed width)."""
    bed = json.loads(z.read("Metadata/project_settings.config"))
    xs = [float(p.split("x")[0]) for p in bed.get("printable_area", [])]
    ys = [float(p.split("x")[1]) for p in bed.get("printable_area", [])]
    check("printer bed in the project: 256 x 256, origin at the front-left corner",
          xs and (min(xs), max(xs), min(ys), max(ys)) == (0.0, BED, 0.0, BED), f"printable_area {bed.get('printable_area')}")
    if stride is None:
        stride = 1.2 * BED
    cols = plate_cols(plate_count)
    placed = {}
    for s in scene:
        spec = next((o for o in OBJECTS if o[0] == s["name"]), None)
        if spec is None or len(s["comps"]) != 1:
            check(f"{s['name']}: known object with one component", False, "skipped")
            continue
        name, height, volume, _ = spec
        index = [o[0] for o in OBJECTS].index(name)
        comp = s["comps"][0]
        path = comp.get(f"{PROD}path").lstrip("/")
        mesh = Mesh(z.read(path))
        check(f"{name}: mesh file holds one object whose id is the component's objectid, plain triangles (no paint data)",
              mesh.object_count == 1 and mesh.object_ids == [comp.get("objectid")] and not mesh.extra_tri_attrs,
              f"{path}: {mesh.object_count} object ids {mesh.object_ids}, component objectid {comp.get('objectid')}, "
              f"extra triangle attributes {mesh.extra_tri_attrs}")
        topo = mesh_topology(mesh)
        check(f"{name}: watertight and consistently oriented (every edge in exactly two triangles, once each way)",
              not (topo["bad_index"] or topo["repeated"] or topo["dup_directed"] or topo["unpaired"] or topo["not_two"]),
              f"{len(mesh.v)} vertices, {len(mesh.t)} triangles; bad indices {topo['bad_index']}, degenerate {topo['repeated']}, "
              f"edges not shared by exactly 2 triangles {topo['not_two']}, edges used twice in one direction "
              f"{topo['dup_directed']}, unpaired edges {topo['unpaired']}")
        zero = sum(1 for a, b, c in mesh.t if tri_area(mesh.v[a], mesh.v[b], mesh.v[c]) < 1e-9)
        check(f"{name}: one shell, no zero-area triangles, no unused or duplicate vertices",
              topo["shells"] == 1 and zero == 0 and topo["unused"] == 0 and topo["duplicate_points"] == 0,
              f"shells {topo['shells']}, zero-area triangles {zero}, unused vertices {topo['unused']}, "
              f"duplicate vertices {topo['duplicate_points']}")
        through = 12 if name == "Box" else 8
        check(f"{name}: topology has exactly {through} through holes (Euler characteristic {2 - 2 * through})",
              topo["euler"] == 2 - 2 * through, f"V-E+F = {topo['euler']} -> {(2 - topo['euler']) / 2:g} through holes")
        face_count = s["cfg"].find("metadata[@face_count]")
        stat = s["parts"][0].find("mesh_stat")
        check(f"{name}: face counts recorded in the model settings match the mesh",
              face_count is not None and int(face_count.get("face_count")) == len(mesh.t)
              and stat is not None and int(stat.get("face_count")) == len(mesh.t),
              f"mesh {len(mesh.t)}, object {None if face_count is None else face_count.get('face_count')}, "
              f"part {None if stat is None else stat.get('face_count')}")

        # transforms
        t_comp, t_item = parse_transform(comp.get("transform")), parse_transform(s["item"].get("transform"))
        matrix = [float(v) for v in s["parts"][0].find("metadata[@key='matrix']").get("value").split()]
        m_rows = (tuple(matrix[0:3]), tuple(matrix[4:7]), tuple(matrix[8:11]))
        m_as_3mf = (tuple(zip(*m_rows)), [matrix[3], matrix[7], matrix[11]])       # column-vector 4x4 -> row-vector 3MF
        same = (max(abs(a - b) for ra, rb in zip(m_as_3mf[0], t_comp[0]) for a, b in zip(ra, rb)) < 1e-9
                and max(abs(a - b) for a, b in zip(m_as_3mf[1], t_comp[1])) < 1e-6 and matrix[12:] == [0, 0, 0, 1])
        dets = (det(t_comp), det(t_item), det(m_as_3mf))
        orth = max(ortho_error(t_comp), ortho_error(t_item), ortho_error(m_as_3mf))
        check(f"{name}: no mirror or scale in any transform (component, build item, part matrix: determinant +1, orthonormal)",
              all(abs(d - 1) <= TOL_DET for d in dets) and orth <= TOL_DET,
              f"determinants component {dets[0]:.9f}, item {dets[1]:.9f}, part matrix {dets[2]:.9f}; orthonormality error {orth:.1e}; "
              f"rotation-free {is_identity_linear(t_comp) and is_identity_linear(t_item)}")
        check(f"{name}: part matrix in the model settings equals the component transform", same,
              f"component '{comp.get('transform')}', matrix '{' '.join(f'{v:g}' for v in matrix)}'")
        world = [apply(t_item, apply(t_comp, p)) for p in mesh.v]
        ox, oy = (index % cols) * stride, -(index // cols) * stride
        pts = [(p[0] - ox, p[1] - oy, p[2]) for p in world]
        lo = [min(p[k] for p in pts) for k in range(3)]
        hi = [max(p[k] for p in pts) for k in range(3)]
        size = [hi[k] - lo[k] for k in range(3)]
        check(f"{name}: size {LENGTH:g} x {WIDTH:g} x {height:g} (+-{TOL_POS})",
              all(abs(a - b) <= TOL_POS for a, b in zip(size, (LENGTH, WIDTH, height))),
              f"{size[0]:.5f} x {size[1]:.5f} x {size[2]:.5f}")
        vol = signed_volume(pts, mesh.t)
        check(f"{name}: signed volume positive and within {TOL_VOL:.1%} of {volume}",
              vol > 0 and abs(vol / volume - 1) <= TOL_VOL, f"{vol:.1f} mm3 ({vol / volume - 1:+.4%})")
        check(f"{name}: on plate {index + 1} at X {X0}..{X1}, Y {Y0}..{Y1}, Z 0..{height:g} in that plate's bed coordinates "
              f"(+-{TOL_POS}; plate origin X {ox:g} Y {oy:g})",
              max(abs(lo[0] - X0), abs(hi[0] - X1), abs(lo[1] - Y0), abs(hi[1] - Y1), abs(lo[2]), abs(hi[2] - height)) <= TOL_POS,
              f"X {lo[0]:.5f}..{hi[0]:.5f}, Y {lo[1]:.5f}..{hi[1]:.5f}, Z {lo[2]:.6f}..{hi[2]:.5f}; world X {lo[0] + ox:.4f}.."
              f"{hi[0] + ox:.4f}; item '{s['item'].get('transform')}'")
        check(f"{name}: inside the bed and behind the excluded corner (X 0..{EXCLUDE[0]:g}, Y 0..{EXCLUDE[1]:g})",
              lo[0] >= 0 and hi[0] <= BED and hi[1] <= BED and lo[1] >= EXCLUDE[1],
              f"margins: left {lo[0]:.4f}, right {BED - hi[0]:.4f}, back {BED - hi[1]:.4f}, front edge Y {lo[1]:.4f} is "
              f"{lo[1] - EXCLUDE[1]:.4f} behind the excluded corner")

        bottom, bottom_n = flat_area(pts, mesh.t, 0.0)
        top, top_n = flat_area(pts, mesh.t, height)
        if name == "Box":
            want = outline_area() - 12 * math.pi * (TOP_HOLE_D / 2) ** 2
            check(f"Box upside down: face on the bed (Z 0) is the closed slab = outline minus 12 holes (+-{TOL_AREA:.2%}), facing down",
                  abs(bottom / want - 1) <= TOL_AREA and bottom_n == -1, f"{bottom:.2f} mm2, expected {want:.2f}, normal Z sign {bottom_n}")
            check("Box upside down: face at Z 76.2 is only the open rim with the bosses (< 10% of the footprint), facing up",
                  0 < top < 0.1 * outline_area() and top_n == 1, f"{top:.2f} mm2 = {top / outline_area():.2%} of the footprint, normal Z sign {top_n}")
            check_rings("Box 6.35 top holes", rings_summary(pts, top_holes(), TOP_HOLE_D / 2), 12, TOP_HOLE_D / 2, (0.0, TOP_T))
            check_rings("Box 2.6 pilot holes", rings_summary(pts, screws(), PILOT_D / 2), 8, PILOT_D / 2,
                        (round(BOX_H - PILOT_DEPTH, 3), BOX_H))
        else:
            want_b = outline_area() - 8 * math.pi * (CLEAR_D / 2) ** 2
            want_t = outline_area() - 8 * math.pi * (SINK_D / 2) ** 2
            check(f"Floor Plate: face on the bed (Z 0) has only the 3.4 holes = mating face (+-{TOL_AREA:.2%}), facing down",
                  abs(bottom / want_b - 1) <= TOL_AREA and bottom_n == -1,
                  f"{bottom:.2f} mm2, expected {want_b:.2f} (countersunk face would be {want_t:.2f}), normal Z sign {bottom_n}")
            check(f"Floor Plate: face at Z 2 has the 6.4 countersink openings (+-{TOL_AREA:.2%}), facing up",
                  abs(top / want_t - 1) <= TOL_AREA and top_n == 1, f"{top:.2f} mm2, expected {want_t:.2f}, normal Z sign {top_n}")
            check_rings("Floor Plate 6.4 countersink rims", rings_summary(pts, screws(), SINK_D / 2), 8, SINK_D / 2, (PLATE_T,))
            check_rings("Floor Plate 3.4 clearance holes", rings_summary(pts, screws(), CLEAR_D / 2), 8, CLEAR_D / 2,
                        (0.0, round(PLATE_T - SINK_DEPTH, 3)))
        placed[name] = dict(lo=lo, hi=hi, volume=vol)
    return placed


def part_settings(z, scene):
    for s in scene:
        spec = next((o for o in OBJECTS if o[0] == s["name"]), None)
        if spec is None or s["cfg"] is None:
            continue
        want = {"name": spec[0], "extruder": "1", **spec[3]}
        got = {m.get("key"): m.get("value") for m in s["cfg"].findall("metadata") if m.get("key")}
        check(f"{spec[0]}: per-object settings are exactly {spec[3]} (plus name and filament 1)", got == want, f"{got}")
        part = {m.get("key"): m.get("value") for m in s["parts"][0].findall("metadata") if m.get("key")} if s["parts"] else {}
        extra = {k: v for k, v in part.items() if k not in ("name", "matrix") and not k.startswith("source_")}
        check(f"{spec[0]}: the part overrides no print setting (only name, matrix, source info, filament 1)",
              extra in ({}, {"extruder": "1"}), f"other keys {extra}")
    settings = ET.fromstring(z.read("Metadata/model_settings.config"))
    plate_keys = sorted({m.get("key") for p in settings.findall("plate") for m in p.findall("metadata")})
    allowed = {"plater_id", "plater_name", "locked", "bed_type", "filament_map_mode", "gcode_file", "thumbnail_file",
               "thumbnail_no_light_file", "top_file", "pick_file"}
    check("plates override no print setting (only id, name, lock, bed type, filament map mode, files)",
          set(plate_keys) <= allowed, f"other keys {sorted(set(plate_keys) - allowed)}")

    cfg = json.loads(z.read("Metadata/project_settings.config"))
    ids = (cfg.get("printer_settings_id"), cfg.get("print_settings_id"), cfg.get("filament_settings_id"))
    check("presets selected: printer, process, one filament", ids == (PRINTER, PROCESS, [FILAMENT]), f"{ids}")
    check("filament colour #F99963, one filament", cfg.get("filament_colour") == [COLOUR], f"{cfg.get('filament_colour')}")
    check("plate type: Textured PEI Plate", cfg.get("curr_bed_type") == BED_TYPE, f"{cfg.get('curr_bed_type')}")
    check("no skirt, supports off (project-wide, as the presets define)",
          cfg.get("skirt_loops") == "0" and cfg.get("enable_support") == "0",
          f"skirt_loops {cfg.get('skirt_loops')}, enable_support {cfg.get('enable_support')}, project brim_type "
          f"{cfg.get('brim_type')} (preset value; both objects override it)")
    check("presets recorded as unmodified system presets (no differences to system, no parent user presets)",
          cfg.get("different_settings_to_system") == ["", "", ""] and cfg.get("inherits_group") == ["", "", ""]
          and cfg.get("from") == "project",
          f"different_settings_to_system {cfg.get('different_settings_to_system')}, inherits_group {cfg.get('inherits_group')}, "
          f"from {cfg.get('from')}")

    # every value the three system presets define must be in the project unchanged
    skip = {"type", "name", "inherits", "from", "setting_id", "instantiation", "include", "description",
            "printer_settings_id", "print_settings_id", "filament_settings_id"}
    differ, absent, compared = [], [], 0
    for kind, name in (("machine", PRINTER), ("process", PROCESS), ("filament", FILAMENT)):
        for key, value in flat_preset(kind, name).items():
            if key in skip:
                continue
            if key not in cfg:
                absent.append(key)
                continue
            compared += 1
            if norm_value(cfg[key]) != norm_value(value):
                differ.append(f"{key}: preset {json.dumps(value)[:60]} project {json.dumps(cfg[key])[:60]}")
    check("project settings equal the three system presets, value by value", not differ,
          f"{compared} values compared, {len(differ)} differ {differ[:6]}; {len(absent)} preset keys not stored (see reference check)")
    return cfg, sorted(absent)


def part_reference(z, cfg, absent):
    """Let the CLI write a two-plate project from two cubes with the same presets, and compare the structure."""
    ref = TMP / "ref"
    ref.mkdir(parents=True, exist_ok=True)
    corners = [(x, y, zz) for x in (0, 20) for y in (0, 20) for zz in (0, 20)]
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    stl = ["solid cube"]
    for a, b, c, d in quads:
        for tri in ((a, b, c), (a, c, d)):
            stl.append(" facet normal 0 0 0\n  outer loop")
            stl += ["   vertex %g %g %g" % corners[i] for i in tri]
            stl.append("  endloop\n endfacet")
    stl.append("endsolid cube")
    plates = []
    for n in (1, 2):
        (ref / f"cube{n}.stl").write_text("\n".join(stl), "ascii")
        plates.append({"plate_name": f"cube{n}", "need_arrange": False, "plate_params": {"curr_bed_type": BED_TYPE},
                       "objects": [{"path": str(ref / f"cube{n}.stl"), "count": 1, "filaments": [1], "assemble_index": [1],
                                    "pos_x": [CX], "pos_y": [CY], "pos_z": [0.0]}]})
    (ref / "plates.json").write_text(json.dumps({"plates": plates}, indent=1), "utf-8")
    files = {}
    for kind, name, extra in (("machine", PRINTER, {}), ("process", PROCESS, {}), ("filament", FILAMENT, {"filament_colour": [COLOUR]})):
        files[kind] = ref / f"{kind}.json"
        files[kind].write_text(json.dumps(flat_preset(kind, name) | {"inherits": ""} | extra, indent=1), "utf-8")
    code, result = studio(ref, "--load-settings", f"{files['machine']};{files['process']}", "--load-filaments", str(files["filament"]),
                          "--curr-bed-type", BED_TYPE, "--load-assemble-list", str(ref / "plates.json"), "--export-3mf", "ref.3mf")
    ok = code == 0 and result is not None and result.get("return_code") == 0 and (ref / "ref.3mf").exists()
    check("reference: the CLI writes a two-plate project from two test cubes", ok,
          f"exit code {code}, result {None if result is None else result.get('error_string')}")
    if not ok:
        return None
    with zipfile.ZipFile(ref / "ref.3mf") as r:
        mine, theirs = {numbered(n) for n in z.namelist()}, {numbered(n) for n in r.namelist()}
        check("reference: same set of parts as a project written by Bambu Studio 2.9.1 (numbers aside)", mine == theirs,
              f"{len(mine)} kinds of parts; only in delivered {sorted(mine - theirs)}, only in reference {sorted(theirs - mine)}")
        same = [n for n in ("[Content_Types].xml", "_rels/.rels", "Metadata/slice_info.config", "Metadata/cut_information.xml",
                            "3D/_rels/3dmodel.model.rels", "Metadata/filament_sequence.json")
                if n in z.namelist() and n in r.namelist() and canonical(z.read(n), n) == canonical(r.read(n), n)]
        check("reference: content types, both relationship parts, slice_info, cut information and filament sequence say "
              "the same as the reference's", len(same) == 6, f"same content: {same}")
        a, b = model_shape(ET.fromstring(z.read("3D/3dmodel.model"))), model_shape(ET.fromstring(r.read("3D/3dmodel.model")))
        check("reference: 3dmodel.model has the same attributes, metadata names and element layout", a == b,
              f"differences {[k for k in a if a[k] != b[k]]}")
        a = settings_shape(ET.fromstring(z.read("Metadata/model_settings.config")))
        b = settings_shape(ET.fromstring(r.read("Metadata/model_settings.config")))
        # the object-level filament number "extruder" is what the GUI stores on every object; the CLI stores it on the part
        own = {"wall_loops", "brim_type", "sparse_infill_density", "extruder"}
        extra_object_keys = sorted(set(a["object keys"]) - set(b["object keys"]))
        a["object keys"], b["object keys"] = sorted(set(a["object keys"]) - own), sorted(set(b["object keys"]) - own)
        check("reference: model_settings.config carries the same keys at object, part, plate and instance level "
              "(the required per-object settings and the object's filament number aside)", a == b,
              f"object keys beyond the reference's {extra_object_keys}; other differences "
              f"{ {k: (a[k], b[k]) for k in a if a[k] != b[k]} }")
        rset = ET.fromstring(r.read("Metadata/model_settings.config"))
        rbed = [p.find("metadata[@key='bed_type']").get("value") for p in rset.findall("plate")]
        check("reference: Bambu Studio itself spells the plate bed type 'Textured PEI Plate'", rbed == [BED_TYPE] * 2, f"{rbed}")
        rc = json.loads(r.read("Metadata/project_settings.config"))
        system = flat_preset("filament", FILAMENT)
        diff = [k for k in sorted(set(cfg) | set(rc)) if cfg.get(k) != rc.get(k)]
        dev = [k for k in diff if k.startswith("filament_dev_") and norm_value(cfg.get(k)) == norm_value(system.get(k))]
        check("reference: project settings have the same keys and values as the reference's (the CLI shortens the filament's "
              "filament_dev_* drying tables; there the preset's own values are required)",
              set(cfg) == set(rc) and diff == dev,
              f"{len(cfg)} keys vs {len(rc)}; differing {len(diff)}, of which preset-equal drying tables {len(dev)}; "
              f"other differences {[k for k in diff if k not in dev][:8]}")
        unknown = [k for k in absent if k in rc]
        check("reference: preset keys missing from the project are ones Bambu Studio 2.9.1 does not store either",
              not unknown, f"{len(absent)} not stored {absent}; stored by the reference but not delivered {unknown}")
        # plate pitch as the slicer itself places a second plate
        rmodel = ET.fromstring(r.read("3D/3dmodel.model"))
        centres = []
        for item in rmodel.findall(f"{CORE}build/{CORE}item"):
            res = next(o for o in rmodel.findall(f"{CORE}resources/{CORE}object") if o.get("id") == item.get("objectid"))
            comp = res.find(f"{CORE}components/{CORE}component")
            pts = [apply(parse_transform(item.get("transform")), apply(parse_transform(comp.get("transform")), p))
                   for p in Mesh(r.read(comp.get(f"{PROD}path").lstrip("/"))).v]
            centres.append(tuple((min(p[k] for p in pts) + max(p[k] for p in pts)) / 2 for k in range(3)))
        centres.sort()
        stride = centres[1][0] - centres[0][0]
        check("reference: Bambu Studio puts plate 2 one plate pitch of 1.2 x 256 = 307.2 to the right of plate 1, same Y",
              abs(stride - 1.2 * BED) <= 1e-3 and abs(centres[1][1] - centres[0][1]) <= 1e-3,
              f"cube centres {[tuple(round(c, 4) for c in ctr) for ctr in centres]} -> pitch X {stride:.4f}, Y {centres[1][1] - centres[0][1]:.4f}")
        return stride


def placements(zz):
    """Object name -> (mesh file md5, component transform, build item transform), whatever the order in the file."""
    model = ET.fromstring(zz.read("3D/3dmodel.model"))
    conf = ET.fromstring(zz.read("Metadata/model_settings.config"))
    out = {}
    for item in model.iter(f"{CORE}item"):
        res = next(o for o in model.iter(f"{CORE}object") if o.get("id") == item.get("objectid"))
        comp = res.find(f"{CORE}components/{CORE}component")
        name = next(o.find("metadata[@key='name']").get("value") for o in conf.findall("object")
                    if o.get("id") == item.get("objectid"))
        out[name] = (hashlib.md5(zz.read(comp.get(f"{PROD}path").lstrip("/"))).hexdigest(), comp.get("transform"),
                     item.get("transform"))
    return out


def part_slice(placed):
    out = TMP / "slice"
    with zipfile.ZipFile(PROJECT) as z:
        cfg = json.loads(z.read("Metadata/project_settings.config"))
    offset = tuple(float(v) for v in cfg["extruder_offset"][0].split("x"))
    check("printer preset's extruder offset (g-code coordinates = bed coordinates - offset)", offset == (0.0, 2.0),
          f"extruder_offset {cfg['extruder_offset']} -> g-code X = bed X - {offset[0]:g}, g-code Y = bed Y - {offset[1]:g}")
    before = hashlib.sha256(PROJECT.read_bytes()).hexdigest()
    code, result = studio(out, "--slice", "0", "--export-3mf", "check.gcode.3mf", str(PROJECT))
    after = hashlib.sha256(PROJECT.read_bytes()).hexdigest()
    plates = (result or {}).get("sliced_plates", [])
    ok = (code == 0 and result is not None and result.get("return_code") == 0 and len(plates) == 2
          and all((out / f"plate_{n}.gcode").exists() for n in (1, 2)))
    check("slice: the CLI slices the delivered project, all plates, --arrange 0 --orient 0", ok,
          f"exit code {code}, result '{None if result is None else result.get('error_string')}', {len(plates)} plates sliced, "
          f"g-code files {sorted(p.name for p in out.glob('*.gcode'))}")
    check("slice: the project file is unchanged by slicing", before == after, f"sha256 {after[:16]}")
    if not ok:
        return
    plates = sorted(plates, key=lambda p: p.get("id", 0))
    warn = [p.get("warning_message", "") for p in plates]
    names = [[o.get("name") for o in p.get("objects", [])] for p in plates]
    check("slice: plate 1 sliced 'Box' only, plate 2 'Floor Plate' only, no slicer warnings",
          names == [["Box"], ["Floor Plate"]] and warn == ["", ""], f"objects {names}, warnings {warn}")

    with zipfile.ZipFile(out / "check.gcode.3mf") as g:
        gs = ET.fromstring(g.read("Metadata/model_settings.config"))
        got = sorted(({m.get("key"): m.get("value") for m in o.findall("metadata") if m.get("key")} for o in gs.findall("object")),
                     key=lambda d: str(d.get("name")))
        want = [{"name": n, "extruder": "1", **extra} for n, _, _, extra in OBJECTS]
        check("slice: the slicer read back the object names and per-object settings unchanged", got == want,
              f"{[dict(sorted(d.items())) for d in got]}")
        held = sorted((p.find("metadata[@key='plater_id']").get("value"),
                       [next((o.find("metadata[@key='name']").get("value") for o in gs.findall("object")
                              if o.get("id") == m.find("metadata[@key='object_id']").get("value")), None)
                        for m in p.findall("model_instance")], p.find("metadata[@key='bed_type']").get("value"))
                      for p in gs.findall("plate"))
        check("slice: the slicer read back the plates unchanged (plate 1 = Box, plate 2 = Floor Plate, Textured PEI Plate)",
              held == [("1", ["Box"], BED_TYPE), ("2", ["Floor Plate"], BED_TYPE)], f"{held}")
        info = ET.fromstring(g.read("Metadata/slice_info.config"))
        rec = sorted((p.find("metadata[@key='index']").get("value"), [o.get("name") for o in p.findall("object")],
                      p.find("metadata[@key='outside']").get("value"), p.find("metadata[@key='support_used']").get("value"),
                      len(p.findall("warning"))) for p in info.findall("plate"))
        check("slice: slice info lists plate 1 = Box, plate 2 = Floor Plate, nothing outside the bed, no support, no warnings",
              rec == [("1", ["Box"], "false", "false", 0), ("2", ["Floor Plate"], "false", "false", 0)], f"{rec}")
        pj = [json.loads(g.read(f"Metadata/plate_{n}.json")) for n in (1, 2)]
        boxes = [p["bbox_objects"][0]["bbox"] for p in pj]
        check(f"slice: the slicer's own object boxes are X {X0}..{X1}, Y {Y0}..{Y1} on both plates (+-{TOL_POS}), bed 'textured_plate'",
              all(max(abs(a - b) for a, b in zip(bx, (X0, Y0, X1, Y1))) <= TOL_POS for bx in boxes)
              and [p.get("bed_type") for p in pj] == ["textured_plate"] * 2,
              f"{[[round(v, 5) for v in bx] for bx in boxes]}, bed {[p.get('bed_type') for p in pj]}")

    for n, (name, height, volume, _) in enumerate(OBJECTS, 1):
        text = (out / f"plate_{n}.gcode").read_text("utf-8", errors="replace")
        st = gcode_stats(text)
        h, o = st["header"], st["obj"]
        check(f"plate {n} g-code: sliced with the required presets, bed type and colour",
              (h.get("printer_settings_id"), h.get("print_settings_id"), h.get("filament_settings_id"), h.get("curr_bed_type"),
               h.get("filament_colour")) == (PRINTER, PROCESS, f'"{FILAMENT}"', BED_TYPE, COLOUR),
              f"{h.get('printer_settings_id')} / {h.get('print_settings_id')} / {h.get('filament_settings_id')} / "
              f"{h.get('curr_bed_type')} / {h.get('filament_colour')}")
        feats = sorted(k for k in o["by_feature"] if k)
        banned = [f for f in feats if re.search(r"brim|skirt|support|prime|wipe tower", f, re.I)]
        check(f"plate {n} g-code: no skirt, brim, support or prime tower extrusion", not banned and h.get("skirt_loops") == "0"
              and h.get("enable_support") == "0", f"features {feats}")
        w = float(h.get("outer_wall_line_width", "nan"))
        b = o["box"]
        edge = (b[0] - w / 2 + offset[0], b[1] - w / 2 + offset[1], b[2] + w / 2 + offset[0], b[3] + w / 2 + offset[1])
        check(f"plate {n} g-code: {name} extrusion (centreline +- half the {w:g} wall line, + extruder offset) fills bed "
              f"X {X0}..{X1}, Y {Y0}..{Y1} (+-{TOL_GCODE_EDGE})",
              h.get("extruder_offset") == cfg["extruder_offset"][0]
              and all(abs(a - c) <= TOL_GCODE_EDGE for a, c in zip(edge, (X0, Y0, X1, Y1))),
              f"g-code centreline X {b[0]:.3f}..{b[2]:.3f}, Y {b[1]:.3f}..{b[3]:.3f}; printed edges in bed coordinates "
              f"X {edge[0]:.3f}..{edge[2]:.3f}, Y {edge[1]:.3f}..{edge[3]:.3f} (g-code header extruder_offset {h.get('extruder_offset')})")
        layers = round(height / 0.2)
        check(f"plate {n} g-code: first layer at Z 0.2, top layer at Z {height:g}, {layers} layers",
              abs(o["zmin"] - 0.2) < 1e-6 and abs(o["zmax"] - height) < 1e-6 and o["layers"] == layers and len(o["z_levels"]) == layers,
              f"extrusion Z {o['zmin']:g}..{o['zmax']:g}, {o['layers']} layer changes, {len(o['z_levels'])} distinct Z")
        s = st["start"]["box"]
        gap = (b[1] - w / 2) - (s[3] + PURGE_HALF_WIDTH)
        check(f"plate {n} g-code: the purge line (start g-code, g-code coordinates) is where the spec says and clear of the object",
              (s[0], s[1], s[2], s[3]) == (18.0, 1.0, 240.0, 11.0) and gap >= 5.0,
              f"purge extrusion g-code X {s[0]:g}..{s[2]:g}, Y {s[1]:g}..{s[3]:g} (bed Y {s[1] + offset[1]:g}..{s[3] + offset[1]:g}); "
              f"object front edge g-code Y {b[1] - w / 2:.3f} (bed Y {b[1] - w / 2 + offset[1]:.3f}); gap {gap:.3f} with a "
              f"{2 * PURGE_HALF_WIDTH:g} wide purge line")
        flow = float(h.get("filament_flow_ratio", "1").split(",")[0])
        ratio = o["volume"] / (volume * flow)
        if name == "Box":
            sp = sparse_above(text, TOP_T + 0.4, offset)
            walls = o["by_feature"].get("Inner wall", 0.0) / max(o["by_feature"].get("Outer wall", 0.0), 1e-9)
            check("plate 1 g-code: wall_loops 4 took effect - the 3 mm walls are solid (no sparse infill above the slab outside "
                  "the screw bosses; inner : outer wall filament >= 1.8; extruded volume >= 78% of the solid part. "
                  "Measured with 2 loops: 1.08 and 65%)", sp["other"] == 0.0 and walls >= 1.8 and ratio >= 0.78,
                  f"sparse infill outside the bosses above Z {TOP_T + 0.4:g}: {sp['other']:.2f} mm of filament; inner : outer wall "
                  f"{walls:.2f}; extruded {o['volume']:.0f} mm3 = {ratio:.1%} of {volume} x flow {flow:g}")
            if sp["boss"] > 0:
                note("plate 1 g-code: the screw bosses are NOT solid with wall_loops 4 (design, not a deviation)",
                     f"{sp['bosses']} of 8 bosses hold 15% sparse infill from Z {sp['zmin']:g} to {sp['zmax']:g}, "
                     f"{sp['boss']:.1f} mm of filament = {sp['boss'] * math.pi * 0.875 ** 2:.0f} mm3; beside the pilot holes the "
                     f"nearest sparse infill path is {sp['nearest']:.2f} from the pilot axis (pilot radius {PILOT_D / 2:g})")
            else:
                note("plate 1 g-code: the screw bosses are solid", "no sparse infill above the slab")
        else:
            check("plate 2 g-code: 100% infill took effect - extruded volume within 2% of the solid part (15% infill would give about 83%)",
                  abs(ratio - 1) <= 0.02, f"extruded {o['volume']:.0f} mm3 = {ratio:.1%} of {volume} x flow {flow:g}")

        theirs_path = SLICED / f"plate_{n}.gcode"
        if not theirs_path.exists():
            check(f"plate {n}: delivered sliced/plate_{n}.gcode exists", False, "missing")
            continue
        th = gcode_stats(theirs_path.read_text("utf-8", errors="replace"))
        t = th["obj"]
        dbox = max(abs(a - c) for a, c in zip(b, t["box"]))
        check(f"plate {n}: delivered sliced/plate_{n}.gcode has the same extrusion bounds and max Z as my slice (+-{TOL_GCODE_CMP}), "
              f"same layer count, same extruded volume (+-{TOL_GCODE_VOL:.2%})",
              dbox <= TOL_GCODE_CMP and abs(o["zmax"] - t["zmax"]) <= TOL_GCODE_CMP and o["layers"] == t["layers"]
              and abs(o["volume"] / t["volume"] - 1) <= TOL_GCODE_VOL,
              f"delivered X {t['box'][0]:.3f}..{t['box'][2]:.3f}, Y {t['box'][1]:.3f}..{t['box'][3]:.3f}, max Z {t['zmax']:g}, "
              f"{t['layers']} layers, {t['volume']:.0f} mm3; largest bound difference {dbox:.4f}; all moves identical "
              f"(progress lines aside) {st['body_md5'] == th['body_md5']}")

    # the delivered sliced folder belongs to this project
    d3 = SLICED / "p1s-box.gcode.3mf"
    dres = SLICED / "result.json"
    if dres.exists():
        r = json.loads(dres.read_text("utf-8"))
        check("delivered sliced/result.json reports success for both plates",
              r.get("return_code") == 0 and [[o.get("name") for o in p.get("objects", [])]
                                             for p in sorted(r.get("sliced_plates", []), key=lambda p: p.get("id", 0))]
              == [["Box"], ["Floor Plate"]], f"return_code {r.get('return_code')}, '{r.get('error_string')}'")
    else:
        check("delivered sliced/result.json exists", False, "missing")
    if d3.exists():
        with zipfile.ZipFile(d3) as g, zipfile.ZipFile(PROJECT) as z:
            a, b = placements(g), placements(z)
            same_mesh = sorted(a) == sorted(b) and all(a[k][0] == b[k][0] for k in a)
            emb = all(hashlib.md5(g.read(f"Metadata/plate_{n}.gcode")).hexdigest()
                      == hashlib.md5((SLICED / f"plate_{n}.gcode").read_bytes()).hexdigest() for n in (1, 2)
                      if (SLICED / f"plate_{n}.gcode").exists())
            check("delivered sliced/p1s-box.gcode.3mf was made from this project (same meshes and placements) and embeds the "
                  "delivered g-codes", same_mesh and a == b and emb,
                  f"meshes identical {same_mesh}, placements identical {a == b}, embedded g-code identical {emb}")


def main():
    if not PROJECT.exists():
        check("project file exists", False, str(PROJECT))
        return 1
    if TMP.exists():
        shutil.rmtree(TMP)
    try:
        with zipfile.ZipFile(PROJECT) as z:
            if guarded("container", part_container, z):
                got = guarded("scene", part_scene, z)
                settings = guarded("settings", part_settings, z, got[0]) if got else None
                stride = None
                if EXE.exists():
                    TMP.mkdir()
                    if settings:
                        stride = guarded("reference", part_reference, z, *settings)
                else:
                    check("Bambu Studio is installed", False, str(EXE))
                placed = guarded("meshes", part_meshes, z, got[0], got[1], stride) if got else None
        if EXE.exists():
            guarded("slice", part_slice, placed)
    finally:
        if TMP.exists():
            shutil.rmtree(TMP, ignore_errors=True)
        check("scratch folder removed", not TMP.exists(), TMP.name)
    failed = results.count(False)
    print(f"\n{len(results)} checks, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
