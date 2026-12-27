"""Build the scene, animate it from the press events, check it and render it.

Run inside Blender (written for 5.3):
	blender -b --python-exit-code 1 --python build.py -- [options]

	--preview        half resolution, every second frame, to work/preview/
	--transparent    no background (frames with alpha), for laying over other footage
	--frame N        one still, to work/still_NNNN.png (or --out)
	--check          run the contact and collision checks only, no render
	--no-check       render without the checks
	--resume         keep frames that already exist
	--events PATH    default config/events.json, else config/events.sample.json
	--controller PATH, --camera PATH, --style PATH, --out PATH, --save-blend PATH
"""

import argparse
import math
import os
import sys
import time
import wave

import bpy
import bmesh
import numpy as np
from mathutils import Matrix, Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import footlib as F

MM = 0.01  # 1 mm = 0.01 Blender units
RING = 16

# Foot geometry, mm, in the armature's own space: x right, y toward the toes, z up, sole at z = 0.
ANKLE = Vector((0.0, -12.0, 82.0))
BALL = Vector((0.0, 140.0, 0.0))
TOE_TIP_Y = 216.0


def parse_args():
	argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
	p = argparse.ArgumentParser(prog="build.py")
	p.add_argument("--preview", action="store_true")
	p.add_argument("--frame", type=int)
	p.add_argument("--check", action="store_true")
	p.add_argument("--no-check", action="store_true")
	p.add_argument("--resume", action="store_true")
	p.add_argument("--events")
	p.add_argument("--controller", default=F.path("config", "controller.json"))
	p.add_argument("--camera", default=F.path("config", "camera.json"))
	p.add_argument("--style", default=F.path("config", "style.json"))
	p.add_argument("--out")
	p.add_argument("--save-blend")
	p.add_argument("--no-hud", action="store_true")
	p.add_argument("--range", nargs=2, type=int, metavar=("FIRST", "LAST"), help="render only these frames")
	p.add_argument("--transparent", action="store_true", help="no background: frames with alpha, to lay over other footage")
	p.add_argument("--dump-points", help="write where the camera sees the controller's known points (tests match_camera.py)")
	p.add_argument("--debug-sink", type=float, default=0.0, help="lower the foot by this many mm, to prove the checks catch it")
	return p.parse_args(argv)


# ---------------------------------------------------------------- materials

def socket(sockets, identifier):
	for s in sockets:
		if s.identifier == identifier:
			return s
	raise KeyError(identifier)


def new_material(name):
	mat = bpy.data.materials.new(name)
	try:
		mat.use_nodes = True
	except Exception:
		pass
	nt = mat.node_tree
	nt.nodes.clear()
	return mat, nt


def rgba(linear):
	return (linear[0], linear[1], linear[2], 1.0)


def flat_material(name, linear=None, from_object=False):
	"""Unlit colour: exactly the hex value on screen."""
	mat, nt = new_material(name)
	em = nt.nodes.new("ShaderNodeEmission")
	out = nt.nodes.new("ShaderNodeOutputMaterial")
	if from_object:
		info = nt.nodes.new("ShaderNodeObjectInfo")
		nt.links.new(info.outputs["Color"], em.inputs["Color"])
	else:
		em.inputs["Color"].default_value = rgba(linear)
	nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
	return mat


def toon_material(name, lit, shaded, lo=0.18, hi=0.42):
	"""Two flat tones: `lit` where the light reaches, `shaded` in shadow."""
	mat, nt = new_material(name)
	diffuse = nt.nodes.new("ShaderNodeBsdfDiffuse")
	diffuse.inputs["Color"].default_value = (1, 1, 1, 1)
	to_rgb = nt.nodes.new("ShaderNodeShaderToRGB")
	ramp = nt.nodes.new("ShaderNodeValToRGB")
	ramp.color_ramp.interpolation = "EASE"
	ramp.color_ramp.elements[0].position = lo
	ramp.color_ramp.elements[1].position = hi
	mix = nt.nodes.new("ShaderNodeMix")
	mix.data_type = "RGBA"
	socket(mix.inputs, "A_Color").default_value = rgba(shaded)
	socket(mix.inputs, "B_Color").default_value = rgba(lit)
	em = nt.nodes.new("ShaderNodeEmission")
	out = nt.nodes.new("ShaderNodeOutputMaterial")
	nt.links.new(diffuse.outputs["BSDF"], to_rgb.inputs["Shader"])
	nt.links.new(to_rgb.outputs["Color"], ramp.inputs["Fac"])
	nt.links.new(ramp.outputs["Color"], socket(mix.inputs, "Factor_Float"))
	nt.links.new(socket(mix.outputs, "Result_Color"), em.inputs["Color"])
	nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
	return mat


def darker(linear, k):
	return tuple(v * k for v in linear)


# ---------------------------------------------------------------- scene helpers

def link(obj, parent=None):
	bpy.context.scene.collection.objects.link(obj)
	if parent is not None:
		obj.parent = parent
	return obj


def mesh_object(name, bm, parent, material=None, smooth=False):
	me = bpy.data.meshes.new(name)
	bm.to_mesh(me)
	bm.free()
	if smooth:
		for poly in me.polygons:
			poly.use_smooth = True
	obj = bpy.data.objects.new(name, me)
	if material is not None:
		me.materials.append(material)
	return link(obj, parent)


def box(name, parent, x0, x1, y0, y1, z0, z1, material, bevel=0.0):
	"""Box given in controller coordinates (y toward the player)."""
	bm = bmesh.new()
	bmesh.ops.create_cube(bm, size=1.0)
	bmesh.ops.scale(bm, vec=(x1 - x0, y1 - y0, z1 - z0), verts=bm.verts)
	obj = mesh_object(name, bm, parent, material)
	obj.location = ((x0 + x1) / 2.0, -(y0 + y1) / 2.0, (z0 + z1) / 2.0)
	if bevel > 0:
		mod = obj.modifiers.new("bevel", "BEVEL")
		mod.width = bevel
		mod.segments = 4
		mod.limit_method = "ANGLE"
	return obj


