"""Run the pinned Dexim Sharpa node under XR's start and shutdown control."""

import argparse
import json
import multiprocessing as mp
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, suppress
from multiprocessing.connection import Connection
from pathlib import Path

from wave_session import HEARTBEAT_TIMEOUT, PipeConnection, receive_message, send_message


def run(connection, config, *, data_port=None):
    import yaml
    import zmq
    from dexim.core.messages import TopicBuilder, unpack_data_message
    from dexim.sharpa.node.factory import build_node
    from dexim.sharpa.teleop.source import publish_live_manus

    hardware = config.interface.mode == "hardware"
    context = zmq.Context.instance()
    config.subscriber.timeout_ms = 0
    topic = TopicBuilder().observation.hand_state(
        config.subscriber.source_node_id, config.sharpa.side
    )
    producer = guardian = controller = node = None
    runtime_dir = None
    node_ready = queue.Queue()
    failure = None
    last_heartbeat = time.monotonic()

    def commands():
        nonlocal last_heartbeat
        received = set()
        try:
            while connection.poll():
                received.add(receive_message(connection)["command"])
        except (EOFError, OSError):
            return {"shutdown"}
        if "shutdown" in received:
            return received
        now = time.monotonic()
        if now - last_heartbeat >= HEARTBEAT_TIMEOUT:
            raise TimeoutError("XR heartbeat lost")
        if "heartbeat" in received:
            last_heartbeat = now
            try:
                send_message(connection, heartbeat=True)
            except OSError:
                return {"shutdown"}
        return received

    def wait_for(predicate, seconds, reason):
        deadline = time.monotonic() + seconds
        while not predicate():
            if "shutdown" in commands():
                return False
            if (
                producer is not None
                and not producer.is_alive()
                or guardian is not None
                and guardian.poll() is not None
                or time.monotonic() >= deadline
            ):
                raise RuntimeError(reason)
            time.sleep(0.01)
        return True

    with ExitStack() as resources:

        def local_socket(kind):
            sock = context.socket(kind)
            resources.callback(sock.close, linger=0)
            sock.bind("tcp://127.0.0.1:*")
            return sock, sock.getsockopt_string(zmq.LAST_ENDPOINT)

        control, control_endpoint = local_socket(zmq.XPUB)
        status, status_endpoint = local_socket(zmq.PULL)
        if data_port is None:
            output, config.data_endpoint = local_socket(zmq.SUB)
            config.bind_data = False
        else:
            output = context.socket(zmq.SUB)
            resources.callback(output.close, linger=0)
            config.data_endpoint = f"tcp://127.0.0.1:{data_port}"
            config.bind_data = True
            output.connect(config.data_endpoint)
        output.setsockopt(zmq.SUBSCRIBE, b"")

        def control_node():
            try:
                current = build_node(
                    config, control_endpoint=control_endpoint, status_endpoint=status_endpoint
                )
                node_ready.put(current)
                try:
                    current.run()
                finally:
                    current.close()
            except Exception as exc:  # noqa: BLE001 - forward node failures to the session.
                node_ready.put(exc)

        try:
            if hardware:
                runtime_dir = Path(tempfile.mkdtemp(prefix="xr-wave-"))
                source_report = runtime_dir / "manus.json"
                spawn = mp.get_context("spawn")
                messages = spawn.Queue()
                enabled, source_stop, source_ready = (spawn.Event() for _ in range(3))
                producer = spawn.Process(
                    target=publish_live_manus,
                    args=(
                        messages,
                        enabled,
                        source_stop,
                        source_ready,
                        config.sharpa.retargeting.neutral_alignment,
                        str(source_report),
                        topic,
                    ),
                    daemon=True,
                )
                producer.start()
                if not wait_for(source_ready.is_set, 25, "Manus stream did not become ready"):
                    return True
                config.subscriber.address = messages.get(timeout=1)["endpoint"]
                enabled.set()

                ready_file = runtime_dir / "supervisor.ready"
                profile = yaml.safe_load(Path(config.interface.profile).read_text())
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
                        str(ready_file),
                        "--output",
                        str(runtime_dir / "crash.json"),
                    ],
                    start_new_session=True,
                )
                if not wait_for(ready_file.exists, 5, "Wave crash supervisor did not become ready"):
                    return True

            controller = threading.Thread(target=control_node, daemon=True)
            controller.start()
            subscribed = standby = ready = False
            started_at = None
            samples = {}
            ready_deadline = time.monotonic() + 20
            first_action_deadline = None
            while True:
                requested = commands()
                if "shutdown" in requested:
                    break
                if not node_ready.empty():
                    event = node_ready.get_nowait()
                    if isinstance(event, Exception):
                        raise event
                    node = event
                if not controller.is_alive():
                    raise RuntimeError("Wave control node exited")
                if producer is not None and not producer.is_alive():
                    raise RuntimeError("Manus producer exited")
                if guardian is not None and guardian.poll() is not None:
                    raise RuntimeError("Wave crash supervisor exited")
                while control.poll(0):
                    subscribed = control.recv() == b"\x01control"
                while status.poll(0):
                    heartbeat = status.recv_json()
                    if heartbeat["status"] == "ERROR":
                        raise RuntimeError(
                            heartbeat.get("info", {}).get("fault", "Wave node reported an error")
                        )
                    standby |= heartbeat["status"] == "STANDBY"
                if node is not None and node.fault:
                    raise RuntimeError(node.fault)
                if (
                    not ready
                    and subscribed
                    and standby
                    and node is not None
                    and node.interface.is_connected()
                ):
                    send_message(
                        connection,
                        ready=config.sharpa.side,
                        node_id=config.node_id,
                        feedback_timeout_s=config.feedback_timeout_s,
                        input_timeout_s=config.input_timeout_s,
                    )
                    ready = True
                if not ready and time.monotonic() >= ready_deadline:
                    raise RuntimeError("Wave node did not reach disarmed standby")
                if "start" in requested:
                    if not ready or started_at is not None:
                        raise RuntimeError("Wave start requires standby")
                    started_at = time.time()
                    first_action_deadline = (
                        time.monotonic() + config.control.start_countdown_sec + 5
                    )
                    control.send_multipart([b"control", b"START"])
                    if data_port is not None:
                        send_message(connection, started_at=started_at)
                while output.poll(0):
                    message = unpack_data_message(output.recv_multipart())
                    action = message["topic"].startswith("action/")
                    data = message["data"]
                    stamp = message["timestamp"] if action else data["stamp"]
                    if action and started_at is None:
                        raise RuntimeError("Wave acknowledged a target before operator start")
                    if started_at is not None and stamp >= started_at:
                        lifetime = config.input_timeout_s if action else config.feedback_timeout_s
                        samples["action" if action else "state"] = (
                            stamp,
                            stamp + lifetime,
                            data["q"],
                        )
                if (
                    first_action_deadline
                    and "action" not in samples
                    and time.monotonic() >= first_action_deadline
                ):
                    raise RuntimeError("Wave did not acknowledge a target after start")
                if "sample" in requested:
                    send_message(connection, sample=samples)
                time.sleep(0.005)
        except Exception as exc:  # noqa: BLE001 - report the fault before cleanup.
            failure = str(exc)
            print(f"Wave service: {failure}", file=sys.stderr, flush=True)
            with suppress(OSError):
                send_message(connection, error=failure)
        finally:
            if controller is not None:
                deadline = time.monotonic() + 5
                while controller.is_alive() and time.monotonic() < deadline:
                    control.send_multipart([b"control", b"SHUTDOWN"])
                    controller.join(timeout=0.05)
                while not node_ready.empty():
                    event = node_ready.get_nowait()
                    if isinstance(event, Exception):
                        failure = failure or str(event)
                    else:
                        node = event
            closed = controller is None or (
                not controller.is_alive()
                and (
                    node is None
                    or (node.interface.stop_acknowledged and not node.interface.is_connected())
                )
            )
            if guardian is not None and closed and guardian.poll() is None:
                guardian.terminate()
                try:
                    guardian.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    closed = False
            if producer is not None and producer.pid is not None:
                source_stop.set()
                producer.join(timeout=3)
                if producer.is_alive():
                    producer.terminate()
                    producer.join(timeout=1)
                if producer.is_alive():
                    producer.kill()
                    producer.join(timeout=1)
                closed = closed and producer.exitcode == 0
                if source_report.exists():
                    report = json.loads(source_report.read_text())
                    closed = closed and not (report.get("error") or report.get("shutdown_error"))
            if runtime_dir is not None:
                if closed and not failure:
                    shutil.rmtree(runtime_dir)
                else:
                    print(f"Wave diagnostics: {runtime_dir}", file=sys.stderr, flush=True)
            with suppress(OSError):
                send_message(connection, closed=closed)
        return closed and failure is None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config")
    transport = parser.add_mutually_exclusive_group(required=True)
    transport.add_argument("--fd", type=int)
    transport.add_argument("--stdio", action="store_true")
    parser.add_argument("--data-port", type=int)
    parser.add_argument("--mock-only", action="store_true")
    args = parser.parse_args()
    if args.stdio != (args.data_port is not None):
        parser.error("--stdio and --data-port must be used together")
    if args.data_port is not None and not 1 <= args.data_port <= 65535:
        parser.error("--data-port must be between 1 and 65535")
    with ExitStack() as resources:
        if args.stdio:
            # Keep native SDK logs and child stdout out of the control stream.
            protocol_output = os.dup(sys.stdout.fileno())
            resources.callback(os.close, protocol_output)
            os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
            connection = PipeConnection(sys.stdin.fileno(), protocol_output)
        else:
            connection = resources.enter_context(Connection(args.fd))
        initialized = False
        try:
            from dexim.sharpa.node.config import load_config
            from loguru import logger

            logger.remove()
            logger.add(sys.stderr, level="WARNING")
            config = load_config(args.config)
            if config.interface.mode == "hardware":
                if args.mock_only:
                    raise ValueError("XR simulation requires a mock Wave configuration")
                if config.sharpa.side != "left" or not config.sharpa.retargeting.neutral_alignment:
                    raise ValueError(
                        "Live Wave requires the qualified left-hand configuration and saved neutral alignment"
                    )
            initialized = True
            return int(not run(connection, config, data_port=args.data_port))
        except Exception as exc:  # noqa: BLE001 - report startup or cleanup failure to XR.
            print(f"Wave service: {exc}", file=sys.stderr, flush=True)
            with suppress(OSError):
                send_message(connection, error=str(exc))
                if not initialized:
                    send_message(connection, closed=True)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
