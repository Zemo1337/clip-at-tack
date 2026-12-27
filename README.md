# ClipAtTack

Parametric clip generator for 3D printing.

Generates 3D-printable J-clips (belt, strap and headband clips) from requirements:
what the clip holds, how firmly, and in which material. It works out the wall, gap,
lip and length, checks the strain, and can fuse the clip onto an existing STL.

## Requirements

Install these separately; they are not part of this project:

- Python 3.11 to 3.14, 64-bit (developed with 3.13)
- the Python packages in `requirements.txt`: build123d, trimesh, manifold3d, numpy, scipy,
  networkx, rtree, matplotlib, PyYAML, ruamel.yaml, and pytest for the tests
- a current browser with WebGL for the web UI

Installing the packages needs internet once (`start-ui.bat` does it on its first start).
After that everything runs offline. three.js 0.160.0 (MIT) for the 3D view is included
in `ui/vendor/three/`.

## Setup and use

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe clipgen.py                          # all configs
.\.venv\Scripts\python.exe clipgen.py configs\nano_case.yaml   # one config
.\.venv\Scripts\python.exe -m pytest                           # tests
```

Each config writes to `out/<name>/`: the clip as STL and STEP, the host with the clip
(`_fused.stl`), a preview and a report. **Read the warnings in the report before printing.**

## Web UI

Start `start-ui.bat`, or `.\.venv\Scripts\python.exe ui_server.py`. It opens
http://127.0.0.1:8766/, is only reachable from this computer and works offline.

- Every change rebuilds the clip. Empty clip fields are worked out from the object, and
  the arrow keys change a number by 0.1 (with Shift by 1).
- **Add STL file** copies a part into `models/`. **Place clip**, then click a surface:
  the clicked point becomes the middle of the closed end. **Turn 90°** turns the clip.
- **Centre on face** centres the whole clip on the flat face it stands on, across its
  width, along its length or both. It stays active for the next click and turn.
- **Parameters** shows a diagram; the letters next to the fields match it.
- A placement that cannot be fused is still shown, together with the reason.
- **Save** writes `configs/<name>.yaml` and keeps its comments. **Export files** writes `out/<name>/`.

## Config

Every clip dimension can be a number or `auto`. See `configs/headband_example.yaml`
(all automatic) and `configs/nano_case.yaml` (fixed dimensions, fused onto a case).

| Setting | Meaning |
|---|---|
| `object.thickness`, `width` | size of the held object; `width` is how far it reaches into the clip |
| `object.squeeze` | how much padding gives when gripped |
| `object.radius`, `side` | curvature, and whether the host sits `outside` or `inside` the curve |
| `object.contact_width` | flat width of the host on the object, needed for `side: inside` |
| `grip` | `light` 1 N, `medium` 2.5 N, `firm` 5 N, or a number in N |
| `material` | `pla`, `petg`, `abs`, `asa`, `pa`, or `{E: MPa, strain: 0.015}` |
| `clip.*` | `width`, `length`, `max_length`, `thickness`, `gap`, `root`, `lip`, `lip_length`, `curve` |
| `host.stl` | part to fuse onto (closed mesh) |
| `host.point`, `out`, `along` | centre of the clip's closed end on the surface, direction away from the surface, direction to the tip |
| `host.print_up` | print direction, for the layer and support warnings |
| `host.remove` | boxes cut off first, such as an old clip |
| `host.keepout` | boxes the clip must not enter |

## How sizing works

The blade and the web are treated as bending beams on a rigid host. The gap is chosen
so the clip is spread just enough to give the wanted grip. The tool then takes the
largest lip (up to 1.5 mm) and the thickest wall that stay under the strain limit while
the lip passes over the object.

Limits of the model:
- Material values are conservative rules of thumb, not measurements.
- A thin or flexible wall under the clip makes it softer than calculated.
- Grip is sensitive to printing tolerance. Try the clip on a small plate first (`configs/nano_fit_test.yaml`).
- The host surface under the clip must be flat.

## Models

STL files are not part of this repo, except `models/fit_test_plate.stl`, a plain block for
trying a clip. `headband_example` and `nano_fit_test` work right away. The other configs need
these files in `models/`, and report which one is missing:

| Save as | Where to get it | Needed by |
|---|---|---|
| `snowsky_retro_nano_case.stl` | [Snowsky Retro Nano CASE w/ Clip](https://makerworld.com/en/models/2187893-snowsky-retro-nano-case-w-clip) by daigo16, CC BY-NC-SA 4.0 | `nano_case`, some of the tests |
| `snowsky_retro_nano_case_easy_slits.stl` | made from the case above, see below | `nano_case_easy_slits` |
| `nano_no_clip.stl` | [Clip for FiiO SnowSky Retro Nano](https://www.thingiverse.com/thing:6974065) by theGuest (the version without the clip), CC BY 4.0 | `nano_snap_case` |

To make the case with slits that print without supports:

```powershell
.\.venv\Scripts\python.exe extras\nano_easy_slits.py models\snowsky_retro_nano_case.stl models\snowsky_retro_nano_case_easy_slits.stl
```

These models belong to their designers and keep their own licences. That also applies to
anything you make from them, such as a case with a new clip: credit the designer when you
share it. Versions of daigo16's case may only be shared non-commercially and under the same licence.

## Not there yet

Other clip types (spring, C and cable clips), dovetail or screw mounting, STEP hosts.

## Licence

AGPL-3.0, see `LICENSE`. three.js in `ui/vendor/three/` is MIT licensed.
