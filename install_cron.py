#!/usr/bin/env python3
"""Install the codex_ping cron block for the current user."""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

BEGIN_MARKER = "# BEGIN codex_ping managed block"
END_MARKER = "# END codex_ping managed block"
DEFAULT_TIMES = ("08:00", "13:05", "18:10")
DEFAULT_LOG_PATH = "/tmp/codex_ping.cron.log"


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
        help="uv executable used by cron. Default: first uv on PATH.",
    )
    parser.add_argument(
        "--log-path",
        default=DEFAULT_LOG_PATH,
        help="Cron output log path. Default: %(default)s",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Optional env file exposed as CODEX_PING_ENV_FILE.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resulting crontab without installing it.",
    )
    parser.add_argument(
        "--remove",
        action="store_true",
        help="Remove only the managed codex_ping block.",
    )
    return parser.parse_args()


def parse_time(value: str) -> tuple[int, int]:
    try:
        hour_text, minute_text = value.split(":", 1)
        hour = int(hour_text)
        minute = int(minute_text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid time {value!r}; expected HH:MM") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise argparse.ArgumentTypeError(f"Invalid time {value!r}; expected HH:MM")
    return hour, minute


def current_crontab() -> str:
    proc = subprocess.run(
        ["crontab", "-l"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode == 0:
        return proc.stdout
    if "no crontab" in proc.stderr.lower():
        return ""
    raise RuntimeError(proc.stderr.strip() or "Unable to read current crontab")


def strip_managed_block(crontab: str) -> str:
    lines = crontab.splitlines()
    kept = []
    in_block = False
    for line in lines:
        if line.strip() == BEGIN_MARKER:
            in_block = True
            continue
        if line.strip() == END_MARKER:
            in_block = False
            continue
        if line.strip().startswith("# codex_ping daily at "):
            continue
        if "codex_ping_report.py" in line and "codex_ping.cron.log" in line:
            continue
        if not in_block:
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept)


def shell_command(value: str) -> str:
    """Quote the uv executable path for use by a shell."""
    if not value.strip():
        raise argparse.ArgumentTypeError("--uv-bin must not be empty")
    return shlex.quote(value)


def cron_escape(command: str) -> str:
    """Escape characters interpreted by cron before invoking the shell."""
    return command.replace("%", r"\%")


def build_block(times: list[str], uv_bin: str, log_path: str, env_file: str | None = None) -> str:
    project_dir = Path(__file__).resolve().parent
    script_path = project_dir / "codex_ping_report.py"
    environment = ""
    if env_file:
        environment = f"CODEX_PING_ENV_FILE={shlex.quote(str(Path(env_file).expanduser()))} "
    command = (
        f"cd {shlex.quote(str(project_dir))} && "
        f"{environment}{shell_command(uv_bin)} run {shlex.quote(str(script_path))} "
        f">> {shlex.quote(str(Path(log_path).expanduser()))} 2>&1"
    )

    lines = [BEGIN_MARKER]
    for value in times:
        hour, minute = parse_time(value)
        lines.append(f"{minute} {hour} * * * {cron_escape(command)}")
    lines.append(END_MARKER)
    return "\n".join(lines)


def install_crontab(contents: str) -> None:
    subprocess.run(
        ["crontab", "-"],
        input=contents,
        text=True,
        encoding="utf-8",
        check=True,
    )


def main() -> int:
    args = parse_args()
    crontab = strip_managed_block(current_crontab())
    if args.remove:
        next_crontab = f"{crontab}\n" if crontab else ""
        if args.dry_run:
            print(next_crontab, end="")
            return 0
        install_crontab(next_crontab)
        print("Removed codex_ping cron block.")
        return 0

    times = args.times or list(DEFAULT_TIMES)
    block = build_block(times, args.uv_bin, args.log_path, args.env_file)
    next_crontab = f"{crontab}\n\n{block}\n" if crontab else f"{block}\n"

    if args.dry_run:
        print(next_crontab, end="")
        return 0

    install_crontab(next_crontab)
    print("Installed codex_ping cron block:")
    print(block)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (
        OSError,
        RuntimeError,
        subprocess.CalledProcessError,
        argparse.ArgumentTypeError,
    ) as exc:
        print(f"install_cron failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
