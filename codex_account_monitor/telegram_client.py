"""Telegram transport adapter built on the shared telegram-bot-core package."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any
from urllib import error

from telegram_bot_core import (
    TelegramApiError,
    TelegramBotApi,
    parse_telegram_ids,
    split_telegram_message,
)

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_MESSAGE_CHARACTERS = 4096
DELIVERY_ATTEMPTS = 3
DELIVERY_RETRY_DELAYS = (1, 2)
# Never hold the long-polling listener for an unbounded Telegram flood-wait.
MAX_TELEGRAM_RETRY_AFTER_SECONDS = 30


def is_transient_delivery_error(exc: Exception) -> bool:
    """Retry transport failures and Telegram throttling/server errors only."""
    if isinstance(exc, TelegramApiError):
        # v0.2.0 parses JSON HTTP 429/5xx into structured API errors.
        code = exc.error_code
        return code == 429 or (code is not None and code >= 500)
    if isinstance(exc, error.HTTPError):
        # Keep fallback support for non-JSON upstream/proxy HTTP responses.
        return exc.code == 429 or exc.code >= 500
    if isinstance(exc, (TimeoutError, error.URLError, OSError)):
        return True
    return False


def retry_delivery(operation: Any) -> Any:
    """Retry transient failures; never retry before Telegram's retry_after.

    Long flood-waits are surfaced to the caller rather than sleeping too long
    or retrying early, which could block the Telegram listener.
    """
    for attempt in range(DELIVERY_ATTEMPTS):
        try:
            return operation()
        except Exception as exc:
            if not is_transient_delivery_error(exc) or attempt == DELIVERY_ATTEMPTS - 1:
                raise
            delay = DELIVERY_RETRY_DELAYS[attempt]
            if isinstance(exc, TelegramApiError) and exc.error_code == 429:
                if exc.retry_after is not None:
                    if exc.retry_after > MAX_TELEGRAM_RETRY_AFTER_SECONDS:
                        raise
                    delay = max(delay, exc.retry_after)
            if isinstance(exc, error.HTTPError):
                exc.close()
            time.sleep(delay)


def post_json(token: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
    return TelegramBotApi(token).call(method, payload)


def set_commands(token: str, commands: list[dict[str, str]]) -> dict[str, Any]:
    """Publish the bot command menu through Telegram's official Bot API."""
    return post_json(token, "setMyCommands", {"commands": commands})


def send_message(
    token: str, chat_id: str | int, text: str, *, reply_markup: dict[str, Any] | None = None
) -> dict[str, Any]:
    chunks = split_telegram_message(text, limit=MAX_MESSAGE_CHARACTERS) or [text]
    response: dict[str, Any] = {}
    for index, chunk in enumerate(chunks):
        payload = {"chat_id": chat_id, "text": chunk}
        if reply_markup is not None and index == len(chunks) - 1:
            payload["reply_markup"] = reply_markup
        response = retry_delivery(lambda payload=payload: post_json(token, "sendMessage", payload))
    return response


def post_document(token: str, chat_id: str, caption: str, log_path: Path) -> dict[str, Any]:
    size = log_path.stat().st_size
    if size > MAX_DOCUMENT_BYTES:
        raise RuntimeError(
            f"refusing to upload {size} byte log; maximum Telegram document size is {MAX_DOCUMENT_BYTES} bytes"
        )
    return TelegramBotApi(token, timeout=60).send_document(int(chat_id), caption, log_path)


def send_report(token: str, chat_id: str, summary: str, log_path: Path, report_format: str) -> None:
    errors = []
    try:
        send_message(token, chat_id, summary)
    except Exception as exc:  # pragma: no cover - best-effort delivery path
        errors.append(f"sendMessage failed: {exc}")

    if report_format == "full":
        try:
            retry_delivery(
                lambda: post_document(token, chat_id, "Log completo in allegato.", log_path)
            )
        except Exception as exc:  # pragma: no cover - best-effort delivery path
            errors.append(f"sendDocument failed: {exc}")

    if errors:
        raise RuntimeError("; ".join(errors))


def get_updates(token: str, offset: int | None, timeout: int) -> list[dict[str, Any]]:
    return TelegramBotApi(token, timeout=timeout + 10).get_updates(
        offset=offset, timeout=timeout, allowed_updates=["message", "callback_query"]
    )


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
