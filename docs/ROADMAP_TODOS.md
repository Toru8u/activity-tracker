# Projekt-Status, TODOs & Roadmap

Übersicht über den aktuellen Stand (**Schritt 1**) und die nächsten Ausbaustufen (**Fine-Tuning** und **Schritt 2**).

---

## Erledigt (Schritt 1 – Lokaler Privacy-Reducer)

- [x] `uv`-Projektsetup (`pyproject.toml`, Python >= 3.12, Entry-Point `activity-tracker`)
- [x] Pydantic-Konfiguration & Regel-Loader (`config.py`, `models.py`)
- [x] ActivityWatch-REST-Client mit automatischer Bucket-Erkennung über `type` (`aw_client.py`)
- [x] Sweep-Line-Timeline-Merger inkl. Overlap-Clamping & Multi-Browser-Matching (`merger.py`)
- [x] Privacy-Reducer mit Domain-Extraktion, App-Bereinigung, `ignore_apps`, `ignore_afk` und `audible`-Matching (`reducer.py`)
- [x] Exakte UTC-5-Minuten-Slice-Aggregation mit `<= 300s`-Invariante (`aggregator.py`)
- [x] Lokale SQLite-Datenbank (PostgreSQL-kompatibles Schema + `synced_at` + idempotentes `UPSERT`) und CSV-Export (`storage.py`)
- [x] CLI (`sync-local`, `report`, `export-csv`, `doctor --show-unmatched`) (`cli.py`)
- [x] Autarkes Zero-Dependency-Tuning-Skript (`scripts/collect_tuning_report.py`)
- [x] Deterministische `pytest`-Test-Suite (20 Tests inkl. Privacy-Audit & Idempotenz)
- [x] Erste Regeln anhand von macOS-Alltagsdaten verfeinert (`Notizen`, `KI / LLM`, `Home Assistant`, `Amazon Prime Video`, `System`)

---

## Aktuelle TODOs (Fine-Tuning-Phase)

- [ ] **macOS-Daten weiter beobachten (1–2 Tage):** Prüfen, ob noch weitere Apps oder Domains sinnvoll kategorisiert werden sollen.
- [ ] **Fedora KDE / Wayland testen:**
  - ActivityWatch >= v0.14.2 + `awatcher` + KWin-Skript + Firefox-Plugin einrichten ([INSTALL_FEDORA.md](INSTALL_FEDORA.md)).
  - Mit `scripts/collect_tuning_report.py --hours 48 --out fedora_tuning.json` prüfen, ob Wayland-Window-Events sauber ankommen und Linux-/Gaming-Apps in `rules.example.json` ergänzen.
- [ ] **Windows (Shared PC) testen:**
  - Port-Trennung `5600` vs. `5601` einrichten ([INSTALL_WINDOWS.md](INSTALL_WINDOWS.md)) und Prozessnamen (inkl. Steam/Proton/Controller-Spiele) feinjustieren.
- [x] **CLI-Feinfeature:** Flag `--replace-window` bei `sync-local`, um die Slices innerhalb des Lookback-Fensters vor dem `UPSERT` atomar zu ersetzen, falls Regeln nachträglich geändert wurden.
- [ ] **Automatisierter Hintergrund-Sync (lokal):** Vorlagen für stündliches `activity-tracker sync-local`:
  - macOS: `launchd` LaunchAgent
  - Fedora: `systemd --user` Timer
  - Windows: Aufgabenplanung (Task Scheduler)
- [ ] **Git-Initialisierung abschließen:** Initialen Commit der Schritt-1-Basis inkl. `docs/`, `scripts/` und `tests/` erstellen.

---

## Roadmap: Schritt 2 (Zentraler Server & Web-UI im Heimnetz)

*Architektonisch bereits über `person_id`, `device_id`, `slice_start` und `synced_at` in `activity_slices` vorbereitet.*

- [ ] **Zentraler Backend-Service (FastAPI + PostgreSQL):**
  - `POST /api/v1/slices/batch`: Idempotenter `UPSERT` von ungesyncten 5-Minuten-Slices (`synced_at IS NULL`).
  - `GET /api/v1/rules`: Zentrale Verteilung der `rules.json` an alle Clients (mit ETag/Versionierung).
  - Geräte-/Personen-Authentifizierung (z. B. je `device_id` ein API-Token in `config.toml`).
- [ ] **Client-Erweiterung (`push-sync` / `pull-rules`):**
  - Zieht zentrale `rules.json` vom Server, synchronisiert lokal und lädt ungesyncte Slices hoch; setzt lokal `synced_at` erst nach erfolgreicher Server-Bestätigung (voll offline-fähig).
- [ ] **Schlanke Web-UI:**
  - Tages-, Wochen- und Monatsübersicht **über alle Geräte kombiniert** pro `person_id` (und gefiltert nach Gerät/Kategorie/App-Label).
  - Erste/letzte Aktivität pro Tag, Gesamtnutzungszeit und Verlaufs-Diagramme.
- [ ] **Optional (Heimnetz-Integration):** Aggregierte Tagesstatistiken oder Status-Endpunkt für Home Assistant.
