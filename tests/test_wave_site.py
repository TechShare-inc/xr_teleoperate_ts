"""Offline checks for generating a two-hand H2-Plus site."""

from pathlib import Path

import pytest
import yaml

from integrations.sharpa.tools.wave_site import prepare_site


def test_site_preserves_existing_files_and_imports_missing_neutral(tmp_path):
    site = tmp_path / "site"
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "left-manus.cal").write_bytes(b"original")
    (assets / "left-neutral.json").write_text("initial")
    prepare_site(site, assets)
    assert not (site / "right-neutral.json").exists()
    (site / "left.yaml").write_text("operator edits")
    (assets / "left-manus.cal").write_bytes(b"replacement")
    (assets / "left-neutral.json").write_text("replacement")
    (assets / "right-neutral.json").write_text("later capture")
    prepare_site(site, assets)
    assert (site / "left-manus.cal").read_bytes() == b"original"
    assert (site / "left.yaml").read_text() == "operator edits"
    assert (site / "left-neutral.json").read_text() == "initial"
    assert (site / "right-neutral.json").read_text() == "later capture"


def test_generated_pair_matches_evaluated_profiles(tmp_path):
    pytest.importorskip("dexim.sharpa")
    from dexim.sharpa.node.config import load_config
    from dexim.sharpa.teleop.runtime import _prepare_configs

    site = tmp_path / "site"
    assets = site / "vendor"
    prepare_site(site, assets)
    paths = [site / f"{side}.yaml" for side in ("left", "right")]
    for path in paths:
        raw = yaml.safe_load(path.read_text())
        assert not Path(raw["interface"]["profile"]).is_absolute()
        assert not Path(raw["interface"]["sdk_root"]).is_absolute()
        assert not Path(raw["sharpa"]["retargeting"]["assets_dir"]).is_absolute()

    left, right = _prepare_configs([load_config(path) for path in paths])
    assert (left.node_id, right.node_id) == ("sharpa-left", "sharpa-right")
    assert (left.control.rate_hz, right.control.rate_hz) == (120, 60)
    for config, port in ((left, 5556), (right, 5557)):
        profile = yaml.safe_load(Path(config.interface.profile).read_text())
        assert config.sharpa.side == profile["side"]
        assert config.interface.serial == profile["serial"]
        assert config.sharpa.get_glove_id() == int(profile["paired_glove_id"], 16)
        assert Path(config.interface.sdk_root) == assets / "sharpa-wave-sdk"
        assert Path(config.sharpa.retargeting.assets_dir) == (
            assets / "sharpa-manus-sdk" / "retargeting_alg_release_V4.0"
        )
        assert Path(config.sharpa.retargeting.neutral_alignment) == (
            site / f"{config.sharpa.side}-neutral.json"
        )
        assert config.bind_data and config.data_endpoint == f"tcp://127.0.0.1:{port}"


@pytest.mark.parametrize("automatic", [True, False])
def test_setup_and_check_in_fresh_checkout(tmp_path, monkeypatch, automatic):
    """Exercise the launcher with just package installation and vendor files stubbed."""
    import os
    import shutil
    import subprocess
    import sys

    pytest.importorskip("dexim.sharpa")
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "demo checkout"
    tools = repo / "integrations/sharpa/tools"
    tools.mkdir(parents=True)
    shutil.copy(root / "ts_teleop", repo)
    shutil.copy(root / "integrations/sharpa/tools/wave_site.py", tools)
    shutil.copytree(root / "integrations/sharpa/examples", tools.parent / "examples")
    shutil.copy(root / "integrations/sharpa/tools/fetch_wave_assets.sh", tools)
    assets = repo / ".local/teleop/wave-assets" if automatic else tmp_path / "wave assets"
    for name in ("manus-sdk/Python", "sharpa-wave-sdk/lib",
                 "sharpa-manus-sdk/retargeting_alg_release_V4.0"):
        (assets / name).mkdir(parents=True)
    (assets / "manus-sdk/Python/setup.py").touch()
    (assets / "sharpa-wave-sdk/VERSION").touch()
    (tools / "setup_wave.py").write_text(
        "import sys\nassert sys.argv[1:] == ['--manus-sdk', " +
        repr(str(assets / "manus-sdk/Python")) + "]\n"
    )
    site = repo / ".local/teleop"
    scripts = site / ".venv/bin"
    scripts.mkdir(parents=True)
    (scripts / "python").symlink_to(sys.executable)
    cli = scripts / "dexim-sharpa"
    cli.write_text('#!/bin/bash\nexec "$(dirname "$0")/python" -c '
                   "'from dexim.sharpa.cli import sharpa_group; sharpa_group()' \"$@\"\n")
    cli.chmod(0o755)
    monkeypatch.delenv("WAVE_CLI", raising=False)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(map(str, sys.path)))
    setup = [repo / "ts_teleop", "setup"]
    if not automatic:
        setup.extend(["--assets", assets])
    subprocess.run(setup, cwd=tmp_path, check=True)
    check = [repo / "ts_teleop", "check"]
    result = subprocess.run(check, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert result.returncode and "neutral_alignment" in result.stderr
    for side in ("left", "right"):
        (assets / f"{side}-neutral.json").write_text('{"manus_sdk":"3.2"}')
    subprocess.run(setup, cwd=tmp_path, check=True)
    subprocess.run(check, cwd=tmp_path, check=True)


def test_calibration_launcher(tmp_path):
    import shutil
    import subprocess

    launcher = tmp_path / "ts_teleop"
    shutil.copy(Path(__file__).resolve().parents[1] / "ts_teleop", launcher)
    site = tmp_path / ".local/teleop"
    site.mkdir(parents=True)
    (site / "host.env").write_text('WAVE_CLI="$site_dir/fake"\n')
    cli = site / "fake"
    cli.write_text('#!/bin/bash\necho "$@"\n')
    cli.chmod(0o755)
    right = site / "right.yaml"
    left = site / "left.yaml"
    right.touch()

    def run(*args):
        return subprocess.check_output([launcher, *args], text=True).splitlines()

    neutral = f"calibrate-neutral --config {right}"
    assert run("calibrate-neutral", "right") == [neutral, "Calibration complete."]
    assert run("calibrate", "right")[0] == f"calibrate-manus --config {right}"
    left.touch()
    assert run("calibrate") == [
        f"calibrate-manus --config {left} --config {right}",
        f"calibrate-neutral --config {left}",
        neutral,
        "Calibration complete.",
    ]


def test_bad_download_leaves_no_cached_sdk(tmp_path, monkeypatch):
    import os
    import subprocess

    fetch = Path(__file__).resolve().parents[1] / "integrations/sharpa/tools/fetch_wave_assets.sh"
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/bash\nprintf incomplete > "${!#}"\n')
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("LC_ALL", "C")
    assets = tmp_path / "wave assets"
    result = subprocess.run(["bash", fetch, assets], check=False, capture_output=True, text=True)
    assert result.returncode != 0
    assert "wave.deb: FAILED" in result.stdout
    assert not list(assets.iterdir())


def test_old_setup_flag_rejected_before_install():
    import subprocess

    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run([repo / "ts_teleop", "setup", "--legacy-manus"],
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "Usage:" in result.stderr
