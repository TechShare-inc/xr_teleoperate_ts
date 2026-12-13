"""Replay tests without DDS, a headset or robot hardware."""

import json
import sys
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from teleop import wave_replay as replay
from teleop.utils.replay_controls import ReplayControls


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


@pytest.mark.parametrize("ee", ["sharpa", "sharpa_wave"])
def test_physical_actions_must_be_complete(episode, ee):
    episode["info"]["end_effector"] = ee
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
    controls = ReplayControls()
    controls.poll = Mock(return_value=False)
    replay.play(arm, lambda q: q * 2, remote, actions, [100, 100.2], 0.5, controls)
    commands = arm.ctrl_dual_arm.call_args_list
    assert 0 < commands[0].args[0][0] < 0.1
    assert commands[-1].args[0] == pytest.approx([0.2] * 14)
    assert commands[-1].args[1] == pytest.approx([0.4] * 14)
    assert now == pytest.approx(2.45)
    if not arm_only:
        remote.replay_start.assert_called_once_with(
            [0.0] * 22, [0.0] * 22, cancelled=controls.poll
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
    "arm_only,motion,failed_stop,exit_key",
    [
        (False, False, False, b"q"),
        (True, False, False, b"q"),
        (False, True, False, b"q"),
        (False, False, True, b"q"),
        (False, False, False, b"b"),
    ],
)
def test_interrupt_and_restart(
    monkeypatch, episode, arm_only, motion, failed_stop, exit_key, capsys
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
    switcher.wait_for_h2_arm_sdk.return_value = False
    switcher.require_mode.return_value = "normal" if motion else "debug"
    for name, attrs in (
        ("unitree_sdk2py.core.channel", {"ChannelFactoryInitialize": Mock()}),
        ("teleop.robot_control.robot_arm", {"H2_ArmController": make_arm}),
        ("teleop.robot_control.remote_wave", {"RemoteWaveController": make_remote}),
        ("teleop.utils.motion_switcher", {"MotionSwitcher": lambda: switcher}),
    ):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**attrs))
    import os
    import pty
    from contextlib import contextmanager

    real_keyboard = replay.keyboard

    @contextmanager
    def keyboard():
        master, slave = pty.openpty()
        try:
            with os.fdopen(slave) as stream:
                monkeypatch.setattr(sys, "stdin", stream)
                with real_keyboard() as controls:
                    prior = controls.wait_for_start

                    def start_twice(arm=None):
                        controls._last_space = -float("inf")
                        os.write(master, b" " if arm is None or arm.ctrl_dual_arm_go_home.call_count == 1 else exit_key)
                        return prior(arm)

                    controls.wait_for_start = start_twice
                    yield controls
        finally:
            os.close(master)

    monkeypatch.setattr(replay, "keyboard", keyboard)
    monkeypatch.setattr(replay, "arm_dynamics", lambda _: lambda q: np.zeros(14))
    monkeypatch.setattr(replay, "measured_hands", lambda *_: ([0.0] * 22, [0.0] * 22))

    def sleep(seconds):
        if len(arms) == 1 and arms[0].ctrl_dual_arm.call_count == 2:
            signal.raise_signal(signal.SIGINT)
        if len(arms) == 2 and arms[1].ctrl_dual_arm_go_home.call_count >= 2:
            raise AssertionError("unexpected wait after quit")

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
        browse = replay.replay(args, actions, [100, 100.2])
        assert browse == (exit_key == b"b")
        assert "requested 0.200 rad, measured 0.000 rad" in capsys.readouterr().out
        assert arms[1].ctrl_dual_arm.call_count > 2
        arms[1].close.assert_called_once()
    arms[0].ctrl_dual_arm_go_home.assert_not_called()
    if not failed_stop:
        assert arms[1].ctrl_dual_arm_go_home.call_count == 2
        if waves:
            waves[1].close.assert_called_once()
            assert waves[1].replay_start.call_count == waves[1].standby.call_count == 2
    switcher.require_mode.assert_called_with(motion)


