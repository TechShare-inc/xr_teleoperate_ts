"""Thor client for the operator-started Wave host. All calls run on the XR loop."""

import socket
import time
from ipaddress import IPv4Address

import msgpack
import zmq

PORT = 5578
BROADCAST = "255.255.255.255"


def discover():
    hosts = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for _ in range(3):
            udp.sendto(b"xr-wave-v1?", (BROADCAST, PORT))
            deadline = time.monotonic() + 0.35
            while time.monotonic() < deadline:
                udp.settimeout(max(0.001, deadline - time.monotonic()))
                try:
                    data, (host, port) = udp.recvfrom(128)
                except TimeoutError:
                    break
                if data == b"xr-wave-v1!" and port == PORT:
                    hosts.add(host)
    if len(hosts) != 1:
        raise RuntimeError(
            f"Found {len(hosts)} Wave hosts. Start ./ts_teleop wave or specify --host IP"
        )
    return hosts.pop()


class RemoteWaveController:
    def __init__(self, host=None):
        host = IPv4Address(host or discover())
        self.socket = zmq.Context.instance().socket(zmq.DEALER)
        self.socket.linger = 0
        self.socket.reconnect_ivl = -1
        self.socket.sndhwm = 8
        self.started = False
        self.pending = 0
        try:
            self.socket.connect(f"tcp://{host}:{PORT}")
            hello = self._call("hello", timeout=3)
            self.start_timeout = hello["start_timeout"]
            self.endpoints = {
                side: (f"tcp://{host}:{port}", node)
                for side, (port, node) in hello["streams"].items()
            }
            print(f"Connected to Wave controller at {host}", flush=True)
        except BaseException:
            self.socket.close()
            raise

    def _send(self, cmd, **fields):
        try:
            self.socket.send(msgpack.packb(dict(cmd=cmd, **fields)), zmq.NOBLOCK)
        except zmq.Again as exc:
            raise RuntimeError("Wave host unreachable or not keeping up") from exc
        self.pending += 1
        self.sent = time.monotonic()

    def _receive(self):
        result = msgpack.unpackb(self.socket.recv(), raw=False)
        self.pending -= 1
        self.received = time.monotonic()
        if "error" in result:
            raise RuntimeError(result["error"])
        return result

    def _call(self, cmd, timeout=1, **fields):
        self._send(cmd, **fields)
        # DEALER replies arrive in order, including outstanding ticks and targets.
        deadline = self.sent + timeout
        while self.pending:
            if not self.socket.poll(max(0, int((deadline - time.monotonic()) * 1000))):
                raise RuntimeError(f"Wave host did not acknowledge {cmd}")
            result = self._receive()
        return result

    def _begin(self, cmd, cancelled=None, **fields):
        self.started = True
        result = self._call(cmd, **fields)
        deadline = time.monotonic() + self.start_timeout
        while result["mode"] == "starting":
            if cancelled and cancelled():
                return
            if time.monotonic() >= deadline:
                raise RuntimeError("Wave hands did not start")
            time.sleep(0.05)
            result = self._call("tick")

    def start(self, cancelled=None):
        self._begin("start", cancelled)

    def replay_start(self, left, right):
        self._begin("replay", left=list(left), right=list(right))

    def replay_target(self, left, right):
        self.tick()
        self._send("target", left=list(left), right=list(right))

    def tick(self):
        if not self.started:
            return
        while self.socket.poll(0):
            self._receive()
        now = time.monotonic()
        if now - self.received > 1:
            raise RuntimeError("Wave host heartbeat lost")
        if now - self.sent >= 0.15:
            self._send("tick")

    def record_start(self, episode_id):
        self._call("record", episode=episode_id)

    def record_stop(self):
        self._call("record", episode=None)

    def close(self):
        if self.socket.closed:
            return
        try:
            if self.started:
                self._call("stop", timeout=4)
        finally:
            self.socket.close()
