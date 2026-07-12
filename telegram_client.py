"""Small stdlib Telegram Bot API client."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Dict, Optional
from urllib import request

from telegram_bot_core import parse_telegram_ids

TELEGRAM_API_BASE = "https://api.telegram.org"
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024


def post_json(token: str, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    url = f"{TELEGRAM_API_BASE}/bot{token}/{method}"
    data = json.dumps(payload).encode("utf-8")
    req = request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with request.urlopen(req, timeout=30) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    parsed = json.loads(body)
    if not parsed.get("ok"):
        raise RuntimeError(f"Telegram API error on {method}: {parsed}")
    return parsed


def post_document(token: str, chat_id: str, caption: str, log_path: Path) -> Dict[str, Any]:
    size = log_path.stat().st_size
    if size > MAX_DOCUMENT_BYTES:
        raise RuntimeError(
            f"refusing to upload {size} byte log; maximum Telegram document size is {MAX_DOCUMENT_BYTES} bytes"
        )
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendDocument"
    boundary = uuid.uuid4().hex
    crlf = b"\r\n"
    body = bytearray()

    def add_field(name: str, value: str) -> None:
        body.extend(f"--{boundary}".encode("utf-8"))
        body.extend(crlf)
        body.extend(f'Content-Disposition: form-data; name="{name}"'.encode("utf-8"))
        body.extend(crlf)
        body.extend(crlf)
        body.extend(value.encode("utf-8"))
        body.extend(crlf)

    def add_file(name: str, path: Path) -> None:
        body.extend(f"--{boundary}".encode("utf-8"))
        body.extend(crlf)
        body.extend(
            f'Content-Disposition: form-data; name="{name}"; filename="{path.name}"'.encode("utf-8")
        )
        body.extend(crlf)
        body.extend(b"Content-Type: text/plain; charset=utf-8")
        body.extend(crlf)
        body.extend(crlf)
        body.extend(path.read_bytes())
        body.extend(crlf)

    add_field("chat_id", chat_id)
    add_field("caption", caption[:1024])
    add_file("document", log_path)
    body.extend(f"--{boundary}--".encode("utf-8"))
    body.extend(crlf)

    req = request.Request(
        url,
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with request.urlopen(req, timeout=60) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    parsed = json.loads(raw)
    if not parsed.get("ok"):
        raise RuntimeError(f"Telegram API error on sendDocument: {parsed}")
    return parsed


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
    payload: Dict[str, Any] = {
        "timeout": timeout,
        "allowed_updates": ["message"],
    }
    if offset is not None:
        payload["offset"] = offset
    response = post_json(token, "getUpdates", payload)
    result = response.get("result", [])
    return result if isinstance(result, list) else []


def parse_allowed_ids(raw_value: str) -> set[int]:
    raw_value = raw_value.strip()
    values: list[Any]
    if raw_value:
        try:
            parsed = json.loads(raw_value)
        except json.JSONDecodeError:
            values = [item.strip() for item in raw_value.split(",")]
        else:
            values = parsed if isinstance(parsed, list) else [parsed]
    else:
        values = []

    allowed = set()
    for value in values:
        try:
            allowed.add(int(value))
        except (TypeError, ValueError):
            continue
    return allowed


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
