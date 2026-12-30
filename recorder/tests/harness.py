"""A recorder on a spare port, with its own throwaway takes, cache and a stand-in for the renderer."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.append(os.path.join(REPO, "video"))
from footlib import run  # for the tests: ffmpeg, saying why when it fails


def free_port():
	with socket.socket() as s:  # the system gives each asker another one, so tests can run side by side
		s.bind(("127.0.0.1", 0))
		return s.getsockname()[1]


class Server:
	def __init__(self, **env):
		self.box = tempfile.mkdtemp(prefix="midimind-recorder-")
		self.root, self.cache, self.video = (os.path.join(self.box, n) for n in ("takes", "cache", "video"))
		os.makedirs(self.root)
		os.makedirs(os.path.join(self.video, "config"))
		shutil.copy(os.path.join(REPO, "video", "footlib.py"), self.video)
		for name in ("controller.json", "style.json"):
			shutil.copy(os.path.join(REPO, "video", "config", name), os.path.join(self.video, "config"))
		shutil.copy(os.path.join(HERE, "stub_make.py"), os.path.join(self.video, "make.py"))
		self.port = free_port()
		self.url = "http://127.0.0.1:%d" % self.port
		self.log = open(os.path.join(self.box, "server.log"), "w+")
		self.child = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(HERE), "recorder.py")], stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
			env=dict(os.environ, RECORDER_ROOT=self.root, RECORDER_PORT=str(self.port), MIDIMIND_VIDEO=self.video,
				MIDIMIND_CACHE=self.cache, MIDIMIND_PYTHON=sys.executable, PYTHONDONTWRITEBYTECODE="1", STUB_CALLS=os.path.join(self.box, "calls.txt"), **env), creationflags=NO_WINDOW)
		for _ in range(100):
			try:
				self.get("/api/projects")
				if self.child.poll() is not None:  # another server answered
					break
				return
			except OSError:
				time.sleep(0.05)
		raise SystemExit("the test server did not start: " + self.output())

	def output(self):
		self.log.flush()
		with open(self.log.name) as f:
			return f.read()

	def ask(self, method, path, body=None, origin=True, headers=None):
		"""(status, headers, bytes)"""
		h = dict(headers or {})
		if origin:
			h["Origin"] = self.url if origin is True else origin
		data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
		try:
			with urllib.request.urlopen(urllib.request.Request(self.url + path, data=data, method=method, headers=h), timeout=20) as r:
				return r.status, dict(r.headers), r.read()
		except urllib.error.HTTPError as e:
			with e:
				return e.code, dict(e.headers), e.read()

	def get(self, path):
		return json.loads(self.ask("GET", path, origin=False)[2])

	def send(self, method, path, body=None):
		"""(status, answer)"""
		status, _, data = self.ask(method, path, {} if body is None else body)
		return status, json.loads(data)

	def wait(self, job, states=("done", "failed", "cancelled"), seconds=20):
		end = time.time() + seconds
		while time.time() < end:
			j = next(j for j in self.get("/api/jobs")["jobs"] if j["id"] == job)
			if j["state"] in states:
				return j
			time.sleep(0.05)
		raise SystemExit("job %s is still %s" % (job, j["state"]))

	def close(self):
		self.child.terminate()
		code = self.child.wait(20)
		self.log.close()
		shutil.rmtree(self.box, ignore_errors=True)
		return code
