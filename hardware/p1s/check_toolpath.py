r"""check_toolpath.py - independent check of the sliced toolpaths of the P1S project box (mm).

Reads   sliced\plate_1.gcode (Box) and sliced\plate_2.gcode (Floor Plate)   [or the g-codes inside sliced\*.gcode.3mf]
        p1s-box.3mf (only for the mesh cross-section areas and for the re-slice)
        the Bambu Studio system presets (read-only) and, unless --no-reslice, the Bambu Studio CLI (headless).
Prints one PASS/FAIL line per check with the measured value; exit code 1 if any check fails.
INFO lines are measurements without a verdict (raw g-code coordinates, how full the bosses are).

Usage:  .venv\Scripts\python.exe -B check_toolpath.py [--no-reslice]

Frames: the P1S system preset has extruder_offset = 0x2, so Bambu Studio writes every object coordinate into
the g-code as (bed X, bed Y - 2).  The start g-code (purge line) is written in raw g-code coordinates.  This
script converts the object moves to bed-local coordinates (g-code + extruder_offset) for all position checks and
measures distances to the purge line in one common frame.  The raw g-code numbers are printed as INFO lines.
"""
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
HERE = Path(__file__).resolve().parent
SLICED = HERE / "sliced"
PROJECT = HERE / "p1s-box.3mf"
STUDIO = Path(r"C:\Program Files\Bambu Studio")
EXE = STUDIO / "bambu-studio.exe"
PROFILES = STUDIO / "resources" / "profiles" / "BBL"

# ---------------------------------------------------------------- spec numbers (from the task, not from the builder)
PRINTER = "Bambu Lab P1S 0.4 nozzle"
PROCESS = "0.20mm Standard @BBL X1C"
FILAMENT = "Bambu PLA Matte @BBL P1S 0.4 nozzle"
COLOUR = "#F99963"
BED_TYPE = "Textured PEI Plate"
BED = 256.0
X0, X1, Y0, Y1 = 0.5, 255.5, 28.5, 255.5        # required footprint, bed-local
CX, CY = 128.0, 142.0
CORNER_R = 12.0
BOX_H, WALL, TOP_T = 76.2, 3.0, 3.0
PLATE_T = 2.0
TOP_HOLE_R, TOP_PITCH, TOP_COLS, TOP_ROWS = 6.35 / 2, 63.5, 4, 3
SCREW_INSET = 8.0
PILOT_R, PILOT_DEPTH = 2.6 / 2, 16.0
BOSS_REACH = 12.0                                # boss inner edge, measured from the outer face (inset 8 + radius 4)
BOSS_LEN = 20.0                                  # full boss section below the rim, then a 45 degree taper to the wall
BOSS_FIRST_Z = 47.0                              # bosses only in the top ~29 mm
CLEAR_R, SINK_R, SINK_DEPTH = 3.4 / 2, 6.4 / 2, 1.5
LAYER_H = 0.2
LAYERS = {1: 381, 2: 10}
MAX_Z = {1: BOX_H, 2: PLATE_T}
NAMES = {1: "Box", 2: "Floor Plate"}
EXCLUDED = (0.0, 0.0, 18.0, 28.0)                # bed-local excluded corner (x0, y0, x1, y1)
PURGE_SPEC = [((18.0, 1.0), (240.0, 1.0)), ((240.0, 1.0), (240.0, 11.0)),
              ((239.5, 11.0), (239.5, 1.5)), ((239.5, 1.5), (18.0, 1.5))]      # raw g-code coordinates
PURGE_CLEAR = 1.0

TOP_HOLES = [(CX + (i - (TOP_COLS - 1) / 2) * TOP_PITCH, CY + (j - (TOP_ROWS - 1) / 2) * TOP_PITCH)
             for i in range(TOP_COLS) for j in range(TOP_ROWS)]
SCREWS = [(x, y) for x in (X0 + SCREW_INSET, CX, X1 - SCREW_INSET) for y in (Y0 + SCREW_INSET, CY, Y1 - SCREW_INSET)
          if (x, y) != (CX, CY)]
CORNER_SCREW = [x != CX and y != CY for x, y in SCREWS]

# ---------------------------------------------------------------- tolerances
T_POS = 0.03          # position of the extruded material against the required footprint
T_OUT = 0.02          # material allowed outside the outline (g-code rounding 0.001, arc fitting 0.012)
T_SHAPE = 0.05        # wall thickness / boss reach
T_Z = 1e-4
T_HOLE = 0.05         # free radius of a hole against its nominal radius (first layer: + elephant-foot compensation)
SHELL_MIN = 1.5       # solid perimeter shell around a pilot hole (4 loops = 0.42 + 3 x 0.45 = 1.77)
SOLID_MIN, SOLID_MAX = 0.90, 1.05   # extruded volume / model volume of a solid layer
CHORD = 0.002         # arc flattening
A_FIL = math.pi / 4 * 1.75 ** 2
FORBIDDEN = re.compile(r"skirt|brim|support|prime|tower|ironing", re.I)
KNOWN = {"Outer wall", "Inner wall", "Bottom surface", "Top surface", "Internal solid infill", "Sparse infill",
         "Gap infill", "Bridge", "Overhang wall", "Floating vertical shell"}

RESULTS = []


def check(ok, name, measured, limit=""):
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {measured}" + (f"  [{limit}]" if limit else ""))
    return bool(ok)


def info(name, text):
    print(f"INFO  {name}: {text}")


# ---------------------------------------------------------------- g-code parser
WORD = re.compile(r"([A-Za-z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")


class Toolpath:
    pass


