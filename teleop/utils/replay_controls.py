"""Single-threaded terminal controls for physical replay on Thor."""

import os
import select
import signal
import sys
import time
from contextlib import contextmanager


def adjust_speed(speed, key, offline=False):
    if key == "-":
        return min(speed, max(0.1, round(speed - 0.1, 6)))
    faster = round(speed + 0.1, 6)
    return faster if offline else min(1.0, faster)


class ReplayControls:
    def __init__(self):
        self.phase = "standby"
        self.prepare_wave = False
        self.loop = False
        self.frame = 0
        self.quit = False
        self.browse = False
        self.speed = 1.0
        self.stamps = ()
        self._refresh = 0.0
        self.interrupted = False
        self._last_space = -float("inf")
        self._repeat_delay = 0.75

    def status(self):
        if self.phase == "standby":
            action = "connect Wave (no motion)" if self.prepare_wave else "start motion"
            keys = f"[Space] {action}  [+/-] speed  [B] browse"
        elif self.phase == "connecting":
            keys = "[B] browse"
        elif self.phase == "homing":
            keys = "[H] cancel repeat"
        else:
            keys = "[Space] pause/resume  [H] home"
        loop = "ON" if self.loop else "off"
        print(
            f"\n[{self.phase.upper()}] {self.speed:g}x  Frame {self.frame}/{len(self.stamps)}  "
            f"{keys}  [L] loop {loop}  [Q] exit  [?] status",
            flush=True,
        )

    def progress(self, *, complete=False):
        if not self.stamps or not sys.stdout.isatty():
            return
        now = time.monotonic()
        if now < self._refresh and not complete:
            return
        self._refresh = now + 0.2
        # Skip a refresh when the terminal is backed up.
        if not select.select([], [sys.stdout], [], 0)[1]:
            return
        total = self.stamps[-1] - self.stamps[0]
        elapsed = self.stamps[self.frame - 1] - self.stamps[0]
        fraction = elapsed / total if total else float(complete)
        filled = int(fraction * 20)
        print(
            f"\r[{('=' * filled).ljust(20, '.')}] {fraction:4.0%}  "
            f"{elapsed:.1f}/{total:.1f}s  Frame {self.frame}/{len(self.stamps)}  {self.speed:g}x",
            end="",
            flush=True,
        )

    def press(self, key):
        if self.quit or self.browse:
            return
        if key == "b" and self.phase in ("standby", "connecting"):
            self.browse = True
        elif key in ("+", "=", "-") and self.phase == "standby":
            self.speed = adjust_speed(self.speed, key)
            self.status()
        elif key == "l" and self.phase in ("standby", "playing", "paused"):
            self.loop = not self.loop
            self.status()
        elif key == "q":
            self.quit = True
        elif key == "?":
            self.status()
        elif key in ("h", "l") and self.phase == "homing":
            self.loop = False
        elif key == "h" and self.phase in ("playing", "paused"):
            self.loop = False
            self.phase = "homing"
        elif key == " ":
            # Terminals send characters without key-up events.
            now = time.monotonic()
            repeat = now - self._last_space < self._repeat_delay
            self._last_space = now
            self._repeat_delay = 0.15 if repeat else 0.75
            if repeat:
                return
            if self.phase == "standby":
                self.phase = "starting"
                if not self.prepare_wave:
                    print("Starting replay from measured positions.", flush=True)
            elif self.phase in ("playing", "paused"):
                self.phase = "paused" if self.phase == "playing" else "playing"
                self.status()

    def poll(self):
        if self.interrupted:
            raise KeyboardInterrupt
        if select.select([sys.stdin], [], [], 0)[0]:
            data = os.read(sys.stdin.fileno(), 256)
            if not data:
                raise EOFError("Replay terminal disconnected")
            # The terminal Home key can send ESC [ H. Only accept literal keys.
            if b"\x1b" in data:
                data = b""
            for key in data.decode(errors="ignore").lower():
                self.press(key)
        return self.quit or self.browse or self.phase == "homing"

    def wait_for_start(self, arm=None):
        self.phase = "standby"
        self.frame = 0
        self.status()
        while not self.poll():
            if self.phase == "starting":
                return True
            if arm is not None:
                arm.check_replay()
            time.sleep(0.03)
        return False


@contextmanager
def keyboard():
    import termios
    import tty

    controls = ReplayControls()
    fd = sys.stdin.fileno()
    if not sys.stdin.isatty():
        raise RuntimeError(
            "Physical replay needs an interactive terminal for Space, H and Q."
        )
    original = termios.tcgetattr(fd)

    def interrupt(*_):
        controls.interrupted = True

    previous = signal.signal(signal.SIGINT, interrupt)
    try:
        tty.setcbreak(fd)
        yield controls
    finally:
        signal.signal(signal.SIGINT, previous)
        termios.tcsetattr(fd, termios.TCSANOW, original)
