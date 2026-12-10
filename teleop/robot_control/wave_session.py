"""XR-side lifecycle for a Wave service running in its own Python environment."""

import json
import math
import os
import select
import shlex
import signal
import socket
import subprocess
import time
from contextlib import suppress
from multiprocessing.connection import Connection
from pathlib import Path, PurePosixPath


def send_message(connection, **message):
    connection.send_bytes(json.dumps(message, allow_nan=False).encode())


def receive_message(connection):
    return json.loads(connection.recv_bytes(8192))


HEARTBEAT_INTERVAL = 0.2
HEARTBEAT_TIMEOUT = 2.0


class PipeConnection:
    """Bounded JSON lines over SSH stdin and stdout."""

    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer
        self.buffer = bytearray()
        os.set_blocking(reader, False)
        os.set_blocking(writer, False)

    def send_bytes(self, data):
        # Writes up to PIPE_BUF are atomic on the pipes used by SSH.
        frame = data + b"\n"
        if len(frame) > os.fpathconf(self.writer, "PC_PIPE_BUF"):
            raise OSError("Wave control message exceeds pipe capacity")
        if os.write(self.writer, frame) != len(frame):
            raise OSError("Incomplete Wave control write")

    def poll(self, timeout=0):
        if b"\n" in self.buffer:
            return True
        if not select.select([self.reader], [], [], timeout)[0]:
            return False
        block = os.read(self.reader, 4096)
        if not block:
            raise EOFError
        self.buffer.extend(block)
        if b"\n" not in self.buffer and len(self.buffer) >= 8192:
            raise OSError("Wave control message exceeds receive limit")
        return b"\n" in self.buffer

    def recv_bytes(self, limit):
        frame, _, rest = self.buffer.partition(b"\n")
        if len(frame) > limit:
            raise OSError("Wave control message exceeds receive limit")
        self.buffer = bytearray(rest)
        return bytes(frame)


class WaveSession:
    def __init__(self, python, config, *, simulation=False):
        command = [python, str(Path(__file__).with_name("wave_service.py")), str(config)]
        if simulation:
            command.append("--mock-only")
        parent, child = socket.socketpair()
        with parent, child:
            self.process = subprocess.Popen(
                [*command, "--fd", str(child.fileno())],
                pass_fds=(child.fileno(),),
                start_new_session=True,
            )
            self.connection = Connection(parent.detach())
        self._initialize()

    def _initialize(self):
        self.side = None
        self.closed = False
        self.recording_stamps = {}
        self.started = False
        self.pending_sample = False
        self.sample = {}
        self.next_heartbeat = 0.0

    def _send_heartbeat(self, now):
        if now >= self.next_heartbeat:
            send_message(self.connection, command="heartbeat")
            self.next_heartbeat = now + HEARTBEAT_INTERVAL

    def check(self):
        try:
            while self.connection.poll():
                message = receive_message(self.connection)
                if "error" in message:
                    raise RuntimeError(f"Wave: {message['error']}")
                if "ready" in message:
                    self.side = message["ready"]
                if "sample" in message:
                    self.sample = message["sample"]
                    self.pending_sample = False
            self._send_heartbeat(time.monotonic())
        except (EOFError, OSError) as exc:
            raise RuntimeError("Wave service closed unexpectedly") from exc
        if self.process.poll() is not None:
            raise RuntimeError(f"Wave service exited ({self.process.returncode})")

    def start(self):
        if self.side is None or self.started:
            raise RuntimeError("Wave must be ready and can only be started once")
        send_message(self.connection, command="start")
        self.started = True

    def recording_positions(self):
        if not self.pending_sample:
            send_message(self.connection, command="sample")
            self.pending_sample = True
        return self._fresh_positions()

    def _fresh_positions(self, clock_skew=0.0):
        now = time.time()
        positions = {}
        self.recording_stamps = {}
        for kind, (stamp, expiry, q) in self.sample.items():
            if stamp - clock_skew <= now <= expiry:
                positions[kind] = q
                self.recording_stamps[kind] = stamp
        return positions.get("state", []), positions.get("action", [])

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self.process.poll() is None:
                try:
                    send_message(self.connection, command="shutdown")
                except OSError:
                    pass
            deadline = time.monotonic() + 15
            result = {}
            while time.monotonic() < deadline:
                try:
                    if not self.connection.poll(0.1):
                        continue
                    result = receive_message(self.connection)
                except (EOFError, OSError):
                    break
                if "closed" in result:
                    break
            self.process.wait(timeout=max(0, deadline - time.monotonic()))
            if not result.get("closed"):
                self._kill_workers()
                raise RuntimeError("Wave shutdown was not confirmed. See Wave service logs.")
        except subprocess.TimeoutExpired as exc:
            self._kill_workers()
            self.process.wait(timeout=2)
            raise RuntimeError("Wave shutdown timed out. See Wave service logs.") from exc
        finally:
            self._close_connection()

    def _close_connection(self):
        self.connection.close()

    def _kill_workers(self):
        # The independent crash supervisor has its own process group.
        with suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)


