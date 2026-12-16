"""Check two-hand configuration without opening a hardware session."""

import pytest

pytest.importorskip("dexim.sharpa")

import yaml
from click.testing import CliRunner
from dexim.sharpa.cli import sharpa_group


def validate(*paths):
    return CliRunner().invoke(sharpa_group, ["config", "validate", *map(str, paths)])


@pytest.fixture
def pair(tmp_path):
    for directory in ("sdk", "assets"):
        (tmp_path / directory).mkdir()
    paths = []
    for index, side in enumerate(("left", "right")):
        profile = f"{side}-profile.yaml"
        neutral = f"{side}-neutral.json"
        (tmp_path / profile).touch()
        (tmp_path / neutral).write_text('{"manus_sdk":"3.2"}')
        config = {
            "sharpa": {
                "side": side,
                "glove_id": index + 1,
                "retargeting": {
                    "root_joint_id": 0,
                    "joint_ids": list(range(25)),
                    "assets_dir": "assets",
                    "neutral_alignment": neutral,
                },
            },
            "interface": {
                "mode": "hardware",
                "serial": side,
                "sdk_root": "sdk",
                "profile": profile,
            },
            "node_id": side,
            "data_endpoint": f"tcp://127.0.0.1:{5556 + index}",
        }
        path = tmp_path / f"{side}.yaml"
        path.write_text(yaml.safe_dump(config))
        paths.append(path)
    return paths


def test_pair_resolves_resources_relative_to_yaml(pair):
    result = validate(*pair)
    assert result.exit_code == 0, result.output
    assert "Valid: left" in result.output and "Valid: right" in result.output


def test_pair_rejects_different_sdk_roots(pair, tmp_path):
    left, right = pair
    (tmp_path / "other-sdk").mkdir()
    config = yaml.safe_load(right.read_text())
    config["interface"]["sdk_root"] = "other-sdk"
    right.write_text(yaml.safe_dump(config))
    result = validate(left, right)
    assert result.exit_code == 1
    assert "same SDK root" in result.output


def test_only_paired_check_requires_resources(pair, tmp_path):
    (tmp_path / "left-neutral.json").unlink()
    (tmp_path / "right-profile.yaml").unlink()
    (tmp_path / "sdk").rmdir()
    (tmp_path / "assets").rmdir()
    assert validate(pair[0]).exit_code == 0
    result = validate(*pair)
    assert result.exit_code == 1
    for name in ("left neutral_alignment", "right profile", "sdk_root", "assets_dir"):
        assert name in result.output


def test_calibrate_defaults_to_configured_path(pair, tmp_path, monkeypatch):
    from dexim.sharpa.teleop import calibration

    saved = []
    monkeypatch.setattr(
        calibration, "capture_alignment", lambda _, path: saved.append(path)
    )
    result = CliRunner().invoke(
        sharpa_group, ["calibrate-neutral", "--config", str(pair[0])]
    )
    assert result.exit_code == 0, result.output
    assert saved == [tmp_path / "left-neutral.json"]


def test_calibrate_requires_destination(pair):
    config = yaml.safe_load(pair[0].read_text())
    del config["sharpa"]["retargeting"]["neutral_alignment"]
    pair[0].write_text(yaml.safe_dump(config))
    result = CliRunner().invoke(
        sharpa_group, ["calibrate-neutral", "--config", str(pair[0])]
    )
    assert result.exit_code == 2
    assert "--output" in result.output


@pytest.mark.parametrize("right_side", ["left", "right"])
def test_guided_calibration_checks_both_sides_before_first_pose(
    pair, tmp_path, monkeypatch, right_side
):
    from unittest.mock import Mock, call

    from dexim.sharpa.teleop import manus_sdk32

    monkeypatch.delenv("SHARPA_MANUS_CORE_IP", raising=False)
    sdk = Mock(gloves={1: "left", 2: right_side})
    sdk.begin_calibration.return_value = 1
    sdk.step_info.return_value = ("Flat", "Keep still")
    sdk.calibration.side_effect = [b"left", b"right"]
    monkeypatch.setattr(manus_sdk32, "ManusSdk32", lambda: sdk)
    result = CliRunner().invoke(
        sharpa_group,
        ["calibrate-manus", "--config", str(pair[0]), "--config", str(pair[1])],
        input="\n\n",
    )
    sdk.shutdown.assert_called_once()
    if right_side == "left":
        assert result.exit_code and "expected right" in result.output
        sdk.begin_calibration.assert_not_called()
    else:
        assert result.exit_code == 0, result.output
        assert sdk.finish_calibration.call_args_list == [call(1), call(2)]
        for side in ("left", "right"):
            assert (tmp_path / f"{side}-manus.cal").read_bytes() == side.encode()


@pytest.mark.parametrize("record", ['{}', '{"manus_sdk":"3.1.1.post2"}'])
def test_check_rejects_incompatible_alignment(pair, tmp_path, record):
    (tmp_path / "right-neutral.json").write_text(record)
    result = validate(*pair)
    assert result.exit_code == 1
    assert "right-neutral.json" in result.output
    assert "calibrate" in result.output
