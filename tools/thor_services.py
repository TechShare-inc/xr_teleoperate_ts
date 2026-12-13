"""Manage persistent Thor services independently of XR and replay."""

import fcntl
import hashlib
import os
import select
import signal
import socket
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from integrations.sharpa.src.dexim.sharpa import network

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / ".local/teleop"
LAUNCHER = ROOT / "ts_teleop"


def camera_online(host="127.0.0.1"):
    try:
        with socket.create_connection((host, 60000), timeout=0.5):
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


def report(message):
    print(message, flush=True)


def failure(name, log, reason):
    with log.open("rb") as stream:
        stream.seek(max(0, log.stat().st_size - 4096))
        lines = stream.read().decode(errors="replace").splitlines()
        tail = lines[-8:]
        for line in reversed(lines[:-8]):
            if "ERROR:" in line:
                tail.insert(0, line)
                break
    return RuntimeError(f"{name} {reason}. See {log}\n" + "\n".join(tail))


def session_lock():
    """Hold this file open for the entire XR session or lifecycle operation."""
    SITE.mkdir(parents=True, exist_ok=True)
    lock = (SITE / "thor.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise RuntimeError("XR or doctor active. Exit XR with Q or wait for doctor.") from None
    return lock


@contextmanager
def managed_camera(*, prune=True):
    """Pin the process before checking its private session log to avoid PID reuse."""
    state = SITE / "camera.pid"
    if not state.exists():
        yield None
        return
    pid, _, directory = state.read_text().strip().partition(" ")
    if not pid.isdecimal() or not directory or Path(directory).name != directory:
        raise RuntimeError(f"Invalid camera state in {state}. Check the camera process.")
    log = SITE / "runs" / directory / "camera.log"
    with ExitStack() as stack:
        try:
            fd = os.pidfd_open(int(pid))
            stack.callback(os.close, fd)
            owned = Path(f"/proc/{pid}/fd/1").samefile(log)
        except (ProcessLookupError, FileNotFoundError, PermissionError):
            owned = False
        if not owned and prune:
            state.unlink(missing_ok=True)
        yield (fd, log, pid) if owned else None


def stop_camera(*, skip_external=False):
    with managed_camera() as camera:
        if camera is None:
            if camera_online():
                if skip_external:
                    report("[OK] Leaving external camera running.")
                    return
                raise RuntimeError("Camera service started elsewhere. Stop it in its original terminal.")
            report("[OK] No managed camera running.")
            return 0
        fd, log, _ = camera
        report("[Thor] Stopping cameras.")
        try:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        except ProcessLookupError:
            pass
        if not select.select([fd], [], [], 20)[0]:
            raise failure("camera", log, "did not stop within 20s")
        (SITE / "camera.pid").unlink(missing_ok=True)
        report("[OK] Cameras stopped.")
        return 0


def start_camera():
    with managed_camera() as camera:
        if camera_online():
            report("[OK] Reusing " + ("managed" if camera else "external") + " camera.")
            return
        if camera:
            raise failure("camera", camera[1], "unavailable. Run ./ts_teleop doctor thor --restart camera")

    runs = SITE / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    log = Path(tempfile.mkdtemp(dir=runs, prefix="thor-")) / "camera.log"
    state = SITE / "camera.pid"
    with log.open("wb") as output:
        process = subprocess.Popen(
            [LAUNCHER, "camera"], start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=output, stderr=subprocess.STDOUT,
        )
    try:
        state.write_text(f"{process.pid} {log.parent.name}\n")
        deadline = time.monotonic() + 60
        while process.poll() is None:
            # The configuration socket binds before the cameras finish warming up.
            if b"[Image Server] Running..." in log.read_bytes() and camera_online():
                report(f"[OK] Camera ready (PID {process.pid}). Log in {log}")
                return
            if time.monotonic() >= deadline:
                raise failure("camera", log, "startup timed out")
            time.sleep(0.1)
        raise failure("camera", log, f"exited during startup ({process.returncode})")
    except BaseException:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        state.unlink(missing_ok=True)
        raise


def relay_unit():
    # A different checkout or operator can reuse the listener, never stop it.
    checkout = hashlib.sha256(os.fsencode(SITE)).hexdigest()[:16]
    return f"ts-teleop-relay-{os.getuid()}-{checkout}.service"


def relay_pid():
    result = subprocess.run(
        ["systemctl", "show", relay_unit(), "--property=MainPID", "--value"],
        capture_output=True, text=True, timeout=5,
    )
    if result.returncode == 4:
        return 0  # unit not loaded
    if result.returncode or not result.stdout.strip().isdigit():
        raise RuntimeError(result.stderr.strip() or "Cannot query the Thor relay unit")
    return int(result.stdout)


def stop_relay(*, skip_external=False):
    if not relay_pid():
        if relay_host() is not None:
            if skip_external:
                report("[OK] Leaving external relay running.")
                return
            raise RuntimeError("Relay started elsewhere. Stop it in its original terminal.")
        report("[OK] No managed relay running.")
        return
    # systemctl waits for SIGTERM handling and route cleanup.
    subprocess.run(["sudo", "systemctl", "stop", relay_unit()], check=True)
    report("[OK] Relay stopped.")


def start_relay():
    if relay_host() is not None:
        report("[OK] Reusing running relay.")
        return
    unit = relay_unit()
    if relay_pid():
        raise RuntimeError("Relay unavailable. Run ./ts_teleop doctor thor --restart relay")
    subprocess.run([
        "sudo", "systemd-run", "--collect", "--service-type=exec", "--unit", unit,
        "--setenv=WAVE_H2_IP=" + os.getenv("WAVE_H2_IP", network.GATEWAY),
        LAUNCHER, "relay",
    ], check=True)
    deadline = time.monotonic() + 10
    while (pid := relay_pid()):
        if relay_host() is not None:
            report(f"[OK] Relay listening (PID {pid}). Logs via journalctl -u {unit}")
            return
        if time.monotonic() >= deadline:
            stop_relay()
            break
        time.sleep(0.1)
    raise RuntimeError(f"Relay startup failed. See journalctl -u {unit}")


def status():
    with managed_camera(prune=False) as camera:
        online = camera_online()
        detail = f"PID {camera[2]}, {camera[1]}" if camera else "external" if online else "stopped"
        report(f"[{'OK' if online else 'WAIT'}] Camera ({detail})")
    pid = relay_pid()
    host = relay_host()
    detail = f"PID {pid}, journalctl -u {relay_unit()}" if pid else "external" if host else "stopped"
    report(f"[{'OK' if host else 'WAIT'}] Relay ({detail})")
    if host:
        report(f"Wave host: {host.decode()}")


def require_services(camera_host, needs_relay):
    if not camera_online(camera_host):
        raise RuntimeError(f"Camera unavailable at {camera_host}. Run ./ts_teleop doctor thor on Thor.")
    if needs_relay and relay_host() is None:
        raise RuntimeError("Relay unavailable. Run ./ts_teleop doctor thor on Thor.")
