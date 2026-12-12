# H2-Plus routing for Sharpa Wave

On December 10, 2026, we tested the Host PC over Wi-Fi with the H2-Plus between it and the two Wave subnets. The Host PC runs MANUS, controls the Wave, and publishes joint telemetry. The H2-Plus forwards Wave network traffic. Thor's XR recorder can stay closed during setup and control.

| Device | Address | Interface or UDP ports |
| --- | --- | --- |
| Host PC | DHCP address, printed by `wave.sh network` | Wi-Fi |
| H2-Plus, Host PC side | `192.168.125.163` | `enx9c69d3b47f86` |
| H2-Plus, right Wave side | `192.168.123.163` | `eth10` |
| H2-Plus, left Wave side | `192.168.124.163` | `eth11` |
| Right Wave | `192.168.123.20` | Discovery `54321`, joint feedback `50010` |
| Left Wave | `192.168.124.10` | Discovery `54321`, joint feedback `50000` |

The relay forwards UDP discovery and joint feedback. TCP control on port `59999` also needs IP forwarding on the H2-Plus, source NAT for the current Host PC IP, and two Host PC routes. A DHCP address change requires restarting the relay with the new address.

## Apply the temporary setup

Run `./integrations/sharpa/tools/wave.sh network` on the **Host PC**. The launcher finds the Wi-Fi interface and source IP from the route to the H2-Plus, adds any missing routes to the active NetworkManager connection, and prints the relay command with the current IP. Pass the H2-Plus IP as an argument if it differs from `192.168.125.163`.

On the **H2-Plus**, stop any previous relay and run the printed command. It uses the H2-Plus routes to identify the three interfaces and the source NAT addresses. Leave it running while using the Waves.

```bash
sudo ./integrations/sharpa/tools/wave.sh relay HOST_PC_IP --configure
```

Set `WAVE_H2_IP=192.168.125.163` in the Host PC's `.local/teleop/host.env` to check both routes and TCP control ports before live startup. After a Wi-Fi reconnect, rerun `wave.sh network` and restart the H2-Plus relay if its destination address changed. [Two-hand launch and recording](../../README.md#two-wave-hands-on-the-host-pc)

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
