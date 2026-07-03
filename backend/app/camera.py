"""RTSP capture worker with automatic reconnect."""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np

from .config import CameraConfig, StreamConfig

log = logging.getLogger(__name__)


@dataclass
class CameraStatus:
    connected: bool = False
    last_frame_at: float = 0.0
    fps: float = 0.0
    width: int = 0
    height: int = 0
    last_error: str = ""


class CameraWorker:
    """One thread per camera. Holds the latest frame and a short pre-roll buffer.

    Frames are decoded in BGR (OpenCV native). Encoding to JPEG happens on demand
    so we don't waste CPU when nobody is watching.
    """

    def __init__(self, cfg: CameraConfig, stream_cfg: StreamConfig, pre_roll_seconds: int = 3):
        self.cfg = cfg
        self.stream_cfg = stream_cfg
        self._stop = threading.Event()
        self._frame_lock = threading.Lock()
        self._latest: np.ndarray | None = None
        self._latest_ts: float = 0.0
        self._frame_cond = threading.Condition()
        self.status = CameraStatus()
        # ring buffer of (timestamp, frame) for pre-roll recording
        self._preroll: deque[tuple[float, np.ndarray]] = deque(maxlen=pre_roll_seconds * 30)
        self._thread = threading.Thread(target=self._run, name=f"cam-{cfg.id}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _open(self) -> cv2.VideoCapture:
        cap = cv2.VideoCapture(self.cfg.url, cv2.CAP_FFMPEG)
        # Small internal buffer so we don't fall behind
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        return cap

    def _run(self) -> None:
        backoff = 1.0
        frame_count = 0
        fps_window_start = time.time()
        while not self._stop.is_set():
            cap = self._open()
            if not cap.isOpened():
                self.status.connected = False
                self.status.last_error = "open_failed"
                log.warning("camera %s: open failed, retrying in %.1fs", self.cfg.id, backoff)
                if self._stop.wait(backoff):
                    return
                backoff = min(backoff * 1.7, 15.0)
                continue

            log.info("camera %s: connected to %s", self.cfg.id, _sanitize(self.cfg.url))
            self.status.connected = True
            self.status.last_error = ""
            backoff = 1.0

            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    self.status.connected = False
                    self.status.last_error = "read_failed"
                    log.warning("camera %s: read failed, reconnecting", self.cfg.id)
                    break

                frame = self._maybe_downscale(frame)
                now = time.time()
                with self._frame_lock:
                    self._latest = frame
                    self._latest_ts = now
                with self._frame_cond:
                    self._frame_cond.notify_all()
                self._preroll.append((now, frame))
                self.status.last_frame_at = now
                self.status.height, self.status.width = frame.shape[:2]
                frame_count += 1
                if now - fps_window_start >= 2.0:
                    self.status.fps = frame_count / (now - fps_window_start)
                    frame_count = 0
                    fps_window_start = now

            cap.release()
        log.info("camera %s: worker stopped", self.cfg.id)

    def _maybe_downscale(self, frame: np.ndarray) -> np.ndarray:
        max_w = self.stream_cfg.max_width
        h, w = frame.shape[:2]
        if max_w and w > max_w:
            scale = max_w / w
            return cv2.resize(frame, (max_w, int(h * scale)), interpolation=cv2.INTER_AREA)
        return frame

    def get_latest(self) -> tuple[np.ndarray | None, float]:
        with self._frame_lock:
            if self._latest is None:
                return None, 0.0
            return self._latest.copy(), self._latest_ts

    def wait_for_frame(self, timeout: float = 5.0) -> bool:
        with self._frame_cond:
            return self._frame_cond.wait(timeout)

    def snapshot_jpeg(self) -> bytes | None:
        frame, _ = self.get_latest()
        if frame is None:
            return None
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self.stream_cfg.jpeg_quality])
        return buf.tobytes() if ok else None

    def preroll_frames(self) -> list[tuple[float, np.ndarray]]:
        return list(self._preroll)


def _sanitize(url: str) -> str:
    # Hide creds in log lines
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        if "@" in rest:
            _, host = rest.split("@", 1)
            return f"{scheme}://***@{host}"
    return url
