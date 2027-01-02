"""FastAPI server app for Activity Tracker (Phase 3)."""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Body, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import ValidationError

from activity_tracker.models import RulesConfig
from activity_tracker.reducer import PrivacyReducer
from activity_tracker.server.auth import (
    DeviceIdentity,
    TokenRegistry,
    extract_bearer_token,
    verify_admin_token,
)
from activity_tracker.server.mcp import ActivityTrackerMCP
from activity_tracker.server.proposals import (
    create_rules_backup,
    delete_proposal,
    get_backup_path,
    get_proposal_detail,
    get_proposal_raw,
    list_proposals,
    list_rules_backups,
    merge_proposal_into_rules,
    restore_rules_backup,
    save_proposal,
    set_proposal_status,
)
from activity_tracker.server.schemas import (
    AdminMergeRequest,
    AdminMergeResponse,
    AdminStatusResponse,
    BackupInfo,
    HealthResponse,
    ProposalDetail,
    ProposalSubmitRequest,
    ProposalSummary,
    RulesUploadResponse,
    SliceBatchRequest,
    SliceBatchResponse,
)
from activity_tracker.server.storage import (
    PostgresServerStorage,
    ServerStorage,
    SqliteServerStorage,
)
from activity_tracker.server.web import (
    render_admin_html,
    render_portal_html,
    render_unix_setup_sh,
    render_windows_setup_ps1,
)

