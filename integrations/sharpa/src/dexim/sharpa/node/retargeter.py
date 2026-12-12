"""Bounded V4 solver worker and explicit result-adoption checks."""

from __future__ import annotations

import hashlib
import importlib
import multiprocessing as mp
import platform
import signal
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

# Process.start() polls all children, including the other hand's worker. Keep
# that cleanup from racing a simultaneous join/close in the peer controller.
_worker_lifecycle = threading.Lock()


def v4_native_libraries(root: Path) -> tuple[Path, Path]:
    """Check the deployed binaries before importing the native optimizer."""
    machine = platform.machine()
    architectures = {62: "x86_64", 183: "aarch64"}
    libraries = (
        root / "include/hand_retargeting_optimizer.so",
        root / "include/hand_kinematic_casadi.so",
    )
    for path in libraries:
        with path.open("rb") as stream:
            header = stream.read(64)
        if len(header) != 64 or header[:6] != b"\x7fELF\x02\x01":
            raise ValueError(f"Expected a 64-bit Linux ELF library: {path}")
        elf_machine = int.from_bytes(header[18:20], "little")
        built_for = architectures.get(elf_machine, f"ELF machine {elf_machine}")
        if built_for != machine:
            raise ValueError(
                f"{path.name} is built for {built_for}, but this host is {machine}. "
                "Use a matching Sharpa V4 retargeting bundle for Python 3.10."
            )
    return libraries


def _usable_solver_status(success: bool, return_status: str) -> bool:
    """V4's fixed iteration budget may return a usable, nonconverged target."""
    return success is True or return_status == "Maximum_Iterations_Exceeded"


def _metadata(backend: Any) -> dict[str, Any]:
    names = tuple(backend.joint_names)
    lower = np.asarray(backend.lower, dtype=np.float64)
    upper = np.asarray(backend.upper, dtype=np.float64)
    if (
        len(names) != 22
        or len(set(names)) != 22
        or any(not isinstance(name, str) or not name for name in names)
    ):
        raise ValueError("optimizer must expose 22 unique joint names")
    if (
        lower.shape != (22,)
        or upper.shape != (22,)
        or not np.isfinite(lower).all()
        or not np.isfinite(upper).all()
        or not np.all(lower < upper)
    ):
        raise ValueError("optimizer limits must be finite ordered 22-vectors")
    return {
        "joint_names": names,
        "lower": lower,
        "upper": upper,
        "asset_manifest": getattr(backend, "asset_manifest", {}),
    }


class _BoundedNlp:
    """Supply actual variable bounds to the vendor's otherwise unbounded call."""

    def __init__(self, function, lower, upper):
        if function.size1_in("x0") != 22:
            raise ValueError("vendor NLP decision vector must contain 22 joints")
        self.function, self.lower, self.upper = function, lower.copy(), upper.copy()

    def __call__(self, **kwargs):
        kwargs["lbx"], kwargs["ubx"] = self.lower, self.upper
        kwargs["x0"] = np.clip(
            np.asarray(kwargs["x0"]).reshape(-1), self.lower, self.upper
        )
        return self.function(**kwargs)

    def stats(self):
        return self.function.stats()


