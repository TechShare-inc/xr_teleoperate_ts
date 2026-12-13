# H2-Plus stereo VR command cheatsheet

Run commands from the checkout root on **Thor** unless marked **Host PC**. This experimental mode needs two independent Argus head sensors. See [setup and calibration](QUICKSTART.md#h2-plus-stereo-vr) for prerequisites.

## First use or changed cameras

Exit XR. Stop any foreground camera process with Ctrl+C. Run each command after the previous one succeeds.

```bash
./ts_teleop doctor thor
./ts_teleop camera stop
./ts_teleop camera setup-stereo
```

Doctor initializes the cameras after reboot. Setup needs exclusive access, so stop the managed camera service before probing. In a bright, still scene, leave both lenses uncovered. When prompted, cover **the robot’s left lens** (your right when facing it). Uncover it when prompted. Allow 45 seconds for both changes.

Setup tests IDs 0 and 1, checks 30 matched pairs and both wrists, then saves the order in `.local/teleop/stereo-sensors.json`. A failed setup leaves any previous mapping in place.

## Verify video before launching XR

```bash
cat .local/teleop/stereo-sensors.json
./ts_teleop doctor thor
./ts_teleop doctor thor --status
./ts_teleop check-recording
```

The file lists **[left, right]**. Expect four recorded views in order — head left, head right, left wrist, right wrist. Open `https://THOR_IP:60001/` using Thor’s headset-facing IP. Cover each lens separately to check the matching half. Check alignment and moving objects for timing differences. The default 5 ms limit measures pipeline timestamps only.

## Daily launch with MANUS and Wave

**XR can move the arms before Space.** Confirm WBC is active, clear the workspace and keep the robot stop control within reach. Follow the [startup procedure](QUICKSTART.md#start-the-demo).

| Order | Machine | Command |
|---|---|---|
| 1 | Thor | `./ts_teleop doctor thor` |
| 2 | Host PC | `./ts_teleop wave` |
| 3 | Thor | `./ts_teleop xr --display-mode immersive` |

Skip services already running. For recording, replace step 3 with `./ts_teleop xr --display-mode immersive --record --task-name stereo_demo`. Verify each eye in VR before tracking. Press **Q** to exit XR if either view freezes. Cameras and relay stay running after Q.

## Troubleshooting on Thor

Exit XR before changing camera settings. Stop managed capture with `./ts_teleop camera stop` before probing or launching a foreground camera. Replace ID placeholders with numbers.

| Goal | Command |
|---|---|
| Test another pair in either order | `./ts_teleop camera setup-stereo --candidates A B` |
| Check the saved order at 960×540 per eye | `./ts_teleop camera --preset low --check` |
| Override the order for one check | `./ts_teleop camera --stereo-sensors LEFT_ID RIGHT_ID --check` |
| Stream at low resolution in the foreground | `./ts_teleop camera --preset low` |
| Restart managed capture after a change | `./ts_teleop doctor thor --restart camera` |

To restore the default mono profile, stop foreground capture and run the following. If you manually enabled stereo in the [camera YAML](teleop/teleimager/cam_config_server.yaml), set `head_camera.binocular` back to `false` first.

```bash
./ts_teleop camera setup-stereo --reset
./ts_teleop doctor thor --restart camera
```
