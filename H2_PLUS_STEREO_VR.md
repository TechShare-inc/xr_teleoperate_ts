# Live H2-Plus stereo video in immersive XR

## Implementation status

The [operator guide](QUICKSTART.md#h2-plus-stereo-vr) covers the opt-in dual Argus implementation. Two synthetic GStreamer sources exercised the side-by-side BGR and JPEG paths offline. The robot and headset trials below remain open. This version assumes two independent sources, uses a common pipeline clock and accepts optional rectification maps. It does not provide hardware triggering, derive calibration or handle a single pre-packed camera source. A sustained stall stops capture and requires a service restart. The headset can retain a frozen frame.

## Original design

Capture both head views on Jetson Thor and send one synchronized side-by-side frame through the existing head WebRTC track. Keep the current monocular profile as the default. Enable stereo in the camera service so XR, recording and diagnostics agree on the frame layout. The Wave host and wrist camera streams need no new video connections.

This delivers a live stereoscopic camera plane in immersive mode. It does not provide a panoramic view or change the camera viewpoint when the operator moves.

## Evidence and unknowns

- [Unitree's H2 Plus specifications](https://www.unitree.com/H2plus/) identify a binocular head camera. The physical robot's sensor IDs, eye order, synchronization and calibration still need confirmation on Thor.
- [The Thor profile](teleop/teleimager/cam_config_server.yaml) opens Argus sensor 0 at 1920×1080 and publishes 1280×720 at 30 fps. [GStreamerCamera](teleop/teleimager/src/teleimager/image_server.py) opens one source and publishes its BGR frame to WebRTC and JPEG to ZMQ. The Isaac Sim camera has separate binocular logic. Flipping the flag alone would send opposite halves of one view to the two eyes.
- [XR startup](teleop/teleop_hand_and_arm.py) already passes the server's binocular flag and image shape into TeleVuer. [Pinned TeleVuer source](https://github.com/unitreerobotics/televuer/blob/766de45e74373ae0ea66321d942ce538385655a5/src/televuer/televuer.py) computes aspect from half the packed width and selects a stereo-left-right WebRTC plane. The local frame path also splits the image by eye when WebRTC is disabled. Verify the installed build on Thor. The local submodule was empty during research.

## Implementation sequence

### 1. Prove the camera interface on Thor

Exit XR, stop the camera service and use a capture-only probe with robot motion disabled. Enumerate Argus modes and inspect the uncropped output. Cover each lens separately to identify the eye mapping. Check simultaneous capture with both wrists running. Save a short sample with frame counters and capture timestamps.

- If a single source already contains both views, verify its packing and preserve both halves through scaling.
- If the eyes are separate, verify simultaneous access, common exposure timing and a shared timestamp domain. Prefer a synchronized driver or Argus capture session. [NVIDIA's syncStereo sample](https://docs.nvidia.com/jetson/archives/r35.4.1/ReleaseNotes/Jetson_Linux_Release_Notes_r35.4.1.pdf#page=6) is a reference for investigation. Confirm support on the installed Thor stack.
- If only one eye is accessible, obtain the H2-Plus driver or vendor interface before enabling stereo. Do not infer the second sensor ID from the wrist device numbers.

Locate factory intrinsics, distortion parameters and the transform between eyes. Check a grid at working distances for vertical disparity and lens distortion. If the feed is raw, rectify using calibration for the actual capture mode, then crop both views to a common valid area and scale consistently. Avoid rectifying twice.

### 2. Add opt-in stereo capture to TeleImager

In the camera YAML, use the existing head binocular flag and explicit ordered left/right sensor IDs for dual sources. Validate distinct IDs, compatible modes and available calibration at startup. Keep existing mono configuration valid. For packed input, document the verified source layout separately.

Resolve presets in per-eye units before advertising the combined image shape. The following are proposed outputs assuming 1920×1080 per eye. YAML stores height first.

| Preset | Per eye | Published image_shape |
| --- | --- | --- |
| Low, first trial | 960×540 | [540, 1920] |
| Balanced | 1280×720 | [720, 2560] |
| Native, subject to throughput | 1920×1080 | [1080, 3840] |

In image_server.py, update apply_camera_preset and camera construction together. For dual sources, pair by hardware sequence or comparable capture timestamps. Independent pipeline timestamps need a verified common origin. Use bounded queues, drop unmatched older frames and report skew, drops and last valid pair age. Never reuse one eye with a fresh counterpart.

Pack left then right horizontally in one contiguous BGR frame. Feed that same pair into the existing WebRTC and ZMQ writers. Signal readiness only after a valid pair. On sustained loss of either eye, expire the stream, surface a visible error and require fresh pairs for recovery. Test that repeated cached frames cannot satisfy liveness checks. Release both sources on partial startup failure and shutdown.

### 3. Verify display and recording

Use the existing immersive display mode and head offer endpoint. First inject a labeled test pair with distinct colors, circles and matching frame numbers. Check each eye separately in the headset, then repeat with the physical lens-cover test. Confirm correct aspect, orientation and depth ordering at arm's reach. A desktop preview alone cannot verify eye routing.

Keep the existing recording_images mapping for stereo episodes with both wrists. Head left and right use color_0 and color_1 with a shared timestamp. Wrists use color_2 and color_3. Extract the mapping into a dependency-light helper shared with [check_recording.py](teleop/check_recording.py), which previously saved three JPEG streams and skipped stereo splitting. Update [replay labels](teleop/utils/replay_browser.py) and document the channel order in episode metadata. Preserve legacy three-view episodes.

### 4. Test before rollout

- Extend [TeleImager tests](tests/test_teleimager.py) with synthetic pairs covering eye order, preset dimensions, skew boundaries, missing eyes, stream stalls, cleanup and unchanged mono behavior. Test four-view recording and timestamps alongside existing recording tests.
- Extend `./ts_teleop camera --check` to validate multiple consecutive pairs and print eye mapping, dimensions, rate and skew. The stereo check now waits for 30 pairs.
- Benchmark mono and stereo on the same network with both wrists, headset and recording active. Start low. The Jetson WebRTC encoder uses single-threaded software libx264. Measure delivered headset fps, capture-to-display latency, CPU, dropped pairs and recording backlog before promoting balanced or native.
- Proposed initial gates for a 10-minute stationary trial are at least 29 delivered fps on average, p95 inter-eye capture skew at most 5 ms, p95 display latency within one 30 fps frame of mono, and no growing queues or missing recorded views. Validate timing with a moving target and a visible clock. Confirm acceptable alignment and comfort separately. These targets are provisional and unmeasured.
- Document the verified profile and headset in [QUICKSTART.md](QUICKSTART.md). For rollback, exit XR, restore the original mono camera settings, run `./ts_teleop doctor thor --restart camera` and reopen XR so it reads the restored dimensions.
