"""Read-only server analytics shared by the Streamable HTTP MCP endpoints."""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from activity_tracker.models import RulesConfig, ensure_utc
from activity_tracker.server.auth import DeviceIdentity
from activity_tracker.server.proposals import list_proposals, list_rules_backups
from activity_tracker.server.storage import DeviceStatsRow, ServerStorage, StoredSliceRow

_WEEKDAYS_DE = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
_SLICE_DURATION = timedelta(minutes=5)


def _default_tz_name() -> str:
    return os.environ.get("ACTIVITY_TRACKER_TZ", "Europe/Berlin").strip() or "Europe/Berlin"


def _resolve_tz(tz_name: str | None) -> tuple[str, ZoneInfo]:
    effective = (tz_name or _default_tz_name()).strip()
    try:
        return effective, ZoneInfo(effective)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unbekannte Zeitzone: {effective!r} (IANA-Name erwartet, z. B. Europe/Berlin).") from exc


def _parse_iso_date(raw: str, label: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Ungültiges Datum für {label}: {raw!r} (Format YYYY-MM-DD erwartet).") from exc


def _resolve_date_range(
    *,
    days: int = 7,
    from_date: str | None = None,
    to_date: str | None = None,
    tz: ZoneInfo,
    now_utc: datetime | None = None,
) -> tuple[date, date, datetime, datetime]:
    if days < 1 or days > 3660:
        raise ValueError("days muss zwischen 1 und 3660 liegen.")
    now_local = ensure_utc(now_utc or datetime.now(timezone.utc)).astimezone(tz)
    end_day = _parse_iso_date(to_date, "to_date") if to_date else now_local.date()
    start_day = (
        _parse_iso_date(from_date, "from_date")
        if from_date
        else end_day - timedelta(days=days - 1)
    )
    if start_day > end_day:
        raise ValueError("from_date darf nicht nach to_date liegen.")
    since_utc = datetime.combine(start_day, time.min, tzinfo=tz).astimezone(timezone.utc)
    until_utc = datetime.combine(end_day + timedelta(days=1), time.min, tzinfo=tz).astimezone(
        timezone.utc
    )
    return start_day, end_day, since_utc, until_utc


def _iso_utc(dt: datetime) -> str:
    return ensure_utc(dt).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _round_hours(seconds: int) -> float:
    return round(seconds / 3600.0, 2)


def _pct(part: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return round(part / total * 100.0, 1)


def _format_duration(seconds: int) -> str:
    total = max(0, int(seconds))
    minutes, sec = divmod(total, 60)
    hours, mins = divmod(minutes, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    if mins > 0:
        return f"{mins}m"
    return f"{sec}s"


def _is_unclassified(row: StoredSliceRow) -> bool:
    return row.category.strip().lower() == "sonstiges"


def _is_browser_fallback(row: StoredSliceRow) -> bool:
    return row.category.strip().lower() == "browsing" and row.app_label.strip().lower() == "browser"


def _evaluate_device_gap_status(
    *,
    person_id: str,
    device_id: str,
    total_sec: int,
    sonstiges_sec: int,
    sonstiges_labels: dict[str, int],
    browser_fallback_sec: int,
    pending_proposals: list[dict[str, object]],
    unclassified_threshold_pct: float,
    unclassified_min_minutes: int,
    browser_fallback_threshold_pct: float,
    browser_fallback_min_minutes: int,
) -> dict[str, object]:
    sonstiges_pct = _pct(sonstiges_sec, total_sec)
    browser_pct = _pct(browser_fallback_sec, total_sec)
    classified_sec = max(0, total_sec - sonstiges_sec)
    classified_pct = _pct(classified_sec, total_sec)

    unclass_min_sec = max(0, unclassified_min_minutes) * 60
    browser_min_sec = max(0, browser_fallback_min_minutes) * 60

    if total_sec <= 0:
        severity = "ok"
        needs_gap_review = False
        recommendation = (
            f"Keine Aktivitätsdaten im Zeitraum für {person_id} / {device_id}."
        )
    elif (sonstiges_pct >= unclassified_threshold_pct and sonstiges_sec >= unclass_min_sec) or sonstiges_sec >= 3600:
        severity = "recommended"
        needs_gap_review = True
        proposal_note = (
            f" Hinweis: Es liegen bereits {len(pending_proposals)} offene Regel-Vorschläge in /admin bereit — zuerst prüfen/mergen."
            if pending_proposals
            else ""
        )
        recommendation = (
            f"Gap-Analyse empfohlen: {person_id} sollte auf '{device_id}' den Shortcut 'Regeln pruefen' "
            f"starten ({_format_duration(sonstiges_sec)} bzw. {sonstiges_pct}% in 'Sonstiges')."
            f"{proposal_note}"
        )
    elif browser_pct >= browser_fallback_threshold_pct and browser_fallback_sec >= browser_min_sec:
        severity = "hint"
        needs_gap_review = True
        proposal_note = (
            f" Hinweis: {len(pending_proposals)} offene(r) Vorschlag/Vorschläge warten in /admin."
            if pending_proposals
            else ""
        )
        recommendation = (
            f"Optionaler Hinweis: {person_id} hat auf '{device_id}' {_format_duration(browser_fallback_sec)} "
            f"({browser_pct}%) im allgemeinen 'Browsing / Browser'-Fallback. Bei Bedarf 'review-gaps --include-domains' nutzen."
            f"{proposal_note}"
        )
    else:
        severity = "ok"
        needs_gap_review = False
        recommendation = (
            f"Regel-Abdeckung gut ({classified_pct}% zugeordnet, "
            f"{_format_duration(sonstiges_sec)} / {sonstiges_pct}% 'Sonstiges'). Keine Gap-Analyse nötig."
        )

    return {
        "person_id": person_id,
        "device_id": device_id,
        "total_active_sec": total_sec,
        "total_hours": _round_hours(total_sec),
        "total_formatted": _format_duration(total_sec),
        "classified_pct": classified_pct,
        "sonstiges_sec": sonstiges_sec,
        "sonstiges_pct": sonstiges_pct,
        "sonstiges_formatted": _format_duration(sonstiges_sec),
        "sonstiges_labels": [
            {
                "app_label": label,
                "active_sec": sec,
                "formatted": _format_duration(sec),
            }
            for label, sec in sorted(sonstiges_labels.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        ],
        "browser_fallback_sec": browser_fallback_sec,
        "browser_fallback_pct": browser_pct,
        "browser_fallback_formatted": _format_duration(browser_fallback_sec),
        "pending_proposals": pending_proposals,
        "needs_gap_review": needs_gap_review,
        "severity": severity,
        "recommendation": recommendation,
    }


def _pending_proposals_by_device(proposals_dir: Path) -> dict[tuple[str, str], list[dict[str, object]]]:
    grouped: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    for item in list_proposals(proposals_dir):
        if item.status == "pending":
            grouped[(item.person_id, item.device_id)].append(
                {
                    "id": item.id,
                    "submitted_at": item.submitted_at,
                    "rules_count": item.rules_count,
                    "note": item.note,
                }
            )
    return grouped


def compute_gap_review_recommendations(
    storage: ServerStorage,
    *,
    configured_identities: list[DeviceIdentity],
    proposals_dir: Path,
    days: int = 10,
    person_id: str | None = None,
    device_id: str | None = None,
    unclassified_threshold_pct: float = 5.0,
    unclassified_min_minutes: int = 15,
    browser_fallback_threshold_pct: float = 35.0,
    browser_fallback_min_minutes: int = 60,
    tz_name: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Identify which persons/devices should run a local gap review based on unclassified time."""
    effective_tz, tz = _resolve_tz(tz_name)
    start_day, end_day, since_utc, until_utc = _resolve_date_range(
        days=days, tz=tz, now_utc=now_utc
    )
    rows = storage.query_slices(
        since=since_utc,
        until=until_utc,
        person_id=person_id or None,
        device_id=device_id or None,
    )
    pending_map = _pending_proposals_by_device(proposals_dir)

    stats_keys: set[tuple[str, str]] = {
        (d.person_id, d.device_id)
        for d in storage.query_device_stats()
        if (not person_id or d.person_id == person_id)
        and (not device_id or d.device_id == device_id)
    }
    for ident in configured_identities:
        if (not person_id or ident.person_id == person_id) and (
            not device_id or ident.device_id == device_id
        ):
            stats_keys.add((ident.person_id, ident.device_id))

    totals: dict[tuple[str, str], int] = defaultdict(int)
    sonstiges: dict[tuple[str, str], int] = defaultdict(int)
    sonstiges_labels: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    browser_fb: dict[tuple[str, str], int] = defaultdict(int)

    for row in rows:
        key = (row.person_id, row.device_id)
        stats_keys.add(key)
        totals[key] += row.active_sec
        if _is_unclassified(row):
            sonstiges[key] += row.active_sec
            sonstiges_labels[key][row.app_label] += row.active_sec
        elif _is_browser_fallback(row):
            browser_fb[key] += row.active_sec

    devices_report: list[dict[str, object]] = []
    for p_id, d_id in sorted(stats_keys):
        devices_report.append(
            _evaluate_device_gap_status(
                person_id=p_id,
                device_id=d_id,
                total_sec=totals[(p_id, d_id)],
                sonstiges_sec=sonstiges[(p_id, d_id)],
                sonstiges_labels=sonstiges_labels[(p_id, d_id)],
                browser_fallback_sec=browser_fb[(p_id, d_id)],
                pending_proposals=pending_map.get((p_id, d_id), []),
                unclassified_threshold_pct=unclassified_threshold_pct,
                unclassified_min_minutes=unclassified_min_minutes,
                browser_fallback_threshold_pct=browser_fallback_threshold_pct,
                browser_fallback_min_minutes=browser_fallback_min_minutes,
            )
        )

    severity_rank = {"recommended": 0, "hint": 1, "ok": 2}
    devices_report.sort(
        key=lambda d: (
            severity_rank.get(str(d["severity"]), 3),
            -int(d["sonstiges_sec"]),
            -int(d["browser_fallback_sec"]),
            str(d["person_id"]),
            str(d["device_id"]),
        )
    )
    needing_review = [d for d in devices_report if d["needs_gap_review"]]
    return {
        "timezone": effective_tz,
        "from_date": start_day.isoformat(),
        "to_date": end_day.isoformat(),
        "days": (end_day - start_day).days + 1,
        "thresholds": {
            "unclassified_threshold_pct": unclassified_threshold_pct,
            "unclassified_min_minutes": unclassified_min_minutes,
            "browser_fallback_threshold_pct": browser_fallback_threshold_pct,
            "browser_fallback_min_minutes": browser_fallback_min_minutes,
        },
        "devices_checked": len(devices_report),
        "devices_needing_review": len(needing_review),
        "recommended_actions": [
            str(d["recommendation"]) for d in needing_review
        ],
        "devices": devices_report,
    }


def compute_persons_and_devices(
    storage: ServerStorage,
    *,
    configured_identities: list[DeviceIdentity],
    proposals_dir: Path,
    days: int = 10,
    stale_hours: int = 48,
    tz_name: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Return overview of all persons and devices incl. sync health and gap-review flags."""
    effective_tz, tz = _resolve_tz(tz_name)
    ref_now = ensure_utc(now_utc or datetime.now(timezone.utc))
    start_day, end_day, since_utc, until_utc = _resolve_date_range(
        days=days, tz=tz, now_utc=ref_now
    )

    stats_by_key: dict[tuple[str, str], DeviceStatsRow] = {
        (row.person_id, row.device_id): row for row in storage.query_device_stats()
    }
    all_keys: set[tuple[str, str]] = set(stats_by_key.keys()) | {
        (ident.person_id, ident.device_id) for ident in configured_identities
    }
    pending_map = _pending_proposals_by_device(proposals_dir)

    window_rows = storage.query_slices(since=since_utc, until=until_utc)
    win_sec: dict[tuple[str, str], int] = defaultdict(int)
    win_days: dict[tuple[str, str], set[date]] = defaultdict(set)
    win_sonstiges: dict[tuple[str, str], int] = defaultdict(int)
    win_sonstiges_labels: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    win_browser_fb: dict[tuple[str, str], int] = defaultdict(int)

    person_win_sec: dict[str, int] = defaultdict(int)
    person_win_days: dict[str, set[date]] = defaultdict(set)

    for row in window_rows:
        key = (row.person_id, row.device_id)
        local_day = row.slice_start.astimezone(tz).date()
        win_sec[key] += row.active_sec
        win_days[key].add(local_day)
        person_win_sec[row.person_id] += row.active_sec
        person_win_days[row.person_id].add(local_day)
        if _is_unclassified(row):
            win_sonstiges[key] += row.active_sec
            win_sonstiges_labels[key][row.app_label] += row.active_sec
        elif _is_browser_fallback(row):
            win_browser_fb[key] += row.active_sec

    devices_out: list[dict[str, object]] = []
    by_person_devices: dict[str, list[dict[str, object]]] = defaultdict(list)

    for p_id, d_id in sorted(all_keys):
        st = stats_by_key.get((p_id, d_id))
        if st is None:
            sync_status = "never_synced"
            last_synced_iso = None
            hours_since_sync = None
            first_slice_iso = None
            last_slice_iso = None
            all_time_hours = 0.0
        else:
            last_synced_iso = _iso_utc(st.last_synced_at)
            hours_since_sync = round(
                max(0.0, (ref_now - st.last_synced_at).total_seconds() / 3600.0), 1
            )
            sync_status = "stale" if hours_since_sync > stale_hours else "ok"
            first_slice_iso = _iso_utc(st.first_slice)
            last_slice_iso = _iso_utc(st.last_slice + _SLICE_DURATION)
            all_time_hours = _round_hours(st.total_active_sec)

        gap_eval = _evaluate_device_gap_status(
            person_id=p_id,
            device_id=d_id,
            total_sec=win_sec[(p_id, d_id)],
            sonstiges_sec=win_sonstiges[(p_id, d_id)],
            sonstiges_labels=win_sonstiges_labels[(p_id, d_id)],
            browser_fallback_sec=win_browser_fb[(p_id, d_id)],
            pending_proposals=pending_map.get((p_id, d_id), []),
            unclassified_threshold_pct=5.0,
            unclassified_min_minutes=15,
            browser_fallback_threshold_pct=35.0,
            browser_fallback_min_minutes=60,
        )

        entry: dict[str, object] = {
            "person_id": p_id,
            "device_id": d_id,
            "sync_status": sync_status,
            "last_synced_at": last_synced_iso,
            "hours_since_last_sync": hours_since_sync,
            "first_slice_at": first_slice_iso,
            "last_active_at": last_slice_iso,
            "all_time_hours": all_time_hours,
            "window_active_sec": win_sec[(p_id, d_id)],
            "window_hours": _round_hours(win_sec[(p_id, d_id)]),
            "window_formatted": _format_duration(win_sec[(p_id, d_id)]),
            "window_active_days": len(win_days[(p_id, d_id)]),
            "sonstiges_pct": gap_eval["sonstiges_pct"],
            "browser_fallback_pct": gap_eval["browser_fallback_pct"],
            "pending_proposals_count": len(pending_map.get((p_id, d_id), [])),
            "needs_gap_review": gap_eval["needs_gap_review"],
            "gap_review_severity": gap_eval["severity"],
            "gap_review_reason": gap_eval["recommendation"],
        }
        devices_out.append(entry)
        by_person_devices[p_id].append(entry)

    persons_out: list[dict[str, object]] = []
    for p_id in sorted(by_person_devices):
        p_devs = by_person_devices[p_id]
        last_active_candidates = [str(d["last_active_at"]) for d in p_devs if d["last_active_at"]]
        last_sync_candidates = [str(d["last_synced_at"]) for d in p_devs if d["last_synced_at"]]
        devs_needing_gap = [str(d["device_id"]) for d in p_devs if d["needs_gap_review"]]
        total_p_sec = person_win_sec[p_id]
        persons_out.append(
            {
                "person_id": p_id,
                "devices_count": len(p_devs),
                "devices": [str(d["device_id"]) for d in p_devs],
                "window_active_sec": total_p_sec,
                "window_hours": _round_hours(total_p_sec),
                "window_formatted": _format_duration(total_p_sec),
                "window_active_days": len(person_win_days[p_id]),
                "last_active_at": max(last_active_candidates) if last_active_candidates else None,
                "last_synced_at": max(last_sync_candidates) if last_sync_candidates else None,
                "any_stale_device": any(d["sync_status"] == "stale" for d in p_devs),
                "any_never_synced_device": any(d["sync_status"] == "never_synced" for d in p_devs),
                "needs_gap_review": bool(devs_needing_gap),
                "devices_needing_gap_review": devs_needing_gap,
            }
        )

    return {
        "timezone": effective_tz,
        "generated_at": _iso_utc(ref_now),
        "from_date": start_day.isoformat(),
        "to_date": end_day.isoformat(),
        "days": (end_day - start_day).days + 1,
        "stale_hours_threshold": stale_hours,
        "persons_count": len(persons_out),
        "devices_count": len(devices_out),
        "persons": persons_out,
        "devices": devices_out,
    }


def compute_activity_summary(
    storage: ServerStorage,
    *,
    days: int = 7,
    from_date: str | None = None,
    to_date: str | None = None,
    person_id: str | None = None,
    device_id: str | None = None,
    category: str | None = None,
    tz_name: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Compute totals, averages, and breakdowns by person, device, category, and app label."""
    effective_tz, tz = _resolve_tz(tz_name)
    start_day, end_day, since_utc, until_utc = _resolve_date_range(
        days=days, from_date=from_date, to_date=to_date, tz=tz, now_utc=now_utc
    )
    rows = storage.query_slices(
        since=since_utc,
        until=until_utc,
        person_id=person_id or None,
        device_id=device_id or None,
        category=category or None,
    )

    total_sec = 0
    active_days_set: set[date] = set()
    by_person: dict[str, int] = defaultdict(int)
    by_device: dict[tuple[str, str], int] = defaultdict(int)
    by_category: dict[str, int] = defaultdict(int)
    by_app: dict[tuple[str, str], int] = defaultdict(int)

    for row in rows:
        local_day = row.slice_start.astimezone(tz).date()
        total_sec += row.active_sec
        active_days_set.add(local_day)
        by_person[row.person_id] += row.active_sec
        by_device[(row.person_id, row.device_id)] += row.active_sec
        by_category[row.category] += row.active_sec
        by_app[(row.category, row.app_label)] += row.active_sec

    calendar_days = (end_day - start_day).days + 1
    active_days = len(active_days_set)
    return {
        "timezone": effective_tz,
        "from_date": start_day.isoformat(),
        "to_date": end_day.isoformat(),
        "filters": {
            "person_id": person_id or None,
            "device_id": device_id or None,
            "category": category or None,
        },
        "total_sec": total_sec,
        "total_hours": _round_hours(total_sec),
        "total_formatted": _format_duration(total_sec),
        "calendar_days": calendar_days,
        "active_days": active_days,
        "avg_hours_per_active_day": round((total_sec / 3600.0) / active_days, 2) if active_days else 0.0,
        "avg_hours_per_calendar_day": round((total_sec / 3600.0) / calendar_days, 2),
        "by_person": [
            {
                "person_id": p,
                "active_sec": sec,
                "hours": _round_hours(sec),
                "formatted": _format_duration(sec),
                "pct": _pct(sec, total_sec),
            }
            for p, sec in sorted(by_person.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "by_device": [
            {
                "person_id": p,
                "device_id": d,
                "active_sec": sec,
                "hours": _round_hours(sec),
                "formatted": _format_duration(sec),
                "pct": _pct(sec, total_sec),
            }
            for (p, d), sec in sorted(by_device.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "by_category": [
            {
                "category": cat,
                "active_sec": sec,
                "hours": _round_hours(sec),
                "formatted": _format_duration(sec),
                "pct": _pct(sec, total_sec),
            }
            for cat, sec in sorted(by_category.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "top_apps": [
            {
                "category": cat,
                "app_label": label,
                "active_sec": sec,
                "hours": _round_hours(sec),
                "formatted": _format_duration(sec),
                "pct": _pct(sec, total_sec),
            }
            for (cat, label), sec in sorted(by_app.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
        ],
    }


def compute_daily_breakdown(
    storage: ServerStorage,
    *,
    days: int = 10,
    from_date: str | None = None,
    to_date: str | None = None,
    person_id: str | None = None,
    device_id: str | None = None,
    category: str | None = None,
    tz_name: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Return daily activity per person incl. first/last local activity time and categories."""
    effective_tz, tz = _resolve_tz(tz_name)
    start_day, end_day, since_utc, until_utc = _resolve_date_range(
        days=days, from_date=from_date, to_date=to_date, tz=tz, now_utc=now_utc
    )
    rows = storage.query_slices(
        since=since_utc,
        until=until_utc,
        person_id=person_id or None,
        device_id=device_id or None,
        category=category or None,
    )

    grouped: dict[tuple[date, str], dict[str, object]] = {}
    for row in rows:
        local_start = row.slice_start.astimezone(tz)
        local_end = (row.slice_start + _SLICE_DURATION).astimezone(tz)
        day = local_start.date()
        key = (day, row.person_id)
        entry = grouped.get(key)
        if entry is None:
            entry = {
                "first": local_start,
                "last": local_end,
                "total_sec": 0,
                "sonstiges_sec": 0,
                "devices": set(),
                "categories": defaultdict(int),
            }
            grouped[key] = entry
        if local_start < entry["first"]:  # type: ignore[operator]
            entry["first"] = local_start
        if local_end > entry["last"]:  # type: ignore[operator]
            entry["last"] = local_end
        entry["total_sec"] = int(entry["total_sec"]) + row.active_sec  # type: ignore[arg-type]
        if _is_unclassified(row):
            entry["sonstiges_sec"] = int(entry["sonstiges_sec"]) + row.active_sec  # type: ignore[arg-type]
        entry["devices"].add(row.device_id)  # type: ignore[attr-defined]
        entry["categories"][row.category] += row.active_sec  # type: ignore[index]

    days_out: list[dict[str, object]] = []
    for (day, p_id) in sorted(grouped.keys(), key=lambda k: (k[0], k[1]), reverse=True):
        entry = grouped[(day, p_id)]
        first_dt: datetime = entry["first"]  # type: ignore[assignment]
        last_dt: datetime = entry["last"]  # type: ignore[assignment]
        total_sec = int(entry["total_sec"])  # type: ignore[arg-type]
        sonst_sec = int(entry["sonstiges_sec"])  # type: ignore[arg-type]
        cat_map: dict[str, int] = entry["categories"]  # type: ignore[assignment]
        days_out.append(
            {
                "date": day.isoformat(),
                "weekday": _WEEKDAYS_DE[day.weekday()],
                "person_id": p_id,
                "devices": sorted(entry["devices"]),  # type: ignore[arg-type]
                "first_activity": first_dt.strftime("%H:%M"),
                "last_activity": last_dt.strftime("%H:%M"),
                "total_sec": total_sec,
                "total_hours": _round_hours(total_sec),
                "total_formatted": _format_duration(total_sec),
                "sonstiges_pct": _pct(sonst_sec, total_sec),
                "categories": {
                    cat: _round_hours(sec)
                    for cat, sec in sorted(cat_map.items(), key=lambda kv: (-kv[1], kv[0]))
                },
            }
        )

    return {
        "timezone": effective_tz,
        "from_date": start_day.isoformat(),
        "to_date": end_day.isoformat(),
        "entries_count": len(days_out),
        "days": days_out,
    }


def compute_hourly_patterns(
    storage: ServerStorage,
    *,
    days: int = 14,
    from_date: str | None = None,
    to_date: str | None = None,
    person_id: str | None = None,
    device_id: str | None = None,
    category: str | None = None,
    late_hour_start: int = 21,
    tz_name: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Analyze usage distribution by hour-of-day, weekday, weekday-vs-weekend, and late night."""
    if late_hour_start < 0 or late_hour_start > 23:
        raise ValueError("late_hour_start muss zwischen 0 und 23 liegen.")
    effective_tz, tz = _resolve_tz(tz_name)
    start_day, end_day, since_utc, until_utc = _resolve_date_range(
        days=days, from_date=from_date, to_date=to_date, tz=tz, now_utc=now_utc
    )
    rows = storage.query_slices(
        since=since_utc,
        until=until_utc,
        person_id=person_id or None,
        device_id=device_id or None,
        category=category or None,
    )

    by_hour = [0] * 24
    by_weekday = [0] * 7
    weekday_days: set[date] = set()
    weekend_days: set[date] = set()
    weekday_sec = 0
    weekend_sec = 0
    late_sec = 0
    late_days: set[date] = set()
    latest_time_str: str | None = None
    total_sec = 0

    for row in rows:
        local_start = row.slice_start.astimezone(tz)
        local_end = (row.slice_start + _SLICE_DURATION).astimezone(tz)
        day = local_start.date()
        wd = day.weekday()
        hr = local_start.hour

        total_sec += row.active_sec
        by_hour[hr] += row.active_sec
        by_weekday[wd] += row.active_sec
        if wd < 5:
            weekday_sec += row.active_sec
            weekday_days.add(day)
        else:
            weekend_sec += row.active_sec
            weekend_days.add(day)

        if hr >= late_hour_start:
            late_sec += row.active_sec
            late_days.add(day)
        end_str = local_end.strftime("%H:%M")
        if local_start.date() == local_end.date():
            if latest_time_str is None or end_str > latest_time_str:
                latest_time_str = end_str
        else:
            latest_time_str = "24:00"

    return {
        "timezone": effective_tz,
        "from_date": start_day.isoformat(),
        "to_date": end_day.isoformat(),
        "total_hours": _round_hours(total_sec),
        "by_hour": [
            {
                "hour": h,
                "label": f"{h:02d}:00",
                "active_sec": sec,
                "hours": _round_hours(sec),
                "pct": _pct(sec, total_sec),
            }
            for h, sec in enumerate(by_hour)
        ],
        "by_weekday": [
            {
                "weekday": _WEEKDAYS_DE[i],
                "active_sec": sec,
                "hours": _round_hours(sec),
                "pct": _pct(sec, total_sec),
            }
            for i, sec in enumerate(by_weekday)
        ],
        "weekday_vs_weekend": {
            "weekday_hours": _round_hours(weekday_sec),
            "weekday_active_days": len(weekday_days),
            "weekday_avg_hours": round((weekday_sec / 3600.0) / len(weekday_days), 2)
            if weekday_days
            else 0.0,
            "weekend_hours": _round_hours(weekend_sec),
            "weekend_active_days": len(weekend_days),
            "weekend_avg_hours": round((weekend_sec / 3600.0) / len(weekend_days), 2)
            if weekend_days
            else 0.0,
        },
        "late_night": {
            "late_hour_start": late_hour_start,
            "active_sec": late_sec,
            "hours": _round_hours(late_sec),
            "formatted": _format_duration(late_sec),
            "pct": _pct(late_sec, total_sec),
            "days_with_late_activity": len(late_days),
            "latest_activity_time": latest_time_str,
        },
    }


def _delta_pct(val_a: float, val_b: float) -> float | None:
    if val_b == 0.0:
        return None
    return round((val_a - val_b) / val_b * 100.0, 1)


def compute_period_comparison(
    storage: ServerStorage,
    *,
    period_a_start: str,
    period_a_end: str,
    period_b_start: str,
    period_b_end: str,
    person_id: str | None = None,
    device_id: str | None = None,
    tz_name: str | None = None,
) -> dict[str, object]:
    """Compare Period A against Period B (totals, daily averages, categories, persons)."""
    effective_tz, _ = _resolve_tz(tz_name)
    sum_a = compute_activity_summary(
        storage,
        from_date=period_a_start,
        to_date=period_a_end,
        person_id=person_id,
        device_id=device_id,
        tz_name=effective_tz,
    )
    sum_b = compute_activity_summary(
        storage,
        from_date=period_b_start,
        to_date=period_b_end,
        person_id=person_id,
        device_id=device_id,
        tz_name=effective_tz,
    )

    hours_a = float(sum_a["total_hours"])
    hours_b = float(sum_b["total_hours"])

    cat_a = {str(c["category"]): float(c["hours"]) for c in sum_a["by_category"]}  # type: ignore[union-attr]
    cat_b = {str(c["category"]): float(c["hours"]) for c in sum_b["by_category"]}  # type: ignore[union-attr]
    cat_deltas = []
    for cat in sorted(set(cat_a) | set(cat_b)):
        ha = cat_a.get(cat, 0.0)
        hb = cat_b.get(cat, 0.0)
        cat_deltas.append(
            {
                "category": cat,
                "period_a_hours": ha,
                "period_b_hours": hb,
                "delta_hours": round(ha - hb, 2),
                "delta_pct": _delta_pct(ha, hb),
            }
        )
    cat_deltas.sort(key=lambda item: (-abs(float(item["delta_hours"])), str(item["category"])))

    per_a = {str(p["person_id"]): float(p["hours"]) for p in sum_a["by_person"]}  # type: ignore[union-attr]
    per_b = {str(p["person_id"]): float(p["hours"]) for p in sum_b["by_person"]}  # type: ignore[union-attr]
    person_deltas = []
    for p in sorted(set(per_a) | set(per_b)):
        ha = per_a.get(p, 0.0)
        hb = per_b.get(p, 0.0)
        person_deltas.append(
            {
                "person_id": p,
                "period_a_hours": ha,
                "period_b_hours": hb,
                "delta_hours": round(ha - hb, 2),
                "delta_pct": _delta_pct(ha, hb),
            }
        )

    return {
        "timezone": effective_tz,
        "period_a": {
            "from_date": sum_a["from_date"],
            "to_date": sum_a["to_date"],
            "calendar_days": sum_a["calendar_days"],
            "active_days": sum_a["active_days"],
            "total_hours": hours_a,
            "total_formatted": sum_a["total_formatted"],
            "avg_hours_per_active_day": sum_a["avg_hours_per_active_day"],
        },
        "period_b": {
            "from_date": sum_b["from_date"],
            "to_date": sum_b["to_date"],
            "calendar_days": sum_b["calendar_days"],
            "active_days": sum_b["active_days"],
            "total_hours": hours_b,
            "total_formatted": sum_b["total_formatted"],
            "avg_hours_per_active_day": sum_b["avg_hours_per_active_day"],
        },
        "delta_hours": round(hours_a - hours_b, 2),
        "delta_pct": _delta_pct(hours_a, hours_b),
        "by_category": cat_deltas,
        "by_person": person_deltas,
    }


def compute_rules_and_proposals_status(
    *,
    rules_path: Path,
    proposals_dir: Path,
    backups_dir: Path,
) -> dict[str, object]:
    """Return active rules version/categories, backups count, and submitted rule proposals."""
    if rules_path.exists():
        raw_payload = json.loads(rules_path.read_text(encoding="utf-8"))
        cfg = RulesConfig.model_validate(raw_payload)
    else:
        raw_payload = {"version": 1, "rules": []}
        cfg = RulesConfig.model_validate(raw_payload)

    canonical = json.dumps(raw_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    etag = f'"rules-v{cfg.version}-{digest}"'

    categories = sorted({r.category for r in cfg.rules})
    proposals = list_proposals(proposals_dir)
    backups = list_rules_backups(backups_dir)

    return {
        "rules_version": cfg.version,
        "rules_count": len(cfg.rules),
        "etag": etag,
        "categories": categories,
        "backups_count": len(backups),
        "pending_proposals_count": sum(1 for p in proposals if p.status == "pending"),
        "total_proposals_count": len(proposals),
        "proposals": [p.model_dump() for p in proposals],
    }
