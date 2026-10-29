#!/usr/bin/env python3
"""Detect Codex weekly resets and trigger one real ping per reset."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from codex_account_monitor import telegram_client
from codex_account_monitor.cli import report
from codex_account_monitor.codex_status import (
    build_account_snapshot,
    call_codex_app_server,
    resolve_codex_binary_with_warning,
)

APP_NAME = "codex_ping_report"
WATCH_LOCK_NAME = "codex-weekly-watch"
RESET_AT_CHANGE_THRESHOLD_SECONDS = 60
RESET_USAGE_BEFORE_PERCENT = 5.0
RESET_USAGE_AFTER_PERCENT = 1.0


def default_state_file() -> Path:
    state_dir = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return state_dir / APP_NAME / "weekly-reset.json"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shell", default=os.environ.get("CODEX_PING_SHELL", "bash"))
    parser.add_argument(
        "--command", default=os.environ.get("CODEX_PING_COMMAND", report.DEFAULT_COMMAND)
    )
    parser.add_argument(
        "--command-timeout",
        type=int,
        default=int(os.environ.get("CODEX_PING_TIMEOUT", report.DEFAULT_COMMAND_TIMEOUT)),
    )
    parser.add_argument(
        "--rpc-timeout",
        type=int,
        default=int(os.environ.get("CODEX_RPC_TIMEOUT", report.DEFAULT_RPC_TIMEOUT)),
    )
    parser.add_argument(
        "--reset-credits-timeout",
        type=int,
        default=int(
            os.environ.get("CODEX_RESET_CREDITS_TIMEOUT", report.DEFAULT_RESET_CREDITS_TIMEOUT)
        ),
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=Path(
            os.environ.get("CODEX_WEEKLY_WATCH_STATE", str(default_state_file()))
        ).expanduser(),
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Inspect without changing state or sending a ping."
    )
    parser.add_argument(
        "--keep-log",
        action="store_true",
        default=report.parse_env_bool(os.environ.get("CODEX_PING_KEEP_LOG", "")),
    )
    parser.add_argument(
        "--log-retention-days",
        type=report.non_negative_int,
        default=report.non_negative_int(
            os.environ.get("CODEX_PING_LOG_RETENTION_DAYS", str(report.DEFAULT_LOG_RETENTION_DAYS))
        ),
    )
    parser.add_argument(
        "--report-format",
        choices=("minimal", "full"),
        default=os.environ.get("CODEX_PING_REPORT_FORMAT", report.DEFAULT_REPORT_FORMAT),
    )
    parser.add_argument("--telegram-chat-id", default=os.environ.get("TELEGRAM_CHAT_ID", ""))
    return parser.parse_args()


def load_state(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def acquire_watch_lock() -> int:
    runtime_dir = Path(os.environ.get("XDG_RUNTIME_DIR", tempfile.gettempdir()))
    runtime_dir.mkdir(parents=True, exist_ok=True)
    path = runtime_dir / f"{WATCH_LOCK_NAME}-{os.getuid()}.lock"
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        raise RuntimeError(f"another weekly watcher is already running: {path}")
    return descriptor


def release_watch_lock(descriptor: int) -> None:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def weekly_window(snapshot: Any) -> Any | None:
    for window in (
        getattr(snapshot, "secondary", None),
        getattr(snapshot, "primary", None),
    ):
        if getattr(window, "label", None) == "weekly":
            return window
    return None


def weekly_reset_at(snapshot: Any) -> int | None:
    return getattr(weekly_window(snapshot), "reset_at", None)


def weekly_used_percent(snapshot: Any) -> float | None:
    return getattr(weekly_window(snapshot), "used_percent", None)


def reset_detection_reason(
    previous_reset_at: int | None,
    current_reset_at: int | None,
    previous_used_percent: float | None,
    current_used_percent: float | None,
) -> str | None:
    if previous_reset_at is None or current_reset_at is None:
        return None

    reset_at_delta = current_reset_at - previous_reset_at
    if reset_at_delta >= RESET_AT_CHANGE_THRESHOLD_SECONDS:
        return "reset_at_advanced"
    if reset_at_delta <= -RESET_AT_CHANGE_THRESHOLD_SECONDS:
        return "reset_at_moved_earlier"

    if (
        previous_used_percent is not None
        and current_used_percent is not None
        and previous_used_percent >= RESET_USAGE_BEFORE_PERCENT
        and current_used_percent <= RESET_USAGE_AFTER_PERCENT
    ):
        return "weekly_usage_dropped"
    return None


def ping_args(args: argparse.Namespace, codex_bin: str) -> argparse.Namespace:
    return SimpleNamespace(
        command=args.command,
        shell=args.shell,
        command_timeout=args.command_timeout,
        rpc_timeout=args.rpc_timeout,
        reset_credits_timeout=args.reset_credits_timeout,
        keep_log=args.keep_log,
        log_retention_days=args.log_retention_days,
        telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=args.telegram_chat_id,
        primary_warn_percent=float(
            os.environ.get("CODEX_PRIMARY_WARN_PERCENT", report.DEFAULT_PRIMARY_WARN_PERCENT)
        ),
        weekly_warn_percent=float(
            os.environ.get("CODEX_WEEKLY_WARN_PERCENT", report.DEFAULT_WEEKLY_WARN_PERCENT)
        ),
        reset_credit_warn_days=float(
            os.environ.get("CODEX_RESET_CREDIT_WARN_DAYS", report.DEFAULT_RESET_CREDIT_WARN_DAYS)
        ),
        codex_bin=codex_bin,
    )


def run_once(args: argparse.Namespace) -> int:
    descriptor = acquire_watch_lock()
    try:
        codex_bin, binary_warning = resolve_codex_binary_with_warning(args.shell)
        if binary_warning:
            print(f"Warning: {binary_warning}", file=sys.stderr)
        snapshot = build_account_snapshot(call_codex_app_server(args.rpc_timeout, codex_bin))
        current_reset_at = weekly_reset_at(snapshot)
        current_used_percent = weekly_used_percent(snapshot)
        now = int(time.time())
        state = load_state(args.state_file)
        previous_reset_at = (
            state.get("last_reset_at") if isinstance(state.get("last_reset_at"), int) else None
        )
        previous_used_percent = state.get("last_weekly_used_percent")
        if not isinstance(previous_used_percent, (int, float)):
            previous_used_percent = None
        else:
            previous_used_percent = float(previous_used_percent)

        if current_reset_at is None:
            print("Weekly reset unavailable; state unchanged.")
            return 1
        if previous_reset_at is None:
            if not args.dry_run:
                state.update(
                    {
                        "last_reset_at": current_reset_at,
                        "last_weekly_used_percent": current_used_percent,
                        "last_checked_at": now,
                        "last_event": "initialized",
                    }
                )
                save_state(args.state_file, state)
            print(f"Weekly watcher initialized at reset {current_reset_at}.")
            return 0

        detection_reason = reset_detection_reason(
            previous_reset_at,
            current_reset_at,
            previous_used_percent,
            current_used_percent,
        )
        print(
            f"Weekly reset: previous={previous_reset_at} current={current_reset_at} "
            f"detected={detection_reason or False}"
        )
        if detection_reason is None:
            if not args.dry_run:
                state.update(
                    {
                        "last_reset_at": current_reset_at,
                        "last_weekly_used_percent": current_used_percent,
                        "last_checked_at": now,
                        "last_event": "checked_no_reset",
                    }
                )
                save_state(args.state_file, state)
            return 0
        if args.dry_run:
            print(f"Would run weekly reset ping: {detection_reason}.")
            return 0

        report_args = ping_args(args, codex_bin)
        state.update(
            {
                "last_checked_at": now,
                "last_event": "ping_attempted",
                "last_attempted_reset_at": current_reset_at,
                "last_ping_attempt_at": now,
                "last_ping_exit_code": None,
            }
        )
        save_state(args.state_file, state)
        print(f"Weekly reset detected ({detection_reason}); running Codex ping.")
        result = report.run_report(report_args, status_only=False, report_format=args.report_format)
        try:
            finished_at = int(time.time())
            state.update(
                {
                    "last_checked_at": finished_at,
                    "last_event": "ping_succeeded" if result.exit_code == 0 else "ping_failed",
                    "last_ping_exit_code": result.exit_code,
                    "last_ping_finished_at": finished_at,
                    "last_ping_window_transition": result.window_transition,
                }
            )
            if result.exit_code == 0:
                state.update(
                    {
                        "last_reset_at": current_reset_at,
                        "last_weekly_used_percent": current_used_percent,
                        "last_ping_success_at": finished_at,
                    }
                )
            save_state(args.state_file, state)
            if report_args.telegram_token and report_args.telegram_chat_id:
                telegram_client.send_report(
                    report_args.telegram_token,
                    report_args.telegram_chat_id,
                    result.summary,
                    result.log_path,
                    args.report_format,
                )
            print(result.summary)
        finally:
            report.finalize_log(result.log_path, args.keep_log, args.log_retention_days)
        return result.exit_code
    finally:
        release_watch_lock(descriptor)


def main() -> int:
    report.load_local_env()
    args = parse_args()
    try:
        return run_once(args)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"codex_weekly_watch failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
