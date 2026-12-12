#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"
site_dir="$repo_dir/.local/teleop"

usage() {
    cat <<'EOF'
Usage: wave.sh COMMAND

  host [SECONDS]         Start both Waves on the Host PC. Default is until Ctrl-C.
  check                 Validate the Host PC configuration files without motion.
  relay HOST_PC_IP       Forward Wave feedback from the H2-Plus. Run with sudo.
  tunnel USER@HOST_PC    Forward both telemetry ports from Thor over SSH.
  record [XR OPTIONS]    Start the Thor XR recorder for both telemetry streams.

Host PC settings can be set in .local/teleop/host.env. See the README runbook.
EOF
}

fail() {
    printf '%s\n' "$*" >&2
    exit 2
}

case "${1:-help}" in
    host|check)
        action="$1"
        shift
        (( $# <= 1 )) || fail "Usage: wave.sh $action"
        if [[ "$action" == check && $# != 0 ]]; then
            fail "Usage: wave.sh check"
        fi
        if [[ -f "$site_dir/host.env" ]]; then
            # This is an optional, operator-owned Bash settings file.
            source "$site_dir/host.env"
        fi
        wave_cli="${WAVE_CLI:-dexim-sharpa}"
        left_config="${WAVE_LEFT_CONFIG:-$site_dir/left.yaml}"
        right_config="${WAVE_RIGHT_CONFIG:-$site_dir/right.yaml}"
        command -v -- "$wave_cli" >/dev/null ||
            fail "dexim-sharpa was not found. Activate the Wave environment or set WAVE_CLI in $site_dir/host.env."
        for config in "$left_config" "$right_config"; do
            [[ -f "$config" ]] ||
                fail "Missing site configuration $config. Set WAVE_LEFT_CONFIG and WAVE_RIGHT_CONFIG in $site_dir/host.env."
        done
        if [[ "$action" == check ]]; then
            "$wave_cli" config validate "$left_config"
            exec "$wave_cli" config validate "$right_config"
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
    relay)
        (( $# == 2 )) || fail "Usage: sudo wave.sh relay HOST_PC_IP"
        exec python3 "$repo_dir/integrations/sharpa/tools/relay_wave_udp.py" --host "$2"
        ;;
    tunnel)
        (( $# == 2 )) || fail "Usage: wave.sh tunnel USER@HOST_PC"
        exec ssh -NT -o ExitOnForwardFailure=yes \
            -L 127.0.0.1:5556:127.0.0.1:5556 -L 127.0.0.1:5557:127.0.0.1:5557 -- "$2"
        ;;
    record)
        shift
        cd -- "$repo_dir/teleop"
        exec "${WAVE_XR_PYTHON:-python3}" teleop_hand_and_arm.py \
            --arm H2 --ee sharpa_wave --record \
            --wave-endpoint "${WAVE_LEFT_ENDPOINT:-tcp://127.0.0.1:5556}" \
            --wave-right-endpoint "${WAVE_RIGHT_ENDPOINT:-tcp://127.0.0.1:5557}" "$@"
        ;;
    help|-h|--help)
        usage
        ;;
    *)
        usage >&2
        fail "Unknown command $1"
        ;;
esac
