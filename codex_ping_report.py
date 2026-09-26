#!/usr/bin/env python3
"""Run `codex_ping`, capture a full log, and ship a recap to Telegram.

This script is intentionally stdlib-only so it can run from cron without a
virtualenv. It assumes the Codex CLI is installed locally and that the current
user is already logged in.

Environment variables:
  TELEGRAM_BOT_TOKEN   Telegram bot token used to post the recap/log.
  TELEGRAM_CHAT_ID     Target chat id (for example a private chat id or group id).
  TELEGRAM_ALLOWED_USER_IDS  Comma-separated or JSON list of Telegram user ids allowed to use --listen.
  TELEGRAM_ALLOWED_CHAT_IDS  Comma-separated or JSON list of chat ids allowed to use --listen.
  CODEX_PING_COMMAND   Shell command to run (default: low-cost Codex ping).
  CODEX_PING_SHELL     Shell binary used for the command (default: "bash").
  CODEX_PING_TIMEOUT   Seconds to allow the command to run (default: 7200).
  CODEX_RPC_TIMEOUT    Seconds to allow Codex RPC inspection (default: 20).
  CODEX_RESET_CREDITS_TIMEOUT  Seconds to allow Codex reset-credit inspection (default: 20).
  CODEX_PING_REPORT_FORMAT  Telegram/report verbosity: "minimal" or "full" (default: "minimal").
  CODEX_PING_KEEP_LOG  Keep temporary logs after delivery when truthy (default: false).
  CODEX_PING_LOG_RETENTION_DAYS  Retained temporary log lifetime in days; 0 disables cleanup (default: 14).
  CODEX_PRIMARY_WARN_PERCENT  Warn when the 5h window reaches this usage percent (default: 90).
  CODEX_WEEKLY_WARN_PERCENT   Warn when the weekly window reaches this usage percent (default: 95).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import signal
import shlex
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib import error

from telegram_bot_core import (
    TelegramAccessPolicy,
    TelegramConfigurationError,
    parse_telegram_command,
)

import report_format as report_formatter
import telegram_client
from codex_status import (
    CodexAccountSnapshot,
    add_reset_credits,
    build_account_snapshot,
    call_codex_app_server,
    resolve_codex_binary_with_warning,
)

APP_NAME = "codex_ping_report"
DEFAULT_COMMAND = (
    "codex exec --ephemeral --skip-git-repo-check --ignore-user-config "
    "--model gpt-6-luna -C /tmp -c 'model_reasoning_effort=\"low\"' ping"
)
DEFAULT_SHELL = "bash"
DEFAULT_COMMAND_TIMEOUT = 2 * 60 * 60
DEFAULT_RPC_TIMEOUT = 20
DEFAULT_RESET_CREDITS_TIMEOUT = 20
DEFAULT_REPORT_FORMAT = "minimal"
DEFAULT_PRIMARY_WARN_PERCENT = 90.0
DEFAULT_WEEKLY_WARN_PERCENT = 95.0
DEFAULT_RESET_CREDIT_WARN_DAYS = 7.0
DEFAULT_LOG_RETENTION_DAYS = 14
DEFAULT_ENV_FILE = Path(__file__).resolve().with_name(".env")
DEFAULT_TELEGRAM_POLL_TIMEOUT = 30
CODEX_REMOTE_CONTROL_SERVICE = "codex-remote-control.service"
CODEX_PING_BOT_SERVICE = "codex-ping-bot.service"
CODEX_PING_TIMER = "codex-ping.timer"
LISTENER_LOCK_BASENAME = "codex-ping-bot"
PING_LOCK_BASENAME = "codex-ping-execution"
FAILURE_STATE_FILENAME = "scheduled-failures.json"


@dataclass(frozen=True)
class TelegramCommandSpec:
    name: str
    description: str
    usage: str


TELEGRAM_COMMAND_SPECS = (
    TelegramCommandSpec("status", "Legge login, crediti e limiti", "/status [full]"),
    TelegramCommandSpec("credits", "Legge crediti e reset manuali", "/credits [full]"),
    TelegramCommandSpec("ping", "Esegue il ping Codex", "/ping [full]"),
    TelegramCommandSpec("services", "Mostra servizi e diagnostica", "/services [diag]"),
    TelegramCommandSpec("remote", "Gestisce Codex remote-control", "/remote [status|restart]"),
    TelegramCommandSpec("help", "Mostra la guida ai comandi", "/help"),
)

TELEGRAM_COMMANDS = tuple(
    {"command": spec.name, "description": spec.description} for spec in TELEGRAM_COMMAND_SPECS
)

TELEGRAM_COMMAND_ALIASES: dict[str, tuple[str, tuple[str, ...]]] = {
    "start": ("help", ()),
    "limits": ("status", ()),
    "fullstatus": ("status", ("full",)),
    "crediti": ("credits", ()),
    "fullresetcredits": ("credits", ("legacy-reset",)),
    "resetcredits": ("credits", ("legacy-reset",)),
    "fullping": ("ping", ("full",)),
    "diagnostics": ("services", ("diag",)),
    "diagnostica": ("services", ("diag",)),
    "healthremote": ("remote", ("status",)),
    "restartremote": ("remote", ("restart",)),
    "restartcodex": ("remote", ("restart",)),
}


class ListenerAlreadyRunningError(RuntimeError):
    """Raised when another listener process holds the Telegram update lock."""


class PingAlreadyRunningError(RuntimeError):
    """Raised when another process is currently executing the Codex ping."""


def non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a non-negative integer") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("expected a non-negative integer")
    return parsed


@dataclass(frozen=True)
class CommandRun:
    command: str
    shell: str
    returncode: int
    stdout: str
    stderr: str
    log_path: Path
    started_at: datetime
    finished_at: datetime


@dataclass(frozen=True)
class ReportResult:
    summary: str
    log_path: Path
    exit_code: int
    run: CommandRun
    snapshot: Any
    alerts: list[str]
    before_snapshot: Any = None
    window_transition: str = "unavailable"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--command",
        default=os.environ.get("CODEX_PING_COMMAND", DEFAULT_COMMAND),
        help="Shell command to run. Default: %(default)s",
    )
    parser.add_argument(
        "--shell",
        default=os.environ.get("CODEX_PING_SHELL", DEFAULT_SHELL),
        help="Shell binary used to run the command. Default: %(default)s",
    )
    parser.add_argument(
        "--command-timeout",
        type=int,
        default=int(os.environ.get("CODEX_PING_TIMEOUT", DEFAULT_COMMAND_TIMEOUT)),
        help="Max seconds to wait for the command. Default: %(default)s",
    )
    parser.add_argument(
        "--rpc-timeout",
        type=int,
        default=int(os.environ.get("CODEX_RPC_TIMEOUT", DEFAULT_RPC_TIMEOUT)),
        help="Max seconds to wait for Codex app-server. Default: %(default)s",
    )
    parser.add_argument(
        "--reset-credits-timeout",
        type=int,
        default=int(os.environ.get("CODEX_RESET_CREDITS_TIMEOUT", DEFAULT_RESET_CREDITS_TIMEOUT)),
        help="Max seconds to wait for Codex reset-credit lookup. Default: %(default)s",
    )
    parser.add_argument(
        "--keep-log",
        action="store_true",
        default=parse_env_bool(os.environ.get("CODEX_PING_KEEP_LOG", ""), False),
        help="Keep the temporary log file on disk after upload.",
    )
    parser.add_argument(
        "--log-retention-days",
        type=non_negative_int,
        default=non_negative_int(
            os.environ.get("CODEX_PING_LOG_RETENTION_DAYS", str(DEFAULT_LOG_RETENTION_DAYS))
        ),
        help="Delete retained temporary logs older than this many days; 0 disables cleanup. Default: %(default)s",
    )
    parser.add_argument(
        "--telegram-chat-id",
        default=os.environ.get("TELEGRAM_CHAT_ID", ""),
        help="Telegram chat id. Default: TELEGRAM_CHAT_ID",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Do everything except sending Telegram messages.",
    )
    parser.add_argument(
        "--listen",
        action="store_true",
        help="Listen for Telegram bot commands instead of running a one-shot report.",
    )
    parser.add_argument(
        "--listen-once",
        action="store_true",
        help="Poll Telegram once and exit. Useful for smoke tests.",
    )
    parser.add_argument(
        "--sync-telegram-commands",
        action="store_true",
        help="Register the supported command menu with Telegram and exit.",
    )
    parser.add_argument(
        "--telegram-poll-timeout",
        type=int,
        default=int(os.environ.get("TELEGRAM_POLL_TIMEOUT", DEFAULT_TELEGRAM_POLL_TIMEOUT)),
        help="Telegram getUpdates long-poll timeout in seconds. Default: %(default)s",
    )
    parser.add_argument(
        "--telegram-allowed-user-ids",
        default=os.environ.get("TELEGRAM_ALLOWED_USER_IDS", ""),
        help="Comma-separated or JSON list of Telegram user ids allowed to use --listen.",
    )
    parser.add_argument(
        "--telegram-allowed-chat-ids",
        default=os.environ.get("TELEGRAM_ALLOWED_CHAT_IDS", ""),
        help="Comma-separated or JSON list of Telegram chat ids allowed to use --listen.",
    )
    parser.add_argument(
        "--telegram-replay-updates",
        action="store_true",
        help="Process pending Telegram updates on listener start instead of skipping old messages.",
    )
    parser.add_argument(
        "--status-only",
        action="store_true",
        help="Read auth, credits, and limits without running the Codex ping command.",
    )
    parser.add_argument(
        "--scheduled",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--report-format",
        choices=("minimal", "full"),
        default=os.environ.get("CODEX_PING_REPORT_FORMAT", DEFAULT_REPORT_FORMAT),
        help="Telegram/stdout verbosity. Default: %(default)s",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print a machine-readable JSON report instead of text.",
    )
    parser.add_argument(
        "--primary-warn-percent",
        type=float,
        default=float(os.environ.get("CODEX_PRIMARY_WARN_PERCENT", DEFAULT_PRIMARY_WARN_PERCENT)),
        help="Warn when the 5h usage reaches this percent. Default: %(default)s",
    )
    parser.add_argument(
        "--weekly-warn-percent",
        type=float,
        default=float(os.environ.get("CODEX_WEEKLY_WARN_PERCENT", DEFAULT_WEEKLY_WARN_PERCENT)),
        help="Warn when the weekly usage reaches this percent. Default: %(default)s",
    )
    parser.add_argument(
        "--reset-credit-warn-days",
        type=float,
        default=float(
            os.environ.get("CODEX_RESET_CREDIT_WARN_DAYS", DEFAULT_RESET_CREDIT_WARN_DAYS)
        ),
        help="Warn when an available manual reset expires within this many days. Use 0 to disable. Default: %(default)s",
    )
    parser.set_defaults(telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""))
    return parser.parse_args()


def _strip_env_comment(value: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    chars = []
    for char in value:
        if escaped:
            chars.append(char)
            escaped = False
            continue
        if char == "\\" and in_double:
            escaped = True
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            continue
        if char == "#" and not in_single and not in_double:
            break
        chars.append(char)
    return "".join(chars).strip()


def _parse_env_value(raw_value: str) -> str:
    value = raw_value.strip()
    if not value:
        return ""
    if value[0] == value[-1] and value[0] in {'"', "'"}:
        body = value[1:-1]
        if value[0] == '"':
            return bytes(body, "utf-8").decode("unicode_escape")
        return body
    return _strip_env_comment(value)


def parse_env_bool(raw_value: str, default: bool = False) -> bool:
    value = raw_value.strip().lower()
    if not value:
        return default
    if value in {"1", "true", "yes", "y", "on"}:
        return True
    if value in {"0", "false", "no", "n", "off"}:
        return False
    return default


def load_env_file(path: Path, override: bool = False) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        if not override and key in os.environ:
            continue
        os.environ[key] = _parse_env_value(raw_value)


def load_local_env() -> None:
    env_file = Path(os.environ.get("CODEX_PING_ENV_FILE", str(DEFAULT_ENV_FILE)))
    load_env_file(env_file, override=False)


def line_prefix(text: str) -> str:
    return text if text.endswith("\n") else f"{text}\n"


def timeout_output_text(value: str | bytes | None) -> str:
    """Normalize TimeoutExpired output, which may be bytes even in text mode."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def primary_window_transition(before: Any, after: Any) -> str:
    """Classify the observable 5h window change without guessing backend state."""
    before_window = getattr(before, "primary", None)
    after_window = getattr(after, "primary", None)
    if before_window is None and after_window is None:
        return "unavailable"
    if before_window is None:
        return "opened"
    if after_window is None:
        return "disappeared"
    if before_window.reset_at != after_window.reset_at:
        return "changed"
    return "unchanged"


