"""Self-contained German Web Portal, Admin UI, and OS one-liner setup scripts."""

from __future__ import annotations

import html
import json


def _escape_ps_single(value: str) -> str:
    return value.replace("'", "''")


def _escape_sh_double(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )


def render_windows_setup_ps1(*, server_url: str, repo_zip_url: str) -> str:
    """Render a PowerShell one-liner setup script parameterized with the live server URL."""
    clean_server = server_url.strip().rstrip("/")
    clean_repo = repo_zip_url.strip()
    ps_server = _escape_ps_single(clean_server)
    ps_repo = _escape_ps_single(clean_repo)
    return f"""$ErrorActionPreference = "Continue"
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {{
    $PSNativeCommandUseErrorActionPreference = $false
}}

try {{
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
}} catch {{
}}

function Invoke-Checked {{
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [Parameter(Mandatory = $false)][string[]]$Args = @()
    )
    $global:LASTEXITCODE = 0
    & $Exe @Args 2>&1 | ForEach-Object {{
        if ($_ -is [System.Management.Automation.ErrorRecord]) {{
            Write-Host $_.ToString()
        }} else {{
            Write-Host $_
        }}
    }}
    if ($LASTEXITCODE -ne 0) {{
        throw "$Exe schlug fehl (Exit-Code $LASTEXITCODE)."
    }}
}}

$ServerUrl = '{ps_server}'
$RepoZipUrl = '{ps_repo}'

Write-Host ""
Write-Host "=== Activity Tracker Setup (Windows) ===" -ForegroundColor Cyan
Write-Host "Server: $ServerUrl"
Write-Host ""

# 1. uv pruefen oder installieren (bringt Python 3.12+ automatisch mit)
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {{
    Write-Host "[1/5] Installiere uv (Python-Manager)..." -ForegroundColor Yellow
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\\.local\\bin;$env:USERPROFILE\\.cargo\\bin;$env:Path"
}} else {{
    Write-Host "[1/5] uv ist bereits installiert." -ForegroundColor Green
}}

# 2. activity-tracker von GitHub installieren / aktualisieren (kein Git noetig)
Write-Host "[2/5] Installiere/aktualisiere activity-tracker..." -ForegroundColor Yellow
Invoke-Checked "uv" @("tool", "install", "--force", "--reinstall", $RepoZipUrl)
try {{
    & uv tool update-shell 2>$null | Out-Null
    $UvBin = (& uv tool dir --bin 2>$null | Select-Object -First 1)
    if (-not [string]::IsNullOrWhiteSpace($UvBin)) {{
        $env:Path = "$($UvBin.Trim());$env:Path"
    }}
}} catch {{
}}
$env:Path = "$env:USERPROFILE\\.local\\bin;$env:Path"

# 3. config.toml anlegen
$ConfigDir = Join-Path $env:USERPROFILE "activity-tracker"
$ConfigPath = Join-Path $ConfigDir "config.toml"
New-Item -ItemType Directory -Force -Path $ConfigDir | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $ConfigDir "data") | Out-Null

$WriteConfig = $true
if (Test-Path $ConfigPath) {{
    $Answer = Read-Host "config.toml existiert bereits ($ConfigPath). Ueberschreiben? [j/N]"
    if ($Answer -notmatch '^(j|J|ja|JA|y|Y)$') {{
        $WriteConfig = $false
        Write-Host "[3/5] Behalte bestehende config.toml." -ForegroundColor Green
    }}
}}

if ($WriteConfig) {{
    Write-Host "[3/5] Konfiguration eingeben:" -ForegroundColor Yellow
    $PersonId = (Read-Host "  person_id (z. B. anna)").Trim()
    if ([string]::IsNullOrWhiteSpace($PersonId)) {{
        throw "person_id darf nicht leer sein."
    }}
    $DefaultDev = ($env:COMPUTERNAME -replace '[^A-Za-z0-9_-]', '_').ToLower()
    $DeviceInput = (Read-Host "  device_id [Standard: $DefaultDev]").Trim()
    $DeviceId = if ([string]::IsNullOrWhiteSpace($DeviceInput)) {{ $DefaultDev }} else {{ $DeviceInput }}
    $Token = (Read-Host "  Geraete-Token (vom Admin)").Trim()
    if ([string]::IsNullOrWhiteSpace($Token)) {{
        throw "Geraete-Token darf nicht leer sein."
    }}
    $PortInput = (Read-Host "  ActivityWatch-Port [Standard: 5600, 2. Konto Shared-PC: 5601]").Trim()
    $AwPort = if ([string]::IsNullOrWhiteSpace($PortInput)) {{ "5600" }} else {{ $PortInput }}

    $Toml = @"
[identity]
person_id = "$PersonId"
device_id = "$DeviceId"
os_type = "windows"

[activitywatch]
base_url = "http://127.0.0.1:$AwPort"

[storage]
db_path = "./data/activity.sqlite"

[processing]
lookback_hours = 240
slice_minutes = 5

[server]
base_url = "$ServerUrl"
api_token = "$Token"
timeout_sec = 15
rules_cache_path = "./data/server_rules.json"
"@
    $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($ConfigPath, $Toml + "`n", $Utf8NoBom)
    Write-Host "  config.toml gespeichert unter $ConfigPath" -ForegroundColor Green
}}

# 4. Auto-Sync (5 Min nach Login + alle 60 Min) & 2 Desktop-Verknuepfungen
Write-Host "[4/5] Richte Auto-Sync (60 Min, ab 5 Min nach Login) und Desktop-Links ein..." -ForegroundColor Yellow
Invoke-Checked "activity-tracker" @("setup-schedule", "--config", $ConfigPath, "--interval-minutes", "60", "--login-delay-minutes", "5")
Invoke-Checked "activity-tracker" @("setup-shortcuts", "--config", $ConfigPath)

# 5. Diagnose & erster Sync (nicht abbrechen, falls ActivityWatch noch nicht gestartet ist)
Write-Host "[5/5] Pruefe Verbindung und fuehre ersten Sync aus..." -ForegroundColor Yellow
try {{
    Invoke-Checked "activity-tracker" @("doctor", "--config", $ConfigPath)
}} catch {{
    Write-Warning "Doctor noch nicht erfolgreich (laeuft ActivityWatch schon?): $_"
}}
try {{
    Invoke-Checked "activity-tracker" @("sync", "--config", $ConfigPath)
}} catch {{
    Write-Warning "Erster Sync noch nicht erfolgreich (laeuft ActivityWatch schon?): $_"
}}

Write-Host ""
Write-Host "Fertig! Auf dem Desktop findest du jetzt:" -ForegroundColor Green
Write-Host "  - Activity Tracker - Jetzt syncen"
Write-Host "  - Activity Tracker - Regel-Luecken"
Write-Host ""
"""


def render_unix_setup_sh(*, server_url: str, repo_zip_url: str) -> str:
    """Render a macOS/Linux bash one-liner setup script parameterized with the live server URL."""
    clean_server = server_url.strip().rstrip("/")
    clean_repo = repo_zip_url.strip()
    sh_server = _escape_sh_double(clean_server)
    sh_repo = _escape_sh_double(clean_repo)
    return f"""#!/usr/bin/env bash
set -euo pipefail

SERVER_URL="{sh_server}"
REPO_ZIP_URL="{sh_repo}"

UNAME_S="$(uname -s)"
case "$UNAME_S" in
  Darwin) OS_TYPE="macos" ;;
  Linux)  OS_TYPE="linux" ;;
  *)
    echo "Nicht unterstuetztes System: $UNAME_S" >&2
    exit 1
    ;;
esac

echo ""
echo "=== Activity Tracker Setup ($OS_TYPE) ==="
echo "Server: $SERVER_URL"
echo ""

# 1. uv pruefen oder installieren
if ! command -v uv >/dev/null 2>&1; then
  echo "[1/5] Installiere uv (Python-Manager)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
else
  echo "[1/5] uv ist bereits installiert."
fi

# 2. activity-tracker von GitHub installieren / aktualisieren (kein Git noetig)
echo "[2/5] Installiere/aktualisiere activity-tracker..."
uv tool install --force --reinstall "$REPO_ZIP_URL"
uv tool update-shell >/dev/null 2>&1 || true
export PATH="$HOME/.local/bin:$PATH"

# Hilfsfunktion fuer Eingaben trotz `curl ... | bash`
ask() {{
  local prompt="$1"
  local reply=""
  if [ -r /dev/tty ]; then
    printf "%s" "$prompt" >/dev/tty
    IFS= read -r reply </dev/tty
  else
    printf "%s" "$prompt"
    IFS= read -r reply
  fi
  printf "%s" "$reply"
}}

CONFIG_DIR="$HOME/activity-tracker"
CONFIG_PATH="$CONFIG_DIR/config.toml"
mkdir -p "$CONFIG_DIR/data"

WRITE_CONFIG=1
if [ -f "$CONFIG_PATH" ]; then
  ANS="$(ask "config.toml existiert bereits ($CONFIG_PATH). Ueberschreiben? [j/N]: ")"
  case "$ANS" in
    j|J|ja|JA|y|Y) WRITE_CONFIG=1 ;;
    *)
      WRITE_CONFIG=0
      echo "[3/5] Behalte bestehende config.toml."
      ;;
  esac
fi

if [ "$WRITE_CONFIG" -eq 1 ]; then
  echo "[3/5] Konfiguration eingeben:"
  PERSON_ID="$(ask "  person_id (z. B. anna): ")"
  if [ -z "$PERSON_ID" ]; then
    echo "person_id darf nicht leer sein." >&2
    exit 1
  fi
  DEFAULT_DEV="$(hostname -s 2>/dev/null || hostname | tr '[:upper:]' '[:lower:]')"
  DEFAULT_DEV="$(printf "%s" "$DEFAULT_DEV" | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9_-' '_' | sed 's/^_//;s/_$//')"
  DEV_IN="$(ask "  device_id [Standard: $DEFAULT_DEV]: ")"
  DEVICE_ID="${{DEV_IN:-$DEFAULT_DEV}}"
  API_TOKEN="$(ask "  Geraete-Token (vom Admin): ")"
  if [ -z "$API_TOKEN" ]; then
    echo "Geraete-Token darf nicht leer sein." >&2
    exit 1
  fi
  PORT_IN="$(ask "  ActivityWatch-Port [Standard: 5600]: ")"
  AW_PORT="${{PORT_IN:-5600}}"

  cat > "$CONFIG_PATH" <<EOF
[identity]
person_id = "$PERSON_ID"
device_id = "$DEVICE_ID"
os_type = "$OS_TYPE"

[activitywatch]
base_url = "http://127.0.0.1:$AW_PORT"

[storage]
db_path = "./data/activity.sqlite"

[processing]
lookback_hours = 240
slice_minutes = 5

[server]
base_url = "$SERVER_URL"
api_token = "$API_TOKEN"
timeout_sec = 15
rules_cache_path = "./data/server_rules.json"
EOF
  chmod 600 "$CONFIG_PATH"
  echo "  config.toml gespeichert unter $CONFIG_PATH"
fi

echo "[4/5] Richte Auto-Sync (beim Login + alle 60 Min) und Desktop-Links ein..."
activity-tracker setup-schedule --config "$CONFIG_PATH" --interval-minutes 60 --login-delay-minutes 5
activity-tracker setup-shortcuts --config "$CONFIG_PATH"

echo "[5/5] Pruefe Verbindung und fuehre ersten Sync aus..."
if ! activity-tracker doctor --config "$CONFIG_PATH"; then
  echo "Hinweis: Doctor meldet einen Fehler (laeuft ActivityWatch schon?)." >&2
fi
if ! activity-tracker sync --config "$CONFIG_PATH"; then
  echo "Hinweis: Erster Sync fehlgeschlagen – spaeter erneut testen." >&2
fi

echo ""
echo "Fertig! Auf dem Desktop findest du jetzt:"
echo "  - Activity Tracker - Jetzt syncen"
echo "  - Activity Tracker - Regel-Luecken"
echo ""
"""


