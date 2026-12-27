# Regelwerk (`rules.example.json` + `rules.local.json`) & Tuning-Skript

Diese Anleitung erklärt das 2-Schichten-Regelwerk (`rules.example.json` als öffentliche Basis + optionales privates Overlay `rules.local.json`) sowie den Workflow mit dem autarken Kollektor-Skript [scripts/collect_tuning_report.py](../scripts/collect_tuning_report.py).

---

## 1. Wie Regeln ausgewertet werden (2 Schichten, First-Match-Wins)

1. **Lokales / Familien-Overlay (`rules_override_path`, z. B. `rules.local.json`, nicht in Git):** Wird *immer zuerst* ausgewertet. Ist die Datei nicht vorhanden, wird sie einfach übersprungen.
2. **Eingebaute Minimal-Basis (`src/activity_tracker/default_rules.json`):** Enthält bewusst **nur** die Browser-Liste, `ignore_apps` (Sperrbildschirm) sowie den Datenschutz-Fallback `Browser Fallback` (`Browsing / Browser`) und `Sonstiges / Andere App`. Alle inhaltlichen Kategorien werden vollständig über `rules.local.json` (bzw. zentral auf dem Server) gesteuert.
   *(Die Datei [rules.example.json](../rules.example.json) dient als kopierbare Starthilfe für eine eigene `rules.local.json`.)*

Innerhalb des kombinierten Regelwerks gewinnt strikt die **erste passende Regel**:

1. **`ignore_apps`:** Sperrbildschirm-/System-Apps (`loginwindow`, `lockapp`, `screensaverengine`, `kscreenlocker`) werden vorab komplett verworfen.
2. **Spezifische Domain-/App-Regeln:**
   - `domain_regex`: Matcht nur auf den Hostnamen ohne `www.`, Pfad und Query-Parameter (z. B. `youtube.com`, `amazon.de`, `gemini.google.com`).
   - `audible`: Optional `true` / `false` (z. B. `amazon.de` + `audible: true` → `Video / Streaming`, normales Einkaufen ohne Audio → `Browsing / Browser`).
   - `app_regex`: Matcht auf den App-/Prozessnamen (z. B. `bg3`, `Notizen`, `Home Assistant`, `Finder`).
   - `ignore_afk`: Wenn `true`, zählt das Intervall auch bei `afk` (wichtig für Controller-/Gamepad-Spiele).
3. **Browser-Fallback:** `is_browser: true` fängt alle übrigen Webseiten datenschutzfreundlich als `Browsing / Browser` ab.
4. **Globaler Fallback:** Alles Unbekannte landet als `Sonstiges / Andere App`.

### Minimales Beispiel für `rules.local.json`

Eigene Spiele oder private Dienste legst du einfach in `rules.local.json` ab (steht in `.gitignore`, überlebt jedes `git pull` ohne Merge-Konflikte):

```json
{
  "version": 1,
  "rules": [
    {
      "name": "Eigenes Spiel",
      "match": { "app_regex": "(?i)^mein-spiel(\\.exe)?$" },
      "category": "Gaming",
      "app_label_from": "clean_app",
      "app_label": "Game",
      "ignore_afk": true
    }
  ]
}
```

---

## 2. Das autarke Kollektor-Skript (`collect_tuning_report.py`)

Für Systeme, auf denen noch kein `uv` oder das komplette Repository installiert ist (z. B. Fedora KDE oder Windows zum ersten Regel-Tuning), gibt es das Ein-Datei-Skript [scripts/collect_tuning_report.py](../scripts/collect_tuning_report.py).

- **Zero Dependencies:** Nutzt ausschließlich die Python-3-Standardbibliothek.
- **Privacy-by-Design:** Verwirft alle URL-Pfade, Query-Parameter, `file://`-Pfade und Fenstertitel direkt im RAM.

### Aufruf

```bash
# Standard (Port 5600, letzte 48 Stunden, Ausgabe in Datei)
python3 collect_tuning_report.py --hours 48 --out tuning_report.json

# Mit abweichendem Port (z. B. Windows Konto 2 auf Port 5601)
python3 collect_tuning_report.py --url http://127.0.0.1:5601 --hours 48 --out win_p2_tuning.json

# Ausgabe direkt auf stdout
python3 collect_tuning_report.py --hours 24
```

### Parameter
- `--url`: ActivityWatch-URL (Standard: `http://127.0.0.1:5600`)
- `--hours`: Rückblick in Stunden (Standard: `48`)
- `--min-seconds`: Mindestdauer in Sekunden pro Zeile (Standard: `1.0`)
- `--out`: Zielpfad für die JSON-Datei (optional; ohne Angabe Ausgabe auf `stdout`)

### Was im JSON steht (und warum)
- `environment` & `buckets` + `warnings`: Zeigt sofort, ob Wayland/`awatcher`, AFK-Watcher und `aw-watcher-web` Events liefern.
- `apps`: Bereinigte App-Namen mit `not_afk_sec` und `afk_sec` – ideal, um einerseits unbekannte Apps und andererseits Spiele mit hohem `afk_sec`-Anteil (für `ignore_afk: true`) zu erkennen.
- `web_domains` & `foreground_web_domains`: Reine Hostnamen aufgeteilt nach `not_afk_sec`, `afk_audible_sec` und `afk_silent_sec` – zeigt, welche Domains eine eigene Regel (z. B. Streaming mit `audible: true` oder Produktivität/LLM) verdienen.

