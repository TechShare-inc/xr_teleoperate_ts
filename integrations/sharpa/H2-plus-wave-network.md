# H2-Plus routing for Sharpa Wave

The router connects the Host PC over Wi-Fi and Thor over USB Ethernet. Thor runs the relay, XR and cameras. The Host PC runs MANUS and the Wave SDK. The addresses below come from the hardware evaluation. Automatic registration has been tested on loopback.

| Device | Address | Interface or UDP ports |
| --- | --- | --- |
| Host PC | DHCP address, printed by `ts_teleop network` | Wi-Fi |
| H2-Plus, Host PC side | `192.168.125.163` | `enx9c69d3b47f86` |
| H2-Plus, right Wave side | `192.168.123.163` | `eth10` |
| H2-Plus, left Wave side | `192.168.124.163` | `eth11` |
| Right Wave | `192.168.123.20` | Discovery `54321`, joint feedback `50010` |
| Left Wave | `192.168.124.10` | Discovery `54321`, joint feedback `50000` |

## Automatic setup

Run `sudo ./ts_teleop relay` on Thor and `./ts_teleop wave` on the Host PC. The processes can start in either order. The host waits up to 90 seconds for Thor. Use the [XR launch instructions](../../README.md#ubuntu-wave-host-with-thor-xr-recording) once the cameras and service are ready.

1. The Host PC finds the interface and source address for Thor. It adds missing /32 routes for the hands through Thor with `nmcli device modify`. These routes last for the active NetworkManager connection.
2. The host connects to Thor's USB Ethernet address on TCP 5579. The relay accepts one registration from that /24 and uses the connection's source address. It configures temporary forwarding and per-hand SNAT before acknowledging. The host checks both hand TCP ports (59999) before starting the SDK.
3. The relay forwards device UDP packets to that host. XR learns the address from the relay via UDP 5579 on loopback and probes the ready service directly on UDP 5578. Control and telemetry stay between XR and the Host PC.
4. Exiting XR leaves the Wave service in standby. Stopping the host releases its registration and rolls back the relay's temporary SNAT and forwarding changes. Stop the host before shutting down the relay. Losing the relay ends the Wave session.

If the Host PC address changes, rerun `./ts_teleop wave` and restart XR. After an abrupt Wi-Fi loss allow a few seconds for TCP keepalive to release the old registration. No motion resumes automatically. To override Thor's address, set `WAVE_H2_IP` in the Host PC's `.local/teleop/host.env` and use `sudo WAVE_H2_IP=ADDRESS ./ts_teleop relay` on Thor.

### Manual overrides

- `./ts_teleop network` on the Host PC prepares the routes and prints the pinned relay command. Use `sudo ./ts_teleop relay HOST_PC_IP --configure` on Thor to pin a Host PC until relay exit. Omit `--configure` if forwarding is already set up.
- `./ts_teleop wave --manual-network` skips registration and route setup for a separately managed network. This mode binds the service to all interfaces. Use only on an isolated LAN.
- Without a local relay, XR tries directed broadcast on `192.168.125.255`. Use `./ts_teleop xr --host HOST_PC_IP` or the replay command's `--host` option to bypass discovery. These options do not set up hardware routing.

## Manual setup

Use these commands if setting up forwarding separately from the relay. Replace `192.168.125.103` in these examples with the current Host PC IP. Save the original forwarding values before changing them.

```bash
sysctl net.ipv4.conf.enx9c69d3b47f86.forwarding \
       net.ipv4.conf.eth10.forwarding net.ipv4.conf.eth11.forwarding

sudo sysctl -w \
  net.ipv4.conf.enx9c69d3b47f86.forwarding=1 \
  net.ipv4.conf.eth10.forwarding=1 \
  net.ipv4.conf.eth11.forwarding=1

sudo iptables -t nat -A POSTROUTING -o eth10 \
  -s 192.168.125.103/32 -d 192.168.123.20/32 -j SNAT --to-source 192.168.123.163
sudo iptables -t nat -A POSTROUTING -o eth11 \
  -s 192.168.125.103/32 -d 192.168.124.10/32 -j SNAT --to-source 192.168.124.163
```

Run these commands on the **Host PC**. The route changes apply to the active NetworkManager connection.

```bash
nmcli device modify wlp2s0 \
  +ipv4.routes '192.168.123.20/32 192.168.125.163' \
  +ipv4.routes '192.168.124.10/32 192.168.125.163'
ping -c 2 192.168.123.20
ping -c 2 192.168.124.10
```

On the **H2-Plus**, stop the earlier discovery-only relay with Ctrl-C. From a checkout of this repository, start the [saved relay](tools/relay_wave_udp.py) and leave it running in the foreground.

```bash
sudo python3 integrations/sharpa/tools/relay_wave_udp.py --host 192.168.125.103
```

Use the Host PC's Wave environment and qualified site YAML to confirm discovery without enabling the motors.

```bash
dexim-sharpa devices --mode hardware --config /path/to/live-left.yaml
```

The discovery command can return as soon as it sees a hand. The relay prints the first packet it forwards for each hand and port, including joint feedback on UDP `50000` and `50010`.

## Revert the setup

Stop Wave control on the **Host PC** with Ctrl-C. Then stop the relay on the **H2-Plus** with Ctrl-C. A relay launched with `--configure` removes its own SNAT rules and restores the forwarding values it changed. For manual setup, remove the two source NAT rules on the H2-Plus using the same Host PC IP you applied.

```bash
sudo iptables -t nat -D POSTROUTING -o eth10 \
  -s 192.168.125.103/32 -d 192.168.123.20/32 -j SNAT --to-source 192.168.123.163
sudo iptables -t nat -D POSTROUTING -o eth11 \
  -s 192.168.125.103/32 -d 192.168.124.10/32 -j SNAT --to-source 192.168.124.163
```

Restore the three interface forwarding values from before setup. If all three were disabled, use the following commands. The original session recorded global forwarding as `0` without recording the individual interface values.

```bash
sudo sysctl -w \
  net.ipv4.conf.enx9c69d3b47f86.forwarding=0 \
  net.ipv4.conf.eth10.forwarding=0 \
  net.ipv4.conf.eth11.forwarding=0
```

Remove the two temporary routes on the **Host PC**.

```bash
nmcli device modify wlp2s0 \
  -ipv4.routes '192.168.123.20/32 192.168.125.163' \
  -ipv4.routes '192.168.124.10/32 192.168.125.163'
ip -4 route get fibmatch 192.168.123.20
ip -4 route get fibmatch 192.168.124.10
```
