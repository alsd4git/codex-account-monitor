#!/usr/bin/env python3
"""Install codex remote-control as a systemd user service."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

SERVICE_NAME = "codex-remote-control.service"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--service-name",
        default=SERVICE_NAME,
        help="systemd user service name. Default: %(default)s",
    )
    parser.add_argument(
        "--no-start",
        action="store_true",
        help="Install and enable the service without starting/restarting it.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the generated unit without installing it.",
    )
    return parser.parse_args()


def service_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user"


def unit_text() -> str:
    return """[Unit]
Description=Codex remote-control
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=10

[Service]
Type=simple
ExecStart=/bin/bash -lc 'exec codex remote-control'
Restart=on-failure
RestartSec=10
KillSignal=SIGINT
TimeoutStopSec=20
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
"""


def run_systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True)


def main() -> int:
    args = parse_args()
    contents = unit_text()
    if args.dry_run:
        print(contents, end="")
        return 0

    target_dir = service_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / args.service_name
    target_path.write_text(contents, encoding="utf-8")

    run_systemctl("daemon-reload")
    run_systemctl("enable", args.service_name)
    if not args.no_start:
        run_systemctl("restart", args.service_name)

    print(f"Installed {target_path}")
    if args.no_start:
        print(
            f"Enabled {args.service_name}; start it with: systemctl --user start {args.service_name}"
        )
    else:
        print(f"Started {args.service_name}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"install_codex_remote_control_systemd_user failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
