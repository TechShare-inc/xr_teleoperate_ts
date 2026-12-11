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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dexim.sharpa.interface.backend import NativeBackend, NativeSdkSession, check_error


def _pidfd_open(pid):
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid)
    libc = ctypes.CDLL(None, use_errno=True)
    function = getattr(libc, "pidfd_open", None)
    if function is None:
        # Older glibc can lack the wrapper even when Linux supports pidfds.
        platform = os.uname()
        if platform.sysname != "Linux" or platform.machine not in ("x86_64", "aarch64"):
            raise RuntimeError("pidfd_open is unavailable on this platform")
        syscall = libc.syscall
        syscall.argtypes = [ctypes.c_long, ctypes.c_int, ctypes.c_uint]
        syscall.restype = ctypes.c_long
        descriptor = syscall(434, pid, 0)  # __NR_pidfd_open on these Linux ABIs
    else:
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


def recover_hands(sdk_root, devices):
    def recover(device, session=None):
        serial, side, firmware = device
        return recover_disabled(
            lambda: NativeBackend(
                sdk_root,
                {"firmware": firmware, "stop_sequence": ["disable"]},
                sdk_session=session,
            ),
            serial,
            side,
        )

    if len(devices) == 1:
        return recover(devices[0])
    results = {}
    with NativeSdkSession(sdk_root, [device[0] for device in devices]) as session:
        with ThreadPoolExecutor(max_workers=len(devices)) as pool:
            pending = {
                device[0]: pool.submit(recover, device, session) for device in devices
            }
            for serial, future in pending.items():
                try:
                    results[serial] = future.result()
                except Exception as exc:
                    results[serial] = {"disabled_readback": False, "error": str(exc)}
    return {
        "hands": results,
        "disabled_readback": all(
            result["disabled_readback"] for result in results.values()
        ),
        "restart_attempted": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--side", choices=("left", "right"), required=True)
    parser.add_argument("--firmware", required=True)
    parser.add_argument("--peer", nargs=3, metavar=("SERIAL", "SIDE", "FIRMWARE"))
    parser.add_argument("--sdk-root", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ready-file", type=Path)
    args = parser.parse_args()
    devices = [(args.serial, args.side, args.firmware)]
    if args.peer:
        if args.peer[0] == args.serial or {args.side, args.peer[1]} != {
            "left",
            "right",
        }:
            parser.error("peer must be a distinct Wave on the opposite side")
        devices.append(tuple(args.peer))
    report = {"controller_pid": args.pid, "qualified": False}
    try:
        report.update(
            supervise_exit(
                args.pid,
                lambda: recover_hands(args.sdk_root, devices),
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
