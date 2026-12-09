"""Run an isolated mock session through real TCP ZMQ and core control messages."""

from __future__ import annotations

import argparse
import copy
import importlib.metadata
import json
import math
import os
import platform
import queue
import sys
import threading
import time
from pathlib import Path

import numpy as np
import zmq
from dexim.core.messages import (
    HandState,
    SkeletonJoint,
    TopicBuilder,
    pack_data_message,
    unpack_data_message,
)
from loguru import logger

from dexim.sharpa.node.config import load_config
from dexim.sharpa.node.factory import build_node


def synthetic_hand(config, elapsed: float) -> HandState:
    """Configured IDs only; this is not an anatomical retargeting fixture."""
    return HandState(
        config.sharpa.get_glove_id(),
        config.sharpa.side,
        time.time(),
        [
            SkeletonJoint(
                joint_id,
                (
                    index * 0.001,
                    index * 0.0001 * math.sin(elapsed),
                    -index * 0.0005 * (1 + math.sin(elapsed * 3)),
                ),
                (1, 0, 0, 0),
            )
            for index, joint_id in enumerate(config.sharpa.retargeting.joint_ids)
        ],
    )


def run_mock_session(config, seconds: float = 3, input_rate_hz: float = 60) -> dict:
    if config.interface.mode != "mock":
        raise ValueError("mock_session requires interface.mode: mock")
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("seconds must be finite and positive")
    if not math.isfinite(input_rate_hz) or input_rate_hz <= 0:
        raise ValueError("input_rate_hz must be finite and positive")
    config = copy.deepcopy(config)
    endpoints: queue.Queue = queue.Queue()
    output_endpoint: queue.Queue = queue.Queue()
    sender_result: queue.Queue = queue.Queue()
    stop = threading.Event()

    def sender():
        context = zmq.Context.instance()
        source, control, status, output = (
            context.socket(kind) for kind in (zmq.PUB, zmq.PUB, zmq.PULL, zmq.SUB)
        )
        sockets = (source, control, status, output)
        for socket in sockets:
            socket.setsockopt(zmq.LINGER, 0)
        result = {
            "input_sent": 0,
            "actions_received": 0,
            "action_changes_received": 0,
            "observations_received": 0,
            "nan_missing_qd_tau_received": False,
            "error_heartbeats": [],
        }
        previous_action = None
        try:
            for socket in (source, control, status):
                socket.bind("tcp://127.0.0.1:*")
            endpoints.put(
                [socket.getsockopt_string(zmq.LAST_ENDPOINT) for socket in sockets[:3]]
            )
            output.setsockopt(zmq.SUBSCRIBE, b"")
            output.connect(output_endpoint.get(timeout=30))
            topic = TopicBuilder().observation.hand_state(
                config.subscriber.source_node_id, config.sharpa.side
            )
            started = time.monotonic()
            next_input = started
            next_start = started + 0.5
            end = next_start + seconds
            next_shutdown = end
            while not stop.is_set() and time.monotonic() < end + 5:
                now = time.monotonic()
                if now >= next_input and now < end:
                    state = synthetic_hand(config, now - started)
                    source.send_multipart(
                        pack_data_message(topic, time.time(), [state.to_dict()])
                    )
                    result["input_sent"] += 1
                    next_input = now + 1 / input_rate_hz
                if next_start <= now < end:
                    control.send_multipart([b"control", b"START"])
                    next_start = now + 0.1
                if now >= next_shutdown:
                    control.send_multipart([b"control", b"SHUTDOWN"])
                    next_shutdown = now + 0.05
                while status.poll(0):
                    heartbeat = json.loads(status.recv())
                    if heartbeat["status"] == "ERROR":
                        result["error_heartbeats"].append(heartbeat)
                while output.poll(0):
                    message = unpack_data_message(output.recv_multipart())
                    if message["topic"].startswith("action/"):
                        result["actions_received"] += 1
                        action = np.asarray(message["data"]["q"])
                        if previous_action is not None and not np.array_equal(
                            action, previous_action
                        ):
                            result["action_changes_received"] += 1
                        previous_action = action
                    else:
                        result["observations_received"] += 1
                        payload = message["data"]
                        result["nan_missing_qd_tau_received"] |= bool(
                            np.isnan(payload["qd"]).all()
                            and np.isnan(payload["tau"]).all()
                        )
                time.sleep(0.001)
            result["elapsed_s"] = time.monotonic() - started
        except BaseException as exc:
            result["sender_error"] = repr(exc)
        finally:
            for socket in sockets:
                socket.close()
            sender_result.put(result)

    producer = threading.Thread(target=sender, name="synthetic-manus", daemon=True)
    producer.start()
    source_endpoint, control_endpoint, status_endpoint = endpoints.get(timeout=10)
    config.subscriber.address = source_endpoint
    config.data_endpoint = "tcp://127.0.0.1:*"
    config.bind_data = True
    node = None
    try:
        node = build_node(
            config,
            control_endpoint=control_endpoint,
            status_endpoint=status_endpoint,
        )
        output_endpoint.put(node._publisher._pub.getsockopt_string(zmq.LAST_ENDPOINT))
        node.run()
    finally:
        stop.set()
        producer.join(timeout=6)
        if node is not None:
            node.close()
    if producer.is_alive():
        raise RuntimeError("synthetic producer failed to stop")
    result = sender_result.get(timeout=1)
    result.update(node.status_snapshot())
    result.update(
        scope="synthetic mock only; no SDK/native optimizer/hardware quality",
        transport="real TCP ZMQ; core ManagedNode.run/control and two-frame messages",
        requested_duration_s=seconds,
        input_rate_hz=input_rate_hz,
        control_rate_hz=config.control.rate_hz,
        optimizer_slots="one in-flight plus one replaceable pending frame",
        python_thread_count=threading.active_count(),
        platform=platform.platform(),
        python=platform.python_version(),
        logical_cpu_count=os.cpu_count(),
        host_load_average=os.getloadavg(),
        versions={
            name: importlib.metadata.version(name)
            for name in ("numpy", "dexim-core", "pyzmq")
        },
        native_sdk_loaded="sharpa" in sys.modules,
        native_optimizer_loaded="hand_retargeting_optimizer" in sys.modules,
        metrics_window="latest 4096 samples per stage; seconds",
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--seconds", default=3.0, type=float)
    parser.add_argument("--input-rate-hz", default=60.0, type=float)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    logger.remove()
    logger.add(lambda message: None, level="ERROR")
    result = run_mock_session(
        load_config(args.config), args.seconds, args.input_rate_hz
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return int(
        result["fault"] is not None
        or result.get("sender_error") is not None
        or result["actions_received"] == 0
        or result["action_changes_received"] == 0
        or not result["nan_missing_qd_tau_received"]
    )


if __name__ == "__main__":
    raise SystemExit(main())
