"""Identify the H2-Plus left Argus sensor without displaying or saving images."""

import argparse
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np
import yaml

from tools.thor_services import LAUNCHER, SITE, camera_online
from teleimager.image_server import CONFIG_PATH, GStreamerCamera
from teleimager.stereo import configure_stereo


def measure(camera, timeout=45):
    """Mean brightness per eye for each fresh pair, subsampled to limit CPU load."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        previous = camera.stereo.count
        camera._update_frame()
        if camera.stereo.count > previous:
            eyes = np.split(camera.get_bgr_frame(), 2, axis=1)
            yield np.array([eye[::8, ::8].mean() for eye in eyes])


def identify(readings, ids):
    # Ignore the first second while Argus auto-exposure settles.
    baseline = []
    for index, levels in enumerate(readings):
        if index >= 30:
            baseline.append(levels)
        if len(baseline) == 15:
            break
    if len(baseline) < 15:
        raise RuntimeError("Insufficient stereo pairs for setup")
    reference = np.median(baseline, axis=0)
    if min(reference) < 30:
        raise RuntimeError("Scene too dark. Uncover both lenses and use a brighter scene.")

    print("Cover only the robot's LEFT lens (on your right when facing it). Hold until prompted.", flush=True)
    candidate = None
    consecutive = 0
    for levels in readings:
        ratio = levels / reference
        dark = int(np.argmin(ratio))
        if ratio[dark] < 0.25 and 0.65 < ratio[1 - dark] < 1.5:
            consecutive = consecutive + 1 if candidate == dark else 1
            candidate = dark
            if consecutive >= 10:
                break
        else:
            consecutive = 0
    else:
        raise RuntimeError("Could not isolate one covered lens. Retry with an opaque cover.")

    print("Uncover the lens now.", flush=True)
    consecutive = 0
    for levels in readings:
        ratio = levels / reference
        consecutive = consecutive + 1 if np.all((ratio > 0.65) & (ratio < 1.5)) else 0
        if consecutive >= 10:
            return [ids[candidate], ids[1 - candidate]]
    raise RuntimeError("Both lenses did not return to their original brightness.")


def setup(ids, path):
    with open(CONFIG_PATH) as stream:
        head = yaml.safe_load(stream)["head_camera"]
    # Determine physical order before applying any eye-specific correction.
    head.update(stereo_sensors=ids, binocular=True, image_shape=[180, 320], rectification_maps=None)
    configure_stereo(head)
    print(f"Testing Argus sensors {ids}. Leave both lenses uncovered and keep the scene still.", flush=True)
    camera = GStreamerCamera(
        "head_camera", ids[0], head["image_shape"], head["fps"],
        enable_zmq=False, enable_webrtc=True, capture_shape=head["capture_shape"],
        stereo_config=head,
    )
    try:
        ordered = identify(measure(camera), ids)
    finally:
        camera.release()
    print(f"Left {ordered[0]}, right {ordered[1]}. Checking stereo and wrist capture...", flush=True)
    subprocess.run([LAUNCHER, "camera", "--check", "--stereo-sensors", *map(str, ordered)],
                   check=True, timeout=60)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as stream:
        json.dump(ordered, stream)
    os.replace(stream.name, path)
    print(f"Saved left/right IDs {ordered} in {path}. Start cameras with ./ts_teleop camera")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--candidates", type=int, nargs=2, metavar=("A", "B"),
                       help="Unordered Argus pair to test (default 0 1)")
    group.add_argument("--reset", action="store_true", help="Remove saved IDs and restore YAML settings")
    args = parser.parse_args()
    path = SITE / "stereo-sensors.json"
    if args.reset:
        path.unlink(missing_ok=True)
        print("Removed saved stereo override. The next launch uses camera YAML settings.")
        return
    if camera_online():
        parser.error("Exit XR and stop cameras first with ./ts_teleop camera stop")
    try:
        setup(args.candidates or [0, 1], path)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Stereo setup failed. Saved settings unchanged. {exc}") from exc


if __name__ == "__main__":
    main()