class NativeSolver:
    """Own the low-level solver so its CasADi stats cross the worker boundary."""

    def __init__(
        self, side: str, assets_dir: str | None, *, position_limits=None
    ) -> None:
        if sys.version_info[:2] != (3, 10):
            raise RuntimeError("Sharpa Manus V4 requires the qualified Python 3.10 ABI")
        if assets_dir is None:
            raise ValueError("retargeting.assets_dir must name an external V4 bundle")
        root = Path(assets_dir).resolve()
        include = root / "include"
        required = [
            *v4_native_libraries(root),
            include / "VERSION.json",
            root / "urdf" / f"{side}_sharpa_wave" / f"{side}_sharpa_wave.urdf",
        ]
        for path in required:
            if not path.is_file():
                raise FileNotFoundError(f"Missing V4 asset: {path}")
        # Only the optimizer directory is added; the demo's old SDK is excluded.
        sys.path.insert(0, str(include))
        optimizer = importlib.import_module("hand_retargeting_optimizer")
        if Path(optimizer.__file__).resolve().parent != include:
            raise RuntimeError("optimizer was imported from a different asset bundle")
        self.asset_manifest = {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in required
        }
        version_file = root / "VERSION.json"
        if version_file.is_file():
            self.asset_manifest["VERSION.json"] = hashlib.sha256(
                version_file.read_bytes()
            ).hexdigest()
        model = optimizer.init_hand_model("WAVE")[side]
        self.joint_names = tuple(model.get_joint_names())
        self.lower, self.upper = model.get_joint_limit()
        self._solver_lower, self._solver_upper = self.lower, self.upper
        if position_limits is not None:
            if set(position_limits) != set(self.joint_names):
                raise ValueError("firmware limits must match all optimizer joint names")
            requested = np.asarray(
                [position_limits[n] for n in self.joint_names], dtype=float
            )
            if requested.shape != (22, 2) or not np.all(np.isfinite(requested)):
                raise ValueError("firmware limits must contain 22 finite bound pairs")
            lower = np.maximum(self.lower, requested[:, 0])
            upper = np.minimum(self.upper, requested[:, 1])
            if np.any(lower >= upper):
                raise ValueError("firmware and optimizer limits must overlap")
            margin = np.minimum(np.radians(0.5), (upper - lower) * 0.1)
            self._solver_lower, self._solver_upper = lower + margin, upper - margin
            for name, lo, hi in zip(
                self.joint_names, self._solver_lower, self._solver_upper
            ):
                model.joint_limits[name] = (float(lo), float(hi))
            applied_lower, applied_upper = model.get_joint_limit()
            if not np.array_equal(
                applied_lower, self._solver_lower
            ) or not np.array_equal(applied_upper, self._solver_upper):
                raise RuntimeError("vendor model did not apply firmware solver limits")
            self.lower, self.upper = lower, upper
        _metadata(self)
        self._solver = optimizer.HandRetargetingOptimizer(model, side)
        # Build the vendor's lazy graph during bounded startup, before frames.
        self._solver._initialize_casadi_optimizer()
        if position_limits is not None:
            self._solver.casadi_solver = _BoundedNlp(
                self._solver.casadi_solver, self._solver_lower, self._solver_upper
            )
        self._initial_q = np.clip(np.zeros(22), self._solver_lower, self._solver_upper)

    def solve(self, points: np.ndarray) -> dict[str, Any]:
        q = np.asarray(
            self._solver.optimize_with_casadi(
                initial_q=self._initial_q.copy(), raw_keypoints=points
            ),
            dtype=np.float64,
        )
        stats = self._solver.casadi_solver.stats()
        converged = stats.get("success") is True
        native_success = bool(self._solver.last_success)
        return_status = str(stats.get("return_status", "missing solver status"))
        if (
            native_success
            and _usable_solver_status(converged, return_status)
            and q.shape == (22,)
            and np.isfinite(q).all()
            and np.all(q >= self.lower)
            and np.all(q <= self.upper)
        ):
            self._initial_q = np.clip(
                q,
                getattr(self, "_solver_lower", self.lower),
                getattr(self, "_solver_upper", self.upper),
            )
        return {
            "q": q,
            "solver_success": converged,
            "native_success": native_success,
            "return_status": return_status,
        }


class MockSolver:
    """Synthetic native-free solver; its output does not model a physical hand."""

    def __init__(
        self,
        side: str,
        assets_dir: str | None,
        *,
        joint_names: tuple[str, ...],
        lower: np.ndarray,
        upper: np.ndarray,
    ) -> None:
        self.joint_names, self.lower, self.upper = joint_names, lower, upper
        self.asset_manifest = {"mode": "synthetic mock; no physical qualification"}

    def solve(self, points: np.ndarray) -> dict[str, Any]:
        return {
            "q": np.clip(points[1:23, 0], self.lower, self.upper),
            "solver_success": True,
            "native_success": True,
            "return_status": "synthetic mock",
        }


@dataclass(frozen=True)
class _Frame:
    frame_index: int
    side: str
    glove_id: int
    generation: int
    submitted_at: float
    deadline: float


@dataclass(frozen=True)
class RetargetingResult:
    frame_index: int
    side: str
    glove_id: int
    generation: int
    submitted_at: float
    completed_at: float
    deadline: float
    q: np.ndarray | None
    accepted: bool
    rejection_reason: str | None
    solver_success: bool
    native_success: bool
    return_status: str
    solve_time_s: float
    joint_names: tuple[str, ...]
    bound_violation_rad: float = 0.0


