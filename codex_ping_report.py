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
import getpass
import os
import shlex
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
import time
import shutil
import queue
import threading
from pathlib import Path
from typing import Any, Dict, Optional
from urllib import error, request

APP_NAME = "codex_ping_report"
DEFAULT_COMMAND = (
    "codex exec --skip-git-repo-check --ignore-rules --ignore-user-config "
    "--model gpt-5.4-mini -C /tmp "
    "-c 'model_reasoning_effort=\"none\"' -c 'model_reasoning_summary=\"none\"' "
    "-c 'web_search=\"disabled\"' "
    "--disable image_generation --disable shell_tool --disable apps --disable plugins "
    "--disable multi_agent --disable browser_use --disable browser_use_external "
    "--disable computer_use --disable tool_call_mcp_elicitation --disable goals "
    "--disable hooks --disable plugin_sharing --disable workspace_dependencies "
    "'Reply exactly: pong. Do not inspect files. Do not run tools.'"
)
DEFAULT_SHELL = "bash"
DEFAULT_COMMAND_TIMEOUT = 2 * 60 * 60
DEFAULT_RPC_TIMEOUT = 20
DEFAULT_RESET_CREDITS_TIMEOUT = 20
DEFAULT_REPORT_FORMAT = "minimal"
DEFAULT_PRIMARY_WARN_PERCENT = 90.0
DEFAULT_WEEKLY_WARN_PERCENT = 95.0
TELEGRAM_API_BASE = "https://api.telegram.org"
CODEX_RESET_CREDITS_URL = "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits"
DEFAULT_ENV_FILE = Path(__file__).resolve().with_name(".env")
DEFAULT_CODEX_BIN = "codex"
DEFAULT_TELEGRAM_POLL_TIMEOUT = 30
CODEX_REMOTE_CONTROL_SERVICE = "codex-remote-control.service"


@dataclass(frozen=True)
class CodexRateWindow:
    label: str
    used_percent: float
    reset_at: Optional[int]
    window_duration_mins: Optional[int] = None

    @property
    def remaining_percent(self) -> float:
        return max(0.0, 100.0 - self.used_percent)


@dataclass(frozen=True)
class CodexCredits:
    has_credits: Optional[bool]
    unlimited: Optional[bool]
    balance: Optional[float]


@dataclass(frozen=True)
class CodexRateLimitResetCredit:
    status: Optional[str]
    granted_at: Optional[int]
    expires_at: Optional[int]
    title: Optional[str] = None


@dataclass(frozen=True)
class CodexRateLimitResetCredits:
    available_count: Optional[int]
    credits: tuple[CodexRateLimitResetCredit, ...]


@dataclass(frozen=True)
class CodexAccountSnapshot:
    logged_in: bool
    requires_openai_auth: bool
    auth_mode: Optional[str] = None
    email: Optional[str] = None
    plan_type: Optional[str] = None
    auth_error: Optional[str] = None
    rate_error: Optional[str] = None
    primary: Optional[CodexRateWindow] = None
    secondary: Optional[CodexRateWindow] = None
    credits: Optional[CodexCredits] = None
    reset_credits: Optional[CodexRateLimitResetCredits] = None
    reset_credits_error: Optional[str] = None
    raw_account: Optional[Dict[str, Any]] = None
    raw_rate_limits: Optional[Dict[str, Any]] = None

    @property
    def auth_status_label(self) -> str:
        if self.auth_error:
            return f"auth error: {self.auth_error}"
        if not self.logged_in and self.requires_openai_auth:
            return "not authenticated"
        if self.auth_mode:
            label = self.auth_mode
            if self.plan_type:
                label = f"{label} ({self.plan_type})"
            if self.email:
                label = f"{label} {self.email}"
            return label
        return "unknown"

    @property
    def auth_problem(self) -> bool:
        return bool(self.auth_error) or (not self.logged_in and self.requires_openai_auth)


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


