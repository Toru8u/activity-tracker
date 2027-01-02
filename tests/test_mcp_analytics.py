"""Tests for server-side analytics and the stateless Streamable HTTP /mcp endpoint."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from activity_tracker.server.analytics import (
    compute_gap_review_recommendations,
    compute_persons_and_devices,
)
from activity_tracker.server.app import create_app
from activity_tracker.server.auth import DeviceIdentity, TokenRegistry
from activity_tracker.server.proposals import save_proposal
from activity_tracker.server.schemas import SliceItem
from activity_tracker.server.storage import SqliteServerStorage


def _seed_slice(
    storage: SqliteServerStorage,
    *,
    person_id: str,
    device_id: str,
    local_dt: datetime,
    category: str,
    app_label: str,
    active_sec: int = 300,
) -> None:
    storage.ingest_batch(
        person_id=person_id,
        device_id=device_id,
        slices=[
            SliceItem(
                slice_start=local_dt.astimezone(timezone.utc),
                category=category,
                app_label=app_label,
                active_sec=active_sec,
            )
        ],
        replace_window=False,
        window_start=None,
        window_end=None,
    )


def _setup_mcp_env(tmp_path: Path, *, admin_token: str | None = "adm_mcp_secret"):
    storage = SqliteServerStorage(tmp_path / "srv.sqlite")
    storage.ensure_schema()
    tokens = TokenRegistry(
        {
            "tok_anna_pc": DeviceIdentity(person_id="anna", device_id="anna_pc"),
            "tok_max_lin": DeviceIdentity(person_id="max", device_id="max_lin"),
            "tok_lisa_mac": DeviceIdentity(person_id="lisa", device_id="lisa_mac"),
            "tok_idle": DeviceIdentity(person_id="oma", device_id="oma_pc"),
        }
    )
    rules_path = tmp_path / "rules.local.json"
    rules_path.write_text(
        json.dumps(
            {
                "version": 5,
                "rules": [
                    {
                        "name": "Dev",
                        "match": {"app_regex": "(?i)^code$"},
                        "category": "Entwicklung",
                        "app_label": "Dev-Tools",
                    },
                    {
                        "name": "Minecraft",
                        "match": {"app_regex": "(?i)^minecraft$"},
                        "category": "Gaming",
                        "app_label": "Minecraft",
                        "ignore_afk": True,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    proposals_dir = tmp_path / "proposals"
    app = create_app(
        storage=storage,
        tokens=tokens,
        rules_path=rules_path,
        admin_token=admin_token,
    )
    return app, storage, tokens, proposals_dir


def _mcp_post(tc: TestClient, payload: dict[str, object] | list[dict[str, object]], token: str = "adm_mcp_secret"):
    return tc.post(
        "/mcp",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    )


def test_mcp_auth_and_lifecycle(tmp_path: Path) -> None:
    disabled_app, _, _, _ = _setup_mcp_env(tmp_path / "disabled", admin_token="")
    with TestClient(disabled_app) as tc:
        assert (
            tc.post(
                "/mcp",
                headers={"Authorization": "Bearer any"},
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            ).status_code
            == 503
        )

    app, _, _, _ = _setup_mcp_env(tmp_path)
    with TestClient(app) as tc:
        # Missing token -> 401
        assert tc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
        # Regular device token -> 403
        assert _mcp_post(tc, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="tok_anna_pc").status_code == 403
        # GET -> 405, DELETE -> 204
        get_resp = tc.get("/mcp", headers={"Authorization": "Bearer adm_mcp_secret"})
        assert get_resp.status_code == 405
        assert "POST" in get_resp.headers["Allow"]
        del_resp = tc.delete("/mcp", headers={"Authorization": "Bearer adm_mcp_secret"})
        assert del_resp.status_code == 204

        # initialize
        init = _mcp_post(
            tc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}},
            },
        )
        assert init.status_code == 200
        init_res = init.json()["result"]
        assert init_res["protocolVersion"] == "2025-03-26"
        assert init_res["serverInfo"]["name"] == "activity-tracker"

        # notification -> 202 empty body
        notif = _mcp_post(tc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert notif.status_code == 202

        # ping
        assert _mcp_post(tc, {"jsonrpc": "2.0", "id": 2, "method": "ping"}).json()["result"] == {}

        # tools/list -> all 7 read-only tools
        tlist = _mcp_post(tc, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}).json()["result"]["tools"]
        names = [t["name"] for t in tlist]
        assert names == [
            "list_persons_and_devices",
            "get_gap_review_recommendations",
            "get_activity_summary",
            "get_daily_breakdown",
            "get_hourly_patterns",
            "compare_periods",
            "get_rules_and_proposals_status",
        ]
        assert all(t["annotations"]["readOnlyHint"] is True for t in tlist)

        # Unknown method -> -32601
        unk_m = _mcp_post(tc, {"jsonrpc": "2.0", "id": 4, "method": "foo/bar"}).json()
        assert unk_m["error"]["code"] == -32601

        # Unknown tool -> -32602
        unk_t = _mcp_post(
            tc,
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope"}},
        ).json()
        assert unk_t["error"]["code"] == -32602

        # Invalid JSON -> -32700
        bad_json = tc.post(
            "/mcp",
            headers={"Authorization": "Bearer adm_mcp_secret", "Content-Type": "application/json"},
            content="{broken",
        )
        assert bad_json.status_code == 400
        assert bad_json.json()["error"]["code"] == -32700

        # JSON-RPC batch works
        batch = _mcp_post(
            tc,
            [
                {"jsonrpc": "2.0", "id": 10, "method": "ping"},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 11, "method": "tools/list"},
            ],
        )
        assert batch.status_code == 200
        assert len(batch.json()) == 2


def test_mcp_analytics_tools_and_gap_recommendations(tmp_path: Path) -> None:
    app, storage, tokens, proposals_dir = _setup_mcp_env(tmp_path)
    tz = ZoneInfo("Europe/Berlin")
    today = datetime.now(tz).replace(minute=0, second=0, microsecond=0).date()
    yesterday = today - timedelta(days=1)
    two_days_ago = today - timedelta(days=2)

    # anna / anna_pc: high 'Sonstiges' (20 min out of 40 min = 50%) + pending proposal -> 'recommended'
    for i in range(4):
        _seed_slice(
            storage,
            person_id="anna",
            device_id="anna_pc",
            local_dt=datetime(yesterday.year, yesterday.month, yesterday.day, 15, i * 5, tzinfo=tz),
            category="Gaming",
            app_label="Minecraft",
        )
        _seed_slice(
            storage,
            person_id="anna",
            device_id="anna_pc",
            local_dt=datetime(yesterday.year, yesterday.month, yesterday.day, 22, i * 5, tzinfo=tz),
            category="Sonstiges",
            app_label="Andere App",
        )
    save_proposal(
        proposals_dir,
        person_id="anna",
        device_id="anna_pc",
        rules_payload={
            "version": 1,
            "rules": [
                {
                    "name": "CoolApp",
                    "match": {"app_regex": "(?i)^coolapp$"},
                    "category": "Produktivität",
                    "app_label": "CoolApp",
                }
            ],
        },
        note="Bitte freigeben",
    )

    # max / max_lin: high 'Browsing / Browser' (65 min out of 75 min = 86.7%) -> 'hint'
    for i in range(12):
        _seed_slice(
            storage,
            person_id="max",
            device_id="max_lin",
            local_dt=datetime(yesterday.year, yesterday.month, yesterday.day, 10, (i * 5) % 60, tzinfo=tz)
            + timedelta(hours=i // 12),
            category="Browsing",
            app_label="Browser",
        )
    _seed_slice(
        storage,
        person_id="max",
        device_id="max_lin",
        local_dt=datetime(yesterday.year, yesterday.month, yesterday.day, 11, 0, tzinfo=tz),
        category="Browsing",
        app_label="Browser",
    )
    for i in range(2):
        _seed_slice(
            storage,
            person_id="max",
            device_id="max_lin",
            local_dt=datetime(yesterday.year, yesterday.month, yesterday.day, 11, 10 + i * 5, tzinfo=tz),
            category="Entwicklung",
            app_label="Dev-Tools",
        )

    # lisa / lisa_mac: clean classification -> 'ok', also seed two_days_ago for compare_periods
    _seed_slice(
        storage,
        person_id="lisa",
        device_id="lisa_mac",
        local_dt=datetime(yesterday.year, yesterday.month, yesterday.day, 14, 0, tzinfo=tz),
        category="Entwicklung",
        app_label="Dev-Tools",
    )
    _seed_slice(
        storage,
        person_id="lisa",
        device_id="lisa_mac",
        local_dt=datetime(two_days_ago.year, two_days_ago.month, two_days_ago.day, 14, 0, tzinfo=tz),
        category="Entwicklung",
        app_label="Dev-Tools",
        active_sec=180,
    )

    # Direct stale check using synthetic future now_utc
    overview_future = compute_persons_and_devices(
        storage,
        configured_identities=tokens.list_identities(),
        proposals_dir=proposals_dir,
        days=10,
        stale_hours=48,
        now_utc=datetime.now(timezone.utc) + timedelta(hours=72),
    )
    dev_map_future = {(d["person_id"], d["device_id"]): d for d in overview_future["devices"]}
    assert dev_map_future[("oma", "oma_pc")]["sync_status"] == "never_synced"
    assert dev_map_future[("lisa", "lisa_mac")]["sync_status"] == "stale"

    # Direct gap check verifies anna recommended + pending proposal hint, max hint, lisa ok
    gaps_direct = compute_gap_review_recommendations(
        storage,
        configured_identities=tokens.list_identities(),
        proposals_dir=proposals_dir,
        days=10,
    )
    gmap = {(d["person_id"], d["device_id"]): d for d in gaps_direct["devices"]}
    assert gmap[("anna", "anna_pc")]["severity"] == "recommended"
    assert gmap[("anna", "anna_pc")]["needs_gap_review"] is True
    assert "Regeln pruefen" in str(gmap[("anna", "anna_pc")]["recommendation"])
    assert "1 offene" in str(gmap[("anna", "anna_pc")]["recommendation"])
    assert gmap[("max", "max_lin")]["severity"] == "hint"
    assert gmap[("lisa", "lisa_mac")]["severity"] == "ok"
    assert gaps_direct["devices_needing_review"] == 2

    # Exercise all 7 tools via HTTP POST /mcp
    with TestClient(app) as tc:
        def call(tool_name: str, arguments: dict[str, object] | None = None):
            resp = _mcp_post(
                tc,
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": arguments or {}},
                },
            )
            assert resp.status_code == 200
            return resp.json()["result"]

        # 1. list_persons_and_devices (never exposes raw tokens!)
        r_dev = call("list_persons_and_devices", {"days": 10})
        assert r_dev["isError"] is False
        assert "tok_anna_pc" not in r_dev["content"][0]["text"]
        assert "adm_mcp_secret" not in r_dev["content"][0]["text"]
        assert r_dev["structuredContent"]["persons_count"] == 4
        assert r_dev["structuredContent"]["devices_count"] == 4

        # 2. get_gap_review_recommendations
        r_gap = call("get_gap_review_recommendations", {"person_id": "anna"})
        assert r_gap["isError"] is False
        assert r_gap["structuredContent"]["devices"][0]["severity"] == "recommended"

        # 3. get_activity_summary
        r_sum = call(
            "get_activity_summary",
            {
                "from_date": yesterday.isoformat(),
                "to_date": yesterday.isoformat(),
                "person_id": "anna",
            },
        )
        assert r_sum["isError"] is False
        assert r_sum["structuredContent"]["total_sec"] == 2400
        assert r_sum["structuredContent"]["active_days"] == 1

        # 4. get_daily_breakdown
        r_day = call(
            "get_daily_breakdown",
            {
                "from_date": yesterday.isoformat(),
                "to_date": yesterday.isoformat(),
                "person_id": "anna",
            },
        )
        assert r_day["isError"] is False
        d0 = r_day["structuredContent"]["days"][0]
        assert d0["first_activity"] == "15:00"
        assert d0["last_activity"] == "22:20"
        assert d0["sonstiges_pct"] == 50.0

        # 5. get_hourly_patterns (late night >= 21:00 catches anna's 22:00 slices)
        r_hr = call(
            "get_hourly_patterns",
            {
                "from_date": yesterday.isoformat(),
                "to_date": yesterday.isoformat(),
                "person_id": "anna",
                "late_hour_start": 21,
            },
        )
        assert r_hr["isError"] is False
        assert r_hr["structuredContent"]["late_night"]["active_sec"] == 1200
        assert r_hr["structuredContent"]["late_night"]["latest_activity_time"] == "22:20"

        # 6. compare_periods
        r_cmp = call(
            "compare_periods",
            {
                "period_a_start": yesterday.isoformat(),
                "period_a_end": yesterday.isoformat(),
                "period_b_start": two_days_ago.isoformat(),
                "period_b_end": two_days_ago.isoformat(),
                "person_id": "lisa",
            },
        )
        assert r_cmp["isError"] is False
        assert r_cmp["structuredContent"]["delta_hours"] == 0.03

        # 7. get_rules_and_proposals_status
        r_rules = call("get_rules_and_proposals_status")
        assert r_rules["isError"] is False
        assert r_rules["structuredContent"]["rules_version"] == 5
        assert r_rules["structuredContent"]["pending_proposals_count"] == 1
        assert r_rules["structuredContent"]["categories"] == ["Entwicklung", "Gaming"]

        # Validation error returns isError=True cleanly
        r_bad = call("get_activity_summary", {"timezone": "Not/A_Zone"})
        assert r_bad["isError"] is True
        assert "Zeitzone" in r_bad["content"][0]["text"]