def cylinder(name, parent, radius, z0, z1, material, bevel=0.0, segments=40):
	bm = bmesh.new()
	bmesh.ops.create_cone(bm, cap_ends=True, segments=segments, radius1=radius, radius2=radius, depth=z1 - z0)
	bmesh.ops.translate(bm, vec=(0, 0, (z0 + z1) / 2.0), verts=bm.verts)
	obj = mesh_object(name, bm, parent, material, smooth=True)
	if bevel > 0:
		mod = obj.modifiers.new("bevel", "BEVEL")
		mod.width = bevel
		mod.segments = 3
		mod.limit_method = "ANGLE"
		mod.angle_limit = math.radians(40)
	return obj


def text_object(name, parent, body, size, material, align_y="CENTER"):
	cu = bpy.data.curves.new(name, "FONT")
	cu.body = body
	cu.size = size
	cu.align_x = "CENTER"
	cu.align_y = align_y
	cu.materials.append(material)
	return link(bpy.data.objects.new(name, cu), parent)


# ---------------------------------------------------------------- controller

def build_controller(controller, style, world, flip):
	body = controller["body"]
	h = body["h"]
	base = F.hex_to_linear(body.get("color", "#2B2D33"))
	m_body = toon_material("body", base, darker(base, 0.55))
	sw = F.hex_to_linear(style["switch"])
	m_switch = toon_material("switch", sw, darker(sw, 0.62))
	m_collar = toon_material("collar", darker(base, 0.6), darker(base, 0.35))
	m_label = flat_material("label", F.hex_to_linear(style["label"]))
	m_led = flat_material("led", from_object=True)

	box("body", world, 0, body["w"], 0, body["d"], 0, h, m_body, bevel=body.get("bevel", 0))

	for i, extra in enumerate(controller.get("extras", [])):
		if extra.get("type") == "pedal":
			build_pedal(i, extra, h, base, world)
			continue
		col = F.hex_to_linear(extra.get("color", "#14151A"))
		mat = toon_material("extra%d" % i, col, darker(col, 0.6))
		x, y = extra["x"], extra["y"]
		box("extra%d" % i, world, x - extra["w"] / 2.0, x + extra["w"] / 2.0, y - extra["d"] / 2.0, y + extra["d"] / 2.0,
			h - 1, h + extra.get("h", 2), mat, bevel=extra.get("bevel", 1.0))
		if extra.get("label"):
			t = text_object("extra%d_label" % i, world, extra["label"], extra.get("label_size", 9), m_label)
			t.location = (x, -y, h + extra.get("h", 2) + 0.3)
			t.rotation_euler = (0, 0, math.pi if flip else 0)

	caps, leds = {}, {}
	for b in controller["buttons"]:
		r = b["diameter"] / 2.0
		collar = cylinder("collar%d" % b["id"], world, r + 3.5, h - 1, h + 2.5, m_collar, bevel=1.0)
		collar.location = (b["x"], -b["y"], 0)
		cap = cylinder("switch%d" % b["id"], world, r, -4, b["height"], m_switch, bevel=1.6)
		cap.location = (b["x"], -b["y"], h)
		caps[b["id"]] = cap
		led = b.get("led")
		if led:
			lo = cylinder("led%d" % b["id"], world, led.get("diameter", 9) / 2.0, h - 0.5, h + 1.2, m_led, segments=24)
			lo.location = (led["x"], -led["y"], 0)
			leds[b["id"]] = lo
		if b.get("label"):
			size = b.get("label_size", 10)
			if led:
				lx, ly = led["x"], led["y"] - size - 4
			else:
				lx, ly = b["x"], b["y"] - r - size - 2
			if "label_at" in b:
				lx, ly = b["label_at"]
			t = text_object("label%d" % b["id"], world, b["label"], size, m_label)
			t.location = (lx, -ly, h + 0.3)
			t.rotation_euler = (0, 0, math.pi if flip else 0)
	return caps, leds


def local_box(name, parent, size, location, material, bevel=0.0):
	"""A box in its parent's own space (x right, y away from the player, z up), mm."""
	bm = bmesh.new()
	bmesh.ops.create_cube(bm, size=1.0)
	bmesh.ops.scale(bm, vec=size, verts=bm.verts)
	obj = mesh_object(name, bm, parent, material)
	obj.location = location
	if bevel > 0:
		mod = obj.modifiers.new("bevel", "BEVEL")
		mod.width = bevel
		mod.segments = 3
		mod.limit_method = "ANGLE"
	return obj


