"""Sweep-line timeline merger across window, AFK, and web watcher buckets."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from activity_tracker.models import MergedInterval, RawEvent, ensure_utc
from activity_tracker.reducer import PrivacyReducer, sanitize_app_name

_PRIVATE_BROWSING_TITLE_MARKERS = (
    "privater modus",
    "private browsing",
    "inprivate",
    "incognito",
)


def _is_private_browsing_title(window_title: str | None) -> bool:
    """Check in RAM whether a browser window title indicates Private Browsing."""
    if not window_title:
        return False
    lowered = window_title.lower()
    return any(marker in lowered for marker in _PRIVATE_BROWSING_TITLE_MARKERS)


def clamp_bucket_events(
    events: Sequence[RawEvent],
    range_start: datetime | None = None,
    range_end: datetime | None = None,
) -> list[RawEvent]:
    """Clamp events to [range_start, range_end] and resolve within-bucket overlaps.

    Guarantees strictly non-overlapping, chronologically sorted events with
    positive duration so no interval is ever double-counted.
    """
    r_start = ensure_utc(range_start) if range_start is not None else None
    r_end = ensure_utc(range_end) if range_end is not None else None

    clamped: list[RawEvent] = []
    for ev in events:
        if ev.duration <= 0.0:
            continue
        start = ev.start
        end = ev.end
        if r_start is not None and start < r_start:
            start = r_start
        if r_end is not None and end > r_end:
            end = r_end
        dur = (end - start).total_seconds()
        if dur <= 0.0:
            continue
        clamped.append(
            RawEvent(
                id=ev.id,
                timestamp=start,
                duration=dur,
                data=ev.data,
            )
        )

    clamped.sort(key=lambda item: (item.start, item.end))

    disjoint: list[RawEvent] = []
    for curr in clamped:
        if disjoint and disjoint[-1].end > curr.start:
            prev = disjoint[-1]
            new_dur = (curr.start - prev.start).total_seconds()
            if new_dur > 0.0:
                disjoint[-1] = RawEvent(
                    id=prev.id,
                    timestamp=prev.timestamp,
                    duration=new_dur,
                    data=prev.data,
                )
            else:
                disjoint.pop()
        disjoint.append(curr)

    return disjoint


class _EventCursor:
    """Amortized O(1) pointer into a sorted, disjoint event stream."""

    def __init__(self, events: list[RawEvent]) -> None:
        self._events = events
        self._idx = 0
        self._count = len(events)

    def active_at(self, t0: datetime) -> RawEvent | None:
        while self._idx < self._count and self._events[self._idx].end <= t0:
            self._idx += 1
        if self._idx < self._count:
            ev = self._events[self._idx]
            if ev.start <= t0 < ev.end:
                return ev
        return None


def _select_web_event(
    window_app: str,
    active_web: list[tuple[str, RawEvent]],
    reducer: PrivacyReducer,
) -> RawEvent | None:
    """Pick the matching browser tab event for the active browser window."""
    if not active_web:
        return None

    win_browser = reducer.detect_browser_token(window_app)
    candidates: list[tuple[int, datetime, RawEvent]] = []
    for bucket_id, web_ev in active_web:
        bucket_browser = reducer.detect_browser_token(bucket_id)
        if bucket_browser is not None and win_browser is not None and bucket_browser != win_browser:
            continue
        exact_match = 1 if (bucket_browser is not None and bucket_browser == win_browser) else 0
        candidates.append((exact_match, web_ev.start, web_ev))

    if not candidates:
        return None

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2]


def merge_events(
    window_events: Sequence[RawEvent],
    afk_events: Sequence[RawEvent],
    web_events: Sequence[RawEvent] | Mapping[str, Sequence[RawEvent]],
    reducer: PrivacyReducer,
    range_start: datetime | None = None,
    range_end: datetime | None = None,
    unmatched_seconds: dict[str, float] | None = None,
) -> list[MergedInterval]:
    """Merge window, AFK, and web watcher streams into active, privacy-safe intervals."""
    clean_window = clamp_bucket_events(window_events, range_start, range_end)
    if not clean_window:
        return []

    clean_afk = clamp_bucket_events(afk_events, range_start, range_end)

    if isinstance(web_events, Mapping):
        clean_web_streams = {
            bucket_id: clamp_bucket_events(evs, range_start, range_end)
            for bucket_id, evs in web_events.items()
        }
    else:
        clean_web_streams = {
            "__default__": clamp_bucket_events(web_events, range_start, range_end)
        }

    boundaries: set[datetime] = set()
    for ev in clean_window:
        boundaries.add(ev.start)
        boundaries.add(ev.end)
    for ev in clean_afk:
        boundaries.add(ev.start)
        boundaries.add(ev.end)
    for evs in clean_web_streams.values():
        for ev in evs:
            boundaries.add(ev.start)
            boundaries.add(ev.end)

    sorted_points = sorted(boundaries)
    if len(sorted_points) < 2:
        return []

    win_cursor = _EventCursor(clean_window)
    afk_cursor = _EventCursor(clean_afk)
    web_cursors = {
        bucket_id: _EventCursor(evs)
        for bucket_id, evs in clean_web_streams.items()
        if evs
    }

    intervals: list[MergedInterval] = []

    for idx in range(len(sorted_points) - 1):
        t0 = sorted_points[idx]
        t1 = sorted_points[idx + 1]
        if t1 <= t0:
            continue

        win_ev = win_cursor.active_at(t0)
        if win_ev is None:
            continue

        raw_app = win_ev.data.get("app")
        window_app = str(raw_app).strip() if raw_app is not None else ""
        if not window_app:
            continue

        raw_title = win_ev.data.get("title")
        window_title = str(raw_title) if raw_title is not None else None

        afk_ev = afk_cursor.active_at(t0)
        # Fail closed: if no AFK event covers this interval, treat as AFK.
        afk_status = (
            str(afk_ev.data.get("status", "afk")).strip().lower()
            if afk_ev is not None
            else "afk"
        )

        url: str | None = None
        audible = False
        if reducer.is_browser(window_app) and not _is_private_browsing_title(window_title):
            active_web: list[tuple[str, RawEvent]] = []
            for bucket_id, cursor in web_cursors.items():
                w_ev = cursor.active_at(t0)
                if w_ev is not None:
                    active_web.append((bucket_id, w_ev))
            selected_web = _select_web_event(window_app, active_web, reducer)
            if selected_web is not None and selected_web.data.get("incognito") is not True:
                raw_url = selected_web.data.get("url")
                url = str(raw_url) if raw_url is not None else None
                audible = bool(selected_web.data.get("audible", False))

        cls = reducer.classify(
            window_app=window_app,
            window_title=window_title,
            url=url,
            audible=audible,
        )
        if cls.ignored:
            continue

        is_active = (
            (afk_status == "not-afk")
            or (cls.is_browser and audible)
            or cls.ignore_afk
        )
        if not is_active:
            continue

        if unmatched_seconds is not None and cls.matched_rule is None:
            clean_name = sanitize_app_name(window_app) or "unknown"
            unmatched_seconds[clean_name] = (
                unmatched_seconds.get(clean_name, 0.0) + (t1 - t0).total_seconds()
            )

        if (
            intervals
            and intervals[-1].end == t0
            and intervals[-1].category == cls.category
            and intervals[-1].app_label == cls.app_label
        ):
            intervals[-1] = MergedInterval(
                start=intervals[-1].start,
                end=t1,
                category=cls.category,
                app_label=cls.app_label,
            )
        else:
            intervals.append(
                MergedInterval(
                    start=t0,
                    end=t1,
                    category=cls.category,
                    app_label=cls.app_label,
                )
            )

    return intervals
