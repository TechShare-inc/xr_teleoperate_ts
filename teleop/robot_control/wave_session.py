"""Local Wave lifecycle and read-only telemetry for an independent Wave host."""

import json
import math
import os
import signal
import socket
import subprocess
import time
from contextlib import suppress
from multiprocessing.connection import Connection
from pathlib import Path


def send_message(connection, **message):
    connection.send_bytes(json.dumps(message, allow_nan=False).encode())


def receive_message(connection):
    return json.loads(connection.recv_bytes(8192))


HEARTBEAT_INTERVAL = 0.2
HEARTBEAT_TIMEOUT = 2.0


def wave_topics(node_id):
    return {
        f"observation/{node_id}/joint_state": "state",
        f"action/{node_id}/joint_cmd": "action",
    }


class WaveSamples:
    def __init__(self):
        self.latest = {}
        self.stamps = {}

    def update(self, kind, message, lifetime, *, since=None, until=None):
        data = message["data"]
        stamp = data["stamp"] if kind == "state" else message["timestamp"]
        q = data["q"]
        if not math.isfinite(stamp) or len(q) != 22 or not all(map(math.isfinite, q)):
            return
        if since is not None and stamp < since:
            return
        if until is not None and stamp > until:
            return
        if kind not in self.latest or stamp > self.latest[kind][0]:
            self.latest[kind] = (stamp, stamp + lifetime, q)

    def positions(self, *, clock_skew=0.0):
        now = time.time()
        positions = {}
        self.stamps = {}
        for kind, (stamp, expiry, q) in self.latest.items():
            if stamp - clock_skew <= now <= expiry:
                positions[kind] = q
                self.stamps[kind] = stamp
        return positions.get("state", []), positions.get("action", [])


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
        self.side = None
        self.closed = False
        self.started = False
        self.pending_sample = False
        self.samples = WaveSamples()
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
                    self.samples.latest = message["sample"]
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
        return self.samples.positions()

    @property
    def recording_stamps(self):
        return self.samples.stamps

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
            self.connection.close()

    def _kill_workers(self):
        # The independent crash supervisor has its own process group.
        with suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)


class WaveTelemetry:
    """Subscribe to joint data without managing the publisher."""

    CLOCK_SKEW = 0.05

    def __init__(self, endpoint, node_id, max_sample_age):
        import msgpack
        import zmq

        if not math.isfinite(max_sample_age) or max_sample_age <= 0:
            raise ValueError("Wave sample age must be finite and positive")
        self.samples = WaveSamples()
        self.topics = {topic.encode(): kind for topic, kind in wave_topics(node_id).items()}
        self.max_sample_age = max_sample_age
        self.unpack = msgpack.unpackb
        self.socket = zmq.Context.instance().socket(zmq.SUB)
        try:
            self.socket.setsockopt(zmq.RCVHWM, 128)
            for topic in self.topics:
                self.socket.subscribe(topic)
            self.socket.connect(endpoint)
        except BaseException:
            self.close()
            raise

    @property
    def recording_stamps(self):
        return self.samples.stamps

    def recording_positions(self):
        latest_stamp = time.time() + self.CLOCK_SKEW
        for _ in range(256):
            if not self.socket.poll(0):
                break
            frames = self.socket.recv_multipart()
            if len(frames) != 2 or frames[0] not in self.topics:
                continue
            try:
                self.samples.update(
                    self.topics[frames[0]], self.unpack(frames[1], raw=False),
                    self.max_sample_age, until=latest_stamp,
                )
            except (KeyError, TypeError, ValueError, OverflowError):
                # Invalid messages cannot supply a fresh sample.
                continue
        return self.samples.positions(clock_skew=self.CLOCK_SKEW)

    def close(self):
        self.socket.close(linger=0)
