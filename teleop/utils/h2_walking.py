"""Opt-in H2 walking. The operator selects the gait on the robot."""
import math
import time


ZERO = (0.0, 0.0, 0.0)
LEASE = 0.15
DEADZONE = 0.15


def take_event(signal, previous):
    """Bound event age by the previous poll. TeleVuer otherwise latches readiness."""
    now = time.monotonic()
    with signal.get_lock():
        fresh = signal.value
        signal.value = False
    return now, previous if fresh else None


def axis(value):
    if not math.isfinite(value) or abs(value) > 1:
        raise ValueError("Invalid XR joystick input")
    return math.copysign(max(0, abs(value) - DEADZONE) / (1 - DEADZONE), -value)


class Walking:
    def __init__(self, client, remote, speed, turn):
        self.client = client
        self.remote = remote
        self.speed = speed
        self.turn = turn
        self.fsm = None
        self.checked = self.last_event = -math.inf
        self.ready = False
        self.velocity = ZERO
        self.command_time = None
        self.pending = False
        self.check_mode()

    @classmethod
    def connect(cls, args):
        from unitree_sdk2py.h2.loco.h2_loco_client import LocoClient

        client = LocoClient()
        client.SetTimeout(0.08)
        client.Init()
        return cls(client, args.r3, args.walk_speed, args.turn_speed)

    def check_mode(self):
        now = time.monotonic()
        if now - self.checked < 0.2:
            return
        status, fsm = self.client.GetFsmId()
        if status != 0 or type(fsm) is not int or fsm not in (4, 703) or self.fsm not in (None, fsm):
            self.stop()
            raise RuntimeError(f"H2 FSM changed or unavailable (FSM {fsm}, status {status}). Check WBC.")
        self.fsm, self.checked = fsm, now

    def send(self, velocity):
        # Mark even a timed-out request as potentially accepted until zero succeeds.
        self.pending = True
        stamp = time.time()
        result = self.client.SetVelocity(*velocity, LEASE)
        if result != 0:
            raise RuntimeError(f"H2 velocity request failed (status {result})")
        self.velocity, self.command_time = velocity, stamp
        self.pending = velocity != ZERO

    def stop(self):
        self.ready = False
        if self.pending:
            self.send(ZERO)

    def update(self, data, stamp):
        if self.remote:
            return
        now = time.monotonic()
        elapsed = now - self.last_event
        if elapsed >= LEASE:
            self.stop()
        if stamp is None:
            return
        if not 0 <= now - stamp < LEASE:
            self.stop()
            return
        self.last_event = now
        if data.left_ctrl_thumbstick and data.right_ctrl_thumbstick:
            self.stop()
            self.client.Damp()
            raise RuntimeError("H2 damping requested. Ending XR control.")
        x, y = map(axis, data.left_ctrl_thumbstickValue)
        yaw = axis(data.right_ctrl_thumbstickValue[0])
        if not data.right_ctrl_bButton:
            self.stop()
            self.ready = x == y == yaw == 0
            return
        if not self.ready:
            return
        scale = self.speed / max(1.0, math.hypot(x, y))
        target = (y * scale, x * scale, yaw * self.turn)
        if target == ZERO:
            if self.pending:
                self.send(ZERO)
            return
        # Limit planar acceleration to 0.4 m/s² and yaw to 0.8 rad/s².
        dt = min(elapsed, 0.05)
        vx, vy, omega = self.velocity
        dx, dy, dw = target[0] - vx, target[1] - vy, target[2] - omega
        fraction = min(1.0, 0.4 * dt / max(math.hypot(dx, dy), 1e-9))
        self.send((vx + dx * fraction, vy + dy * fraction, omega + max(-0.8 * dt, min(dw, 0.8 * dt))))

    def status(self):
        if self.remote:
            return f"H2 FSM {self.fsm} | R3 operator controls walking. XR cannot stop R3."
        state = "walking requested" if self.pending else "ready" if self.ready else "release B and center sticks"
        vx, vy, yaw = self.velocity
        return (f"H2 FSM {self.fsm} | {state} | forward {vx:+.2f}, left {vy:+.2f} m/s, "
                f"yaw {yaw:+.2f} rad/s | hold right B to walk")

    def record(self, states, actions, arm, odometry):
        states["body"] = {"qpos": arm.get_current_motor_q().tolist(), "fsm": self.fsm}
        if odometry is not None:
            states["body"]["odometry"] = odometry.latest()
        actions["body"] = {} if self.remote else {
            "velocity": list(self.velocity), "timestamp": self.command_time,
        }


class Odometry:
    """Optional SportModeState subscription on an operator-verified DDS topic."""
    def __init__(self, topic):
        from unitree_sdk2py.core.channel import ChannelSubscriber
        from unitree_sdk2py.idl.unitree_go.msg.dds_ import SportModeState_

        self.sample = None
        self.reader = ChannelSubscriber(topic, SportModeState_)
        self.reader.Init(self.receive, 1)

    def receive(self, msg):
        self.sample = (time.monotonic(), dict(timestamp=time.time(), position=list(msg.position),
                                             velocity=list(msg.velocity), rpy=list(msg.imu_state.rpy)))

    def latest(self):
        sample = self.sample
        if sample and time.monotonic() - sample[0] < 0.25:
            return sample[1]
        return None