def build_pedal(i, extra, h, base, world):
	"""An expression pedal: a treadle rocking on a hinge between two side rails, with a ribbed
	rubber pad on top and the toe switch under its far end."""
	x, y, w, d = extra["x"], extra["y"], extra["w"], extra["d"]
	tilt = math.radians(extra.get("tilt", 9.0))   # the far (toe) end up at rest
	lift = extra.get("lift", 19.0)                # hinge height above the top face
	metal = F.hex_to_linear(extra.get("color", "#4A4F5A"))
	m_plate = toon_material("pedal%d_plate" % i, metal, darker(metal, 0.62))
	m_rail = toon_material("pedal%d_rail" % i, darker(base, 1.5), darker(base, 0.9))
	pad = F.hex_to_linear(extra.get("pad", "#15171B"))
	m_pad = toon_material("pedal%d_pad" % i, pad, darker(pad, 0.6))
	rib = F.hex_to_linear(extra.get("rib", "#3B3F49"))
	m_rib = toon_material("pedal%d_rib" % i, rib, darker(rib, 0.6))
	m_switch = toon_material("pedal%d_switch" % i, F.hex_to_linear("#C9CCD2"), F.hex_to_linear("#7E828C"))

	holder = link(bpy.data.objects.new("pedal%d" % i, None), world)
	holder.location = (x, -y, h)
	# the well it sits in, and the rails
	local_box("pedal%d_well" % i, holder, (w - 6, d, 2.0), (0, 0, 0.6), m_pad)
	for side in (-1, 1):
		local_box("pedal%d_rail%d" % (i, side), holder, (6.0, d, lift + 2.0), (side * (w / 2.0 - 3.0), 0, (lift + 2.0) / 2.0), m_rail, bevel=2.0)
		cap = cylinder("pedal%d_pin%d" % (i, side), holder, 5.0, -1.2, 1.2, m_switch, segments=20)
		cap.rotation_euler = (0, math.pi / 2.0, 0)
		cap.location = (side * (w / 2.0 + 0.4), 0, lift)
	axle = cylinder("pedal%d_axle" % i, holder, 4.0, -(w / 2.0 - 4.0), w / 2.0 - 4.0, m_plate, segments=16)
	axle.rotation_euler = (0, math.pi / 2.0, 0)
	axle.location = (0, 0, lift)
	# the toe switch, under the far end of the treadle
	toe = cylinder("pedal%d_toe" % i, holder, 6.5, 0, 7.0, m_switch, bevel=1.2, segments=24)
	toe.location = (0, d / 2.0 - 13.0, 0)

	rocker = link(bpy.data.objects.new("pedal%d_rocker" % i, None), holder)
	rocker.location = (0, 0, lift)
	rocker.rotation_euler = (tilt, 0, 0)
	pw, pl = w - 18.0, d - 12.0
	local_box("pedal%d_plate" % i, rocker, (pw, pl, 7.0), (0, 0, 5.0), m_plate, bevel=3.0)
	local_box("pedal%d_pad" % i, rocker, (pw - 10.0, pl - 14.0, 1.6), (0, 0, 9.0), m_pad, bevel=0.6)
	ribs = max(6, int((pl - 26.0) // 12.0))
	for n in range(ribs):
		ry = -(pl - 26.0) / 2.0 + (pl - 26.0) * n / (ribs - 1)
		local_box("pedal%d_rib%d" % (i, n), rocker, (pw - 18.0, 4.6, 2.4), (0, ry, 10.6), m_rib, bevel=0.8)


def led_colors(b, style):
	lit = F.hex_to_linear(b["led"].get("color", "#35D07F"))
	off = tuple(v * style["led_off"] + 0.004 for v in lit)
	return rgba(off), rgba(lit)


# ---------------------------------------------------------------- foot

def ring_points(center, outward, a, b, flat):
	"""A closed section: `a` is the half width along x, `b` the half size along `outward`."""
	pts = []
	for k in range(RING):
		t = 2.0 * math.pi * k / RING
		s = math.sin(t)
		if s > 0 and flat:
			s = min(1.0, s * 1.6)
		pts.append(center + Vector((a * math.cos(t), 0, 0)) + outward * (b * s))
	return pts


def foot_sections(kind):
	"""A right foot and the leg above it, as a sock or a sneaker.

	List of (points, weights {bone: w}, is_sole_ring, part). Seen from above the outline is a
	foot's, not a tube's: the big toe (at -x) is the longest point, the toes step back in an
	arc to the little toe, the ball is the widest part and the inner side is cut in at the
	arch. A sneaker gets a midsole that stands out past the upper all the way round.
	"""
	down = Vector((0, 0, -1))
	lip = 5.5 if kind == "sneaker" else 0.0

	def widen(pts, centre, a, forward=0.0):
		for k in range(1, 8):  # the low half of the section: the sole and its rim
			pts[k].x = centre.x + (pts[k].x - centre.x) * (a + lip) / a
			pts[k].y += forward
		return pts

	out = []
	c = Vector((-13, 208, 10))
	out.append((widen(ring_points(c, down, 21, 8, False), c, 21, lip * 0.7), {"toe": 1.0}, True, "cap"))
	# (y, inner edge x, outer edge x, height)
	for y, x0, x1, hgt in ((200, -41, 23, 23), (188, -45, 35, 26), (165, -47, 45, 30), (140, -47, 50, 35),
			(110, -44, 48, 43), (78, -36, 44, 54), (50, -32, 40, 66)):
		toe = 1.0 if y >= 150 else (0.5 if y >= 135 else 0.0)
		w = {"toe": toe, "foot": 1.0 - toe}
		c = Vector(((x0 + x1) / 2.0, y, hgt / 2.0))
		a = (x1 - x0) / 2.0
		out.append((widen(ring_points(c, down, a, hgt / 2.0, True), c, a), w, True, "cap" if y > 180 else "upper"))
	# Round the heel: sections fan around the crease at the front of the ankle.
	pivot = Vector((3, 30, 84))
	for phi, a, d_out, shin in ((0, 36, 84, 0.0), (30, 35, 96, 0.0), (60, 34, 98, 0.1), (90, 33, 84, 0.4)):
		r = math.radians(phi)
		o = Vector((0, -math.sin(r), -math.cos(r)))
		d_in = 6.0
		c = pivot + o * ((d_in + d_out) / 2.0)
		pts = ring_points(c, o, a, (d_out - d_in) / 2.0, phi == 0)
		if phi < 90:
			pts = widen(pts, c, a)
			for k in range(2, 7):
				pts[k] += o * (lip * 0.6 * math.sin(r))
		out.append((pts, {"shin": shin, "foot": 1.0 - shin}, phi < 60, "heel"))
	# The ankle and the sock's leg with two stripes, then the trouser leg. Straight up at
	# rest: the shin bone aims it at the hip, so it leaves the frame the way your own leg does.
	c0 = pivot + Vector((0, -45, 0))
	o = Vector((0, -1, 0))
	for d, a, b, part in ((34, 31, 34, "collar"), (48, 29.5, 32.5, "leg"), (85, 29.5, 32.5, "leg"), (108, 30, 33, "leg"),
			(120, 30.5, 33.5, "stripe"), (132, 31, 34, "leg"), (144, 31.5, 34.5, "stripe"), (158, 32, 35, "leg"),
			(166, 32.5, 35.5, "leg"), (168, 39, 42, "trouser"), (178, 40, 43, "trouser"), (300, 41, 44, "trouser"),
			(600, 43, 46, "trouser"), (1250, 45, 48, "trouser")):
		shin = 0.7 if d < 60 else 1.0
		out.append((ring_points(c0 + Vector((0, 0, d)), o, a, b, False), {"shin": shin, "foot": 1.0 - shin}, False, part))
	return out


def paint_of(kind, a, b, k, sole_pair):
	"""Material slot for the face between two sections: 0 main colour, 1 light, 2 trouser."""
	if b == "trouser":
		return 2
	if k in range(1, 7) and sole_pair:
		return 1
	if a == "cap" and b in ("cap", "upper") and a == b:
		return 1
	if kind == "sneaker":
		if b in ("leg", "stripe"):
			return 0 if b == "stripe" else 1          # a light sock with stripes in the shoe's colour
		if a == "upper" and b == "upper" and k in (11, 12):
			return 1                                   # the tongue, under the laces
		return 0
	if a == "heel" and b == "heel" and 1 <= k <= 6:
		return 1
	return 1 if b == "stripe" else 0


def add_laces(bm, weights, paint):
	"""Five laces across the instep, as part of the same mesh so they bend with the foot."""
	for y, top in ((128, 38.0), (112, 42.5), (96, 47.5), (80, 53.0), (64, 59.5)):
		made = bmesh.ops.create_cube(bm, size=1.0)["verts"]
		bmesh.ops.scale(bm, vec=(46, 11, 8), verts=made)
		bmesh.ops.rotate(bm, cent=(0, 0, 0), matrix=Matrix.Rotation(-0.3, 3, "X"), verts=made)
		bmesh.ops.translate(bm, vec=(2.5, y, top - 0.5), verts=made)
		for v in made:
			weights[v] = {"foot": 1.0}
		for f in set(f for v in made for f in v.link_faces):
			paint[f] = 1


BONES = ("root", "shin", "foot", "toe")


def build_foot(style, world):
	kind = style.get("footwear", "sneaker")
	sock = F.hex_to_linear(style["sock"])
	sole = F.hex_to_linear(style["sole"])
	trouser = F.hex_to_linear(style["trouser"])
	materials = [toon_material("sock", sock, darker(sock, 0.78)), toon_material("sole", sole, darker(sole, 0.82)),
		toon_material("trouser", trouser, darker(trouser, 0.74))]
	ink = flat_material("ink", F.hex_to_linear(style["ink"]))
	ink.use_backface_culling = True
	materials.append(ink)

	sections = foot_sections(kind)
	bm = bmesh.new()
	rings, weights = [], {}
	for pts, w, _, _ in sections:
		ring = [bm.verts.new(p) for p in pts]
		for v in ring:
			weights[v] = w
		rings.append(ring)
	tip = bm.verts.new((-14, TOE_TIP_Y + (4 if kind == "sneaker" else 0), 9))
	weights[tip] = {"toe": 1.0}
	top = bm.verts.new(sum((v.co for v in rings[-1]), Vector()) / RING)
	weights[top] = {"shin": 1.0}

	paint = {}
	for k in range(RING):
		paint[bm.faces.new((tip, rings[0][k], rings[0][(k + 1) % RING]))] = 1
		paint[bm.faces.new((top, rings[-1][(k + 1) % RING], rings[-1][k]))] = 2
	for i in range(len(rings) - 1):
		for k in range(RING):
			k1 = (k + 1) % RING
			f = bm.faces.new((rings[i][k], rings[i + 1][k], rings[i + 1][k1], rings[i][k1]))
			paint[f] = paint_of(kind, sections[i][3], sections[i + 1][3], k, sections[i][2] and sections[i + 1][2])
	if kind == "sneaker":
		add_laces(bm, weights, paint)
	bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
	bm.verts.index_update()
	bm.faces.index_update()
	face_material = {f.index: m for f, m in paint.items()}
	vert_weights = {v.index: weights[v] for v in bm.verts}

	me = bpy.data.meshes.new("foot")
	bm.to_mesh(me)
	bm.free()
	for m in materials:
		me.materials.append(m)
	for poly in me.polygons:
		poly.use_smooth = True
		poly.material_index = face_material.get(poly.index, 0)
	foot = link(bpy.data.objects.new("foot", me))

	# Rig: a root control (place and turn the foot), the foot (pivots at the ankle), the toe
	# (pivots at the ball) and the shin (pivots at the ankle, aims the leg at the hip). All
	# rest along +y with no roll, so a bone's rotation is about axes parallel to the rig's.
	arm_data = bpy.data.armatures.new("rig")
	arm = link(bpy.data.objects.new("rig", arm_data), world)
	bpy.context.view_layer.objects.active = arm
	bpy.ops.object.mode_set(mode="EDIT")
	heads = {"root": Vector((0, 0, 0)), "shin": ANKLE, "foot": ANKLE, "toe": BALL}
	bones = {}
	for name in BONES:
		eb = arm_data.edit_bones.new(name)
		eb.head = heads[name]
		eb.tail = heads[name] + Vector((0, 50, 0))
		eb.roll = 0.0
		bones[name] = eb
	bones["shin"].parent = bones["root"]
	bones["foot"].parent = bones["root"]
	bones["toe"].parent = bones["foot"]
	bpy.ops.object.mode_set(mode="OBJECT")
	for pb in arm.pose.bones:
		pb.rotation_mode = "QUATERNION" if pb.name == "shin" else "XYZ"
		rest = arm_data.bones[pb.name].matrix_local.to_3x3()
		if max(abs(rest[i][j] - (1 if i == j else 0)) for i in range(3) for j in range(3)) > 1e-5:
			raise RuntimeError("bone %s is not axis aligned at rest" % pb.name)

	foot.parent = arm
	for name in BONES:
		foot.vertex_groups.new(name=name)
	for index, w in vert_weights.items():
		for name, value in w.items():
			if value > 0:
				foot.vertex_groups[name].add([index], value, "REPLACE")
	mod = foot.modifiers.new("rig", "ARMATURE")
	mod.object = arm
	sub = foot.modifiers.new("smooth", "SUBSURF")
	sub.levels = 2
	sub.render_levels = 2
	if style.get("outline", 1.6) > 0:
		# An ink line: a slightly larger copy of the surface, inside out, in one dark colour.
		# Render only, so the checks measure the foot itself and not its drawn outline.
		line = foot.modifiers.new("ink", "SOLIDIFY")
		line.thickness = style.get("outline", 1.6)
		line.offset = 1.0
		line.use_flip_normals = True
		line.use_rim = False
		line.material_offset = len(materials)
		line.show_viewport = False
	return arm, foot


def rot_x(v, angle):
	c, s = math.cos(angle), math.sin(angle)
	return Vector((v.x, v.y * c - v.z * s, v.y * s + v.z * c))


def rot_z(v, angle):
	c, s = math.cos(angle), math.sin(angle)
	return Vector((v.x * c - v.y * s, v.x * s + v.y * c, v.z))


def pose_values(key, contact_local, hip):
	"""What each bone gets so the sole's contact point lands on key['c'].

	Returns (root location mm, yaw, foot angle, toe angle, shin quaternion). The foot turns
	toward the button as if the leg swung from the hip, and the shin points back at the hip.
	"""
	pitch = math.radians(key["pitch"])
	toe = math.radians(key["toe"])
	target = Vector((key["c"][0], -key["c"][1], key["c"][2]))
	reach = max(250.0, target.y - hip.y)
	yaw = max(-0.5, min(0.5, 0.8 * math.atan2(-(target.x - hip.x), reach)))
	offset = ANKLE + rot_x(BALL - ANKLE, -pitch) + rot_x(contact_local - BALL, toe)
	root = target - rot_z(offset, yaw)
	leg = rot_z(hip - (root + rot_z(ANKLE, yaw)), -yaw).normalized()
	return root, yaw, -pitch, pitch + toe, Vector((0, 0, 1)).rotation_difference(leg)


# ---------------------------------------------------------------- animation

def fcurves_of(id_block):
	ad = id_block.animation_data
	return ad.action.layers[0].strips[0].channelbag(ad.action_slot).fcurves


def set_interpolation(id_block, by_frame, default):
	for fc in fcurves_of(id_block):
		for kp in fc.keyframe_points:
			kp.interpolation = by_frame.get(int(round(kp.co.x)), default)
			kp.handle_left_type = "AUTO_CLAMPED"
			kp.handle_right_type = "AUTO_CLAMPED"
		fc.update()


def animate(arm, caps, leds, controller, events, style, foot_cfg, min_frames, hip, sink=0.0):
	keys, switch_keys, end = F.schedule(controller, events, foot_cfg, F.FPS, min_frames)
	contact_local = Vector((-12.0, TOE_TIP_Y - foot_cfg["contact_from_toe"], 0.0))
	root, shin, foot, toe = (arm.pose.bones[n] for n in BONES)
	interp = {}
	last = None
	for k in keys:
		loc, yaw, a_foot, a_toe, leg = pose_values(k, contact_local, hip)
		if last is not None and leg.dot(last) < 0:
			leg.negate()
		last = leg.copy()
		root.location = loc - Vector((0, 0, sink))
		root.rotation_euler = (0, 0, yaw)
		foot.rotation_euler = (a_foot, 0, 0)
		toe.rotation_euler = (a_toe, 0, 0)
		shin.rotation_quaternion = leg
		root.keyframe_insert("location", frame=k["f"])
		root.keyframe_insert("rotation_euler", index=2, frame=k["f"])
		foot.keyframe_insert("rotation_euler", index=0, frame=k["f"])
		toe.keyframe_insert("rotation_euler", index=0, frame=k["f"])
		shin.keyframe_insert("rotation_quaternion", frame=k["f"])
		interp[k["f"]] = k["interp"]
	set_interpolation(arm, interp, "BEZIER")

	h = controller["body"]["h"]
	for bid, ks in switch_keys.items():
		cap = caps[bid]
		for f, off in ks:
			cap.location.z = h + off
			cap.keyframe_insert("location", index=2, frame=f)
		set_interpolation(cap, {}, "LINEAR")

	buttons = F.button_map(controller)
	for bid, ks in F.led_keys(controller, events, F.FPS).items():
		if bid not in leds:
			continue
		off, lit = led_colors(buttons[bid], style)
		for f, on in ks:
			leds[bid].color = lit if on else off
			leds[bid].keyframe_insert("color", frame=f)
		set_interpolation(leds[bid], {}, "CONSTANT")
	return keys, end


# ---------------------------------------------------------------- hold lanes

LANE_START = 16.0   # mm beyond the back edge of the controller
LANE_SPEED = 80.0   # mm of bar per second held


def build_hud(controller, events, style, world, flip, lane_length):
	"""A lane runs away from each button, beyond the back edge. While a button is held a bar
	grows out of the controller along its lane; on release the bar slides away, so its length
	is how long the press lasted. A counter rides on the bar's leading end."""
	m_text = flat_material("hud_text", F.hex_to_linear(style["hud_text"]))
	m_lane = flat_material("lane", F.hex_to_linear(style["lane"]))
	buttons = F.button_map(controller)
	bars = {}
	for b in controller["buttons"]:
		width = min(18.0, b["diameter"] * 0.75)
		lane = plane("lane%d" % b["id"], world, m_lane)
		lane.scale = (2.0, lane_length, 1)
		lane.location = (b["x"], LANE_START + lane_length / 2.0, 0.3)  # world +y is beyond the back edge
		colour = F.hex_to_linear(b.get("led", {}).get("color", "#35D07F"))
		bars[b["id"]] = (width, flat_material("bar%d" % b["id"], colour))
	hud = []
	for i, e in enumerate(events):
		width, mat = bars[e["button"]]
		bar = plane("hold%d" % i, world, mat)
		text = text_object("hold%d_text" % i, world, "0.00 s", 13, m_text, align_y="BOTTOM" if not flip else "TOP")
		text.rotation_euler = (0, 0, math.pi if flip else 0)
		bar.hide_render = text.hide_render = True
		hud.append((e, buttons[e["button"]], width, bar, text))
	return hud


def plane(name, parent, material):
	bm = bmesh.new()
	bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=0.5)
	return mesh_object(name, bm, parent, material)


def apply_hud(hud, frame, lane_length):
	for e, b, width, bar, text in hud:
		fd = F.frame_of(e["down"])
		fu = max(fd + 1, F.frame_of(e["up"]))
		far = LANE_SPEED * (frame - fd) / F.FPS
		near = LANE_SPEED * max(0, frame - fu) / F.FPS
		show = frame >= fd and near < lane_length
		bar.hide_render = not show
		text.hide_render = not show or far + 16 > lane_length
		if not show:
			continue
		far = min(far, lane_length)
		length = max(1.5, far - near)
		bar.scale = (width, length, 1)
		bar.location = (b["x"], LANE_START + near + length / 2.0, 0.5)
		held = "" if e.get("up_estimated") else "%.2f s" % ((min(frame, fu) - fd) / F.FPS)
		text.data.body = ("%s  %s" % (b.get("label", ""), held)).strip()
		text.location = (b["x"], LANE_START + far + 4.0, 0.6)


# ---------------------------------------------------------------- world, light, camera

def build_world(style, world, transparent=False):
	bg = F.hex_to_linear(style["background"])
	shadow = F.hex_to_linear(style["shadow"])
	bm = bmesh.new()
	bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=30000.0)
	if transparent:
		# Overlay: no floor colour at all, only a soft dark shadow with its own alpha.
		mat, nt = new_material("floor")
		diffuse = nt.nodes.new("ShaderNodeBsdfDiffuse")
		diffuse.inputs["Color"].default_value = (1, 1, 1, 1)
		to_rgb = nt.nodes.new("ShaderNodeShaderToRGB")
		ramp = nt.nodes.new("ShaderNodeValToRGB")
		ramp.color_ramp.interpolation = "EASE"
		ramp.color_ramp.elements[0].position = 0.1
		ramp.color_ramp.elements[0].color = (0.45, 0.45, 0.45, 1)
		ramp.color_ramp.elements[1].position = 0.5
		ramp.color_ramp.elements[1].color = (0, 0, 0, 1)
		clear = nt.nodes.new("ShaderNodeBsdfTransparent")
		dark = nt.nodes.new("ShaderNodeEmission")
		dark.inputs["Color"].default_value = (0, 0, 0, 1)
		mix = nt.nodes.new("ShaderNodeMixShader")
		out = nt.nodes.new("ShaderNodeOutputMaterial")
		nt.links.new(diffuse.outputs["BSDF"], to_rgb.inputs["Shader"])
		nt.links.new(to_rgb.outputs["Color"], ramp.inputs["Fac"])
		nt.links.new(ramp.outputs["Color"], mix.inputs[0])
		nt.links.new(clear.outputs[0], mix.inputs[1])
		nt.links.new(dark.outputs[0], mix.inputs[2])
		nt.links.new(mix.outputs[0], out.inputs["Surface"])
		for name, value in (("surface_render_method", "BLENDED"), ("blend_method", "BLEND")):
			try:
				setattr(mat, name, value)
			except Exception:
				pass
	else:
		mat = toon_material("floor", bg, shadow, lo=0.1, hi=0.5)
	mesh_object("floor", bm, world, mat)

	w = bpy.data.worlds.new("world")
	try:
		w.use_nodes = True
	except Exception:
		pass
	nt = w.node_tree
	nt.nodes.clear()
	path = nt.nodes.new("ShaderNodeLightPath")
	seen = nt.nodes.new("ShaderNodeBackground")
	seen.inputs["Color"].default_value = rgba(bg)
	dark = nt.nodes.new("ShaderNodeBackground")
	dark.inputs["Color"].default_value = (0, 0, 0, 1)
	mix = nt.nodes.new("ShaderNodeMixShader")
	out = nt.nodes.new("ShaderNodeOutputWorld")
	nt.links.new(path.outputs["Is Camera Ray"], mix.inputs[0])
	nt.links.new(dark.outputs[0], mix.inputs[1])
	nt.links.new(seen.outputs[0], mix.inputs[2])
	nt.links.new(mix.outputs[0], out.inputs["Surface"])
	bpy.context.scene.world = w

	sun_data = bpy.data.lights.new("sun", "SUN")
	sun_data.energy = 3.0
	sun_data.angle = math.radians(9)
	sun_data.use_shadow = True
	for name, value in (("use_shadow_jitter", True), ("shadow_jitter_overblur", 10.0)):
		if hasattr(sun_data, name):
			setattr(sun_data, name, value)
	sun = link(bpy.data.objects.new("sun", sun_data))
	direction = Vector((0.35, 0.3, -1.0))  # light travels this way
	sun.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def build_camera(controller, camera_path, portrait=False):
	scene = bpy.context.scene
	cam_data = bpy.data.cameras.new("camera")
	cam = link(bpy.data.objects.new("camera", cam_data))
	scene.camera = cam
	cam_data.sensor_fit = "HORIZONTAL"
	cam_data.sensor_width = 36.0
	cam_data.clip_start = 0.05
	cam_data.clip_end = 500.0
	if os.path.exists(camera_path):
		c = F.load_json(camera_path)
		r = Matrix(c["R"])
		t = Vector(c["t"])
		position = -(r.transposed() @ t)
		rotation = r.transposed() @ Matrix(((1, 0, 0), (0, -1, 0), (0, 0, -1)))
		cam.matrix_world = Matrix.Translation(position * MM) @ rotation.to_4x4()
		cam_data.lens = c["focal_px"] * 36.0 / c["width"]
		width, height = c["width"], c["height"]
		scale = 1920.0 / max(width, height)
		return cam, int(round(width * scale / 2) * 2), int(round(height * scale / 2) * 2)
	body = controller["body"]
	view = view_of(controller)
	if view["side"] == "player":
		# Where your head is, looking down at the board. The lens is chosen so the whole
		# board fits across the frame with a margin.
		eye = Vector((view["stand_x"] - view["eye_offset"], -(body["d"] + view["eye_back"]), view["eye_height"]))
		target = Vector((eye.x, -body["d"] * view["look_at"], body["h"]))  # looking straight ahead and down
		half = max(target.x + view["margin"], body["w"] + view["margin"] - target.x)
		cam_data.lens = view.get("lens") or 18.0 * (target - eye).length / half
		cam.location = eye * MM
		cam.rotation_euler = (target - eye).to_track_quat("-Z", "Y").to_euler()
		return cam, (1080 if portrait else 1920), (1920 if portrait else 1080)
	cam_data.lens = view.get("lens") or 40.0
	target = Vector((body["w"] / 2.0 - 25.0, -body["d"] / 2.0 + 120.0, body["h"]))
	az, el = math.radians(view["azimuth"]), math.radians(view["elevation"])
	half = body["w"] / 2.0 + 200.0
	dist = half / math.tan(math.atan(18.0 / cam_data.lens)) * view.get("distance", 1.0)
	offset = Vector((-math.sin(az) * math.cos(el), math.cos(az) * math.cos(el), math.sin(el))) * dist
	cam.location = (target + offset) * MM
	cam.rotation_euler = (-offset).to_track_quat("-Z", "Y").to_euler()
	return cam, (1080 if portrait else 1920), (1920 if portrait else 1080)


