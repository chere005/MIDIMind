"""No take is lost: whatever goes wrong after Record is pressed, it stays until the server has it.

	.venv/bin/python tests/loss_test.py [name of a case ...]

A headless browser with a drawn camera records through the real page and its own server; each case breaks something.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Server, run
from playwright.sync_api import sync_playwright

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
failures = []


def check(name, ok, detail=""):
	print("%s  %s%s" % ("ok  " if ok else "FAIL", name, "  " + str(detail) if detail and not ok else ""), flush=True)
	if not ok:
		failures.append(name)


class Desk:
	"""One browser with one server: what a case works on."""
	def __init__(self, p):
		self.p, self.server = p, Server()
		self.profile = tempfile.mkdtemp(prefix="midimind-browser-")
		self.errors, self.asked, self.answer = [], [], True
		self.launch()

	def launch(self):
		self.ctx = self.p.chromium.launch_persistent_context(self.profile, headless=True, args=["--use-fake-device-for-media-stream=device-count=2", "--use-fake-ui-for-media-stream"],
			permissions=["camera", "microphone"], viewport={"width": 1200, "height": 900})
		self.ctx.set_default_timeout(8000)
		self.page = self.open()

	def crash(self):
		"""The browser ends at once, as when the computer fails, and is started again."""
		said = subprocess.run(["ps", "-axww", "-o", "pid=,command="], stdin=subprocess.DEVNULL, capture_output=True, text=True, creationflags=NO_WINDOW).stdout
		mine = [int(line.split()[0]) for line in said.splitlines() if "--user-data-dir=" + self.profile in line and "--type=" not in line]
		assert len(mine) == 1, mine
		os.kill(mine[0], signal.SIGKILL)
		time.sleep(1)
		self.launch()

	def open(self):
		page = self.ctx.new_page()
		page.on("pageerror", lambda e: self.errors.append(str(e)))
		page.on("dialog", self.dialog)
		page.goto(self.server.url)
		self.until("!document.getElementById('go').disabled", page)
		return page

	def dialog(self, d):
		self.asked.append((d.type, d.message))
		d.accept() if self.answer else d.dismiss()

	def until(self, js, page=None, seconds=10):
		end = time.time() + seconds
		while time.time() < end:
			if (page or self.page).evaluate("() => !!(%s)" % js):
				return True
			time.sleep(0.05)
		raise AssertionError("waited for " + js + "; the page says: " + self.says())

	def says(self):
		return self.page.inner_text("#status")

	def start(self, name=""):
		self.page.fill("#name", name)
		self.page.click("#go")
		self.until("document.getElementById('go').textContent === 'Stop'")

	def press(self, first, n):
		"""n made-up MIDI messages that say which take they belong to."""
		self.page.evaluate("""([first, n]) => { for (let i = 0; i < n; i++) onMidi({id: 'fake', name: 'Fake'}, {data: new Uint8Array([0xB0, first, i]), timeStamp: performance.now()}); }""", [first, n])

	def record(self, name="", first=10, n=3, seconds=1.4):
		self.start(name)
		self.press(first, n)
		self.page.wait_for_timeout(int(seconds * 1000))
		self.page.click("#go")
		self.until("document.getElementById('go').textContent === 'Record'")

	def items(self, n, page=None):
		self.until("document.querySelectorAll('#unsent li').length === %d" % n, page)

	def waiting(self, page=None):
		"""Each unsent take as the page shows it, and what the page has of it."""
		return (page or self.page).evaluate("""() => [...unsent.values()].map(t => ({text: t.item.li.innerText, bytes: t.blob.size, cc: t.events.map(e => e[2][1]),
			again: !t.item.again.disabled, file: t.item.li.querySelector('.saveVideo').download}))""")

	def saved_here(self, link):
		"""What one of an unsent take's links saves."""
		with self.page.expect_download() as d:
			self.page.click(link)
		with open(d.value.path(), "rb") as f:
			return d.value.suggested_filename, f.read()

	def refused(self):
		"""The upload has been tried and has failed."""
		self.until("[...document.querySelectorAll('#unsent .state')].every(e => /Not saved yet: /.test(e.textContent)) && document.querySelector('#unsent li')")

	def cut_line(self):
		self.ctx.route("**/api/takes", lambda r: r.abort() if r.request.method == "POST" else r.continue_())

	def mend_line(self):
		self.ctx.unroute_all()

	def stored(self):
		"""The whole takes on the server: {"id", "bytes", "cc", "name"}, oldest first."""
		out = []
		for folder, _, names in sorted(os.walk(self.server.root)):
			if "take.json" in names:
				with open(os.path.join(folder, "take.json")) as f:
					meta = json.load(f)
				cc = []
				if "take.midi.json" in names:
					with open(os.path.join(folder, "take.midi.json")) as f:
						cc = [e[2][1] for e in json.load(f)["events"]]
				out.append({"id": os.path.basename(folder), "bytes": os.path.getsize(os.path.join(folder, meta["video"])), "cc": cc, "name": meta["name"], "meta": meta, "video": os.path.join(folder, meta["video"])})
		return out

	def reload(self):
		self.page.close()  # as a tab that goes away: the question before leaving has its own case
		self.page = self.open()

	def close(self):
		self.ctx.close()
		self.server.close()
		shutil.rmtree(self.profile, ignore_errors=True)


