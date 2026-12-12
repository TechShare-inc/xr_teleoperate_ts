"""Wave inspection must never seed, arm or disarm a hand."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

pytest.importorskip("dexim.sharpa")
from dexim.sharpa.interface import diagnostic


@pytest.mark.parametrize("case", ["normal", "outside", "fault", "enabled", "stale"])
def test_wave_status(monkeypatch, case):
    profile = (
        Path(__file__).resolve().parents[1]
        / "integrations/sharpa/examples/left-profile.yaml"
    )
    interface = SimpleNamespace(profile=profile, serial="C9529833C950", sdk_root="sdk")
    config = SimpleNamespace(
        interface=interface, sharpa=SimpleNamespace(side="left"), feedback_timeout_s=0.3
    )
    backend = Mock()
    hand = backend.hand
    hand.is_hand_ready.return_value = True
    hand.get_enable_state.return_value = (SimpleNamespace(code=0), case == "enabled")
    hand.get_fault_code.return_value = {"FAULT": [13]} if case == "fault" else {}
    q = np.zeros(22)
    if case == "outside":
        q[13] = -0.2021
    backend.read.return_value = (q, 1, 0)
    monkeypatch.setattr(diagnostic, "NativeBackend", lambda *args: backend)
    lines = []
    if case == "stale":
        backend.read.side_effect = TimeoutError("stale")
        with pytest.raises(TimeoutError):
            diagnostic.inspect_hand(config, lines.append)
    else:
        assert diagnostic.inspect_hand(config, lines.append) == (case == "normal")
        assert len([line for line in lines if line.startswith("left_")]) == 22
        if case == "outside":
            assert any(
                "left_ring_MCP_FE" in line and "-1.58 deg" in line for line in lines
            )
        if case == "fault":
            assert "FAULT" in lines[1]
    assert [call[0] for call in backend.mock_calls] == [
        "connect",
        "hand.is_hand_ready",
        "hand.get_enable_state",
        "hand.get_fault_code",
        "read",
        "disconnect",
    ]


@pytest.mark.parametrize("case", ["fault", "unready", "unexpected_enable"])
def test_neutral_preflight_rejects_unhealthy_sdk_without_writes(case):
    backend = object.__new__(diagnostic.NativeBackend)
    backend.sdk = Mock()
    hand = backend.hand = Mock()
    hand.get_fault_code.return_value = (
        {"TOUCH_UDP_SEND_STALL": [24]} if case == "fault" else {}
    )
    hand.is_hand_ready.return_value = case != "unready"
    hand.get_enable_state.return_value = (
        SimpleNamespace(code=0),
        case == "unexpected_enable",
    )
    with pytest.raises(RuntimeError):
        backend.check_neutral(armed=False)
    assert all(call[0].startswith(("get_", "is_")) for call in hand.mock_calls)
