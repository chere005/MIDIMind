r"""check_settings.py - are the print settings really the owner's presets plus only the intended changes?

Independent check of the delivered print job (mm, seconds, grams). It measures
    p1s-box.3mf                 the editable Bambu Studio project
    sliced\plate_1.gcode        Box
    sliced\plate_2.gcode        Floor Plate
    sliced\p1s-box.gcode.3mf, sliced\result.json
against
    * the three system presets, resolved here from the installed profiles (inherits + include chains),
    * a reference the installed slicer writes itself: the same three presets, nothing else, a 10 mm test
      cube, sliced headless.  It shows how the slicer stores and prints every key when nothing was changed.
It does not use make_print.py.  The slicer is only run in command-line mode on the test cube, in a scratch
folder inside this folder that is deleted again (permanently).

Usage:  .venv\Scripts\python.exe -B check_settings.py
Prints one PASS/FAIL line per check with the measured value; exit code 1 if any check fails.
A WARN line is a measurement on the required setup itself (the job matches the setup, but the setup does not
do what it is meant to do); it does not change the exit code.  INFO lines are measured values only.
OBJECTS below is the complete list of intended per-object settings: change it when the required setup changes.
"""
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
HERE = Path(__file__).resolve().parent
PROJECT = HERE / "p1s-box.3mf"
SLICED = HERE / "sliced"
SLICED_3MF = SLICED / "p1s-box.gcode.3mf"
RESULT = SLICED / "result.json"

STUDIO = Path(r"C:\Program Files\Bambu Studio")
EXE = STUDIO / "bambu-studio.exe"
PROFILES = STUDIO / "resources" / "profiles" / "BBL"

# ---- the required setup (spec) -------------------------------------------------------------------------
PRINTER = "Bambu Lab P1S 0.4 nozzle"
PROCESS = "0.20mm Standard @BBL X1C"
FILAMENT = "Bambu PLA Matte @BBL P1S 0.4 nozzle"
PRINTER_MODEL, NOZZLE = "Bambu Lab P1S", "0.4"
COLOUR = "#F99963"
BED_TYPE = "Textured PEI Plate"
# plate order, object name, per-object settings (complete: nothing else may be set on the object)
OBJECTS = [
    ("Box", {"extruder": "1", "wall_loops": "4", "brim_type": "no_brim"}),
    ("Floor Plate", {"extruder": "1", "sparse_infill_density": "100%", "brim_type": "no_brim"}),
]
# part geometry (spec numbers)
BOX_VOLUME, PLATE_VOLUME = 388820.2, 115253.1           # mm3
LENGTH, WIDTH, CORNER_R = 255.0, 227.0, 12.0
BOX_H, TOP_T, PLATE_T = 76.2, 3.0, 2.0
TOP_HOLES, TOP_HOLE_D = 12, 6.35
POSITION = (0.5, 28.5)                                  # bed position of the footprint's front-left corner
SCREW_INSET, PILOT_D, PILOT_DEPTH = 8.0, 2.6, 16.0      # screw axes from the outer faces; pilot holes from the rim

# ---- tolerances ----------------------------------------------------------------------------------------
TOL_RESULT = 0.30           # reported time / weight against the rough estimate from the part volumes
TOL_BOOKKEEPING = 0.005     # g-code header against the extrusion summed from the moves
TOL_LAYER_Z = 1e-6          # mm, layer spacing
TOL_SPEED = 0.5             # mm/s, fastest move of a feature against the preset speed
TOL_LAYER_FILL = 0.03       # filament of one Floor Plate layer against a completely filled layer
TOL_SOLID = 1.0             # mm of filament printed as sparse infill in the Box above its slab (walls, bosses)
TOL_INFILL = 0.02           # sparse layer filament / solid layer filament against the infill density setting
LOOPS4_RATIO = (2.6, 3.6)   # inner wall length / outer wall length with 4 loops (3 inner per outer)
LOOPS3_RATIO = (1.7, 2.3)   # ... where only 3 loops fit: both sides of a 3 mm wall
LOOPS2_RATIO = (0.8, 1.2)   # ... with the preset's 2 loops
SLICER_TIMEOUT = 300        # s

# ---- bookkeeping -----------------------------------------------------------------------------------------
PRESET_META = {"type", "name", "inherits", "from", "setting_id", "instantiation", "include", "description",
               "filament_id", "url", "compatible_printers", "compatible_printers_condition",
               "compatible_prints", "compatible_prints_condition"}
ID_KEYS = {"printer_settings_id", "print_settings_id", "filament_settings_id"}
PART_KEYS = {"name", "matrix", "source_file", "source_object_id", "source_volume_id", "source_offset_x",
             "source_offset_y", "source_offset_z", "extruder"}
PLATE_KEYS = {"plater_id", "plater_name", "locked", "bed_type", "filament_map_mode", "gcode_file",
              "thumbnail_file", "thumbnail_no_light_file", "top_file", "pick_file", "filament_maps",
              "filament_volume_maps"}
EXTRA_FILES = ("layer_config_ranges", "layer_heights_profile", "custom_gcode_per_layer", "brim_ear_points")
FORBIDDEN_FEATURES = ("support", "skirt", "brim", "prime tower", "ironing")
ALLOWED_TOOLS = {"T0", "T1000", "T255"}     # T1000 / T255 are Bambu firmware commands of the start / end g-code
# settings whose printed value is compared directly with the resolved presets (first extruder variant)
CRITICAL = {
    "machine": ["printer_model", "printer_variant", "nozzle_diameter", "printable_area", "printable_height",
                "bed_exclude_area", "retraction_length", "z_hop", "retraction_speed", "gcode_flavor"],
    "process": ["layer_height", "initial_layer_print_height", "wall_loops", "top_shell_layers",
                "bottom_shell_layers", "sparse_infill_density", "sparse_infill_pattern", "outer_wall_speed",
                "inner_wall_speed", "sparse_infill_speed", "internal_solid_infill_speed", "top_surface_speed",
                "initial_layer_speed", "initial_layer_infill_speed", "travel_speed", "enable_support",
                "skirt_loops", "line_width", "outer_wall_line_width", "default_acceleration"],
    "filament": ["nozzle_temperature", "nozzle_temperature_initial_layer", "textured_plate_temp",
                 "textured_plate_temp_initial_layer", "filament_flow_ratio", "filament_max_volumetric_speed",
                 "filament_density", "filament_diameter", "filament_type", "fan_min_speed", "fan_max_speed",
                 "close_fan_the_first_x_layers", "slow_down_layer_time", "additional_cooling_fan_speed"],
}

