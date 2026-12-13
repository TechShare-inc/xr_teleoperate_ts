"""Offline commands for saved XR recordings."""

import argparse
import json
import os
import shlex
import stat
import tempfile
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

DEFAULT_DATA = Path(__file__).resolve().parents[1] / "teleop/utils/data"


def snapshot(task):
    """Track additions, replacements and updates during archiving."""
    entries = {}

    def visit(path):
        info = path.lstat()
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError(f"Unsupported file or symbolic link: {path}")
        entries[path] = (info.st_ino, info.st_size, info.st_ctime_ns)
        if stat.S_ISDIR(info.st_mode):
            for child in sorted(path.iterdir()):
                visit(child)

    visit(task)
    return entries


def validate_episode(episode, entries):
    metadata = episode / "data.json"
    if metadata not in entries:
        raise ValueError(f"Missing {metadata}")
    try:
        with metadata.open(encoding="utf-8") as stream:
            record = json.load(stream)
    except ValueError as exc:
        raise ValueError(f"Unfinished or invalid recording: {metadata}") from exc
    if not isinstance(record, dict) or record.get("incomplete_reason"):
        raise ValueError(f"Incomplete episode: {episode}")
    frames = record.get("data")
    if not isinstance(frames, list) or not frames:
        raise ValueError(f"Empty or invalid episode: {episode}")
    for frame in frames:
        if not isinstance(frame, dict):
            raise TypeError(f"Invalid frame in {metadata}")
        for key in ("colors", "depths", "audios"):
            media = frame.get(key, {})
            if media is None:
                continue
            if not isinstance(media, dict):
                raise TypeError(f"Invalid {key} in {metadata}")
            for name in media.values():
                if not isinstance(name, str) or Path(name).is_absolute():
                    raise ValueError(f"Invalid media path in {metadata}")
                path = episode / name
                if path not in entries or not path.is_file() or not entries[path][1]:
                    raise ValueError(f"Missing or empty media: {path}")


def archive_task(args):
    start = time.monotonic()
    if (
        args.task in ("", ".", "..")
        or Path(args.task).name != args.task
        or "\\" in args.task
    ):
        raise ValueError("Specify a single task name under --data-dir")
    task = args.data_dir.resolve() / args.task
    if task.is_symlink() or not task.is_dir():
        raise ValueError(f"Expected a task directory: {task}")
    output = args.output or task.parent / f"{task.name}.zip"
    output = output.parent.resolve() / output.name
    if task in output.parents or output == task or output.suffix.lower() != ".zip":
        raise ValueError("Choose a .zip output outside the task")
    if output.is_symlink() or (output.exists() and not output.is_file()):
        raise ValueError(f"Invalid output: {output}")
    if output.exists() and not args.force:
        raise ValueError(f"{output} exists. Use --force to replace it.")

    entries = snapshot(task)
    episodes = [
        p
        for p in entries
        if p.parent == task and p.name.startswith("episode_") and p.is_dir()
    ]
    if not episodes:
        raise ValueError(f"No episodes in {task}")
    for episode in episodes:
        validate_episode(episode, entries)

    # Publish only a closed archive. A hard link prevents racing another exporter.
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".record-") as staging:
        temp = Path(staging) / "task.zip"
        with ZipFile(temp, "w", allowZip64=True) as archive:
            for index, path in enumerate(entries, 1):
                method = (
                    ZIP_STORED
                    if path.suffix.lower() in (".jpg", ".jpeg")
                    else ZIP_DEFLATED
                )
                archive.write(path, path.relative_to(task.parent), compress_type=method)
                if index % 500 == 0 or index == len(entries):
                    print(f"Archived {index}/{len(entries)} entries", flush=True)
        if snapshot(task) != entries:
            raise ValueError(f"Task changed during archiving: {task}")
        size = temp.stat().st_size
        if args.force:
            temp.replace(output)
        else:
            os.link(temp, output)
    print(f"Saved {output} ({size:,} bytes, {time.monotonic() - start:.1f}s)")
    print("To transfer the ZIP, replace user@host and /path/ with your destination.")
    print(shlex.join(["scp", str(output), "user@host:/path/"]))


def main():
    parser = argparse.ArgumentParser(prog="./ts_teleop record")
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("zip", help="Archive all episodes of one task")
    command.add_argument("task", help="Task directory name")
    command.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA,
        help="Recordings root (default: %(default)s)",
    )
    command.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Destination ZIP (default: TASK.zip beside task)",
    )
    command.add_argument("--force", action="store_true", help="Replace an existing ZIP")
    args = parser.parse_args()
    try:
        archive_task(args)
    except (OSError, TypeError, ValueError) as exc:
        parser.exit(1, f"record zip: {exc}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Archiving interrupted.\n")


if __name__ == "__main__":
    main()
