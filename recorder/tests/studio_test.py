"""The Studio page in a headless browser, with a stand-in for the renderer:  .venv/bin/python tests/studio_test.py

The takes, their contact sheets and the finished video are drawn here with ffmpeg; nothing filmed
is used. SHOTS is a folder for screenshots.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Server
from playwright.sync_api import sync_playwright

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
shots, drawn = os.environ.get("SHOTS"), tempfile.mkdtemp(prefix="midimind-drawn-")
LONG = "2026-01-02-030405-a-take-with-the-longest-name-one-can-give"
failures = []


def check(name, ok, detail=""):
	print("%s  %s%s" % ("ok  " if ok else "FAIL", name, "  " + str(detail) if detail and not ok else ""))
	if not ok:
		failures.append(name)


def add_take(server, project, take, midi=0):
	folder = os.path.join(server.root, project, take)
	os.makedirs(folder)
	shutil.copy(os.path.join(drawn, "take.webm"), folder)
	if midi:
		with open(os.path.join(folder, "take.mid"), "wb") as f:
			f.write(b"MThd")
	with open(os.path.join(folder, "take.json"), "w") as f:
		json.dump({"seconds": 12, "video": "take.webm", "camera": "A camera", "width": 1920, "height": 1080, "midi_messages": midi}, f)


def draw(source, *out):
	subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", source, *out], check=True, creationflags=NO_WINDOW)


draw("testsrc=size=640x360:rate=30:duration=12", "-c:v", "libvpx", "-b:v", "400k", "-deadline", "realtime", os.path.join(drawn, "take.webm"))
draw("testsrc2=size=640x360:rate=30:duration=12", "-c:v", "libvpx-vp9", "-b:v", "400k", "-deadline", "realtime", "-cpu-used", "8", os.path.join(drawn, "made.mp4"))
for n, t in enumerate((0.85, 1.0, 2.0, 4.0, 4.1, 6.0, 8.0, 9.0)):
	draw("testsrc2=size=480x270:rate=30,trim=start=%s,setpts=PTS-STARTPTS,tile=4x3" % t, "-frames:v", "1", os.path.join(drawn, "click_%03d_%.3fs.jpg" % (n + 1, t)))

server = Server(STUB_SECONDS="3", STUB_SHEETS=drawn, STUB_VIDEO=os.path.join(drawn, "made.mp4"))
try:
	add_take(server, "demo", "2026-01-01-120000")
	add_take(server, "midi", LONG, midi=2)
	os.makedirs(os.path.join(server.root, "empty"))
	take = sorted(os.listdir(os.path.join(server.root, "demo")))[0]
	with sync_playwright() as p:
		browser = p.chromium.launch()
		page = browser.new_context(bypass_csp=True, viewport={"width": 1400, "height": 1000}, color_scheme="light").new_page()
		errors, dialogs = [], []
		page.on("pageerror", lambda e: errors.append(str(e)))
		page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))

		def shoot(name):
			"""The whole page, wide and narrow, light and dark; nothing may stick out sideways."""
			for width, wide in ((1400, "wide"), (390, "narrow")):
				page.set_viewport_size({"width": width, "height": 1000})
				page.wait_for_function("[...document.querySelectorAll('video')].every(v => !v.offsetParent || v.readyState >= 2)")
				page.wait_for_timeout(300)
				over = page.evaluate("document.documentElement.scrollWidth - innerWidth")
				check("%s, %s: nothing is wider than the window" % (name, wide), over <= 0, over)
				cut = page.evaluate("""() => [...document.querySelectorAll('button, .hint, label, h2, span')].filter(e => e.offsetParent && e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).display !== 'inline')
					.map(e => e.textContent.slice(0, 40))""")
				check("%s, %s: no text is cut" % (name, wide), not cut, cut)
				for scheme in ("light", "dark"):
					page.emulate_media(color_scheme=scheme)
					if shots:
						page.screenshot(path=os.path.join(shots, "studio-%s-%s-%s.png" % (name, wide, scheme)), full_page=True)
			page.emulate_media(color_scheme="light")
			page.set_viewport_size({"width": 1400, "height": 1000})

		# ---- the pages work under their own security policy (the tests below step around it to look inside)
		strict, said = browser.new_page(), []
		strict.on("console", lambda m: said.append(m.text) if m.type == "error" else None)
		strict.goto(server.url + "/studio#demo/" + take)
		strict.wait_for_selector("#aside:visible")
		strict.wait_for_timeout(500)
		check("the page's own policy blocks nothing", not said, said)
		strict.close()

		# ---- choose a take
		page.goto(server.url + "/studio#demo/" + take)
		page.wait_for_selector("#aside:visible")
		check("the take is chosen", page.input_value("#project") == "demo" and page.input_value("#take") == take and "no MIDI" in page.inner_text("#facts"), page.inner_text("#facts"))
		page.wait_for_function("document.getElementById('left-video').readyState >= 1")
		check("the take's video opens and knows its length", 11.5 < page.evaluate("document.getElementById('left-video').duration") < 12.5)
		check("no presses, no render", page.is_disabled("#go") and "pressed" in page.inner_text("#why"))
		shoot("new")

		# ---- find presses, choose the buttons
		page.click("#find")
		page.wait_for_selector(".press")
		check("presses are proposed from the clicks", page.locator(".press").count() == 3 and page.input_value("#down0") == "1.000" and page.input_value("#up2") == "9.000")
		check("each has its picture", page.locator(".press .picture img").count() == 3)
		check("the buttons are left to choose", page.locator("select.unset").count() == 3 and page.is_disabled("#go") and "press 1" in page.inner_text("#why"))
		page.click(".press .picture >> nth=0")
		page.wait_for_function("document.getElementById('bigPicture').naturalWidth === 1920")
		check("a picture opens larger", page.is_visible("#bigPicture") and "Press 1" in page.inner_text("#bigTitle"))
		page.click("#bigClose")
		shoot("choosing")
		for n, label in enumerate(("BANK UP", "A", "FUNC 1")):
			page.select_option("#button%d" % n, label=label)
		page.wait_for_selector("#saved.good")
		with open(os.path.join(server.root, "demo", take, "events.json")) as f:
			stored = json.load(f)
		check("the presses are saved beside the take", stored == [{"button": 3, "down": 1.0, "up": 2.0}, {"button": 9, "down": 4.0, "up": 6.0},
			{"button": 1, "down": 8.0, "up": 9.0}], stored)
		page.fill("#up0", "0.5")
		page.press("#up0", "Tab")
		check("a press that ends before it starts blocks the render", page.is_disabled("#go") and "goes up before" in page.inner_text("#why"))
		page.fill("#up0", "2.0")
		page.press("#up0", "Tab")
		page.wait_for_selector("#saved.good")
		page.click("#add")
		check("a press can be added", page.locator(".press").count() == 4 and page.locator("select.unset").count() == 1)
		page.click(".press:has(select.unset) >> text=Remove")
		check("and removed", page.locator(".press").count() == 3 and page.is_enabled("#go"))

		# ---- render with a changed setting
		page.locator("#s-foot-travel_out").fill("1.2")
		check("a setting shows its value", "1.20 s" in page.inner_text("#settings"))
		page.select_option("#s-style-footwear", "sock")
		check("the colour is named for the footwear", "Sock colour" in page.inner_text("#settings"))
		page.uncheck("#follow")
		page.select_option("#layout", "side-by-side")
		page.click("#go")
		page.wait_for_function("/frame \\d+ of 400/.test(document.getElementById('jobs').textContent)")
		check("the same render is not queued twice", page.is_disabled("#go") and "on its way" in page.inner_text("#why"))
		page.click("#reset")
		check("reset puts the defaults back", page.input_value("#s-foot-travel_out") == "0.9" and page.is_checked("#follow") and page.input_value("#layout") == "animation" and page.is_enabled("#go"))
		page.click("#go")
		page.wait_for_function("document.querySelectorAll('#jobs li').length === 2")
		check("the second one waits its turn", "1 ahead" in page.inner_text("#jobs"), page.inner_text("#jobs"))
		shoot("rendering")
		page.wait_for_function("document.querySelectorAll('#renders .acts').length === 2", timeout=20000)
		check("the result is in the page", page.is_visible("#right-video") and re.search(r"/renders/[\d-]+$", page.get_attribute("#right-video", "src")))
		page.wait_for_function("document.getElementById('right-video').readyState >= 1")
		lit = """id => { const c = document.createElement('canvas'), v = document.getElementById(id); c.width = c.height = 32; c.getContext('2d').drawImage(v, 0, 0, 32, 32);
			return Math.max(...c.getContext('2d').getImageData(0, 0, 32, 32).data.filter((x, i) => i % 4 < 3)); }"""
		page.wait_for_function("['left-video', 'right-video'].every(id => document.getElementById(id).readyState >= 2)")
		for _ in range(20):
			light = [page.evaluate(lit, v) for v in ("left-video", "right-video")]
			if min(light) > 100:
				break
			page.wait_for_timeout(250)
		check("both players have a picture", min(light) > 100, light)
		text = page.inner_text("#renders")
		check("earlier renders are listed with their settings", "Time to reach the button: 1.2 s" in text and "Footwear: Sock" in text and "Fixed timing" in text and "Default settings" in text, text)
		check("two renders can be compared", page.locator("#leftPick option").count() == 3 and page.is_visible("#playBoth"))
		page.select_option("#leftPick", index=2)
		check("the left player shows the other one", "/renders/" in page.get_attribute("#left-video", "src"))
		page.select_option("#leftPick", index=0)
		shoot("done")

		# ---- trouble, in plain words
		page.locator("#s-foot-hover_height").fill("67")
		page.click("#go")
		page.wait_for_selector("#jobs .bad")
		check("a busy computer is said in plain words", "Another render is running" in page.inner_text("#jobs"))
		shoot("busy")
		page.click("#jobs >> text=Dismiss")
		page.locator("#s-foot-hover_height").fill("70")
		page.click("#go")
		page.click("#jobs >> text=Cancel")
		page.wait_for_selector("#queue", state="hidden")
		check("a render can be cancelled", page.locator("#renders .acts").count() == 2)
		page.click("#renders >> text=Delete >> nth=0")
		page.wait_for_function("document.querySelectorAll('#renders .acts').length === 1")
		check("a render can be deleted, after asking", "cannot be undone" in dialogs[-1] and len(os.listdir(os.path.join(server.root, "demo", take, "renders"))) == 2)
		page.reload()
		page.wait_for_selector(".press")
		check("everything is still there after a reload", page.input_value("#button0") == "3" and page.locator("#renders .acts").count() == 1)

		# ---- MIDI, a long name, no takes
		page.select_option("#project", "midi")
		page.wait_for_selector("#saved.good")
		check("MIDI fills the presses by itself", page.locator(".press").count() == 1 and page.input_value("#button0") == "9" and page.input_value("#take") == LONG)
		shoot("long-name")
		page.select_option("#project", "empty")
		page.wait_for_selector("#aside", state="hidden")
		check("no takes: says so and links to the recorder", "Nothing has been recorded" in page.inner_text("#facts") and page.is_disabled("#take") and not page.is_visible("#left"))
		shoot("empty")
		check("no page errors", not errors, errors)
		browser.close()
	check("the server logged no errors", "Traceback" not in server.output() and "error:" not in server.output(), server.output()[-2000:])
finally:
	server.close()
	shutil.rmtree(drawn, ignore_errors=True)
print("\n%s" % ("all passed" if not failures else "%d failed: %s" % (len(failures), ", ".join(failures))))
sys.exit(1 if failures else 0)
