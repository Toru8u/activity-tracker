# Installation auf Windows (inkl. Shared-PC mit 2 Benutzern)

Anleitung für Git, `uv` (inkl. Python) und **Windows 10/11** – inklusive Port-Trennung für einen gemeinsam genutzten PC mit **2 getrennten Windows-Benutzerkonten**.

---

## 1. Voraussetzungen: `uv` & Python (ohne Git möglich)

`uv` verwaltet **Python 3.12+** automatisch – eine separate Python-Installation ist nicht erforderlich. In **PowerShell** ausführen:

```powershell
# uv installieren (offizieller Installer)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# PowerShell neu öffnen, dann prüfen:
uv --version

# Option A (empfohlen ohne Git): Client direkt von GitHub installieren
uv tool install https://github.com/Toru8u/activity-tracker/archive/refs/heads/main.zip

# Option B (mit Git, für Entwicklung/Tests):
# winget install --id Git.Git -e --source winget
# git clone https://github.com/Toru8u/activity-tracker.git
# cd activity-tracker; uv sync
```

*(Die Standard-Regeln sind direkt im Paket enthalten – `git` wird für den normalen Betrieb nicht benötigt.)*

---

## 2. Standard-Installation (Benutzerkonto 1 – Port `5600`)

1. Windows-Installer (`.exe`) von <https://activitywatch.net/downloads/> im Benutzerkonto von Person 1 installieren und starten.
2. Im genutzten Browser (Firefox / Chrome / Edge / Brave) die Extension **ActivityWatch Web Watcher** (`aw-watcher-web`) installieren.
3. Prüfen, ob ActivityWatch beim Windows-Login automatisch startet (Task-Manager → *Autostart*).
4. Client konfigurieren (`config.toml` anlegen; bei `uv tool install` reicht ein eigener Ordner wie `%USERPROFILE%\activity-tracker\`):
   ```toml
   [identity]
   person_id = "person_1"
   device_id = "win_shared_p1"
   os_type = "windows"

   [activitywatch]
   base_url = "http://127.0.0.1:5600"

   [storage]
   db_path = "./data/activity.sqlite"
   # Basis-Regeln kommen automatisch aus dem Paket.
   # Optional: lokale Datei ODER gemounteter File-Share (z. B. "Z:/activity-tracker/rules.local.json")
   rules_override_path = "Z:/activity-tracker/rules.local.json"
   ```

---

## 3. Zweites Benutzerkonto (Shared PC – Port `5601`)

Beim schnellen Windows-Benutzerwechsel bleiben Prozesse von Konto 1 oft aktiv. Wenn Konto 2 ebenfalls Port `5600` verwendet, schlägt der Start von `aw-server` fehl oder Daten landen im falschen Konto. Deshalb bekommt **Konto 2 einen eigenen Port (`5601`)**:

Im Windows-Benutzerkonto von **Person 2** ActivityWatch installieren, danach komplett beenden (System-Tray → *Quit*) und diese 4 Stellen anpassen:

1. **`%LOCALAPPDATA%\activitywatch\aw-server\aw-server.toml`** (Ordner/Datei neu anlegen, falls nicht vorhanden):
   ```toml
   [server]
   host = "127.0.0.1"
   port = 5601
   ```

2. **`%LOCALAPPDATA%\activitywatch\aw-client\aw-client.toml`** (damit `aw-watcher-window` und `aw-watcher-afk` auf Port `5601` schreiben):
   ```toml
   [server]
   hostname = "127.0.0.1"
   port = 5601
   ```

3. **Browser-Extension (`aw-watcher-web`) in Konto 2:**
   - In den Extension-Einstellungen von `aw-watcher-web` im Browser von Konto 2 die Server-URL auf `http://127.0.0.1:5601` umstellen.

4. **Client-Konfiguration (`config.toml`) in Konto 2:**
   ```toml
   [identity]
   person_id = "person_2"
   device_id = "win_shared_p2"
   os_type = "windows"

   [activitywatch]
   base_url = "http://127.0.0.1:5601"

   [storage]
   db_path = "./data/activity.sqlite"
   # Basis-Regeln kommen automatisch aus dem Paket.
   rules_override_path = "Z:/activity-tracker/rules.local.json"
   ```

5. ActivityWatch in Konto 2 wieder starten und prüfen:
   ```powershell
   # Bei Option A (uv tool install):
   activity-tracker doctor --show-unmatched
   # Bei Option B (Git-Checkout): uv run activity-tracker doctor --show-unmatched
   ```
   *(Falls du zunächst nur `collect_tuning_report.py` nutzt: `python scripts\collect_tuning_report.py --url http://127.0.0.1:5601 --hours 48 --out win_p2_tuning.json`.)*

---

## 4. Hinweise zu Gaming & Steam unter Windows

- **Steam-Launcher vs. echtes Spiel:** Der Steam-Client (`steam.exe`, `steamwebhelper.exe`) wird als `Gaming-Launcher / Steam-Client` gezählt (`ignore_afk = false`) – läuft er nur im Hintergrund oder bei AFK, zählt er **nicht**.
- **Gamepad-/Controller-Spiele:** Weil Controller-Eingaben von `aw-watcher-afk` oft nicht als Maus-/Tastatur-Aktivität erkannt werden, brauchen Spiele eine Regel mit `"ignore_afk": true`.
- **Neue Spiele ergänzen:** Nach einer Spielsession einfach `uv run activity-tracker doctor --show-unmatched` (oder `collect_tuning_report.py`) ausführen – dort erscheint der saubere Prozessname (ohne `.exe` und ohne Fenstertitel) inklusive `afk_sec`, sodass man ihn gezielt in `rules.local.json` (Overlay) aufnehmen kann.
