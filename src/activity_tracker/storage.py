"""Local SQLite persistence (PostgreSQL-compatible schema) and CSV export."""

from __future__ import annotations

import csv
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from activity_tracker.models import ActivitySlice, ensure_utc

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS activity_slices (
    person_id    TEXT NOT NULL,
    device_id    TEXT NOT NULL,
    slice_start  TEXT NOT NULL,
    category     TEXT NOT NULL,
    app_label    TEXT NOT NULL,
    active_sec   INTEGER NOT NULL CHECK (active_sec BETWEEN 1 AND 300),
    synced_at    TEXT NULL,
    PRIMARY KEY (person_id, device_id, slice_start, category, app_label)
);

CREATE INDEX IF NOT EXISTS idx_slices_person_time
    ON activity_slices (person_id, slice_start DESC);
"""

_UPSERT_SQL = """
INSERT INTO activity_slices (
    person_id,
    device_id,
    slice_start,
    category,
    app_label,
    active_sec,
    synced_at
) VALUES (?, ?, ?, ?, ?, ?, NULL)
ON CONFLICT(person_id, device_id, slice_start, category, app_label) DO UPDATE SET
    active_sec = excluded.active_sec,
    synced_at = NULL;
"""


def _parse_iso_utc(raw: str) -> datetime:
    normalized = raw.replace("Z", "+00:00")
    return ensure_utc(datetime.fromisoformat(normalized))


def _format_iso_utc(dt: datetime) -> str:
    return ensure_utc(dt).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ActivityStorage:
    """SQLite storage wrapper for idempotent 5-minute activity slices."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def __enter__(self) -> ActivityStorage:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    @staticmethod
    def _slice_rows(
        slices: Sequence[ActivitySlice],
    ) -> list[tuple[str, str, str, str, str, int]]:
        return [
            (
                s.person_id,
                s.device_id,
                s.slice_start_iso(),
                s.category,
                s.app_label,
                s.active_sec,
            )
            for s in slices
        ]

    def upsert_slices(self, slices: Sequence[ActivitySlice]) -> int:
        """Idempotently insert or update activity slices by composite primary key."""
        if not slices:
            return 0
        rows = self._slice_rows(slices)
        with self._conn:
            self._conn.executemany(_UPSERT_SQL, rows)
        return len(rows)

    def replace_window_slices(
        self,
        person_id: str,
        device_id: str,
        window_start: datetime,
        window_end: datetime,
        slices: Sequence[ActivitySlice],
    ) -> tuple[int, int]:
        """Atomically replace all slices for (person_id, device_id) in [window_start, window_end]."""
        rows = self._slice_rows(slices)
        with self._conn:
            cur = self._conn.execute(
                """
                DELETE FROM activity_slices
                WHERE person_id = ?
                  AND device_id = ?
                  AND slice_start >= ?
                  AND slice_start <= ?
                """,
                (
                    person_id,
                    device_id,
                    _format_iso_utc(window_start),
                    _format_iso_utc(window_end),
                ),
            )
            deleted = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0
            if rows:
                self._conn.executemany(_UPSERT_SQL, rows)
        return deleted, len(rows)

    def query_slices(
        self,
        person_id: str | None = None,
        device_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[ActivitySlice]:
        """Query stored slices filtered by identity and UTC time window."""
        clauses: list[str] = []
        params: list[object] = []

        if person_id is not None:
            clauses.append("person_id = ?")
            params.append(person_id)
        if device_id is not None:
            clauses.append("device_id = ?")
            params.append(device_id)
        if since is not None:
            clauses.append("slice_start >= ?")
            params.append(_format_iso_utc(since))
        if until is not None:
            clauses.append("slice_start <= ?")
            params.append(_format_iso_utc(until))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT person_id, device_id, slice_start, category, app_label, active_sec, synced_at "
            f"FROM activity_slices {where_sql} "
            "ORDER BY slice_start ASC, category ASC, app_label ASC"
        )
        cursor = self._conn.execute(sql, params)
        results: list[ActivitySlice] = []
        for row in cursor.fetchall():
            synced_raw = row["synced_at"]
            results.append(
                ActivitySlice(
                    person_id=row["person_id"],
                    device_id=row["device_id"],
                    slice_start=_parse_iso_utc(row["slice_start"]),
                    category=row["category"],
                    app_label=row["app_label"],
                    active_sec=int(row["active_sec"]),
                    synced_at=_parse_iso_utc(synced_raw) if synced_raw else None,
                )
            )
        return results

    def query_unsynced_slices(
        self,
        person_id: str,
        device_id: str,
        *,
        before: datetime | None = None,
    ) -> list[ActivitySlice]:
        """Return local slices not yet acknowledged by the server (synced_at IS NULL)."""
        clauses = ["person_id = ?", "device_id = ?", "synced_at IS NULL"]
        params: list[object] = [person_id, device_id]
        if before is not None:
            clauses.append("slice_start < ?")
            params.append(_format_iso_utc(before))
        sql = (
            "SELECT person_id, device_id, slice_start, category, app_label, active_sec, synced_at "
            f"FROM activity_slices WHERE {' AND '.join(clauses)} "
            "ORDER BY slice_start ASC, category ASC, app_label ASC"
        )
        cursor = self._conn.execute(sql, params)
        return [
            ActivitySlice(
                person_id=row["person_id"],
                device_id=row["device_id"],
                slice_start=_parse_iso_utc(row["slice_start"]),
                category=row["category"],
                app_label=row["app_label"],
                active_sec=int(row["active_sec"]),
                synced_at=None,
            )
            for row in cursor.fetchall()
        ]

    def mark_window_synced(
        self,
        person_id: str,
        device_id: str,
        window_start: datetime,
        window_end: datetime,
        synced_at: datetime,
    ) -> int:
        """Mark all slices for (person_id, device_id) in [window_start, window_end) as synced."""
        with self._conn:
            cur = self._conn.execute(
                """
                UPDATE activity_slices
                SET synced_at = ?
                WHERE person_id = ?
                  AND device_id = ?
                  AND slice_start >= ?
                  AND slice_start < ?
                """,
                (
                    _format_iso_utc(synced_at),
                    person_id,
                    device_id,
                    _format_iso_utc(window_start),
                    _format_iso_utc(window_end),
                ),
            )
        return max(0, cur.rowcount or 0)

    def mark_slices_synced(
        self,
        slices: Sequence[ActivitySlice],
        synced_at: datetime,
    ) -> int:
        """Mark the exact provided slices as synced using their composite primary key."""
        if not slices:
            return 0
        ts = _format_iso_utc(synced_at)
        rows = [
            (ts, s.person_id, s.device_id, s.slice_start_iso(), s.category, s.app_label)
            for s in slices
        ]
        with self._conn:
            self._conn.executemany(
                """
                UPDATE activity_slices
                SET synced_at = ?
                WHERE person_id = ?
                  AND device_id = ?
                  AND slice_start = ?
                  AND category = ?
                  AND app_label = ?
                """,
                rows,
            )
        return len(rows)

    @staticmethod
    def export_csv(output_path: Path, slices: Sequence[ActivitySlice]) -> int:
        """Export privacy-reduced slices as a UTF-8 CSV file."""
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                [
                    "person_id",
                    "device_id",
                    "slice_start",
                    "category",
                    "app_label",
                    "active_sec",
                ]
            )
            for s in slices:
                writer.writerow(
                    [
                        s.person_id,
                        s.device_id,
                        s.slice_start_iso(),
                        s.category,
                        s.app_label,
                        s.active_sec,
                    ]
                )
        return len(slices)
