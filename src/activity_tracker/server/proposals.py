"""File-backed storage for family rule proposals and automatic server rule backups."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from activity_tracker.gaps import _match_signature, _rule_outcome_signature
from activity_tracker.models import Rule, RulesConfig
from activity_tracker.reducer import PrivacyReducer
from activity_tracker.server.schemas import (
    AdminMergeResponse,
    BackupInfo,
    ProposalDetail,
    ProposalRuleDiff,
    ProposalStatus,
    ProposalSummary,
)

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _validate_safe_id(raw_id: str) -> str:
    cleaned = raw_id.strip()
    if not cleaned or ".." in cleaned or not _SAFE_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Ungültige ID: {raw_id!r}")
    return cleaned


def _safe_child_path(base_dir: Path, raw_id: str, *, suffix: str = ".json") -> Path:
    safe_id = _validate_safe_id(raw_id)
    name = safe_id if safe_id.endswith(suffix) else f"{safe_id}{suffix}"
    resolved_base = base_dir.resolve()
    candidate = (resolved_base / name).resolve()
    if candidate.parent != resolved_base:
        raise ValueError(f"Pfad außerhalb des erlaubten Verzeichnisses: {raw_id!r}")
    return candidate


def _sanitize_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", value.strip().lower()).strip("-_")
    return slug[:32] or "unknown"


def _atomic_write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    tmp_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(path)


def _compute_etag(payload: dict[str, object], version: int) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f'"rules-v{version}-{digest}"'


def _load_target_rules(rules_path: Path) -> tuple[dict[str, object], RulesConfig]:
    if not rules_path.exists():
        raw: dict[str, object] = {"version": 1, "rules": []}
        cfg = RulesConfig.model_validate(raw)
        return raw, cfg
    raw_loaded = json.loads(rules_path.read_text(encoding="utf-8"))
    if not isinstance(raw_loaded, dict):
        raise ValueError(f"Zentrale Regeldatei muss ein JSON-Objekt sein: {rules_path}")
    cfg = RulesConfig.model_validate(raw_loaded)
    PrivacyReducer(cfg)
    return raw_loaded, cfg


def _record_to_summary(record: dict[str, object]) -> ProposalSummary:
    payload = record.get("payload")
    rules_list = payload.get("rules", []) if isinstance(payload, dict) else []
    status_raw = str(record.get("status", "pending"))
    status: ProposalStatus = (
        status_raw if status_raw in ("pending", "merged", "dismissed") else "pending"  # type: ignore[assignment]
    )
    return ProposalSummary(
        id=str(record["id"]),
        person_id=str(record["person_id"]),
        device_id=str(record["device_id"]),
        submitted_at=str(record["submitted_at"]),
        rules_count=len(rules_list) if isinstance(rules_list, list) else 0,
        status=status,
        note=str(record.get("note", "")),
        filename=str(record.get("filename", f"rules_proposal_{record['id']}.json")),
    )


def save_proposal(
    proposals_dir: Path,
    *,
    person_id: str,
    device_id: str,
    rules_payload: dict[str, object],
    note: str = "",
) -> ProposalSummary:
    """Validate and atomically save a submitted rule proposal tagged with identity and date."""
    cfg = RulesConfig.model_validate(
        {
            "version": rules_payload.get("version", 1),
            "rules": rules_payload.get("rules", []),
        }
    )
    PrivacyReducer(cfg)

    now_utc = datetime.now(timezone.utc)
    date_str = now_utc.strftime("%Y-%m-%d")
    submitted_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    person_slug = _sanitize_slug(person_id)
    device_slug = _sanitize_slug(device_id)
    proposal_id = f"{date_str}_{person_slug}_{device_slug}_{secrets.token_hex(4)}"
    filename = f"rules_proposal_{date_str}_{person_slug}_{device_slug}.json"

    clean_payload: dict[str, object] = {
        "version": cfg.version,
        "rules": [r.model_dump(exclude_none=True) for r in cfg.rules],
    }
    record: dict[str, object] = {
        "id": proposal_id,
        "person_id": person_id,
        "device_id": device_id,
        "submitted_at": submitted_at,
        "status": "pending",
        "note": note.strip()[:300],
        "filename": filename,
        "payload": clean_payload,
    }
    target_path = _safe_child_path(proposals_dir, proposal_id)
    _atomic_write_json(target_path, record)
    return _record_to_summary(record)


def list_proposals(proposals_dir: Path) -> list[ProposalSummary]:
    """List all stored proposals newest-first, ignoring corrupt or non-JSON files."""
    if not proposals_dir.exists() or not proposals_dir.is_dir():
        return []
    items: list[ProposalSummary] = []
    for path in proposals_dir.glob("*.json"):
        if not path.is_file():
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(record, dict) and "id" in record and "payload" in record:
                items.append(_record_to_summary(record))
        except Exception:
            continue
    items.sort(key=lambda item: (item.submitted_at, item.id), reverse=True)
    return items


def get_proposal_raw(proposals_dir: Path, proposal_id: str) -> dict[str, object] | None:
    """Return raw stored proposal record or None if missing."""
    path = _safe_child_path(proposals_dir, proposal_id)
    if not path.exists() or not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    return record if isinstance(record, dict) else None


def diff_proposal_rules(
    proposal_rules: list[Rule],
    current_rules: list[Rule],
) -> list[ProposalRuleDiff]:
    """Classify each proposed rule as new, duplicate, or conflict against current rules."""
    by_match: dict[tuple[tuple[str, object], ...], list[Rule]] = defaultdict(list)
    for existing in current_rules:
        by_match[_match_signature(existing)].append(existing)

    diffs: list[ProposalRuleDiff] = []
    for idx, rule in enumerate(proposal_rules):
        sig = _match_signature(rule)
        same_match = by_match.get(sig, [])
        if any(_rule_outcome_signature(old) == _rule_outcome_signature(rule) for old in same_match):
            diffs.append(
                ProposalRuleDiff(
                    index=idx,
                    rule=rule.model_dump(exclude_none=True),
                    status="duplicate",
                    existing_rule=same_match[0].model_dump(exclude_none=True),
                )
            )
        elif same_match:
            diffs.append(
                ProposalRuleDiff(
                    index=idx,
                    rule=rule.model_dump(exclude_none=True),
                    status="conflict",
                    existing_rule=same_match[0].model_dump(exclude_none=True),
                )
            )
        else:
            diffs.append(
                ProposalRuleDiff(
                    index=idx,
                    rule=rule.model_dump(exclude_none=True),
                    status="new",
                    existing_rule=None,
                )
            )
    return diffs


def get_proposal_detail(
    proposals_dir: Path,
    rules_path: Path,
    proposal_id: str,
) -> ProposalDetail | None:
    """Load a proposal together with a per-rule diff against active server rules."""
    record = get_proposal_raw(proposals_dir, proposal_id)
    if record is None:
        return None
    summary = _record_to_summary(record)
    payload_raw = record.get("payload")
    if not isinstance(payload_raw, dict):
        return None
    proposal_cfg = RulesConfig.model_validate(payload_raw)
    _, current_cfg = _load_target_rules(rules_path)
    diffs = diff_proposal_rules(proposal_cfg.rules, current_cfg.rules)
    return ProposalDetail(
        **summary.model_dump(),
        rules_diff=diffs,
        payload={
            "version": proposal_cfg.version,
            "rules": [r.model_dump(exclude_none=True) for r in proposal_cfg.rules],
        },
    )


def set_proposal_status(
    proposals_dir: Path,
    proposal_id: str,
    new_status: Literal["pending", "merged", "dismissed"],
) -> ProposalSummary | None:
    """Update a proposal's workflow status atomically."""
    path = _safe_child_path(proposals_dir, proposal_id)
    if not path.exists() or not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        return None
    record["status"] = new_status
    _atomic_write_json(path, record)
    return _record_to_summary(record)


