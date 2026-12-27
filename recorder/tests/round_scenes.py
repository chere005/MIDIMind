"""Serves the two pages with drawn takes for the rounded-corner check, until Ctrl-C:  python3 tests/round_scenes.py"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Server

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started

for sig in (signal.SIGINT, signal.SIGTERM):  # also when started in the background, where Ctrl-C is off
	signal.signal(sig, signal.default_int_handler)
server = Server(STUB_SECONDS="0.1")
try:
	subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=gray:size=640x360:rate=5:duration=12", "-c:v", "libvpx", os.path.join(server.box, "take.webm")], check=True, creationflags=NO_WINDOW)
	os.makedirs(os.path.join(server.root, "empty"))
	for project in ("new", "done"):
		folder = os.path.join(server.root, project, "2026-01-01-120000")
		os.makedirs(folder)
		shutil.copy(os.path.join(server.box, "take.webm"), folder)
		with open(os.path.join(folder, "take.json"), "w") as f:
			json.dump({"seconds": 12, "video": "take.webm", "midi_messages": 0}, f)
	base = "/api/takes/done/2026-01-01-120000"
	server.wait(server.send("POST", base + "/find")[1]["id"])
	server.send("PUT", base + "/presses", [{"button": 9, "down": 4.0, "up": 6.0}])
	for height in (40, 50):
		server.wait(server.send("POST", base + "/renders", {"params": {"foot.hover_height": height}})[1]["id"])
	print("ROUND_URL=%s ROUND_PLAYWRIGHT=<a folder with playwright> node ../AgentSuite/tools/round-check/web.mjs --config recorder/round-check.config.mjs" % server.url, flush=True)
	while True:
		time.sleep(1)
except KeyboardInterrupt:
	pass
finally:
	server.close()
