# OVERWATCH

A self-hosted RTSP camera dashboard with motion-triggered recording. Runs as a
single Docker container. Same `docker compose up` works on Linux and Windows.

## Features

- Multi-camera live view, designed for 2–4 cameras (up to 6 in the grid)
- Click any tile to expand it fullscreen; click again or press `Esc` to restore
- MJPEG-over-HTTP streaming — works in any browser, no plugins, low latency on LAN
- **YOLOv8** object detection (CPU-only). Triggers on `person, bicycle, car, motorcycle, bus, truck, cat, dog` by default — fully configurable.
- Per-camera **class overrides** (e.g. ignore `car` on a camera that always has one parked)
- Per-camera **ignore zones** — draw polygons over areas you want the detector to skip (parked vehicles, swaying trees, busy streets in the corner of a frame). Editor is a click-to-draw overlay on a snapshot of the live feed.
- Motion-triggered MP4 recording with pre-roll and post-roll. Thumbnails are saved with the detection bounding box drawn on them.
- Recordings browser with thumbnails, in-browser playback, delete
- Automatic retention (default 14 days)
- Dark, responsive UI with a Terminator HUD aesthetic

## Quickstart

### 1. Configure cameras

Copy the example config into place, then edit it:

```bash
mkdir -p data
cp config.example.json data/config.json
```

Two cameras are pre-filled — set `url`, `name`, and add more entries as you go.
The grid auto-resizes for the number of `enabled` cameras.

```json
{
  "cameras": [
    { "id": "cam1", "name": "Front Door", "url": "rtsp://username:password@camera-ip:554/h264Stream", "enabled": true },
    { "id": "cam2", "name": "Driveway",   "url": "rtsp://username:password@camera-ip:554/h264Stream", "enabled": true }
  ],
  ...
}
```

Adjust `detection.confidence` (0.25 = jumpy, 0.5 = needs a clear view) and
`recording.retention_days` to taste. Most per-camera tuning is easier through
the in-browser editor (gear icon on each tile).

### 2. Run it

#### Linux

```bash
cp .env.example .env   # optional; defaults work
docker compose up -d --build
```

Open http://localhost:8080.

#### Windows (Docker Desktop + WSL2)

1. Install Docker Desktop and make sure WSL2 integration is on.
2. From PowerShell or Windows Terminal in the project folder:
   ```powershell
   copy .env.example .env
   docker compose up -d --build
   ```
3. Open http://localhost:8080.

The container reaches your cameras over the LAN — no host networking needed.
Windows Defender Firewall may prompt the first time; allow access on Private networks.

### 3. Move it between systems

Everything stateful lives under `./data/`:

- `data/config.json` — cameras + tunables
- `data/recordings/` — MP4 clips and thumbnails
- `data/overwatch.db` — clip metadata

To migrate: stop the container, copy the project folder (or just the `data/`
folder if the image is already built on the target), start it again. No host
paths or platform-specific config to update.

## Configuration reference

`data/config.json`:

| Field | Default | Notes |
|---|---|---|
| `cameras[].id` | — | Stable identifier; used in file paths. Don't change after recordings exist. |
| `cameras[].url` | — | RTSP URL. TCP transport is forced for stability. |
| `detection.classes` | person,bicycle,car,… | Global default class allow-list |
| `detection.confidence` | 0.35 | Min YOLO confidence to count a detection |
| `detection.interval_frames` | 6 | Run YOLO on every Nth frame (lower = more CPU, finer-grained) |
| `detection.imgsz` | 480 | YOLO input resolution. 320 = faster, 640 = more accurate |
| `detection.cooldown_seconds` | 8 | Min gap between clips |
| `detection.pre_roll_seconds` | 3 | Frames kept before the trigger |
| `detection.post_roll_seconds` | 5 | Keep recording this long after the last detection |
| `cameras[].classes` | unset | Override the global allow-list for this camera. Edit via the gear icon. |
| `cameras[].ignore_zones` | `[]` | Polygons (normalized 0..1) where detections are dropped. Edit via the gear icon. |
| `recording.max_clip_seconds` | 120 | Hard cap so a single trigger doesn't run forever |
| `recording.retention_days` | 14 | Older clips are deleted hourly. Set 0 to keep forever. |
| `recording.fps` | 15 | Output FPS for the encoded clip |
| `stream.max_width` | 960 | Frames downscaled past this for stream + record |
| `stream.jpeg_quality` | 75 | MJPEG quality 1–100 |

`.env`:

| Var | Default | Notes |
|---|---|---|
| `OVERWATCH_PORT` | 8080 | Host port for the web UI |
| `TZ` | America/Los_Angeles | Affects clip timestamp folders |

## API

| Method | Path | Notes |
|---|---|---|
| GET  | `/api/health` | Liveness |
| GET  | `/api/cameras` | List cameras + status |
| GET  | `/api/cameras/{id}/stream` | MJPEG stream (use in `<img>`) |
| GET  | `/api/cameras/{id}/snapshot` | One JPEG |
| PUT  | `/api/cameras/{id}/classes` | Body `{"classes": [...]}` — per-cam class allow-list. Send `null` to fall back to global. |
| PUT  | `/api/cameras/{id}/zones` | Body `{"zones": [[[x,y],...], ...]}` — polygons in normalized coords |
| GET  | `/api/detector/classes` | List of all classes the model can detect |
| GET  | `/api/recordings?camera_id=&limit=` | Recent recordings |
| GET  | `/api/recordings/{id}/file` | The MP4 |
| GET  | `/api/recordings/{id}/thumbnail` | JPEG thumbnail |
| DELETE | `/api/recordings/{id}` | Delete row + files |
| DELETE | `/api/recordings` (body `{"ids":[1,2,...]}`) | Bulk multi-delete |

## Troubleshooting

**"SIGNAL LOST" on a tile.** The container can't reach the camera. From the host,
test: `ffprobe -rtsp_transport tcp 'rtsp://user:pass@CAMERA_IP:554/h264Stream'`.
If that fails too, it's a network/credential problem, not Overwatch.

**No clips ever record.** Check `docker logs overwatch` for ffmpeg errors. Common
causes: ffmpeg missing (shouldn't happen — it's in the image), disk full on `./data`,
or sensitivity set so low nothing triggers. Lower `detection.sensitivity` to 0.005
and walk in front of a camera.

**Stream is choppy on Windows.** WSL2 networking can stutter. Bump `stream.max_width`
down to 640 and `stream.jpeg_quality` to 60.

**Want more cameras.** Just add entries to `cameras[]` in `data/config.json` and
restart: `docker compose restart`. The grid handles up to 6 tiles cleanly.

## Dev loop (Linux)

```bash
docker compose up --build      # foreground, watch logs
# Edit files; rebuild with --build, or for frontend tweaks just refresh
```

The frontend is plain HTML/CSS/JS bundled into the image — no Node build needed.
Backend changes need a rebuild (uvicorn could be run with --reload via a bind mount
if you want; not the default to keep prod and dev identical).
