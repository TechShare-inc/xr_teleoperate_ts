"""Read-only telemetry for an independent Wave host."""

import math
import time


def wave_topics(node_id):
    return {
        f"observation/{node_id}/joint_state": "state",
        f"action/{node_id}/joint_cmd": "action",
    }


class WaveSamples:
    def __init__(self):
        self.latest = {}
        self.stamps = {}

    def update(self, kind, message, lifetime, *, until):
        data = message["data"]
        stamp = data["stamp"] if kind == "state" else message["timestamp"]
        q = data["q"]
        if not math.isfinite(stamp) or len(q) != 22 or not all(map(math.isfinite, q)):
            return
        if stamp > until:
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
