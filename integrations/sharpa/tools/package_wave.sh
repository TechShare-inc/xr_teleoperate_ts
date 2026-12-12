#!/usr/bin/env bash
# Build from the committed Host PC files only. Never copy local site data.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
revision="$(git rev-parse --short HEAD)"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
git archive --prefix=ts-wave-host/ "$revision" ts_teleop QUICKSTART.md README.md integrations/sharpa |
    tar -x -C "$work"
pkg="$work/ts-wave-host/integrations/sharpa"
lock="$pkg/requirements-dev.lock"
grep '^dexim-.* @ git+' "$lock" > "$work/private.txt"
if [[ -x .local/teleop/.venv/bin/python ]]; then
    python="$PWD/.local/teleop/.venv/bin/python"
else
    if command -v uv >/dev/null; then
        uv venv --python 3.10 --seed "$work/build"
    else
        python3.10 -m venv "$work/build"
    fi
    python="$work/build/bin/python"
fi
"$python" -m pip wheel --no-deps -r "$work/private.txt" -w "$pkg/wheels"
sed -i '/^dexim-.* @ git+/d' "$lock"
for name in dexim_core dexim_cli_common; do
    wheel=("$pkg"/wheels/"$name"-*-py3-none-any.whl)
    [[ -f "$wheel" ]] || { echo "Missing portable wheel for $name" >&2; exit 1; }
    echo "./wheels/$(basename "$wheel")" >> "$lock"
done
mkdir -p .local/teleop
output=".local/teleop/ts-wave-host-$revision.tar.gz"
tar -czf "$output" -C "$work" ts-wave-host
echo "Internal Host PC package for authorized colleagues only: $output"
