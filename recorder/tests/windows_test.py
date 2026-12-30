"""No script may open a console window on Windows:  python tests/windows_test.py

Windows gives a console program a new window when its parent has none, once for every program started,
unless the parent passes CREATE_NO_WINDOW. So every Python file here says
	NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
and passes creationflags=NO_WINDOW, alone or joined to other flags with |, wherever it starts a process.
Without a window what the program prints is lost, so both its stdout and its stderr must go somewhere.
What cannot pass the flag (os.system and the like) is refused, and so is what would hide a call from
this test: other names for these modules and functions, and code made while running. It reads the code
and runs none of it.

It cannot see libraries that start processes themselves (Playwright in studio_test.py, browser_test.py and
loss_test.py, and whatever build123d or Blender do), so those tests belong on a Mac. Nor can it see code in a string
that is put together or kept in a variable first, in an f-string, or that is a single statement; a module
reached through another one's attributes or sys.modules; C functions called through ctypes; or programs
in other languages.
"""
import ast
import os
import re
import subprocess
import sys

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STARTERS = {"subprocess": ("run", "Popen", "call", "check_call", "check_output"), "asyncio": ("create_subprocess_exec", "create_subprocess_shell")}
FLAGLESS = {"subprocess": ("getoutput", "getstatusoutput"), "os": ("system", "popen", "startfile", "spawn", "posix_spawn", "exec", "fork")}  # and what starts with these
WATCHED = ("subprocess", "asyncio", "os")
REFUSED = ("multiprocessing", "pty", "webbrowser", "posix", "nt")  # modules that start processes without the flag, or are os under another name
DEFINITION = ast.dump(ast.parse('NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)').body[0])


def say(line):
	"""Print, also where a name cannot be shown, and where there is no output at all."""
	code = getattr(sys.stdout, "encoding", None) or "utf-8"
	print(line.encode(code, "backslashreplace").decode(code))


def starts(module, name):
	return name in STARTERS.get(module, ()) or name.startswith(FLAGLESS.get(module, ("\0",)))


def flagged(value):
	"""NO_WINDOW, or flags joined with | that have it. Two others would switch it off; a bare number does not say what it is."""
	parts, flags = [value], []
	while parts:
		part = parts.pop()
		if isinstance(part, ast.BinOp) and isinstance(part.op, ast.BitOr):
			parts += [part.left, part.right]
		else:
			flags.append("a number" if isinstance(part, ast.Constant) else ast.dump(part))
	return ast.dump(ast.parse("NO_WINDOW", mode="eval").body) in flags and not any(w in f for f in flags for w in ("a number", "DETACHED_PROCESS", "CREATE_NEW_CONSOLE"))


def redirected(call, name):
	"""Whether both stdout and stderr go somewhere other than the parent's own."""
	given = {k.arg: k.value for k in call.keywords}
	if isinstance(given.get("capture_output"), ast.Constant) and given["capture_output"].value is True:
		return True

	def goes(stream):
		value = given.get(stream)
		own = isinstance(value, ast.Constant) or isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == "sys"  # None, 1, sys.stdout
		return value is not None and not own
	return goes("stderr") and (goes("stdout") or name == "check_output" and "stdout" not in given)


def scripts(call):
	"""The strings among a call's arguments, also in a list, or before a % or .format: (line, text)."""
	look = list(call.args) + [k.value for k in call.keywords]
	if isinstance(call.func, ast.Attribute) and call.func.attr == "format":
		look.append(call.func.value)
	while look:
		node = look.pop()
		if isinstance(node, (ast.List, ast.Tuple)):
			look += node.elts
		elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod) and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
			yield node.left.lineno, re.sub(r"%[rsd]", "0", node.left.value).replace("%%", "%")
		elif isinstance(node, ast.Constant) and isinstance(node.value, str):
			yield node.lineno, node.value


def find(name, code):
	"""What is wrong with a Python file, as lines of text."""
	try:
		tree = ast.parse(code)
	except (SyntaxError, ValueError) as e:
		return ["%s:%s: cannot be read as Python: %s" % (name, getattr(e, "lineno", None) or 1, e)]
	return ["%s:%d: %s" % (name, line, what) for line, what in sorted(set(look(tree)))]


