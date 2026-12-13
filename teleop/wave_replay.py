"""Replay an H2 recording on Thor or inspect the episode offline in Rerun."""

import argparse
import json
import math
import time
from contextlib import ExitStack
from itertools import pairwise
from pathlib import Path

import numpy as np

from teleop.utils.replay_browser import DEFAULT_ROOT, LOAD_ERRORS, Browser
from teleop.utils.replay_controls import keyboard
from teleop.utils.wave_recording import AXES, H2_ARM_AXES

SIDES = ("left", "right")
JOINTS = {
    f"{side}_arm": [f"{side}_{axis}_joint" for axis in H2_ARM_AXES] for side in SIDES
}
JOINTS.update({f"{side}_ee": [f"{side}_{axis}" for axis in AXES] for side in SIDES})


def load_episode(path):
    path = Path(path)
    if path.is_dir():
        path = path / "data.json"
    episode = json.loads(path.read_text(encoding="utf-8"))
    frames = episode["data"]
    if not frames:
        raise ValueError("Episode has no frames")
    stamps = [frame.get("timestamp") for frame in frames]
    if all(stamp is None for stamp in stamps):
        info = episode["info"]
        fps = info.get("frequency_hz") or info["image"]["fps"]
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("Invalid episode frequency")
        stamps = [idx / fps for idx in range(len(frames))]
    if any(stamp is None or not math.isfinite(stamp) for stamp in stamps) or any(
        b <= a for a, b in pairwise(stamps)
    ):
        raise ValueError("Frame timestamps must be finite and strictly increasing")
    return path.parent, episode, stamps


def targets(episode, arm_only):
    """Check the full action sequence before connecting to any hardware."""
    if episode.get("incomplete_reason"):
        raise ValueError(f"Incomplete episode: {episode['incomplete_reason']}")
    info = episode["info"]
    if info.get("robot", "H2") != "H2" or info.get("qpos_unit", "rad") != "rad":
        raise ValueError("Expected H2 arm actions in radians")
    if not arm_only and info.get("end_effector", "sharpa_wave") not in ("sharpa_wave", "sharpa"):
        raise ValueError("Expected Sharpa Wave hands")
    parts = ["left_arm", "right_arm"]
    if not arm_only:
        parts.extend(["left_ee", "right_ee"])
    for part in parts:
        names = info.get("joint_names", {}).get(part)
        if names and names != JOINTS[part]:
            raise ValueError(f"Unexpected {part} joint order")
    result = []
    for index, frame in enumerate(episode["data"]):
        positions = []
        for part in parts:
            values = np.asarray(frame["actions"].get(part, {}).get("qpos"), dtype=float)
            if values.shape != (len(JOINTS[part]),) or not np.isfinite(values).all():
                raise ValueError(
                    f"Frame {index} requires {len(JOINTS[part])} finite {part} targets"
                )
            positions.extend(values)
        result.append(positions)
    return np.asarray(result)


def visualize(directory, episode, stamps, speed):
    """Stream images and joint plots without loading DDS, MANUS or Wave libraries."""
    import cv2
    import rerun as rr

    rr.init("H2 Wave replay", spawn=True)
    for index, (frame, stamp) in enumerate(zip(episode["data"], stamps)):
        rr.set_time_sequence("idx", frame.get("idx", index))

        def set_time(source, frame=frame, stamp=stamp):
            # Older files lack a frame clock, so use their nominal frame time.
            if frame.get("timestamp") is None or source is None:
                source = stamp
            rr.set_time_seconds("episode", (source - stamps[0]) / speed)

        for kind in ("states", "actions"):
            for part, sample in (frame.get(kind) or {}).items():
                if part not in JOINTS or not sample:
                    continue
                set_time(sample.get("stamp"))
                for name, value in zip(JOINTS[part], sample.get("qpos", [])):
                    rr.log(f"{part}/{kind}/{name}", rr.Scalar(value))
        for key, name in (frame.get("colors") or {}).items():
            if name:
                image = cv2.imread(str(directory / name))
                if image is not None:
                    set_time((frame.get("camera_timestamps") or {}).get(key))
                    rr.log(
                        f"colors/{key}",
                        rr.Image(cv2.cvtColor(image, cv2.COLOR_BGR2RGB)),
                    )


