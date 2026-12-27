#!/usr/bin/env python3
"""Recorder: files the takes that the recorder page sends.

The page (index.html) records a camera, its microphone and MIDI on one clock in the
browser. This server gives it the page and stores each take as

	<root>/<project>/<take>/take.webm|mp4   the video with its audio
	<root>/<project>/<take>/take.mid        the presses, 1 tick = 1 ms from the video's start
	<root>/<project>/<take>/take.midi.json  every MIDI message, per input, and the MIDI clock
	<root>/<project>/<take>/take.json       what was recorded, written last: the take is whole

<root> is RECORDER_ROOT. The Studio page (studio.html, studio.py) turns a take into a video. Standard library only.

	python3 recorder.py            listens on 127.0.0.1:8771 (Caddyfile puts HTTPS in front)

Environment: RECORDER_ROOT (the takes folder; required, and never inside this repository), RECORDER_VOLUME (a drive
that must be mounted before anything is stored), RECORDER_PORT; for the Studio
MIDIMIND_VIDEO (the video folder), MIDIMIND_PYTHON (default its .venv), MIDIMIND_CACHE (default ~/Library/Caches/MIDIMind/jobs).
"""
import json
import os
import re
import shutil
import signal
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from studio import Refused, Studio, read_json, write_json

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("RECORDER_ROOT", "")
VOLUME = os.environ.get("RECORDER_VOLUME", "")
PORT = int(os.environ.get("RECORDER_PORT", "8771"))
MAX_VIDEO = 8 << 30
MAX_META = 64 << 20
SPARE = 1 << 30  # never fill the disk to the last byte
VIDEO_TYPES = {"video/webm": "webm", "video/mp4": "mp4", "video/x-matroska": "mkv", "video/quicktime": "mov"}
TAKE_ID = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}(-[a-z0-9-]+)?$")
SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
ASSETS = os.path.join(HERE, "..", "assets")
FILES = {
	"/": (HERE, "index.html"), "/index.html": (HERE, "index.html"), "/studio": (HERE, "studio.html"), "/style.css": (HERE, "style.css"),
	"/logo.svg": (ASSETS, "logo.svg"), "/favicon-16.png": (ASSETS, "icons/web/favicon-16.png"), "/favicon-32.png": (ASSETS, "icons/web/favicon-32.png"),
	"/apple-touch-icon-180.png": (ASSETS, "icons/web/apple-touch-icon-180.png"),
}
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
	".webm": "video/webm", ".mp4": "video/mp4", ".mkv": "video/x-matroska", ".mov": "video/quicktime"}
STUDIO = None  # made by main()


def slug(text, fallback=""):
	s = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:40].strip("-")
	return s or fallback


def storage():
	"""The folder takes go in. Never a stand-in for a volume that is not there."""
	if VOLUME and not os.path.ismount(VOLUME):
		raise Refused(503, "the drive for the takes is not mounted on the recorder's computer")
	os.makedirs(ROOT, exist_ok=True)
	return ROOT


def take_dir(project, take, must_exist=True):
	if not SLUG.match(project) or len(project) > 40 or not TAKE_ID.match(take) or len(take) > 64:
		raise Refused(400, "bad project or take name")
	folder = os.path.join(storage(), project, take)
	if must_exist and not os.path.isdir(folder):
		raise Refused(404, "no such take")
	return folder


def varlen(n):
	out = [n & 0x7F]
	n >>= 7
	while n:
		out.append((n & 0x7F) | 0x80)
		n >>= 7
	return bytes(reversed(out))


def write_mid(path, events):
	"""A one-track MIDI file of the channel messages, 1 tick = 1 ms. Returns how many."""
	notes = []
	for ms, _port, data in events:
		if not isinstance(data, list) or not data or not all(isinstance(b, int) and 0 <= b <= 255 for b in data):
			continue
		status = data[0]
		if not 0x80 <= status <= 0xEF or ms < 0:
			continue
		need = 2 if status & 0xF0 in (0xC0, 0xD0) else 3
		if len(data) != need or any(b > 127 for b in data[1:]):
			continue
		notes.append((int(round(ms)), bytes(data)))
	if not notes:
		return 0
	notes.sort(key=lambda n: n[0])
	track = bytearray(b"\x00\xff\x51\x03\x07\xa1\x20")  # 500000 us a beat, 500 ticks a beat
	last = 0
	for tick, data in notes:
		track += varlen(tick - last) + data
		last = tick
	track += b"\x00\xff\x2f\x00"
	with open(path, "wb") as f:
		f.write(b"MThd" + (6).to_bytes(4, "big") + (0).to_bytes(2, "big") + (1).to_bytes(2, "big") + (500).to_bytes(2, "big"))
		f.write(b"MTrk" + len(track).to_bytes(4, "big") + bytes(track))
	return len(notes)


