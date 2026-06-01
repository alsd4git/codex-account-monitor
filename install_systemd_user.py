#!/usr/bin/env python3
"""Install the Telegram listener as a systemd user service."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

SERVICE_NAME = "codex-ping-bot.service"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--uv-bin",
        default=shutil.which("uv") or "/usr/bin/env uv",
        help="uv executable used by systemd. Default: first uv on PATH.",
    )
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


def unit_text(uv_bin: str) -> str:
    project_dir = Path(__file__).resolve().parent
    script_path = project_dir / "codex_ping_report.py"
    return f"""[Unit]
Description=Codex Ping Telegram bot listener
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={project_dir}
ExecStart={uv_bin} run --script {script_path} --listen
Restart=on-failure
RestartSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
"""


def run_systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True)


def main() -> int:
    args = parse_args()
    contents = unit_text(args.uv_bin)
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
        print(f"Enabled {args.service_name}; start it with: systemctl --user start {args.service_name}")
    else:
        print(f"Started {args.service_name}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"install_systemd_user failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