def look(tree):
	"""(line, what is wrong) in parsed code."""
	out, called, plain, used = [], {}, set(), None

	def watched(node):
		return isinstance(node, ast.Name) and node.id in WATCHED

	for node in ast.walk(tree):
		if isinstance(node, ast.Call):
			called[id(node.func)] = node
			if isinstance(node.func, ast.Name) and node.func.id in ("getattr", "hasattr") and node.args and watched(node.args[0]):
				plain.add(id(node.args[0]))
		elif isinstance(node, ast.Attribute):
			plain.add(id(node.value))
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			for a in node.names:
				module = a.name.split(".")[0]
				if module in WATCHED and a.asname:
					out.append((node.lineno, "%s under another name" % a.name))
				if module in REFUSED:
					out.append((node.lineno, "%s starts processes without the flag" % a.name))
		elif isinstance(node, ast.ImportFrom):
			module = (node.module or "").split(".")[0]
			for a in node.names:
				if module == "subprocess" or a.name == "*" and module in WATCHED or starts(module, a.name):
					out.append((node.lineno, "from %s import %s: use %s.%s" % (module, a.name, module, a.name)))
				if module in REFUSED or a.name == "ProcessPoolExecutor":
					out.append((node.lineno, "%s.%s starts processes without the flag" % (module, a.name)))
		elif isinstance(node, ast.Name):
			if watched(node) and isinstance(node.ctx, ast.Load) and id(node) not in plain:
				out.append((node.lineno, "%s handed on, which can give it another name" % node.id))
			elif node.id == "ProcessPoolExecutor":
				out.append((node.lineno, "ProcessPoolExecutor starts processes without the flag"))
		elif isinstance(node, ast.Attribute):
			if node.attr in ("ProcessPoolExecutor", "subprocess_exec", "subprocess_shell"):
				out.append((node.lineno, "%s starts processes without the flag" % node.attr))
			if watched(node.value):
				module, what = node.value.id, "%s.%s" % (node.value.id, node.attr)
				if node.attr == "__dict__":
					out.append((node.lineno, "%s hides what is called" % what))
				elif node.attr.startswith(FLAGLESS.get(module, ("\0",))):
					out.append((node.lineno, "%s cannot pass creationflags: use subprocess.run" % what))
				elif node.attr in STARTERS.get(module, ()):
					call = called.get(id(node))
					if call is None:
						out.append((node.lineno, "%s under another name" % what))
						continue
					if any(k.arg == "creationflags" and flagged(k.value) for k in call.keywords):
						used = used or node.lineno
					else:
						out.append((node.lineno, "%s without creationflags=NO_WINDOW" % what))
					if not redirected(call, node.attr):
						out.append((node.lineno, "%s without both stdout and stderr redirected" % what))
		elif isinstance(node, ast.Call):
			first, second = (node.args + [None, None])[:2]
			word = node.func.id if isinstance(node.func, ast.Name) else node.func.attr if isinstance(node.func, ast.Attribute) else ""
			built_in = isinstance(node.func, ast.Name) or isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "builtins"
			if word == "getattr" and built_in and watched(first) and not (isinstance(second, ast.Constant) and isinstance(second.value, str) and not starts(first.id, second.value) and second.value != "__dict__"):
				out.append((node.lineno, "getattr(%s, ...) hides what is called" % first.id))
			if word in ("__import__", "import_module") and not (isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value.split(".")[0] not in WATCHED + REFUSED):
				out.append((node.lineno, "%s hides which module it is" % word))
			if word in ("exec", "eval", "compile") and built_in:
				out.append((node.lineno, "%s runs code that this test cannot read" % word))
			for line, text in scripts(node):
				if not any(w in text for w in WATCHED + REFUSED):
					continue
				try:
					inner = ast.parse(text)
				except (SyntaxError, ValueError):
					continue
				if len(inner.body) > 1 and any(a.name.split(".")[0] in WATCHED + REFUSED for n in ast.walk(inner) if isinstance(n, (ast.Import, ast.ImportFrom))
						for a in (n.names if isinstance(n, ast.Import) else [ast.alias(n.module or "", None)])):
					out += [(line + l - 1, "in a string: " + what) for l, what in look(inner)]
	given = [ast.dump(n) for n in tree.body if isinstance(n, ast.Assign)].count(DEFINITION)
	named = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "NO_WINDOW" and isinstance(n.ctx, ast.Store)]
	if used and (given != 1 or len(named) != 1):
		out.append((used, 'NO_WINDOW has to be set once, at the top: NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)'))
	return out


