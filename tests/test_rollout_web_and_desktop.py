"""Tests for rollout web portal, admin 1-click merge/backups, local review-gaps server, scheduler, and shortcuts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from activity_tracker.cli import app
from activity_tracker.desktop import (
    ReviewGapsServer,
    build_linux_systemd_units,
    build_macos_launchd_plist,
    build_windows_hidden_vbs,
    build_windows_schedule_ps1,
    install_shortcuts,
)
from activity_tracker.gaps import AppGap, GapsReport
from activity_tracker.server.app import create_app
from activity_tracker.server.auth import DeviceIdentity, TokenRegistry
from activity_tracker.server.storage import SqliteServerStorage
from activity_tracker.sync_client import ServerSyncClient, SubmitProposalResult


def _make_rollout_server(tmp_path: Path, *, admin_token: str | None = "adm_secret_xyz"):
    storage = SqliteServerStorage(tmp_path / "srv.sqlite")
    tokens = TokenRegistry(
        {
            "tok_anna": DeviceIdentity(person_id="anna", device_id="anna_pc"),
            "tok_max": DeviceIdentity(person_id="max", device_id="max_laptop"),
        }
    )
    rules_path = tmp_path / "rules.local.json"
    rules_path.write_text(
        json.dumps(
            {
                "version": 2,
                "rules": [
                    {
                        "name": "ExistingTool",
                        "match": {"app_regex": r"(?i)^existingtool(\.exe)?$"},
                        "category": "Produktivität",
                        "app_label": "ExistingTool",
                        "ignore_afk": False,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    fastapi_app = create_app(
        storage=storage,
        tokens=tokens,
        rules_path=rules_path,
        admin_token=admin_token,
        grafana_url="http://192.168.1.51:9002",
    )
    return fastapi_app, rules_path, tmp_path / "proposals", tmp_path / "rules_backups"


def test_portal_admin_pages_and_setup_scripts(tmp_path: Path) -> None:
    fastapi_app, _, _, _ = _make_rollout_server(tmp_path)
    with TestClient(fastapi_app, base_url="http://192.168.1.51:9001") as tc:
        # Portal landing page
        portal = tc.get("/")
        assert portal.status_code == 200
        body = portal.text
        assert "Activity Tracker – Heimnetz-Portal" in body
        assert "http://192.168.1.51:9002" in body
        assert "irm http://192.168.1.51:9001/setup/windows.ps1 | iex" in body
        assert "curl -fsSL http://192.168.1.51:9001/setup/unix.sh | bash" in body
        assert 'id="proposal-upload-form"' in body
        assert 'command="--copy"' in body
        assert "legacyCopy" in body
        assert "autostart/activitywatch.desktop" in body
        assert "aw-server.toml" in body
        assert "Bedienungshilfen" in body
        assert "~/Schreibtisch" in body
        assert "Redeploy" in body
        assert "Pop!_OS" in body
        copy_targets = re.findall(r'commandfor="([^"]+)"', body)
        assert len(copy_targets) == len(set(copy_targets)) and len(copy_targets) >= 9
        for target_id in copy_targets:
            assert f'id="{target_id}"' in body
        assert 'href="/manifest.webmanifest"' in body
        assert 'href="/apple-touch-icon.png"' in body
        assert 'href="/icon.svg"' in body
        assert re.search(r"<(script|link)\b[^>]+(src|href)=[\"']https?://", body, re.IGNORECASE) is None

        # Admin page uses native <dialog> without redundant role="dialog" / aria-modal
        admin = tc.get("/admin")
        assert admin.status_code == 200
        admin_html = admin.text
        assert '<dialog id="confirm-dialog"' in admin_html
        assert 'role="dialog"' not in admin_html
        assert 'aria-modal' not in admin_html
        assert "overscroll-behavior: contain" in admin_html
        assert "http://192.168.1.51:9002" in admin_html
        assert "adm_secret_xyz" not in admin_html
        assert 'href="/admin/manifest.webmanifest"' in admin_html
        assert 'href="/apple-touch-icon.png"' in admin_html
        assert 'id="remember-admin-token"' in admin_html
        assert "localStorage" in admin_html
        assert re.search(r"<(script|link)\b[^>]+(src|href)=[\"']https?://", admin_html, re.IGNORECASE) is None

        # Icons and PWA manifests
        svg = tc.get("/icon.svg")
        assert svg.status_code == 200
        assert "image/svg+xml" in svg.headers["content-type"]
        assert "<svg" in svg.text

        for icon_path in ("/apple-touch-icon.png", "/icon-192.png", "/icon-512.png", "/favicon.ico"):
            resp = tc.get(icon_path)
            assert resp.status_code == 200, icon_path
            assert "image/png" in resp.headers["content-type"]
            assert resp.content.startswith(b"\x89PNG\r\n\x1a\n")

        m_portal = tc.get("/manifest.webmanifest")
        assert m_portal.status_code == 200
        assert "application/manifest+json" in m_portal.headers["content-type"]
        assert m_portal.json()["start_url"] == "/"
        assert m_portal.json()["display"] == "standalone"

        m_admin = tc.get("/admin/manifest.webmanifest")
        assert m_admin.status_code == 200
        assert "application/manifest+json" in m_admin.headers["content-type"]
        assert m_admin.json()["start_url"] == "/admin"
        assert m_admin.json()["short_name"] == "AT Admin"

        # Setup scripts
        ps1 = tc.get("/setup/windows.ps1")
        assert ps1.status_code == 200
        assert '$ErrorActionPreference = "Continue"' in ps1.text
        assert "Invoke-Checked" in ps1.text
        assert "--reinstall" in ps1.text
        assert "http://192.168.1.51:9001" in ps1.text
        assert "setup-schedule" in ps1.text
        assert "setup-shortcuts" in ps1.text
        assert "5601" in ps1.text

        sh = tc.get("/setup/unix.sh")
        assert sh.status_code == 200
        assert sh.text.startswith("#!/usr/bin/env bash")
        assert "--reinstall" in sh.text
        assert "http://192.168.1.51:9001" in sh.text
        assert "/dev/tty" in sh.text
        assert "setup-schedule" in sh.text
        assert "setup-shortcuts" in sh.text


def test_proposals_submit_admin_diff_merge_backup_and_rollback(tmp_path: Path) -> None:
    # Disabled admin mode -> 503
    disabled_app, _, _, _ = _make_rollout_server(tmp_path / "disabled", admin_token="")
    with TestClient(disabled_app) as tc:
        assert (
            tc.get(
                "/api/v1/admin/status",
                headers={"Authorization": "Bearer anything"},
            ).status_code
            == 503
        )

    fastapi_app, rules_path, _proposals_dir, backups_dir = _make_rollout_server(tmp_path)
    with TestClient(fastapi_app) as tc:
        # Proposal submit requires auth -> 401
        assert (
            tc.post(
                "/api/v1/proposals",
                json={
                    "version": 1,
                    "rules": [
                        {
                            "name": "NewGame",
                            "match": {"app_regex": r"(?i)^newgame(\.exe)?$"},
                            "category": "Gaming",
                            "app_label": "NewGame",
                        }
                    ],
                },
            ).status_code
            == 401
        )

        # Rejects extra privacy-leaking fields -> 422
        bad_extra = tc.post(
            "/api/v1/proposals",
            headers={"Authorization": "Bearer tok_anna"},
            json={
                "version": 1,
                "rules": [
                    {
                        "name": "NewGame",
                        "match": {"app_regex": r"(?i)^newgame(\.exe)?$"},
                        "category": "Gaming",
                        "app_label": "NewGame",
                        "ignore_afk": True,
                    }
                ],
                "url": "https://secret.example/path",
            },
        )
        assert bad_extra.status_code == 422

        # Rejects broken regex -> 422
        bad_regex = tc.post(
            "/api/v1/proposals",
            headers={"Authorization": "Bearer tok_anna"},
            json={
                "version": 1,
                "rules": [
                    {
                        "name": "Broken",
                        "match": {"app_regex": "[unclosed"},
                        "category": "Sonstiges",
                        "app_label": "Broken",
                    }
                ],
            },
        )
        assert bad_regex.status_code == 422

        # Valid submission tagged with token identity
        sub = tc.post(
            "/api/v1/proposals",
            headers={"Authorization": "Bearer tok_anna"},
            json={
                "version": 1,
                "note": "Wochenend-Spiele",
                "rules": [
                    # new
                    {
                        "name": "NewGame",
                        "match": {"app_regex": r"(?i)^newgame(\.exe)?$"},
                        "category": "Gaming",
                        "app_label": "NewGame",
                        "ignore_afk": True,
                    },
                    # duplicate
                    {
                        "name": "ExistingTool",
                        "match": {"app_regex": r"(?i)^existingtool(\.exe)?$"},
                        "category": "Produktivität",
                        "app_label": "ExistingTool",
                        "ignore_afk": False,
                    },
                    # conflict
                    {
                        "name": "ExistingTool",
                        "match": {"app_regex": r"(?i)^existingtool(\.exe)?$"},
                        "category": "Entwicklung",
                        "app_label": "Dev-Tools",
                        "ignore_afk": False,
                    },
                ],
            },
        )
        assert sub.status_code == 201
        prop = sub.json()
        assert prop["person_id"] == "anna"
        assert prop["device_id"] == "anna_pc"
        assert prop["rules_count"] == 3
        assert prop["status"] == "pending"
        prop_id = prop["id"]

        # Admin auth checks
        assert tc.get("/api/v1/admin/status").status_code == 401
        assert (
            tc.get(
                "/api/v1/admin/status",
                headers={"Authorization": "Bearer tok_anna"},
            ).status_code
            == 403
        )

        # Path traversal rejected cleanly
        assert (
            tc.get(
                "/api/v1/admin/proposals/..%2F..%2Fetc%2Fpasswd",
                headers={"Authorization": "Bearer adm_secret_xyz"},
            ).status_code
            in (400, 404)
        )

        adm_hdr = {"Authorization": "Bearer adm_secret_xyz"}
        st = tc.get("/api/v1/admin/status", headers=adm_hdr).json()
        assert st["rules_version"] == 2
        assert st["rules_count"] == 1
        assert st["pending_proposals"] == 1

        # Detail diff classification
        detail = tc.get(f"/api/v1/admin/proposals/{prop_id}", headers=adm_hdr)
        assert detail.status_code == 200
        diffs = detail.json()["rules_diff"]
        assert [d["status"] for d in diffs] == ["new", "duplicate", "conflict"]

        # Download clean proposal JSON
        dl = tc.get(f"/api/v1/admin/proposals/{prop_id}/download", headers=adm_hdr)
        assert dl.status_code == 200
        assert "attachment;" in dl.headers["Content-Disposition"]
        assert len(dl.json()["rules"]) == 3

        # 1-click merge (new + duplicate, skip conflict) -> creates backup + bumps version
        merge = tc.post(
            f"/api/v1/admin/proposals/{prop_id}/merge",
            headers=adm_hdr,
            json={"rule_indices": [0, 1, 2], "overwrite_conflicts": False},
        )
        assert merge.status_code == 200
        m = merge.json()
        assert m["added"] == 1
        assert m["updated"] == 0
        assert m["skipped_duplicates"] == 1
        assert m["conflicts"] == 1
        assert m["version"] == 3
        assert m["rules_count"] == 2
        assert m["backup_id"] is not None

        # Active rules updated & ETag matches
        live = tc.get("/api/v1/rules", headers={"Authorization": "Bearer tok_max"})
        assert live.status_code == 200
        assert live.headers["ETag"] == m["etag"]
        assert live.json()["version"] == 3

        # Proposal status now merged
        props_list = tc.get("/api/v1/admin/proposals", headers=adm_hdr).json()
        assert props_list[0]["status"] == "merged"

        # Conflict overwrite merge
        merge_ow = tc.post(
            f"/api/v1/admin/proposals/{prop_id}/merge",
            headers=adm_hdr,
            json={"rule_indices": [2], "overwrite_conflicts": True},
        )
        assert merge_ow.status_code == 200
        assert merge_ow.json()["updated"] == 1
        assert merge_ow.json()["version"] == 4
        updated_rules = tc.get("/api/v1/admin/rules", headers=adm_hdr).json()["rules"]
        existing_after = [r for r in updated_rules if r["name"] == "ExistingTool"][0]
        assert existing_after["category"] == "Entwicklung"

        # Backup rollback restores v2 state and creates a pre-rollback backup
        backups = tc.get("/api/v1/admin/backups", headers=adm_hdr).json()
        assert len(backups) == 2
        v2_backup = [b for b in backups if b["version"] == 2][0]

        dl_b = tc.get(f"/api/v1/admin/backups/{v2_backup['id']}/download", headers=adm_hdr)
        assert dl_b.status_code == 200
        assert dl_b.json()["version"] == 2

        restore = tc.post(f"/api/v1/admin/backups/{v2_backup['id']}/restore", headers=adm_hdr)
        assert restore.status_code == 200
        assert restore.json()["version"] == 2
        assert restore.json()["rules_count"] == 1
        assert len(tc.get("/api/v1/admin/backups", headers=adm_hdr).json()) == 3

        # PUT /api/v1/rules also triggers automatic backup
        put_res = tc.put(
            "/api/v1/rules",
            headers=adm_hdr,
            json={"version": 10, "rules": []},
        )
        assert put_res.status_code == 200
        assert len(tc.get("/api/v1/admin/backups", headers=adm_hdr).json()) == 4
        assert backups_dir.exists()

        # Dismiss & delete another proposal via ServerSyncClient.submit_proposal
        def _forward(req: httpx.Request) -> httpx.Response:
            r = tc.request(req.method, req.url.path, headers=dict(req.headers), content=req.content)
            return httpx.Response(status_code=r.status_code, headers=dict(r.headers), content=r.content)

        with ServerSyncClient("http://server.local", "tok_max", transport=httpx.MockTransport(_forward)) as sc:
            sr = sc.submit_proposal(
                {
                    "version": 1,
                    "rules": [
                        {
                            "name": "MaxTool",
                            "match": {"app_regex": r"(?i)^maxtool$"},
                            "category": "Entwicklung",
                            "app_label": "MaxTool",
                        }
                    ],
                },
                note="Test via client",
            )
            assert sr.person_id == "max"
            assert sr.device_id == "max_laptop"

        dis = tc.post(f"/api/v1/admin/proposals/{sr.id}/dismiss", headers=adm_hdr)
        assert dis.status_code == 200
        assert dis.json()["status"] == "dismissed"

        dele = tc.delete(f"/api/v1/admin/proposals/{sr.id}", headers=adm_hdr)
        assert dele.status_code == 200
        assert dele.json()["deleted"] is True


def test_review_gaps_loopback_server_csrf_and_submit() -> None:
    report = GapsReport(
        generated_at="2026-12-27T18:00:00Z",
        person_id="anna",
        device_id="anna_pc",
        os_type="windows",
        hours=240,
        available_categories=["Entwicklung", "Gaming"],
        apps=[
            AppGap(
                app="CoolGame",
                not_afk_sec=60.0,
                afk_sec=300.0,
                total_sec=360.0,
                suggested_category="Gaming",
                suggested_label="CoolGame",
                suggested_ignore_afk=True,
                suggested_regex=r"(?i)^CoolGame(\.exe)?$",
            )
        ],
    )
    received: list[tuple[dict[str, object], str]] = []

    def _cb(payload: dict[str, object], note: str) -> dict[str, object]:
        received.append((payload, note))
        return {"id": "2026-12-27_anna_anna_pc_abcd", "rules_count": len(payload.get("rules", []))}

    srv = ReviewGapsServer(
        report,
        submit_callback=_cb,
        server_portal_url="http://192.168.1.51:9001",
        idle_timeout_sec=30.0,
    )
    url = srv.start()
    try:
        with httpx.Client(timeout=5.0) as client:
            html_resp = client.get(url)
            assert html_resp.status_code == 200
            assert "Direkt an Server senden" in html_resp.text
            assert "api_token" not in html_resp.text

            # Rejects missing CSRF token -> 403
            no_csrf = client.post(
                f"{url}local-submit",
                json={"version": 1, "rules": [], "note": ""},
            )
            assert no_csrf.status_code == 403

            # Accepts valid CSRF token -> invokes callback
            ok = client.post(
                f"{url}local-submit",
                headers={"X-Local-Token": srv.csrf_token},
                json={"version": 1, "rules": [{"name": "CoolGame"}], "note": "Hallo"},
            )
            assert ok.status_code == 200
            assert ok.json()["id"] == "2026-12-27_anna_anna_pc_abcd"
            assert len(received) == 1
            assert received[0][1] == "Hallo"

            # Close shuts down cleanly
            close_resp = client.post(
                f"{url}local-close",
                headers={"X-Local-Token": srv.csrf_token},
            )
            assert close_resp.status_code == 200
    finally:
        srv.stop()


def test_scheduler_builders_and_shortcuts(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    log_path = tmp_path / "data" / "sync.log"
    vbs_path = tmp_path / "data" / "run_sync_hidden.vbs"
    runner_sh = tmp_path / "data" / "run_sync.sh"

    vbs = build_windows_hidden_vbs(["C:\\bin\\activity-tracker.exe"], cfg_path, log_path)
    assert "WScript.Shell" in vbs
    assert ", 0, False" in vbs

    ps1 = build_windows_schedule_ps1(
        "ActivityTrackerSync-win-pc",
        vbs_path,
        interval_minutes=60,
        login_delay_minutes=5,
    )
    assert "PT5M" in ps1
    assert "-Minutes 60" in ps1
    assert "-AtLogOn" in ps1

    plist = build_macos_launchd_plist("com.activity-tracker.sync.mac", runner_sh, log_path, interval_minutes=60)
    assert "<key>RunAtLoad</key>" in plist
    assert "<true/>" in plist
    assert "<integer>3600</integer>" in plist

    svc, timer = build_linux_systemd_units(
        "activity-tracker-sync-fed",
        ["/home/u/.local/bin/activity-tracker"],
        cfg_path,
        interval_minutes=60,
        login_delay_minutes=5,
    )
    assert "ExecStart=" in svc
    assert "OnStartupSec=5min" in timer
    assert "OnUnitActiveSec=60min" in timer
    assert "Persistent=true" in timer

    # Bundled shortcut icon assets exist and have valid magic bytes
    assets_dir = Path(__file__).resolve().parents[1] / "src" / "activity_tracker" / "assets"
    for stem in ("icon_sync", "icon_rules"):
        assert (assets_dir / f"{stem}.svg").read_text(encoding="utf-8").startswith("<svg")
        assert (assets_dir / f"{stem}.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert (assets_dir / f"{stem}.ico").read_bytes().startswith(b"\x00\x00\x01\x00")
        assert (assets_dir / f"{stem}.icns").read_bytes().startswith(b"icns")

    # Shortcuts for macOS (.app bundles + legacy cleanup)
    mac_desk = tmp_path / "desk_mac"
    mac_desk.mkdir()
    legacy_cmd = mac_desk / "Activity Tracker - Jetzt syncen.command"
    legacy_cmd.write_text("#!/bin/sh\n", encoding="utf-8")
    mac_paths = install_shortcuts(
        cfg_path,
        os_type="macos",
        desktop_dir=mac_desk,
        executable="/usr/local/bin/activity-tracker",
    )
    assert [p.name for p in mac_paths] == ["PC-Zeit Sync.app", "Regeln pruefen.app"]
    assert not legacy_cmd.exists()
    for app_path in mac_paths:
        assert (app_path / "Contents" / "Info.plist").exists()
        assert (app_path / "Contents" / "Resources" / "icon.icns").read_bytes().startswith(b"icns")
        assert (app_path / "Contents" / "MacOS" / "run").exists()
    assert "sync" in (tmp_path / "data" / "sync_now.command").read_text(encoding="utf-8")
    assert "review-gaps" in (tmp_path / "data" / "review_gaps.command").read_text(encoding="utf-8")

    # Shortcuts for Linux (.desktop with distinct Icon= paths)
    lin_desk = tmp_path / "desk_lin"
    lin_paths = install_shortcuts(
        cfg_path,
        os_type="linux",
        desktop_dir=lin_desk,
        executable="/usr/local/bin/activity-tracker",
    )
    assert len(lin_paths) == 2
    assert all(p.suffix == ".desktop" and p.exists() for p in lin_paths)
    sync_desktop_txt = lin_paths[0].read_text(encoding="utf-8")
    gaps_desktop_txt = lin_paths[1].read_text(encoding="utf-8")
    assert "Name=PC-Zeit Sync" in sync_desktop_txt
    assert "Name=Regeln pruefen" in gaps_desktop_txt
    assert "icon_sync.png" in sync_desktop_txt
    assert "icon_rules.png" in gaps_desktop_txt
    assert (tmp_path / "data" / "icons" / "icon_sync.png").exists()
    assert (tmp_path / "data" / "icons" / "icon_rules.png").exists()
    assert "review-gaps" in gaps_desktop_txt

    # Shortcuts for Windows (.lnk + .ico copy + legacy cleanup; skips PowerShell on non-win32)
    win_desk = tmp_path / "desk_win"
    win_desk.mkdir()
    legacy_lnk = win_desk / "Activity Tracker - Regel-Luecken.lnk"
    legacy_lnk.write_bytes(b"old")
    win_paths = install_shortcuts(
        cfg_path,
        os_type="windows",
        desktop_dir=win_desk,
        executable="C:\\bin\\activity-tracker.exe",
        dry_run=False,
    )
    assert [p.name for p in win_paths] == ["PC-Zeit Sync.lnk", "Regeln pruefen.lnk"]
    assert not legacy_lnk.exists()
    assert (tmp_path / "data" / "icons" / "icon_sync.ico").read_bytes().startswith(b"\x00\x00\x01\x00")
    assert (tmp_path / "data" / "icons" / "icon_rules.ico").read_bytes().startswith(b"\x00\x00\x01\x00")
    assert (tmp_path / "data" / "sync_now.cmd").exists()
    assert (tmp_path / "data" / "review_gaps.cmd").exists()


def test_cli_setup_and_submit_proposal_smoke(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f"""
[identity]
person_id = "anna"
device_id = "anna_mac"
os_type = "macos"

