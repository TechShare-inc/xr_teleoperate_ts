"""Camera streaming regressions. No physical devices or public network binds."""

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

zmq = pytest.importorskip("zmq")


@pytest.fixture
def client(monkeypatch):
    src = Path(__file__).resolve().parents[1] / "teleop/teleimager/src"
    monkeypatch.syspath_prepend(str(src))
    try:
        import cv2  # noqa: F401
    except ImportError:
        # The independent Wave test environment has no image dependencies.
        monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace())
    from teleimager import image_client

    return image_client


def wait_frame(sub, publish):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        publish()
        time.sleep(0.015)
        frame = sub.recv()
        if frame.bgr is not None:
            return frame
    pytest.fail("no decoded camera frame")


def test_disconnect_clears_bgr_and_recovery_gets_new_timestamp(client, monkeypatch):
    with zmq.Context() as ctx, ctx.socket(zmq.PUB) as pub:
        port = pub.bind_to_random_port("tcp://127.0.0.1")
        sub = client.ZMQ_SubscriberThread("127.0.0.1", port, ctx, request_bgr=True)
        monkeypatch.setattr(
            sub, "_decode_image", lambda jpg: np.frombuffer(jpg, np.uint8)
        )
        sub.start()
        try:
            start = time.time()
            first = wait_frame(sub, lambda: pub.send(b"a"))
            assert start <= first.timestamp <= time.time()
            assert first.jpg == first.bgr.tobytes() == b"a"
            time.sleep(0.3)
            missing = sub.recv()
            assert missing.bgr is missing.jpg is missing.timestamp is None
            second = wait_frame(sub, lambda: pub.send(b"b"))
            assert second.jpg == second.bgr.tobytes() == b"b"
            assert second.timestamp > first.timestamp
        finally:
            sub.stop()


@pytest.mark.parametrize("capture_shape", [None, (96, 128)])
def test_gstreamer_wrist_stall(client, monkeypatch, capture_shape):
    """Feed a synthetic UYVY source through the actual camera and JPEG pipeline."""
    pytest.importorskip("aiortc")
    gi = pytest.importorskip("gi")
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    from teleimager.image_server import GStreamerCamera, ImageServer

    Gst.init(None)
    if not Gst.ElementFactory.find("videotestsrc"):
        pytest.skip("GStreamer test source unavailable")
    parse = Gst.parse_launch

    def synthetic(pipeline):
        source, rest = pipeline.split(" ! ", 1)
        assert source == "v4l2src device=/dev/video2"
        if capture_shape:
            assert "format=UYVY,width=128,height=96,framerate=30/1 ! videoscale" in rest
        else:
            assert "videoscale" not in rest
        return parse("videotestsrc is-live=true ! " + rest)

    monkeypatch.setattr(Gst, "parse_launch", synthetic)
    camera = GStreamerCamera(
        "left_wrist_camera", 2, (48, 64), 30, source="v4l2", warmup_frames=1,
        capture_shape=capture_shape,
    )
    try:
        camera._update_frame()
        assert camera.get_jpeg_bytes() is None
        with zmq.Context() as ctx:
            server = ImageServer.__new__(ImageServer)
            server._stop_event = threading.Event()
            ready = threading.Event()

            def publish():
                with ctx.socket(zmq.PUB) as stream:
                    camera._zmq_port = stream.bind_to_random_port("tcp://127.0.0.1")
                    server._zmq_publisher_manager = SimpleNamespace(
                        publish=lambda jpg, _: stream.send(jpg)
                    )
                    ready.set()
                    server._zmq_pub("left_wrist_camera", camera)

            thread = threading.Thread(target=publish)
            thread.start()
            try:
                assert ready.wait(2)
                sub = client.ZMQ_SubscriberThread(
                    "127.0.0.1", camera.get_zmq_port(), ctx, request_bgr=True
                )
                sub.start()
                try:
                    frame = wait_frame(sub, camera._update_frame)
                    assert frame.bgr.shape == (48, 64, 3)
                    assert frame.timestamp is not None
                    time.sleep(0.35)
                    assert thread.is_alive()
                    assert sub.recv().bgr is None
                finally:
                    sub.stop()
            finally:
                server._stop_event.set()
                thread.join(timeout=2)
    finally:
        camera.release()


def test_live_request_never_reads_cache(client, monkeypatch):
    from unittest.mock import Mock

    cache = Mock(return_value={"old": True})
    monkeypatch.setattr(client, "get_local_config", cache)
    request = client.ZMQ_Requester.__new__(client.ZMQ_Requester)
    request._host, request._port = "localhost", 60000
    request._socket = Mock()
    request._poller = Mock()
    request._poller.poll.return_value = []
    assert request.request(allow_cached=False) is None
    cache.assert_not_called()
    assert request.request() == {"old": True}