def parse(text):
    """All moves of one g-code: extruding and travelling XY segments with Z, E, layer, feature, section."""
    lines = text.split("\n")
    lines = [ln.rstrip("\r") for ln in lines]
    tp = Toolpath()
    tp.header, tp.cfg = {}, {}
    a = lines.index("; EXECUTABLE_BLOCK_START")
    b = lines.index("; EXECUTABLE_BLOCK_END")
    for ln in lines[:a]:
        m = re.match(r"; ([^=:]+?) = (.*)$", ln)
        if m:
            tp.cfg[m.group(1).strip()] = m.group(2).strip()
        m = re.match(r"; (total layer number|max_z_height|total filament length \[mm\] ?): (.*)$", ln)
        if m:
            tp.header[m.group(1).strip()] = m.group(2).strip()
    x = y = z = None
    xy_abs, e_abs, e_pos = True, True, 0.0     # g-code default until the file says otherwise
    section = 0                                # 0 start sequence, 1 object, 2 end sequence
    feature, feats = "none", []
    lw, layer, zh = float("nan"), 0, float("nan")
    ext, trav = [], []
    tp.temps, tp.layers, tp.object_ids = [], [], []
    tp.feature_heights, new_layer = set(), False
    tp.unsupported, tp.e_only = [], [0.0, 0.0, 0.0]
    tp.net_e = 0.0
    tp.markers = {"start_end": None, "end_start": None}
    tp.modes_in_object = set()
    tp.first_object_ext_line = None
    for no in range(a + 1, b):
        ln = lines[no].strip()
        if not ln:
            continue
        if ln[0] == ";":
            if ln == "; MACHINE_START_GCODE_END":
                section = 1
                tp.markers["start_end"] = no + 1
                tp.modes_at_object_start = (xy_abs, e_abs)
            elif ln == "; MACHINE_END_GCODE_START":
                section = 2
                tp.markers["end_start"] = no + 1
            elif ln.startswith("; FEATURE: "):
                feature = ln[11:].strip()
            elif ln.startswith("; LINE_WIDTH: "):
                lw = float(ln[14:])
            elif ln == "; CHANGE_LAYER":
                layer += 1
                new_layer = True
            elif ln.startswith("; Z_HEIGHT: "):
                zh = float(ln[12:])
            elif ln.startswith("; LAYER_HEIGHT: "):
                if new_layer:                           # the layer's own height
                    tp.layers.append((layer, zh, float(ln[16:])))
                    new_layer = False
                else:                                   # height of the feature that follows (thick bridges)
                    tp.feature_heights.add((feature, round(float(ln[16:]), 4)))
            elif ln.startswith("; OBJECT_ID: "):
                tp.object_ids.append(ln[13:].strip())
            continue
        code = ln.split(";", 1)[0].strip()
        if not code:
            continue
        cmd = code.split()[0].upper()
        if cmd in ("G0", "G1", "G2", "G3"):
            w = {k.upper(): float(v) for k, v in WORD.findall(code[len(cmd):])}
            if "R" in w and cmd in ("G2", "G3"):
                tp.unsupported.append(no + 1)
            nx, ny, nz = x, y, z
            if xy_abs:
                nx, ny, nz = w.get("X", x), w.get("Y", y), w.get("Z", z)
            else:
                nx = x + w["X"] if "X" in w and x is not None else nx
                ny = y + w["Y"] if "Y" in w and y is not None else ny
                nz = z + w["Z"] if "Z" in w and z is not None else nz
            de = 0.0
            if "E" in w:
                de = w["E"] - e_pos if e_abs else w["E"]
                e_pos = w["E"] if e_abs else e_pos
                tp.net_e += de
            has_xy = "X" in w or "Y" in w
            arc = cmd in ("G2", "G3") and ("I" in w or "J" in w)
            if (has_xy or arc) and None not in (x, y, nx, ny):
                if feature not in feats:
                    feats.append(feature)
                fid = feats.index(feature)
                pts = [(x, y)]
                if arc:
                    cx, cy = x + w.get("I", 0.0), y + w.get("J", 0.0)
                    r0, r1 = math.hypot(x - cx, y - cy), math.hypot(nx - cx, ny - cy)
                    a0, a1 = math.atan2(y - cy, x - cx), math.atan2(ny - cy, nx - cx)
                    sweep = (a0 - a1) if cmd == "G2" else (a1 - a0)
                    if sweep <= 1e-12 or not has_xy:
                        sweep += 2 * math.pi
                    n = max(1, math.ceil(sweep / (2 * math.acos(max(-1.0, 1 - CHORD / max(r0, CHORD))))))
                    sign = -1 if cmd == "G2" else 1
                    for k in range(1, n):
                        ang, rr = a0 + sign * sweep * k / n, r0 + (r1 - r0) * k / n
                        pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
                pts.append((nx, ny))
                n = len(pts) - 1
                if de > 0:
                    if section == 1 and tp.first_object_ext_line is None:
                        tp.first_object_ext_line = no + 1
                    for k in range(n):
                        ext.append((pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1], nz if nz is not None else math.nan,
                                    de / n, lw, layer, section, fid, no + 1))
                elif (nx, ny) != (x, y) or arc:
                    for k in range(n):
                        trav.append((pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1], nz if nz is not None else math.nan,
                                     layer, section, no + 1))
            elif de > 0 and has_xy and (nx, ny) != (x, y):
                tp.unsupported.append(no + 1)          # extruding move from an unknown position
            elif de > 0:
                tp.e_only[section] += de
            x, y, z = nx, ny, nz
        elif cmd == "G90":
            xy_abs = True
        elif cmd == "G91":
            xy_abs = False
        elif cmd == "M82":
            e_abs = True
        elif cmd == "M83":
            e_abs = False
        elif cmd == "G92":
            w = {k.upper(): float(v) for k, v in WORD.findall(code[3:])}
            e_pos = w.get("E", e_pos)
        elif cmd in ("M104", "M109", "M140", "M190"):
            m = re.search(r"\bS(\d+\.?\d*)", code)
            if m:
                tp.temps.append((no + 1, section, layer, cmd, float(m.group(1))))
        if section == 1 and cmd in ("G90", "G91", "M82", "M83"):
            tp.modes_in_object.add(cmd)
    E = np.array(ext, dtype=float).reshape(-1, 11)
    tp.x0, tp.y0, tp.x1, tp.y1, tp.z, tp.e, tp.w = (E[:, k].copy() for k in range(7))
    tp.layer, tp.section, tp.fid, tp.line = (E[:, k].astype(int) for k in range(7, 11))
    tp.feats = feats
    tp.trav = np.array(trav, dtype=float).reshape(-1, 8)
    tp.text_lines = lines
    return tp


# ---------------------------------------------------------------- geometry helpers (numpy, vectorised)
def sd_outline(x, y, inset=0.0):
    """Signed distance to the rounded footprint outline (negative inside), bed-local coordinates."""
    r = CORNER_R - inset
    qx = np.abs(x - CX) - ((X1 - X0) / 2 - inset - r)
    qy = np.abs(y - CY) - ((Y1 - Y0) / 2 - inset - r)
    return np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - r


def seg_point(x0, y0, x1, y1, px, py):
    """Distance from point(s) p to segment(s)."""
    dx, dy = x1 - x0, y1 - y0
    l2 = dx * dx + dy * dy
    t = np.clip(((px - x0) * dx + (py - y0) * dy) / np.where(l2 > 0, l2, 1.0), 0.0, 1.0)
    return np.hypot(x0 + t * dx - px, y0 + t * dy - py)


def segs_seg(x0, y0, x1, y1, a, b):
    """Distance from many segments to one segment a-b (0 where they cross)."""
    ax, ay = a
    bx, by = b
    d = np.minimum.reduce([seg_point(ax, ay, bx, by, x0, y0), seg_point(ax, ay, bx, by, x1, y1),
                           seg_point(x0, y0, x1, y1, ax, ay), seg_point(x0, y0, x1, y1, bx, by)])
    o1 = (bx - ax) * (y0 - ay) - (by - ay) * (x0 - ax)
    o2 = (bx - ax) * (y1 - ay) - (by - ay) * (x1 - ax)
    o3 = (x1 - x0) * (ay - y0) - (y1 - y0) * (ax - x0)
    o4 = (x1 - x0) * (by - y0) - (y1 - y0) * (bx - x0)
    return np.where((o1 * o2 < 0) & (o3 * o4 < 0), 0.0, d)


def segs_rect(x0, y0, x1, y1, rect):
    """Distance from many segments to an axis-aligned rectangle (0 where they touch or are inside)."""
    rx0, ry0, rx1, ry1 = rect
    c = [(rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1)]
    d = np.minimum.reduce([segs_seg(x0, y0, x1, y1, c[k], c[(k + 1) % 4]) for k in range(4)])
    inside = (x0 > rx0) & (x0 < rx1) & (y0 > ry0) & (y0 < ry1)
    return np.where(inside, 0.0, d)


def clear_radius(x0, y0, x1, y1, w, layer, nlayers, cx, cy, reach=8.0):
    """Per layer (index 1..nlayers): radius of the empty circle around (cx, cy) = min(distance to a line - half width)."""
    m = (np.minimum(x0, x1) < cx + reach) & (np.maximum(x0, x1) > cx - reach) & \
        (np.minimum(y0, y1) < cy + reach) & (np.maximum(y0, y1) > cy - reach)
    out = np.full(nlayers + 1, np.inf)
    np.minimum.at(out, layer[m], seg_point(x0[m], y0[m], x1[m], y1[m], cx, cy) - w[m] / 2)
    return out[1:]


def samples(x0, y0, x1, y1, step=1.0):
    """Points along segments: both ends plus interior points every <= step. Returns x, y, segment index."""
    n = np.maximum(1, np.ceil(np.hypot(x1 - x0, y1 - y0) / step)).astype(int) + 1
    idx = np.repeat(np.arange(len(n)), n)
    first = np.cumsum(n) - n
    t = (np.arange(len(idx)) - first[idx]) / (n[idx] - 1)
    return x0[idx] + t * (x1[idx] - x0[idx]), y0[idx] + t * (y1[idx] - y0[idx]), idx


def outline_area(inset=0.0):
    r = CORNER_R - inset
    return (X1 - X0 - 2 * inset) * (Y1 - Y0 - 2 * inset) - (4 - math.pi) * r * r


# ---------------------------------------------------------------- delivered project: mesh cross-sections
CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
PROD = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}"


