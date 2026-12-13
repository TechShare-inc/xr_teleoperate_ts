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
