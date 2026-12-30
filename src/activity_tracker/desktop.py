"""Cross-platform auto-sync scheduler, desktop shortcuts, and local review-gaps server."""

from __future__ import annotations

import hmac
import importlib.resources
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import xml.sax.saxutils as xml_utils
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from activity_tracker.gaps import GapsReport, render_gaps_editor_html
from activity_tracker.models import OSType

SYNC_SHORTCUT_NAME = "PC-Zeit Sync"
GAPS_SHORTCUT_NAME = "Regeln pruefen"
_LEGACY_SHORTCUT_BASENAMES = (
    "Activity Tracker - Jetzt syncen",
    "Activity Tracker - Regel-Luecken",
)


@dataclass(frozen=True)
class ScheduleResult:
    """Summary of installing or removing the OS auto-sync schedule."""

    os_type: OSType
    installed: bool
    files: list[Path]
    description: str


def safe_identifier(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", value.strip()).strip("-_")
    return cleaned or "default"


def resolve_cli_command(executable: str | None = None) -> list[str]:
    """Return argv prefix to run the `activity-tracker` CLI reliably in background tasks."""
    if executable:
        return [executable]
    found = shutil.which("activity-tracker")
    if found:
        return [found]
    return [sys.executable, "-m", "activity_tracker"]


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _vbs_quote(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _systemd_exec_quote(parts: list[str]) -> str:
    return " ".join(
        '"' + part.replace("\\", "\\\\").replace('"', '\\"') + '"' if (" " in part or "\t" in part) else part
        for part in parts
    )


def build_windows_hidden_vbs(command: list[str], config_path: Path, log_path: Path) -> str:
    """Build a VBScript wrapper that runs `sync` with window style 0 (no flashing console)."""
    cmd_str = subprocess.list2cmdline([*command, "sync", "--config", str(config_path)])
    full_cmd = f'cmd.exe /c "{cmd_str} >> "{log_path}" 2>&1"'
    return (
        "' Activity Tracker hidden background sync wrapper\n"
        "Set WshShell = CreateObject(\"WScript.Shell\")\n"
        f"WshShell.Run {_vbs_quote(full_cmd)}, 0, False\n"
    )


def build_windows_schedule_ps1(
    task_name: str,
    vbs_path: Path,
    *,
    interval_minutes: int = 60,
    login_delay_minutes: int = 5,
) -> str:
    """Build PowerShell command to register a Windows Task Scheduler job (logon + interval)."""
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$TaskName = {_ps_quote(task_name)}\n"
        f"$VbsPath = {_ps_quote(str(vbs_path))}\n"
        "$Action = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument ('\"' + $VbsPath + '\"')\n"
        "$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME\n"
        f"$Trigger.Delay = 'PT{login_delay_minutes}M'\n"
        f"$Repeat = (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes {interval_minutes})).Repetition\n"
        "$Trigger.Repetition = $Repeat\n"
        "$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable\n"
        "Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null\n"
    )


def build_macos_runner_script(command: list[str], config_path: Path) -> str:
    """Build a small shell wrapper for macOS launchd with standard tool PATHs."""
    cmd_line = " ".join(shlex.quote(p) for p in [*command, "sync", "--config", str(config_path)])
    return (
        "#!/usr/bin/env bash\n"
        'export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"\n'
        f"exec {cmd_line}\n"
    )


def build_macos_launchd_plist(
    label: str,
    runner_script: Path,
    log_path: Path,
    *,
    interval_minutes: int = 60,
) -> str:
    """Build a macOS LaunchAgent plist running at load and every interval_minutes."""
    interval_sec = max(60, interval_minutes * 60)
    esc_label = xml_utils.escape(label)
    esc_runner = xml_utils.escape(str(runner_script))
    esc_log = xml_utils.escape(str(log_path))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{esc_label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{esc_runner}</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>StartInterval</key>
  <integer>{interval_sec}</integer>
  <key>StandardOutPath</key>
  <string>{esc_log}</string>
  <key>StandardErrorPath</key>
  <string>{esc_log}</string>
</dict>
</plist>
"""


def build_linux_systemd_units(
    service_name: str,
    command: list[str],
    config_path: Path,
    *,
    interval_minutes: int = 60,
    login_delay_minutes: int = 5,
) -> tuple[str, str]:
    """Build Linux `systemd --user` service and timer units."""
    exec_start = _systemd_exec_quote([*command, "sync", "--config", str(config_path)])
    service_unit = f"""[Unit]
Description=Activity Tracker Sync ({service_name})
After=network-online.target

[Service]
Type=oneshot
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart={exec_start}
"""
    timer_unit = f"""[Unit]
Description=Activity Tracker periodic sync timer ({service_name})

[Timer]
OnStartupSec={login_delay_minutes}min
OnUnitActiveSec={interval_minutes}min
Persistent=true

[Install]
WantedBy=timers.target
"""
    return service_unit, timer_unit


def install_schedule(
    config_path: Path,
    *,
    device_id: str,
    os_type: OSType,
    interval_minutes: int = 60,
    login_delay_minutes: int = 5,
    executable: str | None = None,
    dry_run: bool = False,
) -> ScheduleResult:
    """Create (and optionally register) the background auto-sync schedule for the given OS."""
    resolved_cfg = config_path.expanduser().resolve()
    data_dir = resolved_cfg.parent / "data"
    slug = safe_identifier(device_id)
    command = resolve_cli_command(executable)

    if os_type == "windows":
        vbs_path = data_dir / "run_sync_hidden.vbs"
        log_path = data_dir / "sync.log"
        task_name = f"ActivityTrackerSync-{slug}"
        vbs_content = build_windows_hidden_vbs(command, resolved_cfg, log_path)
        ps1_content = build_windows_schedule_ps1(
            task_name,
            vbs_path,
            interval_minutes=interval_minutes,
            login_delay_minutes=login_delay_minutes,
        )
        if not dry_run:
            data_dir.mkdir(parents=True, exist_ok=True)
            vbs_path.write_text(vbs_content, encoding="utf-8")
            if sys.platform == "win32":
                subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps1_content],
                    check=True,
                )
        return ScheduleResult(
            os_type=os_type,
            installed=not dry_run,
            files=[vbs_path],
            description=f"Windows Aufgabenplanung '{task_name}' (Login +{login_delay_minutes} Min, alle {interval_minutes} Min)",
        )

    if os_type == "macos":
        label = f"com.activity-tracker.sync.{slug}"
        runner_path = data_dir / "run_sync.sh"
        log_path = data_dir / "sync.log"
        plist_path = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
        runner_content = build_macos_runner_script(command, resolved_cfg)
        plist_content = build_macos_launchd_plist(
            label,
            runner_path,
            log_path,
            interval_minutes=interval_minutes,
        )
        if not dry_run:
            data_dir.mkdir(parents=True, exist_ok=True)
            runner_path.write_text(runner_content, encoding="utf-8")
            runner_path.chmod(0o755)
            plist_path.parent.mkdir(parents=True, exist_ok=True)
            plist_path.write_text(plist_content, encoding="utf-8")
            if sys.platform == "darwin":
                uid = str(os.getuid())
                subprocess.run(
                    ["launchctl", "bootout", f"gui/{uid}/{label}"],
                    check=False,
                    capture_output=True,
                )
                subprocess.run(
                    ["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)],
                    check=False,
                )
        return ScheduleResult(
            os_type=os_type,
            installed=not dry_run,
            files=[runner_path, plist_path],
            description=f"macOS LaunchAgent '{label}' (beim Login + alle {interval_minutes} Min)",
        )

    # Linux (systemd --user)
    unit_name = f"activity-tracker-sync-{slug}"
    units_dir = Path.home() / ".config" / "systemd" / "user"
    service_path = units_dir / f"{unit_name}.service"
    timer_path = units_dir / f"{unit_name}.timer"
    service_content, timer_content = build_linux_systemd_units(
        unit_name,
        command,
        resolved_cfg,
        interval_minutes=interval_minutes,
        login_delay_minutes=login_delay_minutes,
    )
    if not dry_run:
        units_dir.mkdir(parents=True, exist_ok=True)
        service_path.write_text(service_content, encoding="utf-8")
        timer_path.write_text(timer_content, encoding="utf-8")
        if sys.platform.startswith("linux") and shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
            subprocess.run(["systemctl", "--user", "enable", "--now", f"{unit_name}.timer"], check=False)
    return ScheduleResult(
        os_type=os_type,
        installed=not dry_run,
        files=[service_path, timer_path],
        description=f"systemd-user Timer '{unit_name}.timer' (Login +{login_delay_minutes} Min, alle {interval_minutes} Min)",
    )


def uninstall_schedule(
    config_path: Path,
    *,
    device_id: str,
    os_type: OSType,
    dry_run: bool = False,
) -> ScheduleResult:
    """Remove the OS background auto-sync schedule."""
    resolved_cfg = config_path.expanduser().resolve()
    data_dir = resolved_cfg.parent / "data"
    slug = safe_identifier(device_id)

    if os_type == "windows":
        task_name = f"ActivityTrackerSync-{slug}"
        vbs_path = data_dir / "run_sync_hidden.vbs"
        if not dry_run:
            if sys.platform == "win32":
                subprocess.run(
                    ["schtasks", "/Delete", "/TN", task_name, "/F"],
                    check=False,
                    capture_output=True,
                )
            vbs_path.unlink(missing_ok=True)
        return ScheduleResult(
            os_type=os_type,
            installed=False,
            files=[vbs_path],
            description=f"Windows Aufgabenplanung '{task_name}' entfernt",
        )

    if os_type == "macos":
        label = f"com.activity-tracker.sync.{slug}"
        runner_path = data_dir / "run_sync.sh"
        plist_path = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
        if not dry_run:
            if sys.platform == "darwin":
                uid = str(os.getuid())
                subprocess.run(
                    ["launchctl", "bootout", f"gui/{uid}/{label}"],
                    check=False,
                    capture_output=True,
                )
            plist_path.unlink(missing_ok=True)
            runner_path.unlink(missing_ok=True)
        return ScheduleResult(
            os_type=os_type,
            installed=False,
            files=[runner_path, plist_path],
            description=f"macOS LaunchAgent '{label}' entfernt",
        )

    unit_name = f"activity-tracker-sync-{slug}"
    units_dir = Path.home() / ".config" / "systemd" / "user"
    service_path = units_dir / f"{unit_name}.service"
    timer_path = units_dir / f"{unit_name}.timer"
    if not dry_run:
        if sys.platform.startswith("linux") and shutil.which("systemctl"):
            subprocess.run(
                ["systemctl", "--user", "disable", "--now", f"{unit_name}.timer"],
                check=False,
                capture_output=True,
            )
        timer_path.unlink(missing_ok=True)
        service_path.unlink(missing_ok=True)
        if sys.platform.startswith("linux") and shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    return ScheduleResult(
        os_type=os_type,
        installed=False,
        files=[service_path, timer_path],
        description=f"systemd-user Timer '{unit_name}.timer' entfernt",
    )


def _copy_shortcut_icon(asset_name: str, dst: Path) -> Path:
    data = importlib.resources.files("activity_tracker").joinpath("assets", asset_name).read_bytes()
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    return dst


def _resolve_desktop_dir(os_type: OSType, desktop_dir: Path | None) -> Path:
    if desktop_dir is not None:
        return desktop_dir.expanduser().resolve()
    if os_type == "linux" and sys.platform.startswith("linux") and shutil.which("xdg-user-dir"):
        try:
            proc = subprocess.run(
                ["xdg-user-dir", "DESKTOP"],
                check=False,
                capture_output=True,
                text=True,
            )
            detected = proc.stdout.strip()
            if proc.returncode == 0 and detected:
                return Path(detected).expanduser().resolve()
        except Exception:
            pass
    return Path.home() / "Desktop"


def _create_windows_lnk(lnk_path: Path, target_cmd: Path, icon_path: Path | None = None) -> None:
    icon_clause = (
        f"$s.IconLocation = {_ps_quote(f'{icon_path},0')}; "
        if icon_path is not None
        else ""
    )
    ps = (
        "$ErrorActionPreference = 'Stop'; "
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut({_ps_quote(str(lnk_path))}); "
        f"$s.TargetPath = {_ps_quote(str(target_cmd))}; "
        f"$s.WorkingDirectory = {_ps_quote(str(target_cmd.parent))}; "
        f"{icon_clause}"
        "$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        check=True,
    )


def _create_macos_app_bundle(
    app_path: Path,
    *,
    display_name: str,
    bundle_id: str,
    command_script: Path,
    icon_asset: str,
) -> Path:
    contents = app_path / "Contents"
    macos_dir = contents / "MacOS"
    resources_dir = contents / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources_dir.mkdir(parents=True, exist_ok=True)

    _copy_shortcut_icon(icon_asset, resources_dir / "icon.icns")

    esc_name = xml_utils.escape(display_name)
    esc_id = xml_utils.escape(bundle_id)
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key>
  <string>run</string>
  <key>CFBundleIdentifier</key>
  <string>{esc_id}</string>
  <key>CFBundleName</key>
  <string>{esc_name}</string>
  <key>CFBundleDisplayName</key>
  <string>{esc_name}</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0</string>
  <key>CFBundleIconFile</key>
  <string>icon.icns</string>
  <key>LSMinimumSystemVersion</key>
  <string>11.0</string>
</dict>
</plist>
"""
    (contents / "Info.plist").write_text(plist, encoding="utf-8")

    launcher = macos_dir / "run"
    launcher.write_text(
        "#!/usr/bin/env bash\n"
        f"exec /usr/bin/open -a Terminal {shlex.quote(str(command_script))}\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return app_path


def install_shortcuts(
    config_path: Path,
    *,
    os_type: OSType,
    desktop_dir: Path | None = None,
    executable: str | None = None,
    dry_run: bool = False,
) -> list[Path]:
    """Create the two Desktop shortcuts with distinct icons: 'PC-Zeit Sync' and 'Regeln pruefen'."""
    resolved_cfg = config_path.expanduser().resolve()
    data_dir = resolved_cfg.parent / "data"
    icons_dir = data_dir / "icons"
    target_desktop = _resolve_desktop_dir(os_type, desktop_dir)
    command = resolve_cli_command(executable)

    sync_label = SYNC_SHORTCUT_NAME
    gaps_label = GAPS_SHORTCUT_NAME

    if os_type == "windows":
        sync_cmd = data_dir / "sync_now.cmd"
        gaps_cmd = data_dir / "review_gaps.cmd"
        sync_icon = icons_dir / "icon_sync.ico"
        gaps_icon = icons_dir / "icon_rules.ico"
        sync_lnk = target_desktop / f"{sync_label}.lnk"
        gaps_lnk = target_desktop / f"{gaps_label}.lnk"
        if not dry_run:
            data_dir.mkdir(parents=True, exist_ok=True)
            target_desktop.mkdir(parents=True, exist_ok=True)
            _copy_shortcut_icon("icon_sync.ico", sync_icon)
            _copy_shortcut_icon("icon_rules.ico", gaps_icon)
            sync_line = subprocess.list2cmdline([*command, "sync", "--config", str(resolved_cfg)])
            gaps_line = subprocess.list2cmdline([*command, "review-gaps", "--config", str(resolved_cfg)])
            sync_cmd.write_text(
                f"@echo off\r\nchcp 65001 >nul\r\n{sync_line}\r\necho.\r\npause\r\n",
                encoding="utf-8",
            )
            gaps_cmd.write_text(
                f"@echo off\r\nchcp 65001 >nul\r\n{gaps_line}\r\nif errorlevel 1 pause\r\n",
                encoding="utf-8",
            )
            for legacy_base in _LEGACY_SHORTCUT_BASENAMES:
                (target_desktop / f"{legacy_base}.lnk").unlink(missing_ok=True)
            if sys.platform == "win32":
                _create_windows_lnk(sync_lnk, sync_cmd, sync_icon)
                _create_windows_lnk(gaps_lnk, gaps_cmd, gaps_icon)
        return [sync_lnk, gaps_lnk]

    if os_type == "macos":
        sync_cmd = data_dir / "sync_now.command"
        gaps_cmd = data_dir / "review_gaps.command"
        sync_app = target_desktop / f"{sync_label}.app"
        gaps_app = target_desktop / f"{gaps_label}.app"
        sync_line = " ".join(shlex.quote(p) for p in [*command, "sync", "--config", str(resolved_cfg)])
        gaps_line = " ".join(shlex.quote(p) for p in [*command, "review-gaps", "--config", str(resolved_cfg)])
        if not dry_run:
            data_dir.mkdir(parents=True, exist_ok=True)
            target_desktop.mkdir(parents=True, exist_ok=True)
            sync_cmd.write_text(
                "#!/usr/bin/env bash\n"
                'export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"\n'
                f"{sync_line}\n"
                'read -r -p "Fertig. Enter zum Schliessen..." _\n',
                encoding="utf-8",
            )
            gaps_cmd.write_text(
                "#!/usr/bin/env bash\n"
                'export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"\n'
                f"{gaps_line}\n",
                encoding="utf-8",
            )
            sync_cmd.chmod(0o755)
            gaps_cmd.chmod(0o755)
            for legacy_base in _LEGACY_SHORTCUT_BASENAMES:
                (target_desktop / f"{legacy_base}.command").unlink(missing_ok=True)
            _create_macos_app_bundle(
                sync_app,
                display_name=sync_label,
                bundle_id="com.activity-tracker.shortcut.sync",
                command_script=sync_cmd,
                icon_asset="icon_sync.icns",
            )
            _create_macos_app_bundle(
                gaps_app,
                display_name=gaps_label,
                bundle_id="com.activity-tracker.shortcut.rules",
                command_script=gaps_cmd,
                icon_asset="icon_rules.icns",
            )
        return [sync_app, gaps_app]

    # Linux (.desktop)
    sync_icon = icons_dir / "icon_sync.png"
    gaps_icon = icons_dir / "icon_rules.png"
    sync_path = target_desktop / "activity-tracker-sync.desktop"
    gaps_path = target_desktop / "activity-tracker-gaps.desktop"
    sync_exec = " ".join(shlex.quote(p) for p in [*command, "sync", "--config", str(resolved_cfg)])
    gaps_exec = " ".join(shlex.quote(p) for p in [*command, "review-gaps", "--config", str(resolved_cfg)])
    if not dry_run:
        target_desktop.mkdir(parents=True, exist_ok=True)
        _copy_shortcut_icon("icon_sync.png", sync_icon)
        _copy_shortcut_icon("icon_rules.png", gaps_icon)
        sync_path.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={sync_label}\n"
            f'Exec=sh -c \'{sync_exec.replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}; printf "\\nEnter zum Schliessen..."; read _\'\n'
            f"Icon={sync_icon}\n"
            "Terminal=true\n"
            "Categories=Utility;\n",
            encoding="utf-8",
        )
        gaps_path.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={gaps_label}\n"
            f"Exec={gaps_exec}\n"
            f"Icon={gaps_icon}\n"
            "Terminal=true\n"
            "Categories=Utility;\n",
            encoding="utf-8",
        )
        sync_path.chmod(0o755)
        gaps_path.chmod(0o755)
    return [sync_path, gaps_path]


SubmitCallback = Callable[[dict[str, object], str], dict[str, object]]


class ReviewGapsServer:
    """Ephemeral loopback-only HTTP server hosting the local gaps editor with CSRF-protected submit."""

    def __init__(
        self,
        report: GapsReport,
        *,
        submit_callback: SubmitCallback | None = None,
        server_portal_url: str | None = None,
        idle_timeout_sec: float = 1800.0,
    ) -> None:
        self.csrf_token = secrets.token_urlsafe(24)
        self._submit_callback = submit_callback
        self._idle_timeout_sec = idle_timeout_sec
        self._shutdown_event = threading.Event()
        self._timer: threading.Timer | None = None
        self._html = render_gaps_editor_html(
            report,
            submit_url="/local-submit" if submit_callback is not None else None,
            close_url="/local-close",
            submit_csrf_token=self.csrf_token,
            server_portal_url=server_portal_url,
        ).encode("utf-8")
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def _send_json(self, status_code: int, body: dict[str, object]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)

            def _check_csrf(self) -> bool:
                token = self.headers.get("X-Local-Token", "")
                return bool(token) and hmac.compare_digest(token, outer.csrf_token)

            def do_GET(self) -> None:  # noqa: N802
                if self.path not in ("/", "/index.html"):
                    self._send_json(404, {"detail": "Not found"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(outer._html)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(outer._html)

            def do_POST(self) -> None:  # noqa: N802
                if not self._check_csrf():
                    self._send_json(403, {"detail": "Ungültiges lokales Sitzungs-Token."})
                    return

                if self.path == "/local-close":
                    self._send_json(200, {"status": "closing"})
                    outer.request_shutdown()
                    return

                if self.path == "/local-submit":
                    if outer._submit_callback is None:
                        self._send_json(400, {"detail": "Kein Server konfiguriert."})
                        return
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        if length <= 0 or length > 2_000_000:
                            raise ValueError("Ungültige Payload-Größe.")
                        raw_body = self.rfile.read(length)
                        parsed = json.loads(raw_body.decode("utf-8"))
                        if not isinstance(parsed, dict):
                            raise ValueError("JSON-Objekt erwartet.")
                        note = str(parsed.get("note", "")).strip()[:300]
                        result = outer._submit_callback(parsed, note)
                    except ValueError as exc:
                        self._send_json(400, {"detail": str(exc)})
                        return
                    except Exception as exc:
                        self._send_json(502, {"detail": str(exc)})
                        return
                    self._send_json(200, {"status": "ok", **result})
                    return

                self._send_json(404, {"detail": "Not found"})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}/"

    def start(self) -> str:
        if self._idle_timeout_sec > 0:
            self._timer = threading.Timer(self._idle_timeout_sec, self.request_shutdown)
            self._timer.daemon = True
            self._timer.start()
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def request_shutdown(self) -> None:
        if not self._shutdown_event.is_set():
            self._shutdown_event.set()
            threading.Thread(target=self._httpd.shutdown, daemon=True).start()

    def wait(self) -> None:
        try:
            while not self._shutdown_event.is_set():
                self._shutdown_event.wait(0.25)
        except KeyboardInterrupt:
            self.request_shutdown()

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._shutdown_event.set()
        try:
            self._httpd.shutdown()
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._httpd.server_close()