def delete_proposal(proposals_dir: Path, proposal_id: str) -> bool:
    """Delete a stored proposal JSON file."""
    path = _safe_child_path(proposals_dir, proposal_id)
    if not path.exists() or not path.is_file():
        return False
    path.unlink()
    return True


def create_rules_backup(
    rules_path: Path,
    backups_dir: Path,
    *,
    max_keep: int = 25,
) -> BackupInfo | None:
    """Create a validated backup copy of rules_path before mutating it."""
    if not rules_path.exists() or not rules_path.is_file():
        return None
    raw_payload, cfg = _load_target_rules(rules_path)
    now_utc = datetime.now(timezone.utc)
    ts_slug = now_utc.strftime("%Y%m%dT%H%M%SZ")
    created_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    backup_id = f"rules_v{cfg.version}_{ts_slug}_{secrets.token_hex(2)}"
    filename = f"{backup_id}.json"

    backup_path = _safe_child_path(backups_dir, backup_id)
    _atomic_write_json(backup_path, raw_payload)
    size_bytes = backup_path.stat().st_size

    if max_keep > 0:
        existing = sorted(
            (p for p in backups_dir.glob("*.json") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in existing[max_keep:]:
            stale.unlink(missing_ok=True)

    return BackupInfo(
        id=backup_id,
        filename=filename,
        created_at=created_at,
        version=cfg.version,
        rules_count=len(cfg.rules),
        size_bytes=size_bytes,
    )


def list_rules_backups(backups_dir: Path) -> list[BackupInfo]:
    """List automatic rule backup snapshots newest-first."""
    if not backups_dir.exists() or not backups_dir.is_dir():
        return []
    backups: list[BackupInfo] = []
    for path in backups_dir.glob("*.json"):
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            cfg = RulesConfig.model_validate(raw)
            stat = path.stat()
            created_at = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            backups.append(
                BackupInfo(
                    id=path.stem,
                    filename=path.name,
                    created_at=created_at,
                    version=cfg.version,
                    rules_count=len(cfg.rules),
                    size_bytes=stat.st_size,
                )
            )
        except Exception:
            continue
    backups.sort(key=lambda b: (b.created_at, b.id), reverse=True)
    return backups


def get_backup_path(backups_dir: Path, backup_id: str) -> Path | None:
    """Resolve and validate a backup file path, or None if missing."""
    path = _safe_child_path(backups_dir, backup_id)
    if not path.exists() or not path.is_file():
        return None
    return path


def restore_rules_backup(
    rules_path: Path,
    backups_dir: Path,
    backup_id: str,
) -> tuple[int, int, str, str | None]:
    """Restore a validated backup snapshot into rules_path (saving current state first)."""
    backup_path = get_backup_path(backups_dir, backup_id)
    if backup_path is None:
        raise FileNotFoundError(f"Backup nicht gefunden: {backup_id}")

    raw_backup, backup_cfg = _load_target_rules(backup_path)
    pre_backup = create_rules_backup(rules_path, backups_dir)
    _atomic_write_json(rules_path, raw_backup)
    etag = _compute_etag(raw_backup, backup_cfg.version)
    return (
        backup_cfg.version,
        len(backup_cfg.rules),
        etag,
        pre_backup.id if pre_backup is not None else None,
    )


def merge_proposal_into_rules(
    rules_path: Path,
    proposals_dir: Path,
    backups_dir: Path,
    proposal_id: str,
    *,
    rule_indices: list[int] | None = None,
    overwrite_conflicts: bool = False,
) -> AdminMergeResponse:
    """Selectively merge a stored proposal into central server rules with auto-backup."""
    record = get_proposal_raw(proposals_dir, proposal_id)
    if record is None:
        raise FileNotFoundError(f"Vorschlag nicht gefunden: {proposal_id}")

    payload_raw = record.get("payload")
    if not isinstance(payload_raw, dict):
        raise ValueError("Ungültige Vorschlagsdaten (payload fehlt).")
    proposal_cfg = RulesConfig.model_validate(payload_raw)
    PrivacyReducer(proposal_cfg)

    if rule_indices is None:
        selected_indices = list(range(len(proposal_cfg.rules)))
    else:
        seen_idx: set[int] = set()
        selected_indices = []
        for idx in rule_indices:
            if idx < 0 or idx >= len(proposal_cfg.rules):
                raise ValueError(f"Regel-Index außerhalb des Bereichs: {idx}")
            if idx not in seen_idx:
                seen_idx.add(idx)
                selected_indices.append(idx)

    raw_target, current_cfg = _load_target_rules(rules_path)
    existing_rules: list[Rule] = list(current_cfg.rules)

    by_match: dict[tuple[tuple[str, object], ...], list[int]] = defaultdict(list)
    for pos, old_rule in enumerate(existing_rules):
        by_match[_match_signature(old_rule)].append(pos)

    added = 0
    updated = 0
    skipped_duplicates = 0
    conflicts = 0

    for idx in selected_indices:
        incoming = proposal_cfg.rules[idx]
        sig = _match_signature(incoming)
        matching_positions = by_match.get(sig, [])
        if any(
            _rule_outcome_signature(existing_rules[pos]) == _rule_outcome_signature(incoming)
            for pos in matching_positions
        ):
            skipped_duplicates += 1
            continue
        if matching_positions:
            if overwrite_conflicts:
                existing_rules[matching_positions[0]] = incoming
                updated += 1
            else:
                conflicts += 1
            continue
        existing_rules.append(incoming)
        by_match[sig].append(len(existing_rules) - 1)
        added += 1

    backup_id: str | None = None
    if added > 0 or updated > 0 or not rules_path.exists():
        backup = create_rules_backup(rules_path, backups_dir)
        backup_id = backup.id if backup is not None else None
        new_version = (
            max(current_cfg.version + 1, proposal_cfg.version)
            if rules_path.exists()
            else max(1, proposal_cfg.version)
        )
        output_payload: dict[str, object] = {"version": new_version}
        if "browsers" in raw_target:
            output_payload["browsers"] = raw_target["browsers"]
        if "ignore_apps" in raw_target:
            output_payload["ignore_apps"] = raw_target["ignore_apps"]
        output_payload["rules"] = [r.model_dump(exclude_none=True) for r in existing_rules]
        if "fallback" in raw_target:
            output_payload["fallback"] = raw_target["fallback"]

        merged_cfg = RulesConfig.model_validate(output_payload)
        PrivacyReducer(merged_cfg)
        _atomic_write_json(rules_path, output_payload)
        final_version = merged_cfg.version
        final_count = len(merged_cfg.rules)
        final_etag = _compute_etag(output_payload, final_version)
    else:
        final_version = current_cfg.version
        final_count = len(current_cfg.rules)
        final_etag = _compute_etag(raw_target, final_version)

    set_proposal_status(proposals_dir, proposal_id, "merged")

    return AdminMergeResponse(
        proposal_id=proposal_id,
        version=final_version,
        rules_count=final_count,
        etag=final_etag,
        added=added,
        updated=updated,
        skipped_duplicates=skipped_duplicates,
        conflicts=conflicts,
        backup_id=backup_id,
    )