[storage]
db_path = "{(tmp_path / 'activity.sqlite').as_posix()}"

[server]
base_url = "http://192.168.1.51:9001"
api_token = "tok_anna"
""".strip(),
        encoding="utf-8",
    )
    runner = CliRunner()

    sched = runner.invoke(app, ["setup-schedule", "--dry-run", "--config", str(cfg_path)])
    assert sched.exit_code == 0, sched.output
    assert "[DRY-RUN]" in sched.output

    desk = tmp_path / "desktop"
    sc_res = runner.invoke(
        app,
        ["setup-shortcuts", "--desktop-dir", str(desk), "--config", str(cfg_path)],
    )
    assert sc_res.exit_code == 0, sc_res.output
    assert len(list(desk.iterdir())) == 2

    prop_file = tmp_path / "rules_proposal_anna.json"
    prop_file.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {
                        "name": "ToolA",
                        "match": {"app_regex": r"(?i)^toola$"},
                        "category": "Produktivität",
                        "app_label": "ToolA",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with patch("activity_tracker.cli.ServerSyncClient") as mock_cls:
        mc = MagicMock()
        mc.__enter__.return_value = mc
        mc.__exit__.return_value = None
        mc.submit_proposal.return_value = SubmitProposalResult(
            id="2026-12-27_anna_anna_mac_1234",
            person_id="anna",
            device_id="anna_mac",
            submitted_at="2026-12-27T18:00:00Z",
            rules_count=1,
            status="pending",
        )
        mock_cls.return_value = mc

        sub_res = runner.invoke(
            app,
            ["submit-proposal", str(prop_file), "--note", "Neu", "--config", str(cfg_path)],
        )
        assert sub_res.exit_code == 0, sub_res.output
        assert "2026-12-27_anna_anna_mac_1234" in sub_res.output
