"""Offline retargeting checks. Set SHARPA_VISION_ASSETS to test the vendor URDF."""

import json
import os

import numpy as np
import pytest

pytest.importorskip("dexim.sharpa")
pytest.importorskip("scipy")

from dexim.sharpa.node.vector_solver import VectorSolver, _MANUS_LANDMARKS


def test_vector_neutral_calibration_aligns_palm_and_scales_fingers():
    solver = VectorSolver.__new__(VectorSolver)
    solver._robot_basis = np.eye(3)
    solver._robot_lengths = np.array([0.09, 0.06, 0.08, 0.08, 0.08, 0.06])
    points = np.zeros((25, 7))
    landmarks = np.zeros((21, 3))
    bases = np.array([1, 5, 9, 13, 17])
    # Human forward is +Z and index lies along +Y from pinky.
    landmarks[bases] = [[0, y, 0.04] for y in (0.04, 0.03, 0.0, -0.01, -0.03)]
    landmarks[bases + 3] = landmarks[bases] + [0, 0, 0.05]
    points[_MANUS_LANDMARKS, :3] = landmarks
    rotation, scales = solver.calibrate(np.repeat(points[None, :, :], 10, axis=0))
    np.testing.assert_allclose(rotation.apply([0, 0, 1]), [1, 0, 0], atol=1e-12)
    np.testing.assert_allclose(scales, [1.5, 1.2, 1.6, 1.6, 1.6, 1.2])


def test_vector_solves_vendor_model_without_hardware(tmp_path):
    pytest.importorskip("pinocchio")
    assets = os.getenv("SHARPA_VISION_ASSETS")
    if not assets:
        pytest.skip("set SHARPA_VISION_ASSETS to the Sharpa Vision Teleop checkout")
    solver = VectorSolver("left", assets)
    pairs = set(zip(solver._source, solver._target))
    # The URDF starts the thumb MC link at the CMC and the PP links at the MCPs.
    assert {(0, 1), (1, 3), (5, 7), (9, 11), (13, 15), (17, 19)} <= pairs
    alignment = tmp_path / "alignment.json"
    alignment.write_text(json.dumps({
        "optimizer_asset_manifest": solver.asset_manifest,
        "vector_scales": [1.0] * 6,
    }))
    limits = {
        name: (min(float(lo) + 0.02, 0.0), float(hi) - 0.02)
        for name, lo, hi in zip(solver.joint_names, solver.lower, solver.upper)
    }
    solver = VectorSolver("left", assets, position_limits=limits, alignment_path=alignment)

    for flexion in (0.0, 0.2, 0.4, 0.6, 0.2):
        q = solver._q_neutral.copy()
        q[solver._q_indices] = flexion * solver.upper + (1 - flexion) * np.maximum(solver.lower, 0)
        solver._set_positions(q)
        landmarks = np.zeros((21, 3))
        landmarks[solver._source] = solver._positions[solver._origin_frames]
        landmarks[solver._target] = solver._positions[solver._task_frames]
        points = np.zeros((25, 7))
        points[_MANUS_LANDMARKS, :3] = landmarks - landmarks[0]
        result = solver.solve(points)
        assert result["solver_success"], result["return_status"]
        assert np.all(result["q"] >= solver.lower) and np.all(result["q"] <= solver.upper)
        assert (np.linalg.norm(result["q"]) > 0.25) == bool(flexion)
