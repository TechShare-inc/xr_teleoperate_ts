"""Manually restart Jetson Argus and verify capture without starting XR."""

import subprocess
import sys
import time
from pathlib import Path

from tools.doctor_thor import ROOT, camera_online, platform_check


def check_idle():
    if camera_online():
        raise RuntimeError("Camera service on port 60000 is running. Stop it before recovery.")

    # Argus itself normally owns /dev/video0. Its clients use a Unix socket.
    sockets = subprocess.check_output(["ss", "-Hx", "state", "established"], text=True)
    # A daemon endpoint can remain ESTAB with peer "* 0" after its client exits.
    if any("argus_socket" in line and line.split()[-2:] != ["*", "0"]
           for line in sockets.splitlines()):
        raise RuntimeError("An Argus client is connected. Close camera applications before recovery.")

    devices = sorted(Path("/dev").glob("video[0-9]*"))
    if not devices:
        raise RuntimeError("No video devices. Run ./ts_teleop doctor thor first.")
    daemon = subprocess.check_output(
        ["systemctl", "show", "--property=MainPID", "--value", "nvargus-daemon"], text=True
    ).strip()
    users = subprocess.run(
        ["sudo", "-n", "fuser", *devices], capture_output=True, text=True
    )
    # fuser returns 1 with no output if none of the devices are open.
    if users.returncode and (users.returncode != 1 or users.stderr.strip() or users.stdout.strip()):
        raise RuntimeError(f"Cannot check camera users: {users.stderr.strip()}")
    busy = sorted(set(users.stdout.split()) - {daemon})
    if busy:
        raise RuntimeError(f"Camera devices in use by PID(s) {', '.join(busy)}. Stop capture first.")


def recover():
    platform_check()
    if camera_online():
        raise RuntimeError("Stop the running camera service before recovery.")
    print("[Thor] Checking camera users before restarting nvargus-daemon.", flush=True)
    subprocess.run(["sudo", "-v"], check=True)
    check_idle()
    since = f"@{int(time.time())}"
    subprocess.run(["sudo", "-n", "systemctl", "restart", "nvargus-daemon"], check=True, timeout=45)
    time.sleep(3)
    subprocess.run(["systemctl", "is-active", "--quiet", "nvargus-daemon"], check=True)
    print("[Thor] Verifying capture from all configured cameras.", flush=True)
    result = subprocess.run(
        ["timeout", "--kill-after=20s", "60s", ROOT / "ts_teleop", "camera", "--check"]
    )
    if result.returncode:
        print("[Thor] Recent Argus messages since restart", flush=True)
        subprocess.run(["sudo", "-n", "journalctl", "-b", "-u", "nvargus-daemon",
                        "--since", since, "-n", "30", "--no-pager"])
        print("[Thor] Camera driver errors since restart", flush=True)
        subprocess.run(["sudo", "-n", "journalctl", "-k", "-b", "--since", since,
                        "--grep=Error turning on streaming|uncorr_err|WARNING:.*call_s_stream",
                        "-n", "15", "--no-pager"])
        raise RuntimeError(f"Argus restarted but capture failed (exit {result.returncode}).")
    print("[OK] Camera recovery complete. Capture test stopped. XR was not started.")


if __name__ == "__main__":
    try:
        recover()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"[FAIL] Camera recovery: {exc}")
