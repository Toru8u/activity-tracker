"""Typer CLI for local ActivityWatch syncing, privacy reduction, reporting, and diagnostics."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import typer

from activity_tracker.aggregator import aggregate_slices, floor_to_slice
from activity_tracker.aw_client import ActivityWatchClient, ActivityWatchError
from activity_tracker.config import AppConfig, load_config, load_effective_rules
from activity_tracker.gaps import collect_gaps, merge_proposal_files, render_gaps_editor_html
from activity_tracker.merger import merge_events
from activity_tracker.models import RulesConfig
from activity_tracker.reducer import PrivacyReducer
from activity_tracker.storage import ActivityStorage

app = typer.Typer(
    name="activity-tracker",
    help="Lokaler Privacy-Reducer Client für ActivityWatch.",
    no_args_is_help=True,
)


def _format_duration(seconds: int) -> str:
    minutes, sec = divmod(max(0, seconds), 60)
    hours, mins = divmod(minutes, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    if mins > 0:
        return f"{mins}m {sec:02d}s"
    return f"{sec}s"


def _load_app_config(config_path: Path) -> AppConfig:
    if not config_path.exists():
        typer.secho(
            f"Konfigurationsdatei nicht gefunden: {config_path} "
            "(Tipp: cp config.example.toml config.toml)",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)
    try:
        return load_config(config_path)
    except Exception as exc:
        typer.secho(f"Fehler in {config_path}: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc


def _load_app_rules(
    rules_path: Path | None,
    override_path: Path | None = None,
) -> tuple[RulesConfig, bool]:
    if rules_path is not None and not rules_path.exists():
        typer.secho(
            f"Regeldatei nicht gefunden: {rules_path}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)
    try:
        return load_effective_rules(rules_path, override_path)
    except Exception as exc:
        base_desc = str(rules_path) if rules_path is not None else "eingebaute Standard-Regeln"
        typer.secho(
            f"Fehler beim Laden der Regeln ({base_desc}"
            f"{f' / {override_path}' if override_path else ''}): {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1) from exc


@app.command("sync-local")
def sync_local(
    hours: int | None = typer.Option(
        None,
        "--hours",
        min=1,
        help="Lookback-Zeitraum in Stunden (Standard aus config.toml).",
    ),
    replace_window: bool = typer.Option(
        False,
        "--replace-window",
        help="Ersetzt bestehende Slices dieses Geräts im Lookback-Zeitraum atomar (empfohlen nach Regel-Änderungen).",
    ),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Daten von ActivityWatch holen, lokal reduzieren und idempotent in SQLite speichern."""
    cfg = _load_app_config(config)
    rules, _ = _load_app_rules(cfg.storage.rules_path, cfg.storage.rules_override_path)
    reducer = PrivacyReducer(rules)

    lookback = hours if hours is not None else cfg.processing.lookback_hours
    slice_minutes = cfg.processing.slice_minutes
    end = datetime.now(timezone.utc)
    start = floor_to_slice(end - timedelta(hours=lookback), slice_minutes=slice_minutes)

    try:
        with ActivityWatchClient(
            base_url=cfg.activitywatch.base_url,
            timeout_sec=cfg.activitywatch.timeout_sec,
        ) as client:
            discovered, win_events, afk_events, web_events = (
                client.fetch_window_and_afk_and_web(start=start, end=end)
            )
    except ActivityWatchError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    if not discovered.window_buckets:
        typer.secho(
            "Warnung: Kein Window-Bucket (type='currentwindow') gefunden.",
            fg=typer.colors.YELLOW,
        )
    if not discovered.afk_buckets:
        typer.secho(
            "Warnung: Kein AFK-Bucket (type='afkstatus') gefunden.",
            fg=typer.colors.YELLOW,
        )

    intervals = merge_events(
        window_events=win_events,
        afk_events=afk_events,
        web_events=web_events,
        reducer=reducer,
        range_start=start,
        range_end=end,
    )
    slices = aggregate_slices(
        intervals=intervals,
        person_id=cfg.identity.person_id,
        device_id=cfg.identity.device_id,
        slice_minutes=slice_minutes,
    )

    with ActivityStorage(cfg.storage.db_path) as storage:
        if replace_window:
            deleted, written = storage.replace_window_slices(
                person_id=cfg.identity.person_id,
                device_id=cfg.identity.device_id,
                window_start=start,
                window_end=end,
                slices=slices,
            )
            replace_note = f" (Window ersetzt: {deleted} -> {written} Slices)"
        else:
            written = storage.upsert_slices(slices)
            replace_note = ""

    total_sec = sum(s.active_sec for s in slices)
    typer.echo(
        f"Sync abgeschlossen ({lookback}h): "
        f"{len(win_events)} Window-, {len(afk_events)} AFK-, "
        f"{sum(len(v) for v in web_events.values())} Web-Events -> "
        f"{written} Slices{replace_note} ({_format_duration(total_sec)}) in {cfg.storage.db_path}"
    )