def test_missing_camera_streams(client):
    camera = client.ImageClient.__new__(client.ImageClient)
    camera._cam_config = {
        "head_camera": {"enable_zmq": True},
        "left_wrist_camera": {"enable_zmq": True},
        "right_wrist_camera": {"enable_zmq": False},
    }
    camera.get_head_frame = lambda: SimpleNamespace(jpg=b"jpeg")
    camera.get_left_wrist_frame = lambda: SimpleNamespace(jpg=None)
    assert camera.missing_streams() == ["left_wrist_camera"]


def test_wrist_timeout_includes_warmup_progress(client, monkeypatch):
    from unittest.mock import Mock

    pytest.importorskip("aiortc")
    from teleimager.image_server import GStreamerCamera, ImageServer

    camera = Mock(spec=GStreamerCamera)
    from teleimager import image_server
    monkeypatch.setattr(image_server, "time", Mock(monotonic=Mock(side_effect=[0, 0, 15])))
    camera._warmup_total, camera._warmup_frames = 90, 19
    camera.wait_until_ready.return_value = False
    server = ImageServer.__new__(ImageServer)
    server._cameras = {"left_wrist_camera": camera}
    server._isaacsim_enable = False
    server._publisher_threads = []
    server._stop_event = threading.Event()
    server._update_frames = Mock()
    server._clean_up = Mock()
    with pytest.raises(RuntimeError, match="left_wrist_camera.*15s.*71/90"):
        server.start()
    camera.wait_until_ready.assert_called_once_with(timeout=0.1)
    server._clean_up.assert_called_once()


@pytest.mark.parametrize("action", ["interrupt", "fault", "check"])
def test_camera_startup_without_publishers(client, action):
    from unittest.mock import Mock

    pytest.importorskip("aiortc")
    from teleimager.image_server import ImageServer

    server = ImageServer.__new__(ImageServer)
    camera = Mock()
    camera.get_fps.return_value = 30
    server._cameras = {"head_camera": camera}
    server._isaacsim_enable = False
    server._publisher_threads = []
    server._stop_event = threading.Event()
    server._start_publishers = Mock()
    server._clean_up = Mock()
    if action == "fault":
        camera._update_frame.side_effect = RuntimeError("No frames received for head_camera")
        camera.wait_until_ready.side_effect = lambda timeout: server._stop_event.wait(timeout)
        with pytest.raises(RuntimeError, match="No frames received for head_camera"):
            server.start()
    else:
        if action == "interrupt":
            camera.wait_until_ready.side_effect = lambda timeout: server.stop()
            assert not server.start()
        else:
            camera.wait_until_ready.return_value = True
            assert server.start(check_only=True)
            server.stop()
        server.wait()
    for thread in server._publisher_threads:
        thread.join(1)
        assert not thread.is_alive()
    server._clean_up.assert_called_once()
    server._start_publishers.assert_not_called()


@pytest.mark.parametrize("env, flag, head, wrist", [
    (None, None, [720, 1280], [768, 960]),
    ("low", None, [540, 960], [512, 640]),
    ("low", "native", [1080, 1920], [1536, 1920]),
    ("native", "balanced", [720, 1280], [768, 960]),
])
def test_camera_preset(client, monkeypatch, env, flag, head, wrist):
    from unittest.mock import Mock

    pytest.importorskip("aiortc")
    from teleimager import image_server

    monkeypatch.delenv("TS_CAMERA_PRESET", raising=False)
    if env:
        monkeypatch.setenv("TS_CAMERA_PRESET", env)
    argv = ["camera", "--check", "--no-affinity"]
    if flag:
        argv.extend(["--preset", flag])
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(image_server.signal, "signal", Mock())
    server = Mock()
    monkeypatch.setattr(image_server, "ImageServer", server)
    image_server.main()
    server.return_value.start.assert_called_once_with(check_only=True)
    config = server.call_args.args[0]
    assert config["head_camera"]["image_shape"] == head
    assert config["head_camera"]["capture_shape"] == [1080, 1920]
    for side in ("left", "right"):
        camera = config[side + "_wrist_camera"]
        assert camera["image_shape"] == wrist
        assert camera["capture_shape"] == [1536, 1920]


