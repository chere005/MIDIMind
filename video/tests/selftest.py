"""Fast checks that need no Blender and no hardware:  python tests/selftest.py"""

import copy
import os
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np

import footlib as F
import finish
import prep
import track_foot

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
controller = F.load_controller(F.path("config", "controllers", "placeholder.json"))
sample = F.load_json(F.path("config", "controllers", "placeholder.events.sample.json"))
failures = []
skipped = []


def check(name, ok, detail=""):
	print("%s  %s%s" % ("ok  " if ok else "FAIL", name, "  " + detail if detail and not ok else ""))
	if not ok:
		failures.append(name)


def quiet_time(verb, *name):
	"""begin or end quiet time (tools/quiet-time.sh). Returns why the time checks cannot be judged now, or an empty string."""
	if not os.path.exists("/bin/sh"):
		return ""
	script = os.path.join(os.path.dirname(F.path()), "tools", "quiet-time.sh")
	r = subprocess.run(["/bin/sh", script, verb, str(os.getpid()), *name], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=NO_WINDOW)
	sys.stderr.write(r.stderr)
	return r.stdout.strip() if r.returncode == 77 else ""


def check_time(name, ok, detail, busy):
	if not busy:
		return check(name, ok, detail)
	print("skip  %s  %s" % (name, busy))
	skipped.append(name)


def load(events):
	with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
		import json
		json.dump(events, f)
	try:
		return F.load_events(f.name, controller)
	finally:
		os.remove(f.name)


def rejects(events, needle):
	try:
		load(events)
	except F.ConfigError as e:
		return needle in str(e)
	return False


# Validation names the bad event.
check("unknown button is rejected", rejects([{"button": 9, "down": 1, "up": 2}], "event 1"))
check("up before down is rejected", rejects([{"button": 1, "down": 2, "up": 1.5}], "event 1"))
check("overlap is rejected", rejects([{"button": 1, "down": 1, "up": 2}, {"button": 2, "down": 1.5, "up": 3}], "overlaps"))

# Pressed frames sit on the event times, and the sole is on the switch for the whole hold.
events = load(sample)
keys, switches, end = F.schedule(controller, events)
frames = [k["f"] for k in keys]
check("key frames strictly increase", all(b > a for a, b in zip(frames, frames[1:])))
pressed = [k["f"] for k in keys if k["kind"] == "pressed"]
want = sorted(f for e in events for f in (F.frame_of(e["down"]), F.frame_of(e["up"])))
check("pressed keys are on down and up", pressed == want)

# Changing one time moves only that press and the moves next to it.
edited = copy.deepcopy(sample)
edited[4]["up"] += 0.2
keys2, _, _ = F.schedule(controller, load(edited))
strip = lambda ks, lo, hi: [(k["f"], k["kind"], k["c"]) for k in ks if not lo <= k["f"] <= hi]
lo, hi = F.frame_of(sample[3]["up"]), F.frame_of(sample[5]["down"])
check("an edit stays local", strip(keys, lo, hi) == strip(keys2, lo, hi) and keys != keys2)

# LED modes.
def leds(mode, evs):
	c = copy.deepcopy(controller)
	for b in c["buttons"]:
		b["mode"] = mode
	return F.led_keys(c, evs)

two = [{"button": 1, "down": 1, "up": 1.5}, {"button": 2, "down": 2, "up": 2.5}, {"button": 1, "down": 3, "up": 3.5}]
check("momentary: lit while held", leds("momentary", two)[1] == [(0, False), (60, True), (90, False), (180, True), (210, False)])
check("toggle: flips on each press", leds("toggle", two)[1] == [(0, False), (60, True), (180, False)])
check("radio: only the latest press", leds("radio", two)[1] == [(0, False), (60, True), (120, False), (180, True)] and leds("radio", two)[2] == [(0, False), (120, True), (180, False)])

# Close presses shorten the hover, never the press.
fast = load([{"button": 1, "down": 1.0, "up": 1.1}, {"button": 2, "down": 1.2, "up": 1.3}])
kf, _, _ = F.schedule(controller, fast)
check("close presses keep their times", [k["f"] for k in kf if k["kind"] == "pressed"] == [60, 66, 72, 78])

