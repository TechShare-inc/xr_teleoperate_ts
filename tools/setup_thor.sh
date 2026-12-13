#!/usr/bin/env bash
# Invoked from the checkout root by ts_teleop. Only apt runs as root.
set -euo pipefail
site="$PWD/.local/teleop"
xr="$site/xr"
camera="$site/camera"
vendor="$site/vendor"
if [[ "$(uname -sm)" != "Linux aarch64" || ! -f /etc/nv_tegra_release ]]; then
    echo "Run ./ts_teleop setup thor on the JetPack ARM64 robot." >&2
    exit 1
fi
if (( EUID == 0 )); then
    echo "Run setup as your normal user. It invokes sudo for apt when needed." >&2
    exit 1
fi

missing=()
for package in curl ca-certificates openssl bzip2 git iproute2 iptables build-essential cmake \
    python3-venv python3-gi python3-gst-1.0 gir1.2-gstreamer-1.0 gstreamer1.0-tools \
    gstreamer1.0-plugins-base gstreamer1.0-plugins-good v4l-utils libgl1; do
    if [[ "$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || true)" != installed ]]; then
        missing+=("$package")
    fi
done
if (( ${#missing[@]} )); then
    sudo apt-get update
    sudo apt-get install -y "${missing[@]}"
fi

mkdir -p "$vendor"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
download() {
    curl -fL --retry 2 --proto '=https' "$1" -o "$work/archive"
    echo "$2  $work/archive" | sha256sum -c
}

# The H2-Plus Wave path only imports TeleVuer. The Host PC does retargeting.
if [[ "${WAVE_XR_PYTHON:-$xr/bin/python}" == "$xr/bin/python" ]]; then
    git submodule update --init -- teleop/televuer
    if [[ ! -x "$xr/bin/python" ]]; then
        download https://micro.mamba.pm/api/micromamba/linux-aarch64/2.10.0 \
            890bc4906e6ab17f1b393f0da21547f75e000078e573a156316ec925b92a4a4c
        tar -xjf "$work/archive" -C "$work" bin/micromamba
        MAMBA_ROOT_PREFIX="$site/mamba" "$work/bin/micromamba" create --no-rc -y \
            -p "$xr" -c conda-forge python=3.10 numpy=1.26.4 pinocchio=3.1.0 casadi=3.6.7 pip
    fi
    export WAVE_XR_PYTHON="$xr/bin/python"
    export CYCLONEDDS_HOME="$site/dds"
    if [[ ! -f "$site/dds/lib/libddsc.so" ]]; then
        download https://codeload.github.com/eclipse-cyclonedds/cyclonedds/tar.gz/refs/tags/0.10.5 \
            ec3ec898c52b02f939a969cd1a276e219420e5e8419b21cea276db35b4821848
        tar -xzf "$work/archive" -C "$work"
        cmake -S "$work/cyclonedds-0.10.5" -B "$work/build" \
            -DCMAKE_INSTALL_PREFIX="$site/dds" -DCMAKE_INSTALL_LIBDIR=lib -DENABLE_SHM=OFF
        cmake --build "$work/build" --target install -j4
    fi
    revision=814556d15970dd2ecf1c9984e845ca02ab07e206
    sdk="$vendor/unitree-$revision"
    if [[ ! -d "$sdk" ]]; then
        git clone --no-checkout https://github.com/unitreerobotics/unitree_sdk2_python.git "$work/unitree"
        git -C "$work/unitree" checkout --detach "$revision"
        mv "$work/unitree" "$sdk"
    fi
    # The SDK needs its in-tree native CRC library. DDS embeds the local prefix.
    "$WAVE_XR_PYTHON" -m pip install --no-cache-dir --no-binary cyclonedds cyclonedds==0.10.2
    "$WAVE_XR_PYTHON" -m pip install -r requirements.txt numpy==1.26.4 'opencv-python<4.12' \
        -e "$sdk" -e teleop/televuer -e teleop/teleimager
fi

if [[ "${TS_CAMERA_PYTHON:-$camera/bin/python}" == "$camera/bin/python" ]]; then
    if [[ ! -x "$camera/bin/python" ]] || ! "$camera/bin/python" -m pip --version >/dev/null; then
        /usr/bin/python3 -m venv --system-site-packages "$camera"
    fi
    "$camera/bin/python" -m pip install -e './teleop/teleimager[thor]'
fi

if [[ ! -e "$site/thor.env" ]]; then
    cat > "$site/thor.env" <<'CONFIG'
# Optional overrides. Use absolute paths for external environments and certificates.
# TS_THOR_IP=192.168.123.164
# WAVE_XR_PYTHON=/path/to/xr/bin/python
# TS_CAMERA_PYTHON=/path/to/camera/bin/python
# TS_CAMERA_PRESET=balanced  # native, balanced or low
# XR_TELEOP_CERT=/path/to/cert.pem
# XR_TELEOP_KEY=/path/to/key.pem
CONFIG
fi
/usr/bin/python3 tools/doctor_thor.py --provision
echo "Thor software ready. Run ./ts_teleop doctor thor to check devices and services."
