"""Integrated and remote glove input using the official MANUS 3.2 SDK."""

from __future__ import annotations

import time
from ipaddress import IPv4Address


class ManusSdk32:
    def __init__(self):
        from manus_sdk import ManusSDK, ffi, lib
        from manus_sdk.generated import _enums

        self.sdk = ManusSDK()
        self.ffi = ffi
        self.lib = lib
        self.enums = _enums
        self.initialized = False

    def _check(self, result, operation):
        if result != self.enums.SDKReturnCode.Success:
            raise RuntimeError(f"MANUS {operation} failed (SDK code {result})")

    def start(self, glove, on_frame, on_error, *, remote_ip=None):
        self.start_streams({glove: on_frame}, on_error, remote_ip=remote_ip)

    def start_streams(self, callbacks, on_error, *, remote_ip=None):
        if remote_ip is None:
            self._check(self.lib.CoreSdk_InitializeIntegrated(), "initialization")
        else:
            remote_ip = str(IPv4Address(remote_ip))
            self._check(self.lib.CoreSdk_InitializeCore(), "remote initialization")
        self.initialized = True
        coordinates = self.ffi.new("CoordinateSystemVUH*")
        coordinates.view = self.enums.AxisView.XFromViewer
        coordinates.up = self.enums.AxisPolarity.PositiveZ
        coordinates.handedness = self.enums.Side.Right
        coordinates.unitScale = 1.0
        self._check(
            self.lib.CoreSdk_InitializeCoordinateSystemWithVUH(coordinates[0], True),
            "world coordinate setup",
        )

        def on_raw_skeleton(stream):
            stamp, arrival = time.time(), time.monotonic()
            try:
                info = self.ffi.new("RawSkeletonInfo*")
                for index in range(stream.skeletonsCount):
                    self._check(
                        self.lib.CoreSdk_GetRawSkeletonInfo(index, info),
                        "skeleton info",
                    )
                    glove = int(info.gloveId)
                    if glove not in callbacks:
                        continue
                    if info.nodesCount != 25:
                        raise RuntimeError("live glove must report exactly 25 joints")
                    nodes = self.ffi.new("SkeletonNode[]", info.nodesCount)
                    self._check(
                        self.lib.CoreSdk_GetRawSkeletonData(
                            index, nodes, info.nodesCount
                        ),
                        "skeleton data",
                    )
                    # This array owns its memory and stays valid after the callback.
                    callbacks[glove](stamp, arrival, nodes)
                    if len(callbacks) == 1:
                        break
            except Exception as exc:
                on_error(exc)

        self._check(
            self.sdk.register_raw_skeleton_callback(on_raw_skeleton),
            "callback registration",
        )
        self._connect(remote_ip)

    def _connect(self, remote_ip):
        local = remote_ip is None
        count = self.ffi.new("uint32_t*")
        deadline = time.monotonic() + 4
        while True:
            self._check(self.lib.CoreSdk_LookForHosts(1, local), "host discovery")
            self._check(
                self.lib.CoreSdk_GetNumberOfAvailableHostsFound(count), "host count"
            )
            if local and count[0] > 1:
                break
            if count[0]:
                hosts = self.ffi.new("ManusHost[]", count[0])
                self._check(
                    self.lib.CoreSdk_GetAvailableHostsFound(hosts, count[0]),
                    "host list",
                )
                for host in hosts:
                    if local or self.ffi.string(host.ipAddress) == remote_ip.encode():
                        self._check(self.lib.CoreSdk_ConnectToHost(host), "connection")
                        return
            if time.monotonic() >= deadline:
                break
        if local:
            raise RuntimeError(
                f"Expected one local integrated MANUS host, found {count[0]}"
            )
        raise RuntimeError(f"MANUS Core host {remote_ip} was not discovered")

    def calibration(self, glove):
        size = self.ffi.new("uint32_t*")
        self._check(
            self.lib.CoreSdk_GetGloveCalibrationSize(glove, size), "calibration size"
        )
        if not 0 < size[0] <= 16 * 1024 * 1024:
            raise RuntimeError("MANUS returned an invalid calibration size")
        data = self.ffi.new("unsigned char[]", size[0])
        self._check(
            self.lib.CoreSdk_GetGloveCalibration(data, size[0]), "calibration read"
        )
        return bytes(self.ffi.buffer(data))

    def node_info(self, glove):
        count = self.ffi.new("uint32_t*")
        self._check(
            self.lib.CoreSdk_GetRawSkeletonNodeCount(glove, count), "node count"
        )
        if count[0] != 25:
            raise RuntimeError("live glove must report exactly 25 anatomy nodes")
        nodes = self.ffi.new("NodeInfo[]", count[0])
        self._check(
            self.lib.CoreSdk_GetRawSkeletonNodeInfoArray(glove, nodes, count[0]),
            "node metadata",
        )
        return [
            (
                node.nodeId,
                node.parentId,
                self.enums.ChainType(node.chainType).name,
                self.enums.FingerJointType(node.fingerJointType).name,
                self.enums.Side(node.side).name,
            )
            for node in nodes
        ]

    def shutdown(self):
        if self.initialized:
            self._check(self.lib.CoreSdk_ShutDown(), "shutdown")
