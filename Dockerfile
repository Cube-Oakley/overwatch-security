FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    OPENCV_FFMPEG_CAPTURE_OPTIONS="rtsp_transport;tcp|stimeout;5000000"

# System deps: ffmpeg for recording, libs OpenCV headless needs at runtime.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        tini \
        ca-certificates \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt /app/requirements.txt

# Install CPU-only torch first so ultralytics doesn't pull the CUDA build.
RUN pip install --index-url https://download.pytorch.org/whl/cpu \
        torch==2.5.1 torchvision==0.20.1 \
    && pip install -r /app/requirements.txt

# Pre-download YOLOv8n weights into the image so first run is offline-capable.
RUN mkdir -p /app/models \
    && python -c "from ultralytics import YOLO; YOLO('/app/models/yolov8n.pt')"

ENV OVERWATCH_MODEL=/app/models/yolov8n.pt

COPY backend /app/backend
COPY frontend /app/frontend

RUN mkdir -p /data/recordings

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://localhost:8080/api/health || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8080"]
