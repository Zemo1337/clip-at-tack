import copy
from pathlib import Path

import numpy as np
import pytest
import trimesh

import clipgen as cg

ROOT = Path(cg.__file__).parent
NANO_STL = ROOT / "models/snowsky_retro_nano_case.stl"
needs_nano = pytest.mark.skipif(not NANO_STL.is_file(), reason="Nano case model not downloaded, see README")
BAND = {"thickness": 5, "width": 14}


def sized(**raw):
    cfg = cg.check_config(raw)
    return cfg, cg.size(cfg)


def nano(**host):
    import yaml
    raw = yaml.safe_load((ROOT / "tests/nano_case.yaml").read_text(encoding="utf-8"))
    raw["host"].update(host)
    return raw


def fuse(raw):
    res = cg.generate(raw, "nano", ROOT / "configs")
    if res.error:
        raise cg.ConfigError(res.error)
    return (res.fused, res.clip, res.sizing.warnings), res.cfg


@pytest.mark.parametrize("material", ["pla", "petg", "pa"])
@pytest.mark.parametrize("grip", ["light", "medium", "firm"])
def test_auto_sizing_meets_grip_and_strain(material, grip):
    cfg, s = sized(object=BAND, grip=grip, material=material)
    assert s.grip == pytest.approx(cfg["grip"], rel=0.1)
    assert s.strain <= s.strain_limit or any("overstrained" in w for w in s.warnings)
    assert s.hooked


def test_stiffness_matches_beam_formula_with_rigid_web():
    d = cg.Dims(20, 23, 2, 6, 1000, 0, 2.5, None, "outside")
    I = 20 * 2 ** 3 / 12
    assert cg.stiffness(d, 20, 1700) == pytest.approx(3 * 1700 * I / 20 ** 3, rel=1e-3)
    # surface strain of an end-loaded cantilever: 3 t y / (2 L^2)
    assert cg.strain_at(d, 20, 1.0, 1700) == pytest.approx(3 * 2 * 1 / (2 * 20 ** 2), rel=1e-3)


def test_wide_object_rests_under_lip():
    _, s = sized(object={"thickness": 5, "width": 60}, clip={"max_length": 25})
    assert not s.hooked and s.dims.length == 25
    assert s.dims.gap - s.dims.lip < 5


def test_flat_clip_on_curve_needs_more_room():
    curved = {**BAND, "radius": 90}
    _, follow = sized(object=curved, clip={"thickness": 1.5, "lip": 1})
    _, flat = sized(object=curved, clip={"thickness": 1.5, "lip": 1, "curve": False})
    assert flat.dims.gap - follow.dims.gap == pytest.approx(cg.sag(90, 20), abs=0.03)


def test_fixed_gap_reports_loose():
    _, s = sized(object=BAND, clip={"gap": 8})
    assert s.grip == 0 and any("loose" in w for w in s.warnings)


@pytest.mark.parametrize("lip", [0, 1.5])
@pytest.mark.parametrize("radius,side", [(None, "outside"), (90, "outside"), (90, "inside"), (40, "outside")])
def test_geometry(lip, radius, side):
    d = cg.Dims(20, 20, 2, 6, 3, lip, 2.5, radius, side)
    solid = cg.build_clip(d, 0.3)
    mesh = cg.to_mesh(solid)
    drop = cg.sag(radius, 20)
    assert mesh.bounds[0] == pytest.approx([0, -0.3, -10], abs=0.02)
    assert mesh.bounds[1][[0, 2]] == pytest.approx([20, 10], abs=0.02)
    assert mesh.body_count == 1
    # inner face and wall measured in the middle and near the edge, before the lip
    for z in (0.0, 9.0):
        hits = np.sort(mesh.ray.intersects_location([[10, -5, z]], [[0, 1, 0]])[0][:, 1])
        shift = 0 if not radius else (1 if side == "outside" else -1) * cg.sag(radius, 2 * z) if z else 0
        assert hits[0] == pytest.approx(6 + shift, abs=0.03)
        assert hits[-1] - hits[0] == pytest.approx(2, abs=0.08)
    tip = mesh.ray.intersects_location([[18.1, -5, 0]], [[0, 1, 0]])[0][:, 1].min()
    assert tip == pytest.approx(6 - lip, abs=0.03)


