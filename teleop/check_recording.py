"""Exercise Thor camera subscriptions and the real episode writer without DDS or XR."""

import json
import os
import tempfile
import time
from pathlib import Path

import cv2
from teleimager.image_client import ImageClient

from teleop.utils.episode_writer import EpisodeWriter


def check(client, directory, count=150):
    readers = (
        client.get_head_frame,
        client.get_left_wrist_frame,
        client.get_right_wrist_frame,
    )
    deadline = time.monotonic() + 5
    while not all(read().jpg for read in readers):
        if time.monotonic() >= deadline:
            raise RuntimeError(
                "Missing camera stream. Start ./ts_teleop camera on Thor."
            )
        time.sleep(0.05)

    writer = EpisodeWriter(directory, rerun_log=False)
    peak = 0
    try:
        if not writer.create_episode():
            raise RuntimeError(writer.error)
        start = time.monotonic()
        for index in range(count):
            time.sleep(max(0, start + index / 30 - time.monotonic()))
            frames = {f"color_{i}": read() for i, read in enumerate(readers)}
            for name, frame in frames.items():
                if not frame.jpg:
                    raise RuntimeError(f"{name} stalled at frame {index}")
            if not writer.add_item(
                {name: frame.jpg for name, frame in frames.items()},
                timestamp=time.time(),
                camera_timestamps={
                    name: frame.timestamp for name, frame in frames.items()
                },
            ):
                raise RuntimeError(writer.error or "Cannot enqueue frame")
            peak = max(peak, writer.item_data_queue.qsize())
    finally:
        writer.close()
    if writer.error:
        raise RuntimeError(writer.error)
    elapsed = time.monotonic() - start
    data = json.loads(Path(writer.json_path).read_text())["data"]
    if len(data) != count:
        raise RuntimeError(f"Saved {len(data)} of {count} frame sets")
    for name, relative in data[-1]["colors"].items():
        image = cv2.imread(str(Path(writer.episode_dir) / relative))
        if image is None:
            raise RuntimeError(f"Cannot decode {relative}")
        unique = len({frame["camera_timestamps"][name] for frame in data})
        print(f"{name} {image.shape[1]}x{image.shape[0]}, {unique} distinct timestamps")
    print(
        f"Saved {count} frame sets in {elapsed:.2f}s, peak queue {peak}/{writer.item_data_queue.maxsize}"
    )


def main():
    root = Path("teleop/utils/data")
    root.mkdir(parents=True, exist_ok=True)
    client = ImageClient(host=os.getenv("TS_THOR_IP", "192.168.123.164"))
    try:
        with tempfile.TemporaryDirectory(dir=root) as directory:
            check(client, directory)
    finally:
        client.close()


if __name__ == "__main__":
    main()
