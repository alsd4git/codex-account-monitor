"""Codex account, rate-limit, and reset-credit inspection."""

from __future__ import annotations

import getpass
import json
import os
import queue
import shlex
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib import error, request
from urllib.parse import urlparse

APP_NAME = "codex_ping_report"
DEFAULT_CODEX_BIN = "codex"
CODEX_RESET_CREDITS_URL = "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits"
CODEX_APP_SERVER_PROTOCOL_VERSION = "2026-06"
CODEX_RESET_CREDITS_ALLOWED_HOSTS = {"chatgpt.com"}
WINDOW_LABELS_BY_DURATION_MINS = {
    300: "5h",
    10080: "weekly",
}


@dataclass(frozen=True)
class CodexRateWindow:
    label: str
    used_percent: float
    reset_at: int | None
    window_duration_mins: int | None = None

    @property
    def remaining_percent(self) -> float:
        return max(0.0, 100.0 - self.used_percent)


@dataclass(frozen=True)
class CodexCredits:
    has_credits: bool | None
    unlimited: bool | None
    balance: float | None


@dataclass(frozen=True)
class CodexIndividualLimit:
    limit: float | None
    used: float | None
    remaining_percent: float | None
    reset_at: int | None

    @property
    def remaining(self) -> float | None:
        if self.limit is not None and self.used is not None:
            return max(0.0, self.limit - self.used)
        if self.limit is not None and self.remaining_percent is not None:
            return max(0.0, self.limit * self.remaining_percent / 100.0)
        return None


@dataclass(frozen=True)
class CodexRateLimitResetCredit:
    status: str | None
    granted_at: int | None
    expires_at: int | None
    title: str | None = None
    credit_id: str | None = None
    reset_type: str | None = None


@dataclass(frozen=True)
class CodexRateLimitResetCredits:
    available_count: int | None
    credits: tuple[CodexRateLimitResetCredit, ...]


@dataclass(frozen=True)
class CodexAccountSnapshot:
    logged_in: bool
    requires_openai_auth: bool
    auth_mode: str | None = None
    email: str | None = None
    plan_type: str | None = None
    auth_error: str | None = None
    rate_error: str | None = None
    primary: CodexRateWindow | None = None
    secondary: CodexRateWindow | None = None
    credits: CodexCredits | None = None
    individual_limit: CodexIndividualLimit | None = None
    reset_credits: CodexRateLimitResetCredits | None = None
    reset_credits_error: str | None = None
    raw_account: dict[str, Any] | None = None
    raw_rate_limits: dict[str, Any] | None = None
    compatibility_warnings: tuple[str, ...] = ()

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


def _resolve_codex_binary_from_path(shell: str) -> str:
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


def resolve_codex_binary_with_warning(shell: str) -> tuple[str, str | None]:
    configured = os.environ.get("CODEX_BIN", "").strip()
    if configured:
        configured_path = Path(configured).expanduser()
        if configured_path.is_file() and os.access(configured_path, os.X_OK):
            return str(configured_path), None
        if "/" not in configured:
            resolved_configured = shutil.which(configured)
            if resolved_configured:
                return resolved_configured, None

        fallback = _resolve_codex_binary_from_path(shell)
        warning = (
            f"CODEX_BIN non disponibile ({configured}); usato fallback ({fallback}). "
            "Aggiorna o rimuovi CODEX_BIN."
        )
        return fallback, warning

    return _resolve_codex_binary_from_path(shell), None


def resolve_codex_binary(shell: str) -> str:
    return resolve_codex_binary_with_warning(shell)[0]


def build_codex_env(codex_bin: str) -> dict[str, str]:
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


