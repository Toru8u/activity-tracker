"""End-to-end tests for Phase 3 server API, sync client, CLI offline mode, and Grafana bootstrap."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from activity_tracker.aggregator import floor_to_slice
from activity_tracker.aw_client import DiscoveredBuckets
from activity_tracker.cli import app
from activity_tracker.config import ProcessingConfig
from activity_tracker.models import ActivitySlice, RawEvent
from activity_tracker.server.app import bootstrap_grafana_provisioning, create_app
from activity_tracker.server.auth import DeviceIdentity, TokenRegistry
from activity_tracker.server.storage import SqliteServerStorage
from activity_tracker.storage import ActivityStorage
from activity_tracker.sync_client import ServerSyncClient, ServerSyncError


def _make_server(tmp_path: Path):
    storage = SqliteServerStorage(tmp_path / "server.sqlite")
    tokens = TokenRegistry(
        {
            "tok_p1_d1": DeviceIdentity(person_id="person_1", device_id="dev_1"),
            "tok_p1_d2": DeviceIdentity(person_id="person_1", device_id="dev_2"),
        }
    )
    rules_path = tmp_path / "rules.local.json"
    rules_path.write_text(
        json.dumps(
            {
                "version": 3,
                "rules": [
                    {
                        "name": "CustomGame",
                        "match": {"app_regex": r"(?i)^customgame(\.exe)?$"},
                        "category": "Gaming",
                        "app_label": "CustomGame",
                        "ignore_afk": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return create_app(storage=storage, tokens=tokens, rules_path=rules_path), storage, rules_path


def test_default_lookback_is_10_days() -> None:
    assert ProcessingConfig().lookback_hours == 240


def test_server_auth_privacy_validation_and_replace_window(tmp_path: Path) -> None:
    fastapi_app, storage, _ = _make_server(tmp_path)
    with TestClient(fastapi_app) as client:
        # Health
        h = client.get("/api/v1/health")
        assert h.status_code == 200
        assert h.json() == {"status": "ok", "rules_version": 3}

        # Missing/invalid token -> 401
        assert client.get("/api/v1/rules").status_code == 401
        assert (
            client.post(
                "/api/v1/slices/batch",
                json={"person_id": "person_1", "device_id": "dev_1", "slices": []},
            ).status_code
            == 401
        )

        # Device mismatch -> 403
        mismatch = client.post(
            "/api/v1/slices/batch",
            headers={"Authorization": "Bearer tok_p1_d1"},
            json={"person_id": "person_1", "device_id": "dev_2", "slices": []},
        )
        assert mismatch.status_code == 403

        # Privacy-by-design: extra fields like url/title rejected -> 422
        extra_field = client.post(
            "/api/v1/slices/batch",
            headers={"Authorization": "Bearer tok_p1_d1"},
            json={
                "person_id": "person_1",
                "device_id": "dev_1",
                "slices": [
                    {
                        "slice_start": "2026-12-25T10:00:00Z",
                        "category": "Browsing",
                        "app_label": "Browser",
                        "active_sec": 120,
                        "url": "https://secret.example/path",
                    }
                ],
            },
        )
        assert extra_field.status_code == 422

        # Combined active_sec > 300 in one slice rejected -> 422
        over_300 = client.post(
            "/api/v1/slices/batch",
            headers={"Authorization": "Bearer tok_p1_d1"},
            json={
                "person_id": "person_1",
                "device_id": "dev_1",
                "slices": [
                    {
                        "slice_start": "2026-12-25T10:00:00Z",
                        "category": "Entwicklung",
                        "app_label": "Dev-Tools",
                        "active_sec": 200,
                    },
                    {
                        "slice_start": "2026-12-25T10:00:00Z",
                        "category": "Browsing",
                        "app_label": "Browser",
                        "active_sec": 150,
                    },
                ],
            },
        )
        assert over_300.status_code == 422

        # Seed pre-window history (dev_1) + in-window data (dev_1 & dev_2)
        assert (
            client.post(
                "/api/v1/slices/batch",
                headers={"Authorization": "Bearer tok_p1_d1"},
                json={
                    "person_id": "person_1",
                    "device_id": "dev_1",
                    "slices": [
                        {
                            "slice_start": "2026-12-10T08:00:00Z",
                            "category": "Entwicklung",
                            "app_label": "Dev-Tools",
                            "active_sec": 300,
                        },
                        {
                            "slice_start": "2026-12-25T10:00:00Z",
                            "category": "Sonstiges",
                            "app_label": "Andere App",
                            "active_sec": 120,
                        },
                    ],
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/slices/batch",
                headers={"Authorization": "Bearer tok_p1_d2"},
                json={
                    "person_id": "person_1",
                    "device_id": "dev_2",
                    "slices": [
                        {
                            "slice_start": "2026-12-25T10:00:00Z",
                            "category": "Browsing",
                            "app_label": "Browser",
                            "active_sec": 90,
                        }
                    ],
                },
            ).status_code
            == 200
        )

        # Atomic replace_window for dev_1 in [2026-12-25T09:00:00Z, 2026-12-25T11:00:00Z)
        rep = client.post(
            "/api/v1/slices/batch",
            headers={"Authorization": "Bearer tok_p1_d1"},
            json={
                "person_id": "person_1",
                "device_id": "dev_1",
                "window_start": "2026-12-25T09:00:00Z",
                "window_end": "2026-12-25T11:00:00Z",
                "replace_window": True,
                "slices": [
                    {
                        "slice_start": "2026-12-25T10:00:00Z",
                        "category": "Gaming",
                        "app_label": "CustomGame",
                        "active_sec": 120,
                    }
                ],
            },
        )
        assert rep.status_code == 200
        body = rep.json()
        assert body["accepted"] == 1
        assert body["deleted"] == 1

        rows = storage.query_all()
        keys = {(r["device_id"], r["slice_start"], r["category"]) for r in rows}
        assert ("dev_1", "2026-12-10T08:00:00Z", "Entwicklung") in keys
        assert ("dev_1", "2026-12-25T10:00:00Z", "Sonstiges") not in keys
        assert ("dev_1", "2026-12-25T10:00:00Z", "Gaming") in keys
        assert ("dev_2", "2026-12-25T10:00:00Z", "Browsing") in keys

        # Rules ETag / 304
        r1 = client.get("/api/v1/rules", headers={"Authorization": "Bearer tok_p1_d1"})
        assert r1.status_code == 200
        etag = r1.headers["ETag"]
        r2 = client.get(
            "/api/v1/rules",
            headers={"Authorization": "Bearer tok_p1_d1", "If-None-Match": etag},
        )
        assert r2.status_code == 304


def test_sync_client_pull_rules_etag_and_push_batch(tmp_path: Path) -> None:
    fastapi_app, _, _ = _make_server(tmp_path)
    cache_path = tmp_path / "cache" / "server_rules.json"

    with TestClient(fastapi_app) as tc:
        def _forward(req: httpx.Request) -> httpx.Response:
            r = tc.request(
                req.method,
                req.url.path,
                headers=dict(req.headers),
                content=req.content,
            )
            return httpx.Response(
                status_code=r.status_code,
                headers=dict(r.headers),
                content=r.content,
            )

        transport = httpx.MockTransport(_forward)
        with ServerSyncClient("http://server.local", "tok_p1_d1", transport=transport) as sc:
            first = sc.pull_rules(cache_path)
            assert first.updated is True
            assert first.version == 3
            assert first.rules_count == 1
            assert cache_path.exists()

            second = sc.pull_rules(cache_path)
            assert second.updated is False
            assert second.rules_count == 1

            res = sc.push_batch(
                person_id="person_1",
                device_id="dev_1",
                slices=[
                    ActivitySlice(
                        person_id="person_1",
                        device_id="dev_1",
                        slice_start=datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc),
                        category="Gaming",
                        app_label="CustomGame",
                        active_sec=240,
                    )
                ],
                replace_window=True,
                window_start=datetime(2026, 12, 25, 9, 0, 0, tzinfo=timezone.utc),
                window_end=datetime(2026, 12, 25, 11, 0, 0, tzinfo=timezone.utc),
            )
            assert res.accepted == 1


def test_cli_sync_offline_resilience_and_push_marks_synced(tmp_path: Path) -> None:
    db_path = tmp_path / "activity.sqlite"
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f"""
[identity]
person_id = "person_1"
device_id = "dev_1"
os_type = "macos"

