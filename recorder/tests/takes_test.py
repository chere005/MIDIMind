"""A take that is being sent is never lost, cut short or mixed up on the server:  python tests/takes_test.py

The server runs inside this test, so a full disk and a silent connection can be played. Takes are made-up bytes.
"""
import errno
import http.client
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import recorder

failures = []


def check(name, ok, detail=""):
	print("%s  %s%s" % ("ok  " if ok else "FAIL", name, "  " + str(detail) if detail and not ok else ""))
	if not ok:
		failures.append(name)


box = tempfile.mkdtemp(prefix="midimind-takes-")
recorder.ROOT, recorder.VOLUME = os.path.join(box, "takes"), ""
recorder.STALL = 0.7  # seconds without a byte before an upload is given up
server = ThreadingHTTPServer(("127.0.0.1", 0), recorder.Handler)
server.daemon_threads = True
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
log, sys.stderr = sys.stderr, io.StringIO()
VIDEO = bytes(range(256)) * 4000


def ask(method, path, body=None, kind="video/webm"):
	c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
	try:
		c.request(method, path, body if isinstance(body, bytes) or body is None else json.dumps(body), {"Origin": "http://127.0.0.1:%d" % port, "Content-Type": kind})
		r = c.getresponse()
		data = r.read()
		return r.status, json.loads(data) if data else None
	finally:
		c.close()


def begin(path, length, part):
	"""An upload that sends only `part` of the length it announced; the connection stays open."""
	s = socket.create_connection(("127.0.0.1", port), timeout=20)
	s.sendall(("PUT %s/video HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nOrigin: http://127.0.0.1:%d\r\nContent-Type: video/webm\r\nContent-Length: %d\r\n\r\n" % (path, port, port, length)).encode() + part)
	return s


def new(name="", **more):
	status, made = ask("POST", "/api/takes", dict({"project": "demo", "name": name}, **more))
	return "/api/takes/%s/%s" % (made["project"], made["id"]), os.path.join(recorder.ROOT, made["project"], made["id"])


def until(ready, seconds=5):
	end = time.time() + seconds
	while time.time() < end and not ready():
		time.sleep(0.02)
	return ready()


def meta(key="k1", size=len(VIDEO), events=1):
	return {"seconds": 3, "key": key, "bytes": size, "midi": {"inputs": {"a": "Test"}, "events": [[100 * n, "a", [176, 31, 127]] for n in range(events)]}}


def read(folder, name="take.webm"):
	with open(os.path.join(folder, name), "rb") as f:
		return f.read()