# Between presses the foot goes back to rest whenever there is room for the trip.
def rests_between(gap):
	evs = load([{"button": 1, "down": 1.0, "up": 1.2}, {"button": 2, "down": 1.2 + gap, "up": 1.4 + gap}])
	kg, _, _ = F.schedule(controller, evs)
	return any(k["kind"] == "rest" and F.frame_of(evs[0]["up"]) < k["f"] < F.frame_of(evs[1]["down"]) for k in kg)

check("foot rests in a long gap, not in a short one", rests_between(2.5) and not rests_between(0.8))

# The move from rest out to the hover takes `travel_out`.
def presses(first, gap):
	evs = load([{"button": 1, "down": first, "up": first + 0.2}, {"button": 2, "down": first + 0.2 + gap, "up": first + 0.4 + gap}])
	return F.schedule(controller, evs)[0], evs

travel_out = F.frame_of(F.DEFAULT_FOOT["travel_out"])
kg, evs = presses(1.0, 4.0)
before = [k for k in kg if k["f"] < F.frame_of(evs[1]["down"])]
last = max(n for n, k in enumerate(before) if k["kind"] == "rest")
way = before[last:last + 3]
check("the move out from rest takes travel_out", [k["kind"] for k in way] == ["rest", "arc", "hover"] and way[2]["f"] - way[0]["f"] == travel_out == 54, str([(k["f"], k["kind"]) for k in way]))
kg, evs = presses(1.0, 1.9)
frames = [k["f"] for k in kg]
check("a gap shorter than the full trip still rests", rests_between(1.9) and all(b > a for a, b in zip(frames, frames[1:])))
kg, evs = presses(3.0, 1.0)
want = F.frame_of(3.0) - F.frame_of(F.DEFAULT_FOOT["lead_hover"]) - travel_out
check("the foot starts out early for the first press", any(k["kind"] == "rest" and k["f"] == want for k in kg), str(want))

# Measured travel times move the trips, never the presses.
def strip_travel(evs):
	return [{k: v for k, v in e.items() if k in ("button", "down", "up")} for e in evs]

def has(ks, kind, t):
	return any(k["kind"] == kind and k["f"] == F.frame_of(t) for k in ks)

timed = load([
	{"button": 1, "down": 3.0, "up": 3.5, "approach": 1.2, "arrive": 2.0, "leave": 4.0, "home": 4.6},
	{"button": 3, "down": 7.0, "up": 7.5, "approach": 5.5, "arrive": 6.1, "leave": 7.9, "home": 8.8}])
plain = load(strip_travel(timed))
kt, swt, _ = F.schedule(controller, timed)
kp, swp, _ = F.schedule(controller, plain)
for i, e in enumerate(timed):
	before = [k for k in kt if (F.frame_of(timed[i - 1]["up"]) if i else -1) < k["f"] < F.frame_of(e["down"])]
	rests = [k["f"] for k in before if k["kind"] == "rest"]
	hovers = [k["f"] for k in before if k["kind"] == "hover" and k["f"] > rests[-1]]
	check("press %d: sets out at approach, hovers at arrive" % (i + 1), rests[-1] == F.frame_of(e["approach"]) and hovers[0] == F.frame_of(e["arrive"]), str((rests, hovers)))
	check("press %d: holds until leave, rests at home" % (i + 1), has(kt, "hover", e["leave"]) and has(kt, "rest", e["home"]))
	check("press %d: does not move before approach or after home" % (i + 1), not [k for k in kt if k["kind"] != "rest"
		and (F.frame_of(timed[i - 1]["home"]) if i else 0) <= k["f"] <= F.frame_of(e["approach"])])
check("last press: stays at rest from home on", kt[-1]["kind"] == "rest" and kt[-1]["f"] == F.frame_of(timed[-1]["home"]))
press_keys = lambda ks: [k for k in ks if k["kind"] in ("pressed", "contact", "released")]
check("travel times leave the presses alone", press_keys(kt) == press_keys(kp) and swt == swp and len(press_keys(kt)) == 8)