# It has to be able to find what it looks for, and to leave the rest alone. Each bad sample comes with a word of what is to be said.
TOP = 'import asyncio, os, subprocess, sys\nNO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)\n'
FLAG, BOTH, OTHER = "without creationflags", "without both", "another name"
bad = [(TOP + code, word) for word, codes in (
	(FLAG, ("subprocess.run(['git'], capture_output=True)", "subprocess.Popen(['git'], text=True)", "subprocess.call(['git'])", "subprocess.check_call(['git'])", "x = subprocess.check_output(['git']).decode()",
		"def f(**more):\n\treturn subprocess.run(['git'], **more)", "subprocess.run(['git'], **{'creationflags': NO_WINDOW})", "async def f():\n\tawait asyncio.create_subprocess_exec('git')", "async def f():\n\tawait asyncio.create_subprocess_shell('git')",
		"subprocess.run(['git'], capture_output=True, creationflags=0)", "subprocess.run(['git'], capture_output=True, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)", "subprocess.run(['git'], capture_output=True, creationflags=NO_WINDOW & 1)",
		"subprocess.run(['git'], capture_output=True, creationflags=NO_WINDOW | subprocess.DETACHED_PROCESS)", "subprocess.run(['git'], capture_output=True, creationflags=NO_WINDOW | getattr(subprocess, 'DETACHED_PROCESS', 0))",
		"subprocess.run(['git'], capture_output=True, creationflags=NO_WINDOW | subprocess.CREATE_NEW_CONSOLE)", "subprocess.run(['git'], capture_output=True, creationflags=getattr(subprocess, 'CREATE_NEW_CONSOLE', 0) | NO_WINDOW)", "subprocess.run(['git'], capture_output=True, creationflags=NO_WINDOW | 16)")),
	(BOTH, ("subprocess.run(['git'], creationflags=NO_WINDOW)", "subprocess.run(['git'], stdout=subprocess.PIPE, creationflags=NO_WINDOW)", "subprocess.Popen(['git'], stderr=subprocess.STDOUT, creationflags=NO_WINDOW)", "subprocess.run(['git'], capture_output=False, creationflags=NO_WINDOW)",
		"subprocess.run(['git'], stdout=None, stderr=None, creationflags=NO_WINDOW)", "subprocess.run(['git'], stdout=sys.stdout, stderr=sys.stderr, creationflags=NO_WINDOW)", "subprocess.check_output(['git'], creationflags=NO_WINDOW)", "async def f():\n\tawait asyncio.create_subprocess_exec('git', creationflags=NO_WINDOW)")),
	("cannot pass", ("subprocess.getoutput('git')", "subprocess.getstatusoutput('git')", "os.system('git')", "os.popen('git')", "os.startfile('a.txt')", "os.spawnv(os.P_WAIT, 'git', ['git'])", "os.spawnlp(os.P_WAIT, 'git', 'git')", "os.posix_spawn('git', ['git'], {})", "os.execvp('git', ['git'])",
		"os.fork()", "os.forkpty()", "f = os.system")),
	(": use ", ("from subprocess import run", "from subprocess import Popen as P", "from subprocess import *", "from os import system", "from os import spawnv", "from os import fork", "from os import *", "from asyncio import create_subprocess_exec")),
	(OTHER, ("import subprocess as sp", "import os as o", "import asyncio as a", "run = subprocess.run", "x = subprocess", "x = os", "x = asyncio", "x, y = 1, subprocess", "x: object = os", "def f(sp=subprocess):\n\tpass", "f = lambda o=os: o", "print(vars(subprocess))", "(x := subprocess)")),
	("hides", ("getattr(subprocess, 'run')(['git'])", "getattr(os, 'system')('git')", "getattr(asyncio, 'create_subprocess_exec')", "name = 'run'\ngetattr(subprocess, name)", "getattr(os, 'sys' + 'tem')", "subprocess.__dict__['run']", "__import__('subprocess').run(['git'])", "__import__('o' + 's')",
		"import importlib\nimportlib.import_module('subprocess')", "from importlib import import_module\nimport_module('os')", "import importlib\nimportlib.import_module('multiprocessing')")),
	("without the flag", ("import multiprocessing", "import multiprocessing.pool as mp", "from multiprocessing import Process", "import pty", "import webbrowser", "from webbrowser import open", "import posix", "import nt", "from concurrent.futures import ProcessPoolExecutor", "import concurrent.futures\nconcurrent.futures.ProcessPoolExecutor()",
		"from concurrent import futures\nfutures.ProcessPoolExecutor()", "async def f(loop):\n\tawait loop.subprocess_exec(None, 'git')")),
	("cannot read", ("exec('x = 1')", "eval('1')", "compile('1', 'a', 'eval')", "import builtins\nbuiltins.exec('x = 1')")),
	("in a string", ("subprocess.run([sys.executable, '-c', 'import subprocess; subprocess.run([1])'], capture_output=True, creationflags=NO_WINDOW)", "subprocess.run([sys.executable, '-c', 'import os; os.chdir(%r); os.system(\"git\")' % 'a'], capture_output=True, creationflags=NO_WINDOW)",
		"f.write('import os\\nos.system(\"git\")\\n')", "f.write('import webbrowser\\nx = 1')")),
	("set once", ("NO_WINDOW = 0\nsubprocess.run(['git'], capture_output=True, creationflags=NO_WINDOW)",)),
	("cannot be read", ("def broken(:",))) for code in codes]
