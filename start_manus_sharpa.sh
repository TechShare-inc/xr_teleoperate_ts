#!/usr/bin/env bash
# Run ./start_manus_sharpa.sh for the demo, or pass relay to run only the relay.

cd -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit 1

ssh_options=(-o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new
  -o UserKnownHostsFile=/tmp/teleop-sharpa-192.168.125.163-known-hosts
  unitree@192.168.125.163)
relay_command() {
  printf 'cd ~/techshare_ws/teleop_manus_sharpa/xr_teleoperate_wave_remote && sudo %s bash -c ' "$1"
  cat <<'REMOTE'
'
set -e
host_side=net.ipv4.conf.enx9c69d3b47f86.forwarding
wave_side=net.ipv4.conf.eth11.forwarding
old_host=$(sysctl -n "$host_side")
old_wave=$(sysctl -n "$wave_side")
rule=(-o eth11 -s 192.168.125.101/32 -d 192.168.124.10/32 -j SNAT --to-source 192.168.124.163)
added=0
watcher=
cleanup() {
  if [ -n "$watcher" ]; then
    kill "$watcher" 2>/dev/null || true
  fi
  if [ "$added" = 1 ]; then
    iptables -t nat -D POSTROUTING "${rule[@]}" || true
  fi
  sysctl -qw "$host_side=$old_host" "$wave_side=$old_wave"
}
trap cleanup EXIT
trap "exit 130" HUP INT TERM
sysctl -qw "$host_side=1" "$wave_side=1"
if ! iptables -t nat -C POSTROUTING "${rule[@]}" 2>/dev/null; then
  iptables -t nat -A POSTROUTING "${rule[@]}"
  added=1
fi
if [ -t 0 ]; then
  timeout --foreground 600s python3 integrations/sharpa/tools/relay_wave_udp.py --host 192.168.125.101
else
  exec 3<&0
  timeout 600s python3 integrations/sharpa/tools/relay_wave_udp.py --host 192.168.125.101 &
  relay=$!
  (
    while IFS= read -r unused <&3; do :; done
    kill "$relay" 2>/dev/null || true
  ) &
  watcher=$!
  wait "$relay"
fi
'
REMOTE
}

if [ "${1:-}" = relay ]; then
  exec ssh -tt "${ssh_options[@]}" "$(relay_command '')"
fi

run_demo() {
  LD_LIBRARY_PATH="$PWD/integrations/sharpa/.venv/vendor/wave-5.1.0/opt/sharpa-wave-sdk/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    ./integrations/sharpa/.venv/bin/dexim-sharpa teleop \
    --config ./.local/teleop/left.yaml --seconds 10
}

if ping -c 1 -W 1 192.168.124.10 >/dev/null 2>&1; then
  run_demo
  exit $?
fi

read -rs -p 'Sudo password on unitree@192.168.125.163: ' relay_password </dev/tty || exit 1
printf '\n' >&2
coproc WAVE_SSH { exec ssh -T "${ssh_options[@]}" "$(relay_command '-S -p ""')"; }
relay_pid=$WAVE_SSH_PID
exec {relay_input}>&"${WAVE_SSH[1]}"
exec {relay_output}<&"${WAVE_SSH[0]}"
original_input=${WAVE_SSH[1]}
exec {original_input}>&-
cleanup_local() {
  exec {relay_input}>&-
  wait "$relay_pid" 2>/dev/null || true
}
trap cleanup_local EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
printf '%s\n' "$relay_password" >&"$relay_input"
unset relay_password

while IFS= read -r -t 60 -u "$relay_output" line; do
  printf '%s\n' "$line"
  if [[ "$line" == 'Relaying 192.168.124.10 on UDP 54321'* ]]; then
    run_demo
    exit $?
  fi
done
printf '%s\n' 'The relay did not receive discovery packets from the left Wave.' >&2
exit 1