@pytest.mark.parametrize("key", [" ", "h", "q"])
def test_paused_replay(monkeypatch, episode, key):
    from teleop.utils import replay_controls

    arm, remote = Mock(), Mock()
    arm.get_current_dual_arm_q.return_value = np.zeros(14)
    monkeypatch.setattr(replay, "measured_hands", lambda *_: ([0.0] * 22, [0.0] * 22))
    controls = ReplayControls()
    now = 0.0
    paused_at = None

    def sleep(seconds):
        nonlocal now
        now += seconds

    clock = SimpleNamespace(monotonic=lambda: now, sleep=sleep)
    monkeypatch.setattr(replay, "time", clock)
    monkeypatch.setattr(replay_controls, "time", clock)

    def poll():
        nonlocal paused_at
        if arm.ctrl_dual_arm.called and paused_at is None:
            controls.press(" ")
            paused_at = now
        elif controls.phase == "paused":
            assert arm.ctrl_dual_arm.call_count == remote.replay_target.call_count == 1
            if now - paused_at >= 1:
                controls.press(key)
        return controls.quit or controls.phase == "homing"

    controls.poll = poll
    replay.play(
        arm,
        lambda q: q,
        remote,
        replay.targets(episode, False),
        [100, 100.2],
        0.5,
        controls,
    )
    assert remote.tick.call_count >= 33
    if key == " ":
        assert now == pytest.approx(2.45 + 1.0, abs=0.03)
        assert controls.frame == 2
    else:
        assert arm.ctrl_dual_arm.call_count == 1
        assert controls.quit == (key == "q")
        assert (controls.phase == "homing") == (key == "h")


@pytest.mark.parametrize("confirmed", [True, False, TimeoutError()])
def test_home_requires_wave_ack(monkeypatch, confirmed):
    arm, remote = Mock(), Mock()
    arm.get_current_dual_arm_q.return_value = np.ones(14)
    controls = ReplayControls()
    controls.phase = "playing"
    controls.press("q")
    controls.poll = Mock(return_value=True)
    monkeypatch.setattr(
        replay, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None)
    )

    def standby():
        arm.hold_current_pose.assert_called_once()
        arm.ctrl_dual_arm.assert_not_called()
        if isinstance(confirmed, Exception):
            raise confirmed
        return confirmed

    remote.standby.side_effect = standby
    if confirmed is True:
        replay.return_home(arm, lambda q: q, remote, controls)
        assert arm.ctrl_dual_arm.call_args.args[0] == pytest.approx(np.zeros(14))
        arm.ctrl_dual_arm_go_home.assert_called_once()
    else:
        with pytest.raises(RuntimeError, match="Skipping arm return"):
            replay.return_home(arm, lambda q: q, remote, controls)
        arm.ctrl_dual_arm.assert_not_called()
        arm.ctrl_dual_arm_go_home.assert_not_called()
    remote.standby.assert_called_once()


@pytest.mark.parametrize("options, motion", [([], True), (["--motion"], True), (["--debug"], False)])
def test_replay_cli_mode(monkeypatch, tmp_path, episode, options, motion):
    (tmp_path / "data.json").write_text(json.dumps(episode))
    run = Mock(return_value=False)
    monkeypatch.setattr(replay, "replay", run)
    monkeypatch.setattr(replay, "keyboard", lambda: nullcontext(Mock(browse=False)))
    monkeypatch.setattr("tools.thor_session.replay_relay", nullcontext)
    replay.main([str(tmp_path), *options])
    assert run.call_args.args[0].motion is motion


@pytest.mark.parametrize("waited,starts", [(True, 2), (None, 1)])
def test_replay_fsm_wait_does_not_start_motion(monkeypatch, episode, waited, starts):

    controls = Mock()
    controls.wait_for_start.side_effect = [True, False]
    controls.poll.return_value = False
    controls.browse = False
    arm = Mock()
    switcher = Mock()
    switcher.wait_for_h2_arm_sdk.return_value = waited
    monkeypatch.setattr(replay, "keyboard", lambda: nullcontext(controls))
    monkeypatch.setattr(replay, "arm_dynamics", Mock())
    for name, attrs in (
        ("unitree_sdk2py.core.channel", {"ChannelFactoryInitialize": Mock()}),
        ("teleop.robot_control.robot_arm", {"H2_ArmController": arm}),
        ("teleop.utils.motion_switcher", {"MotionSwitcher": lambda: switcher}),
    ):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**attrs))
    args = SimpleNamespace(arm_only=True, speed=0.5, motion=True, network_interface="eth10")
    replay.replay(args, replay.targets(episode, True), [100, 100.2])
    assert controls.wait_for_start.call_count == starts
    arm.assert_not_called()


@pytest.mark.parametrize("options,count", [([], 1), (["--arm-only"], 0), (["--host", "127.0.0.2"], 0)])
def test_relay_spans_episode_changes(monkeypatch, tmp_path, episode, options, count):
    from unittest.mock import MagicMock

    (tmp_path / "data.json").write_text(json.dumps(episode))
    choose = Mock(side_effect=[tmp_path, tmp_path, None])
    monkeypatch.setattr(replay.Browser, "choose", choose)
    monkeypatch.setattr(replay, "keyboard", lambda: nullcontext(Mock(browse=False)))
    relay = MagicMock()
    monkeypatch.setattr("tools.thor_session.replay_relay", relay)
    run = Mock(return_value=True)
    monkeypatch.setattr(replay, "replay", run)
    replay.main(options)
    assert run.call_count == 2
    assert relay.call_count == relay.return_value.__exit__.call_count == count


