"""Server persistence backends (PostgreSQL for production, SQLite for tests)."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from activity_tracker.models import ensure_utc
from activity_tracker.server.schemas import SliceItem


@dataclass(frozen=True)
class StoredSliceRow:
    """Read-only reduced slice row returned from server storage analytics queries."""

    person_id: str
    device_id: str
    slice_start: datetime
    category: str
    app_label: str
    active_sec: int
    synced_at: datetime


@dataclass(frozen=True)
class DeviceStatsRow:
    """Aggregated all-time storage stats for a single (person_id, device_id) pair."""

    person_id: str
    device_id: str
    first_slice: datetime
    last_slice: datetime
    last_synced_at: datetime
    total_slices: int
    total_active_sec: int


def _parse_db_dt(value: object) -> datetime:
    if isinstance(value, datetime):
        return ensure_utc(value)
    raw = str(value).strip().replace("Z", "+00:00")
    return ensure_utc(datetime.fromisoformat(raw))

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

    def query_slices(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        person_id: str | None = None,
        device_id: str | None = None,
        category: str | None = None,
    ) -> list[StoredSliceRow]: ...

    def query_device_stats(self) -> list[DeviceStatsRow]: ...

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

    def query_slices(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        person_id: str | None = None,
        device_id: str | None = None,
        category: str | None = None,
    ) -> list[StoredSliceRow]:
        clauses: list[str] = []
        params: list[object] = []
        if since is not None:
            clauses.append("slice_start >= %s")
            params.append(ensure_utc(since))
        if until is not None:
            clauses.append("slice_start < %s")
            params.append(ensure_utc(until))
        if person_id:
            clauses.append("person_id = %s")
            params.append(person_id)
        if device_id:
            clauses.append("device_id = %s")
            params.append(device_id)
        if category:
            clauses.append("category = %s")
            params.append(category)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT person_id, device_id, slice_start, category, app_label, active_sec, synced_at
            FROM activity_slices
            {where_sql}
            ORDER BY slice_start ASC, person_id ASC, device_id ASC, category ASC, app_label ASC
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
        return [
            StoredSliceRow(
                person_id=str(r[0]),
                device_id=str(r[1]),
                slice_start=_parse_db_dt(r[2]),
                category=str(r[3]),
                app_label=str(r[4]),
                active_sec=int(r[5]),
                synced_at=_parse_db_dt(r[6]),
            )
            for r in rows
        ]

    def query_device_stats(self) -> list[DeviceStatsRow]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        person_id,
                        device_id,
                        MIN(slice_start),
                        MAX(slice_start),
                        MAX(synced_at),
                        COUNT(*),
                        COALESCE(SUM(active_sec), 0)
                    FROM activity_slices
                    GROUP BY person_id, device_id
                    ORDER BY person_id ASC, device_id ASC
                    """
                )
                rows = cur.fetchall()
        return [
            DeviceStatsRow(
                person_id=str(r[0]),
                device_id=str(r[1]),
                first_slice=_parse_db_dt(r[2]),
                last_slice=_parse_db_dt(r[3]),
                last_synced_at=_parse_db_dt(r[4]),
                total_slices=int(r[5]),
                total_active_sec=int(r[6]),
            )
            for r in rows
        ]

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

    def query_slices(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        person_id: str | None = None,
        device_id: str | None = None,
        category: str | None = None,
    ) -> list[StoredSliceRow]:
        clauses: list[str] = []
        params: list[object] = []
        if since is not None:
            clauses.append("slice_start >= ?")
            params.append(_iso_utc(since))
        if until is not None:
            clauses.append("slice_start < ?")
            params.append(_iso_utc(until))
        if person_id:
            clauses.append("person_id = ?")
            params.append(person_id)
        if device_id:
            clauses.append("device_id = ?")
            params.append(device_id)
        if category:
            clauses.append("category = ?")
            params.append(category)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"""
            SELECT person_id, device_id, slice_start, category, app_label, active_sec, synced_at
            FROM activity_slices
            {where_sql}
            ORDER BY slice_start ASC, person_id ASC, device_id ASC, category ASC, app_label ASC
            """,
            tuple(params),
        ).fetchall()
        return [
            StoredSliceRow(
                person_id=str(r["person_id"]),
                device_id=str(r["device_id"]),
                slice_start=_parse_db_dt(r["slice_start"]),
                category=str(r["category"]),
                app_label=str(r["app_label"]),
                active_sec=int(r["active_sec"]),
                synced_at=_parse_db_dt(r["synced_at"]),
            )
            for r in rows
        ]

    def query_device_stats(self) -> list[DeviceStatsRow]:
        rows = self._conn.execute(
            """
            SELECT
                person_id,
                device_id,
                MIN(slice_start) AS first_slice,
                MAX(slice_start) AS last_slice,
                MAX(synced_at) AS last_synced_at,
                COUNT(*) AS total_slices,
                COALESCE(SUM(active_sec), 0) AS total_active_sec
            FROM activity_slices
            GROUP BY person_id, device_id
            ORDER BY person_id ASC, device_id ASC
            """
        ).fetchall()
        return [
            DeviceStatsRow(
                person_id=str(r["person_id"]),
                device_id=str(r["device_id"]),
                first_slice=_parse_db_dt(r["first_slice"]),
                last_slice=_parse_db_dt(r["last_slice"]),
                last_synced_at=_parse_db_dt(r["last_synced_at"]),
                total_slices=int(r["total_slices"]),
                total_active_sec=int(r["total_active_sec"]),
            )
            for r in rows
        ]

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
