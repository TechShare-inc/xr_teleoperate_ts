"""Explicit YAML configuration; no glove ID or joint ID conventions."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def _positive(value: float, name: str) -> None:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number")


@dataclass
class SubscriberConfig:
    address: str = "tcp://localhost:5555"
    timeout_ms: int = 1000
    source_node_id: str = "manus"

    def __post_init__(self) -> None:
        if not isinstance(self.address, str) or not self.address:
            raise ValueError("subscriber.address must be a nonempty string")
        if type(self.timeout_ms) is not int or self.timeout_ms < 0:
            raise ValueError("subscriber.timeout_ms must be a nonnegative integer")
        if not isinstance(self.source_node_id, str) or not self.source_node_id:
            raise ValueError("subscriber.source_node_id must be a nonempty string")


@dataclass
class ControlConfig:
    # Core config imports Pinocchio eagerly; keep CLI/config independent of it.
    rate_hz: float = 30.0
    start_countdown_sec: float = 0.0

    def __post_init__(self) -> None:
        _positive(self.rate_hz, "control.rate_hz")
        value = self.start_countdown_sec
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(
                "control.start_countdown_sec must be finite and nonnegative"
            )


@dataclass
class RetargetingConfig:
    root_joint_id: int
    joint_ids: list[int]
    assets_dir: str | None = None
    result_timeout_s: float = 0.2
    neutral_alignment: str | None = None
    backend: str = "v4"

    def __post_init__(self) -> None:
        if self.backend not in ("v4", "vector"):
            raise ValueError("retargeting.backend must be 'v4' or 'vector'")
        if type(self.root_joint_id) is not int:
            raise ValueError("root_joint_id must be an integer, not bool or float")
        if (
            not isinstance(self.joint_ids, list)
            or len(self.joint_ids) != 25
            or any(type(joint_id) is not int for joint_id in self.joint_ids)
        ):
            raise ValueError("joint_ids must contain exactly 25 integer IDs")
        if len(set(self.joint_ids)) != 25:
            raise ValueError("joint_ids must be unique")
        if self.joint_ids[0] != self.root_joint_id:
            raise ValueError("joint_ids must begin with root_joint_id")
        if self.assets_dir is not None and not isinstance(self.assets_dir, str):
            raise ValueError("assets_dir must be a path string")
        _positive(self.result_timeout_s, "result_timeout_s")
        if self.neutral_alignment is not None and (
            not isinstance(self.neutral_alignment, str) or not self.neutral_alignment
        ):
            raise ValueError("neutral_alignment must be a nonempty path string")


@dataclass
class SharpaConfig:
    side: str
    glove_id: str | int
    retargeting: RetargetingConfig

    def __post_init__(self) -> None:
        if self.side not in ("left", "right"):
            raise ValueError("sharpa.side must be 'left' or 'right'")
        if type(self.glove_id) not in (str, int) or self.glove_id == "":
            raise ValueError("sharpa.glove_id must be an explicit integer or string ID")
        if isinstance(self.glove_id, str):
            try:
                int(self.glove_id, 16)
            except ValueError as exc:
                raise ValueError("sharpa.glove_id strings must be hexadecimal") from exc
        if not isinstance(self.retargeting, RetargetingConfig):
            raise ValueError("sharpa.retargeting must be a RetargetingConfig")

    def get_glove_id(self) -> int:
        """Use core's hexadecimal string convention without a side fallback."""
        return (
            int(self.glove_id, 16) if isinstance(self.glove_id, str) else self.glove_id
        )


@dataclass
class InterfaceConfig:
    mode: str = "mock"
    serial: str | None = None
    sdk_root: str | None = None
    profile: str | None = None

    def __post_init__(self) -> None:
        if self.mode not in ("mock", "hardware"):
            raise ValueError("interface.mode must be 'mock' or 'hardware'")
        for name in ("serial", "sdk_root", "profile"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(f"interface.{name} must be a nonempty string")
        if self.mode == "hardware" and not self.serial:
            raise ValueError("hardware mode requires an explicit interface.serial")


@dataclass
class SharpaNodeConfig:
    sharpa: SharpaConfig
    subscriber: SubscriberConfig = field(default_factory=SubscriberConfig)
    control: ControlConfig = field(default_factory=ControlConfig)
    interface: InterfaceConfig = field(default_factory=InterfaceConfig)
    node_id: str = "sharpa"
    data_endpoint: str = "tcp://*:5556"
    bind_data: bool = True
    input_timeout_s: float = 0.2
    feedback_timeout_s: float = 0.2
    command_timeout_s: float = 0.2
    source_clock_skew_s: float = 0.05
    stop_timeout_s: float = 1.0

    def __post_init__(self) -> None:
        if not isinstance(self.node_id, str) or not self.node_id:
            raise ValueError("node_id must be a nonempty string")
        if not isinstance(self.data_endpoint, str) or not self.data_endpoint:
            raise ValueError("data_endpoint must be a nonempty string")
        if type(self.bind_data) is not bool:
            raise ValueError("bind_data must be a boolean")
        for name in (
            "input_timeout_s",
            "feedback_timeout_s",
            "command_timeout_s",
            "stop_timeout_s",
        ):
            _positive(getattr(self, name), name)
        _positive(self.source_clock_skew_s, "source_clock_skew_s")

    @property
    def robot_type(self) -> str:
        return "sharpa"


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{name} must be a mapping with string keys")
    return dict(value)


def load_config(config_path: str | Path) -> SharpaNodeConfig:
    """Load a YAML configuration, rejecting missing IDs and unknown fields."""
    path = Path(config_path)
    with path.open(encoding="utf-8") as stream:
        data = _mapping(yaml.safe_load(stream), "config")
    try:
        sharpa = _mapping(data.pop("sharpa"), "sharpa")
        retargeting = _mapping(sharpa.pop("retargeting"), "sharpa.retargeting")
        if retargeting.get("assets_dir") is not None:
            value = retargeting["assets_dir"]
            if not isinstance(value, str):
                raise ValueError("assets_dir must be a path string")
            retargeting["assets_dir"] = str((path.parent / value).resolve())
        if retargeting.get("neutral_alignment") is not None:
            value = retargeting["neutral_alignment"]
            if not isinstance(value, str):
                raise ValueError("neutral_alignment must be a path string")
            retargeting["neutral_alignment"] = str((path.parent / value).resolve())
        interface = _mapping(data.pop("interface", {}), "interface")
        for name in ("sdk_root", "profile"):
            if interface.get(name) is not None:
                value = interface[name]
                if not isinstance(value, str):
                    raise ValueError(f"interface.{name} must be a path string")
                interface[name] = str((path.parent / value).resolve())
        return SharpaNodeConfig(
            sharpa=SharpaConfig(retargeting=RetargetingConfig(**retargeting), **sharpa),
            interface=InterfaceConfig(**interface),
            subscriber=SubscriberConfig(
                **_mapping(data.pop("subscriber", {}), "subscriber")
            ),
            control=ControlConfig(**_mapping(data.pop("control", {}), "control")),
            **data,
        )
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Invalid configuration: {exc}") from exc