# ---- the cases

def upload_fails(d):
	d.cut_line()
	d.record("one", first=11)
	d.refused()
	one = d.waiting()
	check("after a failed upload the next take can be recorded", d.page.is_enabled("#go") and "the next one" in d.says(), d.says())
	d.page.evaluate("document.activeElement.blur()")
	d.page.keyboard.press("Space")
	d.until("document.getElementById('go').textContent === 'Stop'")
	check("the first take is still there while the second is recorded", d.waiting() == one, one)
	d.press(22, 5)
	d.page.wait_for_timeout(1400)
	d.page.keyboard.press("Space")
	d.items(2)
	d.refused()
	both = d.waiting()
	check("both takes are kept, each with its own MIDI", both[0] == one[0] and both[0]["cc"] == [11] * 3 and both[1]["cc"] == [22] * 5 and all(t["bytes"] > 1000 and t["again"] for t in both), both)
	check("each can be saved under a name of its own", both[0]["file"] != both[1]["file"] and "one" in both[0]["file"], both)
	name, video = d.saved_here("#unsent li:first-child .saveVideo")
	midi = json.loads(d.saved_here("#unsent li:first-child .saveMidi")[1])
	check("saving one here gives its whole video and its MIDI", name == both[0]["file"] and len(video) == both[0]["bytes"] and [e[2][1] for e in midi["events"]] == [11] * 3, (name, len(video), midi))
	check("the page says where they are", all("kept in this browser" in t["text"] for t in both), both)
	d.mend_line()
	d.page.click("#unsent li:first-child .again")
	d.items(1)
	check("trying again sends that take and only that one", [(t["bytes"], t["cc"]) for t in d.stored()] == [(both[0]["bytes"], [11] * 3)] and d.waiting()[0]["cc"] == [22] * 5, d.stored())
	d.page.click("#unsent .again")
	d.items(0)
	check("then the other", sorted((t["cc"], t["bytes"]) for t in d.stored()) == sorted((t["cc"], t["bytes"]) for t in both) and "Saved: takes/" in d.says() and not d.page.is_visible("#waiting"), (d.says(), d.page.is_visible("#waiting"), [(t["bytes"], t["cc"]) for t in d.stored() + both]))


