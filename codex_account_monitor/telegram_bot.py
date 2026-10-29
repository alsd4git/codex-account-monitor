"""Telegram command registry, routing, and long-polling orchestration."""

from __future__ import annotations

import fcntl
import os
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from telegram_bot_core import (
    TelegramAccessPolicy,
    TelegramApiError,
    TelegramConfigurationError,
    parse_telegram_command,
)

from codex_account_monitor import telegram_client, telegram_resets

DEFAULT_TELEGRAM_POLL_TIMEOUT = 30
POLL_FAILURE_BACKOFF_SECONDS = 5
# Limit each individual sleep, while honoring the full Telegram flood-wait.
MAX_POLL_SLEEP_SECONDS = 300
LISTENER_LOCK_BASENAME = "codex-ping-bot"


@dataclass(frozen=True)
class TelegramCommandSpec:
    name: str
    description: str
    usage: str


TELEGRAM_COMMAND_SPECS = (
    TelegramCommandSpec("status", "Legge login, crediti e limiti", "/status [full]"),
    TelegramCommandSpec("credits", "Legge crediti e reset manuali", "/credits [full]"),
    TelegramCommandSpec(
        "resets",
        "Gestisce reset e policy automatiche",
        "/resets [list|use|skip|auto|at|in|mode|config|simulate|tick|reconcile|resume]",
    ),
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


@dataclass(frozen=True)
class BotHandlers:
    build_services_summary: Callable[[], str]
    build_diagnostics_summary: Callable[[], str]
    build_remote_control_health_summary: Callable[[Any], str]
    restart_remote_control: Callable[[], str]
    build_credits_summary: Callable[..., str]
    build_full_reset_credits_summary: Callable[[Any], str]
    run_report: Callable[..., Any]
    finalize_log: Callable[[Path, bool, int], None]
    ping_already_running_error: type[RuntimeError]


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


def resolve_telegram_command(text: object) -> tuple[str, tuple[str, ...]] | None:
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


def handle_telegram_message(
    args: Any,
    message: dict[str, Any],
    access_policy: TelegramAccessPolicy,
    handlers: BotHandlers,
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
    if command == "resets":
        telegram_resets.handle_command(args, chat_id, command_args)
        return
    if command == "help":
        reply = telegram_command_usage("help") if command_args else telegram_help_text()
        telegram_client.send_message(args.telegram_token, chat_id, reply)
        return

    if command == "remote":
        if command_args in ((), ("status",)):
            summary = handlers.build_remote_control_health_summary(args)
        elif command_args == ("restart",):
            summary = handlers.restart_remote_control()
        else:
            summary = telegram_command_usage("remote")
        telegram_client.send_message(args.telegram_token, chat_id, summary)
        return

    if command == "services":
        if not command_args:
            summary = handlers.build_services_summary()
        elif command_args == ("diag",):
            summary = handlers.build_diagnostics_summary()
        else:
            summary = telegram_command_usage("services")
        telegram_client.send_message(args.telegram_token, chat_id, summary)
        return

    if command == "credits":
        if not command_args:
            summary = handlers.build_credits_summary(args)
        elif command_args == ("full",):
            summary = handlers.build_credits_summary(args, full=True)
        elif command_args == ("legacy-reset",):
            summary = handlers.build_full_reset_credits_summary(args)
        else:
            summary = telegram_command_usage("credits")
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
        result = handlers.run_report(
            args,
            status_only=status_only,
            report_format=report_format,
        )
    except handlers.ping_already_running_error:
        telegram_client.send_message(
            args.telegram_token, chat_id, "ℹ️ Un ping Codex e' gia' in corso; riprova tra poco."
        )
        return

    try:
        telegram_client.send_report(
            args.telegram_token,
            str(chat_id),
            result.summary,
            result.log_path,
            report_format,
        )
    finally:
        handlers.finalize_log(result.log_path, args.keep_log, args.log_retention_days)

    if result.exit_code != 0:
        print(
            f"Telegram command /{command} finished with exit code {result.exit_code}",
            file=sys.stderr,
        )


def is_expected_poll_timeout(exc: Exception) -> bool:
    message = str(exc).lower()
    return isinstance(exc, TimeoutError) or "timed out" in message or "timeout" in message


def sleep_poll_rate_limit(retry_after: int | None) -> int:
    """Honor Telegram's delay with bounded sleep intervals.

    A long flood-wait may take multiple intervals; never poll before the full
    delay elapses, and leave the process interruptible by systemd.
    """
    remaining = max(POLL_FAILURE_BACKOFF_SECONDS, retry_after or 0)
    total = remaining
    while remaining > 0:
        interval = min(remaining, MAX_POLL_SLEEP_SECONDS)
        time.sleep(interval)
        remaining -= interval
    return total


def listener_lock_path() -> Path:
    runtime_dir_value = os.environ.get("XDG_RUNTIME_DIR", "")
    runtime_dir = Path(runtime_dir_value) if runtime_dir_value else None
    if runtime_dir is None or not runtime_dir.is_dir():
        runtime_dir = Path(tempfile.gettempdir())
    return runtime_dir / f"{LISTENER_LOCK_BASENAME}-{os.getuid()}.lock"


def acquire_listener_lock() -> tuple[int, Path]:
    path = listener_lock_path()
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(descriptor)
        raise ListenerAlreadyRunningError(f"another process holds {path}") from exc
    os.ftruncate(descriptor, 0)
    os.write(descriptor, f"{os.getpid()}\n".encode())
    return descriptor, path


def release_listener_lock(descriptor: int) -> None:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def run_telegram_listener(args: Any, handlers: BotHandlers) -> int:
    try:
        lock_descriptor, _ = acquire_listener_lock()
    except ListenerAlreadyRunningError as exc:
        print(f"Telegram listener already running: {exc}", file=sys.stderr)
        return 0
    try:
        return run_telegram_listener_unlocked(args, handlers)
    finally:
        release_listener_lock(lock_descriptor)


def run_telegram_listener_unlocked(args: Any, handlers: BotHandlers) -> int:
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
    drain_pending = not args.telegram_replay_updates
    print(
        "Listening for Telegram commands from "
        f"user ids: {sorted(access_policy.allowed_user_ids)}, "
        f"chat ids: {sorted(access_policy.allowed_chat_ids)}"
    )
    poll_timeout_errors = 0
    while True:
        try:
            # Include the initial backlog drain in the same error and rate-limit
            # handling as ordinary polling; otherwise a startup 429 exits the bot.
            if drain_pending:
                pending_updates = telegram_client.get_updates(args.telegram_token, None, 0)
                for update in pending_updates:
                    query = update.get("callback_query")
                    if isinstance(query, dict):
                        telegram_resets.handle_callback(args, query, access_policy)
                update_ids = [
                    update.get("update_id")
                    for update in pending_updates
                    if isinstance(update.get("update_id"), int)
                ]
                if update_ids:
                    offset = max(update_ids) + 1
                drain_pending = False
            updates = telegram_client.get_updates(
                args.telegram_token,
                offset,
                args.telegram_poll_timeout,
            )
            poll_timeout_errors = 0
            for update in updates:
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                query = update.get("callback_query")
                if isinstance(query, dict):
                    telegram_resets.handle_callback(args, query, access_policy)
                    continue
                message = update.get("message")
                if isinstance(message, dict):
                    handle_telegram_message(args, message, access_policy, handlers)
        except KeyboardInterrupt:
            print("Telegram listener stopped.")
            return 0
        except Exception as exc:  # pragma: no cover - long-running operational path
            if isinstance(exc, TelegramApiError) and exc.error_code == 429:
                requested_delay = max(POLL_FAILURE_BACKOFF_SECONDS, exc.retry_after or 0)
                print(
                    f"Telegram getUpdates rate limited; retrying after {requested_delay}s.",
                    file=sys.stderr,
                )
                if args.listen_once:
                    return 0
                sleep_poll_rate_limit(exc.retry_after)
                continue
            if is_expected_poll_timeout(exc):
                poll_timeout_errors += 1
                if poll_timeout_errors == 1 or poll_timeout_errors % 20 == 0:
                    print(
                        "Telegram listener timeout while polling updates "
                        f"(suppressed count: {poll_timeout_errors})",
                        file=sys.stderr,
                    )
                time.sleep(POLL_FAILURE_BACKOFF_SECONDS)
                if args.listen_once:
                    return 0
                continue
            print(f"Telegram listener error: {exc}", file=sys.stderr)
            time.sleep(POLL_FAILURE_BACKOFF_SECONDS)
        if args.listen_once:
            return 0
