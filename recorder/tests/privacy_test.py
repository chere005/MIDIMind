"""Nothing private may be in a file Git tracks or is about to:  python tests/privacy_test.py

Looks for host names, LAN addresses and home folders, and refuses videos, sound, MIDI and photos by
what they contain, files measured from a take by their name, and every picture whose hash is not in
the table below. Zipped files (.3mf) are opened and their contents checked the same way: nobody who
was filmed may end up in here, also not by "git add -f".
The patterns are written in pieces so that this file does not find itself.
"""
import hashlib
import io
import os
import re
import subprocess
import sys
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PATTERNS = {
	"a host name on the LAN": r"\.loc" r"al\b",
	"a LAN address": r"\b(192\." r"168|10\.\d{1,3}|172\.(1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b|192\." r"168\.",
	"a home folder": r"/Use" r"rs/\w|/ho" r"me/\w|[A-Z]:\\+Use" r"rs\\+\w",
	"a file share's address": r"sm" r"b://\w",
	"a picture, video or sound written into the text": r"da" r"ta:\s*(image|video|audio)/\w",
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
SIGNATURES = re.compile(rb"""\A(
	....ftyp | \x1a\x45\xdf\xa3 | RIFF | \x30\x26\xb2\x75 | \x00\x00\x01[\xb3\xba] |  # MP4 and HEIC, WebM, AVI and WAV, WMV, MPEG
	G.{187}G | .{4}G.{191}G.{191}G |                                                  # MPEG-TS, and the kind cameras write (.mts)
	ID3 | \xff[\xe2-\xff] | OggS | fLaC | caff | FORM....AIF[FC] | MThd |             # sound and MIDI
	\xff\xd8\xff | GIF8 | II\*\x00 | MM\x00\*                                         # photos
	)""", re.S | re.X)
MEDIA_NAMES = re.compile(r"\.(mp4|m4v|mov|mkv|webm|avi|mts|mpe?g|wmv|3gp|gif|wav|m4a|mp3|aac|wma|caf|aiff?|flac|ogg|opus|jpe?g|hei[cf]|avif|dng|tiff?|bmp|webp|pdf|midi?|midi\.json)$", re.I)
TAKE_NAMES = re.compile(r"(^|[/!])(take\.\w+|(events|presses|given|params|job|camera|plate_points|clicks|proposed|foot-times|midi-report)\.json)$", re.I)


def find(name, data):
	"""What is wrong with a file, as lines of text: its name, its contents, and what is zipped in it."""
	out = []
	for what, pattern in PATTERNS.items():
		for m in re.finditer(pattern.encode(), data, re.I):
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
	if data[:4] == b"PK\x03\x04":
		with zipfile.ZipFile(io.BytesIO(data)) as z:
			for inner in z.namelist():
				out += find(name + "!" + inner, z.read(inner))
	return out


def zipped(name, data):
	box = io.BytesIO()
	with zipfile.ZipFile(box, "w") as z:
		z.writestr(name, data)
	return box.getvalue()


# It has to be able to find what it looks for, and to leave the rest alone.
PNG = b"\x89PNG\r\n\x1a\n"
ts = (b"G" + bytes(187)) * 3
bad = [("a", s) for s in (b"pc.loc" b"al:80", b"at 192." b"168.1.2", b"/Use" b"rs/someone/x", b"C:\\Use" b"rs\\someone", b"sm" b"b://pc/x", b"<img src='da" b"ta:image/png;base64,iVBO'>", b"url(da" b"ta:video/mp4,x)",
	b"\0\0\0\x20ftypisom", b"\0\0\0\x18ftypheic", b"\x1a\x45\xdf\xa3", b"RIFF1234WAVE", b"ID3\4", b"\xff\xfb\x90", b"\xff\xd8\xff\xe0", b"OggS", b"fLaC", b"MThd", b"caff", b"FORM\0\0\1\0AIFF", b"\0\0\1\xba\x44", b"\0\0\1\xb3\x14",
	b"\x30\x26\xb2\x75\x8e\x66\xcf\x11", ts, (b"\0\0\0\0G" + bytes(187)) * 3, PNG)]
bad += [(n, b"{}") for n in ("take.json", "x/events.json", "presses.json", "given.json", "Params.json", "job.json", "video/config/camera.json", "plate_points.json", "clicks.json", "proposed.json", "foot-times.json", "midi-report.json",
	"IMG_0001.MOV", "photo.JPG", "a.mts", "a.png", "a.midi.json")]
bad += [("docs/images/circuit.png", PNG), ("docs/images/new.png", PNG)]
bad += [("a.3mf", zipped("Metadata/" + n, data)) for n, data in (("x", b"\xff\xd8\xff\xe0"), ("x", PNG), ("events.json", b"{}"), ("x", ts), ("x", zipped("y", b"\0\0\0\x20ftypisom")))]
good = [("a.txt", b"plain text"), ("a.txt", b"Good" + b"-" * 400), ("video/config/events.sample.json", b"[]"), ("video/config/plate_points.example.json", b"[]"), ("palette.json", b"{}"), ("a.py", b"img-src 'self' da" b"ta:;"),
	("a.3mf", zipped("3D/3dmodel.model", b"<model/>"))]
wrong = ["the check missed a sample: %s %r" % (n, data[:40]) for n, data in bad if not find(n, data)] + ["something harmless was refused: %s" % line for s in good for line in find(*s)]

listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=REPO, check=True, capture_output=True).stdout.decode().split("\0")
names = sorted({n for n in listed if n and os.path.isfile(os.path.join(REPO, n))})  # not those just deleted
for name in names:
	with open(os.path.join(REPO, name), "rb") as f:
		wrong += find(name, f.read())
for line in wrong:
	print("FAIL  " + line)
print("%d files looked at, %d problems" % (len(names), len(wrong)))
sys.exit(1 if wrong or not names else 0)
