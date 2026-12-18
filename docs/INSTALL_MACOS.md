# Installation auf macOS

Anleitung für ActivityWatch, Browser-Plugin und den lokalen `activity-tracker`-Client unter **macOS**.

---

## 1. ActivityWatch installieren

1. Das aktuelle macOS-Release (`.dmg`) von <https://activitywatch.net/downloads/> herunterladen.
2. `ActivityWatch.app` in `/Applications` ziehen und starten.
3. Prüfen, ob ActivityWatch in der Menüleiste erscheint und im Autostart aktiviert ist (*Start at login*).

---

## 2. Berechtigungen freigeben (wichtig!)

Ohne Accessibility-Rechte kann macOS nicht auslesen, welche App gerade im Vordergrund ist:

1. **Systemeinstellungen → Datenschutz & Sicherheit → Bedienungshilfen** öffnen.
2. `ActivityWatch` (bzw. `aw-watcher-window`, falls separat aufgeführt) aktivieren.
3. Falls nach einem ActivityWatch-Update keine Window-Events mehr ankommen: Eintrag einmal mit `-` entfernen, neu hinzufügen und ActivityWatch neu starten.

---

## 3. Browser-Plugin (`aw-watcher-web`) installieren

Nur mit dem Browser-Plugin erkennt der Tracker Domains (z. B. `youtube.com`, `amazon.de` für Prime Video, `gemini.google.com`) und den `audible`-Status (Video läuft weiter, während Maus/Tastatur ruhen):

- **Firefox / Chrome / Brave / Edge:** Offizielle Erweiterung **ActivityWatch Web Watcher** (`aw-watcher-web`) aus dem jeweiligen Add-on-Store installieren.
- **Hinweise:**
  - **Private/Inkognito-Fenster:** Browser-Erweiterungen sind in privaten Fenstern standardmäßig deaktiviert – dort geöffnete Seiten erscheinen dann nur als generisches `Browsing / Browser` ohne Domain-/Audible-Daten.
  - **Safari:** Hat kein offizielles `aw-watcher-web`-Plugin. Für YouTube-/Streaming-/Web-Erkennung auf macOS empfiehlt sich Firefox, Chrome, Brave oder Edge.

---

## 4. Client konfigurieren & prüfen

```bash
uv sync
cp config.example.toml config.toml
cp rules.example.json rules.json
```

In `config.toml` den Abschnitt `[identity]` anpassen:

```toml
[identity]
person_id = "person_1"
device_id = "macbook_p1"
os_type = "macos"
```

Verbindung und Buckets testen:

```bash
uv run activity-tracker doctor --show-unmatched
```

Erwartete Ausgabe:
- `Window (currentwindow)`: `aw-watcher-window_<hostname>` mit Events `> 0`
- `AFK (afkstatus)`: `aw-watcher-afk_<hostname>` mit Events `> 0`
- `Web (web.tab.current)`: z. B. `aw-watcher-web-firefox_<hostname>` mit Events `> 0`

---

## 5. Hinweise zu Akkulaufzeit & Betrieb

- Unser `activity-tracker`-CLI läuft nicht dauerhaft, sondern nur kurz bei Bedarf (`sync-local`, < 1s).
- ActivityWatch selbst verbraucht im Hintergrund sehr wenig Strom (typischerweise < 1–2 % pro Tag).
- **Wichtig:** Die ActivityWatch-Web-UI (`http://127.0.0.1:5600`) im Browser **nicht dauerhaft als offenen Tab liegen lassen**, da das Live-Dashboard unnötig CPU/Akku zieht.
- Optional kann in ActivityWatch das Window-Polling (`poll_time`) von `1.0s` auf `2.0–3.0s` erhöht werden, da wir ohnehin in 5-Minuten-Slices aggregieren.
