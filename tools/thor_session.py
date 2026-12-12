"""Run the Thor services behind one foreground XR terminal."""

import argparse
import os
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
def service(name, logs, command):
    log = logs / f"{name}.log"
    # Keep sudo in this terminal's session for its cached credentials, but
    # isolate both services from foreground Ctrl+C until XR has shut down.
    with log.open("wb") as output:
        process = subprocess.Popen(
            command,
            process_group=0,
            stdout=output,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE if name == "relay" else subprocess.DEVNULL,
        )
    try:
        yield process
    finally:
        stopping = process.poll() is None
        if process.stdin:
            process.stdin.close()
        elif stopping:
            process.terminate()
        try:
            process.wait(timeout=20 if name == "camera" else 10)
        except subprocess.TimeoutExpired:
            if name == "camera":
                process.kill()
                process.wait()
            raise failure(name, log, "did not stop cleanly") from None
        if stopping and process.returncode not in (0, -signal.SIGTERM):
            raise failure(name, log, f"shutdown failed ({process.returncode})")
        if stopping:
            report(f"[OK] {name} stopped")


def check_services(services, logs):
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
        services = {}
        if relay_required:
            services["relay"] = stack.enter_context(
                service("relay", logs, ["sudo", "-n", LAUNCHER, "relay", "--watch-stdin"])
            )
        services["camera"] = stack.enter_context(service("camera", logs, [LAUNCHER, "camera"]))
        deadline = time.monotonic() + 60
        pending = set(services)
        while pending:
            if interrupted:
                return 128 + interrupted
            check_services(services, logs)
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

        check_services(services, logs)
        if interrupted:
            return 128 + interrupted
        report("[XR] Starting interactive XR. Press Q for normal shutdown.")
        # XR inherits the foreground terminal and receives keyboard signals directly.
        terminal = termios.tcgetattr(sys.stdin)
        xr = subprocess.Popen([LAUNCHER, "xr", *args])
        try:
            while xr.poll() is None:
                check_services(services, logs)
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
        check_services(services, logs)
        if interrupted:
            return 128 + interrupted
        return xr.returncode if xr.returncode >= 0 else 128 - xr.returncode


def main(args):
    if "-h" in args or "--help" in args:
        report(
            "Usage: ./ts_teleop thor [XR OPTIONS]\nRun cameras and XR. Direct --ee sharpa skips the relay. Q ends the session."
        )
        report("Example: ./ts_teleop thor --record --task-name demo")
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
    if camera_online() or (relay_required and relay_host() is not None):
        raise RuntimeError(
            "Camera or relay already running. Stop it first or use ./ts_teleop xr."
        )
    if relay_required and subprocess.call(["sudo", "-v"]):
        raise RuntimeError("Could not authorize the Thor relay.")
    runs = SITE / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    logs = Path(tempfile.mkdtemp(dir=runs, prefix=time.strftime("thor-%Y%m%d-%H%M%S-")))
    services = "cameras and relay" if relay_required else "cameras"
    report(f"[Thor] Starting {services}. Logs in {logs}")
    return run(args, logs, relay_required=relay_required)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError) as error:
        sys.exit(f"[FAIL] {error}")
