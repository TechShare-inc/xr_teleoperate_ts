"""Exercise XR startup, recording and cleanup with mocked robot and XR interfaces."""

import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest


@pytest.fixture
def xr(monkeypatch, tmp_path):
    monkeypatch.setattr("tools.thor_services.SITE", tmp_path)
    monkeypatch.setattr("tools.thor_services.camera_online", lambda host: True)
    for module in (
        "logging_mp", "unitree_sdk2py.core.channel", "unitree_sdk2py.idl.std_msgs.msg.dds_",
        "televuer", "teleimager.image_client", "sshkeyboard", "teleop.robot_control.robot_arm",
        "teleop.robot_control.robot_arm_ik", "teleop.robot_control.wave_session",
        "teleop.utils.episode_writer", "teleop.utils.ipc", "teleop.utils.motion_switcher",
        "teleop.utils.wave_recording", "teleop.robot_control.remote_wave",
    ):
        monkeypatch.setitem(sys.modules, module, MagicMock())
    script = Path(__file__).resolve().parents[1] / "teleop" / "teleop_hand_and_arm.py"
    monkeypatch.setattr(sys, "path", sys.path.copy())
    arm = sys.modules["teleop.robot_control.robot_arm"].H2_ArmController
    telemetry = sys.modules["teleop.robot_control.wave_session"].WaveTelemetry
    writer = sys.modules["teleop.utils.episode_writer"].EpisodeWriter
    writer.return_value.episode_id = 0
    writer.return_value.need_save = False
    writer.return_value.error = writer.return_value.incomplete_reason = None
    metadata = sys.modules["teleop.utils.wave_recording"].wave_metadata
    camera = sys.modules["teleimager.image_client"].ImageClient.return_value
    camera.missing_streams.return_value = []
    ipc = sys.modules["teleop.utils.ipc"].IPC_Server
    ik = sys.modules["teleop.robot_control.robot_arm_ik"].H2_ArmIK.return_value
    ik.solve_ik.return_value = np.zeros(14), np.zeros(14)
    arm.return_value.get_current_dual_arm_q.return_value = np.zeros(14)
    data = sys.modules["televuer"].TeleVuerWrapper.return_value.get_tele_data.return_value
    data.motion_data_ready = True
    data.right_ctrl_aButton = True  # Stop after one frame.

    controller = sys.modules["teleop.robot_control.remote_wave"].RemoteWaveController
    controller.return_value.close.return_value = True
    controller.return_value.endpoints = {
        "left": ("tcp://host:5556", "sharpa"),
        "right": ("tcp://host:5557", "sharpa-right"),
    }

    def run(record, remote=False, expect_arm=True, neutral=False, keyboard=False, direct=False, debug=False, extra=()):
        def start():
            press = ipc.call_args.kwargs["on_press"]
            press("r")
            if record:
                press("s")

        ipc.return_value.start.side_effect = start
        argv = [str(script), "--arm", "H2", "--ee", "sharpa_wave", "--ipc"]
        if debug:
            argv.append("--debug")
        if direct:
            argv[4] = "sharpa"
        if keyboard:
            argv.remove("--ipc")
            argv.extend(["--blend-seconds", "0.02"])
        if record:
            argv.append("--record")
            if not remote and not direct:
                argv.extend(["--wave-endpoint", "tcp://127.0.0.1:5556"])
        if remote:
            argv.extend(["--wave-remote", "--wave-host", "192.168.125.103"])
        if neutral:
            argv.append("--wave-neutral")
        monkeypatch.setattr(sys, "argv", argv + list(extra))
        with pytest.raises(SystemExit) as result:
            runpy.run_path(str(script), run_name="__main__")
        if expect_arm:
            arm.assert_called_once()
            assert arm.call_args.kwargs["start_at_home"] is True
            assert arm.call_args.kwargs["motion_mode"] is not debug
            sys.modules["teleop.utils.motion_switcher"].LocoClientWrapper.assert_not_called()
            arm.return_value.close.assert_called_once()
        else:
            arm.assert_not_called()
        if not remote and not direct:
            arm.return_value.ctrl_dual_arm_go_home.assert_not_called()
        return result.value.code

    return SimpleNamespace(run=run, telemetry=telemetry, writer=writer, camera=camera,
                           metadata=metadata, arm=arm.return_value, controller=controller,
                           data=data, ipc=ipc)