def project_meshes():
    """{object name: (vertices with the build transform applied, triangles)} from p1s-box.3mf."""
    out = {}
    with zipfile.ZipFile(PROJECT) as z:
        names = {o.get("id"): o.find("metadata[@key='name']").get("value")
                 for o in ET.fromstring(z.read("Metadata/model_settings.config")).findall("object")}
        model = ET.fromstring(z.read("3D/3dmodel.model"))
        comp = {}
        for o in model.iter(f"{CORE}object"):
            c = o.find(f"{CORE}components/{CORE}component")
            if c is not None:
                comp[o.get("id")] = (c.get(f"{PROD}path").lstrip("/"), [float(v) for v in c.get("transform").split()])
        for item in model.iter(f"{CORE}item"):
            oid = item.get("objectid")
            path, ct = comp[oid]
            it = [float(v) for v in item.get("transform").split()]
            mesh = ET.fromstring(z.read(path)).find(f".//{CORE}mesh")
            v = np.array([(float(p.get("x")), float(p.get("y")), float(p.get("z"))) for p in mesh.iter(f"{CORE}vertex")])
            t = np.array([(int(p.get("v1")), int(p.get("v2")), int(p.get("v3"))) for p in mesh.iter(f"{CORE}triangle")])
            for tr in (ct, it):                       # 3mf row-vector affine: 3x3 then translation
                v = v @ np.array(tr[:9]).reshape(3, 3) + np.array(tr[9:])
            out[names[oid]] = (v, t)
    return out


def section_area(v, t, zcut):
    """Area of the cross-section of a closed, outward-oriented mesh at height zcut."""
    d = v[:, 2] - zcut
    d = np.where(np.abs(d) < 1e-9, 1e-9, d)
    p = v[t]                                           # (m, 3, 3)
    s = d[t] > 0
    cut = s.any(axis=1) & ~s.all(axis=1)
    p, s, dd = p[cut], s[cut], d[t][cut]
    nrm = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    pts = []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        crossing = s[:, i] != s[:, j]
        with np.errstate(divide="ignore", invalid="ignore"):
            f = dd[:, i] / (dd[:, i] - dd[:, j])
            q = p[:, i, :2] + f[:, None] * (p[:, j, :2] - p[:, i, :2])
        pts.append((crossing, q))
    # every cut triangle has exactly two crossing edges
    q0 = np.where(pts[0][0][:, None], pts[0][1], pts[1][1])
    q1 = np.where(pts[2][0][:, None], pts[2][1], pts[1][1])
    q1 = np.where((pts[0][0] & pts[1][0] & ~pts[2][0])[:, None], pts[1][1], q1)
    # orient each segment with the inside on its left: direction = z x normal
    dirx, diry = -nrm[:, 1], nrm[:, 0]
    flip = ((q1[:, 0] - q0[:, 0]) * dirx + (q1[:, 1] - q0[:, 1]) * diry) < 0
    a, b = np.where(flip[:, None], q1, q0), np.where(flip[:, None], q0, q1)
    return 0.5 * float(np.sum(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]))


# ---------------------------------------------------------------- system presets (read-only)
def preset(kind, name):
    own = json.loads((PROFILES / kind / f"{name}.json").read_text("utf-8"))
    merged = preset(kind, own["inherits"]) if own.get("inherits") else {}
    for inc in own.get("include", []):
        try:
            merged.update(preset(kind, inc))
        except OSError:
            pass
    merged.update(own)
    return merged


def first(value):
    return value[0] if isinstance(value, list) else value


# ---------------------------------------------------------------- locating the delivered g-codes
def load_gcodes():
    """{plate: text}; prefers plate_N.gcode in the sliced folder, falls back to the g-code inside a .gcode.3mf."""
    found, archive = {}, {}
    for z3 in sorted(SLICED.glob("*.gcode.3mf")):
        with zipfile.ZipFile(z3) as z:
            for n in z.namelist():
                m = re.fullmatch(r"Metadata/plate_(\d+)\.gcode", n)
                if m:
                    archive[int(m.group(1))] = (z3.name, z.read(n))
            if "Metadata/slice_info.config" in z.namelist():
                archive["slice_info"] = z.read("Metadata/slice_info.config").decode("utf-8")
    for plate in (1, 2):
        loose = SLICED / f"plate_{plate}.gcode"
        if loose.exists():
            data = loose.read_bytes()
            found[plate] = data.decode("utf-8", "replace")
            if plate in archive:
                same = hashlib.md5(data).hexdigest() == hashlib.md5(archive[plate][1]).hexdigest()
                check(same, f"plate {plate} file", f"plate_{plate}.gcode {len(data)} bytes, md5 {hashlib.md5(data).hexdigest()[:12]}, "
                      f"{'identical to' if same else 'DIFFERS from'} the g-code inside {archive[plate][0]}")
            else:
                info(f"plate {plate} file", f"plate_{plate}.gcode {len(data)} bytes (no .gcode.3mf copy to compare)")
        elif plate in archive:
            found[plate] = archive[plate][1].decode("utf-8", "replace")
            check(False, f"plate {plate} file", f"sliced\\plate_{plate}.gcode missing; using the copy inside {archive[plate][0]}")
        else:
            check(False, f"plate {plate} file", "no g-code found in the sliced folder")
    return found, archive.get("slice_info")


# ---------------------------------------------------------------- checks common to both plates
def strip(v):
    return v.strip().strip('"')


