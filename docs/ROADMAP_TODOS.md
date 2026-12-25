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

*Architektonisch bereits über `person_id`, `device_id`, `slice_start` und `synced_at` in `activity_slices` vorbereitet.*

- [ ] **Zentraler Backend-Service (FastAPI + PostgreSQL):**
  - `POST /api/v1/slices/batch`: Idempotenter `UPSERT` / Replace-Window von 5-Minuten-Slices pro `(person_id, device_id)`.
  - `GET /api/v1/rules`: Zentrale Verteilung des gemeinsamen Familien-Regelwerks an alle Clients (mit ETag/Versionierung).
  - Geräte-Authentifizierung (API-Token pro `device_id` in `config.toml`).
- [ ] **Multi-Arch Docker-Image via GitHub Actions → GHCR:** Automatischer Build (`amd64`/`arm64`) und Veröffentlichung in der GitHub Container Registry.
- [ ] **Einfaches `compose.yml`-Deployment für Arcane:** Fertige `compose.yml` (Server + PostgreSQL + Grafana-Dashboard), sodass der Betrieb im Heimnetz direkt per Compose gestartet werden kann.
- [ ] **Client-Erweiterung (`push-sync` / `pull-rules`):** Nutzt die lokale SQLite-DB als Offline-Puffer und setzt `synced_at` erst nach erfolgreicher Server-Bestätigung.