@pytest.mark.parametrize("preset,expected", [
    ("native", [1080, 3840]), ("balanced", [720, 2560]), ("low", [540, 1920]),
])
def test_stereo_preset(client, preset, expected):
    pytest.importorskip("aiortc")
    from teleimager.image_server import apply_camera_preset

    head = dict(type="gstreamer", source="argus", binocular=True, stereo_sensors=[4, 2],
                fps=30, capture_shape=[1080, 1920], image_shape=[720, 1280], low_shape=[540, 960])
    apply_camera_preset({"head_camera": head}, preset)
    assert head["image_shape"] == expected
    assert head["capture_shape"] == [1080, 1920]


@pytest.mark.parametrize("ids", [None, [1], [1, 1], [-1, 2], [0, True]])
def test_invalid_stereo_mapping(client, ids):
    from teleimager.stereo import configure_stereo

    with pytest.raises(ValueError, match="stereo_sensors"):
        configure_stereo(dict(type="gstreamer", source="argus", stereo_sensors=ids))


def test_stereo_pairing(client):
    from teleimager.stereo import StereoCapture

    gst = SimpleNamespace(SECOND=10**9, CLOCK_TIME_NONE=-1, Format=SimpleNamespace(TIME=3))
    capture = StereoCapture({"stereo_sensors": [4, 2]}, gst)

    def sink(*times):
        stamps = iter(times)

        def pull(*args):
            stamp = next(stamps, None)
            if stamp is None:
                return None
            return SimpleNamespace(
                get_buffer=lambda: SimpleNamespace(pts=stamp * 10**6),
                get_segment=lambda: SimpleNamespace(to_running_time=lambda fmt, pts: pts),
            )
        return SimpleNamespace(emit=pull)

    sinks = sink(1, 34, 34, 67), sink(39, 70)
    assert capture.pull(sinks)
    assert capture.dropped == [1, 0]
    assert capture.peak == 5 * 10**6
    assert capture.pull(sinks) is None  # duplicate left timestamp
    assert capture.pull(sinks)
    assert capture.count == 2
    assert capture.pull((sink(100), sink())) is None
    capture.last_pair -= 2
    with pytest.raises(RuntimeError, match="No fresh stereo pair"):
        capture.pull(sinks)


def test_dual_argus_pipeline(client, monkeypatch):
    pytest.importorskip("aiortc")
    gi = pytest.importorskip("gi")
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    import cv2
    from teleimager.image_server import GStreamerCamera
    from teleop.utils.recording_images import recording_images

    Gst.init(None)
    if not Gst.ElementFactory.find("videotestsrc"):
        pytest.skip("GStreamer test source unavailable")
    parse = Gst.parse_launch

    def synthetic(pipeline):
        for sensor, pattern in [(4, "red"), (2, "blue")]:
            prefix = (f"nvarguscamerasrc sensor-id={sensor} ! video/x-raw(memory:NVMM),"
                      "width=128,height=96,framerate=30/1 ! nvvidconv ! ")
            assert prefix in pipeline
            pipeline = pipeline.replace(prefix, f"videotestsrc is-live=true pattern={pattern} ! ")
        assert pipeline.count("format=RGBA,width=64,height=48") == 2
        return parse(pipeline)

    monkeypatch.setattr(Gst, "parse_launch", synthetic)
    head = dict(stereo_sensors=[4, 2], image_shape=[48, 128], binocular=True, enable_zmq=True)
    camera = GStreamerCamera("head_camera", 0, head["image_shape"], 30, enable_webrtc=True,
                             capture_shape=[96, 128], stereo_config=head)
    try:
        for _ in range(30):
            camera._update_frame()
        assert camera.wait_until_ready(0)
        bgr = camera.get_bgr_frame()
        assert bgr.shape == (48, 128, 3)
        assert bgr[0, 0, 2] > 240 and bgr[0, -1, 0] > 240
        decoded = cv2.imdecode(np.frombuffer(camera.get_jpeg_bytes(), np.uint8), 1)
        wrist = SimpleNamespace(jpg=b"wrist", timestamp=3)
        colors, stamps, missing = recording_images(
            dict(head_camera=head, left_wrist_camera=head, right_wrist_camera=head),
            SimpleNamespace(bgr=decoded, timestamp=2), wrist, wrist,
        )
        assert not missing
        assert colors["color_0"][0, 0, 2] > 240 and colors["color_1"][24, 32, 0] > 240
        assert stamps == dict(color_0=2, color_1=2, color_2=3, color_3=3)
    finally:
        camera.release()
    assert camera.pipeline is camera.sink is camera.right_sink is None


