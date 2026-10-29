"""Persistent reset policies and presentation shared by CLI and Telegram."""

from __future__ import annotations

import fcntl
import json
import math
import os
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

MODES = ("auto", "confirm", "off")
RESET_WATCH_TIMER = "codex-reset-watch.timer"
RESET_WATCH_SERVICE = "codex-reset-watch.service"


def update_policy(policy: dict, setting: str, value: str) -> None:
    if setting not in {"mode", "notice", "margin"}:
        raise ValueError("Setting: mode, notice oppure margin")
    if setting == "mode" and value not in (*MODES, "inherit"):
        raise ValueError("Mode: auto, confirm, off oppure inherit")
    if value == "inherit":
        policy.pop(setting, None)
    else:
        policy[setting] = value if setting == "mode" else int(value)


@dataclass(frozen=True)
class Policy:
    mode: str = "auto"
    notice: int = 30
    margin: int = 5

    def __post_init__(self) -> None:
        if (
            self.mode not in MODES
            or type(self.notice) is not int
            or type(self.margin) is not int
            or not 0 < self.margin < self.notice <= 10080
        ):
            raise ValueError("Policy: mode auto/confirm/off; 0 < margin < notice <= 10080 minutes")

    @classmethod
    def environment(cls) -> Policy:
        return cls(
            os.environ.get("CODEX_RESET_MODE", "auto"),
            int(os.environ.get("CODEX_RESET_NOTICE_MINUTES", "30")),
            int(os.environ.get("CODEX_RESET_MARGIN_MINUTES", "5")),
        )


def effective_policy(state: dict, account: dict, credit: dict | None = None) -> Policy:
    values = {**state.get("policy", {}), **account.get("policy", {})}
    if not values.keys() <= {"mode", "notice", "margin"}:
        raise ValueError("Unknown reset policy setting")
    if credit and credit.get("mode"):
        values["mode"] = credit["mode"]
    return replace(Policy.environment(), **values)


def default_state_path() -> Path:
    root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return Path(
        os.environ.get("CODEX_RESET_STATE_FILE", str(root / "codex_ping_report/resets.json"))
    ).expanduser()


class StateStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict:
        try:
            state = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {"version": 1, "accounts": {}, "policy": {}}
        if (
            not isinstance(state, dict)
            or state.get("version") != 1
            or not isinstance(state.get("accounts"), dict)
            or not isinstance(state.get("policy", {}), dict)
        ):
            raise ValueError(
                "Invalid reset state; restore it before enabling automatic consumption"
            )
        for account in state["accounts"].values():
            if (
                not isinstance(account, dict)
                or not isinstance(account.get("credits"), dict)
                or not isinstance(account.get("policy", {}), dict)
                or not isinstance(account.get("outbox", []), list)
            ):
                raise ValueError("Invalid reset account state")
            for record in account["credits"].values():
                if (
                    not isinstance(record, dict)
                    or not isinstance(record.get("token"), str)
                    or type(record.get("revision")) is not int
                    or record["revision"] < 0
                ):
                    raise ValueError("Invalid reset credit state")
                expiry = record.get("expires")
                if expiry is not None and (
                    isinstance(expiry, bool)
                    or not isinstance(expiry, (int, float))
                    or not math.isfinite(expiry)
                ):
                    raise ValueError("Invalid reset expiry")
            pending = account.get("pending")
            if pending is not None and (
                not isinstance(pending, dict)
                or set(pending) != {"creditId", "idempotencyKey"}
                or not all(isinstance(v, str) and v for v in pending.values())
                or pending["creditId"] not in account["credits"]
            ):
                raise ValueError("Invalid pending reset; preserve state and inspect manually")
        return state

    def save(self, state: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = self.path.with_suffix(".tmp")
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(state, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(self.path)
        directory = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    @contextmanager
    def locked(self, dry_run: bool = False):
        if dry_run:
            yield self.load()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = os.open(
            self.path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Reset manager busy; retry shortly") from exc
            yield self.load()
        finally:
            os.close(descriptor)


def timestamp(value: float | None) -> str:
    return (
        datetime.fromtimestamp(value).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        if value is not None
        else "non programmato"
    )


def parse_schedule(value: str, now: float, expires: float) -> float:
    if len(value) == 5:
        clock = datetime.strptime(value, "%H:%M").time()
        date = datetime.fromtimestamp(now).date()
        target = datetime.combine(date, clock).astimezone().timestamp()
    else:
        date_time = datetime.fromisoformat(value)
        if date_time.tzinfo is None:
            raise ValueError("Use HH:MM today, or ISO date/time with explicit UTC offset")
        target = date_time.timestamp()
    if not now < target < expires:
        raise ValueError("Schedule must be in the future and before this reset expires")
    return target


def due_at(state: dict, account: dict, credit: dict) -> float | None:
    policy = effective_policy(state, account, credit)
    if (
        policy.mode == "off"
        or credit.get("done")
        or not credit.get("available")
        or credit.get("expires") is None
    ):
        return None
    if credit.get("at") is not None:
        return credit["at"]
    return credit["expires"] - policy.margin * 60 if policy.mode == "auto" else None


def credit_view(state: dict, account: dict, credit: dict) -> dict[str, Any]:
    policy = effective_policy(state, account, credit)
    due = due_at(state, account, credit)
    text = f"🔁 Reset {credit['token']} · {policy.mode}\nScade: {timestamp(credit['expires'])}\nConsumo: {timestamp(due)}"
    if account.get("limits"):
        text += "\n" + account["limits"]
    if credit.get("result"):
        text += f"\nUltimo esito: {credit['result']}"
    return {
        "text": text,
        "token": credit["token"],
        "revision": credit["revision"],
        "due": due,
        "expires": credit["expires"],
        "mode": policy.mode,
    }


def keyboard(card: dict) -> dict:
    def button(text: str, action: str) -> dict:
        return {"text": text, "callback_data": f"rs:{action}:{card['token']}:{card['revision']}"}

    return {
        "inline_keyboard": [
            [button("Usa ora", "use"), button("Non usare", "skip")],
            [button("Usa a scadenza (auto)", "auto"), button("Programma", "schedule")],
        ]
    }
