#!/usr/bin/env python3
"""Standalone, zero-dependency ActivityWatch tuning collector (Python 3 stdlib only).

Fetches window, AFK, and web watcher events from a local ActivityWatch server,
immediately drops all private URL paths, query parameters, and window titles in RAM,
and outputs an anonymized JSON summary for rule tuning.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_INTERNAL_SCHEMES = frozenset(
    {
        "about",
        "chrome",
        "chrome-extension",
        "edge",
        "brave",
        "moz-extension",
        "file",
        "data",
        "javascript",
        "view-source",
    }
)
_DEFAULT_BROWSERS = frozenset(
    {"firefox", "brave", "chrome", "chromium", "safari", "msedge", "arc"}
)
_EXECUTABLE_SUFFIX_RE = re.compile(r"\.(exe|app|bin|appimage)$", re.IGNORECASE)
_INVISIBLE_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\u00ad\u200b-\u200d\ufeff]+")
_WHITESPACE_RE = re.compile(r"\s+")
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class ClampedEvent:
    """In-memory clamped event holding only normalized timestamps and raw data ref."""

    start: datetime
    end: datetime
    data: dict[str, Any]


def parse_utc(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp string into timezone-aware UTC."""
    normalized = raw.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format a UTC datetime as ISO-8601 with trailing Z."""
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def extract_domain(url: str | None) -> str | None:
    """Extract only the lowercase hostname (without leading 'www.') from a URL."""
    if not url:
        return None
    raw = str(url).strip()
    if not raw:
        return None

    parsed = urllib.parse.urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme in _INTERNAL_SCHEMES:
        return None

    if not scheme and "://" not in raw:
        if raw.startswith("/") or raw.startswith("\\"):
            return None
        parsed = urllib.parse.urlparse(f"https://{raw}")
    elif not parsed.hostname:
        return None

    hostname = parsed.hostname
    if not hostname:
        return None
    hostname = hostname.strip(".").lower()
    if hostname.startswith("www."):
        hostname = hostname[4:]
    return hostname or None


def sanitize_app_name(app_name: str | None) -> str:
    """Reduce a raw app identifier/path to a clean, bounded binary/app name."""
    if not app_name:
        return ""
    cleaned = _INVISIBLE_CHARS_RE.sub("", str(app_name)).strip()
    if not cleaned:
        return ""
    cleaned = re.split(r"[/\\]", cleaned)[-1]
    cleaned = _EXECUTABLE_SUFFIX_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned[:64]


def detect_browser_token(name: str | None) -> str | None:
    """Return matching browser token from an app name or bucket id, if any."""
    if not name:
        return None
    sanitized = sanitize_app_name(name).lower()
    tokens = [tok for tok in _TOKEN_SPLIT_RE.split(sanitized) if tok]
    for tok in tokens:
        if tok in _DEFAULT_BROWSERS:
            return tok
    for browser in sorted(_DEFAULT_BROWSERS, key=len, reverse=True):
        if len(browser) >= 4 and browser in sanitized:
            return browser
    return None


def clamp_events(
    raw_events: list[dict[str, Any]],
    range_start: datetime | None = None,
    range_end: datetime | None = None,
) -> list[ClampedEvent]:
    """Clamp raw AW events to [range_start, range_end] and remove overlaps."""
    clamped: list[ClampedEvent] = []
    for item in raw_events:
        ts_raw = item.get("timestamp")
        if not ts_raw:
            continue
        dur = float(item.get("duration") or 0.0)
        if dur <= 0.0:
            continue
        start = parse_utc(str(ts_raw))
        end = start + timedelta(seconds=dur)
        if range_start is not None and start < range_start:
            start = range_start
        if range_end is not None and end > range_end:
            end = range_end
        if end <= start:
            continue
        data = item.get("data")
        clamped.append(
            ClampedEvent(
                start=start,
                end=end,
                data=data if isinstance(data, dict) else {},
            )
        )

    clamped.sort(key=lambda ev: (ev.start, ev.end))

    disjoint: list[ClampedEvent] = []
    for curr in clamped:
        if disjoint and disjoint[-1].end > curr.start:
            prev = disjoint[-1]
            if curr.start > prev.start:
                disjoint[-1] = ClampedEvent(
                    start=prev.start,
                    end=curr.start,
                    data=prev.data,
                )
            else:
                disjoint.pop()
        disjoint.append(curr)

    return disjoint


class _EventCursor:
    """Amortized O(1) pointer into a sorted, disjoint event stream."""

    def __init__(self, events: list[ClampedEvent]) -> None:
        self._events = events
        self._idx = 0
        self._count = len(events)

    def active_at(self, t0: datetime) -> ClampedEvent | None:
        while self._idx < self._count and self._events[self._idx].end <= t0:
            self._idx += 1
        if self._idx < self._count:
            ev = self._events[self._idx]
            if ev.start <= t0 < ev.end:
                return ev
        return None


def _select_web_event(
    window_app: str,
    active_web: list[tuple[str, ClampedEvent]],
) -> ClampedEvent | None:
    if not active_web:
        return None
    win_browser = detect_browser_token(window_app)
    candidates: list[tuple[int, datetime, ClampedEvent]] = []
    for bucket_id, web_ev in active_web:
        bucket_browser = detect_browser_token(bucket_id)
        if bucket_browser is not None and win_browser is not None and bucket_browser != win_browser:
            continue
        exact = 1 if (bucket_browser is not None and bucket_browser == win_browser) else 0
        candidates.append((exact, web_ev.start, web_ev))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2]


def _sort_bucket_ids(buckets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    min_dt = datetime.min.replace(tzinfo=timezone.utc)

    def _key(meta: dict[str, Any]) -> tuple[datetime, str]:
        raw = meta.get("last_updated") or meta.get("created")
        dt = parse_utc(str(raw)) if raw else min_dt
        return (dt, str(meta.get("id", "")))

    return sorted(buckets, key=_key, reverse=True)


def build_tuning_report(
    buckets_payload: dict[str, Any],
    events_by_bucket: dict[str, list[dict[str, Any]]],
    lookback_hours: int,
    range_start: datetime | None = None,
    range_end: datetime | None = None,
    min_seconds: float = 1.0,
    environment: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Aggregate raw AW bucket/event payloads into a privacy-safe tuning JSON dict."""
    win_meta: list[dict[str, Any]] = []
    afk_meta: list[dict[str, Any]] = []
    web_meta: list[dict[str, Any]] = []

    for bid, raw_meta in buckets_payload.items():
        if not isinstance(raw_meta, dict):
            continue
        meta = dict(raw_meta)
        meta.setdefault("id", bid)
        btype = meta.get("type")
        if btype == "currentwindow":
            win_meta.append(meta)
        elif btype == "afkstatus":
            afk_meta.append(meta)
        elif btype == "web.tab.current":
            web_meta.append(meta)

    win_meta = _sort_bucket_ids(win_meta)
    afk_meta = _sort_bucket_ids(afk_meta)
    web_meta = _sort_bucket_ids(web_meta)

    selected_window_events: list[dict[str, Any]] = []
    for meta in win_meta:
        evs = events_by_bucket.get(meta["id"], [])
        if evs:
            selected_window_events = evs
            break

    selected_afk_events: list[dict[str, Any]] = []
    for meta in afk_meta:
        evs = events_by_bucket.get(meta["id"], [])
        if evs:
            selected_afk_events = evs
            break

    clean_win = clamp_events(selected_window_events, range_start, range_end)
    clean_afk = clamp_events(selected_afk_events, range_start, range_end)
    clean_web: dict[str, list[ClampedEvent]] = {
        meta["id"]: clamp_events(events_by_bucket.get(meta["id"], []), range_start, range_end)
        for meta in web_meta
    }

    # 1. Domain totals across all web buckets (overlap-clamped per bucket)
    web_domain_stats: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for evs in clean_web.values():
        for ev in evs:
            dom = extract_domain(ev.data.get("url")) or "<none>"
            aud = bool(ev.data.get("audible", False))
            dur = (ev.end - ev.start).total_seconds()
            web_domain_stats[dom][0 if aud else 1] += dur
            web_domain_stats[dom][2] += 1.0

    # 2. Sweep-line across window + AFK + web buckets
    boundaries: set[datetime] = set()
    for ev in clean_win:
        boundaries.add(ev.start)
        boundaries.add(ev.end)
    for ev in clean_afk:
        boundaries.add(ev.start)
        boundaries.add(ev.end)
    for evs in clean_web.values():
        for ev in evs:
            boundaries.add(ev.start)
            boundaries.add(ev.end)

    sorted_points = sorted(boundaries)
    win_cursor = _EventCursor(clean_win)
    afk_cursor = _EventCursor(clean_afk)
    web_cursors = {
        bid: _EventCursor(evs)
        for bid, evs in clean_web.items()
        if evs
    }

    app_stats: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])  # [not_afk, afk]
    fg_web_stats: dict[str, list[float]] = defaultdict(
        lambda: [0.0, 0.0, 0.0]
    )  # [not_afk, afk_audible, afk_silent]

    for idx in range(len(sorted_points) - 1):
        t0 = sorted_points[idx]
        t1 = sorted_points[idx + 1]
        if t1 <= t0:
            continue
        dur = (t1 - t0).total_seconds()

        win_ev = win_cursor.active_at(t0)
        if win_ev is None:
            continue
        app_clean = sanitize_app_name(win_ev.data.get("app"))
        if not app_clean:
            continue

        afk_ev = afk_cursor.active_at(t0)
        afk_status = (
            str(afk_ev.data.get("status", "afk")).strip().lower()
            if afk_ev is not None
            else "afk"
        )
        is_not_afk = afk_status == "not-afk"
        app_stats[app_clean][0 if is_not_afk else 1] += dur

        if detect_browser_token(app_clean) is not None:
            active_web: list[tuple[str, ClampedEvent]] = []
            for bid, cursor in web_cursors.items():
                w_ev = cursor.active_at(t0)
                if w_ev is not None:
                    active_web.append((bid, w_ev))
            selected_web = _select_web_event(app_clean, active_web)
            if selected_web is not None:
                dom = extract_domain(selected_web.data.get("url")) or "<none>"
                aud = bool(selected_web.data.get("audible", False))
                if is_not_afk:
                    fg_web_stats[dom][0] += dur
                elif aud:
                    fg_web_stats[dom][1] += dur
                else:
                    fg_web_stats[dom][2] += dur

    env = environment or {
        "system": platform.system(),
        "release": platform.release(),
        "desktop": os.environ.get("XDG_CURRENT_DESKTOP", ""),
        "session_type": os.environ.get("XDG_SESSION_TYPE", ""),
    }

    def _bucket_summary(metas: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "id": m["id"],
                "type": m.get("type", ""),
                "client": m.get("client", ""),
                "event_count": len(events_by_bucket.get(m["id"], [])),
                "last_updated": m.get("last_updated"),
            }
            for m in metas
        ]

    win_summaries = _bucket_summary(win_meta)
    afk_summaries = _bucket_summary(afk_meta)
    web_summaries = _bucket_summary(web_meta)

    warnings: list[str] = []
    if not win_summaries or sum(b["event_count"] for b in win_summaries) == 0:
        if env.get("session_type", "").lower() == "wayland":
            warnings.append(
                "No window events found under Wayland: ensure ActivityWatch >= v0.14.2 "
                "with awatcher and the KDE KWin script enabled."
            )
        else:
            warnings.append("No active 'currentwindow' bucket/events found.")
    if not afk_summaries or sum(b["event_count"] for b in afk_summaries) == 0:
        warnings.append("No active 'afkstatus' bucket/events found.")
    if not web_summaries:
        warnings.append("No 'web.tab.current' bucket found (is aw-watcher-web installed?).")

    apps_out = []
    for app_name, (not_afk_s, afk_s) in sorted(
        app_stats.items(),
        key=lambda item: (-(item[1][0] + item[1][1]), item[0]),
    ):
        total_s = not_afk_s + afk_s
        if total_s < min_seconds:
            continue
        apps_out.append(
            {
                "app": app_name,
                "not_afk_sec": round(not_afk_s, 1),
                "afk_sec": round(afk_s, 1),
                "total_sec": round(total_s, 1),
            }
        )

    web_domains_out = []
    for dom, (aud_s, non_aud_s, cnt) in sorted(
        web_domain_stats.items(),
        key=lambda item: (-(item[1][0] + item[1][1]), item[0]),
    ):
        total_s = aud_s + non_aud_s
        if total_s < min_seconds:
            continue
        web_domains_out.append(
            {
                "domain": dom,
                "audible_sec": round(aud_s, 1),
                "non_audible_sec": round(non_aud_s, 1),
                "total_sec": round(total_s, 1),
                "event_count": int(cnt),
            }
        )

    fg_web_out = []
    for dom, (not_afk_s, afk_aud_s, afk_silent_s) in sorted(
        fg_web_stats.items(),
        key=lambda item: (-(item[1][0] + item[1][1]), item[0]),
    ):
        active_s = not_afk_s + afk_aud_s
        if active_s + afk_silent_s < min_seconds:
            continue
        fg_web_out.append(
            {
                "domain": dom,
                "not_afk_sec": round(not_afk_s, 1),
                "afk_audible_sec": round(afk_aud_s, 1),
                "afk_silent_sec": round(afk_silent_s, 1),
                "active_sec": round(active_s, 1),
            }
        )

    return {
        "generated_at_utc": format_utc(datetime.now(timezone.utc)),
        "lookback_hours": lookback_hours,
        "environment": env,
        "buckets": {
            "window": win_summaries,
            "afk": afk_summaries,
            "web": web_summaries,
        },
        "warnings": warnings,
        "apps": apps_out,
        "web_domains": web_domains_out,
        "foreground_web_domains": fg_web_out,
    }


