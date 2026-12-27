# Foot controller demo

Turns a list of button presses into a cartoon animation of a foot pressing a foot
controller, in time with the take's audio. The filmed video is reference only: no filmed
pixel reaches the output.

## Set up (once)

Needs Blender 5.x and ffmpeg on the PATH (written and tested on Blender 5.3.1, ffmpeg 9.1).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

`python-rtmidi` is only needed by `log_midi.py`, on the computer the board is plugged into.

## Make a video

```bash
.venv/bin/python make.py --take <take folder>                    # a preview of the animation
.venv/bin/python make.py --take <take folder> --side-by-side     # beside the filmed take
.venv/bin/python make.py --take <take folder> --full             # 1920x1080 at 60 fps
.venv/bin/python make.py --take <take folder> --set foot.travel_out=1.2 --set style.footwear=sock
```

The last line it prints is the video's path. Each take gets its own folder, `jobs/<take name>/`, so
nothing is overwritten; run it again and only the steps whose inputs changed are done again.
`make.py --help` has all options and the exit codes.

The presses come from the take's MIDI. A take without MIDI stops with exit code 2, a list of the
clicks heard in it and a folder of pictures: write down which button each one was and run it again
with `--events FILE`. The file is kept as `events.json` in the job folder.

`--set` changes a value of the `foot` or `view` block of the controller, or of `style.json`, for this
job only. The job remembers it in `params.json`; `--defaults` forgets. For a second variant next to
the first, name another folder: `--job jobs/<name> --prepared jobs/<take name>` (the second option
shares the converted take).

`job.json` in the job folder says how far it is, and has any warnings from the checks below. One
render runs at a time on a computer; a second one stops with exit code 3.

`MIDIMIND_JOBS` moves the job folders; `MIDIMIND_BLENDER` names a Blender that is not on the PATH.
The Studio page in `recorder/` does all of this from a browser.

## Step by step

What `make.py` does, one script at a time. Run by hand like this, the scripts use `work/`, `out/` and
`config/events.json` in this folder; with `MIDIMIND_JOB=<folder>` they use those in the job folder.

Put what you have in `input/`. Every file is optional.

