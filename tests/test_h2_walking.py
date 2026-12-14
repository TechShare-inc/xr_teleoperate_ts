from multiprocessing import Value
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from teleop.utils import h2_walking as h2


@pytest.fixture
def walk(monkeypatch):
    client = Mock()
    client.GetFsmId.return_value = (0, 4)
    client.SetVelocity.return_value = 0
    clock = Mock(return_value=10.0)
    monkeypatch.setattr(h2, "time", SimpleNamespace(monotonic=clock, time=clock))
    data = SimpleNamespace(left_ctrl_thumbstickValue=[0, 0], right_ctrl_thumbstickValue=[0, 0],
                           right_ctrl_bButton=False, left_ctrl_thumbstick=False,
                           right_ctrl_thumbstick=False)
    w = h2.Walking(client, False, .10, .15)
    def step(held=True, left=(0, -1), turn=0, delay=.04, fresh=True):
        stamp = clock.return_value
        clock.return_value += delay
        data.right_ctrl_bButton = held
        data.left_ctrl_thumbstickValue = left
        data.right_ctrl_thumbstickValue = (turn, 0)
        w.update(data, stamp if fresh else None)
    return w, step, data


def test_deadman_and_limits(walk):
    w, step, _ = walk
    step()
    step(False)
    step()
    w.client.SetVelocity.assert_not_called()
    step(False, (.1, -.1))
    step(turn=1)
    assert w.velocity == pytest.approx((.016, 0, -.032))
    for _ in range(20):
        step(left=(-1, -1), turn=-1)
    assert w.velocity == pytest.approx((.1 / 2**.5, .1 / 2**.5, .15))
    step(False)
    w.client.SetVelocity.assert_called_with(0, 0, 0, h2.LEASE)
    assert not w.ready


@pytest.mark.parametrize("fresh", [False, True])
def test_timeout_requires_release(walk, fresh):
    w, step, _ = walk
    step(False, (0, 0))
    step()
    assert w.pending
    step(delay=.2, fresh=fresh)
    step()
    assert w.velocity == h2.ZERO and not w.ready
    step(False, (0, 0))
    step()
    assert w.pending


def test_rpc_failure_and_retry(walk):
    w, step, _ = walk
    step(False, (0, 0))
    w.client.SetVelocity.side_effect = [1, 0]
    with pytest.raises(RuntimeError):
        step()
    w.stop()
    w.client.SetVelocity.assert_called_with(0, 0, 0, h2.LEASE)


def test_fsm_change_stops(walk):
    w, step, _ = walk
    step(False, (0, 0))
    for _ in range(6):
        step()
    w.client.GetFsmId.return_value = (0, 703)
    with pytest.raises(RuntimeError, match="FSM"):
        w.check_mode()
    assert w.velocity == h2.ZERO


def test_two_clicks(walk):
    w, step, data = walk
    step(False, (0, 0))
    step()
    data.left_ctrl_thumbstick = data.right_ctrl_thumbstick = True
    with pytest.raises(RuntimeError, match="damping"):
        step()
    assert not w.pending
    w.client.Damp.assert_called_once()


def test_r3_read_only(walk):
    w, _, data = walk
    r3 = h2.Walking(w.client, True, .1, .15)
    r3.update(data, 10)
    r3.stop()
    assert {c[0] for c in w.client.method_calls} == {"GetFsmId"}


def test_event_consumed_once():
    flag = Value("b", True)
    poll, stamp = h2.take_event(flag, 1)
    assert stamp == 1
    assert h2.take_event(flag, poll)[1] is None


def test_odometry_expires(walk):
    odo = h2.Odometry.__new__(h2.Odometry)
    odo.receive(SimpleNamespace(position=[1, 2, 3], velocity=[0]*3, imu_state=SimpleNamespace(rpy=[0]*3)))
    assert odo.latest()["position"] == [1, 2, 3]
    h2.time.monotonic.return_value += .3
    assert odo.latest() is None
