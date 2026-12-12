"""Dexim control lifecycle with explicit freshness and accepted-action boundaries."""

from __future__ import annotations

import contextlib
import math
import time
from collections import defaultdict, deque
from collections.abc import Callable

import numpy as np
from dexim.core.collaborators import (
    DataPlanePublisher,
    PipelineProfiler,
    SkeletonReceiver,
)
from dexim.core.messages import (
    CTRL_PUB_ENDPOINT,
    STATUS_ERROR,
    STATUS_PULL_ENDPOINT,
    STATUS_SHUTTING_DOWN,
)
from dexim.core.nodes import PubSubDeviceNode
from dexim.core.robot_interface import JointCommand

from dexim.sharpa.node.alignment import align_points, load_alignment
from dexim.sharpa.node.config import SharpaNodeConfig
from dexim.sharpa.node.normalize import normalize_hand_state


class SharpaControlNode(PubSubDeviceNode):
    """Own the control thread; SDK and optimizer own their respective workers."""

    def __init__(
        self,
        config: SharpaNodeConfig,
        *,
        interface,
        retargeter,
        subscriber,
        hardware_profile: dict | None = None,
        control_endpoint: str = CTRL_PUB_ENDPOINT,
        status_endpoint: str = STATUS_PULL_ENDPOINT,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.config, self.interface, self.retargeter = config, interface, retargeter
        self._alignment = (
            load_alignment(
                config.sharpa.retargeting.neutral_alignment,
                config.sharpa,
                retargeter.asset_manifest,
            )
            if config.sharpa.retargeting.neutral_alignment
            else None
        )
        if tuple(interface.model.names) != tuple(retargeter.joint_names):
            raise ValueError("optimizer and interface canonical joint names differ")
        if config.interface.mode == "hardware":
            if (
                not hardware_profile
                or "mode" in retargeter.asset_manifest
                or not retargeter.asset_manifest
                or hardware_profile.get("optimizer_asset_manifest")
                != retargeter.asset_manifest
            ):
                raise ValueError(
                    "hardware requires matching optimizer asset hashes"
                )
        self._clock, self._wall = monotonic, wall_clock
        self.fault: str | None = None
        self.generation = 0
        self._requested = False
        self._armed = False
        self._closed = False
        self._ready_at: float | None = None
        self._epoch_at = self._clock()
        self._source_floor = self._wall()
        self._source_highwater = -math.inf
        self._input_at: float | None = None
        self._result_due_at: float | None = None
        self._post_arm_floor: float | None = None
        self._frame_index = 0
        self._frame_stamps: dict[int, float] = {}
        self._next_tick = 0.0
        self.replay_target: list[float] | None = None
        self._replaying = False
        self._active = False
        self._paused = False
        self.tracking_weight = None
        self._held_target = None
        self.neutral_phase = None
        self.neutral_reached = False
        self.pause_count = 0
        self.accepted_count = 0
        self.rejected_count = 0
        self.last_rejection = None
        self.input_drop_count = 0
        self.error_count = 0
        self._samples: dict[str, deque] = defaultdict(lambda: deque(maxlen=4096))
        self._profiler = PipelineProfiler()
        self._receiver = SkeletonReceiver(
            subscriber, config.sharpa.side, config.sharpa.get_glove_id()
        )
        self._subscriber = subscriber
        self._selected_count = 0
        self._publisher = None
        super().__init__(
            node_id=config.node_id,
            control_endpoint=control_endpoint,
            status_endpoint=status_endpoint,
        )
        self._publisher = DataPlanePublisher(
            config.node_id, config.data_endpoint, config.bind_data
        )
        # Core's countdown uses wall time; this node gates motion using monotonic time.
        self._countdown_duration = 0.0

    @contextlib.contextmanager
    def _stage(self, name):
        started = time.perf_counter()
        try:
            with self._profiler.stage(name):
                yield
        finally:
            self._samples[name].append(time.perf_counter() - started)

    @property
    def active(self) -> bool:
        """The SDK has accepted at least one target since the latest START."""
        return self._active and not self.fault and not self.interface.fault

    @property
    def paused(self) -> bool:
        return self._paused and self.interface.stop_acknowledged and not self.fault

    def _invalidate(self, *, shutdown: bool = False) -> None:
        self.tracking_weight = None
        self._held_target = None
        self.neutral_phase = None
        self.neutral_reached = False
        self._active = self._paused = False
        self._requested = self._armed = self._teleop_active = False
        self._ready_at = None
        self._input_at = None
        self._result_due_at = None
        self._post_arm_floor = None
        self._frame_stamps.clear()
        self._receiver.drain()
        errors = []
        try:
            self.interface.disarm()
        except Exception as exc:
            errors.append(exc)
        self.generation = (
            max(self.generation, self.interface.generation, self.retargeter.generation)
            + 1
        )
        try:
            if shutdown:
                self.retargeter.close()
        except Exception as exc:
            errors.append(exc)
        if errors:
            raise RuntimeError(f"invalidation failed: {errors}")

    def _latch(self, reason: str) -> None:
        if self.fault:
            self.fault = reason
            self.report_status(STATUS_ERROR, {"fault": self.fault})
            return
        self.fault = reason
        self.error_count += 1
        try:
            self._invalidate()
        except Exception as exc:
            self.fault = f"{reason}; {exc}"
        self.report_status(STATUS_ERROR, {"fault": self.fault})

    def on_standby(self) -> None:
        """Reconnect only to disarmed readiness; fresh data cannot auto-resume."""
        try:
            self._invalidate()
            if self.interface.fault:
                self.interface.disconnect()
            self.interface.connect()
            self.interface.disarm()
            self.interface.read()
            self._paused = True
            self.fault = None
            self._source_highwater = -math.inf
            self._publisher.activate()
        except Exception as exc:
            self._latch(f"standby readiness failed: {exc}")

    def on_start(self) -> None:
        if self.fault or self.interface.fault:
            raise RuntimeError("fault requires explicit STANDBY before START")
        neutral, weight = self.neutral_phase, self.tracking_weight
        self._invalidate()
        self.neutral_phase, self.tracking_weight = neutral, weight
        # Latch the input source for this run. Reset the optimizer only when
        # entering live mode so PAUSE and replay never wait for a worker restart.
        self._replaying = self.replay_target is not None
        if not self._replaying:
            self.retargeter.reset(self.generation)
        self.interface.connect()
        self.interface.read()
        self._requested = self._teleop_active = True
        self._epoch_at = self._clock()
        self._source_floor = self._wall()
        duration = self.config.control.start_countdown_sec
        self._ready_at = self._epoch_at + duration if duration else None
        self._publisher.activate()

    def on_pause(self) -> None:
        try:
            self._invalidate()
            if not self.interface.stop_acknowledged:
                raise RuntimeError("Wave disable was not acknowledged")
            self._paused = True
            self.pause_count += 1
        except Exception as exc:
            self.fault = str(exc)
            self.error_count += 1
            self.report_status(STATUS_ERROR, {"fault": self.fault})

    def on_stop(self) -> None:
        self.on_pause()
        try:
            self.interface.disconnect()
        except Exception as exc:
            self.fault = str(exc)
            self.error_count += 1
            self.report_status(STATUS_ERROR, {"fault": self.fault})

    def on_shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors = []
        try:
            self._invalidate(shutdown=True)
        except Exception as exc:
            errors.append(exc)
        for cleanup in (
            self.interface.close,
            self._receiver.close,
            self._publisher.close,
        ):
            try:
                cleanup()
            except Exception as exc:
                errors.append(exc)
        if errors:
            self.fault = f"shutdown cleanup failed: {errors}"
            self.report_status(STATUS_ERROR, {"fault": self.fault})

    def close(self) -> None:
        self.on_shutdown()
        self._cleanup_zmq()

    def on_start_recording(self) -> None:
        pass

    def on_stop_recording(self) -> None:
        pass

    def _pre_loop_iteration(self) -> None:
        # ManagedNode's wall-clock countdown and auto-start are not used here.
        pass

    def _handle_control_message(self) -> None:
        try:
            super()._handle_control_message()
        except Exception as exc:
            self._latch(f"control request rejected: {exc}")

    def report_status(self, status, info=None) -> None:
        if self.fault:
            if status != STATUS_SHUTTING_DOWN:
                status = STATUS_ERROR
            if info is None:
                info = self.get_status_info().to_flat_dict()
            elif not isinstance(info, dict):
                info = info.to_flat_dict()
            info = {**info, "fault": self.fault}
        super().report_status(status, info)

    def _accept_input(self, state, now: float) -> None:
        stamp = state.timestamp
        if type(stamp) not in (float, int) or not math.isfinite(stamp):
            raise ValueError("input source timestamp must be finite")
        source_age = self._wall() - stamp
        if (
            stamp <= self._source_highwater
            or stamp <= self._source_floor
            or source_age >= self.config.input_timeout_s
            or source_age < -self.config.source_clock_skew_s
        ):
            self.input_drop_count += 1
            return
        # Convert capture age to the monotonic clock used by the control loop.
        input_at = now - max(0.0, source_age)
        input_deadline = input_at + self.config.input_timeout_s
        with self._stage("normalize"):
            points = normalize_hand_state(state, self.config.sharpa)
            if self._alignment is not None:
                points = align_points(points, self._alignment)
        if self._clock() >= input_deadline:
            self.input_drop_count += 1
            return
        self._source_highwater, self._input_at = stamp, input_at
        self._selected_count += 1
        self._samples["source_age"].append(source_age)
        self._frame_index += 1
        self._frame_stamps[self._frame_index] = stamp
        if len(self._frame_stamps) > 64:
            self._frame_stamps.pop(next(iter(self._frame_stamps)))
        self.retargeter.submit(
            points,
            frame_index=self._frame_index,
            generation=self.generation,
            side=state.side,
            glove_id=state.glove_id,
            deadline=input_deadline,
        )
        if self._result_due_at is None:
            self._result_due_at = min(
                input_deadline,
                now + self.config.sharpa.retargeting.result_timeout_s,
            )

    def _run_pipeline(self) -> None:
        if self._closed:
            return
        now = self._clock()
        if now < self._next_tick:
            return
        self._next_tick = now + 1.0 / self.config.control.rate_hz
        try:
            with self._stage("receive"):
                state = None if self._replaying else self._receiver.receive()
            if self.fault:
                return
            if self.interface.is_connected():
                with self._stage("read"):
                    observation = self.interface.read()
                feedback_age = getattr(self.interface, "feedback_age_s", None)
                if feedback_age is not None:
                    self._samples["feedback_age"].append(feedback_age)
                if self.is_publishing:
                    with self._stage("publish"):
                        self._publisher.publish_observation(observation)
            if self.fault or not self._requested:
                return
            if self.interface.fault:
                raise RuntimeError(self.interface.fault)
            if self._ready_at is not None:
                if now >= self._ready_at:
                    self._receiver.drain()
                    self._ready_at = None
                    self._epoch_at, self._source_floor = now, self._wall()
                return
            if self.neutral_phase == "stop":
                deadline = self._clock() + self.config.command_timeout_s
                self._write_target(np.zeros(22), deadline)
                return
            if self._replaying:
                target = self.replay_target
                if target is None:
                    raise RuntimeError("replay target cleared before PAUSE")
                q = self.interface.model.validate(target)
                if not self._armed:
                    self.interface.arm(self.generation)
                    self._armed = True
                self._write_target(q, self._clock() + self.config.command_timeout_s)
                return
            if state is not None:
                self._accept_input(state, self._clock())
            input_at = self._epoch_at if self._input_at is None else self._input_at
            input_age = self._clock() - input_at
            self._samples["input_age"].append(input_age)
            if input_age >= self.config.input_timeout_s:
                raise TimeoutError("input freshness deadline exceeded")
            with self._stage("solve"):
                result = self.retargeter.poll()
            if result is None:
                if self._result_due_at is not None and now >= self._result_due_at:
                    raise TimeoutError("optimizer result deadline exceeded")
                return
            if (
                self._post_arm_floor is not None
                and result.submitted_at <= self._post_arm_floor
            ):
                # An in-flight pre-arm solve may arrive after its deadline.
                # Only a new post-arm input can provide the first target.
                return
            if not result.accepted:
                self.rejected_count += 1
                self.last_rejection = {
                    "reason": result.rejection_reason,
                    "solver_status": result.return_status,
                    "bound_violation_rad": getattr(result, "bound_violation_rad", 0.0),
                }
                if (
                    result.rejection_reason in (
                        "native optimizer reported failure",
                        "solver did not converge",
                        "result violates model position limits",
                    )
                    and result.generation == self.generation
                    and result.side == self.config.sharpa.side
                    and result.glove_id == self.config.sharpa.get_glove_id()
                    and tuple(result.joint_names) == tuple(self.interface.model.names)
                    and self._clock() < result.deadline
                ):
                    # Skip failed numerical solves without writing a target.
                    # A fresh valid solve must arrive within the existing deadline.
                    if self._result_due_at is None:
                        self._result_due_at = min(
                            result.deadline,
                            result.submitted_at
                            + self.config.sharpa.retargeting.result_timeout_s,
                        )
                    if self._clock() >= self._result_due_at:
                        raise TimeoutError("optimizer result deadline exceeded")
                    return
                raise RuntimeError(f"retargeting rejected: {result.rejection_reason}")
            if (
                result.generation != self.generation
                or result.side != self.config.sharpa.side
                or result.glove_id != self.config.sharpa.get_glove_id()
                or tuple(result.joint_names) != tuple(self.interface.model.names)
                or self._clock() >= result.deadline
            ):
                raise RuntimeError("retargeting result is stale or misassociated")
            self._samples["result_age"].append(self._clock() - result.submitted_at)
            self._samples["solve_worker"].append(result.solve_time_s)
            self._result_due_at = None
            if not self._armed:
                if self.neutral_phase == "start":
                    self.interface.check_neutral()
                self.interface.arm(self.generation)
                self._armed = True
                if self._clock() >= min(
                    result.deadline, self._input_at + self.config.input_timeout_s
                ):
                    # Arming can outlast the first candidate. Do not renew
                    # that candidate's deadline or send
                    # it to the SDK. Allow a bounded wait for fresh input.
                    self._receiver.drain()
                    self._epoch_at = self._post_arm_floor = self._clock()
                    self._source_floor = self._wall()
                    self._input_at = self._result_due_at = None
                    return
            deadline = min(
                result.deadline,
                self._input_at + self.config.input_timeout_s,
                self._clock() + self.config.command_timeout_s,
            )
            if self.neutral_phase:
                # Keep source freshness and velocity limits while both hands open.
                self._write_target(np.zeros(22), deadline)
                return
            # Keep live input deadlines and fault handling active while paused.
            weight = self.tracking_weight
            if weight is None or weight == 1.0:
                target = result.q
                self._held_target = None
            else:
                if weight == 0.0 or self._held_target is None:
                    self._held_target = self.interface.accepted_command
                target = self._held_target + weight * (result.q - self._held_target)
            accepted = self._write_target(target, deadline)
            # Wait for the velocity limiter to catch up before allowing recording.
            if weight == 1.0 and np.array_equal(accepted, target):
                self.tracking_weight = None
            self._samples["sdk_ack_age"].append(self._clock() - result.submitted_at)
            source_stamp = self._frame_stamps.pop(result.frame_index, None)
            if source_stamp is not None:
                self._samples["source_to_sdk_ack"].append(self._wall() - source_stamp)
        except Exception as exc:
            self._latch(str(exc))

    def _write_target(self, q, deadline):
        generation = self.generation
        with self._stage("write"):
            self.interface.write(
                JointCommand(q=q, stamp=self._wall()),
                generation=generation,
                deadline=deadline,
            )
        if not self._requested or generation != self.generation:
            return
        if self._clock() >= deadline:
            raise TimeoutError("SDK acknowledgement expired before publication")
        accepted = self.interface.accepted_command
        if accepted is None:
            raise RuntimeError("SDK acknowledgement did not expose accepted target")
        timings = getattr(self.interface, "timings", {})
        for name in ("limit", "sdk_write", "sdk_read"):
            if name in timings:
                self._samples[name].append(timings[name])
        if self.is_publishing:
            with self._stage("publish"):
                self._publisher.publish_action(accepted)
        self.accepted_count += 1
        if self.neutral_phase:
            self.neutral_reached = not np.any(accepted)
        else:
            self._active = True
        return accepted

    def _poll_once(self, timeout_ms: int) -> None:
        # The core's fixed 5 ms control poll otherwise rounds a 120 Hz pipeline
        # onto slower ticks. Keep control handling responsive to the next tick.
        remaining_ms = max(0, int((self._next_tick - self._clock()) * 1000))
        super()._poll_once(min(timeout_ms, remaining_ms))

    def status_snapshot(self) -> dict:
        summaries = {}
        for name, values in self._samples.items():
            if values:
                array = np.asarray(values)
                summaries[name] = {
                    "count": len(array),
                    "p50_s": float(np.percentile(array, 50)),
                    "p95_s": float(np.percentile(array, 95)),
                    "max_s": float(np.max(array)),
                }
        subscriber_metrics = (
            self._subscriber.get_metrics()
            if hasattr(self._subscriber, "get_metrics")
            else {}
        )
        return {
            "node_id": self.node_id,
            "mode": self.config.interface.mode,
            "fault": self.fault or self.interface.fault,
            "generation": self.generation,
            "requested": self._requested,
            "armed": self._armed,
            "connected": self.interface.is_connected(),
            "accepted_count": self.accepted_count,
            "rejected_count": self.rejected_count,
            "last_rejection": self.last_rejection,
            "input_drop_count": self.input_drop_count,
            "selected_input_frames": self._selected_count,
            "received_multipart_messages": subscriber_metrics.get("receive_count"),
            "optimizer_drop_count": self.retargeter.drop_count,
            "feedback_age_s": getattr(self.interface, "feedback_age_s", None),
            "metrics": summaries,
        }

    def get_status_info(self):
        info = super().get_status_info()
        info.teleop_active = self._requested and not self.fault
        info.countdown_active = self._ready_at is not None
        if self._ready_at is not None:
            info.countdown_remaining = max(0, self._ready_at - self._clock())
        info.interface_mode = self.config.interface.mode
        info.side = self.config.sharpa.side
        info.robot_variant = "Sharpa WAVE"
        info.dof_count = 22
        info.hardware_connected = self.interface.is_connected()
        info.error_count = self.error_count
        if self._input_at is not None:
            info.data_age_sec = self._clock() - self._input_at
        info.pipeline_stages = {
            name: seconds * 1000
            for name, seconds in self._profiler._stage_durations_max.items()
        }
        return info