# Without them the schedule is what it was before they existed (frames from that version).
check("no travel times: the schedule is unchanged", [k["f"] for k in kp] == [0, 111, 142, 165, 178, 180, 210, 212, 222, 240, 264,
	351, 383, 405, 418, 420, 450, 452, 462, 479, 504], str([k["f"] for k in kp]))

# Times too tight for a trip are stretched to 8 frames; keys stay in order and no press is lost.
tight = load([
	{"button": 1, "down": 0.5, "up": 0.8, "approach": 0.45, "arrive": 0.5, "leave": 0.8, "home": 0.82},
	{"button": 3, "down": 1.7, "up": 2.0, "approach": 1.68, "arrive": 1.7, "leave": 2.0, "home": 2.02},
	{"button": 2, "down": 2.3, "up": 2.5, "approach": 2.1, "arrive": 2.2}])
kc, _, _ = F.schedule(controller, tight)
frames = [k["f"] for k in kc]
legs = [b["f"] - a["f"] for a, b in zip([k for k in kc if k["kind"] != "arc"], [k for k in kc if k["kind"] != "arc"][1:]) if {a["kind"], b["kind"]} == {"rest", "hover"}]
check("tight travel times are clamped", all(b > a for a, b in zip(frames, frames[1:])) and len(legs) >= 4 and min(legs) >= 8
	and press_keys(kc) == press_keys(F.schedule(controller, load(strip_travel(tight)))[0]), str((legs, frames)))

# Only one side measured: the other keeps its fixed length.
half = strip_travel(timed)
half[0].update(leave=4.0, home=4.6)
kh, _, _ = F.schedule(controller, load(half))
start = F.frame_of(7.0) - F.frame_of(F.DEFAULT_FOOT["lead_hover"]) - travel_out
check("a side that was not measured keeps its pace", has(kh, "hover", 4.0) and has(kh, "rest", 4.6) and any(k["kind"] == "rest" and k["f"] == start for k in kh))

good = {"button": 1, "down": 3.0, "up": 3.5, "approach": 1.0, "arrive": 2.0, "leave": 4.0, "home": 4.5}
for name, change, needle in (("arrive before approach", {"arrive": 0.9}, "arrive"), ("arrive after down", {"arrive": 3.1}, "after"),
		("leave before up", {"leave": 3.4}, "leave"), ("home before leave", {"home": 3.9}, "home"), ("a time that is not a number", {"home": "4.5"}, "not a number")):
	check("%s is rejected" % name, rejects([dict(good, **change)], needle) and rejects([dict(good, **change)], "event 1"))
check("approach without arrive is rejected", rejects([{"button": 1, "down": 3.0, "up": 3.5, "approach": 1.0}], "no \"arrive\""))
check("setting out before being back is rejected", rejects([good, {"button": 2, "down": 6.0, "up": 6.5, "approach": 4.4, "arrive": 5.0}], "event 2"))

# Measuring: made-up signals with known starts and stops. The leg creeps on while the toe is planted.
def signals(points, seconds):
	t = np.arange(int(seconds * 60)) / 60.0
	noise = np.random.default_rng(1)
	at = [p[0] for p in points]
	reach = np.interp(t, at, [p[1] for p in points]) + noise.normal(0, 0.02, len(t))
	toe = np.stack([np.interp(t, at, [p[c] for p in points]) for c in (2, 3)], axis=1) + noise.normal(0, 0.2, (len(t), 2))
	toe[reach < 1] = np.nan
	return reach, toe

two = [{"button": 1, "down": 3.0, "up": 3.5}, {"button": 2, "down": 7.0, "up": 7.5}]
truth = [{"approach": 1.2, "arrive": 2.0, "leave": 4.0, "home": 4.6}, {"approach": 5.5, "arrive": 6.1, "leave": 7.9, "home": 8.8}]
sig = [(0, 0, 100, 90), (1.2, 0, 100, 90), (2.0, 35, 80, 50), (3.0, 41, 80, 50), (4.0, 38, 80, 50), (4.6, 20, 95, 90), (5.5, 20, 95, 90),
	(6.1, 50, 65, 40), (7.9, 53, 65, 40), (8.8, 0, 100, 90), (10, 0, 100, 90)]
