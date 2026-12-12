"""Offline episode recording with a fake image encoder and no XR dependencies."""

import importlib.util
import json
import logging
import sys
import time
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def recorder(monkeypatch, tmp_path):
    # Load privately so the substitutes never leak into the XR application.
    cv2 = SimpleNamespace(imwrite=Mock(return_value=True))
    monkeypatch.setitem(sys.modules, "cv2", cv2)
    monkeypatch.setitem(sys.modules, "logging_mp", logging)
    monkeypatch.setitem(
        sys.modules,
        "teleop.utils.rerun_visualizer",
        SimpleNamespace(RerunLogger=Mock()),
    )
    path = Path(__file__).parents[1] / "teleop/utils/episode_writer.py"
    spec = importlib.util.spec_from_file_location("teleop.utils._offline_writer", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    writer = module.EpisodeWriter(
        tmp_path, rerun_log=False, metadata={"robot": "H2"}, queue_size=2
    )
    assert writer.create_episode()
    yield writer
    writer.close()


def read_episode(writer):
    return json.loads(Path(writer.json_path).read_text())


def wait_for_save(writer):
    writer.save_episode()
    deadline = time.monotonic() + 2
    while not writer.is_ready():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def test_timestamps_and_sync_reset(recorder):
    assert recorder.add_item(
        {},
        timestamp=100,
        camera_timestamps={"color_0": 99.96},
        states={"left_ee": {"stamp": 99.98}, "right_ee": {"stamp": 99.9}},
        actions={"right_ee": {"stamp": 99.97}},
    )
    assert recorder.add_item({}, timestamp=101, actions={"left_ee": {"stamp": 100.8}})
    wait_for_save(recorder)
    episode = read_episode(recorder)
    assert episode["info"]["robot"] == "H2"
    assert abs(time.time() - episode["info"]["start_timestamp"]) < 5
    assert episode["data"][0]["timestamp"] == 100
    assert episode["data"][0]["camera_timestamps"] == {"color_0": 99.96}
    assert episode["wave_sync"] == pytest.approx(
        {"max_age_s": 0.2, "max_spread_s": 0.08}
    )

    assert recorder.create_episode()
    assert recorder.add_item({})
    recorder.incomplete_reason = "missing wrist image"
    recorder.close()
    episode = read_episode(recorder)
    assert episode["incomplete_reason"] == "missing wrist image"
    assert "wave_sync" not in episode
    assert "timestamp" not in episode["data"][0]


@pytest.mark.parametrize("kind", ["colors", "depths"])
def test_image_failure_is_visible_and_recoverable(recorder, kind):
    sys.modules["cv2"].imwrite.return_value = False
    assert recorder.add_item({})
    assert recorder.add_item(**{"colors": {}, kind: {"bad": object()}})
    wait_for_save(recorder)
    episode = read_episode(recorder)
    assert len(episode["data"]) == 1
    assert "bad.jpg" in recorder.error
    assert episode["incomplete_reason"] == recorder.error
    assert recorder.create_episode()
    assert recorder.error is None
    assert recorder.incomplete_reason is None


def test_full_queue_drops_instead_of_blocking(recorder):
    started, release = Event(), Event()

    def write(*args):
        started.set()
        return release.wait(2)

    sys.modules["cv2"].imwrite.side_effect = write
    try:
        assert recorder.add_item({"slow": object()})
        assert started.wait(1)
        assert recorder.add_item({})
        assert recorder.add_item({})
        assert recorder.add_item({}) is False
        assert "queue full" in recorder.error
    finally:
        release.set()
    recorder.close()
    episode = read_episode(recorder)
    assert len(episode["data"]) == 3
    assert episode["incomplete_reason"] == recorder.error


def test_frame_write_failure_keeps_previous_json(recorder, monkeypatch):
    assert recorder.add_item({})
    recorder.item_data_queue.join()

    def fail(item):
        with open(recorder.json_path, "ab") as f:
            f.write(b", partial" * 100)
        raise OSError("disk full")

    monkeypatch.setattr(recorder, "_process_item_data", fail)
    assert recorder.add_item({})
    recorder.close()
    episode = read_episode(recorder)
    assert len(episode["data"]) == 1
    assert "disk full" in episode["incomplete_reason"]


@pytest.mark.parametrize("persistent", [True, False])
def test_footer_failure_does_not_hang(recorder, monkeypatch, persistent):
    save = recorder._save_episode

    def fail():
        if not persistent:
            monkeypatch.setattr(recorder, "_save_episode", save)
        raise OSError("disk full")

    monkeypatch.setattr(recorder, "_save_episode", fail)
    recorder.close()
    assert not recorder.worker_thread.is_alive()
    assert "disk full" in recorder.error
    if not persistent:
        assert read_episode(recorder)["incomplete_reason"] == recorder.error


def test_unwritable_destination_allows_retry(recorder, tmp_path):
    wait_for_save(recorder)
    blocked = tmp_path / "blocked"
    blocked.touch()
    recorder.task_dir = blocked
    assert not recorder.create_episode()
    assert "Cannot create episode" in recorder.error
    recorder.task_dir = tmp_path
    assert recorder.create_episode()
    assert recorder.error is None
    assert recorder.add_item({})


def test_camera_jpegs_saved_unchanged(recorder):
    pictures = {f"color_{i}": b"\xff\xd8" + bytes([i]) + b"\xff\xd9" for i in range(3)}
    assert recorder.add_item(dict(pictures))
    wait_for_save(recorder)
    episode = read_episode(recorder)
    assert "incomplete_reason" not in episode
    (frame,) = episode["data"]
    for key, jpg in pictures.items():
        assert (Path(recorder.episode_dir) / frame["colors"][key]).read_bytes() == jpg
    sys.modules["cv2"].imwrite.assert_not_called()


def test_recording_feedback(recorder, caplog):
    caplog.set_level(logging.INFO)
    assert recorder.add_item({})
    wait_for_save(recorder)
    assert "Recording stopped. Saving episode_0000" in caplog.text
    assert f"Saved 1 frame to {recorder.json_path}" in caplog.text
    caplog.clear()
    assert recorder.create_episode()
    recorder.save_episode(incomplete_reason="missing wrist")
    wait_for_save(recorder)
    assert "Saved incomplete episode" in caplog.text
    assert "Saved 0 frames" not in caplog.text
