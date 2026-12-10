#!/usr/bin/env python3
"""Relay the two Wave hands' discovery and joint feedback to the Host PC."""

import argparse
import select
import socket
from contextlib import ExitStack
from ipaddress import IPv4Address


WAVE_STREAMS = (
    ("192.168.123.20", "192.168.123.255", (54321, 50010)),
    ("192.168.124.10", "192.168.124.255", (54321, 50000)),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host", type=IPv4Address, default="192.168.125.103",
        help="Host PC IPv4 address (default: %(default)s)",
    )
    args = parser.parse_args()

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

        print(f"Relaying Wave UDP discovery and joint feedback to {args.host}. Ctrl-C stops.", flush=True)
        try:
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
                    outputs[sender].sendto(data, (str(args.host), port))
                    if (hand, port) not in announced:
                        print(f"Relaying {hand} on UDP {port}", flush=True)
                        announced.add((hand, port))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
