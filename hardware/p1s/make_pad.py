"""Write a STEP solid: the largest 2 mm pad for a Bambu Lab P1S plate that stays clear of the purge line.

Coordinates are bed coordinates in mm (origin = front-left corner of the 256 x 256 plate).
Limits come from Bambu Studio's P1S profile:
  - bed_exclude_area: X 0-18, Y 0-28 (front-left corner)
  - nozzle load line: X18-240 at Y1.0 and Y1.5, with a hook at X239.5-240 up to Y11 (lines ~0.8 wide)
"""
import math
import sys
from datetime import datetime

THICK = 2.0
EDGE = 0.5      # gap to the plate's left, right and back edges
FRONT = 28.5    # clears the excluded front-left corner (Y0-28) and the purge hook (to Y11.4)
UP = "Y"        # Fusion's "Default modeling orientation": "Y" lays the pad on the XZ ground plane, "Z" on XY

# One rectangle, counter-clockwise seen from above. The full plate width from Y28.5 back is the
# largest: 255 x 227. (Starting at Y12.5 instead means giving up X0-18.5: 237 x 243, smaller.)
OUTLINE = [
    (EDGE, FRONT),
    (256 - EDGE, FRONT),
    (256 - EDGE, 256 - EDGE),
    (EDGE, 256 - EDGE),
]


def place(v):
    """Bed (x, depth, height) -> model axes. For Y-up, depth runs along -Z (a pure rotation)."""
    return (v[0], v[2], -v[1]) if UP == "Y" else tuple(v)


class Step:
    def __init__(self):
        self.lines = []

    def add(self, text):
        self.lines.append(text)
        return len(self.lines)

    def ref(self, n):
        return f"#{n}"


def num(v):
    s = f"{v:.6f}".rstrip("0")
    return s if not s.endswith(".") else s + ""


