# Project box for the P1S

![The box from above, and turned over with its floor plate lifted off](model.png)

The controller's printed case, on the largest footprint a Bambu Lab P1S plate prints clear of its purge line: 255 x 227 mm. Everything is written by scripts, in mm.

- **Box**: 76.2 mm (3 in) tall, 3 mm walls, twelve 1/4 in holes in the top, 4 x 3 at 2.5 in.
- **Floor plate**: 2 mm, held by eight M3 x 12 flat-head screws into bosses in the box rim.

| Script | Writes |
|---|---|
| `make_box.py` | `p1s-box.step`, both parts |
| `make_print.py` | `p1s-box.3mf`, the Bambu Studio project; `--slice` also slices it into `sliced/` |
| `render.py` | `model.png` |
| `make_pad.py` | `p1s-pad.step`, the plain 2 mm pad |
| `check_*.py` | nothing: they measure the files above and exit 1 on a failure |

## Print

Open `p1s-box.3mf` in Bambu Studio: plate 1 is the box, upside down; plate 2 the floor plate, countersinks up. Both sit at X128, Y142, the only position that fits, so no brim, no skirt and no auto-arrange. PLA at 0.2 mm on the textured plate: about 7 hours and 400 g for the box, 2 hours and 150 g for the plate.

## Rebuild

Needs Python with `build123d`; `make_print.py` also needs Bambu Studio for its command line.

```sh
python -m venv .venv
.venv/Scripts/python -m pip install build123d      # .venv/bin/python on a Mac
.venv/Scripts/python -B make_box.py
.venv/Scripts/python -B make_print.py --slice
```

Run the `check_*.py` scripts after any change to a `make_*.py`. `sliced/` is output and is not kept in Git.
