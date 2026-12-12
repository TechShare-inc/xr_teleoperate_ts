"""Transition from a held H2 pose to live IK and glove targets."""

import numpy as np


class TrackingBlend:
    def __init__(self, controller, seconds, frequency):
        self.origin = controller.get_current_dual_arm_q().copy()
        self.torque = controller.tauff_target.copy()
        self.velocity = controller.arm_velocity_limit
        self.duration = seconds
        self.max_dt = 2.0 / frequency
        self.previous = self.origin
        self.last_time = None
        self.elapsed = 0.0
        self.weight = 0.0
        self.caught_up = False

    def step(self, now, q, tau):
        # A stalled XR frame must not consume the entire remaining ramp.
        dt = 0.0 if self.last_time is None else min(now - self.last_time, self.max_dt)
        self.last_time = now
        self.elapsed += dt
        t = min(self.elapsed / self.duration, 1.0)
        self.weight = t * t * (3.0 - 2.0 * t)
        target = self.origin + self.weight * (q - self.origin)
        torque = self.torque + self.weight * (tau - self.torque)
        delta = target - self.previous
        distance = float(np.max(np.abs(delta)))
        limit = self.velocity * dt
        self.caught_up = t == 1.0 and distance <= limit
        if distance > limit:
            target = self.previous + delta * (limit / distance)
        self.previous = target
        return target, torque
