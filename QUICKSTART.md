# H2-Plus and Sharpa Wave operator quick start

**Thor needs the full repository.** The internal `ts-wave-host-*.tar.gz` archive is for the Ubuntu x86-64 Host PC only. If Thor is already provisioned, skip to [Host PC setup](#first-time-on-a-host-pc) or [daily startup](#start-the-demo).

| Machine | Responsibilities | Install once |
|---|---|---|
| Thor | Relay, cameras, XR, H2 arm control, recording and replay | Full checkout with submodules, XR and camera environments |
| Host PC | MANUS gloves, Sharpa V4 retargeting and both Wave hands | Host archive or full checkout, then `./ts_teleop setup` |

## First time on Thor

Keep this checkout on the robot when switching Host PCs. Run once on JetPack as your normal user with internet and Git access. Setup uses sudo only for missing system packages.

```bash
git clone -b feature/manus-sharpa-remote https://github.com/TechShare-inc/xr_teleoperate_ts.git
cd xr_teleoperate_ts
./ts_teleop setup thor
./ts_teleop doctor thor
```

Setup prepares TeleVuer, Unitree DDS, XR and the JetPack camera environment. It reuses your XR certificate pair or generates a self-signed pair for `192.168.123.164`. For a different headset-facing address or existing Python environments, see [Thor settings](README.md#thor-camera-setup) before setup. Complete headset certificate trust on the headset.

Confirm Thor's USB Ethernet adapter has `192.168.125.163` on the robot router. The doctor reports `WAIT` for offline devices or services. Resolve `FAIL` entries before the demo. Setup leaves networking and service startup to the operator.

## First time on a Host PC

Use internet access for installation. Install curl, NetworkManager and either uv or Python 3.10 with venv. Complete the [MANUS Linux USB and licensing steps](https://docs.manus-meta.com/3.2.0/Plugins/SDK/Linux/). Connect the receiver and SDK license key.

If you received the internal Host PC archive, extract it into a fresh directory. Use the filename you received.

```bash
tar -xzf ~/Downloads/ts-wave-host-*.tar.gz
cd ts-wave-host
```

If you have a [source checkout](README.md#h2-plus-dual-hand-quick-start), start in its root instead. Run the following once. Put on both powered gloves before calibration and follow the prompts.

```bash
./ts_teleop setup
./ts_teleop calibrate
./ts_teleop check
```

Expect both hands to report valid. Keep the directory in place. Recalibrate when the operator or gloves change.

## Start the demo

Join the trusted robot Wi-Fi on the Host PC. Thor's USB Ethernet adapter connects to the same router at `192.168.125.163`. Keep both clocks synchronized for recording. Run each command in its own terminal. On Thor, start in `xr_teleoperate_ts/`. The launcher selects both Python environments automatically. On the Host PC, start in `ts-wave-host/` or the checkout root.

**Launching XR moves the H2 arms to standby immediately, before you press r.** Clear the workspace and have the robot stop control within reach before starting XR.

| Where | Command | Wait for |
|---|---|---|
| Thor | `sudo ./ts_teleop relay` | Listening for a Host PC |
| Host PC | `./ts_teleop wave` | Wave ready in standby |
| Thor | `./ts_teleop camera` | Head and both wrists ready |
| Thor | `./ts_teleop xr --record --task-name demo` | XR start prompt |

Open the Thor XR page on the headset and confirm live video and controller tracking. Use the [headset setup](README.md#thor-camera-setup) if the camera address differs.

In the **Thor XR terminal**, press **r** to start tracking, **s** to start recording, **s** again to save, and **q** to stop. On normal exit, the arms return home once both Wave hands confirm standby. Episodes are under `teleop/utils/data/demo/` on Thor. Restart just XR for another session. To shut down, quit XR, then press Ctrl-C in Wave, camera and finally relay.

### Optional open-hand motion

With both machines updated, append `--wave-neutral` to the Thor XR command. Keep both hands clear. On **r**, the controller commands Sharpa's open pose (all 22 targets at zero radians) before following the gloves. On normal **q** during tracking, it commands the same pose before disabling. The velocity limits still apply. SDK acknowledgement confirms the target, not the final physical position. Registration, replay, faults and lost connections never request this return.

## Check recording without motion

With only the camera service running, use `./ts_teleop check-recording` on Thor. It writes five seconds of three-camera JPEGs at 30 Hz to a temporary folder on the episode filesystem, checks the saved images, and removes the test files. It does not connect to the robot or Wave.

## If startup fails

Run `./ts_teleop doctor` on the Host PC with the relay running. It checks tools, configuration, USB permissions and the relay TCP port without moving hardware or changing routes. It cannot verify the license or hand readiness. After a Wi-Fi address change, restart Wave and XR. Leave the automatic relay running.

For a Wave readiness error, stop XR and Wave, leave the Thor relay running and run `./ts_teleop wave-status` on the Host PC. It uses the usual relay and temporary routes, reads both hands without motor commands, and reports SDK faults and joint limits in radians. The last column shows signed deviations in degrees. A nonzero exit means the snapshot failed or a hand was enabled, unready, reporting faults or outside its limits. Resolve the reported condition before retrying. Neutral positioning does not clear faults or recalibrate the device.
