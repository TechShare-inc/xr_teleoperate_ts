#!/usr/bin/env python3
"""Install the bundled Wave service in the active Python 3.10 environment.

Native SDK artifacts stay inside the environment. No hardware connection, pairing,
calibration, or motion is initiated by setup.
"""

from __future__ import annotations

import argparse
import os
import platform
import subprocess
import sys
from pathlib import Path


def run(*args: str | Path, cwd: Path) -> None:
    subprocess.run([str(arg) for arg in args], cwd=cwd, check=True)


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
        if manus_sdk is None or not (manus_sdk / "setup.py").is_file():
            raise RuntimeError(
                "Pass --manus-sdk /path/to/MANUS-SDK/Python "
                "(official MANUS 3.2 Linux package)."
            )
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