def common_checks(plate, tp, sysp, slice_info):
    P = f"plate {plate}"
    nl = LAYERS[plate]
    # --- structure and section split -----------------------------------------------------------------------
    ok = tp.markers["start_end"] and tp.markers["end_start"] and not tp.unsupported
    check(ok, f"{P} sections", f"start sequence = lines up to {tp.markers['start_end']} (MACHINE_START_GCODE_END), end sequence "
          f"from {tp.markers['end_start']} (MACHINE_END_GCODE_START), unparsed moves {len(tp.unsupported)}")
    modes = getattr(tp, "modes_at_object_start", (None, None))
    check(modes == (True, False) and tp.modes_in_object <= {"G90", "M83"}, f"{P} coordinate modes",
          f"object section runs with XY {'absolute' if modes[0] else 'relative'}, E {'absolute' if modes[1] else 'relative'}; "
          f"mode commands inside it {sorted(tp.modes_in_object)}", "G90 + M83")
    head_len = float(tp.header.get("total filament length [mm]", "nan"))
    start_e = float(tp.e[tp.section == 0].sum() + tp.e_only[0])
    check(abs(tp.net_e - head_len) <= start_e, f"{P} parser sanity", f"net E of all moves {tp.net_e:.2f} mm, header 'total filament "
          f"length' {head_len:.2f} mm, difference {tp.net_e - head_len:.2f} mm", f"within the start sequence's own extrusion {start_e:.1f} mm")

    # --- presets as recorded in the g-code -----------------------------------------------------------------
    c = tp.cfg
    want = {"printer_settings_id": PRINTER, "print_settings_id": PROCESS, "filament_settings_id": FILAMENT,
            "curr_bed_type": BED_TYPE, "filament_colour": COLOUR, "nozzle_diameter": "0.4", "layer_height": "0.2",
            "initial_layer_print_height": "0.2", "skirt_loops": "0", "enable_support": "0", "enable_prime_tower": "0",
            "printable_area": "0x0,256x0,256x256,0x256", "bed_exclude_area": "0x0,18x0,18x28,0x28"}
    bad = {k: c.get(k) for k, v in want.items() if strip(c.get(k, "<missing>")) != v}
    check(not bad, f"{P} presets in g-code", f"{strip(c.get('printer_settings_id', '?'))} | {strip(c.get('print_settings_id', '?'))} | "
          f"{strip(c.get('filament_settings_id', '?'))} | {c.get('curr_bed_type')} | {c.get('filament_colour')} | skirt_loops "
          f"{c.get('skirt_loops')} | enable_support {c.get('enable_support')}" + (f" | WRONG: {bad}" if bad else ""))
    check(c.get("different_settings_to_system", "?").replace(";", "").strip() == "", f"{P} global settings changed from presets",
          f"different_settings_to_system = '{c.get('different_settings_to_system')}'", "empty")

    # --- frame ----------------------------------------------------------------------------------------------
    off = tuple(float(v) for v in c.get("extruder_offset", "nanxnan").split(",")[0].split("x"))
    sys_off = first(sysp["machine"].get("extruder_offset", "?"))
    check(c.get("extruder_offset") == sys_off and off == (0.0, 2.0), f"{P} g-code frame",
          f"extruder_offset in g-code '{c.get('extruder_offset')}', system preset '{sys_off}': bed-local = g-code + ({off[0]:g}, {off[1]:g})",
          "equal to the preset")
    ox, oy = off

    if not np.any(tp.section == 1) or tp.first_object_ext_line is None:
        check(False, f"{P} object moves", "no extruding moves between MACHINE_START_GCODE_END and MACHINE_END_GCODE_START")
        return None
    # --- start sequence: purge line -------------------------------------------------------------------------
    s0 = tp.section == 0
    if not np.any(s0):
        check(False, f"{P} purge line", "no extruding XY moves in the start sequence")
        return None
    purge = [((tp.x0[i], tp.y0[i]), (tp.x1[i], tp.y1[i])) for i in np.flatnonzero(s0)]
    lens = np.hypot(tp.x1[s0] - tp.x0[s0], tp.y1[s0] - tp.y0[s0])
    widths = tp.e[s0] * A_FIL / (lens * tp.z[s0])       # rectangular bead of height = nozzle Z
    dev = max((max(abs(p[0][0] - q[0][0]), abs(p[0][1] - q[0][1]), abs(p[1][0] - q[1][0]), abs(p[1][1] - q[1][1]))
               for p, q in zip(purge, PURGE_SPEC)), default=math.inf) if len(purge) == len(PURGE_SPEC) else math.inf
    desc = "; ".join(f"({p[0][0]:g},{p[0][1]:g})->({p[1][0]:g},{p[1][1]:g}) E{e:g} w{w:.2f}"
                     for p, e, w in zip(purge, tp.e[s0], widths))
    check(dev <= 0.01 and len(purge) and np.all(np.abs(tp.z[s0] - 0.2) < T_Z) and widths.min() > 0.6 and widths.max() < 1.0,
          f"{P} purge line (raw g-code coords)", f"{len(purge)} extruding moves at Z {sorted(set(tp.z[s0].tolist()))}: {desc}; "
          f"max deviation from the described line {dev:.3f}", "X 18..240 at Y 1.0 and 1.5, hook 239.5-240 to Y 11, ~0.8 wide")
    info(f"{P} purge line (bed-local)", f"X {min(min(p[0][0], p[1][0]) for p in purge) + ox:g}..{max(max(p[0][0], p[1][0]) for p in purge) + ox:g}, "
         f"Y {min(min(p[0][1], p[1][1]) for p in purge) + oy:g}..{max(max(p[0][1], p[1][1]) for p in purge) + oy:g} (centre lines); "
         f"in-place purge without XY motion E {tp.e_only[0]:.1f} mm")
    check(not np.any(tp.section == 2), f"{P} end sequence", f"{int(np.sum(tp.section == 2))} extruding XY moves after MACHINE_END_GCODE_START", "0")

    # --- object moves, bed-local ----------------------------------------------------------------------------
    o = tp.section == 1
    x0, y0, x1, y1 = tp.x0[o] + ox, tp.y0[o] + oy, tp.x1[o] + ox, tp.y1[o] + oy
    z, e, w, layer, fid = tp.z[o], tp.e[o], tp.w[o], tp.layer[o], tp.fid[o]
    hw = w / 2
    ob = Toolpath()
    ob.x0, ob.y0, ob.x1, ob.y1, ob.z, ob.e, ob.w, ob.layer, ob.fid, ob.nl = x0, y0, x1, y1, z, e, w, layer, fid, nl
    feats_used = sorted({tp.feats[k] for k in np.unique(fid)})
    check(np.all(np.isfinite(w)) and w.min() > 0.05 and w.max() < 1.0, f"{P} line widths", f"{w.min():.3f}..{w.max():.3f} "
          f"(LINE_WIDTH comments) over {len(w)} extruding segments")
    # LINE_WIDTH comments against the extruded amount (outer walls, straight pieces > 2 mm, not the first layer)
    ow = (fid == tp.feats.index("Outer wall")) & (np.hypot(x1 - x0, y1 - y0) > 2.0) & (layer > 1) if "Outer wall" in tp.feats else np.zeros(len(w), bool)
    if ow.any():
        flow = float(c.get("filament_flow_ratio", "1").split(",")[0])
        w_e = e[ow] * A_FIL / flow / (np.hypot(x1 - x0, y1 - y0)[ow] * LAYER_H) + LAYER_H * (1 - math.pi / 4)
        d = np.abs(w_e - w[ow])
        check(np.percentile(d, 99) < 0.03, f"{P} width from E vs comment", f"outer wall: comment {np.median(w[ow]):.3f}, from extruded "
              f"amount median {np.median(w_e):.3f}, 99th percentile difference {np.percentile(d, 99):.4f}", "< 0.03")

    cl = (min(x0.min(), x1.min()), max(x0.max(), x1.max()), min(y0.min(), y1.min()), max(y0.max(), y1.max()))
    mat = (min((x0 - hw).min(), (x1 - hw).min()), max((x0 + hw).max(), (x1 + hw).max()),
           min((y0 - hw).min(), (y1 - hw).min()), max((y0 + hw).max(), (y1 + hw).max()))
    info(f"{P} object extrusion, raw g-code coords", f"centre lines X {cl[0] - ox:.3f}..{cl[1] - ox:.3f}, Y {cl[2] - oy:.3f}..{cl[3] - oy:.3f}")
    devs = [mat[0] - X0, mat[1] - X1, mat[2] - Y0, mat[3] - Y1]
    check(max(abs(v) for v in devs) <= T_POS, f"{P} footprint position (bed-local)",
          f"centre lines X {cl[0]:.3f}..{cl[1]:.3f}, Y {cl[2]:.3f}..{cl[3]:.3f}; material (centre +- half width) "
          f"X {mat[0]:.3f}..{mat[1]:.3f}, Y {mat[2]:.3f}..{mat[3]:.3f}", f"X {X0}..{X1}, Y {Y0}..{Y1} +-{T_POS}")
    outward = np.maximum(sd_outline(x0, y0), sd_outline(x1, y1)) + hw     # convex outline: the ends are the extremes
    k = int(np.argmax(outward))
    check(outward.max() <= T_OUT, f"{P} material outside the rounded outline", f"max {outward.max():+.4f} mm (layer {layer[k]}, "
          f"{tp.feats[fid[k]]}, at X {x0[k]:.2f} Y {y0[k]:.2f})", f"<= {T_OUT}")
    l1 = layer == 1
    check(outward[l1].max() <= T_OUT, f"{P} first layer outside the outline (skirt/brim)", f"max {outward[l1].max():+.4f} mm; first-layer "
          f"centre lines X {min(x0[l1].min(), x1[l1].min()):.3f}..{max(x0[l1].max(), x1[l1].max()):.3f}, "
          f"Y {min(y0[l1].min(), y1[l1].min()):.3f}..{max(y0[l1].max(), y1[l1].max()):.3f}", f"<= {T_OUT}")
    forb = [f for f in feats_used if FORBIDDEN.search(f)]
    unknown = [f for f in feats_used if f not in KNOWN and f not in forb]
    check(not forb and not unknown, f"{P} feature types", f"{', '.join(feats_used)}" + (f" | FORBIDDEN {forb}" if forb else "")
          + (f" | UNKNOWN {unknown}" if unknown else ""), "no skirt, brim, support, prime tower")
    if slice_info:
        pl = [p for p in ET.fromstring(slice_info).findall("plate") if p.find("metadata[@key='index']").get("value") == str(plate)]
        objs = [(q.get("identify_id"), q.get("name")) for q in pl[0].findall("object")] if pl else []
        sup = pl[0].find("metadata[@key='support_used']").get("value") if pl else "?"
        outside = pl[0].find("metadata[@key='outside']").get("value") if pl else "?"
        ids = sorted(set(tp.object_ids))
        check(len(objs) == 1 and objs[0][1] == NAMES[plate] and ids == [objs[0][0]] and sup == "false" and outside == "false",
              f"{P} objects on the plate", f"slice_info objects {objs}, OBJECT_ID in g-code {ids}, support_used {sup}, outside {outside}",
              f"only '{NAMES[plate]}'")

    # --- purge line clearance (frame independent: both in bed-local) ---------------------------------------
    pw = float(widths.max()) if len(widths) else 0.0
    dmin, edge = math.inf, math.inf
    for (a, b) in purge:
        d = segs_seg(x0, y0, x1, y1, (a[0] + ox, a[1] + oy), (b[0] + ox, b[1] + oy))
        j = int(np.argmin(d - hw))
        if d[j] - hw[j] - pw / 2 < edge:
            edge, dmin, where = d[j] - hw[j] - pw / 2, d[j], (x0[j], y0[j], layer[j])
    check(edge >= PURGE_CLEAR, f"{P} closest approach to the purge line", f"centre to centre {dmin:.3f} mm, material edge to edge "
          f"{edge:.3f} mm (object at bed X {where[0]:.2f} Y {where[1]:.2f}, layer {where[2]}; purge width {pw:.2f})", f">= {PURGE_CLEAR}")

    # --- excluded corner -----------------------------------------------------------------------------------
    d = segs_rect(x0, y0, x1, y1, EXCLUDED) - hw
    j = int(np.argmin(d))
    check(d[j] > 0, f"{P} excluded corner X 0..18 Y 0..28 (bed-local)", f"closest extruded material {d[j]:.3f} mm away "
          f"(bed X {x0[j]:.2f} Y {y0[j]:.2f}, layer {layer[j]})", "> 0, never inside")
    draw = segs_rect(x0 - ox, y0 - oy, x1 - ox, y1 - oy, EXCLUDED) - hw
    inside_raw = (np.minimum(x0, x1) - ox < EXCLUDED[2]) & (np.minimum(y0, y1) - oy < EXCLUDED[3])
    info(f"{P} same rectangle read in raw g-code coords", f"closest material {draw.min():.3f} mm, {int(np.sum(draw <= 0))} segments touch it "
         f"(lowest raw Y at X < 18: {(np.minimum(y0, y1) - hw - oy)[inside_raw].min() if inside_raw.any() else float('nan'):.3f}); "
         f"this is the Y -{oy:g} extruder_offset of the preset, the exclusion is defined in bed-local coordinates")
    t = tp.trav[tp.trav[:, 6] == 1]
    if len(t):
        tx0, ty0, tx1, ty1 = t[:, 0] + ox, t[:, 1] + oy, t[:, 2] + ox, t[:, 3] + oy
        tb = (min(tx0.min(), tx1.min()), max(tx0.max(), tx1.max()), min(ty0.min(), ty1.min()), max(ty0.max(), ty1.max()))
        tin = segs_rect(tx0, ty0, tx1, ty1, (EXCLUDED[0], EXCLUDED[1], EXCLUDED[2] - 0.001, EXCLUDED[3] - 0.001)) <= 0
        check(tb[0] >= 0 and tb[1] <= BED and tb[2] >= 0 and tb[3] <= BED, f"{P} travel moves of the object section (bed-local)",
              f"X {tb[0]:.3f}..{tb[1]:.3f}, Y {tb[2]:.3f}..{tb[3]:.3f} (lowest Y is the move away from the purge line); {int(tin.sum())} of "
              f"{len(t)} non-extruding segments pass over the excluded corner", f"inside the bed 0..{BED:g}")

    # --- layers --------------------------------------------------------------------------------------------
    zs = np.array([l[1] for l in tp.layers])
    lh = np.array([l[2] for l in tp.layers])
    zmin = np.full(nl + 2, np.inf)
    zmax = np.full(nl + 2, -np.inf)
    lay = np.clip(layer, 0, nl + 1)
    np.minimum.at(zmin, lay, z)
    np.maximum.at(zmax, lay, z)
    seq_ok = len(zs) == nl and np.allclose(zs, LAYER_H * np.arange(1, nl + 1), atol=T_Z) and np.allclose(lh, LAYER_H, atol=T_Z)
    ext_ok = seq_ok and layer.min() == 1 and layer.max() == nl and np.allclose(zmin[1:nl + 1], zs, atol=T_Z) and np.allclose(zmax[1:nl + 1], zs, atol=T_Z)
    nozzle = float(c.get("nozzle_diameter", "nan").split(",")[0])
    odd = sorted((f, h) for f, h in tp.feature_heights if abs(h - LAYER_H) > T_Z and not (f == "Bridge" and abs(h - nozzle) < T_Z))
    thick = sorted({h for f, h in tp.feature_heights if abs(h - LAYER_H) > T_Z})
    check(seq_ok and ext_ok and not odd and tp.header.get("total layer number") == str(nl), f"{P} layers",
          f"{len(zs)} CHANGE_LAYER blocks (header says {tp.header.get('total layer number')}), Z_HEIGHT {zs.min() if len(zs) else '?'}.."
          f"{zs.max() if len(zs) else '?'} in steps of {sorted(set(np.round(np.diff(zs), 6).tolist())) if len(zs) > 1 else '?'}, layer "
          f"LAYER_HEIGHT values {sorted(set(np.round(lh, 6).tolist()))}, extrusion Z equals Z_HEIGHT in every layer: {bool(ext_ok)}; "
          f"other feature heights {thick or 'none'}" + (" (Bridge = nozzle diameter)" if thick and not odd else f" UNEXPECTED {odd}" if odd else ""),
          f"{nl} layers of {LAYER_H}")
    first_i = int(np.argmin(tp.line[o]))
    check(abs(z[first_i] - LAYER_H) < T_Z and layer[first_i] == 1 and abs(z.min() - LAYER_H) < T_Z, f"{P} first layer height",
          f"first object extrusion (line {tp.first_object_ext_line}) at Z {z[first_i]:g}, lowest extrusion Z {z.min():g}", f"{LAYER_H}")
    check(abs(z.max() - MAX_Z[plate]) < T_Z and abs(float(tp.header.get("max_z_height", "nan")) - MAX_Z[plate]) < 0.005, f"{P} maximum Z",
          f"highest extrusion Z {z.max():g} (header max_z_height {tp.header.get('max_z_height')})", f"{MAX_Z[plate]}")

    # --- temperatures --------------------------------------------------------------------------------------
    fil = sysp["filament"]
    want_n1, want_n = float(first(fil["nozzle_temperature_initial_layer"])), float(first(fil["nozzle_temperature"]))
    want_b1, want_b = float(first(fil["textured_plate_temp_initial_layer"])), float(first(fil["textured_plate_temp"]))
    before = [t_ for t_ in tp.temps if t_[0] < tp.first_object_ext_line]
    after = [t_ for t_ in tp.temps if t_[0] > tp.first_object_ext_line and t_[1] == 1]
    noz_before = [t_ for t_ in before if t_[3] in ("M104", "M109")]
    bed_before = [t_ for t_ in before if t_[3] in ("M140", "M190")]
    noz_after = sorted({t_[4] for t_ in after if t_[3] in ("M104", "M109")})
    bed_after = sorted({t_[4] for t_ in after if t_[3] in ("M140", "M190")})
    waited = [t_ for t_ in noz_before if t_[3] == "M109"]
    check(noz_before and noz_before[-1][4] == want_n1 and waited and waited[-1][4] == want_n1 and all(v == want_n for v in noz_after),
          f"{P} nozzle temperature", f"start sequence commands {[f'{t_[3]} S{t_[4]:g}' for t_ in noz_before]}; in force at the first object "
          f"extrusion {noz_before[-1][4] if noz_before else '?':g} C (last wait M109 S{waited[-1][4] if waited else '?':g}); changes during the "
          f"object {noz_after or 'none'}", f"preset: first layer {want_n1:g}, other layers {want_n:g}")
    check(bed_before and bed_before[-1][4] == want_b1 and any(t_[3] == "M190" for t_ in bed_before) and all(v == want_b for v in bed_after),
          f"{P} bed temperature", f"start sequence commands {[f'{t_[3]} S{t_[4]:g}' for t_ in bed_before]}; changes during the object "
          f"{bed_after or 'none'}", f"preset Textured PEI: first layer {want_b1:g}, other layers {want_b:g}")
    ob.per_layer_e = np.bincount(layer, weights=e, minlength=nl + 1)[1:nl + 1]
    ob.mat, ob.cl, ob.feats = mat, cl, tp.feats
    ob.efc = float(first(sysp["process"]["elefant_foot_compensation"]))
    check(abs(ob.efc - float(c.get("elefant_foot_compensation", "nan"))) < 1e-9, f"{P} elephant-foot compensation",
          f"g-code {c.get('elefant_foot_compensation')}, system preset {ob.efc:g}; first layer is drawn in by {-outward[l1].max():.3f} mm", "equal")
    return ob


