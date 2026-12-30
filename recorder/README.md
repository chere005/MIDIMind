# Recorder and Studio

Two pages for any project. Open them at the address of the computer that runs them, for example

	https://recorder.example.lan:8444/          Recorder: record a take
	https://recorder.example.lan:8444/studio    Studio: turn a take into a video

## Recorder

Records a camera, its microphone and MIDI together. Open it on the computer the camera (and the
MIDI controller) is plugged into. Choose a project, press Record (or the space bar), press Stop.
It goes to the takes folder
(`RECORDER_ROOT`):

	takes/<project>/<take>/      <take> is the date and time, and a name if you gave one
		take.mp4 | take.webm   video with sound
		take.mid               the MIDI channel messages, 1 tick = 1 ms from the video's start
		take.midi.json         every MIDI message per input, and the MIDI clock ticks
		take.json              what was recorded; written last, so its presence means "whole"

MIDI is stamped by the browser on the same clock as the recording, so presses sit where
they happened in the video. MIDI clock (24 a beat) and Start/Stop/Continue from any input
are kept too: a take can be laid on the sender's tempo and bars. MIDI needs Chrome, Edge
or Firefox; Safari records video only. The microphone is recorded with no noise
suppression, echo cancelling or gain control, so the clicks of switches survive.

A take is kept in the browser's own storage from the first seconds of its recording until the
server has confirmed all of it. Takes that are not in the takes folder yet are listed under the
Record button, also after the page was closed or the computer failed: try again, save the video
or the MIDI, or delete. The next take can be recorded meanwhile. A page that goes away in the
middle of a recording costs about the last two seconds of it. If the browser has no room for a
copy the page says so, and the take is then only in that page.

If the camera or the microphone drops out, the recording stops, the page says when, and what was
recorded until then is stored with `"cut_short": true` in `take.json`.

## Studio

Choose a take. Its presses come from its MIDI; without MIDI, "Find presses from the clicks"
proposes times with a picture of the foot at each, and you choose the buttons. They are saved
with the take, so this is done once. Set how the foot moves and what it wears, press Render, and
the video plays beside the take when it is done. Earlier renders stay listed with their settings:
choose one for each player to compare them.

	takes/<project>/<take>/
		events.json            the presses: [{"button": 9, "down": 4.0, "up": 6.0}, ...]
		renders/<id>.mp4       a finished video
		renders/<id>.json      how it was made; written last

Renders wait in one queue and are made one at a time by `video/make.py`. The server copies the
take to a cache folder first and copies the video back afterwards, because on macOS a program the
server starts may not be allowed to read the takes folder. The cache can be deleted at any time;
takes nobody has worked on for two weeks are dropped from it.

"Time to reach the button" and "Pull back when the gap is longer than" only show where the foot's
own timing is not followed, or could not be measured.

## Parts

| | |
|---|---|
| `index.html`, `studio.html`, `style.css` | the pages and the style they share; colours are those of `palette/palette.json` |
| `recorder.py` | the server: pages, takes, files; standard library only; listens on 127.0.0.1:8771 |
| `studio.py` | presses, settings, renders and the queue |
| `Caddyfile` | HTTPS on :8444 in front of it, LAN only, with Caddy's own certificate authority |

Only the pages themselves can write (same-origin check), names are reduced to lowercase-kebab,
and nothing is stored if `RECORDER_VOLUME` is set and not mounted.

| Route | |
|---|---|
| `GET /api/projects`, `GET /api/takes?project=P` | what there is |
| `POST /api/takes`, `PUT /api/takes/P/T/video`, `PUT /api/takes/P/T/meta` | storing a take; the last one answers when all of it is on the disk, and answers the same again if the page asks again |
| `GET /api/takes/P/T/upload` | what has arrived of a take, so that a broken upload can be taken up again |
| `GET /api/takes/P/T` | one take: facts, presses, what was found in it, renders |
| `GET /api/takes/P/T/video` | the video; answers Range requests, as do the renders |
| `GET /api/takes/P/T/clicks/N` | the contact sheet of click N, from 0 |
| `PUT /api/takes/P/T/presses` | save the presses |
| `POST /api/takes/P/T/find` | queue the search for presses |
| `POST /api/takes/P/T/renders` | queue a render: `{"quality": "preview" or "full", "layout": "animation" or "side-by-side", "follow": true, "params": {"foot.travel_out": 1.2}}` |
| `GET` or `DELETE /api/takes/P/T/renders/ID` | play it (`?download` to save it) or delete it |
| `GET /api/studio` | the board's buttons, the settings, their ranges and defaults |
| `GET /api/jobs`, `POST /api/jobs/ID/cancel` | the queue |

## Running it

Needs `video/.venv` (see `video/README.md`), Blender and ffmpeg. From the repository:

	RECORDER_ROOT=~/takes python3 recorder/recorder.py
	RECORDER_SITE=https://recorder.example.lan:8444 caddy run --config recorder/Caddyfile

`RECORDER_SITE` is the machine's own name on the LAN. To keep both running on a Mac, make each a
LaunchAgent (`~` is not expanded there, so write full paths):

```xml
<key>Label</key><string>com.example.recorder</string>
<key>ProgramArguments</key><array><string>PATH/TO/python3</string><string>PATH/TO/MIDIMind/recorder/recorder.py</string></array>
<key>EnvironmentVariables</key><dict><key>RECORDER_ROOT</key><string>PATH/TO/takes</string></dict>
<key>RunAtLoad</key><true/>
<key>KeepAlive</key><true/>
```

The program that runs `recorder.py` is the one that must be allowed to read the takes folder.

| Environment | Default |
|---|---|
| `RECORDER_ROOT` | none: it must be set, and a folder inside this repository is refused |
| `RECORDER_VOLUME` | none; a drive that must be mounted before anything is stored |
| `RECORDER_PORT` | 8771 |
| `MIDIMIND_VIDEO` | the `video` folder beside this one |
| `MIDIMIND_PYTHON` | `.venv/bin/python` in that folder |
| `MIDIMIND_CACHE` | `~/Library/Caches/MIDIMind/jobs` |

## Tests

	python3 tests/server_test.py                  the server, with a stand-in for the renderer
	python3 tests/takes_test.py                   broken uploads, a full disk, two takes with one name
	python3 tests/privacy_test.py                 nothing private or filmed is in Git
	python3 tests/windows_test.py                 no script opens a console window on Windows
	.venv/bin/python tests/studio_test.py         the Studio in a headless browser (needs ffmpeg)
	.venv/bin/python tests/browser_test.py        records a take with a fake camera
	.venv/bin/python tests/loss_test.py           no take is lost, whatever fails (needs ffprobe)

`.venv` needs `playwright` and its Chromium. Each test starts its own server with throwaway takes,
drawn when they are needed. `SHOTS=<folder>` keeps screenshots.
