"""Linux process-exit supervisor. Never arms, sends targets, or restarts control.

Run in a process independent of the controller. A pidfd identifies the original
controller even if its PID is later reused. Native SDK ownership is acquired
only after confirmed controller exit. Host or Ethernet loss remains uncovered.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import select
import time
from pathlib import Path

from dexim.sharpa.interface.backend import NativeBackend, check_error


def _pidfd_open(pid):
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid)
    # Some Python 3.10 builds omit the wrapper despite host libc/kernel support.
    function = ctypes.CDLL(None, use_errno=True).pidfd_open
    function.argtypes = [ctypes.c_int, ctypes.c_uint]
    function.restype = ctypes.c_int
    descriptor = function(pid, 0)
    if descriptor < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return descriptor


def supervise_exit(pid, recover, *, ready=None, wait_timeout_s=None):
    """Wait for this process's exit, then invoke recovery exactly once."""
    if pid <= 0 or pid == os.getpid():
        raise ValueError("controller PID must identify another process")
    try:
        descriptor = _pidfd_open(pid)
    except ProcessLookupError:
        # Already dead: recover immediately rather than silently skipping disable.
        if ready is not None:
            ready()
        return recover()
    try:
        if ready is not None:
            ready()
        readable, _, _ = select.select([descriptor], [], [], wait_timeout_s)
        if not readable:
            raise TimeoutError("controller has not exited; SDK ownership unchanged")
        return recover()
    finally:
        os.close(descriptor)


def recover_disabled(backend_factory, serial, side, *, timeout_s=5.0):
    """Acquire the departed controller's device, disable, verify, disconnect."""
    started = time.monotonic()
    backend = backend_factory()
    report = {"serial": serial, "side": side, "restart_attempted": False}
    try:
        backend.connect(serial, side, time.monotonic() + timeout_s)
        backend.disarm()
        deadline = time.monotonic() + 1.0
        while True:
            error, enabled = backend.hand.get_enable_state()
            check_error(error)
            if not enabled:
                report["disabled_readback"] = True
                report["recovery_to_disable_readback_s"] = time.monotonic() - started
                return report
            if time.monotonic() >= deadline:
                raise TimeoutError("crash recovery disable not acknowledged")
            time.sleep(0.02)
    finally:
        backend.disconnect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--side", choices=("left", "right"), required=True)
    parser.add_argument("--firmware", required=True)
    parser.add_argument("--sdk-root", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ready-file", type=Path)
    args = parser.parse_args()
    report = {"controller_pid": args.pid, "qualified": False}
    try:
        report.update(
            supervise_exit(
                args.pid,
                lambda: recover_disabled(
                    lambda: NativeBackend(
                        args.sdk_root,
                        {
                            "firmware": args.firmware,
                            "stop_sequence": ["disable"],
                        },
                    ),
                    args.serial,
                    args.side,
                ),
                ready=(lambda: args.ready_file.write_text("ready\n"))
                if args.ready_file
                else None,
            )
        )
    except Exception as exc:
        report["error"] = str(exc)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    return int(not report.get("disabled_readback"))


if __name__ == "__main__":
    raise SystemExit(main())
