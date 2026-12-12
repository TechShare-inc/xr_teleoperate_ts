"""Real loopback registration and discovery with OS routing and hardware stubbed."""

import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from integrations.sharpa.tools import relay_wave_udp as relay
from teleop.robot_control import remote_wave as xr

network = relay.network


def wait_for(predicate):
    deadline = time.monotonic() + 4
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.mark.parametrize("host_first", [False, True])
def test_registration_and_dhcp_replacement(monkeypatch, host_first):
    gateway = "127.0.0.1"
    with socket.socket() as sock:
        sock.bind((gateway, 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(network, "RELAY_PORT", port)
    monkeypatch.setattr(xr, "RELAY_PORT", port)
    monkeypatch.setattr(network, "WAVE_STREAMS", ())
    host = "127.0.0.2"
    events = []

    def routes(address, *, configure):
        assert configure and address == gateway
        events.append(("routes", host))
        return host

    def forward(address, cleanup):
        events.append(("enable", address))
        cleanup.callback(events.append, ("disable", address))

    monkeypatch.setattr(network, "prepare_routes", routes)
    monkeypatch.setattr(network, "configure_forwarding", forward)
    monkeypatch.setattr(network, "check_hands", lambda: events.append(("check", host)))

    with ThreadPoolExecutor(max_workers=3) as workers, ExitStack() as stack:
        first = network.register(gateway, timeout=3)
        if host_first:
            pending = workers.submit(stack.enter_context, first)
            wait_for(lambda: events)
            time.sleep(0.05)
        supervisor, reader = socket.socketpair()
        stack.enter_context(reader)
        service = workers.submit(relay.relay, None, gateway, False, reader)
        try:
            if host_first:
                link = pending.result(timeout=5)
            else:
                wait_for(lambda: xr.registered_host() == "")
                link = stack.enter_context(first)
            assert xr.registered_host() == host
            assert events == [("routes", host), ("enable", host), ("check", host)]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as ready:
                ready.bind((host, 0))
                ready.settimeout(2)
                monkeypatch.setattr(xr, "PORT", ready.getsockname()[1])
                result = workers.submit(xr.discover)
                message, peer = ready.recvfrom(128)
                assert message == b"xr-wave-v1?"
                ready.sendto(b"xr-wave-v1!", peer)
                assert result.result(timeout=2) == host
            host = "127.0.0.3"
            with (
                pytest.raises(RuntimeError, match="already has"),
                network.register(gateway),
            ):
                pytest.fail("second host accepted")
            assert xr.registered_host() == "127.0.0.2"
            link.close()
            wait_for(lambda: xr.registered_host() == "")
            assert events[-1] == ("disable", "127.0.0.2")
            stack.enter_context(network.register(gateway))
            assert xr.registered_host() == host
        finally:
            supervisor.close()
            service.result(timeout=3)
        assert events[-1] == ("disable", host)


def test_route_setup_only_adds_missing_hand(monkeypatch):
    gateway = "192.168.125.163"
    first, second = (item[0] for item in network.WAVE_STREAMS)
    commands = []

    def route(address):
        result = {"dev": "wlan0", "prefsrc": "192.168.125.42"}
        if address == first or (address == second and commands):
            result["gateway"] = gateway
        return result

    monkeypatch.setattr(network, "route_to", route)
    monkeypatch.setattr(
        network.subprocess, "run", lambda cmd, check: commands.append(cmd)
    )
    assert network.prepare_routes(gateway, configure=True) == "192.168.125.42"
    network.prepare_routes(gateway, configure=True)
    assert commands == [
        ["nmcli", "device", "modify", "wlan0", "+ipv4.routes", f"{second}/32 {gateway}"]
    ]


def test_partial_forwarding_failure_rolls_back_owned_changes(tmp_path, monkeypatch):
    host = "192.168.125.33"
    first, second = (item[0] for item in network.WAVE_STREAMS)
    routes = {
        host: ("usb", "192.168.125.163"),
        first: ("right", "192.168.123.163"),
        second: ("left", "192.168.124.163"),
    }
    original = {"usb": "0\n", "right": "1\n", "left": "0\n"}
    for dev, state in original.items():
        (tmp_path / dev).mkdir()
        (tmp_path / dev / "forwarding").write_text(state)

    def route(address):
        dev, source = routes[address]
        return {"dev": dev, "prefsrc": source}

    rules = []

    def run(cmd, **_kwargs):
        if "-C" in cmd:
            return SimpleNamespace(returncode=1)
        if "-A" in cmd and f"{second}/32" in cmd:
            raise OSError("cannot add second rule")
        rules.append(cmd)

    monkeypatch.setattr(network, "direct_route", route)
    monkeypatch.setattr(network, "Path", lambda _: tmp_path)
    monkeypatch.setattr(network.subprocess, "run", run)
    with pytest.raises(OSError, match="second rule"), ExitStack() as stack:
        network.configure_forwarding(host, stack)
    assert len(rules) == 2 and "-A" in rules[0] and "-D" in rules[1]
    assert rules[0][5:] == rules[1][5:]
    for dev, state in original.items():
        assert (tmp_path / dev / "forwarding").read_text() == state


def test_cancel_while_relay_waits_for_host(monkeypatch):
    monkeypatch.setattr(xr, "registered_host", lambda: "")
    with pytest.raises(KeyboardInterrupt):
        xr.discover(cancelled=lambda: True)


def test_relay_loss_during_discovery_does_not_fall_back_to_broadcast(monkeypatch):
    replies = iter(["", None])
    monkeypatch.setattr(xr, "registered_host", lambda: next(replies))
    with pytest.raises(RuntimeError, match="Thor relay disconnected"):
        xr.discover()
