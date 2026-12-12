"""Capture and persist an operator's neutral input basis without hand motion."""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import tempfile
import time
from pathlib import Path

from dexim.core.messages import HandState

from dexim.sharpa.node.alignment import neutral_direction, neutral_rotation
from dexim.sharpa.node.normalize import normalize_hand_state
from dexim.sharpa.node.retargeter import NativeSolver
from dexim.sharpa.teleop.source import publish_live_manus


def alignment_record(config, source_report, solver):
    nodes = {n["nodeId"]: n for n in source_report["node_info"]}
    expected = [("Hand", "Invalid")]
    expected.extend(
        ("FingerThumb", joint) for joint in ("Metacarpal", "Proximal", "Distal", "Tip")
    )
    for finger in ("Index", "Middle", "Ring", "Pinky"):
        expected.extend(
            ("Finger" + finger, joint)
            for joint in ("Metacarpal", "Proximal", "Intermediate", "Distal", "Tip")
        )
    for joint_id, (chain, joint) in zip(config.sharpa.retargeting.joint_ids, expected):
        node = nodes[joint_id]
        if (
            node["chainType"].split(".")[-1] != chain
            or node["fingerJointType"].split(".")[-1] != joint
            or (
                chain != "Hand"
                and node["side"].split(".")[-1].lower() != config.sharpa.side
            )
        ):
            raise ValueError("configured 25-point order does not match SDK anatomy")
    frames = [
        normalize_hand_state(HandState.from_dict(s), config.sharpa)
        for s in source_report["samples"]
    ]
    record = {
        "schema_version": 1,
        "glove_id": config.sharpa.get_glove_id(),
        "side": config.sharpa.side,
        "joint_ids": config.sharpa.retargeting.joint_ids,
        "optimizer_asset_manifest": solver.asset_manifest,
        "manus_sdk": source_report["manus_sdk"],
        "manus_calibration_sha256": source_report["glove_calibration_sha256"],
        "node_info": source_report["node_info"],
        "captured_at": time.time(),
        "frame_count": len(frames),
    }
    if config.sharpa.retargeting.backend == "vector":
        neutral_direction(frames)  # Require a complete, straight, stationary capture.
        rotation, record["vector_scales"] = solver.calibrate(frames)
        record["method"] = "neutral glove palm aligned to the Wave URDF palm"
    else:
        rotation = neutral_rotation(frames)
        record["method"] = (
            "flat neutral index/middle/ring proximal direction to model +Z"
        )
    record["rotation_wxyz"] = rotation.as_quat()[[3, 0, 1, 2]].tolist()
    return record


def capture_alignment(config, output):
    retargeting = config.sharpa.retargeting
    if retargeting.backend == "vector":
        from dexim.sharpa.node.vector_solver import VectorSolver

        solver = VectorSolver(config.sharpa.side, retargeting.assets_dir)
    else:
        solver = NativeSolver(config.sharpa.side, retargeting.assets_dir)
    context = mp.get_context("spawn")
    messages = context.Queue()
    enabled, stop, ready = (context.Event() for _ in range(3))
    with tempfile.TemporaryDirectory(prefix="sharpa-neutral-") as temporary:
        baseline = Path(temporary) / "mapping.json"
        baseline.write_text(
            json.dumps(
                {
                    "neutral_alignment": str(Path(output).resolve()),
                    "glove_id": config.sharpa.get_glove_id(),
                    "side": config.sharpa.side,
                    "joint_ids": config.sharpa.retargeting.joint_ids,
                }
            )
        )
        report = Path(temporary) / "source.json"
        producer = context.Process(
            target=publish_live_manus,
            args=(
                messages,
                enabled,
                stop,
                ready,
                str(baseline),
                str(report),
                "neutral",
            ),
            daemon=True,
        )
        producer.start()
        try:
            messages.get(timeout=5)
            deadline = time.monotonic() + 22
            while not ready.wait(0.1):
                if not producer.is_alive():
                    break  # Surface the SDK error from the source report below.
                if time.monotonic() >= deadline:
                    raise TimeoutError("glove stream did not become ready")
            else:
                enabled.set()
                time.sleep(2)
        finally:
            stop.set()
            producer.join(5)
            if producer.is_alive():
                producer.terminate()
                producer.join(2)
        source = json.loads(report.read_text()) if report.exists() else {}
        if (
            producer.exitcode != 0
            or source.get("error")
            or source.get("shutdown_error")
        ):
            raise RuntimeError(source.get("error", "neutral capture failed"))
        result = alignment_record(config, source, solver)
        path = Path(output).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = path.with_suffix(path.suffix + ".tmp")
        temporary_path.write_text(json.dumps(result, indent=2) + "\n")
        os.replace(temporary_path, path)
        return result
