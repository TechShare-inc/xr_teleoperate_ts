"""Run the Thor XR loop and JSON writer without a headset or robot."""

import json
import logging
import runpy
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("tabletop", [False, True])
def test_dual_wave_recording_loses_right_action(monkeypatch, tmp_path, tabletop):
    monkeypatch.setattr("tools.thor_services.SITE", tmp_path)
    monkeypatch.setattr("tools.thor_services.camera_online", lambda host: True)
    for module in (
        "unitree_sdk2py.core.channel",
        "unitree_sdk2py.idl.std_msgs.msg.dds_",
        "televuer",
        "teleimager.image_client",
        "sshkeyboard",
        "teleop.robot_control.robot_arm",
        "teleop.robot_control.robot_arm_ik",
        "teleop.robot_control.wave_session",
        "teleop.utils.ipc",
        "teleop.utils.motion_switcher",
        "teleop.utils.rerun_visualizer",
        "cv2",
    ):
        monkeypatch.setitem(sys.modules, module, MagicMock())
    monkeypatch.setitem(sys.modules, "logging_mp", logging)
    # Keep the writer with its mocked image encoder private to this test.
    monkeypatch.setitem(sys.modules, "teleop.utils.episode_writer", None)
    del sys.modules["teleop.utils.episode_writer"]
    monkeypatch.setattr(sys, "path", sys.path.copy())
    script = ROOT / "teleop/teleop_hand_and_arm.py"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(script),
            "--arm",
            "H2",
            "--ee",
            "sharpa_wave",
            "--record",
            "--headless",
            "--ipc",
            "--task-dir",
            str(tmp_path),
            "--wave-endpoint",
            "tcp://localhost:5556",
            "--wave-right-endpoint",
            "tcp://localhost:5557",
        ],
    )

    if tabletop:
        sys.argv.extend(["--tabletop", "--head-pitch-deg", "24"])
    switcher = sys.modules["teleop.utils.motion_switcher"].MotionSwitcher.return_value
    switcher.require_mode.return_value = "normal"
    ipc = sys.modules["teleop.utils.ipc"].IPC_Server

    def start():
        press = ipc.call_args.kwargs["on_press"]
        press("r")
        press("s")

    ipc.return_value.start.side_effect = start
    arm = sys.modules["teleop.robot_control.robot_arm"].H2_ArmController.return_value
    arm.head_positions.return_value = ([0.39, -0.01], [0.419, 0.0])
    arm.get_current_dual_arm_q.return_value = np.arange(14)
    ik = sys.modules["teleop.robot_control.robot_arm_ik"].H2_ArmIK.return_value
    ik.solve_ik.return_value = (np.arange(14) + 1, np.zeros(14))
    camera = sys.modules["teleimager.image_client"].ImageClient.return_value
    camera.missing_streams.return_value = []
    camera.get_cam_config.return_value = {
        "head_camera": {
            "enable_zmq": True,
            "binocular": True,
            "image_shape": [2, 4],
            "enable_webrtc": False,
            "webrtc_port": 8000,
        },
        "left_wrist_camera": {"enable_zmq": False},
        "right_wrist_camera": {"enable_zmq": False},
    }
    now = time.time()
    camera.get_head_frame.return_value = SimpleNamespace(
        bgr=np.zeros((2, 4, 3), dtype=np.uint8),
        timestamp=now,
    )
    left, right = MagicMock(), MagicMock()
    sys.modules["teleop.robot_control.wave_session"].WaveTelemetry.side_effect = [
        left,
        right,
    ]
    left.recording_stamps = {"state": now - 0.1, "action": now}
    right.recording_stamps = {"state": now, "action": now}
    left.recording_positions.return_value = ([1] * 22, [2] * 22)
    right.recording_positions.return_value = ([3] * 22, [4] * 22)

    def track():
        if arm.ctrl_dual_arm.called:
            ipc.call_args.kwargs["on_press"]("q")
        right.recording_positions.return_value = ([3] * 22, [])
        return SimpleNamespace(
            left_wrist_pose=None, right_wrist_pose=None, motion_data_ready=True, right_ctrl_aButton=False
        )

    sys.modules[
        "televuer"
    ].TeleVuerWrapper.return_value.get_tele_data.side_effect = track
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(script), run_name="__main__")
    assert result.value.code == 0
    assert arm.ctrl_dual_arm.call_count == 2
    arm.ctrl_dual_arm_go_home.assert_not_called()
    episode = json.loads(next(tmp_path.rglob("data.json")).read_text())
    assert "right accepted targets" in episode["incomplete_reason"]
    assert episode["wave_sync"]["max_spread_s"] == pytest.approx(0.1)
    info = episode["info"]
    assert info["robot"] == "H2" and info["retargeter"] == "Sharpa V4.0"
    for side in ("left", "right"):
        profile = ROOT / f"integrations/sharpa/examples/{side}-profile.yaml"
        assert (
            info["joint_names"][f"{side}_ee"]
            == yaml.safe_load(profile.read_text())["joint_names"]
        )
        assert len(info["joint_names"][f"{side}_arm"]) == 7
    (frame,) = episode["data"]
    if tabletop:
        assert info["tabletop"] == {"head_pitch_deg": 24, "head_yaw_deg": 0}
        assert info["joint_names"]["head"] == ["head_pitch_joint", "head_yaw_joint"]
        assert frame["states"]["head"]["qpos"] == [0.39, -0.01]
        assert frame["actions"]["head"]["qpos"] == [0.419, 0.0]
    else:
        assert "head" not in frame["states"] and "tabletop" not in info
    assert frame["timestamp"] >= now
    assert frame["camera_timestamps"] == {"color_0": now, "color_1": now}
    assert frame["states"]["left_ee"]["qpos"] == [1] * 22
    assert frame["actions"]["right_ee"]["qpos"] == [4] * 22
    assert frame["actions"]["left_arm"]["qpos"] == list(range(1, 8))
