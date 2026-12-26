# API-Vertrag (Schnittstellen-Spezifikation für Phase 3)

Dieser Vertrag legt die feste JSON-Schnittstelle zwischen den lokalen Clients (`activity-tracker`) und dem zentralen Heimnetz-Server (FastAPI + PostgreSQL + Grafana) fest – **bevor** der Server implementiert wird.

---

## 1. Grundprinzipien & Datenschutz

- **Privacy-by-Design auf Schema-Ebene:** Kein Endpunkt akzeptiert URLs, Suchanfragen, Dateipfade oder Fenstertitel. Felder außerhalb des Schemas werden vom Server strikt ignoriert bzw. abgelehnt (`extra="forbid"`).
- **Offline-First:** Clients speichern reduzierte 5-Minuten-Slices zuerst in der lokalen SQLite-DB (`synced_at IS NULL`). Ein Upload erfolgt erst, wenn der Server erreichbar ist; `synced_at` wird lokal erst nach HTTP `200` gesetzt.
- **Idempotenz:** Wiederholtes Senden desselben Zeitfensters erzeugt niemals doppelte Zeiten.

---

## 2. Authentifizierung

Alle Endpunkte außer `/api/v1/health` erwarten ein gerätespezifisches Bearer-Token:

```http
Authorization: Bearer <device_token>
```

Der Server bildet jedes Token auf genau ein `(person_id, device_id)`-Paar ab. Weicht `person_id` oder `device_id` im Request-Body vom Token ab, antwortet der Server mit `403 Forbidden`.

---

## 3. Endpunkte

### 3.1 Health Check — `GET /api/v1/health`

Antwort (`200 OK`):

```json
{
  "status": "ok",
  "rules_version": 3
}
```

### 3.2 Slices hochladen & Fenster ersetzen — `POST /api/v1/slices/batch`

Lädt reduzierte 5-Minuten-Slices eines Geräts hoch. Wird `replace_window` mitgegeben, löscht der Server innerhalb einer Transaktion alle bestehenden Slices dieses `(person_id, device_id)` im angegebenen Halbintervall `[window_start, window_end)` und fügt die gelieferten Slices atomar neu ein (analog zu `sync-local --replace-window`).

Request (`Content-Type: application/json`):

```json
{
  "person_id": "person_1",
  "device_id": "macbook_p1",
  "window_start": "2026-12-24T12:00:00Z",
  "window_end": "2026-12-25T12:05:00Z",
  "replace_window": true,
  "slices": [
    {
      "slice_start": "2026-12-25T09:00:00Z",
      "category": "Entwicklung",
      "app_label": "Dev-Tools",
      "active_sec": 240
    },
    {
      "slice_start": "2026-12-25T09:00:00Z",
      "category": "Browsing",
      "app_label": "Browser",
      "active_sec": 60
    }
  ]
}
```

Validierungsregeln:
- `slice_start` ist ein UTC-Zeitstempel auf einer 5-Minuten-Grenze (`YYYY-MM-DDTHH:MM:SSZ`).
- `active_sec` ist eine Ganzzahl zwischen `1` und `300`.
- Summe von `active_sec` pro `(person_id, device_id, slice_start)` darf `300` nicht überschreiten.
- `window_start` / `window_end` sind Pflichtfelder, wenn `replace_window` auf `true` steht (`window_start < window_end`).

Antwort (`200 OK`):

```json
{
  "accepted": 2,
  "deleted": 1,
  "synced_at": "2026-12-25T12:05:02Z"
}
```

Fehlercodes:
- `401 Unauthorized`: Token fehlt oder ungültig.
- `403 Forbidden`: `person_id`/`device_id` passt nicht zum Token.
- `422 Unprocessable Entity`: Schema-Verstoß (z. B. `active_sec > 300` oder unerlaubtes Zusatzfeld).

### 3.3 Zentrale Familien-Regeln abrufen — `GET /api/v1/rules`

Liefert das zentrale Regel-Overlay (`rules.local.json`-Format) an alle Clients. Clients unterstützen `ETag` / `If-None-Match` und halten die letzte gültige Version lokal als Offline-Cache vor.

Request (optional mit Cache-Header):

```http
GET /api/v1/rules
Authorization: Bearer <device_token>
If-None-Match: "rules-v3-sha256..."
```

Antworten:
- `304 Not Modified` (keine Änderung)
- `200 OK` mit `ETag: "rules-v3-sha256..."` und JSON im exakten `RulesConfig`-Format:

```json
{
  "version": 3,
  "rules": [
    {
      "name": "Beispiel-Spiel",
      "match": { "app_regex": "(?i)^beispielspiel(\\.exe)?$" },
      "category": "Gaming",
      "app_label": "Beispiel-Spiel",
      "ignore_afk": true
    }
  ]
}
```

### 3.4 Zentrale Familien-Regeln hochladen — `PUT /api/v1/rules`

Aktualisiert die zentrale Overlay-Datei (`/data/rules.local.json`) atomar per HTTP – ganz ohne `docker cp` oder SSH.

- **Auth:** Erfordert das separate Admin-Token `ACTIVITY_TRACKER_ADMIN_TOKEN` als `Authorization: Bearer <admin_token>`. Normale Geräte-Tokens werden mit `403 Forbidden` abgewiesen.
- **Body:** Gültiges `RulesConfig`-JSON (wird per Pydantic inkl. Regex-Kompilierung validiert).
- **Antwort (`200 OK`):** `{"version": 3, "rules_count": 16, "etag": "\"rules-v3-...\""}` inkl. `ETag`-Header.
- **Fehlercodes:** `503` (Admin-Token serverseitig nicht gesetzt), `401` (Token fehlt), `403` (kein Admin-Token), `422` (ungültiges JSON oder Regex).

---

## 4. Deployment-Ziel (Phase 3 – Arcane & `compose.yml`)

Der Server wird in Phase 3 als Multi-Arch-Docker-Image (`linux/amd64`, `linux/arm64`) über GitHub Actions in die GitHub Container Registry (GHCR) gebaut und als einzelne `compose.yml` bereitgestellt, die direkt in **Arcane** importiert und gestartet werden kann:
- `activity-tracker-server` (FastAPI Backend, stellt `/api/v1/*` bereit)
- `postgres` (PostgreSQL mit identischem `activity_slices`-Schema)
- `grafana` (optional, liest direkt aus PostgreSQL)
