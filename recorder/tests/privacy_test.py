"""Nothing private may be in a file Git tracks or is about to:  python tests/privacy_test.py

Looks for host names, private addresses, home folders, file shares and data hidden in text. A file
that is not plain text is refused unless it is listed here, and so is every JSON file that is not
listed, because what is measured from a take ends up in one. What videos, sound, MIDI and photos
start with and are called is refused as well. The one zipped file (.3mf) is opened and its contents
are checked the same way. What is staged is looked at as well as what is in the folder, because that is
what a commit publishes: nobody who was filmed may end up in here, also not by "git add -f".
It cannot know a person's name. The patterns are written in pieces so that this file does not find itself.
"""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import warnings
import zipfile

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # without it Windows can open a console for every program started
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOST = r"[\w.-]*\w\.(lan|home(\.arpa)?|internal)(?!\.?\w|-)"
PATTERNS = {
	# x.home is also how code reads a field, so it has to look like an address, or be all there is on a line or after its = or :
	"a host name on the LAN": r"\.loc" r"al\b|((?<=//)|(?<=\w@))" + HOST + r"|(?<![\w.-])" + HOST + r"(?=:(\d{2,5}\b|[/~])|/)"
		r"|((?m:^)|[=:])[ \t]*(?!(self|this|cls)\.)(" + HOST + r"(?=[ \t\r]*(?m:$))|[\"']" + HOST + r"(?=[\"'][,;]?[ \t\r]*(?m:$)))",
	"a LAN address": r"\b(192\." r"168|10\.\d{1,3}|172\.(1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b|192\." r"168\.",
	"a private IPv6 address": r"(?<![\w:])(fe[89ab][0-9a-f]|f[cd][0-9a-f]{2}):(?=[0-9a-f:]*[0-9a-f])[0-9a-f]*:[0-9a-f:]*",  # not fe80::/10, which is everybody's
	"a home folder": r"/Use" r"rs/\w|/ho" r"me/\w|[A-Z]:\\+Use" r"rs\\+\w",
	"a file share's address": r"sm" r"b://\w|(?<![\w.\\])(?<!\b[a-z]:)(\\{4}\w[\w.-]+\\{1,2}|\\{2}\w[\w.-]+\\)(?!\\)[\w$][\w$.-]+",  # not \\Scripts\\python.exe, a piece of a path
	"a mounted drive": r"/Vol" r"umes/",
	"a file written into the text": r"da" r"ta:\s*(image|video|audio)/\w|da" r"ta:[^,\s]*;\s*base64",
	"a long run of encoded data": r"[A-Za-z0-9+/_-]{400,}|([A-Za-z0-9+/_-]{60,}[\s\"',=\\]{1,12}){6,}",
}
ALLOWED_HOST = "recorder.example.lan"  # the made-up name in the instructions
# The only files that need not be text besides the pictures; what is in them is checked.
ZIPPED = {"hardware/p1s/p1s-box.3mf"}
# The only JSON files there may be, and the one that is JSON under another name. Nothing in a new one may come from a take: look before putting it here.
JSON_FILES = {
	"firmware/due/diagram.json",
	"firmware/esp32/diagram.json",
	"palette/palette.json",
	"video/config/controller.json",
	"video/config/controllers/placeholder.json",
	"video/config/style.json",
	"hardware/p1s/p1s-box.3mf!Metadata/filament_sequence.json",
	"hardware/p1s/p1s-box.3mf!Metadata/project_settings.config",
}
# Examples with presses or places in them, by SHA-256: made up, and to stay so.
INVENTED = {
	"video/config/controllers/placeholder.events.sample.json": "3954c3e66d450c9a89f4501e6fa1318482c616c8f9d268a09f0895109847d250",
	"video/config/events.sample.json": "2c6636a1ddff37c2776e54f9c37bb280cf9cfa9c3978743b2235f1d01edd7ebc",
	"video/config/plate_points.example.json": "fe7f88c7e066fa31f6bc64b17c850e509a04dec22bbd95aab7628c3c3a4b4410",
}
# The only pictures there may be, by SHA-256. Look at a new or changed one before putting it here.
PICTURES = {
	"assets/icons/android/background.png": "e17b31c483e3fd6e648d93fef4d900b3243a514b024d3376279ffabeaa3a5be4",
	"assets/icons/android/foreground.png": "94176510b6da750fff08cb00f3ceb9ab17519d470863d441c264447c6a66d770",
	"assets/icons/android/monochrome.png": "15935732455cb9395fddfa0a7a0057062db240e7e7c3077a95b71dc9dff342a2",
	"assets/icons/desktop/icon.png": "a7d4e491e65073d1b7a95b18ab2297ca2cb90ec2073ced8693101f0d1e50d7c3",
	"assets/icons/ios/icon-1024.png": "bb801120f4e424b919d7660cd8323d2c23bed8cbe09c671eb8564c8eb35ea2fa",
	"assets/icons/web/apple-touch-icon-180.png": "5058225a276f3906a04c85b8e20017bde75e452cca8aa4f019934b801e8d1a88",
	"assets/icons/web/favicon-16.png": "24e479f872d59f92fd129f28af43369284e2e7709174898b40086330c532852a",
	"assets/icons/web/favicon-32.png": "17a64ea7dc0099c77d020b97840c26c13bda44e802cfd5edf8303ea02ab03f8f",
	"assets/icons/web/icon-192.png": "cecc229da2c76c8be7f3bd0a4d1f3befe64002f5513cd680afff2ec988d7a0dc",
	"assets/icons/web/icon-512.png": "9f89d6e5dafefc73433e171479f44e04be6723d8086b4eac923d5a62b9f4053d",
	"docs/images/circuit.png": "7e5086c4221c1e79e1a461b3ebc756d7d9f21a4120b16c4f6e880650677f8c70",
	"docs/images/pedalboard.png": "1add9cfd7fd80fbd28f81dc3206b90d5e2fd8556bf729284a16a0095a5adc769",
	"hardware/p1s/model.png": "57a00bdfebbafc836a7f22517337b7544dff1998f5af43c98ef79ac495af3bbb",
	"hardware/p1s/p1s-box.3mf!Metadata/pick_1.png": "4eba45e9c0166c6ee3fa480d34325b8d3be589ed9d359d592114103ad47aa362",
	"hardware/p1s/p1s-box.3mf!Metadata/pick_2.png": "d717397b4c67a290230ec1ce649e9a430bb326964aae03b42b8c638f3e19d4d2",
	"hardware/p1s/p1s-box.3mf!Metadata/plate_1.png": "f93945af0d0042a212914b720029dc939963f356646825f34f5a5ccd81ed51d6",
	"hardware/p1s/p1s-box.3mf!Metadata/plate_1_small.png": "ebc3ff8f5d26f19bc89966e4a1eac2cbbd10ed8218e8b03b5c78dd9306e2793a",
	"hardware/p1s/p1s-box.3mf!Metadata/plate_2.png": "96a9df02ff5b306a2dbba98e0a2c4c6159879030aaf70753c83b7fc382659f60",
	"hardware/p1s/p1s-box.3mf!Metadata/plate_2_small.png": "0fccb334cabaf9d4020b017db36b1778da80e586320cba1b97bba665cee8b86e",
	"hardware/p1s/p1s-box.3mf!Metadata/plate_no_light_1.png": "c22a2e72f277d686bcb9521817688b692bcc66ae79ea4a6a90f96dba0816f069",
	"hardware/p1s/p1s-box.3mf!Metadata/plate_no_light_2.png": "5b28578c2301afa6e1f8ff91f6c2ed3f5c8b9111f240784d33f231b862638973",
	"hardware/p1s/p1s-box.3mf!Metadata/top_1.png": "37da07df38b0b027ddd469a486079b58b6a6b8fb45ae5fc6a81d086ad7d71d16",
	"hardware/p1s/p1s-box.3mf!Metadata/top_2.png": "7b65aba42444dcdc5e0f14da426ccf4e8fcad181294d91a41f7ec3dabffb749d",
}
# A second look, for those that could pass for text.
SIGNATURES = re.compile(rb"""\A(
	....ftyp | \x1a\x45\xdf\xa3 | RIFF | \x30\x26\xb2\x75 | \x00\x00\x01[\xb3\xba] |  # MP4 and HEIC, WebM, AVI and WAV, WMV, MPEG
	G.{187}G | .{4}G.{191}G.{191}G | FLV\x01 | \.RMF |                                # MPEG-TS, and the kind cameras write (.mts), Flash, RealMedia
	ID3 | \xff[\xe2-\xff] | OggS | fLaC | caff | FORM....AIF[FC] | MThd | \#!AMR |    # sound and MIDI
	\xff\xd8\xff | GIF8 | II\*\x00 | MM\x00\* | 8BPS | FUJIFILM | P[1-7]\s+(\#|\d+\s|WIDTH)  # photos
	)""", re.S | re.X)