def parse_iso_timestamp(value: Any) -> int | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return int(value)
        except (ValueError, OverflowError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        return int(datetime.fromisoformat(normalized).timestamp())
    except ValueError:
        return None


def json_rpc_request(
    method: str, request_id: int | None = None, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    payload: dict[str, Any] = {"method": method}
    if request_id is not None:
        payload["id"] = request_id
    if params is not None:
        payload["params"] = params
    return payload


def rpc_result_payload(response: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize the supported result envelope for reads and mutation preflight."""
    result = response.get("result")
    if response.get("error") or not isinstance(result, dict):
        return None
    value = result.get("data", result)
    return value if isinstance(value, dict) else None


def load_codex_auth_tokens() -> dict[str, str]:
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


def parse_reset_credits(payload: dict[str, Any]) -> CodexRateLimitResetCredits:
    raw_count = payload.get("availableCount", payload.get("available_count"))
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
                    granted_at=parse_iso_timestamp(item.get("grantedAt", item.get("granted_at"))),
                    expires_at=parse_iso_timestamp(item.get("expiresAt", item.get("expires_at"))),
                    title=item.get("title") if isinstance(item.get("title"), str) else None,
                    credit_id=item.get("id") if isinstance(item.get("id"), str) else None,
                    reset_type=item.get("resetType")
                    if isinstance(item.get("resetType"), str)
                    else None,
                )
            )

    parsed_credits.sort(
        key=lambda credit: credit.expires_at if credit.expires_at is not None else sys.maxsize
    )
    return CodexRateLimitResetCredits(
        available_count=available_count,
        credits=tuple(parsed_credits),
    )


class _NoAuthenticatedRedirects(request.HTTPRedirectHandler):
    """Do not forward Codex bearer credentials to redirected endpoints."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_reset_credits(timeout: int) -> CodexRateLimitResetCredits:
    tokens = load_codex_auth_tokens()
    endpoint = os.environ.get("CODEX_RESET_CREDITS_URL", CODEX_RESET_CREDITS_URL).strip()
    if not endpoint:
        endpoint = CODEX_RESET_CREDITS_URL
    validate_reset_credits_endpoint(endpoint)
    req = request.Request(
        endpoint,
        headers={
            "Authorization": f"Bearer {tokens['access_token']}",
            "ChatGPT-Account-ID": tokens["account_id"],
            "OpenAI-Beta": "codex-1",
            "originator": "Codex Desktop",
        },
    )
    # urllib forwards ordinary request headers on redirects; keep bearer tokens
    # on the original, validated endpoint only.
    try:
        with request.build_opener(_NoAuthenticatedRedirects()).open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except error.HTTPError as exc:
        exc.close()
        raise
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise RuntimeError("Codex reset-credit endpoint returned a non-object payload")
    # Desktop/backend releases have returned both a bare object and an object
    # wrapped in `data` or `result`. Keep this optional endpoint best-effort.
    for wrapper in ("data", "result"):
        wrapped = payload.get(wrapper)
        if isinstance(wrapped, dict) and ("credits" in wrapped or "available_count" in wrapped):
            payload = wrapped
            break
    return parse_reset_credits(payload)


def validate_reset_credits_endpoint(endpoint: str) -> None:
    """Prevent accidental bearer-token delivery to an arbitrary endpoint."""
    parsed = urlparse(endpoint)
    hostname = (parsed.hostname or "").lower()
    is_chatgpt_host = hostname in CODEX_RESET_CREDITS_ALLOWED_HOSTS or hostname.endswith(
        ".chatgpt.com"
    )
    allow_custom = os.environ.get("CODEX_ALLOW_CUSTOM_RESET_CREDITS_URL", "").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if parsed.scheme != "https" or not hostname:
        raise RuntimeError("CODEX_RESET_CREDITS_URL must be an absolute HTTPS URL")
    if not is_chatgpt_host and not allow_custom:
        raise RuntimeError(
            "CODEX_RESET_CREDITS_URL must target chatgpt.com; set "
            "CODEX_ALLOW_CUSTOM_RESET_CREDITS_URL=true only for a trusted proxy"
        )


def call_codex_app_server(
    timeout: int,
    codex_bin: str,
    *,
    consume: dict[str, str] | None = None,
    expected_account_id: str | None = None,
) -> dict[str, Any]:
    if consume is not None:
        if (
            not expected_account_id
            or set(consume) != {"creditId", "idempotencyKey"}
            or not all(isinstance(v, str) and v.strip() for v in consume.values())
        ):
            raise ValueError("A reset requires an account, creditId and idempotencyKey")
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

    responses: dict[int, dict[str, Any]] = {}
    notifications: list[dict[str, Any]] = []
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    line_queue: queue.Queue[tuple[str, str] | None] = queue.Queue()

    def send(message: dict[str, Any]) -> None:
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
        if 1 not in responses or responses[1].get("error"):
            raise RuntimeError("codex app-server did not initialize successfully")

        send(json_rpc_request("initialized", None, {}))
        account_method = os.environ.get("CODEX_ACCOUNT_METHOD", "account/read").strip()
        rate_limits_method = os.environ.get(
            "CODEX_RATE_LIMITS_METHOD", "account/rateLimits/read"
        ).strip()
        send(json_rpc_request(account_method or "account/read", 2, {"refreshToken": True}))
        send(json_rpc_request(rate_limits_method or "account/rateLimits/read", 3, {}))
        read_until({2, 3}, time.time() + timeout)
        if consume is not None:
            account_result = rpc_result_payload(responses.get(2, {})) or {}
            rate_result = rpc_result_payload(responses.get(3, {})) or {}
            account = account_result.get("account")
            if (
                not isinstance(account, dict)
                or account.get("type") != "chatgpt"
                or rate_result.get("accountId") != expected_account_id
            ):
                raise RuntimeError(
                    "Account changed or ChatGPT authentication unavailable; reset cancelled"
                )
            send(json_rpc_request("account/rateLimitResetCredit/consume", 4, consume))
            read_until({4}, time.time() + timeout)
            if 4 not in responses or "error" in responses[4]:
                raise RuntimeError("Reset outcome uncertain; reconcile the same idempotency key")
            send(json_rpc_request("account/rateLimits/read", 5, {}))
            read_until({5}, time.time() + timeout)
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

    error_text = None
    if 2 not in responses or 3 not in responses:
        missing = ", ".join(str(value) for value in sorted({2, 3} - responses.keys()))
        error_text = f"codex app-server did not return expected responses: {missing}"

    return {
        "error": error_text,
        "stdout": "".join(stdout_lines),
        "stderr": "".join(stderr_lines),
        "responses": responses,
        "notifications": notifications,
    }


def parse_rate_window(label: str, payload: dict[str, Any] | None) -> CodexRateWindow | None:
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
        label=WINDOW_LABELS_BY_DURATION_MINS.get(window_duration_mins, label),
        used_percent=used_percent,
        reset_at=reset_at,
        window_duration_mins=window_duration_mins,
    )


def parse_credits(payload: dict[str, Any] | None) -> CodexCredits | None:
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
        has_credits=payload.get("hasCredits")
        if isinstance(payload.get("hasCredits"), bool)
        else None,
        unlimited=payload.get("unlimited") if isinstance(payload.get("unlimited"), bool) else None,
        balance=balance,
    )


def parse_individual_limit(payload: dict[str, Any] | None) -> CodexIndividualLimit | None:
    if not isinstance(payload, dict):
        return None

    def parse_float(value: Any) -> float | None:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    raw_reset_at = payload.get("resetsAt", payload.get("resets_at"))
    reset_at = None
    if raw_reset_at is not None:
        try:
            reset_at = int(raw_reset_at)
        except (TypeError, ValueError):
            reset_at = None
    return CodexIndividualLimit(
        limit=parse_float(payload.get("limit")),
        used=parse_float(payload.get("used")),
        remaining_percent=parse_float(
            payload.get("remainingPercent", payload.get("remaining_percent"))
        ),
        reset_at=reset_at,
    )


def build_account_snapshot(rpc_payload: dict[str, Any]) -> CodexAccountSnapshot:
    responses = rpc_payload.get("responses", {})
    stdout = rpc_payload.get("stdout", "")
    stderr = rpc_payload.get("stderr", "")
    error_text = rpc_payload.get("error")

    account_response = responses.get(2, {})
    rate_response = responses.get(3, {})
    account_error = str(account_response["error"]) if account_response.get("error") else None
    rate_error = str(rate_response["error"]) if rate_response.get("error") else None

    account_result = account_response.get("result")
    rate_result = rate_response.get("result")
    compatibility_warnings: list[str] = []
    if isinstance(account_result, dict) and isinstance(account_result.get("data"), dict):
        compatibility_warnings.append("account/read result used the data envelope")
    if isinstance(rate_result, dict) and isinstance(rate_result.get("data"), dict):
        compatibility_warnings.append("rate-limits result used the data envelope")
    account_result = rpc_result_payload(account_response)
    rate_result = rpc_result_payload(rate_response)
    account = account_result.get("account") if isinstance(account_result, dict) else None
    requires_auth_value = None
    if isinstance(account_result, dict):
        requires_auth_value = account_result.get(
            "requiresOpenaiAuth", account_result.get("requires_openai_auth")
        )
    requires_auth = (
        bool(requires_auth_value) if requires_auth_value is not None else not bool(account)
    )

    logged_in = bool(account)
    auth_mode = account.get("type") if isinstance(account, dict) else None
    email = account.get("email") if isinstance(account, dict) else None
    plan_type = account.get("planType") if isinstance(account, dict) else None

    primary = None
    secondary = None
    credits = None
    individual_limit = None
    rate_limits = None
    if isinstance(rate_result, dict):
        rate_limits = rate_result.get("rateLimits")
        if not isinstance(rate_limits, dict):
            rate_limits = rate_result.get("rate_limits")
        if not isinstance(rate_limits, dict):
            by_id = rate_result.get("rateLimitsByLimitId")
            if isinstance(by_id, dict):
                rate_limits = by_id.get("codex")
                if not isinstance(rate_limits, dict):
                    candidates = [
                        (limit_id, value)
                        for limit_id, value in by_id.items()
                        if isinstance(value, dict)
                    ]
                    if len(candidates) == 1:
                        limit_id, rate_limits = candidates[0]
                        compatibility_warnings.append(
                            f"rate limits used the unrecognized limit id {limit_id!r}"
                        )
                    elif len(candidates) > 1:
                        compatibility_warnings.append(
                            "rate limits exposed multiple unknown limit ids; quota selection skipped"
                        )
        if not isinstance(rate_limits, dict) and any(
            key in rate_result for key in ("primary", "secondary", "credits", "individualLimit")
        ):
            rate_limits = rate_result
            compatibility_warnings.append("rate-limits result used a flat payload")
        if isinstance(rate_limits, dict):
            primary = parse_rate_window("5h", rate_limits.get("primary"))
            secondary = parse_rate_window("weekly", rate_limits.get("secondary"))
            credits = parse_credits(rate_limits.get("credits"))
            individual_limit = parse_individual_limit(
                rate_limits.get("individualLimit", rate_limits.get("individual_limit"))
            )
            if rate_limits and not (primary or secondary or credits or individual_limit):
                compatibility_warnings.append(
                    f"malformed rate-limits payload for protocol {CODEX_APP_SERVER_PROTOCOL_VERSION}"
                )
        elif rate_result and not rate_error:
            compatibility_warnings.append(
                f"unrecognized rate-limits payload for protocol {CODEX_APP_SERVER_PROTOCOL_VERSION}"
            )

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
        individual_limit=individual_limit,
        reset_credits=parse_reset_credits(rate_result["rateLimitResetCredits"])
        if isinstance(rate_result, dict)
        and isinstance(rate_result.get("rateLimitResetCredits"), dict)
        else None,
        raw_account=account if isinstance(account, dict) else None,
        raw_rate_limits=rate_limits if isinstance(rate_limits, dict) else None,
        compatibility_warnings=tuple(compatibility_warnings),
    )


def add_reset_credits(snapshot: CodexAccountSnapshot, timeout: int) -> CodexAccountSnapshot:
    if snapshot.auth_problem or snapshot.reset_credits is not None:
        return snapshot
    try:
        reset_credits = fetch_reset_credits(timeout)
    except (OSError, error.URLError, RuntimeError, json.JSONDecodeError, KeyError) as exc:
        return replace(snapshot, reset_credits_error=str(exc))
    return replace(snapshot, reset_credits=reset_credits, reset_credits_error=None)
