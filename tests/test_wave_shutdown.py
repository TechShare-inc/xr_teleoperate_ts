"""Exercise XR startup, recording and cleanup with mocked robot and XR interfaces."""

import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest


@pytest.fixture
def xr(monkeypatch):
    for module in (
        "logging_mp", "unitree_sdk2py.core.channel", "unitree_sdk2py.idl.std_msgs.msg.dds_",
        "televuer", "teleimager.image_client", "sshkeyboard", "teleop.robot_control.robot_arm",
        "teleop.robot_control.robot_arm_ik", "teleop.robot_control.wave_session",
        "teleop.utils.episode_writer", "teleop.utils.ipc", "teleop.utils.motion_switcher",
        "teleop.utils.wave_recording",
    ):
        monkeypatch.setitem(sys.modules, module, MagicMock())
    script = Path(__file__).resolve().parents[1] / "teleop" / "teleop_hand_and_arm.py"
    monkeypatch.setattr(sys, "path", sys.path.copy())
    arm = sys.modules["teleop.robot_control.robot_arm"].H2_ArmController
    telemetry = sys.modules["teleop.robot_control.wave_session"].WaveTelemetry
    writer = sys.modules["teleop.utils.episode_writer"].EpisodeWriter
    writer.return_value.error = writer.return_value.incomplete_reason = None
    metadata = sys.modules["teleop.utils.wave_recording"].wave_metadata
    camera = sys.modules["teleimager.image_client"].ImageClient.return_value
    ipc = sys.modules["teleop.utils.ipc"].IPC_Server
    ik = sys.modules["teleop.robot_control.robot_arm_ik"].H2_ArmIK.return_value
    ik.solve_ik.return_value = np.zeros(14), np.zeros(14)
    arm.return_value.get_current_dual_arm_q.return_value = np.zeros(14)
    data = sys.modules["televuer"].TeleVuerWrapper.return_value.get_tele_data.return_value
    data.motion_data_ready = True
    data.right_ctrl_aButton = True  # Stop after one frame.

    def run(record):
        def start():
            press = ipc.call_args.kwargs["on_press"]
            press("r")
            if record:
                press("s")

        ipc.return_value.start.side_effect = start
        argv = [str(script), "--arm", "H2", "--ee", "sharpa_wave", "--motion", "--ipc"]
        if record:
            argv.extend(["--record", "--wave-endpoint", "tcp://127.0.0.1:5556"])
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as result:
            runpy.run_path(str(script), run_name="__main__")
        arm.assert_called_once()
        arm.return_value.ctrl_dual_arm_go_home.assert_not_called()
        return result.value.code

    return SimpleNamespace(run=run, telemetry=telemetry, writer=writer, camera=camera,
                           metadata=metadata, arm=arm.return_value)


def test_wave_startup_failure_skips_homing(xr):
    xr.telemetry.side_effect = ImportError("missing Wave dependency")
    assert xr.run(record=True) == 1
    xr.telemetry.assert_called_once()


def test_wave_without_recording_needs_no_telemetry(xr):
    assert xr.run(record=False) == 0
    xr.arm.ctrl_dual_arm.assert_called_once()
    xr.telemetry.assert_not_called()
    xr.writer.assert_not_called()
    xr.metadata.assert_not_called()


@pytest.mark.parametrize("enqueue", [True, False])
def test_wave_frame_recording(xr, enqueue):
    recorder = xr.writer.return_value
    recorder.add_item.return_value = enqueue
    wave = xr.telemetry.return_value
    wave.recording_positions.return_value = ([0.1] * 22, [0.2] * 22)
    wave.recording_stamps = {"state": 101.0, "action": 102.0}
    camera = xr.camera
    camera.get_cam_config.return_value = {
        "head_camera": {"enable_zmq": True, "binocular": True, "enable_webrtc": False,
                            "image_shape": (2, 4), "webrtc_port": 8000},
        "left_wrist_camera": {"enable_zmq": True},
        "right_wrist_camera": {"enable_zmq": True},
    }
    image = np.zeros((2, 4, 3), dtype=np.uint8)
    camera.get_head_frame.return_value = SimpleNamespace(bgr=image, timestamp=99)
    camera.get_left_wrist_frame.return_value = SimpleNamespace(bgr=None)
    camera.get_right_wrist_frame.return_value = SimpleNamespace(bgr=image, timestamp=100)
    assert xr.run(record=True) == (0 if enqueue else 1)
    assert xr.writer.call_args.kwargs["metadata"] is xr.metadata.return_value
    frame = recorder.add_item.call_args.kwargs
    assert frame["timestamp"] > 0
    assert frame["camera_timestamps"] == {"color_0": 99, "color_1": 99, "color_3": 100}
    assert frame["colors"]["color_0"].shape == (2, 2, 3)
    assert "color_2" not in frame["colors"]
    assert frame["states"]["left_ee"]["stamp"] == 101
    assert frame["actions"]["left_ee"]["stamp"] == 102
    assert "left_wrist_camera" in recorder.incomplete_reason
    if not enqueue:
        recorder.save_episode.assert_called_once()
    recorder.close.assert_called_once()


def test_episode_creation_failure_keeps_arm_control(xr):
    recorder = xr.writer.return_value
    recorder.create_episode.side_effect = OSError("disk full")
    xr.telemetry.return_value.recording_positions.return_value = ([0.1] * 22, [0.2] * 22)
    assert xr.run(record=True) == 1
    xr.arm.ctrl_dual_arm.assert_called_once()
    recorder.add_item.assert_not_called()
    recorder.close.assert_called_once()
