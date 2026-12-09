"""One-command local teleop with isolated Manus and independent crash recovery."""

from __future__ import annotations

import copy
import json
import math
import multiprocessing as mp
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path

import yaml
import zmq
from dexim.core.messages import TopicBuilder

from dexim.sharpa.node.factory import build_node
from dexim.sharpa.teleop.source import publish_live_manus


def run_teleop(config, *, seconds=0, report_path):
    if (
        config.interface.mode != "hardware"
        or not config.sharpa.retargeting.neutral_alignment
    ):
        raise ValueError(
            "teleop requires hardware configuration and saved neutral_alignment"
        )
    if not math.isfinite(seconds) or seconds < 0 or seconds > 86400:
        raise ValueError("seconds must be 0 (until Ctrl-C) or at most 86400")
    if config.sharpa.side != "left":
        raise ValueError(
            "local teleop is currently accepted only for the left-hand setup"
        )
    config = copy.deepcopy(config)
    config.subscriber.timeout_ms = 0
    report_path = Path(report_path).resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    source_report = report_path.with_suffix(".manus.json")
    report = {"configuration": asdict(config), "completed": False}
    context = mp.get_context("spawn")
    messages = context.Queue()
    enabled, stop_source, source_ready = (context.Event() for _ in range(3))
    topic = TopicBuilder().observation.hand_state(
        config.subscriber.source_node_id, config.sharpa.side
    )
    producer = context.Process(
        target=publish_live_manus,
        args=(
            messages,
            enabled,
            stop_source,
            source_ready,
            config.sharpa.retargeting.neutral_alignment,
            str(source_report),
            topic,
        ),
        daemon=True,
    )
    node_ready = queue.Queue()
    node = None
    controller = guardian = None
    sockets = []
    temporary = tempfile.TemporaryDirectory(prefix="sharpa-teleop-")

    def controller_main(control_endpoint, status_endpoint):
        current = None
        try:
            current = build_node(
                config,
                control_endpoint=control_endpoint,
                status_endpoint=status_endpoint,
            )
            node_ready.put((current, None))
            current.run()
        except BaseException as exc:
            node_ready.put((None, str(exc)))
            report["controller_error"] = str(exc)
        finally:
            if current is not None:
                current.on_shutdown()
                current._cleanup_zmq()

    try:
        producer.start()
        config.subscriber.address = messages.get(timeout=5)["endpoint"]
        if not source_ready.wait(22):
            raise TimeoutError("glove stream did not become ready; see source report")
        enabled.set()
        control, status = (
            zmq.Context.instance().socket(kind) for kind in (zmq.PUB, zmq.PULL)
        )
        sockets.extend((control, status))
        for socket in sockets:
            socket.setsockopt(zmq.LINGER, 0)
            socket.bind("tcp://127.0.0.1:*")
        endpoints = [s.getsockopt_string(zmq.LAST_ENDPOINT) for s in sockets]
        ready_path = Path(temporary.name) / "guardian.ready"
        profile = yaml.safe_load(Path(config.interface.profile).read_text())
        with report_path.with_suffix(".guardian.log").open("w") as log:
            guardian = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "dexim.sharpa.interface.crash_supervisor",
                    "--pid",
                    str(os.getpid()),
                    "--serial",
                    config.interface.serial,
                    "--side",
                    config.sharpa.side,
                    "--firmware",
                    profile["firmware"],
                    "--sdk-root",
                    config.interface.sdk_root,
                    "--ready-file",
                    str(ready_path),
                    "--output",
                    str(report_path.with_suffix(".crash.json")),
                ],
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        deadline = time.monotonic() + 5
        while not ready_path.exists():
            if guardian.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("crash supervisor failed to start")
            time.sleep(0.01)
        controller = threading.Thread(
            target=controller_main, args=tuple(endpoints), daemon=True
        )
        controller.start()
        node, error = node_ready.get(timeout=15)
        if error:
            raise RuntimeError(error)
        deadline = time.monotonic() + 5
        while not node.interface.is_connected():
            if node.fault or not controller.is_alive() or time.monotonic() > deadline:
                raise RuntimeError(node.fault or "hand did not become ready")
            time.sleep(0.01)
        time.sleep(0.2)  # Allow local PUB/SUB subscriptions to settle before START.
        control.send_multipart([b"control", b"START"])
        started = time.monotonic()
        announced = False
        while controller.is_alive():
            while status.poll(0):
                report["last_heartbeat"] = status.recv_json()
            if node.fault:
                raise RuntimeError(node.fault)
            if not producer.is_alive():
                raise RuntimeError("Manus producer exited")
            if guardian.poll() is not None:
                raise RuntimeError("crash supervisor exited")
            if node.accepted_count and not announced:
                print("Teleop active. Ctrl-C stops and releases the hand.", flush=True)
                announced = True
            if seconds and time.monotonic() - started >= seconds:
                break
            if not announced and time.monotonic() - started > 5:
                raise RuntimeError("no live targets accepted after START")
            time.sleep(0.005)
        report["duration_s"] = time.monotonic() - started
        report["completed"] = announced and "controller_error" not in report
    except KeyboardInterrupt:
        report["operator_stop"] = True
        report["completed"] = True
    except Exception as exc:
        report["error"] = str(exc)
    finally:
        if controller is not None and controller.is_alive() and sockets:
            sockets[0].send_multipart([b"control", b"SHUTDOWN"])
            controller.join(timeout=5)
            if controller.is_alive():
                report["error"] = (
                    "controller shutdown timed out; crash supervisor remains active"
                )
        if node is not None and (controller is None or not controller.is_alive()):
            report["node"] = node.status_snapshot()
            report["disabled_acknowledged"] = node.interface.stop_acknowledged
            report["disconnected"] = not node.interface.is_connected()
        if (
            guardian is not None
            and report.get("disabled_acknowledged")
            and report.get("disconnected")
        ):
            guardian.terminate()
            guardian.wait(timeout=2)
        stop_source.set()
        if producer.pid is not None:
            producer.join(timeout=5)
        if producer.is_alive():
            producer.terminate()
            producer.join(timeout=2)
        if producer.is_alive():
            producer.kill()
            producer.join(timeout=2)
        report["source_exitcode"] = producer.exitcode
        if source_report.exists():
            report["source"] = json.loads(source_report.read_text())
            source_error = report["source"].get("error") or report["source"].get(
                "shutdown_error"
            )
            if source_error:
                report.setdefault("error", source_error)
        for socket in sockets:
            socket.close(linger=0)
        report["configuration"] = asdict(config)
        report_path.write_text(json.dumps(report, indent=2) + "\n")
        temporary.cleanup()
    if (
        report.get("error")
        or report.get("controller_error")
        or not report.get("completed")
        or not report.get("disabled_acknowledged")
        or report.get("source_exitcode")
    ):
        raise RuntimeError(
            report.get("error")
            or report.get("controller_error")
            or "teleop session or cleanup failed; inspect report"
        )
    return report
