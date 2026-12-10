"""Exercise the standalone controller with two synthetic gloves and mock Waves."""

import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("dexim.sharpa")

import zmq
from dexim.core.messages import HandState, SkeletonJoint, pack_data_message
from dexim.sharpa.interface import crash_supervisor
from dexim.sharpa.interface.backend import NativeSdkSession
from dexim.sharpa.node.config import (
    InterfaceConfig,
    RetargetingConfig,
    SharpaConfig,
    SharpaNodeConfig,
)
from dexim.sharpa.node.factory import build_node
from dexim.sharpa.teleop import runtime


def publish_test_gloves(messages, enabled, stop, ready, specifications):
    context = zmq.Context()
    publisher = context.socket(zmq.PUB)
    publisher.bind("tcp://127.0.0.1:*")
    messages.put({"endpoint": publisher.getsockopt_string(zmq.LAST_ENDPOINT)})
    ready.set()
    assert enabled.wait(6)
    started = time.monotonic()
    try:
        while not stop.is_set():
            stamp = time.time()
            joints = [
                SkeletonJoint(i, (i * 0.001, 0.0, 0.0), (1, 0, 0, 0)) for i in range(25)
            ]
            for baseline, _, topic in specifications:
                stream = json.loads(Path(baseline).read_text())
                if stream["drop"] and time.monotonic() - started > 3:
                    continue
                frame = HandState(stream["glove_id"], stream["side"], stamp, joints)
                publisher.send_multipart(
                    pack_data_message(topic, stamp, [frame.to_dict()])
                )
            time.sleep(0.01)
    finally:
        for _, output, _ in specifications:
            Path(output).write_text("{}")
        publisher.close(linger=0)
        context.term()


@pytest.mark.parametrize("drop_right", [False, True])
def test_dual_teleop_stops_both_hands(tmp_path, monkeypatch, drop_right):
    class Guardian:
        def __init__(self, command, **_):
            assert command[command.index("--peer") + 1 :][:3] == ["R", "right", "mock"]
            Path(command[command.index("--ready-file") + 1]).touch()
            self.stopped = False

        def poll(self):
            return 0 if self.stopped else None

        def terminate(self):
            self.stopped = True

        def wait(self, timeout):
            assert self.stopped

    def mock_node(config, **kwargs):
        return build_node(
            replace(config, interface=replace(config.interface, mode="mock")), **kwargs
        )

    monkeypatch.setattr(runtime, "publish_manus_streams", publish_test_gloves)
    monkeypatch.setattr(
        runtime, "load_hardware_profile", lambda *_: (None, {"firmware": "mock"})
    )
    monkeypatch.setattr(runtime, "build_node", mock_node)
    monkeypatch.setattr(runtime, "subprocess", SimpleNamespace(Popen=Guardian))
    configs = []
    for number, side in enumerate(("left", "right"), start=1):
        baseline = tmp_path / f"{side}.json"
        baseline.write_text(
            json.dumps(
                {
                    "glove_id": number,
                    "side": side,
                    "drop": drop_right and side == "right",
                    "schema_version": 1,
                    "joint_ids": list(range(25)),
                    "rotation_wxyz": [1, 0, 0, 0],
                    "optimizer_asset_manifest": {
                        "mode": "synthetic mock; no physical qualification"
                    },
                }
            )
        )
        configs.append(
            SharpaNodeConfig(
                sharpa=SharpaConfig(
                    side,
                    number,
                    RetargetingConfig(
                        0, list(range(25)), neutral_alignment=str(baseline)
                    ),
                ),
                interface=InterfaceConfig(
                    mode="hardware",
                    serial=side[0].upper(),
                    sdk_root=str(tmp_path),
                    profile="mock",
                ),
                node_id=f"wave-{side}",
                data_endpoint=f"ipc://{tmp_path}/{side}.sock",
            )
        )

    report_path = tmp_path / "session.json"
    if drop_right:
        with pytest.raises(RuntimeError, match="right Wave:"):
            runtime.run_teleop(configs, seconds=6, report_path=report_path)
    else:
        runtime.run_teleop(configs, seconds=0.2, report_path=report_path)
    report = json.loads(report_path.read_text())
    assert report["completed"] is (not drop_right)
    assert report["disabled_acknowledged"] and report["disconnected"]
    for hand in report["hands"].values():
        assert hand["node"]["accepted_count"] > 0
        assert hand["disabled_acknowledged"] and hand["disconnected"]


def test_sdk_session_assigns_a_single_owner_to_each_hand(tmp_path):
    with NativeSdkSession(tmp_path, ["L", "R"]) as session:
        session.acquire("L")
        session.acquire("R")
        with pytest.raises(RuntimeError, match="cannot acquire L"):
            session.acquire("L")
        with pytest.raises(RuntimeError, match="cannot acquire unexpected"):
            session.acquire("unexpected")
        with (
            pytest.raises(RuntimeError, match="already owns"),
            NativeSdkSession(tmp_path, ["L"]),
        ):
            pass
        session.release("R")
        session.release("L")


def test_crash_supervisor_attempts_both_hands_after_failure(tmp_path, monkeypatch):
    def recover(_, serial, side):
        if serial == "L":
            raise TimeoutError("unreachable")
        return {"serial": serial, "side": side, "disabled_readback": True}

    monkeypatch.setattr(crash_supervisor, "recover_disabled", recover)
    result = crash_supervisor.recover_hands(
        tmp_path, [("L", "left", "sdk"), ("R", "right", "sdk")]
    )
    assert result["hands"]["L"]["error"] == "unreachable"
    assert result["hands"]["R"]["disabled_readback"]
    assert not result["disabled_readback"]
