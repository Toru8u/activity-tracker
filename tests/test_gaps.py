"""Tests for bundled default rules, gaps HTML/JS editor, and merge-rules CLI."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from activity_tracker.aw_client import DiscoveredBuckets
from activity_tracker.cli import app
from activity_tracker.config import load_effective_rules
from activity_tracker.gaps import (
    collect_gaps,
    merge_proposal_files,
    render_gaps_editor_html,
)
from activity_tracker.models import RawEvent, RulesConfig


def test_bundled_default_rules_is_minimal_privacy_base() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    bundled_path = repo_root / "src" / "activity_tracker" / "default_rules.json"

    assert bundled_path.exists()

    loaded, override_loaded = load_effective_rules(None, None)
    assert override_loaded is False
    assert len(loaded.browsers) > 0
    assert len(loaded.ignore_apps) > 0
    assert len(loaded.rules) == 1
    assert loaded.rules[0].match.is_browser is True
    assert loaded.rules[0].category == "Browsing"
    assert loaded.rules[0].app_label == "Browser"


def test_collect_gaps_apps_afk_heuristic_and_private_domain_isolation(
    rules_config: RulesConfig,
) -> None:
    t0 = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 25, 10, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 25, 10, 20, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 12, 25, 10, 30, 0, tzinfo=timezone.utc)

    win = [
        # High-AFK unknown game -> Gaming + ignore_afk suggestion
        RawEvent(timestamp=t0, duration=300.0, data={"app": "CoolPadGame.exe", "title": "Secret Save"}),
        # Known dev app -> ignored in gaps
        RawEvent(timestamp=t1, duration=120.0, data={"app": "code", "title": "main.py"}),
        # Normal browser on unknown streaming site while AFK+audible
        RawEvent(timestamp=t2, duration=200.0, data={"app": "Firefox", "title": "Movie - Firefox"}),
        # Private browsing window overlapping a normal web event -> MUST NEVER appear in domains
        RawEvent(
            timestamp=t3,
            duration=180.0,
            data={"app": "Firefox", "title": "Secret Site - Mozilla Firefox (Privater Modus)"},
        ),
    ]
    afk = [
        RawEvent(timestamp=t0, duration=300.0, data={"status": "afk"}),
        RawEvent(timestamp=t1, duration=120.0, data={"status": "not-afk"}),
        RawEvent(timestamp=t2, duration=200.0, data={"status": "afk"}),
        RawEvent(timestamp=t3, duration=180.0, data={"status": "not-afk"}),
    ]
    web = {
        "aw-watcher-web-firefox": [
            RawEvent(
                timestamp=t2,
                duration=200.0,
                data={"url": "https://www.indie-stream.example/watch?token=secret", "audible": True},
            ),
            RawEvent(
                timestamp=t3,
                duration=180.0,
                data={"url": "https://secret-private.example/account/123", "audible": False},
            ),
        ]
    }

    report_no_domains = collect_gaps(
        win,
        afk,
        web,
        rules_config,
        person_id="person_1",
        device_id="dev_1",
        os_type="macos",
        hours=24,
        include_domains=False,
        min_seconds=10.0,
    )
    assert [a.app for a in report_no_domains.apps] == ["CoolPadGame"]
    assert report_no_domains.apps[0].afk_sec == 300.0
    assert report_no_domains.apps[0].suggested_category == "Gaming"
    assert report_no_domains.apps[0].suggested_ignore_afk is True
    assert report_no_domains.domains == []

    report_with_domains = collect_gaps(
        win,
        afk,
        web,
        rules_config,
        person_id="person_1",
        device_id="dev_1",
        os_type="macos",
        hours=24,
        include_domains=True,
        min_seconds=10.0,
    )
    assert [d.domain for d in report_with_domains.domains] == ["indie-stream.example"]
    dom = report_with_domains.domains[0]
    assert dom.afk_audible_sec == 200.0
    assert dom.suggested_category == "Unterhaltung"
    assert dom.suggested_label == "Streaming"
    assert dom.suggested_audible is True

    serialized = report_with_domains.model_dump_json()
    for secret in ("Secret Save", "token=secret", "secret-private.example", "/account/123"):
        assert secret not in serialized


def test_render_gaps_editor_html_safe_and_offline(rules_config: RulesConfig) -> None:
    from activity_tracker.gaps import AppGap, GapsReport

    report = GapsReport(
        generated_at="2026-12-25T10:00:00Z",
        person_id="person_1",
        device_id="dev_1",
        os_type="linux",
        hours=12,
        include_domains=False,
        available_categories=["Entwicklung", "Gaming"],
        apps=[
            AppGap(
                app="Test</script>App",
                not_afk_sec=60.0,
                afk_sec=0.0,
                total_sec=60.0,
                suggested_regex=r"(?i)^TestApp$",
            )
        ],
    )

    html = render_gaps_editor_html(report)
    assert "<!doctype html>" in html.lower()
    assert '<meta name="color-scheme" content="light dark">' in html
    assert "container-type: inline-size" in html
    assert "Test<\\/script>App" in html
    assert re.search(r"<(script|link)\b[^>]+(src|href)=[\"']https?://", html, re.IGNORECASE) is None

    # Direct-submit mode renders button + CSRF config without ever embedding api_token
    html_submit = render_gaps_editor_html(
        report,
        submit_url="/local-submit",
        close_url="/local-close",
        submit_csrf_token="csrf_test_123",
        server_portal_url="http://192.168.1.51:9001",
    )
    assert "btn-submit-server" in html_submit
    assert "/local-submit" in html_submit
    assert "csrf_test_123" in html_submit
    assert "api_token" not in html_submit


def test_merge_proposal_files_adds_deduplicates_and_detects_conflicts(tmp_path: Path) -> None:
    target = tmp_path / "rules.local.json"
    p1 = tmp_path / "proposal_1.json"
    p2 = tmp_path / "proposal_2.json"
    bad = tmp_path / "bad_regex.json"

    p1.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {
                        "name": "MyGame",
                        "match": {"app_regex": r"(?i)^mygame(\.exe)?$"},
                        "category": "Gaming",
                        "app_label": "MyGame",
                        "ignore_afk": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    # Dry-run creates nothing
    dry = merge_proposal_files(target, [p1], dry_run=True)
    assert len(dry.added) == 1
    assert not target.exists()

    # Real merge creates minimal target JSON (no empty browsers/ignore_apps bloat)
    first = merge_proposal_files(target, [p1])
    assert len(first.added) == 1
    assert target.exists()
    raw_target = json.loads(target.read_text(encoding="utf-8"))
    assert set(raw_target.keys()) == {"version", "rules"}

    # Second merge: exact duplicate skipped, same matcher with different category flagged as conflict
    p2.write_text(
        json.dumps(
            {
                "version": 2,
                "rules": [
                    {
                        "name": "MyGame",
                        "match": {"app_regex": r"(?i)^mygame(\.exe)?$"},
                        "category": "Gaming",
                        "app_label": "MyGame",
                        "ignore_afk": True,
                    },
                    {
                        "name": "MyGame Conflict",
                        "match": {"app_regex": r"(?i)^mygame(\.exe)?$"},
                        "category": "Unterhaltung",
                        "app_label": "MyGame",
                        "ignore_afk": False,
                    },
                    {
                        "name": "Spotify",
                        "match": {"app_regex": r"(?i)^spotify(\.exe)?$"},
                        "category": "Unterhaltung",
                        "app_label": "Medien",
                        "ignore_afk": False,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    second = merge_proposal_files(target, [p2])
    assert [r.name for r in second.added] == ["Spotify"]
    assert len(second.skipped_duplicates) == 1
    assert len(second.conflicts) == 1
    assert second.conflicts[0][0].category == "Unterhaltung"

    # Invalid regex fails cleanly without corrupting target
    bad.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {
                        "name": "Broken",
                        "match": {"app_regex": "[unclosed"},
                        "category": "Sonstiges",
                        "app_label": "Broken",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    try:
        merge_proposal_files(target, [bad])
    except ValueError:
        pass
    else:
        raise AssertionError("Expected ValueError for invalid regex")


def test_cli_export_gaps_and_merge_rules_smoke(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f"""
[identity]
person_id = "person_1"
device_id = "dev_cli"
os_type = "macos"

