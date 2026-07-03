"""YOLOv8 object detector (CPU).

A single YOLO model is loaded once and shared across cameras — inference is
serialized through a lock because torch CPU contention from concurrent threads
would just thrash. With ~3 detections/sec per camera that's still well within
what yolov8n can sustain on a modern CPU.
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)

# COCO class names accepted by default. Configured via config.detection.classes.
DEFAULT_CLASSES = ["person", "bicycle", "car", "motorcycle", "bus", "truck", "cat", "dog"]


@dataclass
class Detection:
    cls_id: int
    name: str
    confidence: float
    # xyxy in original frame pixels
    x1: int
    y1: int
    x2: int
    y2: int


class ObjectDetector:
    """Shared YOLO model. Use detect() from any thread; calls are serialized."""

    _instance: "ObjectDetector | None" = None
    _instance_lock = threading.Lock()

    def __init__(self, model_path: str | None = None):
        from ultralytics import YOLO
        path = model_path or os.environ.get("OVERWATCH_MODEL", "/app/models/yolov8n.pt")
        log.info("loading YOLO model from %s", path)
        self._model = YOLO(path)
        self._lock = threading.Lock()
        self.class_names: dict[int, str] = dict(self._model.names)  # {0: 'person', ...}
        self.name_to_id: dict[str, int] = {v: k for k, v in self.class_names.items()}

    @classmethod
    def get(cls, model_path: str | None = None) -> "ObjectDetector":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls(model_path)
            return cls._instance

    def resolve_classes(self, names: list[str]) -> list[int]:
        ids: list[int] = []
        unknown: list[str] = []
        for n in names:
            n = n.strip().lower()
            if n in self.name_to_id:
                ids.append(self.name_to_id[n])
            else:
                unknown.append(n)
        if unknown:
            log.warning("unknown classes in config (ignored): %s", unknown)
        return ids

    def detect(
        self,
        frame_bgr: np.ndarray,
        class_ids: list[int],
        confidence: float = 0.35,
        imgsz: int = 480,
    ) -> list[Detection]:
        """Run inference on a frame. Returns only detections matching class_ids."""
        with self._lock:
            results = self._model.predict(
                source=frame_bgr,
                conf=confidence,
                imgsz=imgsz,
                classes=class_ids if class_ids else None,
                verbose=False,
            )
        out: list[Detection] = []
        if not results:
            return out
        r = results[0]
        if r.boxes is None or len(r.boxes) == 0:
            return out
        xyxy = r.boxes.xyxy.cpu().numpy().astype(int)
        confs = r.boxes.conf.cpu().numpy()
        clss = r.boxes.cls.cpu().numpy().astype(int)
        for (x1, y1, x2, y2), c, k in zip(xyxy, confs, clss):
            out.append(Detection(
                cls_id=int(k),
                name=self.class_names.get(int(k), str(int(k))),
                confidence=float(c),
                x1=int(x1), y1=int(y1), x2=int(x2), y2=int(y2),
            ))
        return out