def arm_dynamics(actions):
    """Use the H2 IK model's locked joints and zero-velocity inverse dynamics."""
    import pinocchio as pin

    path = Path(__file__).resolve().parents[1] / "assets/h2/H2.urdf"
    full = pin.buildModelFromUrdf(str(path))
    names = JOINTS["left_arm"] + JOINTS["right_arm"]
    locked = [idx for idx in range(1, full.njoints) if full.names[idx] not in names]
    model = pin.buildReducedModel(full, locked, pin.neutral(full))
    if list(model.names)[1:] != names:
        raise ValueError("H2 URDF joint order differs from recording")
    if np.any(actions[:, :14] < model.lowerPositionLimit - 1e-6) or np.any(
        actions[:, :14] > model.upperPositionLimit + 1e-6
    ):
        raise ValueError("Arm action exceeds H2 joint limits")
    data = model.createData()
    zero = np.zeros(model.nv)
    return lambda q: pin.rnea(model, data, q, zero, zero).copy()


def measured_hands(remote, cancelled):
    from teleop.robot_control.wave_session import WaveTelemetry

    with ExitStack() as stack:
        readers = []
        for side in SIDES:
            reader = WaveTelemetry(*remote.endpoints[side], 0.3)
            stack.callback(reader.close)
            readers.append(reader)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if cancelled():
                return None
            remote.tick()
            left, right = [reader.recording_positions()[0] for reader in readers]
            if left and right:
                return left, right
            time.sleep(0.02)
    raise TimeoutError(
        "Missing fresh Wave positions in standby. Check host telemetry and clock sync."
    )


def play(arm, dynamics, remote, actions, stamps, speed, controls):
    current = arm.get_current_dual_arm_q()
    if remote is not None:
        hands = measured_hands(remote, controls.poll)
        if hands is None or controls.poll():
            return False
        arm.check_replay()
        remote.replay_start(*hands, cancelled=controls.poll)
        if controls.poll():
            return True
        current = np.concatenate((current, *hands))

    controls.phase = "playing"
    controls.status()
    deadline = time.monotonic()
    start_q = current[:14]
    requested = measured = 0.0
    try:
        for index, delay, q in _steps(current, actions, stamps, speed):
            deadline += delay
            time.sleep(max(0, deadline - time.monotonic()))
            if controls.poll():
                break
            if controls.phase == "paused":
                # Both publishers retain the last target. Freeze the replay clock.
                paused_at = time.monotonic()
                while controls.phase == "paused":
                    arm.check_replay()
                    if remote is not None:
                        remote.tick()
                    time.sleep(0.03)
                    if controls.poll():
                        break
                if controls.quit or controls.phase == "homing":
                    break
                deadline += time.monotonic() - paused_at
            arm.check_replay()
            tau = dynamics(q[:14])
            if controls.interrupted:
                raise KeyboardInterrupt
            if remote is not None:
                remote.replay_target(q[14:36].tolist(), q[36:].tolist())
            if controls.interrupted:
                raise KeyboardInterrupt
            controls.frame = index + 1
            arm.ctrl_dual_arm(q[:14], tau)
            requested = max(requested, np.max(np.abs(q[:14] - start_q)))
            feedback = arm.get_current_dual_arm_q()
            measured = max(measured, np.max(np.abs(feedback - start_q)))
            controls.progress()
        else:
            time.sleep(0.05)
            arm.check_replay()
            if remote is not None:
                remote.tick()
            controls.progress(complete=True)
            print("\nEpisode complete.", flush=True)
        return True
    finally:
        print(
            f"\nH2 peak joint displacement from start: requested {requested:.3f} rad, "
            f"measured {measured:.3f} rad.",
            flush=True,
        )


def _steps(current, actions, stamps, speed):
    # Ease into frame zero, then interpolate long frame gaps at reduced playback speed.
    approach = max(2.0, 1.5 * np.max(np.abs(actions[0] - current)))
    previous = current
    for index, target in enumerate(actions):
        duration = (
            approach if index == 0 else (stamps[index] - stamps[index - 1]) / speed
        )
        steps = math.ceil(duration * 30)
        for step in range(1, steps + 1):
            t = step / steps
            if index == 0:
                t = t * t * (3 - 2 * t)
            yield index, duration / steps, previous + t * (target - previous)
        previous = target


class HomeUnconfirmed(RuntimeError):
    """Recoverable position timeout with healthy DDS and hands in standby."""


