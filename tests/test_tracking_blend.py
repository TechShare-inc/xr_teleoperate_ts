from types import SimpleNamespace

import numpy as np
import pytest

from teleop.robot_control.tracking_blend import TrackingBlend


def make_blend(velocity=30):
    controller = SimpleNamespace(
        get_current_dual_arm_q=lambda: np.ones(14),
        tauff_target=np.full(14, 2.0),
        arm_velocity_limit=velocity,
    )
    return TrackingBlend(controller, seconds=1, frequency=8)


def test_blend_starts_at_measured_pose_and_follows_moving_targets():
    ramp = make_blend()
    for t in (0, 0.25, 0.5, 0.75, 1):
        q, tau = ramp.step(100 + t, np.full(14, 2 + t), np.zeros(14))
        w = t * t * (3 - 2 * t)
        np.testing.assert_allclose(q, 1 + w * (1 + t))
        np.testing.assert_allclose(tau, 2 * (1 - w))
        assert ramp.caught_up == (t == 1)


def test_delayed_frame_and_large_pose_change_extend_blend():
    ramp = make_blend(velocity=0.5)
    previous = np.ones(14)
    for now in (0, 5, 5.25, 5.5, 5.75, 6, 6.25, 6.5, 6.75, 7):
        q, _ = ramp.step(now, np.zeros(14), np.zeros(14))
        assert np.max(np.abs(q - previous)) <= 0.125
        if now == 5:
            assert ramp.weight == pytest.approx(0.15625)
        if now == 5.75:
            assert ramp.weight == 1 and not ramp.caught_up
        previous = q
    assert ramp.caught_up
    np.testing.assert_array_equal(q, np.zeros(14))
