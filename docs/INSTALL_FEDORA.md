# Installation auf Linux (Fedora KDE / Wayland)

Anleitung für ActivityWatch, Wayland-Window-Tracking, Browser-Plugin und das Tuning/Client-Setup unter **Fedora KDE Plasma (Wayland)**.

---

## 1. Besonderheit unter Wayland

Unter Wayland blockiert der Compositor aus Sicherheitsgründen klassische X11-Fensterabfragen (`aw-watcher-window` liefert dort keine oder nur XWayland-Fenster). Auf **KDE Plasma** wird stattdessen **`awatcher`** zusammen mit einem **KWin-Skript** genutzt.

---

## 2. ActivityWatch >= v0.14.2 installieren

1. Das aktuelle Linux-Release (**mindestens `v0.14.2`**) von <https://activitywatch.net/downloads/> bzw. den GitHub-Releases herunterladen und entpacken (z. B. nach `~/Apps/activitywatch` oder `/opt/activitywatch`).
2. Sicherstellen, dass `aw-server` (Rust-Version) und `awatcher` (mit KWin-Unterstützung) vorhanden sind.
3. ActivityWatch starten und in den Autostart aufnehmen (z. B. über **KDE-Systemeinstellungen → System → Autostart**).

---

## 3. KWin-Skript für Wayland aktivieren & prüfen

1. **KDE-Systemeinstellungen → Fensterverwaltung → KWin-Skripte** öffnen.
2. Prüfen, ob das ActivityWatch-/`awatcher`-Skript aktiviert ist.
3. Nach dem Aktivieren ggf. einmal ab- und wieder anmelden (oder KWin neu laden), damit Fensterwechsel zuverlässig gemeldet werden.

---

## 4. Browser-Plugin (`aw-watcher-web`) installieren

1. In **Firefox** (oder Chrome/Brave/Chromium) die offizielle Extension **ActivityWatch Web Watcher** (`aw-watcher-web`) installieren.
2. Prüfen, ob die Extension auf `http://127.0.0.1:5600` (Standard) sendet.
3. Hinweis für Flatpak-Browser (falls Firefox/Brave als Flatpak läuft): In **Flatseal** prüfen, ob Netzwerkzugriff (`network`) auf `127.0.0.1:5600` erlaubt ist (bei Standard-Fedora-RPMs ist das ohnehin der Fall).

---

## 5. Variante A: Nur Tuning-Daten sammeln (ohne Repo/`uv` auf Fedora)

Für die ersten 1–2 Tage Regel-Fine-Tuning genügt die einzelne Datei `scripts/collect_tuning_report.py` mit dem auf Fedora vorinstallierten `python3`:

```bash
# Nach 1-2 Tagen Alltagsnutzung auf Fedora ausführen:
python3 collect_tuning_report.py --hours 48 --out fedora_tuning.json
```

Details zum Auswerten stehen in [TUNING_AND_RULES.md](TUNING_AND_RULES.md).

---

## 6. Variante B: Vollständigen Client auf Fedora einrichten

`uv` verwaltet **Python 3.12+** automatisch – eine separate Python-Installation ist nicht nötig.

```bash
# uv installieren (falls noch nicht vorhanden)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Terminal neu öffnen, dann Option A (ohne Git) direkt installieren:
uv tool install https://github.com/Toru8u/activity-tracker/archive/refs/heads/main.zip

# Alternative Option B (mit Git, für Entwicklung/Tests):
# sudo dnf install git
# git clone https://github.com/Toru8u/activity-tracker.git
# cd activity-tracker && uv sync
```

In `config.toml` anpassen:

```toml
[identity]
person_id = "person_1"
device_id = "fedora_kde"
os_type = "linux"

[storage]
db_path = "./data/activity.sqlite"
# Basis-Regeln kommen automatisch aus dem Paket.
# Optional: lokale Datei ODER gemounteter File-Share:
rules_override_path = "/mnt/familie/activity-tracker/rules.local.json"
```

Verifikation:

```bash
# Option A (uv tool install):
activity-tracker doctor --show-unmatched
# Option B (Git-Checkout): uv run activity-tracker doctor --show-unmatched
```

`Window (currentwindow)` muss einen Bucket (z. B. `aw-watcher-window_...` oder `aw-awatcher_...`) mit Events `> 0` melden. Erscheinen `0` Window-Events, gibt `doctor` automatisch den Wayland/`awatcher`-Hinweis aus.
