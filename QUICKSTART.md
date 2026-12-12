# H2-Plus and Sharpa Wave operator quick start

Use this with a provisioned Thor, the evaluated gloves and hands, and an Ubuntu x86-64 Host PC. Thor runs XR, cameras and recording. The Host PC runs MANUS and both hands.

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

Join the trusted robot Wi-Fi on the Host PC. Thor's USB Ethernet adapter connects to the same router at `192.168.125.163`. Keep both clocks synchronized for recording. Run each command in its own terminal from the corresponding project directory.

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