def test_wave_startup_failure_skips_homing(xr):
    xr.telemetry.side_effect = ImportError("missing Wave dependency")
    assert xr.run(record=True, expect_arm=False) == 1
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


def test_remote_start_without_recording(xr):
    remote = xr.controller.return_value
    events = []
    remote.close.side_effect = lambda **kw: events.append("standby") or True
    xr.arm.ctrl_dual_arm_go_home.side_effect = lambda: events.append("home")
    assert xr.run(record=False, remote=True) == 0
    remote.close.assert_called_once_with(neutral=False)
    assert events == ["standby", "home"]
    xr.controller.assert_called_once()
    assert xr.controller.call_args.kwargs["host"] == "192.168.125.103"
    assert [c[0] for c in remote.method_calls] == ["tick", "start", "tick", "close"]
    xr.telemetry.assert_not_called()


def test_clean_exit_requests_neutral(xr):
    remote = xr.controller.return_value
    assert xr.run(record=False, remote=True, neutral=True) == 0
    assert remote.start.call_args.kwargs["neutral"]
    remote.close.assert_called_once_with(neutral=True)


def test_remote_heartbeat_failure_stops_xr(xr):
    remote = xr.controller.return_value
    remote.tick.side_effect = [None, RuntimeError("host unavailable")]
    assert xr.run(record=False, remote=True, neutral=True) == 1
    remote.close.assert_called_once_with(neutral=False)
    xr.arm.ctrl_dual_arm.assert_not_called()
    xr.arm.ctrl_dual_arm_go_home.assert_not_called()
    remote.close.assert_called_once()


def test_unconfirmed_wave_stop_skips_homing(xr):
    xr.controller.return_value.close.side_effect = RuntimeError("no standby ack")
    assert xr.run(record=False, remote=True) == 1
    xr.arm.ctrl_dual_arm_go_home.assert_not_called()


def test_normal_q_stops_wave_then_homes(xr):
    xr.data.right_ctrl_aButton = False
    xr.arm.ctrl_dual_arm.side_effect = lambda *_: xr.ipc.call_args.kwargs["on_press"]("q")
    assert xr.run(record=False, remote=True) == 0
    xr.arm.ctrl_dual_arm_go_home.assert_called_once()


@pytest.mark.parametrize("failure", [None, "record_start", "record_stop"])
def test_remote_recording(xr, failure):
    remote = xr.controller.return_value
    recorder = xr.writer.return_value
    recorder.episode_id = 5
    if failure:
        getattr(remote, failure).side_effect = RuntimeError("host recording unavailable")
    xr.telemetry.return_value.recording_positions.return_value = ([0.1] * 22, [0.2] * 22)
    assert xr.run(record=True, remote=True) == (1 if failure else 0)
    assert xr.telemetry.call_count == 2
    remote.record_start.assert_called_once_with("episode_0005")
    remote.record_stop.assert_called_once()
    remote.close.assert_called_once()
    xr.arm.ctrl_dual_arm.assert_called_once()
    recorder.save_episode.assert_called_once()
    if failure:
        assert "host recording unavailable" in recorder.save_episode.call_args.kwargs["incomplete_reason"]
    if failure == "record_start":
        recorder.add_item.assert_not_called()
    else:
        recorder.add_item.assert_called_once()


