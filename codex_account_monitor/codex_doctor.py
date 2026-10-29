"""Read-only checks for common local Codex ping installation problems."""

from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
from pathlib import Path

from codex_account_monitor import codex_status, telegram_client
from codex_account_monitor.codex_status import (
    build_account_snapshot,
    call_codex_app_server,
    resolve_codex_binary_with_warning,
)

CODEX_PING_BOT_SERVICE = "codex-ping-bot.service"
CODEX_PING_SERVICE = "codex-ping.service"
CODEX_PING_TIMER = "codex-ping.timer"
CODEX_WEEKLY_WATCH_SERVICE = "codex-weekly-watch.service"
CODEX_WEEKLY_WATCH_TIMER = "codex-weekly-watch.timer"
CODEX_REMOTE_CONTROL_SERVICE = "codex-remote-control.service"
ONESHOT_SERVICE_TIMERS = {
    CODEX_PING_SERVICE: CODEX_PING_TIMER,
    CODEX_WEEKLY_WATCH_SERVICE: CODEX_WEEKLY_WATCH_TIMER,
}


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


def _check(status: str, label: str, detail: str) -> str:
    return f"[{status}] {label}: {detail}"


def _expected_oneshot_status(service_name: str) -> str | None:
    """Describe an idle oneshot as healthy when its timer is armed and no run failed."""
    timer_name = ONESHOT_SERVICE_TIMERS.get(service_name)
    if timer_name is None:
        return None
    timer_status = systemd_user_service_status(timer_name)
    if not timer_status.startswith("✅"):
        return None
    result = systemd_user_property(service_name, "Result").lower()
    exit_status = systemd_user_property(service_name, "ExecMainStatus")
    if result not in ("success", "n/a") or exit_status not in ("0", "n/a"):
        return None
    exit_timestamp = systemd_user_property(service_name, "ExecMainExitTimestamp")
    last_run = "last run succeeded" if exit_timestamp != "n/a" else "no failed run recorded"
    return f"inactive between runs; {timer_name} active; {last_run}"


def _directory_check(label: str, directory: Path) -> str:
    try:
        if not directory.is_dir():
            if directory.exists():
                return _check("WARN", label, f"{directory} is not a directory")
            return _check("WARN", label, f"{directory} does not exist; left unchanged")
        if os.access(directory, os.W_OK | os.X_OK):
            return _check("OK", label, f"{directory} is writable")
        return _check("WARN", label, f"{directory} is not writable")
    except OSError:
        return _check("UNAVAILABLE", label, "directory permissions could not be checked")


