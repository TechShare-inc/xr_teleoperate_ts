<div align="center">
  <h1 align="center">xr_teleoperate</h1>
  <a href="https://www.unitree.com/" target="_blank">
    <img src="https://www.unitree.com/images/0079f8938336436e955ea3a98c4e1e59.svg" alt="Unitree LOGO" width="15%">
  </a>
  <p align="center">
    <a> English </a> | <a href="README_zh-CN.md">中文</a> | <a href="README_ja-JP.md">日本語</a>
  </p>
  <p align="center">
    <a href="https://github.com/unitreerobotics/xr_teleoperate/wiki" target="_blank"> <img src="https://img.shields.io/badge/GitHub-Wiki-181717?logo=github" alt="Unitree LOGO"></a> <a href="https://discord.gg/ZwcVwxv5rq" target="_blank"><img src="https://img.shields.io/badge/-Discord-5865F2?style=flat&logo=Discord&logoColor=white" alt="Unitree LOGO"> <a href="https://deepwiki.com/unitreerobotics/xr_teleoperate"><img src="https://deepwiki.com/badge.svg" alt="Ask DeepWiki"></a> </a>
  </p>
</div>


**H2-Plus with Sharpa Wave** · [Operator quick start](QUICKSTART.md)

# 📺 Video Demo

<p align="center">
  <table>
    <tr>
      <td align="center" width="50%">
        <a href="https://www.youtube.com/watch?v=OTWHXTu09wE" target="_blank">
          <img src="https://img.youtube.com/vi/OTWHXTu09wE/maxresdefault.jpg" alt="Video 1" width="75%">
        </a>
        <p><b> G1 (29DoF) + Dex3-1 </b></p>
      </td>
      <td align="center" width="50%">
        <a href="https://www.youtube.com/watch?v=pNjr2f_XHoo" target="_blank">
          <img src="https://img.youtube.com/vi/pNjr2f_XHoo/maxresdefault.jpg" alt="Video 2" width="75%">
        </a>
        <p><b> H1_2 (Arm 7DoF) </b></p>
      </td>
    </tr>
  </table>
</p>


# 🔖[Release Note](CHANGELOG.md)

## 🏷️ v1.6 (2026.7.29)

- support **H2** robot
- support **R1** robot (`R1_A5` / `R1_A7`)
- add **BrainCo** hand controller-input support
- use head-yaw-relative arm reference by default
- ...



# 0. 📖 Introduction

This repository implements **teleoperation** control of a **Unitree humanoid robot** using **XR (Extended Reality) devices** (such as Apple Vision Pro, PICO 4 Ultra Enterprise, or Meta Quest 3). 

