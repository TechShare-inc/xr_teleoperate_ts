# H2-Plus and Sharpa Wave operator quick start

**Thor needs the full repository.** The internal `ts-wave-host-*.tar.gz` archive is for the Ubuntu x86-64 Host PC only. If Thor is already provisioned, skip to [Host PC setup](#first-time-on-a-host-pc) or [daily startup](#start-the-demo).

| Machine | Responsibilities | Install once |
|---|---|---|
| Thor | Relay, cameras, XR, H2 arm control, recording and replay | Full checkout with submodules, XR and camera environments |
| Host PC | MANUS gloves, Sharpa V4 retargeting and both Wave hands | Host archive or full checkout, then `./ts_teleop setup` |

## First time on Thor

Keep this checkout on the robot when switching Host PCs. Run once on Thor with Git access to the repository.

```bash
git clone -b feature/manus-sharpa-remote https://github.com/TechShare-inc/xr_teleoperate_ts.git
cd xr_teleoperate_ts
git submodule update --init --recursive
```

1. Follow sections 1.1 and 1.2 of the [README](README.md) for the XR environment, TeleImager, TeleVuer, headset certificates and Unitree SDK. Use the checkout above and skip the upstream clone. Install `pyzmq` and `msgpack` in the XR environment with `python -m pip install pyzmq msgpack`.
2. Follow [Thor camera setup](README.md#thor-camera-setup) for the separate JetPack camera environment. The camera launcher selects it automatically.
3. Confirm `ip` and `iptables` are installed and the USB Ethernet adapter has `192.168.125.163` on the robot router.

The `setup` and `doctor` commands are Host PC tools. Thor needs neither the MANUS nor the Sharpa SDKs.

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

Join the trusted robot Wi-Fi on the Host PC. Thor's USB Ethernet adapter connects to the same router at `192.168.125.163`. Keep both clocks synchronized for recording. Run each command in its own terminal. On Thor, start in `xr_teleoperate_ts/` and activate the XR environment in the XR terminal. On the Host PC, start in `ts-wave-host/` or the checkout root.

| Where | Command | Wait for |
|---|---|---|
| Thor | `sudo ./ts_teleop relay` | Listening for a Host PC |
| Host PC | `./ts_teleop wave` | Wave ready in standby |
| Thor | `./ts_teleop camera` | Head and both wrists ready |
| Thor, XR environment | `./ts_teleop xr --record --task-name demo` | XR start prompt |

Open the Thor XR page on the headset and confirm live video and controller tracking. Use the [headset setup](README.md#thor-camera-setup) if the camera address differs. Clear the work area and have the robot stop control within reach.

In the **Thor XR terminal**, press **r** to start motion, **s** to start recording, **s** again to save, and **q** to exit to standby. Episodes are under `teleop/utils/data/demo/` on Thor. Restart just XR for another session. To shut down, quit XR, then press Ctrl-C in Wave, camera and finally relay.

## If startup fails

Run `./ts_teleop doctor` on the Host PC with the relay running. It checks tools, configuration, USB permissions and the relay TCP port without moving hardware or changing routes. It cannot verify the license or hand readiness. After a Wi-Fi address change, restart Wave and XR. Leave the automatic relay running.
