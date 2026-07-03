"""Object-detection-triggered clip recorder.

One RecorderWorker per camera. Pulls frames from a CameraWorker, runs the
shared YOLO detector every Nth frame, and when an allowed class is detected,
spawns an ffmpeg subprocess that encodes a single MP4 from raw BGR frames
piped over stdin.

Pre-roll captures a few seconds before the trigger; post-roll keeps recording
for N seconds after the last detection. This avoids clipping the start/end of
real events.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from .camera import CameraWorker
from .config import DetectionConfig, RecordingConfig
from .db import Database
from .detector import Detection, ObjectDetector

log = logging.getLogger(__name__)


def _point_in_polygon(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    """Ray-casting test. poly is a list of (x, y) points in the same coord space as x, y."""
    if len(poly) < 3:
        return False
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


class _FFmpegSink:
    """ffmpeg subprocess that consumes raw BGR frames over stdin and emits MP4."""

    def __init__(self, out_path: Path, width: int, height: int, fps: int):
        self.out_path = out_path
        self.width = width
        self.height = height
        self.fps = fps
        self._proc: subprocess.Popen | None = None

    def start(self) -> None:
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "ffmpeg",
            "-loglevel", "error",
            "-y",
            "-f", "rawvideo",
            "-pix_fmt", "bgr24",
            "-s", f"{self.width}x{self.height}",
            "-r", str(self.fps),
            "-i", "pipe:0",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-tune", "zerolatency",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(self.out_path),
        ]
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def write(self, frame: np.ndarray) -> bool:
        if self._proc is None or self._proc.stdin is None:
            return False
        if frame.shape[1] != self.width or frame.shape[0] != self.height:
            frame = cv2.resize(frame, (self.width, self.height))
        try:
            self._proc.stdin.write(frame.tobytes())
            return True
        except BrokenPipeError:
            return False

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
            self._proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self._proc.kill()
        finally:
            self._proc = None


class RecorderWorker:
    def __init__(
        self,
        camera: CameraWorker,
        detection: DetectionConfig,
        recording: RecordingConfig,
        db: Database,
        recordings_dir: Path,
        detector: ObjectDetector,
    ):
        self.camera = camera
        self.detection = detection
        self.recording = recording
        self.db = db
        self.recordings_dir = recordings_dir
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        self.detector = detector
        # Per-camera class override falls back to global if unset/empty
        effective_classes = camera.cfg.classes if camera.cfg.classes else detection.classes
        self.class_ids = detector.resolve_classes(effective_classes)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"rec-{camera.cfg.id}", daemon=True)
        self.last_detection: Detection | None = None
        self.last_detection_at: float = 0.0
        self.is_recording: bool = False
        # For suppressing repeated clips of stationary/parked objects (anti-spam)
        self._last_trigger_signature: list[tuple[int, float, float]] | None = None
        # Zones: list of polygons of normalized [x, y] points. Hot-mutable.
        self._zones_lock = threading.Lock()
        self._ignore_zones: list[list[tuple[float, float]]] = [
            [(float(p[0]), float(p[1])) for p in poly] for poly in camera.cfg.ignore_zones
        ]

    def set_ignore_zones(self, zones: list[list[list[float]]]) -> None:
        with self._zones_lock:
            self._ignore_zones = [[(float(p[0]), float(p[1])) for p in poly] for poly in zones]

    def set_classes(self, classes: list[str] | None) -> None:
        effective = classes if classes else self.detection.classes
        self.class_ids = self.detector.resolve_classes(effective)

    def _filter_zones(self, dets: list[Detection], width: int, height: int) -> list[Detection]:
        """Drop detections whose bbox bottom-center falls inside an ignore zone.

        We use the bottom-center (the "foot point") rather than the geometric center
        because for ground-based objects (cars, people, animals) that point is the
        physical location of the object on the ground plane. Outlining the ground
        area you want ignored matches user intuition; outlining the visible
        silhouette would not.
        """
        with self._zones_lock:
            zones = self._ignore_zones
        if not zones:
            return dets
        w = max(1, width)
        h = max(1, height)
        out: list[Detection] = []
        for d in dets:
            fx = (d.x1 + d.x2) / 2.0 / w
            fy = d.y2 / h
            if any(_point_in_polygon(fx, fy, poly) for poly in zones):
                continue
            out.append(d)
        return out

    def _compute_signature(self, dets: list[Detection], width: int, height: int) -> list[tuple[int, float, float]]:
        """Normalized (cls_id, cx, cy) for quick stationary comparison. Rounded for stability."""
        if not dets or width <= 0 or height <= 0:
            return []
        w = max(1, width)
        h = max(1, height)
        sig: list[tuple[int, float, float]] = []
        for d in dets:
            cx = ((d.x1 + d.x2) / 2.0) / w
            cy = ((d.y1 + d.y2) / 2.0) / h
            sig.append((int(d.cls_id), round(cx, 3), round(cy, 3)))
        return sorted(sig)

    def _is_significant_change(self, current_sig: list[tuple[int, float, float]]) -> bool:
        """Return True if current detections represent movement/new objects vs last trigger."""
        prev = self._last_trigger_signature
        if not prev:
            return True
        if len(current_sig) != len(prev):
            return True
        # Each current item must have a close same-class match in prev (centroid dist < ~8% frame)
        for ccls, ccx, ccy in current_sig:
            matched = False
            for pcls, pcx, pcy in prev:
                if ccls == pcls:
                    dist = ((ccx - pcx) ** 2 + (ccy - pcy) ** 2) ** 0.5
                    if dist < 0.08:
                        matched = True
                        break
            if not matched:
                return True
        return False

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _detect(self, frame: np.ndarray) -> list[Detection]:
        dets = self.detector.detect(
            frame,
            class_ids=self.class_ids,
            confidence=self.detection.confidence,
            imgsz=self.detection.imgsz,
        )
        h, w = frame.shape[:2]
        return self._filter_zones(dets, w, h)

    def _run(self) -> None:
        last_seen_ts = 0.0
        last_trigger_end = 0.0
        frame_counter = 0
        interval = max(1, self.detection.interval_frames)

        while not self._stop.is_set():
            frame, ts = self.camera.get_latest()
            if frame is None or ts == last_seen_ts:
                self.camera.wait_for_frame(timeout=1.0)
                continue
            last_seen_ts = ts
            frame_counter += 1

            if not self.detection.enabled:
                time.sleep(0.2)
                continue

            if frame_counter % interval != 0:
                continue

            dets = self._detect(frame)
            if dets:
                # Track best (highest-confidence) detection for UI status
                best = max(dets, key=lambda d: d.confidence)
                self.last_detection = best
                self.last_detection_at = time.time()

                now = time.time()
                if (now - last_trigger_end) >= self.detection.cooldown_seconds:
                    h, w = frame.shape[:2]
                    sig = self._compute_signature(dets, w, h)
                    if self._is_significant_change(sig):
                        self._last_trigger_signature = sig
                        last_trigger_end = self._record_clip(best, frame)
                        self.is_recording = False
                    # else: stationary repeat (parked car etc.) — suppress to avoid spam clips
                    # UI still shows the last_detection so status is live

        log.info("recorder %s: stopped", self.camera.cfg.id)

    def _record_clip(self, trigger_det: Detection, first_frame: np.ndarray) -> float:
        cam = self.camera.cfg
        h, w = first_frame.shape[:2]
        # Use observed camera fps when available so the MP4 plays back at real speed
        # (many RTSP cams deliver 5-8 fps; fixed 15 would make playback look sped-up).
        obs = self.camera.status.fps if hasattr(self.camera, "status") else 0
        fps = max(1, int(round(obs))) if obs >= 2 else max(1, self.recording.fps)
        started = time.time()
        ts_str = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d-%H%M%S")
        rel_dir = Path(cam.id) / datetime.now().strftime("%Y-%m-%d")
        out_rel = rel_dir / f"{cam.id}-{ts_str}-{trigger_det.name}.mp4"
        out_path = self.recordings_dir / out_rel

        sink = _FFmpegSink(out_path, w, h, fps)
        try:
            sink.start()
        except FileNotFoundError:
            log.error("ffmpeg not found on PATH; recording disabled")
            return time.time()

        thumb_rel = rel_dir / f"{cam.id}-{ts_str}-{trigger_det.name}.jpg"
        thumb_path = self.recordings_dir / thumb_rel
        thumb_path.parent.mkdir(parents=True, exist_ok=True)
        # Save a thumbnail with the detection box drawn on it
        thumb_frame = first_frame.copy()
        cv2.rectangle(thumb_frame,
                      (trigger_det.x1, trigger_det.y1),
                      (trigger_det.x2, trigger_det.y2),
                      (0, 0, 255), 2)
        label = f"{trigger_det.name} {trigger_det.confidence:.0%}"
        cv2.putText(thumb_frame, label, (trigger_det.x1, max(15, trigger_det.y1 - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2, cv2.LINE_AA)
        cv2.imwrite(str(thumb_path), thumb_frame, [cv2.IMWRITE_JPEG_QUALITY, 80])

        rec_id = self.db.insert_recording(
            camera_id=cam.id,
            camera_name=cam.name,
            started_at=started,
            file_path=str(out_rel).replace(os.sep, "/"),
            trigger=trigger_det.name,
            thumbnail_path=str(thumb_rel).replace(os.sep, "/"),
        )
        self.is_recording = True
        log.info("recorder %s: clip start %s (trigger=%s %.0f%%)",
                 cam.id, out_rel, trigger_det.name, trigger_det.confidence * 100)

        # Write pre-roll first
        for _, pf in self.camera.preroll_frames():
            if not sink.write(pf):
                break

        last_seen = time.time()
        post_roll = self.detection.post_roll_seconds
        max_duration = self.recording.max_clip_seconds
        frame_interval = 1.0 / fps
        last_written_ts = 0.0
        interval = max(1, self.detection.interval_frames)
        rec_frame_counter = 0

        while not self._stop.is_set():
            frame, ts = self.camera.get_latest()
            if frame is None:
                if time.time() - last_seen > 3:
                    break
                time.sleep(0.05)
                continue
            if ts == last_written_ts:
                time.sleep(frame_interval / 2)
                continue
            last_written_ts = ts
            rec_frame_counter += 1

            if not sink.write(frame):
                break

            if rec_frame_counter % interval == 0:
                dets = self._detect(frame)
                if dets:
                    best = max(dets, key=lambda d: d.confidence)
                    self.last_detection = best
                    self.last_detection_at = time.time()
                    last_seen = time.time()

            now = time.time()
            if (now - last_seen) > post_roll:
                break
            if (now - started) > max_duration:
                log.info("recorder %s: clip hit max_clip_seconds", cam.id)
                break
            time.sleep(frame_interval)

        sink.close()
        ended = time.time()
        size = out_path.stat().st_size if out_path.exists() else 0
        self.db.finalize_recording(rec_id, ended, size)
        log.info("recorder %s: clip end %s (%.1fs, %d bytes)", cam.id, out_rel, ended - started, size)
        return ended


class RetentionWorker:
    def __init__(self, db: Database, recordings_dir: Path, retention_days: int):
        self.db = db
        self.recordings_dir = recordings_dir
        self._retention_days = retention_days
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="retention", daemon=True)

    @property
    def retention_days(self) -> int:
        return self._retention_days

    def set_retention_days(self, days: int) -> None:
        self._retention_days = max(0, int(days))
        self._wake.set()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def sweep_now(self) -> None:
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._sweep()
            except Exception as e:
                log.exception("retention sweep failed: %s", e)
            # Sleep up to an hour, but wake early if retention changed or sweep requested
            self._wake.wait(3600)
            self._wake.clear()

    def _sweep(self) -> None:
        if self._retention_days <= 0:
            return
        cutoff = time.time() - self._retention_days * 86400
        for row in self.db.list_older_than(cutoff):
            f = self.recordings_dir / row["file_path"]
            thumb = self.recordings_dir / row["thumbnail_path"] if row.get("thumbnail_path") else None
            if f.exists():
                try:
                    f.unlink()
                except OSError:
                    pass
            if thumb and thumb.exists():
                try:
                    thumb.unlink()
                except OSError:
                    pass
            self.db.delete_recording(row["id"])
        for cam_dir in self.recordings_dir.iterdir() if self.recordings_dir.exists() else []:
            if not cam_dir.is_dir():
                continue
            for day_dir in list(cam_dir.iterdir()):
                if day_dir.is_dir() and not any(day_dir.iterdir()):
                    shutil.rmtree(day_dir, ignore_errors=True)
