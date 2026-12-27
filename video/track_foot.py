"""Measure when the real foot travels in the take, and write it into the events.

	python track_foot.py [--events PATH] [--video PATH] [--dry-run]

For each press, four times in seconds from the start of the video:
	approach  the leg starts moving forward toward the button
	arrive    the toes have stopped over the button
	leave     the toes start pulling back after the release
	home      the leg is back and has stopped
They go into the events file next to "down" and "up", which are never changed. When the
foot goes straight from one button to the next, the times in between are left out.

Two signals are read from the video:
	reach  the square root of the part of the picture the leg covers (a length, so it grows
	       evenly as the leg comes in). It gives approach and home, when the foot itself
	       is out of the picture.
	toe    where the toes are. It gives arrive and leave: the thigh keeps drifting while
	       the foot is planted, so the covered part alone would be wrong for those.

Also writes work/foot-times.json (the signals and the times) and work/foot-times.jpg (the
real frames at the picked times, brightened, one row per press).
The take must start with no leg in the picture.
"""

import argparse
import os
import subprocess
import sys

import numpy as np

import footlib as F

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
W, H = 160, 90            # analysis size: enough to see toes, small enough to hold a whole take
PLATE_SECONDS = 0.5       # the empty picture is the median of this much of the start
QUIET = (0.40, 0.40)      # far left corner (part of width, height), taken as never covered by the leg: used to undo auto-exposure
MASK_LEVEL = 8.0          # grey levels away from the empty picture that count as leg, well above the noise
SPECK = 12                # pixels: smaller patches are not leg
TOE_STRIP = 14            # columns from the leg's left edge that are searched for the toes
SMOOTH = 5                # frames of median, then mean: removes flicker, keeps a start within 2 frames
SPEED_SPAN = 2            # frames each side for speeds, so that a repeated frame does not read as a stop
RETURNED = 0.7            # between two presses the leg must drop below this part of the lower press's reach to count as gone back
LEVEL = 0.25              # a trip is found where the reach is this far from rest to press, then followed to its end
REACH_STILL = 0.10        # the leg is still below this part of the trip's top speed ...
REACH_STILL_MIN = 0.8     # ... or below this speed (percent of the picture's side per second)
TOE_NEAR = 8.0            # pixels from its place on the button from which the toe is on its way
TOE_STILL = 14.0          # pixels per second: slower than this the toe has stopped

NAMES = ("approach", "arrive", "leave", "home")


# ---------------------------------------------------------------- the analysis (no video needed)

def smooth(x):
	"""Median then mean over SMOOTH frames, along time."""
	x = np.asarray(x, dtype=float)
	k = SMOOTH // 2
	for f in (np.median, np.mean):
		pad = np.concatenate([np.repeat(x[:1], k, axis=0), x, np.repeat(x[-1:], k, axis=0)])
		x = f(np.stack([pad[i:len(pad) - 2 * k + i] for i in range(2 * k + 1)]), axis=0)
	return x


def speed(x, fps):
	"""Speed per second of a signal, or of a point when it has two columns."""
	n = len(x)
	i = np.arange(n)
	a, b = np.maximum(0, i - SPEED_SPAN), np.minimum(n - 1, i + SPEED_SPAN)
	d = x[b] - x[a]
	d = np.abs(d) if d.ndim == 1 else np.hypot(d[:, 0], d[:, 1])
	return d * fps / np.maximum(1, b - a)


def walk(i, step, stop, moving):
	"""From frame i, go in steps while the thing is moving; stop at the frame `stop`."""
	while i != stop and moving[i]:
		i += step
	return i


