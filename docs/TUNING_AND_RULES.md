# Regelwerk (`rules.json`) & Tuning-Skript

Diese Anleitung erklärt die Funktionsweise der Regeln in `rules.example.json` / `rules.json` sowie den Workflow mit dem autarken Kollektor-Skript [scripts/collect_tuning_report.py](../scripts/collect_tuning_report.py).

---

## 1. Wie Regeln ausgewertet werden (First-Match-Wins)

Die Regeln in `rules.json` werden strikt **von oben nach unten** geprüft – die erste passende Regel gewinnt:

1. **`ignore_apps`:** Sperrbildschirm-/System-Apps (`loginwindow`, `lockapp`, `screensaverengine`, `kscreenlocker`) werden vorab komplett verworfen.
2. **Spezifische Domain-/App-Regeln:**
   - `domain_regex`: Matcht nur auf den Hostnamen ohne `www.`, Pfad und Query-Parameter (z. B. `youtube.com`, `amazon.de`, `gemini.google.com`).
   - `audible`: Optional `true` / `false` (z. B. `amazon.de` + `audible: true` → `Video / Streaming`, normales Einkaufen ohne Audio → `Browsing / Browser`).
   - `app_regex`: Matcht auf den App-/Prozessnamen (z. B. `bg3`, `Notizen`, `Home Assistant`, `Finder`).
   - `ignore_afk`: Wenn `true`, zählt das Intervall auch bei `afk` (wichtig für Controller-/Gamepad-Spiele).
3. **Browser-Fallback:** `is_browser: true` fängt alle übrigen Webseiten datenschutzfreundlich als `Browsing / Browser` ab.
4. **Globaler Fallback:** Alles Unbekannte landet als `Sonstiges / Andere App`.

> **Wichtig:** Änderungen an den gemeinsamen Regeln immer zuerst in [rules.example.json](../rules.example.json) pflegen und danach in die lokale `rules.json` übernehmen.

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

## 3. Workflow fürs Regel-Fine-Tuning über mehrere Rechner

1. **Daten sammeln:** 1–2 Tage regulär auf macOS, Fedora und/oder Windows arbeiten.
2. **Bericht erzeugen:**
   - Ohne Repo: `python3 collect_tuning_report.py --hours 48 --out <geraet>_tuning.json`
   - Mit Repo: `uv run activity-tracker doctor --show-unmatched --hours 48`
3. **Regeln erweitern:** Neue App-/Domain-Regeln in [rules.example.json](../rules.example.json) ergänzen und nach `rules.json` kopieren.
4. **Tests & lokaler Re-Sync:**
   ```bash
   uv run pytest -v
   uv run activity-tracker sync-local --hours 48 --replace-window
   uv run activity-tracker report --days 7
   ```
   *(Hinweis: `--replace-window` ersetzt die Slices des gewählten Zeitfensters für dieses Gerät atomar, sodass nach einer Regeländerung keine veralteten `Sonstiges`-Zeilen neben den neuen Kategorien stehen bleiben – ältere Historie bleibt erhalten.)*