got = track_foot.find_times(*signals(sig, 10), two)
worst = max(abs(g.get(k, 9999) - F.frame_of(v)) for g, w in zip(got, truth) for k, v in w.items())
check("measured times are within 3 frames of the truth", worst <= 3, str(got))
direct = [(0, 0, 100, 90), (1.2, 0, 100, 90), (2.0, 35, 80, 50), (4.0, 35, 80, 50), (5.0, 50, 65, 40), (7.9, 50, 65, 40), (8.8, 0, 100, 90), (10, 0, 100, 90)]
got = track_foot.find_times(*signals(direct, 10), two)
check("going straight to the next button leaves the times out", sorted(got[0]) == ["approach", "arrive"] and sorted(got[1]) == ["home", "leave"], str(got))

# MIDI: a virtual board plays the sample, the logger records it, prep turns it back into events.
try:
	import mido
	import log_midi
	c = copy.deepcopy(controller)
	for b, cc in zip(c["buttons"], (28, 29, 30, 31)):
		b["midi"] = {"type": "cc", "number": cc, "channel": 1}
	short = [e for e in sample if e["up"] < 4.5]
	busy = quiet_time("begin", "MIDIMind logged times")
	out = mido.open_output("Fake board", virtual=True)
	time.sleep(0.3)
	base = os.path.join(tempfile.mkdtemp(), "take")
	names = [n for n in mido.get_input_names() if "Fake board" in n]
	t = threading.Thread(target=log_midi.record, args=(names, base, 5.0, True))
	t.start()
	time.sleep(0.2)
	start = time.perf_counter()
	plan = sorted([(e["down"], e["button"], 127) for e in short] + [(e["up"], e["button"], 0) for e in short])
	sent = []
	for when, bid, value in plan:
		time.sleep(max(0, when - (time.perf_counter() - start)))
		sent.append(time.perf_counter() - start)  # a sleep can run late: compare with when it really went out
		out.send(mido.Message("control_change", channel=0, control=27 + bid, value=value))
	t.join()
	quiet_time("end")
	actual = dict(zip([(w, b, v) for w, b, v in plan], sent))
	short = [{"button": e["button"], "down": actual[(e["down"], e["button"], 127)], "up": actual[(e["up"], e["button"], 0)]} for e in short]
	out.close()
	presses, unmapped, learned = prep.midi_presses(prep.midi_messages(base + ".mid"), c, 0.15)
	check("logger records every press", [p["button"] for p in presses] == [e["button"] for e in short], str(presses))
	shift = presses[0]["down"] - short[0]["down"]
	worst = max(max(abs(p["down"] - shift - e["down"]), abs(p["up"] - shift - e["up"])) for p, e in zip(presses, short))
	check_time("logged times are within 5 ms", worst < 0.005, "%.1f ms" % (worst * 1000), busy)
	presses2, _, learned = prep.midi_presses(prep.midi_messages(base + ".mid"), controller, 0.15)
	check("controls are learned in press order", learned is not None and [p["button"] for p in presses2] == [e["button"] for e in short])

	# Sync: clicks at the true times, MIDI on its own clock; the offset must come back.
	wav = os.path.join(tempfile.mkdtemp(), "clicks.wav")
	finish.synth_clicks(short, wav, 6.0)
	rate, x = prep.read_wav(wav)
	onsets = prep.find_onsets(rate, x)
	offset, matched = prep.best_offset(presses, onsets)
	err = max(abs(p["down"] + offset - e["down"]) for p, e in zip(presses, short))
	check_time("offset from clicks is within 5 ms at every press", matched == len(short) and err < 0.005, "%d matched, %.1f ms" % (matched, err * 1000), busy)
except ImportError as e:
	print("skip  MIDI checks (%s)" % e)
	skipped.append("MIDI checks")

print("\n%s" % ("all passed" if not failures and not skipped else "the rest passed, skipped: %s" % ", ".join(skipped) if not failures else "%d failed: %s" % (len(failures), ", ".join(failures))))
sys.exit(1 if failures else 0)
