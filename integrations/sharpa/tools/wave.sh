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
  host [SECONDS]         Start both Waves on the Host PC. Default is until Ctrl-C.
  check                 Validate the Host PC configuration files without motion.
  network [H2_IP]        Add temporary Host PC routes and show its current Wi-Fi IP.
  relay HOST_PC_IP [--configure]
                         Forward Wave feedback on H2-Plus. Run with sudo.
                         --configure also sets up forwarding and SNAT until relay exit.
  xr [XR OPTIONS]        Start XR arm tracking on Thor. The Host PC controls the hands.
  xr --record [--host USER@HOST_PC] [XR OPTIONS]
                         Record both hands. --host opens and closes the SSH tunnel.
  tunnel USER@HOST_PC    Forward both telemetry ports from Thor over SSH.
  record [XR OPTIONS]    Alias for xr --record.

Host PC settings can be set in .local/teleop/host.env. See the README runbook.
EOF
}

fail() {
    printf '%s\n' "$*" >&2
    exit 2
}

forwarding=(-NT -o ExitOnForwardFailure=yes
            -L 127.0.0.1:5556:127.0.0.1:5556 -L 127.0.0.1:5557:127.0.0.1:5557)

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
        printf 'Both Waves start when ready. Press Ctrl-C to stop.\nSession report %s/report.json\n' "$run_dir"
        cd -- "$run_dir"
        exec "$wave_cli" teleop --config "$left_config" --config "$right_config" \
            --seconds "${1:-0}" --report "$run_dir/report.json"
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
    tunnel)
        (( $# == 2 )) || fail "Usage: wave.sh tunnel USER@HOST_PC"
        exec ssh "${forwarding[@]}" -- "$2"
        ;;
    xr|record)
        record=false
        if [[ "$1" == record ]]; then record=true; fi
        shift
        host=""
        options=()
        while (( $# )); do
            case "$1" in
                --record) record=true ;;
                --host)
                    [[ -n "${2:-}" && "$2" != -* ]] || fail "Usage: wave.sh xr --record --host USER@HOST_PC"
                    host="$2"
                    shift
                    ;;
                *) options+=("$1") ;;
            esac
            shift
        done
        cd -- "$repo_dir/teleop"
        xr=("${WAVE_XR_PYTHON:-python3}" teleop_hand_and_arm.py --arm H2 --ee sharpa_wave)
        if [[ -n "$host" ]]; then
            [[ "$record" == true ]] || fail "--host requires --record"
            # A private master lets SSH finish authentication and bind both ports
            # before XR starts. Closing it leaves unrelated SSH sessions alone.
            tunnel_dir="$(mktemp -d /tmp/wave-ssh.XXXXXXXX)"
            close_tunnel() {
                if [[ -S "$tunnel_dir/master" ]]; then
                    ssh -S "$tunnel_dir/master" -O exit -- "$host" || true
                fi
                rmdir "$tunnel_dir" || true
            }
            trap close_tunnel EXIT
            trap 'exit 130' INT
            trap 'exit 143' TERM
            ssh -fM -S "$tunnel_dir/master" "${forwarding[@]}" -- "$host"
            WAVE_LEFT_ENDPOINT=tcp://127.0.0.1:5556
            WAVE_RIGHT_ENDPOINT=tcp://127.0.0.1:5557
        fi
        if [[ "$record" == true ]]; then
            xr+=(--record --wave-endpoint "${WAVE_LEFT_ENDPOINT:-tcp://127.0.0.1:5556}"
                 --wave-right-endpoint "${WAVE_RIGHT_ENDPOINT:-tcp://127.0.0.1:5557}")
        fi
        if [[ -z "$host" ]]; then
            exec "${xr[@]}" "${options[@]}"
        fi
        "${xr[@]}" "${options[@]}"
        ;;
    help|-h|--help)
        usage
        ;;
    *)
        usage >&2
        fail "Unknown command $1"
        ;;
esac
