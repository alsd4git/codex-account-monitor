"""Formatting helpers for Codex ping reports."""

from __future__ import annotations

from datetime import datetime

from codex_account_monitor.codex_status import (
    CodexAccountSnapshot,
    CodexCredits,
    CodexIndividualLimit,
    CodexRateLimitResetCredit,
    CodexRateLimitResetCredits,
    CodexRateWindow,
)


def format_timestamp(value: int | None) -> str:
    if value is None:
        return "n/a"
    return datetime.fromtimestamp(value).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def format_timestamp_compact(value: int | None, now: datetime) -> str:
    if value is None:
        return "n/a"
    timestamp = datetime.fromtimestamp(value).astimezone()
    date_format = "%d/%m" if timestamp.year == now.year else "%d/%m/%Y"
    return timestamp.strftime(f"{date_format} %H:%M:%S %Z")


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


def format_window(window: CodexRateWindow | None) -> str:
    if window is None:
        return "n/a"
    reset = format_timestamp(window.reset_at)
    reset_in = ""
    if window.reset_at is not None:
        reset_dt = datetime.fromtimestamp(window.reset_at).astimezone()
        reset_in = f" ({format_duration((reset_dt - datetime.now().astimezone()).total_seconds())})"
    duration = (
        f"{window.window_duration_mins}m" if window.window_duration_mins is not None else "n/a"
    )
    return (
        f"{window.label}: {window.used_percent:.1f}% used, "
        f"{window.remaining_percent:.1f}% left, reset {reset}{reset_in}, window {duration}"
    )


def format_credits(credits: CodexCredits | None) -> str:
    if credits is None:
        return "Crediti: unavailable"
    if credits.unlimited:
        return "Crediti: unlimited"
    if credits.balance is not None:
        return f"Crediti: {credits.balance:g} residui"
    if credits.has_credits:
        return "Crediti: disponibili"
    if credits.has_credits is False:
        return "Crediti: non disponibili"
    return "Crediti: stato sconosciuto"


def format_individual_limit(limit: CodexIndividualLimit | None) -> str:
    if limit is None:
        return "Allowance: unavailable"
    remaining = "n/a" if limit.remaining is None else f"{limit.remaining:g}"
    total = "n/a" if limit.limit is None else f"{limit.limit:g}"
    used = "n/a" if limit.used is None else f"{limit.used:g}"
    reset = format_timestamp(limit.reset_at)
    reset_in = ""
    if limit.reset_at is not None:
        reset_dt = datetime.fromtimestamp(limit.reset_at).astimezone()
        reset_in = f" ({format_duration((reset_dt - datetime.now().astimezone()).total_seconds())})"
    return (
        f"Crediti individuali: {remaining} residui su {total} assegnati, "
        f"usati {used}, reset {reset}{reset_in}"
    )


def format_credits_with_allowance_minimal(
    credits: CodexCredits | None, limit: CodexIndividualLimit | None
) -> str:
    if limit is None:
        return f"💳 {format_credits(credits)}"
    remaining = "n/a" if limit.remaining is None else f"{limit.remaining:g}"
    total = "n/a" if limit.limit is None else f"{limit.limit:g}"
    return f"💳 Crediti individuali: {remaining} residui · {total} assegnati"


def format_individual_limit_reset_minimal(limit: CodexIndividualLimit) -> str:
    reset = format_timestamp(limit.reset_at)
    reset_in = ""
    if limit.reset_at is not None:
        reset_dt = datetime.fromtimestamp(limit.reset_at).astimezone()
        reset_in = f" ({format_duration((reset_dt - datetime.now().astimezone()).total_seconds())})"
    return f"   ↻ Reset crediti individuali: {reset}{reset_in}"


def format_reset_credit_detail(credit: CodexRateLimitResetCredit) -> str:
    granted = format_timestamp(credit.granted_at)
    expires = format_timestamp(credit.expires_at)
    expires_in = ""
    if credit.expires_at is not None:
        expires_dt = datetime.fromtimestamp(credit.expires_at).astimezone()
        expires_in = (
            f" ({format_duration((expires_dt - datetime.now().astimezone()).total_seconds())})"
        )
    status = credit.status or "unknown"
    return f"{status}: granted {granted}, expires {expires}{expires_in}"


def format_reset_credits(reset_credits: CodexRateLimitResetCredits | None) -> str:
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
    reset_credit_warn_days: float,
) -> list[str]:
    alerts = []
    if snapshot.auth_problem:
        alerts.append("Auth invalid, expired, or missing. Run `codex login` on the host.")
    for window in (snapshot.primary, snapshot.secondary):
        if window is None:
            continue
        if window.label == "weekly":
            threshold = weekly_warn_percent
            alert_label = "Weekly"
        else:
            threshold = primary_warn_percent
            alert_label = "5h"
        if window.used_percent >= threshold:
            alerts.append(
                f"{alert_label} usage is high: {window.used_percent:.1f}% usato "
                f"(soglia {threshold:.1f}%)."
            )
    if snapshot.reset_credits and reset_credit_warn_days > 0:
        now = datetime.now().astimezone()
        threshold_seconds = reset_credit_warn_days * 86400
        for credit in snapshot.reset_credits.credits:
            if credit.status != "available" or credit.expires_at is None:
                continue
            expires_dt = datetime.fromtimestamp(credit.expires_at).astimezone()
            seconds_left = (expires_dt - now).total_seconds()
            if 0 <= seconds_left <= threshold_seconds:
                alerts.append(
                    f"Reset credit expires soon: {format_timestamp(credit.expires_at)} "
                    f"({format_duration(seconds_left)})."
                )
                break
    return alerts


