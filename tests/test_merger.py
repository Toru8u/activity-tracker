"""Unit tests for timeline merging, AFK overrides, overlap clamping, and bucket discovery."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest

from activity_tracker.aw_client import ActivityWatchClient
from activity_tracker.merger import clamp_bucket_events, merge_events
from activity_tracker.models import RawEvent
from activity_tracker.reducer import PrivacyReducer


def test_1_afk_exclusion_produces_zero_seconds(
    scenarios: dict[str, Any],
    reducer: PrivacyReducer,
    parse_events: Callable[[list[dict[str, Any]]], list[RawEvent]],
) -> None:
    sc = scenarios["afk_idle_browser"]
    intervals = merge_events(
        window_events=parse_events(sc["window"]),
        afk_events=parse_events(sc["afk"]),
        web_events={k: parse_events(v) for k, v in sc["web"].items()},
        reducer=reducer,
    )
    assert intervals == []


def test_2_youtube_audible_override_drops_secret_query(
    scenarios: dict[str, Any],
    reducer: PrivacyReducer,
    parse_events: Callable[[list[dict[str, Any]]], list[RawEvent]],
) -> None:
    sc = scenarios["youtube_audible_afk"]
    intervals = merge_events(
        window_events=parse_events(sc["window"]),
        afk_events=parse_events(sc["afk"]),
        web_events={k: parse_events(v) for k, v in sc["web"].items()},
        reducer=reducer,
    )
    assert len(intervals) == 1
    assert intervals[0].category == "Video"
    assert intervals[0].app_label == "YouTube"
    assert intervals[0].duration_sec == 240.0
    serialized = intervals[0].model_dump_json()
    assert "secret123" not in serialized
    assert "Secret Video Title" not in serialized


def test_3_gaming_controller_override_active_when_afk(
    scenarios: dict[str, Any],
    reducer: PrivacyReducer,
    parse_events: Callable[[list[dict[str, Any]]], list[RawEvent]],
) -> None:
    sc = scenarios["gaming_controller_afk"]
    intervals = merge_events(
        window_events=parse_events(sc["window"]),
        afk_events=parse_events(sc["afk"]),
        web_events=sc["web"],
        reducer=reducer,
    )
    assert len(intervals) == 1
    assert intervals[0].category == "Gaming"
    assert intervals[0].app_label == "bg3"
    assert intervals[0].duration_sec == 300.0


def test_4_steam_background_ignored_and_active_separated_from_games(
    scenarios: dict[str, Any],
    reducer: PrivacyReducer,
    parse_events: Callable[[list[dict[str, Any]]], list[RawEvent]],
) -> None:
    sc = scenarios["steam_background_and_active"]
    intervals = merge_events(
        window_events=parse_events(sc["window"]),
        afk_events=parse_events(sc["afk"]),
        web_events=sc["web"],
        reducer=reducer,
    )
    assert len(intervals) == 2

    # 13:00-13:02 Steam while afk -> excluded
    # 13:02-13:04 Steam while not-afk -> Gaming-Launcher / Steam-Client
    assert intervals[0].category == "Gaming-Launcher"
    assert intervals[0].app_label == "Steam-Client"
    assert intervals[0].duration_sec == 120.0

    # 13:04-13:05 Elden Ring while afk -> Gaming (ignore_afk=true)
    assert intervals[1].category == "Gaming"
    assert intervals[1].app_label == "eldenring"
    assert intervals[1].duration_sec == 60.0


def test_overlap_clamping_prevents_double_counting(reducer: PrivacyReducer) -> None:
    t0 = datetime(2026, 12, 17, 14, 0, 0, tzinfo=timezone.utc)
    overlapping_window = [
        RawEvent(timestamp=t0, duration=120.0, data={"app": "code", "title": "file1.py"}),
        RawEvent(
            timestamp=datetime(2026, 12, 17, 14, 1, 0, tzinfo=timezone.utc),
            duration=120.0,
            data={"app": "signal", "title": "Alice"},
        ),
    ]
    clamped = clamp_bucket_events(overlapping_window)
    assert len(clamped) == 2
    assert clamped[0].duration == 60.0
    assert clamped[1].duration == 120.0

    afk = [RawEvent(timestamp=t0, duration=180.0, data={"status": "not-afk"})]
    intervals = merge_events(overlapping_window, afk, [], reducer=reducer)
    total = sum(iv.duration_sec for iv in intervals)
    assert total == 180.0


def test_multi_browser_web_bucket_matching(reducer: PrivacyReducer) -> None:
    t0 = datetime(2026, 12, 17, 14, 0, 0, tzinfo=timezone.utc)
    win = [RawEvent(timestamp=t0, duration=60.0, data={"app": "brave", "title": "Brave"})]
    afk = [RawEvent(timestamp=t0, duration=60.0, data={"status": "afk"})]
    web_buckets = {
        "aw-watcher-web-firefox": [
            RawEvent(
                timestamp=t0,
                duration=60.0,
                data={"url": "https://www.youtube.com/watch?v=abc", "audible": True},
            )
        ],
        "aw-watcher-web-brave": [
            RawEvent(
                timestamp=t0,
                duration=60.0,
                data={"url": "https://example.org", "audible": False},
            )
        ],
    }
    # Active window is Brave (audible=false in Brave bucket), so Firefox's audible YouTube tab must NOT leak in.
    intervals = merge_events(win, afk, web_buckets, reducer=reducer)
    assert intervals == []


def test_aw_client_bucket_discovery_with_mock_transport(
    buckets_fixture: dict[str, Any],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/0/buckets/":
            return httpx.Response(200, json=buckets_fixture)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    with ActivityWatchClient(base_url="http://127.0.0.1:5600", transport=transport) as client:
        discovered = client.discover_buckets()

    assert [b.id for b in discovered.window_buckets] == ["aw-watcher-window_fedora-kde"]
    assert [b.id for b in discovered.afk_buckets] == ["aw-watcher-afk_fedora-kde"]
    assert {b.id for b in discovered.web_buckets} == {
        "aw-watcher-web-firefox",
        "aw-watcher-web-brave",
    }


@pytest.mark.parametrize(
    ("window_app", "window_title", "web_bucket"),
    [
        ("Firefox", "YouTube — Mozilla Firefox (Privater Modus)", "aw-watcher-web-firefox"),
        ("Firefox", "YouTube — Mozilla Firefox Private Browsing", "aw-watcher-web-firefox"),
        ("msedge", "YouTube - InPrivate - Microsoft Edge", "aw-watcher-web-msedge"),
        ("Google Chrome", "YouTube - Google Chrome (Incognito)", "aw-watcher-web-chrome"),
    ],
)
def test_private_browsing_title_blocks_web_domain_and_audible_override(
    reducer: PrivacyReducer,
    window_app: str,
    window_title: str,
    web_bucket: str,
) -> None:
    t0 = datetime(2026, 12, 17, 14, 0, 0, tzinfo=timezone.utc)
    win = [RawEvent(timestamp=t0, duration=60.0, data={"app": window_app, "title": window_title})]
    web = {
        web_bucket: [
            RawEvent(
                timestamp=t0,
                duration=60.0,
                data={"url": "https://www.youtube.com/watch?v=secret", "audible": True},
            )
        ]
    }

    active_intervals = merge_events(
        window_events=win,
        afk_events=[RawEvent(timestamp=t0, duration=60.0, data={"status": "not-afk"})],
        web_events=web,
        reducer=reducer,
    )
    assert len(active_intervals) == 1
    assert active_intervals[0].category == "Browsing"
    assert active_intervals[0].app_label == "Browser"
    assert active_intervals[0].duration_sec == 60.0

    afk_intervals = merge_events(
        window_events=win,
        afk_events=[RawEvent(timestamp=t0, duration=60.0, data={"status": "afk"})],
        web_events=web,
        reducer=reducer,
    )
    assert afk_intervals == []


def test_web_event_incognito_flag_blocks_domain_and_audible_override(
    reducer: PrivacyReducer,
) -> None:
    t0 = datetime(2026, 12, 17, 14, 0, 0, tzinfo=timezone.utc)
    win = [RawEvent(timestamp=t0, duration=60.0, data={"app": "Firefox", "title": "Mozilla Firefox"})]
    incognito_web = {
        "aw-watcher-web-firefox": [
            RawEvent(
                timestamp=t0,
                duration=60.0,
                data={
                    "url": "https://www.youtube.com/watch?v=secret",
                    "audible": True,
                    "incognito": True,
                },
            )
        ]
    }

    active_intervals = merge_events(
        window_events=win,
        afk_events=[RawEvent(timestamp=t0, duration=60.0, data={"status": "not-afk"})],
        web_events=incognito_web,
        reducer=reducer,
    )
    assert len(active_intervals) == 1
    assert active_intervals[0].category == "Browsing"
    assert active_intervals[0].app_label == "Browser"

    afk_intervals = merge_events(
        window_events=win,
        afk_events=[RawEvent(timestamp=t0, duration=60.0, data={"status": "afk"})],
        web_events=incognito_web,
        reducer=reducer,
    )
    assert afk_intervals == []

    normal_web = {
        "aw-watcher-web-firefox": [
            RawEvent(
                timestamp=t0,
                duration=60.0,
                data={
                    "url": "https://www.youtube.com/watch?v=secret",
                    "audible": True,
                    "incognito": False,
                },
            )
        ]
    }
    normal_intervals = merge_events(
        window_events=win,
        afk_events=[RawEvent(timestamp=t0, duration=60.0, data={"status": "not-afk"})],
        web_events=normal_web,
        reducer=reducer,
    )
    assert len(normal_intervals) == 1
    assert normal_intervals[0].category == "Video"
    assert normal_intervals[0].app_label == "YouTube"
