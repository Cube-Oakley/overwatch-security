from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .camera import CameraWorker
from .config import (
    AppConfig,
    config_path,
    db_path,
    load_config,
    recordings_dir,
    save_camera_classes,
    save_camera_zones,
    save_retention_days,
)
from .db import Database
from .detector import ObjectDetector
from .recorder import RecorderWorker, RetentionWorker

log = logging.getLogger("overwatch")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class AppState:
    config: AppConfig
    db: Database
    cameras: dict[str, CameraWorker]
    recorders: dict[str, RecorderWorker]
    retention: RetentionWorker
    recordings_root: Path
    detector: ObjectDetector


state = AppState()


@asynccontextmanager
async def lifespan(_: FastAPI):
    cfg = load_config(config_path())
    state.config = cfg
    state.recordings_root = recordings_dir()
    state.recordings_root.mkdir(parents=True, exist_ok=True)
    state.db = Database(db_path())
    state.cameras = {}
    state.recorders = {}
    state.detector = ObjectDetector.get()

    for cam in cfg.enabled_cameras:
        worker = CameraWorker(cam, cfg.stream, pre_roll_seconds=cfg.detection.pre_roll_seconds)
        worker.start()
        state.cameras[cam.id] = worker
        rec = RecorderWorker(worker, cfg.detection, cfg.recording, state.db, state.recordings_root, state.detector)
        rec.start()
        state.recorders[cam.id] = rec

    state.retention = RetentionWorker(state.db, state.recordings_root, cfg.recording.retention_days)
    state.retention.start()

    log.info("overwatch started with %d cameras", len(state.cameras))
    try:
        yield
    finally:
        log.info("overwatch shutting down")
        for r in state.recorders.values():
            r.stop()
        for c in state.cameras.values():
            c.stop()
        state.retention.stop()


app = FastAPI(title="Overwatch", lifespan=lifespan)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "time": time.time()}


@app.get("/api/cameras")
def list_cameras() -> dict:
    items = []
    for cam in state.config.cameras:
        w = state.cameras.get(cam.id)
        r = state.recorders.get(cam.id)
        last_det = r.last_detection if r else None
        items.append({
            "id": cam.id,
            "name": cam.name,
            "enabled": cam.enabled,
            "connected": bool(w and w.status.connected),
            "fps": round(w.status.fps, 1) if w else 0.0,
            "width": w.status.width if w else 0,
            "height": w.status.height if w else 0,
            "last_frame_at": w.status.last_frame_at if w else 0.0,
            "last_error": w.status.last_error if w else "",
            "is_recording": bool(r and r.is_recording),
            "classes": cam.classes if cam.classes else state.config.detection.classes,
            "ignore_zones": cam.ignore_zones,
            "last_detection": {
                "name": last_det.name,
                "confidence": round(last_det.confidence, 2),
                "at": r.last_detection_at,
            } if last_det else None,
        })
    return {"cameras": items}


@app.get("/api/settings")
def get_settings() -> dict:
    return {
        "retention_days": state.retention.retention_days,
        "retention_enabled": state.retention.retention_days > 0,
    }


@app.put("/api/settings")
def update_settings(body: dict = Body(...)) -> dict:
    """Update global settings. Currently: retention_enabled + retention_days."""
    days = state.retention.retention_days
    if "retention_enabled" in body:
        enabled = bool(body["retention_enabled"])
        if not enabled:
            days = 0
        elif days == 0:
            # Re-enabling but no value given — use a sane default
            days = int(body.get("retention_days", 14))
    if "retention_days" in body and body.get("retention_enabled", True):
        d = body["retention_days"]
        if not isinstance(d, (int, float)) or d < 0 or d > 3650:
            raise HTTPException(status_code=400, detail="retention_days must be 0..3650")
        days = int(d)
    save_retention_days(config_path(), days)
    state.config.recording.retention_days = days
    state.retention.set_retention_days(days)
    return {"retention_days": days, "retention_enabled": days > 0}


