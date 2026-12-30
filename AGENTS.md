<!-- AgentSuite:reference:begin -->
Read and follow the shared baseline at `~/GIT/AgentSuite/AGENTS.md` before working here.
If the checkout is elsewhere, locate `AgentSuite/AGENTS.md` beside this repository's main checkout.
The shared `dtp` and `tdtp` definitions, authorization, and installed result apply in every project and worktree; local lane details do not redefine them.
@~/GIT/AgentSuite/AGENTS.md
<!-- AgentSuite:reference:end -->

# MIDIMind

A 12-button MIDI foot controller and the tools around it: firmware, the printed case, and the videos that show it being played.

- Public repository. Nothing tracked may hold a host name, an address, a home folder or a person's name, and no footage, frame, still, sound or timing taken from a filmed take, ever. `recorder/tests/privacy_test.py` checks for host names, private addresses, home folders, file shares, filmed or take-derived files, anything else that is not text, and PNG and JSON files it does not list (every other picture that is not text is refused; an SVG is text and is not listed), in the folder and in what is staged; run it before every commit. It cannot recognise a person's name: that is up to whoever writes. Takes and everything made from them stay outside the repository.
- Test data and examples are invented: round numbers that match no real take.
- `firmware/esp32` and `firmware/due`: the same circuit (12 buttons in 3 rows of 4, an LED over each, two 74HC595s) for an ESP32 DevKitC and an Arduino Due. PlatformIO projects; `diagram.json` runs in the Wokwi simulator. Wokwi has no Due, so `firmware/due` also builds the same sketch for a Mega (`mega_sim`) with the same pin numbers. The pin table at the top of each `src/main.cpp` and the wiring in `diagram.json` must always match.
- `hardware/p1s`: the project box and pad for a Bambu Lab P1S, written by Python (build123d) as STEP and as a Bambu Studio project. The `check_*.py` scripts measure the exported files; run them after any change to `make_*.py`. `sliced/` is output and stays out of Git. A new or changed PNG, also one inside `p1s-box.3mf`, fails the privacy test until its hash is entered there on purpose, and every other picture that is not text fails; an SVG is text and is not listed.
- `video`: turns a filmed take of a foot on a controller into a cartoon animation in time with it (Blender 5.x, ffmpeg). `video/make.py` does it in one command, each run in its own job folder; `video/README.md` has the steps.
- `recorder`: the page that records camera, microphone and MIDI together and files the take, and the Studio page (`/studio`) that renders a take in the browser. It needs `RECORDER_ROOT`, a takes folder outside this repository. A take leaves the browser only when the server has confirmed every byte and MIDI message of it: a change that drops, replaces or shortens one without a clear question does not ship, and `loss_test.py` gets a case for each new way to fail.
- `skills/midimind-video`: how an agent makes one of these videos.
- One render at a time on any machine: Blender renders are heavy builds. Check that none is running before starting one.
- Stop a test server or render only by its exact process id, never by name or pattern.
- Every process a script starts is started with `creationflags=NO_WINDOW`, because on Windows a console program started from a parent without a console opens a window for each call. Both its stdout and its stderr go somewhere (captured, a file, DEVNULL), because without a window what it prints is lost; `run()` in `video/footlib.py` passes a program's words on. `recorder/tests/windows_test.py` checks both by reading the code. It cannot see libraries that start processes themselves (Playwright in `studio_test.py`, `browser_test.py` and `loss_test.py`, and whatever build123d or Blender do), so those tests belong on a Mac.
- Checks: `video/tests/selftest.py` and `make_test.py` with the video environment; `recorder/tests/server_test.py`, `takes_test.py`, `studio_test.py`, `browser_test.py`, `loss_test.py`, `privacy_test.py` and `windows_test.py` with the recorder environment; `pio run` in each firmware folder (`-e due` and `-e mega_sim` for the Due); the `check_*.py` scripts in `hardware/p1s`.
- Icons: `assets/icons/` is drawn from `assets/logo.svg` by `node ../MindSuite/tools/make-app-icons.mjs --svg assets/logo.svg --out assets/icons`; rerun it whenever the mark changes.
