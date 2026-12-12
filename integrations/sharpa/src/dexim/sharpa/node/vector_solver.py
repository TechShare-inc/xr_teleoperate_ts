"""Bounded vector retargeting with Sharpa's published Wave link mappings."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import yaml
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from dexim.sharpa.model.model import AXES


# The Vision Teleop YAML indexes 21 landmarks. Skip the four non-thumb
# metacarpals when translating from our canonical 25-point Manus order.
_MANUS_LANDMARKS = (
    0, 1, 2, 3, 4, 6, 7, 8, 9, 11, 12, 13, 14, 16, 17, 18, 19, 21, 22, 23, 24,
)
_SCALE_LIMITS = (0.5, 2.5)
_BASES = np.array([1, 5, 9, 13, 17])
_FINGERS = ("thumb", "index", "middle", "ring", "pinky")

# Map the origin of each URDF link to the matching anatomical joint. The
# Vision Teleop YAML uses detector-specific offsets for the thumb MC and
# finger PP links. For MANUS, these links start at the CMC and MCP respectively.
_WAVE_LINK_LANDMARKS = {
    "hand_C_MC": 0,
    "thumb_MC": 1,
    "thumb_DP": 3,
    **{f"{finger}_PP": 1 + 4 * i for i, finger in enumerate(_FINGERS) if i},
    **{f"{finger}_DP": 3 + 4 * i for i, finger in enumerate(_FINGERS) if i},
    **{f"{finger}_fingertip": 4 + 4 * i for i, finger in enumerate(_FINGERS)},
}


def _palm_basis(wrist, index, middle, pinky):
    forward = (index + middle + pinky) / 3 - wrist
    lateral = index - pinky
    lengths = np.linalg.norm([forward, lateral], axis=1)
    if np.min(lengths) < 0.005:
        raise ValueError("neutral palm landmarks are too close together")
    forward /= lengths[0]
    lateral -= forward * np.dot(lateral, forward)
    if np.linalg.norm(lateral) < 0.005:
        raise ValueError("neutral palm landmarks are collinear")
    lateral /= np.linalg.norm(lateral)
    return np.column_stack((forward, lateral, np.cross(forward, lateral)))


class VectorSolver:
    """Fit robot link vectors to calibrated Manus landmark vectors in metres."""

    def __init__(self, side, assets_dir, *, position_limits=None, alignment_path=None):
        import pinocchio as pin
        import scipy

        if assets_dir is None:
            raise ValueError("retargeting.assets_dir must point to Sharpa Vision Teleop assets")
        root = Path(assets_dir)
        mapping_path = root / "supplements" / f"sharpa_wave_{side}.yml"
        mapping_bytes = mapping_path.read_bytes()
        mapping = yaml.safe_load(mapping_bytes)["retargeting"]
        urdf_name = mapping["urdf_path"]
        if mapping["type"] != "vector" or Path(urdf_name).name != urdf_name:
            raise ValueError("expected a Sharpa vector mapping with a URDF filename")
        urdf_dir = root / "sharpa-urdf-usd-xml/wave_01" / f"{side}_sharpa_wave"
        urdf_path = urdf_dir / urdf_name
        urdf_bytes = urdf_path.read_bytes()
        self.asset_manifest = {
            "backend": "wave-vector-v2",
            str(mapping_path.relative_to(root)): hashlib.sha256(mapping_bytes).hexdigest(),
            str(urdf_path.relative_to(root)): hashlib.sha256(urdf_bytes).hexdigest(),
            "numpy": np.__version__,
            "pinocchio": pin.__version__,
            "scipy": scipy.__version__,
        }

        origin = mapping["target_origin_link_names"]
        task = mapping["target_task_link_names"]
        prefix = f"{side}_"
        if len(origin) != len(task) or not origin or any(
            not link.startswith(prefix) or link.removeprefix(prefix) not in _WAVE_LINK_LANDMARKS
            for link in origin + task
        ):
            raise ValueError("invalid Wave vector landmark mapping")
        self._source = np.array([_WAVE_LINK_LANDMARKS[link.removeprefix(prefix)] for link in origin])
        self._target = np.array([_WAVE_LINK_LANDMARKS[link.removeprefix(prefix)] for link in task])
        if np.any(self._source == self._target):
            raise ValueError("Wave vector origin and target must be different landmarks")
        self._scales = np.ones(6)
        if alignment_path is not None:
            alignment = json.loads(Path(alignment_path).read_text())
            if alignment.get("optimizer_asset_manifest") != self.asset_manifest:
                raise ValueError("vector calibration does not match the retargeting assets")
            self._scales = np.asarray(alignment.get("vector_scales"), dtype=float)
            if (
                self._scales.shape != (6,)
                or not np.isfinite(self._scales).all()
                or np.any(self._scales < _SCALE_LIMITS[0])
                or np.any(self._scales > _SCALE_LIMITS[1])
            ):
                raise ValueError("invalid calibrated Wave vector scales")

        self._pin = pin
        self._model = pin.buildModelFromXML(urdf_bytes.decode())
        model = self._model
        self._data = model.createData()
        self._q_neutral = pin.neutral(model)
        canonical_names = tuple(f"{side}_{axis}" for axis in AXES)
        self.joint_names = canonical_names
        if position_limits is not None:
            if set(position_limits) != set(canonical_names):
                raise ValueError("firmware limits must match the 22 Wave finger joints")
            self.joint_names = tuple(position_limits)
        if any(not model.existJointName(name) for name in self.joint_names):
            raise ValueError("Wave URDF is missing a canonical finger joint")
        joints = [model.joints[model.getJointId(name)] for name in self.joint_names]
        if any(joint.nq != 1 or joint.nv != 1 for joint in joints):
            raise ValueError("Wave finger joints must each have one position and velocity")
        self._q_indices = np.asarray([joint.idx_q for joint in joints])
        self._v_indices = np.asarray([joint.idx_v for joint in joints])
        self.lower = model.lowerPositionLimit[self._q_indices].copy()
        self.upper = model.upperPositionLimit[self._q_indices].copy()
        if position_limits is not None:
            lower, upper = np.asarray([position_limits[name] for name in self.joint_names]).T
            self.lower = np.maximum(self.lower, lower)
            self.upper = np.minimum(self.upper, upper)
        if not (
            np.isfinite(self.lower).all()
            and np.isfinite(self.upper).all()
            and np.all(self.lower < self.upper)
        ):
            raise ValueError("Wave URDF and firmware must provide overlapping joint limits")
        self._initial_q = np.clip(self._q_neutral[self._q_indices], self.lower, self.upper)
        self._seed_margin = np.minimum(np.radians(0.5), (self.upper - self.lower) * 0.1)

        wrist = f"{side}_hand_C_MC"
        bases = [
            f"{side}_{finger}_{'MC' if finger == 'thumb' else 'PP'}" for finger in _FINGERS
        ]
        tips = [f"{side}_{finger}_fingertip" for finger in _FINGERS]
        links = list(dict.fromkeys(origin + task + [wrist] + bases + tips))
        if any(not model.existFrame(name, pin.BODY) for name in links):
            raise ValueError("Wave URDF is missing a configured retargeting link")
        self._frames = [model.getFrameId(name, pin.BODY) for name in links]
        origin_indices = [links.index(name) for name in origin]
        task_indices = [links.index(name) for name in task]
        self._origin_frames = np.asarray(origin_indices)
        self._task_frames = np.asarray(task_indices)
        self._set_positions(self._q_neutral)
        base_points = self._positions[[links.index(name) for name in bases]]
        tip_points = self._positions[[links.index(name) for name in tips]]
        wrist_point = self._positions[links.index(wrist)]
        self._robot_basis = _palm_basis(wrist_point, *base_points[[1, 2, 4]])
        self._robot_lengths = np.r_[
            np.linalg.norm(base_points[1] - base_points[4]),
            np.linalg.norm(tip_points - base_points, axis=1),
        ]

    def _set_positions(self, q):
        self._pin.framesForwardKinematics(self._model, self._data, q)
        self._positions = np.stack([self._data.oMf[frame].translation for frame in self._frames])

    def _vectors(self):
        return self._positions[self._task_frames] - self._positions[self._origin_frames]

    def calibrate(self, frames):
        points = np.asarray(frames).mean(axis=0)[_MANUS_LANDMARKS, :3]
        human_basis = _palm_basis(*points[[0, 5, 9, 17]])
        human_lengths = np.r_[
            np.linalg.norm(points[5] - points[17]),
            np.linalg.norm(points[_BASES + 3] - points[_BASES], axis=1),
        ]
        if np.any(human_lengths < 0.005):
            raise ValueError("neutral glove has a retargeting vector shorter than 5 mm")
        scales = self._robot_lengths / human_lengths
        if (
            not np.isfinite(scales).all()
            or np.any(scales < _SCALE_LIMITS[0])
            or np.any(scales > _SCALE_LIMITS[1])
        ):
            raise ValueError("neutral glove-to-Wave vector scales are outside 0.5–2.5")
        return Rotation.from_matrix(self._robot_basis @ human_basis.T), scales.tolist()

    def solve(self, points):
        landmarks = points[_MANUS_LANDMARKS, :3]
        fingers = landmarks[1:].reshape(5, 4, 3)
        bases = fingers[:, :1]
        scaled = bases * self._scales[0] + (fingers - bases) * self._scales[1:, None, None]
        landmarks[1:] = scaled.reshape(20, 3)
        targets = landmarks[self._target] - landmarks[self._source]
        seed = self._initial_q
        q = self._q_neutral.copy()
        regularization = 0.003

        def residual(fingers):
            q[self._q_indices] = fingers
            self._set_positions(q)
            return np.r_[(self._vectors() - targets).ravel(), regularization * (fingers - seed)]

        def jacobian(fingers):
            q[self._q_indices] = fingers
            pin, model, data = self._pin, self._model, self._data
            pin.computeJointJacobians(model, data, q)
            pin.updateFramePlacements(model, data)
            derivatives = np.stack([
                pin.getFrameJacobian(model, data, frame, pin.LOCAL_WORLD_ALIGNED)[
                    :3, self._v_indices
                ] for frame in self._frames
            ])
            vectors = derivatives[self._task_frames] - derivatives[self._origin_frames]
            return np.vstack((vectors.reshape(-1, 22), regularization * np.eye(22)))

        initial = np.clip(
            seed, self.lower + self._seed_margin, self.upper - self._seed_margin
        )
        result = least_squares(
            residual,
            initial,
            jac=jacobian,
            bounds=(self.lower, self.upper),
            loss="soft_l1",
            f_scale=0.01,
            max_nfev=24,
            ftol=1e-4,
            gtol=1e-5,
        )
        error = np.linalg.norm(result.fun[: targets.size].reshape(-1, 3), axis=1)
        successful = bool(result.success and np.sqrt(np.mean(error**2)) <= 0.02)
        if successful:
            self._initial_q = result.x
        return {
            "q": result.x,
            "solver_success": successful,
            "native_success": successful,
            "return_status": f"{result.message} Mean vector error: {error.mean():.4f} m",
        }
