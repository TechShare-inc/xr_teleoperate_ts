"""Normalize configured Manus skeleton IDs into Sharpa V4's 25-point frame."""

from __future__ import annotations

import numpy as np
from dexim.core.messages import HandState
from scipy.spatial.transform import Rotation

from dexim.sharpa.node.config import SharpaConfig


def _finite_vector(value: object, size: int, name: str) -> np.ndarray:
    try:
        vector = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must contain {size} finite numbers") from exc
    if vector.shape != (size,) or not np.isfinite(vector).all():
        raise ValueError(f"{name} must contain {size} finite numbers")
    return vector


def normalize_hand_state(state: HandState, config: SharpaConfig) -> np.ndarray:
    """Return configured IDs as ``[x,y,z,w,x,y,z]`` without changing ``state``.

    Positions are metres. Orientations and positions become root-relative,
    then change basis by a negative quarter turn about Y, matching the
    official 25-point client's multiplication order.
    """
    if type(state.glove_id) is not int or state.glove_id != config.get_glove_id():
        raise ValueError("HandState glove_id does not match sharpa.glove_id")
    if state.side != config.side:
        raise ValueError("HandState side does not match sharpa.side")

    joints: dict[int, tuple[np.ndarray, Rotation]] = {}
    for joint in state.joints:
        if type(joint.id) is not int:
            raise ValueError("received joint IDs must be integers")
        if joint.id in joints:
            raise ValueError(f"duplicate received joint ID: {joint.id}")
        position = _finite_vector(joint.position, 3, f"joint {joint.id} position")
        quaternion = _finite_vector(joint.rotation, 4, f"joint {joint.id} quaternion")
        maximum = np.max(np.abs(quaternion))
        if maximum == 0:
            raise ValueError(f"joint {joint.id} quaternion has zero norm")
        # Scaling first avoids overflow or underflow in the norm calculation.
        quaternion = quaternion / maximum
        quaternion = quaternion / np.linalg.norm(quaternion)
        orientation = Rotation.from_quat(quaternion[[1, 2, 3, 0]])
        joints[joint.id] = position, orientation

    ids = config.retargeting.joint_ids
    missing = [joint_id for joint_id in ids if joint_id not in joints]
    if missing:
        raise ValueError(f"required joint IDs missing: {missing}")
    root_position, root_orientation = joints[config.retargeting.root_joint_id]
    inverse_root = root_orientation.inv()
    basis = Rotation.from_rotvec([0.0, -np.pi / 2, 0.0])
    result = np.empty((25, 7), dtype=np.float64)
    for index, joint_id in enumerate(ids):
        position, orientation = joints[joint_id]
        with np.errstate(over="ignore", invalid="ignore"):
            result[index, :3] = basis.apply(
                inverse_root.apply(position - root_position)
            )
        quaternion = (basis * (inverse_root * orientation) * basis.inv()).as_quat()
        result[index, 3:] = quaternion[[3, 0, 1, 2]]
    if not np.isfinite(result).all():
        raise ValueError("root-relative positions exceed finite numeric range")
    result[0] = (0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)
    return result
