#!/usr/bin/env python3
"""Install the optional Codex weekly-reset watcher systemd user timer."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from codex_account_monitor import systemd_utils
from codex_account_monitor.paths import PROJECT_ROOT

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


service_dir = systemd_utils.service_dir
systemd_quote = systemd_utils.systemd_quote
systemd_directory = systemd_utils.systemd_directory
run_systemctl = systemd_utils.run_systemctl


def unit_text(
    uv_bin: str, service_name: str, timer_name: str, env_file: str | None
) -> tuple[str, str]:
    if not service_name.endswith(".service") or not timer_name.endswith(".timer"):
        raise ValueError("service and timer names must end in .service and .timer")
    project_dir = PROJECT_ROOT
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
ExecStart={systemd_quote(uv_bin)} run python -m codex_account_monitor.cli.weekly_watch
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


def main() -> int:
    args = parse_args()
    service, timer = unit_text(args.uv_bin, args.service_name, args.timer_name, args.env_file)
    if args.dry_run:
        print(f"# {args.service_name}\n{service}\n# {args.timer_name}\n{timer}", end="")
        return 0
    target_dir = service_dir()
    systemd_utils.install_user_units(
        {
            args.service_name: service,
            args.timer_name: timer,
        },
        args.timer_name,
        args.no_start,
        target_dir=target_dir,
        systemctl=run_systemctl,
    )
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
