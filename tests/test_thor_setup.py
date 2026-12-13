"""Thor provisioning and diagnostics without hardware or elevated permissions."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tools import doctor_thor as doctor


def test_certificates_are_local_and_preserved(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TS_THOR_IP", "192.168.125.163")
    for name in ("XR_TELEOP_CERT", "XR_TELEOP_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="Missing"):
        doctor.certificates(False)
    cert = Path(doctor.certificates(True))
    key = cert.with_name("key.pem")
    original = cert.read_bytes(), key.read_bytes()
    assert "192.168.125.163" in doctor.run(
        "openssl", "x509", "-in", cert, "-noout", "-ext", "subjectAltName"
    )
    doctor.certificates(True)
    assert (cert.read_bytes(), key.read_bytes()) == original
    key.unlink()
    with pytest.raises(ValueError, match="Missing"):
        doctor.certificates(True)
    assert cert.read_bytes() == original[0] and not key.exists()


def test_wait_does_not_fail_installation(monkeypatch, capsys):
    for name in ("platform_check", "system_check", "xr_check", "certificates"):
        monkeypatch.setattr(doctor, name, lambda *args: "ready")
    monkeypatch.setattr(doctor, "camera_check", lambda: [["left", 900, 1536, 1920], ["right", 901, 1536, 1920]])
    initialized = []
    monkeypatch.setattr(doctor, "initialize_cameras", lambda ids: initialized.append(ids))
    monkeypatch.setattr(doctor, "run", lambda *args: "[]")
    monkeypatch.setattr(doctor.shutil, "which", lambda cmd: cmd)
    monkeypatch.setattr(doctor, "camera_online", lambda: False)
    assert doctor.main(["--provision"]) == 0
    assert "WAIT" not in capsys.readouterr().out
    assert initialized == []
    monkeypatch.setattr(doctor, "relay_host", lambda: None)
    assert doctor.main(["--check"]) == 1
    assert initialized == []
    assert doctor.diagnostics() == 1
    assert "[WAIT] Left wrist /dev/video900" in capsys.readouterr().out
    assert initialized == [[900, 901]]
    monkeypatch.setattr(doctor, "xr_check", offline)
    assert doctor.diagnostics() == 1
    assert "[FAIL] XR" in capsys.readouterr().out


def offline(*args, **kwargs):
    raise OSError("offline")


def test_launchers_select_local_environments_and_overrides(tmp_path):
    launcher = tmp_path / "ts_teleop"
    shutil.copy(doctor.ROOT / "ts_teleop", launcher)
    (tmp_path / "teleop").mkdir()
    site = tmp_path / ".local/teleop"
    for name in ("xr", "camera", "custom"):
        python = site / name / "bin/python"
        python.parent.mkdir(parents=True)
        python.write_text(f'#!/bin/bash\necho "{name} $*"\n')
        python.chmod(0o755)
    (site / "host.env").write_text("exit 77\n")

    def launch(*args):
        return subprocess.check_output(
            [launcher, *args], text=True, env={"PATH": os.environ["PATH"]}
        ).strip()

    assert launch("camera").startswith("camera -m teleimager.image_server")
    assert launch("xr").startswith("xr teleop_hand_and_arm.py")
    assert launch("replay", "ep").startswith("xr -m teleop.wave_replay")
    (site / "thor.env").write_text(
        'WAVE_XR_PYTHON="$site_dir/custom/bin/python"\nTS_THOR_IP=192.168.125.163\n'
    )
    assert launch("xr").startswith("custom teleop_hand_and_arm.py")
    assert "--img-server-ip 192.168.125.163" in launch("xr")
    assert launch("replay", "ep").startswith("custom ")


@pytest.fixture
def site_camera(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    script = tmp_path / "techshare_ws/camera_init.sh"
    script.parent.mkdir()
    script.write_text("echo init >> calls\n")
    monkeypatch.setattr(doctor, "camera_online", lambda: False)
    monkeypatch.setattr(doctor, "wrist_ready", lambda number: True)
    return script


def test_camera_init_once_per_boot_across_worktrees(site_camera, monkeypatch):
    calls = site_camera.parent / "calls"
    doctor.initialize_cameras([2, 3])
    monkeypatch.setattr(doctor, "SITE", site_camera.parent / "other_worktree")
    doctor.initialize_cameras([2, 3])
    assert calls.read_text().splitlines() == ["init"]
    (Path.home() / ".cache/ts_teleop/camera-boot").write_text("old-boot")
    doctor.initialize_cameras([2, 3])
    assert calls.read_text().splitlines() == ["init", "init"]


def test_camera_init_retries_failure_and_skips_running_service(site_camera, monkeypatch):
    site_camera.write_text("exit 9\n")
    with pytest.raises(ValueError, match="exited 9"):
        doctor.initialize_cameras([2, 3])
    site_camera.write_text("touch initialized\n")
    doctor.initialize_cameras([2, 3])
    assert (site_camera.parent / "initialized").exists()
    monkeypatch.setattr(doctor, "camera_online", lambda: True)
    assert "already running" in doctor.initialize_cameras([2, 3])


def test_camera_init_waits_for_devices(site_camera, monkeypatch):
    checks = iter([False, True, True])
    monkeypatch.setattr(doctor, "wrist_ready", lambda number: next(checks))
    monkeypatch.setattr(doctor.time, "sleep", lambda _: None)
    assert doctor.initialize_cameras([2, 3]) == "initialized this boot"


def capture_format(size="1920/1536", pixel="UYVY"):
    return f"Format Video Capture:\n\tWidth/Height      : {size}\n\tPixel Format      : '{pixel}' (YUV)"


@pytest.mark.parametrize("initial", [capture_format("1280/720"), capture_format(pixel="YUYV")])
def test_doctor_corrects_and_verifies_wrist_format(monkeypatch, initial):
    from unittest.mock import Mock, call

    run = Mock(side_effect=[initial, "", capture_format(), capture_format()])
    monkeypatch.setattr(doctor, "run", run)
    monkeypatch.setattr(doctor, "camera_online", lambda: False)
    for _ in range(2):
        assert doctor.wrist_format(2, 1536, 1920) == "1920x1536 UYVY"
    read = call("v4l2-ctl", "-d", "/dev/video2", "--get-fmt-video")
    write = call("v4l2-ctl", "-d", "/dev/video2",
                 "--set-fmt-video=width=1920,height=1536,pixelformat=UYVY")
    assert run.call_args_list == [read, write, read, read]


def test_doctor_rejects_busy_or_unverified_correction(monkeypatch):
    from unittest.mock import Mock

    run = Mock(return_value=capture_format("1280/720"))
    monkeypatch.setattr(doctor, "run", run)
    monkeypatch.setattr(doctor, "camera_online", lambda: True)
    with pytest.raises(ValueError, match="Stop the camera service"):
        doctor.wrist_format(3, 1536, 1920)
    run.assert_called_once_with("v4l2-ctl", "-d", "/dev/video3", "--get-fmt-video")
    monkeypatch.setattr(doctor, "camera_online", lambda: False)
    with pytest.raises(ValueError, match="did not accept"):
        doctor.wrist_format(3, 1536, 1920)
