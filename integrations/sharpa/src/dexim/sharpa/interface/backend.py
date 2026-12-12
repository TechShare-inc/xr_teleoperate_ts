"""Owner-thread SDK adapter and an equivalent synthetic backend."""

from __future__ import annotations

import importlib
import sys
import threading
import time
from pathlib import Path

import numpy as np

from dexim.sharpa.model import SharpaModel

_SDK_LEASE = threading.Lock()


class NativeSdkSession:
    """Share one SDK manager across explicitly named hands."""

    def __init__(self, sdk_root, serials):
        self.sdk_root = Path(sdk_root).resolve()
        self.serials = frozenset(serials)
        self.manager_lock = threading.Lock()
        self._active = set()
        self._open = False

    def __enter__(self):
        if not _SDK_LEASE.acquire(blocking=False):
            raise RuntimeError("another interface already owns the process SDK manager")
        self._open = True
        return self

    def __exit__(self, *_):
        with self.manager_lock:
            self._open = False
            if not self._active:
                _SDK_LEASE.release()

    def acquire(self, serial):
        with self.manager_lock:
            if not self._open or serial not in self.serials or serial in self._active:
                raise RuntimeError(f"Wave SDK session cannot acquire {serial}")
            self._active.add(serial)

    def release(self, serial):
        with self.manager_lock:
            self._active.remove(serial)
            if not self._open and not self._active:
                _SDK_LEASE.release()


def load_sdk(sdk_root: str):
    root = Path(sdk_root).resolve()
    if not (root / "VERSION").is_file():
        raise ValueError("SDK root must contain the external SDK VERSION file")
    contents = (root / "VERSION").read_text().strip()
    versions = [
        line.partition("=")[2].strip()
        for line in contents.splitlines()
        if line.partition("=")[0].strip() == "VERSION"
    ]
    version = versions[0] if len(versions) == 1 else contents
    if version != "5.1.0":
        raise ValueError("only qualified SDK version 5.1.0 is supported")
    python_dir = root / "python"
    existing = sys.modules.get("sharpa")
    if existing is not None and not Path(existing.__file__).resolve().is_relative_to(
        root
    ):
        raise ValueError("a different sharpa SDK is already imported")
    sys.path.insert(0, str(python_dir))
    try:
        sdk = importlib.import_module("sharpa")
    finally:
        sys.path.remove(str(python_dir))
    if not Path(sdk.__file__).resolve().is_relative_to(root):
        raise ValueError("imported SDK is outside configured SDK root")
    return sdk


def check_error(error) -> None:
    if not hasattr(error, "code") or int(error.code) != 0:
        raise RuntimeError(f"SDK operation failed: {getattr(error, 'message', error)}")