failures = []
warnings = []


def check(name, ok, measured):
    print(f"{'PASS' if ok else 'FAIL'} | {name} | {measured}")
    if not ok:
        failures.append(name)
    return ok


def observe(name, ok, measured):
    """A measurement on the required setup itself: reported, but it is not a failed check."""
    print(f"{'PASS' if ok else 'WARN'} | {name} | {measured}")
    if not ok:
        warnings.append(name)
    return ok


def info(name, text):
    print(f"INFO | {name} | {text}")


def short(value, n=70):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = text.replace("\n", "\\n")
    return text if len(text) <= n else text[:n] + f"...({len(text)} chars)"


# ---- system presets --------------------------------------------------------------------------------------
def resolve(kind, name, root=PROFILES):
    """One system preset with its parents and includes: parent, then included templates, then its own keys."""
    own = json.loads((root / kind / f"{name}.json").read_text("utf-8"))
    merged = resolve(kind, own["inherits"], root) if own.get("inherits") else {}
    for include in own.get("include", []):
        merged.update({k: v for k, v in resolve(kind, include, root).items()
                       if k not in ("type", "name", "inherits", "from", "setting_id", "instantiation", "include")})
    merged.update(own)
    return merged


def as_list(value):
    return value if isinstance(value, list) else [value]


def same_scalar(a, b):
    if a == b:
        return True
    number = r"-?\d+(?:\.\d+)?"
    return bool(re.fullmatch(number, a) and re.fullmatch(number, b) and float(a) == float(b))


def same(a, b):
    """Equal values; '1.0' and '1' count as equal, a percentage and a plain number do not."""
    a, b = as_list(a), as_list(b)
    return len(a) == len(b) and all(same_scalar(x, y) for x, y in zip(a, b))


def first(value):
    return value[0] if isinstance(value, list) else value


# ---- g-code ------------------------------------------------------------------------------------------------
def duration(text):
    total = 0
    for amount, unit in re.findall(r"(\d+)([dhms])", text):
        total += int(amount) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
    return total


class Gcode:
    """Header, settings block and measurements of the moves of one sliced plate."""

    def __init__(self, path):
        self.path = path
        self.header, self.config = {}, {}
        self.version = ""
        self.e = defaultdict(float)             # (layer, feature) -> filament mm
        self.length = defaultdict(float)        # (layer, feature) -> path mm
        self.fmax = defaultdict(float)          # (feature, first layer?) -> mm/s
        self.z, self.temps, self.fans, self.tools = [], [], [], Counter()
        self.features = Counter()
        self.start = []                         # executable lines before the first layer
        self.sparse = []                        # sparse infill moves: (layer, word, x0, y0, x1, y1, i, j)
        self.total_e = 0.0
        section, layer, feature = None, 0, "Custom"
        x = y = feed = None
        with open(path, encoding="utf-8") as lines:
            for line in lines:
                if line.startswith("; ") and line.rstrip().endswith(("_BLOCK_START", "_BLOCK_END")):
                    word = line[2:].strip()
                    section = word[:-len("_BLOCK_START")] if word.endswith("_START") else None
                    continue
                if section == "HEADER":
                    if line.startswith("; BambuStudio "):
                        self.version = line[len("; BambuStudio "):].strip()
                    for part in line[2:].split(";"):
                        key, sep, value = part.partition(":")
                        if sep and len(key) < 60:
                            self.header[key.strip()] = value.strip()
                    continue
                if section == "CONFIG":
                    key, sep, value = line[2:].rstrip("\n").partition(" =")
                    if sep:
                        self.config[key] = value[1:] if value.startswith(" ") else value
                    continue
                if section != "EXECUTABLE":
                    continue
                if line.startswith(";"):
                    if line.startswith("; FEATURE: "):
                        feature = line[11:].strip()
                        self.features[feature] += 1
                    elif line.startswith("; Z_HEIGHT: "):
                        self.z.append(float(line[12:]))
                    elif line.startswith("; layer num/total_layer_count: "):
                        layer = int(line.split(": ")[1].split("/")[0])
                    if layer == 0:
                        self.start.append(line.strip())
                    continue
                code = line.split(";", 1)[0].split()
                if not code:
                    continue
                if layer == 0:
                    self.start.append(" ".join(code))
                word = code[0]
                if word in ("G0", "G1", "G2", "G3"):
                    args = {}
                    for token in code[1:]:
                        try:
                            args[token[0]] = float(token[1:])
                        except ValueError:
                            pass
                    nx, ny = args.get("X", x), args.get("Y", y)
                    if "F" in args:
                        feed = args["F"]
                    e = args.get("E", 0.0)
                    if e > 0 and None not in (x, y, nx, ny):
                        if word in ("G0", "G1"):
                            d = math.hypot(nx - x, ny - y)
                        else:
                            cx, cy = x + args.get("I", 0.0), y + args.get("J", 0.0)
                            a0, a1 = math.atan2(y - cy, x - cx), math.atan2(ny - cy, nx - cx)
                            d = math.hypot(x - cx, y - cy) * (((a0 - a1) if word == "G2" else (a1 - a0)) % (2 * math.pi))
                        if d > 0:
                            if feature == "Sparse infill":
                                self.sparse.append((layer, word, x, y, nx, ny, args.get("I", 0.0), args.get("J", 0.0)))
                            self.e[(layer, feature)] += e
                            self.length[(layer, feature)] += d
                            self.total_e += e
                            if feed and layer >= 1:
                                key = (feature, layer == 1)
                                self.fmax[key] = max(self.fmax[key], feed / 60)
                    x, y = nx, ny
                elif word in ("M104", "M109", "M140", "M190"):
                    value = next((t[1:] for t in code[1:] if t.startswith("S")), "")
                    self.temps.append((word, value, layer))
                elif word == "M106":
                    self.fans.append((" ".join(code[1:]), layer))
                elif re.fullmatch(r"T\d+", word):
                    self.tools[word] += 1

    def sparse_points(self, first_layer, step=0.05):
        """Points every `step` mm along the sparse infill moves from first_layer upward."""
        for layer, word, x0, y0, x1, y1, i, j in self.sparse:
            if layer < first_layer:
                continue
            if word in ("G0", "G1"):
                n = max(2, int(math.hypot(x1 - x0, y1 - y0) / step) + 1)
                for k in range(n):
                    yield x0 + (x1 - x0) * k / (n - 1), y0 + (y1 - y0) * k / (n - 1)
            else:
                cx, cy = x0 + i, y0 + j
                r = math.hypot(x0 - cx, y0 - cy)
                a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
                sweep = ((a0 - a1) if word == "G2" else (a1 - a0)) % (2 * math.pi)
                sign = -1 if word == "G2" else 1
                n = max(2, int(r * sweep / step) + 1)
                for k in range(n):
                    yield cx + r * math.cos(a0 + sign * sweep * k / (n - 1)), cy + r * math.sin(a0 + sign * sweep * k / (n - 1))

    def layer_e(self, layer, feature=None):
        return sum(v for (n, f), v in self.e.items() if n == layer and feature in (None, f))

    def layer_len(self, layer, feature):
        return self.length.get((layer, feature), 0.0)


