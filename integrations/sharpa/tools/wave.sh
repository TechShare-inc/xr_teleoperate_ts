#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"
site_dir="$repo_dir/.local/teleop"

tools_dir="$repo_dir/integrations/sharpa/tools"
venv="$site_dir/.venv"

usage() {
    cat <<'EOF'
Usage: wave.sh COMMAND

  setup --assets DIR [--legacy-manus]
                         Install the H2-Plus host environment and prepare both hands.
  calibrate [left|right] Guide MANUS 3.2 glove calibration, then capture neutral.
  calibrate-neutral [left|right]
                         Capture only neutral alignment (also for legacy or remote).
  host                   Wait for Thor to start and stop both Waves.
  host --standalone [SECONDS]
                         Start both Waves locally until Ctrl-C or timeout.
  check                 Validate the Host PC configuration files without motion.
  network [H2_IP]        Add temporary Host PC routes and show its current Wi-Fi IP.
  relay HOST_PC_IP [--configure]
                         Forward Wave feedback on H2-Plus. Run with sudo.
                         --configure also sets up forwarding and SNAT until relay exit.
  xr [--host IP] [--record] [XR OPTIONS]
                         Control both hands from Thor. Discovers the host by default.
  record [XR OPTIONS]    Alias for xr --record.
  replay [OPTIONS]       Replay a recorded episode from Thor.

Host PC settings can be set in .local/teleop/host.env. See the README runbook.
EOF
}

fail() {
    printf '%s\n' "$*" >&2
    exit 2
}

case "${1:-}" in
    host|check|calibrate|calibrate-neutral|network)
        if [[ -f "$site_dir/host.env" ]]; then
            # This is an optional, operator-owned Bash settings file.
            source "$site_dir/host.env"
        fi
        ;;
esac

