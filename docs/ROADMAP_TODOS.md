# Projekt-Status, TODOs & Roadmap

Übersicht über die drei Ausbauphasen des Projekts.

---

## Phase 1 & 1b – Lokaler Privacy-Reducer & Public-Readiness (Erledigt)

- [x] `uv`-Projektsetup (`pyproject.toml`, Python >= 3.12, Entry-Point `activity-tracker`)
- [x] Pydantic-Konfiguration & 2-Schichten-Regel-Loader (`rules.example.json` + optionales privates Overlay `rules.local.json`)
- [x] ActivityWatch-REST-Client mit automatischer Bucket-Erkennung über `type` (`aw_client.py`)
- [x] Sweep-Line-Timeline-Merger inkl. Overlap-Clamping, Multi-Browser-Matching & Private-Browsing-Schutz (`merger.py`)
- [x] Privacy-Reducer mit Domain-Extraktion, App-Bereinigung, `ignore_apps`, `ignore_afk` und `audible`-Matching (`reducer.py`)
- [x] Exakte UTC-5-Minuten-Slice-Aggregation mit `<= 300s`-Invariante (`aggregator.py`)
- [x] Lokale SQLite-Datenbank (PostgreSQL-kompatibles Schema + `synced_at` + idempotentes `UPSERT` + `--replace-window`) und CSV-Export (`storage.py`)
- [x] CLI (`sync-local`, `report`, `export-csv`, `doctor --show-unmatched`) (`cli.py`)
- [x] Autarkes Zero-Dependency-Tuning-Skript (`scripts/collect_tuning_report.py`)
- [x] Vollständige OS-Installationsanleitungen inkl. Git, `uv`/Python und Autostart (`INSTALL_MACOS.md`, `INSTALL_WINDOWS.md`, `INSTALL_FEDORA.md`)
- [x] GitHub Actions CI (`pytest` auf `ubuntu-latest`, `macos-latest`, `windows-latest`)
- [x] Repo für Public GitHub bereinigt (Noreply-Adresse, persönliche Regeln in `rules.local.json` ausgelagert)

---

## Phase 2 – Familien-Workflow, Lücken-Export & API-Vertrag

- [x] **Basis-Regeln im Paket gebündelt (`src/activity_tracker/default_rules.json`):** Git-freie Installation per `uv tool install .../main.zip` funktioniert direkt ohne `rules.example.json` daneben.
- [x] **Lücken-Export (`activity-tracker export-gaps`):** Eigenständiger Offline-HTML/JS-Editor (inkl. Vorschlägen, optionalem `--include-domains` Opt-in, Dark/Light-Mode und Zielformat-JSON-Export) sowie `--format json`.
- [x] **Regel-Zusammenführung (`activity-tracker merge-rules`):** Validiert und führt `rules_proposal_*.json` duplikatfrei inkl. Konflikterkennung in `rules.local.json` (z. B. auf internem File-Share) ein.
- [x] **Schnittstellen-Vertrag ([API_CONTRACT.md](API_CONTRACT.md)):** Festes JSON-Schema für `POST /api/v1/slices/batch` (inkl. Replace-Window), `GET /api/v1/rules` (ETag) und Token-Auth dokumentiert.
- [x] **Installations- & File-Share-Doku:** `uv tool install` (ohne Git) und gemounteter `rules_override_path` in README und OS-Anleitungen dokumentiert.
- [ ] **Fedora KDE / Wayland testen:** ActivityWatch >= v0.14.2 + `awatcher` + KWin-Skript + Firefox-Plugin einrichten ([INSTALL_FEDORA.md](INSTALL_FEDORA.md)).
- [ ] **Sync zunächst manuell halten:** Automatischen Hintergrund-Sync (`launchd` / Aufgabenplanung / `systemd --user`) erst später optional über `install-schedule` aktivieren, sobald Regeln und Workflow sitzen.

---

## Phase 3 – Lokaler Server (Docker / Arcane, PostgreSQL & Grafana)

- [x] **Zentraler Backend-Service (`src/activity_tracker/server/`, FastAPI + PostgreSQL):**
  - `GET /api/v1/health`, `POST /api/v1/slices/batch` (idempotenter `UPSERT` + atomares `replace_window` `[start, end)`), `GET /api/v1/rules` (`ETag` / `304`), konstante Bearer-Token-Auth pro `(person_id, device_id)`.
- [x] **Client-Erweiterung (`pull-rules`, `push-sync`, `sync`):**
  - 10 Tage (`240h`) Standard-Lookback, Offline-Puffer über `synced_at`, kombinierter Befehl `activity-tracker sync`.
- [x] **Multi-Arch Docker-Image (`Dockerfile` + `.github/workflows/docker.yml` → GHCR):** Automatischer Build (`linux/amd64`, `linux/arm64`).
- [x] **Standalone `compose.yml` für Arcane inkl. Grafana:** Automatische Provisionierung von PostgreSQL-Datenquelle & Starter-Dashboard (`deploy/grafana/provisioning/`), komplett ohne Host-Bind-Mounts ([SERVER_DEPLOY.md](SERVER_DEPLOY.md)).
- [x] **Rollout-Web-Portal & Admin-Merge (`/` & `/admin`):**
  - Installationsanleitung pro OS inkl. Copy-Paste-Einzeiler (`/setup/windows.ps1`, `/setup/unix.sh`)
  - Lokaler Editor `review-gaps` mit direktem **„An Server senden“**-Button (ohne `api_token` im HTML) + Web-Upload-Fallback auf `/`
  - Admin-Bereich `/admin` mit Regel-Diff, **1-Klick-Merge**, Download für manuellen Merge und automatischen Regel-Backups / Rollback
- [x] **Auto-Sync & Desktop-Verknüpfungen (`setup-schedule`, `setup-shortcuts`):**
  - Hintergrund-Sync 5 Min. nach Login + alle 60 Min. (Windows Task Scheduler unsichtbar via VBScript, macOS `launchd`, Linux `systemd --user`)
  - Zwei Desktop-Links: **„Activity Tracker – Jetzt syncen“** und **„Activity Tracker – Regel-Lücken“**
- [ ] **Im Heimnetz ausrollen:** Image nach Push in Arcane deployen, Gerätetokens vergeben und Familienrechner per Einzeiler einrichten.
