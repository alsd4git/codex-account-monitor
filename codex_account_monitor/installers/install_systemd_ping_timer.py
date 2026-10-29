#!/usr/bin/env python3
"""Install the daily Codex ping systemd user timer."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from codex_account_monitor import systemd_utils
from codex_account_monitor.installers import install_cron
from codex_account_monitor.paths import PROJECT_ROOT

SERVICE_NAME = "codex-ping.service"
TIMER_NAME = "codex-ping.timer"
DEFAULT_TIMES = ("08:00", "13:05", "18:10")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--time",
        action="append",
        dest="times",
        default=None,
        help="Daily HH:MM schedule. Can be passed multiple times. Default: 08:00, 13:05, and 18:10.",
    )
    parser.add_argument(
        "--uv-bin",
        default=shutil.which("uv") or "uv",
        help="uv executable used by systemd. Default: first uv on PATH.",
    )
    parser.add_argument(
        "--service-name",
        default=SERVICE_NAME,
        help="systemd service name. Default: %(default)s",
    )
    parser.add_argument(
        "--timer-name",
        default=TIMER_NAME,
        help="systemd timer name. Default: %(default)s",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Optional env file exposed as CODEX_PING_ENV_FILE.",
    )
    parser.add_argument(
        "--keep-cron",
        action="store_true",
        help="Keep the legacy managed cron block after installing the timer.",
    )
    parser.add_argument(
        "--no-start",
        action="store_true",
        help="Install and enable the timer without starting/restarting it.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the generated units without installing them.",
    )
    return parser.parse_args()


def parse_time(value: str) -> tuple[int, int]:
    return install_cron.parse_time(value)


systemd_quote = systemd_utils.systemd_quote
systemd_directory = systemd_utils.systemd_directory
service_dir = systemd_utils.service_dir
run_systemctl = systemd_utils.run_systemctl


def unit_text(
    uv_bin: str, service_name: str, timer_name: str, times: list[str], env_file: str | None
) -> tuple[str, str]:
    if not service_name.endswith(".service") or not timer_name.endswith(".timer"):
        raise ValueError("service and timer names must end in .service and .timer")
    project_dir = PROJECT_ROOT
    calendar_entries = []
    for value in times:
        hour, minute = parse_time(value)
        calendar_entries.append(f"OnCalendar=*-*-* {hour:02d}:{minute:02d}:00")
    calendar_text = "\n".join(calendar_entries)
    environment = ""
    if env_file:
        environment = (
            f"Environment={systemd_quote(f'CODEX_PING_ENV_FILE={Path(env_file).expanduser()}')}\n"
        )
    service = f"""[Unit]
Description=Codex ping report
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory={systemd_directory(str(project_dir))}
ExecStart={systemd_quote(uv_bin)} run python -m codex_account_monitor --scheduled
TimeoutStartSec=2h
Environment=PYTHONUNBUFFERED=1
{environment}"""
    timer = f"""[Unit]
Description=Schedule Codex ping reports

[Timer]
{calendar_text}
Persistent=true
AccuracySec=1min
Unit={service_name}

[Install]
WantedBy=timers.target
"""
    return service, timer


def remove_managed_cron() -> None:
    crontab = install_cron.strip_managed_block(install_cron.current_crontab())
    install_cron.install_crontab(f"{crontab}\n" if crontab else "")


def main() -> int:
    args = parse_args()
    times = args.times or list(DEFAULT_TIMES)
    service, timer = unit_text(
        args.uv_bin, args.service_name, args.timer_name, times, args.env_file
    )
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
    if not args.keep_cron:
        remove_managed_cron()

    print(f"Installed {target_dir / args.service_name}")
    print(f"Installed {target_dir / args.timer_name}")
    if args.keep_cron:
        print("Kept the managed cron block.")
    else:
        print("Removed the managed cron block.")
    if args.no_start:
        print(f"Enabled {args.timer_name}; start it with: systemctl --user start {args.timer_name}")
    else:
        print(f"Started {args.timer_name}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"install_systemd_ping_timer failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