def view_of(controller):
	"""The default view: "player" is your own eyes; "audience" looks back at you from the front."""
	body = controller["body"]
	xs = [b["x"] for b in controller["buttons"]]
	view = {"side": "player", "stand_x": body["w"] / 2.0 + 40.0, "eye_offset": 70.0, "eye_height": 1250.0,
		"eye_back": 380.0, "look_at": 0.3, "margin": 70.0, "hip_back": 430.0, "hip_height": 800.0,
		"azimuth": 34.0, "elevation": 38.0, "lane_length": 170.0}
	view.update(controller.get("view", {}))
	return view


def hip_of(controller):
	"""The point the leg comes from, in scene mm (x right, y away from the player, z up)."""
	view = view_of(controller)
	return Vector((view["stand_x"], -(controller["body"]["d"] + view["hip_back"]), view["hip_height"]))


def faces_player(cam):
	"""True when the camera looks toward the player, so flat text must be turned to read."""
	forward = cam.matrix_world.to_3x3() @ Vector((0, 0, -1))
	return forward.y < 0


def dump_points(controller, cam, out):
	from bpy_extras.object_utils import world_to_camera_view
	scene = bpy.context.scene
	body = controller["body"]
	named = {}
	for name, (cx, cy) in (("back-left", (0, 0)), ("back-right", (1, 0)), ("front-right", (1, 1)), ("front-left", (0, 1))):
		named["corner:" + name] = (cx * body["w"], cy * body["d"], body["h"])
	for b in controller["buttons"]:
		named["button:%d" % b["id"]] = (b["x"], b["y"], body["h"] + b["height"])
	w = scene.render.resolution_x * scene.render.resolution_percentage / 100.0
	h = scene.render.resolution_y * scene.render.resolution_percentage / 100.0
	points = []
	for name, (x, y, z) in named.items():
		v = world_to_camera_view(scene, cam, Vector((x, -y, z)) * MM)
		points.append({"ref": name, "px": [round(v.x * w, 2), round((1.0 - v.y) * h, 2)]})
	F.save_json(out, {"image": "work/plate.png", "points": points})


