"""HTTP client for syncing reduced slices and central rules with the Phase 3 server."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

from activity_tracker.models import ActivitySlice, RulesConfig, ensure_utc
from activity_tracker.reducer import PrivacyReducer


class ServerSyncError(RuntimeError):
    """Raised when syncing with the central Activity Tracker server fails."""


@dataclass(frozen=True)
class PullRulesResult:
    """Result of pulling central rules overlay JSON with ETag caching."""

    updated: bool
    rules_count: int
    version: int
    etag: str | None
    cache_path: Path


@dataclass(frozen=True)
class PushBatchResult:
    """Result of uploading a batch of privacy-reduced slices."""

    accepted: int
    deleted: int
    synced_at: datetime


@dataclass(frozen=True)
class PushRulesResult:
    """Result of uploading the central rules overlay JSON."""

    version: int
    rules_count: int
    etag: str | None


@dataclass(frozen=True)
class SubmitProposalResult:
    """Result of submitting a privacy-reduced rule proposal to the server."""

    id: str
    person_id: str
    device_id: str
    submitted_at: str
    rules_count: int
    status: str


def _iso_utc(dt: datetime) -> str:
    return ensure_utc(dt).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ServerSyncClient:
    """Client for /api/v1/health, /api/v1/rules, and /api/v1/slices/batch."""

    def __init__(
        self,
        base_url: str,
        api_token: str,
        timeout_sec: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.strip().rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_token.strip()}"}
        self._client = httpx.Client(
            base_url=self._base_url,
            timeout=timeout_sec,
            headers=self._headers,
            transport=transport,
        )

    def __enter__(self) -> ServerSyncClient:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def health(self) -> dict[str, object]:
        try:
            resp = self._client.get("/api/v1/health")
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as exc:
            raise ServerSyncError(
                f"Server unter {self._base_url} nicht erreichbar: {exc}"
            ) from exc

    def pull_rules(self, cache_path: Path) -> PullRulesResult:
        """Fetch central rules overlay JSON with ETag/304 support and local offline cache."""
        etag_path = cache_path.with_suffix(".etag")
        headers: dict[str, str] = {}
        stored_etag: str | None = None
        if cache_path.exists() and etag_path.exists():
            candidate = etag_path.read_text(encoding="utf-8").strip()
            if candidate:
                stored_etag = candidate
                headers["If-None-Match"] = candidate

        try:
            resp = self._client.get("/api/v1/rules", headers=headers)
        except httpx.HTTPError as exc:
            raise ServerSyncError(
                f"Regeln konnten nicht von {self._base_url} geladen werden: {exc}"
            ) from exc

        if resp.status_code == 304:
            cached_cfg = RulesConfig.model_validate(json.loads(cache_path.read_text(encoding="utf-8")))
            return PullRulesResult(
                updated=False,
                rules_count=len(cached_cfg.rules),
                version=cached_cfg.version,
                etag=resp.headers.get("ETag") or stored_etag,
                cache_path=cache_path,
            )

        if resp.status_code != 200:
            raise ServerSyncError(
                f"Fehler beim Laden der Regeln ({resp.status_code}): {resp.text}"
            )

        try:
            payload = resp.json()
            cfg = RulesConfig.model_validate(payload)
            PrivacyReducer(cfg)
        except Exception as exc:
            raise ServerSyncError(f"Ungültige Regelantwort vom Server: {exc}") from exc

        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        etag = resp.headers.get("ETag")
        if etag:
            etag_path.write_text(etag.strip() + "\n", encoding="utf-8")

        return PullRulesResult(
            updated=True,
            rules_count=len(cfg.rules),
            version=cfg.version,
            etag=etag,
            cache_path=cache_path,
        )

    def push_batch(
        self,
        *,
        person_id: str,
        device_id: str,
        slices: Sequence[ActivitySlice],
        replace_window: bool = False,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> PushBatchResult:
        """Upload reduced slices matching docs/API_CONTRACT.md strictly."""
        body: dict[str, object] = {
            "person_id": person_id,
            "device_id": device_id,
            "replace_window": replace_window,
            "slices": [
                {
                    "slice_start": s.slice_start_iso(),
                    "category": s.category,
                    "app_label": s.app_label,
                    "active_sec": s.active_sec,
                }
                for s in slices
            ],
        }
        if window_start is not None:
            body["window_start"] = _iso_utc(window_start)
        if window_end is not None:
            body["window_end"] = _iso_utc(window_end)

        try:
            resp = self._client.post("/api/v1/slices/batch", json=body)
        except httpx.HTTPError as exc:
            raise ServerSyncError(
                f"Upload nach {self._base_url} fehlgeschlagen: {exc}"
            ) from exc

        if resp.status_code != 200:
            raise ServerSyncError(
                f"Server lehnte Batch-Upload ab ({resp.status_code}): {resp.text}"
            )

        data = resp.json()
        synced_raw = str(data["synced_at"]).replace("Z", "+00:00")
        return PushBatchResult(
            accepted=int(data["accepted"]),
            deleted=int(data["deleted"]),
            synced_at=ensure_utc(datetime.fromisoformat(synced_raw)),
        )

    def push_rules(self, rules_path: Path, *, admin_token: str | None = None) -> PushRulesResult:
        """Validate locally and upload a rules overlay JSON via PUT /api/v1/rules."""
        raw_text = rules_path.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
        cfg = RulesConfig.model_validate(payload)
        PrivacyReducer(cfg)

        headers: dict[str, str] = {}
        if admin_token:
            headers["Authorization"] = f"Bearer {admin_token.strip()}"

        try:
            resp = self._client.put("/api/v1/rules", json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise ServerSyncError(
                f"Upload der Regeln nach {self._base_url} fehlgeschlagen: {exc}"
            ) from exc

        if resp.status_code != 200:
            raise ServerSyncError(
                f"Server lehnte Regel-Upload ab ({resp.status_code}): {resp.text}"
            )

        data = resp.json()
        return PushRulesResult(
            version=int(data["version"]),
            rules_count=int(data["rules_count"]),
            etag=resp.headers.get("ETag") or data.get("etag"),
        )

    def submit_proposal(
        self,
        payload: dict[str, object],
        *,
        note: str = "",
    ) -> SubmitProposalResult:
        """Validate locally and submit a rule proposal via POST /api/v1/proposals."""
        rules_raw = payload.get("rules", [])
        version_raw = payload.get("version", 1)
        cfg = RulesConfig.model_validate({"version": version_raw, "rules": rules_raw})
        PrivacyReducer(cfg)

        body = {
            "version": cfg.version,
            "rules": [r.model_dump(exclude_none=True) for r in cfg.rules],
            "note": note.strip()[:300],
        }

        try:
            resp = self._client.post("/api/v1/proposals", json=body)
        except httpx.HTTPError as exc:
            raise ServerSyncError(
                f"Einreichen des Vorschlags an {self._base_url} fehlgeschlagen: {exc}"
            ) from exc

        if resp.status_code not in (200, 201):
            raise ServerSyncError(
                f"Server lehnte Vorschlag ab ({resp.status_code}): {resp.text}"
            )

        data = resp.json()
        return SubmitProposalResult(
            id=str(data["id"]),
            person_id=str(data["person_id"]),
            device_id=str(data["device_id"]),
            submitted_at=str(data["submitted_at"]),
            rules_count=int(data["rules_count"]),
            status=str(data["status"]),
        )