bad += [(code, "set once") for code in ("import subprocess\nsubprocess.run(['git'], capture_output=True, creationflags=NO_WINDOW)", "import subprocess\nNO_WINDOW = 0\nsubprocess.run(['git'], capture_output=True, creationflags=NO_WINDOW)")]
good = [TOP + code for code in (
	"subprocess.run(['git'], capture_output=True, creationflags=NO_WINDOW)", "subprocess.Popen(['git'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))",
	"subprocess.run(['git'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)", "with open('log', 'w') as f:\n\tsubprocess.run(['git'], stdout=f, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)", "subprocess.check_output(['git'], stderr=subprocess.STDOUT, creationflags=NO_WINDOW)",
	"def f(**more):\n\treturn subprocess.run(['git'], capture_output=True, creationflags=NO_WINDOW, **more)", "async def f():\n\tawait asyncio.create_subprocess_exec('git', stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, creationflags=NO_WINDOW)",
	"# os.system('git')\nprint(\"subprocess.run(['git'])\")", "try:\n\tpass\nexcept subprocess.TimeoutExpired:\n\tpass", "job.run()\nself.system('x')\nos.path.join('a', 'b')",
	"x = os.environ\nd = os.path\nx = getattr(os, 'O_BINARY', 0)\nhasattr(os, 'fork')", "getattr(msg, key)\ngetattr(tp, 'run')", "import re\nre.compile('a')\nmodel.eval()\nself.exec('x')", "import importlib.util\nimportlib.import_module('json')\n__import__('json')",
	"import concurrent.futures\nconcurrent.futures.ThreadPoolExecutor()", "subprocess.run([sys.executable, '-c', 'import os; print(os.getcwd())'], capture_output=True, creationflags=NO_WINDOW)", "print('import os is a line of Python; os.system is a function')")]
good += ["import subprocess\nsubprocess.PIPE", "from os import path\nfrom asyncio import sleep", "x = 1"]
wrong = ["the check missed a sample (%s): %r" % (word, code) for code, word in bad if not any(word in line for line in find("sample", code))] + ["something harmless was refused: %s in %r" % (line, code) for code in good for line in find("sample", code)]

env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # a hook of another repository would lead away from this one
listed = subprocess.run(["git", "-C", REPO, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "*.py"], check=True, stdin=subprocess.DEVNULL, capture_output=True, env=env, creationflags=NO_WINDOW).stdout
names = sorted({n for n in os.fsdecode(listed).split("\0") if n and os.path.isfile(os.path.join(REPO, n))})  # not those just deleted
for name in names:
	with open(os.path.join(REPO, name), "rb") as f:
		wrong += find(name, f.read())
for line in wrong:
	say("FAIL  " + line)
say("%d files looked at, %d problems" % (len(names), len(wrong)))
sys.exit(1 if wrong or not names else 0)
