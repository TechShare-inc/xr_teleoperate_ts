"""XR-side lifecycle for a Wave service running in its own Python environment."""

import json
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
        self.started = False
        self.pending_sample = False
        self.sample = {}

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
        except (EOFError, ConnectionResetError) as exc:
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
        now = time.time()
        positions = {}
        for kind, (stamp, expiry, q) in self.sample.items():
            if stamp <= now <= expiry:
                positions[kind] = q
        return positions.get("state", []), positions.get("action", [])

    def close(self):
        try:
            if self.process.poll() is None:
                try:
                    send_message(self.connection, command="shutdown")
                except (BrokenPipeError, ConnectionResetError):
                    pass
            deadline = time.monotonic() + 15
            result = {}
            while time.monotonic() < deadline:
                if not self.connection.poll(0.1):
                    continue
                try:
                    result = receive_message(self.connection)
                except (EOFError, ConnectionResetError):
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
