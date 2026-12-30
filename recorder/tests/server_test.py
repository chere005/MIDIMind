"""The Studio's server, without the live service, ffmpeg or Blender:  python tests/server_test.py"""
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import HERE, REPO, Server
sys.path.append(os.path.dirname(HERE))
import studio

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
failures = []


def check(name, ok, detail=""):
	print("%s  %s%s" % ("ok  " if ok else "FAIL", name, "  " + str(detail) if detail and not ok else ""))
	if not ok:
		failures.append(name)


# ---- the colours come from the palette
with open(os.path.join(REPO, "palette", "palette.json")) as f:
	palette = json.load(f)
with open(os.path.join(HERE, "..", "style.css")) as f:
	css = f.read()
light, dark = css.split("@media (prefers-color-scheme: dark)")
want = {mode: {k: v[mode] for g in ("roles", "colors") for k, v in palette[g].items()} for mode in ("light", "dark")}
got = {"light": dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6});", light)), "dark": dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6});", dark))}
check("the stylesheet has the palette's colours, light and dark", got == want, got)
used = set()
for name in ("style.css", "index.html", "studio.html"):
	with open(os.path.join(HERE, "..", name)) as f:
		used |= set(re.findall(r"var\(--([\w-]+)\)", f.read()))
check("every colour a page uses exists", used - {"ring"} <= set(want["light"]), used - set(want["light"]))

# ---- where takes may go
def start(**env):
	clean = {k: v for k, v in os.environ.items() if not k.startswith("RECORDER_")}
	r = subprocess.run([sys.executable, "-B", os.path.join(HERE, "..", "recorder.py")], env=dict(clean, RECORDER_PORT="1", **env), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW)
	return r.returncode, r.stderr.strip()


code, said = start()
check("no takes folder: says so in one line and stops", code == 1 and "RECORDER_ROOT" in said and "\n" not in said, (code, said))
for inside in (REPO, os.path.join(REPO, "takes"), os.path.join(HERE, "..", "..", "video", "input", "x")):
	code, said = start(RECORDER_ROOT=inside)
	check("a takes folder in the repository is refused", code == 1 and "inside this repository" in said and not os.path.exists(os.path.join(REPO, "takes")), (code, said))