case "${1:-help}" in
    setup)
        [[ "${2:-}" == --assets && ( $# == 3 || ( $# == 4 && "${4:-}" == --legacy-manus ) ) ]] ||
            fail "Usage: wave.sh setup --assets DIR [--legacy-manus]"
        assets="$(realpath -- "$3")"
        sdk_args=()
        if [[ $# == 3 ]]; then
            [[ -f "$assets/manus-sdk/Python/setup.py" ]] || fail "Missing $assets/manus-sdk/Python/setup.py"
            sdk_args=(--manus-sdk "$assets/manus-sdk/Python")
        fi
        for path in sharpa-wave-sdk/VERSION \
                    sharpa-wave-sdk/lib sharpa-manus-sdk/retargeting_alg_release_V4.0; do
            [[ -e "$assets/$path" ]] || fail "Missing $assets/$path"
        done
        umask 077
        mkdir -p "$site_dir"
        if [[ ! -x "$venv/bin/python" ]]; then
            if command -v uv >/dev/null; then
                uv venv --python 3.10 --seed "$venv"
            elif command -v python3.10 >/dev/null; then
                python3.10 -m venv "$venv"
            else
                fail "Install uv or Python 3.10 with venv support, then retry setup."
            fi
        fi
        "$venv/bin/python" "$tools_dir/setup_wave.py" "${sdk_args[@]}"
        "$venv/bin/python" "$tools_dir/wave_site.py" "$site_dir" "$assets"
        echo "Existing site files and host.env overrides are preserved. Run ./wave.sh check."
        ;;
    host|check|calibrate|calibrate-neutral)
        action="$1"
        shift
        if [[ "$action" == host ]]; then
            mode=(--remote)
            if [[ "${1:-}" == --standalone ]]; then
                shift
                (( $# <= 1 )) || fail "Usage: wave.sh host --standalone [SECONDS]"
                mode=(--seconds "${1:-0}")
            elif (( $# )); then
                fail "Usage: wave.sh host [--standalone [SECONDS]]"
            fi
        fi
        (( $# <= 1 )) || fail "Usage: wave.sh $action"
        if [[ "$action" == check && $# != 0 ]]; then
            fail "Usage: wave.sh check"
        fi
        wave_cli="${WAVE_CLI:-dexim-sharpa}"
        if [[ -z "${WAVE_CLI:-}" && -x "$venv/bin/dexim-sharpa" ]]; then
            wave_cli="$venv/bin/dexim-sharpa"
        fi
        left_config="${WAVE_LEFT_CONFIG:-$site_dir/left.yaml}"
        right_config="${WAVE_RIGHT_CONFIG:-$site_dir/right.yaml}"
        command -v -- "$wave_cli" >/dev/null ||
            fail "dexim-sharpa was not found. Activate the Wave environment or set WAVE_CLI in $site_dir/host.env."
        configs=("$left_config" "$right_config")
        if [[ "$action" == calibrate* ]]; then
            case "${1:-both}" in
                left) configs=("$left_config") ;;
                right) configs=("$right_config") ;;
                both) ;;
                *) fail "Usage: wave.sh $action [left|right]" ;;
            esac
        fi
        for config in "${configs[@]}"; do
            [[ -f "$config" ]] ||
                fail "Missing site configuration $config. Check $site_dir/host.env."
        done
        if [[ "$action" == check ]]; then
            exec "$wave_cli" config validate "$left_config" "$right_config"
        fi
        if [[ "$action" == calibrate* ]]; then
            if [[ "$action" == calibrate ]]; then
                args=()
                for config in "${configs[@]}"; do args+=(--config "$config"); done
                "$wave_cli" calibrate-manus "${args[@]}"
            fi
            for config in "${configs[@]}"; do
                "$wave_cli" calibrate-neutral --config "$config"
            done
            echo "Calibration complete."
            exit 0
        fi
        if [[ "$wave_cli" == "$venv/bin/dexim-sharpa" ]]; then
            sdk_lib="$("$venv/bin/python" -c 'import sys
from dexim.sharpa.node.config import load_config
print(load_config(sys.argv[1]).interface.sdk_root + "/lib")' "$left_config")"
            export LD_LIBRARY_PATH="$sdk_lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
        fi
        if [[ -n "${WAVE_H2_IP:-}" ]]; then
            python3 "$repo_dir/integrations/sharpa/tools/wave_network.py" "$WAVE_H2_IP"
        fi
        wave_cli="$(command -v -- "$wave_cli")"
        left_config="$(realpath -- "$left_config")"
        right_config="$(realpath -- "$right_config")"
        if [[ "$wave_cli" == */* ]]; then
            wave_cli="$(realpath -- "$wave_cli")"
        fi
        umask 077
        mkdir -p -- "$site_dir/runs"
        run_dir="$(mktemp -d "$site_dir/runs/session-XXXXXXXX")"
        if [[ "${mode[0]}" == --remote ]]; then
            echo "Waiting for Thor to start both Waves."
        else
            echo "Both Waves start when ready."
        fi
        printf 'Press Ctrl-C to stop.\nSession report %s/report.json\n' "$run_dir"
        cd -- "$run_dir"
        exec "$wave_cli" teleop --config "$left_config" --config "$right_config" \
            "${mode[@]}" --report "$run_dir/report.json"
        ;;
    network)
        (( $# <= 2 )) || fail "Usage: wave.sh network [H2_IP]"
        exec python3 "$repo_dir/integrations/sharpa/tools/wave_network.py" \
            "${2:-${WAVE_H2_IP:-192.168.125.163}}" --configure
        ;;
    relay)
        (( $# >= 2 && $# <= 3 )) && [[ "${3:---configure}" == --configure ]] ||
            fail "Usage: sudo wave.sh relay HOST_PC_IP [--configure]"
        host_ip="$2"
        shift 2
        exec python3 "$repo_dir/integrations/sharpa/tools/relay_wave_udp.py" --host "$host_ip" "$@"
        ;;
    replay)
        shift
        cd -- "$repo_dir"
        exec "${WAVE_XR_PYTHON:-python3}" -m teleop.wave_replay "$@"
        ;;
    xr|record)
        options=()
        if [[ "$1" == record ]]; then options+=(--record); fi
        shift
        remote=(--wave-remote)
        while (( $# )); do
            case "$1" in
                --host)
                    [[ -n "${2:-}" && "$2" != -* ]] || fail "Usage: wave.sh xr --host IP"
                    options+=(--wave-host "$2")
                    shift
                    ;;
                --wave-endpoint|--wave-right-endpoint|--wave-endpoint=*|--wave-right-endpoint=*)
                    remote=()
                    options+=("$1")
                    ;;
                *) options+=("$1") ;;
            esac
            shift
        done
        cd -- "$repo_dir/teleop"
        exec "${WAVE_XR_PYTHON:-python3}" teleop_hand_and_arm.py \
            --arm H2 --ee sharpa_wave "${remote[@]}" "${options[@]}"
        ;;
    help|-h|--help)
        usage
        ;;
    *)
        usage >&2
        fail "Unknown command $1"
        ;;
esac
