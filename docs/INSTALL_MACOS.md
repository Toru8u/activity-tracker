# Installation auf macOS

Anleitung für Git, `uv` (inkl. Python), ActivityWatch, Browser-Plugin und den lokalen `activity-tracker`-Client unter **macOS**.

---

## 1. Voraussetzungen: `uv` & Python (ohne Git möglich)

`uv` verwaltet die benötigte **Python 3.12+**-Version automatisch – eine separate Python-Installation ist nicht nötig.

```bash
# uv installieren (offizieller Installer)
curl -LsSf https://astral.sh/uv/install.sh | sh
# Alternativ über Homebrew:
# brew install uv

# Terminal neu öffnen, dann prüfen:
uv --version

# Option A (empfohlen ohne Git): Client direkt von GitHub installieren
uv tool install https://github.com/Toru8u/activity-tracker/archive/refs/heads/main.zip

# Option B (mit Git, für Entwicklung/Tests):
# git clone https://github.com/Toru8u/activity-tracker.git
# cd activity-tracker && uv sync
```

*(Die Standard-Regeln sind direkt im Paket enthalten – `git` wird für den normalen Betrieb nicht benötigt.)*

---

## 2. ActivityWatch installieren & Autostart aktivieren

1. Das aktuelle macOS-Release (`.dmg`) von <https://activitywatch.net/downloads/> herunterladen.
2. `ActivityWatch.app` in `/Applications` ziehen und starten.
3. Prüfen, ob ActivityWatch in der Menüleiste erscheint.
4. **Autostart nach Neustart zuverlässig aktivieren:**
   - **Systemeinstellungen → Allgemein → Anmeldeobjekte & Erweiterungen** öffnen.
   - Unter *Bei der Anmeldung öffnen* auf `+` klicken und **`ActivityWatch`** aus `/Applications` hinzufügen.
   - Zusätzlich im ActivityWatch-Menüleisten-Icon prüfen, ob *Start at login* aktiv ist.

---

## 3. Berechtigungen freigeben (wichtig!)

Ohne Accessibility-Rechte kann macOS nicht auslesen, welche App gerade im Vordergrund ist:

1. **Systemeinstellungen → Datenschutz & Sicherheit → Bedienungshilfen** öffnen.
2. `ActivityWatch` (bzw. `aw-watcher-window`, falls separat aufgeführt) aktivieren.
3. Falls nach einem ActivityWatch-Update keine Window-Events mehr ankommen: Eintrag einmal mit `-` entfernen, neu hinzufügen und ActivityWatch neu starten.

---

## 4. Browser-Plugin (`aw-watcher-web`) installieren

Nur mit dem Browser-Plugin erkennt der Tracker Domains (z. B. `youtube.com`, `amazon.de` für Prime Video, `gemini.google.com`) und den `audible`-Status (Video läuft weiter, während Maus/Tastatur ruhen):

- **Firefox / Chrome / Brave / Edge:** Offizielle Erweiterung **ActivityWatch Web Watcher** (`aw-watcher-web`) aus dem jeweiligen Add-on-Store installieren.
- **Hinweise:**
  - **Private/Inkognito-Fenster:** Werden auch bei aktiven Extensions strikt als generisches `Browsing / Browser` ohne Domain-/Audible-Daten behandelt.
  - **Safari:** Hat kein offizielles `aw-watcher-web`-Plugin. Für YouTube-/Streaming-/Web-Erkennung auf macOS empfiehlt sich Firefox, Chrome, Brave oder Edge.

---

## 5. Client konfigurieren & prüfen

Eine `config.toml` in einem beliebigen Ordner anlegen (z. B. `~/activity-tracker/config.toml`):

```toml
[identity]
person_id = "person_1"
device_id = "macbook_p1"
os_type = "macos"

[storage]
db_path = "./data/activity.sqlite"
# Basis-Regeln kommen automatisch aus dem Paket.
# Optional: eigene/Familien-Regeln (lokal ODER Pfad auf gemounteten File-Share):
rules_override_path = "/Volumes/Familie/activity-tracker/rules.local.json"
```

Verbindung und Buckets testen:

```bash
# Bei Option A (uv tool install):
activity-tracker doctor --show-unmatched

# Bei Option B (Git-Checkout):
# uv run activity-tracker doctor --show-unmatched
```

Erwartete Ausgabe:
- `Window (currentwindow)`: `aw-watcher-window_<hostname>` mit Events `> 0`
- `AFK (afkstatus)`: `aw-watcher-afk_<hostname>` mit Events `> 0`
- `Web (web.tab.current)`: z. B. `aw-watcher-web-firefox_<hostname>` mit Events `> 0`

---

## 6. Hinweise zu Akkulaufzeit & Betrieb

- Unser `activity-tracker`-CLI läuft nicht dauerhaft, sondern nur kurz bei Bedarf (`sync-local`, < 1s).
- ActivityWatch selbst verbraucht im Hintergrund sehr wenig Strom (typischerweise < 1–2 % pro Tag).
- **Wichtig:** Die ActivityWatch-Web-UI (`http://127.0.0.1:5600`) im Browser **nicht dauerhaft als offenen Tab liegen lassen**, da das Live-Dashboard unnötig CPU/Akku zieht.
- Optional kann in ActivityWatch das Window-Polling (`poll_time`) von `1.0s` auf `2.0–3.0s` erhöht werden, da wir ohnehin in 5-Minuten-Slices aggregieren.
