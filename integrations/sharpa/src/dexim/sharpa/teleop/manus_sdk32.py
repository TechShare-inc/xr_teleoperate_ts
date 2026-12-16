"""Integrated and remote glove input using the official MANUS 3.2 SDK."""

from __future__ import annotations

import time
from ipaddress import IPv4Address


SDK_FAMILY = "3.2"


def require_alignment_sdk(record):
    if not isinstance(record, dict) or record.get("manus_sdk") != SDK_FAMILY:
        raise ValueError(
            "MANUS 3.2 neutral alignment required. Run ./ts_teleop calibrate "
            "locally or calibrate in remote Core and run ./ts_teleop calibrate-neutral."
        )


class ManusSdk32:
    def __init__(self):
        try:
            from manus_sdk import ManusSDK, ffi, lib
            from manus_sdk.generated import _enums
        except ImportError as exc:
            raise RuntimeError(
                "MANUS 3.2 Linux SDK required. Run ./ts_teleop setup and check "
                f"WAVE_CLI in .local/teleop/host.env. Import failed: {exc}"
            ) from exc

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

    def _initialize(self, remote_ip):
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

    def start_streams(self, callbacks, on_error, *, remote_ip=None):
        self._initialize(remote_ip)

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

    def connect_for_calibration(self):
        self._initialize(None)
        self.gloves = {}

        def on_landscape(landscape):
            # Copy IDs and sides while the SDK owns the callback data.
            devices = landscape.gloveDevices
            sides = {self.enums.Side.Left: "left", self.enums.Side.Right: "right"}
            self.gloves = {
                devices.gloves[i].id: sides.get(devices.gloves[i].side)
                for i in range(devices.gloveCount)
            }

        self._check(
            self.sdk.register_landscape_callback(on_landscape),
            "glove discovery registration",
        )
        self._connect(None)

    def _calibration_command(self, glove, command, operation):
        args = self.ffi.new("GloveCalibrationArgs*", {"gloveId": glove})
        accepted = self.ffi.new("bool*")
        self._check(command(args[0], accepted), operation)
        if not accepted[0]:
            raise RuntimeError(f"MANUS rejected {operation} for glove {glove:X}")

    def begin_calibration(self, glove: int) -> int:
        args = self.ffi.new("GloveCalibrationArgs*", {"gloveId": glove})
        count = self.ffi.new("uint32_t*")
        self._check(
            self.lib.CoreSdk_GloveCalibrationGetNumberOfSteps(args[0], count),
            "calibration step count",
        )
        if not count[0]:
            raise RuntimeError(f"MANUS returned no steps for glove {glove:X}")
        self._calibration_command(
            glove, self.lib.CoreSdk_GloveCalibrationStart, "calibration start"
        )
        return count[0]

    def _step_args(self, glove, index):
        return self.ffi.new(
            "GloveCalibrationStepArgs*", {"gloveId": glove, "stepIndex": index}
        )

    def step_info(self, glove: int, index: int) -> tuple[str, str]:
        args = self._step_args(glove, index)
        data = self.ffi.new("GloveCalibrationStepData*")
        self._check(
            self.lib.CoreSdk_GloveCalibrationGetStepData(args[0], data),
            "calibration instructions",
        )
        return (
            self.ffi.string(data.title).decode("utf-8", errors="replace"),
            self.ffi.string(data.description).decode("utf-8", errors="replace"),
        )

    def run_step(self, glove: int, index: int) -> bool:
        """Return False when the operator can retry this zero-based step."""
        args = self._step_args(glove, index)
        completed = self.ffi.new("bool*")
        self._check(
            self.lib.CoreSdk_GloveCalibrationStartStep(args[0], completed),
            "calibration step",
        )
        return bool(completed[0])

    def finish_calibration(self, glove: int) -> None:
        self._calibration_command(
            glove, self.lib.CoreSdk_GloveCalibrationFinish, "calibration finish"
        )

    def cancel_calibration(self, glove: int) -> None:
        self._calibration_command(
            glove, self.lib.CoreSdk_GloveCalibrationStop, "calibration stop"
        )

    def restore_calibration(self, glove: int, data: bytes) -> None:
        if not 0 < len(data) <= 16 * 1024 * 1024:
            raise ValueError("Invalid MANUS calibration size")
        buffer = self.ffi.new("unsigned char[]", data)
        result = self.ffi.new("SetGloveCalibrationReturnCode*")
        self._check(
            self.lib.CoreSdk_SetGloveCalibration(glove, buffer, len(data), result),
            "calibration restore",
        )
        if result[0] != self.enums.SetGloveCalibrationReturnCode.Success:
            raise RuntimeError(f"MANUS rejected calibration restore (code {result[0]})")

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
