---
name: midimind-video
description: Make or re-make a foot-controller demo video (a cartoon foot pressing the board in time with a filmed take) with MIDIMind's video/make.py or the Studio page. Use when asked to turn a recorded take into the animation, to render it again as a preview, in full quality or side by side with the take, or to change how the animated foot moves or looks (speed, hover, footwear, colour, view).
---

# Foot-controller video from a take

Work in a shell on the computer that runs the recorder, in the MIDIMind repository. No shell? Use the Studio (below).

## 1. Get the take

Takes are in the recorder's takes folder: `takes/<project>/<take>/`, with `take.webm` or `take.mp4`, `take.json`, and `take.mid` when MIDI was recorded. Work on a local copy of the take, outside the repository.

## 2. Make the video

```sh
video/.venv/bin/python video/make.py --take <take folder> --side-by-side
```

The last line printed is the video's path. Everything goes in `video/jobs/<take>/`; only what changed is done again.

| To | Add |
|---|---|
| see the animation alone | leave out `--side-by-side` |
| make the final 1080p60 | `--full` |
| give the presses | `--events <file>` |
| change the movement or look | `--set foot.travel_out=1.2 --set style.footwear=sock` (remembered; `--defaults` forgets them) |
| keep a variant beside the first | `--job video/jobs/<take>-slow --prepared video/jobs/<take>` |
| use a fixed pace, not the filmed foot's | `--no-follow` |

`job.json` in the job folder has the step, the frame count, warnings and any error. Exit codes are in `--help`.

## 3. A take without MIDI (exit code 2)

The clicks give times, never buttons, so somebody has to look:

1. Open the pictures in `video/jobs/<take>/work/candidates/`. Each shows the foot from just before a click to just after. The message lists which clicks look like a press and its release.
2. Find the switch under the toe. Button ids, labels and positions are in `video/config/controller.json`; the camera may film the board upside down or from the side, so read the lettering, do not count.
3. Write `[{"button": 9, "down": 4.0, "up": 6.0}, ...]` to a file in the job folder, or in a scratch folder outside the repository, and run again with `--events <file>`.

If a picture does not settle which button it is, ask. Do not guess.

## 4. Judge the result

- Render side by side. Pull a frame at each `down` and `up` and look: `ffmpeg -ss 4 -i <video> -frames:v 1 <scratch>/press1.png`. Both feet must be on the same button at the same time.
- Do the same halfway between presses: the feet should be away from the board together.
- Read `warnings` in `job.json`: the foot inside the board, or a press off its time.
- `work/foot-times.jpg` shows the filmed frames at the times the foot was judged to set out, arrive, leave and be back.

## 5. What the settings change

| Setting | In plain words | Default |
|---|---|---|
| `foot.travel_out` | seconds the foot takes to reach the button; more is slower | 0.9 |
| `foot.rest_after` | a longer gap than this sends the foot back off the board | 1.3 |
| `foot.lead_hover` | seconds it hangs over the button before pressing | 0.25 |
| `foot.lag_hover` | seconds until it hangs over the button again after the release | 0.2 |
| `foot.hover_height` | how high it hangs, mm | 40 |
| `style.footwear` | `sneaker` or `sock` | sneaker |
| `style.sock` | colour of the shoe or the sock | #1F8F8A |
| `view.side` | `player` (looking down at your own foot) or `audience` | player |

`travel_out` and `rest_after` only show with `--no-follow`, or where the filmed foot could not be measured. Press times never move. A wrong name is refused with the list of known ones.

## Without a shell: the Studio

Open the recorder page and choose Studio. Pick the take, confirm the presses, set the sliders, press Render. The videos are kept with the take, in `renders/`.

## Traps

- One render at a time on the computer. Exit code 3 means one is running: wait, do not stop it. Stop your own runs only by their exact process id, never by name.
- A preview takes a few minutes for a short take; full quality takes much longer. Run it in the background.
- Takes, stills, contact sheets and side-by-side videos show a person. They never go in Git, and are not sent or published anywhere.
