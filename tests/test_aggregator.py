"""Unit tests for 5-minute UTC slice splitting and rounding cap invariants."""

from __future__ import annotations

from datetime import datetime, timezone

from activity_tracker.aggregator import aggregate_slices
from activity_tracker.models import MergedInterval


def test_5_five_minute_slice_split() -> None:
    intervals = [
        MergedInterval(
            start=datetime(2026, 12, 17, 14, 3, 0, tzinfo=timezone.utc),
            end=datetime(2026, 12, 17, 14, 7, 30, tzinfo=timezone.utc),
            category="Entwicklung",
            app_label="Dev-Tools",
        )
    ]

    slices = aggregate_slices(
        intervals=intervals,
        person_id="person_1",
        device_id="macbook_p1",
        slice_minutes=5,
    )

    assert len(slices) == 2
    assert slices[0].slice_start_iso() == "2026-12-17T14:00:00Z"
    assert slices[0].active_sec == 120
    assert slices[1].slice_start_iso() == "2026-12-17T14:05:00Z"
    assert slices[1].active_sec == 150


def test_rounding_never_exceeds_300_seconds_per_slice() -> None:
    base = datetime(2026, 12, 17, 14, 0, 0, tzinfo=timezone.utc)
    # Three intervals totaling exactly 300.0s where naive rounding (.5 up) could exceed 300s
    intervals = [
        MergedInterval(
            start=base,
            end=datetime(2026, 12, 17, 14, 1, 40, 500000, tzinfo=timezone.utc),
            category="Entwicklung",
            app_label="Dev-Tools",
        ),  # 100.5s
        MergedInterval(
            start=datetime(2026, 12, 17, 14, 1, 40, 500000, tzinfo=timezone.utc),
            end=datetime(2026, 12, 17, 14, 3, 21, 0, tzinfo=timezone.utc),
            category="Browsing",
            app_label="Browser",
        ),  # 100.5s
        MergedInterval(
            start=datetime(2026, 12, 17, 14, 3, 21, 0, tzinfo=timezone.utc),
            end=datetime(2026, 12, 17, 14, 5, 0, 0, tzinfo=timezone.utc),
            category="Kommunikation",
            app_label="Messaging/Mail",
        ),  # 99.0s
    ]

    slices = aggregate_slices(intervals, person_id="p1", device_id="d1", slice_minutes=5)
    assert len(slices) == 3
    assert sum(s.active_sec for s in slices) <= 300
