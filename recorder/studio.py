"""The Studio's side of the server: presses, settings, renders, and the one queue that makes them.

A take gains
	events.json             the presses a person entered or confirmed
	renders/<id>.mp4        finished videos
	renders/<id>.json       how each was made, written last

Everything else happens in a cache folder that can be thrown away:
	<cache>/<project>/<take>/take/      a copy of the take (programs this server starts may not be allowed to read the takes folder)
	<cache>/<project>/<take>/prep/      the converted take, the clicks and their pictures, shared by its renders
	<cache>/<project>/<take>/<id>/      one render at work; removed when it ends

The videos are made by video/make.py. Standard library only.
"""
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import subprocess
import threading
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
RENDER_ID = re.compile(r"^(\d{4}-\d{2}-\d{2}-\d{6})(?:-(\d+))?$")  # when it was asked for; -2, -3 ... for more in the same second
TAKE_FILE = re.compile(r"^take\.(webm|mp4|mkv|mov|mid|json)$")
VIDEO_FILE = re.compile(r"^take\.(webm|mp4|mkv|mov)$")
KEEP_PREPARED = 14 * 86400  # seconds a converted take stays in the cache after its last use
SPARE = 3 << 30
FINISHED = ("done", "failed", "cancelled")

# What the page may change: numbers with a range, a choice, or a colour. The defaults come from the video folder.
SETTINGS = [
	{"key": "foot.travel_out", "label": "Time to reach the button", "min": 0.2, "max": 3.0, "step": 0.05, "unit": "s",
		"hint": "Used when the foot's own timing is not followed."},
	{"key": "foot.rest_after", "label": "Pull back when the gap is longer than", "min": 0.4, "max": 10.0, "step": 0.1, "unit": "s",
		"hint": "Shorter gaps go straight to the next button. Used when the foot's own timing is not followed."},
	{"key": "foot.lead_hover", "label": "Hover before the press", "min": 0.05, "max": 1.0, "step": 0.05, "unit": "s"},
	{"key": "foot.lag_hover", "label": "Lift after the release", "min": 0.05, "max": 1.0, "step": 0.05, "unit": "s"},
	{"key": "foot.hover_height", "label": "Hover height", "min": 15, "max": 100, "step": 1, "unit": "mm"},
	{"key": "style.footwear", "label": "Footwear", "choices": {"sneaker": "Sneaker", "sock": "Sock"}},
	{"key": "style.sock", "label": "Shoe colour", "colour": True},
	{"key": "view.side", "label": "View", "choices": {"player": "Player", "audience": "Audience"}},
]
QUALITIES = ("preview", "full")
LAYOUTS = ("animation", "side-by-side")


class Refused(Exception):
	def __init__(self, status, message):
		Exception.__init__(self, message)
		self.status = status


def render_age(rid):
	"""Sorts render ids from the oldest to the newest, before them what is not one. As text, -10 would come before -2."""
	m = RENDER_ID.match(rid)
	return (1, m.group(1), int(m.group(2) or 1), rid) if m else (0, "", 0, rid)


def read_json(path):
	try:
		with open(path, encoding="utf-8") as f:
			return json.load(f)
	except (OSError, ValueError):
		return None


def settle_fd(fd):
	try:
		import fcntl
		fcntl.fcntl(fd, fcntl.F_FULLFSYNC)  # macOS: fsync alone stops at the drive's own memory
	except (ImportError, AttributeError, OSError):
		os.fsync(fd)


def settle(f):
	"""Wait until what was written to f is on the disk itself, where a power cut cannot take it."""
	f.flush()
	settle_fd(f.fileno())


def settle_folder(path):
	"""The same for the names in a folder, where the system can do that."""
	try:
		fd = os.open(path, os.O_RDONLY)
	except OSError:  # Windows
		return
	try:
		settle_fd(fd)
	except OSError:
		pass
	finally:
		os.close(fd)


def write_json(path, value):
	with open(path + ".part", "w", encoding="utf-8") as f:
		json.dump(value, f, indent="\t")
		f.write("\n")
		settle(f)
	os.replace(path + ".part", path)