MEDIA_NAMES = re.compile(r"\.(mp4|m4v|mov|mkv|webm|avi|mts|mpe?g|wmv|3gp|gif|wav|m4a|mp3|aac|wma|caf|aiff?|flac|ogg|opus|jpe?g|hei[cf]|avif|dng|tiff?|bmp|webp|pdf|midi?|midi\.json"
	r"|flv|mxf|h264|hevc|dv|rm|amr|ac3|jxl|jp2|rw2|orf|raf|psd|ppm|tga|ico|tar|tgz|7z|npy|m2ts|jfif|jpe|cr2|cr3|nef|arw|3g2|ogv)$", re.I)
TAKE_NAMES = re.compile(r"(^|[/!])([#.]?(take|events|presses|given|params|job|camera|plate_points|clicks|proposed|foot-times|midi-report)\.json[^/]*|take\.\w+)$", re.I)  # also events.json.bak


def is_text(data):
	"""UTF-8 without control characters: a .tar or an .ico can be valid UTF-8 too."""
	try:
		data.decode()
	except UnicodeDecodeError:
		return False
	return not re.search(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]", data)


def is_json(data):
	"""A list or an object, whatever the file is called."""
	try:
		return isinstance(json.loads(data.decode("utf-8-sig")), (list, dict))
	except (ValueError, RecursionError):
		return False


