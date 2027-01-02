"""Stateless Streamable HTTP MCP handler (JSON-RPC 2.0, MCP 2025-03-26)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from activity_tracker.server.analytics import (
    compute_activity_summary,
    compute_daily_breakdown,
    compute_gap_review_recommendations,
    compute_hourly_patterns,
    compute_period_comparison,
    compute_persons_and_devices,
    compute_rules_and_proposals_status,
)
from activity_tracker.server.auth import DeviceIdentity
from activity_tracker.server.storage import ServerStorage

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

_READ_ONLY_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_persons_and_devices",
        "description": (
            "Übersicht über alle Personen und Geräte inkl. Sync-Status (ok / stale / never_synced), "
            "letztem Sync, Gesamtzeit, Nutzungszeit im Zeitraum, Anteil 'Sonstiges' / Browser-Fallback "
            "und Flag, ob eine Gap-Analyse empfohlen wird."
        ),
        "annotations": _READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3660,
                    "default": 10,
                    "description": "Zeitraum in lokalen Tagen (Standard: 10).",
                },
                "stale_hours": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 8760,
                    "default": 48,
                    "description": "Stunden ohne Sync, ab denen ein Gerät als 'stale' markiert wird.",
                },
                "timezone": {
                    "type": "string",
                    "description": "Optionale IANA-Zeitzone (Standard: Europe/Berlin).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_gap_review_recommendations",
        "description": (
            "Prüft pro Person und Gerät, wie viel Nutzungszeit nicht zugeordnet wurde ('Sonstiges' bzw. "
            "optional hoher 'Browsing / Browser'-Fallback) und gibt konkrete Empfehlungen aus, wer den "
            "Shortcut 'Regeln pruefen' starten sollte — inkl. Hinweis auf bereits offene Vorschläge in /admin."
        ),
        "annotations": _READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 3660, "default": 10},
                "person_id": {"type": "string", "description": "Optionaler Filter auf eine Person."},
                "device_id": {"type": "string", "description": "Optionaler Filter auf ein Gerät."},
                "unclassified_threshold_pct": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 100,
                    "default": 5.0,
                    "description": "Prozent-Schwelle für 'Sonstiges' (Standard: 5%).",
                },
                "unclassified_min_minutes": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 15,
                    "description": "Mindestminuten in 'Sonstiges' für eine Empfehlung (Standard: 15 Min).",
                },
                "browser_fallback_threshold_pct": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 100,
                    "default": 35.0,
                    "description": "Prozent-Schwelle für allgemeinen 'Browsing / Browser'-Fallback (Standard: 35%).",
                },
                "browser_fallback_min_minutes": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 60,
                    "description": "Mindestminuten im Browser-Fallback für einen Hinweis (Standard: 60 Min).",
                },
                "timezone": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_activity_summary",
        "description": (
            "Aggregierte Nutzungsauswertung: Gesamtzeit, aktive Tage, Schnitt pro Tag sowie "
            "Aufschlüsselung nach Person, Gerät, Kategorie und Top-20 App-Labels."
        ),
        "annotations": _READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 3660, "default": 7},
                "from_date": {"type": "string", "description": "Startdatum lokal (YYYY-MM-DD)."},
                "to_date": {"type": "string", "description": "Enddatum lokal inklusiv (YYYY-MM-DD)."},
                "person_id": {"type": "string"},
                "device_id": {"type": "string"},
                "category": {"type": "string"},
                "timezone": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_daily_breakdown",
        "description": (
            "Tagesübersicht pro Person inkl. Wochentag, beteiligter Geräte, erster & letzter "
            "Aktivität (lokale Uhrzeit), Dauer, 'Sonstiges'-Anteil und Stunden pro Kategorie."
        ),
        "annotations": _READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 3660, "default": 10},
                "from_date": {"type": "string"},
                "to_date": {"type": "string"},
                "person_id": {"type": "string"},
                "device_id": {"type": "string"},
                "category": {"type": "string"},
                "timezone": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_hourly_patterns",
        "description": (
            "Zeitliche Nutzungsmuster nach Stunde (0-23), Wochentag (Mo-So), Werktag vs. Wochenende "
            "sowie Spätnutzung ab late_hour_start (Standard: 21 Uhr)."
        ),
        "annotations": _READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 3660, "default": 14},
                "from_date": {"type": "string"},
                "to_date": {"type": "string"},
                "person_id": {"type": "string"},
                "device_id": {"type": "string"},
                "category": {"type": "string"},
                "late_hour_start": {"type": "integer", "minimum": 0, "maximum": 23, "default": 21},
                "timezone": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "compare_periods",
        "description": (
            "Vergleicht zwei lokale Datumszeiträume (A vs. B) inkl. Delta in Stunden/Prozent "
            "insgesamt, pro Kategorie und pro Person."
        ),
        "annotations": _READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "period_a_start": {"type": "string", "description": "YYYY-MM-DD"},
                "period_a_end": {"type": "string", "description": "YYYY-MM-DD"},
                "period_b_start": {"type": "string", "description": "YYYY-MM-DD"},
                "period_b_end": {"type": "string", "description": "YYYY-MM-DD"},
                "person_id": {"type": "string"},
                "device_id": {"type": "string"},
                "timezone": {"type": "string"},
            },
            "required": ["period_a_start", "period_a_end", "period_b_start", "period_b_end"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_rules_and_proposals_status",
        "description": (
            "Liefert aktive Regel-Version, Kategorien, Backup-Anzahl sowie alle eingereichten "
            "Regel-Vorschläge (offen / gemerged / verworfen)."
        ),
        "annotations": _READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _as_int(value: Any, default: int, name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Parameter '{name}' muss eine Ganzzahl sein.")
    return value


def _as_float(value: Any, default: float, name: str) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Parameter '{name}' muss eine Zahl sein.")
    return float(value)


def _as_opt_str(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Parameter '{name}' muss ein Text sein.")
    cleaned = value.strip()
    return cleaned or None


def _as_req_str(args: dict[str, Any], name: str) -> str:
    val = _as_opt_str(args.get(name), name)
    if not val:
        raise ValueError(f"Pflichtparameter '{name}' fehlt.")
    return val


class ActivityTrackerMCP:
    """Stateless JSON-RPC 2.0 MCP server exposing read-only Activity Tracker analytics."""

    def __init__(
        self,
        *,
        get_storage: Callable[[], ServerStorage | None],
        get_identities: Callable[[], list[DeviceIdentity]],
        rules_path: Path,
        proposals_dir: Path,
        backups_dir: Path,
        server_version: str = "0.1.0",
    ) -> None:
        self._get_storage = get_storage
        self._get_identities = get_identities
        self._rules_path = rules_path
        self._proposals_dir = proposals_dir
        self._backups_dir = backups_dir
        self._server_version = server_version

    def _require_storage(self) -> ServerStorage:
        st = self._get_storage()
        if st is None:
            raise RuntimeError("Storage backend not initialized.")
        return st

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "list_persons_and_devices":
            return compute_persons_and_devices(
                self._require_storage(),
                configured_identities=self._get_identities(),
                proposals_dir=self._proposals_dir,
                days=_as_int(args.get("days"), 10, "days"),
                stale_hours=_as_int(args.get("stale_hours"), 48, "stale_hours"),
                tz_name=_as_opt_str(args.get("timezone"), "timezone"),
            )

        if name == "get_gap_review_recommendations":
            return compute_gap_review_recommendations(
                self._require_storage(),
                configured_identities=self._get_identities(),
                proposals_dir=self._proposals_dir,
                days=_as_int(args.get("days"), 10, "days"),
                person_id=_as_opt_str(args.get("person_id"), "person_id"),
                device_id=_as_opt_str(args.get("device_id"), "device_id"),
                unclassified_threshold_pct=_as_float(
                    args.get("unclassified_threshold_pct"), 5.0, "unclassified_threshold_pct"
                ),
                unclassified_min_minutes=_as_int(
                    args.get("unclassified_min_minutes"), 15, "unclassified_min_minutes"
                ),
                browser_fallback_threshold_pct=_as_float(
                    args.get("browser_fallback_threshold_pct"),
                    35.0,
                    "browser_fallback_threshold_pct",
                ),
                browser_fallback_min_minutes=_as_int(
                    args.get("browser_fallback_min_minutes"), 60, "browser_fallback_min_minutes"
                ),
                tz_name=_as_opt_str(args.get("timezone"), "timezone"),
            )

        if name == "get_activity_summary":
            return compute_activity_summary(
                self._require_storage(),
                days=_as_int(args.get("days"), 7, "days"),
                from_date=_as_opt_str(args.get("from_date"), "from_date"),
                to_date=_as_opt_str(args.get("to_date"), "to_date"),
                person_id=_as_opt_str(args.get("person_id"), "person_id"),
                device_id=_as_opt_str(args.get("device_id"), "device_id"),
                category=_as_opt_str(args.get("category"), "category"),
                tz_name=_as_opt_str(args.get("timezone"), "timezone"),
            )

        if name == "get_daily_breakdown":
            return compute_daily_breakdown(
                self._require_storage(),
                days=_as_int(args.get("days"), 10, "days"),
                from_date=_as_opt_str(args.get("from_date"), "from_date"),
                to_date=_as_opt_str(args.get("to_date"), "to_date"),
                person_id=_as_opt_str(args.get("person_id"), "person_id"),
                device_id=_as_opt_str(args.get("device_id"), "device_id"),
                category=_as_opt_str(args.get("category"), "category"),
                tz_name=_as_opt_str(args.get("timezone"), "timezone"),
            )

        if name == "get_hourly_patterns":
            return compute_hourly_patterns(
                self._require_storage(),
                days=_as_int(args.get("days"), 14, "days"),
                from_date=_as_opt_str(args.get("from_date"), "from_date"),
                to_date=_as_opt_str(args.get("to_date"), "to_date"),
                person_id=_as_opt_str(args.get("person_id"), "person_id"),
                device_id=_as_opt_str(args.get("device_id"), "device_id"),
                category=_as_opt_str(args.get("category"), "category"),
                late_hour_start=_as_int(args.get("late_hour_start"), 21, "late_hour_start"),
                tz_name=_as_opt_str(args.get("timezone"), "timezone"),
            )

        if name == "compare_periods":
            return compute_period_comparison(
                self._require_storage(),
                period_a_start=_as_req_str(args, "period_a_start"),
                period_a_end=_as_req_str(args, "period_a_end"),
                period_b_start=_as_req_str(args, "period_b_start"),
                period_b_end=_as_req_str(args, "period_b_end"),
                person_id=_as_opt_str(args.get("person_id"), "person_id"),
                device_id=_as_opt_str(args.get("device_id"), "device_id"),
                tz_name=_as_opt_str(args.get("timezone"), "timezone"),
            )

        if name == "get_rules_and_proposals_status":
            return compute_rules_and_proposals_status(
                rules_path=self._rules_path,
                proposals_dir=self._proposals_dir,
                backups_dir=self._backups_dir,
            )

        raise KeyError(name)

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        """Handle a single JSON-RPC 2.0 request/notification; return None for notifications."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            req_id = message.get("id") if isinstance(message, dict) else None
            return _jsonrpc_error(req_id, -32600, "Invalid JSON-RPC 2.0 request.")

        method = message.get("method")
        req_id = message.get("id")
        is_notification = "id" not in message
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return None if is_notification else _jsonrpc_error(req_id, -32602, "params must be an object.")

        if not isinstance(method, str):
            return None if is_notification else _jsonrpc_error(req_id, -32600, "Missing method.")

        if is_notification or method.startswith("notifications/"):
            return None

        if method == "initialize":
            requested = str(params.get("protocolVersion", DEFAULT_PROTOCOL_VERSION))
            negotiated = (
                requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            )
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": "activity-tracker",
                        "version": self._server_version,
                    },
                },
            )

        if method == "ping":
            return _jsonrpc_result(req_id, {})

        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": MCP_TOOLS})

        if method == "resources/list":
            return _jsonrpc_result(req_id, {"resources": []})

        if method == "prompts/list":
            return _jsonrpc_result(req_id, {"prompts": []})

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not tool_name.strip():
                return _jsonrpc_error(req_id, -32602, "Missing tool name.")
            if not isinstance(arguments, dict):
                return _jsonrpc_error(req_id, -32602, "Tool arguments must be an object.")
            try:
                result = self._call_tool(tool_name, arguments)
            except KeyError:
                return _jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name}")
            except ValueError as exc:
                return _jsonrpc_result(
                    req_id,
                    {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    },
                )
            except Exception as exc:
                return _jsonrpc_result(
                    req_id,
                    {
                        "content": [{"type": "text", "text": f"Interner Fehler: {exc}"}],
                        "isError": True,
                    },
                )
            return _jsonrpc_result(
                req_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(result, ensure_ascii=False, indent=2),
                        }
                    ],
                    "structuredContent": result,
                    "isError": False,
                },
            )

        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")

    def handle_payload(self, payload: Any) -> tuple[int, Any | None]:
        """Handle single JSON-RPC object or batch array; return (http_status, json_body_or_none)."""
        if isinstance(payload, list):
            if not payload:
                return 400, _jsonrpc_error(None, -32600, "Empty JSON-RPC batch.")
            responses = [
                resp for item in payload if (resp := self.handle_message(item)) is not None
            ]
            if not responses:
                return 202, None
            return 200, responses

        response = self.handle_message(payload)
        if response is None:
            return 202, None
        return 200, response
