"""Small stdlib Telegram Bot API client."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from telegram_bot_core import TelegramBotApi, parse_telegram_ids

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024


def post_json(token: str, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    return TelegramBotApi(token).call(method, payload)


def set_commands(token: str, commands: list[Dict[str, str]]) -> Dict[str, Any]:
    """Publish the bot command menu through Telegram's official Bot API."""
    return post_json(token, "setMyCommands", {"commands": commands})


def post_document(token: str, chat_id: str, caption: str, log_path: Path) -> Dict[str, Any]:
    size = log_path.stat().st_size
    if size > MAX_DOCUMENT_BYTES:
        raise RuntimeError(
            f"refusing to upload {size} byte log; maximum Telegram document size is {MAX_DOCUMENT_BYTES} bytes"
        )
    return TelegramBotApi(token, timeout=60).send_document(int(chat_id), caption, log_path)


def send_report(token: str, chat_id: str, summary: str, log_path: Path, report_format: str) -> None:
    errors = []
    try:
        post_json(token, "sendMessage", {"chat_id": chat_id, "text": summary})
    except Exception as exc:  # pragma: no cover - best-effort delivery path
        errors.append(f"sendMessage failed: {exc}")

    if report_format == "full":
        try:
            post_document(token, chat_id, "Log completo in allegato.", log_path)
        except Exception as exc:  # pragma: no cover - best-effort delivery path
            errors.append(f"sendDocument failed: {exc}")

    if errors:
        raise RuntimeError("; ".join(errors))


def get_updates(token: str, offset: Optional[int], timeout: int) -> list[Dict[str, Any]]:
    return TelegramBotApi(token, timeout=timeout + 10).get_updates(offset=offset, timeout=timeout)


def parse_allowed_user_ids(raw_value: str) -> set[int]:
    return set(
        parse_telegram_ids(
            raw_value,
            setting_name="TELEGRAM_ALLOWED_USER_IDS",
            positive_only=True,
        )
    )


def parse_allowed_chat_ids(raw_value: str, fallback_chat_id: str) -> set[int]:
    return set(
        parse_telegram_ids(
            raw_value or fallback_chat_id,
            setting_name="TELEGRAM_ALLOWED_CHAT_IDS",
        )
    )
