"""Exercise XR startup and cleanup with all robot and XR interfaces mocked."""

import runpy
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest


@pytest.mark.parametrize(
    "constructor, options",
    [
        ("WaveTelemetry", ["--wave-endpoint", "tcp://127.0.0.1:5556"]),
        ("WaveSession", ["--wave-config", "left.yaml", "--wave-python", "python"]),
    ],
)
def test_wave_startup_failure_skips_homing(monkeypatch, constructor, options):
    for module in (
        "logging_mp", "unitree_sdk2py.core.channel", "unitree_sdk2py.idl.std_msgs.msg.dds_",
        "televuer", "teleimager.image_client", "sshkeyboard", "teleop.robot_control.robot_arm",
        "teleop.robot_control.robot_arm_ik", "teleop.robot_control.wave_session",
        "teleop.utils.episode_writer", "teleop.utils.ipc", "teleop.utils.motion_switcher",
    ):
        monkeypatch.setitem(sys.modules, module, MagicMock())
    arm = sys.modules["teleop.robot_control.robot_arm"].H2_ArmController
    startup = getattr(sys.modules["teleop.robot_control.wave_session"], constructor)
    startup.side_effect = ImportError("missing Wave dependency")
    script = Path(__file__).resolve().parents[1] / "teleop" / "teleop_hand_and_arm.py"
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "argv", [
        str(script), "--arm", "H2", "--ee", "sharpa_wave", "--record", "--motion", "--ipc",
        *options,
    ])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(script), run_name="__main__")
    assert result.value.code == 1
    arm.assert_called_once()
    startup.assert_called_once()
    arm.return_value.ctrl_dual_arm_go_home.assert_not_called()
