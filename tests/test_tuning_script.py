"""Unit tests for the standalone zero-dependency Fedora tuning collector script."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "collect_tuning_report.py"


def _load_script_module():
    spec = importlib.util.spec_from_file_location("collect_tuning_report", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_tuning_report_separates_afk_audible_and_drops_secrets(
    buckets_fixture: dict[str, Any], scenarios: dict[str, Any]
) -> None:
    mod = _load_script_module()

    # Combine multiple scenarios on non-overlapping timestamps
    yt = scenarios["youtube_audible_afk"]
    gm = scenarios["gaming_controller_afk"]
    st = scenarios["steam_background_and_active"]
    pa = scenarios["privacy_audit"]

    events_by_bucket = {
        "aw-watcher-window_fedora-kde": (
            yt["window"] + gm["window"] + st["window"] + pa["window"]
        ),
        "aw-watcher-afk_fedora-kde": (
            yt["afk"] + gm["afk"] + st["afk"] + pa["afk"]
        ),
        "aw-watcher-web-firefox": yt["web"]["aw-watcher-web-firefox"],
        "aw-watcher-web-brave": pa["web"]["aw-watcher-web-chrome"],
    }

    report = mod.build_tuning_report(
        buckets_payload=buckets_fixture,
        events_by_bucket=events_by_bucket,
        lookback_hours=48,
        environment={"system": "Linux", "release": "6.11", "desktop": "KDE", "session_type": "wayland"},
    )

    apps = {entry["app"]: entry for entry in report["apps"]}
    assert apps["bg3"]["afk_sec"] == 300.0
    assert apps["bg3"]["not_afk_sec"] == 0.0
    assert apps["steam"]["afk_sec"] == 120.0
    assert apps["steam"]["not_afk_sec"] == 120.0
    assert apps["eldenring"]["afk_sec"] == 60.0

    domains = {entry["domain"]: entry for entry in report["web_domains"]}
    assert domains["youtube.com"]["audible_sec"] == 240.0
    assert domains["youtube.com"]["non_audible_sec"] == 0.0

    # Privacy audit: ensure zero sensitive substrings appear in the serialized JSON
    serialized = json.dumps(report, ensure_ascii=False)
    for secret in (
        "secret123",
        "PL_private",
        "Secret Video Title",
        "Save Slot Secret",
        "DE89370400440532013000",
        "pin=9988",
        "sehr+private+suchanfrage+42",
        "Online Banking",
        "Chat mit Alice",
        "Passwort123",
    ):
        assert secret not in serialized
