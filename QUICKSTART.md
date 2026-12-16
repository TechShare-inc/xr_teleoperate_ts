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

Both integrated and remote glove input require MANUS 3.2. When upgrading, remove any old `WAVE_CLI` override in `.local/teleop/host.env` and recapture both neutral files. For [remote MANUS Core](integrations/sharpa/README.md#wireless-glove-through-manus-core-on-windows), calibrate in Core and replace the calibration command above with `./ts_teleop calibrate-neutral`.

Expect both hands to report valid. Keep the directory in place. Recalibrate when the operator or gloves change.

## Start the demo

**After every Thor reboot**, run `./ts_teleop doctor thor` as the usual operator. It runs `bash ~/techshare_ws/camera_init.sh` once per boot and checks the wrist capture formats on every run. For the H2-Plus profile, doctor corrects a 1280×720 default to 1920×1536 UYVY and verifies the result. Stop the camera service first if a format needs correction. The script is provided on Thor. A failed initialization can be retried with the same command. Wait for both wrist checks to show `OK`. Doctor starts missing cameras and the relay. Enter your sudo password if prompted for the relay. The Wave host can show `WAIT` until you start Wave.

**Confirm the robot’s whole-body controller (WBC) is active before launching.** Physical H2 XR and replay default to `--motion` and use `rt/arm_sdk`. If the robot is still in debug mode, restore the normal controller using your site procedure first. XR and replay never select or release a robot mode.

Join the trusted robot Wi-Fi on the Host PC. Thor's USB Ethernet adapter connects to the same router at `192.168.125.163`. Keep both clocks synchronized for recording. Use one terminal per machine. Start in the checkout root on Thor and in `ts-wave-host/` or the checkout root on the Host PC.

**Launching XR moves the H2 arms to standby during XR initialization, before you press Space.** Clear the workspace and have the robot stop control within reach before starting.

| Step | Where | Command | Wait for |
|---|---|---|---|
| 1 | Thor | `./ts_teleop doctor thor` | Camera ready and relay listening |
| 2 | Host PC | `./ts_teleop wave` | Wave ready in standby |
| 3 | Thor | `./ts_teleop xr --record --task-name demo` | XR standby |

Run these commands as your usual user. Skip the first two steps while those services are already running. XR waits up to 90 seconds for the Wave service. The cameras and relay run in the background. Use the Thor terminal for XR controls once its standby prompt appears. Omit `--record` for tracking alone.

Open the Thor XR page on the headset and confirm live video and controller tracking. Use the [headset setup](README.md#thor-camera-setup) if the camera address differs.

### Experimental H2 walking

**Hardware validation is pending.** Use an approved supervised test area, fall protection and a separate operator with the robot stop control. Begin stationary. Confirm the H2-Plus firmware supports simultaneous walking and arm SDK control in the selected regular gait. Running is unsupported. Neither an active WBC nor FSM 4 or 703 proves gait compatibility. XR checks the initial FSM repeatedly and ends the session if it changes or cannot be read. Select the intended mode before launch. Both walking options command only the 14 arm joints through the arm SDK and leave the legs, waist and head to the WBC.

Use the usual Thor doctor and Host PC Wave steps above. Choose one Thor XR command. Omit `--record --task-name walk` for tracking alone.

```bash
./ts_teleop xr --r3
./ts_teleop xr --locomotion --walk-speed 0.10 --turn-speed 0.15 --record --task-name walk
```

- **R3 first.** A second operator controls walking. XR only monitors the H2 mode and controls the upper body. **XR pause, exit and tracking loss cannot stop R3 motion.** The R3 operator must bring the robot to rest before starting XR, pausing, homing or exiting.
- **XR joysticks.** Wait for tracking, center both sticks and release right B. Hold right B and use the left stick for forward, backward and sideways motion and the right stick for turning. Release B to request zero velocity. Use one driving source at a time. Press **?** in the Wave terminal to see the FSM, readiness and last requested velocity.
- **Stopping.** Space pauses, H returns to standby, and Q or right A exits. XR requests zero velocity before handling those transitions. Confirm the robot has stopped before homing or exiting. Pressing both sticks while tracking requests damping and ends the session. Damping can cause a fall. Keep the independent robot stop available.
- **Signal loss.** Velocity requests expire after 150 ms on firmware honoring the SDK duration. A gap of 150 ms requires centered sticks and B released again. This monitors controller events only. Video loss or a headset sending repeated stale values may go undetected.
- **Limits.** Defaults are 0.10 m/s planar and 0.15 rad/s yaw, each configurable up to 0.30. Walking requires physical H2 motion control and excludes tabletop. XR steering requires controller input.

**Validation sequence.** Verify stationary arm and finger tracking first. With supervision, check R3 walking and stopping before trying XR walking. Check B release, pause, resume with B held, controller loss, recording, and exit at low speed. Stop testing on unexpected movement, loss of balance, or RPC errors. Verify the firmware honors short command durations independently before relying on them.

**Recording.** Frames include H2 motor positions in H2 joint index order and FSM in `states.body`. XR steering adds the requested forward, lateral and yaw velocity and Unix command time in `actions.body`. The timestamp is null before the first request. R3 commands are external and leave this object empty. Optionally append `--odom-topic rt/YOUR_TOPIC` with a verified Unitree Go `SportModeState_` source. Position, velocity, roll/pitch/yaw and receipt time appear under `states.body.odometry`, with null for missing or stale samples. Replay continues to drive only the arms and selected hands. It never reproduces the walking path.

### Tabletop demonstrations with MANUS and Wave

Prepare the H2-Plus in its normal standing mode with WBC active. Clear the arms and head before launch. On Thor run

```bash
./ts_teleop xr --tabletop --head-pitch-deg 15 --network-interface eth10 \
  --headless --record --task-name manus_wave_demo
```

Start `./ts_teleop wave` on the Host PC when the relay is listening. The default XR controllers track the arms and MANUS controls the fingers. The WBC manages stance. Tabletop sends no walking, leg or waist targets and rejects `--debug` and `--locomotion`.

**The arms and head move during startup, before Space.** Head yaw centers and pitch moves down from neutral to the requested angle (default 15°, range 0–45°). Check the measured angles in the terminal and confirm the table view in VR before starting. To adjust the angle, exit with **Q** and relaunch with a different pitch. **Space** to pause and **H** to return the arms home both keep the table view. On normal **Q** exit XR requests the original head pose before releasing control to the WBC.

Recordings include measured `states.head.qpos` and commanded `actions.head.qpos` in [pitch, yaw] order in radians. The requested angle is in `info.tabletop.head_pitch_deg`. Replay continues to use only the arm and hand actions.

### Direct XR on Thor without a Host PC

Complete [direct Wave SDK setup](README.md#direct-xr-control-of-sharpa-on-h2) once. For this mode, skip the two-machine launch above. The arms move to standby at launch. Choose one command.

| Input | Thor command |
|---|---|
| Controller triggers | `./ts_teleop xr --ee sharpa --record --task-name demo` |
| Headset hand tracking | `./ts_teleop xr --ee sharpa --input-mode hand --record --task-name demo` |

Direct XR uses the local Wave SDK and only requires the camera service. To start cameras alone without sudo, run `./ts_teleop doctor thor --restart camera` before launching XR. Use the keys below. Full physical replay of these recordings still uses the Host PC and relay.

### What happens before standby

Physical H2 startup requires a live camera server and fresh frames on enabled ZMQ streams. Direct XR also waits for the selected Wave hands to connect and pass their initial joint checks. Before creating the arm controller in `--motion`, XR and replay check the active controller and read the H2 state (FSM). A controller name such as `ai` can also appear in damping.

- **FSM 1 (Damping)** or another unsupported state shows `[WAIT]`. Use the H2 remote and your site's normal standing procedure to reach **FSM 4 (StandUp)**, verified on H2-Plus. Press **Q** to cancel while waiting.
- **FSM 4 or 703** allows arm control. [Unitree’s H2 example](https://github.com/unitreerobotics/unitree_sdk2_python/blob/master/example/h2/high_level/h2_arm_sdk_dds_example.py) also accepts 703, which we have not tested on this robot. These checks do not verify balance.
- **Keep clear during the wait.** XR automatically proceeds toward the arm standby pose when ready. Replay waits for a fresh **Space** press after an FSM delay.

On exit, the application releases its arm command weight and closes DDS. H2 controller input drives the arms and hands by default. Joystick walking and the two-stick damping shortcut require explicit `--locomotion`.

For low-level testing only, `--debug` requires the operator to have already selected debug mode. There is no WBC handoff or continued arm hold after exit in that mode.

On Jetson the camera process uses the available CPU cores by default. For camera troubleshooting run `./ts_teleop camera` separately. A GStreamer timeout reports the affected camera and wrist warmup progress. Use `./ts_teleop camera --affinity` to test the previous CPU 0–2 setting.

### Manage Thor services

**Q closes XR and leaves both services running.** Start another session with `./ts_teleop xr` and your usual options. Leave Wave open on the Host PC while it remains registered.

| Command on Thor | Effect |
|---|---|
| `./ts_teleop doctor thor --status` | Show readiness, managed PIDs, camera log path and relay journal command. |
| `./ts_teleop doctor thor --check` | Check the environment and devices without initializing cameras or starting services. |
| `./ts_teleop doctor thor --restart camera` | Restart cameras after changing settings. |
| `./ts_teleop doctor thor --restart relay` | Restart the relay. Reconnect Wave afterwards. |
| `./ts_teleop doctor thor --stop` | Stop both managed services after your last session. |

Exit XR before starting, stopping or restarting services. Use the same checkout and operator account. Both `--stop` and `--restart` accept `camera`, `relay` or `all` (default). `./ts_teleop camera stop` remains an alias for `./ts_teleop doctor thor --stop camera`. Stop manually launched services with Ctrl+C in their own terminals.

### H2-Plus stereo VR

[Open the stereo command cheatsheet](STEREO_CHEATSHEET.md) for setup, daily launch and rollback.

This experimental mode requires two independently accessible Argus head sensors on Thor. After the normal post-boot camera initialization, run the guided setup once per robot. No display or saved photos are required.

1. Exit XR and stop managed cameras with `./ts_teleop camera stop`. Stop manually launched cameras in their own terminal.
2. Run `./ts_teleop camera setup-stereo` in a well-lit, stationary scene. Leave both lenses uncovered at first. When prompted, cover only the **robot's left lens** (on your right when facing the robot) with an opaque card. Remove the card when prompted. The check has 45 seconds to detect both changes. It tests Argus IDs 0 and 1 in either order, checks the ordered pair with both wrists, then saves only the IDs in `.local/teleop/stereo-sensors.json`. A failed check preserves existing settings. Start cameras with `./ts_teleop camera` or use the normal doctor-managed startup.
3. Check the log for the left/right IDs, pair rate, peak accepted timestamp skew and drops. Startup requires 30 matched pairs. The default limit is 5 ms of GStreamer running time. This checks presentation timestamps only. Confirm exposure timing with a moving target. After startup a second without a valid pair stops the camera service. A headset may retain the last frame. Exit XR if either view freezes.
4. With only cameras running, open the head preview at `https://THOR_IP:60001/` using the headset-facing Thor IP. Cover each lens separately and check the correct half goes dark. Check alignment on a grid at working distance. For distorted or misaligned feeds supply calibrated maps before using VR. Optionally run `./ts_teleop check-recording` in another terminal to verify both eyes and both wrists.
5. Follow the normal XR startup procedure with `--display-mode immersive` (default). Check each eye independently before tracking. Low uses 960×540 per eye, balanced uses 1280×720. Validate headset performance under recording load before increasing resolution.

If Thor uses a different pair, pass `--candidates A B` to `camera setup-stereo` with two numeric Argus IDs in either order. Linux video device numbers may differ. If the driver exposes only a single packed stream, leave this mode off. Re-run setup after hardware or driver changes. The saved order applies to foreground and doctor-managed launches in this checkout. Explicit `camera --stereo-sensors LEFT_ID RIGHT_ID` overrides it for one run.

For manual configuration without a saved mapping, edit [the head camera YAML](teleop/teleimager/cam_config_server.yaml). Set `binocular: true` and `stereo_sensors` to the ordered list of two IDs. Keep all YAML dimensions per eye. Optional `rectification_maps` accepts an absolute path to a NumPy NPZ file with `left` and `right` float32 arrays shaped `(eye_height, eye_width, 2)`. Each output pixel maps to an (x, y) source coordinate in the scaled eye image. Use maps for the selected preset, crop and sensor order. Without maps the service passes each view through unchanged.

Exit XR before switching profiles. Stop a foreground launch with Ctrl+C. To restore mono, run `./ts_teleop camera setup-stereo --reset`, set `binocular: false` if you changed the YAML, then run `./ts_teleop doctor thor --restart camera` and reopen XR.

### Recover a stalled head camera

Stop XR and camera applications first. Check with other operators because restarting Argus affects every camera client on Thor. Run these commands as your normal user.

- `./ts_teleop camera --check` tests capture without restarting anything. It waits for a usable frame from every enabled camera (30 pairs for stereo), including wrist warmup, then closes the cameras. It does not start XR or stream video.
- `./ts_teleop camera recover` checks the camera service port, Argus socket connections and video device owners. If clear, it uses sudo to restart `nvargus-daemon` and runs the same capture check. It leaves camera applications stopped.

If recovery reports an active client, close it normally. If the daemon restarts but capture fails, review the printed Argus journal and check `sudo journalctl -k -b --since "5 minutes ago" --no-pager` for capture or sensor errors. Keep XR stopped until capture passes. A successful capture check verifies startup only.

### Thor keyboard controls

For remote MANUS, update both machines and restart the Host PC Wave service before using the new controls. Launching XR moves the H2 arms to standby. Keep clear of the robot.

| Key | Action in the Thor XR terminal |
|---|---|
| **Space** | Start tracking. Press again to save any active episode and hold the arm pose and hand targets. Press again to resume following live input. |
| **R** | While tracking with `--record`, start an episode or stop and save it. Tracking continues. |
| **H** | Save any active episode, disable the hands and return the arms home. XR stays open. Press **Space** to start again. |
| **Q** | Save any active episode, return to standby and close XR. Cameras and relay keep running. |
| **?** | Show controls, tracking state and recording status. |

On startup and resume, XR waits for a new headset motion event and blends the held pose toward live targets. The default is one second. Append `--blend-seconds 2` to the Thor XR command for a slower transition. Joint velocity limits can extend it. Wait for **Tracking active** before pressing **R**. **H** and **Q** remain available during synchronization. During homing, **Q** exits after the return completes.

Pause keeps the motors enabled. Match your pose to the robot before resuming. **H** and **Q** can move the arms and release a grasp. The arms return home only after both hands confirm standby. A lost session or unconfirmed stop skips the return.

Wait for the saved frame count and file path before starting another episode. Episodes are under `teleop/utils/data/demo/` on Thor. Use **H** between runs to keep the session open. Use **Q** for normal shutdown. Ctrl+C interrupts XR and can skip homing. Use `./ts_teleop doctor thor --status` to locate logs.

For manual startup, stop managed services first, then run `sudo ./ts_teleop relay`, `./ts_teleop camera` and `./ts_teleop xr --record --task-name demo` in individual Thor terminals. Start Wave on the Host PC once the relay listens. In this mode **Q** closes only XR. Stop Wave, camera and relay with Ctrl+C when finished. IPC clients retain their existing start, recording toggle and stop commands.

### Optional open-hand motion

For remote MANUS only, append `--wave-neutral` to the Thor XR command to request Sharpa's open pose (22 zero-radian targets) when starting from standby and before disabling on a normal **H** or **Q**. Pause and resume skip this motion. Velocity limits still apply. SDK acknowledgement confirms the target only. Registration, replay, faults and lost connections skip this return.

## Archive a recorded task

After saving the last episode, run `./ts_teleop record zip demo` to create `teleop/utils/data/demo.zip`. Extract it into a recordings folder to restore `demo/episode_*/` for replay. The original task stays in place.

```bash
./ts_teleop record zip "pick cube"
./ts_teleop record zip demo --data-dir /mnt/data -o /tmp/demo.zip
./ts_teleop record zip demo --force
```

After a successful export, the command prints an `scp` example with the ZIP path. Replace `user@host:/path/` with your destination and run it on the recording machine to send the file.

Relative paths use your current directory. Choose an existing output directory outside the task. Use `--force` to replace an existing ZIP. The command checks for unfinished or empty episodes and missing media. Keep the task unchanged until archiving finishes. No running XR or camera services are required.

## Replay an episode on Thor

On Thor, open the recording browser in an interactive terminal.

```bash
./ts_teleop replay --speed 0.5 --network-interface eth10
```

Use the H2 DDS interface for your setup. Running `./ts_teleop replay` with no options uses the default interface and 1× speed. The browser lists tasks under `teleop/utils/data/` and their episodes, newest first. Use **↑/↓** to select, **Enter** to open a folder or load an episode, **←** or **Backspace** to go back, **R** to refresh and **Q** to quit. Loading an episode puts replay in standby. Browsing and initial standby require no robot connection.

Exit XR before physical replay. The cameras can keep running. For both hands, follow the prompt in the Thor terminal.

1. At **[Space] connect Wave (no motion)**, press Space to prepare the relay. Replay reuses a running relay or starts one and may prompt for sudo.
2. When Thor reports the relay is listening, run `./ts_teleop wave` on the Host PC if it is no longer running. A Host PC already waiting for registration can stay open.
3. Wait for the Wave connection and **[Space] start motion**. Clear the workspace before pressing Space again. Replay approaches the first frame from measured positions.

The relay stays up across episodes. **B** goes back to the browser. **Q** stops only a relay launched by replay, disconnecting its Wave host. For a manually routed service, `--host IP` skips relay setup and discovery. Arm-only replay and subsequent runs skip the connection prompt, so the first Space at **start motion** can move the robot.

| Key or event | Replay behavior |
|---|---|
| + / − | Adjust speed in the browser or standby in 0.1× steps, up to 1× for physical replay. |
| B | In standby, close the current replay session and return to the same folder. |
| Space | Follow the standby prompt to connect or start motion, then pause or resume. During pause, arms and hands keep their last targets and Wave motors stay enabled. |
| L | Toggle looping in the browser, standby, playback or pause. During homing, cancel the next repeat. |
| H | Cancel looping, request Wave standby, return the arms home and wait for Space. |
| Last frame | Request Wave standby and return the arms home. After confirmed home, repeat automatically if looping is on. Otherwise wait for Space. |
| Q | Finish the same return and exit. In standby, exit immediately. During return, wait for it to finish. |
| ? | Show playback state, frame and keys. |

**Repeat one episode** with `./ts_teleop replay --loop --speed 0.5 --network-interface eth10` or press **L** in the picker. Looping defaults to off. The first start still requires Space. With looping on, the robot can move again immediately after each confirmed home return. Each pass approaches the first frame from measured positions. Press **L** during playback to finish this pass without repeating, or **H** to end the pass early and return home.

If the H2 arms time out before home is confirmed, replay cancels the loop, releases the session and returns to the same episode in the browser with a warning. Check the arm position before restarting. A pending **Q** still exits. DDS faults and failed Wave standby remain errors.

If Wave standby is unconfirmed, replay skips homing and reports an error. Ctrl+C interrupts playback or homing and requests cleanup. Wait for shutdown to finish. Use **Q** for a normal exit.

Add `--arm-only` to move only the arms without a Wave host. Use `--data-dir PATH` for another recordings folder. To browse for offline inspection in Rerun or skip the browser with an explicit path, use these commands.

```bash
./ts_teleop replay --visualize
./ts_teleop replay teleop/utils/data/h2_sharpa_demo/episode_0002 --speed 0.5 --network-interface eth10
```

## Check recording without motion

With only `./ts_teleop camera` running, use `./ts_teleop check-recording` on Thor. It writes five seconds of JPEGs (three mono views or four views with stereo head capture) at 30 Hz to a temporary folder on the episode filesystem, checks the saved images, and removes the test files. It does not connect to the robot or Wave.

## If startup fails

Run `./ts_teleop doctor` on the Host PC with the relay running. It checks tools, configuration, USB permissions and the relay TCP port without moving hardware or changing routes. It cannot verify the license or hand readiness. After a Wi-Fi address change, restart Wave. The relay can stay running.

For a Wave readiness error, stop XR and Wave, start `sudo ./ts_teleop relay` separately if needed and run `./ts_teleop wave-status` on the Host PC. It uses the usual relay and temporary routes, reads both hands without motor commands, and reports SDK faults and joint limits in radians. The last column shows signed deviations in degrees. A nonzero exit means the snapshot failed or a hand was enabled, unready, reporting faults or outside its limits. Resolve the reported condition before retrying. Neutral positioning does not clear faults or recalibrate the device.
