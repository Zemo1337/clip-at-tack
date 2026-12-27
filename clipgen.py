"""ClipAtTack: generate 3D-printable J-clips from requirements.

    python clipgen.py                       build every config in configs/
    python clipgen.py configs/nano_case.yaml

A config says what the clip holds, how firmly, and in which material. Every clip
dimension left on "auto" is worked out from that. The clip is exported alone (STL +
STEP) and, with a `host`, fused onto an existing STL. All values in mm, N and MPa.

Clip axes: X = from the closed end (0) to the tip, Y = away from the mounting
surface (0), Z = clip width, centred. The held object runs along Z.
"""
import argparse
import copy
import math
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import trimesh
import yaml
from build123d import (Axis, Polyline, Pos, RectangleRounded, Rot,
                       export_step, export_stl, extrude, fillet, make_face, revolve)

ROOT = Path(__file__).resolve().parent

# E = stiffness of printed parts along the layers, strain = limit for repeated opening.
# Conservative rules of thumb, not measured values: confirm with a test print.
MATERIALS = {
    "pla": {"E": 2500, "strain": 0.010},
    "petg": {"E": 1700, "strain": 0.015},
    "abs": {"E": 1800, "strain": 0.015},
    "asa": {"E": 1800, "strain": 0.015},
    "pa": {"E": 1200, "strain": 0.025},
}
ACROSS_LAYERS = 0.4          # share of the strain limit left when layers cross the bend
GRIP = {"light": 1.0, "medium": 2.5, "firm": 5.0}
MIN_THICKNESS, MAX_THICKNESS = 1.2, 4.0
MAX_LIP, MIN_LIP = 1.5, 0.5
FIT_CLEARANCE = 0.5          # room between the object and the lip

DEFAULTS = {
    "object": None,          # see OBJECT
    "grip": "medium",        # light / medium / firm, or a force in N
    "material": "petg",      # name, or {E: ..., strain: ...}
    "clip": {
        "width": 20.0,
        "length": "auto",    # overall
        "max_length": 40.0,  # limit for auto length
        "thickness": "auto",
        "gap": "auto",       # clip inner face to mounting surface
        "root": "auto",      # thickness of the web at the closed end
        "lip": "auto",       # lip height, 0 = none
        "lip_length": 2.5,
        "curve": "auto",     # auto = follow the object, false = flat, or a radius
        "side": "outside",   # flat/fixed radius without an object: see object.side
    },
    "host": None,            # see HOST
}
OBJECT = {
    "thickness": None,
    "width": None,           # how far it reaches into the clip
    "squeeze": 0.0,          # how much it compresses when gripped
    "radius": None,          # curvature along Z, null = straight
    "side": "outside",       # host sits outside or inside of the curve
    "contact_width": None,   # flat host width along Z, needed for side: inside
}
HOST = {
    "stl": None,
    "point": None,           # centre of the clip's closed end, on the surface
    "out": [0, 1, 0],        # away from the surface
    "along": [1, 0, 0],      # closed end -> tip
    "print_up": [0, 0, 1],
    "embed": 0.3,            # overlap into the host
    "remove": [],            # boxes {min, max} cut off the host first
    "keepout": [],           # boxes {name, min, max} the clip must not enter
}


class ConfigError(Exception):
    pass


def merge(defaults, override, where):
    if not isinstance(override, dict):
        raise ConfigError(f"{where} must be a mapping")
    unknown = set(override) - set(defaults)
    if unknown:
        raise ConfigError(f"unknown setting in {where}: {', '.join(sorted(map(str, unknown)))}")
    return {**copy.deepcopy(defaults), **override}