class RemoteWaveSession(WaveSession):
    """SSH owns the remote service. A forwarded ZeroMQ stream feeds recording."""

    def __init__(
        self, host, root, python, config, *, data_port, remote_data_port=None,
        simulation=False,
    ):
        import msgpack
        import zmq

        if not all(PurePosixPath(path).is_absolute() for path in (root, python, config)):
            raise ValueError("Remote Wave repository, Python, and config paths must be absolute")
        if remote_data_port is None:
            remote_data_port = data_port
        if not all(1 <= port <= 65535 for port in (data_port, remote_data_port)):
            raise ValueError("Wave data ports must be between 1 and 65535")
        command = [
            python, str(PurePosixPath(root) / "teleop/robot_control/wave_service.py"),
            config, "--stdio", "--data-port", str(remote_data_port),
        ]
        if simulation:
            command.append("--mock-only")
        ssh = [
            "ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=5",
            "-o", "ServerAliveInterval=1", "-o", "ServerAliveCountMax=3",
            "-o", "ControlMaster=no", "-o", "ControlPath=none",
            "-L", f"127.0.0.1:{data_port}:127.0.0.1:{remote_data_port}",
            "--", host, shlex.join(command),
        ]
        self._initialize()
        self.unpack = msgpack.unpackb
        self.topics = {}
        self.ready_side = None
        self.telemetry_deadline = None
        self.started_at = None
        self.heartbeat_deadline = time.monotonic() + 8.0
        self.telemetry = zmq.Context.instance().socket(zmq.SUB)
        try:
            self.telemetry.setsockopt(zmq.RCVHWM, 128)
            self.telemetry.connect(f"tcp://127.0.0.1:{data_port}")
            self.process = subprocess.Popen(
                ssh, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                start_new_session=True,
            )
            self.connection = PipeConnection(self.process.stdout.fileno(), self.process.stdin.fileno())
        except BaseException:
            if hasattr(self, "process"):
                self._kill_workers()
                self.process.wait()
                self.process.stdin.close()
                self.process.stdout.close()
            self.telemetry.close(linger=0)
            raise

    def check(self):
        now = time.monotonic()
        try:
            while self.connection.poll():
                message = receive_message(self.connection)
                if "error" in message:
                    raise RuntimeError(f"Wave: {message['error']}")
                if "heartbeat" in message:
                    self.heartbeat_deadline = now + HEARTBEAT_TIMEOUT
                if "ready" in message:
                    self.ready_side = message["ready"]
                    self.telemetry_deadline = now + 5
                    node = message["node_id"]
                    self.topics = {
                        f"observation/{node}/joint_state".encode(): ("state", message["feedback_timeout_s"]),
                        f"action/{node}/joint_cmd".encode(): ("action", message["input_timeout_s"]),
                    }
                    for topic in self.topics:
                        self.telemetry.subscribe(topic)
                if "started_at" in message:
                    self.started_at = message["started_at"]
            self._send_heartbeat(now)
        except (EOFError, OSError) as exc:
            raise RuntimeError("Remote Wave SSH connection closed") from exc
        if self.process.poll() is not None or now > self.heartbeat_deadline:
            raise RuntimeError("Remote Wave service heartbeat lost")
        self._drain_telemetry()
        if self.side is None and self.telemetry_deadline is not None and now > self.telemetry_deadline:
            raise RuntimeError("Remote Wave telemetry did not reach Thor in standby")

    def _drain_telemetry(self):
        for _ in range(256):
            if not self.telemetry.poll(0):
                break
            frames = self.telemetry.recv_multipart()
            if len(frames) != 2 or frames[0] not in self.topics:
                continue
            kind, lifetime = self.topics[frames[0]]
            message = self.unpack(frames[1], raw=False)
            stamp = message["data"]["stamp"] if kind == "state" else message["timestamp"]
            q = message["data"]["q"]
            if not math.isfinite(stamp) or len(q) != 22 or not all(
                math.isfinite(position) for position in q
            ):
                continue
            if kind == "state" and self.side is None:
                if stamp - 0.05 <= time.time() <= stamp + lifetime:
                    self.side = self.ready_side
            if self.started_at is None or stamp < self.started_at:
                continue
            if kind not in self.sample or stamp > self.sample[kind][0]:
                self.sample[kind] = (stamp, stamp + lifetime, q)

    def recording_positions(self):
        return self._fresh_positions(clock_skew=0.05)

    def _close_connection(self):
        self.process.stdin.close()
        self.process.stdout.close()
        self.telemetry.close(linger=0)