---

## 3. Familien-Workflow mit lokalem Editor (`review-gaps` / `export-gaps`)

### Mit Heimnetz-Server (empfohlen)
1. **Desktop-Link „Activity Tracker – Regel-Lücken“** anklicken (oder `activity-tracker review-gaps` ausführen):
   - Ruft zuerst aktuelle Server-Regeln ab, liest ActivityWatch lokal aus und öffnet den **100 % lokalen Editor** im Browser (keine Fenstertitel, keine URL-Pfade).
2. **Prüfen & Einreichen:**
   - Nur angehakte Zeilen mit Kategorie werden übernommen.
   - Klick auf **„Direkt an Server senden“** überträgt den Vorschlag sicher über `config.toml` an den Server (automatisch mit `person_id`, `device_id` und Datum gespeichert).
   - **Fallback:** Alternativ `rules_proposal_*.json` herunterladen und auf `http://<server-ip>:<port>/#upload` hochladen (oder per `activity-tracker submit-proposal <datei>`).
3. **Admin-Prüfung & 1-Klick-Merge:**
   - Unter `http://<server-ip>:<port>/admin` (Admin-Token) jede Regel als `Neu` / `Duplikat` / `Konflikt` prüfen und per **1-Klick-Merge** (inkl. automatischem Backup & Rollback) übernehmen oder als JSON herunterladen.
   - Beim nächsten `sync` (automatisch alle 60 Min. oder über den Desktop-Link **„Activity Tracker – Jetzt syncen“**) erhalten alle Geräte sofort die neuen Regeln.

### Ohne Server (File-Share)
1. **Auf jedem Familienrechner Lücken prüfen:**
   ```bash
   activity-tracker export-gaps --hours 72
   # Optional inkl. Top-Domains aus "Browsing / Browser" (nur Hostnamen, ohne private Fenster):
   activity-tracker export-gaps --hours 72 --include-domains
   ```
   Dadurch entsteht eine **100 % offline nutzbare HTML-Datei** (`gaps_review_<device_id>.html`).
2. **Im Browser prüfen & anpassen:**
   - Unerwünschte Zeilen einfach abwählen (nur angehakte Zeilen mit Kategorie werden exportiert).
   - Automatische Vorschläge (z. B. hoher AFK-Anteil → `Gaming` + `ignore_afk`) kontrollieren oder per Dropdown eigene Kategorie/Label vergeben.
   - Klick auf **„Regel-Vorschlag speichern (JSON)“** lädt `rules_proposal_<device_id>.json` im exakten `rules.local.json`-Zielformat herunter.
3. **Rückgabe per internem File-Share:** Die kleine JSON-Datei in einen Sammelordner (z. B. `vorschlaege/`) auf dem internen File-Share legen.
4. **Zentral zusammenführen (`merge-rules`):**
   ```bash
   # Erst als Vorschau prüfen:
   activity-tracker merge-rules /pfad/zum/share/rules.local.json /pfad/zum/share/vorschlaege/rules_proposal_*.json --dry-run

   # Dann validiert & duplikatfrei übernehmen:
   activity-tracker merge-rules /pfad/zum/share/rules.local.json /pfad/zum/share/vorschlaege/rules_proposal_*.json
   ```
   *(Konflikte – gleicher Matcher, andere Kategorie – werden gemeldet und nicht still überschrieben.)*
5. **Verteilung:** Zeigt `rules_override_path` in jeder `config.toml` direkt auf den gemounteten Share-Pfad, nutzen alle Geräte beim nächsten `sync-local` automatisch die neuen Regeln. Allgemeine Regeln können zusätzlich in `rules.example.json` (und `src/activity_tracker/default_rules.json`) übernommen werden.

---

## 4. Entwickler-Workflow (mit Git & `pytest`)

1. **Daten sammeln:** 1–2 Tage regulär auf macOS, Fedora und/oder Windows arbeiten.
2. **Bericht erzeugen:**
   - Ohne Repo: `python3 collect_tuning_report.py --hours 48 --out <geraet>_tuning.json`
   - Mit Repo: `uv run activity-tracker doctor --show-unmatched --hours 48`
3. **Regeln erweitern:** Allgemeine App-/Domain-Regeln in [rules.example.json](../rules.example.json) **und** [src/activity_tracker/default_rules.json](../src/activity_tracker/default_rules.json) ergänzen; persönliche oder familienspezifische Regeln in die lokale `rules.local.json` legen.
4. **Tests & lokaler Re-Sync:**
   ```bash
   uv run pytest -v
   uv run activity-tracker sync-local --hours 48 --replace-window
   uv run activity-tracker report --days 7
   ```
   *(Hinweis: `--replace-window` ersetzt die Slices des gewählten Zeitfensters für dieses Gerät atomar, sodass nach einer Regeländerung keine veralteten `Sonstiges`-Zeilen neben den neuen Kategorien stehen bleiben – ältere Historie bleibt erhalten.)*