def harmless(what, text):
	return text.strip(" \t=:\"'") == ALLOWED_HOST or (what == "a long run of encoded data" and len(set(text)) < 10)  # a drawn line


def find(name, data):
	"""What is wrong with a file, as lines of text: its name, its contents, and what is zipped in it."""
	out = []
	for what, pattern in PATTERNS.items():
		for m in re.finditer(pattern.encode(), data, re.I):
			if not harmless(what, m.group().decode("latin-1")):
				out.append("%s:%d: %s" % (name, data.count(b"\n", 0, m.start()) + 1, what))
		if re.search(pattern, name, re.I):
			out.append("%s: %s in the name" % (name, what))
	if TAKE_NAMES.search(name):
		out.append("%s: files made from a take stay out of Git" % name)
	elif data.startswith(b"\x89PNG") or name.lower().endswith(".png"):
		sha = hashlib.sha256(data).hexdigest()
		if PICTURES.get(name) != sha:
			out.append("%s: a new or changed picture; if it may be public, put it in PICTURES with %s" % (name, sha))
	elif SIGNATURES.match(data) or MEDIA_NAMES.search(name):
		out.append("%s: videos, sound and photos stay out of Git" % name)
	elif name in INVENTED:
		sha = hashlib.sha256(data).hexdigest()
		if INVENTED[name] != sha:
			out.append("%s: a changed example; if every number in it is made up, put it in INVENTED with %s" % (name, sha))
	elif name not in JSON_FILES and (re.search(r"\.json[^/]*$", name, re.I) or is_json(data)):
		out.append("%s: new JSON; if nothing in it comes from a take, put \"%s\" in JSON_FILES" % (name, name))
	elif name not in ZIPPED and not is_text(data):
		out.append("%s: not a text file, and not one of those listed here" % name)
	if name in ZIPPED or data.startswith(b"PK\x03\x04"):
		try:
			with zipfile.ZipFile(io.BytesIO(data)) as z:
				if len(set(z.namelist())) < len(z.namelist()):
					out.append("%s: holds two files of the same name" % name)
				for inner in z.namelist():
					out += find(name + "!" + inner, z.read(inner))
		except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:
			out.append("%s: cannot be looked into: %s" % (name, e))
	return out


def git(repo, *words, env=None, input=b""):
	return subprocess.run(["git", "-C", repo, *words], check=True, capture_output=True, env=env, input=input, creationflags=NO_WINDOW).stdout


def say(line):
	"""Print, also where a name cannot be shown, and where there is no output at all."""
	code = getattr(sys.stdout, "encoding", None) or "utf-8"
	print(line.encode(code, "backslashreplace").decode(code))