def test_remote_recording_retries_after_failed_start(xr):
    remote = xr.controller.return_value
    remote.record_start.side_effect = [RuntimeError("record failed"), None]
    xr.telemetry.return_value.recording_positions.return_value = ([0.1] * 22, [0.2] * 22)
    recorder = xr.writer.return_value
    recorder.episode_id = 4
    xr.data.right_ctrl_aButton = False

    def next_frame(*args):
        xr.ipc.call_args.kwargs["on_press"]("s")
        recorder.episode_id += 1
        xr.data.right_ctrl_aButton = True

    xr.arm.ctrl_dual_arm.side_effect = next_frame
    assert xr.run(record=True, remote=True) == 1
    assert [c.args[0] for c in remote.record_start.call_args_list] == ["episode_0004", "episode_0005"]
    assert remote.record_stop.call_count == 2
    assert recorder.save_episode.call_count == 2
    assert "record failed" in recorder.save_episode.call_args_list[0].kwargs["incomplete_reason"]
    assert recorder.save_episode.call_args_list[1].kwargs["incomplete_reason"] is None
    recorder.add_item.assert_called_once()


def test_host_missing_before_arm_control(xr):
    xr.controller.side_effect = RuntimeError("Wave host unavailable")
    assert xr.run(record=False, remote=True, expect_arm=False) == 1


def test_webrtc_recording_uses_three_jpegs_without_decoding(xr):
    xr.writer.return_value.episode_id = 0
    xr.telemetry.return_value.recording_positions.return_value = ([0.1] * 22, [0.2] * 22)
    camera = xr.camera
    camera.get_cam_config.return_value = {
        "head_camera": {
            "enable_zmq": True, "binocular": False, "enable_webrtc": True,
            "image_shape": (1080, 1920), "webrtc_port": 60001,
        },
        "left_wrist_camera": {"enable_zmq": True},
        "right_wrist_camera": {"enable_zmq": True},
    }
    images = {}
    for i, fetch in enumerate((camera.get_head_frame, camera.get_left_wrist_frame,
                               camera.get_right_wrist_frame)):
        images[f"color_{i}"] = bytes([i])
        fetch.return_value = SimpleNamespace(jpg=images[f"color_{i}"], timestamp=100+i)
    assert xr.run(record=True, remote=True) == 0
    client = sys.modules["teleimager.image_client"].ImageClient
    assert client.call_args.kwargs["request_bgr"] is False
    camera.get_head_frame.assert_called_once_with(request_bgr=False)
    frame = xr.writer.return_value.add_item.call_args.kwargs
    assert frame["colors"] == images
    assert frame["camera_timestamps"] == {"color_0": 100, "color_1": 101, "color_2": 102}


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("tabletop", [False, True])
def test_wave_keyboard_session(xr, restart, direct, tabletop):
    from threading import Event
    from unittest.mock import call

    ready = Event()
    keys = iter(["r", "?", "space", "r", "r", "r", "space", "space", "space",
                 "h", *(["space", "r"] if restart else []), "q"])
    remote = xr.controller.return_value
    xr.data.right_ctrl_aButton = False
    xr.telemetry.return_value.recording_positions.return_value = ([0.1] * 22, [0.2] * 22)
    xr.arm.tauff_target = np.zeros(14)
    xr.arm.arm_velocity_limit = 30.0
    remote.mode = "tracking"
    listener = sys.modules["sshkeyboard"].listen_keyboard
    listener.side_effect = lambda **kwargs: ready.set()

    def tick():
        assert ready.wait(1)
        press = listener.call_args.kwargs["on_press"]
        release = listener.call_args.kwargs["on_release"]
        if press.__globals__["phase"] in ("starting", "resuming"):
            press("r")
            press("space")
            return
        if press.__globals__["phase"] == "paused":
            press("space")  # Still held from the previous tracking frame.
            assert press.__globals__["transition"] is None
        key = next(keys)
        if key == "space":
            release(key)
        press(key)
        if key == "space":
            press(key)  # keyboard auto-repeat

    extra = ["--tabletop", "--head-pitch-deg", "22"] if tabletop else []
    xr.arm.head_positions.return_value = ([0.38, 0.0], [0.384, 0.0])

    def check_home():
        homes = [call(release=False)]
        if restart:
            homes.append(call(release=False) if tabletop else call())
        assert xr.arm.ctrl_dual_arm_go_home.call_args_list == homes
        assert xr.arm.release_motion_control.call_count == int(tabletop or not restart)
        moves = xr.arm.move_tabletop_head.call_args_list
        assert [move.args for move in moves] == ([(22,), ()] if tabletop else [])

    if direct:
        local = sys.modules["teleop.robot_control.wave_session"].SharpaXRSession.return_value
        local.check.side_effect = tick
        local.recording_by_side.return_value = {
            side: ([0.1] * 22, [0.2] * 22) for side in ("left", "right")
        }
        assert xr.run(record=True, keyboard=True, direct=True, extra=extra) == 0
        assert local.start.call_count == 1 + restart
        assert local.set_paused.call_args_list == [call(True), call(False), call(True)]
        assert local.close.call_count == 2
        assert xr.writer.return_value.save_episode.call_count == 2 + restart
        check_home()
        xr.controller.assert_not_called()
        return
    remote.tick.side_effect = tick
    remote.close.return_value = restart
    remote.started = restart
    assert xr.run(record=True, remote=True, keyboard=True, extra=extra) == 0
    assert remote.start.call_count == 1 + restart
    assert remote.set_paused.call_args_list == [
        call(True, blend=False), call(False, blend=True), call(True, blend=False)
    ]
    # Scheduler delays can insert intermediate weights even with a short ramp.
    weights = [c.args[0] for c in remote.blend.call_args_list]
    for _ in range(2 + restart):
        end = weights.index(1.0) + 1
        assert weights[0] == 0 and weights[:end] == sorted(weights[:end])
        weights = weights[end:]
    assert not weights
    remote.standby.assert_called_once_with(neutral=False)
    check_home()
    assert remote.record_start.call_count == remote.record_stop.call_count == 2 + restart
    assert xr.writer.return_value.save_episode.call_count == 2 + restart
    remote.close.assert_called_once_with(neutral=False)


