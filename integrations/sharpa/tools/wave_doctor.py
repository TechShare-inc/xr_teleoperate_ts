"""Read-only Host PC checks. Runs even before the Wave environment exists."""

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dexim.sharpa import network


def usb_access(devices=Path("/sys/bus/usb/devices"), dev=Path("/dev")):
    if os.getenv("SHARPA_MANUS_CORE_IP"):
        return "Remote MANUS Core selected, local USB check skipped"
    nodes = []
    for vendor in devices.glob("*/idVendor"):
        if vendor.read_text().strip() != "3325":
            continue
        device = vendor.parent.resolve()
        bus, number = (
            int((device / name).read_text()) for name in ("busnum", "devnum")
        )
        nodes.append(dev / f"bus/usb/{bus:03}/{number:03}")
        nodes.extend(dev / path.name for path in device.glob("*/0003:*/hidraw/hidraw*"))
    if not nodes:
        raise ValueError("Connect the MANUS receiver and license key, then check USB.")
    for node in nodes:
        if not os.access(node, os.R_OK | os.W_OK):
            raise ValueError(f"Check MANUS udev rules for {node} and reconnect.")
    return "MANUS USB devices accessible (license status unchecked)"


def relay(gateway):
    try:
        host = network.direct_route(gateway)["prefsrc"]
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"Join the robot LAN to reach {gateway}. {exc}") from exc
    # Closing without a registration message leaves the relay and routes untouched.
    try:
        with socket.create_connection((gateway, network.RELAY_PORT), timeout=2):
            return f"{host} can reach Thor TCP {gateway}:{network.RELAY_PORT}"
    except OSError as exc:
        raise ValueError(f"Start sudo ./ts_teleop relay on Thor. {exc}") from exc


def configuration(cli, left, right):
    if not shutil.which(cli):
        raise ValueError(f"Cannot find {cli}. Run ./ts_teleop setup or check host.env.")
    result = subprocess.run(
        [cli, "config", "validate", left, right],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        message = (result.stderr or result.stdout).strip()
        hint = (
            "./ts_teleop calibrate"
            if "neutral_alignment" in message
            else "./ts_teleop setup"
        )
        raise ValueError(f"{message}\nTry {hint} or check .local/teleop/host.env.")
    return result.stdout.strip() or "Both hand configurations passed"


def main(gateway, cli, left, right):
    failed = False

    def check(label, function, *args):
        nonlocal failed
        try:
            message = function(*args)
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            failed = True
            print(f"[FAIL] {label} — {exc}")
        else:
            print(f"[OK] {label} — {message}")

    missing = [tool for tool in ("ip", "nmcli") if not shutil.which(tool)]
    if not shutil.which(cli):
        if not (
            Path(__file__).resolve().parents[1] / "wheels"
        ).exists() and not shutil.which("git"):
            missing.append("git")
        missing.extend(
            tool
            for tool in ("curl", "dpkg-deb", "tar", "sha256sum")
            if not shutil.which(tool)
        )
        if not (shutil.which("uv") or shutil.which("python3.10")):
            missing.append("uv or Python 3.10 with venv")
    if missing:
        failed = True
        print(f"[FAIL] Install missing tools — {', '.join(missing)}")
    else:
        print("[OK] Host tools available")
    check("Wave configuration", configuration, cli, left, right)
    check("MANUS", usb_access)
    check("Thor relay", relay, gateway)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
