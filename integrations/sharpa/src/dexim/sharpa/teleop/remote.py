"""Operator-started dual Wave service on the trusted robot LAN."""

import math
import socket
import time

import msgpack
import zmq

from dexim.sharpa.network import ADVERTISE, DISCOVER, PORT

BIND = "*"
TIMEOUT = 1.0


def expose_telemetry(configs, *, bind=None):
    """Use the site's ports without rewriting its standalone loopback settings."""
    bind = bind or BIND
    ports = set()
    for config in configs:
        endpoint = config.data_endpoint
        if not config.bind_data or not endpoint.startswith("tcp://"):
            raise ValueError("remote Wave requires TCP publishers in bind mode")
        port = int(endpoint.rsplit(":", 1)[-1])
        if port in ports or port == PORT or not 0 < port <= 65535:
            raise ValueError("remote Wave requires distinct, valid TCP ports")
        ports.add(port)
        config.data_endpoint = f"tcp://{bind}:{port}"
    if len(ports) != 2:
        raise ValueError("remote Wave requires both hands")


def _targets(request):
    targets = {}
    for side in ("left", "right"):
        q = request.get(side)
        if (
            not isinstance(q, list)
            or len(q) != 22
            or not all(type(v) in (int, float) and math.isfinite(v) for v in q)
        ):
            raise ValueError(f"invalid {side} replay target")
        targets[side] = q
    return targets