def _http_get_json(url: str, timeout_sec: float = 10.0) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        return json.loads(resp.read().decode("utf-8"))


def collect_from_server(
    base_url: str,
    hours: int,
    min_seconds: float,
) -> dict[str, Any]:
    """Query local ActivityWatch REST API and return an anonymized tuning report."""
    base = base_url.strip().rstrip("/")
    buckets_payload = _http_get_json(f"{base}/api/0/buckets/")
    if not isinstance(buckets_payload, dict):
        raise RuntimeError("Unexpected response format from /api/0/buckets/ (expected JSON object).")

    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=hours)
    query = urllib.parse.urlencode(
        {"start": format_utc(start), "end": format_utc(end), "limit": -1}
    )

    events_by_bucket: dict[str, list[dict[str, Any]]] = {}
    for bid, meta in buckets_payload.items():
        if not isinstance(meta, dict):
            continue
        if meta.get("type") not in {"currentwindow", "afkstatus", "web.tab.current"}:
            continue
        encoded_bid = urllib.parse.quote(str(bid), safe="")
        payload = _http_get_json(f"{base}/api/0/buckets/{encoded_bid}/events?{query}")
        if isinstance(payload, list):
            events_by_bucket[str(bid)] = payload

    return build_tuning_report(
        buckets_payload=buckets_payload,
        events_by_bucket=events_by_bucket,
        lookback_hours=hours,
        range_start=start,
        range_end=end,
        min_seconds=min_seconds,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Collect anonymized ActivityWatch app/domain totals for rule tuning."
    )
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:5600",
        help="ActivityWatch base URL (default: http://127.0.0.1:5600).",
    )
    parser.add_argument(
        "--hours",
        type=int,
        default=48,
        help="Lookback window in hours (default: 48).",
    )
    parser.add_argument(
        "--min-seconds",
        type=float,
        default=1.0,
        help="Minimum total seconds for an app/domain row to be included (default: 1.0).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional output JSON file path (writes to stdout if omitted).",
    )
    args = parser.parse_args(argv)

    if args.hours < 1:
        print("Error: --hours must be >= 1.", file=sys.stderr)
        return 2
    if args.min_seconds < 0:
        print("Error: --min-seconds must be >= 0.", file=sys.stderr)
        return 2

    try:
        report = collect_from_server(
            base_url=args.url,
            hours=args.hours,
            min_seconds=args.min_seconds,
        )
    except (urllib.error.URLError, TimeoutError, RuntimeError, ValueError) as exc:
        print(f"Error querying ActivityWatch at {args.url}: {exc}", file=sys.stderr)
        return 1

    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
        print(f"Wrote anonymized tuning report to {args.out}", file=sys.stderr)
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
