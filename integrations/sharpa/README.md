# Bundled Dexim Sharpa

The Python package under `src/` is based on `TechShare`’s `ts-dexim-sharpa` commit `6972eaa16610f62489b7f4db61adfc6f5a5e589d`. XR launches the bundled package in a separate Python 3.10 environment to keep the Wave and XR NumPy and Pinocchio versions isolated.

Activate a dedicated Python 3.10 Conda environment and run setup from the XR repository root. Setup needs access to the pinned Dexim Core and CLI Common Git dependencies. The Linux x86_64 live setup builds the pinned Manus 3.1.1 binding and requires Git LFS, a C++17 compiler, and access to the private TechShare Manus SDK repositories.

```bash
python integrations/sharpa/tools/setup_wave.py
```

For live use, copy `examples/live-left.yaml` to your local site directory and fill in your qualified left-hand pairing. The reference pairing used Wave SDK 5.1.0 and Manus V4 retargeting assets. Supply those native assets, a matching qualified hardware profile, and the saved neutral alignment. Paths in the YAML are relative to the file unless absolute. Replace the example joint IDs with those from the qualified Manus skeleton in their canonical order. [XR run command](../../README.md#sharpa-wave-with-manus)

### Linux ARM64

Extract the official MANUS 3.2 Linux SDK and pass its `Python` directory to setup. Follow the vendor’s Linux setup for USB dependencies, udev rules, and integrated SDK licensing. [MANUS Linux SDK](https://docs.manus-meta.com/3.2.0/Plugins/SDK/Linux/)

```bash
python integrations/sharpa/tools/setup_wave.py --manus-sdk /path/to/MANUS-SDK/Python
```

For ARM64, install the Wave SDK ARM64 archive with its CPython 3.10 extension and use the vector backend with Sharpa's public Vision Teleop link mappings and URDF. This path uses Pinocchio and SciPy and does not load the V4 libraries. [Wave SDK releases](https://github.com/sharpa-robotics/sharpa-wave-sdk/releases) · [Vision Teleop assets](https://github.com/sharpa-robotics/sharpa-vision-retargeting-sdk)

Add the extracted Wave SDK's `lib` directory to the library search path. Use the SDK root from `interface.sdk_root` and run this in the shell used for the Wave CLI or the XR launcher.

```bash
export LD_LIBRARY_PATH="/opt/sharpa-wave-sdk/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
```

If Wave SDK 5.1.0 fails to import with an undefined `std::experimental::filesystem` symbol, this compatibility library restored the import on Jetson with GCC 13.

```bash
g++ -shared -Wl,--whole-archive "$(g++ -print-file-name=libstdc++fs.a)" \
  -Wl,--no-whole-archive -o "$CONDA_PREFIX/lib/libstdc++fs-wave.so"
export LD_PRELOAD="$CONDA_PREFIX/lib/libstdc++fs-wave.so${LD_PRELOAD:+:$LD_PRELOAD}"
```

```bash
git clone https://github.com/sharpa-robotics/sharpa-vision-retargeting-sdk.git
```

In the site YAML, set `sharpa.retargeting.backend: vector` and set `sharpa.retargeting.assets_dir` to that clone's root. Keep the 25 Manus IDs in the same canonical order. Set `neutral_alignment` to the JSON path for this operator and SDK. `check` prints the optimizer asset manifest. The hardware profile's `optimizer_asset_manifest` and `retargeting_qualification_record` must describe the vector backend and the exact environment qualified on that hardware. Reusing a V4 qualification record is insufficient.

```bash
dexim-sharpa check --config /path/to/live-left.yaml
dexim-sharpa calibrate-neutral --config /path/to/live-left.yaml --output /path/to/left-neutral.json
```

Neutral capture records the palm orientation and operator-specific scales without commanding the Wave. After qualifying that configuration, run `dexim-sharpa teleop --config /path/to/live-left.yaml --seconds 10`. The command starts finger motion automatically once ready. For XR, pass `--wave-python /path/to/conda/env/bin/python` when launching from the XR environment.

For bench testing, a hardware profile can set `feedback_limit_tolerance_rad` to allow measured joint positions to overshoot its limits while armed. The default is zero. The neutral seed and commanded targets still use the profile's `lower` and `upper` bounds.

### Wireless glove through MANUS Core on Windows

Connect the sensor dongle and SDK license key to the Windows PC and confirm the glove responds in the MANUS Core 3.2 dashboard. Put the PC and Jetson on the same LAN. Set `SHARPA_MANUS_CORE_IP` to the PC's LAN IPv4 address in the shell that runs `calibrate-neutral` or `teleop`. The SDK discovers MANUS Core on the LAN and selects the host with that address. [MANUS Linux SDK](https://docs.manus-meta.com/3.2.0/Plugins/SDK/Linux/)

```bash
export SHARPA_MANUS_CORE_IP=192.168.50.14  # Replace with the Windows PC's address.
```

### Software-only verification

For software-only verification, use the bundled mock runner and XR integration tests from the repository root.

```bash
python integrations/sharpa/tools/setup_wave.py --mock
python integrations/sharpa/tools/mock_session.py \
  --config integrations/sharpa/examples/mock.yaml --output /tmp/xr-wave-mock.json
python -m pytest -q tests/test_wave_session.py
```