@app.post("/api/recordings/prune")
def prune_now() -> dict:
    """Trigger an immediate retention sweep."""
    state.retention.sweep_now()
    return {"ok": True}


@app.get("/api/detector/classes")
def detector_classes() -> dict:
    """List every class the model can detect, with whether it's in the global allow-list."""
    names = sorted(state.detector.class_names.values())
    enabled = set(state.config.detection.classes)
    return {"classes": names, "default_enabled": sorted(enabled)}


@app.put("/api/cameras/{cam_id}/zones")
def update_zones(cam_id: str, body: dict = Body(...)) -> dict:
    cam_cfg = next((c for c in state.config.cameras if c.id == cam_id), None)
    if not cam_cfg:
        raise HTTPException(status_code=404, detail="camera not found")
    zones = body.get("zones", [])
    if not isinstance(zones, list):
        raise HTTPException(status_code=400, detail="zones must be a list of polygons")
    # Normalize + validate
    norm: list[list[list[float]]] = []
    for poly in zones:
        if not isinstance(poly, list) or len(poly) < 3:
            raise HTTPException(status_code=400, detail="each polygon needs >= 3 points")
        pts = []
        for p in poly:
            if not (isinstance(p, list) and len(p) == 2):
                raise HTTPException(status_code=400, detail="point must be [x, y]")
            x, y = float(p[0]), float(p[1])
            pts.append([max(0.0, min(1.0, x)), max(0.0, min(1.0, y))])
        norm.append(pts)
    save_camera_zones(config_path(), cam_id, norm)
    cam_cfg.ignore_zones = norm
    if cam_id in state.recorders:
        state.recorders[cam_id].set_ignore_zones(norm)
    return {"ok": True, "zones": norm}


@app.put("/api/cameras/{cam_id}/classes")
def update_classes(cam_id: str, body: dict = Body(...)) -> dict:
    cam_cfg = next((c for c in state.config.cameras if c.id == cam_id), None)
    if not cam_cfg:
        raise HTTPException(status_code=404, detail="camera not found")
    classes = body.get("classes")
    if classes is not None:
        if not isinstance(classes, list) or not all(isinstance(c, str) for c in classes):
            raise HTTPException(status_code=400, detail="classes must be a list of strings or null")
        # Filter to known classes only
        known = set(state.detector.class_names.values())
        classes = [c for c in classes if c in known]
    save_camera_classes(config_path(), cam_id, classes)
    cam_cfg.classes = classes
    if cam_id in state.recorders:
        state.recorders[cam_id].set_classes(classes)
    return {"ok": True, "classes": classes if classes is not None else state.config.detection.classes}


@app.get("/api/cameras/{cam_id}/snapshot")
def snapshot(cam_id: str):
    worker = state.cameras.get(cam_id)
    if not worker:
        raise HTTPException(status_code=404, detail="camera not found")
    data = worker.snapshot_jpeg()
    if data is None:
        raise HTTPException(status_code=503, detail="no frame yet")
    return StreamingResponse(iter([data]), media_type="image/jpeg")


@app.get("/api/cameras/{cam_id}/stream")
async def stream(cam_id: str, request: Request):
    """MJPEG multipart stream. Embed in an <img> tag."""
    worker = state.cameras.get(cam_id)
    if not worker:
        raise HTTPException(status_code=404, detail="camera not found")

    boundary = "frame"

    async def gen():
        loop = asyncio.get_event_loop()
        last_ts = 0.0
        while True:
            if await request.is_disconnected():
                return
            frame_data, ts = await loop.run_in_executor(None, worker.get_latest)
            if frame_data is None or ts == last_ts:
                await asyncio.sleep(0.04)
                continue
            last_ts = ts
            # Encode in executor — cv2.imencode releases the GIL but still a few ms of work
            jpeg = await loop.run_in_executor(None, worker.snapshot_jpeg)
            if jpeg is None:
                await asyncio.sleep(0.04)
                continue
            yield (
                b"--" + boundary.encode() + b"\r\n"
                b"Content-Type: image/jpeg\r\n"
                b"Content-Length: " + str(len(jpeg)).encode() + b"\r\n\r\n"
                + jpeg + b"\r\n"
            )

    headers = {
        "Cache-Control": "no-cache, private",
        "Pragma": "no-cache",
        "Connection": "close",
    }
    return StreamingResponse(
        gen(),
        media_type=f"multipart/x-mixed-replace; boundary={boundary}",
        headers=headers,
    )


