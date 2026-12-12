"""Standalone or remote teleop with shared MANUS input and crash recovery."""

from __future__ import annotations

import copy
import json
import math
import multiprocessing as mp
import os
import queue
import select
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, nullcontext
from dataclasses import asdict
from pathlib import Path

import zmq
from dexim.core.messages import TopicBuilder

from dexim.sharpa.interface import load_hardware_profile
from dexim.sharpa.interface.backend import NativeSdkSession
from dexim.sharpa.node.factory import build_node
from dexim.sharpa.teleop.source import publish_manus_streams


def _prepare_configs(config):
    configs = copy.deepcopy(
        list(config) if isinstance(config, (list, tuple)) else [config]
    )
    if not 1 <= len(configs) <= 2:
        raise ValueError("teleop expects one or two Wave configurations")
    for member in configs:
        if (
            member.interface.mode != "hardware"
            or not member.interface.profile
            or not member.interface.sdk_root
            or not member.sharpa.retargeting.neutral_alignment
        ):
            raise ValueError(
                "teleop requires qualified hardware and saved neutral alignment"
            )
        member.subscriber.timeout_ms = 0
    if len(configs) == 2:
        left, right = sorted(configs, key=lambda member: member.sharpa.side)
        if (left.sharpa.side, right.sharpa.side) != ("left", "right"):
            raise ValueError(
                "two-hand teleop requires one left and one right configuration"
            )
        if left.sharpa.get_glove_id() == right.sharpa.get_glove_id():
            raise ValueError("two-hand teleop requires distinct MANUS gloves")
        if (
            left.interface.serial == right.interface.serial
            or left.node_id == right.node_id
        ):
            raise ValueError(
                "two-hand teleop requires distinct Wave serials and node IDs"
            )
        if (
            Path(left.interface.sdk_root).resolve()
            != Path(right.interface.sdk_root).resolve()
        ):
            raise ValueError("both Wave configurations must use the same SDK root")
        if left.data_endpoint == right.data_endpoint and (
            left.bind_data or right.bind_data
        ):
            raise ValueError(
                "Wave publishers must have distinct endpoints when either binds"
            )
        # Upgrade the original dual-hand defaults before building publishers
        # and advertising their topics. Keep operator YAML and custom IDs intact.
        if (left.node_id, right.node_id) == ("sharpa", "sharpa-right"):
            left.node_id = "sharpa-left"
        configs = [left, right]
    return configs


def run_teleop(config, *, seconds=0, report_path, remote=False, link=None):
    if not math.isfinite(seconds) or seconds < 0 or seconds > 86400:
        raise ValueError("seconds must be 0 (until Ctrl-C) or at most 86400")
    configs = _prepare_configs(config)
    if remote:
        if seconds:
            raise ValueError("--seconds is only available for standalone teleop")
        from dexim.sharpa.teleop.remote import expose_telemetry

        if link is None:
            expose_telemetry(configs)
        else:
            expose_telemetry(configs, bind=link.getsockname()[0])
    devices = []
    for member in configs:
        _, profile = load_hardware_profile(
            member.interface.profile,
            member.interface.serial,
            member.sharpa.side,
        )
        devices.append(
            (member.interface.serial, member.sharpa.side, profile["firmware"])
        )

    report_path = Path(report_path).resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    sdk_root = configs[0].interface.sdk_root
    session = (
        NativeSdkSession(sdk_root, [device[0] for device in devices])
        if len(devices) == 2
        else nullcontext()
    )
    with session as sdk_session:
        return _run(configs, devices, sdk_session, seconds, report_path, remote, link)


