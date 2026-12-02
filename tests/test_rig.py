"""oslhs.rig: loading a machine's rig.toml (no hardware, no gateway)."""

from pathlib import Path

import pytest

from oslhs.rig import RigConfigError, load_rig

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "duke" / "rig.toml"

FRAME = """
[frame]
y_flip = 400.0
z_flip = 200.0
[frame.tools.pipettor]
axis = "ZP"
x = 1.0
y = -2.0
z = 0.5
"""


def write(tmp_path: Path, body: str, waypoints: str = '{"waypoints": {"a.b": {"X": 1, "Y": 2, "ZP": 3}}}') -> Path:
    (tmp_path / "waypoints.json").write_text(waypoints)
    p = tmp_path / "rig.toml"
    p.write_text(body)
    return p


def test_example_loads_and_is_not_calibrated():
    rig = load_rig(EXAMPLE)
    assert rig.calibrated is False            # shipped example must never pass as a calibrated machine
    assert rig.festo_config and rig.festo_config.exists()
    assert (rig.path.parent / rig.section("sim")["festo_config"]).exists()
    assert "tips0.col0.seat" in rig.waypoints and set(rig.frame.tools) == {"pipettor", "gripper"}
    rig.require("deep0.cover.grip", "deep1.cover.release", "tips0.col0.seat")


def test_frame_comes_from_the_file(tmp_path):
    rig = load_rig(write(tmp_path, FRAME + '[deck]\nwaypoints = "waypoints.json"\n'))
    assert rig.frame.to_world({"X": 10.0, "Y": 50.0, "ZP": 20.0}) == (11.0, 348.0, 180.5)
    assert rig.frame.to_machine(11.0, 348.0, 180.5) == {"X": 10.0, "Y": 50.0, "ZP": 20.0}
    assert rig.target == "127.0.0.1:50051" and rig.waypoints["a.b"]["ZP"] == 3


def test_frame_is_required(tmp_path):
    with pytest.raises(RigConfigError, match="frame"):
        load_rig(write(tmp_path, '[deck]\nwaypoints = "waypoints.json"\n'))


def test_pipettor_tool_is_required(tmp_path):
    body = FRAME.replace("[frame.tools.pipettor]", "[frame.tools.gripper]") + '[deck]\nwaypoints = "waypoints.json"\n'
    with pytest.raises(RigConfigError, match="pipettor"):
        load_rig(write(tmp_path, body))


def test_deck_source_is_required(tmp_path):
    with pytest.raises(RigConfigError, match="deck"):
        load_rig(write(tmp_path, FRAME))


def test_missing_waypoints_are_named(tmp_path):
    rig = load_rig(write(tmp_path, FRAME + '[deck]\nwaypoints = "waypoints.json"\n'))
    with pytest.raises(RigConfigError, match="x.y"):
        rig.require("a.b", "x.y")


def test_no_path_and_no_env(monkeypatch):
    monkeypatch.delenv("OSLHS_RIG", raising=False)
    with pytest.raises(RigConfigError, match="OSLHS_RIG"):
        load_rig(None)
