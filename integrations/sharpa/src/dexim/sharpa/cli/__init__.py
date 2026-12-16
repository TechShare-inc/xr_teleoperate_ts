"""Standalone CLI and explicitly mountable Dexim Click command group."""

from __future__ import annotations

import importlib.util
import json
import math
import os
import subprocess
import sys
import time
from contextlib import nullcontext
from dataclasses import asdict
from ipaddress import IPv4Address
from pathlib import Path

import rich_click as click
import yaml

from dexim.sharpa import __version__
from dexim.sharpa.node.config import load_config


def _load(path: str):
    try:
        return load_config(path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise click.ClickException(str(exc)) from exc


@click.group(name="sharpa")
@click.version_option(__version__)
def sharpa_group() -> None:
    """Sharpa hand control and 25-point Manus retargeting."""


@sharpa_group.group(name="config")
def config_group() -> None:
    """Inspect or validate an explicit YAML configuration."""


@config_group.command(name="validate")
@click.argument("path", type=click.Path(exists=True, dir_okay=False))
@click.argument("peer", required=False, type=click.Path(exists=True, dir_okay=False))
def validate_config(path: str, peer: str | None) -> None:
    """Validate one YAML or check a two-hand teleop pair and its local files."""
    configs = [_load(path)]
    if peer is not None:
        try:
            from dexim.sharpa.teleop.runtime import _prepare_configs

            configs = _prepare_configs([configs[0], _load(peer)])
        except (ImportError, OSError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc

        missing = []
        for config in configs:
            retargeting = config.sharpa.retargeting
            for name, value, check_path in (
                ("sdk_root", config.interface.sdk_root, Path.is_dir),
                ("assets_dir", retargeting.assets_dir, Path.is_dir),
                ("profile", config.interface.profile, Path.is_file),
                ("neutral_alignment", retargeting.neutral_alignment, Path.is_file),
            ):
                if not value or not check_path(Path(value)):
                    missing.append(f"{config.sharpa.side} {name}: {value or 'unset'}")
        if missing:
            raise click.ClickException(
                "Missing Wave resources:\n" + "\n".join(missing)
            )

        from dexim.sharpa.teleop.manus_sdk32 import require_alignment_sdk

        for config in configs:
            neutral = Path(config.sharpa.retargeting.neutral_alignment)
            try:
                require_alignment_sdk(json.loads(neutral.read_text()))
            except (OSError, ValueError) as exc:
                raise click.ClickException(
                    f"{config.sharpa.side} neutral_alignment ({neutral.name}): {exc}"
                ) from exc

    for config in configs:
        click.echo(
            f"Valid: {config.sharpa.side}, glove={config.sharpa.glove_id}, "
            f"25 IDs, mode={config.interface.mode}"
        )


@config_group.command(name="show")
@click.argument("path", type=click.Path(exists=True, dir_okay=False))
def show_config(path: str) -> None:
    """Print the resolved configuration as JSON."""
    click.echo(json.dumps(asdict(_load(path)), indent=2))


@sharpa_group.command()
@click.option("--config", "config_path", type=click.Path(exists=True, dir_okay=False))
def check(config_path: str | None) -> None:
    """Diagnose host dependencies and retargeting assets without connecting hardware."""
    config = _load(config_path) if config_path else None
    modules = {}
    for name in (
        "dexim.core",
        "dexim.cli.common",
        "sharpa",
        "hand_retargeting_optimizer",
    ):
        try:
            modules[name] = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            modules[name] = False
    report = {
        "python": sys.version.split()[0],
        "native_python310": sys.version_info[:2] == (3, 10),
        "modules": modules,
        "native_assets_required_separately": True,
    }
    missing = []
    retargeting_error = None
    if config is not None:
        report["mode"] = config.interface.mode
        if config.interface.mode == "hardware":
            assets = {
                "sdk_root": config.interface.sdk_root,
                "profile": config.interface.profile,
                "optimizer_root": config.sharpa.retargeting.assets_dir,
            }
            missing = [key for key, value in assets.items() if not value]
            for key, value in assets.items():
                if value and not Path(value).exists():
                    missing.append(key)
            report["external_assets"] = assets
            report["missing_external_assets"] = missing
            if "optimizer_root" not in missing:
                try:
                    from dexim.sharpa.node.retargeter import v4_native_libraries

                    v4_native_libraries(Path(assets["optimizer_root"]))
                except (OSError, ValueError) as exc:
                    retargeting_error = str(exc)
                report["retargeting_error"] = retargeting_error
    click.echo(json.dumps(report, indent=2))
    if missing:
        raise click.ClickException("Missing external assets: " + ", ".join(missing))
    if retargeting_error:
        raise click.ClickException(retargeting_error)


@sharpa_group.command()
@click.option(
    "--config",
    "config_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
)
@click.option("--mode", required=True, type=click.Choice(["mock", "hardware"]))
@click.option("--node-id", help="Override the node identifier in configuration.")
@click.option("--control-endpoint", default="tcp://localhost:5550", show_default=True)
@click.option("--status-endpoint", default="tcp://localhost:5551", show_default=True)
def run(
    config_path: str,
    mode: str,
    node_id: str | None,
    control_endpoint: str,
    status_endpoint: str,
) -> None:
    """Run a managed node in STANDBY; the core START command permits motion."""
    config = _load(config_path)
    if mode != config.interface.mode:
        raise click.ClickException("--mode must match interface.mode in configuration")
    if node_id:
        config.node_id = node_id
    node = None
    try:
        from dexim.sharpa.node.factory import build_node

        node = build_node(
            config,
            control_endpoint=control_endpoint,
            status_endpoint=status_endpoint,
        )
        node.run()
    except KeyboardInterrupt:
        pass
    except (ImportError, OSError, ValueError, RuntimeError, TimeoutError) as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        if node is not None:
            node.on_shutdown()
            node._cleanup_zmq()


@sharpa_group.command(name="calibrate-manus")
@click.option("--config", "paths", required=True, multiple=True,
              type=click.Path(exists=True, dir_okay=False))
def calibrate_manus(paths):
    """Guide MANUS glove calibration without opening a Wave connection."""
    from dexim.sharpa.teleop.glove_wizard import calibrate_pair

    hands = [_load(path).sharpa for path in paths]
    if not all(hand.retargeting.neutral_alignment for hand in hands):
        raise click.UsageError("Set sharpa.retargeting.neutral_alignment for each hand")
    if len({h.side for h in hands}) != len(hands):
        raise click.UsageError("Provide one configuration per side")
    try:
        calibrate_pair(hands)
    except (ValueError, RuntimeError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc


@sharpa_group.command(name="calibrate-neutral")
@click.option("--config", "config_path", required=True, type=click.Path(exists=True))
@click.option(
    "--output",
    type=click.Path(path_type=Path),
    help="Defaults to sharpa.retargeting.neutral_alignment in the YAML.",
)
def calibrate_neutral(config_path, output):
    """Save flat-hand neutral alignment without commanding the Wave hand."""
    config = _load(config_path)
    if output is None:
        neutral = config.sharpa.retargeting.neutral_alignment
        if not neutral:
            raise click.UsageError(
                "Pass --output or set sharpa.retargeting.neutral_alignment"
            )
        output = Path(neutral)
    click.pause(
        f"Hold your {config.sharpa.side} hand flat and relaxed with fingers straight. "
        "Press any key and hold still until saved."
    )
    from dexim.sharpa.teleop.calibration import capture_alignment

    try:
        capture_alignment(config, output)
    except (ValueError, RuntimeError, TimeoutError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Saved neutral alignment: {output}")


@sharpa_group.command(name="wave-status")
@click.option("--config", required=True, multiple=True, type=click.Path(exists=True))
@click.option("--relay", type=IPv4Address)
def wave_status(config, relay):
    """Read positions and faults with the controller stopped."""
    from dexim.sharpa.interface.diagnostic import inspect_hand
    from dexim.sharpa.network import register

    configs = [_load(path) for path in config]
    rows = []
    ok = True
    errors = (ValueError, RuntimeError, OSError, subprocess.CalledProcessError)
    try:
        with register(str(relay), timeout=5) if relay else nullcontext():
            for member in configs:
                try:
                    ok &= inspect_hand(member, rows.append)
                except errors as exc:
                    rows.append(f"{member.sharpa.side}: {exc}")
                    ok = False
    except errors as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("\n".join(rows))
    if not ok:
        raise click.ClickException("Check Wave faults, readiness and limits above.")


@sharpa_group.command(name="teleop")
@click.option(
    "--config", "config_path", required=True, multiple=True,
    type=click.Path(exists=True, dir_okay=False),
    help="Repeat for simultaneous left and right Wave control.",
)
@click.option(
    "--seconds",
    default=0.0,
    type=click.FloatRange(min=0, max=86400),
    help="Run until Ctrl-C by default, or stop after this duration.",
)
@click.option(
    "--report", default="/tmp/sharpa-teleop.json", type=click.Path(path_type=Path)
)
@click.option("--remote", is_flag=True, help="Wait in standby for remote control.")
@click.option(
    "--relay", type=IPv4Address, help="Register with Thor before opening the SDK."
)
def teleop(config_path, seconds, report, remote, relay):
    """Start one or two local MANUS-to-Wave controllers. Ctrl-C stops them."""
    if not math.isfinite(seconds):
        raise click.ClickException("seconds must be finite")
    configs = [_load(path) for path in config_path]
    from loguru import logger

    logger.remove()
    logger.add(sys.stderr, level="WARNING")
    # These small per-frame solves benefit from single-threaded native math;
    # oversized BLAS pools add scheduling jitter. Set before native imports.
    for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[name] = "1"
    from dexim.sharpa.network import register
    from dexim.sharpa.teleop.runtime import run_teleop

    try:
        with (register(str(relay)) if relay else nullcontext()) as link:
            result = run_teleop(
                configs, seconds=seconds, report_path=report, remote=remote, link=link
            )
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Stopped; motors disabled. Report: {report}")
    hand_reports = result.get("hands", {"": result})
    for side, hand in hand_reports.items():
        timing = hand.get("node", {}).get("metrics", {}).get("source_to_sdk_ack", {})
        if timing:
            label = f"{side.title()} callback" if side else "Callback"
            click.echo(
                f"{label}-to-SDK acknowledgement p95: {timing['p95_s'] * 1000:.1f} ms"
            )


@sharpa_group.command()
@click.option(
    "--config",
    "config_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
)
@click.option("--mode", required=True, type=click.Choice(["mock", "hardware"]))
@click.option("--timeout", default=1.0, type=click.FloatRange(min=0.01, max=60))
def devices(config_path: str, mode: str, timeout: float) -> None:
    """List synthetic identity or explicitly discover external SDK hardware."""
    config = _load(config_path)
    if mode != config.interface.mode:
        raise click.ClickException("--mode must match interface.mode in configuration")
    if not math.isfinite(timeout):
        raise click.ClickException("--timeout must be finite")
    if mode == "mock":
        click.echo(
            json.dumps(
                [
                    {
                        "serial": "mock-only",
                        "side": config.sharpa.side,
                        "synthetic": True,
                    }
                ]
            )
        )
        return
    if not config.interface.sdk_root:
        raise click.ClickException("hardware discovery requires interface.sdk_root")
    try:
        from dexim.sharpa.interface.backend import load_sdk

        manager = load_sdk(config.interface.sdk_root).SharpaWaveManager.get_instance()
        deadline = time.monotonic() + timeout
        found = []
        while time.monotonic() < deadline:
            found = list(manager.get_all_devices())
            if found:
                break
            time.sleep(min(0.01, max(0, deadline - time.monotonic())))
        click.echo(
            json.dumps(
                [
                    {
                        "serial": item.sn,
                        "side": item.hand_side.name.lower(),
                        "firmware": item.firmware_version,
                    }
                    for item in found
                ],
                indent=2,
            )
        )
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc


@sharpa_group.command()
@click.option("--endpoint", default="tcp://localhost:5551", show_default=True)
@click.option("--node-id", default="sharpa", show_default=True)
@click.option("--timeout", default=2.0, type=click.FloatRange(min=0.01, max=60))
def status(endpoint: str, node_id: str, timeout: float) -> None:
    """Bind a diagnostic core status sink and print a matching heartbeat."""
    if not math.isfinite(timeout):
        raise click.ClickException("--timeout must be finite")
    import zmq

    socket = zmq.Context.instance().socket(zmq.PULL)
    socket.setsockopt(zmq.LINGER, 0)
    try:
        socket.bind(endpoint)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(1, int((deadline - time.monotonic()) * 1000))
            if not socket.poll(remaining, zmq.POLLIN):
                break
            message = socket.recv_json()
            if isinstance(message, dict) and message.get("node_id") == node_id:
                click.echo(json.dumps(message, indent=2))
                return
        raise click.ClickException("No core status heartbeat before timeout")
    except zmq.ZMQError as exc:
        raise click.ClickException(str(exc)) from exc
    except ValueError as exc:
        raise click.ClickException("Malformed core status heartbeat") from exc
    finally:
        socket.close(linger=0)


def standalone_app() -> None:
    """Entry point for ``dexim-sharpa``."""
    sharpa_group()


__all__ = ["sharpa_group", "standalone_app"]
