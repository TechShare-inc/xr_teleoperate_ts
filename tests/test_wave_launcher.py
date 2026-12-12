"""Run the Thor launcher against fake SSH and XR executables, without hardware."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[1] / "wave.sh"


@pytest.fixture
def launch(tmp_path, monkeypatch):
    executable = tmp_path / "fake"
    executable.write_text(
        f"#!{sys.executable}\n"
        """import json, os, signal, socket, sys
from pathlib import Path
args = sys.argv[1:]
print(json.dumps(args), flush=True)
if Path(sys.argv[0]).name == "ssh":
    if "-S" in args:
        path = args[args.index("-S") + 1]
        if "-O" in args:
            os.unlink(path)
        elif os.environ.get("FAIL_SSH"):
            sys.exit(255)
        else:
            socket.socket(socket.AF_UNIX).bind(path)
else:
    assert Path.cwd().name == "teleop"
    if os.environ.get("INTERRUPT"):
        os.killpg(os.getpgrp(), signal.SIGINT)
    sys.exit(int(os.environ.get("XR_EXIT", 0)))
"""
    )
    executable.chmod(0o755)
    (tmp_path / "ssh").symlink_to(executable)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("WAVE_XR_PYTHON", str(executable))
    monkeypatch.delenv("WAVE_LEFT_ENDPOINT", raising=False)
    monkeypatch.delenv("WAVE_RIGHT_ENDPOINT", raising=False)

    def run(*args, status=0):
        result = subprocess.run(
            [LAUNCHER, *args], capture_output=True, text=True,
            start_new_session=True, timeout=5, check=False,
        )
        assert result.returncode == status, result.stderr
        return [json.loads(line) for line in result.stdout.splitlines()]

    return run


def test_xr_without_telemetry(launch):
    assert launch("xr", "--task-desc", "grab cube") == [[
        "teleop_hand_and_arm.py", "--arm", "H2", "--ee", "sharpa_wave",
        "--task-desc", "grab cube",
    ]]
    assert not launch("xr", "--host", "demo", status=2)


def test_record_and_tunnel_aliases(launch, monkeypatch):
    monkeypatch.setenv("WAVE_LEFT_ENDPOINT", "tcp://demo:6001")
    [record] = launch("record")
    assert [record] == launch("xr", "--record")
    assert record[-5:] == [
        "--record", "--wave-endpoint", "tcp://demo:6001",
        "--wave-right-endpoint", "tcp://127.0.0.1:5557",
    ]
    [ssh] = launch("tunnel", "demo")
    assert ssh.count("-L") == 2 and ssh[-1] == "demo"


@pytest.mark.parametrize("status", [0, 9, 130])
def test_managed_tunnel_cleanup(launch, monkeypatch, status):
    monkeypatch.setenv("WAVE_LEFT_ENDPOINT", "tcp://ignored:6001")
    if status == 130:
        monkeypatch.setenv("INTERRUPT", "1")
    else:
        monkeypatch.setenv("XR_EXIT", str(status))
    start, xr, stop = launch("xr", "--record", "--host", "user@demo", status=status)
    assert "ExitOnForwardFailure=yes" in start
    assert start[-1] == "user@demo"
    for port in (5556, 5557):
        assert f"127.0.0.1:{port}:127.0.0.1:{port}" in start
        assert f"tcp://127.0.0.1:{port}" in xr
    master = start[start.index("-S") + 1]
    assert stop == ["-S", master, "-O", "exit", "--", "user@demo"]
    assert not Path(master).parent.exists()


def test_failed_tunnel_skips_xr(launch, monkeypatch):
    monkeypatch.setenv("FAIL_SSH", "1")
    [start] = launch("record", "--host", "user@demo", status=255)
    master = start[start.index("-S") + 1]
    assert not Path(master).parent.exists()
