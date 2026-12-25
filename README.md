# Cross-Platform Activity Tracker

Freiwilliges, vertrauensbasiertes Nutzungs-Tracking über **macOS**, **Linux (Fedora KDE / Wayland)** und **Windows** hinweg.

## Kernprinzipien

- **Privacy-by-Design:** Rohe URLs, Suchanfragen, Dateipfade und Fenstertitel verlassen niemals den lokalen Rechner und werden weder in SQLite noch in CSV-Exporte oder Logfiles geschrieben. Sie existieren nur kurzzeitig im RAM während der Regelklassifizierung.
- **Echte Nutzung statt offener Fenster:** Ein Event zählt nur als aktiv, wenn:
  - der Nutzer aktiv ist (`not-afk`), **oder**
  - das aktive Browser-Fenster Audio abspielt (`is_browser && audible == true`, z. B. YouTube/Streaming), **oder**
  - die aktive App eine Regel mit `ignore_afk == true` matcht (z. B. Gamepad-Spiele).
- **Idempotente 5-Minuten-Slices:** Alle aktiven Zeiten werden in disjunkte UTC-5-Minuten-Scheiben (`max. 300s`) aggregiert und per Composite-Primary-Key (`UPSERT`) lokal gespeichert.

---

## Quickstart (lokaler Client)

Voraussetzung: [`uv`](https://docs.astral.sh/uv/) (lädt passendes **Python 3.12+** automatisch herunter) und ein lokal laufendes **ActivityWatch** (siehe OS-Anleitungen unten).

### Option A: Ohne Git (empfohlen für Familienrechner)

```bash
# 1. Direkt von GitHub installieren (ohne git clone; Basis-Regeln sind im Paket enthalten)
uv tool install https://github.com/Toru8u/activity-tracker/archive/refs/heads/main.zip

# Update auf die neueste Version:
# uv tool install --reinstall https://github.com/Toru8u/activity-tracker/archive/refs/heads/main.zip
```

Danach genügt eine lokale `config.toml` (auf Basis von [config.example.toml](config.example.toml)) – optional mit `rules_override_path` auf eine lokale oder per **File-Share gemountete** `rules.local.json`:

```bash
activity-tracker doctor --show-unmatched
activity-tracker sync            # pull-rules -> sync-local (10d) -> push-sync (offline-fähig)
activity-tracker report --days 7

# Regel-Lücken im lokalen Offline-HTML-Editor prüfen (ohne Server):
activity-tracker export-gaps --hours 72
# Optional inkl. Top-Domains aus 'Browsing / Browser' (nur Hostnamen, ohne private Fenster):
activity-tracker export-gaps --hours 72 --include-domains
```

### Option B: Mit Git (Entwicklung & Tests)

```bash
# 1. Repository klonen & Abhängigkeiten installieren
git clone https://github.com/Toru8u/activity-tracker.git
cd activity-tracker
uv sync

# 2. Lokale Konfiguration anlegen (nicht in Git)
cp config.example.toml config.toml

# 3. Prüfen, syncen, auswerten
uv run activity-tracker doctor --show-unmatched
uv run activity-tracker sync-local --hours 24
uv run activity-tracker report --days 7

# 4. CSV-Export & Automatisierte Tests (ohne laufendes ActivityWatch)
uv run activity-tracker export-csv --out report.csv --days 7
uv run pytest -v
```

---

## Dokumentation

| Thema | Datei |
| :--- | :--- |
| Setup-Übersicht (Einstieg) | [docs/CLIENT_SETUP.md](docs/CLIENT_SETUP.md) |
| Installation macOS (inkl. Bedienungshilfen & Browser-Plugin) | [docs/INSTALL_MACOS.md](docs/INSTALL_MACOS.md) |
| Installation Fedora KDE / Wayland (inkl. `awatcher` & KWin-Skript) | [docs/INSTALL_FEDORA.md](docs/INSTALL_FEDORA.md) |
| Installation Windows (inkl. Shared-PC 2-User-Ports `5600`/`5601`) | [docs/INSTALL_WINDOWS.md](docs/INSTALL_WINDOWS.md) |
| Regelwerk, Offline-HTML-Editor (`export-gaps`) & `merge-rules` | [docs/TUNING_AND_RULES.md](docs/TUNING_AND_RULES.md) |
| API-Vertrag für Phase 3 (Client ↔ Server) | [docs/API_CONTRACT.md](docs/API_CONTRACT.md) |
| Server-Deployment in Arcane (PostgreSQL + Grafana + `compose.yml`) | [docs/SERVER_DEPLOY.md](docs/SERVER_DEPLOY.md) |
| Status, TODOs & Roadmap (Phase 1–3) | [docs/ROADMAP_TODOS.md](docs/ROADMAP_TODOS.md) |
