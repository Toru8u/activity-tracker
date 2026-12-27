"""Gap collection, rule suggestions, offline HTML/JS review editor, and rule merging."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from activity_tracker.config import load_rules
from activity_tracker.merger import (
    _EventCursor,
    _is_private_browsing_title,
    _select_web_event,
    clamp_bucket_events,
)
from activity_tracker.models import RawEvent, Rule, RulesConfig
from activity_tracker.reducer import PrivacyReducer, extract_domain, sanitize_app_name

_DEFAULT_CATEGORIES = (
    "Entwicklung",
    "Produktivität",
    "Kommunikation",
    "Gaming",
    "Unterhaltung",
    "News",
    "Shopping",
    "System",
    "Browsing",
    "Sonstiges",
)

_APP_KEYWORD_SUGGESTIONS: tuple[tuple[tuple[str, ...], str, str, bool, str], ...] = (
    (
        (
            "xcode",
            "intellij",
            "pycharm",
            "webstorm",
            "cursor",
            "zed",
            "neovim",
            "docker",
            "postman",
            "dbeaver",
            "warp",
            "ghostty",
        ),
        "Entwicklung",
        "Dev-Tools",
        False,
        "Dev-Tool erkannt",
    ),
    (
        ("messages", "facetime", "zoom", "webex", "mattermost", "outlook", "betterbird"),
        "Kommunikation",
        "Messaging/Mail",
        False,
        "Kommunikation erkannt",
    ),
    (
        (
            "agent",
            "helper",
            "daemon",
            "updater",
            "installer",
            "auth",
            "security",
            "notification",
            "spotlight",
            "raycast",
            "keepass",
            "1password",
        ),
        "System",
        "System",
        False,
        "System-Prozess erkannt",
    ),
    (
        ("heroic", "lutris", "gog", "battle.net", "ubisoft", "ea app", "prism", "curseforge"),
        "Gaming",
        "Launcher",
        False,
        "Gaming-Launcher erkannt",
    ),
    (
        (
            "gta",
            "witcher",
            "cyberpunk",
            "factorio",
            "satisfactory",
            "stardew",
            "terraria",
            "valorant",
            "leagueoflegends",
            "cs2",
            "dota",
            "overwatch",
            "diablo",
            "skyrim",
            "fallout",
            "palworld",
            "helldivers",
            "roblox",
        ),
        "Gaming",
        "Game",
        True,
        "Spiel erkannt (ignore_afk empfohlen)",
    ),
    (
        (
            "fotos",
            "photos",
            "spotify",
            "music",
            "musik",
            "vlc",
            "iina",
            "mpv",
            "plex",
            "jellyfin",
            "obs",
            "audacity",
            "gimp",
            "blender",
        ),
        "Unterhaltung",
        "Medien",
        False,
        "Medien-/Unterhaltungs-App erkannt",
    ),
    (
        (
            "word",
            "excel",
            "powerpoint",
            "craft",
            "bear",
            "goodnotes",
            "freeform",
            "kalender",
            "calendar",
            "rechner",
            "calculator",
            "wo ist",
        ),
        "Produktivität",
        "Produktivität",
        False,
        "Produktivitäts-App erkannt",
    ),
)

_DOMAIN_DEV_KEYWORDS = ("docs.", "wiki", "npmjs.", "pypi.", "developer.mozilla.", "mdn")
_DOMAIN_VIDEO_KEYWORDS = ("twitch.", "vimeo.", "disney", "arte.tv", "joyn.", "rtlplus.")
_DOMAIN_MUSIC_KEYWORDS = ("spotify.", "soundcloud.", "music.apple.", "bandcamp.")


class AppGap(BaseModel):
    """Aggregated unmatched desktop app with heuristic classification suggestion."""

    app: str
    not_afk_sec: float = 0.0
    afk_sec: float = 0.0
    total_sec: float = 0.0
    suggested_category: str = ""
    suggested_label: str = ""
    suggested_ignore_afk: bool = False
    hint: str = ""
    suggested_regex: str


class DomainGap(BaseModel):
    """Aggregated unmatched browser domain (hostname only) with suggestion."""

    domain: str
    not_afk_sec: float = 0.0
    afk_audible_sec: float = 0.0
    afk_silent_sec: float = 0.0
    total_sec: float = 0.0
    suggested_category: str = ""
    suggested_label: str = ""
    suggested_audible: bool = False
    hint: str = ""
    suggested_regex: str


class GapsReport(BaseModel):
    """Privacy-reduced gap summary used to feed the offline HTML/JS review editor."""

    generated_at: str
    person_id: str
    device_id: str
    os_type: str
    hours: int
    include_domains: bool = False
    available_categories: list[str] = Field(default_factory=list)
    apps: list[AppGap] = Field(default_factory=list)
    domains: list[DomainGap] = Field(default_factory=list)


@dataclass
class MergeSummary:
    """Outcome of merging one or more proposal rule files into a target JSON file."""

    target_path: Path
    added: list[Rule]
    skipped_duplicates: list[Rule]
    conflicts: list[tuple[Rule, Rule]]


def suggest_app_rule(app_name: str, not_afk_sec: float, afk_sec: float) -> tuple[str, str, bool, str]:
    """Return (category, app_label, ignore_afk, hint) heuristic suggestion for an app."""
    lowered = app_name.lower()
    for keywords, category, label, ignore_afk, hint in _APP_KEYWORD_SUGGESTIONS:
        if any(kw in lowered for kw in keywords):
            suggested_label = app_name if category == "Gaming" else label
            return category, suggested_label, ignore_afk, hint

    if afk_sec >= 120.0 and afk_sec > not_afk_sec * 2.0:
        return "Gaming", app_name, True, "Hoher AFK-Anteil (z. B. Gamepad-Spiel)"

    return "", app_name, False, ""


def suggest_domain_rule(
    domain: str,
    not_afk_sec: float,
    afk_audible_sec: float,
) -> tuple[str, str, bool, str]:
    """Return (category, app_label, audible_only, hint) heuristic suggestion for a domain."""
    lowered = domain.lower()
    if afk_audible_sec >= 60.0 and afk_audible_sec >= not_afk_sec * 0.25:
        return "Unterhaltung", "Streaming", True, "Audio bei AFK (Streaming)"
    if any(kw in lowered for kw in _DOMAIN_VIDEO_KEYWORDS):
        return "Unterhaltung", "Streaming", False, "Video-/Streaming-Domain erkannt"
    if any(kw in lowered for kw in _DOMAIN_MUSIC_KEYWORDS):
        return "Unterhaltung", "Musik", False, "Musik-Domain erkannt"
    if any(kw in lowered for kw in _DOMAIN_DEV_KEYWORDS):
        return "Entwicklung", "Dev-Web", False, "Entwickler-/Doku-Domain erkannt"
    return "", "", False, ""


def _build_available_categories(rules_config: RulesConfig) -> list[str]:
    categories: list[str] = []
    seen: set[str] = set()
    for cat in [*_DEFAULT_CATEGORIES, *(r.category for r in rules_config.rules)]:
        cleaned = cat.strip()
        if cleaned and cleaned.lower() not in seen:
            categories.append(cleaned)
            seen.add(cleaned.lower())
    return categories


def collect_gaps(
    window_events: Sequence[RawEvent],
    afk_events: Sequence[RawEvent],
    web_events: Sequence[RawEvent] | Mapping[str, Sequence[RawEvent]],
    rules_config: RulesConfig,
    *,
    person_id: str,
    device_id: str,
    os_type: str,
    hours: int,
    range_start: datetime | None = None,
    range_end: datetime | None = None,
    include_domains: bool = False,
    min_seconds: float = 10.0,
) -> GapsReport:
    """Collect unmatched apps (and optionally Browser-Fallback hostnames) with suggestions."""
    reducer = PrivacyReducer(rules_config)
    clean_window = clamp_bucket_events(window_events, range_start, range_end)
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

    app_stats: dict[str, dict[str, float]] = defaultdict(lambda: {"not_afk": 0.0, "afk": 0.0})
    domain_stats: dict[str, dict[str, float]] = defaultdict(
        lambda: {"not_afk": 0.0, "afk_audible": 0.0, "afk_silent": 0.0}
    )

    if clean_window:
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
        win_cursor = _EventCursor(clean_window)
        afk_cursor = _EventCursor(clean_afk)
        web_cursors = {
            bucket_id: _EventCursor(evs)
            for bucket_id, evs in clean_web_streams.items()
            if evs
        }

        for idx in range(len(sorted_points) - 1):
            t0 = sorted_points[idx]
            t1 = sorted_points[idx + 1]
            dur = (t1 - t0).total_seconds()
            if dur <= 0.0:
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

            if cls.matched_rule is None and not cls.is_browser:
                clean_name = sanitize_app_name(window_app) or "unknown"
                bucket = app_stats[clean_name]
                if afk_status == "not-afk":
                    bucket["not_afk"] += dur
                else:
                    bucket["afk"] += dur
            elif (
                include_domains
                and cls.is_browser
                and cls.category == "Browsing"
                and cls.app_label == "Browser"
                and url is not None
            ):
                domain = extract_domain(url)
                if domain:
                    dbucket = domain_stats[domain]
                    if afk_status == "not-afk":
                        dbucket["not_afk"] += dur
                    elif audible:
                        dbucket["afk_audible"] += dur
                    else:
                        dbucket["afk_silent"] += dur

    apps: list[AppGap] = []
    for app_name, stats in app_stats.items():
        not_afk = round(stats["not_afk"], 1)
        afk = round(stats["afk"], 1)
        total = round(not_afk + afk, 1)
        if total < min_seconds:
            continue
        cat, label, ignore_afk, hint = suggest_app_rule(app_name, not_afk, afk)
        apps.append(
            AppGap(
                app=app_name,
                not_afk_sec=not_afk,
                afk_sec=afk,
                total_sec=total,
                suggested_category=cat,
                suggested_label=label,
                suggested_ignore_afk=ignore_afk,
                hint=hint,
                suggested_regex=f"(?i)^{re.escape(app_name)}(\\.exe)?$",
            )
        )
    apps.sort(key=lambda item: (-item.total_sec, item.app.lower()))

    domains: list[DomainGap] = []
    if include_domains:
        for domain, stats in domain_stats.items():
            not_afk = round(stats["not_afk"], 1)
            afk_audible = round(stats["afk_audible"], 1)
            afk_silent = round(stats["afk_silent"], 1)
            effective_total = round(not_afk + afk_audible, 1)
            if effective_total < min_seconds:
                continue
            cat, label, audible_only, hint = suggest_domain_rule(domain, not_afk, afk_audible)
            domains.append(
                DomainGap(
                    domain=domain,
                    not_afk_sec=not_afk,
                    afk_audible_sec=afk_audible,
                    afk_silent_sec=afk_silent,
                    total_sec=effective_total,
                    suggested_category=cat,
                    suggested_label=label,
                    suggested_audible=audible_only,
                    hint=hint,
                    suggested_regex=f"(^|\\.){re.escape(domain)}$",
                )
            )
        domains.sort(key=lambda item: (-item.total_sec, item.domain))

    return GapsReport(
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        person_id=person_id,
        device_id=device_id,
        os_type=os_type,
        hours=hours,
        include_domains=include_domains,
        available_categories=_build_available_categories(rules_config),
        apps=apps,
        domains=domains,
    )


def render_gaps_editor_html(
    report: GapsReport,
    *,
    submit_url: str | None = None,
    close_url: str | None = None,
    submit_csrf_token: str | None = None,
    server_portal_url: str | None = None,
) -> str:
    """Render a standalone local HTML/JS rule-review editor.

    Never embeds any server api_token. When `submit_url` is given (used by the
    ephemeral loopback `review-gaps` server), a direct-submit button forwards
    only the user-selected rules using the local CSRF token.
    """
    embedded_json = report.model_dump_json().replace("</", "<\\/")
    editor_config = {
        "submit_url": submit_url,
        "close_url": close_url,
        "submit_csrf_token": submit_csrf_token,
        "server_portal_url": server_portal_url,
    }
    config_json = json.dumps(editor_config, ensure_ascii=False).replace("</", "<\\/")
    return (
        _HTML_EDITOR_TEMPLATE
        .replace("__GAPS_DATA_JSON__", embedded_json)
        .replace("__EDITOR_CONFIG_JSON__", config_json)
    )


def _match_signature(rule: Rule) -> tuple[tuple[str, object], ...]:
    return tuple(sorted(rule.match.model_dump(exclude_none=True).items()))


def _rule_outcome_signature(rule: Rule) -> tuple[object, ...]:
    return (
        rule.category,
        rule.app_label,
        rule.ignore_afk,
        rule.use_sanitized_app_name,
        rule.app_label_from,
    )


def merge_proposal_files(
    target_path: Path,
    proposal_paths: Sequence[Path],
    *,
    dry_run: bool = False,
) -> MergeSummary:
    """Validate and merge one or more proposal rule JSON files into target_path."""
    if not proposal_paths:
        raise ValueError("Mindestens eine Vorschlags-Datei angeben.")

    raw_target: dict[str, object] = {}
    if target_path.exists():
        raw_loaded = json.loads(target_path.read_text(encoding="utf-8"))
        if not isinstance(raw_loaded, dict):
            raise ValueError(f"Ziel-Regeldatei muss ein JSON-Objekt sein: {target_path}")
        raw_target = raw_loaded
        target_cfg = RulesConfig.model_validate(raw_target)
    else:
        target_cfg = RulesConfig(version=1, rules=[])

    # Validate existing target regexes upfront.
    PrivacyReducer(target_cfg)

    existing_rules: list[Rule] = list(target_cfg.rules)
    by_match: dict[tuple[tuple[str, object], ...], list[Rule]] = defaultdict(list)
    for r in existing_rules:
        by_match[_match_signature(r)].append(r)

    added: list[Rule] = []
    skipped_duplicates: list[Rule] = []
    conflicts: list[tuple[Rule, Rule]] = []
    max_version = target_cfg.version

    for proposal_path in proposal_paths:
        proposal_cfg = load_rules(proposal_path)
        PrivacyReducer(proposal_cfg)
        max_version = max(max_version, proposal_cfg.version)

        for rule in proposal_cfg.rules:
            sig = _match_signature(rule)
            same_match = by_match.get(sig, [])
            if any(_rule_outcome_signature(old) == _rule_outcome_signature(rule) for old in same_match):
                skipped_duplicates.append(rule)
                continue
            if same_match:
                conflicts.append((rule, same_match[0]))
                continue
            existing_rules.append(rule)
            by_match[sig].append(rule)
            added.append(rule)

    if not dry_run and (added or not target_path.exists()):
        output_payload: dict[str, object] = {
            "version": max_version,
        }
        if "browsers" in raw_target:
            output_payload["browsers"] = raw_target["browsers"]
        if "ignore_apps" in raw_target:
            output_payload["ignore_apps"] = raw_target["ignore_apps"]
        output_payload["rules"] = [r.model_dump(exclude_none=True) for r in existing_rules]
        if "fallback" in raw_target:
            output_payload["fallback"] = raw_target["fallback"]

        # Re-validate combined output before touching disk.
        merged_cfg = RulesConfig.model_validate(output_payload)
        PrivacyReducer(merged_cfg)

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(
            json.dumps(output_payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return MergeSummary(
        target_path=target_path,
        added=added,
        skipped_duplicates=skipped_duplicates,
        conflicts=conflicts,
    )


_HTML_EDITOR_TEMPLATE = """<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>Activity Tracker – Regel-Lücken prüfen</title>
  <style>
    :root {
      --bg-light: #f6f7f9;
      --surface-light: #ffffff;
      --surface-alt-light: #eef1f5;
      --text-light: #161b22;
      --muted-light: #52606d;
      --border-light: #d0d7de;
      --accent-light: #0969da;
      --accent-text-light: #ffffff;
      --hint-bg-light: #ddf4ff;
      --hint-text-light: #0550ae;
      --notice-bg-light: #fff8c5;
      --notice-border-light: #d4a72c;

      --bg-dark: #0d1117;
      --surface-dark: #161b22;
      --surface-alt-dark: #21262d;
      --text-dark: #e6edf3;
      --muted-dark: #9da7b3;
      --border-dark: #30363d;
      --accent-dark: #58a6ff;
      --accent-text-dark: #0d1117;
      --hint-bg-dark: #1c2e4a;
      --hint-text-dark: #a5d6ff;
      --notice-bg-dark: #2c230f;
      --notice-border-dark: #9e6a03;

      --bg: var(--bg-light);
      --surface: var(--surface-light);
      --surface-alt: var(--surface-alt-light);
      --text: var(--text-light);
      --muted: var(--muted-light);
      --border: var(--border-light);
      --accent: var(--accent-light);
      --accent-text: var(--accent-text-light);
      --hint-bg: var(--hint-bg-light);
      --hint-text: var(--hint-text-light);
      --notice-bg: var(--notice-bg-light);
      --notice-border: var(--notice-border-light);

      color-scheme: light dark;
      accent-color: var(--accent);
    }

    @media (prefers-color-scheme: dark) {
      :root {
        --bg: var(--bg-dark);
        --surface: var(--surface-dark);
        --surface-alt: var(--surface-alt-dark);
        --text: var(--text-dark);
        --muted: var(--muted-dark);
        --border: var(--border-dark);
        --accent: var(--accent-dark);
        --accent-text: var(--accent-text-dark);
        --hint-bg: var(--hint-bg-dark);
        --hint-text: var(--hint-text-dark);
        --notice-bg: var(--notice-bg-dark);
        --notice-border: var(--notice-border-dark);
      }
    }

    @supports (color: light-dark(white, black)) {
      :root {
        --bg: light-dark(var(--bg-light), var(--bg-dark));
        --surface: light-dark(var(--surface-light), var(--surface-dark));
        --surface-alt: light-dark(var(--surface-alt-light), var(--surface-alt-dark));
        --text: light-dark(var(--text-light), var(--text-dark));
        --muted: light-dark(var(--muted-light), var(--muted-dark));
        --border: light-dark(var(--border-light), var(--border-dark));
        --accent: light-dark(var(--accent-light), var(--accent-dark));
        --accent-text: light-dark(var(--accent-text-light), var(--accent-text-dark));
        --hint-bg: light-dark(var(--hint-bg-light), var(--hint-bg-dark));
        --hint-text: light-dark(var(--hint-text-light), var(--hint-text-dark));
        --notice-bg: light-dark(var(--notice-bg-light), var(--notice-bg-dark));
        --notice-border: light-dark(var(--notice-border-light), var(--notice-border-dark));
      }
    }

    * { box-sizing: border-box; }

    body {
      margin: 0;
      padding: 1.5rem;
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }

    main {
      max-inline-size: 1200px;
      margin-inline: auto;
      display: grid;
      gap: 1.25rem;
    }

    header h1 {
      margin: 0 0 0.25rem 0;
      font-size: 1.45rem;
    }

    .meta {
      margin: 0;
      color: var(--muted);
      font-size: 0.92rem;
    }

    .notice {
      background: var(--notice-bg);
      border: 1px solid var(--notice-border);
      border-radius: 8px;
      padding: 0.75rem 1rem;
      font-size: 0.92rem;
    }

    .toolbar {
      display: flex;
      flex-wrap: wrap;
      gap: 0.6rem;
      align-items: center;
    }

    button {
      font: inherit;
      font-size: 0.9rem;
      padding: 0.45rem 0.85rem;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      cursor: pointer;
    }

    button.primary {
      background: var(--accent);
      color: var(--accent-text);
      border-color: var(--accent);
      font-weight: 600;
    }

    button:focus-visible,
    input:focus-visible,
    select:focus-visible,
    summary:focus-visible {
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }

    .status {
      color: var(--muted);
      font-size: 0.88rem;
      margin-inline-start: auto;
    }

    section.card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 1rem;
      display: grid;
      gap: 0.75rem;
    }

    section.card h2 {
      margin: 0;
      font-size: 1.1rem;
    }

    .empty {
      color: var(--muted);
      font-style: italic;
      margin: 0.25rem 0;
    }

    .table-wrapper {
      overflow: auto;
      max-inline-size: 100%;
      container-type: inline-size;
    }

    table {
      inline-size: 100%;
      border-collapse: separate;
      border-spacing: 0;
      font-size: 0.9rem;
    }

    thead {
      position: sticky;
      inset-block-start: 0;
      z-index: 1;
      background: var(--surface-alt);
    }

    th, td {
      padding: 0.55rem 0.6rem;
      border-block-end: 1px solid var(--border);
      text-align: start;
      vertical-align: top;
    }

    tbody tr th {
      font-weight: 600;
      min-inline-size: 10rem;
    }

    .dur {
      font-size: 0.82rem;
      color: var(--muted);
      margin-block-start: 0.15rem;
      font-weight: 400;
    }

    .hint {
      display: inline-block;
      margin-block-start: 0.25rem;
      padding: 0.12rem 0.45rem;
      border-radius: 999px;
      font-size: 0.76rem;
      font-weight: 500;
      background: var(--hint-bg);
      color: var(--hint-text);
    }

    input[type="text"],
    select {
      font: inherit;
      font-size: 0.88rem;
      padding: 0.35rem 0.45rem;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      inline-size: 100%;
    }

    input[type="text"].custom-cat {
      margin-block-start: 0.3rem;
    }

    input[type="text"].regex-input {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.8rem;
    }

    input[type="checkbox"] {
      inline-size: 1.05rem;
      block-size: 1.05rem;
      cursor: pointer;
    }

    .flag-label {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      font-size: 0.85rem;
      white-space: nowrap;
    }

    details pre {
      margin: 0.75rem 0 0 0;
      padding: 0.85rem;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--surface-alt);
      overflow-x: auto;
      font-size: 0.82rem;
      max-block-size: 360px;
    }

    summary {
      cursor: pointer;
      font-weight: 600;
      font-size: 0.92rem;
    }

    .submit-bar {
      display: flex;
      flex-wrap: wrap;
      gap: 0.65rem;
      align-items: end;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 0.85rem 1rem;
    }

    .submit-bar .field {
      flex: 1 1 260px;
      display: flex;
      flex-direction: column;
      gap: 0.25rem;
    }

    .submit-bar label {
      font-size: 0.85rem;
      font-weight: 600;
    }

    .feedback {
      border-radius: 8px;
      padding: 0.7rem 0.95rem;
      font-size: 0.9rem;
      border: 1px solid var(--border);
      background: var(--surface-alt);
    }

    .feedback.ok {
      border-color: #1a7f37;
      background: #dafbe1;
      color: #116329;
    }

    .feedback.err {
      border-color: #cf222e;
      background: #ffebe9;
      color: #82071e;
    }

    @media (prefers-color-scheme: dark) {
      .feedback.ok {
        border-color: #3fb950;
        background: #12261e;
        color: #7ee787;
      }

      .feedback.err {
        border-color: #f85149;
        background: #301719;
        color: #ffa198;
      }
    }

    .portal-hint {
      margin: 0;
      font-size: 0.86rem;
      color: var(--muted);
    }

    .portal-hint a {
      color: var(--accent);
    }

    @container (width < 720px) {
      table, thead, tbody, tr, th, td {
        display: block;
      }

      thead {
        display: none;
      }

      tbody tr {
        margin-block-end: 0.9rem;
        border: 1px solid var(--border);
        border-radius: 8px;
        overflow: hidden;
      }

      tbody th {
        background: var(--surface-alt);
      }

      td {
        border-block-end: 1px solid var(--border);
      }

      td:last-child {
        border-block-end: none;
      }

      td[data-label]::before {
        content: attr(data-label) ": ";
        font-weight: 600;
        color: var(--muted);
        display: block;
        margin-block-end: 0.2rem;
      }
    }
  </style>
