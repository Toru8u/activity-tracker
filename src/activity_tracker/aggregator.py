"""Aggregate merged intervals into fixed UTC 5-minute slices."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta

from activity_tracker.models import ActivitySlice, MergedInterval, ensure_utc


def floor_to_slice(dt: datetime, slice_minutes: int = 5) -> datetime:
    """Floor a timestamp to the start of its UTC slice window."""
    utc_dt = ensure_utc(dt)
    floored_minute = (utc_dt.minute // slice_minutes) * slice_minutes
    return utc_dt.replace(minute=floored_minute, second=0, microsecond=0)


def aggregate_slices(
    intervals: Sequence[MergedInterval],
    person_id: str,
    device_id: str,
    slice_minutes: int = 5,
) -> list[ActivitySlice]:
    """Split intervals at slice boundaries and round seconds with cap invariant."""
    if 60 % slice_minutes != 0 or slice_minutes < 1 or slice_minutes > 60:
        raise ValueError("slice_minutes must be between 1 and 60 and evenly divide 60.")

    max_slice_sec = slice_minutes * 60
    slice_delta = timedelta(minutes=slice_minutes)

    # Accumulate raw floating-point seconds per slice_start -> (category, app_label).
    per_slice: dict[datetime, dict[tuple[str, str], float]] = defaultdict(
        lambda: defaultdict(float)
    )

    for interval in intervals:
        if interval.end <= interval.start:
            continue
        cursor = ensure_utc(interval.start)
        end = ensure_utc(interval.end)
        key = (interval.category, interval.app_label)

        while cursor < end:
            s_start = floor_to_slice(cursor, slice_minutes=slice_minutes)
            s_end = s_start + slice_delta
            chunk_end = min(end, s_end)
            sec = (chunk_end - cursor).total_seconds()
            if sec > 0.0:
                per_slice[s_start][key] += sec
            cursor = chunk_end

    slices: list[ActivitySlice] = []

    for s_start in sorted(per_slice):
        bucket = per_slice[s_start]
        rounded: dict[tuple[str, str], int] = {}
        for key, raw_sec in bucket.items():
            val = int(round(raw_sec))
            if val >= 1:
                rounded[key] = min(val, max_slice_sec)

        total = sum(rounded.values())
        while total > max_slice_sec and rounded:
            # Trim 1 second from the entry with the largest positive rounding error.
            victim = max(
                rounded,
                key=lambda k: (rounded[k] - bucket[k], rounded[k], k),
            )
            rounded[victim] -= 1
            if rounded[victim] <= 0:
                del rounded[victim]
            total -= 1

        for (category, app_label) in sorted(rounded):
            sec_val = rounded[(category, app_label)]
            if sec_val >= 1:
                slices.append(
                    ActivitySlice(
                        person_id=person_id,
                        device_id=device_id,
                        slice_start=s_start,
                        category=category,
                        app_label=app_label,
                        active_sec=sec_val,
                    )
                )

    return slices
