"""Exercise host and Thor launcher argument passing with fake executables."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def launch(tmp_path):
    src = Path(__file__).resolve().parents[1]
    (tmp_path / "teleop").mkdir()
    shutil.copy(src / "ts_teleop", tmp_path)
    site = tmp_path / ".local/teleop"
    site.mkdir(parents=True)
    for side in ("left", "right"):
        (site / f"{side}.yaml").touch()
    executable = tmp_path / "fake"
    executable.write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        "print(json.dumps([os.getcwd(), *sys.argv[1:]]))\n"
    )
    executable.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("WAVE_")}
    env.update(TS_CAMERA_PYTHON=str(executable), WAVE_XR_PYTHON=str(executable), WAVE_CLI=str(executable))

    def run(*args, status=0):
        result = subprocess.run(
            [tmp_path / "ts_teleop", *args], capture_output=True, text=True,
            env=env, timeout=5, check=False,
        )
        assert result.returncode == status, result.stderr
        if not status:
            cwd, *argv = json.loads(result.stdout.splitlines()[-1])
            return Path(cwd), argv

    return run


def test_host_waits_for_thor_unless_standalone(launch):
    cwd, args = launch("wave")
    assert args[0] == "teleop" and args.count("--config") == 2
    assert "--remote" in args and "--seconds" not in args
    assert args[args.index("--relay") + 1] == "192.168.125.163"
    _, manual = launch("wave", "--manual-network")
    assert "--relay" not in manual and "--remote" in manual
    assert args[-2:] == ["--report", str(cwd / "report.json")]
    _, args = launch("wave", "--standalone", "12")
    assert "--remote" not in args and args[-4:-2] == ["--seconds", "12"]
    launch("wave", "12", status=2)


def test_xr_and_record(launch, tmp_path):
    cwd, args = launch("xr", "--task-desc", "grab cube")
    assert cwd == tmp_path / "teleop"
    assert args == [
        "teleop_hand_and_arm.py", "--arm", "H2", "--ee", "sharpa_wave",
        "--wave-remote", "--task-desc", "grab cube",
    ]
    _, args = launch("xr", "--record", "--host", "192.168.125.103")
    assert args[-4:] == ["--wave-remote", "--record", "--wave-host", "192.168.125.103"]
    launch("record", status=2)
    launch("xr", "--host", status=2)


@pytest.mark.parametrize("options", [("--ee", "sharpa"), ("--ee=sharpa",)])
def test_direct_xr_skips_remote_discovery(launch, options):
    _, args = launch("xr", *options, "--input-mode", "hand", "--record")
    assert args == [
        "teleop_hand_and_arm.py", "--arm", "H2", "--ee", "sharpa",
        "--input-mode", "hand", "--record",
    ]


def test_explicit_endpoints_leave_host_independent(launch):
    _, args = launch("xr", "--record", "--wave-endpoint", "tcp://demo:6001")
    assert "--wave-remote" not in args
    assert args[-3:] == ["--record", "--wave-endpoint", "tcp://demo:6001"]


def test_replay_runs_from_repo(launch, tmp_path):
    cwd, args = launch("replay", "my episode")
    assert cwd == tmp_path
    assert args == ["-m", "teleop.wave_replay", "my episode"]

def test_camera_runs_bundled_server(launch, tmp_path):
    cwd, args = launch("camera", "--no-affinity")
    assert cwd == tmp_path
    assert args == ["-m", "teleimager.image_server", "--no-affinity"]


def test_recording_check_without_xr(launch, tmp_path):
    cwd, args = launch("check-recording")
    assert cwd == tmp_path
    assert args == ["-m", "teleop.check_recording"]


def test_wave_status_uses_both_configs_without_starting_control(launch):
    _, args = launch("wave-status")
    assert args[0] == "wave-status" and args.count("--config") == 2
    assert args[-2:] == ["--relay", "192.168.125.163"]
    _, args = launch("wave-status", "--manual-network")
    assert "--relay" not in args
    launch("wave-status", "--standalone", status=2)


def test_camera_recover_dispatches_without_forwarding_to_teleimager(launch, tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "__init__.py").touch()
    (tools / "camera_recover.py").write_text(
        'import json, os, sys\nprint(json.dumps([os.getcwd(), "recover", *sys.argv[1:]]))\n'
    )
    (tools / "doctor_thor.py").write_text(
        'import json, os, sys\nprint(json.dumps([os.getcwd(), *sys.argv[1:]]))\n'
    )
    assert launch("camera", "stop") == (tmp_path, ["--stop", "camera"])
    assert launch("doctor", "thor", "--restart", "relay") == (tmp_path, ["--restart", "relay"])
    launch("thor", status=2)
    launch("camera", "stop", "--invalid", status=2)
    assert launch("camera", "recover") == (tmp_path, ["recover"])
    launch("camera", "recover", "--invalid", status=2)
    assert launch("camera", "--check")[1] == ["-m", "teleimager.image_server", "--check"]
