"""Install Codex systemd user services and timers with shared command handling."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from codex_account_monitor import systemd_utils
from codex_account_monitor.installers import install_cron
from codex_account_monitor.paths import PROJECT_ROOT
from codex_account_monitor.systemd_utils import (
    CODEX_PING_BOT_SERVICE,
    CODEX_PING_SERVICE,
    CODEX_PING_TIMER,
    CODEX_REMOTE_CONTROL_SERVICE,
    CODEX_WEEKLY_WATCH_SERVICE,
    CODEX_WEEKLY_WATCH_TIMER,
    RESET_WATCH_SERVICE,
    RESET_WATCH_TIMER,
)


@dataclass(frozen=True)
class Job:
    description: str
    service: str
    module: str | None = None
    arguments: str = ""
    timer: str | None = None
    timer_description: str = ""
    calendars: tuple[str, ...] = ()
    accuracy: str = "1s"
    service_options: tuple[str, ...] = ()
    unit_options: tuple[str, ...] = ()


JOBS = {
    "listener": Job(
        "Codex Ping Telegram bot listener",
        CODEX_PING_BOT_SERVICE,
        module="codex_account_monitor",
        arguments=" --listen",
        service_options=("Restart=on-failure", "RestartSec=10"),
    ),
    "ping": Job(
        "Codex ping report",
        CODEX_PING_SERVICE,
        module="codex_account_monitor",
        arguments=" --scheduled",
        timer=CODEX_PING_TIMER,
        timer_description="Schedule Codex ping reports",
        accuracy="1min",
        service_options=("TimeoutStartSec=2h",),
    ),
    "weekly-watch": Job(
        "Codex weekly reset watcher",
        CODEX_WEEKLY_WATCH_SERVICE,
        module="codex_account_monitor.cli.weekly_watch",
        timer=CODEX_WEEKLY_WATCH_TIMER,
        timer_description="Poll Codex weekly reset",
        calendars=("*-*-* *:00/5:00",),
        accuracy="30s",
        service_options=("TimeoutStartSec=2min",),
    ),
    "reset-watch": Job(
        "Codex earned reset expiry worker (automatic by default)",
        RESET_WATCH_SERVICE,
        module="codex_account_monitor.cli.resets",
        arguments=" tick",
        timer=RESET_WATCH_TIMER,
        timer_description="Check Codex reset deadlines every 30 seconds",
        calendars=("*-*-* *:*:00,30",),
        service_options=("TimeoutStartSec=4min", "UMask=0077"),
    ),
    "remote-control": Job(
        "Codex remote-control",
        CODEX_REMOTE_CONTROL_SERVICE,
        service_options=(
            "Restart=on-failure",
            "RestartSec=10",
            "KillSignal=SIGINT",
            "TimeoutStopSec=20",
        ),
        unit_options=("StartLimitIntervalSec=300", "StartLimitBurst=10"),
    ),
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="job", required=True)
    for name, job in JOBS.items():
        command = commands.add_parser(name, help=job.description, description=job.description)
        command.add_argument("--service-name", default=job.service)
        command.add_argument("--no-start", action="store_true", help="Enable without starting.")
        command.add_argument("--dry-run", action="store_true", help="Print without installing.")
        if job.module:
            command.add_argument("--uv-bin", default=shutil.which("uv") or "uv")
            command.add_argument("--env-file", help="Override the repository .env file.")
        if job.timer:
            command.add_argument("--timer-name", default=job.timer)
        if name == "ping":
            command.add_argument(
                "--time",
                action="append",
                dest="times",
                help="Daily HH:MM schedule; repeat for multiple times. Default: "
                + ", ".join(install_cron.DEFAULT_TIMES),
            )
            command.add_argument("--keep-cron", action="store_true")
    return parser.parse_args(argv)


def build_units(args: argparse.Namespace) -> dict[str, str]:
    """Render a complete unit set and validate all inputs before writing files."""
    job = JOBS[args.job]
    names = [(args.service_name, "service")]
    if job.timer:
        names.append((args.timer_name, "timer"))
    for name, suffix in names:
        if not re.fullmatch(r"[A-Za-z0-9_.@:-]+\." + suffix, name):
            raise ValueError(f"invalid {suffix} unit name: {name!r}")
    calendars = job.calendars
    if args.job == "ping":
        times = args.times or install_cron.DEFAULT_TIMES
        calendars = tuple(
            f"*-*-* {hour:02d}:{minute:02d}:00"
            for hour, minute in (install_cron.parse_time(value) for value in times)
        )
    service = [
        "[Unit]",
        f"Description={job.description}",
        "After=network-online.target",
        "Wants=network-online.target",
        *job.unit_options,
        "",
        "[Service]",
        "Type=oneshot" if job.timer else "Type=simple",
    ]
    if job.module:
        service.extend(
            (
                f"WorkingDirectory={systemd_utils.systemd_directory(str(PROJECT_ROOT))}",
                f"ExecStart={systemd_utils.systemd_quote(args.uv_bin)} run python -m "
                f"{job.module}{job.arguments}",
            )
        )
    else:
        service.append("ExecStart=/bin/bash -lc 'exec codex remote-control --no-daemon'")
    service.extend((*job.service_options, "Environment=PYTHONUNBUFFERED=1"))
    if job.module and args.env_file:
        value = "CODEX_PING_ENV_FILE=" + str(Path(args.env_file).expanduser())
        service.append(f"Environment={systemd_utils.systemd_quote(value)}")
    if not job.timer:
        service.extend(("", "[Install]", "WantedBy=default.target"))
    units = {args.service_name: "\n".join(service) + "\n"}
    if job.timer:
        timer = [
            "[Unit]",
            f"Description={job.timer_description}",
            "",
            "[Timer]",
            *(f"OnCalendar={calendar}" for calendar in calendars),
            "Persistent=true",
            f"AccuracySec={job.accuracy}",
            f"Unit={args.service_name}",
            "",
            "[Install]",
            "WantedBy=timers.target",
        ]
        units[args.timer_name] = "\n".join(timer) + "\n"
    return units


def remove_managed_cron() -> None:
    crontab = install_cron.strip_managed_block(install_cron.current_crontab())
    install_cron.install_crontab(f"{crontab}\n" if crontab else "")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    units = build_units(args)
    if args.dry_run:
        for name, contents in units.items():
            print(f"# {name}\n{contents}", end="")
        return 0
    job = JOBS[args.job]
    enabled = args.timer_name if job.timer else args.service_name
    installed = systemd_utils.install_user_units(
        units, enabled, args.no_start, systemctl=systemd_utils.run_systemctl
    )
    for path in installed.values():
        print(f"Installed {path}")
    if args.job == "ping":
        if not args.keep_cron:
            remove_managed_cron()
        print(
            "Kept the managed cron block." if args.keep_cron else "Removed the managed cron block."
        )
    if args.job == "reset-watch":
        print("Default policy is AUTO. Overrides are managed with codex_resets.py.")
    if args.no_start:
        print(f"Enabled {enabled}; start it with: systemctl --user start {enabled}")
    else:
        print(f"Started {enabled}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"systemd installer failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
