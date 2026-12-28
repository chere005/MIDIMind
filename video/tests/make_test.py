"""Checks of make.py and the job folders. Needs ffmpeg, no Blender (a stand-in writes the frames):  python tests/make_test.py"""

import contextlib
import copy
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

VIDEO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, VIDEO)
import footlib as F
import finish
import make

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
failures = []
box = tempfile.mkdtemp(prefix="midimind-make-")
os.environ.pop("MIDIMIND_JOB", None)


def check(name, ok, detail=""):
	print("%s  %s%s" % ("ok  " if ok else "FAIL", name, "  " + str(detail) if detail and not ok else ""))
	if not ok:
		failures.append(name)


def refuses(params, needle):
	try:
		F.check_params(params)
	except F.ConfigError as e:
		return needle in str(e)
	return False


def run(*args):
	"""make.main in this process. Returns (exit code, stdout, stderr)."""
	out, err = io.StringIO(), io.StringIO()
	with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
		try:
			code = make.main(list(args))
		except SystemExit as e:
			code = e.code
	return code, out.getvalue(), err.getvalue()


def state(job):
	return F.load_json(os.path.join(job, "job.json"))


try:
	# ---- where things live
	plain = [F.path("work", "ref.mp4"), F.path("config", "events.json"), F.path("config", "style.json")]
	check("no job: everything is in video/", plain == [os.path.join(VIDEO, *p) for p in (("work", "ref.mp4"), ("config", "events.json"), ("config", "style.json"))])
	job = os.path.join(box, "paths")
	os.environ["MIDIMIND_JOB"] = job
	own = [("work", "ref.mp4"), ("work",), ("out", "demo.mp4"), ("config", "events.json"), ("config", "camera.json"), ("work/plate.png",), ("params.json",)]
	shared = [("config", "controller.json"), ("config", "style.json"), ("config", "controllers", "placeholder.json"), ("input",), ("workshop",), ("build.py",)]
	check("a job has its own work, out, events and camera", all(F.path(*p) == os.path.join(job, *p) for p in own))
	check("the board, the style and the scripts are shared", all(F.path(*p) == os.path.join(VIDEO, *p) for p in shared))

	# ---- parameters
	controller, style = F.load_controller(F.path("config", "controller.json")), F.load_json(F.path("config", "style.json"))
	before = copy.deepcopy((controller, style))
	c, s = F.with_params(controller, style, {"foot": {"travel_out": 1.2}, "style": {"footwear": "sock"}, "view": {"side": "audience"}})
	check("parameters go over the board's and the style's own", c["foot"] == {"pitch": 24, "travel_out": 1.2} and s["footwear"] == "sock"
		and s["sole"] == style["sole"] and c["view"]["side"] == "audience" and c["buttons"] == controller["buttons"])
	check("the originals are left alone", (controller, style) == before)
	check("no parameters change nothing", F.with_params(controller, style, {}) == before)
	for name, params, needle in (("an unknown group", {"feet": {}}, "feet"), ("an unknown name", {"foot": {"speed": 1}}, "foot.speed"),
			("a word for a number", {"foot": {"travel_out": "fast"}}, "number"), ("true for a number", {"foot": {"travel_out": True}}, "number"),
			("a negative time", {"foot": {"travel_out": -1}}, "negative"), ("not a number at all", {"foot": {"travel_out": float("nan")}}, "number"),
			("a bad colour", {"style": {"sock": "teal"}}, "colour"), ("unknown footwear", {"style": {"footwear": "boot"}}, "sneaker"),
			("unknown side", {"view": {"side": "top"}}, "player"), ("a list", [], "expected")):
		check("%s is refused" % name, refuses(params, needle))
	check("no params.json: no parameters", F.job_params() == {})
	F.save_json(F.path("params.json"), {"foot": {"lead_hover": 0.4}})
	check("params.json is read from the job", F.job_params() == {"foot": {"lead_hover": 0.4}})
	del os.environ["MIDIMIND_JOB"]
	check("--set reads numbers and words", make.parse_sets(["foot.travel_out=1.2", "style.sock=#112233", "style.footwear=sock"])
		== {"foot": {"travel_out": 1.2}, "style": {"sock": "#112233", "footwear": "sock"}})

	# ---- clicks: a press is often heard as two or three
	def pairs(*heard):
		clicks = [{"t": t, "rise_db": r} for t, r in heard]
		return [(clicks[a]["t"], clicks[b]["t"]) for a, b in make.pair_clicks(clicks)]

	check("clicks become press and release", pairs((0.85, 12), (1.0, 24), (2.0, 20), (4.0, 22), (4.1, 14), (6.0, 18), (8.0, 26), (9.0, 15))
		== [(1.0, 2.0), (4.0, 6.0), (8.0, 9.0)])
	check("a lone click is not paired across a long gap", pairs((1.0, 20), (6.0, 20), (6.5, 20)) == [(6.0, 6.5)] and pairs((1.0, 20)) == [] and pairs() == [])

	# ---- one render at a time
	listing = "41 /Applications/Blender.app/Contents/MacOS/Blender -b --python build.py -- --preview\n42 zsh -c pgrep -fl Blender.*build.py\n43 /opt/x/blender -b --python /a/build.py\n"
	check("a Blender render is seen, a shell that mentions one is not", make.blender_renders(listing) == [41, 43], make.blender_renders(listing))
	lock = os.path.join(box, "render.lock")
	child = subprocess.Popen([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import make, time; f = make.hold(%r); print('held', flush=True); time.sleep(60)" % (VIDEO, lock)],
		stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=NO_WINDOW)
	said = child.stdout.readline()
	check("a lock held by a living process is refused", said == "held\n" and make.hold(lock) is None, said if said == "held\n" else said + child.stdout.read())
	child.kill()
	child.wait()
	child.stdout.close()
	check("the dead owner's lock file is still there", open(lock).read().strip() == str(child.pid))
	f = make.hold(lock)
	check("a dead owner's lock is taken over", f is not None and open(lock).read().strip() == str(os.getpid()))
	f.close()

	# ---- make.py itself, on a made-up take
	r = subprocess.run([sys.executable, os.path.join(VIDEO, "make.py"), "--help"], stdin=subprocess.DEVNULL, capture_output=True, text=True, creationflags=NO_WINDOW)
	check("--help runs and names the exit codes", r.returncode == 0 and "Exit codes" in r.stdout and "--side-by-side" in r.stdout, r.stderr)
	check("a bad option is not mistaken for missing presses", run("--take", box, "--nonsense")[0] == make.BAD)
	check("no take in the folder", run("--take", box, "--job", os.path.join(box, "none"))[0] == make.BAD)

	take = os.path.join(box, "2026-01-01-120000")
	os.makedirs(take)
	true = [{"button": 9, "down": 0.5, "up": 1.0}, {"button": 3, "down": 2.0, "up": 3.5}]
	wav = os.path.join(box, "clicks.wav")
	finish.synth_clicks(true, wav, 4.0)
	F.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=4", "-i", wav,
		"-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", os.path.join(take, "take.mp4")])

	fake = os.path.join(box, "blender")
	with open(fake, "w") as f:
		f.write("""#!%s
import os, shutil, sys, time
sys.path.insert(0, %r)
import footlib as F
with open(os.path.join(%r, "renders.txt"), "a") as f:
	f.write("x")
if os.environ.get("FAKE_BLENDER") == "slow":
	time.sleep(60)
if os.environ.get("FAKE_BLENDER") == "broken":
	sys.exit("Error: no graphics")
problems = ["foot is 2.00 mm inside the body on frame 9"] if os.environ.get("FAKE_BLENDER") == "check" else []
F.save_json(F.path("work", "check.json"), {"problems": problems})
folder = F.path("work", "preview" if "--preview" in sys.argv else "frames")
os.makedirs(folder)
print("frame 1 of 60 (0 s)", flush=True)
for n in range(60):
	shutil.copy(%r, os.path.join(folder, "%%04d.png" %% n))
print("wrote 60 frames to " + folder)
sys.exit(1 if problems else 0)
""" % (sys.executable, VIDEO, box, os.path.join(box, "frame.png")))
	os.chmod(fake, 0o755)
	F.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:size=320x180", "-frames:v", "1", os.path.join(box, "frame.png")])
	os.environ.update(MIDIMIND_BLENDER=fake, MIDIMIND_JOBS=os.path.join(box, "jobs"))
	make.blender_renders = lambda listing=None: []  # a real render may be running on this computer
	make.cache_dir = lambda: os.path.join(box, "cache")

	def rendered():
		p = os.path.join(box, "renders.txt")
		return len(open(p).read()) if os.path.exists(p) else 0

	job = os.path.join(box, "jobs", os.path.basename(take))
	code, out, err = run("--take", take)
	check("no MIDI: stops with exit 2 and says what is needed", code == 2 and "no MIDI" in out and "press 1, down" in out and "candidates" in out and "--events" in out, (code, out, err))
	check("no MIDI: the job says so", state(job)["state"] == "needs-events" and "no MIDI" in state(job)["error"], state(job))
	found = F.load_json(os.path.join(job, "work", "proposed.json"))
	check("the proposal has the true presses and their pictures", len(found["pairs"]) == 2 and all(abs(p[k] - t[k]) < 0.05 for p, t in zip(found["pairs"], true) for k in ("down", "up"))
		and all(os.path.exists(os.path.join(job, "work", "candidates", c["sheet"])) for c in found["clicks"]), found)
	check("nothing was rendered", rendered() == 0)

	events = os.path.join(box, "given.json")
	F.save_json(events, [{"button": 99, "down": 1.0, "up": 1.5}])
	code, out, err = run("--take", take, "--events", events)
	check("a button that is not on the board is refused", code == make.BAD and "99" in err, (code, err))
	F.save_json(events, true)
	prepared = os.stat(os.path.join(job, "work", "ref.mp4")).st_mtime_ns
	code, out, err = run("--take", take, "--events", events, "--no-follow")
	video = out.strip().splitlines()[-1]
	check("the video is made and its path is the last line", code == 0 and video == os.path.join(job, "out", "preview.mp4") and os.path.getsize(video) > 0, (code, out, err))
	info = state(job)
	check("the job says done, with every frame counted", (info["state"], info["step"], info["frames_done"], info["frames_total"], info["outputs"]["video"]) == ("done", "finish", 60, 60, video)
		and info["started"] <= info["ended"], info)
	check("the take was not converted again", os.stat(os.path.join(job, "work", "ref.mp4")).st_mtime_ns == prepared)

	code, out, err = run("--take", take, "--no-follow")
	check("run again: nothing to do, the presses are remembered", code == 0 and rendered() == 1 and out.count("nothing changed, kept") == 4, (code, out, err))
	code, out, err = run("--take", take, "--no-follow", "--set", "foot.travel_out=1.2")
	check("a parameter renders again and converts nothing", code == 0 and rendered() == 2 and state(job)["params"] == {"foot": {"travel_out": 1.2}}
		and os.stat(os.path.join(job, "work", "ref.mp4")).st_mtime_ns == prepared, (code, out, err))
	code, out, err = run("--take", take, "--no-follow", "--side-by-side", "--out", os.path.join(box, "elsewhere", "beside.mp4"))
	check("a layout needs no new render, and --out is honoured", code == 0 and rendered() == 2 and out.strip().endswith("beside.mp4") and os.path.exists(os.path.join(box, "elsewhere", "beside.mp4")), (code, out, err))
	check("an unknown parameter is refused", run("--take", take, "--set", "foot.speed=3")[0] == make.BAD and rendered() == 2)
	check("--defaults forgets the parameters", run("--take", take, "--no-follow", "--defaults")[0] == 0 and state(job)["params"] == {} and rendered() == 3)
	check("--force runs it all", run("--take", take, "--no-follow", "--force")[0] == 0 and rendered() == 4 and os.stat(os.path.join(job, "work", "ref.mp4")).st_mtime_ns != prepared)

	second = os.path.join(box, "second")
	code, out, err = run("--take", take, "--job", second, "--prepared", job, "--events", events, "--no-follow")
	check("a second job shares the converted take", code == 0 and os.path.samefile(os.path.join(second, "work", "ref.mp4"), os.path.join(job, "work", "ref.mp4")) and out.startswith("prepare: nothing changed"), (code, out, err))

	os.environ["FAKE_BLENDER"] = "check"
	code, out, err = run("--take", take, "--no-follow", "--set", "foot.hover_height=1")
	check("a failed check is a warning, not a lost render", code == 0 and "2.00 mm inside" in state(job)["warnings"][0], (code, out, err))
	os.environ["FAKE_BLENDER"] = "broken"
	code, out, err = run("--take", take, "--no-follow", "--set", "foot.hover_height=2")
	check("a render that fails says why", code == make.RENDER and state(job)["state"] == "failed" and "no graphics" in state(job)["error"], (code, state(job)))
	del os.environ["FAKE_BLENDER"]
	with make.hold(os.path.join(box, "cache", "render.lock")):
		code, out, err = run("--take", take, "--no-follow", "--set", "foot.hover_height=3")
		check("busy: exit 3 in plain words", code == make.BUSY and "Another render is running" in state(job)["error"], (code, err))
	make.blender_renders = lambda listing=None: [77]
	check("busy: another Blender counts too", run("--take", take, "--no-follow", "--set", "foot.hover_height=3")[0] == make.BUSY)
	make.blender_renders = lambda listing=None: []
	with make.hold(os.path.join(job, "work", "job.lock")):
		check("a job folder is used by one run at a time", run("--take", take)[0] == make.BUSY)

	os.environ["FAKE_BLENDER"] = "slow"
	count = rendered()
	child = subprocess.Popen([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import make; make.blender_renders = lambda l=None: []; make.cache_dir = lambda: %r; sys.exit(make.main(sys.argv[1:]))"
		% (VIDEO, os.path.join(box, "cache")), "--take", take, "--no-follow", "--set", "foot.hover_height=4"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
	for _ in range(100):
		if rendered() > count:
			break
		time.sleep(0.1)
	child.send_signal(signal.SIGTERM)
	code = child.wait(15)
	left = subprocess.run(["pgrep", "-f", fake], stdin=subprocess.DEVNULL, capture_output=True, text=True, creationflags=NO_WINDOW).stdout.split()
	check("stopping ends the renderer too", code == make.STOPPED and state(job)["error"] == "Stopped." and not left, (code, state(job), left))
	del os.environ["FAKE_BLENDER"]

	# MIDI in the take is used by itself, and a take with no sound still works.
	import mido
	silent = os.path.join(box, "2026-01-01-130000")
	os.makedirs(silent)
	F.run(["ffmpeg", "-y", "-loglevel", "error", "-i", os.path.join(take, "take.mp4"), "-an", "-c:v", "copy", os.path.join(silent, "take.mp4")])
	track, last = mido.MidiTrack(), 0
	for when, cc, value in ((500, 28, 127), (1000, 28, 0), (2000, 22, 127), (3500, 22, 0)):
		track.append(mido.Message("control_change", channel=0, control=cc, value=value, time=when - last))
		last = when
	mid = mido.MidiFile(ticks_per_beat=500)
	mid.tracks.append(track)
	mid.save(os.path.join(silent, "take.mid"))
	F.save_json(os.path.join(silent, "take.json"), {})
	code, out, err = run("--take", silent, "--no-follow")
	got = F.load_json(os.path.join(box, "jobs", os.path.basename(silent), "work", "presses.json")) if code == 0 else None
	check("MIDI gives the presses, on the video's clock when there is no sound", got == true, (code, got, err))
	track.insert(1, mido.Message("control_change", channel=0, control=22, value=127, time=100))
	mid.save(os.path.join(silent, "take.mid"))
	code, out, err = run("--take", silent, "--no-follow")
	check("MIDI that one foot cannot play asks for the presses", code == 2 and "MIDI could not be used" in out, (code, out, err))
finally:
	shutil.rmtree(box, ignore_errors=True)

print("\n%s" % ("all passed" if not failures else "%d failed: %s" % (len(failures), ", ".join(failures))))
sys.exit(1 if failures else 0)