_SHARED_CSS = """
    :root {
      --bg-light: #f6f7f9;
      --surface-light: #ffffff;
      --surface-alt-light: #eef1f5;
      --text-light: #161b22;
      --muted-light: #52606d;
      --border-light: #d0d7de;
      --accent-light: #0969da;
      --accent-text-light: #ffffff;
      --ok-bg-light: #dafbe1;
      --ok-border-light: #1a7f37;
      --ok-text-light: #116329;
      --warn-bg-light: #fff8c5;
      --warn-border-light: #d4a72c;
      --warn-text-light: #6e4e00;
      --err-bg-light: #ffebe9;
      --err-border-light: #cf222e;
      --err-text-light: #82071e;

      --bg-dark: #0d1117;
      --surface-dark: #161b22;
      --surface-alt-dark: #21262d;
      --text-dark: #e6edf3;
      --muted-dark: #9da7b3;
      --border-dark: #30363d;
      --accent-dark: #58a6ff;
      --accent-text-dark: #0d1117;
      --ok-bg-dark: #12261e;
      --ok-border-dark: #3fb950;
      --ok-text-dark: #7ee787;
      --warn-bg-dark: #2c230f;
      --warn-border-dark: #9e6a03;
      --warn-text-dark: #f2cc60;
      --err-bg-dark: #301719;
      --err-border-dark: #f85149;
      --err-text-dark: #ffa198;

      --bg: var(--bg-light);
      --surface: var(--surface-light);
      --surface-alt: var(--surface-alt-light);
      --text: var(--text-light);
      --muted: var(--muted-light);
      --border: var(--border-light);
      --accent: var(--accent-light);
      --accent-text: var(--accent-text-light);
      --ok-bg: var(--ok-bg-light);
      --ok-border: var(--ok-border-light);
      --ok-text: var(--ok-text-light);
      --warn-bg: var(--warn-bg-light);
      --warn-border: var(--warn-border-light);
      --warn-text: var(--warn-text-light);
      --err-bg: var(--err-bg-light);
      --err-border: var(--err-border-light);
      --err-text: var(--err-text-light);

      color-scheme: light dark;
      accent-color: var(--accent);
    }

    @media (prefers-color-scheme: dark) {
      :root {
        --bg: var(--bg-dark);
        --surface: var(--surface-dark);
        --surface-alt: var(--surface-alt-dark);
        --text: var(--text-dark);
        --muted: var(--muted-dark);
        --border: var(--border-dark);
        --accent: var(--accent-dark);
        --accent-text: var(--accent-text-dark);
        --ok-bg: var(--ok-bg-dark);
        --ok-border: var(--ok-border-dark);
        --ok-text: var(--ok-text-dark);
        --warn-bg: var(--warn-bg-dark);
        --warn-border: var(--warn-border-dark);
        --warn-text: var(--warn-text-dark);
        --err-bg: var(--err-bg-dark);
        --err-border: var(--err-border-dark);
        --err-text: var(--err-text-dark);
      }
    }

    @supports (color: light-dark(white, black)) {
      :root {
        --bg: light-dark(var(--bg-light), var(--bg-dark));
        --surface: light-dark(var(--surface-light), var(--surface-dark));
        --surface-alt: light-dark(var(--surface-alt-light), var(--surface-alt-dark));
        --text: light-dark(var(--text-light), var(--text-dark));
        --muted: light-dark(var(--muted-light), var(--muted-dark));
        --border: light-dark(var(--border-light), var(--border-dark));
        --accent: light-dark(var(--accent-light), var(--accent-dark));
        --accent-text: light-dark(var(--accent-text-light), var(--accent-text-dark));
        --ok-bg: light-dark(var(--ok-bg-light), var(--ok-bg-dark));
        --ok-border: light-dark(var(--ok-border-light), var(--ok-border-dark));
        --ok-text: light-dark(var(--ok-text-light), var(--ok-text-dark));
        --warn-bg: light-dark(var(--warn-bg-light), var(--warn-bg-dark));
        --warn-border: light-dark(var(--warn-border-light), var(--warn-border-dark));
        --warn-text: light-dark(var(--warn-text-light), var(--warn-text-dark));
        --err-bg: light-dark(var(--err-bg-light), var(--err-bg-dark));
        --err-border: light-dark(var(--err-border-light), var(--err-border-dark));
        --err-text: light-dark(var(--err-text-light), var(--err-text-dark));
      }
    }

    * { box-sizing: border-box; }

    body {
      margin: 0;
      padding: 1.5rem;
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }

    main {
      max-inline-size: 1120px;
      margin-inline: auto;
      display: grid;
      gap: 1.25rem;
    }

    header.topbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem 1rem;
    }

    header.topbar h1 {
      margin: 0;
      font-size: 1.45rem;
    }

    .subtitle {
      margin: 0.2rem 0 0 0;
      color: var(--muted);
      font-size: 0.92rem;
    }

    nav.actions {
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      align-items: center;
    }

    a.btn, button {
      font: inherit;
      font-size: 0.9rem;
      padding: 0.48rem 0.9rem;
      min-block-size: 38px;
      border-radius: 7px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      text-decoration: none;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 0.35rem;
    }

    @media (pointer: coarse) {
      a.btn, button {
        min-block-size: 44px;
      }
    }

    a.btn.primary, button.primary {
      background: var(--accent);
      color: var(--accent-text);
      border-color: var(--accent);
      font-weight: 600;
    }

    button.danger {
      border-color: var(--err-border);
      color: var(--err-text);
      background: var(--err-bg);
    }

    button:focus-visible,
    a:focus-visible,
    input:focus-visible,
    select:focus-visible,
    summary:focus-visible {
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }

    section.card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 1.1rem 1.2rem;
      display: grid;
      gap: 0.85rem;
    }

    section.card h2 {
      margin: 0;
      font-size: 1.12rem;
    }

    section.card h3 {
      margin: 0.35rem 0 0 0;
      font-size: 0.98rem;
    }

    .badge {
      display: inline-flex;
      align-items: center;
      padding: 0.14rem 0.5rem;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 600;
      border: 1px solid var(--border);
      background: var(--surface-alt);
      color: var(--text);
      white-space: nowrap;
    }

    .badge.ok { background: var(--ok-bg); border-color: var(--ok-border); color: var(--ok-text); }
    .badge.warn { background: var(--warn-bg); border-color: var(--warn-border); color: var(--warn-text); }
    .badge.err { background: var(--err-bg); border-color: var(--err-border); color: var(--err-text); }

    .banner {
      border-radius: 8px;
      padding: 0.7rem 0.95rem;
      font-size: 0.9rem;
      border: 1px solid var(--border);
      background: var(--surface-alt);
    }

    .banner.ok { background: var(--ok-bg); border-color: var(--ok-border); color: var(--ok-text); }
    .banner.warn { background: var(--warn-bg); border-color: var(--warn-border); color: var(--warn-text); }
    .banner.err { background: var(--err-bg); border-color: var(--err-border); color: var(--err-text); }

    .field {
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: 0.25rem;
    }

    .field label {
      font-size: 0.88rem;
      font-weight: 600;
    }

    input[type="text"],
    input[type="password"],
    input[type="file"] {
      font: inherit;
      font-size: max(1rem, 0.95em);
      padding: 0.5rem 0.65rem;
      min-block-size: 42px;
      inline-size: 100%;
      max-inline-size: 520px;
      border-radius: 7px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
    }

    .secret-row {
      display: flex;
      flex-wrap: nowrap;
      gap: 0.45rem;
      inline-size: 100%;
      max-inline-size: 520px;
      align-items: center;
    }

    .secret-row input { flex: 1 1 auto; }

    .check-inline {
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      font-size: 0.88rem;
      cursor: pointer;
    }

    .check-inline input[type="checkbox"] {
      inline-size: 1.05rem;
      block-size: 1.05rem;
    }

    .code-box {
      position: relative;
      display: flex;
      align-items: center;
      gap: 0.5rem;
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.65rem 0.75rem;
    }

    .code-box pre {
      margin: 0;
      flex: 1 1 auto;
      overflow-x: auto;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.88rem;
    }

    .copy {
      position: relative;
      flex: none;
      display: inline-flex;
      align-items: center;
    }

    .copy-button {
      min-inline-size: 24px;
      min-block-size: 24px;
      padding: 0.35rem 0.65rem;
      font-size: 0.82rem;
    }

    .copy-button[data-copied] {
      border-color: var(--ok-border);
      color: var(--ok-text);
      background: var(--ok-bg);
    }

    .copy-button[data-failed] {
      border-color: var(--err-border);
      color: var(--err-text);
      background: var(--err-bg);
    }

    .tip {
      position: absolute;
      inset-block-end: calc(100% + 4px);
      inset-inline-end: 0;
      padding: 0.18rem 0.5rem;
      border-radius: 6px;
      background: var(--text);
      color: var(--surface);
      font-size: 0.76rem;
      white-space: nowrap;
      pointer-events: none;
      opacity: 0;
      transition: opacity 0.15s ease;
    }

    .copy-button[data-copied] + .tip,
    .copy-button[data-failed] + .tip {
      opacity: 1;
    }

    @media (prefers-reduced-motion: reduce) {
      .tip { transition: opacity 0.05s linear; }
    }

    .os-picker {
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      border: 0;
      margin: 0;
      padding: 0;
    }

    .os-picker legend {
      font-size: 0.85rem;
      font-weight: 600;
      color: var(--muted);
      margin-block-end: 0.35rem;
    }

    .os-option {
      display: inline-flex;
      align-items: center;
      gap: 0.4rem;
      padding: 0.4rem 0.8rem;
      border: 1px solid var(--border);
      border-radius: 999px;
      background: var(--surface-alt);
      cursor: pointer;
      font-size: 0.9rem;
    }

    .os-option:has(input:checked) {
      border-color: var(--accent);
      background: var(--accent);
      color: var(--accent-text);
      font-weight: 600;
    }

    .os-option input { margin: 0; }

    ol.steps {
      margin: 0;
      padding-inline-start: 1.35rem;
      display: grid;
      gap: 0.65rem;
    }

    details.guide-box {
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.65rem 0.85rem;
      background: var(--surface-alt);
      margin-block-start: 0.85rem;
    }

    details.guide-box summary {
      cursor: pointer;
      font-weight: 600;
      font-size: 0.92rem;
    }

    details.guide-box .details-body {
      margin-block-start: 0.7rem;
      display: grid;
      gap: 0.6rem;
      font-size: 0.9rem;
    }

    details.guide-box .code-box {
      background: var(--surface);
    }

    .os-panel {
      display: grid;
      gap: 0.6rem;
    }

    .table-wrapper {
      overflow: auto;
      max-inline-size: 100%;
      container-type: inline-size;
    }

    table {
      inline-size: 100%;
      border-collapse: separate;
      border-spacing: 0;
      font-size: 0.9rem;
    }

    thead {
      background: var(--surface-alt);
    }

    th, td {
      padding: 0.55rem 0.6rem;
      border-block-end: 1px solid var(--border);
      text-align: start;
      vertical-align: top;
    }

    .row-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 0.35rem;
    }

    .row-actions button {
      min-block-size: 32px;
      padding: 0.25rem 0.55rem;
      font-size: 0.8rem;
    }

    .muted { color: var(--muted); font-size: 0.86rem; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.82rem; }

    dialog:modal {
      overscroll-behavior: contain;
      max-inline-size: min(500px, 92vw);
      width: 100%;
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 1.25rem;
      background: var(--surface);
      color: var(--text);
    }

    dialog::backdrop {
      overflow: hidden;
      overscroll-behavior: contain;
      background: rgba(0, 0, 0, 0.55);
    }

    dialog h1 {
      margin: 0 0 0.5rem 0;
      font-size: 1.15rem;
    }

    dialog p {
      margin: 0 0 1rem 0;
      font-size: 0.92rem;
    }

    .dialog-actions {
      display: flex;
      justify-content: flex-end;
      gap: 0.5rem;
      flex-wrap: wrap;
    }

    .grid-metrics {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 0.7rem;
    }

    .metric {
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.7rem 0.85rem;
    }

    .metric .label {
      font-size: 0.8rem;
      color: var(--muted);
    }

    .metric .value {
      font-size: 1.25rem;
      font-weight: 700;
      margin-block-start: 0.15rem;
    }

    .diff-panel {
      border: 1px solid var(--accent);
      border-radius: 10px;
      padding: 0.95rem 1rem;
      background: var(--surface-alt);
      display: grid;
      gap: 0.75rem;
    }

    @container (width < 700px) {
      table, thead, tbody, tr, th, td { display: block; }
      thead { display: none; }
      tbody tr {
        margin-block-end: 0.85rem;
        border: 1px solid var(--border);
        border-radius: 8px;
        overflow: hidden;
      }
      tbody tr td, tbody tr th { border-block-end: 1px solid var(--border); }
      tbody tr td:last-child { border-block-end: none; }
      td[data-label]::before {
        content: attr(data-label) ": ";
        font-weight: 600;
        color: var(--muted);
        display: block;
        margin-block-end: 0.15rem;
      }
    }
"""

