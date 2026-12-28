"""Make the video of a take with one command. Every run has its own folder, so nothing is overwritten.

	python make.py --take TAKE_FOLDER [options]        the last line printed is the video's path

The steps, each skipped when nothing it depends on has changed since it last ran:
	prepare   the take at a steady 60 fps, its sound, the clicks and their contact sheets
	events    which button was pressed when: --events FILE, else the take's MIDI, else
	          JOB/events.json; a take with none of these stops here (exit 2)
	follow    when the real foot moves out and back, measured from the video (--no-follow: fixed timing)
	render    Blender: a preview (half size, 30 fps; the default) or --full (1080p60)
	finish    the frames and the take's sound, with the filmed take beside them for --side-by-side

A job folder holds events.json (presses you supplied), params.json (what --set changed; it is
remembered), config/events.json (what was animated), work/, out/, and job.json: the state while
it runs and afterwards.

Exit codes:
	0  done
	2  the take has no MIDI and nobody has said which buttons were pressed
	3  busy: another render is running on this computer, or this job folder is in use
	4  a bad option, parameter or events file, or no take in the folder
	5  preparing the take failed
	6  following the foot failed
	7  the render failed
	8  joining the video failed
	9  stopped (Ctrl-C or a cancel)

Environment: MIDIMIND_JOBS (where job folders go, default jobs/), MIDIMIND_BLENDER (default blender).
"""

import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

import footlib as F

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
NEEDS_EVENTS, BUSY, BAD, PREPARE, FOLLOW, RENDER, FINISH, STOPPED = 2, 3, 4, 5, 6, 7, 8, 9
VIDEO = re.compile(r"^take\.(mov|mp4|m4v|mkv|webm)$", re.I)
MIDI = re.compile(r"^take\.midi?$", re.I)
SOURCE = re.compile(r"^(take\.(mov|mp4|m4v|mkv|webm)|audio\.\w+|plate\.\w+)$", re.I)
SAME_CLICK = 0.18   # seconds: a switch and the shoe landing on it sound as two or three clicks this close
LONGEST_HOLD = 3.0  # seconds: two clicks further apart are not proposed as one press


class Stop(Exception):
	def __init__(self, code, message):
		Exception.__init__(self, message)
		self.code = code


# ---------------------------------------------------------------- small helpers

def now():
	return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def write_atomic(p, data):
	os.makedirs(os.path.dirname(p), exist_ok=True)
	F.save_json(p + ".part", data)
	os.replace(p + ".part", p)


def fingerprint(p):
	"""What a file is now: its contents when small, else its size and time."""
	st = os.stat(p)
	if st.st_size > 1 << 20:
		return [st.st_size, st.st_mtime_ns]
	with open(p, "rb") as f:
		return hashlib.sha256(f.read()).hexdigest()


def inputs_of(files, **options):
	"""Everything a step depends on, as plain data that can be compared later."""
	return {"files": {os.path.basename(p): fingerprint(p) for p in files if os.path.exists(p)}, "options": options}


class Stamps:
	"""What each step last ran on. A step is skipped when that is unchanged and its results are still there."""

	def __init__(self, folder):
		self.path = os.path.join(folder, "work", "steps.json")

	def read(self):
		try:
			return F.load_json(self.path)
		except (OSError, ValueError):
			return {}

	def fresh(self, step, inputs, results):
		return self.read().get(step) == json.loads(json.dumps(inputs)) and all(os.path.exists(p) for p in results)

	def put(self, step, inputs):
		"""Remember the inputs, or forget the step (None) before it runs again."""
		all_steps = self.read()
		all_steps.pop(step, None)
		if inputs is not None:
			all_steps[step] = inputs
		write_atomic(self.path, all_steps)


