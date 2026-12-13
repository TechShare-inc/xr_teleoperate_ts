"""Terminal folder picker for recordings. No robot or viewer dependencies."""

import curses
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from teleop.utils.replay_controls import adjust_speed

DEFAULT_ROOT = Path(__file__).resolve().parent / "data"
LOAD_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError)


@dataclass(frozen=True)
class Entry:
    path: Path
    modified: float
    count: int | None = None  # None for an episode, otherwise the task's episode count.


def episodes(folder):
    result = []
    for path in folder.iterdir():
        if not path.is_dir() or path.is_symlink():
            continue
        data = path / "data.json"
        if data.is_file() or (
            path.name.startswith("episode_") and path.name[8:].isdigit()
        ):
            result.append(
                Entry(path, (data if data.is_file() else path).stat().st_mtime)
            )
    return result


def entries(folder, root):
    items = episodes(folder)
    if folder == root:
        leaves = {entry.path for entry in items}
        for path in folder.iterdir():
            if (
                path in leaves
                or path.name.startswith(".")
                or path.is_symlink()
                or not path.is_dir()
            ):
                continue
            children = episodes(path)
            if children:
                items.append(
                    Entry(
                        path, max(child.modified for child in children), len(children)
                    )
                )
    return sorted(items, key=lambda item: (item.modified, item.path.name), reverse=True)


def describe(path, load):
    if not (path / "data.json").is_file():
        return "Unfinished", "Missing data.json"
    try:
        _, episode, stamps = load(path)
        info = episode.get("info") or {}
        robot = " / ".join(
            str(info[key]) for key in ("robot", "end_effector") if info.get(key)
        )
        channels = {
            key for frame in episode["data"] for key in frame.get("colors") or {}
        }
        cameras = f"{len(channels)} image streams"
        labels = info.get("camera_channels")
        if isinstance(labels, dict) and channels and channels <= labels.keys():
            cameras = " / ".join(str(labels[key]) for key in sorted(channels))
        elif channels == {"color_0", "color_1", "color_2"}:
            cameras = "Head / Left wrist / Right wrist"
        if episode.get("incomplete_reason"):
            return "Incomplete", str(episode["incomplete_reason"])
        return (
            f"{stamps[-1] - stamps[0]:.1f}s  {len(stamps)} frames",
            f"{robot or 'Unknown robot'}    {cameras}",
        )
    except LOAD_ERRORS as exc:
        return "Invalid", str(exc)


class Browser:
    def __init__(self, root, load):
        self.root = root.expanduser().resolve()
        self.folder = self.root
        self.load = load
        self.selected = {}
        self.cache = {}
        self.message = ""

    def choose(self, args):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise RuntimeError(
                "Browsing needs a terminal. Pass an episode path for direct replay."
            )
        if not self.root.is_dir():
            raise ValueError(
                f"No recording directory at {self.root}. Use --data-dir PATH."
            )
        try:
            return curses.wrapper(self.show, args)
        except curses.error as exc:
            raise RuntimeError(
                f"Cannot open replay browser ({exc}). Check TERM or pass an episode path."
            ) from exc

    def show(self, screen, args):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        mode = (
            "Offline"
            if args.visualize
            else "Arms only"
            if args.arm_only
            else "Arms + Wave"
        )
        while True:
            items = entries(self.folder, self.root)
            index = next(
                (
                    i
                    for i, row in enumerate(items)
                    if row.path == self.selected.get(self.folder)
                ),
                0,
            )
            while True:
                label = mode
                if not args.visualize:
                    label += "  [L] Loop " + ("ON" if args.loop else "off")
                current = self.draw(screen, items, index, label, args.speed)
                if current:
                    self.selected[self.folder] = current.path
                key = screen.getch()
                if key in (-1, curses.KEY_RESIZE):
                    continue
                self.message = ""
                if key in (ord("q"), ord("Q")):
                    return None
                if key in (ord("l"), ord("L")) and not args.visualize:
                    args.loop = not args.loop
                    continue
                if key in (ord("r"), ord("R")):
                    self.cache.clear()
                    break
                if key in (curses.KEY_LEFT, curses.KEY_BACKSPACE, 8, 127):
                    self.folder = self.root
                    break
                if key in (ord("+"), ord("-"), ord("=")):
                    args.speed = adjust_speed(args.speed, chr(key), args.visualize)
                if not current:
                    continue
                if key in (curses.KEY_UP, curses.KEY_DOWN):
                    step = 1 if key == curses.KEY_DOWN else -1
                    index = max(0, min(len(items) - 1, index + step))
                elif key in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT):
                    if current.count is not None:
                        self.folder = current.path
                        break
                    if key != curses.KEY_RIGHT:
                        # ncurses can repaint the last screen before the next wrapper starts.
                        screen.erase()
                        screen.refresh()
                        return current.path

    def draw(self, screen, items, index, mode, speed):
        height, width = screen.getmaxyx()
        screen.erase()

        def line(y, text, style=0):
            if 0 <= y < height and width > 1:
                screen.addnstr(y, 0, " ".join(text.splitlines()), width - 1, style)

        current = items[index] if items else None
        size = max(1, height - 9)
        first = index // size * size
        page = items[first : first + size]
        # Read at most one visible recording between key polls. Cache summaries only.
        missing = [row for row in page if row.count is None and row not in self.cache]
        if missing:
            row = current if current in missing else missing[0]
            self.cache[row] = describe(row.path, self.load)
        line(
            0,
            f"  TechShare   /   Replay      {mode}    {speed:g}x",
            curses.A_BOLD,
        )
        crumb = (
            "Recordings"
            if self.folder == self.root
            else f"Recordings / {self.folder.name}"
        )
        counter = f"{index + 1}/{len(items)}" if items else "0"
        line(2, f"  {crumb}    {counter}")
        name_width = max(12, min(44, width - 45))
        line(
            3,
            f"  {'Folder':<{name_width}}  {'Contents':<22}  Last modified",
            curses.A_DIM,
        )
        if not items:
            line(4, "  No recordings here. Press R to refresh or Q to quit.")
        for i, row in enumerate(page):
            name = row.path.name + ("/" if row.count is not None else "")
            summary = (
                f"{row.count} episode" + ("s" if row.count != 1 else "")
                if row.count is not None
                else self.cache.get(row, ("...", ""))[0]
            )
            date = time.strftime("%b %d %H:%M", time.localtime(row.modified))
            marker = "> " if row == current else "  "
            line(
                4 + i,
                f"{marker}{name:<{name_width}.{name_width}}  {summary:<22}  {date}",
                curses.A_REVERSE if row == current else 0,
            )
        detail = self.cache.get(current, ("", ""))[1]
        line(height - 4, "  " + (self.message or detail), curses.A_BOLD)
        line(
            height - 2,
            "  Up/Down Move   Enter Open   Left Back   +/- Speed   R Refresh   Q Quit",
        )
        screen.timeout(20 if len(missing) > 1 else -1)
        return current
