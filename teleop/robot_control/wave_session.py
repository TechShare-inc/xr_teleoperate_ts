"""Local Wave lifecycle and read-only telemetry for an independent Wave host."""

import json
import math
import os
import platform
import shutil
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
# Allow blocking H2 mode selection and DDS setup only before the first start.
STARTUP_HEARTBEAT_TIMEOUT = 15.0


def wave_topics(node_id):
    return {
        f"observation/{node_id}/joint_state": "state",
        f"action/{node_id}/joint_cmd": "action",
    }


class WaveSamples:
    def __init__(self):
        self.latest = {}
        self.stamps = {}

    def update(self, kind, message, lifetime, *, until=math.inf, since=-math.inf):
        data = message["data"]
        stamp = data["stamp"] if kind == "state" else message["timestamp"]
        q = data["q"]
        if not math.isfinite(stamp) or len(q) != 22 or not all(map(math.isfinite, q)):
            return
        if not since <= stamp <= until:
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
    def __init__(self, python, config, *, simulation=False, service="wave_service.py",
                 service_args=(), env=None):
        command = [python, str(Path(__file__).with_name(service)), str(config), *service_args]
        if simulation:
            command.append("--mock-only")
        parent, child = socket.socketpair()
        with parent, child:
            self.process = subprocess.Popen(
                [*command, "--fd", str(child.fileno())],
                pass_fds=(child.fileno(),),
                start_new_session=True,
                env=env,
            )
            self.connection = Connection(parent.detach())
        self.side = None
        self.closed = False
        self.shutdown_confirmed = False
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
                if message.get("closed"):
                    self.shutdown_confirmed = True
                if "error" in message:
                    raise RuntimeError(f"Wave: {message['error']}")
                self._receive_update(message)
            self._send_heartbeat(time.monotonic())
        except (EOFError, OSError) as exc:
            raise RuntimeError("Wave service closed unexpectedly") from exc
        if self.process.poll() is not None:
            raise RuntimeError(f"Wave service exited ({self.process.returncode})")

    def _receive_update(self, message):
        if "ready" in message:
            self.side = message["ready"]
        if "sample" in message:
            self.samples.latest = message["sample"]
            self.pending_sample = False

    def wait_ready(self, cancelled, timeout):
        deadline = time.monotonic() + timeout
        while self.side is None and not cancelled():
            self.check()
            if self.side is not None:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("Local Wave service did not reach standby")
            time.sleep(0.02)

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
        """Return whether the service confirmed shutdown and exited normally."""
        if self.closed:
            return self.shutdown_confirmed and self.process.returncode == 0
        self.closed = True
        try:
            if self.process.poll() is None:
                try:
                    send_message(self.connection, command="shutdown")
                except OSError:
                    pass
            deadline = time.monotonic() + 15
            while not self.shutdown_confirmed and time.monotonic() < deadline:
                try:
                    if not self.connection.poll(0.1):
                        continue
                    result = receive_message(self.connection)
                except (EOFError, OSError):
                    break
                self.shutdown_confirmed = bool(result.get("closed"))
            self.process.wait(timeout=max(0, deadline - time.monotonic()))
            if not self.shutdown_confirmed:
                self._kill_workers()
                raise RuntimeError("Wave shutdown was not confirmed. See Wave service logs.")
            return self.process.returncode == 0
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


class SharpaXRSession(WaveSession):
    def __init__(self, python, sdk_root, sides, input_mode, *, simulation=False):
        self.hand_samples = {side: WaveSamples() for side in sides}
        self.input_mode = input_mode
        self.last_xr_poll = None
        self.xr_seen = False
        self.tracking = False
        env = dict(os.environ)
        # A shared Conda environment may point at a different worktree.
        source = Path(__file__).resolve().parents[2] / "integrations/sharpa/src"
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(source), env.get("PYTHONPATH"))))
        libraries = str(Path(sdk_root).resolve() / "lib")
        if env.get("LD_LIBRARY_PATH"):
            libraries += os.pathsep + env["LD_LIBRARY_PATH"]
        env["LD_LIBRARY_PATH"] = libraries
        if not simulation and platform.machine() == "aarch64":
            executable = Path(shutil.which(python) or python).absolute()
            compat = str(executable.parent.parent / "lib/libstdc++fs-wave.so")
            preload = env.get("LD_PRELOAD", "")
            if Path(compat).is_file() and compat not in preload.replace(":", " ").split():
                env["LD_PRELOAD"] = f"{compat}:{preload}" if preload else compat
        super().__init__(
            python, sdk_root, simulation=simulation, service="sharpa_xr_service.py",
            service_args=("--mode", input_mode, "--sides", ",".join(sides)), env=env,
        )

    def _receive_update(self, message):
        if message.get("tracking"):
            self.tracking = True
        if "hands" in message:
            for side, sample in message["hands"].items():
                self.hand_samples[side].latest = sample
            self.pending_sample = False
        super()._receive_update(message)

    def take_xr_event(self, ready):
        # TeleVuer sets this flag after writing a complete motion event.
        # Use the previous poll as a conservative lower bound on capture time.
        now = time.monotonic()
        with ready.get_lock():
            fresh = ready.value
            ready.value = False
        stamp = self.last_xr_poll
        self.last_xr_poll = now
        if fresh and stamp is not None:
            self.xr_seen = True
            return stamp
        return None

    def set_paused(self, paused):
        send_message(self.connection, command="pause" if paused else "resume")
        self.xr_seen = False
        self.tracking = False
        self.last_xr_poll = None

    def update(self, data, stamp, *, weight=1.0):
        if stamp is None:
            return
        if self.input_mode == "controller":
            # TeleVuer reports 10 at rest and 0 at full trigger pull.
            values = {
                side: 1.0 - getattr(data, f"{side}_ctrl_triggerValue") / 10.0
                for side in self.hand_samples
            }
        else:
            values = {side: getattr(data, f"{side}_hand_pos").tolist() for side in self.hand_samples}
        try:
            send_message(self.connection, command="xr", stamp=stamp, values=values, weight=weight)
        except ValueError as exc:
            raise RuntimeError("invalid XR hand input") from exc

    def recording_by_side(self):
        if not self.pending_sample:
            send_message(self.connection, command="sample")
            self.pending_sample = True
        return {side: samples.positions() for side, samples in self.hand_samples.items()}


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
