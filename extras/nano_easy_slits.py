"""Make the snap tongue of the Snowsky Retro Nano case printable without supports
in its slits (printed standing, Z up).

    python extras/nano_easy_slits.py models/snowsky_retro_nano_case.stl models/snowsky_retro_nano_case_easy_slits.stl

- round relief at the closed end of both slits, so there is no sharp corner that
  can start a split between two layers
- a thin tab across the open end of both slits: the wall above then prints as a bridge.
  Cut both tabs after printing, otherwise the tongue cannot move
- 45 degree slope under the hook of the tongue, which otherwise starts in mid-air
"""
import sys

import numpy as np
import trimesh

WALL_Y = (94.75, 95.75)
RIM_X, SLIT_END_X = 71.0, 89.25
LOW, HIGH = (15.05, 16.05), (41.55, 42.55)      # slits; the tongue lies between them
HOOK_X, HOOK_Y = (70.5, 71.5), 90.65
RELIEF_D = 2.4
TAB = 0.8                                        # two 0.4 mm lines


def relief(slit):
    """Hole through the wall just below the top edge of the slit, where the bridge has to land."""
    hole = trimesh.creation.cylinder(RELIEF_D / 2, height=3, sections=64)
    hole.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
    hole.apply_translation([SLIT_END_X, sum(WALL_Y) / 2, slit[1] - RELIEF_D / 2])
    return hole


def tab(slit):
    return trimesh.creation.box(bounds=[[RIM_X, WALL_Y[0], slit[0] - 0.3], [RIM_X + TAB, WALL_Y[1], slit[1] + 0.3]])


def hook_slope():
    """Wedge under the hook: nothing at the wall, full hook depth further up."""
    depth = WALL_Y[0] - HOOK_Y
    y0, z0 = HOOK_Y - 0.1, LOW[1]
    points = [(x, y, z) for x in (HOOK_X[0] - 0.1, HOOK_X[1] + 0.1)
              for y, z in ((y0, z0 - 0.1), (y0, z0 + depth + 0.1), (WALL_Y[0] + 0.1, z0 - 0.1))]
    return trimesh.convex.convex_hull(points)


def main(source, target):
    case = trimesh.load(source, force="mesh")
    part = trimesh.boolean.difference([case, relief(LOW), relief(HIGH), hook_slope()])
    part = trimesh.boolean.union([part, tab(LOW), tab(HIGH)])
    if not part.is_watertight or part.body_count != case.body_count:
        raise SystemExit("result is not a single closed part, nothing written")
    part.export(target)
    print(f"{target}: removed {trimesh.boolean.difference([case, part]).volume:.1f} mm3, "
          f"added {trimesh.boolean.difference([part, case]).volume:.1f} mm3")


if __name__ == "__main__":
    main(*sys.argv[1:3])
