"""End-to-end privacy audit, SQLite idempotency, CSV export, and CLI tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from activity_tracker.aggregator import aggregate_slices
from activity_tracker.cli import app
from activity_tracker.merger import merge_events
from activity_tracker.models import RawEvent
from activity_tracker.reducer import PrivacyReducer
from activity_tracker.storage import ActivityStorage


def test_6_privacy_audit_db_and_csv_contain_no_sensitive_strings(
    tmp_path: Path,
    scenarios: dict[str, Any],
    reducer: PrivacyReducer,
    parse_events: Callable[[list[dict[str, Any]]], list[RawEvent]],
) -> None:
    sc = scenarios["privacy_audit"]
    intervals = merge_events(
        window_events=parse_events(sc["window"]),
        afk_events=parse_events(sc["afk"]),
        web_events={k: parse_events(v) for k, v in sc["web"].items()},
        reducer=reducer,
    )
    slices = aggregate_slices(intervals, person_id="person_1", device_id="dev_1")
    assert len(slices) == 2

    db_path = tmp_path / "activity.sqlite"
    csv_path = tmp_path / "export.csv"

    with ActivityStorage(db_path) as storage:
        storage.upsert_slices(slices)
        stored = storage.query_slices(person_id="person_1")
        storage.export_csv(csv_path, stored)

    raw_db_text = db_path.read_bytes().decode("utf-8", errors="ignore")
    csv_text = csv_path.read_text(encoding="utf-8")

    forbidden_substrings = [
        "meine-geheime-bank.de",
        "DE89370400440532013000",
        "pin=9988",
        "google.com",
        "sehr+private+suchanfrage+42",
        "Online Banking",
        "Chat mit Alice",
        "Geheime Diagnose",
        "Passwort123",
    ]
    for secret in forbidden_substrings:
        assert secret not in raw_db_text
        assert secret not in csv_text

    # Verify reduced labels and durations are preserved accurately
    by_cat = {s.category: s for s in stored}
    assert by_cat["Browsing"].app_label == "Browser"
    assert by_cat["Browsing"].active_sec == 150
    assert by_cat["Kommunikation"].app_label == "Messaging/Mail"
    assert by_cat["Kommunikation"].active_sec == 150


def test_7_idempotent_upsert_yields_identical_sums(
    tmp_path: Path,
    scenarios: dict[str, Any],
    reducer: PrivacyReducer,
    parse_events: Callable[[list[dict[str, Any]]], list[RawEvent]],
) -> None:
    sc = scenarios["privacy_audit"]
    intervals = merge_events(
        window_events=parse_events(sc["window"]),
        afk_events=parse_events(sc["afk"]),
        web_events={k: parse_events(v) for k, v in sc["web"].items()},
        reducer=reducer,
    )
    slices = aggregate_slices(intervals, person_id="person_1", device_id="dev_1")

    db_path = tmp_path / "idempotent.sqlite"
    with ActivityStorage(db_path) as storage:
        storage.upsert_slices(slices)
        first_rows = storage.query_slices(person_id="person_1")

        # Run second time for the exact same time range
        storage.upsert_slices(slices)
        second_rows = storage.query_slices(person_id="person_1")

    assert len(first_rows) == len(second_rows) == 2
    assert sum(r.active_sec for r in first_rows) == sum(r.active_sec for r in second_rows) == 300
    assert first_rows == second_rows


def test_cli_report_and_export_csv_smoke(
    tmp_path: Path,
    scenarios: dict[str, Any],
    reducer: PrivacyReducer,
    parse_events: Callable[[list[dict[str, Any]]], list[RawEvent]],
) -> None:
    from datetime import datetime, timedelta, timezone

    from activity_tracker.aggregator import floor_to_slice

    now = datetime.now(timezone.utc)
    recent_start = floor_to_slice(now - timedelta(minutes=15), slice_minutes=5)
    sc = scenarios["gaming_controller_afk"]
    # Shift scenario to recent timestamp so report --days 7 finds it
    win = parse_events(sc["window"])
    afk = parse_events(sc["afk"])
    win[0] = win[0].model_copy(update={"timestamp": recent_start})
    afk[0] = afk[0].model_copy(update={"timestamp": recent_start})

    intervals = merge_events(win, afk, {}, reducer=reducer)
    slices = aggregate_slices(intervals, person_id="person_1", device_id="macbook_p1")

    db_path = tmp_path / "cli_test.sqlite"
    rules_path = Path(__file__).parent / "fixtures" / "rules_test.json"
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        f"""
[identity]
person_id = "person_1"
device_id = "macbook_p1"
os_type = "macos"