_COPY_JS = """
      const copyTimers = new WeakMap();
      let lastCopyMsg = "";

      function legacyCopy(text) {
        const previousFocus = document.activeElement;
        const field = document.createElement("textarea");
        field.value = text;
        field.setAttribute("readonly", "");
        field.style.cssText = "position:fixed;inset-block-start:0;opacity:0";
        document.body.appendChild(field);
        field.select();
        try {
          return document.execCommand("copy");
        } catch (_err) {
          return false;
        } finally {
          field.remove();
          if (previousFocus && typeof previousFocus.focus === "function") {
            previousFocus.focus({ preventScroll: true });
          }
        }
      }

      function reportCopy(button, ok) {
        const tip = button.nextElementSibling;
        clearTimeout(copyTimers.get(button));
        button.removeAttribute("data-copied");
        button.removeAttribute("data-failed");
        let message = ok ? "Kopiert" : "Fehler";
        if (message === lastCopyMsg) message += "\\u00A0";
        lastCopyMsg = message;
        if (tip) tip.textContent = "";
        void button.offsetWidth;
        button.setAttribute(ok ? "data-copied" : "data-failed", "");
        requestAnimationFrame(() => {
          if (tip) tip.textContent = message;
        });
        copyTimers.set(button, setTimeout(() => {
          button.removeAttribute("data-copied");
          button.removeAttribute("data-failed");
          if (tip) tip.textContent = "";
        }, 2000));
      }

      async function doCopy(button, target) {
        const text = target.matches("input, textarea")
          ? target.value
          : (target.innerText || target.textContent || "").trim();
        if (!text) return;
        try {
          if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
            throw new Error("Clipboard unavailable");
          }
          await navigator.clipboard.writeText(text);
          reportCopy(button, true);
        } catch (_err) {
          reportCopy(button, legacyCopy(text));
        }
      }

      if ("CommandEvent" in window) {
        document.addEventListener("command", (event) => {
          if (event.command === "--copy" && event.source && event.target) {
            doCopy(event.source, event.target);
          }
        }, true);
      } else {
        document.addEventListener("click", (event) => {
          if (event.defaultPrevented) return;
          const button = event.target.closest('button[command="--copy"]');
          if (!button) return;
          const target = document.getElementById(button.getAttribute("commandfor"));
          if (target) doCopy(button, target);
        });
      }
"""


def render_portal_html(
    *,
    server_url: str,
    grafana_url: str,
    rules_version: int,
    rules_count: int,
) -> str:
    """Render the public LAN landing portal with OS setup guide and proposal upload fallback."""
    clean_server = server_url.strip().rstrip("/")
    clean_grafana = grafana_url.strip().rstrip("/")
    win_cmd = f"irm {clean_server}/setup/windows.ps1 | iex"
    unix_cmd = f"curl -fsSL {clean_server}/setup/unix.sh | bash"

    esc_server = html.escape(clean_server, quote=True)
    esc_grafana = html.escape(clean_grafana, quote=True)
    esc_win_cmd = html.escape(win_cmd)
    esc_unix_cmd = html.escape(unix_cmd)

    return f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <meta name="theme-color" content="#f6f7f9" media="(prefers-color-scheme: light)">
  <meta name="theme-color" content="#0d1117" media="(prefers-color-scheme: dark)">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <meta name="apple-mobile-web-app-title" content="Activity Tracker">
  <link rel="icon" href="/icon.svg" type="image/svg+xml">
  <link rel="icon" href="/icon-192.png" type="image/png" sizes="192x192">
  <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">
  <link rel="manifest" href="/manifest.webmanifest">
  <title>Activity Tracker – Heimnetz-Portal</title>
  <style>{_SHARED_CSS}</style>