def environment(repo):
	"""What Git is started with. A hook of another repository sets GIT_* variables, and then Git would answer for that one."""
	given = dict(os.environ)
	clean = {k: v for k, v in given.items() if not k.startswith("GIT_")}
	here, own = ([os.fsdecode(subprocess.run(["git", "-C", repo, "rev-parse", what], stdin=subprocess.DEVNULL, capture_output=True, env=env, creationflags=NO_WINDOW).stdout.rstrip(b"\r\n"))
		for what in ("--show-toplevel", "--absolute-git-dir")] for env in (given, clean))
	if here != own:
		return clean
	if "GIT_INDEX_FILE" in given:  # "git commit -a" and "git commit <path>" have one of their own, in the repository's own folder
		index, folder = os.path.realpath(os.path.join(own[0], given["GIT_INDEX_FILE"])), os.path.join(os.path.realpath(own[1]), "")
		inside = index.startswith(folder) and index[len(folder):].split(os.sep)[0] not in ("worktrees", "modules")  # those belong to other checkouts
		if not inside or not os.path.isfile(index):
			return clean
	return given


def staged(repo, env):
	"""(name, contents) of all that is in the index, also of what is no longer in the folder."""
	listed = [(e.split("\t", 1)[1], *e.split()[:2]) for e in git(repo, "ls-files", "--stage", "-z", env=env).decode().split("\0") if e]
	files = [(name, sha) for name, mode, sha in listed if mode != "160000"]
	blobs = io.BytesIO(git(repo, "cat-file", "--batch", env=env, input="".join(sha + "\n" for _, sha in files).encode()))
	for name, sha in files:
		blob = blobs.read(int(blobs.readline().split()[2]))
		blobs.read(1)
		yield name, blob
	yield from ((name, None) for name, mode, _ in listed if mode == "160000")


def look(repo):
	"""(number of files, what is wrong) in a checkout: what is staged, and what is in the folder."""
	wrong, index, env = [], {}, environment(repo)
	for name, data in staged(repo, env):
		index[name] = data
		wrong += [line + " (staged)" for line in (["%s: a repository inside this one" % name] if data is None else find(name, data))]
	new = git(repo, "ls-files", "-z", "--others", "--exclude-standard", env=env).decode().split("\0")
	for name in sorted(index.keys() | set(new) - {""}):
		path = os.path.join(repo, name)
		if os.path.islink(path):  # Git keeps where it points to
			data = os.readlink(path).encode()
		elif os.path.isfile(path):  # not one just deleted, nor another checkout in here
			with open(path, "rb") as f:
				data = f.read()
		else:
			continue
		if data != index.get(name):
			index.setdefault(name, data)
			wrong += find(name, data)
	return len(index), wrong


def zipped(name, data, times=1):
	box = io.BytesIO()
	with zipfile.ZipFile(box, "w") as z, warnings.catch_warnings():
		warnings.simplefilter("ignore")  # about the same name twice
		for _ in range(times):
			z.writestr(name, data)
	return box.getvalue()


def misses():
	"""Try look() on a small repository of its own: what it gets wrong."""
	out = []
	with tempfile.TemporaryDirectory(prefix="midimind-privacy-") as box:
		def put(name, data):
			os.makedirs(os.path.dirname(os.path.join(box, name)), exist_ok=True)
			with open(os.path.join(box, name), "wb") as f:
				f.write(data)

		def expect(what, *lines):
			got = look(box)[1]
			if len(got) != len(lines) or not all(g.startswith(name) and g.endswith("(staged)") == is_staged for g, (name, is_staged) in zip(got, lines)):
				out.append("%s: %s" % (what, got))

		git(box, "init", "-q")
		git(box, "init", "-q", "inside")
		put("inside/a.txt", b"x")
		expect("another checkout in the folder")
		put("a", b"\0\0\0\x20ftypisom")
		expect("a new clip", ("a:", False))
		os.environ["GIT_WORK_TREE"] = os.path.join(box, "inside")
		expect("a new clip, with GIT_WORK_TREE from elsewhere", ("a:", False))
		del os.environ["GIT_WORK_TREE"]
		git(box, "add", "a")
		os.remove(os.path.join(box, "a"))
		expect("a clip staged and deleted", ("a:", True))
		git(os.path.join(box, "inside"), "add", "a.txt")
		for name, value in (("GIT_DIR", "inside/.git"), ("GIT_INDEX_FILE", "inside/.git/index"), ("GIT_INDEX_FILE", "inside/.git/none"), ("GIT_INDEX_FILE", ".git/none"), ("GIT_WORK_TREE", "inside")):
			os.environ[name] = os.path.join(box, *value.split("/"))
			expect("a clip staged, with %s=%s from elsewhere" % (name, value), ("a:", True))
			del os.environ[name]
		os.rename(os.path.join(box, ".git", "index"), os.path.join(box, ".git", "next-index-1.lock"))
		expect("a clip taken out again")
		os.environ["GIT_INDEX_FILE"] = os.path.join(box, ".git", "next-index-1.lock")
		expect("a clip in the index of a commit under way", ("a:", True))
		os.environ["GIT_INDEX_FILE"] = os.path.join(".git", "next-index-1.lock")
		expect("the same, named from the top of the checkout", ("a:", True))
		del os.environ["GIT_INDEX_FILE"]
		put("b", b"at 192." b"168.1.2")
		git(box, "add", "b")
		put("b", b"fine")
		expect("an address staged and put right in the folder only", ("b:1:", True))
		put("b", b"at 192." b"168.1.2\n")
		expect("an address staged and in the folder", ("b:1:", True), ("b:1:", False))
	return out


