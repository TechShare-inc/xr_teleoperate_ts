"""Replay tests without DDS, a headset or robot hardware."""

import json
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from teleop import wave_replay as replay


@pytest.fixture
def episode():
    return {
        "info": {"robot": "H2", "image": {"fps": 20}},
        "data": [
            {
                "timestamp": stamp,
                "actions": {
                    name: {"qpos": [0.1 * (index + 1)] * len(names)}
                    for name, names in replay.JOINTS.items()
                },
            }
            for index, stamp in enumerate((100, 100.2))
        ],
    }


def test_episode_clock_and_legacy_fps(tmp_path, episode):
    path = tmp_path / "data.json"
    path.write_text(json.dumps(episode))
    assert replay.load_episode(tmp_path)[2] == [100, 100.2]
    episode["data"][0]["timestamp"] = 101
    path.write_text(json.dumps(episode))
    with pytest.raises(ValueError, match="timestamps"):
        replay.load_episode(path)
    for frame in episode["data"]:
        del frame["timestamp"]
    path.write_text(json.dumps(episode))
    assert replay.load_episode(path)[2] == [0, 0.05]


def test_physical_actions_must_be_complete(episode):
    assert replay.targets(episode, False).shape == (2, 58)
    del episode["data"][1]["actions"]["left_ee"]
    with pytest.raises(ValueError, match="left_ee"):
        replay.targets(episode, False)
    assert replay.targets(episode, True).shape == (2, 14)
    episode["data"][1]["actions"]["left_arm"]["qpos"][0] = float("nan")
    with pytest.raises(ValueError, match="left_arm"):
        replay.targets(episode, True)
    episode["incomplete_reason"] = "missing frame"
    with pytest.raises(ValueError, match="missing frame"):
        replay.targets(episode, True)


def test_rerun_uses_source_times_without_connecting(monkeypatch, tmp_path, episode):
    frame = episode["data"][0]
    frame["colors"] = {"color_0": "frame.jpg"}
    frame["camera_timestamps"] = {"color_0": 99.95}
    frame["actions"]["left_ee"]["stamp"] = 99.93
    episode["incomplete_reason"] = "missing frame"
    (tmp_path / "data.json").write_text(json.dumps(episode))
    times = []
    rr = Mock()
    rr.set_time_seconds.side_effect = lambda name, value: times.append(value)
    monkeypatch.setitem(sys.modules, "rerun", rr)
    monkeypatch.setitem(sys.modules, "cv2", Mock())
    replay.main([str(tmp_path), "--visualize"])
    assert times == pytest.approx([0, 0, -0.07, 0, -0.05, 0.2, 0.2, 0.2, 0.2])
    assert rr.Image.call_count == 1


@pytest.mark.parametrize("arm_only", [False, True])
def test_smooth_start_then_timed_replay(monkeypatch, episode, arm_only):
    remote = None if arm_only else Mock()
    arm = Mock()
    arm.get_current_dual_arm_q.return_value = np.zeros(14)
    monkeypatch.setattr(replay, "measured_hands", lambda *_: ([0.0] * 22, [0.0] * 22))
    now = 0.0

    def sleep(seconds):
        nonlocal now
        assert 0 <= seconds <= 0.1
        now += seconds

    monkeypatch.setattr(
        replay, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep)
    )
    actions = replay.targets(episode, arm_only)
    cancelled = Mock(return_value=False)
    replay.play(arm, lambda q: q * 2, remote, actions, [100, 100.2], 0.5, cancelled)
    commands = arm.ctrl_dual_arm.call_args_list
    assert 0 < commands[0].args[0][0] < 0.1
    assert commands[-1].args[0] == pytest.approx([0.2] * 14)
    assert commands[-1].args[1] == pytest.approx([0.4] * 14)
    assert now == pytest.approx(2.45)
    if not arm_only:
        remote.replay_start.assert_called_once_with(
            [0.0] * 22, [0.0] * 22, cancelled=cancelled
        )
        assert remote.replay_target.call_count == len(commands)
        assert remote.replay_target.call_args.args[0] == pytest.approx([0.2] * 22)


def test_arm_dynamics_uses_real_h2_urdf():
    pytest.importorskip("pinocchio")
    actions = np.zeros((2, 14))
    gravity = replay.arm_dynamics(actions)
    assert np.linalg.norm(gravity(actions[0])) > 0
    actions[1, 0] = 1e3
    with pytest.raises(ValueError, match="limits"):
        replay.arm_dynamics(actions)


