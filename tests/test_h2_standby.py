"""H2 startup targets with simulated DDS and no motor threads."""

import runpy
import sys
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np


def test_h2_xr_and_replay_targets(monkeypatch):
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


def test_h2_replay_dds_stops_and_restarts(monkeypatch):
    import time
    import pytest
    from types import SimpleNamespace

    for name in (
        "logging_mp",
        "unitree_sdk2py.core.channel",
        "unitree_sdk2py.idl.unitree_hg.msg.dds_",
        "unitree_sdk2py.idl.unitree_go.msg.dds_",
        "unitree_sdk2py.idl.default",
        "unitree_sdk2py.utils.crc",
    ):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    script = Path(__file__).parents[1] / "teleop/robot_control/robot_arm.py"
    controller = runpy.run_path(str(script))["H2_ArmController"]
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
