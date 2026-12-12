"""Simulate the Jetson service and device owners. Never invoke sudo in tests."""

from unittest.mock import Mock

import pytest

from tools import camera_recover as recovery


@pytest.fixture
def thor(monkeypatch):
    monkeypatch.setattr(recovery, "platform_check", Mock())
    monkeypatch.setattr(recovery, "camera_online", Mock(return_value=False))
    monkeypatch.setattr(recovery.time, "sleep", Mock())
    monkeypatch.setattr(recovery.Path, "glob", lambda *_: ["/dev/video0", "/dev/video2"])
    monkeypatch.setattr(recovery.subprocess, "check_output", Mock(side_effect=["", "1678"]))
    run = Mock(return_value=Mock(returncode=0, stdout=" 1678 ", stderr="/dev/video0:"))
    monkeypatch.setattr(recovery.subprocess, "run", run)
    return run


@pytest.mark.parametrize("owner", ["server", "argus", "v4l2", "unknown"])
def test_recovery_refuses_busy_cameras(thor, owner):
    if owner == "server":
        recovery.camera_online.return_value = True
    elif owner == "argus":
        recovery.subprocess.check_output.side_effect = ["u_str 0 0 /tmp/argus_socket 123 * 456"]
    elif owner == "v4l2":
        thor.return_value.stdout = " 1678 32260"
    else:
        thor.return_value = Mock(returncode=1, stderr="permission denied")
    with pytest.raises(RuntimeError, match="running|connected|32260|permission denied"):
        recovery.recover()
    assert not any("restart" in c.args[0] for c in thor.call_args_list)


@pytest.mark.parametrize("failed", [False, True])
def test_recovery_requires_capture_after_restart(thor, failed):
    if failed:
        thor.side_effect = lambda cmd, **kw: (
            Mock(returncode=1) if "--check" in cmd else thor.return_value
        )
        with pytest.raises(RuntimeError, match="capture failed"):
            recovery.recover()
    else:
        recovery.recover()
    commands = [c.args[0] for c in thor.call_args_list]
    assert commands[2] == ["sudo", "-n", "systemctl", "restart", "nvargus-daemon"]
    assert commands[3] == ["systemctl", "is-active", "--quiet", "nvargus-daemon"]
    assert commands[4][-2:] == ["camera", "--check"]
    assert any("journalctl" in cmd for cmd in commands) == failed


def test_disconnected_argus_peer_does_not_block_recovery(thor):
    recovery.subprocess.check_output.side_effect = [
        "u_str 0 0 /tmp/argus_socket 337581 * 0", "1678"
    ]
    recovery.check_idle()
    assert "fuser" in thor.call_args.args[0]