def test_measurements_dont_require_live_targets():
    zmq = pytest.importorskip("zmq")
    msgpack = pytest.importorskip("msgpack")
    remote = Mock()
    remote.endpoints = {}
    with zmq.Context() as ctx, ctx.socket(zmq.PUB) as pub:
        port = pub.bind_to_random_port("tcp://127.0.0.1")
        for side in replay.SIDES:
            remote.endpoints[side] = (f"tcp://127.0.0.1:{port}", side)

        def publish():
            for index, side in enumerate(replay.SIDES):
                data = {"data": {"stamp": time.time(), "q": [index] * 22}}
                pub.send_multipart(
                    [f"observation/{side}/joint_state".encode(), msgpack.packb(data)]
                )

        remote.tick.side_effect = publish
        assert replay.measured_hands(remote, lambda: False) == ([0] * 22, [1] * 22)


@pytest.mark.parametrize(
    "arm_only,motion,failed_stop",
    [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        (False, False, True),
    ],
)
def test_interrupt_and_restart(
    monkeypatch, episode, arm_only, motion, failed_stop, capsys
):
    import signal

    events = []
    arms = []
    waves = []

    def make_arm(**kwargs):
        arm = Mock()
        arm.get_current_dual_arm_q.return_value = np.zeros(14)
        arm.hold_current_pose.side_effect = lambda: events.append("hold")
        arm.release_motion_control.side_effect = lambda: events.append("release")
        arm.close.side_effect = lambda: events.append("close")
        arms.append(arm)
        return arm

    def close_wave():
        events.append("standby")
        if len(arms) == 1:
            signal.raise_signal(signal.SIGINT)  # repeated Ctrl+C during cleanup
            if failed_stop:
                raise TimeoutError("no acknowledgement")
        return True

    def make_remote(**kwargs):
        wave = Mock()
        wave.close.side_effect = close_wave
        waves.append(wave)
        return wave

    switcher = Mock()
    switcher.Enter_Debug_Mode.return_value = (0, {})
    for name, attrs in (
        ("unitree_sdk2py.core.channel", dict(ChannelFactoryInitialize=Mock())),
        ("teleop.robot_control.robot_arm", dict(H2_ArmController=make_arm)),
        ("teleop.robot_control.remote_wave", dict(RemoteWaveController=make_remote)),
        ("teleop.utils.motion_switcher", dict(MotionSwitcher=lambda: switcher)),
    ):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**attrs))
    monkeypatch.setattr("builtins.input", lambda _: "")
    monkeypatch.setattr(replay, "arm_dynamics", lambda _: lambda q: np.zeros(14))
    monkeypatch.setattr(replay, "measured_hands", lambda *_: ([0.0] * 22, [0.0] * 22))

    def sleep(seconds):
        if len(arms) == 1 and arms[0].ctrl_dual_arm.call_count == 2:
            signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr(
        replay, "time", SimpleNamespace(monotonic=lambda: 0, sleep=sleep)
    )
    args = SimpleNamespace(
        arm_only=arm_only,
        speed=0.5,
        motion=motion,
        host=None,
        network_interface="eth10",
    )
    previous = signal.getsignal(signal.SIGINT)
    actions = replay.targets(episode, arm_only)
    with pytest.raises(RuntimeError if failed_stop else KeyboardInterrupt):
        replay.replay(args, actions, [100, 100.2])
    assert signal.getsignal(signal.SIGINT) == previous
    assert arms[0].ctrl_dual_arm.call_count == 2
    assert events == ["hold"] + ([] if arm_only else ["standby"]) + (
        ["release"] if motion else []
    ) + ["close"]
    if waves:
        waves[0].replay_target.assert_called_once()
        waves[0].close.assert_called_once()
    if not failed_stop:
        replay.replay(args, actions, [100, 100.2])
        assert "requested 0.200 rad, measured 0.000 rad" in capsys.readouterr().out
        assert arms[1].ctrl_dual_arm.call_count > 2
        arms[1].close.assert_called_once()
    for arm in arms:
        arm.ctrl_dual_arm_go_home.assert_not_called()
    switcher.Exit_Debug_Mode.assert_not_called()
