"""Create portable H2-Plus configs for the evaluated Wave and MANUS pair."""

import os
from pathlib import Path

import yaml

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def prepare_site(site: Path, assets: Path) -> None:
    """Fill in missing configs and calibrations without replacing local edits."""
    site.mkdir(parents=True, exist_ok=True)
    optimizer = assets / "sharpa-manus-sdk" / "retargeting_alg_release_V4.0"
    for side, rate, node, port in (
        ("left", 120, "sharpa-left", 5556),
        ("right", 60, "sharpa-right", 5557),
    ):
        neutral = f"{side}-neutral.json"
        for name in (neutral, f"{side}-manus.cal"):
            if (assets / name).is_file() and not (site / name).exists():
                with (site / name).open("xb") as output:
                    output.write((assets / name).read_bytes())

        target = site / f"{side}.yaml"
        if target.exists():
            continue
        profile_path = EXAMPLES / f"{side}-profile.yaml"
        profile = yaml.safe_load(profile_path.read_text())
        config = yaml.safe_load((EXAMPLES / "live-left.yaml").read_text())
        config["sharpa"].update(side=side, glove_id=profile["paired_glove_id"])
        config["sharpa"]["retargeting"].update(
            assets_dir=os.path.relpath(optimizer, site), neutral_alignment=neutral
        )
        config["interface"].update(
            serial=profile["serial"],
            sdk_root=os.path.relpath(assets / "sharpa-wave-sdk", site),
            profile=os.path.relpath(profile_path, site),
        )
        config["control"]["rate_hz"] = rate
        config["subscriber"]["timeout_ms"] = 0
        config.update(
            node_id=node, data_endpoint=f"tcp://127.0.0.1:{port}", bind_data=True
        )
        with target.open("x", encoding="utf-8") as output:
            yaml.safe_dump(config, output, sort_keys=False)


if __name__ == "__main__":
    import sys

    prepare_site(Path(sys.argv[1]), Path(sys.argv[2]))
