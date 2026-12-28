"""Shared, dependency-free code: config loading, validation and the pose schedule.

Imported by build.py (inside Blender) and by the command-line scripts.
All lengths are mm. Controller coordinates: origin at the top-left corner of the
top face seen from above, x right, y toward the player, heights up from the floor.
"""

import json
import math
import os
import re
import subprocess
import sys

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
ROOT = os.path.dirname(os.path.abspath(__file__))
FPS = 60


def run(cmd, shown=True):
	"""Run a program to its end and return what it printed, as bytes. If it fails, say why and raise CalledProcessError.

	With `shown` its words are passed on in any case. It is not left to print them itself: on Windows,
	started without a window, it may have nowhere to print to.
	"""
	done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, creationflags=NO_WINDOW)
	for text, to in ((done.stderr if shown or done.returncode else b"", sys.stderr), (done.stdout if shown else b"", sys.stdout)):
		if text and to:
			code = getattr(to, "encoding", None) or "utf-8"
			to.write(text.decode("utf-8", "replace").encode(code, "backslashreplace").decode(code))
	if done.returncode:
		raise subprocess.CalledProcessError(done.returncode, cmd, done.stdout, done.stderr)
	return done.stdout


DEFAULT_STYLE = {
	"background": "#EEF0F3",
	"shadow": "#C9CDD6",
	"sock": "#F28C28",
	"sole": "#FFF2DE",
	"switch": "#C9CCD2",
	"label": "#E9EAEE",
	"hud_text": "#1E1F24",
	"lane": "#D9DCE3",
	"trouser": "#3D5A80",
	"ink": "#1B1C21",
	"footwear": "sneaker",
	"outline": 1.6,
	"led_off": 0.16,
}

DEFAULT_FOOT = {
	"hover_height": 40.0,     # contact point above the switch top while hovering
	"pitch": 17.0,            # heel-up angle while hovering and pressing, degrees
	"hover_toe_raise": 10.0,  # toe lifted above horizontal while hovering, degrees
	"lead_hover": 0.25,       # hover this long before `down`
	"travel_out": 0.9,        # time the foot takes to come from rest to hovering over the button
	"lead_contact": 0.03,     # sole touches the switch this long before `down`
	"lag_release": 0.03,      # switch is back up this long after `up`
	"lag_hover": 0.20,        # hover again this long after `up`
	"arc_height": 22.0,       # extra lift at the middle of a move between buttons
	"rest_after": 1.3,        # a gap with room for the trip to rest and out again sends the foot there; shorter gaps go straight to the next button
	"press_only_hold": 0.15,  # shown hold for controls that send no release
	"contact_from_toe": 24.0, # the part of the sole that presses, measured back from the toe tip
}


# What a take's params.json may change, by group. (build.py's view_of has the view's defaults.)
VIEW_KEYS = ("side", "stand_x", "eye_offset", "eye_height", "eye_back", "look_at", "margin", "hip_back", "hip_height",
	"azimuth", "elevation", "lane_length", "distance", "lens")
PARAM_KEYS = {
	# press_only_hold is spent when MIDI becomes events, before any of this is read.
	"foot": tuple(k for k in DEFAULT_FOOT if k != "press_only_hold") + ("rest_x",),
	"style": tuple(DEFAULT_STYLE),
	"view": VIEW_KEYS,
}
PARAM_CHOICES = {"style.footwear": ("sneaker", "sock"), "view.side": ("player", "audience")}

# Written by a run, so each job has its own; everything else is shared and stays in ROOT.
JOB_FOLDERS = ("work", "out")
JOB_FILES = ("params.json", "config/events.json", "config/camera.json")


class ConfigError(Exception):
	pass


def path(*parts):
	"""A path in this folder, or in the job folder MIDIMIND_JOB names when it is one of the job's own."""
	job = os.environ.get("MIDIMIND_JOB")
	if job:
		rel = "/".join(parts).replace("\\", "/")
		if rel.split("/")[0] in JOB_FOLDERS or rel in JOB_FILES:
			return os.path.join(os.path.abspath(job), *parts)
	return os.path.join(ROOT, *parts)


def load_json(p):
	with open(p, "r", encoding="utf-8") as f:
		return json.load(f)


def save_json(p, data):
	os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
	with open(p, "w", encoding="utf-8", newline="\n") as f:
		json.dump(data, f, indent="\t")
		f.write("\n")


def hex_to_srgb(h):
	h = h.lstrip("#")
	return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def srgb_to_linear(c):
	return tuple(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c)