[storage]
db_path = "{db_path.as_posix()}"

[processing]
lookback_hours = 240
slice_minutes = 5

[server]
base_url = "http://127.0.0.1:9999"
api_token = "tok_p1_d1"
rules_cache_path = "{(tmp_path / 'server_rules.json').as_posix()}"
""".strip(),
        encoding="utf-8",
    )

    recent = floor_to_slice(datetime.now(timezone.utc) - timedelta(minutes=20), slice_minutes=5)
    fake_aw = (
        DiscoveredBuckets(window_buckets=[], afk_buckets=[], web_buckets=[]),
        [RawEvent(timestamp=recent, duration=180.0, data={"app": "code", "title": "secret"})],
        [RawEvent(timestamp=recent, duration=180.0, data={"status": "not-afk"})],
        {},
    )

    runner = CliRunner()
    with patch("activity_tracker.cli.ActivityWatchClient") as mock_aw, patch(
        "activity_tracker.cli._run_pull_rules", side_effect=ServerSyncError("offline")
    ), patch("activity_tracker.cli._run_push_sync", side_effect=ServerSyncError("offline")):
        mc = MagicMock()
        mc.__enter__.return_value = mc
        mc.__exit__.return_value = None
        mc.fetch_window_and_afk_and_web.return_value = fake_aw
        mock_aw.return_value = mc

        res = runner.invoke(app, ["sync", "--config", str(cfg_path)])
        assert res.exit_code == 0, res.output
        assert "Warnung (offline)" in res.output
        assert "Lokal-Sync abgeschlossen (240h)" in res.output

    with ActivityStorage(db_path) as st:
        unsynced = st.query_unsynced_slices("person_1", "dev_1")
        assert len(unsynced) == 1
        assert unsynced[0].synced_at is None
        st.mark_window_synced(
            "person_1",
            "dev_1",
            recent,
            recent + timedelta(minutes=5),
            datetime.now(timezone.utc),
        )
        assert st.query_unsynced_slices("person_1", "dev_1") == []


def test_grafana_provisioning_bootstrap_and_files_valid(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    src = repo_root / "deploy" / "grafana" / "provisioning"
    dst = tmp_path / "grafana-prov"

    copied = bootstrap_grafana_provisioning(src, dst)
    assert copied == 3
    ds = dst / "datasources" / "postgres.yml"
    db_yml = dst / "dashboards" / "dashboards.yml"
    dash_json = dst / "dashboards" / "json" / "activity_tracker_overview.json"
    assert ds.exists() and db_yml.exists() and dash_json.exists()

    parsed = json.loads(dash_json.read_text(encoding="utf-8"))
    assert parsed["uid"] == "activity-tracker-overview"
    assert len(parsed["panels"]) >= 5

    # Respects existing customizations unless overwrite=True
    ds.write_text("# custom\n", encoding="utf-8")
    assert bootstrap_grafana_provisioning(src, dst, overwrite=False) == 0
    assert ds.read_text(encoding="utf-8") == "# custom\n"
    assert bootstrap_grafana_provisioning(src, dst, overwrite=True) == 3
    assert "activity-tracker-pg" in ds.read_text(encoding="utf-8")


def test_put_rules_admin_auth_validation_and_push_rules_cli(tmp_path: Path) -> None:
    storage_disabled = SqliteServerStorage(tmp_path / "srv_disabled.sqlite")
    tokens = TokenRegistry({"tok_dev": DeviceIdentity(person_id="p1", device_id="d1")})
    app_disabled = create_app(
        storage=storage_disabled,
        tokens=tokens,
        rules_path=tmp_path / "rules_disabled.json",
        admin_token="",
    )
    with TestClient(app_disabled) as tc:
        res = tc.put(
            "/api/v1/rules",
            headers={"Authorization": "Bearer any"},
            json={"version": 1, "rules": []},
        )
        assert res.status_code == 503

    storage = SqliteServerStorage(tmp_path / "srv_admin.sqlite")
    rules_path = tmp_path / "rules_srv.json"
    app_admin = create_app(
        storage=storage,
        tokens=tokens,
        rules_path=rules_path,
        admin_token="adm_secret_123",
    )
    new_rules = {
        "version": 4,
        "rules": [
            {
                "name": "UploadedGame",
                "match": {"app_regex": r"(?i)^uploadedgame(\.exe)?$"},
                "category": "Gaming",
                "app_label": "UploadedGame",
                "ignore_afk": True,
            }
        ],
    }

    with TestClient(app_admin) as tc:
        # Missing auth -> 401
        assert tc.put("/api/v1/rules", json=new_rules).status_code == 401
        # Regular device token -> 403
        assert (
            tc.put(
                "/api/v1/rules",
                headers={"Authorization": "Bearer tok_dev"},
                json=new_rules,
            ).status_code
            == 403
        )
        # Invalid regex -> 422
        assert (
            tc.put(
                "/api/v1/rules",
                headers={"Authorization": "Bearer adm_secret_123"},
                json={
                    "version": 4,
                    "rules": [
                        {
                            "name": "Broken",
                            "match": {"app_regex": "[unclosed"},
                            "category": "Sonstiges",
                            "app_label": "Broken",
                        }
                    ],
                },
            ).status_code
            == 422
        )
        # Valid admin upload -> 200 and updates GET /api/v1/rules + /api/v1/health
        put_res = tc.put(
            "/api/v1/rules",
            headers={"Authorization": "Bearer adm_secret_123"},
            json=new_rules,
        )
        assert put_res.status_code == 200
        etag = put_res.headers["ETag"]
        assert put_res.json() == {"version": 4, "rules_count": 1, "etag": etag}

        get_res = tc.get("/api/v1/rules", headers={"Authorization": "Bearer tok_dev"})
        assert get_res.status_code == 200
        assert get_res.headers["ETag"] == etag
        assert get_res.json()["version"] == 4
        assert tc.get("/api/v1/health").json()["rules_version"] == 4

        # Client push_rules via MockTransport
        def _forward(req: httpx.Request) -> httpx.Response:
            r = tc.request(
                req.method,
                req.url.path,
                headers=dict(req.headers),
                content=req.content,
            )
            return httpx.Response(status_code=r.status_code, headers=dict(r.headers), content=r.content)

        local_rules_file = tmp_path / "rules.local.json"
        local_rules_file.write_text(json.dumps(new_rules), encoding="utf-8")
        with ServerSyncClient(
            "http://server.local", "adm_secret_123", transport=httpx.MockTransport(_forward)
        ) as sc:
            push_res = sc.push_rules(local_rules_file, admin_token="adm_secret_123")
            assert push_res.version == 4
            assert push_res.rules_count == 1
            assert push_res.etag == etag

    # CLI push-rules smoke test
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f"""
[identity]
person_id = "p1"
device_id = "d1"
os_type = "macos"

[storage]
db_path = "{(tmp_path / 'local.sqlite').as_posix()}"

[server]
base_url = "http://server.local"
api_token = "tok_dev"
admin_token = "adm_secret_123"
""".strip(),
        encoding="utf-8",
    )
    runner = CliRunner()
    with patch("activity_tracker.cli.ServerSyncClient") as mock_cls:
        mc = MagicMock()
        mc.__enter__.return_value = mc
        mc.__exit__.return_value = None
        mc.push_rules.return_value = push_res
        mock_cls.return_value = mc

        cli_res = runner.invoke(
            app, ["push-rules", str(local_rules_file), "--config", str(cfg_path)]
        )
        assert cli_res.exit_code == 0, cli_res.output
        assert "v4, 1 Regeln" in cli_res.output