class Session:
    def __init__(self, configs, nodes, control, check_nodes):
        self.nodes = nodes
        self.control = control
        self.check_nodes = check_nodes
        self.streams = {
            c.sharpa.side: [int(c.data_endpoint.rsplit(":", 1)[1]), c.node_id]
            for c in configs
        }
        self.start_timeout = max(c.control.start_countdown_sec for c in configs) + 5
        self.owner = None
        self.open_hands = False
        self.episode = None
        self.mode = "standby"

    def request_neutral(self, phase):
        for node in self.nodes.values():
            try:
                node.interface.check_neutral()
            except (RuntimeError, ValueError, OSError) as exc:
                raise RuntimeError(
                    f"{node.config.sharpa.side} Wave neutral: {exc}"
                ) from exc
        for node in self.nodes.values():
            node.neutral_reached = False
            node.neutral_phase = phase

    def stop(self):
        before = {side: node.pause_count for side, node in self.nodes.items()}
        self.control.send_multipart([b"control", b"PAUSE"])
        deadline = time.monotonic() + 3
        while any(
            n.pause_count == before[s] or not n.paused for s, n in self.nodes.items()
        ):
            self.check_nodes()
            if time.monotonic() >= deadline:
                raise RuntimeError("Wave pause was not confirmed by both hands")
            time.sleep(0.005)
        for node in self.nodes.values():
            node.replay_target = None
        self.owner = self.episode = None
        self.mode = "standby"
        print("Wave standby. Waiting for XR.", flush=True)

    def check(self):
        self.check_nodes()
        if self.owner is None:
            return
        now = time.monotonic()
        if now - self.last_seen > TIMEOUT:
            print("XR heartbeat lost", flush=True)
            self.stop()
        elif self.mode == "syncing":
            if all(n.tracking_weight is None for n in self.nodes.values()):
                self.mode = "tracking"
        elif self.mode == "starting":
            if self.open_hands and all(n.neutral_reached for n in self.nodes.values()):
                for node in self.nodes.values():
                    node.neutral_phase = None
            if all(n.active for n in self.nodes.values()):
                self.mode = self.requested
                print(f"Wave {self.mode} active", flush=True)
            elif now >= self.deadline:
                self.stop()

    def handle(self, peer, request):
        cmd = request.get("cmd")
        if self.owner is not None and peer != self.owner:
            raise ValueError("another XR session is active")
        if cmd == "hello":
            return {
                "streams": self.streams,
                "start_timeout": self.start_timeout,
                "neutral": True,
                "hold": True,
                "blend": True,
            }
        if cmd in ("start", "replay"):
            if self.owner is not None:
                raise ValueError("Wave already started")
            targets = _targets(request) if cmd == "replay" else {}
            self.open_hands = cmd == "start" and request.get("neutral") is True
            if self.open_hands:
                self.request_neutral("start")
            blend = cmd == "start" and request.get("blend") is True
            for side, node in self.nodes.items():
                node.tracking_weight = 0.0 if blend else None
                node.replay_target = targets.get(side)
            self.owner = peer
            self.requested = "tracking" if cmd == "start" else "replay"
            if blend:
                self.requested = "syncing"
            self.mode = "starting"
            self.deadline = time.monotonic() + self.start_timeout
            self.control.send_multipart([b"control", b"START"])
        elif cmd == "stop":
            if self.owner is not None:
                try:
                    if (
                        self.open_hands
                        and self.mode in ("tracking", "paused", "syncing")
                        and request.get("neutral") is True
                    ):
                        self.request_neutral("stop")
                        deadline = time.monotonic() + 1.5
                        while not all(n.neutral_reached for n in self.nodes.values()):
                            self.check_nodes()
                            if time.monotonic() >= deadline:
                                raise RuntimeError("Wave neutral command timed out")
                            time.sleep(0.005)
                finally:
                    self.stop()
        elif self.owner is None:
            raise ValueError("Wave session ended, start again")
        elif (cmd, self.mode) in (("pause", "tracking"), ("resume", "paused")):
            if self.episode is not None:
                raise ValueError("Stop recording before pausing Wave tracking")
            self.mode = "paused" if cmd == "pause" else "tracking"
            if cmd == "resume" and request.get("blend") is True:
                self.mode = "syncing"
            for node in self.nodes.values():
                node.tracking_weight = None if self.mode == "tracking" else 0.0
        elif cmd == "blend" and self.mode == "syncing":
            weight = request.get("weight")
            if type(weight) not in (float, int) or not 0 <= weight <= 1:
                raise ValueError("Invalid tracking weight")
            for node in self.nodes.values():
                node.tracking_weight = weight
        elif cmd == "target" and self.mode == "replay":
            for side, q in _targets(request).items():
                self.nodes[side].replay_target = q
        elif cmd == "record" and self.mode == "tracking":
            episode = request.get("episode")
            if episode is not None and (not isinstance(episode, str) or not episode):
                raise ValueError("invalid episode ID")
            self.episode = episode
            print(f"XR recording: {episode or 'off'}", flush=True)
        elif cmd != "tick":
            raise ValueError("command unavailable in current Wave mode")
        self.last_seen = time.monotonic()
        return {"mode": self.mode, "episode": self.episode}


def serve(configs, nodes, control, check_nodes):
    bind = configs[0].data_endpoint.split("://")[1].rsplit(":", 1)[0]
    session = Session(configs, nodes, control, check_nodes)
    ctx = zmq.Context.instance()
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp,
        ctx.socket(zmq.ROUTER) as router,
    ):
        udp.bind(("" if bind == "*" else bind, PORT))
        udp.setblocking(False)
        router.linger = 0
        router.maxmsgsize = 8192
        router.bind(f"tcp://{bind}:{PORT}")
        print(f"Wave ready on port {PORT}. Waiting for XR.", flush=True)
        while True:
            session.check()
            try:
                data, addr = udp.recvfrom(128)
                if data == DISCOVER:
                    udp.sendto(ADVERTISE, addr)
            except BlockingIOError:
                pass
            if not router.poll(5):
                continue
            frames = router.recv_multipart()
            if len(frames) != 2:
                continue
            peer, data = frames
            try:
                request = msgpack.unpackb(data, raw=False)
                if not isinstance(request, dict):
                    continue
                reply = session.handle(peer, request)
            except (
                ValueError,
                TypeError,
                OverflowError,
                msgpack.UnpackException,
            ) as exc:
                reply = {"error": str(exc)}
            router.send_multipart([peer, msgpack.packb(reply, use_bin_type=True)])