def test_home_while_waiting_for_motion_and_quit_during_return(xr):
    from threading import Event

    ready = Event()
    remote = xr.controller.return_value
    remote.close.return_value = False
    xr.data.motion_data_ready = False
    xr.data.right_ctrl_aButton = False
    listener = sys.modules["sshkeyboard"].listen_keyboard
    listener.side_effect = lambda **kwargs: ready.set()
    keys = iter(["space", "r", "h"])

    def tick():
        assert ready.wait(1)
        listener.call_args.kwargs["on_press"](next(keys))

    def home(*, release):
        assert not release
        press = listener.call_args.kwargs["on_press"]
        listener.call_args.kwargs["on_release"]("space")
        for key in ("space", "r", "h"):
            press(key)
        state = press.__globals__
        assert state["transition"] is None and not state["RECORD_TOGGLE"]
        press("q")
        remote.close.assert_not_called()
        return True

    xr.arm.ctrl_dual_arm_go_home.side_effect = home
    remote.tick.side_effect = tick
    assert xr.run(record=True, remote=True, keyboard=True) == 0
    xr.arm.ctrl_dual_arm.assert_not_called()
    remote.record_start.assert_not_called()
    remote.blend.assert_not_called()
    remote.standby.assert_called_once_with(neutral=False)
    xr.arm.ctrl_dual_arm_go_home.assert_called_once_with(release=False)
    remote.close.assert_called_once()


@pytest.mark.parametrize("failure", ["config", "wave", "stream", "mode"])
def test_h2_startup_failure_before_arms(xr, failure):
    switcher = sys.modules["teleop.utils.motion_switcher"].MotionSwitcher
    service = sys.modules["teleop.robot_control.wave_session"].SharpaXRSession
    client = sys.modules["teleimager.image_client"].ImageClient
    if failure == "config":
        client.side_effect = RuntimeError("No camera configuration")
    elif failure == "wave":
        service.return_value.wait_ready.side_effect = RuntimeError("left_thumb_CMC_AA outside range")
    elif failure == "stream":
        xr.camera.missing_streams.side_effect = RuntimeError("left_wrist_camera unavailable")
    else:
        switcher.return_value.require_mode.side_effect = RuntimeError("Wrong mode")
    assert xr.run(False, direct=True, debug=True, expect_arm=False) == 1
    assert client.call_args.kwargs["require_live"]
    if failure != "mode":
        switcher.assert_not_called()
    if failure != "config":
        service.return_value.close.assert_called_once()
        xr.camera.close.assert_called_once()
    else:
        service.assert_not_called()
    xr.arm.ctrl_dual_arm_go_home.assert_not_called()


