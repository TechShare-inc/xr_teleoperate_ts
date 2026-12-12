"""Read Wave feedback without arming or writing any targets."""

import time

import numpy as np

from .backend import NativeBackend, check_error
from .sharpa_interface import load_hardware_profile


def inspect_hand(config, emit=print):
    interface = config.interface
    side = config.sharpa.side
    model, profile = load_hardware_profile(interface.profile, interface.serial, side)
    backend = NativeBackend(interface.sdk_root, profile, config.feedback_timeout_s)
    try:
        backend.connect(interface.serial, side, time.monotonic() + 5)
        hand = backend.hand
        emit(f"{side} {interface.serial} firmware {profile['firmware']}")
        ready = hand.is_hand_ready()
        error, enabled = hand.get_enable_state()
        check_error(error)
        faults = hand.get_fault_code()
        emit(f"SDK ready={ready} enabled={enabled} faults={faults}")
        abnormal = any(code != backend.sdk.FaultCode.NORMAL for code in faults)
        q = model.from_sdk(backend.read()[0])
        emit(f"{'Joint':26} {'rad':>9} {'min':>9} {'max':>9}  Outside")
        outside = False
        for name, value, low, high in zip(model.names, q, model.lower, model.upper):
            delta = value - low if value < low else value - high if value > high else 0
            outside |= bool(delta)
            note = f"{np.degrees(delta):+.2f} deg" if delta else ""
            emit(f"{name:26} {value:9.4f} {low:9.4f} {high:9.4f}  {note}".rstrip())
        return ready and not enabled and not abnormal and not outside
    finally:
        backend.disconnect()
