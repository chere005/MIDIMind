"""Prepare a take: constant-rate reference video, audio, click candidates, MIDI events.

	python prep.py [--input DIR] [--offset SECONDS] [--no-video] [--no-midi | --midi-only]

Reads from input/ (all optional):
	take.mov|mp4|m4v|mkv|webm  the take (phone video or an OBS recording) -> work/ref.mp4 (60 fps), work/ref.wav, work/plate.png
	audio.wav|m4a|mp3  audio only, when there is no video -> work/ref.wav
	plate.*            the same angle with no foot     -> work/plate.png
	take.mid           from log_midi.py or a DAW       -> config/events.json, work/midi-report.json

Audio onsets only ever become candidates (work/clicks.json and contact sheets in
work/candidates/): they do not say which button it was, and a release can click too.
Only MIDI, or a reviewed list, goes into config/events.json.
"""

import argparse
import glob
import json
import math
import os
import shutil
import subprocess
import sys
import wave

import numpy as np

import footlib as F

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started


def run(cmd):
	print(" ".join(cmd))
	subprocess.run(cmd, check=True, creationflags=NO_WINDOW)


def first(folder, stem, exts):
	for ext in exts:
		for p in glob.glob(os.path.join(folder, stem + "." + ext)) + glob.glob(os.path.join(folder, stem + "." + ext.upper())):
			return p
	return None


def probe(p):
	out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json", p],
		check=True, capture_output=True, text=True, creationflags=NO_WINDOW).stdout
	s = json.loads(out)["streams"][0]
	rotation = 0
	for side in s.get("side_data_list", []):
		if "rotation" in side:
			rotation = int(side["rotation"])
	w, h = s["width"], s["height"]
	if abs(rotation) in (90, 270):
		w, h = h, w
	return {"width": w, "height": h, "r_frame_rate": s.get("r_frame_rate"), "avg_frame_rate": s.get("avg_frame_rate"),
		"transfer": s.get("color_transfer", ""), "portrait": h > w}


def has_sound(p):
	return bool(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index", "-of", "csv=p=0", p],
		check=True, capture_output=True, text=True, creationflags=NO_WINDOW).stdout.strip())


def has_filter(name):
	out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, creationflags=NO_WINDOW).stdout
	return any(line.split()[1:2] == [name] for line in out.splitlines() if len(line.split()) > 2)


def convert_video(src):
	info = probe(src)
	print("source: %dx%d, %s fps nominal, %s fps average%s" % (info["width"], info["height"], info["r_frame_rate"],
		info["avg_frame_rate"], ", HDR (%s)" % info["transfer"] if info["transfer"] in ("smpte2084", "arib-std-b67") else ""))
	scale = "scale=1080:-2" if info["portrait"] else "scale=-2:1080"
	chain = ["fps=60"]
	if info["transfer"] in ("smpte2084", "arib-std-b67"):
		if has_filter("zscale"):
			chain += ["zscale=t=linear:npl=100", "format=gbrpf32le", "zscale=p=bt709", "tonemap=hable:desat=0",
				"zscale=t=bt709:m=bt709:r=tv"]
		else:
			print("WARNING: HDR source and this ffmpeg has no zscale filter: the reference will look washed out "
				"(timing and camera matching are not affected)")
	chain += [scale, "format=yuv420p"]
	run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vf", ",".join(chain), "-c:v", "libx264", "-crf", "16", "-g", "1",
		"-pix_fmt", "yuv420p", "-c:a", "aac", F.path("work", "ref.mp4")])
	return info


def convert_audio(src):
	run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vn", "-ac", "1", "-ar", "48000", F.path("work", "ref.wav")])


def read_wav(p):
	with wave.open(p, "rb") as w:
		rate = w.getframerate()
		data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
		if w.getnchannels() > 1:
			data = data.reshape(-1, w.getnchannels()).mean(axis=1)
	return rate, data


