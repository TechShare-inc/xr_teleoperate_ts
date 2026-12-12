"""Run the Thor services behind one foreground XR terminal."""

import argparse
import fcntl
import os
import select
import signal
import subprocess
import sys
import tempfile
import termios
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from tools.doctor_thor import ROOT, SITE, camera_online, relay_host

LAUNCHER = ROOT / "ts_teleop"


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


@contextmanager
def session_lock():
    SITE.mkdir(parents=True, exist_ok=True)
    with (SITE / "thor.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Thor session active. Exit XR with Q first.") from None
        yield


@contextmanager
def managed_camera():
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
        if not owned:
            state.unlink(missing_ok=True)
        yield (fd, log) if owned else None


def stop_camera():
    with session_lock(), managed_camera() as camera:
        if camera is None:
            if camera_online():
                raise RuntimeError("Camera service started elsewhere. Stop it in its original terminal.")
            report("[OK] No managed camera running.")
            return 0
        fd, log = camera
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


@contextmanager
def relay_service(logs):
    log = logs / "relay.log"
    command = ["sudo", "-n", LAUNCHER, "relay", "--watch-stdin"]
    # Keep the sudo terminal ticket but isolate the relay from Ctrl+C during hand shutdown.
    group = {}
    if sys.version_info >= (3, 11):
        group["process_group"] = 0
    else:
        # Replay runs in Thor's Python 3.10 environment, before Popen gained process_group.
        command = ["/usr/bin/python3", "-c",
                   "import os,sys; os.setpgrp(); os.execvp(sys.argv[1], sys.argv[1:])", *command]
    with log.open("wb") as output:
        process = subprocess.Popen(
            command, stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.PIPE, **group,
        )
    try:
        yield process
    finally:
        stopping = process.poll() is None
        process.stdin.close()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            raise failure("relay", log, "did not stop cleanly") from None
        if stopping and process.returncode not in (0, -signal.SIGTERM):
            raise failure("relay", log, f"shutdown failed ({process.returncode})")
        if stopping:
            report("[OK] relay stopped")


@contextmanager
def replay_relay():
    """Keep one relay across episode changes. Never stop an operator's relay."""
    if relay_host() is not None:
        report("[OK] Reusing Thor relay.")
        yield
        return
    if not sys.stdin.isatty():
        raise RuntimeError("Physical replay needs an interactive terminal.")
    report("[Thor] Starting the Wave relay for replay.")
    if subprocess.call(["sudo", "-v"]):
        raise RuntimeError("Could not authorize the Thor relay.")
    runs = SITE / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    logs = Path(tempfile.mkdtemp(dir=runs, prefix="replay-"))
    with relay_service(logs) as process:
        deadline = time.monotonic() + 10
        while relay_host() is None:
            if process.poll() is not None:
                raise failure("relay", logs / "relay.log", "exited during startup")
            if time.monotonic() >= deadline:
                raise failure("relay", logs / "relay.log", "startup timed out")
            time.sleep(0.1)
        report(f"[OK] Relay listening. Log in {logs / 'relay.log'}")
        yield


@contextmanager
def new_camera(logs, pending):
    log = logs / "camera.log"
    with log.open("wb") as output:
        process = subprocess.Popen(
            [LAUNCHER, "camera"], start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=output, stderr=subprocess.STDOUT,
        )
    state = SITE / "camera.pid"
    try:
        state.write_text(f"{process.pid} {logs.name}\n")
        yield process
    finally:
        if process.poll() is not None:
            state.unlink(missing_ok=True)
        elif "camera" in pending:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise failure("camera", log, "did not stop cleanly") from None
            state.unlink(missing_ok=True)
        else:
            report("[Thor] Cameras still streaming. Stop with ./ts_teleop camera stop")


def check_services(services, logs, reused):
    if reused and select.select([reused[0]], [], [], 0)[0]:
        raise failure("camera", reused[1], "exited unexpectedly")
    if "camera" not in services and not reused and not camera_online():
        raise RuntimeError("External camera service disconnected.")
    for name, process in services.items():
        code = process.poll()
        if code is not None:
            raise failure(name, logs / f"{name}.log", f"exited unexpectedly ({code})")


