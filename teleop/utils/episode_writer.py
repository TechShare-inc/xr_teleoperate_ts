import datetime
import json
import os
import time
from queue import Empty, Full, Queue
from threading import Thread

import cv2
import logging_mp
import numpy as np

logger_mp = logging_mp.getLogger(__name__)


class EpisodeWriter:
    def __init__(
        self,
        task_dir,
        task_goal=None,
        task_desc=None,
        task_steps=None,
        frequency=30,
        image_size=(640, 480),
        rerun_log=True,
        metadata=None,
        queue_size=16,
    ):
        """
        image_size: [width, height]
        """
        logger_mp.info("==> EpisodeWriter initializing...\n")
        self.task_dir = task_dir
        self.text = {
            "goal": "Pick up the red cup on the table.",
            "desc": "task description",
            "steps": "step1: do this; step2: do that; ...",
        }
        if task_goal is not None:
            self.text["goal"] = task_goal
        if task_desc is not None:
            self.text["desc"] = task_desc
        if task_steps is not None:
            self.text["steps"] = task_steps

        self.frequency = frequency
        self.image_size = image_size

        self.rerun_log = rerun_log
        if self.rerun_log:
            from .rerun_visualizer import RerunLogger

            logger_mp.info("==> RerunLogger initializing...\n")
            self.rerun_logger = RerunLogger(
                prefix="online/", IdxRangeBoundary=60, memory_limit="300MB"
            )
            logger_mp.info("==> RerunLogger initializing ok.\n")

        self.item_id = -1
        self.episode_id = None
        self.data_info()
        self.info.update(metadata or {})
        self.error = None

        self.is_available = (
            True  # Indicates whether the class is available for new operations
        )
        # Initialize the queue and worker thread
        self.item_data_queue = Queue(maxsize=max(1, queue_size))
        self.stop_worker = False
        self.need_save = False  # Flag to indicate when save_episode is triggered
        self.worker_thread = Thread(target=self.process_queue, daemon=True)
        self.worker_thread.start()

        logger_mp.info("==> EpisodeWriter initialized successfully.\n")

    def is_ready(self):
        return self.is_available

    def data_info(self, version="1.0.0", date=None, author=None):
        self.info = {
            "version": "1.0.0" if version is None else version,
            "date": datetime.date.today().strftime("%Y-%m-%d")
            if date is None
            else date,
            "author": "unitree" if author is None else author,
            "image": {
                "width": self.image_size[0],
                "height": self.image_size[1],
                "fps": self.frequency,
            },
            "depth": {
                "width": self.image_size[0],
                "height": self.image_size[1],
                "fps": self.frequency,
            },
            "audio": {
                "sample_rate": 16000,
                "channels": 1,
                "format": "PCM",
                "bits": 16,
            },  # PCM_S16
            "joint_names": {
                "left_arm": [],
                "left_ee": [],
                "right_arm": [],
                "right_ee": [],
                "body": [],
            },
            "tactile_names": {
                "left_ee": [],
                "right_ee": [],
            },
            "sim_state": "",
        }

    def create_episode(self):
        """
        Create a new episode.
        Returns:
            bool: True if the episode is successfully created, False otherwise.
        Note:
            Once successfully created, this function will only be available again after save_episode complete its save task.
        """
        if self.stop_worker or not self.is_available:
            logger_mp.info(
                "==> The class is currently unavailable for new operations. Please wait until ongoing tasks are completed."
            )
            return False  # Return False if the class is unavailable

        # Reset episode-related data and create necessary directories
        self.item_id = -1
        self.error = None
        self.incomplete_reason = None
        self.wave_sync = {}
        self.info["start_timestamp"] = time.time()
        try:
            if self.episode_id is None:
                os.makedirs(self.task_dir, exist_ok=True)
                ids = (
                    name.removeprefix("episode_")
                    for name in os.listdir(self.task_dir)
                    if name.startswith("episode_")
                )
                self.episode_id = max(
                    (int(i) for i in ids if i.isdecimal()), default=-1
                )
            self.episode_id += 1
            self.episode_dir = os.path.join(
                self.task_dir, f"episode_{self.episode_id:04d}"
            )
            self.color_dir = os.path.join(self.episode_dir, "colors")
            self.depth_dir = os.path.join(self.episode_dir, "depths")
            self.audio_dir = os.path.join(self.episode_dir, "audios")
            self.json_path = os.path.join(self.episode_dir, "data.json")
            os.mkdir(self.episode_dir)
            for directory in (self.color_dir, self.depth_dir, self.audio_dir):
                os.mkdir(directory)
            with open(self.json_path, "wb") as f:
                info = json.dumps(self.info, ensure_ascii=False, indent=4)
                text = json.dumps(self.text, ensure_ascii=False, indent=4)
                f.write(f'{{\n"info": {info},\n"text": {text},\n"data": [\n'.encode())
                self.json_offset = f.tell()
        except (OSError, TypeError, ValueError) as exc:
            self._fail(f"Cannot create episode: {exc}")
            return False
        self.first_item = True

        self.is_available = False  # After the episode is created, the class is marked as unavailable until the episode is successfully saved
        return True  # Return True if the episode is successfully created

    def _fail(self, reason):
        if self.error is None:
            self.error = reason
            logger_mp.error(reason)

    def add_item(
        self,
        colors,
        depths=None,
        states=None,
        actions=None,
        tactiles=None,
        audios=None,
        sim_state=None,
        timestamp=None,
        camera_timestamps=None,
    ):
        if self.is_available or self.need_save or self.error or self.stop_worker:
            return False
        # Create the item data dictionary
        item_data = {
            "idx": self.item_id + 1,
            "colors": colors,
            "depths": depths,
            "states": states,
            "actions": actions,
            "tactiles": tactiles,
            "audios": audios,
            "sim_state": sim_state,
        }
        if timestamp is not None:
            item_data["timestamp"] = timestamp
        if camera_timestamps is not None:
            item_data["camera_timestamps"] = camera_timestamps
        try:
            self.item_data_queue.put_nowait(item_data)
        except Full:
            self._fail("Recording queue full, frame dropped")
            return False
        self.item_id += 1
        return True

    def process_queue(self):
        while not self.stop_worker or self.need_save:
            try:
                item_data = self.item_data_queue.get(timeout=0.05)
            except Empty:
                pass
            else:
                try:
                    self._process_item_data(item_data)
                except Exception as exc:  # noqa: BLE001 - report encoder errors across the thread boundary
                    self._fail(f"Failed to write frame {item_data['idx']}: {exc}")
                finally:
                    self.item_data_queue.task_done()

            if self.need_save and self.item_data_queue.empty():
                # Rewrite a failed footer once to include the error if storage recovers.
                for _ in range(2):
                    try:
                        self._save_episode()
                        reason = self.error or self.incomplete_reason
                        if reason:
                            logger_mp.warning(f"Saved incomplete episode to {self.json_path}. {reason}")
                        else:
                            count = self.item_id + 1
                            unit = "frame" if count == 1 else "frames"
                            logger_mp.info(f"Saved {count} {unit} to {self.json_path}")
                        break
                    except (OSError, TypeError, ValueError) as exc:
                        self._fail(f"Failed to finalize episode: {exc}")
                self.need_save = False
                self.is_available = True

    def _update_wave_sync(self, item):
        if "timestamp" not in item:
            return
        stamps = []
        for kind in ("states", "actions"):
            values = item.get(kind)
            if isinstance(values, dict):
                for key in ("left_ee", "right_ee"):
                    ee = values.get(key)
                    if isinstance(ee, dict) and isinstance(
                        ee.get("stamp"), (float, int)
                    ):
                        stamps.append(ee["stamp"])
        if stamps:
            age = item["timestamp"] - min(stamps)
            spread = max(stamps) - min(stamps)
            self.wave_sync["max_age_s"] = max(self.wave_sync.get("max_age_s", 0), age)
            self.wave_sync["max_spread_s"] = max(
                self.wave_sync.get("max_spread_s", 0), spread
            )

    def _process_item_data(self, item_data):
        idx = item_data["idx"]
        colors = item_data.get("colors", {})
        depths = item_data.get("depths", {})
        audios = item_data.get("audios", {})

        # Save images
        if colors:
            for color_key, color in colors.items():
                color_name = f"{str(idx).zfill(6)}_{color_key}.jpg"
                path = os.path.join(self.color_dir, color_name)
                if isinstance(color, bytes):
                    # Keep the camera JPEG intact. Only split stereo views need encoding.
                    with open(path, "wb") as image:
                        image.write(color)
                elif not cv2.imwrite(path, color):
                    raise OSError(f"Cannot save color image {color_name}")
                item_data["colors"][color_key] = os.path.join("colors", color_name)

        # Save depths
        if depths:
            for idx_depth, (depth_key, depth) in enumerate(depths.items()):
                depth_name = f"{str(idx).zfill(6)}_{depth_key}.jpg"
                if not cv2.imwrite(os.path.join(self.depth_dir, depth_name), depth):
                    raise OSError(f"Cannot save depth image {depth_name}")
                item_data["depths"][depth_key] = os.path.join("depths", depth_name)

        # Save audios
        if audios:
            for mic, audio in audios.items():
                audio_name = f"audio_{str(idx).zfill(6)}_{mic}.npy"
                np.save(
                    os.path.join(self.audio_dir, audio_name), audio.astype(np.int16)
                )
                item_data["audios"][mic] = os.path.join("audios", audio_name)

        # Only advance past a complete frame. The footer overwrites any partial write.
        data = json.dumps(item_data, ensure_ascii=False, indent=4).encode()
        with open(self.json_path, "r+b") as f:
            f.seek(self.json_offset)
            if not self.first_item:
                f.write(b",\n")
            f.write(data)
            end = f.tell()
        self.json_offset = end
        self.first_item = False
        self._update_wave_sync(item_data)

        # Log data if necessary
        if self.rerun_log:
            self.rerun_logger.log_item_data(item_data)

    def save_episode(self, *, incomplete_reason=None):
        """
        Trigger the save operation. This sets the save flag, and the process_queue thread will handle it.
        """
        if self.is_available or self.need_save:
            return
        if incomplete_reason is not None:
            self.incomplete_reason = incomplete_reason
        logger_mp.info(f"Recording stopped. Saving episode_{self.episode_id:04d}...")
        self.need_save = True

    def _save_episode(self):
        footer = {}
        if self.wave_sync:
            footer["wave_sync"] = self.wave_sync
        reason = self.error or self.incomplete_reason
        if reason:
            footer["incomplete_reason"] = reason
        with open(self.json_path, "r+b") as f:
            f.seek(self.json_offset)
            f.write(b"\n]")
            for name, value in footer.items():
                encoded = json.dumps(value, ensure_ascii=False)
                f.write(f',\n"{name}": {encoded}'.encode())
            f.write(b"\n}")
            f.truncate()

    def close(self):
        """Drain pending frames, with a deadline in case storage stops responding."""
        self.save_episode()
        self.stop_worker = True
        self.worker_thread.join(timeout=5)
        if self.worker_thread.is_alive():
            self._fail("Timed out closing episode writer")
