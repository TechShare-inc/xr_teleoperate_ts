"""Single-threaded terminal controls for physical replay on Thor."""

import os
import select
import signal
import sys
import time
from contextlib import contextmanager


class ReplayControls:
    def __init__(self):
        self.phase = "standby"
        self.frame = 0
        self.quit = False
        self.interrupted = False
        self._last_space = -float("inf")
        self._repeat_delay = 0.75

    def status(self):
        print(
            f"[{self.phase.upper()}] Frame {self.frame} | "
            "[Space] start/pause/resume  [H] home  [Q] home and exit  [?] status",
            flush=True,
        )

    def press(self, key):
        if key == "q":
            self.quit = True
        elif key == "?":
            self.status()
        elif key == "h" and self.phase in ("playing", "paused"):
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
        return self.quit or self.phase == "homing"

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