def find_times(reach, toe, events, fps=F.FPS):
	"""The four times of each press, in frames: a list of dicts with the keys that were found.

	reach: one number per frame; toe: (x, y) per frame, NaN where there is no leg.
	"""
	n = len(reach)
	reach = smooth(reach)
	toe = np.asarray(toe, dtype=float)
	known = np.isfinite(toe[:, 0])
	toe = smooth(np.where(known[:, None], toe, 0.0))
	vr, vt = speed(reach, fps), speed(toe, fps)
	down = [min(n - 1, F.frame_of(e["down"], fps)) for e in events]
	up = [min(n - 1, F.frame_of(e["up"], fps)) for e in events]
	times = [{} for _ in events]

	def off_place(at):
		return np.hypot(*(toe - toe[at]).T) > TOE_NEAR

	def came(i, rest):
		"""approach and arrive of press i; `rest` is a frame at which the leg is back."""
		if not known[down[i]]:
			return
		off = np.nonzero(off_place(down[i])[rest:down[i]])[0]
		if not len(off):
			return
		arrive = walk(rest + int(off[-1]), 1, down[i], vt > TOE_STILL)
		level = reach[rest] + LEVEL * (reach[arrive] - reach[rest])
		low = np.nonzero(reach[rest:arrive] <= level)[0]
		if not len(low):
			return
		still = max(REACH_STILL_MIN, REACH_STILL * vr[rest:arrive + 1].max())
		approach = walk(rest + int(low[-1]), -1, rest, vr > still)
		if approach < arrive:
			times[i].update(approach=approach, arrive=arrive)

	def went(i, rest):
		"""leave and home of press i; `rest` is a frame at which the leg is back again."""
		if not known[up[i]]:
			return
		off = np.nonzero(off_place(up[i])[up[i]:rest])[0]
		if not len(off):
			return
		leave = walk(up[i] + int(off[0]), -1, up[i], vt > TOE_STILL)
		level = reach[rest] + LEVEL * (reach[leave] - reach[rest])
		low = np.nonzero(reach[leave:rest + 1] <= level)[0]
		if not len(low):
			return
		still = max(REACH_STILL_MIN, REACH_STILL * vr[leave:rest + 1].max())
		home = walk(leave + int(low[0]), 1, rest, vr > still)
		if leave < home:
			times[i].update(leave=leave, home=home)

	if events:
		first = int(np.argmin(reach[:down[0] + 1]))
		if reach[first] < RETURNED * reach[down[0]]:
			came(0, first)
	for i in range(len(events) - 1):
		rest = up[i] + int(np.argmin(reach[up[i]:down[i + 1] + 1]))
		if reach[rest] < RETURNED * min(reach[up[i]], reach[down[i + 1]]):
			went(i, rest)
			came(i + 1, rest)
	if events:
		last = up[-1] + int(np.argmin(reach[up[-1]:]))
		if reach[last] < RETURNED * reach[up[-1]]:
			went(len(events) - 1, last)
	return times


# ---------------------------------------------------------------- the video

def read_gray(video):
	raw = subprocess.run(["ffmpeg", "-v", "error", "-i", video, "-an", "-vf",
		"fps=%d,scale=%d:%d:flags=area,format=gray" % (F.FPS, W, H), "-f", "rawvideo", "-"], check=True, capture_output=True, creationflags=NO_WINDOW).stdout
	frames = np.frombuffer(raw, np.uint8).reshape(-1, H, W)
	if len(frames) < F.FPS:
		sys.exit("%s is shorter than a second" % video)
	return frames


def measure(frames):
	"""(reach, toe) for every frame."""
	import cv2
	plate = np.median(frames[:int(PLATE_SECONDS * F.FPS)], axis=0).astype(np.float32)
	quiet = (slice(0, int(H * QUIET[1])), slice(0, int(W * QUIET[0])))
	base = plate[quiet]
	# One pixel of slack all round: a press can nudge the board, and its bright lettering would then count as leg.
	square = np.ones((3, 3), np.uint8)
	high, low = cv2.dilate(plate, square), cv2.erode(plate, square)
	reach, toe = np.zeros(len(frames)), np.full((len(frames), 2), np.nan)
	for i, f in enumerate(frames):
		f = f.astype(np.float32)
		gain = float((f[quiet] * base).sum() / (base * base).sum())
		f = f / max(gain, 1e-3)
		mask = np.maximum(f - high, low - f) > MASK_LEVEL
		_, parts, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
		leg = mask & (stats[parts, cv2.CC_STAT_AREA] >= SPECK)
		reach[i] = 100.0 * np.sqrt(leg.mean())
		cols = np.nonzero(leg.sum(axis=0) >= 2)[0]
		if len(cols):
			strip = leg[:, cols[0]:cols[0] + TOE_STRIP]
			top = int(np.nonzero(strip.any(axis=1))[0][0])
			toe[i] = cols[0] + np.nonzero(strip[top:top + 3].any(axis=0))[0].mean(), top
	return reach, toe


