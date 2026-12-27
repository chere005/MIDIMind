<img src="assets/logo.svg" width="96" alt="MIDIMind">

# MIDIMind

A 12-button foot controller, built from scratch: the circuit, the case, and the tools that film it being played.

## The circuit: [`firmware/`](firmware)

12 buttons in 3 rows of 4, an LED over each, on an ESP32 or an Arduino Due. It runs in the Wokwi simulator before any soldering.

![The circuit in the Wokwi simulator](docs/images/circuit.png)

## The case: [`hardware/p1s/`](hardware/p1s)

A project box with a screw-on floor plate, sized for a Bambu Lab P1S and written by scripts.

![The project box, closed and open](hardware/p1s/model.png)

## What it plays: LoopMind's pedalboard

The controller is being built to play the pedalboard in [LoopMind](https://github.com/chere005/LoopMind), a looper for guitar.

![LoopMind's pedalboard screen](docs/images/pedalboard.png)

## The demo videos: [`video/`](video) and [`recorder/`](recorder)

`recorder` films a take with the camera, microphone and MIDI together. `video` turns the take into a cartoon foot pressing the same buttons at the same moments.

One command, `video/make.py`, makes the video of a take. The Studio page in `recorder` does the same in a browser: choose a take, set how the foot moves, render, and watch the result beside the take. [`skills/midimind-video`](skills/midimind-video) tells an agent how to do it.

Each folder has its own README.

## Licence

AGPL-3.0-only; see [LICENSE](LICENSE).
