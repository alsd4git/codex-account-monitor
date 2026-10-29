"""Shared helpers for installing systemd user units."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

SystemctlRunner = Callable[..., None]

CODEX_PING_BOT_SERVICE = "codex-ping-bot.service"
CODEX_PING_SERVICE = "codex-ping.service"
CODEX_PING_TIMER = "codex-ping.timer"
CODEX_WEEKLY_WATCH_SERVICE = "codex-weekly-watch.service"
CODEX_WEEKLY_WATCH_TIMER = "codex-weekly-watch.timer"
CODEX_REMOTE_CONTROL_SERVICE = "codex-remote-control.service"
RESET_WATCH_SERVICE = "codex-reset-watch.service"
RESET_WATCH_TIMER = "codex-reset-watch.timer"


def service_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user"


def systemd_quote(value: str) -> str:
    """Quote one systemd.exec argument without relying on shell syntax."""
    if not value.strip():
        raise ValueError("systemd argument must not be empty")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


def systemd_directory(value: str) -> str:
    """Encode an absolute directory for a systemd path setting."""
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("systemd working directory must be absolute")
    return str(path).replace("\\", "\\\\").replace(" ", "\\x20").replace("%", "%%")


def run_systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True)


def install_user_units(
    units: Mapping[str, str],
    enable_unit: str,
    no_start: bool,
    *,
    target_dir: Path | None = None,
    systemctl: SystemctlRunner = run_systemctl,
) -> dict[str, Path]:
    """Write, enable and optionally restart a set of systemd user units."""
    if not units:
        raise ValueError("at least one systemd unit is required")
    if enable_unit not in units:
        raise ValueError("enabled unit must be present in the installed unit set")

    destination = target_dir or service_dir()
    destination.mkdir(parents=True, exist_ok=True)

    installed: dict[str, Path] = {}
    for name, contents in units.items():
        path = destination / name
        path.write_text(contents, encoding="utf-8")
        installed[name] = path

    systemctl("daemon-reload")
    systemctl("enable", enable_unit)
    if not no_start:
        systemctl("restart", enable_unit)

    return installed