def hold(p):
	"""Take the lock file p and keep it until the returned file is closed; None when a living process has it.

	The system drops the lock when its owner dies, so what a dead process left behind is simply taken over.
	"""
	os.makedirs(os.path.dirname(p), exist_ok=True)
	f = open(p, "a+")
	try:
		fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
	except OSError:
		f.close()
		return None
	f.seek(0)
	f.truncate()
	f.write("%d\n" % os.getpid())
	f.flush()
	return f


def cache_dir():
	if sys.platform == "darwin":
		return os.path.expanduser("~/Library/Caches/MIDIMind")
	return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "midimind")


def blender_renders(listing=None):
	"""Process ids of Blenders running a build.py (not of shells that merely mention one)."""
	if listing is None:
		listing = subprocess.run(["pgrep", "-fl", "Blender.*build.py"], stdin=subprocess.DEVNULL, capture_output=True, text=True, creationflags=NO_WINDOW).stdout
	out = []
	for line in listing.splitlines():
		pid, _, command = line.strip().partition(" ")
		if pid.isdigit() and re.match(r"(\S*/)?blender(\s|$)|/.*?/MacOS/blender\s", command, re.I):
			out.append(int(pid))
	return out


def pair_clicks(clicks):
	"""Which clicks look like a press and its release: [(down, up)] as indexes into clicks.

	Clicks close together are one sound (the loudest counts), then each is paired with the next.
	"""
	sounds = []
	for i, c in enumerate(clicks):
		if sounds and c["t"] - clicks[sounds[-1][-1]]["t"] <= SAME_CLICK:
			sounds[-1].append(i)
		else:
			sounds.append([i])
	best = [max(s, key=lambda i: clicks[i]["rise_db"]) for s in sounds]
	pairs, n = [], 0
	while n + 1 < len(best):
		if clicks[best[n + 1]]["t"] - clicks[best[n]]["t"] <= LONGEST_HOLD:
			pairs.append((best[n], best[n + 1]))
			n += 2
		else:
			n += 1
	return pairs


def parse_sets(items):
	"""["foot.travel_out=1.2"] -> {"foot": {"travel_out": 1.2}}"""
	out = {}
	for item in items:
		name, eq, text = item.partition("=")
		group, dot, key = name.strip().partition(".")
		if not eq or not dot:
			raise F.ConfigError("--set %s: write it as group.name=value, like foot.travel_out=1.2" % item)
		try:
			value = json.loads(text)
		except ValueError:
			value = text.strip()
		out.setdefault(group, {})[key] = value
	return F.check_params(out, "--set")


# ---------------------------------------------------------------- the job