# ---- reference written by the installed slicer ----------------------------------------------------------
def write_cube(path, size=10.0):
    s = size
    v = [(0, 0, 0), (s, 0, 0), (s, s, 0), (0, s, 0), (0, 0, s), (s, 0, s), (s, s, s), (0, s, s)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    with open(path, "w", encoding="ascii") as out:
        out.write("solid cube\n")
        for face in faces:
            out.write("facet normal 0 0 0\nouter loop\n")
            for i in face:
                out.write("vertex %g %g %g\n" % v[i])
            out.write("endloop\nendfacet\n")
        out.write("endsolid cube\n")


def reference(presets):
    """(project settings, g-code settings block) of a test cube sliced with the three presets and nothing else."""
    work = Path(tempfile.mkdtemp(prefix="_check_settings_", dir=HERE))
    try:
        write_cube(work / "cube.stl")
        files = {}
        for kind, preset in presets.items():
            flat = {k: v for k, v in preset.items() if k != "include"} | {"inherits": ""}
            files[kind] = work / f"{kind}.json"
            files[kind].write_text(json.dumps(flat, indent=1), "utf-8")
        run = subprocess.run(
            [str(EXE), "--load-settings", f"{files['machine']};{files['process']}", "--load-filaments",
             str(files["filament"]), "--slice", "0", "--export-3mf", "reference.3mf", "--outputdir", str(work),
             str(work / "cube.stl")],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=SLICER_TIMEOUT, cwd=str(work), creationflags=NO_WINDOW)
        if run.returncode or not (work / "reference.3mf").exists() or not (work / "plate_1.gcode").exists():
            return None, None, f"slicer exit code {run.returncode}, files {sorted(os.listdir(work))}"
        with zipfile.ZipFile(work / "reference.3mf") as z:
            settings = json.loads(z.read("Metadata/project_settings.config"))
        return settings, Gcode(work / "plate_1.gcode").config, "ok"
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        return None, None, f"{type(error).__name__}: {error}"
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if work.exists():
            check("scratch folder removed", False, str(work))


# ---- project file ------------------------------------------------------------------------------------------
def model_settings(xml):
    """objects: id -> (name, {key: value}, [part key dicts]);  plates: [(keys, [object ids])]."""
    root = ET.fromstring(xml)
    objects, plates = {}, []
    for obj in root.findall("object"):
        keys = {m.get("key"): m.get("value") for m in obj.findall("metadata") if m.get("key")}
        parts = [{m.get("key"): m.get("value") for m in part.findall("metadata") if m.get("key")}
                 | {"__subtype": part.get("subtype")} for part in obj.findall("part")]
        objects[obj.get("id")] = (keys.pop("name", None), keys, parts)
    for plate in root.findall("plate"):
        keys = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
        ids = [m.get("value") for inst in plate.findall("model_instance") for m in inst.findall("metadata")
               if m.get("key") == "object_id"]
        plates.append((keys, ids))
    return objects, plates


def build_items(xml):
    return re.findall(r'<item [^>]*?objectid="(\d+)"[^>]*?transform="([^"]*)"', xml)


# ---- rough estimates from the part volumes ---------------------------------------------------------------
def estimates(presets):
    """Filament weight and print time of both plates from the spec volumes and the preset speeds.

    Time model: every layer is filled at its feature's preset speed (limited by the filament's largest
    volumetric speed), no acceleration and no travel, plus the printer's fixed preparation time.  The Box is
    a 3 mm slab (first layer, solid shells, 15 % sparse layers, one bridging layer over them, top surface)
    plus walls and bosses printed half as outer wall and half as inner wall.
    """
    pr, fi, ma = presets["process"], presets["filament"], presets["machine"]
    num = lambda p, k: float(first(p[k]).rstrip("%"))
    h = num(pr, "layer_height")
    q_max = num(fi, "filament_max_volumetric_speed")
    density, flow = num(fi, "filament_density"), num(fi, "filament_flow_ratio")
    rate = lambda speed, width: min(num(pr, speed) * num(pr, width) * h, q_max)        # mm3/s
    first_layer = rate("initial_layer_infill_speed", "initial_layer_line_width")
    solid = rate("internal_solid_infill_speed", "internal_solid_infill_line_width")
    top = rate("top_surface_speed", "top_surface_line_width")
    sparse = rate("sparse_infill_speed", "sparse_infill_line_width")
    outer = rate("outer_wall_speed", "outer_wall_line_width")
    inner = rate("inner_wall_speed", "inner_wall_line_width")
    prepare = num(ma, "machine_prepare_compensation_time") + num(ma, "machine_load_filament_time")
    infill = num(pr, "sparse_infill_density") / 100
    bottom_n, top_n = int(num(pr, "bottom_shell_layers")), int(num(pr, "top_shell_layers"))

    # Floor Plate: every layer full
    area = PLATE_VOLUME / PLATE_T
    layers = round(PLATE_T / h)
    plate_time = area * h * (1 / first_layer + (layers - 2) / solid + 1 / top) + prepare
    plate_weight = PLATE_VOLUME * flow * density / 1000

    # Box: slab on the bed, then walls
    slab_area = LENGTH * WIDTH - (4 - math.pi) * CORNER_R ** 2 - TOP_HOLES * math.pi * (TOP_HOLE_D / 2) ** 2
    slab_layers = round(TOP_T / h)
    sparse_layers = slab_layers - bottom_n - top_n
    void = sparse_layers * h * slab_area * (1 - infill)
    box_weight = (BOX_VOLUME - void) * flow * density / 1000
    bridge = slab_area / (float(NOZZLE) + 0.05) / num(pr, "bridge_speed")              # one layer of bridging lines
    slab_time = slab_area * h * (1 / first_layer + (bottom_n - 1 + top_n - 2) / solid + 1 / top
                                 + sparse_layers * infill / sparse) + bridge
    wall_volume = BOX_VOLUME - slab_area * TOP_T
    box_time = slab_time + wall_volume * (0.5 / outer + 0.5 / inner) + prepare
    return {"Box": (box_weight, box_time), "Floor Plate": (plate_weight, plate_time)}, {
        "h": h, "q_max": q_max, "density": density, "flow": flow, "slab_area": slab_area,
        "sparse_layers": (bottom_n + 1, slab_layers - top_n), "slab_layers": slab_layers, "infill": infill}


# ==========================================================================================================
def main():
    # ---- 1. presets ------------------------------------------------------------------------------------
    presets = {"machine": resolve("machine", PRINTER), "process": resolve("process", PROCESS),
               "filament": resolve("filament", FILAMENT)}
    owner = {key: kind for kind, preset in presets.items() for key in preset if key not in PRESET_META}
    ma, pr, fi = presets["machine"], presets["process"], presets["filament"]
    check("presets resolved from the installed profiles", all(p.get("instantiation") == "true" for p in presets.values()),
          f"machine {len(ma)} keys, process {len(pr)} keys, filament {len(fi)} keys")
    check("presets belong together", PRINTER in pr.get("compatible_printers", []) and PRINTER in fi.get("compatible_printers", [])
          and ma.get("printer_model") == PRINTER_MODEL and as_list(ma.get("nozzle_diameter")) == [NOZZLE],
          f"process lists the printer {PRINTER in pr.get('compatible_printers', [])}, filament lists the printer "
          f"{PRINTER in fi.get('compatible_printers', [])}, model {ma.get('printer_model')}, nozzle {as_list(ma.get('nozzle_diameter'))}")
    info("temperatures Textured PEI selects from the filament preset",
         f"bed first layer {first(fi['textured_plate_temp_initial_layer'])} C, bed other layers {first(fi['textured_plate_temp'])} C, "
         f"nozzle first layer {first(fi['nozzle_temperature_initial_layer'])} C, nozzle other layers {first(fi['nozzle_temperature'])} C")

    ref, ref_block, state = reference(presets)
    check("reference written by the installed slicer (test cube, the three presets only)", ref is not None,
          f"{state}; {len(ref or {})} project keys, {len(ref_block or {})} g-code keys")
    ref, ref_block = ref or {}, ref_block or {}

    # ---- 2. the project -----------------------------------------------------------------------------------
    with zipfile.ZipFile(PROJECT) as z:
        names = z.namelist()
        crc = {i.filename: i.CRC for i in z.infolist()}
        prj = json.loads(z.read("Metadata/project_settings.config"))
        objects, plates = model_settings(z.read("Metadata/model_settings.config").decode("utf-8"))
        items = build_items(z.read("3D/3dmodel.model").decode("utf-8"))
        painted = sum(z.read(n).count(b"paint_") for n in names if n.startswith("3D/"))
    gcode_entries = [n for n in names if "gcode" in n.lower()]
    check("project holds no g-code", not gcode_entries and all(not p[0].get("gcode_file") for p in plates),
          f"{len(gcode_entries)} g-code entries, plate gcode_file {[p[0].get('gcode_file') for p in plates]}")

    ids = (prj.get("printer_settings_id"), prj.get("print_settings_id"), prj.get("filament_settings_id"))
    check("preset names recorded in the project", ids == (PRINTER, PROCESS, [FILAMENT]), short(list(ids), 140))
    check("presets recorded as unmodified system presets",
          prj.get("different_settings_to_system") == ["", "", ""] and prj.get("inherits_group") == ["", "", ""],
          f"different_settings_to_system {prj.get('different_settings_to_system')}, inherits_group {prj.get('inherits_group')}")
    check("project written by the installed slicer version", bool(ref) and prj.get("version") == ref.get("version"),
          f"project {prj.get('version')}, installed {ref.get('version')}")
    check("printer model and nozzle", (prj.get("printer_model"), prj.get("printer_variant"), prj.get("nozzle_diameter"))
          == (PRINTER_MODEL, NOZZLE, [NOZZLE]),
          f"{prj.get('printer_model')}, variant {prj.get('printer_variant')}, nozzle_diameter {prj.get('nozzle_diameter')}")
    counts = {k: len(as_list(prj.get(k, []))) for k in ("filament_settings_id", "filament_colour", "filament_type", "filament_ids")}
    check("one filament only", set(counts.values()) == {1} and prj.get("filament_ids") == [fi.get("filament_id")],
          f"entries {counts}, filament_ids {prj.get('filament_ids')} (preset {fi.get('filament_id')})")
    check("filament colour", [c.upper() for c in prj.get("filament_colour", [])] == [COLOUR], f"{prj.get('filament_colour')}")
    plate_beds = [p[0].get("bed_type") for p in plates]
    check("plate type", prj.get("curr_bed_type") == BED_TYPE and plate_beds == [BED_TYPE] * len(OBJECTS),
          f"project {prj.get('curr_bed_type')}, plates {plate_beds}")
    check("supports off, no skirt, global brim setting untouched",
          prj.get("enable_support") == "0" and prj.get("skirt_loops") == "0" and bool(ref) and prj.get("brim_type") == ref.get("brim_type"),
          f"enable_support {prj.get('enable_support')}, skirt_loops {prj.get('skirt_loops')}, brim_type {prj.get('brim_type')} "
          f"(slicer default {ref.get('brim_type')})")

    # plates and per-object settings
    plate_objects = [[objects.get(i, (None, {}, []))[0] for i in ids_] for _, ids_ in plates]
    check("two plates, one object each, in order", plate_objects == [[name] for name, _ in OBJECTS], f"{plate_objects}")
    by_name = {name: (keys, parts) for name, keys, parts in objects.values()}
    check("object names", sorted(by_name) == sorted(n for n, _ in OBJECTS) and len(objects) == len(OBJECTS), f"{sorted(by_name)}")
    for name, wanted in OBJECTS:
        keys, parts = by_name.get(name, ({}, []))
        check(f"{name}: per-object settings are exactly the intended ones", keys == wanted, f"{keys}")
        stray = sorted(set().union(*[set(p) for p in parts]) - PART_KEYS - {"__subtype"}) if parts else ["no part"]
        check(f"{name}: no part-level settings, no modifiers",
              not stray and len(parts) == 1 and parts[0].get("__subtype") == "normal_part" and parts[0].get("extruder", "1") == "1",
              f"{len(parts)} part(s), subtype {[p.get('__subtype') for p in parts]}, extra keys {stray}, "
              f"extruder {[p.get('extruder') for p in parts]}")
    stray = sorted(set().union(*[set(p[0]) for p in plates]) - PLATE_KEYS) if plates else ["no plate"]
    check("no plate-level setting overrides", not stray, f"extra plate keys {stray}")
    extras = [n for n in names if any(word in n for word in EXTRA_FILES)]
    check("no layer ranges, variable layer height, custom g-code or painting", not extras and painted == 0,
          f"files {extras}, painted facets {painted}")

    # ---- 3. key by key: project settings against the presets ----------------------------------------------
    formatting, defaults, intended, bookkeeping, unexplained = [], 0, [], [], []
    for key in sorted(prj):
        value = prj[key]
        if key in ID_KEYS:
            continue
        if key in owner:
            preset_value = presets[owner[key]][key]
            if same(value, preset_value):
                continue
            if key in ref and ref[key] == value:
                formatting.append(key)          # the slicer itself writes the preset's value this way
            else:
                unexplained.append(f"{key}: {owner[key]} preset {short(preset_value)} -> project {short(value)}")
        elif key == "curr_bed_type" and value == BED_TYPE:
            intended.append(f"curr_bed_type: slicer default {short(ref.get(key, '?'))} -> {value}")
        elif key == "filament_colour" and [c.upper() for c in value] == [COLOUR]:
            intended.append(f"filament_colour: slicer default {short(ref.get(key, '?'))} -> {short(value)}")
        elif key in ref and ref[key] == value:
            defaults += 1
        elif key == "flush_volumes_matrix" and value == ["0"]:
            bookkeeping.append("flush_volumes_matrix: 1 x 1 for the single filament")
        else:
            unexplained.append(f"{key}: slicer default {short(ref.get(key, '<absent>'))} -> project {short(value)}")
    not_stored = sorted(k for k in owner if k not in prj)
    lost = [k for k in not_stored if k in ref] + sorted(k for k in ref if k not in prj)
    check("project settings equal the resolved presets, key by key", not unexplained and not lost,
          f"{len(prj)} keys: {sum(1 for k in prj if k in owner)} preset keys compared, "
          f"{len(formatting)} written in the slicer's own number format, {defaults} slicer defaults equal to the reference, "
          f"unexplained {len(unexplained)}, missing {len(lost)}")
    for line in unexplained:
        info("  UNEXPLAINED project setting", line)
    for key in lost:
        info("  MISSING project setting", key)
    filament_tables = {k: len(as_list(fi[k])) for k in fi if k.startswith("filament_dev_")}
    check("filament drying tables complete (the command line cuts them to one value)",
          all(same(prj.get(k, []), fi[k]) for k in filament_tables),
          f"{len(filament_tables)} filament_dev_* keys, lengths in project {[len(prj.get(k, [])) for k in sorted(filament_tables)]}")

    # ---- 4. g-code ---------------------------------------------------------------------------------------
    estimate, model = estimates(presets)
    result = json.loads(RESULT.read_text("utf-8")) if RESULT.exists() else {}
    check("slicer result", result.get("return_code") == 0 and result.get("error_string") == "Success."
          and [p.get("objects", [{}])[0].get("name") for p in result.get("sliced_plates", [])] == [n for n, _ in OBJECTS]
          and not any(p.get("warning_message") for p in result.get("sliced_plates", [])),
          f"return_code {result.get('return_code')}, '{result.get('error_string')}', plates "
          f"{[p.get('objects', [{}])[0].get('name') for p in result.get('sliced_plates', [])]}, warnings "
          f"{[p.get('warning_message') for p in result.get('sliced_plates', [])]}")

    gcodes = []
    for number, (name, _) in enumerate(OBJECTS, 1):
        path = SLICED / f"plate_{number}.gcode"
        if not check(f"plate {number}: g-code exists", path.exists(), path.name):
            gcodes.append(None)
            continue
        gcodes.append(Gcode(path))
    area_filament = math.pi / 4 * float(first(fi["filament_diameter"])) ** 2
    gcode_diffs = {}
    for number, ((name, _), g) in enumerate(zip(OBJECTS, gcodes), 1):
        if g is None:
            continue
        tag = f"plate {number} {name}"
        block = g.config

        # settings block against the reference block
        diffs, bad = [], []
        for key in sorted(set(block) | set(ref_block)):
            a, r = block.get(key), ref_block.get(key)
            if a == r:
                continue
            if key == "curr_bed_type" and a == BED_TYPE:
                diffs.append(("intended", key, r, a))
            elif key == "filament_colour" and a is not None and a.upper() == COLOUR:
                diffs.append(("intended", key, r, a))
            elif key in filament_tables and a in (",".join(as_list(fi[key])), ";".join(as_list(fi[key]))):
                diffs.append(("bookkeeping: full preset table, the reference is cut to one value", key, r, a))
            elif key == "flush_volumes_matrix" and a == "0":
                diffs.append(("bookkeeping: 1 x 1 for the single filament", key, r, a))
            elif key == "enable_prime_tower" and a == "0" and r == "1" and not any("tower" in f.lower() for f in g.features):
                diffs.append(("bookkeeping: the command line writes 0 when it slices a project (the project keeps the preset's 1); one filament, no tower is printed", key, r, a))
            else:
                bad.append(f"{key}: reference {short(r if r is not None else '<absent>')} -> g-code {short(a if a is not None else '<absent>')}")
        gcode_diffs[number] = diffs
        check(f"{tag}: g-code settings block equals the reference block", bool(ref_block) and not bad,
              f"{len(block)} keys, {len(diffs)} differ as intended or as bookkeeping, unexplained {len(bad)}")
        for line in bad:
            info("  UNEXPLAINED g-code setting", line)
        unexplained += [f"g-code plate {number}: {line}" for line in bad]

        # print-relevant values straight against the presets
        wrong = []
        for kind, keys in CRITICAL.items():
            for key in keys:
                want = presets[kind][key]
                want = ",".join(want) if key in ("printable_area", "bed_exclude_area") else first(want)
                got = block.get(key, "<absent>").strip('"')
                if not same_scalar(got, want):
                    wrong.append(f"{key} {got} (preset {want})")
        check(f"{tag}: print-relevant settings in the g-code equal the presets", not wrong,
              f"{sum(len(k) for k in CRITICAL.values())} keys compared, wrong: {wrong or 'none'}; layer_height {block.get('layer_height')}, "
              f"nozzle_temperature {block.get('nozzle_temperature')}, textured_plate_temp {block.get('textured_plate_temp')}, "
              f"outer_wall_speed {block.get('outer_wall_speed')}, wall_loops {block.get('wall_loops')}, "
              f"sparse_infill_density {block.get('sparse_infill_density')}")
        names_in_block = (block.get("printer_settings_id"), block.get("print_settings_id"), block.get("filament_settings_id", "").strip('"'))
        check(f"{tag}: presets, plate type, colour, variant in the g-code",
              names_in_block == (PRINTER, PROCESS, FILAMENT) and block.get("curr_bed_type") == BED_TYPE
              and block.get("filament_colour", "").upper() == COLOUR and block.get("filament_extruder_variant", "").strip('"') == "Direct Drive Standard"
              and block.get("different_settings_to_system") == ";;" and g.version == prj.get("version"),
              f"{names_in_block}, {block.get('curr_bed_type')}, {block.get('filament_colour')}, "
              f"{block.get('filament_extruder_variant')}, different_settings_to_system '{block.get('different_settings_to_system')}', "
              f"BambuStudio {g.version}")

        # what the moves really do
        start = "\n".join(g.start)
        purge = [i for i, line in enumerate(g.start) if line.startswith(("G1 X18.0 Y1.0 Z0.8", "G0 X240 E15", "G0 X18 E15"))]
        check(f"{tag}: start g-code is the P1S one with the nozzle load line X18 -> X240",
              ";===== machine: P1S-0.4" in start and len(purge) == 3 and purge == sorted(purge)
              and [g.start[i].split()[1] for i in purge] == ["X18.0", "X240", "X18"],
              f"P1S-0.4 marker {';===== machine: P1S-0.4' in start}, load line moves {[g.start[i][:22] for i in purge]}")
        check(f"{tag}: Textured PEI branch of the start g-code taken", "G29.1 Z-0.04" in start, f"'G29.1 Z-0.04' present {'G29.1 Z-0.04' in start}")
        bed = sorted({v for w, v, layer in g.temps if w in ("M140", "M190") and layer == 0})
        bed_later = sorted({v for w, v, layer in g.temps if w in ("M140", "M190") and layer > 0})
        want_bed = first(fi["textured_plate_temp_initial_layer"])
        check(f"{tag}: bed temperature", bed == [want_bed] and first(fi["textured_plate_temp"]) == want_bed and bed_later in ([], ["0"]),
              f"M140/M190 before the first layer {bed} C, later {bed_later} (preset {want_bed}/{first(fi['textured_plate_temp'])})")
        waits = [v for w, v, layer in g.temps if w == "M109" and layer == 0]
        nozzle_later = sorted({v for w, v, layer in g.temps if w in ("M104", "M109") and layer > 0})
        want_nozzle = first(fi["nozzle_temperature_initial_layer"])
        check(f"{tag}: nozzle temperature", waits[-1:] == [want_nozzle] and first(fi["nozzle_temperature"]) == want_nozzle
              and nozzle_later in ([], ["0"]),
              f"last M109 before the first layer {waits[-1:]} C, later {nozzle_later} (preset {want_nozzle}/{first(fi['nozzle_temperature'])})")
        part_fan = sorted({int(c[1:]) for c, layer in g.fans if re.fullmatch(r"S\d+", c) and layer >= 2}, reverse=True)
        first_fan = sorted({int(c[1:]) for c, layer in g.fans if re.fullmatch(r"S\d+", c) and layer == 1})
        aux = sorted({c for c, layer in g.fans if c.startswith("P2 ") and layer >= 1})
        want_fan = round(float(first(fi["fan_min_speed"])) * 2.55)
        want_aux = int(float(first(fi["additional_cooling_fan_speed"])) * 2.55)
        check(f"{tag}: cooling fans", part_fan[:1] == [want_fan] and first_fan in ([], [0]) and f"P2 S{want_aux}" in aux,
              f"part fan from layer 2 {part_fan} (preset {want_fan}), on layer 1 {first_fan}, auxiliary fan {aux} (preset S{want_aux})")
        check(f"{tag}: one tool, one filament", set(g.tools) <= ALLOWED_TOOLS and g.header.get("filament") == "1",
              f"tool commands {dict(g.tools)}, header 'filament: {g.header.get('filament')}'")
        forbidden = sorted(f for f in g.features if any(word in f.lower() for word in FORBIDDEN_FEATURES))
        check(f"{tag}: no support, skirt, brim, prime tower", not forbidden, f"features {sorted(g.features)}")
        height = BOX_H if name == "Box" else PLATE_T
        steps = [b - a for a, b in zip([0.0] + g.z, g.z)]
        check(f"{tag}: layer height", len(g.z) == round(height / model["h"]) and all(abs(s - model["h"]) <= TOL_LAYER_Z for s in steps)
              and abs(g.z[-1] - height) <= TOL_LAYER_Z,
              f"{len(g.z)} layers of {min(steps):.4f}..{max(steps):.4f}, top at Z {g.z[-1]:.4f}")

        # speeds: fastest move of each feature against the preset (first variant), capped by the volumetric limit
        h = model["h"]
        speed = lambda k: float(first(pr[k]).rstrip("%"))
        cap = lambda width: model["q_max"] / (speed(width) * h - (1 - math.pi / 4) * h * h)
        want_speed = {
            ("Outer wall", False): min(speed("outer_wall_speed"), cap("outer_wall_line_width")),
            ("Inner wall", False): min(speed("inner_wall_speed"), cap("inner_wall_line_width")),
            ("Sparse infill", False): min(speed("sparse_infill_speed"), cap("sparse_infill_line_width")),
            ("Internal solid infill", False): min(speed("internal_solid_infill_speed"), cap("internal_solid_infill_line_width")),
            ("Top surface", False): min(speed("top_surface_speed"), cap("top_surface_line_width")),
            ("Bridge", False): speed("bridge_speed"),
            ("Outer wall", True): speed("initial_layer_speed"),
            ("Inner wall", True): speed("initial_layer_speed"),
            ("Bottom surface", True): speed("initial_layer_infill_speed"),
        }
        off = {k: (round(g.fmax[k], 1), round(v, 1)) for k, v in want_speed.items() if k in g.fmax and abs(g.fmax[k] - v) > TOL_SPEED}
        measured = ", ".join(f"{f}{' L1' if l1 else ''} {g.fmax[(f, l1)]:.1f}" for (f, l1) in want_speed if (f, l1) in g.fmax)
        check(f"{tag}: feature speeds are the preset's (standard nozzle variant)", not off and len([k for k in want_speed if k in g.fmax]) >= 7,
              f"fastest mm/s: {measured}; off {off or 'none'}")

        # per-object settings as printed
        ratio = lambda layer: g.layer_len(layer, "Inner wall") / max(g.layer_len(layer, "Outer wall"), 1e-9)
        if name == "Box":
            slab = range(2, model["slab_layers"])                       # slab layers above the first, below its top
            walls = range(model["slab_layers"] + 2, len(g.z) - 2)       # clear of the slab top and the rim
            slab_ratio = [ratio(n) for n in slab]
            wall_ratio = [ratio(n) for n in walls]
            check(f"{tag}: wall_loops 4 as printed", LOOPS4_RATIO[0] <= min(slab_ratio) and max(slab_ratio) <= LOOPS4_RATIO[1]
                  and LOOPS3_RATIO[0] <= min(wall_ratio) and max(wall_ratio) <= LOOPS3_RATIO[1],
                  f"inner/outer wall length {min(slab_ratio):.2f}..{max(slab_ratio):.2f} in the slab (4 loops: {LOOPS4_RATIO}), "
                  f"{min(wall_ratio):.2f}..{max(wall_ratio):.2f} in the 3 mm walls (3 loops from each side: {LOOPS3_RATIO})")
            box_infill = float(by_name.get("Box", ({}, []))[0].get("sparse_infill_density", prj.get("sparse_infill_density", "0")).rstrip("%")) / 100
            above = {n: g.layer_e(n, "Sparse infill") for n in range(model["slab_layers"] + 1, len(g.z) + 1)}
            hollow = [n for n, e in above.items() if e > 0]
            wall_sparse = sum(above.values())
            where = f"layers {hollow[0]}..{hollow[-1]} (Z {g.z[hollow[0] - 1] - h:.1f}..{g.z[hollow[-1] - 1]:.1f})" if hollow else "no layer"
            offset = [float(v) for v in first(ma["extruder_offset"]).split("x")]      # g-code = bed position - nozzle offset
            screws = [(POSITION[0] + u - offset[0], POSITION[1] + v - offset[1])
                      for u in (SCREW_INSET, LENGTH / 2, LENGTH - SCREW_INSET) for v in (SCREW_INSET, WIDTH / 2, WIDTH - SCREW_INSET)
                      if (u, v) != (LENGTH / 2, WIDTH / 2)]
            pilot_layer = math.floor((BOX_H - PILOT_DEPTH) / h + 1e-9) + 1          # first layer cut by the pilot holes
            near = min((math.hypot(px - sx, py - sy) for px, py in g.sparse_points(pilot_layer) for sx, sy in screws), default=None)
            beside = "none beside the pilot holes" if near is None else (
                f"beside the pilot holes it comes within {near:.2f} mm of a screw axis (hole radius {PILOT_D / 2}, "
                f"solid ring about {near - PILOT_D / 2 - float(first(pr['sparse_infill_line_width'])) / 2:.2f} mm)")
            observe(f"{tag}: walls and screw bosses printed solid (the purpose of wall_loops 4)", wall_sparse <= TOL_SOLID or box_infill >= 0.999,
                    f"{wall_sparse:.1f} mm of filament printed as {box_infill:.0%} sparse infill above the slab, in {where}; "
                    f"about {wall_sparse * area_filament / max(box_infill, 1e-9):.0f} mm3 of the part is such infill; {beside} "
                    f"(tolerance {TOL_SOLID} mm of filament)")
            lo, hi = model["sparse_layers"]
            solid_e = g.layer_e(2, "Internal solid infill")
            density = [g.layer_e(n, "Sparse infill") / max(solid_e, 1e-9) for n in range(lo, hi)]
            check(f"{tag}: infill of the slab is the preset's {model['infill']:.0%}", bool(density) and abs(min(density) - model["infill"]) <= TOL_INFILL
                  and abs(max(density) - model["infill"]) <= TOL_INFILL and abs(box_infill - model["infill"]) < 1e-9,
                  f"sparse/solid filament per layer {min(density):.3f}..{max(density):.3f} in layers {lo}..{hi - 1}, Box setting {box_infill:.0%}")
        else:
            full = PLATE_VOLUME / PLATE_T * h * model["flow"] / area_filament
            fill = [g.layer_e(n) / full for n in range(1, len(g.z) + 1)]
            check(f"{tag}: sparse_infill_density 100 % as printed", all(abs(f - 1) <= TOL_LAYER_FILL for f in fill),
                  f"filament per layer / completely filled layer {min(fill):.4f}..{max(fill):.4f} over {len(fill)} layers")
            loops = [ratio(n) for n in range(2, len(g.z))]
            check(f"{tag}: wall loops are the preset's 2", LOOPS2_RATIO[0] <= min(loops) and max(loops) <= LOOPS2_RATIO[1],
                  f"inner/outer wall length {min(loops):.2f}..{max(loops):.2f}")

        # reported results
        weight = float(g.header.get("total filament weight [g]", "nan"))
        seconds = duration(g.header.get("total estimated time", ""))
        own_weight = g.total_e * area_filament * model["density"] / 1000
        plate_result = (result.get("sliced_plates") or [{}] * number)[number - 1]
        result_weight = sum(f.get("total_used_g", 0) for f in plate_result.get("filaments", []))
        check(f"{tag}: reported weight is the filament in the moves", abs(own_weight / weight - 1) <= TOL_BOOKKEEPING
              and abs(result_weight - weight) <= 0.01,
              f"header {weight:.2f} g, moves {g.total_e:.1f} mm = {own_weight:.2f} g, result.json {result_weight:.2f} g")
        want_weight, want_time = estimate[name]
        check(f"{tag}: weight against the estimate from the part volume", abs(weight / want_weight - 1) <= TOL_RESULT,
              f"{weight:.2f} g, estimate {want_weight:.1f} g, {weight / want_weight - 1:+.1%} (tolerance {TOL_RESULT:.0%})")
        check(f"{tag}: print time against the estimate from the part volume", abs(seconds / want_time - 1) <= TOL_RESULT
              and abs(plate_result.get("total_predication", -1e9) - seconds) <= 2,
              f"{seconds} s ({seconds / 3600:.2f} h), estimate {want_time:.0f} s, {seconds / want_time - 1:+.1%} (tolerance {TOL_RESULT:.0%}), "
              f"result.json {plate_result.get('total_predication', float('nan')):.0f} s")

    if all(g is not None for g in gcodes) and len(gcodes) == 2:
        differ = sorted(k for k in set(gcodes[0].config) | set(gcodes[1].config) if gcodes[0].config.get(k) != gcodes[1].config.get(k))
        check("both plates printed with the same settings block", not differ, f"differing keys {differ or 'none'}")

    # ---- 5. the sliced folder belongs to this project ------------------------------------------------------
    if check("sliced project exists", SLICED_3MF.exists(), SLICED_3MF.name):
        with zipfile.ZipFile(SLICED_3MF) as z:
            sliced_names = z.namelist()
            sliced_crc = {i.filename: i.CRC for i in z.infolist()}
            sliced_prj = json.loads(z.read("Metadata/project_settings.config"))
            sliced_objects, sliced_plates = model_settings(z.read("Metadata/model_settings.config").decode("utf-8"))
            sliced_items = build_items(z.read("3D/3dmodel.model").decode("utf-8"))
            embedded = {n: z.read(n) for n in sliced_names if n.endswith(".gcode")}
            md5 = {n[:-4]: z.read(n).decode().strip().lower() for n in sliced_names if n.endswith(".gcode.md5")}
            slice_info = ET.fromstring(z.read("Metadata/slice_info.config"))
        differ = sorted(k for k in set(prj) | set(sliced_prj) if prj.get(k) != sliced_prj.get(k))
        check("sliced project carries the project's settings", not differ, f"{len(sliced_prj)} keys, differing {differ or 'none'}")
        meshes = [n for n in names if n.startswith("3D/Objects/")]
        check("sliced project carries the project's meshes and positions",
              bool(meshes) and all(crc[n] == sliced_crc.get(n) for n in meshes) and items == sliced_items,
              f"{len(meshes)} meshes with equal CRC {[crc[n] == sliced_crc.get(n) for n in meshes]}, build transforms equal {items == sliced_items}")
        strip = lambda objs: sorted((name, sorted(keys.items())) for name, keys, _ in objs.values())
        check("sliced project carries the project's per-object settings", strip(objects) == strip(sliced_objects),
              f"{strip(sliced_objects)}")
        same_files = []
        for number in range(1, len(OBJECTS) + 1):
            path, entry = SLICED / f"plate_{number}.gcode", f"Metadata/plate_{number}.gcode"
            data = path.read_bytes() if path.exists() else b""
            same_files.append(bool(data) and embedded.get(entry) == data and md5.get(entry) == hashlib.md5(data).hexdigest())
        check("plate g-codes are the ones inside the sliced project", all(same_files), f"identical and md5 correct {same_files}")
        used = []
        for plate in slice_info.findall("plate"):
            meta = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
            filaments = [(f.get("type"), f.get("color"), f.get("tray_info_idx")) for f in plate.findall("filament")]
            used.append((meta.get("support_used"), meta.get("nozzle_diameters"), meta.get("timelapse_type"), filaments))
        check("slice info: no support, 0.4 nozzle, traditional timelapse mode, one filament",
              used == [("false", NOZZLE, prj.get("timelapse_type"), [(first(fi["filament_type"]), COLOUR, fi.get("filament_id"))])] * len(OBJECTS)
              and prj.get("timelapse_type") == ref.get("timelapse_type"), f"{used}")

    # ---- 6. every difference from the resolved presets ---------------------------------------------------
    print("---- differences from the resolved presets ----")
    for line in intended:
        info("DIFF intended (project)", line)
    for name, wanted in OBJECTS:
        keys = by_name.get(name, ({}, []))[0]
        for key, value in sorted(keys.items()):
            base = prj.get(key, "<not a project key>")
            if key == "extruder" or value == base:
                continue
            kind = "intended" if wanted.get(key) == value else "UNEXPLAINED"
            unexplained += [f"object {name}: {key}"] if kind == "UNEXPLAINED" else []
            info(f"DIFF {kind} (object {name})", f"{key}: preset {short(base)} -> {value}")
    for line in bookkeeping:
        info("DIFF bookkeeping (project)", line)
    info("DIFF bookkeeping (project)", f"preset names are stored as {sorted(ID_KEYS)}; the process preset's compatible_printers as "
         f"print_compatible_printers ({'equal' if prj.get('print_compatible_printers') == pr.get('compatible_printers') else 'DIFFERENT'})")
    info("DIFF bookkeeping (project)", f"{len(formatting)} preset values in the slicer's own number format: {', '.join(formatting) or 'none'}")
    info("DIFF bookkeeping (project)", f"{len(not_stored)} preset keys this slicer version does not store (absent from its own reference too): "
         f"{', '.join(not_stored) or 'none'}")
    for number, diffs in sorted(gcode_diffs.items()):
        for kind, key, r, a in diffs:
            info(f"DIFF {kind} (g-code plate {number})", f"{key}: reference {short(r if r is not None else '<absent>', 40)} -> {short(a, 40)}")
    info("DIFF unexplained", "; ".join(unexplained) or "none")

    # ---- 7. the profiles the owner's Bambu Studio GUI uses (information only, never fails) ----------------
    try:
        gui = Path(os.environ["APPDATA"]) / "BambuStudio" / "system"
        if (gui / "BBL.json").exists():
            versions = [json.loads((p / "BBL.json").read_text("utf-8")).get("version") for p in (gui, PROFILES.parent)]
            differ = []
            for kind, name in (("machine", PRINTER), ("process", PROCESS), ("filament", FILAMENT)):
                theirs = resolve(kind, name, gui / "BBL")
                differ += [f"{k}: GUI {short(theirs.get(k, '<absent>'), 30)} / installed {short(presets[kind].get(k, '<absent>'), 30)}"
                           for k in sorted(set(theirs) | set(presets[kind])) if theirs.get(k) != presets[kind].get(k)]
            info("profiles of the GUI (AppData copy) against the installed ones",
                 f"version {versions[0]} / {versions[1]}; differing keys of the three presets: {differ or 'none'}")
    except (OSError, KeyError, ValueError) as error:
        info("profiles of the GUI (AppData copy)", f"not compared: {type(error).__name__}: {error}")

    print(f"---- {'ALL CHECKS PASSED' if not failures else str(len(failures)) + ' CHECK(S) FAILED: ' + '; '.join(failures)}"
          f"{', ' + str(len(warnings)) + ' WARNING(S): ' + '; '.join(warnings) if warnings else ''} ----")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
