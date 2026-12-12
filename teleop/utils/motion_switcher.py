"""Inspect the operator-selected robot mode without changing the active controller."""

from unitree_sdk2py.comm.motion_switcher.motion_switcher_client import MotionSwitcherClient
from unitree_sdk2py.g1.loco.g1_loco_client import LocoClient


class MotionSwitcher:
    def __init__(self):
        self.msc = MotionSwitcherClient()
        self.msc.SetTimeout(1.0)
        self.msc.Init()

    def require_mode(self, motion):
        status, result = self.msc.CheckMode()
        name = result.get("name") if isinstance(result, dict) else None
        if status != 0 or not isinstance(name, str):
            raise RuntimeError(f"Cannot verify Unitree control mode (status {status}). Check DDS and robot mode.")
        if motion and not name:
            raise RuntimeError("No active Unitree motion controller. Confirm WBC is running before retrying.")
        if not motion and name:
            raise RuntimeError(f"Unitree controller {name!r} is active. Refusing to take low-level control.")
        return name or "debug"


class LocoClientWrapper:
    def __init__(self):
        self.client = LocoClient()
        self.client.SetTimeout(0.0001)
        self.client.Init()

    def Enter_Damp_Mode(self):
        self.client.Damp()
    
    def Move(self, vx, vy, vyaw):
        self.client.Move(vx, vy, vyaw, continous_move=False)