> If you have never worked with a Unitree robot before, please at least read up to the “Application Development” chapter in the [official documentation](https://support.unitree.com/main/en) first.
Additionally, the [Wiki of this repo](https://github.com/unitreerobotics/xr_teleoperate/wiki) contains a wealth of background knowledge that you can reference at any time.

Here are the required devices and wiring diagram,

<p align="center">
  <a href="https://oss-global-cdn.unitree.com/static/55fb9cd245854810889855010da296f7_3415x2465.png">
    <img src="https://oss-global-cdn.unitree.com/static/55fb9cd245854810889855010da296f7_3415x2465.png" alt="System Diagram" style="width: 100%;">
  </a>
</p>


The currently supported devices in this repository:

<table>
  <tr>
    <th align="center">🤖 Robot</th>
    <th align="center">⚪ Status</th>
  </tr>
  <tr>
    <td align="center"><a href="https://www.unitree.com/g1" target="_blank">G1 (29 DoF)</a></td>
    <td align="center">✅ Complete</td>
  </tr>
  <tr>
    <td align="center"><a href="https://www.unitree.com/g1" target="_blank">G1 (23 DoF)</a></td>
    <td align="center">✅ Complete</td>
  </tr>
  <tr>
    <td align="center"><a href="https://www.unitree.com/h1" target="_blank">H1 (4‑DoF arm)</a></td>
    <td align="center">✅ Complete</td>
  </tr>
  <tr>
    <td align="center"><a href="https://www.unitree.com/h1" target="_blank">H1_2 (7‑DoF arm)</a></td>
    <td align="center">✅ Complete</td>
  </tr>
  <tr>
    <td align="center"><a href="https://www.unitree.com/h2" target="_blank">H2 (7‑DoF arm)</a></td>
    <td align="center">✅ Complete</td>
  </tr>
  <tr>
    <td align="center"><a href="https://www.unitree.com/R1" target="_blank">R1 (5‑DoF arm)</a></td>
    <td align="center">✅ Complete</td>
  </tr>
  <tr>
    <td align="center"><a href="https://www.unitree.com/R1" target="_blank">R1 (7‑DoF arm)</a></td>
    <td align="center">✅ Complete</td>
  </tr>
  <tr>
    <td align="center"><a href="https://www.unitree.com/Dex1-1" target="_blank">Dex1‑1 gripper</a></td>
    <td align="center">✅ Complete</td>
  </tr>
  <tr>
    <td align="center"><a href="https://www.unitree.com/Dex3-1" target="_blank">Dex3‑1 dexterous hand</a></td>
    <td align="center">✅ Complete</td>
  </tr>
  <tr>
    <td align="center"><a href="https://support.unitree.com/home/en/G1_developer/inspire_dfx_dexterous_hand" target="_blank">Inspire dexterous hand</a></td>
    <td align="center">✅ Complete</td>
  </tr>
  <tr>
    <td style="text-align: center;"> <a href="https://www.brainco-hz.com/docs/revolimb-hand/" target="_blank"> BrainCo dexterous hand </td>
    <td style="text-align: center;"> &#9989; Complete </td>
  </tr>
  <tr>
    <td align="center"> ··· </td>
    <td align="center"> ··· </td>
  </tr>
</table>



# 1. 📦 Installation

We tested our code on Ubuntu 20.04 and Ubuntu 22.04, other operating systems may be configured differently. This document primarily describes the **default mode**.

For more information, you can refer to [Official Documentation ](https://support.unitree.com/home/zh/Teleoperation) and [OpenTeleVision](https://github.com/OpenTeleVision/TeleVision).

## 1.1 📥 basic

```bash
# Create a conda environment
(base) unitree@Host:~$ conda create -n tv python=3.10 pinocchio=3.1.0 numpy=1.26.4 -c conda-forge
(base) unitree@Host:~$ conda activate tv
# Clone this repo
(tv) unitree@Host:~$ git clone https://github.com/unitreerobotics/xr_teleoperate.git
(tv) unitree@Host:~$ cd xr_teleoperate
# Shallow clone submodule
(tv) unitree@Host:~/xr_teleoperate$ git submodule update --init --depth 1
```

```bash
# Install the bundled TeleImager package
(tv) unitree@Host:~/xr_teleoperate$ cd teleop/teleimager
(tv) unitree@Host:~/xr_teleoperate/teleop/teleimager$ pip install -e . --no-deps
```

```bash
# Install televuer submodule
(tv) unitree@Host:~/xr_teleoperate$ cd teleop/televuer
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ pip install -e .

# Configure SSL certificates for the televuer module so that XR devices (e.g., Pico / Quest / Apple Vision Pro) can securely connect via HTTPS / WebRTC
# 1. Generate certificate files
# 1.1 For Pico / Quest XR devices
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ openssl req -x509 -nodes -days 365 -newkey rsa:2048 -keyout key.pem -out cert.pem
# 1.2 For Apple Vision Pro
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ openssl genrsa -out rootCA.key 2048
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ openssl req -x509 -new -nodes -key rootCA.key -sha256 -days 365 -out rootCA.pem -subj "/CN=xr-teleoperate"
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ openssl genrsa -out key.pem 2048
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ openssl req -new -key key.pem -out server.csr -subj "/CN=localhost"
# Create server_ext.cnf file with the following content (IP.2 should match your host IP, e.g., 192.168.123.2. Use ifconfig or similar to check)
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ vim server_ext.cnf
subjectAltName = @alt_names
[alt_names]
DNS.1 = localhost
IP.1 = 192.168.123.164
IP.2 = 192.168.123.2
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ openssl x509 -req -in server.csr -CA rootCA.pem -CAkey rootCA.key -CAcreateserial -out cert.pem -days 365 -sha256 -extfile server_ext.cnf
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ ls
build  cert.pem  key.pem  LICENSE  pyproject.toml  README.md  rootCA.key  rootCA.pem  rootCA.srl  server.csr  server_ext.cnf  src  test
# Copy rootCA.pem to Apple Vision Pro via AirDrop and install it

# Enable firewall
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ sudo ufw allow 8012

# 2. Configure certificate paths, choose one method
# 2.1 User config directory (optional)
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ mkdir -p ~/.config/xr_teleoperate/
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ cp cert.pem key.pem ~/.config/xr_teleoperate/
# 2.2 Environment variables (optional)
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ echo 'export XR_TELEOP_CERT="$HOME/xr_teleoperate/teleop/televuer/cert.pem"' >> ~/.bashrc
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ echo 'export XR_TELEOP_KEY="$HOME/xr_teleoperate/teleop/televuer/key.pem"' >> ~/.bashrc
(tv) unitree@Host:~/xr_teleoperate/teleop/televuer$ source ~/.bashrc
```



## 1.2 🕹️ unitree_sdk2_python

```bash
# Install unitree_sdk2_python library which handles communication with the robot
(tv) unitree@Host:~$ git clone https://github.com/unitreerobotics/unitree_sdk2_python.git
(tv) unitree@Host:~$ cd unitree_sdk2_python
(tv) unitree@Host:~/unitree_sdk2_python$ pip install -e .
```

> **Note 1:** For `xr_teleoperate` versions **v1.1 and above**, please ensure that the `unitree_sdk2_python` repository is checked out to a commit **equal to or newer than** [404fe44d76f705c002c97e773276f2a8fefb57e4](https://github.com/unitreerobotics/unitree_sdk2_python/commit/404fe44d76f705c002c97e773276f2a8fefb57e4).
>
> **Note 2**: The [unitree_dds_wrapper](https://github.com/unitreerobotics/unitree_dds_wrapper) in the original h1_2 branch was a temporary version. It has now been fully migrated to the official Python-based control and communication library: [unitree_sdk2_python](https://github.com/unitreerobotics/unitree_sdk2_python).
>
> **Note 3**: All identifiers in front of the command are meant for prompting: **Which device and directory the command should be executed on**.
>
> In the Ubuntu system's `~/.bashrc` file, the default configuration is: `PS1='${debian_chroot:+($debian_chroot)}\u@\h:\w\$ '`
>
> Taking the command `(tv) unitree@Host:~$ pip install meshcat` as an example:
>
> - `(tv)` Indicates the shell is in the conda environment named `tv`.
> - `unitree@Host:~` Shows the user `\u` `unitree` is logged into the device `\h` `Host`, with the current working directory `\w` as `$HOME`.
> - `$` shows the current shell is Bash (for non-root users).
> - `pip install meshcat` is the command `unitree` wants to execute on `Host`.
>
> You can refer to [Harley Hahn's Guide to Unix and Linux](https://www.harley.com/unix-book/book/chapters/04.html#H)  and  [Conda User Guide](https://docs.conda.io/projects/conda/en/latest/user-guide/getting-started.html) to learn more.



## 1.3 🚀 Launch Parameter Description

- **Basic control parameters**

|      ⚙️ Parameter      |                        📜 Description                         |                     🔘 Available Options                      |     📌 Default     |
| :-------------------: | :----------------------------------------------------------: | :----------------------------------------------------------: | :---------------: |
|     `--frequency`     |            Set the FPS for recording and control             |                  Any reasonable float value                  |       30.0        |
|    `--input-mode`     |       Choose the XR pose tracking source        |   `hand` (hand tracking), `controller` (controller tracking)   | `controller` for `sharpa_wave`, `hand` otherwise |
|   `--display-mode`    |  Choose XR display mode (how to view the robot perspective)  | `immersive` (immersive)`ego` (pass-through + small first-person window)`pass-through` (pass-through only) |    `immersive`    |
|        `--arm`        |      Select the robot arm type (see 0. 📖 Introduction)       | `G1_29` `G1_23` `H1_2` `H1` `H2` `R1_A5` `R1_A7` |      `G1_29`      |
|        `--ee`         | Select the end-effector type of the arm (see 0. 📖 Introduction) | `dex1` `dex1_internal` `dex3` `inspire_ftp` `inspire_dfx` `brainco` `sharpa_wave` |       None        |
| `--wave-remote` | Coordinate both hands with XR on a trusted robot LAN | Flag (enabled by `ts_teleop xr`) | Off |
| `--wave-host` | Select a remote Wave controller | Host PC IPv4 address | UDP discovery |
| `--wave-endpoint` | Subscribe to telemetry from a separately operated Wave host | TCP endpoint with `--ee sharpa_wave --record` | None |
| `--wave-node-id` | Match the left Wave publisher ID | Node ID | `sharpa-left` |
| `--wave-right-endpoint` | Subscribe to right Wave telemetry | TCP endpoint with `--ee sharpa_wave --record` | None |
| `--wave-right-node-id` | Match the right node ID in the Wave host's YAML | Node ID | `sharpa-right` |
| `--wave-max-sample-age` | Maximum age in seconds for a Wave sample recorded from the host | Positive number | `0.3` |
|   `--img-server-ip`   | Set the image server IP address for receiving image streams and configuring WebRTC signaling |                        `IPv4` address                        | `192.168.123.164` |
| `--network-interface` |    Set the network interface for CycloneDDS communication    |                    Network Interface Name                    |      `None`       |

- **Mode switch parameters**

| ⚙️ Parameter  |                        📜 Description                         |
| :----------: | :----------------------------------------------------------: |
|  `--motion`  | **Enable motion control mode** When enabled, the teleoperation program can run alongside the robot’s motion control program.In **hand tracking** mode, the [R3 controller](https://www.unitree.com/cn/R3) can be used to control normal robot walking; in **controller tracking** mode, H2 joystick control requires `--locomotion`.<br />Note: Only `Regular mode` (R1+X) is supported, `Running mode` (R2+A) is not supported. |
| `--headless` | **Enable headless mode** For running the program on devices without a display, e.g., the Development Computing Unit (PC2). |
|   `--sim`    | **Enable [simulation mode](https://github.com/unitreerobotics/unitree_sim_isaaclab)** |
|   `--ipc`    | **Inter-process communication mode** Allows controlling the xr_teleoperate program’s state via IPC. Suitable for interaction with agent programs. |
|  `--record`  | **Enable data recording mode** Press **r** to start teleoperation, then **s** to start recording; press **s** again to stop and save the episode. Press **s** repeatedly to repeat the process. |
| `--task-dir` | Path to save recorded data. Default: `./utils/data/` |
| `--task-name` | Task file name for recording. Default: `pick cube` |
| `--task-goal` | Task goal recorded in the json file. Default: `pick up cube.` |
| `--task-desc` | Task description recorded in the json file. Default: `task description` |
| `--task-steps` | Task steps recorded in the json file. Default: `step1: do this; step2: do that;` |

## 1.4 🔄 State Transition Diagram

<p align="center">
  <a href="https://oss-global-cdn.unitree.com/static/712c312b0ac3401f8d7d9001b1e14645_11655x4305.jpg">
    <img src="https://oss-global-cdn.unitree.com/static/712c312b0ac3401f8d7d9001b1e14645_11655x4305.jpg" alt="System Diagram" style="width: 85%;">
  </a>
</p>

# 2. 💻 Simulation Deployment

## 2.1 📥 Environment Setup


First, install [unitree_sim_isaaclab](https://github.com/unitreerobotics/unitree_sim_isaaclab). Follow that repo’s README.

Then launch the simulation with a G1(29 DoF) and Dex3 hand configuration:

```bash
(base) unitree@Host:~$ conda activate unitree_sim_env
(unitree_sim_env) unitree@Host:~$ cd ~/unitree_sim_isaaclab
(unitree_sim_env) unitree@Host:~/unitree_sim_isaaclab$ python sim_main.py --device cpu --enable_cameras --task Isaac-PickPlace-Cylinder-G129-Dex3-Joint --enable_dex3_dds --robot_type g129
```

💥💥💥 NOTICE❗

> **After simulation starts, click once in the window to activate it.**
>
> The terminal will show:  `controller started, start main loop...`

Here is the simulation GUI:

<p align="center">   <a href="https://oss-global-cdn.unitree.com/static/bea51ef618d748368bf59c60f4969a65_1749x1090.png">     <img src="https://oss-global-cdn.unitree.com/static/bea51ef618d748368bf59c60f4969a65_1749x1090.png" alt="Simulation UI" style="width: 75%;">   </a> </p>

## 2.2 🚀 Launch

This program supports XR control of a physical robot or in simulation. Choose modes with command-line arguments:

Assuming hand tracking with G1(29 DoF) + Dex3 in simulation with recording:

```bash
(tv) unitree@Host:~$ cd ~/xr_teleoperate/teleop/
(tv) unitree@Host:~/xr_teleoperate/teleop/$ python teleop_hand_and_arm.py --input-mode=hand --arm=G1_29 --ee=dex3 --sim --record
# Simplified (defaults apply):
(tv) unitree@Host:~/xr_teleoperate/teleop/$ python teleop_hand_and_arm.py --ee=dex3 --sim --record
```

After the program starts, the terminal shows:

<p align="center">   <a href="https://oss-global-cdn.unitree.com/static/735464d237214f6c9edf8c7db9847a0a_1874x1275.png">     <img src="https://oss-global-cdn.unitree.com/static/735464d237214f6c9edf8c7db9847a0a_1874x1275.png" alt="Terminal Start Log" style="width: 75%;">   </a> </p>

Next steps:

1. Wear your XR headset (e.g. Apple Vision Pro, PICO4, etc.)

2. Connect to the corresponding Wi‑Fi

3. Only proceed if your head camera has WebRTC enabled (`cam_config_server.yaml → head_camera → enable_webrtc: true`); otherwise jump to Step 4. Open a browser (e.g. Safari or PICO Browser) and go to:  
   **https://192.168.123.164:60001**

   > **Note 1:** This IP is the address of **PC2**—the machine running teleimager service.  
   > **Note 2:** You may see a warning page like step 4. Click **Advanced**, then **Proceed to IP (unsafe)**. Once the page loads, press the **start** button in the top-left corner; if you see the head-camera preview, the check is successful.
   >
   > <p align="center">
   >   <a href="https://oss-global-cdn.unitree.com/static/777f9c6f42d74eb2a6438d1509a73025_2475x1574.jpg">
   >     <img src="https://oss-global-cdn.unitree.com/static/777f9c6f42d74eb2a6438d1509a73025_2475x1574.jpg" alt="webrtc_unsafe" style="width: 50%;">
   >   </a>
   > </p>
   >
   > **Note 3:** This step serves two purposes:  
   >
   > 1. Verify that the teleimager service is running correctly.  
   > 2. Manually trust the WebRTC self-signed certificate.  
   >
   > Once this has been done on the same device with the same certificate, you can skip it on subsequent launches.

4. Open a browser (e.g. Safari or PICO Browser) and go to:  `https://192.168.123.2:8012/?ws=wss://192.168.123.2:8012`

   > **Note 1**: This IP must match your **Host** IP (check with `ifconfig`).
   > 
   > **Note 2**: Use `https://vuer.ai?ws=wss://192.168.123.2:8012` for PICO if the websocket connection cannot be set.
   > 
   > **Note 3**: You may see a warning page. Click **Advanced**, then **Proceed to IP (unsafe)**.

   <p align="center">
     <a href="https://oss-global-cdn.unitree.com/static/cef18751ca6643b683bfbea35fed8e7c_1279x1002.png">
       <img src="https://oss-global-cdn.unitree.com/static/cef18751ca6643b683bfbea35fed8e7c_1279x1002.png" alt="vuer_unsafe" style="width: 50%;">
     </a>
   </p>

5. In the Vuer web, click **Virtual Reality**. Allow all prompts to start the VR session.

   <p align="center">  <a href="https://oss-global-cdn.unitree.com/static/fdeee4e5197f416290d8fa9ecc0b28e6_2480x1286.png">    <img src="https://oss-global-cdn.unitree.com/static/fdeee4e5197f416290d8fa9ecc0b28e6_2480x1286.png" alt="Vuer UI" style="width: 75%;">  </a> </p>

6. You’ll see the robot’s first-person view in the headset. The terminal prints connection info:

   ```bash
   websocket is connected. id:dbb8537d-a58c-4c57-b49d-cbb91bd25b90
   default socket worker is up, adding clientEvents
   Uplink task running. id:dbb8537d-a58c-4c57-b49d-cbb91bd25b90
   ```

7. Align your arm to the **robot’s initial pose** to avoid sudden movements at start:

   <p align="center">  <a href="https://oss-global-cdn.unitree.com/static/2522a83214744e7c8c425cc2679a84ec_670x867.png">    <img src="https://oss-global-cdn.unitree.com/static/2522a83214744e7c8c425cc2679a84ec_670x867.png" alt="Initial Pose" style="width: 25%;">  </a> </p>

8. Press **r** in the terminal to begin teleoperation. You can now control the robot arm and dexterous hand.

9. During teleoperation, press **s** to start recording; press **s** again to stop and save. Repeatable process.

<p align="center">  <a href="https://oss-global-cdn.unitree.com/static/f5b9b03df89e45ed8601b9a91adab37a_2397x1107.png">    <img src="https://oss-global-cdn.unitree.com/static/f5b9b03df89e45ed8601b9a91adab37a_2397x1107.png" alt="Recording Process" style="width: 75%;">  </a> </p>

> **Note 1**: Recorded data is stored in `xr_teleoperate/teleop/utils/data` by default, with usage instructions at this repo:  [unitree_IL_lerobot](https://github.com/unitreerobotics/unitree_IL_lerobot/tree/main?tab=readme-ov-file#data-collection-and-conversion).
>
> **Note 2**: Please pay attention to your disk space size during data recording.
>
> **Note 3**: In v1.4 and above, the “record image” window has been removed.

## 2.3 🔚 Exit

Press **q** in the terminal (or “record image” window) to quit.



# 3. 🤖 Physical Deployment

Physical deployment steps are similar to simulation, with these key differences:

## 3.1 🖼️ Image Service

For the H2-Plus demo, use the [bundled Thor camera service](#thor-camera-setup) instead of the separate PC2 installation below.

In the simulation environment, the image service is automatically enabled. For physical deployment, you need to manually start the image service based on your specific camera hardware. The steps are as follows:

1. Install the image service program on the **Development Computing Unit PC2** of the Unitree robot (G1/H1/H1_2, etc.)

   ```bash
   # SSH into PC2 and download the image service repository
   
   (base) unitree@PC2:~$ cd ~
   (base) unitree@PC2:~$ git clone https://github.com/silencht/teleimager
   
   # Configure the environment according to the instructions in the teleimager repository README: https://github.com/silencht/teleimager/blob/main/README.md
   ```

2. On the **local host**, execute the following commands:

   ```bash
   # Copy the `key.pem` and `cert.pem` files configured in Section 1.1 from the **local host** `xr_teleoperate/teleop/televuer` directory to the corresponding path on PC2
   
   # These two files are required by teleimager to start the WebRTC service
   (tv) unitree@Host:~$ scp ~/xr_teleoperate/teleop/televuer/key.pem ~/xr_teleoperate/teleop/televuer/cert.pem unitree@192.168.123.164:~/teleimager
   
   # On PC2, configure the certificate path according to the teleimager repository README, for example:
   (teleimager) unitree@PC2:~$ cd teleimager
   (teleimager) unitree@PC2:~$ mkdir -p ~/.config/xr_teleoperate/
   (teleimager) unitree@PC2:~/teleimager$ cp cert.pem key.pem ~/.config/xr_teleoperate/
   ```

3. On the **development computing unit PC2**, configure `cam_config_server.yaml` according to the teleimager documentation and start the image service.

   ```bash
   (teleimager) unitree@PC2:~/image_server$ python -m teleimager.image_server
   
   # The following command works the same way
   (teleimager) unitree@PC2:~/image_server$ teleimager-server
   ```

4. On the **local host**, execute the following command to subscribe to the images

   ```bash
   (tv) unitree@Host:~$ cd ~/xr_teleoperate/teleop/teleimager/src
   (tv) unitree@Host:~/xr_teleoperate/teleop/teleimager/src$ python -m teleimager.image_client --host 192.168.123.164
   
   # If the WebRTC image stream is set up, you can also open the URL [https://192.168.123.164:60001](https://192.168.123.164:60001) in a browser and click the Start button to test.
   ```

   

## 3.2 ✋ Inspire Hand Service (optional)

> **Note 1**: Skip this if your config does not use the Inspire hand.
>
> **Note 2**: For G1 robot with [Inspire DFX hand](https://support.unitree.com/home/zh/G1_developer/inspire_dfx_dexterous_hand), related issue [#46](https://github.com/unitreerobotics/xr_teleoperate/issues/46).
>
> **Note 3**: For [Inspire FTP hand]((https://support.unitree.com/home/zh/G1_developer/inspire_ftp_dexterity_hand)), related issue [#48](https://github.com/unitreerobotics/xr_teleoperate/issues/48). FTP dexterous hand is now supported. Please refer to the `--ee` parameter for configuration.

First, use [this URL: DFX_inspire_service](https://github.com/unitreerobotics/DFX_inspire_service) to clone the dexterous hand control interface program. And Copy it to **PC2** of  Unitree robots. 

On Unitree robot's **PC2**, execute command:

```bash
unitree@PC2:~$ sudo apt install libboost-all-dev libspdlog-dev
# Build project
unitree@PC2:~$ cd DFX_inspire_service && mkdir build && cd build
unitree@PC2:~/DFX_inspire_service/build$ cmake ..
unitree@PC2:~/DFX_inspire_service/build$ make -j6

# (For unitree g1) Terminal 1.
unitree@PC2:~/DFX_inspire_service/build$ sudo ./inspire_g1
# or (For unitree h1) Terminal 1.
unitree@PC2:~/DFX_inspire_service/build$ sudo ./inspire_h1 -s /dev/ttyUSB0

# Terminal 2. Run example
unitree@PC2:~/DFX_inspire_service/build$ ./hand_example
```

If two hands open and close continuously, it indicates success. Once successful, close the `./hand_example` program in Terminal 2.



## 3.3 ✋ BrainCo Hand Service (Optional)

Please refer to the [Repo README](https://github.com/unitreerobotics/brainco_hand_service) for setup instructions.

## 3.4 ✋ Unitree Dex1_1 Service (Optional)

Please refer to the [Repo README](https://github.com/unitreerobotics/dex1_1_service) for setup instructions.

For a G1-29 equipped with internally wired Dex1 grippers, use `--arm G1_29 --ee dex1_internal`. This mode controls the left and right grippers through motor indices 31 and 33 in the G1 low-level command, so there is no need to start the external Dex1 service. Whether the internally wired grippers can be controlled through `rt/arm_sdk` has not yet been verified; therefore, using `--motion` at the same time is currently unsupported.

### Sharpa Wave with Manus

#### H2-Plus dual-hand quick start

For the evaluated H2-Plus and two Wave hands, use an Ubuntu x86-64 Host PC with Git, curl, either uv or Python 3.10 with venv support, and Git access to TechShare's Dexim Core and CLI Common. Connect the MANUS dongle and license key and complete the [MANUS Linux USB and licensing setup](integrations/sharpa/README.md#official-manus-sdk-on-linux).

For an internal handoff, a maintainer with Git access can run `./ts_teleop package` in the repository. Give the resulting `.local/teleop/ts-wave-host-<commit>.tar.gz` only to colleagues authorized to use Dexim. It contains the committed Host PC code and pinned Dexim wheels. It excludes SDK downloads, local configuration, captures and recordings. Follow the [operator quick start](QUICKSTART.md) to use the archive without Git credentials.

For a source checkout, run these commands on the Host PC with internet access for setup.

```bash
git clone -b feature/manus-sharpa-remote https://github.com/TechShare-inc/xr_teleoperate_ts.git
cd xr_teleoperate_ts
./ts_teleop setup
./ts_teleop calibrate
./ts_teleop check
```

Setup downloads [Wave 5.1.0](https://github.com/sharpa-robotics/sharpa-wave-sdk/releases/tag/v5.1.0), [Sharpa V4.0](https://github.com/sharpa-robotics/sharpa-manus-sdk/tree/b87bff567c82905dd591d91f08be59fb90a604df) and [MANUS Core 3.2.1 for Linux](https://www.manus-meta.com/resources/downloads) directly from their publishers. It verifies SHA-256 before extraction and reuses the files in `.local/teleop/wave-assets/` on subsequent runs. The SDKs and your calibration files stay local. No Git LFS or system-wide SDK installation is needed for this workflow.

Setup creates a private Python environment and fills in missing files in `.local/teleop/` using the evaluated hand serials, glove IDs and profiles. Existing YAML, captures and `host.env` overrides take precedence. No environment activation is needed. Follow the [guided MANUS procedure](integrations/sharpa/README.md#guided-manus-calibration) for both gloves or select one with `./ts_teleop calibrate left` or `./ts_teleop calibrate right`. The optional check compares the pair and checks file paths without connecting to hardware.

To use existing SDKs instead, run `./ts_teleop setup --assets ~/wave-assets`. Keep this directory in place. You can skip calibration if you supply matching captures for both gloves and the same SDK.

```text
~/wave-assets/
  sharpa-wave-sdk/{VERSION,lib/,python/}
  sharpa-manus-sdk/retargeting_alg_release_V4.0/
  manus-sdk/Python/setup.py
  left-manus.cal, left-neutral.json     (optional matching pair)
  right-manus.cal, right-neutral.json   (optional matching pair)
```

The original evaluation used MANUS 3.1.1. To keep that binding on a fresh host, append `--legacy-manus` to setup and omit `manus-sdk/`. This requires Git LFS, a C++17 compiler and private TechShare MANUS repository access. For 3.1.1 or remote MANUS Core, calibrate in MANUS Core first and use `./ts_teleop calibrate-neutral` in place of `./ts_teleop calibrate`. Recapture neutral alignment when switching SDKs.

#### Thor camera setup

Use the full checkout on JetPack ARM64. Run `./ts_teleop setup thor` once as your usual user, then `./ts_teleop doctor thor`. See the [quick start](QUICKSTART.md#first-time-on-thor) for the two-machine workflow. Internet access is needed during installation. Setup uses apt for missing packages, initializes only the required TeleVuer submodule and keeps the rest under `.local/teleop/`.

- `xr/` uses a local micromamba environment with Python 3.10, Pinocchio 3.1.0, CasADi 3.6.7, Unitree SDK2 and the bundled TeleImager client. The installer builds CycloneDDS 0.10.5 locally for the 0.10.2 Python binding.
- `camera/` uses the JetPack system Python with system packages for GStreamer and the TeleImager `thor` extra.
- Doctor uses sudo to start the relay as a transient systemd service on system Python. No environment activation is needed.

For an existing installation, create `.local/teleop/thor.env` before setup. Only set the overrides you need. The launcher reads this Bash file for XR, replay, camera, setup and doctor. A custom interpreter tells setup to check that environment and leave its packages alone.

```bash
# TS_THOR_IP=192.168.123.164
# WAVE_XR_PYTHON=/absolute/path/to/xr/bin/python
# TS_CAMERA_PYTHON=/absolute/path/to/camera/bin/python
# XR_TELEOP_CERT=/absolute/path/to/cert.pem
# XR_TELEOP_KEY=/absolute/path/to/key.pem
```

Setup generates a self-signed certificate only when both default files are absent and no custom paths are configured. Set `TS_THOR_IP` to the headset-facing IPv4 address before first setup. Use the certificate procedure in section 1.1 for headsets requiring a trusted CA. Existing keys and certificates are preserved. If you change addresses, supply a matching pair.

After each reboot run `./ts_teleop doctor thor` to start or reuse the camera and relay services. It calls the Thor site script `bash ~/techshare_ws/camera_init.sh` and checks both wrist devices before storing the boot ID in `~/.cache/ts_teleop/camera-boot`. All worktrees for that user share this marker. Doctor skips initialization while the camera service is running. Setup alone does not run this script.

The doctor checks imports, the Unitree CRC library, NVIDIA plugins, certificates, camera device paths, local addresses, the camera configuration port and the relay's registered Host PC. `WAIT` denotes runtime checks and does not fail installation. A registered host can still be initializing. Wait for Wave ready on the Host PC.

With camera services stopped, use `./ts_teleop camera --check` to verify capture without running the robot. If Argus is stuck, see [manual camera recovery](QUICKSTART.md#recover-a-stalled-head-camera). Only `./ts_teleop camera recover` requests a daemon restart.

Check [cam_config_server.yaml](teleop/teleimager/cam_config_server.yaml) against the devices on Thor. The head uses Argus sensor 0 at 1920×1080. The wrists use UYVY on `/dev/video2` and `/dev/video3` at 1920×1536. All three run at 30 fps. GStreamer scales the head stream to 1280×720 and each wrist stream to 960×768 before encoding. In the YAML, `capture_shape` sets the device mode and `image_shape` sets the streamed and recorded resolution, both in `[height, width]` order. The `low_shape` field sets the low preset.

| Output preset | Head | Each wrist |
| --- | --- | --- |
| `native` | 1920×1080 | 1920×1536 |
| `balanced` (default) | 1280×720 | 960×768 |
| `low` | 960×540 | 640×512 |

For a foreground launch with cameras stopped, run `./ts_teleop camera --preset low`. Add `--check` to capture test frames and exit. The flag overrides `TS_CAMERA_PRESET` for that launch.

For doctor-managed cameras, set `TS_CAMERA_PRESET=low` in `.local/teleop/thor.env`. Close XR, run `./ts_teleop doctor thor --restart camera`, then start XR again so it reads the new dimensions. The first 90 wrist frames are discarded during warmup. Head WebRTC uses the XR certificates in `~/.config/xr_teleoperate/` or `XR_TELEOP_CERT` and `XR_TELEOP_KEY`. Pass `--img-server-ip THOR_IP` to XR if the headset reaches Thor at an address other than `192.168.123.164`.

For live stereoscopic video, follow [H2-Plus stereo VR](QUICKSTART.md#h2-plus-stereo-vr). See the [command cheatsheet](STEREO_CHEATSHEET.md) for daily use. Mono remains the default. Stereo uses the same WebRTC endpoint and doubles the published head width.

#### H2 controller mode

Leave the whole-body controller active for physical H2 XR and replay. Both default to `--motion` and use `rt/arm_sdk`. Before arm control they check the active controller and wait for H2 FSM 4 or 703. They never switch modes automatically. See the [operator procedure](QUICKSTART.md#what-happens-before-standby). Only use `--debug` with a robot already prepared for low-level control. Other physical low-level XR paths also require the operator to prepare the mode.

See [experimental H2 walking](QUICKSTART.md#experimental-h2-walking) for the separate R3 operator (`--r3`) and XR joystick (`--locomotion`) workflows. The default demo sends no joystick locomotion commands. Running is unsupported.

#### Direct XR control of Sharpa on H2

Use this mode for a Thor-only demo with XR controllers or headset hand tracking. It skips the Host PC, MANUS gloves and relay. The default command without `--ee sharpa` still uses remote MANUS and Sharpa V4.

Install the aarch64 Wave SDK 5.1.0 under `/opt/sharpa-wave-sdk` on Thor. Check the serial numbers and firmware in `integrations/sharpa/examples/{left,right}-profile.yaml`. From the repository root, use a separate Python 3.10 environment for the Wave dependencies. The setup flag skips building the MANUS binding. It has no effect on hardware operation.

```bash
python3.10 -m venv integrations/sharpa/.venv
integrations/sharpa/.venv/bin/python integrations/sharpa/tools/setup_wave.py --mock
```

If Python 3.10 is available through Conda, activate that environment and use `python -m venv` in the first command. XR automatically finds the resulting environment. Use `--wave-python PATH` for another interpreter or `--sharpa-sdk-root DIR` for a different SDK location.

**Launching either command moves the H2 arms to standby.** Choose one mode. In controller mode each trigger curls the corresponding fingers. In hand mode XR finger bends drive the flexion joints. Other axes retain their initial targets.

```bash
./ts_teleop xr --ee sharpa --record
./ts_teleop xr --ee sharpa --input-mode hand --record
```

Use [the same keyboard controls](QUICKSTART.md#thor-keyboard-controls) in both modes. For camera-only startup, run `./ts_teleop doctor thor --restart camera` before XR. Use `--sharpa-side left` or `--sharpa-side right` for one hand. Full physical replay needs both hands recorded and the remote Wave service. The `--wave-neutral` option is available only for remote MANUS.

A separate single-hand local MANUS configuration can be run with `./ts_teleop xr --wave-config /path/to/left.yaml --wave-python /path/to/wave/bin/python --record` when its SDK and camera service are already installed and running as appropriate. This legacy mode uses **R** to start, **S** to toggle recording and **Q** to exit.

#### Ubuntu Wave host with Thor XR recording

Connect the Host PC by Wi-Fi to the router on the same `192.168.125.0/24` LAN as Thor's USB Ethernet adapter (`192.168.125.163`). Disable client isolation on this trusted robot LAN. The Host PC needs NetworkManager with permission to modify the active connection. Thor needs `ip` and `iptables`.

Use one terminal on each machine. **Clear the workspace before launching XR. XR moves the arms to standby on startup.**

| Machine | Command | Purpose |
|---|---|---|
| Thor | `./ts_teleop doctor thor` | Start or reuse the camera and relay. Only relay management uses sudo. |
| Host PC | `./ts_teleop wave` | Start when the relay is listening. Wait for Wave standby. |
| Thor | `./ts_teleop xr --record --task-name demo` | Run interactive XR. Omit `--record` for tracking alone. |

**Q closes XR and leaves the camera and relay running.** Repeat the XR command for another session. Use `./ts_teleop doctor thor --status` to find service PIDs and logs. Exit XR and run `./ts_teleop doctor thor --stop` in the same checkout after your last session. See [service controls](QUICKSTART.md#manage-thor-services) for individual stops, restarts and diagnostics.

For manual startup, stop managed services first and run `sudo ./ts_teleop relay`, `./ts_teleop camera` and `./ts_teleop xr --record` in separate Thor terminals. Stop manually launched services with Ctrl+C in their own terminals.

For the H2 remote Wave demo, use the [Thor keyboard controls](QUICKSTART.md#thor-keyboard-controls). **Space** starts or pauses tracking. **R** toggles recording. **H** returns to standby and **Q** exits XR. Both save an active recording and wait for Wave standby confirmation before returning the arms home. A lost session or unconfirmed stop skips this return. See [replay controls](QUICKSTART.md#replay-an-episode-on-thor) for playback and automatic return.

Thor owns the session, arm IK, cameras and dataset. Use XR controllers for wrist tracking by default or `--input-mode hand` for optical hand tracking. The Host PC keeps the glove-to-hand loop local. It acknowledges episode boundaries and streams joint measurements and accepted targets. Only Thor writes the episode.

Thor learns the Host PC address from a TCP registration on port 5579. XR queries the local relay over loopback, checks the registered service over UDP 5578, then connects directly for control on TCP 5578 and telemetry on TCP 5556 and 5557. The service binds to the Host PC address used to reach Thor. Keep this LAN isolated and restrict access to these peers. Registration and control are unauthenticated. Thor needs `pyzmq` and `msgpack` in its XR environment. Synchronize the clocks for recording and replay.

After a DHCP change, restart Wave. The relay can stay running and accept the new address. A second Host PC cannot replace a live registration. Use `./ts_teleop xr --host IP` to select an already running service directly. See [manual networking and rollback](integrations/sharpa/H2-plus-wave-network.md).

A lost XR heartbeat for one second returns the hands to standby. Restart XR and explicitly start a new session. A hardware or MANUS fault can end the host process. Check its printed report under `.local/teleop/runs/` before restarting. A recording failure alone leaves tracking available.

#### Two Wave hands on the Host PC

For custom installations set `WAVE_CLI`, `WAVE_LEFT_CONFIG`, `WAVE_RIGHT_CONFIG` and any SDK library variables in the operator-owned Bash file `.local/teleop/host.env`. The default Thor gateway is `192.168.125.163`. For a different address set `WAVE_H2_IP` on the Host PC and pass the same value to the relay on Thor. Use the same SDK installation for both hands. Each site YAML needs a unique node ID and a distinct TCP publisher port with `bind_data: true`. The host advertises the configured ports and node IDs to Thor. The original pair `sharpa` / `sharpa-right` publishes as `sharpa-left` / `sharpa-right` without editing existing YAML. For an older independent publisher, pass `--wave-node-id sharpa` with its explicit endpoint.

For independent evaluation, `./ts_teleop wave --standalone 30` **starts motion automatically** when ready and stops after 30 seconds. Omit the duration to run until Ctrl-C. This mode keeps the original telemetry bindings and ignores XR commands. For telemetry-only recording from independently operated publishers, pass explicit `--wave-endpoint` and/or `--wave-right-endpoint` options to `./ts_teleop xr --record`. XR then has no hand lifecycle control.

#### Archive a recorded task

After saving the last episode, run `./ts_teleop record zip demo` to create `teleop/utils/data/demo.zip`. Extract it into a recordings folder to restore `demo/episode_*/` for replay. The original task stays in place.

#### Replay on Thor

Run `./ts_teleop replay` to [browse recordings](QUICKSTART.md#replay-an-episode-on-thor) under `teleop/utils/data/`. Use `--data-dir PATH` to change the root. Select a task and episode with the arrow keys and **Enter**. In standby, **B** closes the session and reopens that folder. Adjust playback speed with **+** and **−** in the browser or standby. The progress bar shows recorded time and frame count.

Pass an episode directory or its `data.json` file to skip the browser. Relative paths start at the repository root.

```bash
episode="teleop/utils/data/pick cube/episode_0000"
./ts_teleop replay "$episode" --visualize
./ts_teleop replay "$episode" --arm-only --speed 0.5
./ts_teleop replay "$episode" --speed 0.5
```

`--visualize` opens Rerun offline with images and joint plots. Physical replay waits for **Space** in an interactive terminal. Press **Space** again to pause or resume. **H** ends the run and **Q** exits. At the last frame or on **H** or **Q**, replay waits for Wave standby confirmation before returning the arms home. By default, a confirmed return leads to standby. Use `--loop` or **L** to repeat the selected episode from fresh measurements immediately after each confirmed return. **H** cancels looping. If home is unconfirmed, replay cancels looping and returns to the recording browser with a warning unless you requested **Q**.

Ctrl+C and faults stop playback without starting a home movement. Wait for cleanup to finish. Replay requests Wave standby when active and closes the H2 DDS channels. Physical H2 replay defaults to `--motion` and releases its arm command weight on exit. Explicit `--debug` requires an existing debug session with no WBC handoff. If standby is unconfirmed, check the hardware state before restarting.

Arm-only playback needs no Wave host. For both hands, press **Space** at the connect prompt to start or reuse the Thor relay. Run `./ts_teleop wave` on the Host PC when prompted. Press **Space** at the motion prompt to play. Replay keeps its relay across episode changes and closes only a relay it started itself. The host still initializes MANUS and V4 but uses recorded joint targets during replay. Use `--host IP` to bypass relay setup and discovery on a manually routed network.

Hardware replay rejects incomplete episodes, approaches the first target from measured positions and follows frame timestamps at up to original speed. Older recordings with no frame timestamps use their nominal frequency. The H2 controller applies its velocity limits and recomputes gravity compensation. The hands receive recorded targets at XR frame timing with interpolation. This reproduces the sampled actions approximately. It cannot recover intermediate hand commands or the original low-level arm commands.

#### Episode data on Thor

The launcher writes episodes under `teleop/utils/data/<task-name>/episode_NNNN/` by default. Pass `--task-dir` and `--task-name` to change the destination. Relative paths start in `teleop/`.

- Each frame in `data.json` includes a Thor Unix `timestamp` in seconds near the arm state read. `camera_timestamps` records the Unix time each image reached the Thor subscriber before JPEG decoding. This differs from sensor exposure time. After 100 ms without a fresh image, the client reports the frame missing and the recorder marks the episode incomplete.
- `states.left_ee` and `states.right_ee` contain measured joint positions. The matching `actions` contain Wave SDK-accepted targets. Each has its own Host PC Unix `stamp`. Arm actions are IK targets before velocity limiting.
- `info` includes the episode start time, configured recording frequency, H2 and Wave joint names, units, input mode and expected Sharpa V4 retargeter.
- Thor uses the latest available samples without interpolation. `wave_sync.max_age_s` reports the largest age of any hand sample relative to its frame. `max_spread_s` reports the largest difference between hand sample timestamps within one frame.

Recording needs fresh measurements and targets for both configured hands. The default maximum age is 0.3 seconds. If telemetry expires or the writer falls behind, recording stops and arm tracking continues. Press `s` after recovery to begin another episode. Missing images from enabled cameras leave their slots empty. Check `incomplete_reason` before using an episode. A persistent disk failure can prevent the file from being finalized.

## 3.5 🚀 Launch

>  ![Warning](https://img.shields.io/badge/Warning-Important-red)
>
>  1. Everyone must keep a safe distance from the robot to prevent any potential danger!
>  2. Please make sure to read the [Official Documentation](https://support.unitree.com/home/zh/Teleoperation) at least once before running this program.
>  3. To use motion mode (with `--motion`), ensure the robot is in control mode (via [R3 remote](https://www.unitree.com/R3)).
>  5. In motion mode:
>    - Right controller **A** = Exit teleop
>    - The following joystick actions require `--locomotion` on physical H2.
>    - On H2, center both sticks with right B released, then hold B while steering. Release B to stop.
>    - Pressing both sticks requests damping. On H2 this ends tracking and can cause a fall.
>    - Left joystick = drive directions; 
>    - right joystick = turning; 
>    - max speed is limited in the code.

Same as simulation but follow the safety warnings above.

## 3.6 🔚 Exit

> ![Warning](https://img.shields.io/badge/Warning-Important-red)
>
> To avoid damaging the robot, it is recommended to position the robot's arms close to the initial pose before pressing **q** to exit.
>
> - In **Debug Mode**: After pressing the exit key, both arms will return to the robot's **initial pose** within 5 seconds, and then the control will end.
>
> - In **Motion Mode**: After pressing the exit key, both arms will return to the robot's **motion control pose** within 5 seconds, and then the control will end.

Same as simulation but follow the safety warnings above.



# 4. 🗺️ Codebase Overview

```
xr_teleoperate/
│
├── assets                    [Stores robot URDF-related files]
│
├── teleop
│   ├── teleimager            [New image service library, supporting multiple features]
│   │
│   ├── televuer
│   │      ├── src/televuer
│   │         ├── television.py       [Captures head, wrist, and hand/controller data from XR devices using Vuer]
│   │         ├── tv_wrapper.py       [Post-processing of captured data]
│   │      ├── test
│   │         ├── _test_television.py [Test program for television.py]
│   │         ├── _test_tv_wrapper.py [Test program for tv_wrapper.py]
│   │
│   ├── robot_control
│   │      ├── src/dex-retargeting [Dexterous hand retargeting algorithm library]
│   │      ├── robot_arm_ik.py     [Inverse kinematics for the arm]
│   │      ├── robot_arm.py        [Controls dual-arm joints and locks other parts]
│   │      ├── hand_retargeting.py [Wrapper for the dexterous hand retargeting library]
│   │      ├── robot_hand_inspire.py  [Controls Inspire dexterous hand]
│   │      ├── robot_hand_unitree.py  [Controls Unitree dexterous hand]
│   │
│   ├── utils
│   │      ├── episode_writer.py          [Used to record data for imitation learning]
│   │      ├── weighted_moving_filter.py  [Filter for joint data]
│   │      ├── rerun_visualizer.py        [Visualizes recorded data]
│   │      ├── ipc.py                     [Handles inter-process communication with proxy programs]
│   │      ├── motion_switcher.py         [Switches motion control states]
│   │      ├── sim_state_topic.py         [For simulation deployment]
│   │
│   └── teleop_hand_and_arm.py    [Startup script for teleoperation]

```

# 5. 🛠️ Hardware

please see [Device document](Device.md).



# 6. 🙏 Acknowledgement

This code builds upon following open-source code-bases. Please visit the URLs to see the respective LICENSES:

1. https://github.com/OpenTeleVision/TeleVision
2. https://github.com/dexsuite/dex-retargeting
3. https://github.com/vuer-ai/vuer
4. https://github.com/stack-of-tasks/pinocchio
5. https://github.com/casadi/casadi
6. https://github.com/meshcat-dev/meshcat-python
7. https://github.com/zeromq/pyzmq
8. https://github.com/Dingry/BunnyVisionPro
9. https://github.com/unitreerobotics/unitree_sdk2_python
10. https://github.com/ARCLab-MIT/beavr-bot

# 7. 📝 Citation

```
@misc{xr-teleoperate,
  author       = {{Unitree Robotics}},
  title        = {{XR-Teleoperate}: An Open-Source Teleoperation Framework and Data Collection Toolkit for Embodied Intelligence},
  howpublished = {\url{https://github.com/unitreerobotics/xr_teleoperate}},
  year         = {2024},
  note         = {Accessed: 2026-02}
}
```