def return_home(arm, dynamics, remote, controls):
    controls.phase = "homing"
    arm.hold_current_pose()
    if remote is not None:
        print("Waiting for Wave standby.", flush=True)
        try:
            confirmed = remote.standby()
        except Exception as exc:
            raise RuntimeError(
                f"Wave standby unconfirmed. Skipping arm return. {exc}"
            ) from exc
        if not confirmed:
            raise RuntimeError("Wave standby unconfirmed. Skipping arm return.")
        print("Both Wave hands confirmed standby.", flush=True)

    def check_return():
        controls.poll()  # Q is latched until the return completes.
        arm.check_replay()

    check_return()
    print("Returning H2 arms home.", flush=True)
    # Reuse the approach ramp for the return instead of jumping to zero.
    current = arm.get_current_dual_arm_q()
    deadline = time.monotonic()
    for _, delay, q in _steps(current, [np.zeros_like(current)], [0], 1):
        deadline += delay
        time.sleep(max(0, deadline - time.monotonic()))
        check_return()
        tau = dynamics(q)
        if controls.interrupted:
            raise KeyboardInterrupt
        arm.ctrl_dual_arm(q, tau)
    check_return()
    confirmed = arm.ctrl_dual_arm_go_home(release=False, check=check_return)
    check_return()
    if not confirmed:
        controls.loop = False
        print("Warning: H2 home position was not confirmed. Stopping replay.", flush=True)
        return False
    print("H2 home confirmed.", flush=True)
    return True


def replay(args, actions, stamps):
    mode = "arms only" if args.arm_only else "arms and both Waves"
    print(
        f"H2 replay ({mode}), {len(actions)} frames at {args.speed:g}x. "
        "Wait for [STANDBY] before starting motion. Completion returns the arms home.",
        flush=True,
    )
    with keyboard() as controls, ExitStack() as connections:
        controls.speed = args.speed
        controls.loop = getattr(args, "loop", False)
        controls.stamps = stamps
        remote = None
        if not args.arm_only:
            from teleop.robot_control.remote_wave import RemoteWaveController

            controls.phase = "connecting"
            print("Waiting for Wave. Run ./ts_teleop wave on the Host PC. [B] browse  [Q] exit", flush=True)
            try:
                remote = RemoteWaveController(host=args.host, cancelled=controls.poll)
            except KeyboardInterrupt:
                if (controls.quit or controls.browse) and not controls.interrupted:
                    return controls.browse
                raise
            connections.callback(close_wave, remote)
            # Discard Space pressed while the host was connecting.
            if controls.poll():
                return controls.browse
        if not controls.wait_for_start():
            args.speed, args.loop = controls.speed, controls.loop
            return controls.browse

        from unitree_sdk2py.core.channel import ChannelFactoryInitialize

        from teleop.robot_control.robot_arm import H2_ArmController

        dynamics = arm_dynamics(actions)
        if controls.poll():
            return
        ChannelFactoryInitialize(0, networkInterface=args.network_interface)
        if controls.poll():
            return
        from teleop.utils.motion_switcher import MotionSwitcher

        switcher = MotionSwitcher()
        active_mode = switcher.require_mode(args.motion)
        while args.motion:
            waited = switcher.wait_for_h2_arm_sdk(controls.poll)
            if waited is None or controls.poll():
                return
            if not waited:
                break
            print("H2 ready. Press Space again to start replay.", flush=True)
            if not controls.wait_for_start():
                args.speed, args.loop = controls.speed, controls.loop
                return controls.browse
            active_mode = switcher.require_mode(True)
        print(f"Unitree mode: {active_mode}. No controller switch requested.")
        if controls.poll():
            return
        arm = H2_ArmController(motion_mode=args.motion)
        with ExitStack() as shutdown:
            # Hold, stop any active Wave session, then release and close DDS.
            shutdown.callback(arm.close)
            if args.motion:
                shutdown.callback(arm.release_motion_control)
            shutdown.callback(connections.close)
            shutdown.callback(arm.hold_current_pose)
            while not controls.poll():
                controls.frame = 0
                initial = arm.get_current_dual_arm_q()
                arm.ctrl_dual_arm(initial, dynamics(initial))
                if not play(
                    arm, dynamics, remote, actions, stamps, controls.speed, controls
                ):
                    break
                completed = controls.phase == "playing"
                if not return_home(arm, dynamics, remote, controls) and not controls.quit:
                    args.speed, args.loop = controls.speed, False
                    raise HomeUnconfirmed("H2 home position was not confirmed. Check the arms before restarting.")
                if controls.quit:
                    break
                if completed and controls.loop:
                    # Homing latches poll() until the next pass is explicitly prepared.
                    controls.phase = "starting"
                    print("Looping from measured positions.", flush=True)
                elif not controls.wait_for_start(arm):
                    break
        args.speed, args.loop = controls.speed, controls.loop
        return controls.browse