@app.command("report")
def report(
    days: int = typer.Option(7, "--days", min=1, help="Anzahl der letzten Tage."),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Kompakte Konsolen-Auswertung der lokal gespeicherten Nutzungszeiten."""
    cfg = _load_app_config(config)
    since = datetime.now(timezone.utc) - timedelta(days=days)
    slice_delta = timedelta(minutes=cfg.processing.slice_minutes)

    with ActivityStorage(cfg.storage.db_path) as storage:
        slices = storage.query_slices(
            person_id=cfg.identity.person_id,
            since=since,
        )

    if not slices:
        typer.echo(
            f"Keine gespeicherten Slices für person_id={cfg.identity.person_id!r} "
            f"in den letzten {days} Tagen gefunden."
        )
        return

    local_tz = datetime.now().astimezone().tzinfo
    daily_stats: dict[date, dict[str, object]] = {}
    by_category: dict[str, int] = defaultdict(int)
    by_app: dict[tuple[str, str], int] = defaultdict(int)

    for s in slices:
        local_start = s.slice_start.astimezone(local_tz)
        local_end = (s.slice_start + slice_delta).astimezone(local_tz)
        day = local_start.date()

        entry = daily_stats.get(day)
        if entry is None:
            daily_stats[day] = {
                "first": local_start,
                "last": local_end,
                "total_sec": s.active_sec,
            }
        else:
            if local_start < entry["first"]:  # type: ignore[operator]
                entry["first"] = local_start
            if local_end > entry["last"]:  # type: ignore[operator]
                entry["last"] = local_end
            entry["total_sec"] = int(entry["total_sec"]) + s.active_sec  # type: ignore[arg-type]

        by_category[s.category] += s.active_sec
        by_app[(s.category, s.app_label)] += s.active_sec

    grand_total = sum(by_category.values())

    typer.echo(
        f"Nutzungsbericht für {cfg.identity.person_id} (letzte {days} Tage, lokale Zeitzone)"
    )
    typer.echo("=" * 68)
    typer.echo(f"{'Tag':<12} {'Zeitfenster':<15} {'Nutzungszeit':>12}")
    typer.echo("-" * 68)
    for day in sorted(daily_stats):
        d = daily_stats[day]
        first_dt: datetime = d["first"]  # type: ignore[assignment]
        last_dt: datetime = d["last"]  # type: ignore[assignment]
        day_sec = int(d["total_sec"])  # type: ignore[arg-type]
        window_str = f"{first_dt.strftime('%H:%M')} - {last_dt.strftime('%H:%M')}"
        typer.echo(f"{day.isoformat():<12} {window_str:<15} {_format_duration(day_sec):>12}")

    typer.echo("-" * 68)
    typer.echo(f"Gesamtsumme ({days}d): {_format_duration(grand_total)}")

    typer.echo("\nNach Kategorie:")
    for category, sec in sorted(by_category.items(), key=lambda item: (-item[1], item[0])):
        pct = (sec / grand_total * 100.0) if grand_total > 0 else 0.0
        typer.echo(f"  {category:<22} {_format_duration(sec):>10}  ({pct:5.1f}%)")

    typer.echo("\nNach Kategorie / App-Label:")
    for (category, app_label), sec in sorted(
        by_app.items(), key=lambda item: (-item[1], item[0])
    ):
        pct = (sec / grand_total * 100.0) if grand_total > 0 else 0.0
        label = f"{category} / {app_label}"
        typer.echo(f"  {label:<32} {_format_duration(sec):>10}  ({pct:5.1f}%)")


@app.command("export-csv")
def export_csv(
    out: Path = typer.Option(..., "--out", help="Zielpfad der CSV-Datei."),
    days: int = typer.Option(7, "--days", min=1, help="Anzahl der letzten Tage."),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Exportiert die reduzierten 5-Minuten-Slices als CSV."""
    cfg = _load_app_config(config)
    since = datetime.now(timezone.utc) - timedelta(days=days)

    with ActivityStorage(cfg.storage.db_path) as storage:
        slices = storage.query_slices(
            person_id=cfg.identity.person_id,
            since=since,
        )
        written = storage.export_csv(out, slices)

    typer.echo(f"{written} Slices nach {out} exportiert.")


@app.command("doctor")
def doctor(
    show_unmatched: bool = typer.Option(
        False,
        "--show-unmatched",
        help="Zeigt Top-App-Namen (ohne URLs/Fenstertitel) aus dem Fallback der letzten Stunden.",
    ),
    hours: int = typer.Option(
        24,
        "--hours",
        min=1,
        help="Prüfzeitraum in Stunden für Event-Checks und --show-unmatched.",
    ),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Prüft Konfiguration, ActivityWatch-Erreichbarkeit, Buckets und Regel-Abdeckung."""
    cfg = _load_app_config(config)
    rules, override_loaded = _load_app_rules(
        cfg.storage.rules_path,
        cfg.storage.rules_override_path,
    )
    reducer = PrivacyReducer(rules)

    typer.echo(
        f"Konfiguration OK: person_id={cfg.identity.person_id}, "
        f"device_id={cfg.identity.device_id}, os={cfg.identity.os_type}"
    )
    base_label = (
        str(cfg.storage.rules_path)
        if cfg.storage.rules_path is not None
        else "eingebaute Standard-Regeln"
    )
    if override_loaded:
        typer.echo(
            f"Regelwerk OK: {len(rules.rules)} Regeln aus {base_label} "
            f"+ Overlay {cfg.storage.rules_override_path}"
        )
    elif cfg.storage.rules_override_path is not None:
        typer.echo(
            f"Regelwerk OK: {len(rules.rules)} Regeln aus {base_label} "
            f"(Overlay {cfg.storage.rules_override_path} optional, nicht vorhanden)"
        )
    else:
        typer.echo(f"Regelwerk OK: {len(rules.rules)} Regeln aus {base_label}")
    typer.echo(f"ActivityWatch URL: {cfg.activitywatch.base_url}")

    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=hours)

    try:
        with ActivityWatchClient(
            base_url=cfg.activitywatch.base_url,
            timeout_sec=cfg.activitywatch.timeout_sec,
        ) as client:
            discovered, win_events, afk_events, web_events = (
                client.fetch_window_and_afk_and_web(start=start, end=end)
            )
    except ActivityWatchError as exc:
        typer.secho(f"FEHLER: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo("\nGefundene Buckets:")
    typer.echo(
        f"  Window (currentwindow): {[b.id for b in discovered.window_buckets]} "
        f"({len(win_events)} Events in {hours}h)"
    )
    typer.echo(
        f"  AFK (afkstatus):        {[b.id for b in discovered.afk_buckets]} "
        f"({len(afk_events)} Events in {hours}h)"
    )
    web_counts = {bid: len(evs) for bid, evs in web_events.items()}
    typer.echo(f"  Web (web.tab.current):  {web_counts}")

    if not discovered.window_buckets or not win_events:
        if cfg.identity.os_type == "linux":
            typer.secho(
                "\nHinweis (Linux/Wayland): Kein aktiver 'currentwindow'-Stream mit Events. "
                "Unter Fedora KDE/Wayland bitte ActivityWatch >= v0.14.2 mit awatcher "
                "(inkl. KWin-Skript) prüfen.",
                fg=typer.colors.YELLOW,
            )
        elif cfg.identity.os_type == "macos":
            typer.secho(
                "\nHinweis (macOS): Keine Window-Events gefunden. "
                "Bitte unter Systemeinstellungen -> Datenschutz & Sicherheit -> "
                "Bedienungshilfen Berechtigung für aw-watcher-window prüfen.",
                fg=typer.colors.YELLOW,
            )
        else:
            typer.secho(
                "\nHinweis: Keine Window-Events gefunden. Läuft aw-watcher-window?",
                fg=typer.colors.YELLOW,
            )

    if not discovered.web_buckets:
        typer.secho(
            "\nHinweis: Kein 'web.tab.current'-Bucket gefunden. "
            "Für YouTube-/Streaming-Erkennung bei AFK bitte die Browser-Extension "
            "'aw-watcher-web' installieren.",
            fg=typer.colors.YELLOW,
        )

    if show_unmatched:
        unmatched: dict[str, float] = {}
        merge_events(
            window_events=win_events,
            afk_events=afk_events,
            web_events=web_events,
            reducer=reducer,
            range_start=start,
            range_end=end,
            unmatched_seconds=unmatched,
        )
        typer.echo(f"\nTop nicht gematchte App-Namen (Fallback, letzte {hours}h):")
        if not unmatched:
            typer.echo("  (keine aktiven Fallback-Apps)")
        else:
            for app_name, sec in sorted(
                unmatched.items(), key=lambda item: (-item[1], item[0])
            )[:20]:
                typer.echo(f"  {app_name:<35} {_format_duration(int(round(sec)))}")


@app.command("export-gaps")
def export_gaps(
    hours: int = typer.Option(
        72,
        "--hours",
        min=1,
        help="Prüfzeitraum in Stunden.",
    ),
    out: Path | None = typer.Option(
        None,
        "--out",
        help="Zieldatei (Standard: gaps_review_<device_id>.html bzw. .json).",
    ),
    fmt: Literal["html", "json"] = typer.Option(
        "html",
        "--format",
        help="Ausgabeformat: 'html' (Offline-Editor) oder 'json'.",
    ),
    include_domains: bool = typer.Option(
        False,
        "--include-domains",
        help="Opt-in: Zeigt zusätzlich Top-Domains aus 'Browsing / Browser' (nur Hostnamen, ohne private Fenster).",
    ),
    min_seconds: float = typer.Option(
        10.0,
        "--min-seconds",
        min=0.0,
        help="Mindestdauer in Sekunden pro Eintrag.",
    ),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Erstellt einen lokalen Offline-HTML-Editor (oder JSON) zum Prüfen von Regel-Lücken."""
    cfg = _load_app_config(config)
    rules, _ = _load_app_rules(cfg.storage.rules_path, cfg.storage.rules_override_path)

    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=hours)

    try:
        with ActivityWatchClient(
            base_url=cfg.activitywatch.base_url,
            timeout_sec=cfg.activitywatch.timeout_sec,
        ) as client:
            _, win_events, afk_events, web_events = client.fetch_window_and_afk_and_web(
                start=start, end=end
            )
    except ActivityWatchError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    gaps = collect_gaps(
        window_events=win_events,
        afk_events=afk_events,
        web_events=web_events,
        rules_config=rules,
        person_id=cfg.identity.person_id,
        device_id=cfg.identity.device_id,
        os_type=cfg.identity.os_type,
        hours=hours,
        range_start=start,
        range_end=end,
        include_domains=include_domains,
        min_seconds=min_seconds,
    )

    ext = "html" if fmt == "html" else "json"
    out_path = out if out is not None else Path(f"gaps_review_{cfg.identity.device_id}.{ext}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "html":
        out_path.write_text(render_gaps_editor_html(gaps), encoding="utf-8")
    else:
        out_path.write_text(gaps.model_dump_json(indent=2) + "\n", encoding="utf-8")

    domain_note = f", {len(gaps.domains)} Domains" if include_domains else ""
    typer.echo(
        f"Regel-Lücken exportiert ({hours}h): {len(gaps.apps)} Apps{domain_note} -> {out_path}"
    )
    if fmt == "html":
        typer.echo(
            "Öffne die Datei lokal im Browser, wähle gewünschte Zuordnungen und "
            "speichere 'rules_proposal_*.json'."
        )


@app.command("merge-rules")
def merge_rules(
    target: Path = typer.Argument(
        ...,
        help="Ziel-Regeldatei (z. B. rules.local.json).",
    ),
    proposals: list[Path] = typer.Argument(
        ...,
        help="Eine oder mehrere Vorschlags-JSON-Dateien (z. B. rules_proposal_*.json).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Nur prüfen und anzeigen, ohne die Zieldatei zu ändern.",
    ),
) -> None:
    """Validiert und führt Regel-Vorschläge duplikatfrei in die zentrale Overlay-Datei ein."""
    try:
        summary = merge_proposal_files(target, proposals, dry_run=dry_run)
    except Exception as exc:
        typer.secho(f"FEHLER beim Zusammenführen: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    prefix = "[DRY-RUN] " if dry_run else ""
    typer.echo(
        f"{prefix}{summary.target_path}: {len(summary.added)} hinzugefügt, "
        f"{len(summary.skipped_duplicates)} Duplikate übersprungen, "
        f"{len(summary.conflicts)} Konflikte."
    )
    if summary.added:
        typer.echo("\nHinzugefügte Regeln:")
        for rule in summary.added:
            typer.echo(f"  + {rule.name} -> {rule.category} / {rule.app_label}")
    if summary.conflicts:
        typer.secho(
            "\nKonflikte (identischer Matcher, andere Zuordnung – nicht überschrieben):",
            fg=typer.colors.YELLOW,
        )
        for incoming, existing in summary.conflicts:
            typer.echo(
                f"  ! {incoming.name}: neu '{incoming.category} / {incoming.app_label}' "
                f"vs. vorhanden '{existing.category} / {existing.app_label}'"
            )
