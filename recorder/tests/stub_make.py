"""Stands in for video/make.py in the tests: same options and job.json, no ffmpeg and no Blender.

STUB_SECONDS is how long a render takes, STUB_CALLS a file to note every call in. A take folder with a file named take.mid "has MIDI".
A hover height of 66 fails, of 67 is told that another render is running.
"""
import argparse
import json
import os
import signal
import sys
import time

p = argparse.ArgumentParser()
for name in ("--take", "--job", "--prepared", "--events", "--out"):
	p.add_argument(name)
for name in ("--preview", "--full", "--side-by-side", "--no-follow", "--prepare-only"):
	p.add_argument(name, action="store_true")
p.add_argument("--set", action="append", default=[])
args = p.parse_args()
info = {"state": "running", "step": "prepare", "frames_done": 0, "frames_total": 0, "warnings": [], "error": None}


def write(path, value):
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path + ".part", "w") as f:
		json.dump(value, f)
	os.replace(path + ".part", path)


def note(**changes):
	info.update(changes)
	write(os.path.join(args.job, "job.json"), info)


def leave(code, text):
	note(state="failed", error=text)
	sys.exit(code)


signal.signal(signal.SIGTERM, lambda *a: leave(9, "Stopped."))
if "STUB_CALLS" in os.environ:
	with open(os.environ["STUB_CALLS"], "a") as f:
		f.write(json.dumps(sys.argv[1:]) + "\n")
assert any(n.startswith("take.") for n in os.listdir(args.take))
note()
work = os.path.join(args.prepared or args.job, "work")
if not os.path.exists(os.path.join(work, "proposed.json")):
	# Three made-up presses, two of them with a second click close by, and pictures for them when the test has drawn some.
	heard = [0.85, 1.0, 2.0, 4.0, 4.1, 6.0, 8.0, 9.0]
	sheets = os.environ.get("STUB_SHEETS")
	os.makedirs(os.path.join(work, "candidates"), exist_ok=True)
	clicks = []
	for n, t in enumerate(heard):
		name = "click_%03d_%.3fs.jpg" % (n + 1, t)
		data = open(os.path.join(sheets, name), "rb").read() if sheets else b"\xff\xd8 not really a picture"
		with open(os.path.join(work, "candidates", name), "wb") as f:
			f.write(data)
		clicks.append({"t": t, "sheet": name})
	write(os.path.join(work, "proposed.json"), {"clicks": clicks, "pairs": [{"down": a, "up": b} for a, b in ((1.0, 2.0), (4.0, 6.0), (8.0, 9.0))]})
if args.prepare_only:
	if os.path.exists(os.path.join(args.take, "take.mid")):
		write(os.path.join(work, "presses.json"), [{"button": 9, "down": 0.5, "up": 1.5}])
	note(state="done")
	sys.exit(0)
with open(args.events) as f:
	assert json.load(f)
if "foot.hover_height=66" in args.set:
	note(step="render")
	leave(7, "no graphics")
if "foot.hover_height=67" in args.set:
	note(step="render")
	leave(3, "Another render is running on this computer. Try again when it is done.")
for n in range(21):
	note(step="render", frames_done=n * 20, frames_total=400)
	time.sleep(float(os.environ.get("STUB_SECONDS", "0.4")) / 20)
note(step="finish")
os.makedirs(os.path.dirname(args.out), exist_ok=True)
with open(args.out, "wb") as f:
	video = os.environ.get("STUB_VIDEO")
	f.write(open(video, "rb").read() if video else b"video made with " + json.dumps(args.set).encode())
note(state="done")