# ---------------------------------------------------------------- checks

def run_checks(foot, caps, controller, events, end):
	"""Measured on the animated, subdivided mesh, on every frame."""
	scene = bpy.context.scene
	body = controller["body"]
	buttons = F.button_map(controller)
	pressed_frames = {}
	for i, e in enumerate(events):
		fd = F.frame_of(e["down"])
		fu = max(fd + 1, F.frame_of(e["up"]))
		for f in range(fd, fu + 1):
			pressed_frames[f] = i
	worst_gap, worst_gap_at = 0.0, None
	deepest, deepest_at = 0.0, None
	timing = max((abs(F.frame_of(e["down"]) / F.FPS - e["down"]) for e in events), default=0.0)
	report = {"frames": end + 1, "events": len(events), "problems": []}
	for f in range(0, end + 1):
		scene.frame_set(f)
		dg = bpy.context.evaluated_depsgraph_get()
		ev = foot.evaluated_get(dg)
		me = ev.data
		co = np.empty(len(me.vertices) * 3, dtype=np.float32)
		me.vertices.foreach_get("co", co)
		co = co.reshape(-1, 3)
		mw = np.array(ev.matrix_world)
		w = (co @ mw[:3, :3].T + mw[:3, 3]) / MM  # world, mm
		x, y, z = w[:, 0], -w[:, 1], w[:, 2]

		inside = (x > 0.5) & (x < body["w"] - 0.5) & (y > 0.5) & (y < body["d"] - 0.5)
		if inside.any():
			depth = float(body["h"] - z[inside].min())
			if depth > deepest:
				deepest, deepest_at = depth, (f, "body")
		for n, extra in enumerate(controller.get("extras", [])):
			over = (np.abs(x - extra["x"]) < extra["w"] / 2.0) & (np.abs(y - extra["y"]) < extra["d"] / 2.0)
			if over.any():
				depth = float(body["h"] + extra.get("h", 2) - z[over].min())
				if depth > deepest:
					deepest, deepest_at = depth, (f, "extra %d" % n)
		for bid, b in buttons.items():
			top = caps[bid].evaluated_get(dg).matrix_world.translation.z / MM + b["height"]
			near = np.hypot(x - b["x"], y - b["y"]) < b["diameter"] / 2.0
			if near.any():
				depth = float(top - z[near].min())
				if depth > deepest:
					deepest, deepest_at = depth, (f, "switch %s" % bid)

		if f in pressed_frames:
			b = buttons[events[pressed_frames[f]]["button"]]
			top = caps[b["id"]].evaluated_get(dg).matrix_world.translation.z / MM + b["height"]
			inv = ev.matrix_world.inverted()
			r = b["diameter"] / 4.0
			for dx, dy in ((0, 0), (r, 0), (-r, 0), (0, r), (0, -r)):
				origin = inv @ (Vector((b["x"] + dx, -(b["y"] + dy), top - 30.0)) * MM)
				direction = (inv.to_3x3() @ Vector((0, 0, 1))).normalized()
				hit, loc, _, _ = ev.ray_cast(origin, direction)
				gap = float("inf") if not hit else (ev.matrix_world @ loc).z / MM - top
				if abs(gap) > abs(worst_gap):
					worst_gap, worst_gap_at = gap, (f, pressed_frames[f] + 1)

	report["max_gap_mm"] = None if math.isinf(worst_gap) else round(worst_gap, 3)
	report["max_gap_at"] = worst_gap_at
	report["max_penetration_mm"] = round(deepest, 3)
	report["max_penetration_at"] = deepest_at
	report["max_timing_error_ms"] = round(timing * 1000.0, 2)
	if abs(worst_gap) >= 1.0:
		report["problems"].append("sole to switch gap %.2f mm on frame %s (event %s)" % (worst_gap, worst_gap_at[0], worst_gap_at[1]))
	if deepest > 0.5:
		report["problems"].append("foot is %.2f mm inside the %s on frame %s" % (deepest, deepest_at[1], deepest_at[0]))
	if timing > 2.0 / F.FPS:
		report["problems"].append("a pressed frame is %.1f ms from its event" % (timing * 1000.0))
	return report


