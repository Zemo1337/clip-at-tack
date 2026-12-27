import json

import pytest

import clipgen as cg
import ui_server as ui

NANO_STL = ui.ROOT / "models/snowsky_retro_nano_case.stl"
needs_nano = pytest.mark.skipif(not NANO_STL.is_file(), reason="Nano case model not downloaded, see README")


@pytest.mark.parametrize("folder,name", [
    pytest.param("tests", "nano_case", marks=needs_nano), ("configs", "headband_example"), ("configs", "nano_fit_test")])
def test_payload_is_plain_json(folder, name):
    res = cg.generate(cg.read_yaml(ui.ROOT / f"{folder}/{name}.yaml"), name)
    data = json.loads(json.dumps(ui.payload(res, 0), allow_nan=False))
    assert data["error"] is None
    assert {"clip", "object"} <= {p["key"] for p in data["parts"]}


@pytest.mark.parametrize("extra", [{}, {"radius": 90}, {"radius": 90, "side": "inside", "contact_width": 30}])
def test_held_object_is_closed(extra):
    cfg = cg.check_config({"object": {"thickness": 5, "width": 14, **extra}})
    held = ui.object_mesh(cfg, cg.size(cfg).dims)
    assert held.is_watertight and held.volume > 0
    assert held.bounds[0][1] >= -1e-6


@needs_nano
def test_refused_placement_still_gives_a_preview():
    raw = cg.read_yaml(ui.ROOT / "tests/nano_case.yaml")
    raw["host"]["point"] = [70.5, 95.75, 20]
    res = cg.generate(raw, "nano")
    assert "protected" in ui.payload(res, 0)["error"]
    with pytest.raises(cg.ConfigError):
        cg.export(res, "unused")


def test_notices_updated_code(monkeypatch):
    replies = []
    handler = ui.Handler.__new__(ui.Handler)
    monkeypatch.setattr(handler, "reply", replies.append, raising=False)
    handler.api("GET", "init", {})
    monkeypatch.setattr(ui, "LOADED", [0, 0])
    handler.api("GET", "init", {})
    assert [r["current"] for r in replies] == [True, False]


def test_saving_keeps_comments(tmp_path, monkeypatch):
    path = tmp_path / "n.yaml"
    path.write_text((ui.ROOT / "tests/nano_case.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(ui, "CONFIGS", tmp_path)
    values = cg.read_yaml(path)
    values["clip"]["thickness"] = 1.8
    ui.save_config("n", values)
    assert cg.read_yaml(path) == values
    assert "# thin, because" in path.read_text(encoding="utf-8")