def solidity(ob, mesh, layers):
    """Extruded volume / model volume for the given layers (1-based)."""
    v, t = mesh
    return np.array([ob.per_layer_e[k - 1] * A_FIL / (section_area(v, t, LAYER_H * k - LAYER_H / 2) * LAYER_H) for k in layers])


# ---------------------------------------------------------------- Box
def box_checks(ob, mesh):
    P = "plate 1 Box"
    nl = ob.nl
    x0, y0, x1, y1, w, layer, z = ob.x0, ob.y0, ob.x1, ob.y1, ob.w, ob.layer, ob.z
    slab_layers = int(round(TOP_T / LAYER_H))                                   # 15
    slab_area = outline_area() - len(TOP_HOLES) * math.pi * TOP_HOLE_R ** 2
    ring_area = outline_area() - outline_area(WALL)

    # closed top slab on the bed: solid first layers
    r = ob.per_layer_e[:3] * A_FIL / (slab_area * LAYER_H)
    check(r.min() >= SOLID_MIN and r.max() <= SOLID_MAX, f"{P} closed top on the bed: layers 1-3 solid", "extruded / (slab area "
          f"{slab_area:.1f} mm2 x {LAYER_H}) = {', '.join(f'{v:.3f}' for v in r)}", f"{SOLID_MIN}..{SOLID_MAX}")
    # coverage of layer 1: sample points on a 3 mm grid, away from the edge and the holes
    gx, gy = np.meshgrid(np.arange(X0 + 1.25, X1, 3.0), np.arange(Y0 + 1.25, Y1, 3.0))
    gx, gy = gx.ravel(), gy.ravel()
    keep = sd_outline(gx, gy) < -1.0
    for hx, hy in TOP_HOLES:
        keep &= np.hypot(gx - hx, gy - hy) > TOP_HOLE_R + 1.0
    gx, gy = gx[keep], gy[keep]
    m = layer == 1
    gap = np.full(len(gx), np.inf)
    sx0, sy0, sx1, sy1, sw = x0[m], y0[m], x1[m], y1[m], w[m]
    for i in range(0, len(gx), 200):
        px, py = gx[i:i + 200, None], gy[i:i + 200, None]
        gap[i:i + 200] = (seg_point(sx0[None], sy0[None], sx1[None], sy1[None], px, py) - sw[None] / 2).min(axis=1)
    check(gap.max() <= 0.10, f"{P} layer 1 covers the whole footprint", f"{len(gx)} sample points (3 mm grid, >1 mm from edge and holes): "
          f"largest distance to extruded material {max(gap.max(), 0):.3f} mm, {int(np.sum(gap > 0.10))} uncovered", "<= 0.10")

    # the 12 holes of the top slab are open through the slab
    cr = np.array([clear_radius(x0, y0, x1, y1, w, layer, nl, hx, hy)[:slab_layers] for hx, hy in TOP_HOLES])
    want = np.full(slab_layers, TOP_HOLE_R)
    want[0] += ob.efc
    dev = np.abs(cr - want[None])
    check(dev.max() <= T_HOLE, f"{P} 12 top holes empty in layers 1-{slab_layers} (Z <= {TOP_T})",
          f"free radius around the 12 centres X {sorted({h[0] for h in TOP_HOLES})} Y {sorted({h[1] for h in TOP_HOLES})}: layer 1 "
          f"{cr[:, 0].min():.3f}..{cr[:, 0].max():.3f} (nominal {want[0]:.3f}), layers 2-{slab_layers} {cr[:, 1:].min():.3f}.."
          f"{cr[:, 1:].max():.3f} (nominal {TOP_HOLE_R})", f"+-{T_HOLE}")
    above = np.array([clear_radius(x0, y0, x1, y1, w, layer, nl, hx, hy, reach=20.0)[slab_layers:] for hx, hy in TOP_HOLES])
    check(above.min() > 20.0, f"{P} nothing printed above the top holes", f"layers {slab_layers + 1}-{nl}: no extrusion within "
          f"{min(above.min(), 99):.1f} mm of any hole centre", "> 20")

    # above the slab: wall ring and bosses only
    up = layer > slab_layers
    px, py, idx = samples(x0[up], y0[up], x1[up], y1[up])
    depth = -sd_outline(px, py) + (w[up] / 2)[idx]                               # inner edge of the material
    centre_depth = -sd_outline(px, py)
    pz, pl = z[up][idx], layer[up][idx]
    boss = np.full(len(px), -1)
    for b, (bx, by) in enumerate(SCREWS):
        boss[(np.abs(px - bx) <= SCREW_INSET + T_SHAPE) & (np.abs(py - by) <= SCREW_INSET + T_SHAPE)] = b
    out_boss = boss < 0
    k60 = int(round(60.0 / LAYER_H))
    at60 = pl == k60
    d_wall60 = depth[at60 & out_boss].max()
    d_boss60 = depth[at60 & ~out_boss].max()
    check(d_wall60 <= WALL + T_SHAPE and d_boss60 <= BOSS_REACH + T_SHAPE, f"{P} Z 60.0: wall ring only, middle empty",
          f"deepest material from the outside: {d_wall60:.3f} mm along the walls, {d_boss60:.3f} mm at the 8 bosses; empty inside "
          f"X {X0 + d_boss60:.2f}..{X1 - d_boss60:.2f}, Y {Y0 + d_boss60:.2f}..{Y1 - d_boss60:.2f}",
          f"wall <= {WALL}+{T_SHAPE}, boss <= {BOSS_REACH}+{T_SHAPE}")
    d_wall = depth[out_boss].max()
    low = pz < BOSS_FIRST_Z
    d_low = depth[low].max()
    d_boss = depth[~out_boss].max()
    check(d_wall <= WALL + T_SHAPE and d_low <= WALL + T_SHAPE and d_boss <= BOSS_REACH + T_SHAPE,
          f"{P} all layers above the slab (Z 3.2..{BOX_H})", f"deepest material: {d_wall:.3f} mm outside the boss areas, {d_low:.3f} mm anywhere "
          f"below Z {BOSS_FIRST_Z}, {d_boss:.3f} mm in the boss areas", f"{WALL}+{T_SHAPE} / {WALL}+{T_SHAPE} / {BOSS_REACH}+{T_SHAPE}")
    # bosses: first appearance and full reach at the rim
    # The 45 degree taper from the boss tip (12 mm inside, BOSS_LEN below the rim) reaches the wall 29 mm below the rim (Z 47.2)
    # on the sides; in the corners it meets the rounded inside corner at Z 48.86.  A printable bump needs up to ~1.2 mm more.
    firsts, reach_top = [], []
    for b in range(len(SCREWS)):
        mb = (boss == b) & (centre_depth > WALL + 0.3)
        firsts.append(pz[mb].min() if mb.any() else math.inf)
        mt = (boss == b) & (pl == nl)
        reach_top.append(depth[mt].max() if mt.any() else 0.0)
    firsts, reach_top = np.array(firsts), np.array(reach_top)
    corner = np.array(CORNER_SCREW)
    z_side = BOX_H - BOSS_LEN - (BOSS_REACH - WALL)                                                  # 47.2
    tip = SCREW_INSET * math.sqrt(2) + (BOSS_REACH - SCREW_INSET)                                    # along the diagonal
    z_corner = BOX_H - BOSS_LEN - (tip - (CORNER_R * math.sqrt(2) - (CORNER_R - WALL)))              # 48.86
    reach_corner = CORNER_R - (math.hypot(BOSS_REACH - SCREW_INSET, BOSS_REACH - SCREW_INSET) - (BOSS_REACH - SCREW_INSET))   # 10.34
    ok = (firsts[~corner].min() >= z_side and firsts[~corner].max() <= z_side + 1.2 and firsts[corner].min() >= z_corner - 0.05
          and firsts[corner].max() <= z_corner + 1.2 and np.abs(reach_top[~corner] - BOSS_REACH).max() <= T_SHAPE
          and np.abs(reach_top[corner] - reach_corner).max() <= T_SHAPE and d_low <= WALL + T_SHAPE)
    check(ok, f"{P} 8 bosses only in the top ~29 mm", f"lowest Z with boss material (centre line > {WALL + 0.3:.1f} mm inside the outer "
          f"face): 4 mid-side {firsts[~corner].min():.1f}..{firsts[~corner].max():.1f} (taper starts {z_side:.1f}), 4 corners "
          f"{firsts[corner].min():.1f}..{firsts[corner].max():.1f} (taper starts {z_corner:.2f}); reach at the rim Z {BOX_H}: mid-side "
          f"{reach_top[~corner].min():.3f}..{reach_top[~corner].max():.3f} (nominal {BOSS_REACH}), corners {reach_top[corner].min():.3f}.."
          f"{reach_top[corner].max():.3f} (nominal {reach_corner:.3f})", f"first Z within 1.2 above the taper start, reach +-{T_SHAPE}")

    # pilot holes: open at the rim, 16 deep, with a floor
    pr = np.array([clear_radius(x0, y0, x1, y1, w, layer, nl, bx, by) for bx, by in SCREWS])       # (8, nl)
    k_floor = int(round((BOX_H - PILOT_DEPTH) / LAYER_H))           # last closed layer: Z 60.2
    opened, floor = pr[:, k_floor:], pr[:, k_floor - 2:k_floor]
    below = pr[:, int(round(BOSS_FIRST_Z / LAYER_H)):k_floor]
    n_floor = [int(np.argmax(row[::-1] > 0.05)) if np.any(row > 0.05) else len(row) for row in below]
    check(np.abs(opened - PILOT_R).max() <= T_HOLE and floor.max() <= 0.05, f"{P} 8 pilot holes open at the rim",
          f"free radius at the 8 screw centres X {sorted({b[0] for b in SCREWS})} Y {sorted({b[1] for b in SCREWS})}: at Z {BOX_H} "
          f"{pr[:, -1].min():.3f}..{pr[:, -1].max():.3f}, in all {opened.shape[1]} layers Z {LAYER_H * (k_floor + 1):.1f}..{BOX_H} "
          f"{opened.min():.3f}..{opened.max():.3f} (depth {LAYER_H * opened.shape[1]:.1f}); centre covered in the 2 layers below "
          f"(free radius max {floor.max():.3f}); closed floor is {min(n_floor)}..{max(n_floor)} layers thick",
          f"r {PILOT_R} +-{T_HOLE}, {PILOT_DEPTH} deep, floor below")

    # solid perimeter shell around each pilot hole: radial probes, covered by anything but sparse infill
    sparse = ob.feats.index("Sparse infill") if "Sparse infill" in ob.feats else -1
    ang = np.linspace(0, 2 * math.pi, 72, endpoint=False)
    radii = np.arange(PILOT_R + 0.05, BOSS_REACH - SCREW_INSET - 0.05 + 1e-9, 0.05)
    shell = []
    for k in sorted({k_floor + 5, int(round(70.0 / LAYER_H)), nl - 1}):
        mk = (layer == k) & (ob.fid != sparse)
        for bx, by in SCREWS:
            near = mk & (np.minimum(x0, x1) < bx + 6) & (np.maximum(x0, x1) > bx - 6) & (np.minimum(y0, y1) < by + 6) & (np.maximum(y0, y1) > by - 6)
            qx = (bx + radii[None, :] * np.cos(ang)[:, None]).ravel()
            qy = (by + radii[None, :] * np.sin(ang)[:, None]).ravel()
            inside = -sd_outline(qx, qy) > 0.05
            gap = (seg_point(x0[near][None], y0[near][None], x1[near][None], y1[near][None], qx[:, None], qy[:, None])
                   - w[near][None] / 2).min(axis=1)
            cov = ((gap <= 0.03) | ~inside).reshape(len(ang), len(radii))
            firstgap = np.where(cov.all(axis=1), len(radii), np.argmin(cov, axis=1))
            shell.append(float(radii[0] - 0.05 + 0.05 * firstgap.min()) - PILOT_R)
    shell = np.array(shell)
    check(shell.min() >= SHELL_MIN, f"{P} solid shell around the pilot holes (wall loops)", f"perimeter/solid material without a gap "
          f"for {shell.min():.2f}..{shell.max():.2f} mm around the hole wall (72 directions, 8 bosses, Z {LAYER_H * (k_floor + 5):.1f}, 70.0, "
          f"{LAYER_H * (nl - 1):.1f}; {BOSS_REACH - SCREW_INSET - PILOT_R:.2f} = out to the boss radius)", f">= {SHELL_MIN}")

    # solid walls (per-object wall_loops = 4): no sparse infill in the wall ring, full volume
    mesh_ring = section_area(*mesh, 30.0 - LAYER_H / 2)
    mesh_slab = section_area(*mesh, LAYER_H / 2)
    check(abs(mesh_ring / ring_area - 1) < 0.002 and abs(mesh_slab / slab_area - 1) < 0.002, f"{P} project mesh cross-sections",
          f"Z 0.1: {mesh_slab:.1f} mm2 (slab with 12 holes {slab_area:.1f}); Z 29.9: {mesh_ring:.1f} mm2 (3 mm wall ring {ring_area:.1f})",
          "within 0.2%")
    k_ring = np.arange(slab_layers + 1, int(round(BOSS_FIRST_Z / LAYER_H)) + 1)                      # Z 3.2..47.0
    rr = ob.per_layer_e[k_ring - 1] * A_FIL / (ring_area * LAYER_H)
    sp_ring = float(ob.e[(ob.fid == sparse) & up & (z <= BOSS_FIRST_Z + T_Z)].sum()) * A_FIL
    kx = int(round(30.0 / LAYER_H))
    cross = (layer == kx) & (np.minimum(x0, x1) < CX) & (np.maximum(x0, x1) > CX) & (y0 < CY)
    lines = sorted((float(y0[i] + (y1[i] - y0[i]) * (CX - x0[i]) / (x1[i] - x0[i]) - Y0), float(w[i]), ob.feats[ob.fid[i]])
                   for i in np.flatnonzero(cross))
    n_wall = sum(1 for l_ in lines if l_[2] in ("Outer wall", "Inner wall"))
    check(rr.min() >= 0.93 and rr.max() <= SOLID_MAX and sp_ring == 0 and n_wall >= 6, f"{P} 3 mm walls solid (wall loops)",
          f"layers Z 3.2..{BOSS_FIRST_Z}: extruded / (ring area x {LAYER_H}) {rr.min():.3f}..{rr.max():.3f}, sparse infill {sp_ring:.1f} mm3; "
          f"front wall at X {CX:g}, Z 30.0, lines by distance from the outer face: " + ", ".join(f"{l_[0]:.2f} {l_[2]} {l_[1]:.2f}" for l_ in lines),
          "ratio 0.93..1.05, no sparse infill, >= 6 wall lines across")
    # bosses: how full they are (information only; the required wall_loops = 4 leaves sparse infill inside them)
    k_boss = np.arange(int(round(BOSS_FIRST_Z / LAYER_H)) + 1, nl + 1)
    areas = np.array([section_area(*mesh, LAYER_H * k - LAYER_H / 2) for k in k_boss])
    model = (areas - ring_area) * LAYER_H
    got = ob.per_layer_e[k_boss - 1] * A_FIL - np.median(rr) * ring_area * LAYER_H
    zb = LAYER_H * k_boss
    lo, hi = zb <= LAYER_H * (k_floor - 5) + T_Z, zb > LAYER_H * k_floor + T_Z
    sp_boss = float(ob.e[(ob.fid == sparse) & (z > BOSS_FIRST_Z + T_Z)].sum()) * A_FIL
    core = pr[:, k_floor - 25:k_floor - 5].max(axis=1)
    info(f"{P} boss fill", f"material beyond the wall ring, extruded / model volume (walls: {np.median(rr):.2f}): {got.sum() / model.sum():.2f} "
         f"overall ({got.sum():.0f} of {model.sum():.0f} mm3), {got[lo].sum() / model[lo].sum():.2f} below the pilot-hole floor "
         f"(Z {zb[lo].min():.1f}..{zb[lo].max():.1f}), {got[hi].sum() / model[hi].sum():.2f} beside the pilot holes (Z {zb[hi].min():.1f}.."
         f"{zb[hi].max():.1f}); sparse infill there {sp_boss:.0f} mm3; empty circle around the screw axes in the 4 mm below the "
         f"pilot-hole floor r {core.min():.2f}..{core.max():.2f} mm")
    rs = solidity(ob, mesh, np.arange(1, slab_layers + 1))
    info(f"{P} slab layers 1-{slab_layers}", "extruded / model volume " + " ".join(f"{v:.2f}" for v in rs)
         + " (3 bottom layers, sparse infill, thick bridge layer, 4 top layers)")


