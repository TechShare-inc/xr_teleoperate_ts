"""Thor software checks and read-only status for the H2-Plus demo."""

import argparse
import ipaddress
import json
import os
import platform
import shutil
import socket
import ssl
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / ".local/teleop"
sys.path.insert(0, str(ROOT))
from integrations.sharpa.src.dexim.sharpa import network

XR_CHECK = """
import teleop.teleop_hand_and_arm, teleop.wave_replay, rerun, msgpack, zmq
import pinocchio as pin
from pinocchio import casadi
from unitree_sdk2py.utils.crc import CRC
CRC()
casadi.Model(pin.buildModelFromUrdf("assets/h2/H2.urdf"))
"""
CAMERA_CHECK = """
import gi, json, yaml
gi.require_version("Gst", "1.0")
from gi.repository import Gst
from teleimager.image_server import CONFIG_PATH
with open(CONFIG_PATH) as stream:
    config = yaml.safe_load(stream)
print(json.dumps([config[side + "_wrist_camera"]["video_id"] for side in ("left", "right")]))
"""


def run(*args, env=None):
    result = subprocess.run(
        args, cwd=ROOT, capture_output=True, text=True, env=env, timeout=40, check=False
    )
    if result.returncode:
        error = (result.stderr or result.stdout).strip().splitlines()
        raise ValueError(
            error[-1] if error else f"{args[0]} exited {result.returncode}"
        )
    return result.stdout.strip()


def certificates(provision):
    directory = Path.home() / ".config/xr_teleoperate"
    cert = Path(os.getenv("XR_TELEOP_CERT", directory / "cert.pem"))
    key = Path(os.getenv("XR_TELEOP_KEY", directory / "key.pem"))
    custom = "XR_TELEOP_CERT" in os.environ or "XR_TELEOP_KEY" in os.environ
    if custom and not (os.getenv("XR_TELEOP_CERT") and os.getenv("XR_TELEOP_KEY")):
        raise ValueError("Set both XR_TELEOP_CERT and XR_TELEOP_KEY in thor.env")
    if provision and not custom and not cert.exists() and not key.exists():
        address = ipaddress.IPv4Address(os.getenv("TS_THOR_IP", "192.168.123.164"))
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        run(
            "openssl",
            "req",
            "-x509",
            "-nodes",
            "-newkey",
            "rsa:2048",
            "-days",
            "365",
            "-subj",
            f"/CN={address}",
            "-addext",
            f"subjectAltName=IP:{address},IP:127.0.0.1,DNS:localhost",
            "-keyout",
            key,
            "-out",
            cert,
        )
    if not cert.is_file() or not key.is_file():
        raise ValueError(f"Missing certificate pair. Check {cert} and {key}")
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key, password="")
    run("openssl", "x509", "-in", cert, "-checkend", "0", "-noout")
    return str(cert)


def xr_check():
    python = os.getenv("WAVE_XR_PYTHON", str(SITE / "xr/bin/python"))
    env = os.environ.copy()
    if python == str(SITE / "xr/bin/python"):
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            filter(None, [str(SITE / "dds/lib"), env.get("LD_LIBRARY_PATH")])
        )
    run(python, "-c", XR_CHECK, env=env)
    return python


def camera_check():
    python = os.getenv("TS_CAMERA_PYTHON", str(SITE / "camera/bin/python"))
    output = run(python, "-c", CAMERA_CHECK)
    return json.loads(output.splitlines()[-1] if output else "")


def platform_check():
    release = Path("/etc/nv_tegra_release")
    if platform.machine() != "aarch64" or not release.is_file():
        raise ValueError("Expected an ARM64 JetPack installation")
    return f"{platform.freedesktop_os_release()['PRETTY_NAME']}, {release.read_text().splitlines()[0]}"


def system_check():
    missing = [
        name
        for name in ("ip", "iptables", "openssl", "gst-inspect-1.0")
        if not shutil.which(name)
    ]
    if missing:
        raise ValueError("Missing " + ", ".join(missing))
    for plugin in ("nvarguscamerasrc", "nvvidconv", "v4l2src"):
        run("gst-inspect-1.0", plugin)
    return "network tools and GStreamer plugins"


def camera_online():
    try:
        with socket.create_connection(("127.0.0.1", 60000), timeout=0.5):
            return True
    except OSError:
        return False


def relay_host():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(0.5)
        try:
            sock.connect(("127.0.0.1", network.RELAY_PORT))
            sock.send(network.LOOKUP)
            return sock.recv(64)
        except OSError:
            return None


def runtime_status(wrists):
    def status(label, ready):
        print(f"[{'OK' if ready else 'WAIT'}] {label}")

    for number in wrists or []:
        path = Path(f"/dev/video{number}")
        status(f"Wrist camera {path}", os.access(path, os.R_OK | os.W_OK))
    addresses = {
        info["local"]: device["ifname"]
        for device in json.loads(run("ip", "-j", "-4", "addr"))
        for info in device.get("addr_info", [])
    }
    for name, address in (
        ("Router", os.getenv("WAVE_H2_IP", network.GATEWAY)),
        ("Right hand LAN", "192.168.123.163"),
        ("Left hand LAN", "192.168.124.163"),
        ("XR image server", os.getenv("TS_THOR_IP", "192.168.123.164")),
    ):
        status(
            f"{name} {address} {addresses.get(address, '')}".rstrip(),
            address in addresses,
        )
    if camera_online():
        status("Camera configuration port", True)
    else:
        status("Camera service — start ./ts_teleop camera", False)
    host = relay_host()
    if host is None:
        status("Relay — start sudo ./ts_teleop relay", False)
        return
    status("Relay", True)
    if host == b"waiting":
        status("Wave host — start ./ts_teleop wave on the Host PC", False)
    else:
        status(f"Registered Wave host {ipaddress.IPv4Address(host.decode())}", True)


def main(provision=False):
    failed = False

    def check(label, fn, *args):
        nonlocal failed
        try:
            result = fn(*args)
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            failed = True
            print(f"[FAIL] {label} — {exc}")
            return None
        if result is not None:
            print(f"[OK] {label} — {result}")
        return result

    check("Thor", platform_check)
    check("System", system_check)
    check("XR, H2 model, Unitree DDS and replay", xr_check)
    wrists = check("Camera environment and wrist IDs", camera_check)
    check("XR certificates", certificates, provision)
    if not provision and shutil.which("ip"):
        check("Runtime checks complete", runtime_status, wrists)
    if failed:
        print("Check .local/teleop/thor.env and rerun ./ts_teleop setup thor.")
    return int(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provision", action="store_true")
    sys.exit(main(parser.parse_args().provision))