def review_picture(video, events, times, out):
	"""One row per press: the real frames at the picked times."""
	import cv2
	tw, th = 320, 180
	brighter = (np.clip(np.sqrt(np.arange(256) / 255.0) * 1.15, 0, 1) * 255).astype(np.uint8)
	cap = cv2.VideoCapture(video)
	total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
	around = int(round(0.15 * F.FPS))
	rows = []
	for e, t in zip(events, times):
		down, up = F.frame_of(e["down"]), F.frame_of(e["up"])
		row = []
		for name, key, off in (("approach -0.15", "approach", -around), ("approach", "approach", 0), ("approach +0.15", "approach", around),
				("arrive", "arrive", 0), ("down", None, down), ("up", None, up),
				("leave", "leave", 0), ("leave +0.15", "leave", around), ("home", "home", 0)):
			tile = np.zeros((th, tw, 3), np.uint8)
			if key and key not in t:
				label = "%s: none" % name
			else:
				f = min(max(0, (t[key] if key else 0) + off), total - 1)
				cap.set(cv2.CAP_PROP_POS_FRAMES, f)
				ok, img = cap.read()
				if ok:
					tile = cv2.LUT(cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA), brighter)
				label = "%s  %.3f" % (name, f / float(F.FPS))
			cv2.putText(tile, label, (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 4)
			cv2.putText(tile, label, (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 1, cv2.LINE_AA)
			row.append(tile)
		cv2.putText(row[0], "button %s" % e["button"], (6, th - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 1, cv2.LINE_AA)
		rows.append(np.hstack(row))
	cap.release()
	cv2.imwrite(out, np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 88])


def main():
	p = argparse.ArgumentParser()
	p.add_argument("--events", default=F.path("config", "events.json"))
	p.add_argument("--video", default=F.path("work", "ref.mp4"))
	p.add_argument("--controller", default=F.path("config", "controller.json"))
	p.add_argument("--dry-run", action="store_true", help="print the times, leave the events file alone")
	args = p.parse_args()
	if not os.path.exists(args.video):
		sys.exit("%s not found: run prep.py first" % args.video)
	controller = F.load_controller(args.controller)
	events = F.load_json(args.events)
	if isinstance(events, list):
		events = [{k: v for k, v in e.items() if k not in NAMES} for e in events]  # measured afresh every time
	events = F.check_events(args.events, events, controller)
	if not events:
		sys.exit("%s has no presses" % args.events)

	reach, toe = measure(read_gray(args.video))
	times = find_times(reach, toe, events)
	for i, (e, t) in enumerate(zip(events, times)):
		for name in NAMES:
			if name in t:
				e[name] = round(t[name] / float(F.FPS), 4)
		# A click can fall between two frames: never let rounding put the foot on the wrong side of it.
		if "arrive" in e:
			e["arrive"] = min(e["arrive"], e["down"])
		if "leave" in e:
			e["leave"] = max(e["leave"], e["up"])
		print("press %d, button %s: %s" % (i + 1, e["button"], "  ".join(
			"%s %s" % (k, "%.3f" % e[k] if k in e else "-") for k in ("approach", "arrive", "down", "up", "leave", "home"))))
	F.check_events(args.events, events, controller)

	F.save_json(F.path("work", "foot-times.json"), {
		"video": os.path.relpath(args.video, F.ROOT), "fps": F.FPS, "events": events,
		"reach": [round(float(v), 2) for v in reach],
		"toe": [None if np.isnan(x) else [round(float(x), 1), int(y)] for x, y in toe],
	})
	review_picture(args.video, events, times, F.path("work", "foot-times.jpg"))
	print("signals -> work/foot-times.json, frames to look at -> work/foot-times.jpg")
	if args.dry_run:
		print("dry run: %s not changed" % args.events)
	else:
		F.save_json(args.events, events)
		print("times -> %s" % args.events)


if __name__ == "__main__":
	try:
		main()
	except F.ConfigError as e:
		sys.exit(str(e))