class NativeBackend:
    def __init__(
        self,
        sdk_root: str,
        profile: dict,
        feedback_timeout_s: float = 0.2,
        *,
        sdk_session: NativeSdkSession | None = None,
    ) -> None:
        if sdk_session and Path(sdk_root).resolve() != sdk_session.sdk_root:
            raise ValueError(
                "all hands in a Wave SDK session must use the same SDK root"
            )
        self._sdk_session = sdk_session
        self._manager_lock = (
            sdk_session.manager_lock if sdk_session else threading.Lock()
        )
        with self._manager_lock:
            self.sdk = load_sdk(sdk_root)
        self.profile = profile
        self.manager = None
        self.hand = None
        self.serial = None
        self.feedback_timeout_s = feedback_timeout_s
        self._leased_serial = None
        self._arm_origin = None
        self._offset_limits = {}
        if "max_target_offset" in profile or "max_feedback_offset" in profile:
            model = SharpaModel(
                profile["side"],
                tuple(profile["joint_names"]),
                profile["lower"],
                profile["upper"],
                profile["max_velocity"],
                **{k: profile[k] for k in ("sdk_names", "sdk_aliases") if k in profile},
            )
            for key in ("max_target_offset", "max_feedback_offset"):
                values = np.asarray(profile[key], dtype=float)
                if (
                    values.shape != (22,)
                    or not np.all(np.isfinite(values))
                    or np.any(values <= 0)
                ):
                    raise ValueError(f"{key} must contain 22 finite positive offsets")
                self._offset_limits[key] = model.to_sdk(values)

    def connect(self, serial: str, side: str, deadline: float) -> None:
        if self._sdk_session:
            self._sdk_session.acquire(serial)
        elif not _SDK_LEASE.acquire(blocking=False):
            raise RuntimeError("another interface already owns the process SDK manager")
        self._leased_serial = serial
        with self._manager_lock:
            self.manager = self.sdk.SharpaWaveManager.get_instance()
        while True:
            with self._manager_lock:
                devices = list(self.manager.get_all_devices())
            matches = [info for info in devices if info.sn == serial]
            if len(matches) > 1:
                raise RuntimeError("ambiguous serial in device discovery")
            if matches:
                info = matches[0]
                expected_side = getattr(self.sdk.HandSide, side.upper())
                if info.hand_side != expected_side:
                    raise RuntimeError(
                        "discovered hand side differs from configuration"
                    )
                firmware = self.profile.get("firmware")
                if firmware and info.firmware_version != firmware:
                    raise RuntimeError("hand firmware differs from qualified profile")
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("configured hand not discovered before deadline")
            time.sleep(min(0.01, max(0, deadline - time.monotonic())))
        with self._manager_lock:
            if time.monotonic() >= deadline:
                raise TimeoutError("Wave SDK connect deadline expired")
            self.serial = serial
            self.hand = self.manager.connect(serial)
        connected = self.hand.get_device_info()
        if connected.sn != serial or connected.hand_side != expected_side:
            raise RuntimeError("connected identity differs from discovered hand")

    def check_neutral(self, armed):
        faults = self.hand.get_fault_code()
        if any(code != self.sdk.FaultCode.NORMAL for code in faults):
            raise RuntimeError(f"Wave neutral blocked by SDK faults: {faults}")
        if not self.hand.is_hand_ready() or self._enabled() != armed:
            raise RuntimeError("Wave is not ready for neutral positioning")

    def arm(self) -> np.ndarray:
        seeded = False
        try:
            if self._enabled():
                raise RuntimeError("arming requires motors initially disabled")
            for step in self.profile["arm_sequence"]:
                if step == "source":
                    check_error(
                        self.hand.set_control_source(self.sdk.ControlSource.SDK)
                    )
                elif step == "mode":
                    check_error(
                        self.hand.set_control_mode(self.sdk.ControlMode.POSITION)
                    )
                elif step in ("verify_source", "verify_mode"):
                    getter, expected = (
                        (self.hand.get_control_source, self.sdk.ControlSource.SDK)
                        if step == "verify_source"
                        else (self.hand.get_control_mode, self.sdk.ControlMode.POSITION)
                    )
                    error, value = getter()
                    check_error(error)
                    if value != expected:
                        raise RuntimeError(f"arming precondition failed: {step}")
                elif step == "seed":
                    self._seed_pose()
                    seeded = True
                elif step == "enable":
                    if not seeded:
                        self._seed_pose()
                    check_error(self.hand.set_enable_state(True))
                    self._wait_enabled(True, "enable_ack_timeout_s")
                    continue
                else:
                    raise ValueError(f"unsupported arm step: {step}")
                if self._enabled():
                    raise RuntimeError("arming step unexpectedly enabled motors")
        except Exception:
            self.disarm()
            raise
        return self._arm_origin.copy()

    def _enabled(self):
        error, value = self.hand.get_enable_state()
        check_error(error)
        return bool(value)

    def _wait_enabled(self, expected, timeout_key):
        deadline = time.monotonic() + self.profile.get(timeout_key, 0.8)
        while self._enabled() != expected:
            if time.monotonic() >= deadline:
                raise TimeoutError("motor enable readback did not match request")
            time.sleep(0.02)

    def _seed_pose(self):
        if self._enabled():
            raise RuntimeError("pose seeding requires disabled motors")
        q, _, _ = self.read()
        if q.shape != (22,) or not np.all(np.isfinite(q)):
            raise ValueError("measured seed must contain 22 finite positions")
        check_error(self.hand.set_joint_position(q.tolist(), False))
        time.sleep(self.profile.get("seed_wait_s", 0.02))
        if self._enabled():
            raise RuntimeError("pose seeding unexpectedly enabled motors")
        self._arm_origin = q.copy()

    def disarm(self) -> None:
        errors = []
        if self.hand is not None:
            for step in self.profile["stop_sequence"]:
                try:
                    if step == "disable":
                        check_error(self.hand.set_enable_state(False))
                        self._wait_enabled(False, "disable_ack_timeout_s")
                    elif step == "tactile_stop" and self.hand.stop() is not True:
                        raise RuntimeError("SDK tactile stop failed")
                except Exception as exc:
                    errors.append(exc)
        if errors:
            raise RuntimeError(f"SDK stop sequence failed: {errors}")
        self._arm_origin = None
        return self.hand is not None

    def read(self):
        sample = self.hand.get_states()
        stamp = sample.host_recv_time_us / 1_000_000
        age = time.time() - stamp
        if stamp <= 0 or age < -0.001 or age > self.feedback_timeout_s:
            raise TimeoutError("SDK state packet host receive timestamp is stale")
        error, q = self.hand.get_joint_position_rad()
        check_error(error)
        # Sequence identifies a received sample; getter completion is not new feedback.
        q = np.asarray(q, dtype=float)
        self._check_offset(q, "max_feedback_offset")
        return (
            q,
            (sample.sequence, sample.host_recv_time_us),
            stamp,
        )

    def write(self, q) -> None:
        self._check_offset(q, "max_target_offset")
        check_error(self.hand.set_joint_position(q.tolist(), False))

    def limit_target(self, q):
        bounds = self._offset_bounds("max_target_offset")
        return q if bounds is None else np.clip(q, *bounds)

    def _offset_bounds(self, key):
        if key not in self._offset_limits:
            return None
        if self._arm_origin is None:
            if key == "max_target_offset":
                raise RuntimeError("target envelope requires an armed pose seed")
            return None
        offset = self._offset_limits[key]
        return self._arm_origin - offset, self._arm_origin + offset

    def _check_offset(self, q, key):
        bounds = self._offset_bounds(key)
        if bounds is None:
            return
        lower, upper = bounds
        if (
            np.shape(q) != (22,)
            or not np.all(np.isfinite(q))
            or np.any(q < lower)
            or np.any(q > upper)
        ):
            raise RuntimeError(f"profile {key} envelope exceeded")

    def disconnect(self) -> None:
        try:
            if self.manager is not None and self.serial is not None:
                with self._manager_lock:
                    self.manager.disconnect(self.serial)
        finally:
            self.hand = None
            self._arm_origin = None
            self.serial = None
            self.manager = None
            if self._leased_serial is not None:
                if self._sdk_session:
                    self._sdk_session.release(self._leased_serial)
                else:
                    _SDK_LEASE.release()
                self._leased_serial = None


class MockBackend:
    def __init__(self) -> None:
        self.q = np.zeros(22)
        self.sequence = 0
        self.connected = False
        self.armed = False

    def connect(self, serial, side, deadline) -> None:
        self.connected = True

    def arm(self) -> None:
        self.armed = True

    def disarm(self) -> None:
        self.armed = False

    def read(self):
        if not self.connected:
            raise RuntimeError("mock disconnected")
        self.sequence += 1
        return self.q.copy(), self.sequence

    def write(self, q) -> None:
        if not self.armed:
            raise RuntimeError("mock is disarmed")
        self.q = np.array(q, copy=True)

    def disconnect(self) -> None:
        self.armed = False
        self.connected = False