def build(path):
    s = Step()
    a = s.add
    n = len(OUTLINE)

    def point(p):
        p = place(p)
        return a(f"CARTESIAN_POINT('',({num(p[0])},{num(p[1])},{num(p[2])}))")

    def direction(d):
        d = place(d)
        return a(f"DIRECTION('',({num(d[0])},{num(d[1])},{num(d[2])}))")

    ctx = a("APPLICATION_CONTEXT('core data for automotive mechanical design processes')")
    a(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,#{ctx})")
    pctx = a(f"PRODUCT_CONTEXT('',#{ctx},'mechanical')")
    prod = a(f"PRODUCT('P1S Pad','P1S Pad','',(#{pctx}))")
    form = a(f"PRODUCT_DEFINITION_FORMATION('','',#{prod})")
    dctx = a(f"PRODUCT_DEFINITION_CONTEXT('part definition',#{ctx},'design')")
    pdef = a(f"PRODUCT_DEFINITION('design','',#{form},#{dctx})")
    pshape = a(f"PRODUCT_DEFINITION_SHAPE('','',#{pdef})")
    a(f"PRODUCT_RELATED_PRODUCT_CATEGORY('part','',(#{prod}))")
    mm = a("(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.))")
    rad = a("(NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.))")
    sr = a("(NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT())")
    unc = a(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-07),#{mm},'distance_accuracy_value','confusion accuracy')")
    gctx = a(
        "(GEOMETRIC_REPRESENTATION_CONTEXT(3) "
        f"GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#{unc})) "
        f"GLOBAL_UNIT_ASSIGNED_CONTEXT((#{mm},#{rad},#{sr})) "
        "REPRESENTATION_CONTEXT('Context #1','3D Context with UNIT and UNCERTAINTY'))"
    )

    bottom = [(x, y, 0.0) for x, y in OUTLINE]
    top = [(x, y, THICK) for x, y in OUTLINE]
    vb = [a(f"VERTEX_POINT('',#{point(p)})") for p in bottom]
    vt = [a(f"VERTEX_POINT('',#{point(p)})") for p in top]

    def edge(p0, p1, v0, v1):
        d = [p1[i] - p0[i] for i in range(3)]
        length = math.sqrt(sum(c * c for c in d))
        vec = a(f"VECTOR('',#{direction([c / length for c in d])},{num(length)})")
        line = a(f"LINE('',#{point(p0)},#{vec})")
        return a(f"EDGE_CURVE('',#{v0},#{v1},#{line},.T.)")

    eb = [edge(bottom[i], bottom[(i + 1) % n], vb[i], vb[(i + 1) % n]) for i in range(n)]
    et = [edge(top[i], top[(i + 1) % n], vt[i], vt[(i + 1) % n]) for i in range(n)]
    ev = [edge(bottom[i], top[i], vb[i], vt[i]) for i in range(n)]

    uses = {}

    def face(origin, normal, ref, loop):
        """loop: list of (edge id, forward?) running counter-clockwise seen from outside."""
        oriented = []
        for e, fwd in loop:
            uses.setdefault(e, []).append(fwd)
            oriented.append(a(f"ORIENTED_EDGE('',*,*,#{e},{'.T.' if fwd else '.F.'})"))
        el = a("EDGE_LOOP('',(" + ",".join(f"#{o}" for o in oriented) + "))")
        bound = a(f"FACE_OUTER_BOUND('',#{el},.T.)")
        ax = a(f"AXIS2_PLACEMENT_3D('',#{point(origin)},#{direction(normal)},#{direction(ref)})")
        plane = a(f"PLANE('',#{ax})")
        return a(f"ADVANCED_FACE('',(#{bound}),#{plane},.T.)")

    faces = [
        face(top[0], (0, 0, 1), (1, 0, 0), [(e, True) for e in et]),
        face(bottom[0], (0, 0, -1), (1, 0, 0), [(e, False) for e in reversed(eb)]),
    ]
    for i in range(n):
        j = (i + 1) % n
        dx, dy = OUTLINE[j][0] - OUTLINE[i][0], OUTLINE[j][1] - OUTLINE[i][1]
        length = math.hypot(dx, dy)
        normal = (dy / length, -dx / length, 0.0)
        faces.append(face(bottom[i], normal, (0, 0, 1), [(eb[i], True), (ev[j], True), (et[i], False), (ev[i], False)]))

    # Closed-solid checks: Euler's formula, and each edge used once in each direction.
    assert 2 * n - 3 * n + len(faces) == 2
    assert all(sorted(u) == [False, True] for u in uses.values()) and len(uses) == 3 * n

    shell = a("CLOSED_SHELL('',(" + ",".join(f"#{f}" for f in faces) + "))")
    solid = a(f"MANIFOLD_SOLID_BREP('P1S Pad',#{shell})")
    origin = a(f"AXIS2_PLACEMENT_3D('',#{point((0, 0, 0))},#{direction((0, 0, 1))},#{direction((1, 0, 0))})")
    rep = a(f"ADVANCED_BREP_SHAPE_REPRESENTATION('',(#{origin},#{solid}),#{gctx})")
    a(f"SHAPE_DEFINITION_REPRESENTATION(#{pshape},#{rep})")

    stamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    out = [
        "ISO-10303-21;",
        "HEADER;",
        "FILE_DESCRIPTION(('P1S pad, 2 mm'),'2;1');",
        f"FILE_NAME('p1s-pad.step','{stamp}',(''),(''),'','','');",
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));",
        "ENDSEC;",
        "DATA;",
    ]
    out += [f"#{i} = {text};" for i, text in enumerate(s.lines, 1)]
    out += ["ENDSEC;", "END-ISO-10303-21;", ""]
    with open(path, "w", newline="\n") as f:
        f.write("\n".join(out))

    area = 0.5 * sum(OUTLINE[i][0] * OUTLINE[(i + 1) % n][1] - OUTLINE[(i + 1) % n][0] * OUTLINE[i][1] for i in range(n))
    xs, ys = [p[0] for p in OUTLINE], [p[1] for p in OUTLINE]
    print(f"wrote {path}")
    print(f"bounds X {min(xs)}-{max(xs)}  Y {min(ys)}-{max(ys)}  Z 0-{THICK}")
    print(f"area {area:.2f} mm2 (counter-clockwise: {area > 0})  volume {area * THICK / 1000:.2f} cm3")


if __name__ == "__main__":
    build(sys.argv[1])
