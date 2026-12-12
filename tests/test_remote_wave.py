"""Run the remote controller, XR client and mock Wave pair on loopback."""

import json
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
    configs[0].node_id, configs[1].node_id = "sharpa", "sharpa-right"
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
    monkeypatch.setattr(remote_wave, "registered_host", lambda: None)
    finished = threading.Event()
    failures = []
    original = remote.serve

    def exercise(nodes):
        try:
            client = remote_wave.RemoteWaveController()
            assert all(node.paused for node in nodes.values())
            assert client.endpoints["left"][1] == "sharpa-left"
            assert client.endpoints["right"][1] == "sharpa-right"
            telemetry = WaveTelemetry(*client.endpoints["left"], 0.3)
            try:
                deadline = time.monotonic() + 2
                while not telemetry.recording_positions()[0]:
                    assert time.monotonic() < deadline, "no standby measurements"
                    time.sleep(0.01)
                for node in nodes.values():
                    node.interface._backend.q.fill(0.25)
                def finish_blend():
                    assert client.mode == "syncing"
                    with pytest.raises(RuntimeError, match="unavailable"):
                        client.record_start("too_early")
                    client.blend(0.5)
                    client._call("tick")
                    assert all(n.tracking_weight == 0.5 for n in nodes.values())
                    client.blend(1.0)
                    deadline = time.monotonic() + 2
                    while client.mode != "tracking":
                        assert time.monotonic() < deadline
                        client.tick()
                        time.sleep(0.01)
                    assert all(n.tracking_weight is None for n in nodes.values())

                client.start(neutral=True, blend=True)
                assert all(n.tracking_weight == 0 for n in nodes.values())
                finish_blend()
                assert all(node.neutral_reached for node in nodes.values())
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
                client.set_paused(True)
                assert all(n.tracking_weight == 0 for n in nodes.values())
                client.set_paused(False, blend=True)
                finish_blend()
                client.set_paused(True)
                assert client.standby(neutral=True)
                assert all(n.paused and n.tracking_weight is None for n in nodes.values())
                client.start(neutral=True)
                assert client.close(neutral=True) is True
                assert all(not node.interface._backend.q.any() for node in nodes.values())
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


def test_relay_loss_stops_active_pair(tmp_path, monkeypatch):
    configs = mock_pair(tmp_path, monkeypatch)
    address = "127.0.0.2"
    with socket.socket() as a, socket.socket() as b:
        for config, sock in zip(configs, (a, b)):
            sock.bind((address, 0))
            config.data_endpoint = f"tcp://127.0.0.1:{sock.getsockname()[1]}"

    def disconnect(prepared, nodes, control, check):
        assert all(c.data_endpoint.startswith(f"tcp://{address}:") for c in prepared)
        control.send_multipart([b"control", b"START"])
        deadline = time.monotonic() + 5
        while not all(node.active for node in nodes.values()):
            check()
            assert time.monotonic() < deadline
            time.sleep(0.01)
        thor.close()
        while time.monotonic() < deadline:
            check()
            time.sleep(0.01)
        pytest.fail("Host kept running after the relay closed")

    monkeypatch.setattr(remote, "serve", disconnect)
    path = tmp_path / "relay-loss.json"
    with socket.create_server(("127.0.0.1", 0)) as listener, socket.socket() as link:
        link.bind((address, 0))
        link.connect(listener.getsockname())
        thor, _ = listener.accept()
        with thor, pytest.raises(RuntimeError, match="Thor relay disconnected"):
            runtime.run_teleop(configs, remote=True, report_path=path, link=link)
    report = json.loads(path.read_text())
    assert report["disabled_acknowledged"] and report["disconnected"]