def build_doctor_summary(
    args: argparse.Namespace,
    default_env_file: Path,
    env_load_error: str | None = None,
) -> str:
    """Run independent probes and keep failures isolated from each other."""
    checks = ["🩺 Diagnostica locale (sola lettura)"]
    codex_bin = None
    binary_warning = False
    try:
        codex_bin, warning = resolve_codex_binary_with_warning(args.shell)
        binary_warning = warning is not None
    except (OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired) as exc:
        checks.append(
            _check(
                "UNAVAILABLE",
                "Codex CLI",
                f"executable could not be resolved ({type(exc).__name__})",
            )
        )
    else:
        try:
            version = subprocess.run(
                [codex_bin, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=5,
            )
        except (OSError, TimeoutError, subprocess.TimeoutExpired) as exc:
            checks.append(
                _check(
                    "WARN", "Codex CLI", f"{codex_bin}; version probe failed ({type(exc).__name__})"
                )
            )
        else:
            version_text = (version.stdout or version.stderr).strip().splitlines()
            version_label = version_text[0][:120] if version_text else "version unavailable"
            status = "OK" if version.returncode == 0 and not binary_warning else "WARN"
            checks.append(_check(status, "Codex CLI", f"{codex_bin}; {version_label}"))

    if codex_bin is None:
        checks.append(_check("UNAVAILABLE", "Codex app-server/login", "Codex CLI is unavailable"))
    else:
        try:
            snapshot = build_account_snapshot(call_codex_app_server(args.rpc_timeout, codex_bin))
        except (OSError, RuntimeError, ValueError, TimeoutError, subprocess.TimeoutExpired) as exc:
            checks.append(
                _check(
                    "UNAVAILABLE",
                    "Codex app-server/login",
                    f"probe failed ({type(exc).__name__})",
                )
            )
        else:
            if snapshot.auth_problem:
                checks.append(
                    _check("WARN", "Codex app-server/login", "authentication unavailable")
                )
            elif snapshot.logged_in:
                checks.append(_check("OK", "Codex app-server/login", "authenticated"))
            else:
                checks.append(
                    _check("WARN", "Codex app-server/login", "authentication state unknown")
                )

    env_file = Path(os.environ.get("CODEX_PING_ENV_FILE", str(default_env_file))).expanduser()
    try:
        env_file_exists = env_file.is_file()
    except OSError:
        env_file_exists = False
    env_status = "OK" if env_file_exists else "WARN"
    env_detail = f"{env_file} {'exists' if env_file_exists else 'not found'}"
    if env_load_error is not None:
        env_status = "WARN"
        env_detail = f"{env_file} could not be read ({env_load_error})"
    checks.append(
        _check(
            env_status,
            "Environment file",
            env_detail,
        )
    )
    invalid_settings = getattr(args, "doctor_config_warnings", ())
    if invalid_settings:
        checks.append(
            _check(
                "WARN",
                "Typed environment settings",
                f"invalid values ignored for {', '.join(invalid_settings)}",
            )
        )

    token_configured = bool(args.telegram_token)
    chat_configured = bool(args.telegram_chat_id)
    checks.append(
        _check(
            "OK" if token_configured and chat_configured else "WARN",
            "Telegram configuration",
            f"bot token {'set' if token_configured else 'missing'}; chat ID {'set' if chat_configured else 'missing'}",
        )
    )

    try:
        user_ids = telegram_client.parse_allowed_user_ids(args.telegram_allowed_user_ids)
    except (TypeError, ValueError) as exc:
        checks.append(
            _check(
                "WARN", "Telegram user allowlist", f"invalid configuration ({type(exc).__name__})"
            )
        )
    else:
        checks.append(
            _check(
                "OK" if user_ids else "WARN",
                "Telegram user allowlist",
                f"{len(user_ids)} valid IDs" if user_ids else "not configured",
            )
        )

    try:
        chat_ids = telegram_client.parse_allowed_chat_ids(
            args.telegram_allowed_chat_ids, args.telegram_chat_id
        )
    except (TypeError, ValueError) as exc:
        checks.append(
            _check(
                "WARN", "Telegram chat allowlist", f"invalid configuration ({type(exc).__name__})"
            )
        )
    else:
        checks.append(
            _check(
                "OK" if chat_ids else "WARN",
                "Telegram chat allowlist",
                f"{len(chat_ids)} valid IDs" if chat_ids else "not configured",
            )
        )

    units = (
        CODEX_PING_BOT_SERVICE,
        CODEX_PING_SERVICE,
        CODEX_PING_TIMER,
        CODEX_WEEKLY_WATCH_SERVICE,
        CODEX_WEEKLY_WATCH_TIMER,
        CODEX_REMOTE_CONTROL_SERVICE,
    )
    for unit in units:
        try:
            status_text = systemd_user_service_status(unit)
        except (OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired) as exc:
            checks.append(
                _check(
                    "UNAVAILABLE", f"systemd --user {unit}", f"probe failed ({type(exc).__name__})"
                )
            )
            continue
        if status_text.startswith("✅"):
            status = "OK"
        elif unit in ONESHOT_SERVICE_TIMERS:
            try:
                expected_status = _expected_oneshot_status(unit)
            except (OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired):
                expected_status = None
            if expected_status is not None:
                checks.append(_check("OK", f"systemd --user {unit}", expected_status))
                continue
            status = "WARN"
        elif any(
            term in status_text.lower() for term in ("bus", "not been booted", "command not found")
        ):
            status = "UNAVAILABLE"
        else:
            status = "WARN"
        checks.append(_check(status, f"systemd --user {unit}", status_text.split(": ", 1)[-1]))

    try:
        linger = user_lingering_status()
    except (OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired) as exc:
        checks.append(
            _check("UNAVAILABLE", "User lingering", f"probe failed ({type(exc).__name__})")
        )
    else:
        status = "OK" if linger == "yes" else "WARN" if linger == "no" else "UNAVAILABLE"
        checks.append(_check(status, "User lingering", linger))

    try:
        codex_status.fetch_reset_credits(args.reset_credits_timeout)
    except (OSError, RuntimeError, ValueError, TimeoutError, KeyError) as exc:
        checks.append(
            _check(
                "UNAVAILABLE",
                "Reset-credit endpoint",
                f"best-effort probe failed ({type(exc).__name__})",
            )
        )
    else:
        checks.append(_check("OK", "Reset-credit endpoint", "reachable; response parsed"))

    state_directory = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    checks.append(_directory_check("State directory", state_directory / codex_status.APP_NAME))
    checks.append(_directory_check("Log directory", Path(tempfile.gettempdir())))
    checks.append("Nessun ping, riavvio, invio Telegram o modifica di file eseguiti.")
    return "\n".join(checks)
