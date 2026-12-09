#!/usr/bin/env python3
"""Install the bundled Wave service in its isolated Python 3.10 environment.

Native SDK artifacts stay inside .venv. No hardware connection, pairing,
calibration, or motion is initiated by setup.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

SDK_REPOSITORY = "https://github.com/TechShare-inc/manus-sdk-python.git"
SDK_REVISION = "1b861159a1ea1f32bd55b8f82440a665983c03c6"
VENDOR_REVISION = "a08d0dffd42a86db8e49902807f9997aae4cc75f"
SDK_VERSION = "3.1.1"
SDK_WRAPPER_REVISION = "2"
SDK_PACKAGE_VERSION = f"{SDK_VERSION}.post{SDK_WRAPPER_REVISION}"


def run(
    *args: str | Path,
    cwd: Path,
    capture: bool = False,
    env: dict[str, str] | None = None,
) -> str:
    result = subprocess.run(
        [str(arg) for arg in args],
        cwd=cwd,
        check=True,
        env=env,
        text=True,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout.strip() if capture else ""


def sdk_build_environment() -> dict[str, str]:
    env = os.environ.copy()
    env["MANUS_SDK_VERSION"] = SDK_VERSION
    env["MANUS_SDK_WRAPPER_REVISION"] = SDK_WRAPPER_REVISION
    return env


def require_installed_sdk(python: Path, root: Path) -> None:
    output = run(
        python,
        "-c",
        "import json; from importlib.metadata import version; "
        "import manus_sdk; from manus_sdk import _manus_core as c; "
        "print(json.dumps({'distribution': version('manus-sdk-python'), "
        "'bundled': manus_sdk.__bundled_sdk_version__, 'mode': c.build_mode}))",
        cwd=root,
        capture=True,
    )
    try:
        actual = json.loads(output)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Cannot verify installed Manus SDK metadata") from exc
    expected = {
        "distribution": SDK_PACKAGE_VERSION,
        "bundled": SDK_VERSION,
        "mode": "integrated",
    }
    if actual != expected:
        raise RuntimeError(
            f"Installed Manus SDK does not match the pinned build: "
            f"expected {expected}, got {actual}"
        )


def require_native_library(path: Path) -> None:
    if not path.is_file():
        raise RuntimeError(f"Missing vendor library: {path}. Run Git LFS pull.")
    with path.open("rb") as stream:
        header = stream.read(64)
    if header.startswith(b"version https://git-lfs.github.com/spec/v1"):
        raise RuntimeError(f"Git LFS pointer is not a native library: {path}")
    if not header.startswith(b"\x7fELF"):
        raise RuntimeError(f"Expected a Linux ELF library: {path}")


def require_python310(python: Path, root: Path) -> None:
    version = run(
        python,
        "-c",
        "import sys; print('%d.%d' % sys.version_info[:2])",
        cwd=root,
        capture=True,
    )
    if version != "3.10":
        raise RuntimeError(
            f"{python} is Python {version}; this native environment requires 3.10. "
            "Use a separate checkout/environment; setup will not replace it."
        )


def require_clean_checkout(source: Path) -> None:
    dirty = run(
        "git",
        "status",
        "--porcelain",
        "--untracked-files=no",
        cwd=source,
        capture=True,
    )
    if dirty:
        raise RuntimeError(
            f"Checkout has local changes; preserve them before setup: {source}"
        )


def prepare_sdk(root: Path) -> Path:
    source = root / ".venv" / "src" / f"manus-sdk-python-{SDK_REVISION[:12]}"
    if not source.exists():
        run("git", "clone", "--no-checkout", SDK_REPOSITORY, source, cwd=root)
        run("git", "checkout", "--detach", SDK_REVISION, cwd=source)
    actual = run("git", "rev-parse", "HEAD", cwd=source, capture=True)
    if actual != SDK_REVISION:
        raise RuntimeError(f"SDK checkout is at {actual}, expected {SDK_REVISION}")
    require_clean_checkout(source)
    run("git", "submodule", "update", "--init", "--recursive", cwd=source)
    vendor = source / "vendor"
    actual = run("git", "rev-parse", "HEAD", cwd=vendor, capture=True)
    if actual != VENDOR_REVISION:
        raise RuntimeError(f"Unexpected vendor SDK revision: {actual}")
    run("git", "lfs", "install", "--local", cwd=vendor)
    run("git", "lfs", "pull", "--include=ManusSDK-3.1.1/linux/lib/*", cwd=vendor)
    require_native_library(
        vendor / "ManusSDK-3.1.1/linux/lib/libManusSDK_Integrated.so"
    )
    return source


def setup(root: Path, uv: str, python_version: str, *, mock: bool) -> None:
    if not mock:
        if platform.system() != "Linux" or platform.machine() != "x86_64":
            raise RuntimeError(
                "This local integrated setup is qualified for Linux x86_64 only."
            )
        run("git", "lfs", "version", cwd=root)
    python = root / ".venv/bin/python"
    if not python.exists():
        run(uv, "venv", "--python", python_version, root / ".venv", cwd=root)
    require_python310(python, root)
    run(
        uv,
        "pip",
        "install",
        "--python",
        python,
        "-r",
        root / "requirements-dev.lock",
        "-e",
        root,
        cwd=root,
    )
    if not mock:
        source = prepare_sdk(root)
        run(
            uv,
            "pip",
            "install",
            "--python",
            python,
            "--config-setting",
            "cmake.define.MANUS_SDK_MODE=integrated",
            "--config-setting",
            f"cmake.define.MANUS_SDK_VERSION={SDK_VERSION}",
            source,
            cwd=root,
            env=sdk_build_environment(),
        )
        require_installed_sdk(python, root)
    run(uv, "pip", "check", "--python", python, cwd=root)
    run(
        python,
        "-c",
        "import pinocchio; from dexim.sharpa.node.factory import build_node",
        cwd=root,
    )
    print(f"Wave environment ready at {python}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--python", default="3.10.22", help="Python 3.10 interpreter or version"
    )
    parser.add_argument(
        "--uv", help="Path to uv (otherwise discovered on PATH or in .venv)"
    )
    parser.add_argument(
        "--mock", action="store_true", help="Skip the native Manus SDK build"
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    # A locally installed Git LFS binary is sufficient; no global Git config.
    os.environ["PATH"] = (
        str(root / ".venv/bin") + os.pathsep + os.environ.get("PATH", "")
    )
    uv = args.uv or shutil.which("uv")
    if uv is None:
        parser.error("Install uv first or supply --uv /path/to/uv")
    try:
        setup(root, str(Path(uv).resolve()), args.python, mock=args.mock)
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Setup failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
