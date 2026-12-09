"""Named 22-axis radians model; hardware limits come from a qualified profile."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

AXES = (
    "thumb_CMC_FE",
    "thumb_CMC_AA",
    "thumb_MCP_FE",
    "thumb_MCP_AA",
    "thumb_IP",
    "index_MCP_FE",
    "index_MCP_AA",
    "index_PIP",
    "index_DIP",
    "middle_MCP_FE",
    "middle_MCP_AA",
    "middle_PIP",
    "middle_DIP",
    "ring_MCP_FE",
    "ring_MCP_AA",
    "ring_PIP",
    "ring_DIP",
    "pinky_CMC",
    "pinky_MCP_FE",
    "pinky_MCP_AA",
    "pinky_PIP",
    "pinky_DIP",
)
SDK_AXES = (
    "Thumb CMC Flexion/Extension",
    "Thumb CMC Abduction/Adduction",
    "Thumb MCP Flexion/Extension",
    "Thumb MCP Abduction/Adduction",
    "Thumb DIP Flexion/Extension",
    "Index MCP Flexion/Extension",
    "Index MCP Abduction/Adduction",
    "Index PIP Flexion/Extension",
    "Index DIP Flexion/Extension",
    "Middle MCP Flexion/Extension",
    "Middle MCP Abduction/Adduction",
    "Middle PIP Flexion/Extension",
    "Middle DIP Flexion/Extension",
    "Ring MCP Flexion/Extension",
    "Ring MCP Abduction/Adduction",
    "Ring PIP Flexion/Extension",
    "Ring DIP Flexion/Extension",
    "Pinky CMC Flexion/Extension",
    "Pinky MCP Flexion/Extension",
    "Pinky MCP Abduction/Adduction",
    "Pinky PIP Flexion/Extension",
    "Pinky DIP Flexion/Extension",
)


def vector22(value, name: str) -> np.ndarray:
    result = np.array(value, dtype=np.float64, copy=True)
    if result.shape != (22,) or not np.isfinite(result).all():
        raise ValueError(f"{name} must contain 22 finite values")
    return result


@dataclass
class SharpaModel:
    side: str
    names: tuple[str, ...]
    lower: np.ndarray
    upper: np.ndarray
    max_velocity: np.ndarray
    sdk_names: tuple[str, ...] = SDK_AXES
    sdk_aliases: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if self.side not in ("left", "right"):
            raise ValueError("model side must be left or right")
        self.names = tuple(self.names)
        expected = {f"{self.side}_{axis}" for axis in AXES}
        if len(self.names) != 22 or set(self.names) != expected:
            raise ValueError("model requires the 22 unique side-qualified WAVE axes")
        self.lower = vector22(self.lower, "lower limits")
        self.upper = vector22(self.upper, "upper limits")
        self.max_velocity = vector22(self.max_velocity, "max_velocity")
        if np.any(self.lower >= self.upper) or np.any(self.max_velocity <= 0):
            raise ValueError("limits must increase and max_velocity must be positive")
        self.sdk_names = tuple(self.sdk_names)
        aliases = (
            dict(zip(SDK_AXES, (f"{self.side}_{axis}" for axis in AXES)))
            if self.sdk_aliases is None
            else self.sdk_aliases
        )
        if len(self.sdk_names) != 22 or len(set(self.sdk_names)) != 22:
            raise ValueError("SDK names must contain 22 unique axes")
        if set(aliases) != set(self.sdk_names):
            raise ValueError("SDK aliases must cover exactly the SDK names")
        target = [aliases[name] for name in self.sdk_names]
        if len(set(target)) != 22 or set(target) != expected:
            raise ValueError("SDK mapping must be a bijection onto canonical axes")
        self.sdk_aliases = dict(aliases)
        self._sdk_indices = np.array([self.names.index(name) for name in target])
        self._canonical_indices = np.argsort(self._sdk_indices)

    def validate(self, q) -> np.ndarray:
        values = vector22(q, "joint position")
        if np.any(values < self.lower) or np.any(values > self.upper):
            raise ValueError("joint position exceeds configured model limits")
        return values

    def to_sdk(self, q) -> np.ndarray:
        return vector22(q, "canonical position")[self._sdk_indices]

    def from_sdk(self, q) -> np.ndarray:
        return vector22(q, "SDK position")[self._canonical_indices]


def mock_model(side: str = "left") -> SharpaModel:
    """Synthetic test limits, never a physical-hand safety profile."""
    return SharpaModel(
        side,
        tuple(f"{side}_{axis}" for axis in AXES),
        np.full(22, -3.0),
        np.full(22, 3.0),
        np.full(22, 2.0),
    )