def test_direct_debug_order_and_cleanup(xr):
    events = []
    service = sys.modules["teleop.robot_control.wave_session"].SharpaXRSession.return_value
    switcher = sys.modules["teleop.utils.motion_switcher"].MotionSwitcher.return_value
    service.wait_ready.side_effect = lambda *a, **kw: events.append("hands")
    xr.camera.missing_streams.side_effect = lambda: events.append("frames") or []
    switcher.require_mode.side_effect = lambda motion: events.append("debug") or "debug"
    service.check.side_effect = RuntimeError("lost hands")
    xr.arm.close.side_effect = lambda: events.append("closed")
    assert xr.run(False, direct=True, debug=True) == 1
    assert events == ["hands", "frames", "debug", "closed"]
    xr.arm.ctrl_dual_arm_go_home.assert_not_called()
    switcher.require_mode.assert_called_once_with(False)


def test_default_motion_does_not_fall_back_to_debug(xr):
    switcher = sys.modules["teleop.utils.motion_switcher"].MotionSwitcher.return_value
    switcher.require_mode.side_effect = RuntimeError("No active Unitree motion controller")
    assert xr.run(False, direct=True, expect_arm=False) == 1
    switcher.require_mode.assert_called_once_with(True)


def test_h2_cancel_fsm_wait_before_arms(xr):
    switcher = sys.modules["teleop.utils.motion_switcher"].MotionSwitcher.return_value
    switcher.wait_for_h2_arm_sdk.return_value = None
    assert xr.run(False, direct=True, expect_arm=False) == 0
    switcher.wait_for_h2_arm_sdk.assert_called_once()
    xr.arm.ctrl_dual_arm_go_home.assert_not_called()


@pytest.mark.parametrize("extra", [
    ["--tabletop", "--debug"], ["--tabletop", "--locomotion"], ["--tabletop", "--sim"],
    ["--head-pitch-deg", "10"], ["--tabletop", "--head-pitch-deg", "nan"],
    ["--tabletop", "--head-pitch-deg", "-1"], ["--tabletop", "--head-pitch-deg", "46"],
])
def test_tabletop_invalid_options_before_control(xr, extra):
    assert xr.run(False, expect_arm=False, extra=extra) == 2
    xr.controller.assert_not_called()


@pytest.mark.parametrize("failed", [False, True])
def test_tabletop_start_and_shutdown(xr, failed):
    events = []
    remote = xr.controller.return_value
    remote.started = True
    remote.close.side_effect = lambda **kw: events.append("standby") or not failed
    xr.arm.move_tabletop_head.side_effect = lambda pitch=None, **kw: events.append(pitch)
    xr.arm.ctrl_dual_arm_go_home.side_effect = lambda release: events.append(("home", release)) or True
    xr.arm.release_motion_control.side_effect = lambda: events.append("release")
    xr.arm.close.side_effect = lambda: events.append("closed")
    xr.run(False, remote=True, extra=["--tabletop"])
    assert events == [15, "standby"] + ([] if failed else [("home", False), None]) + ["release", "closed"]


@pytest.mark.parametrize("extra", [
    ["--locomotion", "--r3"], ["--r3", "--tabletop"], ["--locomotion", "--debug"],
    ["--locomotion", "--sim"], ["--walk-speed", "0.2"], ["--odom-topic", "rt/odom"],
    ["--locomotion", "--turn-speed", "nan"], ["--locomotion", "--walk-speed", ".31"],
])
def test_invalid_walking_options(xr, extra):
    assert xr.run(False, expect_arm=False, extra=extra) == 2


