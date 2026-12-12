"""Drive local Wave hands from XR input in the Wave SDK Python environment."""

import argparse
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from multiprocessing.connection import Connection
from pathlib import Path

import numpy as np
from dexim.core.robot_interface import JointCommand
from dexim.sharpa.interface.backend import NativeSdkSession, load_sdk
from dexim.sharpa.interface.sharpa_interface import (
    MockSharpaInterface,
    SharpaInterface,
    load_hardware_profile,
)
from dexim.sharpa.model import mock_model

from wave_session import HEARTBEAT_TIMEOUT, STARTUP_HEARTBEAT_TIMEOUT, receive_message, send_message


PROFILES = Path(__file__).resolve().parents[2] / "integrations/sharpa/examples"
INPUT_LIFETIME = 0.2
# Browser WebXR order starts at the wrist, then thumb, index, middle, ring, pinky.
# The same curl axes are driven by the analog trigger in controller mode.
FLEXION = {
    "thumb_MCP_FE": (1, 2, 3, 0.55),
    "thumb_IP": (2, 3, 4, 0.65),
}
for finger, base in zip(("index", "middle", "ring", "pinky"), (5, 10, 15, 20)):
    FLEXION[f"{finger}_MCP_FE"] = (base, base + 1, base + 2, 0.75)
    FLEXION[f"{finger}_PIP"] = (base + 1, base + 2, base + 3, 0.9)
    FLEXION[f"{finger}_DIP"] = (base + 2, base + 3, base + 4, 0.65)


def joint_target(model, seed, mode, value):
    """Map XR flexion into calibrated device order and retain other seed axes."""
    target = seed.copy()
    if mode == "controller":
        if type(value) not in (float, int) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError("XR trigger must be finite and between zero and one")
    else:
        points = np.asarray(value, dtype=float)
        if points.shape != (25, 3) or not np.isfinite(points).all():
            raise ValueError("XR hand requires 25 finite joint positions")

    for index, name in enumerate(model.names):
        axis = name.removeprefix(f"{model.side}_")
        if axis not in FLEXION:
            continue
        a, b, c, maximum = FLEXION[axis]
        if mode == "controller":
            angle = maximum * value
        else:
            first, second = points[b] - points[a], points[c] - points[b]
            if min(np.linalg.norm(first), np.linalg.norm(second)) < 0.001:
                raise ValueError("XR hand tracking lost a finger segment")
            angle = np.arctan2(np.linalg.norm(np.cross(first, second)), np.dot(first, second))
        target[index] = min(angle, maximum)
    return np.clip(target, model.lower, model.upper)


def start_guardian(args, profiles):
    directory = Path(tempfile.mkdtemp(prefix="sharpa-xr-guardian-"))
    side, profile = next(iter(profiles.items()))
    ready = directory / "ready"
    command = [
        sys.executable, "-m", "dexim.sharpa.interface.crash_supervisor",
        "--pid", str(os.getpid()), "--serial", profile["serial"], "--side", side,
        "--firmware", profile["firmware"], "--sdk-root", args.sdk_root,
        "--ready-file", str(ready), "--output", str(directory / "crash.json"),
    ]
    for peer, other in profiles.items():
        if peer != side:
            command.extend(("--peer", other["serial"], peer, other["firmware"]))
    guardian = subprocess.Popen(command, start_new_session=True)
    deadline = time.monotonic() + 5
    while not ready.exists():
        if guardian.poll() is not None or time.monotonic() >= deadline:
            # No interface has been connected or armed yet.
            if guardian.poll() is None:
                guardian.terminate()
                guardian.wait(timeout=2)
            raise RuntimeError(f"Sharpa crash supervisor not ready, see {directory}")
        time.sleep(0.01)
    return guardian, directory


