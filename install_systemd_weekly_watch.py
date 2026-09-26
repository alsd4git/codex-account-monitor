#!/usr/bin/env python3
"""Install the optional Codex weekly-reset watcher systemd user timer."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

SERVICE_NAME = "codex-weekly-watch.service"
TIMER_NAME = "codex-weekly-watch.timer"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uv-bin", default=shutil.which("uv") or "uv")
    parser.add_argument("--service-name", default=SERVICE_NAME)
    parser.add_argument("--timer-name", default=TIMER_NAME)
    parser.add_argument("--env-file", default=None)
    parser.add_argument("--no-start", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def service_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user"


def systemd_quote(value: str) -> str:
    if not value.strip():
        raise ValueError("systemd argument must not be empty")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


def systemd_directory(value: str) -> str:
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("systemd working directory must be absolute")
    return str(path).replace("\\", "\\\\").replace(" ", "\\x20").replace("%", "%%")


def unit_text(
    uv_bin: str, service_name: str, timer_name: str, env_file: str | None
) -> tuple[str, str]:
    if not service_name.endswith(".service") or not timer_name.endswith(".timer"):
        raise ValueError("service and timer names must end in .service and .timer")
    project_dir = Path(__file__).resolve().parent
    script_path = project_dir / "codex_weekly_watch.py"
    environment = ""
    if env_file:
        environment = (
            f"Environment={systemd_quote(f'CODEX_PING_ENV_FILE={Path(env_file).expanduser()}')}\n"
        )
    service = f"""[Unit]
Description=Codex weekly reset watcher
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory={systemd_directory(str(project_dir))}
ExecStart={systemd_quote(uv_bin)} run {systemd_quote(str(script_path))}
TimeoutStartSec=2min
Environment=PYTHONUNBUFFERED=1
{environment}"""
    timer = f"""[Unit]
Description=Poll Codex weekly reset

[Timer]
OnCalendar=*-*-* *:00/5:00
Persistent=true
AccuracySec=30s
Unit={service_name}

[Install]
WantedBy=timers.target
"""
    return service, timer


def run_systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True)


def main() -> int:
    args = parse_args()
    service, timer = unit_text(args.uv_bin, args.service_name, args.timer_name, args.env_file)
    if args.dry_run:
        print(f"# {args.service_name}\n{service}\n# {args.timer_name}\n{timer}", end="")
        return 0
    target_dir = service_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / args.service_name).write_text(service, encoding="utf-8")
    (target_dir / args.timer_name).write_text(timer, encoding="utf-8")
    run_systemctl("daemon-reload")
    run_systemctl("enable", args.timer_name)
    if not args.no_start:
        run_systemctl("restart", args.timer_name)
    print(f"Installed {target_dir / args.service_name}")
    print(f"Installed {target_dir / args.timer_name}")
    print(f"{'Enabled' if args.no_start else 'Started'} {args.timer_name}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"install_systemd_weekly_watch failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