# It has to be able to find what it looks for, and to leave the rest alone.
PNG = b"\x89PNG\r\n\x1a\n"
BOX = "hardware/p1s/p1s-box.3mf"
ts = (b"G" + bytes(187)) * 3
code = bytes(ord("A") + n * 7 % 26 for n in range(456))  # stands in for base64
bad = [("a", data) for data in (
	# words in a text
	b"pc.loc" b"al:80", b"http://nas.l" b"an/", b"router.ho" b"me", b"ssh me@nas.ho" b"me", b"see router.ho" b"me/admin",
	b"http://router.ho" b"me.arpa/", b"me@router.ho" b"me.arpa", b"router.ho" b"me.arpa:8080", b"rsync -a clips/ nas.l" b"an:/volume1/backup/", b"mount nas.l" b"an:/export/takes", b"scp a nas.l" b"an:~/a",
	b"HOST=nas.l" b"an", b"x\nhost: \"nas.ho" b"me\"\ny", b"host = 'db.inter" b"nal',\n", b"db.corp.inter" b"nal:5432", b"my-recorder.example.l" b"an", b"at 192." b"168.1.2", b"[fe8" b"0::1c2d:3e4f%en0]", b"fd1" b"2:3456:789a::1", b"fd1" b"2:3456::/32",
	b"/Use" b"rs/someone/x", b"C:\\Use" b"rs\\someone", b"sm" b"b://pc/x", b"\\\\pc" b"\\takes", b'"\\\\\\\\pc' b'\\\\takes"', b"Copy it to \\\\\\\\pc" b"\\takes today", b'robocopy "\\\\\\\\mediabox' b'\\takes" out', b"cd /Vol" b"umes/disk",
	b"<img src='da" b"ta:image/png;base64,iVBO'>", b"url(da" b"ta:video/mp4,x)", b"da" b"ta:;base64,AAAA", b"da" b"ta:application/octet-stream;base64,AAAA", b"x = '" + code + b"'", b"\n".join(code[n:n + 76] for n in range(0, 456, 76)) + b"\n",
	# what files start with
	b"\0\0\0\x20ftypisom", b"\0\0\0\x18ftypheic", b"\x1a\x45\xdf\xa3", b"RIFF1234WAVE", b"ID3\4", b"\xff\xfb\x90", b"\xff\xd8\xff\xe0", b"OggS", b"fLaC", b"MThd", b"caff", b"FORM\0\0\1\0AIFF", b"\0\0\1\xba\x44", b"\0\0\1\xb3\x14",
	b"\x30\x26\xb2\x75\x8e\x66\xcf\x11", ts, (b"\0\0\0\0G" + bytes(187)) * 3, PNG,
	b"FLV\1\5\0\0\0\x09\0\0\0\0", b"\x06\x0e\x2b\x34\x02\x05\x01\x01\x0d\x01\x02\x01\x01\x02\x04\x00",  # .flv .mxf
	b"\0\0\0\1\x67\x42\xc0\x1e", b"\0\0\0\1\x40\x01\x0c\x01\xff\xff", b"\x1f\x07\x00\x3f\x68\x78\x78\x78",  # .h264 .hevc .dv
	b".RMF\0\0\0\x12\0\1\0\0\0\0", b"#!AMR\n\x3c\x91\x17\x16\xbe", b"\x0b\x77\x1c\x5f\x14\x40\x43",  # .rm .amr .ac3
	b"\xff\x0a\xfa\x1f\x41", b"\0\0\0\x0cJXL \r\n\x87\n", b"\0\0\0\x0cjP  \r\n\x87\n",  # .jxl twice, .jp2
	b"IIU\0\x18\0\0\0", b"IIRO\x08\0\0\0", b"FUJIFILMCCD-RAW 0201FF383501", b"8BPS\0\1\0\0\0\0\0\0\0\3",  # .rw2 .orf .raf .psd
	b"P6\n640 360\n255\n\x80\x7f\x10", b"P3\n2 1\n255\n9 9 9 8 8 8\n", b"\0\0\2\0\0\0\0\0\0\0\0\0\x40\1\xb4\0\x18\0",  # .ppm twice, .tga
	b"\0\0\1\0\1\0\x10\x10\0\0\1\0\x20\0", b"clip.txt".ljust(257, b"\0") + b"ustar\x0000", b"\x1f\x8b\x08\0\0\0\0\0\0\3",  # .ico .tar .tgz
	b"7z\xbc\xaf\x27\x1c\0\4", b"\x93NUMPY\1\0v\0{'descr': '<f8'}", b"\xff\xfeh\0i\0", zipped("a.txt", b"text"))]  # .7z .npy, other text, a zip
