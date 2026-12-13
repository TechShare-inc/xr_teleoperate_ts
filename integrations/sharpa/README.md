# Bundled Dexim Sharpa

For the evaluated dual-hand demo, start with the [H2-Plus quick start](../../README.md#h2-plus-dual-hand-quick-start). The instructions below cover custom installations.

The Python package under `src/` is based on `TechShare`’s `ts-dexim-sharpa` commit `6972eaa16610f62489b7f4db61adfc6f5a5e589d`. The Host PC runs this package independently in Python 3.10. Thor runs XR and can record Wave telemetry without installing the vendor SDKs.

Activate a dedicated Python 3.10 virtual environment or Conda environment and run setup from the XR repository root. Setup needs access to the pinned Dexim Core and CLI Common Git dependencies.

### Official MANUS SDK on Linux

Follow the [MANUS Linux SDK guide](https://docs.manus-meta.com/3.2.0/Plugins/SDK/Linux/) for USB dependencies, udev rules and integrated SDK licensing. The standard `./ts_teleop setup` command downloads the SDK automatically. For a custom Python environment, extract the MANUS 3.2 Linux SDK and pass its `Python` directory to the installer below.

```bash
python integrations/sharpa/tools/setup_wave.py --manus-sdk /path/to/MANUS-SDK/Python
```

On Ubuntu 22.04 or 24.04 x86-64, use the SDK's AMD64 libraries and the x86-64 Wave SDK for CPython 3.10. Plug the wireless MANUS dongle and SDK license key directly into the Ubuntu host for integrated mode. Start `./ts_teleop wave` on Ubuntu for disarmed standby. Thor discovers the service, coordinates motion and recording, and can replay recorded joint targets. Use `./ts_teleop wave --standalone` only for independent control. [Host and Thor commands](../../README.md#ubuntu-wave-host-with-thor-xr-recording)

### Guided MANUS calibration

Use the official MANUS 3.2 Linux SDK in integrated mode on the Host PC. The commands below run from the repository root after [host setup](../../README.md#h2-plus-dual-hand-quick-start). On an existing site, check whether `.local/teleop/host.env` sets `WAVE_CLI` to a legacy environment. After installing 3.2 with `./ts_teleop setup`, remove that override to select the new local environment. Keep any site YAML overrides.

1. Stop teleoperation. Leave the robot disconnected. Plug in the MANUS receiver and license key, put on the gloves and power them on.
2. Run `./ts_teleop calibrate` for both hands, or append `left` or `right` for one. The wizard checks the glove IDs and sides from the selected YAML files.
3. Follow each SDK pose instruction. Press Enter and hold the pose until the next prompt. If a pose fails, repeat that step. Enter `q` at a pose prompt or use Ctrl+C to cancel.
4. At each neutral prompt, hold the indicated hand flat and relaxed with fingers straight. Press a key and hold still until the path to the saved neutral capture appears.
5. Run `./ts_teleop check` to verify the configured file paths. To test restoration without robot motion, run `./ts_teleop calibrate-neutral left` with the glove on. This opens a fresh SDK session and replaces the left neutral capture.

Each completed glove saves its SDK calibration as `left-manus.cal` or `right-manus.cal` next to its configured neutral JSON. The default directory is `.local/teleop/`. Cancelling a glove leaves its previous file intact. Earlier completed gloves stay saved. If interrupted after a glove has been saved, run `./ts_teleop calibrate-neutral` for that side before teleoperation.

Integrated 3.2 restores these files during neutral capture and host startup. To reuse them on a fresh PC with the same operator, gloves and SDK, put each matching `.cal` and neutral JSON pair in the assets directory before setup. Setup preserves existing files. For another operator, repeat the full procedure.

For legacy 3.1.1 or remote MANUS Core, calibrate in MANUS Core and run `./ts_teleop calibrate-neutral`. Those modes ignore local `.cal` files.

### Wave network setup

For Wave hands on separate subnets behind an H2-Plus, see the [H2-Plus routing and rollback instructions](H2-plus-wave-network.md).

Pass `--config` twice to control one left and one right Wave from the same Host PC. The runtime shares a single MANUS connection and Wave SDK manager. Each hand keeps its own hardware profile, neutral capture, and telemetry endpoint. [Two-hand launch and Thor recording](../../README.md#two-wave-hands-on-the-host-pc)

For live use, copy `examples/live-left.yaml` to your site directory and fill in your qualified left-hand pairing. The reference pairing used Wave SDK 5.1.0 and Manus V4 retargeting assets. Supply the native assets, a matching qualified hardware profile, and the saved neutral alignment. Relative paths in the YAML resolve from the file's directory. Replace the example joint IDs with those from the qualified Manus skeleton in their canonical order.

For an existing Linux x86-64 deployment using the pinned MANUS 3.1.1 binding, run `python integrations/sharpa/tools/setup_wave.py` with Git LFS, a C++17 compiler, and access to the private TechShare Manus SDK repositories.

### Sharpa V4 retargeting

The Host PC runs Sharpa’s native V4 optimizer. Use the V4 bundle built for the host architecture and Python 3.10. The evaluated bundle targets Linux x86-64. Set `sharpa.retargeting.assets_dir` to the bundle root. The backend defaults to `v4`.

The Wave controller reports measured joint angles unchanged, even outside the profile's command range. This also applies during connection, neutral checks and arming. Existing profiles may keep `feedback_limit_tolerance_rad` but the controller ignores it. Hardware target bounds, velocity limits, optional SDK offset envelopes, feedback freshness and finite-value checks still apply.

### Wireless glove through MANUS Core on Windows

Connect the sensor dongle and SDK license key to the Windows PC and confirm the glove responds in the MANUS Core 3.2 dashboard. Put the Windows PC and Ubuntu host on the same LAN. Set `SHARPA_MANUS_CORE_IP` to the PC's LAN IPv4 address in the shell that runs `calibrate-neutral` or `teleop`. The SDK discovers MANUS Core on the LAN and selects the host with that address. [MANUS Linux SDK](https://docs.manus-meta.com/3.2.0/Plugins/SDK/Linux/)

```bash
export SHARPA_MANUS_CORE_IP=192.168.50.14  # Replace with the Windows PC's address.
```

### Software-only verification

For software-only verification, use the bundled mock runner and XR integration tests from the repository root.

```bash
python integrations/sharpa/tools/setup_wave.py --mock
python integrations/sharpa/tools/mock_session.py \
  --config integrations/sharpa/examples/mock.yaml --output /tmp/xr-wave-mock.json
python -m pytest -q tests/test_wave*.py tests/test_episode_writer.py
```