def _window_observation(window: Any) -> Optional[Dict[str, Any]]:
    if window is None:
        return None
    return {
        "label": window.label,
        "used_percent": window.used_percent,
        "reset_at": window.reset_at,
        "window_duration_mins": window.window_duration_mins,
    }


def append_ping_observation(
    log_path: Path,
    codex_bin: str,
    run: CommandRun,
    before: Any,
    after: Any,
    before_error: Optional[str],
) -> str:
    """Append redacted before/after usage telemetry to the retained command log."""
    transition = primary_window_transition(before, after)
    session_match = re.search(r"session id:\s*([^\s]+)", run.stderr, flags=re.IGNORECASE)
    observation = {
        "resolved_codex_binary": codex_bin,
        "session_id": session_match.group(1) if session_match else None,
        "before_probe_error": before_error,
        "before_primary": _window_observation(getattr(before, "primary", None)),
        "after_primary": _window_observation(getattr(after, "primary", None)),
        "transition": transition,
    }
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write("\n[telemetry]\n")
        handle.write(json.dumps(observation, ensure_ascii=True, sort_keys=True) + "\n")
    return transition


def run_command(command: str, shell: str, timeout: int, log_path: Path) -> CommandRun:
    started_at = datetime.now().astimezone()
    shell_command = [shell, "-lc", command]
    proc = subprocess.Popen(
        shell_command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            stdout, stderr = proc.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                stdout, stderr = proc.communicate(timeout=1)
            except subprocess.TimeoutExpired as exc:
                # A descendant that deliberately created another session can
                # still hold inherited pipe descriptors. Do not let it wedge
                # the report after the managed process group has been killed.
                stdout = timeout_output_text(exc.output)
                stderr = timeout_output_text(exc.stderr)
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    # The managed process group has already received SIGKILL.
                    # Preserve the timeout result even if an unusual Popen
                    # implementation has not reaped the leader yet.
                    pass
        timed_out = True

    finished_at = datetime.now().astimezone()
    returncode = proc.returncode if proc.returncode is not None else 1
    if timed_out:
        returncode = 124
        stderr = (stderr or "") + "\n[runner] command timed out\n"

    with log_path.open("w", encoding="utf-8") as handle:
        handle.write(line_prefix(f"[started] {started_at.isoformat()}"))
        handle.write(line_prefix(f"[finished] {finished_at.isoformat()}"))
        handle.write(line_prefix(f"[shell] {shlex.join(shell_command)}"))
        handle.write(line_prefix(f"[returncode] {returncode}"))
        handle.write("\n[stdout]\n")
        handle.write(stdout or "")
        if stdout and not stdout.endswith("\n"):
            handle.write("\n")
        handle.write("\n[stderr]\n")
        handle.write(stderr or "")
        if stderr and not stderr.endswith("\n"):
            handle.write("\n")

    return CommandRun(
        command=command,
        shell=shell,
        returncode=returncode,
        stdout=stdout or "",
        stderr=stderr or "",
        log_path=log_path,
        started_at=started_at,
        finished_at=finished_at,
    )


def status_only_run(log_path: Path) -> CommandRun:
    now = datetime.now().astimezone()
    with log_path.open("w", encoding="utf-8") as handle:
        handle.write(line_prefix(f"[started] {now.isoformat()}"))
        handle.write(line_prefix(f"[finished] {now.isoformat()}"))
        handle.write(line_prefix("[mode] status-only"))
        handle.write(line_prefix("[returncode] 0"))
    return CommandRun(
        command="status-only",
        shell="n/a",
        returncode=0,
        stdout="",
        stderr="",
        log_path=log_path,
        started_at=now,
        finished_at=now,
    )


def serialize_window(window: Any) -> Optional[Dict[str, Any]]:
    if window is None:
        return None
    return {
        "label": window.label,
        "used_percent": window.used_percent,
        "remaining_percent": window.remaining_percent,
        "reset_at": window.reset_at,
        "reset_at_local": report_formatter.format_timestamp(window.reset_at),
        "window_duration_mins": window.window_duration_mins,
    }


def serialize_credits(credits: Any) -> Optional[Dict[str, Any]]:
    if credits is None:
        return None
    return {
        "has_credits": credits.has_credits,
        "unlimited": credits.unlimited,
        "balance": credits.balance,
    }


def serialize_individual_limit(limit: Any) -> Optional[Dict[str, Any]]:
    if limit is None:
        return None
    return {
        "limit": limit.limit,
        "used": limit.used,
        "remaining": limit.remaining,
        "remaining_percent": limit.remaining_percent,
        "reset_at": limit.reset_at,
        "reset_at_local": report_formatter.format_timestamp(limit.reset_at),
    }


def serialize_reset_credits(reset_credits: Any) -> Optional[Dict[str, Any]]:
    if reset_credits is None:
        return None
    return {
        "available_count": reset_credits.available_count,
        "credits": [
            {
                "status": credit.status,
                "granted_at": credit.granted_at,
                "granted_at_local": report_formatter.format_timestamp(credit.granted_at),
                "expires_at": credit.expires_at,
                "expires_at_local": report_formatter.format_timestamp(credit.expires_at),
                "title": credit.title,
            }
            for credit in reset_credits.credits
        ],
    }


def build_json_report(result: ReportResult) -> Dict[str, Any]:
    run = result.run
    snapshot = result.snapshot
    return {
        "ok": result.exit_code == 0,
        "exit_code": result.exit_code,
        "mode": "status-only" if run.command == "status-only" else "ping",
        "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat(),
        "command": None if run.command == "status-only" else run.command,
        "log_path": str(result.log_path),
        "auth": {
            "logged_in": snapshot.logged_in,
            "requires_openai_auth": snapshot.requires_openai_auth,
            "status_label": snapshot.auth_status_label,
            "mode": snapshot.auth_mode,
            "email": snapshot.email,
            "plan_type": snapshot.plan_type,
            "error": snapshot.auth_error,
        },
        "credits": serialize_credits(snapshot.credits),
        "individual_limit": serialize_individual_limit(snapshot.individual_limit),
        "reset_credits": serialize_reset_credits(snapshot.reset_credits),
        "reset_credits_error": snapshot.reset_credits_error,
        "rate_limits": {
            "error": snapshot.rate_error,
            "primary": serialize_window(snapshot.primary),
            "secondary": serialize_window(snapshot.secondary),
        },
        "window_observation": {
            "transition": result.window_transition,
            "before_primary": serialize_window(getattr(result.before_snapshot, "primary", None)),
        },
        "compatibility_warnings": list(snapshot.compatibility_warnings),
        "alerts": result.alerts,
        "summary": result.summary,
    }


def restart_codex_remote_control_service() -> str:
    command = ["systemctl", "--user", "restart", CODEX_REMOTE_CONTROL_SERVICE]
    restart = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if restart.returncode != 0:
        details = (restart.stderr or restart.stdout or "no output").strip()
        return f"❌ Remote-control restart failed (exit {restart.returncode})\n{report_formatter.format_excerpt(details, 1200)}"

    active = subprocess.run(
        ["systemctl", "--user", "is-active", CODEX_REMOTE_CONTROL_SERVICE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=10,
    )
    status = active.stdout.strip() or active.stderr.strip() or "unknown"
    if active.returncode == 0 and status == "active":
        return "🔄 Codex remote-control riavviato.\n✅ Servizio attivo. Controlla l'app ChatGPT tra qualche secondo."
    return f"⚠️ Remote-control riavviato, ma stato servizio: {status}"


def systemd_user_service_status(service_name: str) -> str:
    active = subprocess.run(
        ["systemctl", "--user", "is-active", service_name],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=10,
    )
    enabled = subprocess.run(
        ["systemctl", "--user", "is-enabled", service_name],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=10,
    )
    active_label = active.stdout.strip() or active.stderr.strip() or f"exit {active.returncode}"
    enabled_label = enabled.stdout.strip() or enabled.stderr.strip() or f"exit {enabled.returncode}"
    icon = "✅" if active.returncode == 0 and active_label == "active" else "❌"
    return f"{icon} {service_name}: {active_label}, {enabled_label}"


def systemd_user_property(unit_name: str, property_name: str) -> str:
    result = subprocess.run(
        ["systemctl", "--user", "show", unit_name, f"--property={property_name}", "--value"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=10,
    )
    if result.returncode != 0:
        return "unavailable"
    return result.stdout.strip() or "n/a"


def user_lingering_status() -> str:
    result = subprocess.run(
        ["loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=10,
    )
    if result.returncode != 0:
        return "unavailable"
    return result.stdout.strip().lower() or "n/a"


def build_services_summary() -> str:
    return "\n".join(
        [
            "🧰 Servizi",
            systemd_user_service_status(CODEX_PING_BOT_SERVICE),
            systemd_user_service_status(CODEX_PING_TIMER),
            systemd_user_service_status(CODEX_REMOTE_CONTROL_SERVICE),
        ]
    )


def failure_state_path() -> Path:
    state_dir = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return state_dir / APP_NAME / FAILURE_STATE_FILENAME


def read_scheduled_failure_state() -> dict[str, Any]:
    path = failure_state_path()
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"consecutive_failures": 0, "notified": False}
    if not isinstance(parsed, dict):
        return {"consecutive_failures": 0, "notified": False}
    failures = parsed.get("consecutive_failures", 0)
    return {
        "consecutive_failures": failures if isinstance(failures, int) and failures >= 0 else 0,
        "notified": bool(parsed.get("notified", False)),
    }


def write_scheduled_failure_state(state: dict[str, Any]) -> None:
    path = failure_state_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def record_scheduled_result(success: bool) -> tuple[int, bool]:
    """Persist timer failures and return (streak, should_send_persistent_alert)."""
    state = read_scheduled_failure_state()
    if success:
        write_scheduled_failure_state({"consecutive_failures": 0, "notified": False})
        return 0, False
    failures = state["consecutive_failures"] + 1
    should_alert = failures >= 2 and not state["notified"]
    write_scheduled_failure_state(
        {"consecutive_failures": failures, "notified": state["notified"] or should_alert}
    )
    return failures, should_alert


def send_persistent_failure_alert(args: argparse.Namespace) -> None:
    telegram_client.send_message(
        args.telegram_token,
        args.telegram_chat_id,
        "⚠️ Codex ping timer: almeno due esecuzioni consecutive sono fallite. "
        "Controlla journalctl --user -u codex-ping.service.",
    )


def build_diagnostics_summary() -> str:
    failure_state = read_scheduled_failure_state()
    linger = user_lingering_status()
    linger_icon = "✅" if linger == "yes" else "⚠️"
    return "\n".join(
        [
            "🩺 Diagnostica",
            systemd_user_service_status(CODEX_PING_BOT_SERVICE),
            systemd_user_service_status(CODEX_PING_TIMER),
            systemd_user_service_status(CODEX_REMOTE_CONTROL_SERVICE),
            f"{linger_icon} Linger utente: {linger}",
            f"🕒 Prossimo ping: {systemd_user_property(CODEX_PING_TIMER, 'NextElapseUSecRealtime')}",
            f"↻ Ultimo trigger: {systemd_user_property(CODEX_PING_TIMER, 'LastTriggerUSec')}",
            f"📋 Ultimo ping: {systemd_user_property('codex-ping.service', 'Result')}",
            f"⚠️ Errori consecutivi timer: {failure_state['consecutive_failures']}",
        ]
    )


def build_remote_control_health_summary(args: argparse.Namespace) -> str:
    lines = ["🩺 Remote-control", systemd_user_service_status(CODEX_REMOTE_CONTROL_SERVICE)]
    try:
        codex_bin, binary_warning = resolve_codex_binary_with_warning(args.shell)
        if binary_warning:
            lines.append(f"⚠️ {binary_warning}")
        snapshot = build_account_snapshot(call_codex_app_server(args.rpc_timeout, codex_bin))
    except (OSError, RuntimeError) as exc:
        lines.append(f"❌ Codex app-server locale: {exc}")
    else:
        if snapshot.auth_problem:
            lines.append(f"❌ Codex app-server locale: {snapshot.auth_status_label}")
        elif snapshot.rate_error:
            lines.append(f"⚠️ Codex app-server locale: {snapshot.rate_error}")
        else:
            plan = f" ({snapshot.plan_type})" if snapshot.plan_type else ""
            lines.append(f"✅ Codex app-server locale: autenticato{plan}")
    lines.append(
        "ℹ️ Il CLI non espone un probe di raggiungibilita' remote-control; "
        "questo controlla processo e backend locale, senza riavvii automatici."
    )
    return "\n".join(lines)


def _load_credits_snapshot(args: argparse.Namespace) -> tuple[CodexAccountSnapshot, Optional[str]]:
    codex_bin, binary_warning = resolve_codex_binary_with_warning(args.shell)
    rpc_payload = call_codex_app_server(args.rpc_timeout, codex_bin)
    snapshot = build_account_snapshot(rpc_payload)
    snapshot = add_reset_credits(snapshot, args.reset_credits_timeout)
    return snapshot, binary_warning


def build_full_reset_credits_summary(args: argparse.Namespace) -> str:
    snapshot, binary_warning = _load_credits_snapshot(args)
    if snapshot.auth_problem:
        lines = [f"❌ Codex auth non valida: {snapshot.auth_status_label}"]
    elif snapshot.reset_credits:
        lines = [report_formatter.format_reset_credits(snapshot.reset_credits)]
    elif snapshot.reset_credits_error:
        lines = [f"Reset manuali: unavailable ({snapshot.reset_credits_error})"]
    else:
        lines = ["Reset manuali: unavailable"]
    if binary_warning:
        lines.insert(0, f"⚠️ {binary_warning}")
    return "\n".join(lines)


def build_credits_summary(args: argparse.Namespace, full: bool = False) -> str:
    snapshot, binary_warning = _load_credits_snapshot(args)
    if snapshot.auth_problem:
        return f"❌ Codex auth non valida: {snapshot.auth_status_label}"

    lines = [f"🔐 Login: {snapshot.auth_status_label}"]
    if binary_warning:
        lines.append(f"⚠️ {binary_warning}")
    if snapshot.individual_limit:
        lines.append(
            report_formatter.format_credits_with_allowance_minimal(
                snapshot.credits, snapshot.individual_limit
            )
        )
        if full:
            lines.append(f"💳 {report_formatter.format_credits(snapshot.credits)}")
    elif full or snapshot.credits:
        lines.append(f"💳 {report_formatter.format_credits(snapshot.credits)}")
    if snapshot.individual_limit:
        lines.append(
            report_formatter.format_individual_limit_reset_minimal(snapshot.individual_limit)
        )
    if snapshot.reset_credits:
        if full:
            lines.append(report_formatter.format_reset_credits(snapshot.reset_credits))
        else:
            lines.append(report_formatter.format_reset_credits_minimal(snapshot.reset_credits))
    elif snapshot.reset_credits_error:
        lines.append(f"🔁 Reset manuali: unavailable ({snapshot.reset_credits_error})")
    elif full:
        lines.append(report_formatter.format_reset_credits(None))
    return "\n".join(lines)


def is_expected_poll_timeout(exc: Exception) -> bool:
    message = str(exc).lower()
    return isinstance(exc, TimeoutError) or "timed out" in message or "timeout" in message


def telegram_help_text() -> str:
    return "\n".join(
        [
            "Comandi disponibili:",
            *(f"{spec.usage} - {spec.description}" for spec in TELEGRAM_COMMAND_SPECS),
        ]
    )


def telegram_command_usage(command: str) -> str:
    for spec in TELEGRAM_COMMAND_SPECS:
        if spec.name == command:
            return f"Uso: {spec.usage}"
    return telegram_help_text()


def resolve_telegram_command(text: object) -> Optional[tuple[str, tuple[str, ...]]]:
    parsed = parse_telegram_command(text)
    if parsed is None:
        return None
    target, implied_arguments = TELEGRAM_COMMAND_ALIASES.get(parsed.name, (parsed.name, ()))
    if parsed.name == "start":
        return target, implied_arguments
    return target, implied_arguments + parsed.arguments


def sync_telegram_commands(token: str) -> None:
    """Publish the supported command menu without starting a report or listener."""
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is required")
    telegram_client.set_commands(token, list(TELEGRAM_COMMANDS))


def make_log_path() -> Path:
    file_descriptor, filename = tempfile.mkstemp(prefix="codex_ping-", suffix=".log")
    os.close(file_descriptor)
    os.chmod(filename, 0o600)
    return Path(filename)


def lock_path(lock_basename: str) -> Path:
    runtime_dir_value = os.environ.get("XDG_RUNTIME_DIR", "")
    runtime_dir = Path(runtime_dir_value) if runtime_dir_value else None
    if runtime_dir is None or not runtime_dir.is_dir():
        runtime_dir = Path(tempfile.gettempdir())
    return runtime_dir / f"{lock_basename}-{os.getuid()}.lock"


def listener_lock_path() -> Path:
    return lock_path(LISTENER_LOCK_BASENAME)


def acquire_lock(lock_basename: str, error_type: type[RuntimeError]) -> tuple[int, Path]:
    path = lock_path(lock_basename)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(descriptor)
        raise error_type(f"another process holds {path}") from exc
    os.ftruncate(descriptor, 0)
    os.write(descriptor, f"{os.getpid()}\n".encode())
    return descriptor, path


def acquire_listener_lock() -> tuple[int, Path]:
    return acquire_lock(LISTENER_LOCK_BASENAME, ListenerAlreadyRunningError)


def acquire_ping_lock() -> tuple[int, Path]:
    return acquire_lock(PING_LOCK_BASENAME, PingAlreadyRunningError)


def release_lock(descriptor: int) -> None:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def run_report(args: argparse.Namespace, status_only: bool, report_format: str) -> ReportResult:
    codex_bin, binary_warning = resolve_codex_binary_with_warning(args.shell)
    before_snapshot = None
    before_error = None
    if not status_only:
        try:
            before_snapshot = build_account_snapshot(
                call_codex_app_server(args.rpc_timeout, codex_bin)
            )
        except (OSError, RuntimeError) as exc:
            before_error = str(exc)
    if status_only:
        log_path = make_log_path()
        run = status_only_run(log_path)
    else:
        lock_descriptor, _ = acquire_ping_lock()
        try:
            log_path = make_log_path()
            run = run_command(args.command, args.shell, args.command_timeout, log_path)
        finally:
            release_lock(lock_descriptor)
    rpc_payload = call_codex_app_server(args.rpc_timeout, codex_bin)
    snapshot = build_account_snapshot(rpc_payload)
    snapshot = add_reset_credits(snapshot, args.reset_credits_timeout)
    window_transition = "unavailable"
    if not status_only:
        window_transition = append_ping_observation(
            log_path, codex_bin, run, before_snapshot, snapshot, before_error
        )
    alerts = report_formatter.build_alerts(
        snapshot,
        args.primary_warn_percent,
        args.weekly_warn_percent,
        args.reset_credit_warn_days,
    )
    if binary_warning:
        alerts.insert(0, binary_warning)
    if not status_only and window_transition == "unavailable" and not snapshot.rate_error:
        alerts.append(
            "5h window opening could not be confirmed from the before/after rate-limit probes."
        )
    summary = report_formatter.build_summary(run, snapshot, report_format, alerts)
    exit_code = 0 if run.returncode == 0 else run.returncode
    return ReportResult(
        summary,
        log_path,
        exit_code,
        run,
        snapshot,
        alerts,
        before_snapshot,
        window_transition,
    )


def cleanup_log(log_path: Path, keep_log: bool) -> None:
    if keep_log:
        return
    try:
        log_path.unlink(missing_ok=True)
    except OSError:
        pass


def cleanup_expired_logs(log_dir: Path, retention_days: int) -> int:
    if retention_days == 0:
        return 0
    cutoff = time.time() - retention_days * 86400
    removed = 0
    for candidate in log_dir.glob("codex_ping-*.log"):
        try:
            candidate_stat = candidate.stat(follow_symlinks=False)
            if not stat.S_ISREG(candidate_stat.st_mode) or candidate_stat.st_mtime >= cutoff:
                continue
            candidate.unlink()
            removed += 1
        except OSError:
            continue
    return removed


def finalize_log(log_path: Path, keep_log: bool, retention_days: int) -> None:
    cleanup_log(log_path, keep_log)
    cleanup_expired_logs(log_path.parent, retention_days)


def handle_telegram_message(
    args: argparse.Namespace,
    message: Dict[str, Any],
    access_policy: TelegramAccessPolicy,
) -> None:
    sender = message.get("from") if isinstance(message.get("from"), dict) else {}
    sender_id = sender.get("id")
    chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
    chat_id = chat.get("id")

    if not access_policy.allows_user(sender_id):
        print(f"Rejected Telegram message from unauthorized user id: {sender_id}", file=sys.stderr)
        return
    if not access_policy.allows_chat(chat_id):
        print(f"Rejected Telegram message from unauthorized chat id: {chat_id}", file=sys.stderr)
        return

    resolved = resolve_telegram_command(message.get("text"))
    if resolved is None:
        telegram_client.send_message(
            args.telegram_token, chat_id, f"Comando non riconosciuto.\n\n{telegram_help_text()}"
        )
        return

    command, command_args = resolved
    if command == "help":
        if command_args:
            telegram_client.send_message(
                args.telegram_token, chat_id, telegram_command_usage("help")
            )
        else:
            telegram_client.send_message(args.telegram_token, chat_id, telegram_help_text())
        return

    if command == "remote":
        if command_args in ((), ("status",)):
            telegram_client.send_message(
                args.telegram_token, chat_id, build_remote_control_health_summary(args)
            )
            return
        if command_args == ("restart",):
            telegram_client.send_message(
                args.telegram_token, chat_id, restart_codex_remote_control_service()
            )
            return
        telegram_client.send_message(args.telegram_token, chat_id, telegram_command_usage("remote"))
        return

    if command == "services":
        if not command_args:
            telegram_client.send_message(args.telegram_token, chat_id, build_services_summary())
            return
        if command_args == ("diag",):
            telegram_client.send_message(args.telegram_token, chat_id, build_diagnostics_summary())
            return
        telegram_client.send_message(
            args.telegram_token, chat_id, telegram_command_usage("services")
        )
        return

    if command == "credits":
        if not command_args:
            summary = build_credits_summary(args)
        elif command_args == ("full",):
            summary = build_credits_summary(args, full=True)
        elif command_args == ("legacy-reset",):
            summary = build_full_reset_credits_summary(args)
        else:
            telegram_client.send_message(
                args.telegram_token, chat_id, telegram_command_usage("credits")
            )
            return
        telegram_client.send_message(args.telegram_token, chat_id, summary)
        return

    if command not in {"status", "ping"}:
        telegram_client.send_message(
            args.telegram_token, chat_id, f"Comando non riconosciuto.\n\n{telegram_help_text()}"
        )
        return

    if command_args not in ((), ("full",)):
        telegram_client.send_message(args.telegram_token, chat_id, telegram_command_usage(command))
        return

    status_only = command == "status"
    report_format = "full" if command_args == ("full",) else "minimal"
    try:
        result = run_report(args, status_only=status_only, report_format=report_format)
    except PingAlreadyRunningError:
        telegram_client.send_message(
            args.telegram_token, chat_id, "ℹ️ Un ping Codex e' gia' in corso; riprova tra poco."
        )
        return
    try:
        telegram_client.send_report(
            args.telegram_token, str(chat_id), result.summary, result.log_path, report_format
        )
    finally:
        finalize_log(result.log_path, args.keep_log, args.log_retention_days)
    if result.exit_code != 0:
        print(
            f"Telegram command /{command} finished with exit code {result.exit_code}",
            file=sys.stderr,
        )


def run_telegram_listener(args: argparse.Namespace) -> int:
    try:
        lock_descriptor, lock_path = acquire_listener_lock()
    except ListenerAlreadyRunningError as exc:
        print(f"Telegram listener already running: {exc}", file=sys.stderr)
        return 0
    try:
        return run_telegram_listener_unlocked(args)
    finally:
        release_lock(lock_descriptor)


def run_telegram_listener_unlocked(args: argparse.Namespace) -> int:
    if not args.telegram_token:
        print("Telegram listener requires TELEGRAM_BOT_TOKEN.", file=sys.stderr)
        return 1
    try:
        access_policy = TelegramAccessPolicy(
            frozenset(telegram_client.parse_allowed_user_ids(args.telegram_allowed_user_ids)),
            frozenset(
                telegram_client.parse_allowed_chat_ids(
                    args.telegram_allowed_chat_ids,
                    args.telegram_chat_id,
                )
            ),
        )
    except TelegramConfigurationError as exc:
        print(f"Telegram listener configuration error: {exc}", file=sys.stderr)
        return 1

    offset = None
    if not args.telegram_replay_updates:
        updates = telegram_client.get_updates(args.telegram_token, None, 0)
        update_ids = [
            update.get("update_id")
            for update in updates
            if isinstance(update.get("update_id"), int)
        ]
        if update_ids:
            offset = max(update_ids) + 1

    print(
        "Listening for Telegram commands from "
        f"user ids: {sorted(access_policy.allowed_user_ids)}, "
        f"chat ids: {sorted(access_policy.allowed_chat_ids)}"
    )
    poll_timeout_errors = 0
    while True:
        try:
            updates = telegram_client.get_updates(
                args.telegram_token, offset, args.telegram_poll_timeout
            )
            poll_timeout_errors = 0
            for update in updates:
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                message = update.get("message")
                if isinstance(message, dict):
                    handle_telegram_message(args, message, access_policy)
        except KeyboardInterrupt:
            print("Telegram listener stopped.")
            return 0
        except Exception as exc:  # pragma: no cover - long-running operational path
            if is_expected_poll_timeout(exc):
                poll_timeout_errors += 1
                if poll_timeout_errors == 1 or poll_timeout_errors % 20 == 0:
                    print(
                        f"Telegram listener timeout while polling updates "
                        f"(suppressed count: {poll_timeout_errors})",
                        file=sys.stderr,
                    )
                time.sleep(5)
                if args.listen_once:
                    return 0
                continue
            print(f"Telegram listener error: {exc}", file=sys.stderr)
            time.sleep(5)
        if args.listen_once:
            return 0


def main() -> int:
    load_local_env()
    args = parse_args()
    cleanup_expired_logs(Path(tempfile.gettempdir()), args.log_retention_days)
    if args.sync_telegram_commands:
        try:
            sync_telegram_commands(args.telegram_token)
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"Telegram command sync failed: {exc}", file=sys.stderr)
            return 1
        print("Telegram command menu registered successfully")
        return 0
    if args.listen:
        return run_telegram_listener(args)

    telegram_enabled = bool(args.telegram_token and args.telegram_chat_id)
    try:
        result = run_report(args, status_only=args.status_only, report_format=args.report_format)
    except PingAlreadyRunningError as exc:
        print(f"Codex ping skipped: {exc}", file=sys.stderr)
        return 0
    except (OSError, RuntimeError, json.JSONDecodeError) as exc:
        persistent_alert = False
        if args.scheduled:
            _, persistent_alert = record_scheduled_result(False)
        print(f"Codex report failed: {exc}", file=sys.stderr)
        if persistent_alert and args.telegram_token and args.telegram_chat_id:
            try:
                send_persistent_failure_alert(args)
            except (OSError, error.URLError, RuntimeError, json.JSONDecodeError) as alert_error:
                print(
                    f"Persistent failure alert could not be delivered: {alert_error}",
                    file=sys.stderr,
                )
        return 1

    if args.json:
        print(json.dumps(build_json_report(result), ensure_ascii=False, indent=2))
    else:
        print(result.summary)
        print(f"Log: {result.log_path}")

    delivery_failed = False
    if not args.dry_run and telegram_enabled:
        try:
            telegram_client.send_report(
                args.telegram_token,
                args.telegram_chat_id,
                result.summary,
                result.log_path,
                args.report_format,
            )
        except (OSError, error.URLError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"Telegram delivery failed: {exc}", file=sys.stderr)
            delivery_failed = True
    elif not args.dry_run:
        print(
            "Telegram delivery skipped; set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to enable it.",
            file=sys.stderr,
        )

    finalize_log(result.log_path, args.keep_log, args.log_retention_days)

    success = result.exit_code == 0 and not delivery_failed
    persistent_alert = False
    if args.scheduled:
        _, persistent_alert = record_scheduled_result(success)
    if persistent_alert and telegram_enabled:
        try:
            send_persistent_failure_alert(args)
        except (OSError, error.URLError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"Persistent failure alert could not be delivered: {exc}", file=sys.stderr)

    return 1 if delivery_failed else result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
