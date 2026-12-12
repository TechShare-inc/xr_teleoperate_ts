"""Inspect the operator-selected robot mode without changing the active controller."""

import time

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

    def wait_for_h2_arm_sdk(self, cancelled):
        """Return True after a wait, False if immediately ready, or None on cancellation."""
        from unitree_sdk2py.h2.loco.h2_loco_client import LocoClient as H2LocoClient

        client = H2LocoClient()
        client.SetTimeout(1.0)
        client.Init()
        previous = None
        while not cancelled():
            status, fsm = client.GetFsmId()
            if status != 0 or type(fsm) is not int:
                raise RuntimeError(f"Cannot read H2 FSM (status {status}). Check DDS and WBC.")
            # Unitree SDK2 example/h2/high_level/h2_arm_sdk_dds_example.py
            if fsm in (4, 703):
                print(f"[OK] H2 FSM {fsm} supports arm control.", flush=True)
                return previous is not None
            if fsm != previous:
                label = " (Damping)" if fsm == 1 else ""
                print(f"[WAIT] H2 FSM {fsm}{label}. Prepare H2 with the remote controller. "
                      "Waiting for FSM 4 or 703. [Q] cancel.", flush=True)
                previous = fsm
            time.sleep(0.5)
        return None


class LocoClientWrapper:
    def __init__(self):
        self.client = LocoClient()
        self.client.SetTimeout(0.0001)
        self.client.Init()

    def Enter_Damp_Mode(self):
        self.client.Damp()
    
    def Move(self, vx, vy, vyaw):
        self.client.Move(vx, vy, vyaw, continous_move=False)