[activitywatch]
base_url = "http://127.0.0.1:5600"

[storage]
db_path = "{db_path.as_posix()}"
rules_path = "{rules_path.as_posix()}"

[processing]
lookback_hours = 24
slice_minutes = 5
""".strip(),
        encoding="utf-8",
    )

    with ActivityStorage(db_path) as storage:
        storage.upsert_slices(slices)

    runner = CliRunner()
    res_report = runner.invoke(app, ["report", "--days", "7", "--config", str(config_path)])
    assert res_report.exit_code == 0
    assert "Gaming" in res_report.output
    assert "bg3" in res_report.output

    csv_out = tmp_path / "cli_export.csv"
    res_csv = runner.invoke(
        app,
        ["export-csv", "--out", str(csv_out), "--days", "7", "--config", str(config_path)],
    )
    assert res_csv.exit_code == 0
    assert csv_out.exists()
    assert "Gaming,bg3,300" in csv_out.read_text(encoding="utf-8")


def test_replace_window_slices_replaces_only_target_device_and_window(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timezone

    from activity_tracker.models import ActivitySlice

    db_path = tmp_path / "replace_window.sqlite"
    pre_window = datetime(2026, 12, 16, 20, 0, 0, tzinfo=timezone.utc)
    in_window = datetime(2026, 12, 17, 22, 0, 0, tzinfo=timezone.utc)
    win_start = datetime(2026, 12, 17, 20, 0, 0, tzinfo=timezone.utc)
    win_end = datetime(2026, 12, 18, 8, 0, 0, tzinfo=timezone.utc)

    seed = [
        ActivitySlice(
            person_id="person_1",
            device_id="dev_1",
            slice_start=pre_window,
            category="Entwicklung",
            app_label="Dev-Tools",
            active_sec=200,
        ),
        ActivitySlice(
            person_id="person_1",
            device_id="dev_1",
            slice_start=in_window,
            category="Sonstiges",
            app_label="Andere App",
            active_sec=120,
        ),
        ActivitySlice(
            person_id="person_1",
            device_id="dev_2",
            slice_start=in_window,
            category="Browsing",
            app_label="Browser",
            active_sec=90,
        ),
    ]

    reclassified = [
        ActivitySlice(
            person_id="person_1",
            device_id="dev_1",
            slice_start=in_window,
            category="Produktivität",
            app_label="Notizen",
            active_sec=120,
        )
    ]

    with ActivityStorage(db_path) as storage:
        storage.upsert_slices(seed)
        deleted, written = storage.replace_window_slices(
            person_id="person_1",
            device_id="dev_1",
            window_start=win_start,
            window_end=win_end,
            slices=reclassified,
        )
        all_rows = storage.query_slices(person_id="person_1")

    assert deleted == 1
    assert written == 1

    by_key = {(r.device_id, r.slice_start, r.category, r.app_label): r.active_sec for r in all_rows}
    # Old Sonstiges row in window was removed
    assert ("dev_1", in_window, "Sonstiges", "Andere App") not in by_key
    # New reclassified row exists
    assert by_key[("dev_1", in_window, "Produktivität", "Notizen")] == 120
    # Pre-window history for dev_1 and in-window row for dev_2 are untouched
    assert by_key[("dev_1", pre_window, "Entwicklung", "Dev-Tools")] == 200
    assert by_key[("dev_2", in_window, "Browsing", "Browser")] == 90
    assert len(all_rows) == 3
