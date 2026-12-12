#!/usr/bin/env python3
"""Route the Wave hands to one operator-started Host PC at a time."""

import argparse
import select
import signal
import socket
import subprocess
import sys
from contextlib import ExitStack
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

# Thor only needs the standard library, not a Dexim installation.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dexim.sharpa import network


def stop_relay(_signum, _frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=IPv4Address, help="Pin a manual Host PC address")
    parser.add_argument("--gateway", type=IPv4Address, default=network.GATEWAY)
    parser.add_argument(
        "--configure",
        action="store_true",
        help="Also configure forwarding in pinned mode",
    )
    parser.add_argument(
        "--watch-stdin",
        action="store_true",
        help="Exit when the supervisor closes stdin",
    )
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, stop_relay)
    try:
        relay(
            str(args.host) if args.host else None,
            str(args.gateway),
            args.configure,
            sys.stdin if args.watch_stdin else None,
        )
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"Wave relay: {error}\n")


class Registration:
    """A TCP connection owns the dynamic address and temporary SNAT rules."""

    def __init__(self, gateway, pinned):
        self.lan = IPv4Network(f"{gateway}/24", strict=False)
        self.pinned = pinned
        self.host = pinned
        self.link = None
        self.resources = ExitStack()

    def close(self):
        self.resources.close()
        self.link = None
        self.host = self.pinned

    def accept(self, listener):
        conn, (host, _) = listener.accept()
        with ExitStack() as resources:
            resources.enter_context(conn)
            if IPv4Address(host) not in self.lan:
                return
            try:
                if self.link or (self.pinned and host != self.pinned):
                    conn.sendall(b"B")
                    return
                conn.settimeout(1)
                with conn.makefile("rb") as stream:
                    if stream.read(len(network.REGISTER)) != network.REGISTER:
                        return
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 5)
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 2)
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
                if not self.pinned:
                    network.configure_forwarding(host, resources)
                conn.sendall(b"Y")
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                print(f"Registration failed for {host}: {exc}", flush=True)
                return
            self.resources = resources.pop_all()
            self.host, self.link = host, conn
            print(f"Registered Wave host {host}", flush=True)


def relay(host, gateway, configure, supervisor=None):
    with ExitStack() as sockets:
        inputs = {}
        outputs = {}
        announced = set()
        for hand, broadcast, ports in network.WAVE_STREAMS:
            for port in ports:
                incoming = sockets.enter_context(
                    socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                )
                incoming.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                incoming.bind((broadcast, port))
                inputs[incoming] = (hand, port)

        listener = sockets.enter_context(
            socket.create_server((gateway, network.RELAY_PORT))
        )
        lookup = sockets.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        lookup.bind(("127.0.0.1", network.RELAY_PORT))
        registration = Registration(gateway, host)
        sockets.callback(registration.close)
        if host and configure:
            network.configure_forwarding(host, sockets)
        print(
            f"Thor relay on {gateway}. Host: {host or 'waiting for registration'}.",
            flush=True,
        )
        while True:
            readers = [*inputs, listener, lookup]
            if registration.link:
                readers.append(registration.link)
            if supervisor is not None:
                readers.append(supervisor)
            ready = select.select(readers, [], [])[0]
            if supervisor in ready:
                return  # The supervisor only closes this pipe. Unwind forwarding rules.
            if registration.link in ready:
                print(f"Wave host {registration.host} disconnected", flush=True)
                registration.close()
                announced.clear()
            if listener in ready:
                registration.accept(listener)
            if lookup in ready:
                data, peer = lookup.recvfrom(128)
                if data == network.LOOKUP:
                    lookup.sendto((registration.host or "waiting").encode(), peer)
            for incoming in inputs.keys() & ready:
                data, sender = incoming.recvfrom(65535)
                hand, port = inputs[incoming]
                if not registration.host or sender[0] != hand:
                    continue
                if sender not in outputs:
                    outgoing = sockets.enter_context(
                        socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    )
                    outgoing.setsockopt(
                        socket.IPPROTO_IP, getattr(socket, "IP_TRANSPARENT", 19), 1
                    )
                    outgoing.bind(sender)
                    outputs[sender] = outgoing
                outputs[sender].sendto(data, (registration.host, port))
                if (hand, port) not in announced:
                    print(f"Relaying {hand} on UDP {port}", flush=True)
                    announced.add((hand, port))


if __name__ == "__main__":
    main()