def _run(configs, devices, sdk_session, seconds, report_path, remote, link):
    single = len(configs) == 1
    by_side = {config.sharpa.side: config for config in configs}
    sides_by_id = {config.node_id: side for side, config in by_side.items()}
    source_reports = {
        side: report_path.with_suffix(
            ".manus.json" if single else f".{side}.manus.json"
        )
        for side in by_side
    }
    sources = [
        (
            config.sharpa.retargeting.neutral_alignment,
            source_reports[side],
            TopicBuilder().observation.hand_state(
                config.subscriber.source_node_id, side
            ),
        )
        for side, config in by_side.items()
    ]
    context = mp.get_context("spawn")
    messages = context.Queue()
    enabled, stop_source, source_ready = (context.Event() for _ in range(3))
    producer = context.Process(
        target=publish_manus_streams,
        args=(messages, enabled, stop_source, source_ready, sources),
        daemon=True,
    )
    report = {"completed": False}
    hand_reports = {side: {} for side in by_side}
    node_events = queue.Queue()
    nodes = {}
    controllers = {}
    health = {}
    standby = set()
    guardian = control = None
    subscriptions = 0
    monitoring = False

    def controller_main(side, control_endpoint, status_endpoint):
        current = None
        try:
            current = build_node(
                by_side[side],
                sdk_session=sdk_session,
                control_endpoint=control_endpoint,
                status_endpoint=status_endpoint,
            )
            node_events.put((side, current, None))
            current.run()
        except BaseException as exc:
            node_events.put((side, None, str(exc)))
        finally:
            if current is not None:
                try:
                    current.on_shutdown()
                    current._cleanup_zmq()
                except Exception as exc:
                    node_events.put((side, None, str(exc)))

    def collect_nodes():
        while not node_events.empty():
            side, node, error = node_events.get_nowait()
            if error is not None:
                hand_reports[side]["controller_error"] = error
                report.setdefault("controller_error", f"{side} Wave: {error}")
            else:
                nodes[side] = node

    def check_nodes():
        nonlocal subscriptions
        if link is not None and select.select([link], [], [], 0)[0]:
            raise RuntimeError("Thor relay disconnected. Restart the Wave service.")
        collect_nodes()
        while control.poll(0):
            subscriptions += {b"\x01control": 1, b"\x00control": -1}.get(
                control.recv(), 0
            )
        while status.poll(0):
            heartbeat = status.recv_json()
            side = sides_by_id.get(heartbeat.get("node_id"))
            if side is not None:
                health[side] = time.monotonic()
                hand_reports[side]["last_heartbeat"] = heartbeat
                if heartbeat.get("status") == "STANDBY":
                    standby.add(side)
        if "controller_error" in report:
            raise RuntimeError(report["controller_error"])
        for side, controller in controllers.items():
            node = nodes.get(side)
            if node is not None and node.fault:
                raise RuntimeError(f"{side} Wave: {node.fault}")
            if not controller.is_alive():
                raise RuntimeError(f"{side} Wave control node exited")
        if monitoring and any(time.monotonic() - health[side] > 3 for side in by_side):
            raise RuntimeError("Wave control node heartbeat lost")
        if not producer.is_alive():
            raise RuntimeError("MANUS producer exited")
        if guardian.poll() is not None:
            raise RuntimeError("Wave crash supervisor exited")

    def start_guardian(ready_path):
        serial, side, firmware = devices[0]
        arguments = [
            sys.executable,
            "-m",
            "dexim.sharpa.interface.crash_supervisor",
            "--pid",
            str(os.getpid()),
            "--serial",
            serial,
            "--side",
            side,
            "--firmware",
            firmware,
            "--sdk-root",
            configs[0].interface.sdk_root,
            "--ready-file",
            str(ready_path),
            "--output",
            str(report_path.with_suffix(".crash.json")),
        ]
        if not single:
            arguments.extend(("--peer", *devices[1]))
        with report_path.with_suffix(".guardian.log").open("w") as log:
            return subprocess.Popen(
                arguments, stdout=log, stderr=log, start_new_session=True
            )

    with ExitStack() as resources:
        temporary = resources.enter_context(
            tempfile.TemporaryDirectory(prefix="sharpa-teleop-")
        )
        try:
            producer.start()
            endpoint = messages.get(timeout=5)
            for config in configs:
                config.subscriber.address = endpoint["endpoint"]
            deadline = time.monotonic() + 25
            while not source_ready.wait(0.05):
                if not producer.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError(
                        "MANUS streams did not become ready; see source reports"
                    )
            enabled.set()

            ctx = zmq.Context.instance()
            control = resources.enter_context(ctx.socket(zmq.XPUB))
            status = resources.enter_context(ctx.socket(zmq.PULL))
            control.setsockopt(zmq.XPUB_VERBOSER, 1)
            for socket in (control, status):
                socket.setsockopt(zmq.LINGER, 0)
                socket.bind("tcp://127.0.0.1:*")
            endpoints = [
                socket.getsockopt_string(zmq.LAST_ENDPOINT)
                for socket in (control, status)
            ]
            ready_path = Path(temporary) / "guardian.ready"
            guardian = start_guardian(ready_path)
            deadline = time.monotonic() + 5
            while not ready_path.exists():
                if guardian.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("Wave crash supervisor failed to start")
                time.sleep(0.01)

            for side in by_side:
                controller = threading.Thread(
                    target=controller_main, args=(side, *endpoints), daemon=True
                )
                controller.start()
                controllers[side] = controller
                deadline = time.monotonic() + 20
                while True:
                    check_nodes()
                    if (
                        subscriptions >= len(controllers)
                        and side in standby
                        and side in nodes
                        and nodes[side].interface.is_connected()
                        and source_ready.is_set()
                    ):
                        break
                    if time.monotonic() >= deadline:
                        raise RuntimeError(
                            f"{side} Wave did not reach disarmed standby"
                        )
                    time.sleep(0.01)

            monitoring = True
            if remote:
                from dexim.sharpa.teleop.remote import serve

                serve(configs, nodes, control, check_nodes)
            else:
                control.send_multipart([b"control", b"START"])
                ready_deadline = (
                    time.monotonic()
                    + max(config.control.start_countdown_sec for config in configs)
                    + 5
                )
                started = None
                while True:
                    check_nodes()
                    now = time.monotonic()
                    if started is None:
                        if all(node.active for node in nodes.values()):
                            started = now
                            print(
                                "Teleop active. Ctrl-C releases both hands.",
                                flush=True,
                            )
                        elif now >= ready_deadline:
                            raise RuntimeError(
                                "Missing accepted Wave targets after START"
                            )
                    if seconds and started is not None and now - started >= seconds:
                        report["duration_s"] = now - started
                        break
                    time.sleep(0.005)
            report["completed"] = True
        except KeyboardInterrupt:
            report["operator_stop"] = True
            report["completed"] = True
        except Exception as exc:
            report["error"] = str(exc) or type(exc).__name__
        finally:
            enabled.clear()
            if controllers:
                deadline = time.monotonic() + 5
                while (
                    any(thread.is_alive() for thread in controllers.values())
                    and time.monotonic() < deadline
                ):
                    control.send_multipart([b"control", b"SHUTDOWN"])
                    for thread in controllers.values():
                        thread.join(timeout=0.02)
            collect_nodes()
            for side, node in nodes.items():
                if not controllers[side].is_alive():
                    hand_reports[side]["node"] = node.status_snapshot()
                    hand_reports[side]["disabled_acknowledged"] = (
                        node.interface.stop_acknowledged
                    )
                    hand_reports[side][
                        "disconnected"
                    ] = not node.interface.is_connected()
            stopped = not any(
                controller.is_alive() for controller in controllers.values()
            )
            if not stopped:
                report.setdefault(
                    "error",
                    "Wave shutdown timed out; crash supervisor remains active",
                )
            confirmed = stopped and all(
                hand_reports[side].get("disabled_acknowledged")
                and hand_reports[side].get("disconnected")
                for side in nodes
            )
            if guardian is not None and confirmed and guardian.poll() is None:
                guardian.terminate()
                try:
                    guardian.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    report.setdefault("error", "Wave crash supervisor exit timed out")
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
            for side, path in source_reports.items():
                if path.exists():
                    source_report = json.loads(path.read_text())
                    hand_reports[side]["source"] = source_report
                    error = source_report.get("error") or source_report.get(
                        "shutdown_error"
                    )
                    if error:
                        report.setdefault("error", error)
                hand_reports[side]["configuration"] = asdict(by_side[side])
            if single:
                report.update(next(iter(hand_reports.values())))
            else:
                report["hands"] = hand_reports
            report["disabled_acknowledged"] = bool(nodes) and confirmed
            report["disconnected"] = stopped and all(
                hand_reports[side].get("disconnected") for side in nodes
            )
            report_path.write_text(json.dumps(report, indent=2) + "\n")
    if (
        report.get("error")
        or report.get("controller_error")
        or not report["completed"]
        or not report["disabled_acknowledged"]
        or report["source_exitcode"]
    ):
        raise RuntimeError(
            report.get("error")
            or report.get("controller_error")
            or "teleop session or cleanup failed; inspect report"
        )
    return report
