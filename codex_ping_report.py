#!/usr/bin/env python3
"""Run `codex_ping`, capture a full log, and ship a recap to Telegram.

This script is intentionally stdlib-only so it can run from cron without a
virtualenv. It assumes the Codex CLI is installed locally and that the current
user is already logged in.

Environment variables:
  TELEGRAM_BOT_TOKEN   Telegram bot token used to post the recap/log.
  TELEGRAM_CHAT_ID     Target chat id (for example a private chat id or group id).
  TELEGRAM_ALLOWED_USER_IDS  Comma-separated or JSON list of Telegram user ids allowed to use --listen.
  CODEX_PING_COMMAND   Shell command to run (default: low-cost Codex ping).
  CODEX_PING_SHELL     Shell binary used for the command (default: "bash").
  CODEX_PING_TIMEOUT   Seconds to allow the command to run (default: 7200).
  CODEX_RPC_TIMEOUT    Seconds to allow Codex RPC inspection (default: 20).
  CODEX_RESET_CREDITS_TIMEOUT  Seconds to allow Codex reset-credit inspection (default: 20).
  CODEX_PING_REPORT_FORMAT  Telegram/report verbosity: "minimal" or "full" (default: "minimal").
  CODEX_PRIMARY_WARN_PERCENT  Warn when the 5h window reaches this usage percent (default: 90).
  CODEX_WEEKLY_WARN_PERCENT   Warn when the weekly window reaches this usage percent (default: 95).
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib import error

import report_format as report_formatter
import telegram_client
from codex_status import (
    add_reset_credits,
    build_account_snapshot,
    call_codex_app_server,
    resolve_codex_binary,
)

APP_NAME = "codex_ping_report"
DEFAULT_COMMAND = (
    "codex exec --skip-git-repo-check --ignore-rules --ignore-user-config "
    "--model gpt-5.4-mini -C /tmp "
    "-c 'model_reasoning_effort=\"medium\"' -c 'model_reasoning_summary=\"none\"' "
    "-c 'web_search=\"disabled\"' "
    "--disable image_generation --disable shell_tool --disable apps --disable plugins "
    "--disable multi_agent --disable browser_use --disable browser_use_external "
    "--disable computer_use --disable tool_call_mcp_elicitation --disable goals "
    "--disable hooks --disable plugin_sharing --disable workspace_dependencies "
    "'Buongiorno. This is a scheduled Codex warm-up ping for the work window. "
    "Reply with one short sentence confirming the window is active. Do not inspect files. Do not run tools.'"
)
DEFAULT_SHELL = "bash"
DEFAULT_COMMAND_TIMEOUT = 2 * 60 * 60
DEFAULT_RPC_TIMEOUT = 20
DEFAULT_RESET_CREDITS_TIMEOUT = 20
DEFAULT_REPORT_FORMAT = "minimal"
DEFAULT_PRIMARY_WARN_PERCENT = 90.0
DEFAULT_WEEKLY_WARN_PERCENT = 95.0
DEFAULT_ENV_FILE = Path(__file__).resolve().with_name(".env")
DEFAULT_TELEGRAM_POLL_TIMEOUT = 30
CODEX_REMOTE_CONTROL_SERVICE = "codex-remote-control.service"
CODEX_PING_BOT_SERVICE = "codex-ping-bot.service"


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
        help="Keep the temporary log file on disk after upload.",
    )
    parser.add_argument(
        "--telegram-token",
        default=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        help="Telegram bot token. Default: TELEGRAM_BOT_TOKEN",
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
        "--report-format",
        choices=("minimal", "full"),
        default=os.environ.get("CODEX_PING_REPORT_FORMAT", DEFAULT_REPORT_FORMAT),
        help="Telegram/stdout verbosity. Default: %(default)s",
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
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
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


def build_services_summary() -> str:
    return "\n".join(
        [
            "🧰 Servizi",
            systemd_user_service_status(CODEX_PING_BOT_SERVICE),
            systemd_user_service_status(CODEX_REMOTE_CONTROL_SERVICE),
        ]
    )


def build_full_reset_credits_summary(args: argparse.Namespace) -> str:
    codex_bin = resolve_codex_binary(args.shell)
    rpc_payload = call_codex_app_server(args.rpc_timeout, codex_bin)
    snapshot = build_account_snapshot(rpc_payload)
    snapshot = add_reset_credits(snapshot, args.reset_credits_timeout)
    if snapshot.auth_problem:
        return f"❌ Codex auth non valida: {snapshot.auth_status_label}"
    if snapshot.reset_credits:
        return report_formatter.format_reset_credits(snapshot.reset_credits)
    if snapshot.reset_credits_error:
        return f"Reset manuali: unavailable ({snapshot.reset_credits_error})"
    return "Reset manuali: unavailable"


def is_expected_poll_timeout(exc: Exception) -> bool:
    message = str(exc).lower()
    return isinstance(exc, TimeoutError) or "timed out" in message or "timeout" in message


def telegram_help_text() -> str:
    return "\n".join(
        [
            "Comandi disponibili:",
            "/status - legge login, crediti, reset manuali e limiti senza aprire la finestra 5h",
            "/ping - esegue il ping reale e apre/aggiorna la finestra 5h",
            "/services - mostra lo stato dei servizi systemd utente",
            "/restartremote - riavvia il servizio Codex remote-control",
            "/fullresetcredits - mostra grant e scadenza dei reset manuali",
            "/fullstatus - come /status, ma con report completo",
            "/fullping - come /ping, ma con report completo",
            "/help - mostra questo messaggio",
        ]
    )


def make_log_path() -> Path:
    timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    return Path(tempfile.gettempdir()) / f"codex_ping-{timestamp}.log"


def run_report(args: argparse.Namespace, status_only: bool, report_format: str) -> tuple[str, Path, int]:
    codex_bin = resolve_codex_binary(args.shell)
    log_path = make_log_path()
    run = status_only_run(log_path) if status_only else run_command(args.command, args.shell, args.command_timeout, log_path)
    rpc_payload = call_codex_app_server(args.rpc_timeout, codex_bin)
    snapshot = build_account_snapshot(rpc_payload)
    snapshot = add_reset_credits(snapshot, args.reset_credits_timeout)
    alerts = report_formatter.build_alerts(snapshot, args.primary_warn_percent, args.weekly_warn_percent)
    summary = report_formatter.build_summary(run, snapshot, report_format, alerts)
    return summary, log_path, 0 if run.returncode == 0 else run.returncode


def cleanup_log(log_path: Path, keep_log: bool) -> None:
    if keep_log:
        return
    try:
        log_path.unlink(missing_ok=True)
    except OSError:
        pass


def handle_telegram_message(args: argparse.Namespace, message: Dict[str, Any], allowed_user_ids: set[int]) -> None:
    sender = message.get("from") if isinstance(message.get("from"), dict) else {}
    sender_id = sender.get("id")
    chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
    chat_id = chat.get("id")
    text = str(message.get("text") or "").strip()

    if not isinstance(sender_id, int) or sender_id not in allowed_user_ids:
        print(f"Rejected Telegram message from unauthorized user id: {sender_id}", file=sys.stderr)
        return
    if chat_id is None:
        print("Rejected Telegram message without chat id", file=sys.stderr)
        return

    command = text.split(maxsplit=1)[0].split("@", 1)[0].lower()
    if command in {"/start", "/help"}:
        telegram_client.post_json(args.telegram_token, "sendMessage", {"chat_id": chat_id, "text": telegram_help_text()})
        return
    if command in {"/restartremote", "/remote", "/restartcodex"}:
        summary = restart_codex_remote_control_service()
        telegram_client.post_json(args.telegram_token, "sendMessage", {"chat_id": chat_id, "text": summary})
        return
    if command == "/services":
        telegram_client.post_json(args.telegram_token, "sendMessage", {"chat_id": chat_id, "text": build_services_summary()})
        return
    if command in {"/fullresetcredits", "/resetcredits"}:
        telegram_client.post_json(
            args.telegram_token,
            "sendMessage",
            {"chat_id": chat_id, "text": build_full_reset_credits_summary(args)},
        )
        return

    commands = {
        "/status": (True, "minimal"),
        "/limits": (True, "minimal"),
        "/ping": (False, "minimal"),
        "/fullstatus": (True, "full"),
        "/fullping": (False, "full"),
    }
    if command not in commands:
        telegram_client.post_json(
            args.telegram_token,
            "sendMessage",
            {"chat_id": chat_id, "text": f"Comando non riconosciuto.\n\n{telegram_help_text()}"},
        )
        return

    status_only, report_format = commands[command]
    summary, log_path, exit_code = run_report(args, status_only=status_only, report_format=report_format)
    try:
        telegram_client.send_report(args.telegram_token, str(chat_id), summary, log_path, report_format)
    finally:
        cleanup_log(log_path, args.keep_log)
    if exit_code != 0:
        print(f"Telegram command {command} finished with exit code {exit_code}", file=sys.stderr)


def run_telegram_listener(args: argparse.Namespace) -> int:
    if not args.telegram_token:
        print("Telegram listener requires TELEGRAM_BOT_TOKEN.", file=sys.stderr)
        return 1
    allowed_user_ids = telegram_client.parse_allowed_user_ids(args.telegram_allowed_user_ids, args.telegram_chat_id)
    if not allowed_user_ids:
        print("Telegram listener requires TELEGRAM_ALLOWED_USER_IDS or numeric TELEGRAM_CHAT_ID.", file=sys.stderr)
        return 1

    offset = None
    if not args.telegram_replay_updates:
        updates = telegram_client.get_updates(args.telegram_token, None, 0)
        update_ids = [update.get("update_id") for update in updates if isinstance(update.get("update_id"), int)]
        if update_ids:
            offset = max(update_ids) + 1

    print(f"Listening for Telegram commands from user ids: {sorted(allowed_user_ids)}")
    poll_timeout_errors = 0
    while True:
        try:
            updates = telegram_client.get_updates(args.telegram_token, offset, args.telegram_poll_timeout)
            poll_timeout_errors = 0
            for update in updates:
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                message = update.get("message")
                if isinstance(message, dict):
                    handle_telegram_message(args, message, allowed_user_ids)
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
    if args.listen:
        return run_telegram_listener(args)

    telegram_enabled = bool(args.telegram_token and args.telegram_chat_id)
    summary, log_path, exit_code = run_report(args, status_only=args.status_only, report_format=args.report_format)

    print(summary)
    print(f"Log: {log_path}")

    if not args.dry_run and telegram_enabled:
        try:
            telegram_client.send_report(
                args.telegram_token,
                args.telegram_chat_id,
                summary,
                log_path,
                args.report_format,
            )
        except (OSError, error.URLError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"Telegram delivery failed: {exc}", file=sys.stderr)
            return 1
    elif not args.dry_run:
        print(
            "Telegram delivery skipped; set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to enable it.",
            file=sys.stderr,
        )

    cleanup_log(log_path, args.keep_log)

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