def hex_to_linear(h):
	return srgb_to_linear(hex_to_srgb(h))


def load_controller(p):
	c = load_json(p)
	for key in ("body", "buttons"):
		if key not in c:
			raise ConfigError("%s: missing \"%s\"" % (p, key))
	for key in ("w", "d", "h"):
		if not c["body"].get(key, 0) > 0:
			raise ConfigError("%s: body.%s must be a positive number" % (p, key))
	seen = set()
	for b in c["buttons"]:
		for key in ("id", "x", "y", "diameter", "height", "travel"):
			if key not in b:
				raise ConfigError("%s: button %s has no \"%s\"" % (p, b.get("id", "?"), key))
		if b["id"] in seen:
			raise ConfigError("%s: button id %s is used twice" % (p, b["id"]))
		seen.add(b["id"])
		if b.get("mode", "momentary") not in ("momentary", "toggle", "radio"):
			raise ConfigError("%s: button %s has unknown mode \"%s\"" % (p, b["id"], b.get("mode")))
		b.setdefault("mode", "momentary")
	return c


def check_params(params, where="params"):
	"""Refuse anything but known names with values of the right kind. Returns params."""
	if not isinstance(params, dict):
		raise ConfigError("%s: expected {\"foot\": {...}, \"style\": {...}, \"view\": {...}}" % where)
	for group, values in params.items():
		if group not in PARAM_KEYS:
			raise ConfigError("%s: unknown group \"%s\" (known: %s)" % (where, group, ", ".join(PARAM_KEYS)))
		if not isinstance(values, dict):
			raise ConfigError("%s: \"%s\" must hold names and values" % (where, group))
		for key, v in values.items():
			name = "%s.%s" % (group, key)
			if key not in PARAM_KEYS[group]:
				raise ConfigError("%s: unknown parameter %s (known: %s)" % (where, name, ", ".join(PARAM_KEYS[group])))
			if name in PARAM_CHOICES:
				if v not in PARAM_CHOICES[name]:
					raise ConfigError("%s: %s must be one of %s" % (where, name, ", ".join(PARAM_CHOICES[name])))
			elif isinstance(DEFAULT_STYLE.get(key), str) and group == "style":
				if not isinstance(v, str) or not re.match(r"^#[0-9a-fA-F]{6}$", v):
					raise ConfigError("%s: %s must be a colour like #1F8F8A" % (where, name))
			elif isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
				raise ConfigError("%s: %s must be a number" % (where, name))
			elif v < 0 and group != "view":
				raise ConfigError("%s: %s cannot be negative" % (where, name))
	return params


def job_params():
	"""The job's params.json, checked; nothing when there is no job or it has none."""
	p = path("params.json")
	if not os.environ.get("MIDIMIND_JOB") or not os.path.exists(p):
		return {}
	return check_params(load_json(p), p)


def with_params(controller, style, params):
	"""(controller, style) with a job's parameters laid over them; the originals are left alone."""
	check_params(params)
	controller, style = dict(controller), dict(style)
	for group in ("foot", "view"):
		if params.get(group):
			controller[group] = dict(controller.get(group, {}), **params[group])
	style.update(params.get("style", {}))
	return controller, style


def button_map(controller):
	return {b["id"]: b for b in controller["buttons"]}


def describe(i, e):
	return "event %d %s" % (i + 1, json.dumps(e, sort_keys=True))


def load_events(p, controller):
	return check_events(p, load_json(p), controller)


def check_travel(p, i, e):
	"""The optional times of the real foot's travel (track_foot.py): numbers, in pairs, in order."""
	for a, b in (("approach", "arrive"), ("leave", "home")):
		if (a in e) != (b in e):
			raise ConfigError("%s: %s has \"%s\" but no \"%s\" (they go together)" % (
				(p, describe(i, e)) + ((a, b) if a in e else (b, a))))
	for key in ("approach", "arrive", "leave", "home"):
		if key in e and (isinstance(e[key], bool) or not isinstance(e[key], (int, float)) or not math.isfinite(e[key])):
			raise ConfigError("%s: %s has a \"%s\" that is not a number" % (p, describe(i, e), key))
	if "approach" in e:
		if e["approach"] < 0:
			raise ConfigError("%s: %s has \"approach\" before time 0" % (p, describe(i, e)))
		if not e["arrive"] > e["approach"]:
			raise ConfigError("%s: %s has \"arrive\" at or before \"approach\"" % (p, describe(i, e)))
		if e["arrive"] > e["down"]:
			raise ConfigError("%s: %s has \"arrive\" after \"down\"" % (p, describe(i, e)))
	if "leave" in e:
		if e["leave"] < e["up"]:
			raise ConfigError("%s: %s has \"leave\" before \"up\"" % (p, describe(i, e)))
		if not e["home"] > e["leave"]:
			raise ConfigError("%s: %s has \"home\" at or before \"leave\"" % (p, describe(i, e)))


