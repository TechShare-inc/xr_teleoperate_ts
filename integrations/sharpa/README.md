# Bundled Dexim Sharpa

The Python package under `src/` is from `TechShare`’s `ts-dexim-sharpa` commit `6972eaa16610f62489b7f4db61adfc6f5a5e589d`. The dependency lock and mock runner come from the same revision. XR launches the bundled package in its own Python 3.10 environment to keep the Wave and XR NumPy and Pinocchio versions isolated.

Run setup from the XR repository root with `uv` and access to the pinned Dexim Core and CLI Common Git dependencies. Live setup also uses Linux x86_64, Git LFS, a C++17 compiler, and access to the private TechShare Manus SDK repositories. Use `--mock` to skip building the integrated Manus USB binding for software-only testing.

```bash
python3 integrations/sharpa/tools/setup_wave.py
```

For live use, copy `examples/live-left.yaml` to your local site directory and fill in your qualified left-hand pairing. The reference pairing used Wave SDK 5.1.0 and Manus V4 retargeting assets. Supply those native assets, a matching qualified hardware profile, and the saved neutral alignment. Paths in the YAML are relative to the file unless absolute. Replace the example joint IDs with those from the qualified Manus skeleton in their canonical order. [XR run command](../../README.md#sharpa-wave-with-manus)

For software-only verification, use the bundled mock runner and XR integration tests from the repository root.

```bash
python3 integrations/sharpa/tools/setup_wave.py --mock
integrations/sharpa/.venv/bin/python integrations/sharpa/tools/mock_session.py \
  --config integrations/sharpa/examples/mock.yaml --output /tmp/xr-wave-mock.json
integrations/sharpa/.venv/bin/python -m pytest -q tests/test_wave_session.py
```