def control(connection, interfaces, mode):
    seeds = {}
    samples = {side: {} for side in interfaces}
    start = None
    last_input = None
    held = {}
    origins = {}
    tracking = False
    next_hold = 0.0
    heartbeat = time.monotonic()
    send_message(connection, ready=next(iter(interfaces)))
    while True:
        if connection.poll(0.01):
            try:
                message = receive_message(connection)
            except EOFError:
                return
            command = message["command"]
            now = time.monotonic()
            if command == "shutdown":
                return
            if command == "heartbeat":
                heartbeat = now
            elif command == "start":
                if start is not None:
                    raise RuntimeError("Sharpa XR session already started")
                start = now
            elif command == "pause":
                held = {side: hand.accepted_command.copy() for side, hand in interfaces.items()}
                tracking = False
                start = last_input = None
                next_hold = now
            elif command == "resume":
                # Continue refreshing the hold until a fresh XR event arrives.
                start = now
                origins = held.copy()
            elif command == "sample":
                send_message(connection, hands=samples)
            elif command == "xr" and start is not None:
                stamp = message["stamp"]
                if not math.isfinite(stamp) or stamp > now:
                    raise ValueError("invalid XR motion timestamp")
                if stamp >= start and (last_input is None or stamp > last_input):
                    deadline = stamp + INPUT_LIFETIME
                    if now >= deadline:
                        raise TimeoutError("Sharpa XR input expired before processing")
                    states = {side: hand.read() for side, hand in interfaces.items()}
                    targets = {
                        side: joint_target(hand.model, seeds.get(side, states[side].q),
                                           mode, message["values"][side])
                        for side, hand in interfaces.items()
                    }
                    if not seeds:
                        for side, hand in interfaces.items():
                            hand.arm(hand.generation + 1)
                            seeds[side] = states[side].q.copy()
                            origins[side] = hand.accepted_command.copy()
                        if time.monotonic() >= deadline:
                            # Wait for a newer XR event after bounded hardware arming.
                            start = last_input = time.monotonic()
                            continue
                    weight = message["weight"]
                    if not 0 <= weight <= 1:
                        raise ValueError("invalid XR blend weight")
                    held.clear()
                    for side, hand in interfaces.items():
                        origin = origins[side]
                        target = origin + weight * (targets[side] - origin)
                        hand.write(JointCommand(q=target, stamp=time.time()), deadline=deadline)
                        measured = states[side]
                        acknowledged_at = time.time()
                        samples[side] = {
                            "state": (measured.stamp, measured.stamp + INPUT_LIFETIME,
                                      measured.q.tolist()),
                            "action": (acknowledged_at, acknowledged_at + INPUT_LIFETIME,
                                       hand.accepted_command.tolist()),
                        }
                    last_input = stamp
                    if weight == 1.0 and not tracking:
                        send_message(connection, tracking=True)
                        tracking = True
        now = time.monotonic()
        timeout = STARTUP_HEARTBEAT_TIMEOUT if start is None and not seeds else HEARTBEAT_TIMEOUT
        if now - heartbeat >= timeout:
            raise TimeoutError("Sharpa XR heartbeat lost")
        if held and now >= next_hold:
            for side, hand in interfaces.items():
                hand.write(JointCommand(q=held[side], stamp=time.time()), deadline=now + INPUT_LIFETIME)
            next_hold = now + INPUT_LIFETIME / 4
        if last_input is not None and now >= last_input + INPUT_LIFETIME:
            raise TimeoutError("Sharpa XR input stopped updating")
        for hand in interfaces.values():
            if hand.fault:
                raise RuntimeError(hand.fault)


def run(connection, args):
    guardian = directory = None
    interfaces = {}
    profiles = {}
    models = {}
    failure = None
    with ExitStack() as resources:
        if not args.mock_only:
            import yaml

            for side in args.sides:
                path = PROFILES / f"{side}-profile.yaml"
                serial = yaml.safe_load(path.read_text())["serial"]
                models[side], profiles[side] = load_hardware_profile(path, serial, side)
            load_sdk(args.sdk_root)
            sdk = resources.enter_context(
                NativeSdkSession(args.sdk_root, [profile["serial"] for profile in profiles.values()])
            )
            guardian, directory = start_guardian(args, profiles)
        try:
            for side in args.sides:
                if args.mock_only:
                    hand = MockSharpaInterface(side, model=mock_model(side))
                else:
                    hand = SharpaInterface(
                        models[side], serial=profiles[side]["serial"], sdk_root=args.sdk_root,
                        profile=profiles[side], command_timeout_s=5.0, stop_timeout_s=1.0,
                        sdk_session=sdk,
                    )
                interfaces[side] = hand
                hand.connect()
            control(connection, interfaces, args.mode)
        except Exception as exc:
            failure = str(exc)
        finally:
            failures = []
            for side, hand in interfaces.items():
                try:
                    hand.close()
                    if not hand.stop_acknowledged or hand.is_connected():
                        failures.append(f"{side} Wave shutdown not confirmed")
                except Exception as exc:
                    failures.append(f"{side} Wave: {exc}")
            if failures:
                if failure:
                    failures.insert(0, failure)
                raise RuntimeError("; ".join(failures))
            if guardian is not None:
                guardian.terminate()
                guardian.wait(timeout=2)
                shutil.rmtree(directory)
    return failure


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("sdk_root")
    parser.add_argument("--mode", choices=("controller", "hand"), required=True)
    parser.add_argument("--sides", choices=("left", "right", "left,right"), required=True)
    parser.add_argument("--fd", type=int, required=True)
    parser.add_argument("--mock-only", action="store_true")
    args = parser.parse_args()
    args.sides = args.sides.split(",")
    with Connection(args.fd) as connection:
        try:
            failure = run(connection, args)
            if failure:
                send_message(connection, closed=True, error=failure)
                return 1
            send_message(connection, closed=True)
        except Exception as exc:
            print(f"Sharpa XR: {exc}", file=sys.stderr, flush=True)
            try:
                send_message(connection, error=str(exc))
            except OSError:
                pass
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
