"""Run the remote controller, XR client and mock Wave pair on loopback."""

import socket
import threading
import time

import pytest

pytest.importorskip("dexim.sharpa")
from dexim.sharpa.teleop import remote, runtime
from test_wave_dual_teleop import mock_pair

from teleop.robot_control import remote_wave
from teleop.robot_control.wave_session import WaveTelemetry


def test_remote_session(tmp_path, monkeypatch):
    configs = mock_pair(tmp_path, monkeypatch)
    local = "127.0.0.1"
    with socket.socket() as a, socket.socket() as b, socket.socket() as c:
        for sock in a, b, c:
            sock.bind((local, 0))
        for cfg, sock in zip(configs, (a, b)):
            cfg.data_endpoint = f"tcp://127.0.0.1:{sock.getsockname()[1]}"
        for module in (remote, remote_wave):
            monkeypatch.setattr(module, "PORT", c.getsockname()[1])
    monkeypatch.setattr(remote, "BIND", local)
    monkeypatch.setattr(remote_wave, "BROADCAST", local)
    finished = threading.Event()
    failures = []
    original = remote.serve

    def exercise(nodes):
        try:
            client = remote_wave.RemoteWaveController()
            assert all(node.paused for node in nodes.values())
            telemetry = WaveTelemetry(*client.endpoints["left"], 0.3)
            try:
                deadline = time.monotonic() + 2
                while not telemetry.recording_positions()[0]:
                    assert time.monotonic() < deadline, "no standby measurements"
                    time.sleep(0.01)
                client.start()
                assert all(node.active for node in nodes.values())
                client.record_start("episode_0001")
                client.tick()
                deadline = time.monotonic() + 1
                while not telemetry.recording_positions()[1]:
                    assert time.monotonic() < deadline
                    client.tick()
                    time.sleep(0.01)
                with pytest.raises(RuntimeError, match="another XR"):
                    remote_wave.RemoteWaveController(local)
                client.record_stop()
                client.close()
                assert all(node.paused for node in nodes.values())
            finally:
                telemetry.close()
                client.close()

            replay = remote_wave.RemoteWaveController(local)
            replay.replay_start([0.0] * 22, [0.0] * 22)
            replay.replay_target([0.01] * 22, [0.02] * 22)
            time.sleep(0.1)
            assert nodes["right"].replay_target == [0.02] * 22
            replay.socket.close()  # Abrupt XR loss must release both hands.
            time.sleep(remote.TIMEOUT + 0.35)
            assert all(node.paused for node in nodes.values())
            new = remote_wave.RemoteWaveController(local)
            new.start()
            new.close()
            interrupted = remote_wave.RemoteWaveController(local)
            interrupted.start(cancelled=lambda: True)
            interrupted.close()
            assert all(node.paused for node in nodes.values())
        except BaseException as exc:  # noqa: BLE001 - propagate worker failures to pytest
            failures.append(exc)
        finally:
            finished.set()

    def serve(configs, nodes, control, check):
        def monitor():
            check()
            if finished.is_set():
                raise KeyboardInterrupt

        thread = threading.Thread(target=exercise, args=(nodes,), daemon=True)
        thread.start()
        original(configs, nodes, control, monitor)

    monkeypatch.setattr(remote, "serve", serve)
    report = runtime.run_teleop(
        configs, remote=True, report_path=tmp_path / "report.json"
    )
    if failures:
        raise failures[0]
    assert report["disabled_acknowledged"]
    assert report["disconnected"]