# ---------------------------------------------------------------- main

def audio_frames():
	p = F.path("work", "ref.wav")
	if not os.path.exists(p):
		return 0
	with wave.open(p, "rb") as w:
		return int(math.ceil(w.getnframes() / float(w.getframerate()) * F.FPS))


def main():
	args = parse_args()
	version = bpy.app.version
	if version < (5, 0, 0):
		raise SystemExit("build.py targets Blender 5.x; this is %s" % bpy.app.version_string)

	controller = F.load_controller(args.controller)
	events_path = args.events or (F.path("config", "events.json") if os.path.exists(F.path("config", "events.json")) else F.path("config", "events.sample.json"))
	events = F.load_events(events_path, controller)
	style = dict(F.DEFAULT_STYLE)
	if os.path.exists(args.style):
		style.update(F.load_json(args.style))
	controller, style = F.with_params(controller, style, F.job_params())
	foot_cfg = dict(F.DEFAULT_FOOT)
	foot_cfg.update(controller.get("foot", {}))
	print("events: %s (%d)   controller: %s" % (os.path.relpath(events_path, F.ROOT), len(events), controller.get("name", args.controller)))

	bpy.ops.wm.read_factory_settings(use_empty=True)
	scene = bpy.context.scene
	world = link(bpy.data.objects.new("mm", None))
	world.scale = (MM, MM, MM)

	build_world(style, world, args.transparent)
	cam, width, height = build_camera(controller, args.camera, portrait=controller.get("portrait", False))
	bpy.context.view_layer.update()
	flip = faces_player(cam)
	caps, leds = build_controller(controller, style, world, flip)
	for bid, lo in leds.items():
		lo.color = led_colors(F.button_map(controller)[bid], style)[0]
	arm, foot = build_foot(style, world)
	view = view_of(controller)
	if view["side"] == "player":
		foot_cfg.setdefault("rest_x", view["stand_x"])
	keys, end = animate(arm, caps, leds, controller, events, style, foot_cfg, audio_frames(), hip_of(controller), args.debug_sink)
	lane_length = view["lane_length"]
	hud = [] if args.no_hud else build_hud(controller, events, style, world, flip, lane_length)

	scene.frame_start, scene.frame_end = 0, end
	scene.render.fps = F.FPS
	scene.render.engine = "BLENDER_EEVEE"
	scene.render.resolution_x, scene.render.resolution_y = width, height
	scene.render.resolution_percentage = 50 if args.preview else 100
	scene.render.image_settings.file_format = "PNG"
	scene.render.image_settings.color_mode = "RGBA" if args.transparent else "RGB"
	scene.render.film_transparent = args.transparent
	scene.view_settings.view_transform = "Standard"
	scene.view_settings.look = "None"
	scene.eevee.taa_render_samples = 16 if args.preview else 32
	for name, value in (("use_shadows", True), ("shadow_ray_count", 2), ("shadow_step_count", 8)):
		if hasattr(scene.eevee, name):
			setattr(scene.eevee, name, value)
	bpy.context.view_layer.update()

	if args.dump_points:
		dump_points(controller, cam, args.dump_points)
	if args.save_blend:
		bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(args.save_blend))

	failed = False
	if not args.no_check and (args.check or args.frame is None):
		t0 = time.time()
		report = run_checks(foot, caps, controller, events, end)
		F.save_json(F.path("work", "check.json"), report)
		print("check: %d frames in %.0f s: gap %s mm, penetration %s mm, timing %s ms" % (
			report["frames"], time.time() - t0, report["max_gap_mm"], report["max_penetration_mm"], report["max_timing_error_ms"]))
		for p in report["problems"]:
			print("CHECK FAILED: " + p)
		failed = bool(report["problems"])
	if args.check:
		raise SystemExit(1 if failed else 0)

	def render(frame, filepath):
		scene.frame_set(frame)
		apply_hud(hud, frame, lane_length)
		scene.render.filepath = filepath
		bpy.ops.render.render(write_still=True)

	if args.frame is not None:
		out = os.path.abspath(args.out) if args.out else F.path("work", "still_%04d.png" % args.frame)
		render(args.frame, out)
		print("wrote " + out)
		return

	step = 2 if args.preview else 1
	folder = os.path.abspath(args.out) if args.out else F.path("work", "preview" if args.preview else "frames")
	os.makedirs(folder, exist_ok=True)
	first, last = args.range if args.range else (0, end)
	frames = list(range(first, min(last, end) + 1, step))
	if not args.resume:
		for name in os.listdir(folder):
			if name.endswith(".png"):
				os.remove(os.path.join(folder, name))
	t0 = time.time()
	for n, frame in enumerate(frames):
		target = os.path.join(folder, "%04d.png" % n)
		if args.resume and os.path.exists(target):
			continue
		render(frame, target)
		if n % 30 == 0:
			print("frame %d of %d (%.0f s)" % (n + 1, len(frames), time.time() - t0), flush=True)
	print("wrote %d frames to %s" % (len(frames), folder))
	if failed:
		raise SystemExit(1)


if __name__ == "__main__":
	main()