class Job:
	def __init__(self, args):
		self.args = args
		self.take = os.path.abspath(args.take)
		self.folder = os.path.abspath(args.job or os.path.join(
			os.environ.get("MIDIMIND_JOBS") or os.path.join(F.ROOT, "jobs"), os.path.basename(self.take)))
		self.prepared = os.path.abspath(args.prepared) if args.prepared else self.folder
		self.stamps = Stamps(self.folder)
		self.quality = "full" if args.full else "preview"
		self.log = self.at("work", "make.log")
		self.info = {"state": "running", "step": "prepare", "frames_done": 0, "frames_total": 0, "params": {}, "outputs": {},
			"warnings": [], "error": None, "started": now(), "ended": None}

	def at(self, *parts):
		return os.path.join(self.folder, *parts)

	def note(self, **changes):
		self.info.update(changes)
		write_atomic(self.at("job.json"), self.info)

	def begin(self, step, skipped=False):
		print("%s%s" % (step, ": nothing changed, kept" if skipped else ""), flush=True)
		self.note(step=step)

	def run(self, code, cmd, folder=None, watch=None):
		"""Run a step's program with its output in work/make.log; `watch` is called while it runs.

		Returns what it printed. A failure stops the job with the last line it printed.
		"""
		os.makedirs(os.path.dirname(self.log), exist_ok=True)
		env = dict(os.environ, MIDIMIND_JOB=folder or self.folder)
		with open(self.log, "ab") as out:
			start = out.tell()
			# Its own process group, so that stopping it also stops the programs it started.
			child = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, start_new_session=True, creationflags=NO_WINDOW)
			try:
				while True:
					try:
						status = child.wait(0.5)
						break
					except subprocess.TimeoutExpired:
						if watch:
							watch(self.printed(start))
			finally:
				if child.poll() is None:
					end_group(child)
		text = self.printed(start)
		if status:
			lines = [l.strip() for l in text.splitlines() if l.strip()]
			print("\n".join(lines[-15:]), file=sys.stderr)
			raise Stop(code, lines[-1] if lines else "%s stopped with code %s" % (os.path.basename(cmd[0]), status))
		return text

	def printed(self, start):
		with open(self.log, "rb") as f:
			f.seek(start)
			return f.read().decode("utf-8", "replace")

	# ---- steps

	def prepare(self):
		names = sorted(n for n in os.listdir(self.take) if SOURCE.match(n))
		if not any(VIDEO.match(n) or n.lower().startswith("audio.") for n in names):
			raise Stop(BAD, "no take.mp4, .webm, .mov or .mkv in %s" % self.take)
		stamps = Stamps(self.prepared)
		inputs = inputs_of([os.path.join(self.take, n) for n in names] + [F.path("prep.py")])
		made = [n for n in ("ref.mp4", "ref.wav", "clicks.json", "plate.png") if os.path.exists(os.path.join(self.prepared, "work", n))]
		if stamps.fresh("prepare", inputs, [os.path.join(self.prepared, "work", "proposed.json")]) and made:
			self.begin("prepare", skipped=True)
		else:
			self.begin("prepare")
			stamps.put("prepare", None)
			for n in made:
				os.remove(os.path.join(self.prepared, "work", n))
			self.run(PREPARE, [sys.executable, F.path("prep.py"), "--input", self.take, "--no-midi"], folder=self.prepared)
			self.propose()
			stamps.put("prepare", inputs)
		if self.prepared != self.folder:
			os.makedirs(self.at("work"), exist_ok=True)
			for n in ("ref.mp4", "ref.wav", "clicks.json", "plate.png"):
				share(os.path.join(self.prepared, "work", n), self.at("work", n))

	def propose(self):
		"""work/proposed.json: the clicks, their contact sheets, and which look like a press and its release."""
		p = os.path.join(self.prepared, "work", "clicks.json")
		clicks = F.load_json(p) if os.path.exists(p) else []
		sheets = os.path.join(self.prepared, "work", "candidates")
		for n, c in enumerate(clicks):
			name = "click_%03d_%.3fs.jpg" % (n + 1, c["t"])
			c["sheet"] = name if os.path.exists(os.path.join(sheets, name)) else None
		write_atomic(os.path.join(self.prepared, "work", "proposed.json"), {"clicks": clicks,
			"pairs": [{"down": clicks[a]["t"], "up": clicks[b]["t"]} for a, b in pair_clicks(clicks)]})

	def events(self):
		"""work/presses.json: which button was down when, before any travel times."""
		self.begin("events")
		controller = F.load_controller(F.path("config", "controller.json"))
		mine, midi = self.at("events.json"), next((n for n in sorted(os.listdir(self.take)) if MIDI.match(n)), None)
		why = "The take has no MIDI, so it does not say which buttons were pressed."
		if self.args.events:
			given = os.path.abspath(self.args.events)
			try:
				presses = F.load_events(given, controller)
			except (OSError, ValueError, TypeError, AttributeError) as e:
				raise Stop(BAD, "%s could not be read as a list of presses: %s" % (given, e))
			if given != mine:
				write_atomic(mine, presses)
		else:
			presses = None
			if midi:
				cmd = [sys.executable, F.path("prep.py"), "--input", self.take, "--midi-only"]
				clicks = self.at("work", "clicks.json")
				if os.path.exists(os.path.join(self.take, "take.json")) and not (os.path.exists(clicks) and F.load_json(clicks)):
					cmd += ["--offset", "0"]  # the recorder's MIDI is already on the video's clock
				try:
					report = self.run(NEEDS_EVENTS, cmd)
					self.info["warnings"] += re.findall(r"^UNSURE: (.*)$", report, re.M)
					presses = F.load_json(self.at("config", "events.json"))
				except Stop as e:
					if e.code == STOPPED:
						raise
					why = "The take's MIDI could not be used (%s)." % e
			if presses is None and os.path.exists(mine):
				presses = F.load_events(mine, controller)
		if not presses:
			raise Stop(NEEDS_EVENTS, why if presses is None else "There are no presses in the list.")
		write_atomic(self.at("work", "presses.json"), presses)

	def needs_events(self, why):
		"""What a person needs to fill in the presses."""
		found = F.load_json(os.path.join(self.prepared, "work", "proposed.json"))
		print(why)
		if found["clicks"]:
			print("Clicks heard in it:")
			role = {p[k]: (n + 1, k) for n, p in enumerate(found["pairs"]) for k in ("down", "up")}
			for c in found["clicks"]:
				print("  %8.3f s%s" % (c["t"], "   press %d, %s" % role[c["t"]] if c["t"] in role else ""))
			print("Pictures of the foot at each click: %s" % os.path.join(self.prepared, "work", "candidates"))
		print("Write the presses as [{\"button\": 9, \"down\": 4.0, \"up\": 6.0}, ...] (seconds; the button ids and labels are in "
			"%s), then run again with --events FILE, or save them as %s." % (F.path("config", "controller.json"), self.at("events.json")))

	def follow(self):
		"""config/events.json: the presses, with the real foot's travel times unless --no-follow."""
		presses, final = self.at("work", "presses.json"), self.at("config", "events.json")
		ref, wanted = self.at("work", "ref.mp4"), not self.args.no_follow
		if wanted and not os.path.exists(ref):
			self.info["warnings"].append("The take has no picture, so the foot moves at the fixed timing.")
			wanted = False
		inputs = inputs_of([presses, F.path("track_foot.py"), F.path("config", "controller.json")] + ([ref] if wanted else []), follow=wanted)
		# The MIDI step writes the same file, so what is in it now is part of the question.
		if self.stamps.fresh("follow", inputs, [final]) and os.path.exists(self.at("work", "followed.json")):
			self.begin("follow", skipped=True)
			shutil.copyfile(self.at("work", "followed.json"), final)
			return
		self.begin("follow")
		self.stamps.put("follow", None)
		write_atomic(final, F.load_json(presses))
		if wanted:
			self.run(FOLLOW, [sys.executable, F.path("track_foot.py")])
		shutil.copyfile(final, self.at("work", "followed.json"))
		self.stamps.put("follow", inputs)

	def render_inputs(self):
		return inputs_of([self.at("config", "events.json"), self.at("config", "camera.json"), self.at("work", "ref.wav"), F.path("build.py"),
			F.path("footlib.py"), F.path("config", "controller.json"), F.path("config", "style.json")], params=self.info["params"])

	def render(self):
		frames, step = self.at("work", "preview" if self.quality == "preview" else "frames"), "render-" + self.quality
		inputs = self.render_inputs()
		done = count_frames(frames)
		if done and self.stamps.fresh(step, dict(inputs, frames=done), []):
			self.begin("render", skipped=True)
			self.note(frames_done=done, frames_total=done)
			self.check_result()
			return
		self.begin("render")
		lock = hold(os.path.join(cache_dir(), "render.lock"))
		if not lock:
			raise Stop(BUSY, "Another render is running on this computer. Try again when it is done.")
		with lock:
			others = blender_renders()
			if others:
				raise Stop(BUSY, "Another render is running on this computer (Blender, process %d). Try again when it is done." % others[0])
			self.stamps.put(step, None)
			shutil.rmtree(frames, ignore_errors=True)
			check = self.at("work", "check.json")
			if os.path.exists(check):
				os.remove(check)

			def watch(text):
				total = re.search(r"^frame \d+ of (\d+) ", text, re.M)
				seen = (count_frames(frames), int(total.group(1)) if total else 0)
				if seen != (self.info["frames_done"], self.info["frames_total"]):
					self.note(frames_done=seen[0], frames_total=seen[1])

			cmd = [os.environ.get("MIDIMIND_BLENDER") or "blender", "-b", "--python-exit-code", "1", "--python", F.path("build.py"), "--"]
			started = self.log_size()
			try:
				self.run(RENDER, cmd + (["--preview"] if self.quality == "preview" else []), watch=watch)
			except FileNotFoundError:
				raise Stop(RENDER, "Blender was not found.")
			except Stop:
				# build.py also stops with an error when its checks failed; the frames are then all there.
				wrote = re.search(r"^wrote (\d+) frames", self.printed(started), re.M)
				if not wrote or int(wrote.group(1)) != count_frames(frames) or not self.check_result():
					raise
			else:
				self.check_result()
			done = count_frames(frames)
			if not done:
				raise Stop(RENDER, "Blender made no frames; see %s" % self.log)
			self.stamps.put(step, dict(inputs, frames=done))
			self.note(frames_done=done, frames_total=done)

	def log_size(self):
		return os.path.getsize(self.log) if os.path.exists(self.log) else 0

	def check_result(self):
		"""Pass on what build.py's checks found (the foot inside the board, a press off its time)."""
		p = self.at("work", "check.json")
		problems = F.load_json(p)["problems"] if os.path.exists(p) else []
		for text in problems:
			self.info["warnings"].append(text)
			print("WARNING: " + text)
		return problems

	def finish(self):
		beside = self.args.side_by_side
		out = os.path.abspath(self.args.out) if self.args.out else self.at("out", self.quality + ("-side-by-side" if beside else "") + ".mp4")
		if beside and not os.path.exists(self.at("work", "ref.mp4")):
			raise Stop(BAD, "The take has no picture to put beside the animation.")
		inputs = inputs_of([F.path("finish.py"), self.at("work", "ref.wav")] + ([self.at("work", "ref.mp4")] if beside else []),
			frames=self.stamps.read()["render-" + self.quality], beside=beside)
		step = "finish " + out
		if self.stamps.fresh(step, inputs, [out]):
			self.begin("finish", skipped=True)
		else:
			self.begin("finish")
			self.stamps.put(step, None)
			os.makedirs(os.path.dirname(out), exist_ok=True)
			self.run(FINISH, [sys.executable, F.path("finish.py"), "--out", out] + (["--preview"] if self.quality == "preview" else [])
				+ (["--side-by-side"] if beside else []))
			self.stamps.put(step, inputs)
		self.info["outputs"]["video"] = out
		return out

	def params(self):
		"""The job's params.json, with --set laid over it and remembered."""
		p = self.at("params.json")
		params = {} if self.args.defaults or not os.path.exists(p) else F.check_params(F.load_json(p), p)
		for group, values in parse_sets(self.args.set).items():
			params.setdefault(group, {}).update(values)
		if params:
			write_atomic(p, params)
		elif os.path.exists(p):
			os.remove(p)
		return params


