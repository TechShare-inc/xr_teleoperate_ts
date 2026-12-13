"""Persistent services and the replay-only temporary relay."""

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tools import thor_services as services

ROOT = Path(__file__).resolve().parents[1]
CHILD = """#!/usr/bin/python3
import sys
from pathlib import Path
name = sys.argv[1]
def event(message):
    with open("events", "a") as f:
        print(name, message, file=f)
event("starting")
if name == "relay":
    assert sys.argv[2:] == ["--watch-stdin"]
    Path("relay.ready").touch()
    assert sys.stdin.read() == ""
    Path("relay.ready").unlink()
event("stopped")
"""


def test_replay_reuses_running_relay(monkeypatch):
    from tools import thor_session as session

    monkeypatch.setattr(session, "relay_host", lambda: b"waiting")
    monkeypatch.setattr(session.subprocess, "call", lambda *_: pytest.fail("unexpected sudo"))
    with session.replay_relay():
        pass


def test_replay_manages_missing_relay(tmp_path, monkeypatch):
    from tools import thor_session as session

    sudo = tmp_path / "sudo"
    sudo.write_text('#!/bin/sh\n[ "$1" = -v ] && exit 0\nshift\nexec "$@"\n')
    sudo.chmod(0o755)
    launcher = tmp_path / "launcher"
    launcher.write_text(CHILD)
    launcher.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(session, "LAUNCHER", launcher)
    monkeypatch.setattr(session, "SITE", tmp_path)
    monkeypatch.setattr(session.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(session, "relay_host", lambda: b"waiting" if Path("relay.ready").exists() else None)
    with pytest.raises(KeyboardInterrupt):
        with session.replay_relay():
            assert Path("relay.ready").exists()
            raise KeyboardInterrupt
    assert Path("events").read_text().splitlines() == ["relay starting", "relay stopped"]
# Each invocation gets a fresh interpreter. Fake only hardware probes and systemd.
HARNESS = """
import sys, os, signal
from pathlib import Path
from tools import doctor_thor as doctor, thor_services as services
services.SITE = Path.cwd()
services.LAUNCHER = Path.cwd() / "launcher"
services.camera_online = lambda *args: Path("camera.ready").exists()
services.relay_host = lambda: b"waiting" if Path("relay.ready").exists() else None
doctor.diagnostics = lambda: 0
doctor.runtime_status = lambda: None
doctor.os.geteuid = lambda: 1000
if sys.argv[1:2] == ["xr"]:
    with services.session_lock():
        services.require_services("localhost", True)
        print("ready", flush=True)
        if sys.argv[2] == "crash":
            os._exit(5)
        if sys.argv[2] == "wait":
            signal.pause()
        sys.exit(0)
sys.exit(doctor.main(sys.argv[1:]))
"""

FAKE = """#!/usr/bin/python3
import os, sys, time, signal, subprocess
from pathlib import Path
command = Path(sys.argv[0]).name
if command == "systemctl":
    assert sys.argv[1] == "show"
    print(Path("relay.pid").read_text() if Path("relay.pid").exists() else 0)
elif command == "sudo":
    if sys.argv[1] == "systemd-run":
        assert sys.argv[-1] == "relay"
        Path("unit").write_text(sys.argv[sys.argv.index("--unit")+1])
        child = subprocess.Popen(sys.argv[-2:], start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        Path("relay.pid").write_text(str(child.pid))
    else:
        assert sys.argv[1:] == ["systemctl", "stop", Path("unit").read_text()]
        os.kill(int(Path("relay.pid").read_text()), signal.SIGTERM)
        while Path("relay.ready").exists():
            time.sleep(.01)
        Path("relay.pid").unlink()
else:
    service = sys.argv[1]
    if os.getenv("FAIL") == service:
        sys.exit("startup failed")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    ready = Path(service + ".ready")
    try:
        ready.write_text(str(os.getpid()))
        print("[Image Server] Running...", flush=True)
        signal.pause()
    finally:
        ready.unlink()
"""


@pytest.fixture
def invoke(tmp_path):
    for name in ("launcher", "systemctl", "sudo"):
        path = tmp_path / name
        path.write_text(FAKE)
        path.chmod(0o755)

    def run(*args, wait=True, fail=""):
        proc = subprocess.Popen(
            [sys.executable, "-c", HARNESS, *args], cwd=tmp_path, start_new_session=True,
            env={"PYTHONPATH": str(ROOT), "PATH": str(tmp_path), "FAIL": str(fail)},
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        if not wait:
            return proc
        output = proc.communicate(timeout=8)[0]
        assert bool(proc.returncode) == bool(fail), output
        return output

    yield run
    for name in ("camera", "relay"):
        ready = tmp_path / (name + ".ready")
        if ready.exists() and (tmp_path / (name + ".pid")).exists():
            os.kill(int(ready.read_text()), signal.SIGTERM)


def test_persistent_services(tmp_path, invoke):
    def pids():
        return [(tmp_path / (name + ".ready")).read_text() for name in ("camera", "relay")]

    invoke()
    original = pids()
    invoke()
    status = invoke("--status")
    assert all("PID " + pid in status for pid in original)
    for action in ("q", "crash", "q"):
        invoke("xr", action, fail=action == "crash")
        assert original == pids()
    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        xr = invoke("xr", "wait", wait=False)
        try:
            assert xr.stdout.readline().strip() == "ready"
            for option in ("--restart", "--stop"):
                assert "XR or doctor active" in invoke(option, fail="lock")
            os.killpg(xr.pid, sig)
            xr.wait(timeout=5)
            assert original == pids()
        finally:
            if xr.poll() is None:
                xr.kill()
                xr.wait()
    invoke("--restart", "relay")
    camera, relay = pids()
    assert camera == original[0] and relay != original[1]
    invoke("--restart", "camera")
    assert pids()[0] != camera and pids()[1] == relay
    invoke("--stop", "camera")
    assert not (tmp_path / "camera.ready").exists() and (tmp_path / "relay.ready").exists()
    invoke("--stop")
    assert not (tmp_path / "relay.ready").exists()
    invoke("--stop")


def test_external_and_stale(tmp_path, invoke):
    (tmp_path / "camera.pid").write_text(f"{os.getpid()} old")
    for name in ("camera", "relay"):
        (tmp_path / (name + ".ready")).touch()
    invoke()
    assert not (tmp_path / "camera.pid").exists()
    for name in ("camera", "relay"):
        assert "started elsewhere" in invoke("--stop", name, fail="external")
        assert (tmp_path / (name + ".ready")).exists()


def test_startup_failure(tmp_path, invoke):
    assert "startup failed" in invoke(fail="camera")
    assert not (tmp_path / "camera.pid").exists()
    assert not (tmp_path / "relay.pid").exists()


def test_direct_and_remote_checks(monkeypatch):
    monkeypatch.setattr(services, "camera_online", lambda host: host == "camera")
    monkeypatch.setattr(services, "relay_host", lambda: None)
    services.require_services("camera", False)
    with pytest.raises(RuntimeError, match="Relay unavailable"):
        services.require_services("camera", True)
    with pytest.raises(RuntimeError, match="Camera unavailable"):
        services.require_services("other", False)

def test_stop_all_preserves_external_relay(tmp_path, invoke):
    (tmp_path / "relay.ready").touch()
    invoke()
    assert (tmp_path / "camera.ready").exists()
    assert "Leaving external relay" in invoke("--stop")
    assert (tmp_path / "relay.ready").exists()
    assert not (tmp_path / "camera.ready").exists()
