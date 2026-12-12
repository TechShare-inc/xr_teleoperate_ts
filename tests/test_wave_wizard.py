"""Test interactive calibration with a connected SDK stub."""

from pathlib import Path
from unittest.mock import Mock, call

import pytest

calibrate_glove = pytest.importorskip(
    "dexim.sharpa.teleop.glove_wizard"
).calibrate_glove


@pytest.fixture
def sdk():
    sdk = Mock()
    sdk.begin_calibration.return_value = 2
    sdk.step_info.side_effect = [
        ("Flat hand", "Spread fingers"),
        ("Fist", "Close hand"),
    ]
    sdk.calibration.return_value = b"new calibration"
    return sdk


def test_retry_and_save(sdk, tmp_path, monkeypatch, capsys):
    path = tmp_path / "nested" / "right.bin"
    monkeypatch.setattr("builtins.input", lambda _: "")
    sdk.run_step.side_effect = [False, True, True]
    calibrate_glove(sdk, 42, "right", path)
    assert sdk.method_calls == [
        call.begin_calibration(42),
        call.step_info(42, 0),
        call.run_step(42, 0),
        call.run_step(42, 0),
        call.step_info(42, 1),
        call.run_step(42, 1),
        call.finish_calibration(42),
        call.calibration(42),
    ]
    assert path.read_bytes() == b"new calibration"
    output = capsys.readouterr().out
    assert "Flat hand" in output and "Spread fingers" in output
    assert "Fist" in output and "Close hand" in output


@pytest.mark.parametrize(
    "answer,error",
    [
        ("q", RuntimeError),
        (EOFError, RuntimeError),
        (KeyboardInterrupt, KeyboardInterrupt),
    ],
)
def test_cancel_preserves_previous_capture(sdk, tmp_path, monkeypatch, answer, error):
    path = tmp_path / "left.bin"
    path.write_bytes(b"old")
    monkeypatch.setattr("builtins.input", Mock(side_effect=["", answer]))
    with pytest.raises(error):
        calibrate_glove(sdk, 42, "left", path)
    sdk.cancel_calibration.assert_called_once_with(42)
    sdk.finish_calibration.assert_not_called()
    assert path.read_bytes() == b"old"


def test_save_failure_after_finish(sdk, tmp_path, monkeypatch):
    path = tmp_path / "left.bin"
    path.write_bytes(b"old")
    monkeypatch.setattr("builtins.input", lambda _: "")
    monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("save failed")))
    with pytest.raises(OSError, match="save failed"):
        calibrate_glove(sdk, 42, "left", path)
    sdk.finish_calibration.assert_called_once_with(42)
    sdk.cancel_calibration.assert_not_called()
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == b"old"
