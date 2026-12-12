"""Exercise the supervisor in a real foreground terminal with fake hardware."""

import os
import pty
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = """
import os, sys, fcntl, termios
from pathlib import Path
from tools import thor_session as session
if not os.getenv("STOP_CAMERA"):
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
session.os.geteuid = lambda: 1000
session.SITE = Path.cwd()
session.LAUNCHER = Path.cwd() / "launcher"
session.camera_online = lambda: Path("camera.ready").exists()
session.relay_host = lambda: b"waiting" if Path("relay.ready").exists() else None
if os.getenv("STOP_CAMERA"):
    sys.exit(session.main(["--stop-camera"]))
args = ["--record", "--task-name", "test demo"]
if os.getenv("FAIL") == "direct":
    args.append("--ee=sharpa")
sys.exit(session.main(args))
"""
CHILD = """#!/usr/bin/python3
import os, signal, sys, time, tty
from pathlib import Path
name = sys.argv[1]
def event(message):
    with open("events", "a") as f:
        print(name, message, file=f)
event("starting")
if name == "relay":
    assert sys.argv[2:] == ["--watch-stdin"]
    Path("relay.ready").touch()
    if os.getenv("FAIL") == "relay":
        while not Path("crash").exists():
            time.sleep(.02)
        print("relay lost")
        sys.exit(4)
    assert sys.stdin.read() == ""
    Path("relay.ready").unlink()
elif name == "camera":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    Path("camera.ready").touch()
    if os.getenv("FAIL") == "startup":
        print("wrist unavailable")
        sys.exit(2)
    print("[Image Server] Running...", flush=True)
    try:
        while os.getenv("FAIL") != "crash" or not Path("crash").exists():
            time.sleep(.02)
        sys.exit(3)
    finally:
        Path("camera.ready").unlink()
        event("stopped")
else:
    expected = ["--record", "--task-name", "test demo"]
    if os.getenv("FAIL") == "direct":
        expected.append("--ee=sharpa")
    assert sys.argv[2:] == expected
    assert os.tcgetpgrp(0) == os.getpgrp()
    tty.setcbreak(0)
    try:
        event("ready")
        if os.getenv("FAIL") == "xr":
            sys.exit(5)
        while True:
            key = os.read(0, 1)
            event(repr(key))
            if key == b"q":
                break
    except KeyboardInterrupt:
        event("interrupted")
    time.sleep(.1)
event("stopped")
"""


@pytest.mark.parametrize(
    "action", ["direct", "external", "q", "ctrl-c", "crash", "startup", "conflict", "term", "relay", "xr"]
)
def test_session(tmp_path, action):
    for name, code in [
        ("launcher", CHILD),
        (
            "sudo",
            '#!/bin/sh\n[ "$1" = -v ] && exit 0\n[ "$1" = -n ] || exit 1\nshift\nexec "$@"\n',
        ),
    ]:
        if name == "sudo" and action == "direct":
            continue
        path = tmp_path / name
        path.write_text(code)
        path.chmod(0o755)
    events = tmp_path / "events"
    events.touch()
    if action == "conflict":
        (tmp_path / "relay.ready").touch()
    if action == "external":
        (tmp_path / "camera.ready").touch()
        (tmp_path / "camera.pid").write_text(f"{os.getpid()} stale-run")

    def stop():
        return subprocess.run(
            ["/usr/bin/python3", "-c", HARNESS], cwd=tmp_path, capture_output=True,
            text=True, timeout=5, env={"PYTHONPATH": str(ROOT), "STOP_CAMERA": "1"},
        )

    def start():
        master, slave = pty.openpty()
        process = subprocess.Popen(
            ["/usr/bin/python3", "-c", HARNESS], cwd=tmp_path, stdin=slave,
            start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, env={"PATH": str(tmp_path), "PYTHONPATH": str(ROOT), "FAIL": action},
        )
        return master, slave, process

    master, slave, process = start()
    try:
        if action not in ("startup", "conflict"):
            deadline = time.monotonic() + 5
            while "xr ready" not in events.read_text() and process.poll() is None:
                assert time.monotonic() < deadline
                time.sleep(0.02)
            if action == "direct":
                assert "Thor session active" in stop().stderr
            if action in ("crash", "relay"):
                (tmp_path / "crash").touch()
            elif action == "term":
                process.terminate()
            elif action != "xr":
                os.write(master, b" r?hq" if action in ("q", "direct", "external") else b"\x03")
        output = process.communicate(timeout=5)[0]
        history = events.read_text()
        if action == "external":
            assert "Reusing external" in output
            assert "camera starting" not in history
            assert "started elsewhere" in stop().stderr
            assert (tmp_path / "camera.ready").exists()
            return
        if action not in ("crash", "startup", "conflict"):
            assert "camera stopped" not in history
            assert (tmp_path / "camera.pid").exists()
        if action == "direct":
            assert process.returncode == 0, output
            assert "relay" not in history and "Host PC" not in output
            os.close(master)
            os.close(slave)
            master, slave, process = start()
            deadline = time.monotonic() + 5
            while events.read_text().count("xr ready") < 2:
                assert time.monotonic() < deadline and process.poll() is None
                time.sleep(.02)
            os.write(master, b"q")
            assert "Reusing cameras" in process.communicate(timeout=5)[0]
            assert process.returncode == 0
            assert events.read_text().count("camera starting") == 1
            assert stop().returncode == 0
            assert events.read_text().count("camera stopped") == 1
            assert "No managed camera" in stop().stdout
            return
        if action == "conflict":
            assert not history and "already running" in output
            return
        if action == "relay":
            assert process.returncode != 0 and "relay lost" in output
            assert "xr interrupted" in history
            return
        assert "relay stopped" in history, (history, output)
        if action == "xr":
            assert process.returncode == 5
            return
        if action == "startup":
            assert "xr" not in history
            assert "wrist unavailable" in output and "camera.log" in output
            return
        assert history.index("xr stopped") < history.index("relay stopped")
        if action == "q":
            assert process.returncode == 0, output
            assert all(f"xr {bytes([key])!r}" in history for key in b" r?hq")
        else:
            assert process.returncode != 0
            assert "xr interrupted" in history
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        if (tmp_path / "camera.pid").exists():
            stop()
        os.close(master)
        os.close(slave)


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
