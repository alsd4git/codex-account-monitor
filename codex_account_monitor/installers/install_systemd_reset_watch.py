#!/usr/bin/env python3
"""Install the reset-expiry worker. Default policy AUTO may consume earned resets."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from codex_account_monitor import systemd_utils
from codex_account_monitor.paths import PROJECT_ROOT
from codex_account_monitor.reset_policy import RESET_WATCH_SERVICE as SERVICE_NAME
from codex_account_monitor.reset_policy import RESET_WATCH_TIMER as TIMER_NAME


def unit_text(uv_bin: str, env_file: str | None = None) -> tuple[str, str]:
    project = PROJECT_ROOT
    quote = systemd_utils.systemd_quote
    env = (
        f"Environment={quote('CODEX_PING_ENV_FILE=' + str(Path(env_file).expanduser()))}\n"
        if env_file
        else ""
    )
    service = f"""[Unit]
Description=Codex earned reset expiry worker (automatic by default)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory={systemd_utils.systemd_directory(str(project))}
ExecStart={quote(uv_bin)} run python -m codex_account_monitor.cli.resets tick
TimeoutStartSec=4min
UMask=0077
Environment=PYTHONUNBUFFERED=1
{env}"""
    timer = f"""[Unit]
Description=Check Codex reset deadlines every 30 seconds

[Timer]
OnCalendar=*-*-* *:*:00,30
AccuracySec=1s
Persistent=true
Unit={SERVICE_NAME}

[Install]
WantedBy=timers.target
"""
    return service, timer


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uv-bin", default=shutil.which("uv") or "uv")
    parser.add_argument("--env-file")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-start", action="store_true")
    args = parser.parse_args()
    service, timer = unit_text(args.uv_bin, args.env_file)
    if args.dry_run:
        print(f"# {SERVICE_NAME}\n{service}\n# {TIMER_NAME}\n{timer}", end="")
        return 0
    systemd_utils.install_user_units(
        {SERVICE_NAME: service, TIMER_NAME: timer}, TIMER_NAME, args.no_start
    )
    print(
        f"Installed {TIMER_NAME}; default policy is AUTO. Overrides are managed with codex_resets.py."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"install_systemd_reset_watch failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