def list_projects():
	root = storage()
	out = []
	for name in sorted(os.listdir(root)):
		folder = os.path.join(root, name)
		if SLUG.match(name) and os.path.isdir(folder):
			takes = [t for t in os.listdir(folder) if TAKE_ID.match(t) and os.path.exists(os.path.join(folder, t, "take.json"))]
			out.append({"name": name, "takes": len(takes)})
	return out


def list_takes(project):
	if not SLUG.match(project):
		raise Refused(400, "bad project name")
	folder = os.path.join(storage(), project)
	out = []
	if os.path.isdir(folder):
		for name in sorted(os.listdir(folder), reverse=True):
			meta = read_json(os.path.join(folder, name, "take.json")) if TAKE_ID.match(name) else None
			if meta:
				out.append({"id": name, "seconds": meta.get("seconds"), "bytes": meta.get("bytes"),
					"presses": meta.get("midi_messages", 0), "video": meta.get("video")})
	return out[:30]


class Handler(BaseHTTPRequestHandler):
	protocol_version = "HTTP/1.1"
	server_version = "Recorder"

	def log_message(self, fmt, *args):
		sys.stderr.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), fmt % args))

	def reply(self, status, body, kind="application/json"):
		data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
		self.send_response(status)
		self.send_header("Content-Type", kind)
		self.send_header("Content-Length", str(len(data)))
		self.send_header("Cache-Control", "no-store")
		self.send_header("X-Content-Type-Options", "nosniff")
		if kind.startswith("text/html"):
			self.send_header("X-Frame-Options", "DENY")
			self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
				"media-src 'self' blob:; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'")
		self.end_headers()
		if self.command != "HEAD":
			self.wfile.write(data)

	def send_file(self, path, download=None):
		"""A file, or the part of it the browser asked for (it seeks in a video that way)."""
		with open(path, "rb") as f:
			size = os.fstat(f.fileno()).st_size
			first, last, status = 0, size - 1, 200
			want = re.match(r"^bytes=(\d*)-(\d*)$", self.headers.get("Range", "").strip())
			if want and (want.group(1) or want.group(2)):
				if want.group(1):
					first, last = int(want.group(1)), min(int(want.group(2) or last), last)
				else:
					first = max(0, size - int(want.group(2)))
				if first > last:
					self.send_response(416)
					self.send_header("Content-Range", "bytes */%d" % size)
					self.send_header("Content-Length", "0")
					self.end_headers()
					return
				status = 206
			self.send_response(status)
			self.send_header("Content-Type", TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream"))
			self.send_header("Content-Length", str(last - first + 1))
			self.send_header("Accept-Ranges", "bytes")
			if status == 206:
				self.send_header("Content-Range", "bytes %d-%d/%d" % (first, last, size))
			if download:
				self.send_header("Content-Disposition", "attachment; filename=\"%s\"" % download)
			self.send_header("Cache-Control", "no-cache")
			self.send_header("X-Content-Type-Options", "nosniff")
			self.end_headers()
			if self.command == "HEAD":
				return
			f.seek(first)
			left = last - first + 1
			try:
				while left:
					chunk = f.read(min(left, 1 << 18))
					if not chunk:
						break
					self.wfile.write(chunk)
					left -= len(chunk)
			except ConnectionError:  # the browser has enough of it, or moved on
				left = 1
			if left:
				self.close_connection = True

	def body(self, limit=1 << 18):
		data = self.rfile.read(self.length(limit))
		try:
			return json.loads(data.decode("utf-8") or "{}")
		except ValueError:
			raise Refused(400, "that request could not be read")

	def length(self, limit):
		try:
			n = int(self.headers.get("Content-Length", ""))
		except ValueError:
			raise Refused(411, "the upload needs a length")
		if n < 0 or n > limit:
			raise Refused(413, "too big")
		return n

	def own_page(self):
		"""Only the recorder page itself may write: a page on another site cannot post here."""
		origin = self.headers.get("Origin")
		if not origin or urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
			raise Refused(403, "not from the recorder page")

	def handle_one(self, work):
		try:
			work()
		except Refused as e:
			self.close_connection = True  # a refused upload's body is not read
			self.reply(e.status, {"error": str(e)})
		except Exception as e:  # noqa: BLE001 - one bad request must not stop the server
			self.log_message("error: %r", e)
			self.close_connection = True
			self.reply(500, {"error": "the recorder hit a problem storing that"})

	def do_GET(self):
		self.handle_one(self.get)

	do_HEAD = do_GET

	def do_POST(self):
		self.handle_one(self.post)

	def do_PUT(self):
		self.handle_one(self.put)

	def do_DELETE(self):
		self.handle_one(self.delete)

	def get(self):
		url = urllib.parse.urlsplit(self.path)
		query = urllib.parse.parse_qs(url.query, keep_blank_values=True)
		parts = url.path.strip("/").split("/")
		if url.path in FILES:
			path = os.path.join(*FILES[url.path])
			if not os.path.isfile(path):
				raise Refused(404, "not found")
			with open(path, "rb") as f:
				self.reply(200, f.read(), TYPES[os.path.splitext(path)[1]])
		elif url.path == "/api/projects":
			self.reply(200, {"projects": list_projects()})
		elif url.path == "/api/takes":
			self.reply(200, {"takes": list_takes(query.get("project", [""])[0])})
		elif url.path == "/api/studio":
			self.reply(200, STUDIO.about())
		elif url.path == "/api/jobs":
			self.reply(200, {"jobs": STUDIO.list_jobs()})
		elif parts[:2] == ["api", "takes"] and len(parts) == 4:
			self.reply(200, STUDIO.describe(*parts[2:4]))
		elif parts[:2] == ["api", "takes"] and len(parts) == 5 and parts[4] == "video":
			self.send_file(STUDIO.video_file(*parts[2:4]))
		elif parts[:2] == ["api", "takes"] and len(parts) == 6 and parts[4] == "clicks":
			self.send_file(STUDIO.sheet(parts[2], parts[3], parts[5]))
		elif parts[:2] == ["api", "takes"] and len(parts) == 6 and parts[4] == "renders":
			self.send_file(STUDIO.render_file(parts[2], parts[3], parts[5]), "%s-%s.mp4" % (parts[2], parts[5]) if "download" in query else None)
		else:
			raise Refused(404, "not found")

	def post(self):
		self.own_page()
		path = urllib.parse.urlsplit(self.path).path
		parts = path.strip("/").split("/")
		if parts[:2] == ["api", "takes"] and len(parts) == 5 and parts[4] in ("find", "renders"):
			body = self.body()
			self.reply(202, STUDIO.add_find(*parts[2:4]) if parts[4] == "find" else STUDIO.add_render(parts[2], parts[3], body))
			return
		if parts[:2] == ["api", "jobs"] and len(parts) == 4 and parts[3] == "cancel":
			self.body()
			self.reply(200, STUDIO.cancel(parts[2]))
			return
		if path != "/api/takes":
			raise Refused(404, "not found")
		body = json.loads(self.rfile.read(self.length(4096)).decode("utf-8") or "{}")
		project = slug(body.get("project"), "unsorted")
		name = slug(body.get("name"))
		take = time.strftime("%Y-%m-%d-%H%M%S") + ("-" + name if name else "")
		folder = take_dir(project, take, must_exist=False)
		n = 1
		while os.path.exists(folder):  # two takes in one second
			n += 1
			take = time.strftime("%Y-%m-%d-%H%M%S") + "-" + (name + "-" if name else "") + str(n)
			folder = take_dir(project, take, must_exist=False)
		os.makedirs(folder)
		self.reply(201, {"project": project, "id": take, "path": "takes/%s/%s" % (project, take)})

	def put(self):
		self.own_page()
		parts = urllib.parse.urlsplit(self.path).path.strip("/").split("/")
		if len(parts) != 5 or parts[:2] != ["api", "takes"] or parts[4] not in ("video", "meta", "presses"):
			raise Refused(404, "not found")
		if parts[4] == "presses":
			self.reply(200, {"presses": STUDIO.save_presses(parts[2], parts[3], self.body())})
			return
		folder = take_dir(parts[2], parts[3])
		if os.path.exists(os.path.join(folder, "take.json")):
			raise Refused(409, "that take is already stored")
		if parts[4] == "video":
			self.put_video(folder)
		else:
			self.put_meta(folder)

	def delete(self):
		self.own_page()
		parts = urllib.parse.urlsplit(self.path).path.strip("/").split("/")
		if len(parts) != 6 or parts[:2] != ["api", "takes"] or parts[4] != "renders":
			raise Refused(404, "not found")
		STUDIO.delete_render(parts[2], parts[3], parts[5])
		self.reply(200, {"deleted": parts[5]})

	def put_video(self, folder):
		ext = VIDEO_TYPES.get(self.headers.get("Content-Type", "").split(";")[0].strip().lower())
		if not ext:
			raise Refused(415, "not a video the recorder knows")
		left = total = self.length(MAX_VIDEO)
		if shutil.disk_usage(folder).free < total + SPARE:
			raise Refused(507, "the takes folder is too full for this take")
		path = os.path.join(folder, "take." + ext)
		with open(path + ".part", "wb") as f:
			while left:
				chunk = self.rfile.read(min(left, 1 << 20))
				if not chunk:
					break
				f.write(chunk)
				left -= len(chunk)
		if left:
			os.remove(path + ".part")
			raise Refused(400, "the upload stopped early")
		os.replace(path + ".part", path)
		self.reply(200, {"video": "take." + ext, "bytes": total})

	def put_meta(self, folder):
		body = json.loads(self.rfile.read(self.length(MAX_META)).decode("utf-8"))
		if not isinstance(body, dict):
			raise Refused(400, "bad take description")
		video = next((n for n in sorted(os.listdir(folder)) if n.startswith("take.") and n.rsplit(".", 1)[1] in VIDEO_TYPES.values()), None)
		if not video:
			raise Refused(409, "the video has not arrived")
		midi = body.pop("midi", None) or {}
		events = [e for e in midi.get("events", []) if isinstance(e, list) and len(e) == 3 and isinstance(e[0], (int, float))]
		count = write_mid(os.path.join(folder, "take.mid"), events)
		if events or midi.get("clock"):
			write_json(os.path.join(folder, "take.midi.json"), {"about": "ms from the start of the video; events are [ms, input, bytes]",
				"inputs": midi.get("inputs", []), "events": events, "clock": midi.get("clock", {})})
		body.update({"video": video, "bytes": os.path.getsize(os.path.join(folder, video)), "midi_messages": count,
			"stored": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
		write_json(os.path.join(folder, "take.json"), body)  # last: its presence says the take is whole
		self.reply(200, {"stored": True, "midi_messages": count})


def root_problem():
	"""Why takes cannot go in ROOT, or None. In this repository they could end up in Git."""
	if not ROOT:
		return "set RECORDER_ROOT to the folder the takes go in"
	repo = HERE
	while not os.path.exists(os.path.join(repo, ".git")):
		if os.path.dirname(repo) == repo:
			return None
		repo = os.path.dirname(repo)
	folder = os.path.realpath(ROOT)
	while True:
		if os.path.exists(folder) and os.path.samefile(folder, repo):
			return "RECORDER_ROOT is inside this repository: takes must stay out of it"
		if os.path.dirname(folder) == folder:
			return None
		folder = os.path.dirname(folder)


def stop(signum, frame):
	raise KeyboardInterrupt


def main():
	global STUDIO
	problem = root_problem()
	if problem:
		sys.exit("recorder: " + problem)
	signal.signal(signal.SIGTERM, stop)
	STUDIO = Studio(take_dir, HERE)
	server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
	server.daemon_threads = True
	sys.stderr.write("recorder on 127.0.0.1:%d, takes in %s\n" % (PORT, ROOT))
	try:
		server.serve_forever()
	except KeyboardInterrupt:
		pass
	finally:
		STUDIO.close()


if __name__ == "__main__":
	main()