def check_events(p, events, controller):
	"""Validate a list of events (p names it in messages) and return it sorted by time."""
	if not isinstance(events, list):
		raise ConfigError("%s: expected a list of events" % p)
	buttons = button_map(controller)
	for i, e in enumerate(events):
		for key in ("button", "down", "up"):
			if key not in e:
				raise ConfigError("%s: %s has no \"%s\"" % (p, describe(i, e), key))
		if e["button"] not in buttons:
			raise ConfigError("%s: %s names button %s, which is not in the controller" % (p, describe(i, e), e["button"]))
		if e["down"] < 0:
			raise ConfigError("%s: %s starts before time 0" % (p, describe(i, e)))
		if not e["up"] > e["down"]:
			raise ConfigError("%s: %s has \"up\" at or before \"down\"" % (p, describe(i, e)))
		check_travel(p, i, e)
	order = sorted(range(len(events)), key=lambda i: events[i]["down"])
	for a, b in zip(order, order[1:]):
		if events[b]["down"] < events[a]["up"]:
			raise ConfigError("%s: %s overlaps %s (one foot can hold one button)" % (
				p, describe(b, events[b]), describe(a, events[a])))
		if events[b].get("approach", events[b]["down"]) < events[a].get("home", events[a]["up"]):
			raise ConfigError("%s: %s starts out before the foot is back from %s" % (
				p, describe(b, events[b]), describe(a, events[a])))
	return [events[i] for i in order]


def frame_of(t, fps=FPS):
	return int(math.floor(t * fps + 0.5))


def switch_top(controller, b):
	return controller["body"]["h"] + b["height"]


def led_keys(controller, events, fps=FPS):
	"""Per button: list of (frame, lit) changes, starting unlit at frame 0."""
	buttons = button_map(controller)
	keys = {bid: [(0, False)] for bid in buttons}
	state = {bid: False for bid in buttons}

	def put(bid, frame, lit):
		if state[bid] == lit:
			return
		state[bid] = lit
		if keys[bid][-1][0] == frame:
			keys[bid][-1] = (frame, lit)
		else:
			keys[bid].append((frame, lit))

	for e in events:
		bid = e["button"]
		fd = frame_of(e["down"], fps)
		fu = max(fd + 1, frame_of(e["up"], fps))
		mode = buttons[bid]["mode"]
		if mode == "momentary":
			put(bid, fd, True)
			put(bid, fu, False)
		elif mode == "toggle":
			put(bid, fd, not state[bid])
		else:
			for other, ob in buttons.items():
				if ob["mode"] == "radio" and other != bid:
					put(other, fd, False)
			put(bid, fd, True)
	return keys


