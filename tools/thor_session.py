"""Temporary relay for physical replay when no persistent relay is available."""

import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from tools.thor_services import LAUNCHER, SITE, failure, relay_host, report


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