def answer_lost(d):
	sent = []
	d.page.on("request", lambda r: sent.append(r.url.rsplit("/", 1)[1]) if r.method == "PUT" else None)

	def lose(route):
		route.fetch()
		route.abort()
	d.ctx.route("**/meta", lose)
	d.record("lost answer")
	d.refused()
	check("without the server's word the take is kept, though it did arrive", len(d.stored()) == 1 and len(d.waiting()) == 1)
	d.mend_line()
	d.page.click("#unsent .again")
	d.items(0)
	check("trying again finds it there: one take, sent once", len(d.stored()) == 1 and sent == ["video", "meta", "meta"], (sent, d.stored()))
	d.ctx.route("**/video", lambda r: r.abort() if r.request.method == "PUT" else r.continue_())
	d.record("no video")
	d.refused()
	folder = os.path.join(d.server.root, "demo")
	left = next(n for n in os.listdir(folder) if n.endswith("no-video"))
	os.rmdir(os.path.join(folder, left))
	d.mend_line()
	d.page.click("#unsent .again")
	d.items(0)
	check("a take whose folder is gone gets a new one", len(d.stored()) == 2)
	d.ctx.route("**/meta", lambda r: r.fulfill(status=200, content_type="application/json", body='{"stored": true, "bytes": 5, "midi_events": 3, "midi_messages": 3}'))
	d.record("short")
	d.refused()
	check("an answer about fewer bytes than were recorded is not believed", "did not confirm the whole take" in d.says() and len(d.waiting()) == 1, d.says())


def page_goes_away(d):
	d.cut_line()
	d.record("kept", first=33)
	d.refused()
	before = d.waiting()
	d.answer = False
	d.page.click("#toStudio")
	d.page.wait_for_timeout(500)
	check("leaving with an unsent take asks first", ("beforeunload" in [t for t, _ in d.asked]) and d.page.url.rstrip("/") == d.server.url, d.asked)
	d.answer = True
	d.reload()
	d.items(1)
	after = d.waiting()
	check("the take is there after the page was closed, byte for byte the same size", [(t["bytes"], t["cc"], t["file"]) for t in after] == [(t["bytes"], t["cc"], t["file"]) for t in before] and after[0]["again"], (before, after))
	d.mend_line()
	other = d.open()
	other.wait_for_timeout(700)
	check("a second tab does not show a take that the first one has", other.locator("#unsent li").count() == 0)
	other.close()
	d.page.click("#unsent .again")
	d.items(0)
	check("and it can still be sent", [(t["bytes"], t["cc"], t["name"]) for t in d.stored()] == [(before[0]["bytes"], [33] * 3, "kept")], d.stored())
	d.reload()
	d.page.wait_for_timeout(500)
	check("once it is saved it does not come back", d.page.locator("#unsent li").count() == 0)


