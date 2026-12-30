"""Typer CLI for local ActivityWatch syncing, privacy reduction, reporting, and diagnostics."""

from __future__ import annotations

import json
import webbrowser
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import typer

from activity_tracker.aggregator import aggregate_slices, floor_to_slice
from activity_tracker.aw_client import ActivityWatchClient, ActivityWatchError
from activity_tracker.config import AppConfig, load_config, load_effective_rules
from activity_tracker.desktop import (
    ReviewGapsServer,
    install_schedule,
    install_shortcuts,
    uninstall_schedule,
)
from activity_tracker.gaps import collect_gaps, merge_proposal_files, render_gaps_editor_html
from activity_tracker.merger import merge_events
from activity_tracker.models import RulesConfig
from activity_tracker.reducer import PrivacyReducer
from activity_tracker.storage import ActivityStorage
from activity_tracker.sync_client import ServerSyncClient, ServerSyncError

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
    server_cache_path: Path | None = None,
) -> tuple[RulesConfig, bool]:
    if rules_path is not None and not rules_path.exists():
        typer.secho(
            f"Regeldatei nicht gefunden: {rules_path}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)
    try:
        return load_effective_rules(rules_path, override_path, server_cache_path)
    except Exception as exc:
        base_desc = str(rules_path) if rules_path is not None else "eingebaute Standard-Regeln"
        typer.secho(
            f"Fehler beim Laden der Regeln ({base_desc}"
            f"{f' / {override_path}' if override_path else ''}): {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1) from exc


def _require_server_config(cfg: AppConfig) -> tuple[str, str]:
    if not cfg.server.is_configured:
        typer.secho(
            "Server ist in config.toml nicht konfiguriert ([server] base_url & api_token fehlen).",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)
    assert cfg.server.base_url is not None and cfg.server.api_token is not None
    return cfg.server.base_url, cfg.server.api_token


def _run_local_sync(
    cfg: AppConfig,
    lookback_hours: int,
    replace_window: bool,
) -> tuple[int, int, int, int, int, int, int, str]:
    rules, _ = _load_app_rules(
        cfg.storage.rules_path,
        cfg.storage.rules_override_path,
        cfg.server.rules_cache_path,
    )
    reducer = PrivacyReducer(rules)

    slice_minutes = cfg.processing.slice_minutes
    end = datetime.now(timezone.utc)
    start = floor_to_slice(end - timedelta(hours=lookback_hours), slice_minutes=slice_minutes)

    with ActivityWatchClient(
        base_url=cfg.activitywatch.base_url,
        timeout_sec=cfg.activitywatch.timeout_sec,
    ) as client:
        discovered, win_events, afk_events, web_events = (
            client.fetch_window_and_afk_and_web(start=start, end=end)
        )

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
            deleted = 0
            written = storage.upsert_slices(slices)
            replace_note = ""

    total_sec = sum(s.active_sec for s in slices)
    return (
        len(win_events),
        len(afk_events),
        sum(len(v) for v in web_events.values()),
        written,
        deleted,
        total_sec,
        lookback_hours,
        replace_note,
    )


def _run_pull_rules(cfg: AppConfig) -> str:
    base_url, api_token = _require_server_config(cfg)
    with ServerSyncClient(
        base_url=base_url,
        api_token=api_token,
        timeout_sec=cfg.server.timeout_sec,
    ) as client:
        res = client.pull_rules(cfg.server.rules_cache_path)
    status_label = "aktualisiert" if res.updated else "unverändert (304)"
    return (
        f"Server-Regeln {status_label}: v{res.version}, {res.rules_count} Regeln -> {res.cache_path}"
    )


def _run_push_sync(
    cfg: AppConfig,
    lookback_hours: int,
    replace_window: bool,
) -> tuple[int, int]:
    base_url, api_token = _require_server_config(cfg)
    slice_minutes = cfg.processing.slice_minutes
    now_utc = datetime.now(timezone.utc)
    end = floor_to_slice(now_utc, slice_minutes=slice_minutes) + timedelta(minutes=slice_minutes)
    start = floor_to_slice(now_utc - timedelta(hours=lookback_hours), slice_minutes=slice_minutes)

    total_accepted = 0
    total_deleted = 0

    with ActivityStorage(cfg.storage.db_path) as storage, ServerSyncClient(
        base_url=base_url,
        api_token=api_token,
        timeout_sec=cfg.server.timeout_sec,
    ) as client:
        if replace_window:
            older_unsynced = storage.query_unsynced_slices(
                person_id=cfg.identity.person_id,
                device_id=cfg.identity.device_id,
                before=start,
            )
            if older_unsynced:
                older_res = client.push_batch(
                    person_id=cfg.identity.person_id,
                    device_id=cfg.identity.device_id,
                    slices=older_unsynced,
                    replace_window=False,
                )
                storage.mark_slices_synced(older_unsynced, older_res.synced_at)
                total_accepted += older_res.accepted

            window_slices = storage.query_slices(
                person_id=cfg.identity.person_id,
                device_id=cfg.identity.device_id,
                since=start,
                until=end - timedelta(seconds=1),
            )
            win_res = client.push_batch(
                person_id=cfg.identity.person_id,
                device_id=cfg.identity.device_id,
                slices=window_slices,
                replace_window=True,
                window_start=start,
                window_end=end,
            )
            storage.mark_window_synced(
                person_id=cfg.identity.person_id,
                device_id=cfg.identity.device_id,
                window_start=start,
                window_end=end,
                synced_at=win_res.synced_at,
            )
            total_accepted += win_res.accepted
            total_deleted += win_res.deleted
        else:
            unsynced = storage.query_unsynced_slices(
                person_id=cfg.identity.person_id,
                device_id=cfg.identity.device_id,
            )
            if unsynced:
                res = client.push_batch(
                    person_id=cfg.identity.person_id,
                    device_id=cfg.identity.device_id,
                    slices=unsynced,
                    replace_window=False,
                )
                storage.mark_slices_synced(unsynced, res.synced_at)
                total_accepted += res.accepted

    return total_accepted, total_deleted


@app.command("sync-local")
def sync_local(
    hours: int | None = typer.Option(
        None,
        "--hours",
        min=1,
        help="Lookback-Zeitraum in Stunden (Standard aus config.toml, 240h = 10 Tage).",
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
    lookback = hours if hours is not None else cfg.processing.lookback_hours
    try:
        win_n, afk_n, web_n, written, _deleted, total_sec, lb, replace_note = _run_local_sync(
            cfg, lookback_hours=lookback, replace_window=replace_window
        )
    except ActivityWatchError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(
        f"Sync abgeschlossen ({lb}h): "
        f"{win_n} Window-, {afk_n} AFK-, {web_n} Web-Events -> "
        f"{written} Slices{replace_note} ({_format_duration(total_sec)}) in {cfg.storage.db_path}"
    )


@app.command("pull-rules")
def pull_rules(
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Zentrales Familien-Regelwerk vom Server (mit ETag/304) in den lokalen Cache laden."""
    cfg = _load_app_config(config)
    try:
        typer.echo(_run_pull_rules(cfg))
    except ServerSyncError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc


@app.command("push-rules")
def push_rules(
    rules_file: Path = typer.Argument(
        Path("rules.local.json"),
        help="Lokale Regel-Overlay-Datei zum Hochladen (z. B. rules.local.json).",
    ),
    admin_token: str | None = typer.Option(
        None,
        "--admin-token",
        envvar="ACTIVITY_TRACKER_ADMIN_TOKEN",
        help="Admin-Token (Standard: [server].admin_token in config.toml oder Env).",
    ),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Validiert und lädt das zentrale Familien-Regelwerk per PUT /api/v1/rules auf den Server."""
    cfg = _load_app_config(config)
    if not cfg.server.base_url:
        typer.secho(
            "Server-URL fehlt in config.toml ([server] base_url).",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)
    effective_admin_token = (admin_token or cfg.server.admin_token or "").strip()
    if not effective_admin_token:
        typer.secho(
            "Admin-Token fehlt (--admin-token, ACTIVITY_TRACKER_ADMIN_TOKEN oder [server].admin_token in config.toml).",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)
    if not rules_file.exists():
        typer.secho(f"Regeldatei nicht gefunden: {rules_file}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    try:
        with ServerSyncClient(
            base_url=cfg.server.base_url,
            api_token=effective_admin_token,
            timeout_sec=cfg.server.timeout_sec,
        ) as client:
            res = client.push_rules(rules_file, admin_token=effective_admin_token)
    except Exception as exc:
        typer.secho(f"FEHLER beim Hochladen der Regeln: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    etag_note = f" (ETag: {res.etag})" if res.etag else ""
    typer.echo(
        f"Server-Regeln hochgeladen: v{res.version}, {res.rules_count} Regeln{etag_note}."
    )


@app.command("push-sync")
def push_sync(
    hours: int | None = typer.Option(
        None,
        "--hours",
        min=1,
        help="Fenster für --replace-window in Stunden (Standard aus config.toml, 240h = 10 Tage).",
    ),
    replace_window: bool = typer.Option(
        True,
        "--replace-window/--no-replace-window",
        help="Ersetzt das Lookback-Fenster atomar auf dem Server (empfohlen für nachträgliche Regel-Korrekturen).",
    ),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Reduzierte 5-Minuten-Slices sicher an den zentralen Server hochladen."""
    cfg = _load_app_config(config)
    lookback = hours if hours is not None else cfg.processing.lookback_hours
    try:
        accepted, deleted = _run_push_sync(
            cfg, lookback_hours=lookback, replace_window=replace_window
        )
    except ServerSyncError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    replace_note = f", ersetzt/gelöscht: {deleted}" if replace_window else ""
    typer.echo(
        f"Push-Sync abgeschlossen ({lookback}h): {accepted} Slices übertragen{replace_note}."
    )


@app.command("sync")
def sync_all(
    hours: int | None = typer.Option(
        None,
        "--hours",
        min=1,
        help="Lookback-Zeitraum in Stunden (Standard aus config.toml, 240h = 10 Tage).",
    ),
    no_pull_rules: bool = typer.Option(
        False,
        "--no-pull-rules",
        help="Zentrale Regeln vorher nicht vom Server abrufen.",
    ),
    no_push: bool = typer.Option(
        False,
        "--no-push",
        help="Ergebnisse nicht an den Server hochladen.",
    ),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Kombinierter Sync: pull-rules -> sync-local --replace-window -> push-sync (offline-fähig)."""
    cfg = _load_app_config(config)
    lookback = hours if hours is not None else cfg.processing.lookback_hours

    if cfg.server.is_configured and not no_pull_rules:
        try:
            typer.echo(_run_pull_rules(cfg))
        except ServerSyncError as exc:
            typer.secho(
                f"Warnung (offline): {exc} – fahre mit lokal gecachten Regeln fort.",
                fg=typer.colors.YELLOW,
            )

    try:
        win_n, afk_n, web_n, written, _deleted, total_sec, lb, replace_note = _run_local_sync(
            cfg, lookback_hours=lookback, replace_window=True
        )
    except ActivityWatchError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(
        f"Lokal-Sync abgeschlossen ({lb}h): "
        f"{win_n} Window-, {afk_n} AFK-, {web_n} Web-Events -> "
        f"{written} Slices{replace_note} ({_format_duration(total_sec)})"
    )

    if cfg.server.is_configured and not no_push:
        try:
            accepted, deleted = _run_push_sync(
                cfg, lookback_hours=lookback, replace_window=True
            )
            typer.echo(
                f"Push-Sync abgeschlossen ({lookback}h): {accepted} Slices übertragen, "
                f"ersetzt/gelöscht: {deleted}."
            )
        except ServerSyncError as exc:
            typer.secho(
                f"Warnung (offline): {exc} – Slices bleiben lokal für den nächsten Sync gespeichert.",
                fg=typer.colors.YELLOW,
            )
    elif not cfg.server.is_configured:
        typer.echo("Hinweis: Kein [server] in config.toml konfiguriert – nur lokal gespeichert.")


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
        cfg.server.rules_cache_path,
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
    layers: list[str] = [base_label]
    if cfg.server.rules_cache_path.exists():
        layers.append(f"Server-Cache {cfg.server.rules_cache_path}")
    if cfg.storage.rules_override_path is not None and cfg.storage.rules_override_path.exists():
        layers.append(f"Overlay {cfg.storage.rules_override_path}")
    if override_loaded:
        typer.echo(f"Regelwerk OK: {len(rules.rules)} Regeln ({' + '.join(layers)})")
    else:
        typer.echo(f"Regelwerk OK: {len(rules.rules)} Regeln aus {base_label}")
    typer.echo(f"ActivityWatch URL: {cfg.activitywatch.base_url}")
    if cfg.server.is_configured:
        typer.echo(f"Server URL:        {cfg.server.base_url} (Token gesetzt)")
    else:
        typer.echo("Server URL:        (nicht konfiguriert – nur lokal)")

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
    rules, _ = _load_app_rules(
        cfg.storage.rules_path,
        cfg.storage.rules_override_path,
        cfg.server.rules_cache_path,
    )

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
        out_path.write_text(
            render_gaps_editor_html(gaps, server_portal_url=cfg.server.base_url),
            encoding="utf-8",
        )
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


@app.command("review-gaps")
def review_gaps(
    hours: int | None = typer.Option(
        None,
        "--hours",
        min=1,
        help="Prüfzeitraum in Stunden (Standard aus config.toml, 240h = 10 Tage).",
    ),
    include_domains: bool = typer.Option(
        False,
        "--include-domains/--no-include-domains",
        help="Opt-in: Zeigt zusätzlich Top-Domains aus 'Browsing / Browser' (nur Hostnamen, ohne private Fenster).",
    ),
    min_seconds: float = typer.Option(
        10.0,
        "--min-seconds",
        min=0.0,
        help="Mindestdauer in Sekunden pro Eintrag.",
    ),
    no_pull_rules: bool = typer.Option(
        False,
        "--no-pull-rules",
        help="Aktuelle Server-Regeln vorher nicht abrufen.",
    ),
    no_open: bool = typer.Option(
        False,
        "--no-open",
        help="Browser nicht automatisch öffnen (nur URL ausgeben).",
    ),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Öffnet den lokalen Lücken-Editor im Browser mit direktem 'An Server senden'-Button."""
    cfg = _load_app_config(config)
    lookback = hours if hours is not None else cfg.processing.lookback_hours

    if cfg.server.is_configured and not no_pull_rules:
        try:
            typer.echo(_run_pull_rules(cfg))
        except ServerSyncError as exc:
            typer.secho(
                f"Warnung (offline): {exc} – fahre mit lokal gecachten Regeln fort.",
                fg=typer.colors.YELLOW,
            )

    rules, _ = _load_app_rules(
        cfg.storage.rules_path,
        cfg.storage.rules_override_path,
        cfg.server.rules_cache_path,
    )

    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=lookback)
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
        hours=lookback,
        range_start=start,
        range_end=end,
        include_domains=include_domains,
        min_seconds=min_seconds,
    )

    submit_cb = None
    if cfg.server.is_configured:
        base_url = cfg.server.base_url
        api_token = cfg.server.api_token
        assert base_url is not None and api_token is not None

        def _submit_to_server(payload: dict[str, object], note: str) -> dict[str, object]:
            with ServerSyncClient(
                base_url=base_url,
                api_token=api_token,
                timeout_sec=cfg.server.timeout_sec,
            ) as sync_client:
                res = sync_client.submit_proposal(payload, note=note)
            return {
                "id": res.id,
                "person_id": res.person_id,
                "device_id": res.device_id,
                "rules_count": res.rules_count,
                "status": res.status,
            }

        submit_cb = _submit_to_server

    server = ReviewGapsServer(
        gaps,
        submit_callback=submit_cb,
        server_portal_url=cfg.server.base_url,
    )
    url = server.start()
    typer.echo(
        f"Lokaler Regel-Lücken-Editor gestartet ({lookback}h, {len(gaps.apps)} Apps): {url}"
    )
    if not cfg.server.is_configured:
        typer.secho(
            "Hinweis: Kein [server] in config.toml konfiguriert – nur lokaler JSON-Download aktiv.",
            fg=typer.colors.YELLOW,
        )
    typer.echo("Zum Beenden im Browser auf 'Fertig / Beenden' klicken oder Strg+C drücken.")
    if not no_open:
        webbrowser.open(url)
    try:
        server.wait()
    finally:
        server.stop()


@app.command("submit-proposal")
def submit_proposal(
    proposal_file: Path = typer.Argument(
        ...,
        help="Pfad zur gespeicherten rules_proposal_*.json Datei.",
    ),
    note: str = typer.Option(
        "",
        "--note",
        help="Optionale kurze Notiz für den Admin.",
    ),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Sendet eine gespeicherte Regel-Vorschlags-Datei per Gerätetoken an den Server."""
    cfg = _load_app_config(config)
    base_url, api_token = _require_server_config(cfg)
    if not proposal_file.exists():
        typer.secho(f"Vorschlagsdatei nicht gefunden: {proposal_file}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    try:
        payload = json.loads(proposal_file.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("JSON-Objekt erwartet.")
        with ServerSyncClient(
            base_url=base_url,
            api_token=api_token,
            timeout_sec=cfg.server.timeout_sec,
        ) as client:
            res = client.submit_proposal(payload, note=note)
    except Exception as exc:
        typer.secho(f"FEHLER beim Einreichen: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(
        f"Vorschlag eingereicht: {res.id} ({res.person_id} / {res.device_id}, {res.rules_count} Regeln)."
    )


@app.command("setup-schedule")
def setup_schedule(
    interval_minutes: int = typer.Option(
        60,
        "--interval-minutes",
        min=5,
        help="Intervall in Minuten für den Hintergrund-Sync.",
    ),
    login_delay_minutes: int = typer.Option(
        5,
        "--login-delay-minutes",
        min=0,
        help="Startverzögerung nach dem Login in Minuten (Windows / Linux).",
    ),
    uninstall: bool = typer.Option(
        False,
        "--uninstall",
        help="Entfernt den eingerichteten Hintergrund-Sync wieder.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Nur anzeigen, keine Dateien oder System-Tasks ändern.",
    ),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Richtet den automatischen Hintergrund-Sync ein (Windows Task / macOS LaunchAgent / systemd)."""
    cfg = _load_app_config(config)
    if uninstall:
        res = uninstall_schedule(
            config,
            device_id=cfg.identity.device_id,
            os_type=cfg.identity.os_type,
            dry_run=dry_run,
        )
    else:
        res = install_schedule(
            config,
            device_id=cfg.identity.device_id,
            os_type=cfg.identity.os_type,
            interval_minutes=interval_minutes,
            login_delay_minutes=login_delay_minutes,
            dry_run=dry_run,
        )
    prefix = "[DRY-RUN] " if dry_run else ""
    typer.echo(f"{prefix}{res.description}")
    for f in res.files:
        typer.echo(f"  - {f}")


@app.command("setup-shortcuts")
def setup_shortcuts(
    desktop_dir: Path | None = typer.Option(
        None,
        "--desktop-dir",
        help="Zielordner für die Verknüpfungen (Standard: ~/Desktop).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Nur anzeigen, keine Dateien erstellen.",
    ),
    config: Path = typer.Option(
        Path("config.toml"),
        "--config",
        "-c",
        help="Pfad zur config.toml.",
    ),
) -> None:
    """Erstellt 2 Desktop-Links mit Icons: 'PC-Zeit Sync' und 'Regeln pruefen'."""
    cfg = _load_app_config(config)
    paths = install_shortcuts(
        config,
        os_type=cfg.identity.os_type,
        desktop_dir=desktop_dir,
        dry_run=dry_run,
    )
    prefix = "[DRY-RUN] " if dry_run else ""
    typer.echo(f"{prefix}Desktop-Verknüpfungen eingerichtet:")
    for p in paths:
        typer.echo(f"  - {p}")
