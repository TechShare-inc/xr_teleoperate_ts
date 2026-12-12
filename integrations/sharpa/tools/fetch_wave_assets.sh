#!/usr/bin/env bash
# Ubuntu x86-64 runtime dependencies. Keep vendor files in the local site.
set -euo pipefail
assets="$1"
mkdir -p "$assets"
work="$(mktemp -d "$assets/.download-XXXXXXXX")"
trap 'rm -rf -- "$work"' EXIT

download() {
    echo "Downloading $1"
    curl --fail --location --progress-bar --show-error --proto "=https" --retry 2 "$2" -o "$work/$1"
    echo "$3  $work/$1" | sha256sum --check
}

if [[ ! -d "$assets/sharpa-wave-sdk" ]]; then
    download wave.deb \
        https://github.com/sharpa-robotics/sharpa-wave-sdk/releases/download/v5.1.0/sharpa-wave-sdk_5.1.0_amd64.deb \
        812fbb9953bdf29a4cfb0e875cc6cc2aa2a34c0fca1b55ffc5630a8603721b6b
    dpkg-deb -x "$work/wave.deb" "$work/wave"
    mv -T "$work/wave/opt/sharpa-wave-sdk" "$assets/sharpa-wave-sdk"
fi

if [[ ! -d "$assets/sharpa-manus-sdk" ]]; then
    revision=b87bff567c82905dd591d91f08be59fb90a604df
    download retargeting.tar.gz \
        "https://codeload.github.com/sharpa-robotics/sharpa-manus-sdk/tar.gz/$revision" \
        158bf21596a42fccdbb3aaa7a20200efb4a7179f4b5a0292cace16f5b99738e0
    tar -xzf "$work/retargeting.tar.gz" -C "$work" \
        "sharpa-manus-sdk-$revision"/{License,NOTICE.txt,retargeting_alg_release_V4.0}
    mv -T "$work/sharpa-manus-sdk-$revision" "$assets/sharpa-manus-sdk"
fi

if [[ "${2:-}" != --legacy-manus && ! -d "$assets/manus-sdk" ]]; then
    download manus.tar.gz \
        https://static.manus-meta.com/resources/manus_core_3/sdk/MANUS_Core_3.2.1_SDK_Linux.tar.gz \
        c2bafd19824ecb458d34e2f559fbd51dd1c7118288c75c24ec5163d6b4135f46
    mkdir "$work/manus"
    tar -xzf "$work/manus.tar.gz" -C "$work/manus" Python LICENSE 'Third-party notices'
    mv -T "$work/manus" "$assets/manus-sdk"
fi
