"""H2 startup targets with simulated DDS and no motor threads."""

import runpy
import sys
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest


@pytest.fixture
def h2(monkeypatch):
    for name in (
        "logging_mp",
        "unitree_sdk2py.core.channel",
        "unitree_sdk2py.idl.unitree_hg.msg.dds_",
        "unitree_sdk2py.idl.unitree_go.msg.dds_",
        "unitree_sdk2py.idl.default",
        "unitree_sdk2py.utils.crc",
    ):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    script = Path(__file__).resolve().parents[1] / "teleop/robot_control/robot_arm.py"
    controller = runpy.run_path(str(script))["H2_ArmController"]
    return controller


def test_h2_xr_and_replay_targets(monkeypatch, h2):
    controller = h2
    scope = controller.__init__.__globals__
    monkeypatch.setitem(scope, "threading", MagicMock())
    monkeypatch.setitem(scope, "wait_for_dds", MagicMock())
    monkeypatch.setattr(controller, "get_mode_machine", lambda self: 0)
    monkeypatch.setattr(controller, "get_current_motor_q", lambda self: np.ones(35))
    monkeypatch.setattr(controller, "get_current_dual_arm_q", lambda self: np.ones(14))

    replay = controller()
    np.testing.assert_array_equal(replay.q_target, np.ones(14))
    xr = controller(start_at_home=True)
    np.testing.assert_array_equal(xr.q_target, np.zeros(14))
    xr.hold_current_pose()
    np.testing.assert_array_equal(xr.q_target, np.ones(14))
    xr.ctrl_dual_arm(np.ones(14), np.ones(14))
    monkeypatch.setattr(xr, "get_current_dual_arm_q", lambda: np.zeros(14))
    xr.motion_mode = True
    xr.release_motion_control = MagicMock()
    assert xr.ctrl_dual_arm_go_home(release=False)
    xr.release_motion_control.assert_not_called()
    assert xr.ctrl_dual_arm_go_home()
    xr.release_motion_control.assert_called_once()
    np.testing.assert_array_equal(xr.q_target, np.zeros(14))
    np.testing.assert_array_equal(xr.tauff_target, np.zeros(14))


def test_h2_replay_dds_stops_and_restarts(h2):
    import time
    from types import SimpleNamespace

    controller = h2
    channels = sys.modules["unitree_sdk2py.core.channel"]
    for _ in range(2):
        pub = channels.ChannelPublisher.return_value = MagicMock()
        sub = channels.ChannelSubscriber.return_value = MagicMock()
        sub.Read.return_value = SimpleNamespace(
            mode_machine=1, motor_state=[SimpleNamespace(q=0.0, dq=0.0)] * 35
        )
        arm = controller()
        try:
            arm.check_replay()
            sub.Read.return_value = None
            time.sleep(0.02)
            arm._last_feedback = time.monotonic() - 1
            with pytest.raises(RuntimeError, match="feedback stopped"):
                arm.check_replay()
        finally:
            arm.close()
        assert not arm.publish_thread.is_alive() and not arm.subscribe_thread.is_alive()
        assert pub.Write.called
        pub.Close.assert_called_once()
        sub.Close.assert_called_once()


def test_tabletop_commands_and_restores_only_upper_body(h2, monkeypatch):
    from types import SimpleNamespace

    scope = h2.__init__.__globals__
    monkeypatch.setitem(scope, "threading", MagicMock())
    monkeypatch.setitem(scope, "wait_for_dds", MagicMock())
    monkeypatch.setattr(h2, "get_mode_machine", lambda self: 1)
    feedback = np.zeros(35)
    feedback[29:31] = [-0.05, 0.2]
    monkeypatch.setattr(h2, "get_current_motor_q", lambda self: feedback)
    monkeypatch.setattr(h2, "get_current_dual_arm_q", lambda self: np.zeros(14))
    motors = [SimpleNamespace(mode=0, q=0, kp=0, kd=0) for _ in range(35)]
    scope["unitree_hg_msg_dds__LowCmd_"].return_value.motor_cmd = motors
    with pytest.raises(ValueError):
        h2(tabletop=True)
    arm = h2(motion_mode=True, tabletop=True, start_at_home=True)
    scope["ChannelPublisher"].assert_called_once_with("rt/arm_sdk", scope["hg_LowCmd"])
    arm.lowstate_buffer.SetData(SimpleNamespace(motor_state=[SimpleNamespace(q=q) for q in feedback]))
    assert arm.head_positions() == ([-0.05, 0.2], [-0.05, 0.2])
    samples = []
    clock = MagicMock()
    clock.monotonic.return_value = 0
    clock.sleep.side_effect = lambda _: samples.append(arm.head_target)
    monkeypatch.setitem(scope, "time", clock)
    arm.move_tabletop_head(35)
    assert np.max(np.abs(np.diff(samples, axis=0))) <= np.deg2rad(15) * 0.02
    np.testing.assert_allclose(arm.head_target, [np.deg2rad(35), 0])
    arm._stop.is_set.side_effect = [False, True]
    clock.time.return_value = 0
    arm._ctrl_motor_state()
    assert all(m.mode == m.kp == m.kd == 0 for m in motors[:15])
    assert all(m.mode == 1 for m in motors[15:31])
    assert motors[29].q == pytest.approx(np.deg2rad(35))
    assert motors[30].q == 0 and motors[31].q == 1
    assert motors[29].kp == 30 and motors[30].kd == 1
    arm.move_tabletop_head()
    np.testing.assert_allclose(arm.head_target, feedback[29:31])
    arm.move_tabletop_head(15, cancelled=lambda: True)
    np.testing.assert_allclose(arm.head_target, feedback[29:31])
    clock.monotonic.return_value = 1
    with pytest.raises(RuntimeError, match="feedback lost"):
        arm.move_tabletop_head(15)


def test_walking_publishes_only_arm_targets(h2, monkeypatch):
    from types import SimpleNamespace

    scope = h2.__init__.__globals__
    monkeypatch.setitem(scope, "threading", MagicMock())
    monkeypatch.setitem(scope, "wait_for_dds", MagicMock())
    monkeypatch.setattr(h2, "get_mode_machine", lambda self: 1)
    monkeypatch.setattr(h2, "get_current_motor_q", lambda self: np.ones(35))
    monkeypatch.setattr(h2, "get_current_dual_arm_q", lambda self: np.ones(14))
    motors = [SimpleNamespace(mode=0, q=0, kp=0, kd=0) for _ in range(35)]
    scope["unitree_hg_msg_dds__LowCmd_"].return_value.motor_cmd = motors
    with pytest.raises(ValueError):
        h2(walking=True)
    arm = h2(motion_mode=True, walking=True)
    arm._stop.is_set.side_effect = [False, True]
    arm._ctrl_motor_state()
    assert all(m.mode == m.kp == m.kd == m.q == 0 for m in motors[:15] + motors[29:31] + motors[32:])
    assert all(m.mode == 1 and m.kp > 0 and m.q == 1 for m in motors[15:29])
    assert motors[31].q == 1  # arm SDK weight
