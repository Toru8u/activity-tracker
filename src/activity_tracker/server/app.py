"""FastAPI server app for Activity Tracker (Phase 3)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, Header, HTTPException, Response, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from activity_tracker.models import RulesConfig
from activity_tracker.reducer import PrivacyReducer
from activity_tracker.server.auth import TokenRegistry, extract_bearer_token, verify_admin_token
from activity_tracker.server.schemas import (
    HealthResponse,
    RulesUploadResponse,
    SliceBatchRequest,
    SliceBatchResponse,
)
from activity_tracker.server.storage import (
    PostgresServerStorage,
    ServerStorage,
    SqliteServerStorage,
)


def load_server_rules_with_etag(rules_path: Path) -> tuple[dict[str, object], int, str]:
    """Load, validate, and hash the central family rules overlay file."""
    if not rules_path.exists():
        payload: dict[str, object] = {"version": 1, "rules": []}
        cfg = RulesConfig.model_validate(payload)
    else:
        raw_text = rules_path.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
        cfg = RulesConfig.model_validate(payload)
        PrivacyReducer(cfg)

    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    etag = f'"rules-v{cfg.version}-{digest}"'
    return payload, cfg.version, etag


def bootstrap_grafana_provisioning(
    source_dir: Path,
    target_dir: Path,
    *,
    overwrite: bool = False,
) -> int:
    """Copy bundled Grafana provisioning files into a shared volume (Arcane-friendly)."""
    if not source_dir.exists() or not source_dir.is_dir():
        return 0
    copied = 0
    target_dir.mkdir(parents=True, exist_ok=True)
    for src_file in sorted(source_dir.rglob("*")):
        if not src_file.is_file():
            continue
        rel = src_file.relative_to(source_dir)
        dst_file = target_dir / rel
        if dst_file.exists() and not overwrite:
            continue
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
        copied += 1
    return copied


def _build_storage_from_env() -> ServerStorage:
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn:
        raise RuntimeError("DATABASE_URL environment variable is required.")
    if dsn.startswith("sqlite://"):
        db_file = dsn.removeprefix("sqlite:///") if dsn.startswith("sqlite:///") else dsn.removeprefix("sqlite://")
        return SqliteServerStorage(Path(db_file))
    return PostgresServerStorage(dsn)


def _build_tokens_from_env() -> TokenRegistry:
    raw_json = os.environ.get("ACTIVITY_TRACKER_TOKENS_JSON", "").strip()
    tokens_file = os.environ.get("ACTIVITY_TRACKER_TOKENS_FILE", "").strip()
    if raw_json:
        return TokenRegistry.from_json_string(raw_json)
    if tokens_file:
        return TokenRegistry.from_json_file(Path(tokens_file))
    return TokenRegistry()


def create_app(
    storage: ServerStorage | None = None,
    tokens: TokenRegistry | None = None,
    rules_path: Path | None = None,
    admin_token: str | None = None,
) -> FastAPI:
    """Application factory for the Activity Tracker Heimnetz server."""
    effective_rules_path = (
        rules_path
        if rules_path is not None
        else Path(os.environ.get("ACTIVITY_TRACKER_RULES_PATH", "/data/rules.local.json"))
    )
    effective_admin_token = (
        admin_token.strip()
        if admin_token is not None
        else os.environ.get("ACTIVITY_TRACKER_ADMIN_TOKEN", "").strip()
    ) or None
    resolved_storage = storage
    resolved_tokens = tokens

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        nonlocal resolved_storage, resolved_tokens
        if resolved_storage is None:
            resolved_storage = _build_storage_from_env()
        if resolved_tokens is None:
            resolved_tokens = _build_tokens_from_env()

        resolved_storage.ensure_schema()

        prov_target = os.environ.get("GRAFANA_PROVISIONING_TARGET", "").strip()
        if prov_target:
            prov_source = Path(
                os.environ.get("GRAFANA_PROVISIONING_SOURCE", "/app/grafana-defaults")
            )
            overwrite = os.environ.get("GRAFANA_PROVISIONING_OVERWRITE", "false").lower() in (
                "1",
                "true",
                "yes",
            )
            bootstrap_grafana_provisioning(prov_source, Path(prov_target), overwrite=overwrite)

        yield
        resolved_storage.close()

    app = FastAPI(
        title="Activity Tracker Server",
        version="0.1.0",
        lifespan=lifespan,
    )

    def _require_auth(authorization: str | None):
        registry = resolved_tokens if resolved_tokens is not None else TokenRegistry()
        identity = registry.authenticate(authorization)
        if identity is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing Bearer token.",
            )
        return identity

    @app.get("/api/v1/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        _, version, _ = load_server_rules_with_etag(effective_rules_path)
        return HealthResponse(status="ok", rules_version=version)

    @app.post("/api/v1/slices/batch", response_model=SliceBatchResponse)
    def upload_slices_batch(
        payload: SliceBatchRequest,
        authorization: str | None = Header(default=None),
    ) -> SliceBatchResponse:
        identity = _require_auth(authorization)
        if identity.person_id != payload.person_id or identity.device_id != payload.device_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Token identity does not match request person_id/device_id.",
            )
        if resolved_storage is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Storage backend not initialized.",
            )
        accepted, deleted, synced_at = resolved_storage.ingest_batch(
            person_id=payload.person_id,
            device_id=payload.device_id,
            slices=payload.slices,
            replace_window=payload.replace_window,
            window_start=payload.window_start,
            window_end=payload.window_end,
        )
        return SliceBatchResponse(accepted=accepted, deleted=deleted, synced_at=synced_at)

    @app.get("/api/v1/rules", response_model=None)
    def get_rules(
        authorization: str | None = Header(default=None),
        if_none_match: str | None = Header(default=None),
    ) -> Response:
        _require_auth(authorization)
        payload, _, etag = load_server_rules_with_etag(effective_rules_path)
        if if_none_match is not None and if_none_match.strip() == etag:
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers={"ETag": etag})
        return JSONResponse(content=payload, headers={"ETag": etag})

    @app.put("/api/v1/rules", response_model=RulesUploadResponse)
    def put_rules(
        payload: dict[str, object] = Body(...),
        authorization: str | None = Header(default=None),
    ) -> Response:
        if not effective_admin_token:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Admin rules upload is disabled (ACTIVITY_TRACKER_ADMIN_TOKEN not configured).",
            )
        if extract_bearer_token(authorization) is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing Bearer token.",
            )
        if not verify_admin_token(authorization, effective_admin_token):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin token required to update rules.",
            )

        try:
            cfg = RulesConfig.model_validate(payload)
            PrivacyReducer(cfg)
        except (ValidationError, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid rules payload: {exc}",
            ) from exc

        effective_rules_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = effective_rules_path.with_suffix(effective_rules_path.suffix + ".tmp")
        tmp_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        tmp_path.replace(effective_rules_path)

        _, version, etag = load_server_rules_with_etag(effective_rules_path)
        body = RulesUploadResponse(version=version, rules_count=len(cfg.rules), etag=etag)
        return JSONResponse(content=body.model_dump(), headers={"ETag": etag})

    return app