def crash(d):
	d.start("crash")
	d.press(44, 4)
	d.page.wait_for_timeout(3500)
	d.crash()
	d.items(1)
	take = d.waiting()[0]
	check("a take is there after the browser was killed in the middle of it", take["bytes"] > 1000 and take["cc"] == [44] * 4 and "went away while this was being recorded" in take["text"], take)
	d.page.click("#unsent .again")
	d.items(0)
	got = d.stored()[0]
	frames = int(run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", got["video"]]).decode().strip().strip(",") or 0)
	check("its video can be read, and take.json says it is cut short", got["bytes"] == take["bytes"] and frames > 10 and got["meta"].get("cut_short") is True and got["meta"]["seconds"] >= 1, (frames, got["meta"]))


def devices_drop(d):
	d.start("dropped")
	d.press(55, 2)
	d.page.wait_for_timeout(1500)
	d.page.evaluate("stream.getTracks().forEach(t => t.stop())")  # what the recorder sees when the camera is pulled out
	d.until("document.getElementById('go').textContent === 'Record'")
	check("the page no longer says it is recording", not d.page.is_visible("#badge") and d.page.is_enabled("#camera"))
	d.until("/Saved/.test(document.getElementById('status').textContent)")
	check("it says that the recording stopped, and when, and that the rest is saved", "so the recording stopped at 0:0" in d.says() and d.page.get_attribute("#status", "class") == "bad", d.says())
	check("what was recorded is kept", [t["cc"] for t in d.stored()] == [[55] * 2] and d.stored()[0]["bytes"] > 1000, d.stored())
	d.until("!document.getElementById('go').disabled && stream && stream.getTracks().every(t => t.readyState === 'live')")
	d.start("mic")
	d.press(56, 2)
	d.page.wait_for_timeout(1500)
	d.page.evaluate("stream.getAudioTracks()[0].dispatchEvent(new Event('ended'))")  # only the microphone: the browser would go on without it
	d.until("document.getElementById('go').textContent === 'Record' && /Saved/.test(document.getElementById('status').textContent)")
	check("a microphone that drops out stops the recording too, and is named", "The microphone stopped" in d.says() and len(d.stored()) == 2, d.says())
	d.start("failed")
	d.page.wait_for_timeout(1500)
	d.page.evaluate("current.recorder.dispatchEvent(new Event('error'))")
	d.until("document.getElementById('go').textContent === 'Record' && /Saved/.test(document.getElementById('status').textContent)")
	check("so does a recorder that fails", "The recording failed" in d.says() and len(d.stored()) == 3, d.says())
	d.page.evaluate("stream.getVideoTracks()[0].stop()")
	d.page.click("#go")
	d.page.wait_for_timeout(300)
	check("a camera that is gone is opened again, not recorded", d.page.inner_text("#go") == "Record")
	d.until("stream && stream.getTracks().every(t => t.readyState === 'live') && !document.getElementById('go').disabled")


def quick_restart(d):
	d.start("first")
	d.press(66, 3)
	d.page.wait_for_timeout(1500)
	d.page.evaluate("() => { document.getElementById('go').click(); document.getElementById('go').click(); }")  # Stop and Record at once
	d.press(67, 2)
	d.page.wait_for_timeout(1500)
	d.page.click("#go")
	d.until("document.querySelectorAll('#unsent li').length === 0 && /Saved/.test(document.getElementById('status').textContent)")
	check("Record right after Stop loses neither take", sorted(t["cc"] for t in d.stored()) == [[66] * 3, [67] * 2], d.stored())
	d.record("Same Name")
	d.record("Same Name")
	d.until("document.querySelectorAll('#unsent li').length === 0 && document.querySelectorAll('#takes a').length === 4")
	check("two takes with the same name are two takes", len([t for t in d.stored() if t["name"] == "Same Name"]) == 2, d.stored())


def no_room(d):
	cdp = d.ctx.new_cdp_session(d.page)
	cdp.send("Storage.overrideQuotaForOrigin", {"origin": d.server.url, "quotaSize": 1000})
	d.cut_line()
	d.start("no room")
	d.press(77, 3)
	d.until("/cannot keep a copy/.test(document.getElementById('status').textContent)")
	check("a browser without room says so while recording", d.page.is_visible("#badge") and "Leave the page open" in d.says(), d.says())
	d.page.click("#go")
	d.refused()
	take = d.waiting()[0]
	check("the take is whole in the page, which says that it is only there", take["bytes"] > 1000 and take["cc"] == [77] * 3 and "only in this page" in take["text"], take)
	d.mend_line()
	d.ctx.route("**/api/takes", lambda r: r.fulfill(status=507, content_type="application/json", body='{"error": "the takes folder is too full for this take"}') if r.request.method == "POST" else r.continue_())
	d.page.click("#unsent .again")
	d.refused()
	check("a full disk on the server is said in plain words, and the take stays", "too full" in d.waiting()[0]["text"], d.waiting())
	cdp.send("Storage.overrideQuotaForOrigin", {"origin": d.server.url})
	d.page.click("#unsent .again")  # refused again, but there is room in the browser now
	d.until("/kept in this browser/.test(document.querySelector('#unsent .state').textContent)")
	d.refused()
	d.reload()
	d.items(1)
	check("when there is room again the whole take is kept after all", [(t["bytes"], t["cc"]) for t in d.waiting()] == [(take["bytes"], [77] * 3)], d.waiting())
	d.mend_line()
	d.page.click("#unsent .again")
	d.items(0)
	check("it can be sent when there is room", [(t["bytes"], t["cc"]) for t in d.stored()] == [(take["bytes"], [77] * 3)], d.stored())


def delete(d):
	d.cut_line()
	d.record("not wanted")
	d.refused()
	d.answer = False
	d.page.click("#unsent .drop")
	d.page.wait_for_timeout(200)
	check("deleting an unsent take asks first", d.asked and "cannot be brought back" in d.asked[-1][1] and len(d.waiting()) == 1, d.asked)
	d.answer = True
	d.page.click("#unsent .drop")
	d.items(0)
	d.reload()
	d.page.wait_for_timeout(500)
	check("a deleted take is gone", d.page.locator("#unsent li").count() == 0)
	d.mend_line()
	d.start("server off")
	d.page.wait_for_timeout(1300)
	d.server.child.terminate()
	d.server.child.wait(20)
	d.page.click("#go")
	d.refused()
	check("a server that is off is said in plain words", "could not be reached" in d.says(), d.says())


def late_end(d):
	"""The browser hands over the last of the video long after Stop."""
	d.page.evaluate("""() => { const real = MediaRecorder; window.held = []; window.holding = false;
		window.MediaRecorder = class extends real {
			set ondataavailable(f) { super.ondataavailable = e => holding ? held.push(() => f(e)) : f(e); }
			set onstop(f) { super.onstop = e => holding ? held.push(() => f(e)) : f(e); }
		};
		const wait = window.setTimeout; window.setTimeout = (f, ms, ...a) => wait(f, ms === 10000 ? 1000 : ms === 60000 ? 3000 : ms, ...a); }""")
	d.start("late end")
	d.press(88, 3)
	d.page.wait_for_timeout(2500)
	d.page.evaluate("window.holding = true")
	d.page.wait_for_timeout(1300)
	d.page.click("#go")
	d.until("/has not handed over the end/.test(document.getElementById('status').textContent)")
	check("a browser slow to stop is waited for, and the page says so", not d.stored() and d.page.locator("#unsent li").count() == 0, d.says())
	d.items(1)
	d.page.wait_for_timeout(500)
	early = d.waiting()[0]
	check("after a minute what there is can be saved, but is not sent as if it were whole", not d.stored() and "not handed over the end" in early["text"] and not early["again"], early)
	d.page.evaluate("() => { for (const f of held.splice(0)) f(); }")
	d.items(0)
	got = d.stored()
	check("when the end comes the whole take is sent", len(got) == 1 and got[0]["bytes"] > early["bytes"] and got[0]["cc"] == [88] * 3 and not got[0]["meta"].get("cut_short"), (early, got))


def which_device(d):
	seen = d.page.evaluate("[...document.querySelectorAll('#camera option')].map(o => [o.value, o.textContent])")
	assert len(seen) == 2, seen
	d.page.select_option("#camera", seen[1][0])
	d.until("live() && !opening && stream.getVideoTracks()[0].getSettings().deviceId === %s" % json.dumps(seen[1][0]))
	d.page.evaluate("""() => { const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices); window.away = []; window.asked = []; window.other = ''; window.busy = false;
		const all = navigator.mediaDevices.enumerateDevices.bind(navigator.mediaDevices), as = (o, label) => new Proxy(o, {get: (t, k) => k === 'label' ? label : t[k]});
		navigator.mediaDevices.enumerateDevices = async () => (await all()).filter(x => busy || !away.includes(x.deviceId)).map(x => other && x.kind === 'audioinput' && x.deviceId === wish.mic ? as(x, other) : x);
		navigator.mediaDevices.getUserMedia = w => { asked.push(w); const id = k => w[k] && w[k].deviceId && w[k].deviceId.exact;
			return away.includes(id('video')) || away.includes(id('audio')) ? Promise.reject(new DOMException('gone', 'NotFoundError')) : real(w).then(s => { if (other && s.getAudioTracks()[0]) Object.defineProperty(s.getAudioTracks()[0], 'label', {value: other}); return s; }); }; }""")
	d.page.evaluate("() => { away.push(wish.mic); stream.getAudioTracks()[0].dispatchEvent(new Event('ended')); }")
	d.until("asked.length && live() && !opening && !document.getElementById('go').disabled")
	now = d.page.evaluate("[stream.getVideoTracks()[0].getSettings().deviceId, asked.every(w => !w.audio || w.audio.echoCancellation === false && w.audio.noiseSuppression === false && w.audio.autoGainControl === false)]")
	check("a microphone that drops out does not change the camera or switch sound processing on", now == [seen[1][0], True], now)
	d.page.evaluate("() => { away.push(wish.camera); stream.getVideoTracks()[0].dispatchEvent(new Event('ended')); }")
	d.until("live() && !opening && stream.getVideoTracks()[0].getSettings().deviceId === %s" % json.dumps(seen[0][0]))
	d.until("!document.getElementById('swapped').hidden")
	check("another camera that stands in is named", "The chosen camera could not be opened: this is " + seen[0][1] in d.page.inner_text("#swapped"), d.page.inner_text("#swapped"))
	d.page.evaluate("() => { away.length = 0; navigator.mediaDevices.dispatchEvent(new Event('devicechange')); }")
	d.until("live() && !opening && stream.getVideoTracks()[0].getSettings().deviceId === %s && document.getElementById('swapped').hidden" % json.dumps(seen[1][0]))
	check("the chosen camera is used again when it is back", True)
	d.page.evaluate("() => { other = 'Another microphone'; stream.getAudioTracks()[0].dispatchEvent(new Event('ended')); }")
	d.until("live() && !opening && !document.getElementById('swapped').hidden")
	check("a default microphone that has become another one is named", "Another microphone is used" in d.page.inner_text("#swapped"), d.page.inner_text("#swapped"))
	d.page.evaluate("() => { other = ''; navigator.mediaDevices.dispatchEvent(new Event('devicechange')); }")
	d.until("live() && !opening && document.getElementById('swapped').hidden")
	d.page.evaluate("() => { busy = true; away.push(wish.camera); asked.length = 0; stream.getVideoTracks()[0].dispatchEvent(new Event('ended')); window.storm = setInterval(() => navigator.mediaDevices.dispatchEvent(new Event('devicechange')), 100); }")
	d.page.wait_for_timeout(3500)
	n = d.page.evaluate("() => { clearInterval(storm); return asked.filter(w => w.video.deviceId).length; }")
	check("a camera in use elsewhere is not asked for again and again", n <= 9 and d.page.is_enabled("#go") and d.page.is_visible("#swapped"), n)
	d.page.evaluate("() => { away.length = 0; busy = false; }")
	d.page.select_option("#camera", seen[1][0])
	d.until("live() && !opening && document.getElementById('swapped').hidden")
	d.page.evaluate("""() => { asked.length = 0; const now = navigator.mediaDevices.getUserMedia; navigator.mediaDevices.getUserMedia = w => { navigator.mediaDevices.dispatchEvent(new Event('devicechange')); return now(w); };
		stream.getVideoTracks()[0].dispatchEvent(new Event('ended')); }""")
	d.page.wait_for_timeout(2500)
	check("devices that come and go while the camera opens do not keep it from opening", d.page.is_enabled("#go") and d.page.evaluate("asked.length") < 4, d.page.evaluate("asked.length"))
	d.start("no picture")
	d.page.wait_for_timeout(1200)
	d.page.evaluate("stream.getVideoTracks()[0].dispatchEvent(new Event('mute'))")
	check("a picture that stops is said while recording", "Nothing comes from the camera" in d.says(), d.says())
	d.page.wait_for_timeout(1100)
	d.page.evaluate("stream.getVideoTracks()[0].dispatchEvent(new Event('unmute'))")
	d.page.wait_for_timeout(300)
	d.page.click("#go")
	d.until("/Saved/.test(document.getElementById('status').textContent)")
	gaps = d.stored()[-1]["meta"].get("gaps")
	check("and is written down in take.json", gaps and gaps[0]["what"] == "camera" and 900 < gaps[0]["to"] - gaps[0]["from"] < 3000, gaps)


def odd_servers(d):
	d.ctx.route("**/api/takes", lambda r: r.fulfill(status=201, body="") if r.request.method == "POST" else r.continue_())
	d.record("empty answer")
	d.refused()
	check("an answer that cannot be read is not taken for a place", "could not be read" in d.says(), d.says())
	d.mend_line()
	d.page.click("#unsent .again")
	d.items(0)
	check("and the take can be sent afterwards", len(d.stored()) == 1)

	def older(route):
		"""The server from before this: it says less, and takes no notice of the page's key when asked again."""
		route.fetch()
		folder = os.path.join(d.server.root, *route.request.url.split("/api/takes/")[1].split("/")[:2])
		with open(os.path.join(folder, "take.json")) as f:
			meta = json.load(f)
		del meta["midi_events"]
		with open(os.path.join(folder, "take.json"), "w") as f:
			json.dump(meta, f)
		route.fulfill(status=200, content_type="application/json", body='{"stored": true, "midi_messages": 3}')
	d.ctx.route("**/meta", older)
	d.record("older server")
	d.refused()
	d.mend_line()
	d.page.click("#unsent .again")
	d.items(0)
	check("a take stored by an older server is confirmed by the new one", len(d.stored()) == 2)
	d.page.evaluate("PATIENCE = 1500")
	d.ctx.route("**/video", lambda r: None if r.request.method == "PUT" else r.continue_())
	d.record("silence")
	d.refused()
	check("a server gone silent is given up, and the take stays", "stopped answering" in d.says() and len(d.waiting()) == 1, d.says())
	d.ctx.unroute_all(behavior="ignoreErrors")
	d.page.evaluate("PATIENCE = 60000")
	d.page.click("#unsent .again")
	d.items(0)
	cdp = d.ctx.new_cdp_session(d.page)
	cdp.send("Network.enable")
	cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": 20000})
	d.record("cut off")
	d.until("parseFloat((document.querySelector('#unsent .bar i') || {style: {}}).style.width) > 0", seconds=15)
	d.server.child.terminate()
	d.server.child.wait(20)
	d.refused()
	check("a server that ends in the middle of an upload leaves the take in the browser", len(d.waiting()) == 1 and d.waiting()[0]["cc"] == [10] * 3 and len(d.stored()) == 3)


def odd_storage(d):
	d.cut_line()
	d.record("other tab", first=91)
	d.refused()
	other = d.open()
	other.wait_for_timeout(400)
	before = other.locator("#unsent li").count()
	d.page.close()
	d.page = other
	d.items(1)
	check("a tab takes over a take when the tab that had it is closed", before == 0 and d.waiting()[0]["cc"] == [91] * 3)
	d.page.click("#unsent .drop")
	d.items(0)
	d.page.evaluate("() => { inDb = () => new Promise(() => {}); }")
	d.start("no answer")
	d.press(92, 2)
	d.until("/cannot keep a copy/.test(document.getElementById('status').textContent)", seconds=14)
	check("storage that never answers is said while recording", d.page.is_visible("#badge"))
	d.page.click("#go")
	d.refused()
	d.until("/only in this page/.test(document.querySelector('#unsent .state').textContent)")
	d.mend_line()
	d.page.click("#unsent .again")
	d.items(0)
	check("and does not keep the take from being sent", [t["cc"] for t in d.stored()] == [[92] * 2], d.stored())
	d.page.evaluate("""() => { const real = MediaRecorder; window.MediaRecorder = class extends real { set ondataavailable(f) {} }; }""")
	d.record("no video", first=93)
	d.items(1)
	take = d.waiting()[0]
	check("MIDI without a video is not thrown away", take["bytes"] == 0 and take["cc"] == [93] * 3 and not take["again"] and "No video was recorded" in d.says() and not d.page.is_visible("#unsent .saveVideo"), (take, d.says()))
	midi = json.loads(d.saved_here("#unsent .saveMidi")[1])
	check("and can be saved", len(midi["events"]) == 3, midi)


CASES = (upload_fails, answer_lost, page_goes_away, crash, devices_drop, quick_restart, no_room, delete, late_end, which_device, odd_servers, odd_storage)
with sync_playwright() as p:
	for case in CASES:
		if sys.argv[1:] and case.__name__ not in sys.argv[1:]:
			continue
		print("---- " + case.__name__)
		desk = Desk(p)
		try:
			case(desk)
			check(case.__name__ + ": no errors in the page", not desk.errors, desk.errors)
		except Exception as e:  # noqa: BLE001 - the other cases still run
			check(case.__name__ + " ran to its end", False, str(e).split("\n")[0][:400])
		finally:
			desk.close()

print("\n%s" % ("all passed" if not failures else "%d failed: %s" % (len(failures), ", ".join(failures))))
sys.exit(1 if failures else 0)
