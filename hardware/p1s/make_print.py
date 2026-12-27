r"""Builds p1s-box.3mf, the Bambu Studio print project for the parts in make_box.py (mm).

Plate 1: the Box, upside down (closed top on the bed).  Plate 2: the Floor Plate, countersinks up.
Steps: part builders -> print orientation -> STL -> Bambu Studio CLI (writes a two-plate project from
the system presets) -> object names, bed positions and per-object settings are set in that project.

Usage:  .venv\Scripts\python.exe -B make_print.py [--slice]
--slice also slices the finished project headless into the folder "sliced".
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

from build123d import Axis, export_stl

import make_box

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
HERE = Path(__file__).resolve().parent
OUT = HERE / "p1s-box.3mf"
SLICED = HERE / "sliced"

STUDIO = Path(r"C:\Program Files\Bambu Studio")
EXE = STUDIO / "bambu-studio.exe"
PROFILES = STUDIO / "resources" / "profiles" / "BBL"

PRINTER = "Bambu Lab P1S 0.4 nozzle"
PROCESS = "0.20mm Standard @BBL X1C"
FILAMENT = "Bambu PLA Matte @BBL P1S 0.4 nozzle"
COLOUR = "#F99963"
BED_TYPE = "Textured PEI Plate"

CENTRE = (128.0, 142.0)         # bed position of both footprints: X 0.5..255.5, Y 28.5..255.5
PLATE_STRIDE = 256.0 * 1.2      # Bambu Studio lays plates out side by side, 1.2 bed widths apart

CHORD = 0.005                   # largest distance between mesh and true surface
ANGLE = 0.1                     # radians per facet: 63 or more sides on every hole

# name, builder, settings on the object
PARTS = [
    ("Box", make_box.box, {"wall_loops": "4", "brim_type": "no_brim"}),
    ("Floor Plate", make_box.plate, {"sparse_infill_density": "100%", "brim_type": "no_brim"}),
]
CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"


def print_solid(builder):
    """The part turned over (a rotation, both parts print that way up), centred on X/Y, standing on Z = 0."""
    (solid,) = builder().solids()
    solid = solid.rotate(Axis.X, 180)
    b = solid.bounding_box()
    return solid.translate((-(b.min.X + b.max.X) / 2, -(b.min.Y + b.max.Y) / 2, -b.min.Z))


def preset(kind, name):
    """A system preset with its parents and includes merged in; the CLI does not do this itself."""
    own = json.loads((PROFILES / kind / f"{name}.json").read_text("utf-8"))
    merged = preset(kind, own["inherits"]) if own.get("inherits") else {}
    for include in own.pop("include", []):
        merged.update(preset(kind, include))
    merged.update(own)
    return merged


def write_preset(folder, kind, name, **extra):
    path = folder / f"{kind}.json"
    path.write_text(json.dumps(preset(kind, name) | {"inherits": ""} | extra, indent=1), "utf-8")
    return str(path)


def studio(outdir, *args):
    """Run the Bambu Studio CLI. It is a GUI program, so it prints nothing; result.json has the outcome."""
    run = subprocess.run([str(EXE), *args, "--arrange", "0", "--orient", "0", "--outputdir", str(outdir)],
                         stdin=subprocess.DEVNULL, capture_output=True, creationflags=NO_WINDOW)
    result = outdir / "result.json"
    text = result.read_text("utf-8") if result.exists() else "no result.json"
    if run.returncode:
        raise SystemExit(f"Bambu Studio CLI failed with exit code {run.returncode}\n{text}")
    return text


def template(folder):
    """Let the CLI write a two-plate project holding the meshes and the presets."""
    plates = []
    for name, builder, _ in PARTS:
        stl = folder / f"{name}.stl"
        if not export_stl(print_solid(builder), stl, tolerance=CHORD, angular_tolerance=ANGLE):
            raise SystemExit(f"could not write {stl}")
        plates.append({
            "plate_name": name, "need_arrange": False, "plate_params": {"curr_bed_type": BED_TYPE},
            "objects": [{"path": str(stl), "count": 1, "filaments": [1], "assemble_index": [1],
                         "pos_x": [CENTRE[0]], "pos_y": [CENTRE[1]], "pos_z": [0.0]}],
        })
    listing = folder / "plates.json"
    listing.write_text(json.dumps({"plates": plates}, indent=1), "utf-8")
    machine = write_preset(folder, "machine", PRINTER)
    process = write_preset(folder, "process", PROCESS)
    filament = write_preset(folder, "filament", FILAMENT, filament_colour=[COLOUR])
    studio(folder, "--load-settings", f"{machine};{process}", "--load-filaments", filament,
           "--curr-bed-type", BED_TYPE, "--load-assemble-list", str(listing), "--export-3mf", "template.3mf")
    return folder / "template.3mf"


def sub1(pattern, new, text):
    text, n = re.subn(pattern, lambda m: new, text, count=1, flags=re.S)
    if n != 1:
        raise SystemExit(f"unexpected project structure: {pattern}")
    return text


def place_objects(model):
    """Move the position from inside each object to its build item, as Bambu Studio itself saves it."""
    components = re.findall(r'<component [^>]*?transform="([^"]*)"', model)
    items = re.findall(r'<item [^>]*?transform="([^"]*)"', model)
    if len(components) != len(PARTS) or len(items) != len(PARTS):
        raise SystemExit("unexpected number of objects in the CLI project")
    for i, (component, item) in enumerate(zip(components, items)):
        height = component.split()[11]          # the mesh is centred on its own middle
        stride = float(item.split()[9])
        if abs(stride - i * PLATE_STRIDE) > 1e-3:
            raise SystemExit(f"plate {i + 1} is at X {stride}, expected {i * PLATE_STRIDE}")
        x = i * PLATE_STRIDE + CENTRE[0]
        model = sub1(f'(?<=transform="){re.escape(component)}(?="/>\n   </components>)', "1 0 0 0 1 0 0 0 1 0 0 0", model)
        model = sub1(f'(?<=transform="){re.escape(item)}(?=" printable)', f"1 0 0 0 1 0 0 0 1 {x:.9g} {CENTRE[1]:.9g} {height}",
                     model)
    return model


def name_objects(settings):
    """Object names and per-object settings; plate settings stay as the CLI wrote them."""
    root = ET.fromstring(settings)
    objects = root.findall("object")
    if len(objects) != len(PARTS):
        raise SystemExit("unexpected number of objects in the CLI project settings")
    for obj, (name, _, overrides) in zip(objects, PARTS):
        obj.find("metadata[@key='name']").set("value", name)
        for i, (key, value) in enumerate({"extruder": "1", **overrides}.items(), 1):
            obj.insert(i, ET.Element("metadata", key=key, value=value))
        (part,) = obj.findall("part")
        part.find("metadata[@key='name']").set("value", name)
        part.find("metadata[@key='matrix']").set("value", "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1")
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def restore_filament(project):
    """The CLI keeps only the first value of the filament's drying tables; put the preset's full tables back."""
    config = json.loads(project)
    for key, value in preset("filament", FILAMENT).items():
        if key.startswith("filament_dev_") and len(config.get(key, value)) < len(value):
            config[key] = value
    return json.dumps(config, indent=4, ensure_ascii=False) + "\n"


def finish(source, target):
    edits = {"3D/3dmodel.model": place_objects, "Metadata/model_settings.config": name_objects,
             "Metadata/project_settings.config": restore_filament}
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename in edits:
                data = edits[info.filename](data.decode("utf-8")).encode("utf-8")
            dst.writestr(info.filename, data)


def check(project):
    """Measure the finished file: closed meshes, bed positions, volumes, no g-code."""
    with zipfile.ZipFile(project) as z:
        if any("gcode" in n.lower() for n in z.namelist()):
            raise SystemExit("the project contains g-code")
        model = ET.fromstring(z.read("3D/3dmodel.model"))
        items = model.findall(f"{CORE}build/{CORE}item")
        for i, ((name, builder, _), item) in enumerate(zip(PARTS, items, strict=True)):
            m = [float(v) for v in item.get("transform").split()]
            mesh = ET.fromstring(z.read(f"3D/Objects/object_{i + 1}.model")).find(f".//{CORE}mesh")
            points = [(float(v.get("x")) + m[9] - i * PLATE_STRIDE, float(v.get("y")) + m[10], float(v.get("z")) + m[11])
                      for v in mesh.iter(f"{CORE}vertex")]
            faces = [tuple(int(t.get(k)) for k in ("v1", "v2", "v3")) for t in mesh.iter(f"{CORE}triangle")]
            edges = Counter(e for a, b, c in faces for e in ((a, b), (b, c), (c, a)))
            closed = all(n == 1 and edges[(b, a)] == 1 for (a, b), n in list(edges.items()))
            volume = sum(
                ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)
                for (ax, ay, az), (bx, by, bz), (cx, cy, cz) in ((points[a], points[b], points[c]) for a, b, c in faces)
            ) / 6
            low, high = [min(p[k] for p in points) for k in range(3)], [max(p[k] for p in points) for k in range(3)]
            exact = builder().volume
            print(f"plate {i + 1} {name}: X {low[0]:.4f}..{high[0]:.4f}  Y {low[1]:.4f}..{high[1]:.4f}  "
                  f"Z {low[2]:.4f}..{high[2]:.4f}  {len(faces)} triangles  watertight {closed}  "
                  f"volume {volume:.1f} mm3 (model {exact:.1f})")
            want = (CENTRE[0] - make_box.LENGTH / 2, CENTRE[1] - make_box.WIDTH / 2, 0.0)
            size = (make_box.LENGTH, make_box.WIDTH, make_box.BOX_H if name == "Box" else make_box.PLATE_T)
            off = max(max(abs(low[k] - want[k]), abs(high[k] - want[k] - size[k])) for k in range(3))
            if not closed or off > 1e-3 or abs(volume / exact - 1) > 1e-3:
                raise SystemExit(f"{name}: mesh or position is wrong")


def slice_project():
    if SLICED.exists():
        shutil.rmtree(SLICED)
    SLICED.mkdir()
    print(studio(SLICED, "--slice", "0", "--export-3mf", "p1s-box.gcode.3mf", str(OUT)))


def main():
    work = Path(tempfile.mkdtemp(prefix="_print-", dir=HERE))
    try:
        project = work / OUT.name
        finish(template(work), project)
        check(project)
        project.replace(OUT)
    finally:
        shutil.rmtree(work)
    print(f"wrote {OUT}")
    if "--slice" in sys.argv[1:]:
        slice_project()


if __name__ == "__main__":
    main()
