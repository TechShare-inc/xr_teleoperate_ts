"""Isolated Manus producer with callback freshness and anatomical validation."""

from __future__ import annotations

import hashlib
import json
import math
import os
import resource
import signal
import threading
import time
from functools import partial
from pathlib import Path

import zmq
from dexim.core.messages import HandState, SkeletonJoint, pack_data_message

from dexim.sharpa.teleop.manus_sdk32 import SDK_FAMILY, require_alignment_sdk


class _GloveStream:
    def __init__(self, baseline_path, output, topic):
        self.baseline = json.loads(Path(baseline_path).read_text())
        glove = self.baseline["glove_id"]
        self.id = int(glove, 16) if isinstance(glove, str) else glove
        self.side = self.baseline.get("side", "left")
        # Neutral capture uses a temporary baseline with the final output path.
        neutral = Path(self.baseline.get("neutral_alignment", baseline_path))
        self.calibration_path = neutral.with_name(f"{self.side}-manus.cal")
        self.output = Path(output)
        self.topic = topic
        fields = ("nodeId", "parentId", "chainType", "fingerJointType", "side")
        self.expected = [
            tuple(node[field] for field in fields)
            for node in self.baseline.get("node_info", [])
        ]
        self.expected_ids = (
            {node[0] for node in self.expected}
            if self.expected
            else set(self.baseline["joint_ids"])
        )
        self.fields = fields
        self.last_pose = None
        self.report = {
            "scope": "live Manus SDK in separate process; no Sharpa access",
            "glove_id": hex(self.id),
            "published_count": 0,
            "stale_callback_drops": 0,
            "samples": [],
            "raw_callback_count": 0,
        }

    def verify_calibration(self, calibration, remote_ip):
        self.report["manus_sdk"] = SDK_FAMILY
        self.report["mode"] = "integrated" if remote_ip is None else "remote"
        if remote_ip is not None:
            self.report["manus_core_ip"] = remote_ip
        checksum = hashlib.sha256(calibration).hexdigest()
        self.report["glove_calibration_sha256"] = checksum
        expected_checksum = self.baseline.get("manus_calibration_sha256")
        if expected_checksum and checksum != expected_checksum:
            raise RuntimeError(
                f"{self.side} glove calibration changed; recapture neutral alignment"
            )

    def handle_frame(self, frame, node_info, publisher, enabled, *, shared):
        stamp, arrival, nodes = frame
        self.report["raw_callback_count"] += 1
        if time.monotonic() - arrival > 0.15:
            self.report["stale_callback_drops"] += 1
            return
        if "node_info" not in self.report:
            observed = node_info(self.id)
            if (self.expected and observed != self.expected) or {
                node[0] for node in observed
            } != self.expected_ids:
                raise RuntimeError(f"{self.side} glove anatomical metadata changed")
            self.report["anatomical_metadata_verified"] = True
            self.report["node_info"] = [
                dict(zip(self.fields, node)) for node in observed
            ]
        joints = [
            SkeletonJoint(
                id=node.id,
                position=(
                    node.transform.position.x,
                    node.transform.position.y,
                    node.transform.position.z,
                ),
                rotation=(
                    node.transform.rotation.w,
                    node.transform.rotation.x,
                    node.transform.rotation.y,
                    node.transform.rotation.z,
                ),
                scale=(1.0, 1.0, 1.0),
            )
            for node in nodes
        ]
        if len(joints) != 25 or {joint.id for joint in joints} != self.expected_ids:
            raise RuntimeError(f"{self.side} glove joint IDs changed")
        if any(
            not all(math.isfinite(v) for v in joint.position + joint.rotation)
            or sum(v * v for v in joint.rotation) == 0
            for joint in joints
        ):
            raise RuntimeError(f"invalid {self.side} glove pose")
        if shared:
            # The SDK can include cached data for a second glove in a callback.
            pose = tuple(
                sorted((joint.id, joint.position, joint.rotation) for joint in joints)
            )
            if pose == self.last_pose:
                return
            self.last_pose = pose
        if enabled:
            state = HandState(self.id, self.side, stamp, joints).to_dict()
            publisher.send_multipart(pack_data_message(self.topic, stamp, [state]))
            self.report["published_count"] += 1
            samples = self.report["samples"]
            samples.append(state)
            if len(samples) > 100:
                del samples[0]
        return True