def close_wave(remote):
    try:
        confirmed = remote.close()
    except Exception as exc:
        raise RuntimeError(f"Wave standby unconfirmed: {exc}") from exc
    if confirmed:
        print("Both Wave hands confirmed standby.", flush=True)


def run_session(args):
    with ExitStack() as services:
        relay_ready = False
        browser = Browser(args.data_dir, load_episode)
        path = args.episode
        while True:
            browsing = path is None
            if browsing:
                path = browser.choose(args)
                if path is None:
                    return
            try:
                directory, episode, stamps = load_episode(path)
                if not args.visualize:
                    actions = targets(episode, args.arm_only)
            except LOAD_ERRORS as exc:
                if not browsing:
                    raise
                browser.message = f"Cannot load {path.name}: {exc}"
                path = None
                continue
            print(f"Loaded {directory.parent.name}/{directory.name}", flush=True)
            if args.visualize:
                if episode.get("incomplete_reason"):
                    print(f"Incomplete episode: {episode['incomplete_reason']}")
                visualize(directory, episode, stamps, args.speed)
                return
            del episode
            browse = False
            if not args.arm_only and not args.host and not relay_ready:
                # Leave cbreak mode before sudo asks for a password.
                with keyboard() as controls:
                    controls.prepare_wave = True
                    controls.loop = args.loop
                    controls.speed = args.speed
                    controls.stamps = stamps
                    connect = controls.wait_for_start()
                    args.speed, args.loop = controls.speed, controls.loop
                    browse = controls.browse
                if connect:
                    from tools.thor_session import replay_relay
                    services.enter_context(replay_relay())
                    relay_ready = True
                elif not browse:
                    return
            warning = ""
            if not browse:
                try:
                    if not replay(args, actions, stamps):
                        return
                except HomeUnconfirmed as exc:
                    warning = str(exc)
            if not browsing:
                browser = Browser(directory.resolve().parent.parent, load_episode)
                browser.folder = directory.resolve().parent
                browser.selected[browser.folder] = directory.resolve()
                browser.selected[browser.root] = browser.folder
            browser.message = warning
            path = None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "episode",
        nargs="?",
        type=Path,
        help="Episode directory or data.json (omit to browse)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_ROOT,
        help="Recording browser root (default: teleop/utils/data)",
    )
    parser.add_argument(
        "--visualize",
        action="store_true",
        help="Inspect offline in Rerun without motion",
    )
    parser.add_argument(
        "--arm-only", action="store_true", help="Replay the arms without a Wave host"
    )
    parser.add_argument("--host", help="Direct Wave IP for manually routed setups (skip automatic relay)")
    parser.add_argument(
        "--speed", type=float, default=1, help="Playback factor (maximum 1 on hardware)"
    )
    parser.add_argument("--loop", action="store_true",
                        help="Repeat physical replay after each confirmed home return (L toggles)")
    parser.add_argument("--network-interface", help="CycloneDDS network interface")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--motion", action="store_true", default=True,
                      help="Use rt/arm_sdk with the existing motion controller (default)")
    mode.add_argument("--debug", action="store_false", dest="motion",
                      help="Require operator-selected debug mode before low-level replay")
    args = parser.parse_args(argv)
    if args.loop and args.visualize:
        parser.error("--loop applies to physical replay only")
    if (
        not math.isfinite(args.speed)
        or args.speed <= 0
        or (not args.visualize and args.speed > 1)
    ):
        parser.error("Use a positive speed, at most 1 on hardware")
    try:
        run_session(args)
    except KeyboardInterrupt:
        parser.exit(130, "Replay interrupted.\n")
    except (
        OSError,
        ImportError,
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        EOFError,
        AttributeError,
        OverflowError,
    ) as exc:
        parser.exit(1, f"Replay failed: {exc}\n")


if __name__ == "__main__":
    main()
