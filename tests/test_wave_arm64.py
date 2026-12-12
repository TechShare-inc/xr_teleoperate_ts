"""Regression tests for the ARM64 SDK boundary without connected devices."""

import pytest

pytest.importorskip("dexim.sharpa")

from dexim.sharpa.node import retargeter


def test_v4_rejects_a_mixed_architecture_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(retargeter.platform, "machine", lambda: "aarch64")
    include = tmp_path / "include"
    include.mkdir()
    optimizer = include / "hand_retargeting_optimizer.so"
    kinematics = include / "hand_kinematic_casadi.so"

    def write_elf(path, machine):
        header = bytearray(64)
        header[:6] = b"\x7fELF\x02\x01"
        header[18:20] = machine.to_bytes(2, "little")
        path.write_bytes(header)

    write_elf(optimizer, 183)
    write_elf(kinematics, 62)
    with pytest.raises(ValueError, match=r"hand_kinematic_casadi\.so.*x86_64.*aarch64"):
        retargeter.v4_native_libraries(tmp_path)
    write_elf(kinematics, 183)
    assert retargeter.v4_native_libraries(tmp_path) == (optimizer, kinematics)
