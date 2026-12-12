"""Thor client for the operator-started Wave host. All calls run on the XR loop."""

import socket
import time
from ipaddress import IPv4Address

import msgpack
import zmq

from integrations.sharpa.src.dexim.sharpa.network import (
    ADVERTISE,
    DISCOVER,
    LOOKUP,
    PORT,
    RELAY_PORT,
)

BROADCAST = "192.168.125.255"


def registered_host():
    """None means no local relay. An empty string means it is waiting."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as local:
        local.settimeout(0.15)
        local.connect(("127.0.0.1", RELAY_PORT))
        local.send(LOOKUP)
        try:
            result = local.recv(64)
        except ConnectionRefusedError:
            return None
        except TimeoutError:
            # The relay can be busy installing SNAT rules for a new peer.
            return ""
        return "" if result == b"waiting" else str(IPv4Address(result.decode()))


def discover(cancelled=None):
    hosts = set()
    target = registered_host()
    managed = target is not None
    if managed:
        print("Waiting for the registered Wave service on Thor's relay...", flush=True)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        # Registration precedes the SDK. Only the ready service answers.
        deadline = time.monotonic() + (90 if managed else 1.05)
        while time.monotonic() < deadline:
            if cancelled and cancelled():
                raise KeyboardInterrupt
            if managed and not target:
                time.sleep(0.35)
            else:
                udp.sendto(DISCOVER, (target or BROADCAST, PORT))
                until = time.monotonic() + 0.35
                while time.monotonic() < until:
                    udp.settimeout(max(0.001, until - time.monotonic()))
                    try:
                        data, (host, port) = udp.recvfrom(128)
                    except TimeoutError:
                        break
                    if data == ADVERTISE and port == PORT:
                        if host == target:
                            return host
                        if not managed:
                            hosts.add(host)
            if managed:
                target = registered_host()
                if target is None:
                    raise RuntimeError("Thor relay disconnected during Wave discovery. Restart the session.")
    if managed:
        raise RuntimeError(
            "Wave host not ready. Check ./ts_teleop wave on the Host PC."
        )
    if len(hosts) != 1:
        raise RuntimeError(
            f"Found {len(hosts)} Wave hosts. Start ./ts_teleop wave or specify --host IP"
        )
    return hosts.pop()


class RemoteWaveController:
    def __init__(self, host=None, cancelled=None):
        host = IPv4Address(host or discover(cancelled))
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
            self.supports_neutral = hello.get("neutral", False)
            self.supports_blend = hello.get("blend", False)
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
        self.mode = result.get("mode")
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

    def start(self, cancelled=None, *, neutral=False, blend=False):
        if neutral and not self.supports_neutral:
            raise RuntimeError("Update the Host PC Wave service for --wave-neutral")
        if blend and not self.supports_blend:
            raise RuntimeError("Update the Host PC Wave service for smooth tracking")
        self._begin("start", cancelled, neutral=neutral, blend=blend)

    def replay_start(self, left, right, cancelled=None):
        self._begin("replay", cancelled, left=list(left), right=list(right))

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

    def set_paused(self, paused, *, blend=False):
        expected = "paused" if paused else "tracking"
        if not paused and blend:
            expected = "syncing"
        if self._call("pause" if paused else "resume", blend=blend).get("mode") != expected:
            raise RuntimeError(f"Wave host did not confirm {expected}")

    def blend(self, weight):
        """Send XR progress without blocking the arm loop on a round trip."""
        self._send("blend", weight=weight)

    def standby(self, *, neutral=False) -> bool:
        """Stop both hands, retaining the connection for another live start."""
        if not self.started:
            return False
        reply = self._call("stop", timeout=6 if neutral else 4, neutral=neutral)
        if reply.get("mode") != "standby":
            raise RuntimeError("Wave host did not confirm standby")
        self.started = False
        return True

    def close(self, *, neutral=False) -> bool:
        if self.socket.closed:
            return False
        try:
            return self.standby(neutral=neutral)
        finally:
            self.socket.close()
