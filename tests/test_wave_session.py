"""Wave telemetry and Host PC control tests."""

import math
import time
from dataclasses import replace
from unittest.mock import Mock

import numpy as np
import pytest

pytest.importorskip("dexim.sharpa")
import zmq
from dexim.core.messages import (
    HandState,
    TopicBuilder,
    pack_data_message,
)

from teleop.robot_control.wave_session import WaveTelemetry


def until(check, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.01)
    pytest.fail("Timed out waiting for Wave")


def test_wave_telemetry_tracks_streams_independently_and_ignores_older_samples(monkeypatch):
    now = 100.0
    monkeypatch.setattr(time, "time", lambda: now)
    context = zmq.Context()
    publisher = context.socket(zmq.XPUB)
    publisher.bind("tcp://127.0.0.1:*")
    endpoint = publisher.getsockopt_string(zmq.LAST_ENDPOINT)
    telemetry = WaveTelemetry(endpoint, "hand", max_sample_age=0.3)
    topics = TopicBuilder()
    observation = topics.observation.joint_state("hand")
    action = topics.action.joint_cmd("hand")
    measured = [0.1] * 22
    accepted = [0.2] * 22

    def send(topic, stamp, positions):
        publisher.send_multipart(pack_data_message(
            topic, now if topic == observation else stamp,
            {"stamp": stamp, "q": positions},
        ))

    def wait_for_subscription(topic_set):
        while publisher.poll(0):
            subscribed, *topic = publisher.recv()
            if subscribed:
                topic_set.add(bytes(topic))
        return {observation, action} <= topic_set

    try:
        assert telemetry.recording_positions() == ([], [])
        subscriptions = set()
        until(lambda: wait_for_subscription(subscriptions))
        send(observation, now, measured)
        send(observation, now - 0.1, [0.0] * 22)
        send(action, now, accepted)
        until(lambda: telemetry.recording_positions() == (measured, accepted))
        assert telemetry.recording_stamps == {"state": now, "action": now}

        now += 0.4
        send(observation, now, measured)
        until(lambda: telemetry.recording_positions() == (measured, []))
        assert telemetry.recording_stamps == {"state": now}
        send(action, now, accepted)
        until(lambda: telemetry.recording_positions() == (measured, accepted))
    finally:
        telemetry.close()
        publisher.close(linger=0)
        context.term()


@pytest.fixture
def mock_wave_node(monkeypatch):
    from dexim.sharpa.model import mock_model
    from dexim.sharpa.node import node as node_module
    from dexim.sharpa.node.config import (
        RetargetingConfig,
        SharpaConfig,
        SharpaNodeConfig,
    )

    monkeypatch.setattr(
        node_module.PubSubDeviceNode,
        "__init__",
        lambda self, **_: setattr(self, "is_publishing", True),
    )
    receiver = Mock()
    receiver.receive.return_value = None
    publisher = Mock()
    monkeypatch.setattr(node_module, "SkeletonReceiver", lambda *_: receiver)
    monkeypatch.setattr(node_module, "DataPlanePublisher", lambda *_: publisher)

    model = mock_model()
    interface = Mock(model=model, fault=None, generation=1, feedback_age_s=None, timings={})
    interface.is_connected.return_value = True
    retargeter = Mock(joint_names=model.names, generation=1)
    config = SharpaNodeConfig(
        sharpa=SharpaConfig("left", 42, RetargetingConfig(0, list(range(25)), result_timeout_s=0.1)),
        input_timeout_s=0.4,
    )
    clock = Mock(return_value=100.0)
    node = node_module.SharpaControlNode(
        config, interface=interface, retargeter=retargeter, subscriber=Mock(),
        monotonic=clock, wall_clock=clock,
    )
    monkeypatch.setattr(node, "report_status", Mock())
    node.generation = 1
    node._requested = node._armed = True
    return node, clock, receiver, publisher