def count_frames(folder):
	return sum(1 for n in os.listdir(folder) if n.endswith(".png")) if os.path.isdir(folder) else 0


def share(src, dst):
	"""The same file in a second job, without a second copy when the disk can do that."""
	if os.path.exists(dst):
		if os.path.exists(src) and os.path.samefile(src, dst):
			return
		os.remove(dst)
	if os.path.exists(src):
		try:
			os.link(src, dst)
		except OSError:
			shutil.copy2(src, dst)


def end_group(child):
	for sig in (signal.SIGTERM, signal.SIGKILL):
		try:
			os.killpg(child.pid, sig)
		except ProcessLookupError:
			pass
		try:
			child.wait(5)
			return
		except subprocess.TimeoutExpired:
			pass


class Parser(argparse.ArgumentParser):
	def error(self, message):  # argparse would exit with 2, which here means "needs presses"
		self.print_usage(sys.stderr)
		self.exit(BAD, "%s: %s\n" % (self.prog, message))


def parse_args(argv):
	p = Parser(prog="make.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	p.add_argument("--take", required=True, metavar="DIR", help="the take's folder (take.mp4 or .webm, and take.mid when it has MIDI)")
	p.add_argument("--job", metavar="DIR", help="the job folder (default jobs/<take name>)")
	p.add_argument("--prepared", metavar="DIR", help="keep the converted take here instead, to share it between jobs")
	p.add_argument("--events", metavar="FILE", help="the presses: [{\"button\": 9, \"down\": 4.0, \"up\": 6.0}, ...]")
	quality = p.add_mutually_exclusive_group()
	quality.add_argument("--preview", action="store_true", help="half size, 30 frames a second (the default)")
	quality.add_argument("--full", action="store_true", help="1920x1080, 60 frames a second")
	p.add_argument("--side-by-side", action="store_true", help="put the filmed take beside the animation")
	p.add_argument("--no-follow", action="store_true", help="move the foot at a fixed pace instead of measuring the real one")
	p.add_argument("--set", action="append", default=[], metavar="GROUP.NAME=VALUE", help="change a parameter, e.g. foot.travel_out=1.2 or style.footwear=sock")
	p.add_argument("--defaults", action="store_true", help="forget the parameters set in earlier runs of this job")
	p.add_argument("--out", metavar="FILE", help="where the video goes (default JOB/out/)")
	p.add_argument("--prepare-only", action="store_true", help="stop once the clicks and any MIDI presses are found")
	p.add_argument("--force", action="store_true", help="run every step again")
	return p.parse_args(argv)


def stopped(signum, frame):
	raise Stop(STOPPED, "Stopped.")


def main(argv=None):
	args = parse_args(argv)
	for sig in (signal.SIGTERM, signal.SIGINT):
		signal.signal(sig, stopped)
	# A service starts with a bare PATH; ffmpeg and Blender are usually Homebrew's.
	os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", os.defpath), "/opt/homebrew/bin", "/usr/local/bin"])
	if not os.path.isdir(args.take):
		print("no such take folder: %s" % args.take, file=sys.stderr)
		return BAD
	job = Job(args)
	lock = hold(job.at("work", "job.lock"))
	if not lock:
		print("Another make.py is working in %s." % job.folder, file=sys.stderr)
		return BUSY
	with lock:
		out = None
		try:
			job.note(params=job.params())
			if args.force:
				for stamps in {job.folder, job.prepared}:
					write_atomic(Stamps(stamps).path, {})
			job.prepare()
			try:
				job.events()
			except Stop as e:
				if e.code != NEEDS_EVENTS:
					raise
				if not args.prepare_only:
					job.needs_events(str(e))
					job.note(state="needs-events", error=str(e), ended=now())
					return NEEDS_EVENTS
				job.info["warnings"].append(str(e))
			if not args.prepare_only:
				job.follow()
				job.render()
				out = job.finish()
			job.note(state="done", ended=now())
		except (Stop, F.ConfigError) as e:
			job.note(state="failed", error=str(e), ended=now())
			print("%s: %s" % (job.info["step"], e), file=sys.stderr)
			return e.code if isinstance(e, Stop) else BAD
		except Exception as e:
			job.note(state="failed", error="%s: %s" % (type(e).__name__, e), ended=now())
			raise
	print(out or job.prepared)
	return 0


if __name__ == "__main__":
	sys.exit(main())
