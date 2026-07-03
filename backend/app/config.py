from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class CameraConfig:
    id: str
    name: str
    url: str
    enabled: bool = True
    # Optional per-camera class override. If None/empty, fall back to detection.classes.
    classes: list[str] | None = None
    # List of polygons, each a list of [x, y] points in NORMALIZED coords (0..1).
    # Any detection whose bbox center falls inside one of these polygons is dropped.
    ignore_zones: list[list[list[float]]] = field(default_factory=list)


@dataclass
class DetectionConfig:
    enabled: bool = True
    # YOLOv8 settings
    classes: list[str] = field(default_factory=lambda: [
        "person", "bicycle", "car", "motorcycle", "bus", "truck", "cat", "dog"
    ])
    confidence: float = 0.35
    interval_frames: int = 6        # run YOLO on every Nth captured frame
    imgsz: int = 480                # inference resolution; smaller = faster
    # Recorder timing
    cooldown_seconds: int = 8
    pre_roll_seconds: int = 3
    post_roll_seconds: int = 5


@dataclass
class RecordingConfig:
    max_clip_seconds: int = 120
    retention_days: int = 14
    fps: int = 15
    container: str = "mp4"


@dataclass
class StreamConfig:
    jpeg_quality: int = 75
    max_width: int = 960


@dataclass
class AppConfig:
    cameras: list[CameraConfig] = field(default_factory=list)
    detection: DetectionConfig = field(default_factory=DetectionConfig)
    recording: RecordingConfig = field(default_factory=RecordingConfig)
    stream: StreamConfig = field(default_factory=StreamConfig)

    @property
    def enabled_cameras(self) -> list[CameraConfig]:
        return [c for c in self.cameras if c.enabled]


def _coerce(cls, payload: dict[str, Any] | None):
    if not payload:
        return cls()
    fields = {f.name for f in cls.__dataclass_fields__.values()}
    return cls(**{k: v for k, v in payload.items() if k in fields})


def load_config(path: str | os.PathLike) -> AppConfig:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Config not found at {p}")
    raw = json.loads(p.read_text())
    cam_fields = {f.name for f in CameraConfig.__dataclass_fields__.values()}
    cams = [CameraConfig(**{k: v for k, v in c.items() if k in cam_fields}) for c in raw.get("cameras", [])]
    return AppConfig(
        cameras=cams,
        detection=_coerce(DetectionConfig, raw.get("detection")),
        recording=_coerce(RecordingConfig, raw.get("recording")),
        stream=_coerce(StreamConfig, raw.get("stream")),
    )


def save_camera_zones(path: str | os.PathLike, camera_id: str, zones: list[list[list[float]]]) -> None:
    """Write ignore_zones for a camera back to config.json, preserving everything else."""
    p = Path(path)
    raw = json.loads(p.read_text())
    found = False
    for cam in raw.get("cameras", []):
        if cam.get("id") == camera_id:
            cam["ignore_zones"] = zones
            found = True
            break
    if not found:
        raise ValueError(f"camera {camera_id} not found in config")
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(raw, indent=2))
    tmp.replace(p)


def save_retention_days(path: str | os.PathLike, days: int) -> None:
    p = Path(path)
    raw = json.loads(p.read_text())
    raw.setdefault("recording", {})["retention_days"] = max(0, int(days))
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(raw, indent=2))
    tmp.replace(p)


def save_camera_classes(path: str | os.PathLike, camera_id: str, classes: list[str] | None) -> None:
    p = Path(path)
    raw = json.loads(p.read_text())
    for cam in raw.get("cameras", []):
        if cam.get("id") == camera_id:
            if classes is None:
                cam.pop("classes", None)
            else:
                cam["classes"] = classes
            break
    else:
        raise ValueError(f"camera {camera_id} not found in config")
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(raw, indent=2))
    tmp.replace(p)


def config_path() -> Path:
    return Path(os.environ.get("OVERWATCH_CONFIG", "/data/config.json"))


def recordings_dir() -> Path:
    return Path(os.environ.get("OVERWATCH_RECORDINGS", "/data/recordings"))


def db_path() -> Path:
    return Path(os.environ.get("OVERWATCH_DB", "/data/overwatch.db"))