def publish_live_manus(messages, enabled, stop, ready, baseline_path, output, topic):
    publish_manus_streams(
        messages, enabled, stop, ready, [(baseline_path, output, topic)]
    )


def publish_manus_streams(messages, enabled, stop, ready, specifications):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    streams = [_GloveStream(*specification) for specification in specifications]
    by_id = {stream.id: stream for stream in streams}
    if len(by_id) != len(streams):
        raise ValueError("each Wave hand requires a distinct MANUS glove")
    remote_ip = os.environ.get("SHARPA_MANUS_CORE_IP")
    client = None
    context = zmq.Context()
    publisher = context.socket(zmq.PUB)
    publisher.setsockopt(zmq.LINGER, 0)
    publisher.bind("tcp://127.0.0.1:*")
    messages.put({"endpoint": publisher.getsockopt_string(zmq.LAST_ENDPOINT)})
    lock = threading.Lock()
    pending = {}
    callback_error = None
    accept_after = 0.0

    def stage(glove, stamp, arrival, nodes):
        with lock:
            if arrival >= accept_after:
                pending[glove] = (stamp, arrival, nodes)

    def failed(exc):
        nonlocal callback_error
        with lock:
            callback_error = exc

    try:
        from dexim.sharpa.teleop.manus_sdk32 import ManusSdk32

        for stream in streams:
            if "neutral_alignment" not in stream.baseline:
                require_alignment_sdk(stream.baseline)
        client = ManusSdk32()
        client.start_streams(
            {glove: partial(stage, glove) for glove in by_id},
            failed,
            remote_ip=remote_ip,
        )
        if remote_ip is None:
            restore = [s for s in streams if s.calibration_path.is_file()]
            if restore:
                # A successful connection can precede glove discovery.
                deadline = time.monotonic() + 10
                while True:
                    with lock:
                        if callback_error is not None:
                            raise callback_error
                        missing = [s.side for s in restore if s.id not in pending]
                    if not missing:
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"No MANUS skeleton for: {', '.join(missing)}"
                        )
                    if stop.wait(0.01):
                        return
                for stream in restore:
                    path = stream.calibration_path
                    client.restore_calibration(stream.id, path.read_bytes())
                    stream.report["restored_calibration"] = str(path)
                # Reject queued frames and callbacks already in flight.
                with lock:
                    accept_after = time.monotonic()
                    pending.clear()

        for stream in streams:
            stream.verify_calibration(client.calibration(stream.id), remote_ip)

        streaming = {}
        deadline = time.monotonic() + 20
        while not stop.is_set():
            with lock:
                if callback_error is not None:
                    raise callback_error
                frames, pending = pending, {}
            for glove, frame in frames.items():
                if by_id[glove].handle_frame(
                    frame,
                    client.node_info,
                    publisher,
                    enabled.is_set(),
                    shared=len(streams) > 1,
                ):
                    streaming[glove] = frame[1]
            now = time.monotonic()
            if len(streaming) == len(streams) and all(
                now - arrival <= 0.15 for arrival in streaming.values()
            ):
                ready.set()
            else:
                ready.clear()
            if len(streaming) != len(streams) and now > deadline:
                missing = ", ".join(
                    by_id[glove].side for glove in by_id.keys() - streaming.keys()
                )
                raise TimeoutError(f"no fresh MANUS skeleton from {missing} glove")
            if not frames:
                time.sleep(0.002)
    except Exception as exc:
        for stream in streams:
            stream.report["error"] = str(exc)
    finally:
        try:
            if client is not None:
                client.shutdown()
        except Exception as exc:
            for stream in streams:
                stream.report["shutdown_error"] = str(exc)
        publisher.close()
        context.term()
        for stream in streams:
            stream.output.write_text(json.dumps(stream.report, indent=2) + "\n")
        messages.put(
            {
                "finished": True,
                "published_count": sum(
                    stream.report["published_count"] for stream in streams
                ),
                "error": streams[0].report.get("error")
                or streams[0].report.get("shutdown_error"),
            }
        )
