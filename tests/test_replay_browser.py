"""Exercise the replay picker, including the curses / standby terminal handoff."""

import json
import os
import pty
import select
import subprocess
import sys
import termios
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from teleop import wave_replay as replay
from teleop.utils.replay_browser import Browser, describe, entries
from teleop.utils.replay_controls import ReplayControls, adjust_speed


def recording(path, modified=100, reason=None):
    path.mkdir(parents=True)
    frame = {
        "actions": {
            key: {"qpos": [0] * len(names)} for key, names in replay.JOINTS.items()
        },
        "colors": {
            "color_0": "head.jpg",
            "color_1": "left.jpg",
            "color_2": "right.jpg",
        },
    }
    data = {
        "info": {"robot": "H2", "end_effector": "sharpa_wave", "frequency_hz": 10},
        "data": [frame, frame],
        "incomplete_reason": reason,
    }
    file = path / "data.json"
    file.write_text(json.dumps(data))
    os.utime(file, (modified, modified))
    return path


def test_folders_and_metadata(tmp_path):
    task = tmp_path / "pick cube"
    recording(tmp_path / "old" / "episode_0000")
    older = recording(task / "episode_0000", 120, "lost frames")
    recent = recording(task / "episode_0001", 150)
    (tmp_path / "other").mkdir()
    rows = entries(tmp_path, tmp_path)
    assert [(row.path.name, row.count) for row in rows] == [
        ("pick cube", 2),
        ("old", 1),
    ]
    assert [row.path for row in entries(task, tmp_path)] == [recent, older]
    assert describe(recent, replay.load_episode) == (
        "0.1s  2 frames",
        "H2 / sharpa_wave    Head / Left wrist / Right wrist",
    )
    assert describe(older, replay.load_episode) == ("Incomplete", "lost frames")
    broken = task / "episode_0002"
    broken.mkdir()
    assert describe(broken, replay.load_episode)[0] == "Unfinished"
    (broken / "data.json").write_text("{")
    assert describe(broken, replay.load_episode)[0] == "Invalid"


def test_incomplete_offline_only(tmp_path, monkeypatch):
    path = recording(tmp_path / "task" / "episode_0001", reason="lost frames")
    choose = Mock(side_effect=[path, None, path])
    monkeypatch.setattr(Browser, "choose", choose)
    hardware = Mock()
    viewer = Mock()
    monkeypatch.setattr(replay, "replay", hardware)
    monkeypatch.setattr(replay, "visualize", viewer)
    replay.main([])
    hardware.assert_not_called()
    assert choose.call_count == 2
    replay.main(["--visualize", "--speed", "2"])
    assert viewer.call_args.args[0] == path
    assert viewer.call_args.args[-1] == 2


def test_controls_only_change_selection_and_speed_in_standby():
    controls = ReplayControls()
    for phase in ("playing", "paused", "starting", "homing"):
        controls.phase = phase
        controls.press("-")
        controls.press("b")
        assert controls.speed == 1 and not controls.browse
    controls.phase = "standby"
    controls.press("-")
    controls.press("b")
    controls.press(" ")
    assert controls.browse and controls.speed == 0.9 and controls.phase == "standby"
    assert adjust_speed(1, "+") == 1
    assert adjust_speed(1, "+", True) == 1.1
    assert adjust_speed(0.1, "-") == 0.1


@pytest.mark.parametrize("direct", [True, False])
def test_browser_terminal(tmp_path, direct):
    path = recording(tmp_path / "pick cube" / "episode_0000")
    recording(path.parent / "episode_0001", 150, "lost frames")
    master, slave = pty.openpty()
    before = termios.tcgetattr(slave)
    root = Path(__file__).resolve().parents[1]
    command = [root / "ts_teleop", "replay", "--speed", "0.5"]
    command.extend([path] if direct else ["--data-dir", tmp_path])
    process = subprocess.Popen(
        command,
        cwd=root,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env={**os.environ, "TERM": "xterm-256color", "WAVE_XR_PYTHON": sys.executable},
    )

    def expect(message):
        end = time.monotonic() + 5
        data = b""
        while message not in data:
            assert select.select([master], [], [], max(0, end - time.monotonic()))[0], (
                data
            )
            data += os.read(master, 8192)
        return data

    try:
        if not direct:
            expect(b"pick cube")
            os.write(master, b"\r")
            expect(b"Incomplete")
            os.write(master, b"\r")
            expect(b"Cannot load")
            os.write(master, b"\x1bOB\r")  # xterm cursor down
        output = expect(b"[STANDBY]")
        assert b"episode_0000" in output
        assert b"connect Wave (no motion)" in output
        os.write(master, b"l")
        expect(b"[L] loop ON")
        os.write(master, b"-b")
        expect(b"Q Quit")
        os.write(master, b"\r")
        assert b"[L] loop ON" in expect(b"[STANDBY] 0.4x")
        os.write(master, b"b")
        expect(b"Q Quit")
        os.write(master, b"\x7f")
        expect(b"2 episodes")
        os.write(master, b"q")
        assert process.wait(timeout=3) == 0
        assert termios.tcgetattr(slave) == before
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)
        os.close(slave)


def test_stereo_channel_labels(tmp_path):
    from teleop.utils.recording_images import STEREO_CHANNELS

    path = tmp_path / "episode_0001"
    recording(path)
    file = path / "data.json"
    episode = json.loads(file.read_text())
    episode["info"]["camera_channels"] = STEREO_CHANNELS
    for frame in episode["data"]:
        frame["colors"]["color_3"] = "wrist.jpg"
    file.write_text(json.dumps(episode))
    assert "Head left / Head right / Left wrist / Right wrist" in describe(path, replay.load_episode)[1]
