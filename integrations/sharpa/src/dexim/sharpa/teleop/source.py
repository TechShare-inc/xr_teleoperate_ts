"""Isolated Manus producer with callback freshness and anatomical validation."""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import resource
import signal
import threading
import time
from pathlib import Path

import zmq
from dexim.core.messages import HandState, SkeletonJoint, pack_data_message


def read_glove_calibration(glove):
    """Read the pinned Linux SDK C API with the GIL released during SDK calls.

    The Python package's calibration getters hold the GIL, which can deadlock
    integrated SDK callbacks. CDLL releases it and reuses the loaded SDK library.
    """
    import manus_sdk

    if getattr(manus_sdk, "__version__", None) != "3.1.1.post2":
        raise RuntimeError("local teleop requires pinned manus-sdk-python 3.1.1.post2")

    library = ctypes.CDLL(
        str(Path(manus_sdk.__file__).parent / "libManusSDK_Integrated.so")
    )
    size = ctypes.c_uint32()
    get_size = library.CoreSdk_GetGloveCalibrationSize
    get_size.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
    get_size.restype = ctypes.c_int
    code = get_size(glove, ctypes.byref(size))
    if code or not 0 < size.value <= 16 * 1024 * 1024:
        raise RuntimeError(f"glove calibration size query failed: SDK {code}")
    buffer = (ctypes.c_ubyte * size.value)()
    get_data = library.CoreSdk_GetGloveCalibration
    get_data.argtypes = [ctypes.POINTER(ctypes.c_ubyte), ctypes.c_uint32]
    get_data.restype = ctypes.c_int
    code = get_data(buffer, size.value)
    if code:
        raise RuntimeError(f"glove calibration read failed: SDK {code}")
    return bytes(buffer)


def publish_live_manus(messages, enabled, stop, ready, baseline_path, output, topic):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    from manus_sdk import ManusClient, _core

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    baseline = json.loads(Path(baseline_path).read_text())
    value = baseline["glove_id"]
    glove = int(value, 16) if isinstance(value, str) else value
    expected = [
        (n["nodeId"], n["parentId"], n["chainType"], n["fingerJointType"], n["side"])
        for n in baseline.get("node_info", [])
    ]
    expected_ids = {n[0] for n in expected} if expected else set(baseline["joint_ids"])
    client = ManusClient(mode="integrated")
    context = zmq.Context()
    publisher = context.socket(zmq.PUB)
    publisher.setsockopt(zmq.LINGER, 0)
    publisher.bind("tcp://127.0.0.1:*")
    messages.put({"endpoint": publisher.getsockopt_string(zmq.LAST_ENDPOINT)})
    lock = threading.Lock()
    latest = [0, 0.0, 0.0]
    report = {
        "scope": "live read-only Manus SDK in separate process; no Sharpa access",
        "glove_id": hex(glove),
        "mode": "integrated",
        "published_count": 0,
        "stale_callback_drops": 0,
        "samples": [],
    }

    def on_frame(metadata):
        with lock:
            latest[0] += 1
            latest[1:] = [time.time(), time.monotonic()]

    try:
        client.initialize()
        client.connect()
        discovery_deadline = time.monotonic() + 15
        while client.get_number_of_raw_skeletons() == 0:
            if time.monotonic() >= discovery_deadline:
                raise TimeoutError("glove did not produce a raw skeleton")
            time.sleep(0.01)
        report["glove_calibration_sha256"] = hashlib.sha256(
            read_glove_calibration(glove)
        ).hexdigest()
        expected_calibration = baseline.get("manus_calibration_sha256")
        if (
            expected_calibration
            and expected_calibration != report["glove_calibration_sha256"]
        ):
            raise RuntimeError("glove calibration changed; recapture neutral alignment")
        client.on_raw_skeleton_stream(on_frame)
        processed = -1
        startup_deadline = time.monotonic() + 20
        while not stop.is_set():
            with lock:
                sequence, stamp, arrival = latest.copy()
            if sequence == processed or sequence == 0:
                if not ready.is_set() and time.monotonic() > startup_deadline:
                    raise TimeoutError("live target glove did not produce skeletons")
                time.sleep(0.002)
                continue
            processed = sequence
            if time.monotonic() - arrival > 0.15:
                report["stale_callback_drops"] += 1
                continue
            for i in range(client.get_number_of_raw_skeletons()):
                if client.get_raw_skeleton_info(i).gloveId != glove:
                    continue
                nodes = client.get_raw_skeleton_data(i)
                if not ready.is_set():
                    info = _core.get_raw_skeleton_node_info(glove)
                    observed = [
                        (
                            n.nodeId,
                            n.parentId,
                            str(n.chainType),
                            str(n.fingerJointType),
                            str(n.side),
                        )
                        for n in info
                    ]
                    if (expected and observed != expected) or {
                        n[0] for n in observed
                    } != expected_ids:
                        raise RuntimeError("live glove anatomical metadata changed")
                    report["anatomical_metadata_verified"] = True
                    report["node_info"] = [
                        dict(
                            zip(
                                (
                                    "nodeId",
                                    "parentId",
                                    "chainType",
                                    "fingerJointType",
                                    "side",
                                ),
                                n,
                            )
                        )
                        for n in observed
                    ]
                joints = [
                    SkeletonJoint(
                        id=n.id,
                        position=(
                            n.transform.position.x,
                            n.transform.position.y,
                            n.transform.position.z,
                        ),
                        rotation=(
                            n.transform.rotation.w,
                            n.transform.rotation.x,
                            n.transform.rotation.y,
                            n.transform.rotation.z,
                        ),
                        scale=(1.0, 1.0, 1.0),
                    )
                    for n in nodes
                ]
                if len(joints) != 25 or {j.id for j in joints} != expected_ids:
                    raise RuntimeError("live glove joint IDs changed")
                if any(
                    not all(math.isfinite(v) for v in j.position + j.rotation)
                    or sum(v * v for v in j.rotation) == 0
                    for j in joints
                ):
                    raise RuntimeError("invalid live glove pose")
                ready.set()
                if enabled.is_set():
                    state = HandState(glove, "left", stamp, joints)
                    publisher.send_multipart(
                        pack_data_message(topic, stamp, [state.to_dict()])
                    )
                    report["published_count"] += 1
                    report["samples"].append(state.to_dict())
                    if len(report["samples"]) > 100:
                        del report["samples"][0]
                break
        report["raw_callback_count"] = latest[0]
    except Exception as exc:
        report["error"] = str(exc)
    finally:
        try:
            client.shutdown()
        except Exception as exc:
            report["shutdown_error"] = str(exc)
        publisher.close()
        context.term()
        Path(output).write_text(json.dumps(report, indent=2) + "\n")
        messages.put(
            {
                "finished": True,
                "published_count": report["published_count"],
                "error": report.get("error") or report.get("shutdown_error"),
            }
        )