def run(args, logs, *, relay_required=True):
    interrupted = None

    def interrupt(signum, frame):
        nonlocal interrupted
        interrupted = signum

    with ExitStack() as stack:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous = signal.signal(sig, interrupt)
            stack.callback(signal.signal, sig, previous)
        stack.enter_context(session_lock())
        services = {}
        pending = set()
        reused = stack.enter_context(managed_camera())
        if reused:
            if not camera_online():
                raise failure("camera", reused[1], "unavailable. Run ./ts_teleop camera stop")
            report(f"[OK] Reusing cameras. Log in {reused[1]}")
            stack.callback(report, "[Thor] Stop managed cameras with ./ts_teleop camera stop")
        elif camera_online():
            report("[OK] Reusing external camera service. Its operator controls shutdown.")
        else:
            report("[Thor] Starting cameras.")
            pending.add("camera")
            services["camera"] = stack.enter_context(new_camera(logs, pending))
        if relay_required:
            pending.add("relay")
            services["relay"] = stack.enter_context(relay_service(logs))
        deadline = time.monotonic() + 60
        while pending:
            if interrupted:
                return 128 + interrupted
            check_services(services, logs, reused)
            if "relay" in pending and relay_host() is not None:
                pending.remove("relay")
                report("[OK] Relay listening. Run ./ts_teleop wave on the Host PC.")
            # TeleImager binds its configuration socket before camera warmup.
            if (
                "camera" in pending
                and b"[Image Server] Running..." in (logs / "camera.log").read_bytes()
                and camera_online()
            ):
                pending.remove("camera")
                report("[OK] Cameras ready")
            if time.monotonic() >= deadline and pending:
                name = min(pending)
                raise failure(name, logs / f"{name}.log", "startup timed out")
            time.sleep(0.1)

        check_services(services, logs, reused)
        if interrupted:
            return 128 + interrupted
        report("[XR] Starting interactive XR. Press Q for normal shutdown.")
        # XR inherits the foreground terminal and receives keyboard signals directly.
        terminal = termios.tcgetattr(sys.stdin)
        xr = subprocess.Popen([LAUNCHER, "xr", *args])
        try:
            while xr.poll() is None:
                check_services(services, logs, reused)
                if interrupted:
                    break
                time.sleep(0.2)
        finally:
            if xr.poll() is None:
                if interrupted != signal.SIGINT:
                    xr.send_signal(signal.SIGINT)
                report("[WAIT] Waiting for XR shutdown")
                xr.wait()
            termios.tcsetattr(sys.stdin, termios.TCSANOW, terminal)
        check_services(services, logs, reused)
        if interrupted:
            return 128 + interrupted
        return xr.returncode if xr.returncode >= 0 else 128 - xr.returncode


def main(args):
    if args == ["--stop-camera"]:
        if os.geteuid() == 0:
            raise RuntimeError("Run ./ts_teleop camera stop as the Thor operator without sudo.")
        return stop_camera()
    if "-h" in args or "--help" in args:
        report(
            "Usage: ./ts_teleop thor [XR OPTIONS]\nRun cameras and XR. Direct --ee sharpa skips the relay. Q closes XR and leaves cameras streaming. Use ./ts_teleop camera stop when finished."
        )
        report("Tabletop example: ./ts_teleop thor --tabletop --head-pitch-deg 15 --record --task-name demo")
        report("For all forwarded options run ./ts_teleop xr --help.")
        return 0
    if not sys.stdin.isatty():
        raise RuntimeError("Run ./ts_teleop thor from an interactive terminal.")
    if os.geteuid() == 0:
        raise RuntimeError(
            "Run ./ts_teleop thor without sudo. Only the relay needs it."
        )
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--ee", default="sharpa_wave")
    parser.add_argument("--wave-config")
    options, _ = parser.parse_known_args(args)
    relay_required = options.ee == "sharpa_wave" and options.wave_config is None
    if relay_required and relay_host() is not None:
        raise RuntimeError(
            "Relay already running. Stop it first or use ./ts_teleop xr."
        )
    if relay_required and subprocess.call(["sudo", "-v"]):
        raise RuntimeError("Could not authorize the Thor relay.")
    runs = SITE / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    logs = Path(tempfile.mkdtemp(dir=runs, prefix=time.strftime("thor-%Y%m%d-%H%M%S-")))
    report(f"[Thor] Session logs in {logs}")
    return run(args, logs, relay_required=relay_required)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError) as error:
        sys.exit(f"[FAIL] {error}")