def number(value, name, low=0.0, allow_low=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ConfigError(f"{name} must be a number, got {value!r}")
    if value < low or (value == low and not allow_low):
        raise ConfigError(f"{name} must be {'at least' if allow_low else 'more than'} {low:g}")
    return float(value)


def vector(value, name):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ConfigError(f"{name} must be a list of three numbers")
    return np.array([number(v, name, -math.inf) for v in value])


def sag(radius, width):
    """How far a curve of this radius drops away over a flat of this width."""
    if radius is None:
        return 0.0
    if radius <= width / 2:
        raise ConfigError(f"radius {radius:g} is too small for a width of {width:g}")
    return radius - math.sqrt(radius ** 2 - (width / 2) ** 2)


def read_yaml(path):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def check_config(raw, base=ROOT):
    cfg = merge(DEFAULTS, raw, "config")
    clip = cfg["clip"] = merge(DEFAULTS["clip"], cfg["clip"], "clip")
    for key in ("width", "max_length", "lip_length"):
        clip[key] = number(clip[key], f"clip.{key}")
    for key in ("length", "thickness", "gap", "root", "lip"):
        if clip[key] != "auto":
            clip[key] = number(clip[key], f"clip.{key}", allow_low=key == "lip")
    if clip["curve"] not in ("auto", False):
        clip["curve"] = number(clip["curve"], "clip.curve")

    if isinstance(cfg["material"], str):
        name = cfg["material"].lower()
        if name not in MATERIALS:
            raise ConfigError(f"unknown material {name}, use one of {', '.join(MATERIALS)} or {{E, strain}}")
        cfg["material"] = {"name": name.upper(), **MATERIALS[name]}
    else:
        mat = merge({"name": "custom", "E": None, "strain": None}, cfg["material"], "material")
        number(mat["E"], "material.E")
        number(mat["strain"], "material.strain")
        cfg["material"] = mat
    if isinstance(cfg["grip"], str):
        if cfg["grip"] not in GRIP:
            raise ConfigError(f"grip must be {', '.join(GRIP)} or a force in N")
        cfg["grip"] = GRIP[cfg["grip"]]
    cfg["grip"] = number(cfg["grip"], "grip")

    if cfg["object"] is None:
        missing = [k for k in ("length", "thickness", "gap", "lip") if clip[k] == "auto"]
        if missing:
            raise ConfigError(f"without an object, set clip.{', clip.'.join(missing)}")
        side = clip["side"]
    else:
        obj = cfg["object"] = merge(OBJECT, cfg["object"], "object")
        obj["thickness"] = number(obj["thickness"], "object.thickness")
        obj["width"] = number(obj["width"], "object.width")
        obj["squeeze"] = number(obj["squeeze"], "object.squeeze", allow_low=True)
        if obj["squeeze"] >= obj["thickness"]:
            raise ConfigError("object.squeeze must be smaller than object.thickness")
        if obj["radius"] is not None:
            obj["radius"] = number(obj["radius"], "object.radius")
            if obj["side"] == "inside":
                if obj["contact_width"] is None:
                    raise ConfigError("object.side: inside needs object.contact_width")
                obj["contact_width"] = number(obj["contact_width"], "object.contact_width")
        side = clip["side"] = obj["side"]
    if side not in ("outside", "inside"):
        raise ConfigError("side must be outside or inside")

    if cfg["host"] is not None:
        host = cfg["host"] = merge(HOST, cfg["host"], "host")
        if not host["stl"]:
            raise ConfigError("host.stl is missing")
        host["stl"] = (base / host["stl"]).resolve()
        if not host["stl"].is_file():
            raise ConfigError(f"host.stl not found: {host['stl']}")
        for key in ("point", "out", "along", "print_up"):
            host[key] = vector(host[key], f"host.{key}")
        for key in ("out", "along", "print_up"):
            length = np.linalg.norm(host[key])
            if length == 0:
                raise ConfigError(f"host.{key} must not be zero")
            host[key] = host[key] / length
        skew = host["out"] @ host["along"]
        if abs(skew) > 0.02:
            raise ConfigError("host.out and host.along must be perpendicular")
        along = host["along"] - skew * host["out"]              # remove rounding errors
        host["along"] = along / np.linalg.norm(along)
        host["embed"] = number(host["embed"], "host.embed")
        for key in ("remove", "keepout"):
            boxes = []
            for i, b in enumerate(host[key]):
                b = merge({"name": f"{key} {i + 1}", "min": None, "max": None}, b, f"host.{key}")
                b["min"], b["max"] = vector(b["min"], f"{key}.min"), vector(b["max"], f"{key}.max")
                if not (b["min"] < b["max"]).all():
                    raise ConfigError(f"host.{key} '{b['name']}': min must be below max")
                boxes.append(b)
            host[key] = boxes
    return cfg


# ---------------------------------------------------------------- sizing

@dataclass
class Dims:
    width: float
    length: float
    thickness: float
    gap: float
    root: float
    lip: float
    lip_length: float
    radius: float | None     # curve of the clip's inner face
    side: str


@dataclass
class Sizing:
    dims: Dims
    strain_limit: float
    max_opening: float       # tip deflection at the strain limit
    grip: float | None = None
    opening: float | None = None
    strain: float | None = None
    hooked: bool | None = None
    warnings: list = field(default_factory=list)


def stiffness(d, reach, E):
    """N per mm of opening at `reach` from the web: bending blade plus bending web.

    The host is taken as rigid.
    """
    I_blade = d.width * d.thickness ** 3 / 12
    I_web = d.width * d.root ** 3 / 12
    height = d.gap + d.thickness / 2
    return E / (reach ** 3 / (3 * I_blade) + reach ** 2 * height / I_web)


def strain_at(d, reach, opening, E):
    force = opening * stiffness(d, reach, E)
    section = d.width * min(d.thickness, d.root) ** 2 / 6
    return force * reach / (E * section)


def size(cfg):
    clip, obj, mat = cfg["clip"], cfg["object"], cfg["material"]
    E, limit, warnings = mat["E"], mat["strain"], []
    host = cfg["host"]
    if host is not None:
        z_axis = np.cross(host["along"], host["out"])
        if abs(z_axis @ host["print_up"]) < 0.9:
            limit *= ACROSS_LAYERS
            warnings.append("layers run across the bend of the clip in this print direction, "
                            f"so only {limit * 100:.1f} % strain is allowed")

    curve = clip["curve"]
    if curve == "auto":
        radius = None
        if obj and obj["radius"]:
            # the clip touches the far side of the object
            radius = obj["radius"] + (-obj["thickness"] if obj["side"] == "outside" else obj["thickness"])
            if radius <= clip["width"] / 2 + 1:
                raise ConfigError("the object curves too tightly for this clip width")
    else:
        radius = curve or None

    def dims(th, lip, gap, length):
        root = clip["root"] if clip["root"] != "auto" else round(1.5 * th, 2)
        return Dims(clip["width"], length, th, gap, root, lip, clip["lip_length"], radius, clip["side"])

    if obj is None:
        d = dims(clip["thickness"], clip["lip"], clip["gap"], clip["length"])
        check_dims(d)
        reach = d.length - d.root - d.lip_length / 2
        return Sizing(d, limit, limit / strain_at(d, reach, 1.0, E), warnings=warnings)

    # Height the clip has to span, including what the curvature costs
    height = obj["thickness"]
    if obj["radius"]:
        if obj["side"] == "inside":
            height += sag(obj["radius"], obj["contact_width"])
        elif radius is None:
            height += sag(obj["radius"], clip["width"])
    pressed = height - obj["squeeze"]
    min_bite = 0.15 if obj["squeeze"] >= 0.5 else 0.3      # printing tolerance

    def candidate(th, lip):
        root = clip["root"] if clip["root"] != "auto" else round(1.5 * th, 2)
        wanted = root + obj["width"] + (FIT_CLEARANCE + lip + clip["lip_length"] if lip else 0)
        length = clip["length"] if clip["length"] != "auto" else math.ceil(min(wanted, clip["max_length"]) * 2) / 2
        hooked = lip > 0 and length >= wanted - 1e-6
        reach_lip = length - root - clip["lip_length"] / 2
        reach = min(obj["width"], length - root) if (hooked or not lip) else reach_lip
        if min(reach, reach_lip) <= 1:
            raise ConfigError("clip too short for its root and lip")
        contact_lip = 0 if hooked else lip        # a lip that rests on the object does the gripping
        if clip["gap"] != "auto":
            gap = clip["gap"]
        else:
            gap = pressed + contact_lip
            for _ in range(20):                   # the gap changes the web height, so iterate
                gap = pressed + contact_lip - cfg["grip"] / stiffness(dims(th, lip, max(gap, 0.5), length), reach, E)
            gap = round(gap, 2)
        if gap <= lip:
            return None
        d = dims(th, lip, gap, length)
        bite = pressed + contact_lip - gap
        opening = max(0.0, pressed + lip - gap)
        at = reach_lip if lip else reach
        return Sizing(d, limit, limit / strain_at(d, at, 1.0, E), max(0.0, bite) * stiffness(d, reach, E),
                      opening, strain_at(d, at, opening, E), hooked), bite

    lips = [clip["lip"]] if clip["lip"] != "auto" else np.arange(MAX_LIP, MIN_LIP - 0.01, -0.1).round(2).tolist()
    walls = ([clip["thickness"]] if clip["thickness"] != "auto"
             else np.arange(MAX_THICKNESS, MIN_THICKNESS - 0.01, -0.1).round(2).tolist())
    # Largest lip first, then the thickest wall that is neither overstrained nor too stiff
    # for the print tolerance. Failing that, the springiest one within
    # the strain limit, and as a last resort the least strained one.
    found = [c for lip in lips for th in walls if (c := candidate(th, lip))]
    if not found:
        raise ConfigError("the object is too thin for this lip and grip")
    fits = [c for c in found if c[0].strain <= limit]
    good = [c for c in fits if c[1] >= min_bite - 1e-6]
    best, bite = good[0] if good else max(fits, key=lambda c: c[1]) if fits else min(found, key=lambda c: c[0].strain)
    check_dims(best.dims)
    best.warnings = warnings
    if best.strain > limit:
        warnings.append(f"overstrained: {best.strain * 100:.1f} % when opened, limit {limit * 100:.1f} %. "
                        "Use a longer clip, a smaller lip, less grip or a tougher material")
    if bite <= 0:
        warnings.append(f"loose: the object is {-bite:.2f} mm thinner than the space for it")
    elif bite < min_bite:
        warnings.append(f"the grip comes from only {bite:.2f} mm of spring, so printing tolerance "
                        "will change it a lot")
    if best.dims.lip and not best.hooked:
        warnings.append("the object is wider than the clip, so the lip presses on it instead of hooking behind it")
    return best


def check_dims(d):
    if d.lip and d.lip >= d.gap:
        raise ConfigError("the lip would touch the mounting surface: make it smaller than the gap")
    if d.length < d.root + (d.lip + d.lip_length if d.lip else 0) + 2:
        raise ConfigError("clip too short for its root and lip")


# ---------------------------------------------------------------- geometry

def face(points, fillets):
    """Closed XY profile. `fillets` maps a corner index to its radius."""
    shape = make_face(Polyline(*points, close=True))
    for i, r in fillets.items():
        if r > 0.02:
            corner = min(shape.vertices(), key=lambda v: math.dist((v.X, v.Y), points[i]))
            shape = fillet(corner, r)
    return shape


def build_clip(d, embed=0.0):
    L, th, g, root, w = d.length, d.thickness, d.gap, d.root, d.width
    drop = sag(d.radius, w)
    r_in = min(1.0, g / 4, (L - root) / 6)
    r_out = min(root, th) * 0.95
    web_top = g + th - r_out - 0.01 - (drop if d.side == "inside" else 0)
    low = min(g - r_in, web_top) - drop - 0.2
    if low - drop < 0:
        raise ConfigError("the clip curves too much for its gap: use a narrower clip or curve: false")

    points = [(0, low), (root, low), (root, g)]
    fillets = {2: r_in}
    if d.lip:
        c = min(0.8 * d.lip, d.lip_length / 2)
        points += [(L - d.lip_length - d.lip, g), (L - d.lip_length, g - d.lip),
                   (L - c, g - d.lip), (L, g - d.lip + c)]
    else:
        points.append((L, g))
    fillets[len(points)] = min(0.4, th / 4)
    points += [(L, g + th), (0, g + th)]
    fillets[len(points) - 1] = r_out
    arm = face(points, fillets)

    if d.radius:
        # the whole arm turns around the object's centre line, parallel to X
        y = g + d.radius if d.side == "outside" else g - d.radius
        angle = 2 * math.degrees(math.asin(min(1.0, (w / 2 + 0.5) / (d.radius - max(th, d.lip)))))
        swept = revolve(arm, Axis((0, y, 0), (1, 0, 0)), angle)
        arm = Pos(0, y, 0) * Rot(X=-angle / 2) * Pos(0, -y, 0) * swept
    else:
        arm = extrude(arm, w / 2, both=True)

    r_foot = min(1.0, g / 4)
    foot = face([(0, -embed), (root + r_foot + 0.05, -embed), (root + r_foot + 0.05, 0), (root, 0),
                 (root, web_top), (0, web_top)] if embed else
                [(0, 0), (root + r_foot + 0.05, 0), (root + r_foot + 0.05, 0.01), (root, 0.01),
                 (root, web_top), (0, web_top)], {3: r_foot})
    body = arm + extrude(foot, w / 2, both=True)

    # cut to width and round the tip corners
    r_tip = min(3.0, w / 4)
    plan = Pos(L / 2 - 10, 0, 0) * Rot(X=90) * extrude(RectangleRounded(L + 20, w, r_tip), 500, both=True)
    body = (body & plan).clean()
    solids = body.solids()
    if len(solids) != 1 or not solids[0].is_valid:
        raise ConfigError("these dimensions do not give a single valid solid")
    return solids[0]


def to_mesh(solid):
    vertices, triangles = solid.tessellate(0.01, 0.1)
    mesh = trimesh.Trimesh([(v.X, v.Y, v.Z) for v in vertices], triangles)
    mesh.merge_vertices()
    if not mesh.is_watertight:
        raise ConfigError("the clip mesh is not closed")
    return mesh


@lru_cache(maxsize=4)
def read_stl(path, mtime):
    part = trimesh.load(path, force="mesh")
    if not isinstance(part, trimesh.Trimesh) or part.is_empty:
        raise ConfigError(f"{path.name} has no geometry")
    if not part.is_watertight:
        raise ConfigError(f"{path.name} is not a closed mesh, repair it first")
    return part, part.body_count


def load_host(host):
    """The host with the `remove` boxes cut off, and its number of bodies."""
    part, bodies = read_stl(host["stl"], host["stl"].stat().st_mtime)
    for b in host["remove"]:
        part = trimesh.boolean.difference([part, trimesh.creation.box(bounds=[b["min"], b["max"]])])
    if part.is_empty:
        raise ConfigError("the remove boxes cut away the whole host")
    return part, bodies


def placement(host):
    """Matrix from clip axes to host axes."""
    place = np.eye(4)
    place[:3, :3] = np.column_stack([host["along"], host["out"], np.cross(host["along"], host["out"])])
    place[:3, 3] = host["point"]
    return place


def centred_point(cfg, across=True, along=True):
    """host.point moved so that the whole clip is centred on the flat face it stands on.

    The centre is the middle of the face's outline, so holes in it do not matter.
    """
    host = cfg["host"]
    if host is None:
        raise ConfigError("there is no part to centre the clip on")
    part, _ = load_host(host)
    point, out = host["point"], host["out"]
    flat = np.flatnonzero((part.face_normals @ out > 0.9995)
                          & (np.abs((part.triangles_center - point) @ out) < 0.05))
    if not len(flat):
        raise ConfigError("the clip does not stand on a flat face, place it on one first")
    pairs = part.face_adjacency[np.isin(part.face_adjacency, flat).all(axis=1)]
    faces = trimesh.graph.connected_components(pairs, nodes=flat)
    near = trimesh.triangles.closest_point(part.triangles[flat], np.tile(point, (len(flat), 1)))
    nearest = flat[np.linalg.norm(near - point, axis=1).argmin()]
    corners = part.triangles[next(f for f in faces if nearest in f)].reshape(-1, 3)

    def middle(axis):
        reach = corners @ axis
        return (reach.min() + reach.max()) / 2

    side = np.cross(host["along"], out)
    if across:
        point = point + side * (middle(side) - point @ side)
    if along:
        start = middle(host["along"]) - size(cfg).dims.length / 2
        point = point + host["along"] * (start - point @ host["along"])
    return point


def fuse(host, part, bodies, clip, d):
    """Joins the placed clip to the host. Returns the result and any warnings."""
    place = placement(host)
    for b in host["keepout"]:
        hit = trimesh.boolean.intersection([clip, trimesh.creation.box(bounds=[b["min"], b["max"]])])
        if not hit.is_empty and hit.volume > 1e-3:
            raise ConfigError(f"the clip enters the protected area '{b['name']}'")
    # the whole foot has to stand on material
    xs, zs = np.linspace(0.05, d.root - 0.05, 5), np.linspace(-d.width / 2 + 0.05, d.width / 2 - 0.05, 15)
    probe = np.array([(x, -host["embed"] / 2, z) for x in xs for z in zs])
    supported = part.contains(trimesh.transform_points(probe, place)).mean()
    if supported < 0.99:
        raise ConfigError(f"only {supported * 100:.0f} % of the clip's foot stands on the host, "
                          "check host.point, out and along")
    # apart from the foot, nothing may touch the host
    lifted = clip.copy().apply_translation(host["out"] * (host["embed"] + 0.02))
    clash = trimesh.boolean.intersection([part, lifted])
    if not clash.is_empty and clash.volume > 1e-2:
        raise ConfigError("the clip runs into another part of the host")

    result = trimesh.boolean.union([part, clip])
    if not result.is_watertight or result.body_count != bodies:
        raise ConfigError("fusing did not give a closed part")
    warnings = []
    rise = (clip.vertices @ host["print_up"]).min() - (part.vertices @ host["print_up"]).min()
    if rise > 0.3:
        warnings.append(f"the clip starts {rise:.0f} mm above the bed: print with supports")
    return result, warnings


# ---------------------------------------------------------------- output

def report_text(name, cfg, s, volume):
    d, mat = s.dims, cfg["material"]
    curve = f"curved, radius {d.radius:g} ({d.side})" if d.radius else "flat"
    lines = [
        f"{name}",
        f"clip       {d.width:g} wide x {d.length:g} long, wall {d.thickness:g}, web {d.root:g}, {curve}",
        f"space      gap {d.gap:g}, lip {d.lip:g}, opening at the lip {d.gap - d.lip:.2f}, "
        f"depth {d.length - d.root:g} (to the lip {d.length - d.root - (d.lip_length + d.lip if d.lip else 0):g})",
    ]
    if s.grip is not None:
        lines += [f"grip       {s.grip:.1f} N (wanted {cfg['grip']:g} N)",
                  f"opening    {s.opening:.2f} mm to put it on, strain {s.strain * 100:.2f} % "
                  f"of {s.strain_limit * 100:.2f} % allowed"]
    lines += [f"limit      opens up to {s.max_opening:.1f} mm in {mat['name']} before the strain limit",
              f"material   {volume / 1000:.2f} cm3 (clip only)"]
    if cfg["host"] is not None:
        lines.append("note       the host is treated as rigid: a thin wall under the clip makes it softer")
    return "\n".join(lines + [f"WARNING    {w}" for w in s.warnings])


def render_preview(path, mesh, title, up):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    turn = trimesh.geometry.align_vectors(up, [0, 0, 1])
    mesh = mesh.copy().apply_transform(turn)
    # matplotlib sorts whole triangles by depth, so large ones have to be split
    mesh = mesh.subdivide_to_size(max(mesh.extents) / 40, max_iter=20)
    light = np.array([0.4, -0.5, 0.77])
    shade = 0.45 + 0.55 * np.clip(mesh.face_normals @ light * 0.5 + 0.5, 0, 1)
    colors = np.column_stack([shade * 1.0, shade * 0.83, shade * 0.1])
    fig = plt.figure(figsize=(13, 5))
    for i, (elev, azim) in enumerate([(25, 55), (25, 235), (89.9, -90)]):
        ax = fig.add_subplot(1, 3, i + 1, projection="3d", proj_type="ortho")
        ax.add_collection3d(Poly3DCollection(mesh.triangles, facecolors=colors, edgecolors=colors, linewidths=0.2))
        lo, hi = mesh.bounds
        ax.set(xlim=(lo[0], hi[0]), ylim=(lo[1], hi[1]), zlim=(lo[2], hi[2]))
        ax.set_box_aspect(hi - lo)
        ax.view_init(elev, azim)
        ax.set_axis_off()
    fig.suptitle(title)
    fig.savefig(path, dpi=90, bbox_inches="tight")
    plt.close(fig)


@dataclass
class Result:
    name: str
    cfg: dict
    sizing: Sizing
    solid: object                 # clip alone, in clip axes
    host: object = None           # trimmed host mesh
    clip: object = None           # clip mesh, in host axes
    fused: object = None
    error: str | None = None      # why the clip could not be fused

    @property
    def report(self):
        return report_text(self.name, self.cfg, self.sizing, self.solid.volume)


def generate(raw, name, base=ROOT / "configs"):
    cfg = check_config(raw, Path(base))
    s = size(cfg)
    res = Result(name, cfg, s, build_clip(s.dims))
    host = cfg["host"]
    if host is not None:
        res.host, bodies = load_host(host)
        res.clip = to_mesh(build_clip(s.dims, host["embed"])).apply_transform(placement(host))
        try:
            res.fused, extra = fuse(host, res.host, bodies, res.clip, s.dims)
            s.warnings += extra
        except ConfigError as e:
            res.error = str(e)
    return res


def export(res, out_root=ROOT / "out", preview=True):
    if res.error:
        raise ConfigError(res.error)
    out = Path(out_root) / res.name
    out.mkdir(parents=True, exist_ok=True)
    fused_path = out / f"{res.name}_fused.stl"
    export_stl(res.solid, str(out / f"{res.name}_clip.stl"), tolerance=0.01, angular_tolerance=0.1)
    export_step(res.solid, str(out / f"{res.name}_clip.step"))
    if res.fused is not None:
        res.fused.export(fused_path)
    else:
        fused_path.unlink(missing_ok=True)      # would be from an older config
    (out / f"{res.name}_report.txt").write_text(res.report + "\n", encoding="utf-8")
    if preview:
        up = res.cfg["host"]["print_up"] if res.fused is not None else np.array([0.0, 0.0, 1.0])
        render_preview(out / f"{res.name}_preview.png",
                       res.fused if res.fused is not None else to_mesh(res.solid), res.name, up)
    return out


def build(path, out_root=ROOT / "out", preview=True):
    path = Path(path)
    res = generate(read_yaml(path), path.stem, path.parent)
    export(res, out_root, preview)
    return res.report


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("configs", nargs="*", help="YAML config files (default: configs/*.yaml)")
    ap.add_argument("--out", default=str(ROOT / "out"), help="output folder")
    ap.add_argument("--no-preview", action="store_true", help="skip the PNG preview")
    args = ap.parse_args()
    failed = False
    for path in args.configs or sorted((ROOT / "configs").glob("*.yaml")):
        try:
            print(build(path, args.out, not args.no_preview) + "\n")
        except (ConfigError, OSError, yaml.YAMLError) as e:
            print(f"{path}: {e}", file=sys.stderr)
            failed = True
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
