"""Physical mode checks must never select or release a Unitree controller."""

import runpy
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest


@pytest.mark.parametrize("motion,name,ok", [
    (True, "normal", True), (True, "", False),
    (False, "normal", False), (False, "", True),
    (False, None, False), (True, None, False),
])
def test_mode_check_is_read_only(monkeypatch, motion, name, ok):
    for module in ("unitree_sdk2py.comm.motion_switcher.motion_switcher_client",
                   "unitree_sdk2py.g1.loco.g1_loco_client"):
        monkeypatch.setitem(sys.modules, module, MagicMock())
    source = Path(__file__).resolve().parents[1] / "teleop/utils/motion_switcher.py"
    switcher = runpy.run_path(str(source))["MotionSwitcher"]()
    switcher.msc.CheckMode.return_value = (0, {"name": name})
    if ok:
        assert switcher.require_mode(motion) == (name or "debug")
    else:
        with pytest.raises(RuntimeError):
            switcher.require_mode(motion)
    switcher.msc.CheckMode.return_value = (5, {"name": name})
    with pytest.raises(RuntimeError):
        switcher.require_mode(motion)
    switcher.msc.ReleaseMode.assert_not_called()
    switcher.msc.SelectMode.assert_not_called()


@pytest.fixture
def h2(monkeypatch):
    for module in ("unitree_sdk2py.comm.motion_switcher.motion_switcher_client",
                   "unitree_sdk2py.g1.loco.g1_loco_client",
                   "unitree_sdk2py.h2.loco.h2_loco_client"):
        monkeypatch.setitem(sys.modules, module, MagicMock())
    client = sys.modules[module].LocoClient.return_value
    monkeypatch.setattr("time.sleep", lambda _: None)
    source = Path(__file__).resolve().parents[1] / "teleop/utils/motion_switcher.py"
    yield runpy.run_path(str(source))["MotionSwitcher"](), client
    assert {call[0] for call in client.method_calls} <= {"Init", "SetTimeout", "GetFsmId"}


@pytest.mark.parametrize("fsm", [4, 703])
def test_h2_waits_for_operator(h2, capsys, fsm):
    switcher, client = h2
    client.GetFsmId.side_effect = [(0, 1), (0, 1), (0, fsm), (0, fsm)]
    assert switcher.wait_for_h2_arm_sdk(lambda: False) is True
    assert capsys.readouterr().out.count("Damping") == 1
    assert switcher.wait_for_h2_arm_sdk(lambda: False) is False


def test_h2_cancel(h2):
    switcher, client = h2
    client.GetFsmId.return_value = (0, 1)
    assert switcher.wait_for_h2_arm_sdk(lambda: client.GetFsmId.called) is None
    client.GetFsmId.assert_called_once()


@pytest.mark.parametrize("response", [(1, 4), (0, None), (0, "4")])
def test_h2_bad_read(h2, response):
    switcher, client = h2
    client.GetFsmId.return_value = response
    with pytest.raises(RuntimeError, match="Cannot read H2 FSM"):
        switcher.wait_for_h2_arm_sdk(lambda: False)