s = Server(STUB_SECONDS="0.6")
try:
	TAKE, OTHER = "2026-01-02-030405", "2026-01-02-030406-a-longer-name"
	video = bytes(range(256)) * 40

	def add_take(take, midi=0):
		folder = os.path.join(s.root, "demo", take)
		os.makedirs(folder)
		with open(os.path.join(folder, "take.webm"), "wb") as f:
			f.write(video)
		if midi:
			with open(os.path.join(folder, "take.mid"), "wb") as f:
				f.write(b"MThd")
		with open(os.path.join(folder, "take.json"), "w") as f:
			json.dump({"seconds": 12, "video": "take.webm", "camera": "Test", "midi_messages": midi, "bytes": len(video)}, f)
		return folder

	folder, other = add_take(TAKE), add_take(OTHER, midi=2)
	base = "/api/takes/demo/" + TAKE

	# ---- pages and listing
	for path, kind in (("/", "text/html"), ("/studio", "text/html"), ("/style.css", "text/css"), ("/logo.svg", "image/svg+xml"), ("/favicon-32.png", "image/png")):
		status, headers, data = s.ask("GET", path)
		check("%s is served" % path, status == 200 and headers["Content-Type"].startswith(kind) and data)
	check("the pages link to each other", b'href="/studio"' in s.ask("GET", "/")[2] and b'href="/"' in s.ask("GET", "/studio")[2])
	check("projects and takes are listed", s.get("/api/projects")["projects"] == [{"name": "demo", "takes": 2}]
		and [t["id"] for t in s.get("/api/takes?project=demo")["takes"]] == [OTHER, TAKE])
	about = s.get("/api/studio")
	defaults = {x["key"]: x["default"] for x in about["settings"]}
	check("the board's buttons and the current defaults", {"id": 12, "label": "D"} in about["buttons"] and defaults["foot.travel_out"] == 0.9
		and defaults["style.sock"] == "#1F8F8A" and defaults["view.side"] == "player", about)
	take = s.get(base)
	check("a take's facts", take["facts"]["seconds"] == 12 and take["presses"] is None and take["found"] is None and take["renders"] == [], take)

	# ---- the video, in parts
	n = len(video)
	for ask, status, part, line in (("bytes=0-99", 206, video[:100], "bytes 0-99/%d" % n), ("bytes=10000-", 206, video[10000:], "bytes 10000-%d/%d" % (n - 1, n)),
			("bytes=-50", 206, video[-50:], "bytes %d-%d/%d" % (n - 50, n - 1, n)), ("bytes=5-999999", 206, video[5:], "bytes 5-%d/%d" % (n - 1, n)),
			("bytes=%d-" % n, 416, b"", "bytes */%d" % n), ("", 200, video, None), ("pages=1-2", 200, video, None)):
		got = s.ask("GET", base + "/video", headers={"Range": ask} if ask else {})
		check("range %r" % ask, got[0] == status and got[2] == part and got[1].get("Content-Range") == line and got[1]["Content-Length"] == str(len(part)), got[:2])
	head = s.ask("HEAD", base + "/video")
	check("HEAD says the size and that parts work", head[0] == 200 and head[1]["Content-Length"] == str(n) and head[1]["Accept-Ranges"] == "bytes" and head[2] == b"")

	# ---- finding presses
	status, job = s.send("POST", base + "/find")
	check("finding presses is queued", status == 202 and job["kind"] == "find", job)
	s.wait(job["id"])
	found = s.get(base)["found"]
	check("the clicks propose presses with no button", found["from"] == "clicks" and len(found["rows"]) == 3 and found["rows"][0] == {"button": None, "down": 1.0, "up": 2.0}, found)
	check("each click has its picture", s.ask("GET", base + "/clicks/1")[2].startswith(b"\xff\xd8") and s.ask("GET", base + "/clicks/99")[0] == 404 and s.ask("GET", base + "/clicks/-1")[0] == 404)
	_, job = s.send("POST", "/api/takes/demo/%s/find" % OTHER)
	s.wait(job["id"])
	check("MIDI proposes presses with their buttons", s.get("/api/takes/demo/" + OTHER)["found"]["rows"] == [{"button": 9, "down": 0.5, "up": 1.5}])

	# ---- presses
	check("no render before the presses are known", s.send("POST", base + "/renders", {})[0] == 409)
	rows = [{"button": 9, "down": 4.0, "up": 6.0}, {"button": 3, "down": 1.0, "up": 2.0}]
	status, answer = s.send("PUT", base + "/presses", rows)
	with open(os.path.join(folder, "events.json")) as f:
		stored = json.load(f)
	check("presses are saved beside the take, in order of time", status == 200 and stored == rows[::-1] == answer["presses"] == s.get(base)["presses"], (status, answer))
	good = rows[0]
	for name, bad, needle in (("an unknown button", [dict(good, button=99)], "press 1 names a button"), ("no button", [dict(good, button=None)], "needs a button"),
			("up before down", [dict(good, up=1)], "press 1 goes up"), ("two at once", [good, dict(good, button=1, down=5, up=7)], "press 2 starts before press 1"),
			("a time in words", [dict(good, down="now")], "not a number"), ("true as a time", [dict(good, down=True)], "not a number"), ("after the end", [dict(good, down=99, up=100)], "after the end"),
			("before the start", [dict(good, down=-1)], "before the take"), ("an extra field", [dict(good, note="x")], "needs a button"), ("not a list", {"a": 1}, "list"), ("not JSON", b"{", "could not be read"),
			("infinity", b'[{"button": 9, "down": 1, "up": Infinity}]', "not a number")):
		status, answer = s.send("PUT", base + "/presses", bad)
		check("presses: %s is refused" % name, status == 400 and needle in answer["error"], (status, answer))
	check("a refused list changes nothing", s.get(base)["presses"] == rows[::-1])

	# ---- settings
	for name, body in (("an unknown setting", {"params": {"foot.speed": 1}}), ("one the page does not offer", {"params": {"foot.pitch": 20}}), ("too big", {"params": {"foot.travel_out": 60}}), ("too small", {"params": {"foot.travel_out": 0}}),
			("words", {"params": {"foot.travel_out": "1; rm"}}), ("true", {"params": {"foot.travel_out": True}}), ("a list", {"params": []}), ("a bad colour", {"params": {"style.sock": "#12345"}}),
			("a colour with more behind it", {"params": {"style.sock": "#123456\n"}}), ("unknown footwear", {"params": {"style.footwear": "boot"}}), ("a list as a choice", {"params": {"view.side": []}}), ("unknown quality", {"quality": "4k"}),
			("unknown layout", {"layout": "--out"}), ("a list as quality", {"quality": []}), ("follow in words", {"follow": "yes"}), ("an unknown field", {"out": "/tmp/x"}), ("infinity", b'{"params": {"foot.travel_out": Infinity}}')):
		status, answer = s.send("POST", base + "/renders", body)
		check("settings: %s is refused" % name, status == 400, (status, answer))
	check("nothing refused was queued", not [j for j in s.get("/api/jobs")["jobs"] if j["kind"] == "render"])

	# ---- renders, one at a time
	ask = {"quality": "full", "layout": "side-by-side", "follow": False, "params": {"foot.travel_out": 1.2, "foot.lead_hover": 0.25, "style.sock": "#1f8f8a", "style.footwear": "sock"}}
	first = s.send("POST", base + "/renders", ask)[1]
	again = s.send("POST", base + "/renders", ask)[1]
	second = s.send("POST", base + "/renders", {"params": {"foot.hover_height": 50}})[1]
	third = s.send("POST", base + "/renders", {"params": {"foot.hover_height": 55}})[1]
	check("asking twice for the same render queues it once", first["id"] == again["id"] and len({first["id"], second["id"], third["id"]}) == 3)
	check("the queue shows who is first", [j["ahead"] for j in (first, second, third)] == [0, 1, 2], (first, second, third))
	check("a waiting job can be cancelled", s.send("POST", "/api/jobs/%s/cancel" % second["id"])[1]["state"] == "cancelled")
	most = 0
	while True:
		jobs = {j["id"]: j for j in s.get("/api/jobs")["jobs"]}
		most = max(most, sum(j["state"] in ("copying", "running", "saving") for j in jobs.values()))
		if jobs[third["id"]]["state"] == "running" and jobs[first["id"]]["state"] != "done":
			check("the first is done before the next starts", False)
		if jobs[third["id"]]["state"] == "done":
			break
		time.sleep(0.03)
	check("one job at a time, in order", most == 1 and jobs[first["id"]]["state"] == "done" and jobs[second["id"]]["state"] == "cancelled")
	with open(os.path.join(s.box, "calls.txt")) as f:
		calls = [json.loads(line) for line in f]
	call = next(c for c in calls if "--full" in c)
	check("make.py gets only what differs from the defaults", [call[i + 1] for i, a in enumerate(call) if a == "--set"] == ["foot.travel_out=1.2", "style.footwear=sock"]
		and "--side-by-side" in call and "--no-follow" in call, call)
	check("the renderer is only given files in the cache", all(a.startswith(s.cache) for a in call if a.startswith("/")), call)
	check("cancelled jobs never ran", len(calls) == 4, calls)
	renders = s.get(base)["renders"]
	check("results are beside the take with how they were made", [r["id"] for r in renders] == [third["id"], first["id"]] and renders[1]["params"] == {"foot.travel_out": 1.2, "style.footwear": "sock"}
		and renders[1]["quality"] == "full" and renders[1]["follow"] is False
		and sorted(os.listdir(os.path.join(folder, "renders"))) == sorted(r["id"] + e for r in renders for e in (".mp4", ".json")), renders)
	# As they come from the disk, in any order: several in one second, and one in the next.
	ordered = ["2026-01-02-030501", "2026-01-02-030500-10", "2026-01-02-030500-3", "2026-01-02-030500-2", "2026-01-02-030500", "2026-01-02-030459-7"]
	os.makedirs(os.path.join(other, "renders"))
	for name in ordered[1::2] + ["notes", "2026-01-02"] + ordered[::2]:
		for ext in (".mp4", ".json"):
			with open(os.path.join(other, "renders", name + ext), "w") as f:
				f.write("{}")
	listed = [r["id"] for r in s.get("/api/takes/demo/" + OTHER)["renders"]]
	check("results are listed newest first, also those of one second", listed == ordered, listed)
	mixed = ["", "notes", "2026-01-02-030500-x", "-2"] + ordered[::-1]
	check("what is not a render id sorts last, always the same way", sorted(mixed, key=studio.render_age, reverse=True) == sorted(mixed[::-1], key=studio.render_age, reverse=True) == ordered + ["notes", "2026-01-02-030500-x", "-2", ""])
	check("the frames of a finished render are gone from the cache", not os.path.exists(os.path.join(s.cache, "demo", TAKE, first["id"])))
	mp4 = base + "/renders/" + first["id"]
	check("a render plays in parts and downloads under its name", s.ask("GET", mp4, headers={"Range": "bytes=0-4"})[2] == b"video"
		and s.ask("GET", mp4 + "?download")[1]["Content-Disposition"] == 'attachment; filename="demo-%s.mp4"' % first["id"])

	# ---- things that go wrong
	job = s.send("POST", base + "/renders", {"params": {"foot.hover_height": 66}})[1]
	check("a failed render says why", s.wait(job["id"])["error"] == "The render failed: no graphics.", s.wait(job["id"]))
	job = s.send("POST", base + "/renders", {"params": {"foot.hover_height": 67}})[1]
	check("busy is said in plain words", s.wait(job["id"])["error"].startswith("Another render is running"), s.wait(job["id"]))
	job = s.send("POST", base + "/renders", {"params": {"foot.hover_height": 70}})[1]
	s.wait(job["id"], states=("running",))
	s.send("POST", "/api/jobs/%s/cancel" % job["id"])
	j = s.wait(job["id"])
	check("a render at work can be cancelled and leaves nothing", j["state"] == "cancelled" and j["error"] is None and len(s.get(base)["renders"]) == 2, j)
	check("cancelling what is not there", s.send("POST", "/api/jobs/nope/cancel")[0] == 404)

	# ---- who may write, and where
	paths = [("PUT", base + "/presses", rows), ("POST", base + "/renders", {}), ("POST", base + "/find", {}), ("POST", "/api/jobs/%s/cancel" % job["id"], {}), ("DELETE", mp4, None), ("POST", "/api/takes", {"project": "x"})]
	check("another site cannot write", all(s.ask(m, p, b, origin="https://elsewhere.example")[0] == 403 for m, p, b in paths))
	check("no origin, no writing", all(s.ask(m, p, b, origin=False)[0] == 403 for m, p, b in paths) and len(s.get(base)["renders"]) == 2)
	secret = os.path.join(s.box, "secret.mp4")
	with open(secret, "w") as f:
		f.write("secret")
	for path in ("/../../secret.mp4", "/api/takes/../" + TAKE, "/api/takes/demo/..", "/api/takes/%2e%2e/" + TAKE, "/api/takes/demo/%s/renders/../take" % TAKE, base + "/renders/..%2f..%2fsecret",
			base + "/renders/" + first["id"] + "%0a", base + "/clicks/../../secret", base + "/clicks/%2e%2e", "/api/takes/demo/..%2fdemo/video", "/style.css/../recorder.py", "/recorder.py", "/studio.py"):
		status, _, data = s.ask("GET", path)
		check("not served: %s" % path, status in (400, 404) and b"secret" not in data, status)
	check("not deleted outside renders", s.ask("DELETE", base + "/renders/..%2ftake")[0] == 404 and s.ask("DELETE", base + "/video")[0] == 404 and os.path.exists(os.path.join(folder, "take.webm")))
	with open(os.path.join(other, "take.json"), "w") as f:
		json.dump({"video": "../../../secret.mp4", "seconds": 1}, f)
	check("a take.json that points elsewhere is not followed", s.ask("GET", "/api/takes/demo/%s/video" % OTHER)[0] == 404)
	check("a render can be deleted, and only it goes", s.ask("DELETE", mp4)[0] == 200 and [r["id"] for r in s.get(base)["renders"]] == [third["id"]] and s.ask("GET", mp4)[0] == 404)

	# ---- recording still works, and stopping the server stops its render
	made = s.send("POST", "/api/takes", {"project": "New Project", "name": "Try 1"})[1]
	put = "/api/takes/%s/%s" % (made["project"], made["id"])
	status = s.ask("PUT", put + "/video", video, headers={"Content-Type": "video/webm"})[0]
	stored = s.send("PUT", put + "/meta", {"seconds": 3, "midi": {"events": [[100, "a", [176, 31, 127]]]}})[1]
	check("a take can still be recorded", status == 200 and stored == {"stored": True, "bytes": len(video), "midi_events": 1, "midi_messages": 1} and s.get(put)["facts"]["midi_messages"] == 1, (made, status, stored))
	job = s.send("POST", base + "/renders", {"params": {"foot.hover_height": 71}})[1]
	s.wait(job["id"], states=("running",))
	log = s.output()
finally:
	stub = os.path.join(s.video, "make.py")
	code = s.close()
left = subprocess.run(["pgrep", "-f", stub], stdin=subprocess.DEVNULL, capture_output=True, text=True, creationflags=NO_WINDOW).stdout.split()
check("stopping the server stops its render", code == 0 and not left, (code, left))
check("the server logged no errors", "Traceback" not in log and "error:" not in log, log)

print("\n%s" % ("all passed" if not failures else "%d failed: %s" % (len(failures), ", ".join(failures))))
sys.exit(1 if failures else 0)
