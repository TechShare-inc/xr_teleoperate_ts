"""Regression tests for the ARM64 SDK boundary without connected devices."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("dexim.sharpa")

from dexim.sharpa.node import retargeter
from dexim.sharpa.teleop.manus_arm64 import ManusArm64


@pytest.mark.parametrize("remote_ip", [None, "192.168.50.14"])
def test_arm64_callback_only_publishes_complete_frames_from_selected_glove(remote_ip):
    adapter = ManusArm64.__new__(ManusArm64)
    adapter.initialized = False
    adapter.sdk = Mock()
    adapter.sdk.register_raw_skeleton_callback.return_value = 0
    adapter.lib = Mock(return_value=0)
    for name in (
        "InitializeCore", "InitializeIntegrated", "InitializeCoordinateSystemWithVUH", "LookForHosts",
        "GetNumberOfAvailableHostsFound", "GetAvailableHostsFound", "ConnectToHost",
        "GetRawSkeletonInfo", "GetRawSkeletonData", "ShutDown",
    ):
        getattr(adapter.lib, f"CoreSdk_{name}").return_value = 0
    adapter.enums = SimpleNamespace(
        SDKReturnCode=SimpleNamespace(Success=0),
        AxisView=SimpleNamespace(XFromViewer=1),
        AxisPolarity=SimpleNamespace(PositiveZ=1),
        Side=SimpleNamespace(Right=2),
    )
    coordinates = Mock()
    coordinates.__getitem__ = Mock(return_value=coordinates)
    info = SimpleNamespace()
    nodes = [object() for _ in range(25)]
    target_host = SimpleNamespace(ipAddress=b"192.168.50.14")
    hosts = [target_host]
    if remote_ip:
        hosts.insert(0, SimpleNamespace(ipAddress=b"192.168.50.13"))
    adapter.ffi = Mock()
    adapter.ffi.string.side_effect = bytes
    adapter.ffi.new.side_effect = {
        "CoordinateSystemVUH*": coordinates,
        "uint32_t*": [len(hosts)],
        "ManusHost[]": hosts,
        "RawSkeletonInfo*": info,
        "SkeletonNode[]": nodes,
    }.get

    def skeleton_info(index, output):
        output.gloveId = index + 40
        output.nodesCount = 25
        return 0

    adapter.lib.CoreSdk_GetRawSkeletonInfo.side_effect = skeleton_info
    frame, error = Mock(), Mock()
    adapter.start(42, frame, error, remote_ip=remote_ip)
    adapter.lib.CoreSdk_LookForHosts.assert_called_once_with(1, remote_ip is None)
    adapter.lib.CoreSdk_ConnectToHost.assert_called_once_with(target_host)
    if remote_ip is None:
        adapter.lib.CoreSdk_InitializeIntegrated.assert_called_once_with()
        adapter.lib.CoreSdk_InitializeCore.assert_not_called()
    else:
        adapter.lib.CoreSdk_InitializeCore.assert_called_once_with()
        adapter.lib.CoreSdk_InitializeIntegrated.assert_not_called()
    callback = adapter.sdk.register_raw_skeleton_callback.call_args.args[0]

    callback(SimpleNamespace(skeletonsCount=2))
    frame.assert_not_called()
    callback(SimpleNamespace(skeletonsCount=3))
    adapter.lib.CoreSdk_GetRawSkeletonData.assert_called_once_with(2, nodes, 25)
    assert frame.call_args.args[2] is nodes
    error.assert_not_called()

    adapter.lib.CoreSdk_GetRawSkeletonData.return_value = 4
    callback(SimpleNamespace(skeletonsCount=3))
    assert frame.call_count == 1
    assert "SDK code 4" in str(error.call_args.args[0])
    adapter.shutdown()
    adapter.lib.CoreSdk_ShutDown.assert_called_once_with()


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
