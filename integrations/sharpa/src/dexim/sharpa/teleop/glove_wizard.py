"""Interactive MANUS calibration on an already connected SDK."""

import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory


def _wait_for_pose() -> None:
    while True:
        try:
            answer = input("Hold the pose and press Enter to capture, or q to cancel. ")
        except EOFError:
            raise RuntimeError("Glove calibration cancelled.") from None
        if not answer.strip():
            return
        if answer.strip().lower() == "q":
            raise RuntimeError("Glove calibration cancelled.")


def calibrate_glove(sdk, glove: int, side: str, path: Path) -> None:
    """Guide one glove through the SDK poses and save its calibration bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Calibrating {side} glove {glove:08X}.")
    count = sdk.begin_calibration(glove)
    try:
        if count < 1:
            raise RuntimeError("MANUS returned no calibration steps.")
        for index in range(count):
            title, instructions = sdk.step_info(glove, index)
            print(f"\n{side.capitalize()} glove · {index + 1}/{count} · {title}")
            print(instructions)
            while True:
                _wait_for_pose()
                print("Capturing... hold still.", flush=True)
                if sdk.run_step(glove, index):
                    break
                print("Pose rejected. Adjust your hand and try this step again.")
        sdk.finish_calibration(glove)
    except BaseException:
        sdk.cancel_calibration(glove)
        raise

    data = sdk.calibration(glove)
    if not data:
        raise RuntimeError("MANUS returned an empty calibration.")
    with TemporaryDirectory(dir=path.parent) as directory:
        temporary = Path(directory) / path.name
        temporary.write_bytes(data)
        temporary.replace(path)
    print(f"Saved {side} glove calibration to {path}")


def calibrate_pair(hands) -> None:
    """Check every selected glove before starting the first pose."""
    from dexim.sharpa.teleop.manus_sdk32 import ManusSdk32

    if os.environ.get("SHARPA_MANUS_CORE_IP"):
        raise RuntimeError(
            "Calibrate in remote MANUS Core, then run ./ts_teleop calibrate-neutral. "
            "For local calibration unset SHARPA_MANUS_CORE_IP."
        )
    try:
        sdk = ManusSdk32()
    except ImportError as exc:
        raise RuntimeError(
            "Guided calibration requires the official MANUS 3.2 Linux SDK. "
            "For legacy MANUS use ./ts_teleop calibrate-neutral."
        ) from exc

    print("Connecting to MANUS in integrated mode...")
    try:
        sdk.connect_for_calibration()
        deadline = time.monotonic() + 15
        for hand in hands:
            glove = hand.get_glove_id()
            side = sdk.gloves.get(glove)
            while side is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"No {hand.side} glove {glove:08X}. Check glove power, "
                        "dongle and sharpa.glove_id."
                    )
                time.sleep(0.1)
                side = sdk.gloves.get(glove)
            if side != hand.side:
                raise RuntimeError(
                    f"Glove {glove:08X} is {side}, expected {hand.side}."
                )
            print(f"{side.capitalize()} glove {glove:08X} connected.")
        for hand in hands:
            path = Path(hand.retargeting.neutral_alignment).with_name(
                f"{hand.side}-manus.cal"
            )
            calibrate_glove(sdk, hand.get_glove_id(), hand.side, path)
    finally:
        sdk.shutdown()
