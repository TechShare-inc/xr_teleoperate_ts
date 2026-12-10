"""Persisted neutral coordinate alignment, independent of glove calibration."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation


def neutral_direction(frames):
    frames = np.asarray(frames, dtype=float)
    if frames.ndim != 3 or frames.shape[1:] != (25, 7) or len(frames) < 10:
        raise ValueError("neutral alignment requires at least 10 complete frames")
    if not np.all(np.isfinite(frames)):
        raise ValueError("neutral frames must be finite")
    directions = frames[:, [7, 12, 17], :3] - frames[:, [6, 11, 16], :3]
    lengths = np.linalg.norm(directions, axis=2)
    if np.any(lengths < 0.005):
        raise ValueError("neutral proximal segments are too short")
    directions /= lengths[:, :, None]
    for start in (6, 11, 16):
        bones = np.diff(frames[:, start : start + 4, :3], axis=1)
        norms = np.linalg.norm(bones, axis=2)
        if np.any(norms < 0.005):
            raise ValueError("neutral finger segments are too short")
        unit = bones / norms[:, :, None]
        cosines = np.sum(unit[:, :-1] * unit[:, 1:], axis=2)
        if np.any(cosines < np.cos(np.radians(15))):
            raise ValueError("neutral fingers must be straight")
    forward = directions.mean(axis=(0, 1))
    if np.linalg.norm(forward) < 0.9:
        raise ValueError("neutral fingers must point in a common direction")
    if np.max(np.linalg.norm(directions - directions.mean(axis=0), axis=2)) > 0.1:
        raise ValueError("hold the neutral hand still during capture")
    return forward / np.linalg.norm(forward)


def neutral_rotation(frames):
    forward = neutral_direction(frames)
    target = np.array([0.0, 0.0, 1.0])
    axis = np.cross(forward, target)
    sine = np.linalg.norm(axis)
    angle = np.arctan2(sine, np.dot(forward, target))
    if angle > np.radians(45):
        raise ValueError("neutral alignment exceeds 45 degrees; check mapping/pose")
    return (
        Rotation.identity()
        if sine < 1e-10
        else Rotation.from_rotvec(axis / sine * angle)
    )


def load_alignment(path, config, asset_manifest):
    data = json.loads(Path(path).read_text())
    if (
        data.get("schema_version") != 1
        or data.get("side") != config.side
        or data.get("glove_id") != config.get_glove_id()
        or data.get("joint_ids") != config.retargeting.joint_ids
        or data.get("optimizer_asset_manifest") != asset_manifest
    ):
        raise ValueError("neutral alignment identity, mapping or assets do not match")
    q = np.asarray(data.get("rotation_wxyz"), dtype=float)
    if (
        q.shape != (4,)
        or not np.all(np.isfinite(q))
        or abs(np.linalg.norm(q) - 1) > 1e-6
    ):
        raise ValueError("alignment quaternion must be finite and unit length")
    rotation = Rotation.from_quat(q[[1, 2, 3, 0]])
    if config.retargeting.backend == "v4" and rotation.magnitude() > np.radians(45):
        raise ValueError("alignment rotation exceeds 45 degrees")
    return rotation


def align_points(points, rotation):
    result = points.copy()
    result[:, :3] = rotation.apply(result[:, :3])
    orientations = Rotation.from_quat(result[:, [4, 5, 6, 3]])
    q = (rotation * orientations * rotation.inv()).as_quat()
    result[:, 3:] = q[:, [3, 0, 1, 2]]
    result[0] = (0, 0, 0, 1, 0, 0, 0)
    return result
