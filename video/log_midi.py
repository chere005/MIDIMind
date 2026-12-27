"""Record what a foot controller sends while you play, next to LoopMind.

	python log_midi.py              listen on every MIDI input, stop with Ctrl-C
	python log_midi.py --list       show the inputs
	python log_midi.py --port FBV   only inputs whose name contains "FBV"

Writes input/take.mid (1 tick = 1 ms) and input/take.midi.json. Start it before you start
filming and stop it after: prep.py lines the log up with the video from the clicks.

It only listens. On macOS any number of apps can read one MIDI input, so LoopMind keeps
working. On Windows the older MIDI drivers give an input to one app at a time: if the port
will not open while LoopMind runs, record the take on a Mac, or send the board through a
second (loopback) port.
"""

import argparse
import json
import os
import sys
import time

import mido

HERE = os.path.dirname(os.path.abspath(__file__))
SKIP = {"clock", "active_sensing", "start", "stop", "continue", "songpos", "quarter_frame"}


def describe(msg):
	if msg.type == "control_change":
		return "ch %2d  CC %3d = %3d" % (msg.channel + 1, msg.control, msg.value)
	if msg.type in ("note_on", "note_off"):
		return "ch %2d  %-8s %3d vel %3d" % (msg.channel + 1, msg.type, msg.note, msg.velocity)
	if msg.type == "program_change":
		return "ch %2d  PC %3d" % (msg.channel + 1, msg.program)
	return str(msg)


def as_dict(t, port, msg):
	d = {"t": round(t, 4), "port": port, "type": msg.type}
	for key in ("channel", "control", "value", "note", "velocity", "program"):
		if hasattr(msg, key):
			d[key] = getattr(msg, key) + (1 if key == "channel" else 0)
	return d


def save(records, base):
	os.makedirs(os.path.dirname(base), exist_ok=True)
	mid = mido.MidiFile(type=0, ticks_per_beat=1000)
	track = mido.MidiTrack()
	mid.tracks.append(track)
	track.append(mido.MetaMessage("set_tempo", tempo=1000000, time=0))
	last = 0
	for t, _, msg in records:
		if msg.is_realtime or msg.type == "sysex":
			continue
		tick = int(round(t * 1000))
		track.append(msg.copy(time=tick - last))
		last = tick
	mid.save(base + ".mid")
	with open(base + ".midi.json", "w", encoding="utf-8", newline="\n") as f:
		json.dump([as_dict(t, port, msg) for t, port, msg in records], f, indent="\t")
		f.write("\n")


def record(names, base, seconds=None, quiet=False):
	records = []
	start = time.perf_counter()

	def handler(port):
		def on_message(msg):
			if msg.type in SKIP:
				return
			t = time.perf_counter() - start
			records.append((t, port, msg))
			if not quiet:
				print("%8.3f  %s  [%s]" % (t, describe(msg), port), flush=True)
		return on_message

	ports = [mido.open_input(n, callback=handler(n)) for n in names]
	print("listening on: %s" % ", ".join(names))
	print("Ctrl-C to stop and save")
	try:
		while seconds is None or time.perf_counter() - start < seconds:
			time.sleep(0.05)
	except KeyboardInterrupt:
		pass
	for p in ports:
		p.close()
	records.sort(key=lambda r: r[0])
	save(records, base)
	print("\n%d messages -> %s.mid" % (len(records), base))
	return records


def main():
	p = argparse.ArgumentParser()
	p.add_argument("--list", action="store_true")
	p.add_argument("--port", help="only inputs whose name contains this")
	p.add_argument("--out", default=os.path.join(HERE, "input", "take"), help="file name without extension")
	p.add_argument("--seconds", type=float, help="stop by itself after this long")
	args = p.parse_args()

	names = list(dict.fromkeys(mido.get_input_names()))
	if args.list:
		print("\n".join(names) if names else "no MIDI inputs")
		return
	if args.port:
		names = [n for n in names if args.port.lower() in n.lower()]
	if not names:
		sys.exit("no MIDI input found" + (" matching \"%s\"" % args.port if args.port else ""))
	record(names, args.out, args.seconds)


if __name__ == "__main__":
	main()