@needs_nano
def test_nano_case_unchanged_apart_from_clip():
    (part, clip, warnings), cfg = fuse(nano())
    assert part.is_watertight and part.body_count == 1
    assert any("supports" in w for w in warnings)
    below = trimesh.creation.box(bounds=[[60, 70, -5], [120, 95.4, 65]])
    a = trimesh.boolean.intersection([trimesh.load(cfg["host"]["stl"]), below])
    b = trimesh.boolean.intersection([part, below])
    assert abs(a.volume - b.volume) < 1e-3
    assert trimesh.boolean.difference([b, a]).volume < 1e-3
    d = cg.size(cfg).dims
    top = d.gap + d.thickness + (cg.sag(d.radius - d.thickness, d.width) if d.radius else 0)
    expected = [70.5 + d.length, 95.75 + top, 28.8 + d.width / 2]
    assert clip.bounds[1] == pytest.approx(expected, abs=0.03)


@needs_nano
@pytest.mark.parametrize("change,message", [
    ({"point": [70.5, 95.75, 20]}, "protected"),
    ({"point": [60, 95.75, 28.8]}, "stands on"),
    ({"point": [70.5, 97, 28.8]}, "stands on"),
    ({"along": [1, 1, 0]}, "perpendicular"),
])
def test_bad_placement_is_refused(change, message):
    with pytest.raises(cg.ConfigError, match=message):
        fuse(nano(**change))


@needs_nano
def test_layers_across_bend_lower_the_limit():
    cfg = cg.check_config(nano(print_up=[1, 0, 0]), ROOT / "configs")
    assert cg.size(cfg).strain_limit == pytest.approx(0.015 * cg.ACROSS_LAYERS)


@pytest.mark.parametrize("raw,message", [
    ({"clip": {"widht": 3}}, "unknown"),
    ({"object": BAND, "clip": {"gap": -1}}, "gap"),
    ({"clip": {"length": 20}}, "without an object"),
    ({"object": BAND, "material": "wood"}, "material"),
    ({"object": {"thickness": 5}}, "object.width"),
])
def test_bad_config(raw, message):
    with pytest.raises(cg.ConfigError, match=message):
        sized(**copy.deepcopy(raw))


@pytest.mark.parametrize("across,along,expected", [
    (True, True, [7, 5, 20]), (True, False, [3, 5, 20]), (False, True, [7, 5, 12])])
def test_centring_on_a_face(tmp_path, across, along, expected):
    # 40 x 10 x 40 block with a hole through the face and a second block beside it at the same height
    block = trimesh.boolean.difference([trimesh.creation.box(bounds=[[0, -5, 0], [34, 5, 40]]),
                                        trimesh.creation.box(bounds=[[25, -9, 2], [30, 9, 9]])])
    other = trimesh.creation.box(bounds=[[50, -5, 0], [90, 5, 40]])
    trimesh.util.concatenate([block, other]).export(tmp_path / "block.stl")
    cfg = cg.check_config({
        "object": None, "clip": {"length": 20, "thickness": 2, "gap": 5, "lip": 1},
        "host": {"stl": "block.stl", "point": [3, 5, 12], "out": [0, 1, 0], "along": [1, 0, 0]}}, tmp_path)
    assert cg.centred_point(cfg, across, along) == pytest.approx(expected, abs=1e-6)


@needs_nano
def test_centring_needs_a_flat_face():
    cfg = cg.check_config(nano(point=[80, 99, 28.8]), ROOT / "configs")
    with pytest.raises(cg.ConfigError, match="flat face"):
        cg.centred_point(cfg)
