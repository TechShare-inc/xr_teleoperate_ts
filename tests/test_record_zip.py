import json
import shlex
import subprocess
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

import pytest

from tools import record

CLI = Path(__file__).resolve().parents[1] / "ts_teleop"


@pytest.fixture
def task(tmp_path):
    folder = tmp_path / "pick cube"
    for i in range(2):
        episode = folder / f"episode_{i:04d}"
        (episode / "colors").mkdir(parents=True)
        (episode / "audios").mkdir()
        (episode / "colors/head.jpg").write_bytes(b"jpeg")
        frame = {
            "idx": 0,
            "colors": {"head": "colors/head.jpg"},
            "depths": {},
            "audios": None,
        }
        (episode / "data.json").write_text(json.dumps({"data": [frame]}))
    return folder


def run_zip(task, *args):
    return subprocess.run(
        [CLI, "record", "zip", task.name, "--data-dir", ".", *args],
        cwd=task.parent,
        check=False,
        capture_output=True,
        text=True,
    )


def test_export(task):
    (task.parent / "other").mkdir()
    (task / "notes.txt").write_text("demo")
    result = run_zip(task)
    assert result.returncode == 0, result.stderr
    assert "bytes" in result.stdout
    assert shlex.split(result.stdout.splitlines()[-1]) == [
        "scp",
        str(task.parent / "pick cube.zip"),
        "user@host:/path/",
    ]
    with ZipFile(task.parent / "pick cube.zip") as archive:
        assert archive.testzip() is None
        assert (
            archive.getinfo("pick cube/episode_0000/colors/head.jpg").compress_type
            == ZIP_STORED
        )
        archive.extractall(task.parent / "extracted")
    restored = task.parent / "extracted"
    assert list(restored.iterdir()) == [restored / task.name]
    for path in task.rglob("*"):
        copy = restored / path.relative_to(task.parent)
        if path.is_dir():
            assert copy.is_dir()
        else:
            assert copy.read_bytes() == path.read_bytes()


def test_existing_output(task):
    output = task.parent / "custom.zip"
    output.write_bytes(b"original")
    failed = run_zip(task, "-o", output.name)
    assert failed.returncode
    assert "scp" not in failed.stdout
    assert output.read_bytes() == b"original"
    result = run_zip(task, "--output", output, "--force")
    assert result.returncode == 0
    assert shlex.split(result.stdout.splitlines()[-1])[1] == str(output)
    with ZipFile(output) as archive:
        assert archive.testzip() is None


@pytest.mark.parametrize(
    "content",
    [None, '{"data":[', '{"data":[]}', '{"data":[{}],"incomplete_reason":"lost"}'],
)
def test_unsaved_episode(task, content):
    metadata = task / "episode_0001/data.json"
    if content is None:
        metadata.unlink()
    else:
        metadata.write_text(content)
    assert run_zip(task).returncode
    assert not (task.parent / "pick cube.zip").exists()


def test_missing_media_and_symlink(task):
    photo = task / "episode_0000/colors/head.jpg"
    photo.unlink()
    assert run_zip(task).returncode
    photo.symlink_to(task / "episode_0001/colors/head.jpg")
    assert run_zip(task).returncode


def test_invalid_paths(task):
    assert run_zip(task.parent / "missing").returncode
    empty = task.parent / "empty"
    empty.mkdir()
    assert run_zip(empty).returncode
    assert run_zip(task, "-o", task / "self.zip").returncode
    assert run_zip(task, "--force", "-o", task / "episode_0000/data.json").returncode
    assert run_zip(task.parent / "..").returncode


@pytest.mark.parametrize("interrupt", [True, False])
def test_failed_export_preserves_old_archive(task, monkeypatch, interrupt):
    output = task.parent / "old.zip"
    output.write_bytes(b"old")
    write = ZipFile.write

    def during_write(*args, **kwargs):
        write(*args, **kwargs)
        if interrupt:
            raise KeyboardInterrupt
        (task / "new.txt").write_text("changed")

    monkeypatch.setattr(ZipFile, "write", during_write)
    monkeypatch.setattr(
        "sys.argv",
        [
            "record",
            "zip",
            task.name,
            "--data-dir",
            str(task.parent),
            "-o",
            str(output),
            "--force",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        record.main()
    assert exc.value.code == (130 if interrupt else 1)
    assert output.read_bytes() == b"old"
    assert set(task.parent.iterdir()) == {task, output}
