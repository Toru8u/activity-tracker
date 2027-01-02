# Server-Deployment in Arcane (PostgreSQL + FastAPI + Grafana)

Mit der fertigen [compose.yml](../compose.yml) läuft der zentrale Heimnetz-Server inklusive PostgreSQL und vorkonfiguriertem **Grafana-Starter-Dashboard** komplett **ohne Host-Bind-Mounts**.

Das Multi-Arch-Docker-Image (`linux/amd64`, `linux/arm64`) wird automatisch über GitHub Actions ([docker.yml](../.github/workflows/docker.yml)) nach `ghcr.io/toru8u/activity-tracker-server:latest` gebaut.

---

## 1. Geräte-Tokens erzeugen

Pro Gerät ein zufälliges Token generieren (z. B. lokal im Terminal):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Daraus das JSON für `ACTIVITY_TRACKER_TOKENS_JSON` zusammensetzen:

```json
{"TOKEN_1":{"person_id":"person_1","device_id":"macbook_p1"},"TOKEN_2":{"person_id":"person_2","device_id":"win_pc_p2"}}
```

---

## 2. In Arcane deployen

1. In **Arcane** ein neues Projekt anlegen:
   - **Compose-Feld:** Den Inhalt von [compose.yml](../compose.yml) **unverändert** einfügen.
   - **`.env` / Environment-Feld:** Den Inhalt von [.env.example](../.env.example) einfügen und die 3 Pflichtfelder anpassen:
     - `POSTGRES_PASSWORD`: starkes Passwort (nur `A-Za-z0-9`, da es in `DATABASE_URL` eingebettet wird)
     - `GF_SECURITY_ADMIN_PASSWORD`: Grafana-Admin-Passwort
     - `ACTIVITY_TRACKER_TOKENS_JSON`: einzeiliges JSON in einfachen Anführungszeichen (`'...'`) aus Schritt 1
   - Optional: `SERVER_PORT` (Standard `8080`), `GRAFANA_PORT` (Standard `3000`).
2. *(Falls Arcane ohne GHCR-Login pullt: auf GitHub unter **Packages → `activity-tracker-server` → Package settings** prüfen, ob Visibility auf **Public** steht.)*
3. **Deploy** klicken:
   - `postgres` startet zuerst und legt das Volume `pg_data` an.
   - `server` erzeugt beim ersten Start automatisch das `activity_slices`-Schema in PostgreSQL und befüllt das Volume `grafana_provisioning` mit Datenquelle & Starter-Dashboard.
   - `grafana` startet automatisch mit dem fertigen Dashboard **„Activity Tracker – Übersicht“** (`http://<server-ip>:3000`).
4. Health-Check prüfen: `http://<server-ip>:8080/api/v1/health` → `{"status":"ok","rules_version":1}`.
5. **Web-Portal öffnen:** `http://<server-ip>:8080/` bietet die Installationsanleitung pro OS, Copy-Paste-Einzeiler (`/setup/windows.ps1`, `/setup/unix.sh`), den Grafana-Link und den Web-Upload-Fallback für `rules_proposal_*.json`.
6. **Admin-Bereich (`/admin`):** `http://<server-ip>:8080/admin` (geschützt mit `ACTIVITY_TRACKER_ADMIN_TOKEN`) ermöglicht Diff-Prüfung, **1-Klick-Merge** von Vorschlägen, JSON-Downloads sowie **1-Klick-Rollback** aus automatischen Regel-Backups (`/data/rules_backups/`).

---

## 3. Zentrale Familien-Regeln (`rules.local.json`) hinterlegen & aktualisieren

Die zentrale Overlay-Datei liegt im Named Volume `server_data` unter `/data/rules.local.json`. Automatische Backups vor jedem `push-rules`, Merge oder Rollback liegen unter `/data/rules_backups/`, eingereichte Vorschläge unter `/data/proposals/`.

- **Empfohlen: Direkt per HTTP hochladen (`push-rules`):**
  1. In Arcane `.env` einmal `ACTIVITY_TRACKER_ADMIN_TOKEN=<ZUFALLS_ADMIN_TOKEN>` setzen und den Stack neu starten.
  2. Auf deinem Admin-Rechner in `config.toml` unter `[server]` optional `admin_token = "<ZUFALLS_ADMIN_TOKEN>"` eintragen (alternativ per Env `ACTIVITY_TRACKER_ADMIN_TOKEN` oder Flag `--admin-token`).
  3. Hochladen (validiert lokal & serverseitig, kein Neustart nötig):
     ```bash
     activity-tracker push-rules rules.local.json
     ```
- **Alternative (Fallback ohne Admin-Token):**
  ```bash
  docker cp rules.local.json <server-container-name>:/data/rules.local.json
  ```
- Ein Container-Neustart ist **nicht** nötig – `GET /api/v1/rules` liest die Datei aktuell ein und aktualisiert das `ETag` automatisch.

---

## 4. Clients verbinden & syncen

In der `config.toml` jedes Rechners den `[server]`-Abschnitt ergänzen:

```toml
[processing]
lookback_hours = 240   # 10 Tage Lookback / Regel-Korrektur-Fenster
slice_minutes = 5

[server]
base_url = "http://192.168.178.10:8080"
api_token = "TOKEN_FUER_DIESES_GERAET"
timeout_sec = 15
rules_cache_path = "./data/server_rules.json"
```

Danach genügt **ein einziger Befehl** (sofort syncen – niemand muss auf neue Regeln warten):

```bash
activity-tracker sync
```

Dieser führt automatisch aus:
1. `pull-rules` (holt zentrale Regeln per `ETag`, offline-tolerant)
2. `sync-local --replace-window` (berechnet die letzten 10 Tage frisch aus ActivityWatch)
3. `push-sync --replace-window` (überträgt zuerst ältere Offline-Slices, ersetzt dann das 10-Tage-Fenster atomar auf dem Server und setzt `synced_at`)

Einzelbefehle bei Bedarf:
- `activity-tracker pull-rules`
- `activity-tracker push-sync`
- `activity-tracker sync --no-push` / `--no-pull-rules`

---

## 5. MCP-Server verbinden (Auswertungen in Antigravity)

Der Server bringt direkt einen zustandslosen **Streamable-HTTP-MCP-Endpunkt** unter `/mcp` mit (geschützt durch dein bestehendes `ACTIVITY_TRACKER_ADMIN_TOKEN`, kein extra Container nötig).

In `~/.gemini/config/mcp_config.json` ergänzen:

```json
{
  "mcpServers": {
    "activity-tracker": {
      "url": "http://192.168.1.51:9001/mcp",
      "headers": {
        "Authorization": "Bearer <DEIN_ADMIN_TOKEN>"
      }
    }
  }
}
```

Verfügbare Read-Only-Tools: `list_persons_and_devices`, `get_gap_review_recommendations`, `get_activity_summary`, `get_daily_breakdown`, `get_hourly_patterns`, `compare_periods` und `get_rules_and_proposals_status`.