def number(v):
	return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class Studio:
	def __init__(self, take_dir, here):
		"""take_dir(project, take) gives a take's folder or refuses; `here` is the recorder's own folder."""
		self.take_dir = take_dir
		self.video = os.path.abspath(os.environ.get("MIDIMIND_VIDEO") or os.path.join(here, "..", "video"))
		self.cache = os.path.abspath(os.environ.get("MIDIMIND_CACHE") or os.path.expanduser("~/Library/Caches/MIDIMind/jobs"))
		self.python = os.environ.get("MIDIMIND_PYTHON") or os.path.join(self.video, ".venv", "bin", "python")
		self.jobs = []  # oldest first: finished ones, the one at work, then those waiting
		self.changed = threading.Condition()
		self.closing = False
		self.lib = None
		self.worker = threading.Thread(target=self.work, daemon=True)
		self.worker.start()

	# ---- the board and the settings

	def footlib(self):
		"""The video tools' own checks and defaults (footlib.py has no dependencies)."""
		if self.lib is None:
			try:
				spec = importlib.util.spec_from_file_location("midimind_footlib", os.path.join(self.video, "footlib.py"))
				lib = importlib.util.module_from_spec(spec)
				spec.loader.exec_module(lib)
			except OSError:
				raise Refused(503, "the video tools are not where the Studio looks for them")
			self.lib = lib
		return self.lib

	def controller(self):
		return self.footlib().load_controller(os.path.join(self.video, "config", "controller.json"))

	def defaults(self):
		lib, controller = self.footlib(), self.controller()
		groups = {"foot": dict(lib.DEFAULT_FOOT, **controller.get("foot", {})), "view": dict({"side": "player"}, **controller.get("view", {})),
			"style": dict(lib.DEFAULT_STYLE, **(read_json(os.path.join(self.video, "config", "style.json")) or {}))}
		out = {}
		for s in SETTINGS:
			group, key = s["key"].split(".")
			out[s["key"]] = groups[group][key]
		return out

	def about(self):
		defaults = self.defaults()
		return {"board": self.controller().get("name", ""), "settings": [dict(s, default=defaults[s["key"]]) for s in SETTINGS],
			"buttons": [{"id": b["id"], "label": b.get("label") or str(b["id"])} for b in self.controller()["buttons"]]}

	def check_settings(self, given):
		"""The settings that differ from the defaults; anything unknown, of the wrong kind or out of range is refused."""
		if not isinstance(given, dict):
			raise Refused(400, "bad settings")
		known, defaults, out = {s["key"]: s for s in SETTINGS}, self.defaults(), {}
		for key, v in given.items():
			s = known.get(key)
			if not s:
				raise Refused(400, "unknown setting: %s" % str(key)[:60])
			if "choices" in s:
				ok, want = isinstance(v, str) and v in s["choices"], "one of " + ", ".join(s["choices"].values())
			elif "colour" in s:
				ok, want = isinstance(v, str) and re.match(r"^#[0-9a-fA-F]{6}\Z", v), "a colour"
			else:
				ok, want = number(v) and s["min"] <= v <= s["max"], "between %g and %g %s" % (s["min"], s["max"], s["unit"])
			if not ok:
				raise Refused(400, "%s must be %s" % (s["label"], want))
			same = v.lower() == str(defaults[key]).lower() if isinstance(v, str) else v == defaults[key]
			if not same:
				out[key] = v
		return out

	# ---- one take

	def cached(self, project, take, *parts):
		return os.path.join(self.cache, project, take, *parts)

	def video_file(self, project, take):
		folder = self.take_dir(project, take)
		name = str((read_json(os.path.join(folder, "take.json")) or {}).get("video"))
		if not VIDEO_FILE.match(name) or not os.path.isfile(os.path.join(folder, name)):
			raise Refused(404, "this take has no video")
		return os.path.join(folder, name)

	def describe(self, project, take):
		folder = self.take_dir(project, take)
		meta = read_json(os.path.join(folder, "take.json"))
		if not isinstance(meta, dict):
			raise Refused(404, "no such take")
		facts = {k: meta.get(k) for k in ("seconds", "camera", "width", "height", "midi_messages", "video", "bytes", "started")}
		return {"project": project, "id": take, "facts": facts, "presses": read_json(os.path.join(folder, "events.json")),
			"found": self.found(project, take), "renders": self.renders(folder)}

	def found(self, project, take):
		"""What preparing the take turned up: the clicks, and the presses they or the MIDI suggest."""
		prep = self.cached(project, take, "prep")
		heard = read_json(os.path.join(prep, "work", "proposed.json"))
		job = read_json(os.path.join(prep, "job.json")) or {}
		if not heard:
			return None
		midi = read_json(os.path.join(prep, "work", "presses.json"))
		rows = [{k: e.get(k) for k in ("button", "down", "up")} for e in midi or heard["pairs"]]
		return {"clicks": [{"t": c["t"], "sheet": bool(c.get("sheet"))} for c in heard["clicks"]], "rows": rows, "from": "midi" if midi else "clicks",
			"notes": job.get("warnings") or []}

	def sheet(self, project, take, n):
		"""The contact sheet of click number n (from 0)."""
		self.take_dir(project, take)
		prep = self.cached(project, take, "prep", "work")
		clicks = (read_json(os.path.join(prep, "proposed.json")) or {}).get("clicks", [])
		name = clicks[int(n)].get("sheet") if re.match(r"^\d{1,4}\Z", n) and int(n) < len(clicks) else None
		if not name or os.path.basename(name) != name:
			raise Refused(404, "no picture of that click")
		return os.path.join(prep, "candidates", name)

	def save_presses(self, project, take, rows):
		folder = self.take_dir(project, take)
		meta = read_json(os.path.join(folder, "take.json"))
		if not meta:
			raise Refused(404, "no such take")
		if not isinstance(rows, list) or len(rows) > 2000:
			raise Refused(400, "expected a list of presses")
		clean = []
		for n, row in enumerate(rows):
			if not isinstance(row, dict) or set(row) != {"button", "down", "up"} or not isinstance(row["button"], (int, str)) or isinstance(row["button"], bool):
				raise Refused(400, "press %d needs a button, a down and an up" % (n + 1))
			if not number(row["down"]) or not number(row["up"]):
				raise Refused(400, "press %d has a time that is not a number" % (n + 1))
			if number(meta.get("seconds")) and row["down"] > meta["seconds"]:
				raise Refused(400, "press %d is after the end of the take" % (n + 1))
			clean.append({"button": row["button"], "down": round(row["down"], 4), "up": round(row["up"], 4)})
		lib = self.footlib()
		try:
			clean = lib.check_events("presses", clean, self.controller())
		except lib.ConfigError as e:
			raise Refused(400, plain_press_error(str(e), clean))
		write_json(os.path.join(folder, "events.json"), clean)
		return clean

	# ---- finished videos

	def renders(self, folder):
		"""The finished videos of a take, the newest first."""
		out, folder = [], os.path.join(folder, "renders")
		names = [os.path.splitext(n) for n in os.listdir(folder)] if os.path.isdir(folder) else []
		for rid in sorted((rid for rid, ext in names if ext == ".json"), key=render_age, reverse=True):
			if RENDER_ID.match(rid) and os.path.isfile(os.path.join(folder, rid + ".mp4")):
				info = read_json(os.path.join(folder, rid + ".json"))
				if isinstance(info, dict):
					out.append(dict({k: info.get(k) for k in ("made", "quality", "layout", "follow", "params", "warnings", "bytes")}, id=rid))
		return out

	def render_file(self, project, take, rid):
		folder = self.take_dir(project, take)
		p = os.path.join(folder, "renders", rid + ".mp4")
		if not RENDER_ID.match(rid) or not os.path.isfile(p):
			raise Refused(404, "no such render")
		return p

	def delete_render(self, project, take, rid):
		p = self.render_file(project, take, rid)
		for name in (p[:-4] + ".json", p):
			if os.path.exists(name):
				os.remove(name)

	# ---- the queue

	def add(self, kind, project, take, **details):
		"""Queue a job; asking again for one that is already waiting or at work gives that one back."""
		with self.changed:
			for j in self.jobs:
				if j["state"] not in FINISHED and (j["kind"], j["project"], j["take"], j["details"]) == (kind, project, take, details) and not j["cancel"]:
					return self.view(j)
			now, n = time.strftime("%Y-%m-%d-%H%M%S"), 1  # read once: a number belongs to its own second
			rid = now
			while any(j["id"] == rid for j in self.jobs) or os.path.exists(self.cached(project, take, rid)):
				n += 1
				rid = "%s-%d" % (now, n)
			job = {"id": rid, "kind": kind, "project": project, "take": take, "details": details, "state": "queued", "error": None,
				"cancel": False, "child": None, "folder": self.cached(project, take, rid if kind == "render" else "prep")}
			self.jobs = [j for j in self.jobs if j["state"] in FINISHED][-20:] + [j for j in self.jobs if j["state"] not in FINISHED] + [job]
			self.changed.notify_all()
			return self.view(job)

	def add_find(self, project, take):
		self.video_file(project, take)
		self.footlib()
		return self.add("find", project, take)

	def add_render(self, project, take, body):
		if not isinstance(body, dict) or set(body) - {"quality", "layout", "follow", "params"}:
			raise Refused(400, "bad render request")
		quality, layout, follow = body.get("quality", "preview"), body.get("layout", "animation"), body.get("follow", True)
		if quality not in QUALITIES or layout not in LAYOUTS or not isinstance(follow, bool):
			raise Refused(400, "bad render request")
		params = self.check_settings(body.get("params", {}))
		self.video_file(project, take)
		presses = read_json(os.path.join(self.take_dir(project, take), "events.json"))
		if not presses:
			raise Refused(409, "say which buttons were pressed first")
		return self.add("render", project, take, quality=quality, layout=layout, follow=follow, params=params, presses=presses)

	def cancel(self, rid):
		with self.changed:
			job = next((j for j in self.jobs if j["id"] == rid), None)
			if not job:
				raise Refused(404, "no such job")
			if job["state"] == "queued":
				job["state"] = "cancelled"
			elif job["state"] not in FINISHED:
				job["cancel"] = True
				if job["child"]:
					job["child"].terminate()
			return self.view(job)

	def view(self, job):
		waiting = [j for j in self.jobs if j["state"] not in FINISHED]
		out = {k: job[k] for k in ("id", "kind", "project", "take", "state", "error")}
		out.update(job["details"])
		out["ahead"] = waiting.index(job) if job in waiting else 0
		if job["state"] == "running":
			progress = read_json(os.path.join(job["folder"], "job.json")) or {}
			out.update({k: progress.get(k) for k in ("step", "frames_done", "frames_total")})
		return out

	def list_jobs(self):
		with self.changed:
			return [self.view(j) for j in self.jobs]

	def close(self):
		"""Stop the job at work, so that no render is left running without its server."""
		with self.changed:
			self.closing = True
			for j in self.jobs:
				j["cancel"] = True
				if j["child"]:
					j["child"].terminate()
			self.changed.notify_all()
		self.worker.join(15)

	def work(self):
		while True:
			with self.changed:
				job = None
				while job is None and not self.closing:
					job = next((j for j in self.jobs if j["state"] == "queued"), None)
					if job is None:
						self.changed.wait()
				if self.closing:
					return
				job["state"] = "copying"
			state, error = "done", None
			try:
				self.do(job)
			except Refused as e:
				state, error = "failed", str(e)
			except Exception as e:  # noqa: BLE001 - a job that breaks must not stop the queue
				state, error = "failed", "%s could not be finished: %s" % ("The take" if job["kind"] == "find" else "The video", e)
			if job["cancel"] and state == "failed":
				state, error = "cancelled", None
			if job["kind"] == "render":
				shutil.rmtree(job["folder"], ignore_errors=True)
			with self.changed:
				job.update(state=state, error=error, child=None)

	def do(self, job):
		project, take = job["project"], job["take"]
		os.makedirs(self.cache, exist_ok=True)
		self.forget_old(project, take)
		if shutil.disk_usage(self.cache).free < SPARE:
			raise Refused(507, "The computer that renders is too full.")
		self.copy_take(project, take)
		if job["cancel"]:
			raise Refused(409, "cancelled")
		if not os.path.exists(self.python):
			raise Refused(503, "The video tools are not set up: there is no %s." % self.python)
		os.makedirs(job["folder"], exist_ok=True)
		cmd = [self.python, os.path.join(self.video, "make.py"), "--take", self.cached(project, take, "take"), "--job", job["folder"]]
		d, out = job["details"], os.path.join(job["folder"], "out", "video.mp4")
		if job["kind"] == "find":
			cmd.append("--prepare-only")
		else:
			given = os.path.join(job["folder"], "given.json")
			write_json(given, d["presses"])
			cmd += ["--prepared", self.cached(project, take, "prep"), "--events", given, "--out", out, "--" + d["quality"]]
			cmd += ["--side-by-side"] if d["layout"] == "side-by-side" else []
			cmd += [] if d["follow"] else ["--no-follow"]
			for key, v in sorted(d["params"].items()):
				cmd += ["--set", "%s=%s" % (key, v if isinstance(v, str) else json.dumps(v))]
		info_path = os.path.join(job["folder"], "job.json")
		if os.path.exists(info_path):
			os.remove(info_path)
		code = self.run(job, cmd)
		if job["cancel"]:
			raise Refused(409, "cancelled")
		info = read_json(info_path) or {}
		if code:
			raise Refused(500, plain_failure(info.get("step"), info.get("error"), code))
		if job["kind"] == "render":
			with self.changed:
				job["state"] = "saving"
			self.save(job, out, info)

	def run(self, job, cmd):
		with open(os.path.join(job["folder"], "studio.log"), "wb") as log:
			with self.changed:
				if job["cancel"]:
					return 1
				# Its own process group: a signal meant for the server is passed on by close(), once.
				job["child"] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, creationflags=NO_WINDOW)
				job["state"] = "running"
			asked = None
			while True:
				try:
					return job["child"].wait(0.5)
				except subprocess.TimeoutExpired:
					if job["cancel"]:
						asked = asked or time.time()
						if time.time() - asked > 12:  # make.py ends its own programs within 10 seconds
							os.killpg(job["child"].pid, signal.SIGKILL)

	def copy_take(self, project, take):
		"""A copy of the take's files on this computer's own disk, made again only when they changed."""
		folder, local = self.take_dir(project, take), self.cached(project, take, "take")
		os.makedirs(local, exist_ok=True)
		names = [n for n in os.listdir(folder) if TAKE_FILE.match(n)]
		for n in os.listdir(local):
			if n not in names:
				os.remove(os.path.join(local, n))
		for n in names:
			src, dst = os.path.join(folder, n), os.path.join(local, n)
			a = os.stat(src)
			if os.path.exists(dst) and os.path.getsize(dst) == a.st_size and abs(os.path.getmtime(dst) - a.st_mtime) < 1:
				continue
			shutil.copy2(src, dst + ".part")
			os.replace(dst + ".part", dst)
		os.utime(self.cached(project, take))

	def forget_old(self, project, take):
		"""Remove what the cache holds of takes nobody has worked on for a while."""
		for p in os.listdir(self.cache):
			for t in os.listdir(os.path.join(self.cache, p)) if os.path.isdir(os.path.join(self.cache, p)) else []:
				folder = os.path.join(self.cache, p, t)
				if (p, t) != (project, take) and time.time() - os.path.getmtime(folder) > KEEP_PREPARED:
					shutil.rmtree(folder, ignore_errors=True)

	def save(self, job, video, info):
		folder = os.path.join(self.take_dir(job["project"], job["take"]), "renders")
		os.makedirs(folder, exist_ok=True)
		target, d = os.path.join(folder, job["id"]), job["details"]
		shutil.copyfile(video, target + ".mp4.part")
		os.replace(target + ".mp4.part", target + ".mp4")
		write_json(target + ".json", {"made": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "quality": d["quality"], "layout": d["layout"], "follow": d["follow"],
			"params": d["params"], "presses": d["presses"], "warnings": info.get("warnings") or [], "bytes": os.path.getsize(target + ".mp4")})


def plain_press_error(text, rows):
	"""footlib names events by their JSON; a person sees rows."""
	found = [int(n) for n in re.findall(r"event (\d+) ", text)]
	for needle, words in (("not in the controller", "press %d names a button the board does not have"), ("before time 0", "press %d starts before the take does"),
			("at or before \"down\"", "press %d goes up before it goes down")):
		if needle in text and found:
			return words % found[0]
	if "overlaps" in text and len(found) == 2:
		return "press %d starts before press %d is released" % (found[0], found[1])
	return text


def plain_failure(step, error, code):
	error = str(error or "").strip()
	if code == 3 and error:
		return error  # busy: already in plain words
	say = {"prepare": "The take could not be converted", "events": "The presses could not be used", "follow": "The foot could not be followed in the video",
		"render": "The render failed", "finish": "The video could not be put together"}.get(step, "The video tools could not start")
	tail = " Turn off \"Follow my foot's timing\" to use the fixed timing instead." if step == "follow" else ""
	return say + (": " + error.rstrip(".") if error else "") + "." + tail
