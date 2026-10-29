"""Telegram presentation for the same commands used by codex_resets.py."""

from __future__ import annotations

import re
from typing import Any

import codex_resets
import telegram_client
from reset_policy import keyboard

CALLBACK = re.compile(
    r"rs:(use|skip|auto|schedule|one|five|custom):([A-Za-z0-9_-]{12}):([0-9]{1,9})\Z"
)


def send_view(args: Any, chat_id: int, result: dict) -> None:
    telegram_client.send_message(args.telegram_token, chat_id, result["text"])
    for card in result["cards"]:
        if result.get("dry_run"):
            telegram_client.send_message(args.telegram_token, chat_id, card["text"])
            continue
        telegram_client.post_json(
            args.telegram_token,
            "sendMessage",
            {"chat_id": chat_id, "text": card["text"], "reply_markup": keyboard(card)},
        )


def handle_command(args: Any, chat_id: int, words: tuple[str, ...]) -> None:
    try:
        result = codex_resets.manager().run(list(words) or ["list"])
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        telegram_client.send_message(args.telegram_token, chat_id, f"Reset: {exc}")
        return
    send_view(args, chat_id, result)


def handle_callback(args: Any, query: dict, policy: Any) -> None:
    callback_id = query.get("id")
    sender = query.get("from") if isinstance(query.get("from"), dict) else {}
    message = query.get("message") if isinstance(query.get("message"), dict) else {}
    chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
    if not isinstance(callback_id, str) or not callback_id:
        return
    allowed = policy.allows_user(sender.get("id")) and policy.allows_chat(chat.get("id"))
    match = (
        CALLBACK.fullmatch(query.get("data", "")) if isinstance(query.get("data"), str) else None
    )
    telegram_client.post_json(
        args.telegram_token,
        "answerCallbackQuery",
        {
            "callback_query_id": callback_id,
            "text": "Ricevuto" if allowed and match else "Pulsante non autorizzato o non valido",
        },
    )
    if not allowed or not match:
        return
    action, token, revision = match.groups()
    if action in {"schedule", "custom"}:
        # Validate account binding, availability and revision before presenting new actions.
        try:
            view = codex_resets.manager().run(["list"])
            card = next(
                (
                    c
                    for c in view["cards"]
                    if c["token"] == token and c["revision"] == int(revision)
                ),
                None,
            )
            if card is None:
                raise ValueError("Pulsante superato; aggiorna con /resets")
        except (ValueError, RuntimeError, OSError, KeyError) as exc:
            telegram_client.send_message(args.telegram_token, chat["id"], f"Reset: {exc}")
            return
        if action == "custom":
            telegram_client.send_message(
                args.telegram_token,
                chat["id"],
                f"Scrivi /resets at {token} HH:MM per oggi, oppure una data ISO con offset, es. 2026-12-01T09:00:00+01:00. CLI: at {token} ...",
            )
        else:
            buttons = [
                [
                    {"text": label, "callback_data": f"rs:{name}:{token}:{revision}"}
                    for label, name in (("Tra 1 minuto", "one"), ("Tra 5 minuti", "five"))
                ],
                [
                    {
                        "text": "Orario personalizzato",
                        "callback_data": f"rs:custom:{token}:{revision}",
                    }
                ],
            ]
            telegram_client.post_json(
                args.telegram_token,
                "sendMessage",
                {
                    "chat_id": chat["id"],
                    "text": "Scegli quando consumare questo reset",
                    "reply_markup": {"inline_keyboard": buttons},
                },
            )
        return
    words = (
        ["in", token, "1" if action == "one" else "5"]
        if action in {"one", "five"}
        else [action, token]
    )
    try:
        result = codex_resets.manager().run(words, revision=int(revision))
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        telegram_client.send_message(args.telegram_token, chat["id"], f"Reset: {exc}")
        return
    send_view(args, chat["id"], result)