def _worker(connection, backend_factory, side, assets_dir) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        backend = backend_factory(side, assets_dir)
        connection.send(("ready", _metadata(backend)))
        while True:
            frame, points = connection.recv()
            t0 = time.monotonic()
            try:
                candidate = backend.solve(points)
                candidate["solve_time_s"] = time.monotonic() - t0
            except Exception as exc:
                candidate = {"error": repr(exc), "solve_time_s": time.monotonic() - t0}
            connection.send(("result", frame, candidate))
    except (EOFError, BrokenPipeError):
        pass
    except Exception as exc:
        try:
            connection.send(("error", repr(exc)))
        except (EOFError, BrokenPipeError):
            pass
    finally:
        connection.close()


class Retargeter:
    """One in-flight solve and one replaceable pending frame, on a spawned worker.

    Calls belong to the node's control thread. Only ``accepted`` results carry q.
    Reset recreates the process; no old queue or solver warm state survives.
    """

    def __init__(
        self,
        side: str,
        glove_id: int,
        *,
        assets_dir: str | None = None,
        result_timeout_s: float = 0.2,
        backend_factory=NativeSolver,
        startup_timeout_s: float = 10.0,
    ) -> None:
        if side not in ("left", "right") or type(glove_id) is not int:
            raise ValueError(
                "retargeter requires an explicit side and integer glove ID"
            )
        for name, value in (
            ("result_timeout_s", result_timeout_s),
            ("startup_timeout_s", startup_timeout_s),
        ):
            if type(value) not in (int, float) or not np.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        self.side, self.glove_id = side, glove_id
        self.generation = 0
        self.drop_count = 0
        self._last_frame_index = -1
        self._assets_dir = str(Path(assets_dir).resolve()) if assets_dir else None
        self._factory = backend_factory
        self._timeout = result_timeout_s
        self._startup_timeout = startup_timeout_s
        self._pending = None
        self._inflight = None
        self._connection = None
        self._process = None
        self._closed = False
        self._start()

    def _start(self) -> None:
        context = mp.get_context("spawn")
        parent, child = context.Pipe()
        self._connection = parent
        self._process = context.Process(
            target=_worker,
            args=(child, self._factory, self.side, self._assets_dir),
            daemon=True,
        )
        try:
            with _worker_lifecycle:
                self._process.start()
            child.close()
            if not parent.poll(self._startup_timeout):
                raise TimeoutError("optimizer worker startup exceeded deadline")
            message = parent.recv()
            if message[0] != "ready":
                raise RuntimeError(f"optimizer worker startup failed: {message[1]}")
            metadata = message[1]
            # Validate across the process boundary too.
            names = metadata["joint_names"]
            if any(not name.startswith(f"{self.side}_") for name in names):
                raise ValueError("optimizer model joint names do not match side")
            self.joint_names = tuple(names)
            self.lower = np.asarray(metadata["lower"], dtype=np.float64)
            self.upper = np.asarray(metadata["upper"], dtype=np.float64)
            self.asset_manifest = metadata["asset_manifest"]
        except BaseException:
            child.close()
            self.close()
            raise

    def submit(
        self,
        points: np.ndarray,
        *,
        frame_index: int,
        generation: int | None = None,
        side: str | None = None,
        glove_id: int | None = None,
        deadline: float | None = None,
    ) -> None:
        if self._closed:
            raise RuntimeError("retargeter is closed")
        generation = self.generation if generation is None else generation
        side = self.side if side is None else side
        glove_id = self.glove_id if glove_id is None else glove_id
        if (
            type(frame_index) is not int
            or frame_index <= self._last_frame_index
            or type(generation) is not int
            or generation != self.generation
            or side != self.side
            or type(glove_id) is not int
            or glove_id != self.glove_id
        ):
            raise ValueError("frame index, identity or generation does not match")
        points = np.asarray(points, dtype=np.float64)
        if points.shape != (25, 7) or not np.isfinite(points).all():
            raise ValueError("optimizer input must be a finite (25,7) array")
        norms = np.linalg.norm(points[:, 3:], axis=1)
        if not np.isfinite(norms).all() or np.any(norms <= 0):
            raise ValueError("optimizer input requires nonzero finite quaternions")
        now = time.monotonic()
        expiry = now + self._timeout
        if deadline is not None:
            if (
                type(deadline) not in (int, float)
                or not np.isfinite(deadline)
                or deadline <= now
            ):
                raise ValueError("frame deadline must be finite and in the future")
            expiry = min(expiry, deadline)
        frame = _Frame(frame_index, side, glove_id, generation, now, expiry)
        self._last_frame_index = frame_index
        if self._pending is not None:
            self.drop_count += 1
        self._pending = (frame, points.copy())
        self._dispatch()

    def _dispatch(self) -> None:
        if self._inflight is not None or self._pending is None:
            return
        frame, points = self._pending
        self._pending = None
        if time.monotonic() >= frame.deadline:
            self.drop_count += 1
            return
        try:
            self._connection.send((frame, points))
        except (EOFError, BrokenPipeError, OSError) as exc:
            raise RuntimeError("optimizer worker connection failed") from exc
        self._inflight = frame

    def poll(self) -> RetargetingResult | None:
        if self._closed:
            return None
        if not self._connection.poll():
            if not self._process.is_alive():
                raise RuntimeError("optimizer worker exited")
            return None
        try:
            message = self._connection.recv()
        except (EOFError, OSError) as exc:
            raise RuntimeError("optimizer worker exited without a result") from exc
        if message[0] != "result":
            raise RuntimeError(f"optimizer worker failed: {message[1]}")
        _, frame, candidate = message
        expected = self._inflight
        self._inflight = None
        result = self._validate_result(frame, candidate, expected)
        self._dispatch()
        return result

    def _validate_result(self, frame, candidate, expected) -> RetargetingResult:
        now = time.monotonic()
        q = None
        reason = None
        bound_violation = 0.0
        solver_success = candidate.get("solver_success") is True
        native_success = candidate.get("native_success") is True
        return_status = str(candidate.get("return_status", "unavailable"))
        if (
            frame != expected
            or frame.side != self.side
            or frame.glove_id != self.glove_id
            or frame.generation != self.generation
        ):
            reason = "frame identity or generation mismatch"
        elif now >= frame.deadline:
            reason = "result expired"
        elif candidate.get("error"):
            reason = f"solver error: {candidate['error']}"
        elif not native_success:
            reason = "native optimizer reported failure"
        elif not _usable_solver_status(solver_success, return_status):
            reason = "solver did not converge"
        else:
            try:
                q = np.asarray(candidate["q"], dtype=np.float64)
                if q.shape != (22,) or not np.isfinite(q).all():
                    reason = "result must be a finite 22-vector"
                elif np.any(q < self.lower) or np.any(q > self.upper):
                    reason = "result violates model position limits"
                    bound_violation = float(
                        max(np.max(self.lower - q), np.max(q - self.upper))
                    )
            except (KeyError, TypeError, ValueError, OverflowError):
                reason = "result must be a finite 22-vector"
        return RetargetingResult(
            **vars(frame),
            completed_at=now,
            q=q.copy() if reason is None else None,
            accepted=reason is None,
            rejection_reason=reason,
            solver_success=solver_success,
            native_success=native_success,
            return_status=return_status,
            solve_time_s=float(candidate.get("solve_time_s", 0.0)),
            joint_names=self.joint_names,
            bound_violation_rad=bound_violation,
        )

    def reset(self, generation: int | None = None) -> None:
        if self._closed:
            raise RuntimeError("retargeter is closed")
        generation = self.generation + 1 if generation is None else generation
        if type(generation) is not int or generation <= self.generation:
            raise ValueError("reset requires a newer generation")
        self._stop_worker()
        self.generation = generation
        self._last_frame_index = -1
        self._pending = self._inflight = None
        self._start()

    def _stop_worker(self) -> None:
        with _worker_lifecycle:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
            if self._process is not None:
                if self._process.pid is not None:
                    if self._process.is_alive():
                        self._process.terminate()
                    self._process.join(timeout=1.0)
                    if self._process.is_alive():
                        self._process.kill()
                        self._process.join(timeout=1.0)
                    if self._process.is_alive():
                        raise RuntimeError("optimizer worker did not stop")
                self._process.close()
                self._process = None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._pending = self._inflight = None
        self._stop_worker()
