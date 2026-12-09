"""Mock Wave process integration, runnable from the pinned Sharpa environment."""

import math
import sys
import time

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

from teleop.robot_control.wave_session import WaveSession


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
