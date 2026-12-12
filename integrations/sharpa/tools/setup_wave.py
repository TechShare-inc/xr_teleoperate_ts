#!/usr/bin/env python3
"""Install the bundled Wave service in the active Python 3.10 environment.

Native SDK artifacts stay inside the environment. No hardware connection, pairing,
calibration, or motion is initiated by setup.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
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


def prepare_sdk(root: Path, prefix: Path) -> Path:
    source = prefix / "src" / f"manus-sdk-python-{SDK_REVISION[:12]}"
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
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


def setup(root: Path, *, mock: bool, manus_sdk: Path | None = None) -> None:
    conda_prefix = os.environ.get("CONDA_PREFIX")
    prefix = Path(sys.prefix).resolve()
    if sys.prefix == sys.base_prefix and (not conda_prefix or Path(conda_prefix).resolve() != prefix):
        raise RuntimeError("Run setup with a virtual environment or Conda Python.")
    if sys.version_info[:2] != (3, 10):
        raise RuntimeError("The active environment must use Python 3.10.")
    python = Path(sys.executable)
    architecture = platform.machine()
    if mock and manus_sdk is not None:
        raise RuntimeError("--manus-sdk is only used for live Linux setup.")
    if not mock:
        if platform.system() != "Linux" or architecture not in {"x86_64", "aarch64"}:
            raise RuntimeError(
                "Integrated setup requires Linux x86_64 or aarch64."
            )
        if manus_sdk is not None or architecture == "aarch64":
            if manus_sdk is None or not (manus_sdk / "setup.py").is_file():
                raise RuntimeError(
                    "Pass --manus-sdk /path/to/MANUS-SDK/Python "
                    "(official MANUS 3.2 Linux package)."
                )
        else:
            run("git", "lfs", "version", cwd=root)
    run(
        python,
        "-m",
        "pip",
        "install",
        "--no-user",
        "-r",
        root / "requirements-dev.lock",
        "-e",
        root,
        cwd=root,
    )
    if manus_sdk is not None:
        # The vendor wheel metadata omits the platform binaries. An editable
        # install keeps the extracted platform libraries in the SDK's search path.
        run(
            python, "-m", "pip", "install", "--no-user", "cffi>=1.15,<3",
            "-e", manus_sdk.resolve(), cwd=root,
        )
        run(
            python,
            "-c",
            "from dexim.sharpa.teleop.manus_sdk32 import ManusSdk32; "
            "sdk = ManusSdk32(); assert callable(sdk.lib.CoreSdk_InitializeIntegrated)",
            cwd=root,
        )
    elif not mock:
        source = prepare_sdk(root, prefix)
        run(
            python,
            "-m",
            "pip",
            "install",
            "--no-user",
            "--config-setting",
            "cmake.define.MANUS_SDK_MODE=integrated",
            "--config-setting",
            f"cmake.define.MANUS_SDK_VERSION={SDK_VERSION}",
            source,
            cwd=root,
            env=sdk_build_environment(),
        )
        require_installed_sdk(python, root)
    run(python, "-m", "pip", "check", cwd=root)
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
        "--mock", action="store_true", help="Skip the native Manus SDK build"
    )
    parser.add_argument(
        "--manus-sdk",
        type=Path,
        help="Official MANUS 3.2 Linux SDK Python directory (Linux x86_64 or aarch64)",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        setup(root, mock=args.mock, manus_sdk=args.manus_sdk)
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Setup failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
