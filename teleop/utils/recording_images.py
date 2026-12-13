"""Camera channel mapping shared by XR and the recording diagnostic."""

import math


STEREO_CHANNELS = {
    "color_0": "Head left", "color_1": "Head right",
    "color_2": "Left wrist", "color_3": "Right wrist",
}


def recording_images(camera_config, head, left, right):
    """Keep color indices stable even when a camera misses a frame."""
    binocular = camera_config["head_camera"]["binocular"]
    colors, timestamps, missing = {}, {}, []
    for camera, frame, index in (
        ("head_camera", head, 0),
        ("left_wrist_camera", left, 2 if binocular else 1),
        ("right_wrist_camera", right, 3 if binocular else 2),
    ):
        if not camera_config[camera]["enable_zmq"]:
            continue
        split = camera == "head_camera" and binocular
        # TeleImager provides immutable JPEGs paired with their receipt timestamps.
        if frame is not None and not split and hasattr(frame, "jpg"):
            if not frame.jpg:
                missing.append(camera)
                continue
            views = (frame.jpg,)
        else:
            image = frame.bgr if frame is not None else None
            if image is None or not image.size:
                missing.append(camera)
                continue
            if split:
                expected = camera_config[camera].get("image_shape")
                if isinstance(expected, (list, tuple)) and (
                    image.shape[1] % 2 or tuple(image.shape[:2]) != tuple(expected)
                ):
                    missing.append(camera)
                    continue
                half = image.shape[1] // 2
                views = (image[:, :half], image[:, half:])
            else:
                views = (image,)
        stamp = getattr(frame, "timestamp", None)
        for offset, view in enumerate(views):
            key = f"color_{index + offset}"
            colors[key] = view
            if isinstance(stamp, (float, int)) and math.isfinite(stamp):
                timestamps[key] = float(stamp)
    return colors, timestamps, missing
