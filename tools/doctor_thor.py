"""Check Thor and start missing camera and relay services."""

import argparse
import fcntl
import ipaddress
import json
import os
import platform
import shutil
import ssl
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / ".local/teleop"
sys.path.insert(0, str(ROOT))
from integrations.sharpa.src.dexim.sharpa import network
from tools import thor_services as services
from tools.thor_services import camera_online, relay_host

XR_CHECK = """
import teleop.teleop_hand_and_arm, teleop.wave_replay, rerun, msgpack, zmq
import pinocchio as pin
from pinocchio import casadi
from unitree_sdk2py.h2.loco.h2_loco_client import LocoClient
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
wrists = []
for side in ("left", "right"):
    camera = config[side + "_wrist_camera"]
    if camera["type"] == "gstreamer" and camera.get("source") == "v4l2":
        if camera.get("enable_zmq") or camera.get("enable_webrtc"):
            wrists.append([side, int(camera["video_id"]), *camera.get("capture_shape", camera["image_shape"])])
print(json.dumps(wrists))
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
    for plugin in ("nvarguscamerasrc", "nvvidconv", "v4l2src", "videoscale"):
        run("gst-inspect-1.0", plugin)
    return "network tools and GStreamer plugins"


def wrist_ready(number):
    return os.access(f"/dev/video{number}", os.R_OK | os.W_OK)


def initialize_cameras(wrists):
    """Share one successful initialization across this operator's worktrees."""
    script = Path.home() / "techshare_ws/camera_init.sh"
    if camera_online():
        return "camera service already running"
    if not script.is_file():
        if not all(map(wrist_ready, wrists)):
            raise ValueError(f"Missing {script} and wrist devices unavailable")
        return "wrist devices accessible without site script"

    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    marker = Path.home() / ".cache/ts_teleop/camera-boot"
    marker.parent.mkdir(parents=True, exist_ok=True)
    with marker.open("a+") as stamp:
        fcntl.flock(stamp, fcntl.LOCK_EX)
        stamp.seek(0)
        if stamp.read().strip() == boot:
            if not all(map(wrist_ready, wrists)):
                raise ValueError("Cameras already initialized this boot. Check missing devices and permissions.")
            return "already initialized this boot"
        print(f"[Thor] Running bash {script}", flush=True)
        result = subprocess.run(["bash", str(script)], cwd=script.parent)
        if result.returncode:
            raise ValueError(f"{script} exited {result.returncode}. Rerun ./ts_teleop doctor thor.")
        deadline = time.monotonic() + 10
        while not all(map(wrist_ready, wrists)):
            if time.monotonic() >= deadline:
                raise ValueError("Wrist devices still unavailable after camera_init.sh. Check devices and permissions.")
            time.sleep(0.2)
        stamp.seek(0)
        stamp.truncate()
        stamp.write(boot)
    return "initialized this boot"


def wrist_format(number, height, width, correct=True):
    """Match the capture buffer to the UYVY stream requested by TeleImager."""
    device = f"/dev/video{number}"
    expected = f"{width}/{height}"

    def matches():
        output = run("v4l2-ctl", "-d", device, "--get-fmt-video")
        fields = {}
        for line in output.splitlines():
            key, _, value = line.partition(":")
            fields[key.strip()] = value.strip()
        if "Width/Height" not in fields or "Pixel Format" not in fields:
            raise ValueError(f"Cannot read capture format on {device}")
        return (fields["Width/Height"] == expected
                and fields["Pixel Format"].startswith("'UYVY'"))

    if not matches():
        if not correct:
            raise ValueError(f"{device} needs {width}x{height} UYVY. Run ./ts_teleop doctor thor.")
        if camera_online():
            raise ValueError("Stop the camera service before correcting the wrist format.")
        run("v4l2-ctl", "-d", device,
            f"--set-fmt-video=width={width},height={height},pixelformat=UYVY")
        if not matches():
            raise ValueError(f"{device} did not accept {width}x{height} UYVY")
    return f"{width}x{height} UYVY"


def runtime_status():
    def status(label, ready):
        print(f"[{'OK' if ready else 'WAIT'}] {label}")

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
        status("Camera service — run ./ts_teleop doctor thor", False)
    host = relay_host()
    if host is None:
        status("Relay — run ./ts_teleop doctor thor", False)
        return
    status("Relay", True)
    if host == b"waiting":
        status("Wave host — start ./ts_teleop wave on the Host PC", False)
    else:
        status(f"Registered Wave host {ipaddress.IPv4Address(host.decode())}", True)


def diagnostics(provision=False, check_only=False):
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

    thor = check("Thor", platform_check)
    check("System", system_check)
    check("XR, H2 model, Unitree DDS and replay", xr_check)
    wrists = check("Camera environment and wrist profiles", camera_check)
    check("XR certificates", certificates, provision)
    if not provision and thor and wrists is not None:
        ids = [number for _, number, _, _ in wrists]
        initialized = check_only or check("Camera initialization", initialize_cameras, ids)
        for side, number, height, width in wrists:
            label = f"{side.capitalize()} wrist /dev/video{number}"
            if not wrist_ready(number):
                print(f"[WAIT] {label}")
                failed = True
            elif initialized:
                check(label, wrist_format, number, height, width, not check_only)
    if check_only and shutil.which("ip"):
        check("Runtime checks complete", runtime_status)
    if failed:
        print("Resolve the failed checks above, then rerun ./ts_teleop doctor thor.")
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="./ts_teleop doctor thor", description=__doc__, allow_abbrev=False)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--provision", action="store_true", help=argparse.SUPPRESS)
    options.add_argument("--check", action="store_true", help="Check without initializing or starting services")
    options.add_argument("--status", action="store_true", help="Show service readiness, PIDs and logs")
    for action in ("stop", "restart"):
        options.add_argument("--" + action, nargs="?", const="all", choices=("camera", "relay", "all"),
                             help=f"{action.capitalize()} managed services (default: all)")
    args = parser.parse_args(argv)
    if args.provision or args.check:
        return diagnostics(args.provision, args.check)
    if args.status:
        services.status()
        return 0
    if os.geteuid() == 0:
        raise RuntimeError("Run ./ts_teleop doctor thor without sudo. Only the relay needs it.")
    target = args.stop or args.restart or "all"
    with services.session_lock():
        if args.stop or args.restart:
            if target != "camera":
                services.stop_relay(skip_external=target == "all")
            if target != "relay":
                services.stop_camera(skip_external=target == "all")
            if args.stop:
                return 0
        if target != "relay":
            if diagnostics():
                return 1
            services.start_camera()
        if target != "camera":
            services.start_relay()
        runtime_status()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"[FAIL] {error}")