# ---------------------------------------------------------------- Floor Plate
def plate_checks(ob, mesh):
    P = "plate 2 Floor Plate"
    nl = ob.nl
    x0, y0, x1, y1, w, layer = ob.x0, ob.y0, ob.x1, ob.y1, ob.w, ob.layer
    cr = np.array([clear_radius(x0, y0, x1, y1, w, layer, nl, bx, by) for bx, by in SCREWS])       # (8, 10)
    lo, hi = cr.min(axis=0), cr.max(axis=0)
    # countersink up: straight hole for the first PLATE_T - SINK_DEPTH, then a 45 degree cone to SINK_R at the top face;
    # the slicer cuts each layer at its mid height; the first layer is drawn in by the elephant-foot compensation
    mid = LAYER_H * np.arange(1, nl + 1) - LAYER_H / 2
    want = CLEAR_R + np.maximum(0.0, mid - (PLATE_T - SINK_DEPTH))
    want[0] += ob.efc
    per_layer = " ".join(f"{a:.2f}" if abs(a - b) < 0.005 else f"{a:.2f}-{b:.2f}" for a, b in zip(lo, hi))
    check(np.abs(cr[:, :2] - want[None, :2]).max() <= T_HOLE and hi[:3].max() < CLEAR_R + ob.efc + T_HOLE,
          f"{P} screw holes narrow on the bed", f"free radius at the 8 screw centres X {sorted({b[0] for b in SCREWS})} "
          f"Y {sorted({b[1] for b in SCREWS})}: layer 1 {lo[0]:.3f}..{hi[0]:.3f} (nominal {want[0]:.2f}), layer 2 {lo[1]:.3f}..{hi[1]:.3f}, "
          f"layer 3 {lo[2]:.3f}..{hi[2]:.3f} (nominal {CLEAR_R})", f"+-{T_HOLE}")
    check(lo[-1] >= SINK_R - 0.3 and hi[-1] <= SINK_R + 0.1 and abs(lo[-1] - want[-1]) <= T_HOLE, f"{P} countersinks on top",
          f"free radius in the last layer (Z {PLATE_T}): {lo[-1]:.3f}..{hi[-1]:.3f} (cone at mid-layer {want[-1]:.2f}, {SINK_R} at the face)",
          f"{SINK_R - 0.3:.1f}..{SINK_R + 0.1:.1f}")
    mono = bool(np.all(np.diff(cr[:, 1:], axis=1) >= -0.02))
    check(mono and np.abs(cr - want[None]).max() <= T_HOLE, f"{P} hole profile by layer", f"layers 1-{nl}: {per_layer}; expected "
          f"{' '.join(f'{v:.2f}' for v in want)}; largest difference {np.abs(cr - want[None]).max():.3f}; widening from layer 2 up: {mono}",
          f"+-{T_HOLE}")
    area1 = outline_area() - len(SCREWS) * math.pi * CLEAR_R ** 2
    mesh1 = section_area(*mesh, LAYER_H / 2)
    check(abs(mesh1 / area1 - 1) < 0.002, f"{P} project mesh cross-section", f"Z 0.1: {mesh1:.1f} mm2 (outline with 8 holes of "
          f"r {CLEAR_R}: {area1:.1f})", "within 0.2%")
    rs = solidity(ob, mesh, np.arange(1, nl + 1))
    check(rs.min() >= SOLID_MIN and rs.max() <= SOLID_MAX, f"{P} solid in every layer (infill 100%)",
          "extruded / model volume per layer " + " ".join(f"{v:.3f}" for v in rs), f"{SOLID_MIN}..{SOLID_MAX}")


