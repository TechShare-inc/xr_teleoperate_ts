"""Wave telemetry and Host PC control tests."""

import math
import sys
import time
from dataclasses import replace
from unittest.mock import Mock

import numpy as np
import pytest

pytest.importorskip("dexim.sharpa")
import yaml
import zmq
from dexim.core.messages import (
    HandState,
    SkeletonJoint,
    TopicBuilder,
    pack_data_message,
)

from teleop.robot_control.wave_session import SharpaXRSession, WaveSession, WaveTelemetry


@pytest.fixture
def mock_wave(tmp_path):
    context = zmq.Context()
    publisher = context.socket(zmq.PUB)
    publisher.bind("tcp://127.0.0.1:*")
    config = tmp_path / "mock.yaml"
    joint_ids = list(range(25))
    config.write_text(
        yaml.safe_dump(
            {
                "sharpa": {
                    "side": "left",
                    "glove_id": 42,
                    "retargeting": {"root_joint_id": 0, "joint_ids": joint_ids},
                },
                "subscriber": {"address": publisher.getsockopt_string(zmq.LAST_ENDPOINT)},
                "interface": {"mode": "mock"},
            }
        )
    )
    topic = TopicBuilder().observation.hand_state("manus", "left")
    started = time.monotonic()

    def publish(stamp=None):
        stamp = time.time() if stamp is None else stamp
        elapsed = time.monotonic() - started
        joints = [
            SkeletonJoint(
                i,
                (
                    i * 0.001,
                    i * 0.0001 * math.sin(elapsed),
                    -i * 0.0005 * (1 + math.sin(elapsed * 3)),
                ),
                (1, 0, 0, 0),
            )
            for i in joint_ids
        ]
        message = HandState(42, "left", stamp, joints)
        publisher.send_multipart(pack_data_message(topic, stamp, [message.to_dict()]))

    session = WaveSession(sys.executable, config, simulation=True)
    try:
        yield session, publish
    finally:
        try:
            session.close()
        finally:
            publisher.close(linger=0)
            context.term()
    assert session.process.poll() is not None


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


@pytest.mark.parametrize("input_after_start", [None, False, True])
def test_wave_requires_operator_start_and_fresh_input(mock_wave, input_after_start):
    session, publish = mock_wave

    def standby():
        publish()
        session.check()
        return session.side == "left"

    until(standby)
    for _ in range(20):
        publish()
        session.check()
        assert session.recording_positions() == ([], [])
        time.sleep(0.01)
    if input_after_start is None:
        return

    before_start = time.time()
    session.start()
    actions = set()

    def record():
        publish()
        session.check()
        state, action = session.recording_positions()
        if action and state:
            assert len(state) == len(action) == 22
            assert set(session.recording_stamps) == {"state", "action"}
            assert min(session.recording_stamps.values()) > before_start
            actions.add(tuple(action))
        return len(actions) >= 3

    if input_after_start:
        until(record)

    def check_fault():
        if not input_after_start:
            publish(before_start)
        session.check()

    with pytest.raises(RuntimeError, match="(?i)input|source|target deadline expired"):
        until(check_fault)
    publish()
    assert session.process.wait(timeout=5) != 0


@pytest.mark.parametrize("stall_xr", [False, True])
def test_wave_stops_while_tracking(mock_wave, stall_xr):
    session, publish = mock_wave

    def standby():
        publish()
        session.check()
        return session.side is not None

    until(standby)
    session.start()

    def tracking():
        publish()
        session.check()
        return bool(session.recording_positions()[1])

    until(tracking)
    if not stall_xr:
        session.close()
        assert session.process.returncode == 0
        return

    deadline = time.monotonic() + 4
    while session.process.poll() is None and time.monotonic() < deadline:
        publish()
        time.sleep(0.01)
    assert session.process.poll() == 1
    with pytest.raises(RuntimeError, match="XR heartbeat lost"):
        session.check()