@pytest.mark.parametrize("source", ["--locomotion", "--r3"])
def test_walking_record_and_shutdown(xr, monkeypatch, source):
    sdk = MagicMock()
    monkeypatch.setitem(sys.modules, "unitree_sdk2py.h2.loco.h2_loco_client", sdk)
    client = sdk.LocoClient.return_value
    client.GetFsmId.return_value = (0, 4)
    client.SetVelocity.return_value = 0
    xr.telemetry.return_value.recording_positions.return_value = ([0.1]*22, [0.2]*22)
    xr.arm.get_current_motor_q.return_value = np.zeros(29)
    xr.data.right_ctrl_aButton = False
    xr.data.left_ctrl_thumbstick = xr.data.right_ctrl_thumbstick = False
    xr.data.left_ctrl_thumbstickValue = [0, 0]
    xr.data.right_ctrl_thumbstickValue = [0, 0]
    xr.data.right_ctrl_bButton = False
    def drive(*_):
        signal = sys.modules["televuer"].TeleVuerWrapper.return_value.tvuer.motion_data_ready_shared
        signal.value = True
        if xr.arm.ctrl_dual_arm.call_count == 2:
            xr.data.right_ctrl_bButton = True
            xr.data.left_ctrl_thumbstickValue = [0, -1]
        if xr.arm.ctrl_dual_arm.call_count >= 3:
            xr.ipc.call_args.kwargs["on_press"]("q")
    xr.arm.ctrl_dual_arm.side_effect = drive
    assert xr.run(True, remote=True, extra=[source]) == 0
    item = xr.writer.return_value.add_item.call_args.kwargs
    assert item["states"]["body"]["fsm"] == 4
    body = item["actions"]["body"]
    if source == "--locomotion":
        assert body["velocity"][0] > 0 and body["timestamp"] > 0
        assert client.SetVelocity.call_args.args[:3] == (0, 0, 0)
    else:
        assert body == {}
        client.SetVelocity.assert_not_called()


@pytest.mark.parametrize("key", ["space", "h", "q"])
def test_walk_stops_before_wave_transition(xr, monkeypatch, key):
    from threading import Event

    sdk = MagicMock()
    monkeypatch.setitem(sys.modules, "unitree_sdk2py.h2.loco.h2_loco_client", sdk)
    client = sdk.LocoClient.return_value
    client.GetFsmId.return_value = (0, 4)
    events = []
    client.SetVelocity.side_effect = lambda vx, *_: events.append("move" if vx else "stop") or 0
    xr.data.right_ctrl_aButton = xr.data.right_ctrl_bButton = False
    xr.data.left_ctrl_thumbstick = xr.data.right_ctrl_thumbstick = False
    xr.data.left_ctrl_thumbstickValue = xr.data.right_ctrl_thumbstickValue = [0, 0]
    xr.arm.tauff_target = np.zeros(14)
    xr.arm.arm_velocity_limit = 30.0
    ready = Event()
    listener = sys.modules["sshkeyboard"].listen_keyboard
    listener.side_effect = lambda **kwargs: ready.set()
    remote = xr.controller.return_value
    remote.mode = "tracking"
    remote.set_paused.side_effect = lambda *a, **kw: events.append("pause")
    remote.standby.side_effect = lambda **kw: events.append("home") or True
    remote.close.side_effect = lambda **kw: events.append("exit") or True

    def tick():
        assert ready.wait(1)
        press = listener.call_args.kwargs["on_press"]
        assert remote.tick.call_count < 40
        sys.modules["televuer"].TeleVuerWrapper.return_value.tvuer.motion_data_ready_shared.value = True
        if events:
            press("q" if len(events) > 1 else key)
        elif press.__globals__["phase"] == "standby":
            press("space")
            listener.call_args.kwargs["on_release"]("space")
        elif press.__globals__["walking"].ready:
            xr.data.right_ctrl_bButton = True
            xr.data.left_ctrl_thumbstickValue = [0, -1]

    remote.tick.side_effect = tick
    assert xr.run(False, remote=True, keyboard=True, extra=["--locomotion"]) == 0
    assert events[:3] == ["move", "stop", {"space": "pause", "h": "home", "q": "exit"}[key]]
