import time
import argparse
import math
from multiprocessing import Value, Array, Lock
import threading
import logging_mp
logging_mp.basicConfig(level=logging_mp.INFO)
logger_mp = logging_mp.getLogger(__name__)

import os 
import sys
current_dir = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.dirname(current_dir)
sys.path.append(parent_dir)

from unitree_sdk2py.core.channel import ChannelFactoryInitialize # dds 
from televuer import TeleVuerWrapper
from teleop.robot_control.robot_arm import G1_29_ArmController, G1_29_Arm_Internal_Dex1_Controller, G1_23_ArmController, H1_2_ArmController, H1_ArmController, H2_ArmController, R1_A5_ArmController, R1_A7_ArmController
from teleop.robot_control.robot_arm_ik import G1_29_ArmIK, G1_23_ArmIK, H1_2_ArmIK, H1_ArmIK, H2_ArmIK, R1_A5_ArmIK, R1_A7_ArmIK
from teleimager.image_client import ImageClient
from teleop.utils.ipc import IPC_Server
from teleop.utils.recording_images import STEREO_CHANNELS, recording_images
from teleop.utils.motion_switcher import MotionSwitcher, LocoClientWrapper
from sshkeyboard import listen_keyboard, stop_listening

# for simulation
from unitree_sdk2py.core.channel import ChannelPublisher
from unitree_sdk2py.idl.std_msgs.msg.dds_ import String_
def publish_reset_category(category: int, publisher): # Scene Reset signal
    msg = String_(data=str(category))
    publisher.Write(msg)
    logger_mp.info(f"published reset category: {category}")

START = STOP = READY = False
RECORD_RUNNING = RECORD_TOGGLE = False
phase = "initializing"
transition = None
space_down = False


def on_release(key):
    global space_down
    if key in ("space", " "):
        space_down = False


def prepare_blend():
    # TeleVuer retains the first motion event indefinitely. Require a new one.
    signal = tv_wrapper.tvuer.motion_data_ready_shared
    with signal.get_lock():
        signal.value = False
    logger_mp.info(f"{phase.upper()} | Waiting for fresh VR motion. [H] standby, [Q] exit")


def show_controls():
    if walking is not None:
        logger_mp.info(walking.status())
    if wave_keyboard:
        logger_mp.info("[Space] start / pause / resume   [H] standby   [Q] exit   [?] status")
        if args.record:
            logger_mp.info("[R] start recording / stop and save")
        if RECORD_RUNNING:
            elapsed = time.monotonic() - recording_started
            status = (f"recording episode_{recorder.episode_id:04d} | "
                      f"{elapsed:.1f}s | {recorder.item_id + 1} frames queued or written")
        elif recorder is not None and recorder.need_save:
            status = "saving"
        else:
            status = "recording off" if args.record else "recording disabled"
        logger_mp.info(f"{phase.upper()} | {status}")
    else:
        logger_mp.info("[r] start tracking   [q] exit")
        if args.record:
            logger_mp.info("[s] start recording / stop and save")
    if not args.record:
        logger_mp.info("Recording disabled. Launch with --record to enable.")


def on_press(key):
    global STOP, START, RECORD_TOGGLE, transition, space_down
    key = key.lower()
    if wave_keyboard and key in ("space", " "):
        if space_down:
            return
        space_down = True
    if key == "q":
        START = False
        STOP = True
        logger_mp.info("[Q] Shutdown requested.")
    elif STOP:
        return
    elif not wave_keyboard:
        # Preserve IPC CMD_START and the upstream controls for other robots.
        if key == "r":
            START = True
        elif key == "s" and START and args.record:
            RECORD_TOGGLE = True
    elif key == "?":
        show_controls()
    elif key == "h" and phase in ("starting", "resuming", "tracking", "paused"):
        transition = "home"
    elif transition or phase not in ("standby", "tracking", "paused"):
        return
    elif key in ("space", " "):
        if phase == "standby":
            START = True
        else:
            transition = "pause" if phase == "tracking" else "resume"
    elif key == "r":
        if not args.record:
            logger_mp.info("Recording disabled. Launch with --record to enable.")
        elif phase != "tracking":
            logger_mp.info("Press [Space] to track before recording.")
        else:
            RECORD_TOGGLE = True


def get_state() -> dict:
    """Return current heartbeat state"""
    global START, STOP, RECORD_RUNNING, READY
    return {
        "START": START,
        "STOP": STOP,
        "READY": READY,
        "RECORD_RUNNING": RECORD_RUNNING,
    }