def test_stereo_cli(client, monkeypatch):
    from unittest.mock import Mock

    pytest.importorskip("aiortc")
    from teleimager import image_server

    monkeypatch.setattr(sys, "argv", ["camera", "--check", "--no-affinity", "--preset", "low",
                                     "--stereo-sensors", "4", "2"])
    monkeypatch.setattr(image_server.signal, "signal", Mock())
    server = Mock()
    monkeypatch.setattr(image_server, "ImageServer", server)
    image_server.main()
    config = server.call_args.args[0]
    assert config["head_camera"]["binocular"] is True
    assert config["head_camera"]["stereo_sensors"] == [4, 2]
    assert config["head_camera"]["image_shape"] == [540, 1920]
    assert config["left_wrist_camera"]["image_shape"] == [512, 640]
    server.return_value.start.assert_called_once_with(check_only=True)


def test_stereo_rectification(client, tmp_path):
    from teleimager.stereo import StereoCapture

    if not hasattr(client.cv2, "remap"):
        pytest.skip("OpenCV unavailable")
    path = tmp_path / "maps.npz"
    coords = np.indices((2, 4), dtype=np.float32)[::-1].transpose(1, 2, 0)
    np.savez(path, left=coords[:, ::-1], right=coords)
    config = dict(stereo_sensors=[4, 2], image_shape=[2, 8], rectification_maps=path)
    capture = StereoCapture(config, None)
    image = np.arange(24, dtype=np.uint8).reshape(2, 4, 3)
    packed = capture.pack([image, image])
    np.testing.assert_array_equal(packed[:, :4], image[:, ::-1])
    np.testing.assert_array_equal(packed[:, 4:], image)
    config["image_shape"] = [4, 16]
    with pytest.raises(ValueError, match="rectification"):
        StereoCapture(config, None)


@pytest.mark.parametrize("covered,expected", [([5, 100], [4, 2]), ([100, 5], [2, 4])])
def test_setup_stereo_eye_order(client, covered, expected):
    pytest.importorskip("aiortc")
    from tools.stereo_setup import identify

    readings = [[100, 100]] * 45 + [covered] * 10 + [[100, 100]] * 10
    assert identify(iter(np.array(readings)), [4, 2]) == expected


@pytest.mark.parametrize("levels", [
    [[5, 5]] * 50,
    [[100, 100]] * 45 + [[5, 5]] * 15,
    [[100, 100]] * 45 + [[100, 5]] * 15,
    [[100, 100]] * 45 + [[5, 100], [100, 5]] * 10,
])
def test_setup_stereo_rejects_ambiguous_or_incomplete_cover(client, levels):
    pytest.importorskip("aiortc")
    from tools.stereo_setup import identify

    with pytest.raises(RuntimeError):
        identify(iter(np.array(levels)), [0, 1])


def test_setup_stereo_persistence(client, monkeypatch, tmp_path):
    from unittest.mock import Mock

    pytest.importorskip("aiortc")
    from tools import stereo_setup as setup
    from teleimager import image_server

    path = tmp_path / "stereo-sensors.json"
    path.write_text("[5, 6]")
    camera = Mock()
    monkeypatch.setattr(setup, "GStreamerCamera", Mock(return_value=camera))
    monkeypatch.setattr(setup, "identify", lambda readings, ids: [1, 0])
    check = Mock(side_effect=setup.subprocess.CalledProcessError(1, "camera"))
    monkeypatch.setattr(setup.subprocess, "run", check)
    with pytest.raises(setup.subprocess.CalledProcessError):
        setup.setup([0, 1], path)
    camera.release.assert_called_once()
    assert path.read_text() == "[5, 6]"
    check.side_effect = None
    setup.setup([0, 1], path)
    assert check.call_args.args[0][-3:] == ["--stereo-sensors", "1", "0"]
    monkeypatch.setenv("TS_STEREO_FILE", str(path))
    monkeypatch.setattr(image_server.signal, "signal", Mock())
    server = Mock()
    monkeypatch.setattr(image_server, "ImageServer", server)
    for extra, expected in [([], [1, 0]), (["--stereo-sensors", "2", "3"], [2, 3])]:
        monkeypatch.setattr(sys, "argv", ["camera", "--check", "--no-affinity", *extra])
        image_server.main()
        assert server.call_args.args[0]["head_camera"]["stereo_sensors"] == expected
    monkeypatch.setattr(sys, "argv", ["setup-stereo", "--reset"])
    monkeypatch.setattr(setup, "SITE", tmp_path)
    setup.main()
    assert not path.exists()
