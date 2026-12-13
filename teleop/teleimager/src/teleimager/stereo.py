"""Pair two Argus appsinks in one pipeline's running-time domain."""

import logging
import time

import cv2
import numpy as np

logger = logging.getLogger(__name__)


def configure_stereo(head):
    """Resolve per-eye YAML dimensions into the wire format once, after preset selection."""
    if head.get("type") != "gstreamer" or head.get("source") != "argus":
        raise ValueError("Stereo head capture requires GStreamer Argus")
    sensors = head.get("stereo_sensors")
    if (not isinstance(sensors, list) or len(sensors) != 2
            or any(type(i) is not int or i < 0 for i in sensors) or sensors[0] == sensors[1]):
        raise ValueError("Set stereo_sensors to two distinct nonnegative Argus IDs [left, right]")
    height, width = head["image_shape"]
    if min(height, width) <= 0 or height % 2 or width % 4:
        raise ValueError("Stereo requires even height and per-eye width divisible by four")
    fps = head.get("fps", 30)
    skew = head.get("max_skew_ms", 5)
    if type(fps) is not int or fps <= 0:
        raise ValueError("Stereo fps must be a positive integer")
    if type(skew) not in (int, float) or not 0 < skew < 500 / fps:
        raise ValueError("max_skew_ms must be positive and below half a frame interval")
    head.setdefault("capture_shape", [height, width])
    head["image_shape"] = [height, 2 * width]


class StereoCapture:
    def __init__(self, config, gst):
        self.gst = gst
        self.ids = config["stereo_sensors"]
        self.limit = int(config.get("max_skew_ms", 5) * 1_000_000)
        self.pending = [None, None]
        self.last_pts = [-1, -1]
        self.dropped = [0, 0]
        self.count = self.peak = 0
        self.start = self.last_pair = None
        self.maps = []
        path = config.get("rectification_maps")
        if path:
            height, width = config["image_shape"]
            with np.load(path, allow_pickle=False) as data:
                for eye in ("left", "right"):
                    coords = data[eye]
                    if (coords.shape != (height, width // 2, 2) or coords.dtype != np.float32
                            or not np.isfinite(coords).all()):
                        raise ValueError(f"Invalid {eye} rectification map for selected preset")
                    self.maps.append(coords)
        else:
            logger.warning("No stereo rectification maps. Check camera alignment before VR use.")

    def pull(self, sinks):
        # Keep at most one pending sample per eye. Never block indefinitely
        # chasing a missing or consistently out-of-phase sensor.
        gst = self.gst
        if self.last_pair is None:
            self.last_pair = time.monotonic()
        for _ in range(6):
            if time.monotonic() - self.last_pair > (1 if self.count else 10):
                raise RuntimeError(f"No fresh stereo pair for Argus {self.ids}, "
                                   f"last running times (ns)={self.last_pts}, drops={self.dropped}")
            for i, sink in enumerate(sinks):
                if self.pending[i] is not None:
                    continue
                sample = sink.emit("try-pull-sample", gst.SECOND // 10)
                if sample is None:
                    return None
                pts = sample.get_buffer().pts
                if pts == gst.CLOCK_TIME_NONE:
                    raise RuntimeError(f"Missing timestamp for Argus {self.ids[i]}")
                stamp = sample.get_segment().to_running_time(gst.Format.TIME, pts)
                if stamp == gst.CLOCK_TIME_NONE:
                    raise RuntimeError("Stereo timestamp outside pipeline segment")
                if stamp <= self.last_pts[i]:
                    self.dropped[i] += 1
                    return None
                self.last_pts[i] = stamp
                self.pending[i] = sample

            delta = self.last_pts[0] - self.last_pts[1]
            if abs(delta) <= self.limit:
                break
            older = 0 if delta < 0 else 1
            self.pending[older] = None
            self.dropped[older] += 1
        else:
            return None

        pair, self.pending = self.pending, [None, None]
        self.last_pair = time.monotonic()
        self.count += 1
        if self.count == 1:
            self.start = self.last_pair
        self.peak = max(self.peak, abs(delta))
        if self.count == 30 or self.count % 300 == 0:
            logger.info("Stereo L/R %s, %.1f pairs/s, peak skew %.2f ms, drops %s",
                        self.ids, (self.count - 1) / max(self.last_pair - self.start, 1e-9),
                        self.peak / 1e6, self.dropped)
        return pair

    def pack(self, eyes):
        if self.maps:
            eyes = [cv2.remap(image, coords, None, cv2.INTER_LINEAR)
                    for image, coords in zip(eyes, self.maps)]
        return np.concatenate(eyes, axis=1)
