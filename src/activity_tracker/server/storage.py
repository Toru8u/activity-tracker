"""Server persistence backends (PostgreSQL for production, SQLite for tests)."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from activity_tracker.models import ensure_utc
from activity_tracker.server.schemas import SliceItem

_PG_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS activity_slices (
    person_id    TEXT NOT NULL,
    device_id    TEXT NOT NULL,
    slice_start  TIMESTAMPTZ NOT NULL,
    category     TEXT NOT NULL,
    app_label    TEXT NOT NULL,
    active_sec   INTEGER NOT NULL CHECK (active_sec BETWEEN 1 AND 300),
    synced_at    TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (person_id, device_id, slice_start, category, app_label)
);

CREATE INDEX IF NOT EXISTS idx_activity_slices_person_time
    ON activity_slices (person_id, slice_start DESC);

CREATE INDEX IF NOT EXISTS idx_activity_slices_device_time
    ON activity_slices (person_id, device_id, slice_start DESC);
"""

_SQLITE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS activity_slices (
    person_id    TEXT NOT NULL,
    device_id    TEXT NOT NULL,
    slice_start  TEXT NOT NULL,
    category     TEXT NOT NULL,
    app_label    TEXT NOT NULL,
    active_sec   INTEGER NOT NULL CHECK (active_sec BETWEEN 1 AND 300),
    synced_at    TEXT NOT NULL,
    PRIMARY KEY (person_id, device_id, slice_start, category, app_label)
);

CREATE INDEX IF NOT EXISTS idx_activity_slices_person_time
    ON activity_slices (person_id, slice_start DESC);

CREATE INDEX IF NOT EXISTS idx_activity_slices_device_time
    ON activity_slices (person_id, device_id, slice_start DESC);
"""


def _iso_utc(dt: datetime) -> str:
    return ensure_utc(dt).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ServerStorage(Protocol):
    """Storage interface shared by PostgreSQL and SQLite server backends."""

    def ensure_schema(self) -> None: ...

    def ingest_batch(
        self,
        *,
        person_id: str,
        device_id: str,
        slices: Sequence[SliceItem],
        replace_window: bool,
        window_start: datetime | None,
        window_end: datetime | None,
    ) -> tuple[int, int, datetime]: ...

    def close(self) -> None: ...


class PostgresServerStorage:
    """PostgreSQL storage backend using psycopg v3 (lazy import)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self):
        import psycopg

        return psycopg.connect(self._dsn)

    def ensure_schema(self) -> None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(_PG_SCHEMA_SQL)
            conn.commit()

    def ingest_batch(
        self,
        *,
        person_id: str,
        device_id: str,
        slices: Sequence[SliceItem],
        replace_window: bool,
        window_start: datetime | None,
        window_end: datetime | None,
    ) -> tuple[int, int, datetime]:
        now_utc = datetime.now(timezone.utc)
        deleted = 0
        with self._connect() as conn:
            with conn.cursor() as cur:
                if replace_window and window_start is not None and window_end is not None:
                    cur.execute(
                        """
                        DELETE FROM activity_slices
                        WHERE person_id = %s
                          AND device_id = %s
                          AND slice_start >= %s
                          AND slice_start < %s
                        """,
                        (person_id, device_id, ensure_utc(window_start), ensure_utc(window_end)),
                    )
                    deleted = max(0, cur.rowcount or 0)
                if slices:
                    rows = [
                        (
                            person_id,
                            device_id,
                            ensure_utc(item.slice_start),
                            item.category,
                            item.app_label,
                            item.active_sec,
                            now_utc,
                        )
                        for item in slices
                    ]
                    cur.executemany(
                        """
                        INSERT INTO activity_slices (
                            person_id, device_id, slice_start, category, app_label, active_sec, synced_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (person_id, device_id, slice_start, category, app_label)
                        DO UPDATE SET
                            active_sec = EXCLUDED.active_sec,
                            synced_at = EXCLUDED.synced_at
                        """,
                        rows,
                    )
            conn.commit()
        return len(slices), deleted, now_utc

    def close(self) -> None:
        return None


class SqliteServerStorage:
    """SQLite storage backend matching PostgreSQL semantics for tests/small setups."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

    def ensure_schema(self) -> None:
        with self._conn:
            self._conn.executescript(_SQLITE_SCHEMA_SQL)

    def ingest_batch(
        self,
        *,
        person_id: str,
        device_id: str,
        slices: Sequence[SliceItem],
        replace_window: bool,
        window_start: datetime | None,
        window_end: datetime | None,
    ) -> tuple[int, int, datetime]:
        now_utc = datetime.now(timezone.utc)
        now_iso = _iso_utc(now_utc)
        deleted = 0
        with self._conn:
            if replace_window and window_start is not None and window_end is not None:
                cur = self._conn.execute(
                    """
                    DELETE FROM activity_slices
                    WHERE person_id = ?
                      AND device_id = ?
                      AND slice_start >= ?
                      AND slice_start < ?
                    """,
                    (person_id, device_id, _iso_utc(window_start), _iso_utc(window_end)),
                )
                deleted = max(0, cur.rowcount or 0)
            if slices:
                rows = [
                    (
                        person_id,
                        device_id,
                        _iso_utc(item.slice_start),
                        item.category,
                        item.app_label,
                        item.active_sec,
                        now_iso,
                    )
                    for item in slices
                ]
                self._conn.executemany(
                    """
                    INSERT INTO activity_slices (
                        person_id, device_id, slice_start, category, app_label, active_sec, synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (person_id, device_id, slice_start, category, app_label)
                    DO UPDATE SET
                        active_sec = excluded.active_sec,
                        synced_at = excluded.synced_at
                    """,
                    rows,
                )
        return len(slices), deleted, now_utc

    def query_all(self) -> list[dict[str, object]]:
        rows = self._conn.execute(
            """
            SELECT person_id, device_id, slice_start, category, app_label, active_sec, synced_at
            FROM activity_slices
            ORDER BY slice_start ASC, person_id ASC, device_id ASC, category ASC, app_label ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        self._conn.close()