</head>
<body>
  <main>
    <header class="topbar">
      <div>
        <h1>Activity Tracker – Heimnetz-Portal</h1>
        <p class="subtitle">
          <span class="badge ok">Online · Regeln v{rules_version} ({rules_count} Regeln)</span>
          &nbsp;·&nbsp; Server: <span class="mono">{esc_server}</span>
        </p>
      </div>
      <nav class="actions" aria-label="Hauptnavigation">
        <a class="btn primary" href="{esc_grafana}" target="_blank" rel="noopener noreferrer">Grafana Dashboard</a>
        <a class="btn" href="/admin">Admin-Bereich</a>
      </nav>
    </header>

    <section class="card" aria-labelledby="setup-heading">
      <h2 id="setup-heading">1. Einrichtung auf einem neuen Rechner (ohne Git)</h2>

      <div class="banner warn">
        <strong>Wichtig vorab — die Einrichtung besteht aus 2 Teilen:</strong>
        <ul style="margin:0.35rem 0 0 0; padding-inline-start:1.25rem; display:grid; gap:0.25rem;">
          <li><strong>Manuell (einmalig vor dem Skript):</strong> <strong>ActivityWatch</strong> und die Browser-Extension <code>aw-watcher-web</code> werden <strong>nicht</strong> vom Einzeiler installiert — bitte zuerst herunterladen, starten (Test: <code>http://127.0.0.1:5600</code> erreichbar) und Autostart aktivieren.</li>
          <li><strong>Admin-Token:</strong> Neues Geräte-Token vorab in Arcane in der <code>.env</code> bei <code>ACTIVITY_TRACKER_TOKENS_JSON</code> eintragen und <strong><code>Redeploy</code></strong> ausführen (ein bloßes <code>Restart</code> lädt die <code>.env</code> nicht neu).</li>
          <li><strong>Automatisch (Einzeiler):</strong> Installiert <code>uv</code> (inkl. Python) und <code>activity-tracker</code> direkt von GitHub, legt <code>config.toml</code> an, richtet den stündlichen Auto-Sync (ab 5 Min. nach Login) sowie zwei Desktop-Verknüpfungen ein.</li>
        </ul>
      </div>

      <fieldset class="os-picker">
        <legend>Betriebssystem wählen</legend>
        <label class="os-option"><input type="radio" name="os-choice" value="windows" checked> Windows 10/11</label>
        <label class="os-option"><input type="radio" name="os-choice" value="macos"> macOS</label>
        <label class="os-option"><input type="radio" name="os-choice" value="linux"> Linux (Fedora / Pop!_OS)</label>
      </fieldset>

      <div id="panel-windows" class="os-panel">
        <ol class="steps">
          <li>
            <strong>ActivityWatch manuell installieren &amp; starten:</strong> Windows-Installer (<code>.exe</code>) von
            <a href="https://activitywatch.net/downloads/" target="_blank" rel="noopener noreferrer">activitywatch.net/downloads</a>
            herunterladen, installieren und starten. Prüfen, ob es im <em>Task-Manager → Autostart</em> aktiv ist und
            <code>http://127.0.0.1:5600</code> im Browser aufgeht.
          </li>
          <li>
            <strong>Browser-Extension installieren:</strong> In Firefox / Chrome / Edge / Brave das Add-on
            <strong>ActivityWatch Web Watcher</strong> (<code>aw-watcher-web</code>) installieren.
          </li>
          <li>
            <strong>Einzeiler in der normalen Windows PowerShell starten</strong> (lieber nicht in der alten PowerShell ISE; du wirst nach
            <code>person_id</code>, <code>device_id</code>, Geräte-Token und Port gefragt):
            <div class="code-box" style="margin-block-start:0.4rem;">
              <pre><code id="cmd-windows">{esc_win_cmd}</code></pre>
              <span class="copy">
                <button type="button" class="copy-button" command="--copy" commandfor="cmd-windows" aria-label="PowerShell-Befehl kopieren">Kopieren</button>
                <span class="tip" role="status"></span>
              </span>
            </div>
          </li>
        </ol>

        <details class="guide-box">
          <summary>Shared-PC: Zweites Windows-Benutzerkonto (Port 5601)</summary>
          <div class="details-body">
            <p style="margin:0;">
              Beim schnellen Benutzerwechsel bleibt Konto 1 oft aktiv. Deshalb bekommt Konto 2 einen eigenen Port (<code>5601</code>):
              ActivityWatch in Konto 2 beenden (Tray → <em>Quit</em>), diese zwei Dateien anlegen, in der Browser-Extension
              <code>http://127.0.0.1:5601</code> setzen und beim Setup-Skript Port <code>5601</code> eingeben.
            </p>
            <div>
              <strong><code>%LOCALAPPDATA%\\activitywatch\\aw-server\\aw-server.toml</code></strong>
              <div class="code-box" style="margin-block-start:0.3rem;">
                <pre><code id="cmd-win-aw-server">[server]
host = "127.0.0.1"
port = 5601</code></pre>
                <span class="copy">
                  <button type="button" class="copy-button" command="--copy" commandfor="cmd-win-aw-server" aria-label="aw-server.toml kopieren">Kopieren</button>
                  <span class="tip" role="status"></span>
                </span>
              </div>
            </div>
            <div>
              <strong><code>%LOCALAPPDATA%\\activitywatch\\aw-client\\aw-client.toml</code></strong>
              <div class="code-box" style="margin-block-start:0.3rem;">
                <pre><code id="cmd-win-aw-client">[server]
hostname = "127.0.0.1"
port = 5601</code></pre>
                <span class="copy">
                  <button type="button" class="copy-button" command="--copy" commandfor="cmd-win-aw-client" aria-label="aw-client.toml kopieren">Kopieren</button>
                  <span class="tip" role="status"></span>
                </span>
              </div>
            </div>
          </div>
        </details>

        <details class="guide-box">
          <summary>Nützliche Terminal-Befehle (Windows PowerShell)</summary>
          <div class="details-body">
            <div class="code-box">
              <pre><code id="cmd-win-cli">activity-tracker doctor -c "$env:USERPROFILE\\activity-tracker\\config.toml"
activity-tracker sync -c "$env:USERPROFILE\\activity-tracker\\config.toml"
activity-tracker review-gaps -c "$env:USERPROFILE\\activity-tracker\\config.toml"</code></pre>
              <span class="copy">
                <button type="button" class="copy-button" command="--copy" commandfor="cmd-win-cli" aria-label="Windows CLI-Befehle kopieren">Kopieren</button>
                <span class="tip" role="status"></span>
              </span>
            </div>
          </div>
        </details>
      </div>

      <div id="panel-macos" class="os-panel" hidden>
        <ol class="steps">
          <li>
            <strong>ActivityWatch manuell installieren &amp; starten:</strong> Die macOS-<code>.dmg</code> von
            <a href="https://activitywatch.net/downloads/" target="_blank" rel="noopener noreferrer">activitywatch.net/downloads</a>
            herunterladen, <code>ActivityWatch.app</code> nach <code>/Applications</code> ziehen und starten (erscheint in der Menüleiste).
          </li>
          <li>
            <strong>Autostart aktivieren:</strong> Unter <em>Systemeinstellungen → Allgemein → Anmeldeobjekte &amp; Erweiterungen</em>
            bei „Bei der Anmeldung öffnen“ auf <code>+</code> klicken und <strong>ActivityWatch</strong> hinzufügen.
          </li>
          <li>
            <strong>Bedienungshilfen freigeben (wichtig!):</strong> Unter
            <em>Systemeinstellungen → Datenschutz &amp; Sicherheit → Bedienungshilfen</em> den Zugriff für
            <code>ActivityWatch</code> bzw. <code>aw-watcher-window</code> aktivieren (sonst werden keine App-Namen erfasst).
          </li>
          <li>
            <strong>Browser-Extension installieren:</strong> In Firefox / Chrome / Brave / Edge <code>aw-watcher-web</code> installieren.
            <em>Hinweis:</em> Safari hat kein offizielles Plugin. Die Seite <code>http://127.0.0.1:5600</code> nicht dauerhaft als offenen Tab lassen (spart Akku).
          </li>
          <li>
            <strong>Einzeiler im Terminal starten:</strong>
            <div class="code-box" style="margin-block-start:0.4rem;">
              <pre><code id="cmd-macos">{esc_unix_cmd}</code></pre>
              <span class="copy">
                <button type="button" class="copy-button" command="--copy" commandfor="cmd-macos" aria-label="macOS-Befehl kopieren">Kopieren</button>
                <span class="tip" role="status"></span>
              </span>
            </div>
          </li>
        </ol>

        <details class="guide-box">
          <summary>Nützliche Terminal-Befehle (macOS)</summary>
          <div class="details-body">
            <div class="code-box">
              <pre><code id="cmd-mac-cli">activity-tracker doctor -c ~/activity-tracker/config.toml
activity-tracker sync -c ~/activity-tracker/config.toml
activity-tracker review-gaps -c ~/activity-tracker/config.toml</code></pre>
              <span class="copy">
                <button type="button" class="copy-button" command="--copy" commandfor="cmd-mac-cli" aria-label="macOS CLI-Befehle kopieren">Kopieren</button>
                <span class="tip" role="status"></span>
              </span>
            </div>
          </div>
        </details>
      </div>

      <div id="panel-linux" class="os-panel" hidden>
        <ol class="steps">
          <li>
            <strong>ActivityWatch manuell entpacken &amp; starten:</strong> Linux-ZIP von
            <a href="https://activitywatch.net/downloads/" target="_blank" rel="noopener noreferrer">activitywatch.net/downloads</a>
            herunterladen (für Fedora KDE/Wayland mindestens <code>v0.14.2</code> mit <code>awatcher</code>), nach z. B.
            <code>~/Apps/activitywatch</code> entpacken und <code>~/Apps/activitywatch/aw-qt</code> starten.
          </li>
          <li>
            <strong>Autostart einrichten (Fedora KDE, GNOME &amp; Pop!_OS):</strong> Pfad bei <code>Exec=</code> ggf. an deinen Ordner anpassen:
            <div class="code-box" style="margin-block-start:0.4rem;">
              <pre><code id="cmd-linux-autostart">mkdir -p ~/.config/autostart
cat &gt; ~/.config/autostart/activitywatch.desktop &lt;&lt;EOF
[Desktop Entry]
Type=Application
Name=ActivityWatch
Exec=$HOME/Apps/activitywatch/aw-qt
Terminal=false
X-GNOME-Autostart-enabled=true
EOF</code></pre>
              <span class="copy">
                <button type="button" class="copy-button" command="--copy" commandfor="cmd-linux-autostart" aria-label="Linux Autostart-Befehl kopieren">Kopieren</button>
                <span class="tip" role="status"></span>
              </span>
            </div>
          </li>
          <li>
            <strong>Wayland / Desktop-Hinweise:</strong>
            <ul style="margin:0.25rem 0 0 0; padding-inline-start:1.2rem; display:grid; gap:0.2rem;">
              <li><strong>Fedora KDE (Wayland):</strong> In <em>Systemeinstellungen → Fensterverwaltung → KWin-Skripte</em> prüfen, ob das <code>awatcher</code>-/ActivityWatch-Skript aktiv ist.</li>
              <li><strong>Pop!_OS 22.04 (X11):</strong> Läuft direkt out-of-the-box.</li>
              <li><strong>Pop!_OS 24.04 (COSMIC/Wayland):</strong> Wayland-Window-Watcher prüfen, falls <code>doctor</code> 0 Window-Events meldet.</li>
            </ul>
          </li>
          <li>
            <strong>Browser-Extension installieren:</strong> In Firefox / Chrome / Brave / Chromium <code>aw-watcher-web</code> installieren
            (bei Flatpak-Browsern in <em>Flatseal</em> Netzwerkzugriff auf <code>127.0.0.1:5600</code> erlauben).
          </li>
          <li>
            <strong>Einzeiler im Terminal starten:</strong>
            <div class="code-box" style="margin-block-start:0.4rem;">
              <pre><code id="cmd-linux">{esc_unix_cmd}</code></pre>
              <span class="copy">
                <button type="button" class="copy-button" command="--copy" commandfor="cmd-linux" aria-label="Linux-Befehl kopieren">Kopieren</button>
                <span class="tip" role="status"></span>
              </span>
            </div>
          </li>
        </ol>

        <details class="guide-box">
          <summary>Deutscher Schreibtisch (~/Schreibtisch) &amp; Terminal-Befehle (Linux)</summary>
          <div class="details-body">
            <p style="margin:0;">
              Falls die Desktop-Symbole auf einem deutschen System nicht erscheinen, einfach direkt nach <code>~/Schreibtisch</code> legen
              (unter GNOME ggf. einmal per Rechtsklick <em>„Starten erlauben“</em> freigeben):
            </p>
            <div class="code-box">
              <pre><code id="cmd-linux-desktop">activity-tracker setup-shortcuts -c ~/activity-tracker/config.toml --desktop-dir ~/Schreibtisch</code></pre>
              <span class="copy">
                <button type="button" class="copy-button" command="--copy" commandfor="cmd-linux-desktop" aria-label="Linux Schreibtisch-Befehl kopieren">Kopieren</button>
                <span class="tip" role="status"></span>
              </span>
            </div>
            <div class="code-box">
              <pre><code id="cmd-linux-cli">activity-tracker doctor -c ~/activity-tracker/config.toml
activity-tracker sync -c ~/activity-tracker/config.toml
activity-tracker review-gaps -c ~/activity-tracker/config.toml</code></pre>
              <span class="copy">
                <button type="button" class="copy-button" command="--copy" commandfor="cmd-linux-cli" aria-label="Linux CLI-Befehle kopieren">Kopieren</button>
                <span class="tip" role="status"></span>
              </span>
            </div>
          </div>
        </details>
      </div>
    </section>

    <section class="card" aria-labelledby="daily-heading">
      <h2 id="daily-heading">2. Alltag &amp; Desktop-Verknüpfungen</h2>
      <ul style="margin:0; padding-inline-start:1.3rem; display:grid; gap:0.4rem;">
        <li><strong>Automatischer Sync:</strong> Läuft unsichtbar im Hintergrund (5 Min. nach Anmeldung und danach alle 60 Min.). Unterwegs ohne Heimnetz wird lokal gepuffert und später automatisch nachgeladen.</li>
        <li><strong>Desktop-Link „Activity Tracker – Jetzt syncen“:</strong> Zieht aktuelle Regeln, berechnet die letzten 10 Tage neu und lädt sie sofort ins Dashboard hoch.</li>
        <li><strong>Desktop-Link „Activity Tracker – Regel-Lücken“:</strong> Öffnet den lokalen Editor (100 % privat – keine Fenstertitel, keine URL-Pfade). Dort kannst du nur die gewünschten Regeln anhaken und mit <strong>„Direkt an Server senden“</strong> einreichen.</li>
      </ul>
    </section>

    <section class="card" id="upload" aria-labelledby="upload-heading">
      <h2 id="upload-heading">3. Regel-Vorschlag hochladen (Fallback)</h2>
      <p class="muted" style="margin:0;">
        Falls du im lokalen Editor eine Datei <code>rules_proposal_*.json</code> gespeichert hast, kannst du sie hier
        mit deinem Geräte-Token einreichen. Sie wird automatisch mit deiner <code>person_id</code> und dem aktuellen Datum gespeichert.
      </p>

      <form id="proposal-upload-form" style="display:grid; gap:0.9rem;">
        <div class="field">
          <label for="upload-token">Geräte-Token (aus deiner config.toml)</label>
          <div class="secret-row">
            <input id="upload-token" name="token" type="password" autocomplete="current-password" autocorrect="off" autocapitalize="none" spellcheck="false" required>
            <button type="button" id="toggle-upload-token" aria-pressed="false">Zeigen</button>
          </div>
          <label class="check-inline">
            <input type="checkbox" id="remember-upload-token">
            <span>Token in diesem Browser merken</span>
          </label>
        </div>

        <div class="field">
          <label for="upload-file">Vorschlags-Datei (<code>rules_proposal_*.json</code>)</label>
          <input id="upload-file" name="file" type="file" accept=".json,application/json" required>
        </div>

        <div class="field">
          <label for="upload-note">Notiz für Admin (optional)</label>
          <input id="upload-note" name="note" type="text" maxlength="300" placeholder="z. B. Neue Spiele oder Arbeits-Tools">
        </div>

        <div>
          <button type="submit" class="primary" id="btn-upload-submit">Vorschlag hochladen</button>
        </div>
        <div id="upload-status" class="banner" role="status" aria-live="polite" hidden></div>
      </form>
    </section>
  </main>

  <script>
    (function () {{
      {_COPY_JS}

      // OS selector
      const osRadios = document.querySelectorAll('input[name="os-choice"]');
      function updateOsPanel() {{
        const selected = document.querySelector('input[name="os-choice"]:checked')?.value || "windows";
        document.getElementById("panel-windows").hidden = selected !== "windows";
        document.getElementById("panel-macos").hidden = selected !== "macos";
        document.getElementById("panel-linux").hidden = selected !== "linux";
      }}
      osRadios.forEach((r) => r.addEventListener("change", updateOsPanel));

      const ua = (navigator.userAgent || "").toLowerCase();
      if (ua.includes("mac")) {{
        const el = document.querySelector('input[name="os-choice"][value="macos"]');
        if (el) el.checked = true;
      }} else if (ua.includes("linux") && !ua.includes("android")) {{
        const el = document.querySelector('input[name="os-choice"][value="linux"]');
        if (el) el.checked = true;
      }}
      updateOsPanel();

      // Token helper
      const tokenInput = document.getElementById("upload-token");
      const rememberCheck = document.getElementById("remember-upload-token");
      const toggleBtn = document.getElementById("toggle-upload-token");
      const savedToken = localStorage.getItem("at_device_token") || "";
      if (savedToken) {{
        tokenInput.value = savedToken;
        rememberCheck.checked = true;
      }}
      toggleBtn.addEventListener("click", () => {{
        const showing = tokenInput.type === "text";
        tokenInput.type = showing ? "password" : "text";
        toggleBtn.setAttribute("aria-pressed", String(!showing));
        toggleBtn.textContent = showing ? "Zeigen" : "Verbergen";
      }});

      // Proposal upload form
      const form = document.getElementById("proposal-upload-form");
      const statusBox = document.getElementById("upload-status");
      const submitBtn = document.getElementById("btn-upload-submit");

      function showStatus(kind, message) {{
        statusBox.hidden = false;
        statusBox.className = "banner " + kind;
        statusBox.textContent = message;
      }}

      form.addEventListener("submit", async (e) => {{
        e.preventDefault();
        const token = tokenInput.value.trim();
        const fileInput = document.getElementById("upload-file");
        const noteInput = document.getElementById("upload-note");
        const file = fileInput.files && fileInput.files[0];
        if (!token) {{
          showStatus("err", "Bitte dein Geräte-Token eingeben.");
          tokenInput.focus();
          return;
        }}
        if (!file) {{
          showStatus("err", "Bitte eine JSON-Vorschlagsdatei auswählen.");
          fileInput.focus();
          return;
        }}

        let parsed;
        try {{
          const raw = await file.text();
          parsed = JSON.parse(raw);
        }} catch (_err) {{
          showStatus("err", "Die ausgewählte Datei enthält kein gültiges JSON.");
          return;
        }}

        const body = {{
          version: Number.isInteger(parsed.version) ? parsed.version : 1,
          rules: Array.isArray(parsed.rules) ? parsed.rules : [],
          note: (noteInput.value || "").trim().slice(0, 300),
        }};
        if (!body.rules.length) {{
          showStatus("err", "Die Datei enthält keine Regeln im Feld 'rules'.");
          return;
        }}

        if (rememberCheck.checked) {{
          localStorage.setItem("at_device_token", token);
        }} else {{
          localStorage.removeItem("at_device_token");
        }}

        submitBtn.disabled = true;
        submitBtn.textContent = "Lade hoch...";
        try {{
          const resp = await fetch("/api/v1/proposals", {{
            method: "POST",
            headers: {{
              "Content-Type": "application/json",
              "Authorization": "Bearer " + token,
            }},
            body: JSON.stringify(body),
          }});
          const data = await resp.json().catch(() => ({{}}));
          if (!resp.ok) {{
            throw new Error(data.detail || ("HTTP " + resp.status));
          }}
          showStatus(
            "ok",
            "Vorschlag eingereicht! ID: " + data.id +
              " (" + data.person_id + " / " + data.device_id + ", " + data.rules_count + " Regeln)."
          );
          fileInput.value = "";
          noteInput.value = "";
        }} catch (err) {{
          showStatus("err", "Upload fehlgeschlagen: " + (err && err.message ? err.message : String(err)));
        }} finally {{
          submitBtn.disabled = false;
          submitBtn.textContent = "Vorschlag hochladen";
        }}
      }});
    }})();
  </script>
</body>
</html>
"""


def render_admin_html(
    *,
    server_url: str,
    grafana_url: str,
    admin_enabled: bool,
) -> str:
    """Render the Admin-Token-protected proposals review, 1-click merge, and backup rollback UI."""
    esc_grafana = html.escape(grafana_url.strip().rstrip("/"), quote=True)
    esc_server = html.escape(server_url.strip().rstrip("/"))
    disabled_banner = (
        ""
        if admin_enabled
        else (
            '<div class="banner warn">'
            "<strong>Admin-Funktion deaktiviert:</strong> Bitte setze "
            "<code>ACTIVITY_TRACKER_ADMIN_TOKEN</code> in der Arcane-<code>.env</code> "
            "und starte den Server neu."
            "</div>"
        )
    )
    return f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <meta name="theme-color" content="#f6f7f9" media="(prefers-color-scheme: light)">
  <meta name="theme-color" content="#0d1117" media="(prefers-color-scheme: dark)">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <meta name="apple-mobile-web-app-title" content="AT Admin">
  <link rel="icon" href="/icon.svg" type="image/svg+xml">
  <link rel="icon" href="/icon-192.png" type="image/png" sizes="192x192">
  <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">
  <link rel="manifest" href="/admin/manifest.webmanifest">
  <title>Activity Tracker – Admin &amp; Regel-Merge</title>
  <style>{_SHARED_CSS}</style>
</head>
<body>
  <main>
    <header class="topbar">
      <div>
        <h1>Activity Tracker – Admin &amp; Regel-Merge</h1>
        <p class="subtitle">Server: <span class="mono">{esc_server}</span></p>
      </div>
      <nav class="actions" aria-label="Admin-Navigation">
        <a class="btn primary" href="{esc_grafana}" target="_blank" rel="noopener noreferrer">Grafana Dashboard</a>
        <a class="btn" href="/">Zur Startseite</a>
        <button type="button" id="btn-logout" hidden>Abmelden</button>
      </nav>
    </header>

    {disabled_banner}

    <section class="card" id="login-card" aria-labelledby="login-heading">
      <h2 id="login-heading">Admin-Anmeldung</h2>
      <p class="muted" style="margin:0;">
        Das Admin-Token wird als <code>Authorization: Bearer</code>-Header gesendet.
        Wenn „dauerhaft speichern“ aktiv ist, bleibt es auf diesem Gerät im Browser erhalten
        (<code>localStorage</code>), ansonsten nur in diesem Tab (<code>sessionStorage</code>).
      </p>
      <form id="admin-login-form" style="display:grid; gap:0.85rem;">
        <div class="field">
          <label for="admin-token-input">Admin-Token (<code>ACTIVITY_TRACKER_ADMIN_TOKEN</code>)</label>
          <div class="secret-row">
            <input id="admin-token-input" type="password" autocomplete="current-password" autocorrect="off" autocapitalize="none" spellcheck="false" required>
            <button type="button" id="toggle-admin-token" aria-pressed="false">Zeigen</button>
          </div>
          <label class="check-inline">
            <input type="checkbox" id="remember-admin-token" checked>
            <span>Admin-Token auf diesem Gerät dauerhaft speichern (ideal für Smartphone Home-Screen)</span>
          </label>
        </div>
        <div>
          <button type="submit" class="primary" id="btn-login">Anmelden</button>
        </div>
        <div id="login-status" class="banner" role="status" aria-live="polite" hidden></div>
      </form>
    </section>

    <div id="admin-app" hidden style="display:grid; gap:1.25rem;">
      <section class="card" aria-labelledby="status-heading">
        <div style="display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:0.6rem;">
          <h2 id="status-heading">Aktueller Stand</h2>
          <div class="row-actions">
            <button type="button" id="btn-refresh">Aktualisieren</button>
            <button type="button" class="primary" id="btn-download-rules">Aktuelle rules.local.json herunterladen</button>
          </div>
        </div>
        <div class="grid-metrics">
          <div class="metric"><div class="label">Regel-Version</div><div class="value" id="m-version">–</div></div>
          <div class="metric"><div class="label">Aktive Regeln</div><div class="value" id="m-rules">–</div></div>
          <div class="metric"><div class="label">Offene Vorschläge</div><div class="value" id="m-pending">–</div></div>
          <div class="metric"><div class="label">Backups</div><div class="value" id="m-backups">–</div></div>
        </div>
        <div class="muted">ETag: <span class="mono" id="m-etag">–</span></div>
        <div id="admin-feedback" class="banner" role="status" aria-live="polite" hidden></div>
      </section>

      <section class="card" aria-labelledby="proposals-heading">
        <h2 id="proposals-heading">Eingereichte Regel-Vorschläge</h2>
        <div id="proposals-container"></div>
        <div id="detail-container" hidden></div>
      </section>

      <section class="card" aria-labelledby="backups-heading">
        <h2 id="backups-heading">Automatische Regel-Backups &amp; Rollback</h2>
        <p class="muted" style="margin:0;">
          Vor jedem Merge, jedem <code>push-rules</code>-Upload und vor jedem Rollback wird automatisch eine Sicherung angelegt.
        </p>
        <div id="backups-container"></div>
      </section>
    </div>
  </main>

  <dialog id="confirm-dialog" aria-labelledby="confirm-title">
    <h1 id="confirm-title">Aktion bestätigen</h1>
    <p id="confirm-body"></p>
    <form method="dialog" class="dialog-actions">
      <button value="cancel" autofocus>Abbrechen</button>
      <button value="confirm" class="primary" id="confirm-ok-btn">Bestätigen</button>
    </form>
  </dialog>

  <script>
    (function () {{
      const STORAGE_KEY = "at_admin_token";
      let adminToken = localStorage.getItem(STORAGE_KEY) || sessionStorage.getItem(STORAGE_KEY) || "";
      let activeDetail = null;
      let pendingConfirmAction = null;

      function clearSavedToken() {{
        adminToken = "";
        localStorage.removeItem(STORAGE_KEY);
        sessionStorage.removeItem(STORAGE_KEY);
      }}

      const loginCard = document.getElementById("login-card");
      const adminApp = document.getElementById("admin-app");
      const logoutBtn = document.getElementById("btn-logout");
      const loginStatus = document.getElementById("login-status");
      const feedback = document.getElementById("admin-feedback");
      const confirmDialog = document.getElementById("confirm-dialog");
      const confirmTitle = document.getElementById("confirm-title");
      const confirmBody = document.getElementById("confirm-body");
      const confirmOkBtn = document.getElementById("confirm-ok-btn");

      function showBanner(el, kind, text) {{
        el.hidden = false;
        el.className = "banner " + kind;
        el.textContent = text;
      }}

      function askConfirm(title, message, okLabel, isDanger, onConfirm) {{
        confirmTitle.textContent = title;
        confirmBody.textContent = message;
        confirmOkBtn.textContent = okLabel;
        confirmOkBtn.className = isDanger ? "danger" : "primary";
        pendingConfirmAction = onConfirm;
        confirmDialog.showModal();
      }}

      confirmDialog.addEventListener("close", () => {{
        const choice = confirmDialog.returnValue;
        confirmDialog.returnValue = "";
        const action = pendingConfirmAction;
        pendingConfirmAction = null;
        if (choice === "confirm" && typeof action === "function") {{
          action();
        }}
      }});

      async function apiFetch(path, options = {{}}) {{
        const headers = Object.assign({{}}, options.headers || {{}}, {{
          "Authorization": "Bearer " + adminToken,
        }});
        const resp = await fetch(path, Object.assign({{}}, options, {{ headers }}));
        if (resp.status === 401 || resp.status === 403) {{
          const data = await resp.json().catch(() => ({{}}));
          throw new Error("AUTH:" + (data.detail || ("HTTP " + resp.status)));
        }}
        if (!resp.ok) {{
          const data = await resp.json().catch(() => ({{}}));
          throw new Error(data.detail || ("HTTP " + resp.status));
        }}
        return resp;
      }}

      async function downloadAuthorized(path, fallbackFilename) {{
        const resp = await apiFetch(path);
        const blob = await resp.blob();
        const cd = resp.headers.get("Content-Disposition") || "";
        const m = cd.match(/filename="?([^"]+)"?/i);
        const filename = m ? m[1] : fallbackFilename;
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
      }}

      function clearElement(el) {{
        while (el.firstChild) el.removeChild(el.firstChild);
      }}

      function makeBadge(text, kind) {{
        const s = document.createElement("span");
        s.className = "badge" + (kind ? " " + kind : "");
        s.textContent = text;
        return s;
      }}

      function describeMatcher(match) {{
        if (!match || typeof match !== "object") return "–";
        const parts = [];
        if (match.app_regex) parts.push("app: " + match.app_regex);
        if (match.domain_regex) parts.push("domain: " + match.domain_regex);
        if (match.audible === true) parts.push("audible=true");
        if (match.audible === false) parts.push("audible=false");
        if (match.is_browser) parts.push("is_browser");
        return parts.join(" · ") || JSON.stringify(match);
      }}

      function statusBadge(st) {{
        if (st === "merged") return makeBadge("Gemerged", "ok");
        if (st === "dismissed") return makeBadge("Verworfen", "");
        return makeBadge("Offen", "warn");
      }}

      function diffBadge(st) {{
        if (st === "new") return makeBadge("Neu", "ok");
        if (st === "conflict") return makeBadge("Konflikt", "err");
        return makeBadge("Duplikat", "");
      }}

      function renderProposals(items) {{
        const container = document.getElementById("proposals-container");
        clearElement(container);
        if (!items.length) {{
          const p = document.createElement("p");
          p.className = "muted";
          p.style.margin = "0";
          p.textContent = "Noch keine Regel-Vorschläge eingegangen.";
          container.appendChild(p);
          return;
        }}
        const wrap = document.createElement("div");
        wrap.className = "table-wrapper";
        const table = document.createElement("table");
        const thead = document.createElement("thead");
        const htr = document.createElement("tr");
        ["Datum (UTC)", "Person / Gerät", "Regeln", "Status", "Notiz", "Aktionen"].forEach((h) => {{
          const th = document.createElement("th");
          th.scope = "col";
          th.textContent = h;
          htr.appendChild(th);
        }});
        thead.appendChild(htr);
        table.appendChild(thead);

        const tbody = document.createElement("tbody");
        items.forEach((item) => {{
          const tr = document.createElement("tr");

          const tdDate = document.createElement("td");
          tdDate.dataset.label = "Datum";
          tdDate.textContent = item.submitted_at;
          tr.appendChild(tdDate);

          const tdWho = document.createElement("td");
          tdWho.dataset.label = "Person / Gerät";
          const strong = document.createElement("strong");
          strong.textContent = item.person_id;
          tdWho.appendChild(strong);
          tdWho.appendChild(document.createTextNode(" / " + item.device_id));
          tr.appendChild(tdWho);

          const tdCount = document.createElement("td");
          tdCount.dataset.label = "Regeln";
          tdCount.textContent = String(item.rules_count);
          tr.appendChild(tdCount);

          const tdStatus = document.createElement("td");
          tdStatus.dataset.label = "Status";
          tdStatus.appendChild(statusBadge(item.status));
          tr.appendChild(tdStatus);

          const tdNote = document.createElement("td");
          tdNote.dataset.label = "Notiz";
          tdNote.textContent = item.note || "–";
          tr.appendChild(tdNote);

          const tdAct = document.createElement("td");
          tdAct.dataset.label = "Aktionen";
          const actBox = document.createElement("div");
          actBox.className = "row-actions";

          const btnInspect = document.createElement("button");
          btnInspect.type = "button";
          btnInspect.className = item.status === "pending" ? "primary" : "";
          btnInspect.textContent = "Prüfen & Mergen";
          btnInspect.addEventListener("click", () => openProposalDetail(item.id));
          actBox.appendChild(btnInspect);

          const btnDl = document.createElement("button");
          btnDl.type = "button";
          btnDl.textContent = "Download JSON";
          btnDl.addEventListener("click", async () => {{
            try {{
              await downloadAuthorized(
                "/api/v1/admin/proposals/" + encodeURIComponent(item.id) + "/download",
                item.filename
              );
            }} catch (err) {{
              showBanner(feedback, "err", "Download fehlgeschlagen: " + err.message);
            }}
          }});
          actBox.appendChild(btnDl);

          if (item.status === "pending") {{
            const btnDismiss = document.createElement("button");
            btnDismiss.type = "button";
            btnDismiss.textContent = "Verwerfen";
            btnDismiss.addEventListener("click", async () => {{
              try {{
                await apiFetch("/api/v1/admin/proposals/" + encodeURIComponent(item.id) + "/dismiss", {{ method: "POST" }});
                showBanner(feedback, "ok", "Vorschlag verworfen: " + item.id);
                await loadAll();
              }} catch (err) {{
                showBanner(feedback, "err", "Fehler: " + err.message);
              }}
            }});
            actBox.appendChild(btnDismiss);
          }}

          const btnDel = document.createElement("button");
          btnDel.type = "button";
          btnDel.className = "danger";
          btnDel.textContent = "Löschen";
          btnDel.addEventListener("click", () => {{
            askConfirm(
              "Vorschlag löschen?",
              "Soll der Vorschlag " + item.id + " (" + item.person_id + " / " + item.device_id + ") dauerhaft gelöscht werden?",
              "Löschen",
              true,
              async () => {{
                try {{
                  await apiFetch("/api/v1/admin/proposals/" + encodeURIComponent(item.id), {{ method: "DELETE" }});
                  if (activeDetail && activeDetail.id === item.id) {{
                    activeDetail = null;
                    document.getElementById("detail-container").hidden = true;
                  }}
                  showBanner(feedback, "ok", "Vorschlag gelöscht: " + item.id);
                  await loadAll();
                }} catch (err) {{
                  showBanner(feedback, "err", "Löschen fehlgeschlagen: " + err.message);
                }}
              }}
            );
          }});
          actBox.appendChild(btnDel);

          tdAct.appendChild(actBox);
          tr.appendChild(tdAct);
          tbody.appendChild(tr);
        }});
        table.appendChild(tbody);
        wrap.appendChild(table);
        container.appendChild(wrap);
      }}

      async function openProposalDetail(proposalId) {{
        try {{
          const resp = await apiFetch("/api/v1/admin/proposals/" + encodeURIComponent(proposalId));
          const detail = await resp.json();
          activeDetail = detail;
          renderProposalDetail(detail);
        }} catch (err) {{
          showBanner(feedback, "err", "Details konnten nicht geladen werden: " + err.message);
        }}
      }}

      function renderProposalDetail(detail) {{
        const box = document.getElementById("detail-container");
        clearElement(box);
        box.hidden = false;
        const panel = document.createElement("div");
        panel.className = "diff-panel";

        const head = document.createElement("div");
        head.style.cssText = "display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:0.5rem;";
        const title = document.createElement("h3");
        title.style.margin = "0";
        title.textContent = "Detailprüfung: " + detail.person_id + " / " + detail.device_id + " (" + detail.submitted_at + ")";
        head.appendChild(title);
        const btnClose = document.createElement("button");
        btnClose.type = "button";
        btnClose.textContent = "Schließen";
        btnClose.addEventListener("click", () => {{ box.hidden = true; activeDetail = null; }});
        head.appendChild(btnClose);
        panel.appendChild(head);

        if (detail.note) {{
          const noteP = document.createElement("p");
          noteP.className = "muted";
          noteP.style.margin = "0";
          noteP.textContent = "Notiz: " + detail.note;
          panel.appendChild(noteP);
        }}

        const wrap = document.createElement("div");
        wrap.className = "table-wrapper";
        const table = document.createElement("table");
        const thead = document.createElement("thead");
        const htr = document.createElement("tr");
        ["Übernehmen", "Diff", "Regel / Matcher", "Neue Zuordnung", "Vorhandene Regel"].forEach((h) => {{
          const th = document.createElement("th");
          th.scope = "col";
          th.textContent = h;
          htr.appendChild(th);
        }});
        thead.appendChild(htr);
        table.appendChild(thead);

        const tbody = document.createElement("tbody");
        const checkItems = [];
        detail.rules_diff.forEach((d) => {{
          const tr = document.createElement("tr");
          const tdChk = document.createElement("td");
          tdChk.dataset.label = "Übernehmen";
          const chk = document.createElement("input");
          chk.type = "checkbox";
          chk.checked = d.status === "new";
          chk.setAttribute("aria-label", (d.rule.name || "Regel") + " übernehmen");
          tdChk.appendChild(chk);
          tr.appendChild(tdChk);
          checkItems.push({{ index: d.index, chk }});

          const tdSt = document.createElement("td");
          tdSt.dataset.label = "Diff";
          tdSt.appendChild(diffBadge(d.status));
          tr.appendChild(tdSt);

          const tdRule = document.createElement("td");
          tdRule.dataset.label = "Regel / Matcher";
          const nameDiv = document.createElement("strong");
          nameDiv.textContent = d.rule.name || "–";
          tdRule.appendChild(nameDiv);
          const mDiv = document.createElement("div");
          mDiv.className = "mono muted";
          mDiv.textContent = describeMatcher(d.rule.match);
          tdRule.appendChild(mDiv);
          tr.appendChild(tdRule);

          const tdNew = document.createElement("td");
          tdNew.dataset.label = "Neue Zuordnung";
          tdNew.textContent =
            (d.rule.category || "") + " / " + (d.rule.app_label || "") +
            (d.rule.ignore_afk ? " (ignore_afk)" : "");
          tr.appendChild(tdNew);

          const tdOld = document.createElement("td");
          tdOld.dataset.label = "Vorhanden";
          tdOld.textContent = d.existing_rule
            ? (d.existing_rule.category || "") + " / " + (d.existing_rule.app_label || "") +
              (d.existing_rule.ignore_afk ? " (ignore_afk)" : "")
            : "–";
          tr.appendChild(tdOld);

          tbody.appendChild(tr);
        }});
        table.appendChild(tbody);
        wrap.appendChild(table);
        panel.appendChild(wrap);

        const controls = document.createElement("div");
        controls.style.cssText = "display:flex;flex-wrap:wrap;gap:0.75rem;align-items:center;justify-content:space-between;";

        const overwriteLabel = document.createElement("label");
        overwriteLabel.className = "check-inline";
        const overwriteChk = document.createElement("input");
        overwriteChk.type = "checkbox";
        overwriteLabel.appendChild(overwriteChk);
        const overwriteText = document.createElement("span");
        overwriteText.textContent = "Konflikte überschreiben (bestehende Regel ersetzen)";
        overwriteLabel.appendChild(overwriteText);
        controls.appendChild(overwriteLabel);

        const mergeBtn = document.createElement("button");
        mergeBtn.type = "button";
        mergeBtn.className = "primary";
        mergeBtn.textContent = "Ausgewählte Regeln übernehmen (1-Klick-Merge)";
        mergeBtn.addEventListener("click", () => {{
          const selected = checkItems.filter((c) => c.chk.checked).map((c) => c.index);
          if (!selected.length) {{
            showBanner(feedback, "warn", "Bitte mindestens eine Regel zum Mergen auswählen.");
            return;
          }}
          askConfirm(
            "1-Klick-Merge durchführen?",
            "Es werden " + selected.length + " ausgewählte Regel(n) in rules.local.json übernommen. Vorher wird automatisch ein Backup angelegt.",
            "Jetzt mergen",
            false,
            async () => {{
              try {{
                const resp = await apiFetch(
                  "/api/v1/admin/proposals/" + encodeURIComponent(detail.id) + "/merge",
                  {{
                    method: "POST",
                    headers: {{ "Content-Type": "application/json" }},
                    body: JSON.stringify({{
                      rule_indices: selected,
                      overwrite_conflicts: overwriteChk.checked,
                    }}),
                  }}
                );
                const res = await resp.json();
                showBanner(
                  feedback,
                  "ok",
                  "Merge erfolgreich -> v" + res.version + " (" + res.rules_count + " Regeln). " +
                    "Hinzugefügt: " + res.added + ", Aktualisiert: " + res.updated +
                    ", Duplikate: " + res.skipped_duplicates + ", Konflikte: " + res.conflicts + "."
                );
                box.hidden = true;
                activeDetail = null;
                await loadAll();
              }} catch (err) {{
                showBanner(feedback, "err", "Merge fehlgeschlagen: " + err.message);
              }}
            }}
          );
        }});
        controls.appendChild(mergeBtn);
        panel.appendChild(controls);
        box.appendChild(panel);
      }}

      function renderBackups(items) {{
        const container = document.getElementById("backups-container");
        clearElement(container);
        if (!items.length) {{
          const p = document.createElement("p");
          p.className = "muted";
          p.style.margin = "0";
          p.textContent = "Noch keine Backups vorhanden (werden vor jeder Regeländerung automatisch erstellt).";
          container.appendChild(p);
          return;
        }}
        const wrap = document.createElement("div");
        wrap.className = "table-wrapper";
        const table = document.createElement("table");
        const thead = document.createElement("thead");
        const htr = document.createElement("tr");
        ["Datum (UTC)", "Version", "Regeln", "Backup-ID", "Aktionen"].forEach((h) => {{
          const th = document.createElement("th");
          th.scope = "col";
          th.textContent = h;
          htr.appendChild(th);
        }});
        thead.appendChild(htr);
        table.appendChild(thead);

        const tbody = document.createElement("tbody");
        items.forEach((b) => {{
          const tr = document.createElement("tr");

          const tdDate = document.createElement("td");
          tdDate.dataset.label = "Datum";
          tdDate.textContent = b.created_at;
          tr.appendChild(tdDate);

          const tdVer = document.createElement("td");
          tdVer.dataset.label = "Version";
          tdVer.textContent = "v" + b.version;
          tr.appendChild(tdVer);

          const tdCnt = document.createElement("td");
          tdCnt.dataset.label = "Regeln";
          tdCnt.textContent = String(b.rules_count);
          tr.appendChild(tdCnt);

          const tdId = document.createElement("td");
          tdId.dataset.label = "Backup-ID";
          tdId.className = "mono";
          tdId.textContent = b.id;
          tr.appendChild(tdId);

          const tdAct = document.createElement("td");
          tdAct.dataset.label = "Aktionen";
          const actBox = document.createElement("div");
          actBox.className = "row-actions";

          const btnDl = document.createElement("button");
          btnDl.type = "button";
          btnDl.textContent = "Download";
          btnDl.addEventListener("click", async () => {{
            try {{
              await downloadAuthorized(
                "/api/v1/admin/backups/" + encodeURIComponent(b.id) + "/download",
                b.filename
              );
            }} catch (err) {{
              showBanner(feedback, "err", "Download fehlgeschlagen: " + err.message);
            }}
          }});
          actBox.appendChild(btnDl);

          const btnRestore = document.createElement("button");
          btnRestore.type = "button";
          btnRestore.className = "danger";
          btnRestore.textContent = "Wiederherstellen";
          btnRestore.addEventListener("click", () => {{
            askConfirm(
              "Backup wiederherstellen?",
              "Aktuelles Regelwerk wird auf Backup " + b.id + " (v" + b.version + ", " + b.rules_count + " Regeln) zurückgesetzt. Der aktuelle Stand wird vorher automatisch gesichert.",
              "Wiederherstellen",
              true,
              async () => {{
                try {{
                  const resp = await apiFetch(
                    "/api/v1/admin/backups/" + encodeURIComponent(b.id) + "/restore",
                    {{ method: "POST" }}
                  );
                  const res = await resp.json();
                  showBanner(
                    feedback,
                    "ok",
                    "Rollback erfolgreich: aktiv ist jetzt v" + res.version + " (" + res.rules_count + " Regeln)."
                  );
                  await loadAll();
                }} catch (err) {{
                  showBanner(feedback, "err", "Rollback fehlgeschlagen: " + err.message);
                }}
              }}
            );
          }});
          actBox.appendChild(btnRestore);

          tdAct.appendChild(actBox);
          tr.appendChild(tdAct);
          tbody.appendChild(tr);
        }});
        table.appendChild(tbody);
        wrap.appendChild(table);
        container.appendChild(wrap);
      }}

      async function loadAll() {{
        try {{
          const [stResp, prResp, bkResp] = await Promise.all([
            apiFetch("/api/v1/admin/status"),
            apiFetch("/api/v1/admin/proposals"),
            apiFetch("/api/v1/admin/backups"),
          ]);
          const st = await stResp.json();
          const proposals = await prResp.json();
          const backups = await bkResp.json();

          document.getElementById("m-version").textContent = "v" + st.rules_version;
          document.getElementById("m-rules").textContent = String(st.rules_count);
          document.getElementById("m-pending").textContent = String(st.pending_proposals);
          document.getElementById("m-backups").textContent = String(st.backups_count);
          document.getElementById("m-etag").textContent = st.etag;

          renderProposals(proposals);
          renderBackups(backups);

          loginCard.hidden = true;
          adminApp.hidden = false;
          logoutBtn.hidden = false;
          return true;
        }} catch (err) {{
          const msg = err && err.message ? err.message : String(err);
          if (msg.startsWith("AUTH:")) {{
            clearSavedToken();
            loginCard.hidden = false;
            adminApp.hidden = true;
            logoutBtn.hidden = true;
            showBanner(loginStatus, "err", "Anmeldung fehlgeschlagen: " + msg.slice(5));
          }} else {{
            showBanner(feedback, "err", "Laden fehlgeschlagen: " + msg);
          }}
          return false;
        }}
      }}

      const adminInput = document.getElementById("admin-token-input");
      const rememberAdminCheck = document.getElementById("remember-admin-token");
      const toggleBtn = document.getElementById("toggle-admin-token");
      toggleBtn.addEventListener("click", () => {{
        const showing = adminInput.type === "text";
        adminInput.type = showing ? "password" : "text";
        toggleBtn.setAttribute("aria-pressed", String(!showing));
        toggleBtn.textContent = showing ? "Zeigen" : "Verbergen";
      }});

      document.getElementById("admin-login-form").addEventListener("submit", async (e) => {{
        e.preventDefault();
        const candidate = adminInput.value.trim();
        if (!candidate) {{
          adminInput.focus();
          return;
        }}
        adminToken = candidate;
        if (rememberAdminCheck.checked) {{
          localStorage.setItem(STORAGE_KEY, adminToken);
          sessionStorage.removeItem(STORAGE_KEY);
        }} else {{
          sessionStorage.setItem(STORAGE_KEY, adminToken);
          localStorage.removeItem(STORAGE_KEY);
        }}
        loginStatus.hidden = true;
        const ok = await loadAll();
        if (ok) adminInput.value = "";
      }});

      logoutBtn.addEventListener("click", () => {{
        clearSavedToken();
        adminApp.hidden = true;
        loginCard.hidden = false;
        logoutBtn.hidden = true;
        feedback.hidden = true;
      }});

      document.getElementById("btn-refresh").addEventListener("click", () => loadAll());
      document.getElementById("btn-download-rules").addEventListener("click", async () => {{
        try {{
          await downloadAuthorized("/api/v1/admin/rules", "rules.local.json");
        }} catch (err) {{
          showBanner(feedback, "err", "Download fehlgeschlagen: " + err.message);
        }}
      }});

      if (adminToken) {{
        loadAll();
      }}
    }})();
  </script>
</body>
</html>
"""
