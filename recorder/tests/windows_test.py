"""No script may open a console window on Windows:  python tests/windows_test.py

Windows gives a console program a new window when its parent has none, once for every program started,
unless the parent passes CREATE_NO_WINDOW. So every Python file here says
	NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
and passes creationflags=NO_WINDOW, alone or joined to other flags with |, wherever it starts a process.
What cannot pass it (os.system and the like) is refused, and so are other names for these functions,
which would hide a call from this test. It reads the code and runs none of it.
"""
import ast
import os
import subprocess
import sys

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STARTERS = {"subprocess": {"run", "Popen", "call", "check_call", "check_output"}, "asyncio": {"create_subprocess_exec", "create_subprocess_shell"}}
FLAGLESS = {"subprocess": ("getoutput", "getstatusoutput"), "os": ("system", "popen", "startfile", "spawn", "posix_spawn", "exec")}  # and what starts with these
DEFINITION = ast.dump(ast.parse('NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)').body[0])


def say(line):
	"""Print, also where a name cannot be shown, and where there is no output at all."""
	code = getattr(sys.stdout, "encoding", None) or "utf-8"
	print(line.encode(code, "backslashreplace").decode(code))


def flagged(value):
	"""NO_WINDOW, or flags joined with | that have it. DETACHED_PROCESS would switch it off."""
	parts, flags = [value], []
	while parts:
		part = parts.pop()
		if isinstance(part, ast.BinOp) and isinstance(part.op, ast.BitOr):
			parts += [part.left, part.right]
		else:
			flags.append(ast.dump(part))
	return ast.dump(ast.parse("NO_WINDOW", mode="eval").body) in flags and not any("DETACHED_PROCESS" in f for f in flags)


def find(name, code):
	"""What is wrong with a Python file, as lines of text."""
	try:
		tree = ast.parse(code)
	except (SyntaxError, ValueError) as e:
		return ["%s:%s: cannot be read as Python: %s" % (name, getattr(e, "lineno", None) or 1, e)]
	out, called, used = [], {}, None
	for node in ast.walk(tree):  # a call comes before the name it calls
		if isinstance(node, ast.Call):
			called[id(node.func)] = node
		elif isinstance(node, ast.Import):
			for a in node.names:
				if a.name.split(".")[0] in ("subprocess", "asyncio", "os") and a.asname:
					out.append((node.lineno, "%s under another name" % a.name))
		elif isinstance(node, ast.ImportFrom):
			module = (node.module or "").split(".")[0]
			for a in node.names:
				if module == "subprocess" or a.name == "*" and module in ("asyncio", "os") or a.name in STARTERS.get(module, ()) or a.name.startswith(FLAGLESS.get(module, ("\0",))):
					out.append((node.lineno, "from %s import %s: use %s.%s" % (module, a.name, module, a.name)))
		elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
			module, what = node.value.id, "%s.%s" % (node.value.id, node.attr)
			if node.attr.startswith(FLAGLESS.get(module, ("\0",))):
				out.append((node.lineno, "%s cannot pass creationflags: use subprocess.run" % what))
			elif node.attr in STARTERS.get(module, ()):
				call = called.get(id(node))
				if call is None:
					out.append((node.lineno, "%s under another name" % what))
				elif not any(k.arg == "creationflags" and flagged(k.value) for k in call.keywords):
					out.append((node.lineno, "%s without creationflags=NO_WINDOW" % what))
				else:
					used = used or node.lineno
	given = [ast.dump(n) for n in tree.body if isinstance(n, ast.Assign)].count(DEFINITION)
	named = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "NO_WINDOW" and isinstance(n.ctx, ast.Store)]
	if used and (given != 1 or len(named) != 1):
		out.append((used, 'NO_WINDOW has to be set once, at the top: NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)'))
	return ["%s:%d: %s" % (name, line, what) for line, what in sorted(out)]


# It has to be able to find what it looks for, and to leave the rest alone.
TOP = 'import asyncio, os, subprocess\nNO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)\n'
bad = [TOP + code for code in (
	"subprocess.run(['git'])", "subprocess.Popen(['git'], text=True)", "subprocess.call(['git'])", "subprocess.check_call(['git'])", "x = subprocess.check_output(['git']).decode()",
	"def f(**more):\n\treturn subprocess.run(['git'], **more)", "subprocess.run(['git'], **{'creationflags': NO_WINDOW})",
	"subprocess.run(['git'], creationflags=0)", "subprocess.run(['git'], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)", "subprocess.run(['git'], creationflags=NO_WINDOW | subprocess.DETACHED_PROCESS)", "subprocess.run(['git'], creationflags=NO_WINDOW & 1)",
	"subprocess.getoutput('git')", "subprocess.getstatusoutput('git')", "os.system('git')", "os.popen('git')", "os.startfile('a.txt')", "os.spawnv(os.P_WAIT, 'git', ['git'])", "os.spawnlp(os.P_WAIT, 'git', 'git')", "os.posix_spawn('git', ['git'], {})", "os.execvp('git', ['git'])",
	"async def f():\n\tawait asyncio.create_subprocess_exec('git')", "async def f():\n\tawait asyncio.create_subprocess_shell('git')",
	"from subprocess import run", "from subprocess import Popen as P", "from subprocess import *", "import subprocess as sp", "import os as o", "import asyncio as a", "from os import system", "from os import spawnv", "from os import *", "from asyncio import create_subprocess_exec",
	"run = subprocess.run", "f = os.system", "NO_WINDOW = 0\nsubprocess.run(['git'], creationflags=NO_WINDOW)", "def broken(:")]
bad += ["import subprocess\nsubprocess.run(['git'], creationflags=NO_WINDOW)", "import subprocess\nNO_WINDOW = 0\nsubprocess.run(['git'], creationflags=NO_WINDOW)"]
good = [TOP + code for code in (
	"subprocess.run(['git'], creationflags=NO_WINDOW)", "subprocess.Popen(['git'], creationflags=NO_WINDOW | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))",
	"def f(**more):\n\treturn subprocess.run(['git'], creationflags=NO_WINDOW, **more)", "async def f():\n\tawait asyncio.create_subprocess_exec('git', creationflags=NO_WINDOW)",
	"# os.system('git')\nprint(\"subprocess.run(['git'])\")", "try:\n\tpass\nexcept subprocess.TimeoutExpired:\n\tpass", "job.run()\nself.system('x')\nos.path.join('a', 'b')")]
good += ["import subprocess\nsubprocess.PIPE", "from os import path\nfrom asyncio import sleep", "x = 1"]
wrong = ["the check missed a sample: %r" % code for code in bad if not find("sample", code)] + ["something harmless was refused: %s in %r" % (line, code) for code in good for line in find("sample", code)]

env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # a hook of another repository would lead away from this one
listed = subprocess.run(["git", "-C", REPO, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "*.py"], check=True, capture_output=True, env=env, creationflags=NO_WINDOW).stdout
names = sorted({n for n in os.fsdecode(listed).split("\0") if n and os.path.isfile(os.path.join(REPO, n))})  # not those just deleted
for name in names:
	with open(os.path.join(REPO, name), "rb") as f:
		wrong += find(name, f.read())
for line in wrong:
	say("FAIL  " + line)
say("%d files looked at, %d problems" % (len(names), len(wrong)))
sys.exit(1 if wrong or not names else 0)
