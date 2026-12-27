"""Join rendered frames with the audio.

	python finish.py                 work/frames + work/ref.wav -> out/demo.mp4
	python finish.py --preview       work/preview (every second frame) -> out/preview.mp4 at 30 fps
	python finish.py --side-by-side  reference video next to the animation -> out/side-by-side.mp4
	python finish.py --over VIDEO    lay frames rendered with `build.py -- --transparent` over a
	                                 recording (OBS screen + camera) -> out/overlay.mp4
	    --width 760                  width of the overlay in the recording's pixels
	    --at 40:H-h-40               where its top-left corner goes (ffmpeg overlay x:y; W H are
	                                 the recording's size, w h the overlay's)

With no work/ref.wav (no take yet) a click is synthesised at every `down` and a softer one
at every `up`, so sync can still be heard. That track is a stand-in, not the real audio.
"""

import argparse
import os
import subprocess
import sys
import wave

import footlib as F

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started


def run(cmd):
	print(" ".join(cmd))
	subprocess.run(cmd, check=True, creationflags=NO_WINDOW)


def synth_clicks(events, out, seconds, rate=48000):
	import numpy as np
	n = int(seconds * rate)
	track = np.zeros(n, dtype=np.float32)

	def click(t, gain, freq):
		length = int(0.03 * rate)
		i = int(t * rate)
		if i >= n:
			return
		x = np.arange(length) / rate
		sound = gain * np.sin(2 * np.pi * freq * x) * np.exp(-x * 160.0)
		end = min(n, i + length)
		track[i:end] += sound[:end - i]

	for e in events:
		click(e["down"], 0.7, 1900.0)
		click(e["up"], 0.3, 1200.0)
	pcm = (np.clip(track, -1, 1) * 32767).astype("<i2")
	with wave.open(out, "wb") as w:
		w.setnchannels(1)
		w.setsampwidth(2)
		w.setframerate(rate)
		w.writeframes(pcm.tobytes())


def main():
	p = argparse.ArgumentParser()
	p.add_argument("--preview", action="store_true")
	p.add_argument("--side-by-side", action="store_true")
	p.add_argument("--over", help="a recording to lay the transparent frames over; its audio is kept")
	p.add_argument("--width", type=int, default=760)
	p.add_argument("--at", default="W-w-40:H-h-40")
	p.add_argument("--events")
	p.add_argument("--controller", default=F.path("config", "controller.json"))
	p.add_argument("--out")
	args = p.parse_args()

	folder = F.path("work", "preview" if args.preview else "frames")
	frames = sorted(f for f in os.listdir(folder) if f.endswith(".png")) if os.path.isdir(folder) else []
	if not frames:
		sys.exit("no frames in %s: run build.py first" % folder)
	rate = 30 if args.preview else 60
	seconds = len(frames) / float(rate)

	if args.over:
		# Frame 0 of the render is time 0 of the recording, so no offset is needed here: the
		# events were timed against this same file by prep.py.
		out = args.out or F.path("out", "overlay.mp4")
		os.makedirs(os.path.dirname(out), exist_ok=True)
		run(["ffmpeg", "-y", "-loglevel", "error", "-i", args.over, "-framerate", str(rate), "-start_number", "0",
			"-i", os.path.join(folder, "%04d.png"), "-filter_complex",
			"[1:v]scale=%d:-2,format=rgba[viz];[0:v][viz]overlay=%s:eof_action=pass[v]" % (args.width, args.at),
			"-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", "-c:a", "aac", out])
		print("wrote " + out)
		return

	audio = F.path("work", "ref.wav")
	if not os.path.exists(audio):
		controller = F.load_controller(args.controller)
		events_path = args.events or (F.path("config", "events.json") if os.path.exists(F.path("config", "events.json")) else F.path("config", "events.sample.json"))
		audio = F.path("work", "clicks.wav")
		synth_clicks(F.load_events(events_path, controller), audio, seconds)
		print("no work/ref.wav: using synthesised clicks")

	os.makedirs(F.path("out"), exist_ok=True)
	out = args.out or F.path("out", "preview.mp4" if args.preview else "demo.mp4")
	video = out if not args.side_by_side else F.path("work", "anim.mp4")
	run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(rate), "-start_number", "0", "-i", os.path.join(folder, "%04d.png"),
		"-i", audio, "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", video])
	if args.side_by_side:
		ref = F.path("work", "ref.mp4")
		if not os.path.exists(ref):
			sys.exit("no work/ref.mp4: run prep.py on a take first")
		out = args.out or F.path("out", "side-by-side.mp4")
		run(["ffmpeg", "-y", "-loglevel", "error", "-i", ref, "-i", video, "-filter_complex",
			"[0:v]fps=%d,scale=-2:540[a];[1:v]fps=%d,scale=-2:540[b];[a][b]hstack=inputs=2[v]" % (rate, rate),
			"-map", "[v]", "-map", "1:a", "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", out])
	print("wrote " + out)


if __name__ == "__main__":
	main()