DEFAULT_REPO_ZIP_URL = "https://github.com/Toru8u/activity-tracker/archive/refs/heads/main.zip"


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
    *,
    repo_zip_url: str | None = None,
    grafana_url: str | None = None,
) -> FastAPI:
    """Application factory for the Activity Tracker Heimnetz server."""
    effective_rules_path = (
        rules_path
        if rules_path is not None
        else Path(os.environ.get("ACTIVITY_TRACKER_RULES_PATH", "/data/rules.local.json"))
    )
    proposals_dir = effective_rules_path.parent / "proposals"
    backups_dir = effective_rules_path.parent / "rules_backups"
    effective_admin_token = (
        admin_token.strip()
        if admin_token is not None
        else os.environ.get("ACTIVITY_TRACKER_ADMIN_TOKEN", "").strip()
    ) or None
    effective_repo_zip_url = (
        repo_zip_url.strip()
        if repo_zip_url is not None
        else os.environ.get("ACTIVITY_TRACKER_REPO_ZIP_URL", DEFAULT_REPO_ZIP_URL).strip()
    ) or DEFAULT_REPO_ZIP_URL
    configured_grafana_url = (
        grafana_url.strip()
        if grafana_url is not None
        else os.environ.get("GRAFANA_URL", "").strip()
    ) or None
    resolved_storage = storage
    resolved_tokens = tokens

    def _resolve_urls(request: Request) -> tuple[str, str]:
        public_override = os.environ.get("ACTIVITY_TRACKER_PUBLIC_URL", "").strip().rstrip("/")
        server_url = public_override or str(request.base_url).rstrip("/")
        if configured_grafana_url:
            return server_url, configured_grafana_url.rstrip("/")
        parsed = urlparse(server_url)
        host = parsed.hostname or "127.0.0.1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        g_port = os.environ.get("GRAFANA_PORT", "3000").strip() or "3000"
        scheme = parsed.scheme or "http"
        return server_url, f"{scheme}://{host}:{g_port}"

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

    def _require_auth(authorization: str | None) -> DeviceIdentity:
        registry = resolved_tokens if resolved_tokens is not None else TokenRegistry()
        identity = registry.authenticate(authorization)
        if identity is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing Bearer token.",
            )
        return identity

    def _require_auth_or_admin(authorization: str | None) -> DeviceIdentity:
        registry = resolved_tokens if resolved_tokens is not None else TokenRegistry()
        identity = registry.authenticate(authorization)
        if identity is not None:
            return identity
        if effective_admin_token and verify_admin_token(authorization, effective_admin_token):
            return DeviceIdentity(person_id="admin", device_id="admin_web")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing Bearer token.",
        )

    def _require_admin(authorization: str | None) -> None:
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
                detail="Admin token required.",
            )

    # --- Web portal, icons, manifests & setup scripts ---

    def _load_asset_bytes(filename: str) -> bytes:
        return (
            importlib.resources.files("activity_tracker.server")
            .joinpath("assets", filename)
            .read_bytes()
        )

    def _build_manifest(*, name: str, short_name: str, start_url: str) -> dict[str, object]:
        return {
            "name": name,
            "short_name": short_name,
            "start_url": start_url,
            "scope": "/",
            "display": "standalone",
            "background_color": "#0d1117",
            "theme_color": "#0d1117",
            "icons": [
                {
                    "src": "/icon-192.png",
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "any maskable",
                },
                {
                    "src": "/icon-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any maskable",
                },
                {
                    "src": "/icon.svg",
                    "sizes": "any",
                    "type": "image/svg+xml",
                    "purpose": "any",
                },
            ],
        }

    @app.get("/icon.svg")
    def icon_svg() -> Response:
        return Response(
            content=_load_asset_bytes("icon.svg"),
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/apple-touch-icon.png")
    def apple_touch_icon() -> Response:
        return Response(
            content=_load_asset_bytes("apple-touch-icon.png"),
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/icon-192.png")
    def icon_192() -> Response:
        return Response(
            content=_load_asset_bytes("icon-192.png"),
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/icon-512.png")
    def icon_512() -> Response:
        return Response(
            content=_load_asset_bytes("icon-512.png"),
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/favicon.ico")
    def favicon_ico() -> Response:
        return Response(
            content=_load_asset_bytes("apple-touch-icon.png"),
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/manifest.webmanifest")
    def portal_manifest() -> JSONResponse:
        return JSONResponse(
            content=_build_manifest(
                name="Activity Tracker",
                short_name="Activity",
                start_url="/",
            ),
            media_type="application/manifest+json",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/admin/manifest.webmanifest")
    def admin_manifest() -> JSONResponse:
        return JSONResponse(
            content=_build_manifest(
                name="Activity Tracker Admin",
                short_name="AT Admin",
                start_url="/admin",
            ),
            media_type="application/manifest+json",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/", response_class=HTMLResponse)
    def portal_page(request: Request) -> HTMLResponse:
        server_url, g_url = _resolve_urls(request)
        payload, version, _ = load_server_rules_with_etag(effective_rules_path)
        rules_list = payload.get("rules", [])
        rules_count = len(rules_list) if isinstance(rules_list, list) else 0
        return HTMLResponse(
            content=render_portal_html(
                server_url=server_url,
                grafana_url=g_url,
                rules_version=version,
                rules_count=rules_count,
            )
        )

    @app.get("/admin", response_class=HTMLResponse)
    def admin_page(request: Request) -> HTMLResponse:
        server_url, g_url = _resolve_urls(request)
        return HTMLResponse(
            content=render_admin_html(
                server_url=server_url,
                grafana_url=g_url,
                admin_enabled=effective_admin_token is not None,
            )
        )

    @app.get("/setup/windows.ps1", response_class=PlainTextResponse)
    def setup_windows_script(request: Request) -> PlainTextResponse:
        server_url, _ = _resolve_urls(request)
        return PlainTextResponse(
            content=render_windows_setup_ps1(
                server_url=server_url,
                repo_zip_url=effective_repo_zip_url,
            ),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'inline; filename="setup-windows.ps1"'},
        )

    @app.get("/setup/unix.sh", response_class=PlainTextResponse)
    def setup_unix_script(request: Request) -> PlainTextResponse:
        server_url, _ = _resolve_urls(request)
        return PlainTextResponse(
            content=render_unix_setup_sh(
                server_url=server_url,
                repo_zip_url=effective_repo_zip_url,
            ),
            media_type="text/x-shellscript; charset=utf-8",
            headers={"Content-Disposition": 'inline; filename="setup-unix.sh"'},
        )

    # --- Client API ---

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
        _require_admin(authorization)

        try:
            cfg = RulesConfig.model_validate(payload)
            PrivacyReducer(cfg)
        except (ValidationError, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid rules payload: {exc}",
            ) from exc

        create_rules_backup(effective_rules_path, backups_dir)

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

    @app.post(
        "/api/v1/proposals",
        response_model=ProposalSummary,
        status_code=status.HTTP_201_CREATED,
    )
    def submit_proposal(
        payload: ProposalSubmitRequest,
        authorization: str | None = Header(default=None),
    ) -> ProposalSummary:
        identity = _require_auth_or_admin(authorization)
        return save_proposal(
            proposals_dir,
            person_id=identity.person_id,
            device_id=identity.device_id,
            rules_payload={
                "version": payload.version,
                "rules": [r.model_dump(exclude_none=True) for r in payload.rules],
            },
            note=payload.note,
        )

    # --- Admin API ---

    @app.get("/api/v1/admin/status", response_model=AdminStatusResponse)
    def admin_status(
        authorization: str | None = Header(default=None),
    ) -> AdminStatusResponse:
        _require_admin(authorization)
        payload, version, etag = load_server_rules_with_etag(effective_rules_path)
        rules_list = payload.get("rules", [])
        rules_count = len(rules_list) if isinstance(rules_list, list) else 0
        proposals = list_proposals(proposals_dir)
        pending = sum(1 for p in proposals if p.status == "pending")
        backups = list_rules_backups(backups_dir)
        return AdminStatusResponse(
            rules_version=version,
            rules_count=rules_count,
            etag=etag,
            pending_proposals=pending,
            total_proposals=len(proposals),
            backups_count=len(backups),
        )

    @app.get("/api/v1/admin/rules")
    def admin_download_rules(
        authorization: str | None = Header(default=None),
    ) -> Response:
        _require_admin(authorization)
        payload, _, etag = load_server_rules_with_etag(effective_rules_path)
        return JSONResponse(
            content=payload,
            headers={
                "ETag": etag,
                "Content-Disposition": 'attachment; filename="rules.local.json"',
            },
        )

    @app.get("/api/v1/admin/proposals", response_model=list[ProposalSummary])
    def admin_list_proposals(
        authorization: str | None = Header(default=None),
    ) -> list[ProposalSummary]:
        _require_admin(authorization)
        return list_proposals(proposals_dir)

    @app.get("/api/v1/admin/proposals/{proposal_id}", response_model=ProposalDetail)
    def admin_get_proposal(
        proposal_id: str,
        authorization: str | None = Header(default=None),
    ) -> ProposalDetail:
        _require_admin(authorization)
        try:
            detail = get_proposal_detail(proposals_dir, effective_rules_path, proposal_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        if detail is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vorschlag nicht gefunden.")
        return detail

    @app.get("/api/v1/admin/proposals/{proposal_id}/download")
    def admin_download_proposal(
        proposal_id: str,
        authorization: str | None = Header(default=None),
    ) -> Response:
        _require_admin(authorization)
        try:
            record = get_proposal_raw(proposals_dir, proposal_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        if record is None or not isinstance(record.get("payload"), dict):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vorschlag nicht gefunden.")
        filename = str(record.get("filename", f"rules_proposal_{proposal_id}.json")).replace('"', "")
        return JSONResponse(
            content=record["payload"],
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post(
        "/api/v1/admin/proposals/{proposal_id}/merge",
        response_model=AdminMergeResponse,
    )
    def admin_merge_proposal(
        proposal_id: str,
        req: AdminMergeRequest,
        authorization: str | None = Header(default=None),
    ) -> AdminMergeResponse:
        _require_admin(authorization)
        try:
            return merge_proposal_into_rules(
                effective_rules_path,
                proposals_dir,
                backups_dir,
                proposal_id,
                rule_indices=req.rule_indices,
                overwrite_conflicts=req.overwrite_conflicts,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except (ValueError, ValidationError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc

    @app.post(
        "/api/v1/admin/proposals/{proposal_id}/dismiss",
        response_model=ProposalSummary,
    )
    def admin_dismiss_proposal(
        proposal_id: str,
        authorization: str | None = Header(default=None),
    ) -> ProposalSummary:
        _require_admin(authorization)
        try:
            updated = set_proposal_status(proposals_dir, proposal_id, "dismissed")
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vorschlag nicht gefunden.")
        return updated

    @app.delete("/api/v1/admin/proposals/{proposal_id}")
    def admin_delete_proposal(
        proposal_id: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, object]:
        _require_admin(authorization)
        try:
            deleted = delete_proposal(proposals_dir, proposal_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vorschlag nicht gefunden.")
        return {"deleted": True, "id": proposal_id}

    @app.get("/api/v1/admin/backups", response_model=list[BackupInfo])
    def admin_list_backups(
        authorization: str | None = Header(default=None),
    ) -> list[BackupInfo]:
        _require_admin(authorization)
        return list_rules_backups(backups_dir)

    @app.get("/api/v1/admin/backups/{backup_id}/download")
    def admin_download_backup(
        backup_id: str,
        authorization: str | None = Header(default=None),
    ) -> Response:
        _require_admin(authorization)
        try:
            backup_path = get_backup_path(backups_dir, backup_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        if backup_path is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Backup nicht gefunden.")
        payload = json.loads(backup_path.read_text(encoding="utf-8"))
        return JSONResponse(
            content=payload,
            headers={"Content-Disposition": f'attachment; filename="{backup_path.name}"'},
        )

    @app.post(
        "/api/v1/admin/backups/{backup_id}/restore",
        response_model=RulesUploadResponse,
    )
    def admin_restore_backup(
        backup_id: str,
        authorization: str | None = Header(default=None),
    ) -> Response:
        _require_admin(authorization)
        try:
            version, rules_count, etag, _pre_id = restore_rules_backup(
                effective_rules_path, backups_dir, backup_id
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        body = RulesUploadResponse(version=version, rules_count=rules_count, etag=etag)
        return JSONResponse(content=body.model_dump(), headers={"ETag": etag})

    mcp_handler = ActivityTrackerMCP(
        get_storage=lambda: resolved_storage,
        get_identities=lambda: (
            resolved_tokens.list_identities() if resolved_tokens is not None else []
        ),
        rules_path=effective_rules_path,
        proposals_dir=proposals_dir,
        backups_dir=backups_dir,
    )

    @app.post("/mcp")
    async def mcp_endpoint(
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> Response:
        _require_admin(authorization)
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error."}},
            )
        http_status, body = mcp_handler.handle_payload(payload)
        if body is None:
            return Response(status_code=http_status)
        return JSONResponse(status_code=http_status, content=body)

    @app.get("/mcp")
    def mcp_get_not_allowed(
        authorization: str | None = Header(default=None),
    ) -> Response:
        _require_admin(authorization)
        return Response(
            status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
            headers={"Allow": "POST, DELETE"},
        )

    @app.delete("/mcp")
    def mcp_delete_noop(
        authorization: str | None = Header(default=None),
    ) -> Response:
        _require_admin(authorization)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app