def schedule(controller, events, foot=None, fps=FPS, min_frames=0):
	"""Turn events into keyed poses.

	Returns (foot_keys, switch_keys, end_frame).
	foot_keys: list of dicts {f, c: [x, y, height] of the sole's contact point,
	pitch, toe, interp, kind, event}. `interp` applies from that key to the next.
	switch_keys: {button id: [(frame, offset mm)]}, linear.

	An event's optional "approach"/"arrive" and "leave"/"home" (seconds) time the foot's way
	out and back; without them it uses `travel_out` and `rest_after`.
	"""
	cfg = dict(DEFAULT_FOOT)
	cfg.update(foot or {})
	buttons = button_map(controller)
	body = controller["body"]
	n = len(events)

	def fr(seconds):
		return max(1, int(round(seconds * fps)))

	lead_contact, lag_release = fr(cfg["lead_contact"]), fr(cfg["lag_release"])
	lead_hover, lag_hover = fr(cfg["lead_hover"]), fr(cfg["lag_hover"])
	travel_frames, rest_frames = fr(cfg["travel_out"]), fr(0.7)
	min_leg = 8      # frames: the shortest trip between rest and a hover
	short_stay = fr(0.5)

	fd = [frame_of(e["down"], fps) for e in events]
	fu = [max(fd[i] + 1, frame_of(e["up"], fps)) for i, e in enumerate(events)]

	def btn(i):
		return buttons[events[i]["button"]]

	def top(i):
		return switch_top(controller, btn(i))

	def rest_pose(i):
		b = btn(i)
		home = cfg.get("rest_x", body["w"] / 2.0)
		x = home + (b["x"] - home) * (0.2 if "rest_x" in cfg else 0.5)
		return [x, body["d"] + 30.0 + cfg["contact_from_toe"], 0.0]

	keys = []

	def add(f, c, kind, i, interp="BEZIER", pitch=None, toe=0.0):
		keys.append({
			"f": int(f), "c": [float(v) for v in c], "kind": kind, "event": i,
			"interp": interp, "toe": float(toe),
			"pitch": float(cfg["pitch"] if pitch is None else pitch),
		})

	def hover(f, i, scale=1.0):
		b = btn(i)
		add(f, [b["x"], b["y"], top(i) + cfg["hover_height"] * scale], "hover", i, toe=cfg["hover_toe_raise"] * scale)

	def rest(f, i, at=None):
		"""At rest for press i, or in the resting place of press `at`."""
		add(f, rest_pose(i if at is None else at), "rest", i, pitch=0.0)

	def mid(f, a, b, i, lift, frac=0.5, pitch=None, toe=None):
		c = [a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac, max(a[2], b[2]) + lift]
		add(f, c, "arc", i, pitch=pitch, toe=cfg["hover_toe_raise"] if toe is None else toe)

	def hover_c(i):
		b = btn(i)
		return [b["x"], b["y"], top(i) + cfg["hover_height"]]

	def to_rest(f0, f1, i, leaving, at=None):
		"""The key between a hover at f0 and a rest at f1 (or the reverse): cross the controller
		at hover height and only come down once the toes are past its front edge."""
		if f1 - f0 < 6:
			return
		h, r = hover_c(i), rest_pose(i if at is None else at)
		edge = [h[0] + (r[0] - h[0]) * 0.6, body["d"] + 25.0, h[2] + 10.0]
		over = math.hypot(edge[0] - h[0], edge[1] - h[1])
		down = math.hypot(r[1] - edge[1], edge[2] - r[2])
		share = max(0.3, min(0.7, over / (over + down)))
		f = f0 + (f1 - f0) * (share if leaving else 1.0 - share)
		add(round(f), edge, "arc", i, pitch=cfg["pitch"] * 0.7, toe=cfg["hover_toe_raise"])

	def measured(i, key):
		return frame_of(events[i][key], fps) if key in events[i] else None

	def go_out(start, arrive, hb, i):
		"""From rest at `start` to a hover at `arrive`, held until the hover at hb."""
		rest(start, i)
		to_rest(start, arrive, i, leaving=False)
		hover(arrive, i)
		if arrive < hb:
			hover(hb, i)

	def go_back(ha, leave, home, i, at=None):
		"""From the hover at ha, held until `leave`, to rest at `home`."""
		hover(ha, i)
		if leave > ha:
			hover(leave, i)
		to_rest(leave, home, i, leaving=True, at=at)
		rest(home, i, at=at)

	switch_keys = {bid: [(0, 0.0)] for bid in buttons}

	def sw(bid, f, off):
		ks = switch_keys[bid]
		if ks[-1][0] == f:
			ks[-1] = (f, min(ks[-1][1], off))
		elif f > ks[-1][0]:
			ks.append((f, off))

	if n == 0:
		add(0, [body["w"] / 2.0, body["d"] + 65.0, 0.0], "rest", None, pitch=0.0)
		return keys, switch_keys, max(min_frames, fps)

	# Lead-in: rest, then hover over the first button.
	hb = fd[0] - lead_hover
	cl0 = min(lead_contact, max(0, fd[0]))
	if "approach" in events[0] and hb >= min_leg:
		start = min(measured(0, "approach"), hb - min_leg)
		if start > 0:
			rest(0, 0)
		go_out(start, min(hb, max(measured(0, "arrive"), start + min_leg)), hb, 0)
	elif hb >= 2:
		start = max(0, hb - travel_frames)
		rest(0, 0)
		if start > 0:
			rest(start, 0)
		to_rest(start, hb, 0, leaving=False)
		hover(hb, 0)
	elif fd[0] - cl0 >= 1:
		hover(0, 0, scale=min(1.0, (fd[0] - cl0) / float(lead_hover)))

	for i in range(n):
		b = btn(i)
		gap_before = fd[i] - fu[i - 1] if i > 0 else fd[i]
		gap_after = fd[i + 1] - fu[i] if i + 1 < n else None
		cl = min(lead_contact, max(0, gap_before // 3)) if gap_before < 3 * lead_contact else lead_contact
		rl = lag_release if gap_after is None or gap_after >= 3 * lag_release else max(0, gap_after // 3)
		fc, frl = fd[i] - cl, fu[i] + rl
		pressed = [b["x"], b["y"], top(i) - b["travel"]]
		touching = [b["x"], b["y"], top(i)]
		if cl > 0:
			add(fc, touching, "contact", i, interp="LINEAR")
			sw(b["id"], fc, 0.0)
		add(fd[i], pressed, "pressed", i, interp="LINEAR")
		sw(b["id"], fd[i], -b["travel"])
		add(fu[i], pressed, "pressed", i, interp="LINEAR")
		sw(b["id"], fu[i], -b["travel"])
		if rl > 0:
			add(frl, touching, "released", i)
			sw(b["id"], frl, 0.0)

		if gap_after is None:
			ha = fu[i] + lag_hover
			if "leave" in events[i]:
				leave = max(ha, measured(i, "leave"))
				go_back(ha, leave, max(measured(i, "home"), leave + min_leg), i)
				break
			hover(ha, i)
			to_rest(ha, ha + rest_frames, i, leaving=True)
			rest(ha + rest_frames, i)
			break

		j = i + 1
		cl_next = min(lead_contact, max(0, gap_after // 3)) if gap_after < 3 * lead_contact else lead_contact
		fc_next = fd[j] - cl_next
		ha, hb = fu[i] + lag_hover, fd[j] - lead_hover
		same = events[j]["button"] == events[i]["button"]
		if ("leave" in events[i] or "approach" in events[j]) and hb - ha >= 2 * min_leg:
			# Back and out again at the measured times; a side that was not measured keeps its fixed length.
			leave, home, start, arrive = ha, ha + rest_frames, hb - travel_frames, hb
			if "leave" in events[i]:
				leave, home = measured(i, "leave"), measured(i, "home")
			if "approach" in events[j]:
				start, arrive = measured(j, "approach"), measured(j, "arrive")
			leave = min(max(leave, ha), hb - 2 * min_leg)
			home = min(max(home, leave + min_leg), hb - min_leg)
			start = min(max(start, home), hb - min_leg)
			arrive = min(max(arrive, start + min_leg), hb)
			# On a short stay come back to where the next trip starts, so the foot does not dart sideways on the floor.
			go_back(ha, leave, home, i, at=j if start - home < short_stay else None)
			go_out(start, arrive, hb, j)
		elif hb - ha >= 2:
			hover(ha, i)
			t = hb - ha
			if t >= max(fr(cfg["rest_after"]), 24):
				back, out = rest_frames, travel_frames
				if t < back + out:
					back = max(8, t * rest_frames // (rest_frames + travel_frames))
					out = t - back
				r0, r1 = ha + back, hb - out
				to_rest(ha, r0, i, leaving=True)
				rest(r0, i)
				rest(r1, j)
				to_rest(r1, hb, j, leaving=False)
			else:
				if not same and t > fr(1.2) and hb - travel_frames >= ha:
					hover(hb - travel_frames, i)
					ha = hb - travel_frames
				if not same and hb - ha >= 6:
					a, c = hover_c(i), hover_c(j)
					dist = math.hypot(c[0] - a[0], c[1] - a[1])
					mid((ha + hb) // 2, a, c, j, min(cfg["arc_height"], 0.12 * dist))
			hover(hb, j)
		else:
			# Not enough room for the full timing: one shortened hover between the presses.
			free = fc_next - frl
			if free >= 2:
				scale = max(0.15, min(1.0, free / float(lag_hover + lead_hover - lag_release - lead_contact)))
				a = [b["x"], b["y"], top(i)]
				nb = btn(j)
				c = [nb["x"], nb["y"], top(j)]
				mid(frl + free // 2, a, c, j, cfg["hover_height"] * scale, toe=cfg["hover_toe_raise"] * scale)

	# Keep frames strictly increasing; a press key always wins over a move key.
	rank = {"pressed": 3, "contact": 2, "released": 2, "hover": 1, "rest": 1, "arc": 0}
	out = []
	for k in sorted(keys, key=lambda k: k["f"]):
		if out and k["f"] <= out[-1]["f"]:
			if rank[k["kind"]] > rank[out[-1]["kind"]]:
				out[-1] = k
			continue
		out.append(k)
	end = max(min_frames, out[-1]["f"] + fps // 2)
	return out, switch_keys, end