def format_alert_minimal(alert: str) -> str:
    if alert.startswith("Auth "):
        return "⚠️ Auth scaduta o non valida. Esegui `codex login` sull'host."
    if alert.startswith("5h usage is high:"):
        return "⚠️ Uso 5h alto:\n   • " + alert.split(": ", 1)[1]
    if alert.startswith("Weekly usage is high:"):
        return "⚠️ Uso settimanale alto:\n   • " + alert.split(": ", 1)[1]
    if alert.startswith("Reset credit expires soon:"):
        return "⚠️ Reset manuale in scadenza:\n   • " + alert.split(": ", 1)[1]
    return f"⚠️ {alert}"


def format_window_minimal(window: CodexRateWindow | None) -> str:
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
    lines = [f"🔁 Reset manuali · {count} {suffix}"]
    now = datetime.now().astimezone()
    for index, credit in enumerate(reset_credits.credits, start=1):
        status = credit.status or "unknown"
        granted = format_timestamp_compact(credit.granted_at, now)
        expires = format_timestamp_compact(credit.expires_at, now)
        expires_in = ""
        if credit.expires_at is not None:
            expires_dt = datetime.fromtimestamp(credit.expires_at).astimezone()
            expires_in = f" ({format_duration((expires_dt - now).total_seconds())})"
        duration_label = ""
        if credit.granted_at is not None and credit.expires_at is not None:
            duration = credit.expires_at - credit.granted_at
            if duration > 0:
                unit_seconds, unit = next(
                    (seconds, label)
                    for seconds, label in ((86400, "d"), (3600, "h"), (60, "m"), (1, "s"))
                    if duration >= seconds
                )
                duration_label = f" · ~{int(duration / unit_seconds + 0.5)}{unit}"
        status_label = "" if status == "available" else f"{status} · "
        lines.append(f"{index}. {status_label}{granted}{duration_label}")
        lines.append(f"   ↳⌛ {expires}{expires_in}")
    return "\n".join(lines)


def build_full_summary(run, snapshot: CodexAccountSnapshot, alerts: list[str]) -> str:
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
        lines.extend(["Codex response:", format_excerpt(run.stdout)])
    if run.stderr.strip():
        lines.extend(["Codex stderr:", format_excerpt(run.stderr)])
    if alerts:
        lines.append("Alerts:")
        lines.extend(f"- {alert}" for alert in alerts)

    if snapshot.credits and not snapshot.individual_limit:
        lines.append(format_credits(snapshot.credits))
    if snapshot.individual_limit:
        lines.append(format_individual_limit(snapshot.individual_limit))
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

    if snapshot.compatibility_warnings:
        lines.append("Codex compatibility warnings:")
        lines.extend(f"- {warning}" for warning in snapshot.compatibility_warnings)

    return "\n".join(lines)


def build_minimal_summary(run, snapshot: CodexAccountSnapshot, alerts: list[str]) -> str:
    title = "Codex status" if run.command == "status-only" else "Codex ping"
    lines = [
        f"✨ {title}: ok" if run.returncode == 0 else f"❌ {title}: failed (exit {run.returncode})",
    ]

    auth_label = snapshot.auth_status_label
    if snapshot.email and auth_label.endswith(snapshot.email):
        auth_label = auth_label[: -len(snapshot.email)].rstrip()
        lines.extend([f"🔐 Login: {auth_label}", f"   • {snapshot.email}"])
    else:
        lines.append(f"🔐 Login: {auth_label}")

    if alerts:
        lines.append("")
        lines.extend(format_alert_minimal(alert) for alert in alerts)
    if snapshot.credits or snapshot.individual_limit:
        lines.append("")
        lines.append(
            format_credits_with_allowance_minimal(snapshot.credits, snapshot.individual_limit)
        )
    if snapshot.individual_limit:
        lines.append(format_individual_limit_reset_minimal(snapshot.individual_limit))
    if snapshot.reset_credits:
        lines.append("")
        lines.append(format_reset_credits_minimal(snapshot.reset_credits))
    elif snapshot.reset_credits_error:
        lines.append("")
        lines.append(f"🔁 Reset manuali: unavailable ({snapshot.reset_credits_error})")

    if snapshot.rate_error:
        lines.append("")
        lines.append(f"📈 Limiti: unavailable ({snapshot.rate_error})")
    else:
        if snapshot.primary:
            lines.extend(["", format_window_minimal(snapshot.primary)])
        if snapshot.secondary:
            if snapshot.primary:
                lines.append("")
            lines.append(format_window_minimal(snapshot.secondary))
        if not snapshot.primary and not snapshot.secondary:
            lines.append("📈 Limiti: unavailable (no quota data returned)")

    return "\n".join(lines)


def build_summary(
    run, snapshot: CodexAccountSnapshot, report_format: str, alerts: list[str]
) -> str:
    if report_format == "full":
        return build_full_summary(run, snapshot, alerts)
    return build_minimal_summary(run, snapshot, alerts)
