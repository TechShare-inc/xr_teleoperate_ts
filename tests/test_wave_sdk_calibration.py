"""Exercise the MANUS calibration protocol without a dongle or native SDK."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("dexim.sharpa")

from dexim.sharpa.teleop.manus_sdk32 import ManusSdk32


@pytest.fixture
def adapter():
    sdk = ManusSdk32.__new__(ManusSdk32)
    sdk.lib = Mock()
    sdk.enums = SimpleNamespace(
        SDKReturnCode=SimpleNamespace(Success=0),
        Side=SimpleNamespace(Left=1, Right=2),
        SetGloveCalibrationReturnCode=SimpleNamespace(Success=1),
    )

    def allocate(kind, initial=None):
        if kind in ("GloveCalibrationStepData*", "GloveLandscapeData*"):
            return SimpleNamespace()
        if kind == "unsigned char[]":
            return bytes(initial)
        if initial is not None:
            return [SimpleNamespace(**initial)]
        return [0]

    sdk.ffi = SimpleNamespace(new=allocate, string=bytes)
    return sdk


def output(value):
    def call(*args):
        args[-1][0] = value
        return 0

    return call


def test_calibration_steps(adapter):
    lib = adapter.lib
    lib.CoreSdk_GloveCalibrationGetNumberOfSteps.side_effect = output(3)
    lib.CoreSdk_GloveCalibrationStart.side_effect = output(True)
    assert adapter.begin_calibration(42) == 3
    assert lib.CoreSdk_GloveCalibrationStart.call_args.args[0].gloveId == 42

    def instructions(args, data):
        assert (args.gloveId, args.stepIndex) == (42, 0)
        data.title = b"Step one"
        data.description = "Hand at 90°".encode()
        return 0

    lib.CoreSdk_GloveCalibrationGetStepData.side_effect = instructions
    assert adapter.step_info(42, 0) == ("Step one", "Hand at 90°")
    step = lib.CoreSdk_GloveCalibrationStartStep
    step.side_effect = output(False)
    assert adapter.run_step(42, 0) is False
    assert step.call_args.args[0].stepIndex == 0
    step.side_effect = output(True)
    assert adapter.run_step(42, 0) is True
    lib.CoreSdk_GloveCalibrationFinish.side_effect = output(True)
    adapter.finish_calibration(42)


def test_failed_calibration(adapter):
    lib = adapter.lib
    lib.CoreSdk_GloveCalibrationGetNumberOfSteps.side_effect = output(0)
    with pytest.raises(RuntimeError, match="no steps"):
        adapter.begin_calibration(42)
    lib.CoreSdk_GloveCalibrationStart.assert_not_called()

    lib.CoreSdk_GloveCalibrationStartStep.return_value = 4
    with pytest.raises(RuntimeError, match="SDK code 4"):
        adapter.run_step(42, 1)
    lib.CoreSdk_GloveCalibrationStop.side_effect = output(False)
    with pytest.raises(RuntimeError, match="rejected calibration stop"):
        adapter.cancel_calibration(42)


def test_restore_checks_separate_calibration_status(adapter):
    restore = adapter.lib.CoreSdk_SetGloveCalibration
    restore.side_effect = output(1)
    adapter.restore_calibration(42, b"a\0b")
    assert restore.call_args.args[:3] == (42, b"a\0b", 3)
    restore.side_effect = output(3)
    with pytest.raises(RuntimeError, match="code 3"):
        adapter.restore_calibration(42, b"wrong side")


def test_calibration_discovers_gloves_without_skeletons(adapter):
    adapter.sdk = Mock()
    adapter.lib.CoreSdk_InitializeIntegrated.return_value = 0
    adapter.lib.CoreSdk_InitializeCoordinateSystemWithVUH.return_value = 0
    adapter.enums.AxisView = SimpleNamespace(XFromViewer=1)
    adapter.enums.AxisPolarity = SimpleNamespace(PositiveZ=1)
    adapter.ffi.new = Mock(return_value=Mock())
    coordinates = adapter.ffi.new.return_value
    coordinates.__getitem__ = Mock(return_value=coordinates)
    adapter._connect = Mock()
    adapter.sdk.register_landscape_callback.return_value = 0
    adapter.connect_for_calibration()
    callback = adapter.sdk.register_landscape_callback.call_args.args[0]
    devices = SimpleNamespace(gloveCount=1, gloves=[SimpleNamespace(id=42, side=2)])
    callback(SimpleNamespace(gloveDevices=devices))
    assert adapter.gloves == {42: "right"}
    adapter._connect.assert_called_once_with(None)
    adapter.sdk.register_raw_skeleton_callback.assert_not_called()
