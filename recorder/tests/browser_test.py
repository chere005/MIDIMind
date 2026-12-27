"""End to end: a browser with a fake camera records a take through the real page and server.

	.venv/bin/python tests/browser_test.py

It starts its own server with a throwaway takes folder. RECORDER_URL points it at another one
instead (the take then really is stored there); SHOTS is a folder for screenshots.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Server
from playwright.sync_api import sync_playwright

server = None if os.environ.get("RECORDER_URL") else Server()
url, shots = os.environ.get("RECORDER_URL") or server.url, os.environ.get("SHOTS")
failures = []


def check(name, ok, detail=""):
	print("%s  %s%s" % ("ok  " if ok else "FAIL", name, "  " + str(detail) if detail and not ok else ""))
	if not ok:
		failures.append(name)


try:
	with sync_playwright() as p:
		browser = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
		ctx = browser.new_context(ignore_https_errors=True, bypass_csp=True, permissions=["camera", "microphone"], viewport={"width": 1400, "height": 900}, color_scheme="dark")
		page = ctx.new_page()
		errors = []
		page.on("pageerror", lambda e: errors.append(str(e)))
		page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
		page.goto(url)
		page.wait_for_function("!document.getElementById('go').disabled", timeout=15000)
		check("the camera opens", "fps" in page.inner_text("#actual"), page.inner_text("#actual"))
		page.fill("#project", "Recorder Selftest")
		page.dispatch_event("#project", "change")
		page.fill("#name", "fake camera")
		page.click("#go")
		page.wait_for_timeout(1500)
		# two presses and a second of MIDI clock at 120 BPM, as a device would deliver them
		page.evaluate("""() => {
			const input = {id: 'fake-1', name: 'Fake FBV'};
			const now = performance.now();
			onMidi(input, {data: new Uint8Array([0xB0, 28, 127]), timeStamp: now});
			onMidi(input, {data: new Uint8Array([0xB0, 28, 0]), timeStamp: now + 200});
			onMidi(input, {data: new Uint8Array([0xB0, 29, 127]), timeStamp: now + 900});
			onMidi(input, {data: new Uint8Array([0xB0, 29, 0]), timeStamp: now + 1100});
			for (let i = 0; i < 48; i++) onMidi(input, {data: new Uint8Array([0xF8]), timeStamp: now + i * 500 / 24});
		}""")
		check("recording shows", page.is_visible("#badge") and page.inner_text("#go") == "Stop" and "4 logged" in page.inner_text("#midiLast"))
		if shots:
			page.screenshot(path=os.path.join(shots, "recorder-recording-dark.png"))
		page.wait_for_timeout(1500)
		page.click("#go")
		page.wait_for_function("document.getElementById('status').className !== ''", timeout=30000)
		check("the take is saved", page.get_attribute("#status", "class") == "good" and "4 MIDI messages" in page.inner_text("#status"), page.inner_text("#status"))
		page.wait_for_selector("#takes a")
		check("the page names the take from the takes folder, not where that is", "Saved: takes/recorder-selftest/" in page.inner_text("#status") and page.inner_text("#where") == "takes/recorder-selftest/", page.inner_text("#status"))
		check("the take links to the Studio", "/studio#recorder-selftest/" in page.get_attribute("#takes a", "href"))
		if shots:
			page.emulate_media(color_scheme="light")
			page.screenshot(path=os.path.join(shots, "recorder-saved-light.png"))
		check("no page errors", not errors, errors)
		browser.close()
finally:
	if server:
		server.close()
print("\n%s" % ("all passed" if not failures else "%d failed: %s" % (len(failures), ", ".join(failures))))
sys.exit(1 if failures else 0)
