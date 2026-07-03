from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id TEXT NOT NULL,
    camera_name TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL,
    duration_seconds REAL,
    file_path TEXT NOT NULL,
    size_bytes INTEGER,
    trigger TEXT NOT NULL DEFAULT 'motion',
    thumbnail_path TEXT
);
CREATE INDEX IF NOT EXISTS idx_recordings_started ON recordings(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_recordings_camera ON recordings(camera_id, started_at DESC);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)

    def insert_recording(
        self,
        camera_id: str,
        camera_name: str,
        started_at: float,
        file_path: str,
        trigger: str,
        thumbnail_path: str | None,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO recordings (camera_id, camera_name, started_at, file_path, trigger, thumbnail_path) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (camera_id, camera_name, started_at, file_path, trigger, thumbnail_path),
            )
            return int(cur.lastrowid)

    def finalize_recording(self, rec_id: int, ended_at: float, size_bytes: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE recordings SET ended_at=?, duration_seconds=?, size_bytes=? WHERE id=?",
                (ended_at, ended_at - self._started_at(rec_id), size_bytes, rec_id),
            )

    def _started_at(self, rec_id: int) -> float:
        row = self._conn.execute("SELECT started_at FROM recordings WHERE id=?", (rec_id,)).fetchone()
        return float(row["started_at"]) if row else 0.0

    def list_recordings(
        self,
        camera_id: str | None = None,
        trigger: str | None = None,
        after: float | None = None,
        before: float | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if camera_id:
            clauses.append("camera_id = ?")
            params.append(camera_id)
        if trigger:
            clauses.append("trigger = ?")
            params.append(trigger)
        if after is not None:
            clauses.append("started_at >= ?")
            params.append(float(after))
        if before is not None:
            clauses.append("started_at <= ?")
            params.append(float(before))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM recordings{where} ORDER BY started_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def list_triggers(self) -> list[str]:
        """Distinct trigger classes that exist in the recordings table."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT trigger FROM recordings ORDER BY trigger"
            ).fetchall()
            return [r["trigger"] for r in rows]

    def get_recording(self, rec_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM recordings WHERE id=?", (rec_id,)).fetchone()
            return dict(row) if row else None

    def delete_recording(self, rec_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM recordings WHERE id=?", (rec_id,)).fetchone()
            if not row:
                return None
            self._conn.execute("DELETE FROM recordings WHERE id=?", (rec_id,))
            return dict(row)

    def list_older_than(self, cutoff_ts: float) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recordings WHERE started_at < ?", (cutoff_ts,)
            ).fetchall()
            return [dict(r) for r in rows]
