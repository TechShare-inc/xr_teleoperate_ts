# H2-Plus routing for Sharpa Wave

On December 10, 2026, we tested the Host PC over Wi-Fi with the H2-Plus between it and the two Wave subnets. The Host PC runs MANUS, controls the Wave, and publishes joint telemetry. The H2-Plus forwards Wave network traffic. Thor's XR recorder can stay closed during setup and control.

| Device | Address | Interface or UDP ports |
| --- | --- | --- |
| Host PC | `192.168.125.103` | `wlp2s0` |
| H2-Plus, Host PC side | `192.168.125.163` | `enx9c69d3b47f86` |
| H2-Plus, right Wave side | `192.168.123.163` | `eth10` |
| H2-Plus, left Wave side | `192.168.124.163` | `eth11` |
| Right Wave | `192.168.123.20` | Discovery `54321`, joint feedback `50010` |
| Left Wave | `192.168.124.10` | Discovery `54321`, joint feedback `50000` |

Both Waves answered the H2-Plus directly. Their discovery packets arrived on the hand-facing interfaces as broadcasts from source port `10000` to UDP `54321`. IPv4 forwarding was initially disabled globally. After adding per-interface forwarding, source NAT, and two Host PC routes, both hands answered the Host PC. The discovery relay let Wave SDK 5.1.0 identify both hands. The SDK opened a disarmed connection to the left Wave, but its joint feedback stayed stale with the discovery-only relay. The saved script also forwards the advertised joint feedback ports. Live joint feedback with that extension still needs verification.

## Apply the temporary setup

Run this once on the **H2-Plus**. Save the three original forwarding values before changing them. The source NAT rules apply only to traffic from the Host PC to the corresponding Wave. Update the Host PC address in the rules and relay command if it changes.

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

The discovery command can return as soon as it sees a hand. For the qualified left control session, verify that the left Wave is present and that the Host PC receives fresh left feedback on UDP `50000`. The relay prints the first packet it forwards for each hand and port. See the [standalone Host PC setup](../../README.md#ubuntu-wave-host-with-thor-xr-recording) for the control and recording commands. The current live controller uses the qualified left-hand configuration.

## Revert the setup

Stop Wave control on the **Host PC** with Ctrl-C. Then stop the relay on the **H2-Plus** with Ctrl-C. Remove the two source NAT rules on the H2-Plus.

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