@app.get("/api/recordings")
def list_recordings(
    camera_id: str | None = None,
    trigger: str | None = None,
    after: float | None = None,
    before: float | None = None,
    limit: int = 200,
) -> dict:
    rows = state.db.list_recordings(
        camera_id=camera_id, trigger=trigger, after=after, before=before, limit=limit,
    )
    return {"recordings": rows}


@app.get("/api/recordings/triggers")
def list_recording_triggers() -> dict:
    return {"triggers": state.db.list_triggers()}


@app.get("/api/recordings/{rec_id}")
def get_recording(rec_id: int) -> dict:
    row = state.db.get_recording(rec_id)
    if not row:
        raise HTTPException(status_code=404, detail="recording not found")
    return row


def _delete_recording_files(row: dict) -> None:
    if not row:
        return
    f = state.recordings_root / row["file_path"]
    if f.exists():
        try:
            f.unlink()
        except OSError:
            pass
    if row.get("thumbnail_path"):
        t = state.recordings_root / row["thumbnail_path"]
        if t.exists():
            try:
                t.unlink()
            except OSError:
                pass


@app.delete("/api/recordings/{rec_id}")
def delete_recording(rec_id: int) -> dict:
    row = state.db.delete_recording(rec_id)
    if not row:
        raise HTTPException(status_code=404, detail="recording not found")
    _delete_recording_files(row)
    return {"deleted": rec_id}


@app.delete("/api/recordings")
def delete_recordings(body: dict = Body(...)) -> dict:
    """Bulk delete. Body: {"ids": [1, 2, ...]}"""
    ids = body.get("ids", [])
    if not isinstance(ids, (list, tuple)):
        raise HTTPException(status_code=400, detail="ids must be a list of integers")
    deleted: list[int] = []
    for raw in ids:
        try:
            rid = int(raw)
            row = state.db.delete_recording(rid)
            if row:
                _delete_recording_files(row)
                deleted.append(rid)
        except Exception:
            pass
    return {"deleted": deleted}


@app.get("/api/recordings/{rec_id}/file")
def recording_file(rec_id: int):
    row = state.db.get_recording(rec_id)
    if not row:
        raise HTTPException(status_code=404, detail="recording not found")
    path = state.recordings_root / row["file_path"]
    if not path.exists():
        raise HTTPException(status_code=410, detail="file no longer on disk")
    return FileResponse(path, media_type="video/mp4", filename=path.name)


@app.get("/api/recordings/{rec_id}/thumbnail")
def recording_thumbnail(rec_id: int):
    row = state.db.get_recording(rec_id)
    if not row or not row.get("thumbnail_path"):
        raise HTTPException(status_code=404, detail="thumbnail not found")
    path = state.recordings_root / row["thumbnail_path"]
    if not path.exists():
        raise HTTPException(status_code=404, detail="thumbnail missing")
    return FileResponse(path, media_type="image/jpeg")


# Frontend static files. Catch-all so refreshing inside the SPA works.
FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/")
    def index():
        return FileResponse(FRONTEND_DIR / "index.html")

    @app.get("/{path:path}")
    def spa(path: str):
        candidate = FRONTEND_DIR / path
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIR / "index.html")
else:
    @app.get("/")
    def root_missing():
        return JSONResponse({"error": "frontend not bundled"}, status_code=500)