def find_onsets(rate, x, min_gap=0.06):
	"""Sharp rises in level. Returns [(seconds, strength in dB above the level just before)]."""
	x = np.diff(x, prepend=x[:1])  # favour clicks over hum
	hop = rate // 1000
	win = hop * 4
	n = (len(x) - win) // hop
	if n <= 0:
		return []
	sq = np.concatenate([[0.0], np.cumsum(x * x)])
	idx = np.arange(n) * hop
	level = 10 * np.log10((sq[idx + win] - sq[idx]) / win + 1e-12)
	floor = np.full(n, level[0])
	back = 40  # ms
	for i in range(1, n):
		floor[i] = np.median(level[max(0, i - back):i])
	rise = level - floor
	loud = level > level.max() - 45
	out = []
	i = 0
	while i < n:
		if rise[i] > 12 and loud[i]:
			j = min(n, i + 15)
			peak = i + int(np.argmax(rise[i:j]))
			out.append((i * hop / float(rate), float(rise[peak])))
			i += int(min_gap * 1000)
		else:
			i += 1
	return out


def contact_sheets(onsets, folder):
	import cv2
	ref = F.path("work", "ref.mp4")
	if not os.path.exists(ref):
		return
	shutil.rmtree(folder, ignore_errors=True)
	os.makedirs(folder)
	cap = cv2.VideoCapture(ref)
	total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
	for n, (t, _) in enumerate(onsets):
		f0 = int(round(t * 60))
		tiles = []
		for off in range(-6, 18, 2):
			f = min(max(0, f0 + off), total - 1)
			cap.set(cv2.CAP_PROP_POS_FRAMES, f)
			ok, img = cap.read()
			if not ok:
				continue
			scale = 480.0 / img.shape[1]
			img = cv2.resize(img, (480, int(round(img.shape[0] * scale))))
			label = "f%d  %+d" % (f, off)
			cv2.putText(img, label, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 4)
			cv2.putText(img, label, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
			tiles.append(img)
		if not tiles:
			continue
		while len(tiles) % 4:
			tiles.append(np.zeros_like(tiles[0]))
		rows = [np.hstack(tiles[i:i + 4]) for i in range(0, len(tiles), 4)]
		cv2.imwrite(os.path.join(folder, "click_%03d_%.3fs.jpg" % (n + 1, t)), np.vstack(rows))
	cap.release()


# ---------------------------------------------------------------- MIDI

def midi_messages(p):
	"""[(seconds, kind, channel 1-16, number, value)] with kind in cc, note, pc."""
	import mido
	out = []
	t = 0.0
	for msg in mido.MidiFile(p):
		t += msg.time
		if msg.type == "control_change":
			out.append((t, "cc", msg.channel + 1, msg.control, msg.value))
		elif msg.type == "note_on":
			out.append((t, "note", msg.channel + 1, msg.note, msg.velocity))
		elif msg.type == "note_off":
			out.append((t, "note", msg.channel + 1, msg.note, 0))
		elif msg.type == "program_change":
			out.append((t, "pc", msg.channel + 1, msg.program, 127))
	return out


def midi_presses(messages, controller, hold_for_press_only):
	"""Match messages to buttons. Returns (presses, unmapped, learned map or None).

	A button's "midi" is {"type": "cc"|"note"|"pc", "number": N, "channel": 1-16 (optional)}.
	With no "midi" on any button, the controls are learned from the take: the first new
	control goes to the first button in controller.json, the next to the second, and so on.
	"""
	buttons = controller["buttons"]
	learned = None
	if not any("midi" in b for b in buttons):
		learned = {}
		order = []
		for _, kind, ch, num, value in messages:
			key = (kind, ch, num)
			if key not in order and (kind == "pc" or value >= 64 or (kind == "note" and value > 0)):
				order.append(key)
		for b, key in zip(buttons, order):
			learned[b["id"]] = {"type": key[0], "channel": key[1], "number": key[2]}
	lookup = {}
	for b in buttons:
		m = b.get("midi") or (learned or {}).get(b["id"])
		if m:
			lookup[(m["type"], m.get("channel"), m["number"])] = b["id"]

	def button_for(kind, ch, num):
		return lookup.get((kind, ch, num), lookup.get((kind, None, num)))

	presses, held, unmapped = [], {}, {}
	for t, kind, ch, num, value in messages:
		bid = button_for(kind, ch, num)
		if bid is None:
			unmapped[(kind, ch, num)] = unmapped.get((kind, ch, num), 0) + 1
			continue
		if kind == "pc":
			presses.append({"button": bid, "down": t, "up": t + hold_for_press_only, "up_estimated": True})
			continue
		down = value >= 64 if kind == "cc" else value > 0
		if down and bid not in held:
			held[bid] = t
		elif not down and bid in held:
			presses.append({"button": bid, "down": held.pop(bid), "up": t})
	for bid, t in held.items():
		presses.append({"button": bid, "down": t, "up": t + hold_for_press_only, "up_estimated": True})
	presses.sort(key=lambda e: e["down"])
	return presses, unmapped, learned


def best_offset(presses, onsets, window=0.03):
	"""The one shift that puts the most presses on an audio onset. Returns (offset, matched)."""
	downs = np.array([e["down"] for e in presses])
	times = np.array([t for t, _ in onsets])
	best = (None, -1, 0.0)
	for t in times[:40]:
		for d in downs[:12]:
			off = t - d
			gaps = np.abs((downs + off)[:, None] - times[None, :]).min(axis=1)
			score = int((gaps < window).sum())
			spread = float(gaps[gaps < window].sum())
			if score > best[1] or (score == best[1] and spread < best[2]):
				best = (off, score, spread)
	off = best[0]
	gaps = (downs + off)[:, None] - times[None, :]
	nearest = gaps[np.arange(len(downs)), np.abs(gaps).argmin(axis=1)]
	good = np.abs(nearest) < window
	if good.any():
		off -= float(np.median(nearest[good]))
	return off, int(good.sum())


def main():
	p = argparse.ArgumentParser()
	p.add_argument("--input", default=F.path("input"))
	p.add_argument("--controller", default=F.path("config", "controller.json"))
	p.add_argument("--offset", type=float, help="seconds to add to MIDI times, instead of finding it from the clicks")
	p.add_argument("--no-video", action="store_true", help="skip the video conversion (already done)")
	p.add_argument("--no-midi", action="store_true", help="stop after the video and the clicks")
	p.add_argument("--midi-only", action="store_true", help="only the MIDI: the video and the clicks are already done")
	args = p.parse_args()
	os.makedirs(F.path("work"), exist_ok=True)
	controller = F.load_controller(args.controller)

	if args.midi_only:
		clicks = F.path("work", "clicks.json")
		onsets = [(c["t"], c["rise_db"]) for c in F.load_json(clicks)] if os.path.exists(clicks) else []
	else:
		onsets = prepare_take(args)
	if not args.no_midi:
		write_events(args, controller, onsets)


def prepare_take(args):
	"""The video, the sound and the click candidates. Returns the onsets."""
	take = first(args.input, "take", ["mov", "mp4", "m4v", "mkv", "webm"])
	audio_only = first(args.input, "audio", ["wav", "m4a", "mp3", "aif", "aiff", "flac"])
	if take and not args.no_video:
		convert_video(take)
		if has_sound(take):
			convert_audio(take)
		else:
			print("the take has no sound: no click candidates")
	elif audio_only and not take:
		convert_audio(audio_only)
	elif not take:
		print("no take in %s: skipping the reference video" % args.input)

	plate = first(args.input, "plate", ["png", "jpg", "jpeg", "heic", "mov", "mp4"])
	if plate:
		run(["ffmpeg", "-y", "-loglevel", "error", "-i", plate, "-frames:v", "1", "-vf", "scale=-2:1080" , F.path("work", "plate.png")])
	elif os.path.exists(F.path("work", "ref.mp4")) and take:
		run(["ffmpeg", "-y", "-loglevel", "error", "-i", F.path("work", "ref.mp4"), "-frames:v", "1", F.path("work", "plate.png")])

	onsets = []
	wav = F.path("work", "ref.wav")
	if os.path.exists(wav):
		rate, x = read_wav(wav)
		onsets = find_onsets(rate, x)
		F.save_json(F.path("work", "clicks.json"), [{"t": round(t, 4), "frame": F.frame_of(t), "rise_db": round(s, 1)} for t, s in onsets])
		contact_sheets(onsets, F.path("work", "candidates"))
		print("%d click candidates -> work/clicks.json%s" % (len(onsets), ", contact sheets in work/candidates/" if take else ""))
	return onsets


def write_events(args, controller, onsets):
	"""The take's MIDI, lined up with the clicks -> config/events.json."""
	mid = first(args.input, "take", ["mid", "midi"])
	if not mid:
		if onsets:
			print("no MIDI: the candidates need a look before anything goes into config/events.json")
		return
	messages = midi_messages(mid)
	presses, unmapped, learned = midi_presses(messages, controller, F.DEFAULT_FOOT["press_only_hold"])
	if not presses:
		sys.exit("%s has no presses of a button in %s" % (mid, args.controller))
	report = {"midi": os.path.relpath(mid, F.ROOT), "presses": len(presses)}
	if learned is not None:
		report["learned_map"] = learned
		print("no \"midi\" in the controller config: learned %d controls in the order they were first pressed" % len(learned))
	if unmapped:
		report["unmapped"] = ["%s %d ch %d x%d" % (k[0], k[2], k[1], n) for k, n in sorted(unmapped.items())]
		print("ignored (not a button): " + ", ".join(report["unmapped"]))

	if args.offset is not None:
		offset, matched = args.offset, None
		report["offset_from"] = "given"
	elif onsets:
		offset, matched = best_offset(presses, onsets)
		report["offset_from"] = "clicks"
		report["presses_on_a_click"] = matched
	else:
		offset, matched = 1.0 - presses[0]["down"], None
		report["offset_from"] = "no audio: first press placed at 1.0 s"
	report["offset_s"] = round(offset, 4)

	events, unsure = [], []
	times = np.array([t for t, _ in onsets]) if onsets else None
	for e in presses:
		ev = {"button": e["button"], "down": round(e["down"] + offset, 4), "up": round(e["up"] + offset, 4)}
		if e.get("up_estimated"):
			ev["up_estimated"] = True
		if ev["down"] < 0:
			unsure.append("press of button %s at %.3f s is before the video starts: dropped" % (ev["button"], ev["down"]))
			continue
		if times is not None and report["offset_from"] == "clicks":
			gap = float(np.abs(times - ev["down"]).min())
			if gap > 0.03:
				unsure.append("button %s at %.3f s: nearest click is %.0f ms away" % (ev["button"], ev["down"], gap * 1000))
		events.append(ev)
	for a, b in zip(events, events[1:]):
		if b["down"] < a["up"]:
			if a.get("up_estimated"):
				a["up"] = round(b["down"] - 0.02, 4)
			else:
				unsure.append("button %s at %.3f s is pressed while button %s is still held" % (b["button"], b["down"], a["button"]))
	if times is not None and report["offset_from"] == "clicks" and events:
		gaps = [float((times - e["down"])[np.abs(times - e["down"]).argmin()]) for e in events]
		report["first_press_vs_click_ms"] = round(gaps[0] * 1000, 1)
		report["last_press_vs_click_ms"] = round(gaps[-1] * 1000, 1)
	report["unsure"] = unsure
	F.save_json(F.path("work", "midi-report.json"), report)
	F.save_json(F.path("config", "events.json"), events)
	F.load_events(F.path("config", "events.json"), controller)
	print("%d events -> config/events.json (offset %.3f s%s)" % (len(events), offset,
		", %d of %d presses on a click" % (matched, len(presses)) if matched is not None else ""))
	for u in unsure:
		print("UNSURE: " + u)


if __name__ == "__main__":
	try:
		main()
	except F.ConfigError as e:
		sys.exit(str(e))
