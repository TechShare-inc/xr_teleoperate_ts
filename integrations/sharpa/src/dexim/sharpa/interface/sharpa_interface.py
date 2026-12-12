"""Synchronous RobotInterface with a single SDK owner and bounded requests."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import yaml
from dexim.core.robot_interface import JointCommand, JointState

from dexim.sharpa.interface.backend import MockBackend, NativeBackend
from dexim.sharpa.model import SharpaModel, mock_model


class CommandDiscarded(RuntimeError):
    """A stop superseded an in-flight request; its completion is not an action."""


def load_hardware_profile(path, serial: str, side: str):
    with Path(path).open(encoding="utf-8") as stream:
        profile = yaml.safe_load(stream)
    try:
        return _profile_model(profile, serial, side), profile
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"hardware profile has missing or invalid fields: {exc}"
        ) from exc


def _profile_model(profile, serial: str, side: str):
    if not isinstance(profile, dict):
        raise ValueError("hardware profile must be a mapping")
    if profile.get("serial") != serial or profile.get("side") != side:
        raise ValueError("profile identity must match configured serial and side")
    if not profile.get("firmware"):
        raise ValueError("hardware profile requires a firmware version")
    if profile.get("qualified", True) is not True:
        raise ValueError("hardware profile is marked unqualified")
    arm = profile.get("arm_sequence")
    stop = profile.get("stop_sequence")
    if (
        not isinstance(arm, list)
        or not (
            arm == ["verify_source", "verify_mode", "seed", "enable"]
            or (
                len(arm) == 3
                and set(arm[:2]) == {"source", "mode"}
                and arm[-1] == "enable"
            )
        )
        or not isinstance(stop, list)
        or len(stop) != len(set(stop))
        or "disable" not in stop
        or not set(stop) <= {"disable", "tactile_stop"}
    ):
        raise ValueError("profile must specify qualified arm and stop sequences")
    for key, default in (
        ("seed_wait_s", 0.02),
        ("enable_ack_timeout_s", 0.8),
        ("disable_ack_timeout_s", 0.8),
    ):
        value = profile.get(key, default)
        if type(value) not in (int, float) or not np.isfinite(value) or value <= 0:
            raise ValueError(f"profile {key} must be finite and positive")
    tolerance = profile.get("feedback_limit_tolerance_rad", 0.0)
    if type(tolerance) not in (int, float) or not np.isfinite(tolerance) or tolerance < 0:
        raise ValueError("profile feedback_limit_tolerance_rad must be finite and nonnegative")
    model = SharpaModel(
        side,
        tuple(profile["joint_names"]),
        profile["lower"],
        profile["upper"],
        profile["max_velocity"],
        **{key: profile[key] for key in ("sdk_names", "sdk_aliases") if key in profile},
    )
    if "max_target_offset" in profile or "max_feedback_offset" in profile:
        for key in ("max_target_offset", "max_feedback_offset"):
            value = np.asarray(profile.get(key), dtype=float)
            if (
                value.shape != (22,)
                or not np.all(np.isfinite(value))
                or np.any(value <= 0)
            ):
                raise ValueError(
                    f"profile {key} must contain 22 finite positive offsets"
                )
    return model


@dataclass
class _Request:
    kind: str
    deadline: float
    generation: int = 0
    value: object = None
    done: threading.Event = field(default_factory=threading.Event)
    result: object = None
    error: Exception | None = None
    cancelled: bool = False


class SharpaInterface:
    def __init__(
        self,
        model: SharpaModel,
        *,
        serial: str,
        sdk_root: str | None = None,
        profile: dict | None = None,
        command_timeout_s: float = 0.2,
        feedback_timeout_s: float = 0.2,
        stop_timeout_s: float = 0.2,
        backend_factory: Callable | None = None,
        sdk_session=None,
    ) -> None:
        for value in (command_timeout_s, feedback_timeout_s, stop_timeout_s):
            if type(value) not in (int, float) or not np.isfinite(value) or value <= 0:
                raise ValueError("interface timeouts must be finite positive numbers")
        if not isinstance(serial, str) or not serial:
            raise ValueError("explicit serial required")
        self.model = model
        self.serial = serial
        self._profile = profile
        self._hardware = backend_factory is None
        self._limit_target_offset = self._hardware and "max_target_offset" in (profile or {})
        self._feedback_limit_tolerance_rad = 0.0
        if backend_factory is None:
            if sdk_root is None or profile is None:
                raise ValueError("hardware requires external SDK root and profile")
            qualified = _profile_model(profile, serial, model.side)
            if (
                qualified.names != model.names
                or not np.array_equal(qualified.lower, model.lower)
                or not np.array_equal(qualified.upper, model.upper)
                or not np.array_equal(qualified.max_velocity, model.max_velocity)
                or qualified.sdk_aliases != model.sdk_aliases
                or qualified.sdk_names != model.sdk_names
            ):
                raise ValueError("hardware model must match qualified profile exactly")
            self._feedback_limit_tolerance_rad = profile.get("feedback_limit_tolerance_rad", 0.0)

            def backend_factory():
                if sdk_session is None:
                    return NativeBackend(sdk_root, profile, feedback_timeout_s)
                return NativeBackend(
                    sdk_root, profile, feedback_timeout_s, sdk_session=sdk_session,
                )

        self._factory = backend_factory
        self.command_timeout_s = command_timeout_s
        self.feedback_timeout_s = feedback_timeout_s
        self.stop_timeout_s = stop_timeout_s
        self._condition = threading.Condition()
        self._controls: deque[_Request] = deque()
        self._target: _Request | None = None
        self._backend = None
        self._connected = False
        self._armed = False
        self.stop_acknowledged = False
        self._generation = 0
        self._stop_pending = False
        self._fault: str | None = None
        self._closed = False
        self._sample_token = None
        self._sample_at: float | None = None
        self._state: JointState | None = None
        self._accepted: np.ndarray | None = None
        self._limited_at: float | None = None
        self._target_deadline: float | None = None
        self._timings: dict[str, float] = {}
        self._owner = threading.Thread(target=self._run, daemon=True, name="sharpa-sdk")
        self._owner.start()

    @property
    def generation(self) -> int:
        with self._condition:
            return self._generation

    @property
    def fault(self) -> str | None:
        with self._condition:
            return self._fault

    @property
    def accepted_command(self) -> np.ndarray | None:
        with self._condition:
            return None if self._accepted is None else self._accepted.copy()

    @property
    def timings(self) -> dict[str, float]:
        """Latest measured SDK read/write and target-limiting durations, in seconds."""
        with self._condition:
            return dict(self._timings)

    @property
    def feedback_age_s(self) -> float | None:
        with self._condition:
            if self._sample_at is None:
                return None
            return time.monotonic() - self._sample_at

    def _finish(self, req, result=None, error=None) -> None:
        req.result, req.error = result, error
        req.done.set()

    def _invalidate(self, fault: str | None = None) -> None:
        self._armed = False
        self._generation += 1
        self._accepted = None
        self._limited_at = None
        self._target_deadline = None
        if self._target is not None:
            self._finish(
                self._target, error=RuntimeError(fault or "target superseded by stop")
            )
            self._target = None

    def _latch(self, reason: str) -> None:
        with self._condition:
            self._fault = reason
            self._invalidate(reason)
            if not self._stop_pending and self._connected:
                self._stop_pending = True
                self._controls.appendleft(
                    _Request("disarm", time.monotonic() + self.stop_timeout_s)
                )
            self._condition.notify_all()

    def _call(self, kind, *, value=None, generation=0, deadline=None):
        timeout = (
            self.stop_timeout_s
            if kind in ("disarm", "disconnect", "close")
            else self.command_timeout_s
        )
        req = _Request(
            kind,
            time.monotonic() + timeout if deadline is None else deadline,
            generation,
            value,
        )
        with self._condition:
            if self._closed:
                if kind in ("close", "disconnect"):
                    return None
                raise RuntimeError("interface closed")
            if kind in ("disarm", "disconnect", "close"):
                self._invalidate()
                self._stop_pending = True
                self._controls.appendleft(req)
            elif kind == "write":
                if self._target is not None:
                    self._finish(
                        self._target,
                        error=RuntimeError("newer target replaced request"),
                    )
                self._target = req
            else:
                if kind == "arm":
                    if self._fault or self._stop_pending:
                        raise RuntimeError("fault or pending stop prevents arm")
                    req.value = self._generation
                self._controls.append(req)
            self._condition.notify_all()
        if not req.done.wait(max(0, req.deadline - time.monotonic())):
            with self._condition:
                req.cancelled = True
            self._latch(f"{kind} acknowledgement deadline exceeded")
            raise TimeoutError(f"{kind} acknowledgement deadline exceeded")
        if req.error is not None:
            raise req.error
        return req.result

    def connect(self) -> None:
        self._call("connect")

    def disconnect(self) -> None:
        self._call("disconnect")

    def is_connected(self) -> bool:
        with self._condition:
            return self._connected

    def check_neutral(self) -> None:
        self._call("check_neutral")

    def arm(self, generation: int) -> None:
        if type(generation) is not int:
            raise ValueError("generation must be an integer")
        self._call("arm", generation=generation)

    def disarm(self) -> None:
        self._call("disarm")

    def read(self) -> JointState:
        return self._call("read")

    def write(self, cmd: JointCommand, *, generation=None, deadline=None) -> None:
        if cmd.mode != "position" or cmd.qd is not None or cmd.tau is not None:
            raise ValueError("only position commands without qd/tau are supported")
        q = self.model.validate(cmd.q)
        current = self.generation if generation is None else generation
        if type(current) is not int:
            raise ValueError("generation must be an integer")
        if deadline is not None and not np.isfinite(deadline):
            raise ValueError("deadline must be finite")
        self._call("write", value=q, generation=current, deadline=deadline)

    def time(self) -> float:
        return time.time()

    def estop(self) -> bool:
        try:
            self.disarm()
            return True
        except (RuntimeError, TimeoutError):
            return False

    def close(self) -> None:
        self._call("close")
        self._owner.join(timeout=self.stop_timeout_s)

    def num_joint_configurations(self) -> int:
        return 22

    num_actuated_configurations = num_joint_configurations
    num_full_configurations = num_joint_configurations

    def joint_names(self) -> list[str]:
        return list(self.model.names)

    actuated_joint_names = joint_names
    full_joint_names = joint_names

    def _sample(self) -> JointState:
        started = time.perf_counter()
        sample = self._backend.read()
        with self._condition:
            self._timings["sdk_read"] = time.perf_counter() - started
        q_sdk, token = sample[:2]
        stamp = sample[2] if len(sample) == 3 else time.time()
        now = time.monotonic()
        q = self.model.from_sdk(q_sdk)
        # Before arming, enforce the nominal bounds on the measured seed.
        # While tracking, allow the motor feedback to briefly overshoot a target.
        tolerance = self._feedback_limit_tolerance_rad if self._armed else 0.0
        excess = np.maximum(self.model.lower - q, q - self.model.upper)
        index = int(np.argmax(excess))
        if excess[index] > tolerance:
            raise ValueError(
                f"joint position exceeds configured model limits: feedback for "
                f"{self.model.names[index]} was {q[index]:.4f} rad "
                f"(bounds {self.model.lower[index]:.4f} to {self.model.upper[index]:.4f} rad, "
                f"feedback tolerance {tolerance:.4f} rad), "
                f"{np.degrees(excess[index]):.2f} degrees outside range"
                + ("" if self._armed else " before enabling. Check the resting pose and device profile.")
            )
        if token != self._sample_token or self._state is None:
            self._sample_token, self._sample_at = token, now
            self._state = JointState(q, np.full(22, np.nan), np.full(22, np.nan), stamp)
        if self._sample_at is None or now - self._sample_at > self.feedback_timeout_s:
            raise TimeoutError("feedback sample is stale")
        state = self._state
        return JointState(
            state.q.copy(), state.qd.copy(), state.tau.copy(), state.stamp
        )

    def _stop_backend(self) -> None:
        if self._backend is not None:
            self.stop_acknowledged = False
            acknowledged = self._backend.disarm()
            self.stop_acknowledged = acknowledged is not False

    def _disconnect_backend(self) -> None:
        errors = []
        try:
            self._stop_backend()
        except Exception as exc:
            errors.append(exc)
        try:
            if self._backend is not None:
                self._backend.disconnect()
        except Exception as exc:
            errors.append(exc)
        finally:
            self._backend = None
            with self._condition:
                self._connected = False
                self._state = None
                self._sample_token = self._sample_at = None
                self._stop_pending = False
        if errors:
            raise RuntimeError(f"cleanup failed: {errors}")

    def _handle(self, req: _Request):
        now = time.monotonic()
        if req.kind not in ("disarm", "disconnect", "close") and (
            req.cancelled or now >= req.deadline
        ):
            raise TimeoutError("request expired before SDK call")
        if req.kind == "connect":
            if not self._connected:
                self._backend = self._factory()
                try:
                    self._backend.connect(self.serial, self.model.side, req.deadline)
                    with self._condition:
                        self._connected = True
                    self._sample()
                except Exception:
                    self._disconnect_backend()
                    raise
                with self._condition:
                    self._fault = None
                    self._stop_pending = False
            return
        if req.kind in ("disconnect", "close"):
            try:
                self._disconnect_backend()
            finally:
                if req.kind == "close":
                    with self._condition:
                        self._closed = True
            return
        if req.kind == "disarm":
            try:
                self._stop_backend()
            finally:
                with self._condition:
                    self._stop_pending = False
            return
        if not self._connected:
            raise RuntimeError("interface is disconnected")
        if req.kind == "check_neutral":
            if self._fault or self._stop_pending:
                raise RuntimeError("Wave neutral blocked by fault or pending stop")
            self.model.validate(np.zeros(22))
            self.model.validate(self._sample().q)
            if self._hardware:
                self._backend.check_neutral(self._armed)
            return
        if req.kind == "read":
            return self._sample()
        if req.kind == "arm":
            with self._condition:
                if self._fault or self._stop_pending:
                    raise RuntimeError("fault or pending stop prevents arm")
                if req.value != self._generation:
                    raise CommandDiscarded("queued arm superseded by stop")
                if req.generation <= self._generation:
                    raise ValueError("arm requires a new generation")
            if self._hardware and (
                self._profile.get("serial") != self.serial
                or self._profile.get("side") != self.model.side
            ):
                raise RuntimeError("hardware START requires qualified identity profile")
            seed = self._sample()
            with self._condition:
                if req.cancelled or time.monotonic() >= req.deadline:
                    raise TimeoutError("arm expired while reading feedback")
                if req.value != self._generation or self._stop_pending:
                    raise CommandDiscarded("arm superseded while reading feedback")
                if self._fault:
                    raise RuntimeError("fault prevents arm")
            self.stop_acknowledged = False
            sdk_seed = self._backend.arm()
            armed_q = (
                self.model.validate(self.model.from_sdk(sdk_seed))
                if self._limit_target_offset
                else seed.q.copy()
            )
            with self._condition:
                if req.value != self._generation or self._stop_pending:
                    raise CommandDiscarded("arm completion superseded by stop")
                if req.cancelled or time.monotonic() >= req.deadline:
                    raise TimeoutError("arm completed after deadline")
                self._generation = req.generation
                self._accepted = armed_q
                self._limited_at = time.monotonic()
                self._target_deadline = self._limited_at + self.command_timeout_s
                self._armed = True
            return
        if req.kind == "write":
            self._sample()
            limit_started = time.perf_counter()
            with self._condition:
                if (
                    not self._armed
                    or self._fault
                    or self._stop_pending
                    or req.generation != self._generation
                    or req.cancelled
                    or time.monotonic() >= req.deadline
                ):
                    raise RuntimeError("write is disarmed, stale, or faulted")
                now = time.monotonic()
                step = self.model.max_velocity * max(0, now - self._limited_at)
                q = np.clip(req.value, self._accepted - step, self._accepted + step)
                sdk_q = self.model.to_sdk(q)
                if self._limit_target_offset:
                    sdk_q = self._backend.limit_target(sdk_q)
                    q = self.model.from_sdk(sdk_q)
                self._timings["limit"] = time.perf_counter() - limit_started
            write_started = time.perf_counter()
            self._backend.write(sdk_q)
            with self._condition:
                self._timings["sdk_write"] = time.perf_counter() - write_started
                if time.monotonic() >= req.deadline or req.cancelled:
                    raise TimeoutError("SDK completion discarded after deadline")
                if (
                    req.generation != self._generation
                    or not self._armed
                    or self._stop_pending
                ):
                    raise CommandDiscarded("SDK completion superseded by stop")
                self._accepted = q
                self._limited_at = time.monotonic()
                self._target_deadline = req.deadline
            return
        raise ValueError(f"unknown request {req.kind}")

    def _run(self) -> None:
        while True:
            with self._condition:
                if self._closed:
                    return
                expired = (
                    self._armed
                    and self._target_deadline is not None
                    and time.monotonic() >= self._target_deadline
                )
                if expired:
                    self._latch("target deadline expired")
                if self._controls:
                    req = self._controls.popleft()
                elif self._target is not None:
                    req, self._target = self._target, None
                else:
                    self._condition.wait(timeout=0.01)
                    continue
            try:
                result = self._handle(req)
                if time.monotonic() >= req.deadline:
                    raise TimeoutError(f"{req.kind} completed beyond deadline")
                self._finish(req, result)
            except Exception as exc:
                if isinstance(exc, CommandDiscarded):
                    pass
                elif req.kind == "disarm":
                    with self._condition:
                        self._fault = str(exc)
                        self._invalidate()
                        self._stop_pending = True
                else:
                    self._latch(str(exc))
                self._finish(req, error=exc)


class MockSharpaInterface(SharpaInterface):
    def __init__(self, side="left", *, model=None, backend_factory=None, **kwargs):
        super().__init__(
            model or mock_model(side),
            serial="mock-only",
            backend_factory=backend_factory or MockBackend,
            **kwargs,
        )