[storage]
db_path = "{(tmp_path / 'activity.sqlite').as_posix()}"
""".strip(),
        encoding="utf-8",
    )

    t0 = datetime.now(timezone.utc) - timedelta(hours=2)
    fake_data = (
        DiscoveredBuckets(window_buckets=[], afk_buckets=[], web_buckets=[]),
        [RawEvent(timestamp=t0, duration=90.0, data={"app": "CustomTool", "title": "Secret"})],
        [RawEvent(timestamp=t0, duration=90.0, data={"status": "not-afk"})],
        {},
    )

    runner = CliRunner()
    html_out = tmp_path / "gaps.html"
    json_out = tmp_path / "gaps.json"

    with patch("activity_tracker.cli.ActivityWatchClient") as mock_client_cls:
        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None
        mock_client.fetch_window_and_afk_and_web.return_value = fake_data
        mock_client_cls.return_value = mock_client

        res_html = runner.invoke(
            app,
            ["export-gaps", "--hours", "24", "--out", str(html_out), "--config", str(cfg_path)],
        )
        assert res_html.exit_code == 0, res_html.output
        assert html_out.exists()
        assert "CustomTool" in html_out.read_text(encoding="utf-8")

        res_json = runner.invoke(
            app,
            [
                "export-gaps",
                "--hours",
                "24",
                "--format",
                "json",
                "--out",
                str(json_out),
                "--config",
                str(cfg_path),
            ],
        )
        assert res_json.exit_code == 0, res_json.output
        parsed = json.loads(json_out.read_text(encoding="utf-8"))
        assert parsed["apps"][0]["app"] == "CustomTool"
        assert "Secret" not in json_out.read_text(encoding="utf-8")

    proposal = tmp_path / "rules_proposal_dev_cli.json"
    proposal.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {
                        "name": "CustomTool",
                        "match": {"app_regex": r"(?i)^CustomTool(\.exe)?$"},
                        "category": "Produktivität",
                        "app_label": "CustomTool",
                        "ignore_afk": False,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    target = tmp_path / "rules.local.json"
    res_merge = runner.invoke(app, ["merge-rules", str(target), str(proposal)])
    assert res_merge.exit_code == 0, res_merge.output
    assert "1 hinzugefügt" in res_merge.output
    assert target.exists()
