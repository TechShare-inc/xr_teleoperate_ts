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