try:
	# ---- an upload that breaks off
	path, folder = new("cut")
	check("nothing has arrived yet, and the server says so", ask("GET", path + "/upload") == (200, {"stored": False, "key": None, "video": None, "bytes": None}), ask("GET", path + "/upload"))
	s = begin(path, len(VIDEO), VIDEO[:5000])
	check("the upload is under way", until(lambda: os.listdir(folder)))
	s.close()
	check("a broken upload leaves nothing behind", until(lambda: not os.listdir(folder)), os.listdir(folder))
	s = begin(path, len(VIDEO), VIDEO[:5000])
	check("a connection gone silent is given up, and leaves nothing behind", until(lambda: os.listdir(folder)) and until(lambda: not os.listdir(folder)), os.listdir(folder))
	s.close()
	check("without its video a take is not called stored", ask("PUT", path + "/meta", meta())[0] == 409 and os.listdir(folder) == [], os.listdir(folder))

	# ---- trying again
	left = os.path.join(folder, "take.webm.old.part")
	with open(left, "wb") as f:  # as a server that was switched off leaves it
		f.write(b"x")
	slow = begin(path, len(VIDEO), VIDEO[:5000])
	until(lambda: len(os.listdir(folder)) == 1 and not os.path.exists(left))
	status, answer = ask("PUT", path + "/video", VIDEO)
	check("a second try beside a first one that hangs arrives whole", status == 200 and answer["bytes"] == len(VIDEO) and read(folder) == VIDEO, (status, answer))
	check("the server says what has arrived", ask("GET", path + "/upload")[1] == {"stored": False, "key": None, "video": "take.webm", "bytes": len(VIDEO)}, ask("GET", path + "/upload"))
	check("a leftover of an earlier try is cleared away", not os.path.exists(left))
	status, answer = ask("PUT", path + "/meta", meta(size=len(VIDEO) + 1))
	check("a video of another size than was recorded is not called stored", status == 409 and not os.path.exists(os.path.join(folder, "take.json")), (status, answer))
	status, first = ask("PUT", path + "/meta", meta(events=3))
	check("the answer says what was stored", status == 200 and first == {"stored": True, "bytes": len(VIDEO), "midi_events": 3, "midi_messages": 3}, (status, first))
	stored = read(folder, "take.json")
	check("asked again after a lost answer, it says so again", ask("PUT", path + "/meta", meta(events=3)) == (200, first) and read(folder, "take.json") == stored, ask("PUT", path + "/meta", meta(events=3)))
	check("the server knows whose take it stored", ask("GET", path + "/upload")[1] == {"stored": True, "key": "k1", "video": "take.webm", "bytes": len(VIDEO)}, ask("GET", path + "/upload"))
	check("another take cannot replace a stored one", ask("PUT", path + "/meta", meta(key="k2"))[0] == 409 and ask("PUT", path + "/meta", {"seconds": 1})[0] == 409 and ask("PUT", path + "/video", b"other")[0] == 409
		and read(folder) == VIDEO and read(folder, "take.json") == stored)
	slow.close()

	# ---- an upload that ends after the take was stored by another
	path, folder = new("late")
	late = begin(path, len(VIDEO), b"\0" * 5000)
	until(lambda: os.listdir(folder))
	ask("PUT", path + "/video", VIDEO)
	ask("PUT", path + "/meta", meta())
	late.sendall(b"\0" * (len(VIDEO) - 5000))
	late.recv(1000)
	late.close()
	check("an upload that ends late does not replace the stored video", read(folder) == VIDEO and until(lambda: not [n for n in os.listdir(folder) if n.endswith(".part")]), os.listdir(folder))

	# ---- two takes with the same name
	made, lock = [], threading.Barrier(12)

	def one():
		lock.wait()
		made.append(ask("POST", "/api/takes", {"project": "same", "name": "Same name"}))
	threads = [threading.Thread(target=one) for _ in range(12)]
	[t.start() for t in threads]
	[t.join() for t in threads]
	check("takes with one name in one second each get a folder", [m[0] for m in made] == [201] * 12 and len({m[1]["id"] for m in made}) == 12 == len(os.listdir(os.path.join(recorder.ROOT, "same"))), made)

	# ---- a full disk
	usage, free = shutil.disk_usage, []
	recorder.shutil.disk_usage = lambda p: type("U", (), {"free": free[0]})
	free[:] = [recorder.SPARE + 1000]
	status, answer = ask("POST", "/api/takes", {"project": "full", "name": "", "bytes": 1001})
	check("a take that does not fit is refused before it is sent", status == 507 and "full" in answer["error"] and not os.path.exists(os.path.join(recorder.ROOT, "full", "x")), (status, answer))
	check("so is one that is larger than the server takes", ask("POST", "/api/takes", {"project": "full", "name": "", "bytes": recorder.MAX_VIDEO + 1})[0] == 413)
	check("one that fits is not", ask("POST", "/api/takes", {"project": "full", "name": "", "bytes": 1000})[0] == 201)
	recorder.shutil.disk_usage = usage

	class Full(io.FileIO):
		"""A file on a disk with room for 3000 more bytes."""
		def write(self, data):
			if self.tell() + len(data) > 3000:
				raise OSError(errno.ENOSPC, "No space left on device")
			return io.FileIO.write(self, data)
	path, folder = new("full")
	recorder.open = lambda p, mode="r", **k: Full(p, mode.replace("b", "")) if "w" in mode or "x" in mode else open(p, mode, **k)
	status, answer = ask("PUT", path + "/video", VIDEO)
	check("a disk that fills up on the way is said in plain words, and nothing is left", status == 507 and "full" in answer["error"] and os.listdir(folder) == [], (status, answer, os.listdir(folder)))
	del recorder.open
	ask("PUT", path + "/video", VIDEO)
	import studio
	studio.open = lambda p, mode="r", **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")) if "w" in mode else open(p, mode, **k)
	status, answer = ask("PUT", path + "/meta", meta())
	del studio.open
	check("a disk too full for the description does not make the take whole", status == 507 and ask("GET", path + "/upload")[1]["stored"] is False, (status, answer))
	check("and it can be sent again when there is room", ask("PUT", path + "/meta", meta())[0] == 200 and ask("GET", path + "/upload")[1]["stored"] is True)

	# ---- the rest
	check("an empty video is refused", ask("PUT", new("empty")[0] + "/video", b"")[0] == 400)
	path, folder = new("old page")
	check("a page from before this still gets its take stored", ask("PUT", path + "/video", VIDEO)[0] == 200 and ask("PUT", path + "/meta", {"seconds": 3, "midi": {}})[1]["stored"] is True and read(folder) == VIDEO)
	gone, folder = new("gone")
	os.rmdir(folder)
	check("a take folder that is gone is said to be gone", ask("GET", gone + "/upload")[0] == 404 and ask("PUT", gone + "/video", b"x")[0] == 404)
	server.shutdown()
finally:
	said, sys.stderr = sys.stderr.getvalue(), log
	shutil.rmtree(box, ignore_errors=True)
check("no request ended in a traceback", "Traceback" not in said, said[-1500:])

print("\n%s" % ("all passed" if not failures else "%d failed: %s" % (len(failures), ", ".join(failures))))
sys.exit(1 if failures else 0)