| File | What |
|---|---|
| `take.mov` / `.mp4` / `.mkv` | the take: a phone video or an OBS recording, any frame rate, with the pedal clicks audible |
| `take.mid` | the presses, from `log_midi.py` (or any DAW) |
| `plate.jpg` | the same camera angle with no foot in frame (else the take's first frame is used) |
| `audio.wav` | audio only, for a take with no video |

```bash
.venv/bin/python prep.py
.venv/bin/python track_foot.py
.venv/bin/python match_camera.py
blender -b --python-exit-code 1 --python build.py -- --preview
.venv/bin/python finish.py --preview
blender -b --python-exit-code 1 --python build.py
.venv/bin/python finish.py
```

1. `prep.py` converts the take to a constant 60 fps (`work/ref.mp4`, `work/ref.wav`), lists
   click candidates with contact sheets (`work/candidates/`), and, when there is a
   `take.mid`, writes `config/events.json` after lining the MIDI up with the clicks. Read
   `work/midi-report.json`: it lists anything it was unsure of and how far the first and
   the last press are from their clicks.
2. `track_foot.py` measures when the real foot moves forward and back in `work/ref.mp4` and
   adds those times to `config/events.json`, so the cartoon foot travels with it. Look at
   `work/foot-times.jpg`: it shows the real frames at the times it picked. Skip it and the
   foot travels at a fixed pace.
3. `match_camera.py` is only for matching the filmed angle. It needs
   `config/plate_points.json`: pixel positions of known points in `work/plate.png`
   (see `config/plate_points.example.json`). Skip it and the default camera is used.
4. `build.py --preview` renders half size, every second frame, to `work/preview/`;
   `finish.py --preview` makes `out/preview.mp4`. Watch it.
5. `build.py` renders 1920x1080 at 60 fps to `work/frames/` (PNG, so `--resume` continues
   after a crash); `finish.py` joins it with the audio into `out/demo.mp4`.

Other options: `build.py -- --frame 130` for one still, `-- --check` for the checks alone,
`finish.py --side-by-side` for the reference next to the animation.

With no take at all, steps 4 and 5 run on `config/events.sample.json` and a synthesised
click track.

## Over an OBS recording

Record screen, camera and the room microphone in one OBS recording, so they share a clock,
with `log_midi.py` running. Put the recording in `input/` as `take.mkv` (or `.mp4`) next
to `take.mid`, then:

```bash
.venv/bin/python prep.py
blender -b --python-exit-code 1 --python build.py -- --transparent
.venv/bin/python finish.py --over input/take.mkv --width 760 --at W-w-40:H-h-40
```

`--transparent` renders the board, foot, lanes and a soft shadow with no background;
`finish.py --over` lays them on the recording and keeps its audio, in `out/overlay.mp4`.
`--width` is the overlay's width in the recording's pixels and `--at` its top-left corner
(ffmpeg's overlay `x:y`: `W`/`H` are the recording, `w`/`h` the overlay). The MIDI is lined
up with the recording from the pedal clicks in its audio, so keep the room microphone on.

## Recording the presses

```bash
.venv/bin/python log_midi.py
```

Run it on the computer the board is plugged into, next to LoopMind; stop with Ctrl-C. It
only listens. Start it before you start filming. It writes `input/take.mid`.

Which message belongs to which button comes from `"midi"` in the controller config. With
none, the controls are learned from the take in the order they are first pressed, so press
every button once, in the order they are listed in the config, before the demo.

A switch that sends Program Change (the FCB1010) has no release, so its press is shown as a
tap with no hold time.

## Files

| | |
|---|---|
| `config/controller.json` | the board: the Line 6 FBV Shortboard MkII with LoopMind's exact MIDI map. The switch grid is LoopMind's model of the board; the millimetres are estimates. mm, origin at the top-left corner of the top face seen from above, x right, y toward the player |
| `config/controllers/` | other boards (`placeholder.json`: four buttons, with its own sample events) |
| `config/events.json` | yours, not in Git; without it `config/events.sample.json` is used. `[{"button": 1, "down": 1.20, "up": 1.45}]`, seconds from the start of `work/ref.mp4`. Optional, from `track_foot.py`: `approach` (the foot starts forward), `arrive` (it is over the button), `leave` (it starts back), `home` (it is back) |
| `config/style.json` | colours, `"footwear"` (`sneaker` or `sock`), `"outline"` (ink line in mm, 0 for none) |
| `config/camera.json` | written by `match_camera.py`; delete it for the default camera |

LED `mode` per button: `momentary` (lit while held), `toggle` (flips on each press),
`radio` (only the latest press is lit). Optional per board: `"extras"` (a screen as a
`box`, an expression `pedal`), `"view"` and `"foot"` (timing and pose numbers, see
`DEFAULT_FOOT` in `footlib.py`).

The default `"view"` is `"side": "player"`: your own eyes looking down at the board, with
the leg coming in from the bottom of the frame and swinging from the hip. `eye_height`,
`eye_back`, `stand_x` and `lane_length` adjust it. `"side": "audience"` looks back at the
player from in front (`azimuth`, `elevation`).

## What is checked

`build.py` measures the animated mesh on every frame before it renders, and writes
`work/check.json`:

- on every pressed frame, the gap between the sole and the top of the switch (under 1 mm)
- on every frame, how far the foot is inside the body or any switch (under 0.5 mm)
- each pressed frame against its event time (within 2 frames)

`python tests/selftest.py` covers validation, the foot's travel times, LED modes, that an edit stays local, the MIDI
logger (through a virtual port) and the click sync. `python tests/make_test.py` covers `make.py`, job folders and
parameters, with a stand-in for Blender and a drawn clip (needs ffmpeg).

## The hold lanes

A lane runs away from each button. While a button is held, a bar grows out of the board at
80 mm per second; on release it slides away. The bar's length is the hold, and the counter
on its leading end reads the seconds.
