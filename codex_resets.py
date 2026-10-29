#!/usr/bin/env python3
"""Manage earned resets: list, use, schedule, skip and per-account policy.

Default expiry policy is auto. tick may consume a reset; --dry-run never consumes,
sends notifications or writes reset state. Installing the scheduler is separate.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import telegram_client
from reset_manager import CodexResetBackend, ResetManager
from reset_policy import StateStore, default_state_path, keyboard


def send_event(event: dict) -> None:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        raise RuntimeError("Telegram non configurato; notifica conservata")
    payload = {"chat_id": chat, "text": event["text"]}
    if event.get("notice"):
        payload["reply_markup"] = keyboard(event)
    telegram_client.retry_delivery(lambda: telegram_client.post_json(token, "sendMessage", payload))


def manager(path: Path | None = None, *, notify=send_event) -> ResetManager:
    timeout = int(os.environ.get("CODEX_RPC_TIMEOUT", "20"))
    if timeout <= 0:
        raise ValueError("CODEX_RPC_TIMEOUT must be positive")
    return ResetManager(
        StateStore(path or default_state_path()),
        CodexResetBackend(os.environ.get("CODEX_PING_SHELL", "bash"), timeout),
        notify=notify,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-file", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "command",
        nargs="*",
        help="list | tick | simulate | use/skip/auto TOKEN | at TOKEN HH:MM/ISO | in TOKEN MINUTI | mode TARGET MODE | config TARGET SETTING MINUTI | reconcile | resume",
    )
    args = parser.parse_args()
    # Import lazily: the main report imports the Telegram adapter, which uses this module.
    from codex_ping_report import load_local_env

    load_local_env()
    try:
        result = manager(args.state_file).run(args.command or ["list"], dry_run=args.dry_run)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(f"Reset manager: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == ["tick"] and result.get("idle"):
        return 0
    else:
        print(result["text"])
        for card in result["cards"]:
            print("\n" + card["text"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