def save_recording(reason=None):
    """End both halves of an episode, preserving local data on host failure."""
    global RECORD_RUNNING, RECORD_TOGGLE, exit_status
    RECORD_RUNNING = RECORD_TOGGLE = False
    if remote_wave is not None:
        try:
            remote_wave.record_stop()
        except Exception as exc:
            failure = f"Wave recording stop failed: {exc}"
            logger_mp.error(failure)
            reason = reason or failure
            exit_status = 1
    recorder.save_episode(incomplete_reason=recorder.incomplete_reason or reason)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    # basic control parameters
    parser.add_argument('--frequency', type = float, default = 30.0, help = 'control and record \'s frequency')
    parser.add_argument('--input-mode', choices=['hand', 'controller'], help='Select XR pose tracking (default: controller for Sharpa, hand otherwise)')
    parser.add_argument('--display-mode', type=str, choices=['immersive', 'ego', 'pass-through'], default='immersive', help='Select XR device display mode')
    parser.add_argument('--arm', type=str, choices=['G1_29', 'G1_23', 'H1_2', 'H1', 'H2', 'R1_A5', 'R1_A7'], default='G1_29', help='Select arm controller')
    parser.add_argument('--ee', type=str, choices=['dex1', 'dex1_internal', 'dex3', 'inspire_ftp', 'inspire_dfx', 'brainco', 'sharpa_wave', 'sharpa'], help='Select end effector controller')
    parser.add_argument('--wave-remote', action='store_true', help='Start and stop the Wave host from XR')
    parser.add_argument('--blend-seconds', type=float, default=1.0,
                        help='H2 Wave keyboard startup and resume blend duration (default 1 s)')
    parser.add_argument('--wave-neutral', action='store_true',
                        help='Command open hands on live start and normal exit')
    parser.add_argument('--wave-host', help='Wave Host PC IP (default: auto-discover)')
    parser.add_argument('--wave-config', help='Dexim Sharpa site configuration for --ee sharpa_wave')
    parser.add_argument('--wave-python', help='Python executable for the local Wave environment')
    parser.add_argument('--sharpa-sdk-root', default='/opt/sharpa-wave-sdk', help='Local Sharpa Wave SDK path')
    parser.add_argument('--sharpa-side', choices=['left', 'right', 'both'], default='both', help='Hands to drive with --ee sharpa')
    parser.add_argument('--wave-endpoint', help='Left Wave telemetry endpoint published by the Host PC')
    parser.add_argument('--wave-node-id', default='sharpa-left', help='Left Wave node ID')
    parser.add_argument('--wave-right-endpoint', help='Right Wave telemetry endpoint published by the Host PC')
    parser.add_argument('--wave-right-node-id', default='sharpa-right', help='Right Wave node ID')
    parser.add_argument('--wave-max-sample-age', type=float, default=0.3,
                        help='Maximum age in seconds of Wave telemetry recorded from the host')
    # network parameters
    parser.add_argument('--img-server-ip', type=str, default='192.168.123.164', help='IP address of image server, used by teleimager and televuer')
    parser.add_argument('--network-interface', type=str, default=None, help='Network interface for dds communication, e.g., eth0, wlan0. If None, use default interface.')
    # mode flags
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--motion", action="store_true", default=None,
                      help="Use the active motion controller (default for physical H2)")
    mode.add_argument("--debug", dest="motion", action="store_false",
                      help="Use low-level commands only if the operator already selected debug mode")
    parser.add_argument("--tabletop", action="store_true",
                        help="Stationary H2 arm and hand teleoperation with a fixed downward head pose")
    parser.add_argument("--head-pitch-deg", type=float,
                        help="Tabletop pitch in degrees down from neutral (0 to 45, default 15)")
    walking_source = parser.add_mutually_exclusive_group()
    walking_source.add_argument("--locomotion", action="store_true",
                                help="Experimental H2 walking with XR sticks while holding right B")
    walking_source.add_argument("--r3", action="store_true",
                                help="Monitor H2 while a second operator controls walking via R3")
    parser.add_argument("--walk-speed", type=float, help="Maximum planar speed in m/s (default 0.10, max 0.30)")
    parser.add_argument("--turn-speed", type=float, help="Maximum yaw rate in rad/s (default 0.15, max 0.30)")
    parser.add_argument("--odom-topic", help="Optional SportModeState DDS topic for walking recordings")
    parser.add_argument('--headless', action='store_true', help='Enable headless mode (no display)')
    parser.add_argument('--sim', action = 'store_true', help = 'Enable isaac simulation mode')
    parser.add_argument('--ipc', action = 'store_true', help = 'Enable IPC server to handle input; otherwise enable sshkeyboard')
    # record mode and task info
    parser.add_argument('--record', action = 'store_true', help = 'Enable data recording mode')
    parser.add_argument('--task-dir', type = str, default = './utils/data/', help = 'path to save data')
    parser.add_argument('--task-name', type = str, default = 'pick cube', help = 'task file name for recording')
    parser.add_argument('--task-goal', type = str, default = 'pick up cube.', help = 'task goal for recording at json file')
    parser.add_argument('--task-desc', type = str, default = 'task description', help = 'task description for recording at json file')
    parser.add_argument('--task-steps', type = str, default = 'step1: do this; step2: do that;', help = 'task steps for recording at json file')

    args = parser.parse_args()
    if args.input_mode is None:
        args.input_mode = "controller" if args.ee in ("sharpa_wave", "sharpa") else "hand"
    live_h2 = args.arm == "H2" and not args.sim
    if args.motion is None:
        args.motion = live_h2
    if args.tabletop:
        if not live_h2 or not args.motion or args.locomotion:
            parser.error("--tabletop requires physical H2 --motion without --locomotion or --debug.")
        if args.head_pitch_deg is None:
            args.head_pitch_deg = 15.0
        if not 0 <= args.head_pitch_deg <= 45:
            parser.error("--head-pitch-deg must be between 0 and 45 degrees down.")
    elif args.head_pitch_deg is not None:
        parser.error("--head-pitch-deg requires --tabletop.")
    if args.locomotion or args.r3:
        if not live_h2 or not args.motion or args.tabletop:
            parser.error("Walking requires physical H2 --motion without --tabletop.")
        if args.locomotion and args.input_mode != "controller":
            parser.error("--locomotion requires controller input.")
    if args.odom_topic is not None and not (args.record and (args.locomotion or args.r3)
                                             and args.odom_topic.startswith("rt/")):
        parser.error("--odom-topic requires a recorded walking session and an rt/ DDS topic.")
    if not args.locomotion and (args.walk_speed is not None or args.turn_speed is not None):
        parser.error("--walk-speed and --turn-speed require --locomotion.")
    args.walk_speed = 0.10 if args.walk_speed is None else args.walk_speed
    args.turn_speed = 0.15 if args.turn_speed is None else args.turn_speed
    if not (0 < args.walk_speed <= 0.30 and 0 < args.turn_speed <= 0.30):
        parser.error("Walking speed and yaw limits must be positive and at most 0.30.")
    logger_mp.debug(f"args: {args}")

    if args.ee == "dex1_internal" and args.motion:
        parser.error("--ee dex1_internal does not currently support --motion.")
    wave_endpoints = {
        side: (endpoint, node_id)
        for side, endpoint, node_id in (
            ("left", args.wave_endpoint, args.wave_node_id),
            ("right", args.wave_right_endpoint, args.wave_right_node_id),
        )
        if endpoint is not None
    }
    if args.wave_neutral and not args.wave_remote:
        parser.error("--wave-neutral requires --wave-remote.")
    if args.wave_host is not None and not args.wave_remote:
        parser.error("--wave-host requires --wave-remote.")
    local_manus = args.wave_config is not None
    if local_manus and (args.ee != "sharpa_wave" or args.wave_remote or wave_endpoints or not args.wave_python):
        parser.error("--wave-config requires --ee sharpa_wave and --wave-python without remote options.")
    if args.wave_remote:
        if args.sim:
            parser.error("--wave-remote starts physical hands and cannot be used with --sim.")
        if args.ee != "sharpa_wave" or wave_endpoints:
            parser.error("--wave-remote requires --ee sharpa_wave without explicit telemetry endpoints.")
    elif wave_endpoints:
        if args.ee != "sharpa_wave" or not args.record:
            parser.error("Wave telemetry endpoints require --ee sharpa_wave and --record.")
        if any(not endpoint.startswith("tcp://") or not node_id
               for endpoint, node_id in wave_endpoints.values()):
            parser.error("Wave recording requires a TCP endpoint and a nonempty node ID.")
        if len(set(wave_endpoints.values())) != len(wave_endpoints):
            parser.error("Left and right Wave streams must identify different publishers.")
    elif args.ee == "sharpa_wave" and args.record and not local_manus:
        parser.error("Wave recording requires --wave-remote, --wave-endpoint or --wave-right-endpoint.")
    if args.ee == "sharpa_wave" and args.record:
        if not math.isfinite(args.wave_max_sample_age) or args.wave_max_sample_age <= 0:
            parser.error("--wave-max-sample-age must be finite and positive.")

    if live_h2:
        from tools.thor_services import require_services, session_lock

        try:
            # Keep the lock through shutdown, including the return to standby.
            thor_lock = session_lock()
            require_services(args.img_server_ip, args.wave_remote and args.wave_host is None)
        except (OSError, RuntimeError) as error:
            parser.error(str(error))

    direct_xr = args.ee == "sharpa"
    wave_keyboard = args.arm == "H2" and (args.wave_remote or direct_xr) and not args.ipc
    session_failure = None
    wave = None
    remote_wave = None
    if wave_keyboard and not (math.isfinite(args.blend_seconds) and args.blend_seconds > 0):
        parser.error("--blend-seconds must be finite and positive.")
    blend = None
    returned_home = False
    recording_started = 0.0
    recorder = None
    wave_telemetry = {}
    exit_status = 0
    arm_ctrl = img_client = tv_wrapper = None
    walking = odometry = last_poll = None
    loco_wrapper = None
    try:
        # setup dds communication domains id
        if args.sim:
            ChannelFactoryInitialize(1, networkInterface=args.network_interface)
        else:
            ChannelFactoryInitialize(0, networkInterface=args.network_interface)

        # ipc communication mode. client usage: see utils/ipc.py
        if args.ipc:
            ipc_server = IPC_Server(on_press=on_press,get_state=get_state)
            ipc_server.start()
        # sshkeyboard communication mode
        else:
            listen_keyboard_thread = threading.Thread(
                target=listen_keyboard, daemon=True,
                kwargs={"on_press": on_press, "on_release": on_release,
                        "until": None, "sequential": wave_keyboard},
            )
            listen_keyboard_thread.start()

        # image client
        img_client = ImageClient(host=args.img_server_ip, request_bgr=False, require_live=live_h2)
        camera_config = img_client.get_cam_config()
        logger_mp.debug(f"Camera config: {camera_config}")
        xr_need_local_img = not (args.display_mode == 'pass-through' or camera_config['head_camera']['enable_webrtc'])

        decode_head = xr_need_local_img or (args.record and camera_config['head_camera']['binocular'])

        # televuer_wrapper: obtain hand pose data from the XR device and transmit the robot's head camera image to the XR device.
        tv_wrapper = TeleVuerWrapper(use_hand_tracking=args.input_mode == "hand", 
                                     binocular=camera_config['head_camera']['binocular'],
                                     img_shape=camera_config['head_camera']['image_shape'],
                                     # maybe should decrease fps for better performance?
                                     # https://github.com/unitreerobotics/xr_teleoperate/issues/172
                                     # display_fps=camera_config['head_camera']['fps'] ? args.frequency? 30.0?
                                     display_mode=args.display_mode,
                                     zmq=camera_config['head_camera']['enable_zmq'],
                                     webrtc=camera_config['head_camera']['enable_webrtc'],
                                     webrtc_url=f"https://{args.img_server_ip}:{camera_config['head_camera']['webrtc_port']}/offer",
                                     arm_reference_mode="head_yaw"
                                     )
        
        if args.wave_remote:
            from teleop.robot_control.remote_wave import RemoteWaveController
            remote_wave = RemoteWaveController(host=args.wave_host, cancelled=lambda: STOP)
            if wave_keyboard and not remote_wave.supports_blend:
                raise RuntimeError("Update and restart the Host PC Wave service for smooth tracking.")
            if args.record:
                wave_endpoints = remote_wave.endpoints
                args.wave_endpoint, args.wave_node_id = wave_endpoints["left"]
                args.wave_right_endpoint, args.wave_right_node_id = wave_endpoints["right"]

        if args.arm == "H2":
            arm_ik = H2_ArmIK()

        # Connect disarmed hands before changing robot mode.
        if args.ee == "sharpa":
            from teleop.robot_control.wave_session import SharpaXRSession

            wave_venv = os.path.join(parent_dir, "integrations/sharpa/.venv/bin/python")
            wave_python = args.wave_python or (
                wave_venv if os.path.isfile(wave_venv) else sys.executable
            )
            sides = ("left", "right") if args.sharpa_side == "both" else (args.sharpa_side,)

            def open_direct_wave():
                return SharpaXRSession(
                    wave_python, args.sharpa_sdk_root, sides, args.input_mode, simulation=args.sim
                )

            wave = open_direct_wave()
        elif args.ee == "sharpa_wave":
            from teleop.robot_control.wave_session import WaveSession, WaveTelemetry
            if wave_endpoints:
                for side, (endpoint, node_id) in wave_endpoints.items():
                    wave_telemetry[side] = WaveTelemetry(endpoint, node_id, args.wave_max_sample_age)
            elif local_manus:
                wave = WaveSession(args.wave_python, args.wave_config, simulation=args.sim)

        if wave is not None:
            logger_mp.info("Waiting for local Wave standby before arm control.")
            wave.wait_ready(lambda: STOP, timeout=30 if direct_xr else 60)
            if not STOP:
                logger_mp.info("Local Wave service ready.")

        if live_h2:
            # TeleImager can answer configuration requests before wrist warmup finishes.
            deadline = time.monotonic() + 15
            while not STOP and (missing := img_client.missing_streams()):
                if wave is not None:
                    wave.check()
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"No live camera frames from {', '.join(missing)}. Check camera logs.")
                time.sleep(0.05)
        if STOP:
            raise KeyboardInterrupt

        if not args.sim and (live_h2 or not args.motion):
            switcher = MotionSwitcher()
            active_mode = switcher.require_mode(args.motion)
            if live_h2 and args.motion:
                def cancel_startup():
                    if not STOP and wave is not None:
                        wave.check()
                    return STOP

                waited = switcher.wait_for_h2_arm_sdk(cancel_startup)
                if waited is None or STOP:
                    raise KeyboardInterrupt
                if waited is True:
                    active_mode = switcher.require_mode(True)
                    if missing := img_client.missing_streams():
                        raise RuntimeError(f"No live camera frames from {', '.join(missing)}.")
            logger_mp.info(f"Unitree mode: {active_mode}. No controller switch requested.")
        if args.locomotion or args.r3:
            from teleop.utils.h2_walking import Walking, Odometry, take_event
            walking = Walking.connect(args)
            if args.odom_topic:
                odometry = Odometry(args.odom_topic)
        elif args.motion and args.input_mode == "controller" and not live_h2:
            loco_wrapper = LocoClientWrapper()

        if STOP:
            raise KeyboardInterrupt
        xr_motion_data_ready = Value('b', False, lock=True)        # [input] whether XR hand/controller motion data has arrived

        if args.ee == "dex1_internal":
            if args.arm != "G1_29":
                raise ValueError("dex1_internal is only supported with --arm G1_29.")
            left_gripper_value = Value('d', 0.0, lock=True)        # [input]
            right_gripper_value = Value('d', 0.0, lock=True)       # [input]
            dual_gripper_data_lock = Lock()
            dual_gripper_state_array = Array('d', 2, lock=False)   # current left, right gripper state(2) data.
            dual_gripper_action_array = Array('d', 2, lock=False)  # current left, right gripper action(2) data.

        # arm
        if args.arm == "G1_29":
            arm_ik = G1_29_ArmIK()
            if args.ee == "dex1_internal":
                arm_ctrl = G1_29_Arm_Internal_Dex1_Controller(left_gripper_value, right_gripper_value, dual_gripper_data_lock, dual_gripper_state_array,
                                                              dual_gripper_action_array, motion_mode=args.motion, simulation_mode=args.sim, xr_motion_data_ready_in=xr_motion_data_ready)
            else:
                arm_ctrl = G1_29_ArmController(motion_mode=args.motion, simulation_mode=args.sim)
        elif args.arm == "G1_23":
            arm_ik = G1_23_ArmIK()
            arm_ctrl = G1_23_ArmController(motion_mode=args.motion, simulation_mode=args.sim)
        elif args.arm == "H1_2":
            arm_ik = H1_2_ArmIK()
            arm_ctrl = H1_2_ArmController(motion_mode=args.motion, simulation_mode=args.sim)
        elif args.arm == "H1":
            arm_ik = H1_ArmIK()
            arm_ctrl = H1_ArmController(simulation_mode=args.sim)
        elif args.arm == "H2":
            logger_mp.info("H2 arms moving to standby before XR tracking starts.")
            arm_ctrl = H2_ArmController(
                motion_mode=args.motion, simulation_mode=args.sim, start_at_home=True,
                tabletop=args.tabletop, walking=walking is not None,
            )
            if args.tabletop:
                logger_mp.info(f"Tabletop: moving head to {args.head_pitch_deg:g} degrees down, yaw centered.")
                arm_ctrl.move_tabletop_head(args.head_pitch_deg, cancelled=lambda: STOP)
                if STOP:
                    raise KeyboardInterrupt
        elif args.arm == "R1_A5":
            arm_ik = R1_A5_ArmIK()
            arm_ctrl = R1_A5_ArmController(motion_mode=args.motion, simulation_mode=args.sim)
        elif args.arm == "R1_A7":
            arm_ik = R1_A7_ArmIK()
            arm_ctrl = R1_A7_ArmController(motion_mode=args.motion, simulation_mode=args.sim)

        # Other end effectors
        if args.ee in ("dex3", "inspire_ftp", "inspire_dfx") and args.input_mode == "controller":
            raise ValueError(f"{args.ee} does not support controller input mode.")
        elif args.ee == "dex3":
            from teleop.robot_control.robot_hand_unitree import Dex3_1_Controller
            left_hand_pos_array = Array('d', 75, lock = True)      # [input]
            right_hand_pos_array = Array('d', 75, lock = True)     # [input]
            dual_hand_data_lock = Lock()
            dual_hand_state_array = Array('d', 14, lock = False)   # [output] current left, right hand state(14) data.
            dual_hand_action_array = Array('d', 14, lock = False)  # [output] current left, right hand action(14) data.
            hand_ctrl = Dex3_1_Controller(left_hand_pos_array, right_hand_pos_array, dual_hand_data_lock, 
                                          dual_hand_state_array, dual_hand_action_array, simulation_mode=args.sim, xr_motion_data_ready_in=xr_motion_data_ready)
        elif args.ee == "dex1":
            from teleop.robot_control.robot_hand_unitree import Dex1_1_Gripper_Controller
            left_gripper_value = Value('d', 0.0, lock=True)        # [input]
            right_gripper_value = Value('d', 0.0, lock=True)       # [input]
            dual_gripper_data_lock = Lock()
            dual_gripper_state_array = Array('d', 2, lock=False)   # current left, right gripper state(2) data.
            dual_gripper_action_array = Array('d', 2, lock=False)  # current left, right gripper action(2) data.
            gripper_ctrl = Dex1_1_Gripper_Controller(left_gripper_value, right_gripper_value, dual_gripper_data_lock, 
                                                     dual_gripper_state_array, dual_gripper_action_array, simulation_mode=args.sim, xr_motion_data_ready_in=xr_motion_data_ready)
        elif args.ee == "inspire_dfx":
            from teleop.robot_control.robot_hand_inspire import Inspire_Controller_DFX
            left_hand_pos_array = Array('d', 75, lock = True)      # [input]
            right_hand_pos_array = Array('d', 75, lock = True)     # [input]
            dual_hand_data_lock = Lock()
            dual_hand_state_array = Array('d', 12, lock = False)   # [output] current left, right hand state(12) data.
            dual_hand_action_array = Array('d', 12, lock = False)  # [output] current left, right hand action(12) data.
            hand_ctrl = Inspire_Controller_DFX(left_hand_pos_array, right_hand_pos_array, dual_hand_data_lock, dual_hand_state_array, dual_hand_action_array, simulation_mode=args.sim, xr_motion_data_ready_in=xr_motion_data_ready)
        elif args.ee == "inspire_ftp":
            from teleop.robot_control.robot_hand_inspire import Inspire_Controller_FTP
            left_hand_pos_array = Array('d', 75, lock = True)      # [input]
            right_hand_pos_array = Array('d', 75, lock = True)     # [input]
            dual_hand_data_lock = Lock()
            dual_hand_state_array = Array('d', 12, lock = False)   # [output] current left, right hand state(12) data.
            dual_hand_action_array = Array('d', 12, lock = False)  # [output] current left, right hand action(12) data.
            hand_ctrl = Inspire_Controller_FTP(left_hand_pos_array, right_hand_pos_array, dual_hand_data_lock, dual_hand_state_array, dual_hand_action_array, simulation_mode=args.sim, xr_motion_data_ready_in=xr_motion_data_ready)
        elif args.ee == "brainco" and args.input_mode == "hand":
            from teleop.robot_control.robot_hand_brainco import Brainco_Controller_hand
            left_hand_pos_array = Array('d', 75, lock = True)      # [input]
            right_hand_pos_array = Array('d', 75, lock = True)     # [input]
            dual_hand_data_lock = Lock()
            dual_hand_state_array = Array('d', 12, lock = False)   # [output] current left, right hand state(12) data.
            dual_hand_action_array = Array('d', 12, lock = False)  # [output] current left, right hand action(12) data.
            hand_ctrl = Brainco_Controller_hand(left_hand_pos_array, right_hand_pos_array, dual_hand_data_lock, 
                                                dual_hand_state_array, dual_hand_action_array, simulation_mode=args.sim, xr_motion_data_ready_in=xr_motion_data_ready)
        elif args.ee == "brainco" and args.input_mode == "controller":
            from teleop.robot_control.robot_hand_brainco import Brainco_Controller_ctrl
            left_gripper_trigger_in = Value('d', 10.0, lock=True)  # [input]
            left_gripper_squeeze_in = Value('d', 0.0, lock=True)   # [input]
            right_gripper_trigger_in = Value('d', 10.0, lock=True) # [input]
            right_gripper_squeeze_in = Value('d', 0.0, lock=True)  # [input]
            dual_hand_data_lock = Lock()
            dual_hand_state_array = Array('d', 12, lock = False)   # [output] current left, right hand state(12) data.
            dual_hand_action_array = Array('d', 12, lock = False)  # [output] current left, right hand action(12) data.
            hand_ctrl = Brainco_Controller_ctrl(left_gripper_trigger_in, left_gripper_squeeze_in, right_gripper_trigger_in, right_gripper_squeeze_in,
                                                dual_hand_data_lock, dual_hand_state_array, dual_hand_action_array, simulation_mode=args.sim, xr_motion_data_ready_in=xr_motion_data_ready)
        else:
            pass
        
        # simulation mode
        if args.sim:
            reset_pose_publisher = ChannelPublisher("rt/reset_pose/cmd", String_)
            reset_pose_publisher.Init()
            from teleop.utils.sim_state_topic import start_sim_state_subscribe
            sim_state_subscriber = start_sim_state_subscribe()

        # record + headless / non-headless mode
        if args.record:
            from teleop.utils.episode_writer import EpisodeWriter

            metadata = None
            if wave_endpoints:
                from teleop.utils.wave_recording import wave_metadata
                metadata = wave_metadata(args)
            if args.tabletop:
                if metadata is None:
                    metadata = {"robot": args.arm, "end_effector": args.ee, "qpos_unit": "rad"}
                metadata["tabletop"] = {"head_pitch_deg": args.head_pitch_deg, "head_yaw_deg": 0.0}
            if camera_config["head_camera"]["binocular"]:
                if metadata is None:
                    metadata = {}
                metadata["camera_channels"] = STEREO_CHANNELS
            if walking is not None:
                metadata = metadata or {}
                metadata["walking"] = {
                    "source": "R3" if args.r3 else "XR",
                    "velocity": ["forward_m_s", "left_m_s", "yaw_rad_s"],
                    "timestamp_unit": "unix_seconds", "odometry_topic": args.odom_topic,
                    "limits": None if args.r3 else [args.walk_speed, args.turn_speed],
                }
            recorder = EpisodeWriter(task_dir = os.path.join(args.task_dir, args.task_name),
                                     task_goal = args.task_goal,
                                     task_desc = args.task_desc,
                                     task_steps = args.task_steps,
                                     frequency = args.frequency, 
                                     rerun_log = not args.headless,
                                     metadata = metadata)
            if args.tabletop:
                recorder.info["joint_names"]["head"] = ["head_pitch_joint", "head_yaw_joint"]

        record_keys = "[R]" if wave_keyboard else "[s]"
        phase = "standby"
        show_controls()
        logger_mp.info("Keep clear. Standby and normal exit can move the robot.")
        READY = wave is None or wave.side is not None
        head_img = left_wrist_img = right_wrist_img = None
        while not STOP:
            if walking is not None:
                walking.check_mode()
                arm_ctrl.check_dds()
            if wave is not None:
                wave.check()
                if phase == "standby":
                    if not READY and wave.side is not None:
                        READY = True
                        logger_mp.info("Local Wave service ready.")
            if transition:
                if walking is not None:
                    walking.stop()
                    last_poll = None
                action = transition
                phase = "returning home" if action == "home" else "transition"
                blend = None
                transition = None
                RECORD_TOGGLE = False
                if RECORD_RUNNING:
                    save_recording()
                if loco_wrapper is not None:
                    loco_wrapper.Move(0.0, 0.0, 0.0)
                if action == "home":
                    logger_mp.info("Returning Wave hands to standby.")
                    arm_ctrl.hold_current_pose()
                    if direct_xr:
                        if not wave.close():
                            raise RuntimeError("Local Wave service failed during standby")
                    elif not remote_wave.standby(neutral=args.wave_neutral):
                        raise RuntimeError("Wave standby unconfirmed")
                    logger_mp.info("Wave disabled. Returning arms home.")
                    if walking is not None:
                        walking.check_mode()
                        arm_ctrl.check_dds()
                    home_options = {"check": walking.check_mode} if walking is not None else {}
                    if not arm_ctrl.ctrl_dual_arm_go_home(release=False, **home_options):
                        raise RuntimeError("H2 home position was not confirmed")
                    returned_home = True
                    START = False
                    if direct_xr and not STOP:
                        READY = False
                        wave = open_direct_wave()
                    phase = "standby"
                    logger_mp.info("Standby reached. Press [Space] to start tracking.")
                else:
                    paused = action == "pause"
                    if paused:
                        arm_ctrl.hold_current_pose()
                    if direct_xr:
                        wave.set_paused(paused)
                    else:
                        remote_wave.set_paused(paused, blend=not paused)
                    if paused:
                        phase = "paused"
                        logger_mp.info("Paused. Holding pose. [Space] resume, [H] standby.")
                    else:
                        phase = "resuming"
                        prepare_blend()

            if STOP:
                break
            if phase in ("standby", "paused"):
                if remote_wave is not None:
                    remote_wave.tick()
                for reader in wave_telemetry.values():
                    reader.recording_positions()
                if phase == "standby" and START and not STOP and (wave is None or READY):
                    returned_home = False
                    phase = "starting"
                    if wave is not None:
                        if recorder is not None:
                            from teleop.utils.wave_recording import wave_metadata
                            active_sides = wave.hand_samples if direct_xr else (wave.side,)
                            hand_info = wave_metadata(args, sides=active_sides)
                            recorder.info["joint_names"].update(hand_info.pop("joint_names"))
                            recorder.info.update(hand_info)
                        wave.start()
                        if direct_xr:
                            wave.take_xr_event(tv_wrapper.tvuer.motion_data_ready_shared)
                    if remote_wave is not None:
                        remote_wave.start(cancelled=lambda: STOP or transition == "home",
                                          neutral=args.wave_neutral, blend=wave_keyboard)
                    if STOP or transition:
                        continue
                    if wave_keyboard:
                        prepare_blend()
                    else:
                        phase = "tracking"
                        logger_mp.info("Tracking started.")
                        if args.record:
                            logger_mp.info(f"Press {record_keys} to start recording.")
                else:
                    if phase == "paused" and args.motion and args.input_mode == "controller":
                        controls = tv_wrapper.get_tele_data()
                        if controls.right_ctrl_aButton:
                            STOP = True
                        if loco_wrapper is not None and controls.left_ctrl_thumbstick and controls.right_ctrl_thumbstick:
                            loco_wrapper.Enter_Damp_Mode()
                    if camera_config['head_camera']['enable_zmq'] and xr_need_local_img:
                        head_img = img_client.get_head_frame(request_bgr=decode_head)
                        if head_img is not None and head_img.bgr is not None:
                            tv_wrapper.render_to_xr(head_img.bgr)
                    time.sleep(0.033)
                    continue
            if STOP:
                break
            start_time = time.time()
            if remote_wave is not None:
                remote_wave.tick()
            if STOP or transition:
                continue
            # get image
            if camera_config['head_camera']['enable_zmq']:
                if args.record or xr_need_local_img:
                    head_img = img_client.get_head_frame(request_bgr=decode_head)
                if xr_need_local_img and head_img is not None and head_img.bgr is not None:
                    tv_wrapper.render_to_xr(head_img.bgr)
            if camera_config['left_wrist_camera']['enable_zmq']:
                if args.record:
                    left_wrist_img = img_client.get_left_wrist_frame()
            if camera_config['right_wrist_camera']['enable_zmq']:
                if args.record:
                    right_wrist_img = img_client.get_right_wrist_frame()

            # record mode
            if args.ee == "sharpa" and args.record:
                host_wave_positions = wave.recording_by_side()
            elif local_manus and args.record:
                host_wave_positions = {wave.side: wave.recording_positions()}
            else:
                host_wave_positions = {
                    side: reader.recording_positions() for side, reader in wave_telemetry.items()
                }
            if RECORD_RUNNING and recorder.error:
                save_recording(recorder.error)
                logger_mp.error(f"Recording stopped: {recorder.error}")
                exit_status = 1
            missing_wave = []
            if host_wave_positions and (RECORD_RUNNING or RECORD_TOGGLE):
                missing_wave = [
                    f"{side} {name}"
                    for side, sample in host_wave_positions.items()
                    for name, positions in zip(
                        ("measured joint positions", "accepted targets"), sample,
                    )
                    if not positions
                ]
                if RECORD_RUNNING and missing_wave:
                    reason = f"Stale or missing Wave telemetry: {', '.join(missing_wave)}"
                    save_recording(reason)
                    logger_mp.error(f"Wave episode incomplete. {reason}")
            if args.record and RECORD_TOGGLE:
                RECORD_TOGGLE = False
                if not RECORD_RUNNING:
                    if missing_wave:
                        logger_mp.warning(
                            f"Waiting for {', '.join(missing_wave)}. Press {record_keys} to retry."
                        )
                    else:
                        try:
                            RECORD_RUNNING = recorder.create_episode()
                            if not RECORD_RUNNING:
                                logger_mp.warning(f"Recording unavailable. Press {record_keys} after saving completes.")
                                if recorder.error:
                                    exit_status = 1
                            else:
                                recording_started = time.monotonic()
                                episode = f"episode_{recorder.episode_id:04d}"
                                if remote_wave is not None:
                                    remote_wave.record_start(episode)
                                logger_mp.info(f"Recording {episode}. Press {record_keys} to stop and save.")
                        except Exception as exc:
                            if RECORD_RUNNING:
                                save_recording(f"Wave recording start failed: {exc}")
                            logger_mp.error(f"Cannot start recording: {exc}. Press {record_keys} to retry.")
                            exit_status = 1
                else:
                    save_recording()
                    if args.sim:
                        publish_reset_category(1, reset_pose_publisher)

            # get xr's tele data
            if args.ee == "sharpa":
                xr_stamp = wave.take_xr_event(tv_wrapper.tvuer.motion_data_ready_shared)
            if args.locomotion and phase == "tracking" and not direct_xr:
                last_poll, xr_stamp = take_event(tv_wrapper.tvuer.motion_data_ready_shared, last_poll)
            tele_data = tv_wrapper.get_tele_data()
            if args.ee in ("dex3", "inspire_ftp", "inspire_dfx", "brainco")  and args.input_mode == "hand":
                with left_hand_pos_array.get_lock():
                    left_hand_pos_array[:] = tele_data.left_hand_pos.flatten()
                with right_hand_pos_array.get_lock():
                    right_hand_pos_array[:] = tele_data.right_hand_pos.flatten()
            elif args.ee == "brainco" and args.input_mode == "controller":
                with left_gripper_trigger_in.get_lock():
                    left_gripper_trigger_in.value = tele_data.left_ctrl_triggerValue
                with left_gripper_squeeze_in.get_lock():
                    left_gripper_squeeze_in.value = tele_data.left_ctrl_squeezeValue
                with right_gripper_trigger_in.get_lock():
                    right_gripper_trigger_in.value = tele_data.right_ctrl_triggerValue
                with right_gripper_squeeze_in.get_lock():
                    right_gripper_squeeze_in.value = tele_data.right_ctrl_squeezeValue
            elif args.ee in ("dex1", "dex1_internal") and args.input_mode == "controller":
                with left_gripper_value.get_lock():
                    left_gripper_value.value = tele_data.left_ctrl_triggerValue
                with right_gripper_value.get_lock():
                    right_gripper_value.value = tele_data.right_ctrl_triggerValue
            elif args.ee in ("dex1", "dex1_internal") and args.input_mode == "hand":
                with left_gripper_value.get_lock():
                    left_gripper_value.value = tele_data.left_hand_pinchValue
                with right_gripper_value.get_lock():
                    right_gripper_value.value = tele_data.right_hand_pinchValue
            else:
                pass
            with xr_motion_data_ready.get_lock():
                xr_motion_data_ready.value = (
                    wave.xr_seen if args.ee == "sharpa" else tele_data.motion_data_ready
                )
            
            if wave_keyboard and (STOP or transition):
                continue
            if args.locomotion and phase == "tracking" and not STOP:
                if tele_data.right_ctrl_aButton:
                    STOP = True
                    break
                walking.check_mode()
                arm_ctrl.check_dds()
                if STOP or transition:
                    walking.stop()
                    continue
                was_moving = walking.pending
                walking.update(tele_data, xr_stamp)
                if walking.pending != was_moving:
                    logger_mp.info(walking.status())
            # high level control
            if args.input_mode == "controller" and args.motion:
                # quit teleoperate
                if tele_data.right_ctrl_aButton:
                    START = False
                    STOP = True
                    if wave_keyboard:
                        break
                # command robot to enter damping mode. soft emergency stop function
                if loco_wrapper is not None and tele_data.left_ctrl_thumbstick and tele_data.right_ctrl_thumbstick:
                    loco_wrapper.Enter_Damp_Mode()
                # https://github.com/unitreerobotics/xr_teleoperate/issues/135, control, limit velocity to within 0.3
                elif loco_wrapper is not None and phase == "tracking":
                    loco_wrapper.Move(-tele_data.left_ctrl_thumbstickValue[1] * 0.3,
                                      -tele_data.left_ctrl_thumbstickValue[0] * 0.3,
                                      -tele_data.right_ctrl_thumbstickValue[0] * 0.3)

            if phase in ("starting", "resuming") and blend is None:
                fresh_motion = xr_stamp is not None if direct_xr else tele_data.motion_data_ready
                if not fresh_motion:
                    time.sleep(1 / args.frequency)
                    continue
                from teleop.robot_control.tracking_blend import TrackingBlend
                blend = TrackingBlend(arm_ctrl, args.blend_seconds, args.frequency)
                logger_mp.info(f"{phase.upper()} | Synchronizing arms and hands.")

            # get current robot state data.
            frame_timestamp = time.time()
            current_lr_arm_q  = arm_ctrl.get_current_dual_arm_q()
            current_lr_arm_dq = arm_ctrl.get_current_dual_arm_dq()

            # solve ik using motor data and wrist pose, then use ik results to control arms.
            time_ik_start = time.time()
            sol_q, sol_tauff  = arm_ik.solve_ik(tele_data.left_wrist_pose, tele_data.right_wrist_pose, current_lr_arm_q, current_lr_arm_dq)
            time_ik_end = time.time()
            logger_mp.debug(f"ik:\t{round(time_ik_end - time_ik_start, 6)}")
            if wave_keyboard and (STOP or transition):
                continue
            if blend is not None:
                advancing = blend.weight < 1.0
                sol_q, sol_tauff = blend.step(time.monotonic(), sol_q, sol_tauff)
                if advancing and remote_wave is not None:
                    remote_wave.blend(blend.weight)
                hands_tracking = wave.tracking if direct_xr else remote_wave.mode == "tracking"
                if blend.caught_up and hands_tracking:
                    blend = None
                    phase = "tracking"
                    logger_mp.info("Tracking active.")
                    if args.record:
                        logger_mp.info("[R] start recording")
            if direct_xr:
                wave.update(tele_data, xr_stamp, weight=blend.weight if blend else 1.0)
            arm_ctrl.ctrl_dual_arm(sol_q, sol_tauff)

            # record data
            if args.record:
                READY = recorder.is_ready() # now ready to (2) enter RECORD_RUNNING state
                # dex hand or gripper
                if wave_telemetry or wave is not None:
                    left_ee_state, left_hand_action = host_wave_positions.get("left", ([], []))
                    right_ee_state, right_hand_action = host_wave_positions.get("right", ([], []))
                    current_body_state, current_body_action = [], []
                elif args.ee == "dex3" and args.input_mode == "hand":
                    with dual_hand_data_lock:
                        left_ee_state = dual_hand_state_array[:7]
                        right_ee_state = dual_hand_state_array[-7:]
                        left_hand_action = dual_hand_action_array[:7]
                        right_hand_action = dual_hand_action_array[-7:]
                        current_body_state = []
                        current_body_action = []
                elif args.ee in ("dex1", "dex1_internal") and args.input_mode == "hand":
                    with dual_gripper_data_lock:
                        left_ee_state = [dual_gripper_state_array[0]]
                        right_ee_state = [dual_gripper_state_array[1]]
                        left_hand_action = [dual_gripper_action_array[0]]
                        right_hand_action = [dual_gripper_action_array[1]]
                        current_body_state = []
                        current_body_action = []
                elif args.ee in ("dex1", "dex1_internal") and args.input_mode == "controller":
                    with dual_gripper_data_lock:
                        left_ee_state = [dual_gripper_state_array[0]]
                        right_ee_state = [dual_gripper_state_array[1]]
                        left_hand_action = [dual_gripper_action_array[0]]
                        right_hand_action = [dual_gripper_action_array[1]]
                        current_body_state = arm_ctrl.get_current_motor_q().tolist()
                        current_body_action = [-tele_data.left_ctrl_thumbstickValue[1]  * 0.3,
                                               -tele_data.left_ctrl_thumbstickValue[0]  * 0.3,
                                               -tele_data.right_ctrl_thumbstickValue[0] * 0.3]
                elif (args.ee == "inspire_dfx" or args.ee == "inspire_ftp" or args.ee == "brainco") and args.input_mode == "hand":
                    with dual_hand_data_lock:
                        left_ee_state = dual_hand_state_array[:6]
                        right_ee_state = dual_hand_state_array[-6:]
                        left_hand_action = dual_hand_action_array[:6]
                        right_hand_action = dual_hand_action_array[-6:]
                        current_body_state = []
                        current_body_action = []
                elif (args.ee == "brainco" and args.input_mode == "controller"):
                    with dual_hand_data_lock:
                        left_ee_state = dual_hand_state_array[:6]
                        right_ee_state = dual_hand_state_array[-6:]
                        left_hand_action = dual_hand_action_array[:6]
                        right_hand_action = dual_hand_action_array[-6:]
                        current_body_state = arm_ctrl.get_current_motor_q().tolist()
                        current_body_action = [-tele_data.left_ctrl_thumbstickValue[1]  * 0.3,
                                               -tele_data.left_ctrl_thumbstickValue[0]  * 0.3,
                                               -tele_data.right_ctrl_thumbstickValue[0] * 0.3]
                else:
                    left_ee_state = []
                    right_ee_state = []
                    left_hand_action = []
                    right_hand_action = []
                    current_body_state = []
                    current_body_action = []

                # arm state and action (split into left/right halves by the arm's own DOF, so it works for any variant: H1/G1_23/R1_A5 = 4/5 per arm, G1_29/R1_A7 = 7)
                half = len(current_lr_arm_q) // 2
                left_arm_state,  right_arm_state  = current_lr_arm_q[:half], current_lr_arm_q[half:]
                left_arm_action, right_arm_action = sol_q[:half], sol_q[half:]
                if RECORD_RUNNING:
                    colors, camera_timestamps, missing = recording_images(
                        camera_config, head_img, left_wrist_img, right_wrist_img
                    )
                    if missing and not recorder.incomplete_reason:
                        recorder.incomplete_reason = f"Missing image: {', '.join(missing)}"
                        logger_mp.warning(recorder.incomplete_reason)
                    states = {
                        "left_arm": {                                                                    
                            "qpos":   left_arm_state.tolist(),    # numpy.array -> list
                            "qvel":   [],                          
                            "torque": [],                        
                        }, 
                        "right_arm": {                                                                    
                            "qpos":   right_arm_state.tolist(),       
                            "qvel":   [],                          
                            "torque": [],                         
                        },                        
                        "left_ee": {                                                                    
                            "qpos":   left_ee_state,           
                            "qvel":   [],                           
                            "torque": [],                          
                        }, 
                        "right_ee": {                                                                    
                            "qpos":   right_ee_state,       
                            "qvel":   [],                           
                            "torque": [],  
                        }, 
                        "body": {
                            "qpos": current_body_state,
                        }, 
                    }
                    actions = {
                        "left_arm": {                                   
                            "qpos":   left_arm_action.tolist(),       
                            "qvel":   [],       
                            "torque": [],      
                        }, 
                        "right_arm": {                                   
                            "qpos":   right_arm_action.tolist(),       
                            "qvel":   [],       
                            "torque": [],       
                        },                         
                        "left_ee": {                                   
                            "qpos":   left_hand_action,       
                            "qvel":   [],       
                            "torque": [],       
                        }, 
                        "right_ee": {                                   
                            "qpos":   right_hand_action,       
                            "qvel":   [],       
                            "torque": [], 
                        }, 
                        "body": {
                            "qpos": current_body_action,
                        }, 
                    }
                    if walking is not None:
                        walking.record(states, actions, arm_ctrl, odometry)
                    if args.tabletop:
                        measured, commanded = arm_ctrl.head_positions()
                        states["head"] = {"qpos": measured}
                        actions["head"] = {"qpos": commanded}
                    if args.ee == "sharpa":
                        wave_stamps = {side: sample.stamps for side, sample in wave.hand_samples.items()}
                    elif local_manus:
                        wave_stamps = {wave.side: wave.recording_stamps}
                    else:
                        wave_stamps = {side: reader.recording_stamps for side, reader in wave_telemetry.items()}
                    for side, stamps in wave_stamps.items():
                        wave_key = f"{side}_ee"
                        states[wave_key]["stamp"] = stamps.get("state")
                        actions[wave_key]["stamp"] = stamps.get("action")
                    if recorder.add_item(
                        colors=colors, depths={}, states=states, actions=actions,
                        sim_state=sim_state_subscriber.read_data() if args.sim else None,
                        timestamp=frame_timestamp, camera_timestamps=camera_timestamps,
                    ) is False:
                        reason = recorder.error or "Could not enqueue recording frame"
                        save_recording(reason)
                        logger_mp.error(f"Recording stopped: {reason}")
                        exit_status = 1

            current_time = time.time()
            time_elapsed = current_time - start_time
            sleep_time = max(0, (1 / args.frequency) - time_elapsed)
            time.sleep(sleep_time)
            logger_mp.debug(f"main process sleep: {sleep_time}")

    except KeyboardInterrupt:
        logger_mp.info("⛔ KeyboardInterrupt, exiting program...")
    except Exception as exc:
        session_failure = f"XR session failed: {exc}"
        import traceback
        logger_mp.error(traceback.format_exc())
        if live_h2 or args.ee in ("sharpa_wave", "sharpa"):
            exit_status = 1
    finally:
        if walking is not None:
            try:
                walking.stop()
                walking.check_mode()
            except Exception as exc:
                session_failure = f"H2 walking shutdown failed: {exc}"
                logger_mp.error(session_failure)
                exit_status = 1
        if odometry is not None:
            try:
                odometry.reader.Close()
            except Exception as exc:
                logger_mp.error(f"Odometry shutdown failed: {exc}")
                exit_status = 1
        wave_stopped = False
        remote_active = remote_wave is not None and remote_wave.started
        phase = "closing"
        if RECORD_RUNNING:
            save_recording(session_failure)
        if wave is not None:
            try:
                wave_stopped = wave.close()
                if not wave_stopped and session_failure is None:
                    raise RuntimeError("Local Wave service exited with an error")
            except Exception as exc:
                logger_mp.error(f"Wave shutdown failed: {exc}")
                exit_status = 1
        if remote_wave is not None:
            try:
                if remote_wave.started:
                    if args.wave_neutral and STOP and session_failure is None:
                        logger_mp.info("Requesting neutral hands before standby.")
                    logger_mp.info("Stopping Wave tracking and waiting for standby.")
                wave_stopped = remote_wave.close(
                    neutral=args.wave_neutral and STOP and session_failure is None
                )
                if wave_stopped:
                    logger_mp.info("Both Wave hands confirmed disabled.")
            except Exception as exc:
                logger_mp.error(f"Wave shutdown failed: {exc}")
                exit_status = 1
        for reader in wave_telemetry.values():
            reader.close()
        should_home = args.ee not in ("sharpa_wave", "sharpa") or (
            args.arm == "H2" and STOP and session_failure is None and wave_stopped and not returned_home
        )
        if walking is not None and session_failure:
            should_home = False
        homed = False
        if arm_ctrl is not None and should_home:
            try:
                if walking is not None:
                    walking.check_mode()
                    arm_ctrl.check_dds()
                    homed = arm_ctrl.ctrl_dual_arm_go_home(check=walking.check_mode) is not False
                elif args.tabletop:
                    homed = arm_ctrl.ctrl_dual_arm_go_home(release=False) is not False
                else:
                    homed = arm_ctrl.ctrl_dual_arm_go_home() is not False
                if not homed:
                    logger_mp.error("H2 home position was not confirmed.")
                    exit_status = 1
            except Exception as e:
                logger_mp.error(f"Failed to ctrl_dual_arm_go_home: {e}")
                exit_status = 1
        if args.arm == "H2" and arm_ctrl is not None:
            if (args.tabletop and STOP and session_failure is None and exit_status == 0
                    and (not remote_active or wave_stopped)):
                try:
                    logger_mp.info("Tabletop: restoring the initial head pose before WBC handoff.")
                    arm_ctrl.move_tabletop_head()
                except Exception as exc:
                    logger_mp.error(f"Failed to restore head pose: {exc}")
                    exit_status = 1
            if args.motion and (args.tabletop or not homed):
                try:
                    arm_ctrl.release_motion_control()
                except Exception as exc:
                    logger_mp.error(f"Failed to release H2 motion control: {exc}")
                    exit_status = 1
            try:
                arm_ctrl.close()
            except Exception as exc:
                logger_mp.error(f"Failed to close H2 DDS: {exc}")
                exit_status = 1
        if live_h2 and arm_ctrl is not None and not args.motion:
            logger_mp.warning("H2 remains in operator-selected debug mode. No WBC handoff.")

        try:
            if args.ipc:
                ipc_server.stop()
            else:
                stop_listening()
                listen_keyboard_thread.join()
        except Exception as e:
            logger_mp.error(f"Failed to stop keyboard listener or ipc server: {e}")
        
        try:
            if img_client is not None:
                img_client.close()
        except Exception as e:
            logger_mp.error(f"Failed to close image client: {e}")

        try:
            if tv_wrapper is not None:
                tv_wrapper.close()
        except Exception as e:
            logger_mp.error(f"Failed to close televuer wrapper: {e}")

        try:
            if args.sim:
                sim_state_subscriber.stop_subscribe()
        except Exception as e:
            logger_mp.error(f"Failed to stop sim state subscriber: {e}")
        
        try:
            if recorder is not None:
                recorder.close()
                if recorder.error:
                    logger_mp.error(f"Recording failed: {recorder.error}")
                    exit_status = 1
        except Exception as e:
            logger_mp.error(f"Failed to close recorder: {e}")
            exit_status = 1
        logger_mp.info("XR session closed." if not exit_status else "XR session closed with errors.")
        if live_h2:
            thor_lock.close()
        exit(exit_status)