@pytest.mark.parametrize("weight", [None, 0.0, 0.25, 1.0])
def test_wave_target_uses_remaining_source_lifetime(mock_wave_node, monkeypatch, weight):
    from dexim.sharpa.node import node as node_module
    from dexim.sharpa.node.retargeter import RetargetingResult

    node, clock, receiver, publisher = mock_wave_node
    node._source_floor = 99.0
    node.interface.accepted_command = np.ones(22)
    node.tracking_weight = weight
    monkeypatch.setattr(node_module, "normalize_hand_state", Mock(return_value=np.zeros((25, 7))))
    receiver.receive.return_value = HandState(42, "left", 99.61, [])
    node.retargeter.poll.return_value = RetargetingResult(
        frame_index=1, side="left", glove_id=42, generation=1,
        submitted_at=100.0, completed_at=100.0, deadline=100.1, q=np.zeros(22),
        accepted=True, rejection_reason=None, solver_success=True, native_success=True,
        return_status="success",
        solve_time_s=0.001, joint_names=node.interface.model.names,
    )
    node._run_pipeline()
    assert node.fault is None
    assert node.retargeter.submit.call_args.kwargs["deadline"] == pytest.approx(100.01)
    assert node.interface.write.call_args.kwargs["deadline"] == pytest.approx(100.01)
    expected = 0.0 if weight is None else 1.0 - weight
    np.testing.assert_allclose(node.interface.write.call_args.args[0].q, expected)
    # The mock still acknowledges the old target, so a limited step stays pending.
    assert node.tracking_weight == weight
    publisher.publish_action.assert_called_once()

    receiver.receive.return_value = None
    clock.return_value = max(100.02, node._next_tick)
    node._run_pipeline()
    assert node.fault == "input freshness deadline exceeded"
    node.interface.write.assert_called_once()
    node.interface.disarm.assert_called_once()


@pytest.mark.parametrize("recover", [True, False])
def test_wave_skips_failed_solve_without_renewing_deadline(mock_wave_node, recover):
    from dexim.sharpa.node.retargeter import RetargetingResult

    node, clock, _, publisher = mock_wave_node
    interface, retargeter = node.interface, node.retargeter
    node._input_at = 100.0
    failure = RetargetingResult(
        frame_index=1, side="left", glove_id=42, generation=1,
        submitted_at=100.0, completed_at=100.0, deadline=100.2, q=None,
        accepted=False, rejection_reason="native optimizer reported failure",
        solver_success=False, native_success=False, return_status="iteration limit",
        solve_time_s=0.001, joint_names=interface.model.names,
    )
    retargeter.poll.return_value = failure
    node._run_pipeline()
    assert node.fault is None
    assert node._requested and node._armed
    assert node.rejected_count == 1
    assert node.last_rejection["solver_status"] == "iteration limit"
    assert node._result_due_at == pytest.approx(100.1)
    interface.write.assert_not_called()
    publisher.publish_action.assert_not_called()

    if recover:
        clock.return_value = 100.05
        retargeter.poll.return_value = replace(
            failure, frame_index=2, accepted=True, rejection_reason=None, q=np.zeros(22),
            solver_success=True, native_success=True, return_status="success",
        )
        node._run_pipeline()
        assert node.fault is None and node.accepted_count == 1
        assert node._result_due_at is None
        interface.write.assert_called_once()
        publisher.publish_action.assert_called_once()
    else:
        clock.return_value = node._input_at = 100.11
        retargeter.poll.return_value = replace(failure, frame_index=2, submitted_at=100.11)
        node._run_pipeline()
        assert node.fault == "optimizer result deadline exceeded"
        interface.write.assert_not_called()
        interface.disarm.assert_called_once()


def test_wave_poc_tolerance_only_accepts_armed_feedback(monkeypatch):
    from dexim.core.robot_interface import JointCommand
    from dexim.sharpa.interface import sharpa_interface as interface_module
    from dexim.sharpa.interface.backend import MockBackend
    from dexim.sharpa.model import mock_model

    model = mock_model()
    profile = {
        "serial": "test-wave", "side": "left", "firmware": "test",
        "arm_sequence": ["verify_source", "verify_mode", "seed", "enable"],
        "stop_sequence": ["disable"], "joint_names": model.names,
        "lower": model.lower, "upper": model.upper, "max_velocity": model.max_velocity,
        "feedback_limit_tolerance_rad": math.radians(5),
    }
    backend = MockBackend()
    monkeypatch.setattr(interface_module, "NativeBackend", lambda *_: backend)
    interface = interface_module.SharpaInterface(
        model, serial="test-wave", sdk_root="unused", profile=profile,
        command_timeout_s=1.0,
    )
    try:
        interface.connect()
        interface.arm(1)
        backend.q[0] = model.upper[0] + math.radians(2)
        measured = interface.read()
        assert measured.q[0] == pytest.approx(backend.q[0])
        with pytest.raises(ValueError, match="joint position exceeds"):
            interface.write(JointCommand(q=measured.q, stamp=time.time()))

        interface.disarm()
        with pytest.raises(ValueError, match="feedback for left_thumb_CMC_FE"):
            interface.read()

        backend.q[0] = 0.0
        interface.disconnect()
        interface.connect()
        interface.arm(interface.generation + 1)
        backend.q[0] = model.upper[0] + math.radians(6)
        with pytest.raises(ValueError, match="feedback for left_thumb_CMC_FE"):
            interface.read()
        assert interface.fault is not None
    finally:
        interface.close()