</head>
<body>
  <main>
    <header>
      <h1>Activity Tracker – Regel-Lücken prüfen</h1>
      <p class="meta" id="meta-line"></p>
    </header>

    <div class="notice" id="privacy-notice">
      <strong>100 % lokal &amp; privat:</strong> Diese Seite läuft lokal auf deinem Rechner und sendet nichts automatisch.
      Nur angehakte Zeilen mit Kategorie landen in der exportierten <code>rules_proposal_*.json</code> bzw. beim Klick auf
      „Direkt an Server senden“. Fenstertitel und URL-Pfade sind hier nicht enthalten.
    </div>

    <div class="submit-bar" id="server-submit-bar" hidden>
      <div class="field">
        <label for="proposal-note">Notiz für Admin (optional)</label>
        <input type="text" id="proposal-note" maxlength="300" placeholder="z. B. Neue Spiele / Tools vom Wochenende">
      </div>
      <button type="button" class="primary" id="btn-submit-server">Direkt an Server senden</button>
      <button type="button" id="btn-close-server" hidden>Fertig / Beenden</button>
    </div>

    <div class="feedback" id="submit-feedback" role="status" aria-live="polite" hidden></div>

    <div class="toolbar">
      <button type="button" id="btn-select-suggested">Alle mit Vorschlag wählen</button>
      <button type="button" id="btn-select-none">Keine wählen</button>
      <button type="button" class="primary" id="btn-download">Regel-Vorschlag speichern (JSON)</button>
      <button type="button" id="btn-copy">JSON kopieren</button>
      <span class="status" id="status-line" aria-live="polite"></span>
    </div>

    <p class="portal-hint" id="portal-hint" hidden>
      Alternativ: <a id="portal-upload-link" href="#">Gespeicherte JSON-Datei auf dem Server hochladen</a>
    </p>

    <section class="card">
      <h2 id="apps-heading">Nicht zugeordnete Apps</h2>
      <div id="apps-container"></div>
    </section>

    <section class="card" id="domains-section" hidden>
      <h2 id="domains-heading">Top-Domains aus „Browsing / Browser“ (Opt-in)</h2>
      <div id="domains-container"></div>
    </section>

    <section class="card">
      <details id="preview-details">
        <summary>Live-Vorschau der Export-Datei (Zielformat rules.local.json)</summary>
        <pre id="json-preview"></pre>
      </details>
    </section>
  </main>

  <script id="gaps-data" type="application/json">__GAPS_DATA_JSON__</script>
  <script id="editor-config" type="application/json">__EDITOR_CONFIG_JSON__</script>
  <script>
    (function () {
      const dataEl = document.getElementById("gaps-data");
      const cfgEl = document.getElementById("editor-config");
      const report = JSON.parse(dataEl.textContent || "{}");
      const editorCfg = JSON.parse(cfgEl.textContent || "{}");
      const categories = report.available_categories || [];
      const rowStates = [];

      function fmtDur(sec) {
        const total = Math.max(0, Math.round(sec || 0));
        const m = Math.floor(total / 60);
        const s = total % 60;
        const h = Math.floor(m / 60);
        const rm = m % 60;
        if (h > 0) return h + "h " + String(rm).padStart(2, "0") + "m";
        if (m > 0) return m + "m " + String(s).padStart(2, "0") + "s";
        return s + "s";
      }

      document.getElementById("meta-line").textContent =
        "Person: " + report.person_id +
        " · Gerät: " + report.device_id +
        " · OS: " + report.os_type +
        " · Zeitraum: letzte " + report.hours + "h" +
        " · Erzeugt: " + report.generated_at;

      function createCategorySelect(initialCategory, onChange) {
        const wrap = document.createElement("div");
        const sel = document.createElement("select");
        const emptyOpt = document.createElement("option");
        emptyOpt.value = "";
        emptyOpt.textContent = "— ignorieren / überspringen —";
        sel.appendChild(emptyOpt);

        const known = new Set(categories);
        if (initialCategory && !known.has(initialCategory)) {
          categories.push(initialCategory);
        }
        categories.forEach((cat) => {
          const opt = document.createElement("option");
          opt.value = cat;
          opt.textContent = cat;
          sel.appendChild(opt);
        });
        const customOpt = document.createElement("option");
        customOpt.value = "__custom__";
        customOpt.textContent = "+ Eigene Kategorie...";
        sel.appendChild(customOpt);

        const customInput = document.createElement("input");
        customInput.type = "text";
        customInput.className = "custom-cat";
        customInput.placeholder = "Eigener Kategoriename";
        customInput.hidden = true;

        sel.value = initialCategory || "";
        sel.addEventListener("change", () => {
          customInput.hidden = sel.value !== "__custom__";
          onChange();
        });
        customInput.addEventListener("input", onChange);

        wrap.appendChild(sel);
        wrap.appendChild(customInput);

        return {
          el: wrap,
          getValue: () => (sel.value === "__custom__" ? customInput.value.trim() : sel.value.trim()),
        };
      }

      function renderSection(containerId, captionId, items, kind) {
        const container = document.getElementById(containerId);
        if (!items || items.length === 0) {
          const p = document.createElement("p");
          p.className = "empty";
          p.textContent = kind === "app"
            ? "Keine nicht zugeordneten Apps im Zeitraum gefunden."
            : "Keine unklaren Domains im Zeitraum gefunden.";
          container.appendChild(p);
          return;
        }

        const wrapper = document.createElement("div");
        wrapper.className = "table-wrapper";
        wrapper.tabIndex = 0;
        wrapper.setAttribute("role", "region");
        wrapper.setAttribute("aria-labelledby", captionId);

        const table = document.createElement("table");
        const thead = document.createElement("thead");
        const headRow = document.createElement("tr");
        const headers = kind === "app"
          ? ["Export", "App & Zeiten", "Kategorie", "App-Label", "AFK", "Regex"]
          : ["Export", "Domain & Zeiten", "Kategorie", "App-Label", "Audio", "Regex"];
        headers.forEach((text) => {
          const th = document.createElement("th");
          th.scope = "col";
          th.textContent = text;
          headRow.appendChild(th);
        });
        thead.appendChild(headRow);
        table.appendChild(thead);

        const tbody = document.createElement("tbody");
        items.forEach((item) => {
          const tr = document.createElement("tr");

          const tdCheck = document.createElement("td");
          tdCheck.dataset.label = "Exportieren";
          const check = document.createElement("input");
          check.type = "checkbox";
          check.checked = Boolean(item.suggested_category);
          check.setAttribute("aria-label", (kind === "app" ? item.app : item.domain) + " übernehmen");
          check.addEventListener("change", updatePreview);
          tdCheck.appendChild(check);
          tr.appendChild(tdCheck);

          const thName = document.createElement("th");
          thName.scope = "row";
          const titleDiv = document.createElement("div");
          titleDiv.textContent = kind === "app" ? item.app : item.domain;
          thName.appendChild(titleDiv);

          const durDiv = document.createElement("div");
          durDiv.className = "dur";
          if (kind === "app") {
            durDiv.textContent = "Aktiv: " + fmtDur(item.not_afk_sec) + " · AFK: " + fmtDur(item.afk_sec);
          } else {
            durDiv.textContent =
              "Aktiv: " + fmtDur(item.not_afk_sec) +
              " · AFK+Ton: " + fmtDur(item.afk_audible_sec) +
              (item.afk_silent_sec > 0 ? " · AFK stumm: " + fmtDur(item.afk_silent_sec) : "");
          }
          thName.appendChild(durDiv);

          if (item.hint) {
            const hint = document.createElement("span");
            hint.className = "hint";
            hint.textContent = item.hint;
            thName.appendChild(hint);
          }
          tr.appendChild(thName);

          const tdCat = document.createElement("td");
          tdCat.dataset.label = "Kategorie";
          const catControl = createCategorySelect(item.suggested_category, () => {
            if (catControl.getValue() && !check.checked) {
              check.checked = true;
            }
            updatePreview();
          });
          tdCat.appendChild(catControl.el);
          tr.appendChild(tdCat);

          const tdLabel = document.createElement("td");
          tdLabel.dataset.label = "App-Label";
          const labelInput = document.createElement("input");
          labelInput.type = "text";
          labelInput.value = item.suggested_label || (kind === "app" ? item.app : "");
          labelInput.placeholder = kind === "app" ? item.app : "z. B. Streaming";
          labelInput.addEventListener("input", updatePreview);
          tdLabel.appendChild(labelInput);
          tr.appendChild(tdLabel);

          const tdFlag = document.createElement("td");
          tdFlag.dataset.label = kind === "app" ? "AFK" : "Audio";
          const flagLabel = document.createElement("label");
          flagLabel.className = "flag-label";
          const flagCheck = document.createElement("input");
          flagCheck.type = "checkbox";
          flagCheck.checked = Boolean(kind === "app" ? item.suggested_ignore_afk : item.suggested_audible);
          flagCheck.addEventListener("change", updatePreview);
          const flagSpan = document.createElement("span");
          flagSpan.textContent = kind === "app" ? "ignore_afk" : "nur mit Ton";
          flagLabel.appendChild(flagCheck);
          flagLabel.appendChild(flagSpan);
          tdFlag.appendChild(flagLabel);
          tr.appendChild(tdFlag);

          const tdRegex = document.createElement("td");
          tdRegex.dataset.label = "Regex";
          const regexInput = document.createElement("input");
          regexInput.type = "text";
          regexInput.className = "regex-input";
          regexInput.value = item.suggested_regex;
          regexInput.addEventListener("input", updatePreview);
          tdRegex.appendChild(regexInput);
          tr.appendChild(tdRegex);

          tbody.appendChild(tr);
          rowStates.push({
            kind,
            name: kind === "app" ? item.app : item.domain,
            hasSuggestion: Boolean(item.suggested_category),
            check,
            getCategory: catControl.getValue,
            labelInput,
            flagCheck,
            regexInput,
          });
        });

        table.appendChild(tbody);
        wrapper.appendChild(table);
        container.appendChild(wrapper);
      }

      function buildProposalPayload() {
        const rules = [];
        rowStates.forEach((row) => {
          if (!row.check.checked) return;
          const category = row.getCategory();
          const regex = row.regexInput.value.trim();
          if (!category || !regex) return;
          const appLabel = row.labelInput.value.trim() || row.name;

          const match = row.kind === "app"
            ? { app_regex: regex }
            : (row.flagCheck.checked ? { domain_regex: regex, audible: true } : { domain_regex: regex });

          rules.push({
            name: row.name,
            match,
            category,
            app_label: appLabel,
            ignore_afk: row.kind === "app" ? row.flagCheck.checked : false,
          });
        });
        return { version: 1, rules };
      }

      function updatePreview() {
        const payload = buildProposalPayload();
        document.getElementById("json-preview").textContent = JSON.stringify(payload, null, 2);
        document.getElementById("status-line").textContent =
          payload.rules.length + (payload.rules.length === 1 ? " Regel ausgewählt" : " Regeln ausgewählt");
      }

      renderSection("apps-container", "apps-heading", report.apps, "app");
      if (report.include_domains || (report.domains && report.domains.length > 0)) {
        document.getElementById("domains-section").hidden = false;
        renderSection("domains-container", "domains-heading", report.domains, "domain");
      }
      updatePreview();

      document.getElementById("btn-select-suggested").addEventListener("click", () => {
        rowStates.forEach((r) => { r.check.checked = r.hasSuggestion; });
        updatePreview();
      });

      document.getElementById("btn-select-none").addEventListener("click", () => {
        rowStates.forEach((r) => { r.check.checked = false; });
        updatePreview();
      });

      document.getElementById("btn-download").addEventListener("click", () => {
        const payload = buildProposalPayload();
        const blob = new Blob([JSON.stringify(payload, null, 2) + "\\n"], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = "rules_proposal_" + (report.device_id || "device") + ".json";
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
      });

      function legacyCopy(text) {
        const previousFocus = document.activeElement;
        const field = document.createElement("textarea");
        field.value = text;
        field.setAttribute("readonly", "");
        field.style.cssText = "position:fixed;inset-block-start:0;opacity:0";
        document.body.appendChild(field);
        field.select();
        try {
          return document.execCommand("copy");
        } catch (_err) {
          return false;
        } finally {
          field.remove();
          if (previousFocus && typeof previousFocus.focus === "function") {
            previousFocus.focus({ preventScroll: true });
          }
        }
      }

      let lastStatusMsg = "";
      function setStatus(message) {
        const statusEl = document.getElementById("status-line");
        let text = message;
        if (text === lastStatusMsg) text += "\u00A0";
        lastStatusMsg = text;
        statusEl.textContent = text;
      }

      function showFeedback(kind, message) {
        const fb = document.getElementById("submit-feedback");
        fb.hidden = false;
        fb.className = "feedback " + (kind === "ok" ? "ok" : "err");
        fb.textContent = message;
      }

      document.getElementById("btn-copy").addEventListener("click", async () => {
        const text = JSON.stringify(buildProposalPayload(), null, 2);
        try {
          if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
            throw new Error("Clipboard API unavailable");
          }
          await navigator.clipboard.writeText(text);
          setStatus("JSON in Zwischenablage kopiert");
        } catch (_err) {
          if (legacyCopy(text)) {
            setStatus("JSON in Zwischenablage kopiert");
          } else {
            document.getElementById("preview-details").open = true;
            setStatus("Kopieren blockiert – bitte Vorschau manuell markieren");
          }
        }
      });

      if (editorCfg.server_portal_url) {
        const cleanPortal = String(editorCfg.server_portal_url).replace(/\\/+$/, "");
        document.getElementById("portal-upload-link").href = cleanPortal + "/#upload";
        document.getElementById("portal-hint").hidden = false;
      }

      if (editorCfg.submit_url) {
        const submitBar = document.getElementById("server-submit-bar");
        submitBar.hidden = false;
        document.getElementById("btn-download").classList.remove("primary");

        const submitBtn = document.getElementById("btn-submit-server");
        submitBtn.addEventListener("click", async () => {
          const payload = buildProposalPayload();
          if (!payload.rules.length) {
            showFeedback("err", "Bitte mindestens eine Regel mit Kategorie auswählen.");
            return;
          }
          const noteInput = document.getElementById("proposal-note");
          const body = {
            version: payload.version,
            rules: payload.rules,
            note: (noteInput.value || "").trim().slice(0, 300),
          };
          submitBtn.disabled = true;
          submitBtn.textContent = "Sende...";
          try {
            const resp = await fetch(editorCfg.submit_url, {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                "X-Local-Token": editorCfg.submit_csrf_token || "",
              },
              body: JSON.stringify(body),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) {
              throw new Error(data.detail || ("HTTP " + resp.status));
            }
            showFeedback(
              "ok",
              "Vorschlag erfolgreich eingereicht! ID: " + (data.id || "?") +
                " (" + (data.rules_count || payload.rules.length) + " Regeln). Du kannst dieses Fenster jetzt schließen oder auf „Fertig / Beenden“ klicken."
            );
            setStatus("An Server gesendet");
          } catch (err) {
            showFeedback(
              "err",
              "Senden fehlgeschlagen: " + (err && err.message ? err.message : String(err)) +
                " – Nutze alternativ „Regel-Vorschlag speichern (JSON)“ und lade die Datei auf dem Server hoch."
            );
          } finally {
            submitBtn.disabled = false;
            submitBtn.textContent = "Direkt an Server senden";
          }
        });
      }

      if (editorCfg.close_url) {
        document.getElementById("server-submit-bar").hidden = false;
        const closeBtn = document.getElementById("btn-close-server");
        closeBtn.hidden = false;
        closeBtn.addEventListener("click", async () => {
          closeBtn.disabled = true;
          try {
            await fetch(editorCfg.close_url, {
              method: "POST",
              headers: { "X-Local-Token": editorCfg.submit_csrf_token || "" },
            });
          } catch (_err) {
            // ignore shutdown network drop
          }
          showFeedback("ok", "Lokaler Editor beendet. Dieses Browser-Tab kann jetzt geschlossen werden.");
          window.close();
        });
      }
    })();
  </script>
</body>
</html>
"""
