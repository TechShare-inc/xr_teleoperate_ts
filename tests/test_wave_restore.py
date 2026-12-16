"""MANUS 3.2 calibration restore without a physical SDK or glove."""

import hashlib
import json
import threading
import time
from queue import Queue
from unittest.mock import Mock

import pytest

pytest.importorskip("dexim.sharpa")

from dexim.sharpa.teleop import manus_sdk32, source


@pytest.fixture
def sdk(monkeypatch):
    monkeypatch.delenv("SHARPA_MANUS_CORE_IP", raising=False)
    monkeypatch.setattr(source.signal, "signal", Mock())
    monkeypatch.setattr(source.resource, "setrlimit", Mock())
    sdk = Mock()
    monkeypatch.setattr(manus_sdk32, "ManusSdk32", lambda: sdk)
    return sdk


@pytest.mark.parametrize("capture", [True, False])
def test_restore_before_verification_and_drop_old_frames(
    tmp_path, sdk, monkeypatch, capture
):
    stop = threading.Event()
    ready = threading.Event()
    spec = []
    raw = {11: b"left\x00", 12: b"right\x00"}
    for glove, side in zip(raw, ["left", "right"]):
        neutral = tmp_path / f"{side}-neutral.json"
        baseline = {"glove_id": glove, "side": side, "joint_ids": list(range(25))}
        path = neutral
        if capture:
            baseline["neutral_alignment"] = str(neutral)
            path = tmp_path / "temporary" / f"{side}.json"
            path.parent.mkdir(exist_ok=True)
        else:
            baseline["manus_sdk"] = "3.2"
            baseline["manus_calibration_sha256"] = hashlib.sha256(
                raw[glove]
            ).hexdigest()
        path.write_text(json.dumps(baseline))
        (tmp_path / f"{side}-manus.cal").write_bytes(raw[glove])
        spec.append((path, tmp_path / f"{side}-report.json", side))

    callbacks = {}
    restored = {}
    seen = []
    old = time.monotonic()

    def start_streams(handlers, *args, **kwargs):
        callbacks.update(handlers)
        for handler in handlers.values():
            handler(time.time(), old, "before")

    def calibration(glove):
        assert restored == raw
        callbacks[glove](time.time(), time.monotonic(), "after")
        callbacks[glove](time.time(), old, "late callback")
        return restored[glove]

    def handle(stream, frame, *args, **kwargs):
        seen.append((stream.id, frame[2]))
        stop.set()
        return True

    sdk.start_streams.side_effect = start_streams
    sdk.restore_calibration.side_effect = restored.__setitem__
    sdk.calibration.side_effect = calibration
    monkeypatch.setattr(source._GloveStream, "handle_frame", handle)
    source.publish_manus_streams(Queue(), threading.Event(), stop, ready, spec)
    assert ready.is_set()
    assert seen == [(11, "after"), (12, "after")]


@pytest.mark.parametrize("remote", [True, False])
def test_no_restore_for_remote_or_absent_file(tmp_path, sdk, monkeypatch, remote):
    if remote:
        monkeypatch.setenv("SHARPA_MANUS_CORE_IP", "192.168.1.1")
        (tmp_path / "left-manus.cal").write_bytes(b"unused")
    baseline = tmp_path / "neutral.json"
    baseline.write_text(json.dumps({"glove_id": 11, "joint_ids": list(range(25)), "manus_sdk": "3.2"}))
    stop = threading.Event()
    stop.set()
    sdk.calibration.return_value = b"active"
    source.publish_live_manus(
        Queue(),
        threading.Event(),
        stop,
        threading.Event(),
        baseline,
        tmp_path / "report.json",
        "left",
    )
    sdk.restore_calibration.assert_not_called()
    sdk.calibration.assert_called_once_with(11)


def test_wait_for_glove_before_restore(tmp_path, sdk):
    baseline = tmp_path / "neutral.json"
    baseline.write_text(json.dumps({"glove_id": 11, "joint_ids": list(range(25)), "manus_sdk": "3.2"}))
    (tmp_path / "left-manus.cal").write_bytes(b"cal")
    stop = Mock()
    stop.wait.return_value = True
    ready = threading.Event()
    source.publish_live_manus(
        Queue(), threading.Event(), stop, ready, baseline, tmp_path / "report.json", "left"
    )
    stop.wait.assert_called_once()
    sdk.restore_calibration.assert_not_called()
    sdk.calibration.assert_not_called()
    assert not ready.is_set()


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("version", [None, "3.1.1.post2"])
def test_incompatible_alignment_rejected_before_connect(tmp_path, sdk, monkeypatch, remote, version):
    if remote:
        monkeypatch.setenv("SHARPA_MANUS_CORE_IP", "192.168.1.1")
    path = tmp_path / "neutral.json"
    data = {"glove_id": 11, "joint_ids": list(range(25))}
    if version:
        data["manus_sdk"] = version
    path.write_text(json.dumps(data))
    report = tmp_path / "report.json"
    stop = threading.Event()
    stop.set()
    source.publish_live_manus(Queue(), threading.Event(), stop, threading.Event(), path, report, "left")
    sdk.start_streams.assert_not_called()
    assert "MANUS 3.2 neutral alignment required" in json.loads(report.read_text())["error"]