# ---------------------------------------------------------------- re-slice with the installed slicer
def reslice(delivered):
    """Slice a copy of the delivered project again and compare it with the delivered g-code.

    The slicer orders islands differently from run to run (the g-code text is not reproducible byte for byte), so the
    comparison is per layer, not per line, and the measured values are printed coarsely."""
    work = Path(tempfile.mkdtemp(prefix="_check_toolpath-", dir=HERE))
    try:
        src, out = work / "in.3mf", work / "out"
        out.mkdir()
        shutil.copyfile(PROJECT, src)
        run = subprocess.run([str(EXE), "--slice", "0", "--arrange", "0", "--orient", "0", "--outputdir", str(out),
                              "--export-3mf", "out.gcode.3mf", str(src)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, timeout=900, creationflags=NO_WINDOW)
        result = json.loads((out / "result.json").read_text("utf-8")) if (out / "result.json").exists() else {}
        ok = run.returncode == 0 and result.get("return_code") == 0
        check(ok, "re-slice of p1s-box.3mf", f"Bambu Studio CLI exit code {run.returncode}, result.json return_code "
              f"{result.get('return_code')} '{result.get('error_string')}'", "0")
        if not ok:
            return
        for plate, tp in delivered.items():
            path = out / f"plate_{plate}.gcode"
            if not path.exists():
                check(False, f"re-slice plate {plate}", "no g-code produced")
                continue
            new = parse(path.read_text("utf-8", "replace"))
            nl = LAYERS[plate]

            def summary(t):
                o = t.section == 1
                e = np.bincount(np.clip(t.layer[o], 0, nl + 1), weights=t.e[o], minlength=nl + 2)
                return e, (min(t.x0[o].min(), t.x1[o].min()), max(t.x0[o].max(), t.x1[o].max()),
                           min(t.y0[o].min(), t.y1[o].min()), max(t.y0[o].max(), t.y1[o].max()), t.z[o].max()), len(t.layers)
            e_a, b_a, n_a = summary(tp)
            e_b, b_b, n_b = summary(new)
            rel = np.abs(e_a - e_b)[1:nl + 1] / np.maximum(e_a[1:nl + 1], 1e-9)
            dbox = max(abs(p - q) for p, q in zip(b_a, b_b))
            same_cfg = {k for k in set(tp.cfg) | set(new.cfg) if tp.cfg.get(k) != new.cfg.get(k)}
            check(n_a == n_b and rel.max() < 0.005 and dbox < 0.002 and not same_cfg, f"re-slice plate {plate} equals the delivered g-code",
                  f"layers {n_b} vs {n_a}; per-layer extrusion differs by at most {rel.max() * 100:.1f}%; total E {e_b.sum():.0f} vs "
                  f"{e_a.sum():.0f} mm; extrusion bounds differ by {dbox:.3f} mm; differing config keys {sorted(same_cfg) or 'none'}",
                  "< 0.5% per layer, < 0.002 mm")
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if work.exists():
            check(False, "re-slice clean-up", f"could not remove {work}")


def main():
    sysp = {"machine": preset("machine", PRINTER), "filament": preset("filament", FILAMENT), "process": preset("process", PROCESS)}
    gcodes, slice_info = load_gcodes()
    try:
        meshes = project_meshes()
    except Exception as err:                                        # noqa: BLE001 - reported as a failed check
        meshes = {}
        check(False, "project meshes", f"cannot read {PROJECT.name}: {err!r}")
    parsed = {}
    for plate in (1, 2):
        if plate not in gcodes:
            continue
        try:
            tp = parse(gcodes[plate])
        except Exception as err:                                    # noqa: BLE001
            check(False, f"plate {plate} g-code", f"cannot be parsed: {type(err).__name__}: {err}")
            continue
        parsed[plate] = tp
        try:
            ob = common_checks(plate, tp, sysp, slice_info)
            mesh = meshes.get(NAMES[plate])
            if ob is None:
                continue
            if mesh is None:
                check(False, f"plate {plate} mesh", f"object '{NAMES[plate]}' not found in {PROJECT.name}: {sorted(meshes)}")
                continue
            (box_checks if plate == 1 else plate_checks)(ob, mesh)
        except Exception as err:                                    # noqa: BLE001 - a crash is a failed check, not a pass
            check(False, f"plate {plate} checks aborted", f"{type(err).__name__}: {err}")
    if "--no-reslice" in sys.argv[1:]:
        info("re-slice", "skipped (--no-reslice)")
    elif parsed:
        try:
            reslice(parsed)
        except Exception as err:                                    # noqa: BLE001
            check(False, "re-slice", f"{type(err).__name__}: {err}")
    failed = RESULTS.count(False)
    print(f"{'FAIL' if failed else 'PASS'}  SUMMARY: {len(RESULTS) - failed} of {len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