def resolve_codex_binary(shell: str) -> str:
    configured = os.environ.get("CODEX_BIN", "").strip()
    if configured:
        return configured

    local = shutil.which(DEFAULT_CODEX_BIN)
    if local:
        return local

    probe = subprocess.run(
        [shell, "-lc", f"command -v {shlex.quote(DEFAULT_CODEX_BIN)}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    resolved = probe.stdout.strip()
    if resolved:
        return resolved

    raise FileNotFoundError(
        "Unable to locate the codex binary. Set CODEX_BIN or ensure `codex` is on PATH."
    )


def build_codex_env(codex_bin: str) -> Dict[str, str]:
    env = os.environ.copy()
    codex_dir = str(Path(codex_bin).parent)
    env.setdefault("HOME", str(Path.home()))
    env.setdefault("USER", getpass.getuser())
    env.setdefault("LOGNAME", env["USER"])
    env.setdefault("SHELL", "/bin/bash")
    env.setdefault("TERM", "xterm-256color")
    env.setdefault("LANG", "C.UTF-8")
    env.setdefault("LC_ALL", env.get("LANG", "C.UTF-8"))
    env.setdefault("LC_CTYPE", env.get("LANG", "C.UTF-8"))
    env.setdefault("NO_COLOR", "1")
    existing_path = env.get("PATH", "")
    env["PATH"] = f"{codex_dir}:{existing_path}" if existing_path else codex_dir
    env.setdefault("NVM_BIN", codex_dir)
    return env


def format_timestamp(value: Optional[int]) -> str:
    if value is None:
        return "n/a"
    return datetime.fromtimestamp(value).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def parse_iso_timestamp(value: Any) -> Optional[int]:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        return int(datetime.fromisoformat(normalized).timestamp())
    except ValueError:
        return None


def format_duration(seconds: float) -> str:
    whole_seconds = int(round(seconds))
    prefix = "in " if whole_seconds >= 0 else "overdue by "
    remaining = abs(whole_seconds)
    days, remaining = divmod(remaining, 86400)
    hours, remaining = divmod(remaining, 3600)
    minutes, seconds = divmod(remaining, 60)

    if days:
        parts = [f"{days}d", f"{hours}h"]
    elif hours:
        parts = [f"{hours}h", f"{minutes}m"]
    elif minutes:
        parts = [f"{minutes}m", f"{seconds}s"]
    else:
        parts = [f"{seconds}s"]
    return prefix + " ".join(parts)


def format_excerpt(text: str, limit: int = 4000) -> str:
    cleaned = text.rstrip()
    if not cleaned:
        return ""
    if len(cleaned) <= limit:
        return cleaned
    return f"{cleaned[: limit - 20].rstrip()}\n...[truncated]"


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


def json_rpc_request(method: str, request_id: Optional[int] = None, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"method": method}
    if request_id is not None:
        payload["id"] = request_id
    if params is not None:
        payload["params"] = params
    return payload


def load_codex_auth_tokens() -> Dict[str, str]:
    auth_path = Path(os.environ.get("CODEX_AUTH_FILE", str(Path.home() / ".codex" / "auth.json")))
    auth = json.loads(auth_path.read_text(encoding="utf-8"))
    tokens = auth.get("tokens")
    if not isinstance(tokens, dict):
        raise RuntimeError(f"Codex auth file has no tokens object: {auth_path}")
    access_token = tokens.get("access_token")
    account_id = tokens.get("account_id")
    if not isinstance(access_token, str) or not access_token:
        raise RuntimeError(f"Codex auth file has no access_token: {auth_path}")
    if not isinstance(account_id, str) or not account_id:
        raise RuntimeError(f"Codex auth file has no account_id: {auth_path}")
    return {"access_token": access_token, "account_id": account_id}


def parse_reset_credits(payload: Dict[str, Any]) -> CodexRateLimitResetCredits:
    raw_count = payload.get("available_count")
    available_count = None
    if raw_count is not None:
        try:
            available_count = int(raw_count)
        except (TypeError, ValueError):
            available_count = None

    parsed_credits: list[CodexRateLimitResetCredit] = []
    raw_credits = payload.get("credits")
    if isinstance(raw_credits, list):
        for item in raw_credits:
            if not isinstance(item, dict):
                continue
            parsed_credits.append(
                CodexRateLimitResetCredit(
                    status=item.get("status") if isinstance(item.get("status"), str) else None,
                    granted_at=parse_iso_timestamp(item.get("granted_at")),
                    expires_at=parse_iso_timestamp(item.get("expires_at")),
                    title=item.get("title") if isinstance(item.get("title"), str) else None,
                )
            )

    parsed_credits.sort(key=lambda credit: credit.expires_at if credit.expires_at is not None else sys.maxsize)
    return CodexRateLimitResetCredits(
        available_count=available_count,
        credits=tuple(parsed_credits),
    )


def fetch_reset_credits(timeout: int) -> CodexRateLimitResetCredits:
    tokens = load_codex_auth_tokens()
    req = request.Request(
        CODEX_RESET_CREDITS_URL,
        headers={
            "Authorization": f"Bearer {tokens['access_token']}",
            "ChatGPT-Account-ID": tokens["account_id"],
            "OpenAI-Beta": "codex-1",
            "originator": "Codex Desktop",
        },
    )
    with request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise RuntimeError("Codex reset-credit endpoint returned a non-object payload")
    return parse_reset_credits(payload)


def call_codex_app_server(timeout: int, codex_bin: str) -> Dict[str, Any]:
    proc_env = build_codex_env(codex_bin)
    proc = subprocess.Popen(
        [codex_bin, "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=proc_env,
    )
    if proc.stdin is None or proc.stdout is None or proc.stderr is None:
        proc.kill()
        raise RuntimeError("Failed to start codex app-server I/O pipes")

    responses: Dict[int, Dict[str, Any]] = {}
    notifications: list[Dict[str, Any]] = []
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    line_queue: queue.Queue[Optional[tuple[str, str]]] = queue.Queue()

    def send(message: Dict[str, Any]) -> None:
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def reader(stream, source: str) -> None:
        for line in iter(stream.readline, ""):
            line_queue.put((source, line))
        line_queue.put(None)

    reader_threads = [
        threading.Thread(target=reader, args=(proc.stdout, "stdout"), daemon=True),
        threading.Thread(target=reader, args=(proc.stderr, "stderr"), daemon=True),
    ]
    for thread in reader_threads:
        thread.start()

    def read_until(expected_ids: set[int], deadline: float) -> None:
        finished_streams = 0
        while expected_ids - responses.keys():
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            try:
                line = line_queue.get(timeout=remaining)
            except queue.Empty:
                continue
            if line is None:
                finished_streams += 1
                if finished_streams >= 2:
                    break
                continue
            source, raw_line = line
            if source == "stdout":
                stdout_lines.append(raw_line)
            else:
                stderr_lines.append(raw_line)
            try:
                message = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            if "id" in message:
                try:
                    responses[int(message["id"])] = message
                except (TypeError, ValueError):
                    continue
            else:
                notifications.append(message)

    try:
        send(
            json_rpc_request(
                "initialize",
                1,
                {
                    "clientInfo": {
                        "name": APP_NAME,
                        "title": "Codex Ping Report",
                        "version": "0.1.0",
                    },
                    "capabilities": {},
                },
            )
        )
        read_until({1}, time.time() + timeout)
        if 1 not in responses:
            raise RuntimeError("codex app-server did not respond to initialize")

        send(json_rpc_request("initialized", None, {}))
        send(json_rpc_request("account/read", 2, {"refreshToken": True}))
        send(json_rpc_request("account/rateLimits/read", 3, {}))
        read_until({2, 3}, time.time() + timeout)
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
        for thread in reader_threads:
            thread.join(timeout=2)

    stdout = "".join(stdout_lines)
    stderr = "".join(stderr_lines)

    error_text = None
    if 2 not in responses or 3 not in responses:
        missing = ", ".join(str(value) for value in sorted({2, 3} - responses.keys()))
        error_text = f"codex app-server did not return expected responses: {missing}"

    return {
        "error": error_text,
        "stdout": stdout,
        "stderr": stderr,
        "responses": responses,
        "notifications": notifications,
    }


def parse_rate_window(label: str, payload: Optional[Dict[str, Any]]) -> Optional[CodexRateWindow]:
    if not payload:
        return None
    used = payload.get("usedPercent")
    if used is None:
        return None
    try:
        used_percent = float(used)
    except (TypeError, ValueError):
        return None
    reset_at = payload.get("resetsAt")
    if reset_at is not None:
        try:
            reset_at = int(reset_at)
        except (TypeError, ValueError):
            reset_at = None
    window_duration_mins = payload.get("windowDurationMins")
    if window_duration_mins is not None:
        try:
            window_duration_mins = int(window_duration_mins)
        except (TypeError, ValueError):
            window_duration_mins = None
    return CodexRateWindow(
        label=label,
        used_percent=used_percent,
        reset_at=reset_at,
        window_duration_mins=window_duration_mins,
    )


def parse_credits(payload: Optional[Dict[str, Any]]) -> Optional[CodexCredits]:
    if not isinstance(payload, dict):
        return None
    raw_balance = payload.get("balance")
    balance = None
    if raw_balance is not None:
        try:
            balance = float(raw_balance)
        except (TypeError, ValueError):
            balance = None
    return CodexCredits(
        has_credits=payload.get("hasCredits") if isinstance(payload.get("hasCredits"), bool) else None,
        unlimited=payload.get("unlimited") if isinstance(payload.get("unlimited"), bool) else None,
        balance=balance,
    )


def build_account_snapshot(rpc_payload: Dict[str, Any]) -> CodexAccountSnapshot:
    responses = rpc_payload.get("responses", {})
    stdout = rpc_payload.get("stdout", "")
    stderr = rpc_payload.get("stderr", "")
    error_text = rpc_payload.get("error")

    account_response = responses.get(2, {})
    rate_response = responses.get(3, {})

    account_error = None
    rate_error = None

    account_result = account_response.get("result")
    rate_result = rate_response.get("result")

    if account_response.get("error"):
        account_error = str(account_response["error"])
    if rate_response.get("error"):
        rate_error = str(rate_response["error"])

    account = account_result.get("account") if isinstance(account_result, dict) else None
    requires_auth = bool(account_result.get("requiresOpenaiAuth")) if isinstance(account_result, dict) else True

    logged_in = bool(account)
    auth_mode = account.get("type") if isinstance(account, dict) else None
    email = account.get("email") if isinstance(account, dict) else None
    plan_type = account.get("planType") if isinstance(account, dict) else None

    primary = None
    secondary = None
    credits = None
    if isinstance(rate_result, dict):
        rate_limits = rate_result.get("rateLimits")
        if not isinstance(rate_limits, dict):
            by_id = rate_result.get("rateLimitsByLimitId")
            if isinstance(by_id, dict):
                rate_limits = by_id.get("codex")
        if isinstance(rate_limits, dict):
            primary = parse_rate_window("5h", rate_limits.get("primary"))
            secondary = parse_rate_window("weekly", rate_limits.get("secondary"))
            credits = parse_credits(rate_limits.get("credits"))

    if account_error is None and error_text and not logged_in:
        account_error = error_text
    if rate_error is None and error_text and not (primary or secondary):
        rate_error = error_text

    if stdout.strip() == "" and stderr.strip() and not (primary or secondary):
        rate_error = rate_error or stderr.strip().splitlines()[-1]

    return CodexAccountSnapshot(
        logged_in=logged_in,
        requires_openai_auth=requires_auth,
        auth_mode=auth_mode,
        email=email,
        plan_type=plan_type,
        auth_error=account_error,
        rate_error=rate_error,
        primary=primary,
        secondary=secondary,
        credits=credits,
        raw_account=account if isinstance(account, dict) else None,
        raw_rate_limits=rate_result.get("rateLimits") if isinstance(rate_result, dict) else None,
    )


def add_reset_credits(snapshot: CodexAccountSnapshot, timeout: int) -> CodexAccountSnapshot:
    if snapshot.auth_problem:
        return snapshot
    try:
        reset_credits = fetch_reset_credits(timeout)
    except (OSError, error.URLError, RuntimeError, json.JSONDecodeError, KeyError) as exc:
        return replace(snapshot, reset_credits_error=str(exc))
    return replace(snapshot, reset_credits=reset_credits, reset_credits_error=None)


def format_window(window: Optional[CodexRateWindow]) -> str:
    if window is None:
        return "n/a"
    reset = format_timestamp(window.reset_at)
    reset_in = ""
    if window.reset_at is not None:
        reset_dt = datetime.fromtimestamp(window.reset_at).astimezone()
        reset_in = f" ({format_duration((reset_dt - datetime.now().astimezone()).total_seconds())})"
    if window.window_duration_mins is not None:
        duration = f"{window.window_duration_mins}m"
    else:
        duration = "n/a"
    return (
        f"{window.label}: {window.used_percent:.1f}% used, "
        f"{window.remaining_percent:.1f}% left, reset {reset}{reset_in}, window {duration}"
    )


def format_credits(credits: Optional[CodexCredits]) -> str:
    if credits is None:
        return "Crediti: unavailable"
    if credits.unlimited:
        return "Crediti: unlimited"
    if credits.balance is not None:
        return f"Crediti: {credits.balance:g} residui"
    if credits.has_credits:
        return "Crediti: disponibili, saldo non esposto da Codex"
    if credits.has_credits is False:
        return "Crediti: non disponibili"
    return "Crediti: stato sconosciuto"


def format_reset_credit_detail(credit: CodexRateLimitResetCredit) -> str:
    granted = format_timestamp(credit.granted_at)
    expires = format_timestamp(credit.expires_at)
    expires_in = ""
    if credit.expires_at is not None:
        expires_dt = datetime.fromtimestamp(credit.expires_at).astimezone()
        expires_in = f" ({format_duration((expires_dt - datetime.now().astimezone()).total_seconds())})"
    status = credit.status or "unknown"
    return f"{status}: granted {granted}, expires {expires}{expires_in}"


def format_reset_credits(reset_credits: Optional[CodexRateLimitResetCredits]) -> str:
    if reset_credits is None:
        return "Reset manuali: unavailable"
    count = reset_credits.available_count
    if count is None:
        count = sum(1 for credit in reset_credits.credits if credit.status == "available")
    suffix = "disponibile" if count == 1 else "disponibili"
    lines = [f"Reset manuali: {count} {suffix}"]
    lines.extend(f"- {format_reset_credit_detail(credit)}" for credit in reset_credits.credits)
    return "\n".join(lines)


def build_alerts(
    snapshot: CodexAccountSnapshot,
    primary_warn_percent: float,
    weekly_warn_percent: float,
) -> list[str]:
    alerts = []
    if snapshot.auth_problem:
        alerts.append("Auth invalid, expired, or missing. Run `codex login` on the host.")
    if snapshot.primary and snapshot.primary.used_percent >= primary_warn_percent:
        alerts.append(
            f"5h usage is high: {snapshot.primary.used_percent:.1f}% usato "
            f"(soglia {primary_warn_percent:.1f}%)."
        )
    if snapshot.secondary and snapshot.secondary.used_percent >= weekly_warn_percent:
        alerts.append(
            f"Weekly usage is high: {snapshot.secondary.used_percent:.1f}% usato "
            f"(soglia {weekly_warn_percent:.1f}%)."
        )
    return alerts


def format_alert_minimal(alert: str) -> str:
    if alert.startswith("Auth "):
        return "⚠️ Auth scaduta o non valida. Esegui `codex login` sull'host."
    if alert.startswith("5h usage is high:"):
        return "⚠️ Uso 5h alto: " + alert.split(": ", 1)[1]
    if alert.startswith("Weekly usage is high:"):
        return "⚠️ Uso settimanale alto: " + alert.split(": ", 1)[1]
    return f"⚠️ {alert}"


def format_window_minimal(window: Optional[CodexRateWindow]) -> str:
    if window is None:
        return "n/a"
    reset = format_timestamp(window.reset_at)
    reset_in = ""
    if window.reset_at is not None:
        reset_dt = datetime.fromtimestamp(window.reset_at).astimezone()
        reset_in = f" ({format_duration((reset_dt - datetime.now().astimezone()).total_seconds())})"
    return (
        f"📊 {window.label}\n"
        f"   • {window.used_percent:.1f}% usato · {window.remaining_percent:.1f}% residuo\n"
        f"   ↻ Reset: {reset}{reset_in}"
    )


def format_reset_credits_minimal(reset_credits: CodexRateLimitResetCredits) -> str:
    count = reset_credits.available_count
    if count is None:
        count = sum(1 for credit in reset_credits.credits if credit.status == "available")
    suffix = "disponibile" if count == 1 else "disponibili"
    lines = [f"🔁 Reset manuali: {count} {suffix}"]
    next_expiring = next((credit for credit in reset_credits.credits if credit.expires_at is not None), None)
    if next_expiring:
        expires_dt = datetime.fromtimestamp(next_expiring.expires_at).astimezone()
        expires_in = format_duration((expires_dt - datetime.now().astimezone()).total_seconds())
        lines.append(f"   • Prossima scadenza: {format_timestamp(next_expiring.expires_at)} ({expires_in})")
    return "\n".join(lines)


def build_full_summary(run: CommandRun, snapshot: CodexAccountSnapshot, alerts: list[str]) -> str:
    lines = [
        f"Codex report finished at {run.finished_at.strftime('%Y-%m-%d %H:%M:%S %Z')}",
        f"Exit code: {run.returncode}",
        f"Codex auth: {snapshot.auth_status_label}",
    ]
    if run.command == "status-only":
        lines.insert(1, "Mode: status-only")
    else:
        lines.insert(1, f"Command: {run.shell} -lc {run.command}")

    if run.stdout.strip():
        lines.append("Codex response:")
        lines.append(format_excerpt(run.stdout))

    if run.stderr.strip():
        lines.append("Codex stderr:")
        lines.append(format_excerpt(run.stderr))

    if alerts:
        lines.append("Alerts:")
        lines.extend(f"- {alert}" for alert in alerts)

    if snapshot.credits:
        lines.append(format_credits(snapshot.credits))
    if snapshot.reset_credits:
        lines.append(format_reset_credits(snapshot.reset_credits))
    elif snapshot.reset_credits_error:
        lines.append(f"Reset manuali: unavailable ({snapshot.reset_credits_error})")

    if snapshot.rate_error:
        lines.append(f"Rate limits: unavailable ({snapshot.rate_error})")
    else:
        if snapshot.primary:
            lines.append(format_window(snapshot.primary))
        if snapshot.secondary:
            lines.append(format_window(snapshot.secondary))
        if not snapshot.primary and not snapshot.secondary:
            lines.append("Rate limits: unavailable (no quota data returned)")

    return "\n".join(lines)


def build_minimal_summary(run: CommandRun, snapshot: CodexAccountSnapshot, alerts: list[str]) -> str:
    title = "Codex status" if run.command == "status-only" else "Codex ping"
    lines = [
        f"✨ {title}: ok" if run.returncode == 0 else f"❌ {title}: failed (exit {run.returncode})",
        f"🔐 Login: {snapshot.auth_status_label}",
    ]

    if alerts:
        lines.append("")
        lines.extend(format_alert_minimal(alert) for alert in alerts)

    if snapshot.credits:
        lines.append(f"💳 {format_credits(snapshot.credits).removeprefix('Crediti: ')}")
    if snapshot.reset_credits:
        lines.append(format_reset_credits_minimal(snapshot.reset_credits))
    elif snapshot.reset_credits_error:
        lines.append(f"🔁 Reset manuali: unavailable ({snapshot.reset_credits_error})")

    if snapshot.rate_error:
        lines.append(f"📈 Limiti: unavailable ({snapshot.rate_error})")
    else:
        if snapshot.primary:
            lines.append("")
            lines.append(format_window_minimal(snapshot.primary))
        if snapshot.secondary:
            if snapshot.primary:
                lines.append("")
            lines.append(format_window_minimal(snapshot.secondary))
        if not snapshot.primary and not snapshot.secondary:
            lines.append("📈 Limiti: unavailable (no quota data returned)")

    return "\n".join(lines)


def build_summary(
    run: CommandRun,
    snapshot: CodexAccountSnapshot,
    report_format: str,
    alerts: list[str],
) -> str:
    if report_format == "full":
        return build_full_summary(run, snapshot, alerts)
    return build_minimal_summary(run, snapshot, alerts)


def telegram_post_json(token: str, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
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


def telegram_post_document(token: str, chat_id: str, caption: str, log_path: Path) -> Dict[str, Any]:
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


def send_telegram_report(token: str, chat_id: str, summary: str, log_path: Path, report_format: str) -> None:
    errors = []
    try:
        telegram_post_json(token, "sendMessage", {"chat_id": chat_id, "text": summary})
    except Exception as exc:  # pragma: no cover - best-effort delivery path
        errors.append(f"sendMessage failed: {exc}")

    if report_format == "full":
        try:
            telegram_post_document(token, chat_id, "Log completo in allegato.", log_path)
        except Exception as exc:  # pragma: no cover - best-effort delivery path
            errors.append(f"sendDocument failed: {exc}")

    if errors:
        raise RuntimeError("; ".join(errors))


def telegram_get_updates(token: str, offset: Optional[int], timeout: int) -> list[Dict[str, Any]]:
    payload: Dict[str, Any] = {
        "timeout": timeout,
        "allowed_updates": ["message"],
    }
    if offset is not None:
        payload["offset"] = offset
    response = telegram_post_json(token, "getUpdates", payload)
    result = response.get("result", [])
    return result if isinstance(result, list) else []


def parse_allowed_user_ids(raw_value: str, fallback_chat_id: str) -> set[int]:
    raw_value = raw_value.strip()
    values: list[Any]
    if raw_value:
        try:
            parsed = json.loads(raw_value)
        except json.JSONDecodeError:
            values = [item.strip() for item in raw_value.split(",")]
        else:
            values = parsed if isinstance(parsed, list) else [parsed]
    elif fallback_chat_id.strip().lstrip("-").isdigit():
        values = [fallback_chat_id.strip()]
    else:
        values = []

    allowed = set()
    for value in values:
        try:
            allowed.add(int(value))
        except (TypeError, ValueError):
            continue
    return allowed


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
        return f"❌ Remote-control restart failed (exit {restart.returncode})\n{format_excerpt(details, 1200)}"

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


def telegram_help_text() -> str:
    return "\n".join(
        [
            "Comandi disponibili:",
            "/status - legge login, crediti, reset manuali e limiti senza aprire la finestra 5h",
            "/ping - esegue il ping reale e apre/aggiorna la finestra 5h",
            "/restartremote - riavvia il servizio Codex remote-control",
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
    alerts = build_alerts(snapshot, args.primary_warn_percent, args.weekly_warn_percent)
    summary = build_summary(run, snapshot, report_format, alerts)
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
        telegram_post_json(args.telegram_token, "sendMessage", {"chat_id": chat_id, "text": telegram_help_text()})
        return
    if command in {"/restartremote", "/remote", "/restartcodex"}:
        summary = restart_codex_remote_control_service()
        telegram_post_json(args.telegram_token, "sendMessage", {"chat_id": chat_id, "text": summary})
        return

    commands = {
        "/status": (True, "minimal"),
        "/limits": (True, "minimal"),
        "/ping": (False, "minimal"),
        "/fullstatus": (True, "full"),
        "/fullping": (False, "full"),
    }
    if command not in commands:
        telegram_post_json(
            args.telegram_token,
            "sendMessage",
            {"chat_id": chat_id, "text": f"Comando non riconosciuto.\n\n{telegram_help_text()}"},
        )
        return

    status_only, report_format = commands[command]
    summary, log_path, exit_code = run_report(args, status_only=status_only, report_format=report_format)
    try:
        send_telegram_report(args.telegram_token, str(chat_id), summary, log_path, report_format)
    finally:
        cleanup_log(log_path, args.keep_log)
    if exit_code != 0:
        print(f"Telegram command {command} finished with exit code {exit_code}", file=sys.stderr)


def run_telegram_listener(args: argparse.Namespace) -> int:
    if not args.telegram_token:
        print("Telegram listener requires TELEGRAM_BOT_TOKEN.", file=sys.stderr)
        return 1
    allowed_user_ids = parse_allowed_user_ids(args.telegram_allowed_user_ids, args.telegram_chat_id)
    if not allowed_user_ids:
        print("Telegram listener requires TELEGRAM_ALLOWED_USER_IDS or numeric TELEGRAM_CHAT_ID.", file=sys.stderr)
        return 1

    offset = None
    if not args.telegram_replay_updates:
        updates = telegram_get_updates(args.telegram_token, None, 0)
        update_ids = [update.get("update_id") for update in updates if isinstance(update.get("update_id"), int)]
        if update_ids:
            offset = max(update_ids) + 1

    print(f"Listening for Telegram commands from user ids: {sorted(allowed_user_ids)}")
    while True:
        try:
            updates = telegram_get_updates(args.telegram_token, offset, args.telegram_poll_timeout)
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
            send_telegram_report(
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
