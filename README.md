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

## Quickstart (lokaler Client – Phase 1)

Voraussetzung: [`uv`](https://docs.astral.sh/uv/) (lädt passendes **Python 3.12+** automatisch herunter), **Git** und ein lokal laufendes **ActivityWatch** (siehe OS-Anleitungen unten).

```bash
# 1. Repository klonen & Abhängigkeiten installieren
git clone https://github.com/Toru8u/activity-tracker.git
cd activity-tracker
uv sync

# 2. Lokale Konfiguration anlegen (nicht in Git)
cp config.example.toml config.toml
# rules.example.json wird direkt als Basis-Regelwerk genutzt.
# Optional für eigene/Familien-Regeln: rules.local.json anlegen (nicht in Git).

# 3. Verbindung, Buckets und nicht gematchte Apps prüfen
uv run activity-tracker doctor --show-unmatched

# 4. Letzte 24h lokal reduzieren und in SQLite speichern
uv run activity-tracker sync-local --hours 24

# 5. Tages- und Wochenbericht anzeigen
uv run activity-tracker report --days 7

# 6. CSV-Export erzeugen
uv run activity-tracker export-csv --out report.csv --days 7

# 7. Automatisierte Tests (ohne laufendes ActivityWatch)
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
| Regelwerk & Tuning-Skript (`collect_tuning_report.py`) | [docs/TUNING_AND_RULES.md](docs/TUNING_AND_RULES.md) |
| Status, TODOs & Roadmap für Schritt 2 (Server + Web-UI) | [docs/ROADMAP_TODOS.md](docs/ROADMAP_TODOS.md) |
