"""Discover routes and prepare temporary networking for the H2-Plus Wave topology."""

import argparse
import json
import socket
import subprocess
import time
from ipaddress import IPv4Address
from pathlib import Path

WAVE_STREAMS = (
    ("192.168.123.20", "192.168.123.255", (54321, 50010)),
    ("192.168.124.10", "192.168.124.255", (54321, 50000)),
)
CONTROL_PORT = 59999


def route_to(address):
    route, = json.loads(
        subprocess.check_output(["ip", "-j", "-4", "route", "get", str(address)])
    )
    return route


def direct_route(address):
    route = route_to(address)
    if route.get("gateway") or not route.get("prefsrc") or route.get("dev") == "lo":
        raise ValueError(f"{address} must be directly reachable on a local interface")
    return route


def host_network(gateway, *, configure=False):
    upstream = direct_route(gateway)
    device, host = upstream["dev"], upstream["prefsrc"]
    print(f"Host PC {host} on {device}, H2-Plus {gateway}", flush=True)

    def missing_routes():
        missing = []
        for hand, _, _ in WAVE_STREAMS:
            try:
                route = route_to(hand)
            except subprocess.CalledProcessError:
                route = {}
            if (route.get("gateway"), route.get("dev"), route.get("prefsrc")) != (
                gateway, device, host
            ):
                missing.append(hand)
        return missing

    missing = missing_routes()
    if missing and configure:
        command = ["nmcli", "device", "modify", device]
        for hand in missing:
            command.extend(("+ipv4.routes", f"{hand}/32 {gateway}"))
        subprocess.run(command, check=True)
        deadline = time.monotonic() + 2
        missing = missing_routes()
        while missing and time.monotonic() < deadline:
            time.sleep(0.1)
            missing = missing_routes()
    if missing:
        raise ValueError(
            f"Wrong gateway for {', '.join(missing)}. Run wave.sh network {gateway}."
        )

    relay_command = f"sudo ./integrations/sharpa/tools/wave.sh relay {host} --configure"
    if configure:
        print(f"On H2-Plus run: {relay_command}")
        return
    unreachable = []
    for hand, _, _ in WAVE_STREAMS:
        try:
            with socket.create_connection((hand, CONTROL_PORT), timeout=1.5):
                pass
        except OSError as error:
            unreachable.append(f"{hand}:{CONTROL_PORT} ({error})")
    if unreachable:
        raise ValueError(
            f"Wave TCP unreachable: {', '.join(unreachable)}. "
            f"On H2-Plus restart the relay with: {relay_command}"
        )


def configure_forwarding(host, cleanup):
    """Install only this relay's SNAT rules and restore changed forwarding on exit."""
    upstream = direct_route(host)["dev"]
    destinations = [(hand, direct_route(hand)) for hand, _, _ in WAVE_STREAMS]
    if len({upstream, *(route["dev"] for _, route in destinations)}) != 3:
        raise ValueError("Expected a Host PC interface and two separate Wave interfaces")

    for device in (upstream, *(route["dev"] for _, route in destinations)):
        path = Path("/proc/sys/net/ipv4/conf") / device / "forwarding"
        previous = path.read_text()
        if previous.strip() != "1":
            cleanup.callback(path.write_text, previous)
            path.write_text("1\n")
    iptables = ["iptables", "-w", "-t", "nat"]
    for hand, route in destinations:
        rule = [
            "POSTROUTING", "-o", route["dev"], "-s", f"{host}/32",
            "-d", f"{hand}/32", "-j", "SNAT", "--to-source", route["prefsrc"],
        ]
        result = subprocess.run([*iptables, "-C", *rule], capture_output=True, text=True)
        if result.returncode == 0:
            continue
        if result.returncode != 1:
            raise ValueError(result.stderr.strip() or "Could not check the Wave SNAT rule")
        subprocess.run([*iptables, "-A", *rule], check=True)
        cleanup.callback(subprocess.run, [*iptables, "-D", *rule], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gateway", type=IPv4Address)
    parser.add_argument("--configure", action="store_true", help="add temporary Host PC routes")
    args = parser.parse_args()
    try:
        host_network(str(args.gateway), configure=args.configure)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
