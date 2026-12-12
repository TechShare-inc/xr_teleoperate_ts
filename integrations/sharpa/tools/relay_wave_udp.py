#!/usr/bin/env python3
"""Relay the two Wave hands' discovery and joint feedback to the Host PC."""

import argparse
import select
import signal
import socket
import subprocess
from contextlib import ExitStack
from ipaddress import IPv4Address

from wave_network import WAVE_STREAMS, configure_forwarding


def stop_relay(_signum, _frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host", type=IPv4Address, default="192.168.125.103",
        help="Host PC IPv4 address (default: %(default)s)",
    )
    parser.add_argument(
        "--configure", action="store_true",
        help="configure temporary forwarding and SNAT for this Host PC until the relay stops",
    )
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, stop_relay)
    try:
        relay(str(args.host), configure=args.configure)
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"Wave relay: {error}\n")


def relay(host, *, configure):
    with ExitStack() as sockets:
        inputs = {}
        outputs = {}
        announced = set()
        for hand, broadcast, ports in WAVE_STREAMS:
            for port in ports:
                incoming = sockets.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                incoming.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                incoming.bind((broadcast, port))
                inputs[incoming] = (hand, port)

        if configure:
            configure_forwarding(host, sockets)
        print(f"Relaying Wave UDP discovery and joint feedback to {host}. Ctrl-C stops.", flush=True)
        while True:
            for incoming in select.select(list(inputs), [], [])[0]:
                data, sender = incoming.recvfrom(65535)
                hand, port = inputs[incoming]
                if sender[0] != hand:
                    continue
                if sender not in outputs:
                    outgoing = sockets.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                    outgoing.setsockopt(
                        socket.IPPROTO_IP, getattr(socket, "IP_TRANSPARENT", 19), 1
                    )
                    outgoing.bind(sender)
                    outputs[sender] = outgoing
                outputs[sender].sendto(data, (host, port))
                if (hand, port) not in announced:
                    print(f"Relaying {hand} on UDP {port}", flush=True)
                    announced.add((hand, port))


if __name__ == "__main__":
    main()