bad += [(n, b"{}") for n in ("take.json", "x/events.json", "presses.json", "given.json", "Params.json", "job.json", "video/config/camera.json", "plate_points.json", "clicks.json", "proposed.json", "foot-times.json", "midi-report.json",
	"docs/press-times.json", "palette/Other.JSON", "a.jsonl", "x/palette/palette.json", "events.json~", "x/events.json.bak", "events.json.orig", "#events.json#", ".events.json.swp", "plate_points.json.bak", "camera.json.orig", "other.json.old", "notes.txt", "IMG_0001.MOV", "photo.JPG", "a.mts", "a.png", "a.midi.json", BOX)]
bad += [("notes.txt", b"\xef\xbb\xbf [{\"a\": 1}]\n"), ("video/config/events.sample.json", b"[]"), (BOX, zipped("3D/3dmodel.model", b"<model/>", 2))]
bad += [("a." + e, b"x") for e in "flv mxf h264 hevc dv rm amr ac3 jxl jp2 rw2 orf raf psd ppm tga ico tar tgz 7z npy m2ts jfif jpe cr2 cr3 nef arw 3g2 ogv".upper().split()]
bad += [("docs/images/circuit.png", PNG), ("docs/images/new.png", PNG)]
bad += [(BOX, zipped("Metadata/" + n, data)) for n, data in (("x", b"\xff\xd8\xff\xe0"), ("x", PNG), ("events.json", b"{}"), ("new.json", b"{}"), ("x", ts), ("x", b"\x1f\x8b\x08\0"), ("x", zipped("y", b"text")))]
good = [("a.txt", b"plain text\r\n"), ("a.txt", "\ufeff\u00e9 \u2192".encode()), ("a.txt", b"Good" + b"-" * 500), ("a.txt", b"[not json]"), ("palette/palette.json", b"{}"), ("a.py", b"img-src 'self' da" b"ta:;"),
	("a.py", b"Path.home() / 'x'"), ("a.py", b"self.home = cfg.internal(app.lan, site.home)\n\tself.home\n"), ("a.py", b"@app.home\ndef home(): pass"), ("a.py", b"root = self.home if page.internal else nav.home"), ("a.py", rb"join(root, '\\Scripts\\python.exe')"), ("a.py", rb"re.match(r'\\d+\\w', x)"), ("a.py", rb"run .venv\\Scripts\\python.exe in D:\\work\\here"), ("a.md", b"https://recorder.example.lan:8444"), ("a.env", b"HOST=recorder.example.lan\nhost: \"recorder.example.lan\",\nrecorder.example.lan\n"), ("a.py", b"root = self.home\n"), ("Caddyfile", b"remote_ip fe80::/10 fc00::/7 ::1"), (BOX, zipped("3D/3dmodel.model", b"<model/>"))]
wrong = ["the check missed a sample: %s %r" % (n, data[:40]) for n, data in bad if not find(n, data)] + ["something harmless was refused: %s" % line for s in good for line in find(*s)]

if environment(REPO) != dict(os.environ):
	say("GIT_* variables of another repository are set; they are left out.")
count, lines = look(REPO)
for name in [n for n in os.environ if n.startswith("GIT_")]:  # a hook's settings would lead away from the small repository
	del os.environ[name]
wrong += lines + ["the check fails on %s" % m for m in misses()]
for line in wrong:
	say("FAIL  " + line)
say("%d files looked at, %d problems" % (count, len(wrong)))
sys.exit(1 if wrong or not count else 0)
