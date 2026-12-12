"""Dataset conventions for the independent Wave host and XR arm controller."""

from integrations.sharpa.src.dexim.sharpa.axes import AXES

H2_ARM_AXES = (
    "shoulder_pitch",
    "shoulder_roll",
    "shoulder_yaw",
    "elbow",
    "wrist_roll",
    "wrist_pitch",
    "wrist_yaw",
)


def wave_metadata(args, *, sides=None):
    names = {"body": []}
    if sides is None:
        sides = {
            side for side, endpoint in (
                ("left", args.wave_endpoint), ("right", args.wave_right_endpoint)
            ) if endpoint
        }
    for side in ("left", "right"):
        names[f"{side}_ee"] = [f"{side}_{axis}" for axis in AXES] if side in sides else []
        names[f"{side}_arm"] = (
            [f"{side}_{axis}_joint" for axis in H2_ARM_AXES] if args.arm == "H2" else []
        )
    return {
        "robot": args.arm,
        "end_effector": args.ee,
        "input_mode": args.input_mode,
        "retargeter": "XR finger flexion" if args.ee == "sharpa" else "Sharpa V4.0",
        "frequency_hz": args.frequency,
        "joint_names": names,
        "qpos_unit": "rad",
        "action_semantics": {
            "arm": "IK target before velocity limiting",
            "ee": "Wave SDK accepted target",
        },
    }