@pytest.mark.parametrize("key", ["b", "q"])
def test_cancel_while_connecting_never_starts_motion(monkeypatch, key):
    controls = ReplayControls()
    monkeypatch.setattr(replay, "keyboard", lambda: nullcontext(controls))

    def connect(**kwargs):
        controls.press(" ")
        assert controls.phase == "connecting"
        controls.press(key)
        raise KeyboardInterrupt

    monkeypatch.setitem(sys.modules, "teleop.robot_control.remote_wave", SimpleNamespace(RemoteWaveController=connect))
    args = SimpleNamespace(arm_only=False, speed=0.5, host=None)
    assert replay.replay(args, [None], [0]) == (key == "b")


@pytest.mark.parametrize("stop", ["timeout", "home", "quit", "feedback"])
def test_loop_recovery_and_cleanup(monkeypatch, tmp_path, episode, stop):
    directory = tmp_path / "demo" / "episode_0001"
    directory.mkdir(parents=True)
    (directory / "data.json").write_text(json.dumps(episode))
    arm = Mock()
    arm.get_current_dual_arm_q.return_value = np.zeros(14)
    remote = Mock()
    remote.standby.return_value = True
    switcher = Mock()
    switcher.wait_for_h2_arm_sdk.return_value = False
    for name, attrs in (
        ("unitree_sdk2py.core.channel", {"ChannelFactoryInitialize": Mock()}),
        ("teleop.robot_control.robot_arm", {"H2_ArmController": Mock(return_value=arm)}),
        ("teleop.robot_control.remote_wave", {"RemoteWaveController": Mock(return_value=remote)}),
        ("teleop.utils.motion_switcher", {"MotionSwitcher": lambda: switcher}),
    ):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**attrs))
    monkeypatch.setattr(replay, "arm_dynamics", lambda _: lambda q: np.zeros(14))
    monkeypatch.setattr(replay, "measured_hands", lambda *_: ([0.0] * 22, [0.0] * 22))
    monkeypatch.setattr(replay, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None))
    controls = ReplayControls()
    monkeypatch.setattr(replay, "keyboard", lambda: nullcontext(controls))

    def poll():
        if controls.phase == "standby":
            if arm.ctrl_dual_arm_go_home.call_count:
                assert stop == "home" and not controls.loop
                controls.press("q")
            else:
                assert controls.loop
                controls.press(" ")
        if controls.phase == "playing" and remote.replay_start.call_count == 2 and stop == "home":
            controls.press("h")
        return controls.quit or controls.phase == "homing"

    controls.poll = poll

    def home(**kwargs):
        count = arm.ctrl_dual_arm_go_home.call_count
        assert count <= 2
        if count == 1:
            return True
        if stop == "quit":
            controls.press("q")
        if stop == "feedback":
            arm.check_replay.side_effect = RuntimeError("DDS feedback stopped")
        return stop == "home"

    arm.ctrl_dual_arm_go_home.side_effect = home
    picker = Mock()

    def choose(browser, args):
        assert stop == "timeout" and not args.loop
        assert "home position was not confirmed" in browser.message
        assert browser.selected[browser.folder] == directory
        arm.close.assert_called_once()
        picker()

    monkeypatch.setattr(replay.Browser, "choose", choose)
    argv = [str(directory), "--host", "localhost", "--loop"]
    if stop == "feedback":
        with pytest.raises(SystemExit) as exc:
            replay.main(argv)
        assert exc.value.code == 1
    else:
        replay.main(argv)
    assert picker.call_count == int(stop == "timeout")
    assert remote.replay_start.call_count == remote.standby.call_count == 2
    assert arm.ctrl_dual_arm_go_home.call_count == 2
    arm.release_motion_control.assert_called_once()
    arm.close.assert_called_once()
    remote.close.assert_called_once()


def test_loop_key_during_play_and_return():
    controls = ReplayControls()
    assert not controls.loop
    for phase in ("standby", "playing", "paused"):
        controls.phase = phase
        controls.press("l")
        assert controls.loop and controls.phase == phase
        controls.press("l")
        assert not controls.loop
    controls.loop = True
    controls.phase = "homing"
    controls.press("l")
    assert not controls.loop and controls.phase == "homing"