def test_wave_cleans_up_after_configuration_error(tmp_path):
    config = tmp_path / "invalid.yaml"
    config.write_text("{}")
    session = WaveSession(sys.executable, config, simulation=True)
    try:
        with pytest.raises(RuntimeError, match="Invalid configuration"):
            until(session.check)
    finally:
        session.close()
    assert session.process.poll() != 0


@pytest.mark.parametrize("mode", ["controller", "hand"])
def test_sharpa_xr_drives_and_records_both_hands(tmp_path, mode):
    session = SharpaXRSession(
        sys.executable, tmp_path, ("left", "right"), mode, simulation=True
    )
    # Valid 25-point hands with right-angle bends at alternating joints.
    points = np.array([(i // 2, (i + 1) // 2, 0) for i in range(25)]) * 0.01
    data = Mock(
        left_ctrl_triggerValue=2.0, right_ctrl_triggerValue=5.0,
        left_hand_pos=points, right_hand_pos=points,
    )
    try:
        session.wait_ready(lambda: False, timeout=5)
        assert session.side == "left"
        session.start()
        time.sleep(0.3)  # Waiting for the first XR event is not tracking loss.

        def recorded():
            session.update(data, time.monotonic())
            session.check()
            hands = session.recording_by_side()
            return all(
                len(q) == 22 and len(target) == 22 and any(value > 0 for value in target)
                for q, target in hands.values()
            )

        until(recorded)
        assert session.tracking
        session.set_paused(True)
        assert not session.tracking
        time.sleep(0.35)
        session.check()
        session.set_paused(False)
        time.sleep(0.35)
        session.check()
        until(recorded)
        if mode == "controller":
            with pytest.raises(RuntimeError, match="input stopped updating"):
                until(session.check)
    finally:
        assert session.close() == (mode != "controller")
    assert session.process.returncode == (1 if mode == "controller" else 0)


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


@pytest.mark.parametrize("with_offsets", [False, True])
def test_wave_feedback_is_not_a_command(monkeypatch, with_offsets):
    from dexim.core.robot_interface import JointCommand
    from dexim.sharpa.interface import sharpa_interface as interface_module
    from dexim.sharpa.interface.backend import MockBackend
    from dexim.sharpa.model import mock_model

    model = mock_model("right")
    ring = model.names.index("right_ring_PIP")
    model.lower[ring], model.upper[ring] = 0.0, 1.6581
    profile = {
        "serial": "test-wave", "side": "right", "firmware": "test",
        "arm_sequence": ["verify_source", "verify_mode", "seed", "enable"],
        "stop_sequence": ["disable"], "joint_names": model.names,
        "lower": model.lower, "upper": model.upper, "max_velocity": model.max_velocity,
        "feedback_limit_tolerance_rad": 0.0,
    }
    if with_offsets:
        profile.update(max_target_offset=np.ones(22), max_feedback_offset=np.ones(22))

    class Backend(MockBackend):
        def arm(self):
            super().arm()
            return self.q.copy()

        def limit_target(self, q):
            return q

        def check_neutral(self, armed):
            assert armed == self.armed

    backend = Backend()
    backend.q[ring] = -0.0011
    monkeypatch.setattr(interface_module, "NativeBackend", lambda *_: backend)
    interface = interface_module.SharpaInterface(
        model, serial="test-wave", sdk_root="unused", profile=profile,
        command_timeout_s=1.0,
    )
    try:
        interface.connect()
        interface.check_neutral()
        interface.arm(1)
        assert interface.read().q[ring] == pytest.approx(-0.0011)
        interface.write(JointCommand(q=np.zeros(22), stamp=time.time()))
        assert backend.q[ring] == 0
        backend.q[ring] = model.upper[ring] + math.radians(6)
        measured = interface.read()
        assert measured.q[ring] == pytest.approx(backend.q[ring])
        with pytest.raises(ValueError, match="joint position exceeds"):
            interface.write(JointCommand(q=measured.q, stamp=time.time()))
        interface.disarm()
        assert interface.read().q[ring] == pytest.approx(backend.q[ring])
        assert interface.fault is None
        backend.q[ring] = np.nan
        with pytest.raises(ValueError, match="22 finite values"):
            interface.read()
    finally:
        interface.close()
