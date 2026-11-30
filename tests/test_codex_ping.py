"""Unit tests for pure parsing and formatting helpers."""

from __future__ import annotations

import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

from codex_account_monitor import telegram_client
from codex_account_monitor.cli import report as app
from codex_account_monitor.codex_status import (
    CodexAccountSnapshot,
    CodexCredits,
    CodexIndividualLimit,
    CodexRateWindow,
    parse_reset_credits,
)
from codex_account_monitor.report_format import (
    build_alerts,
    build_full_summary,
    format_alert_minimal,
    format_credits_with_allowance_minimal,
    format_reset_credits_minimal,
    format_timestamp_compact,
)


class CodexPingHelpersTest(unittest.TestCase):
    def test_doctor_mode_skips_report_and_log_cleanup(self) -> None:
        output = StringIO()
        with (
            mock.patch.object(app.sys, "argv", ["codex_ping_report.py", "--doctor"]),
            mock.patch.object(app, "load_local_env"),
            mock.patch.object(app, "build_doctor_summary", return_value="[OK] doctor") as doctor,
            mock.patch.object(app, "cleanup_expired_logs") as cleanup,
            mock.patch.object(app, "run_report") as run_report,
            redirect_stdout(output),
        ):
            result = app.main()

        self.assertEqual(result, 0)
        doctor.assert_called_once()
        cleanup.assert_not_called()
        run_report.assert_not_called()
        self.assertEqual(output.getvalue(), "[OK] doctor\n")

    def test_doctor_mode_recovers_from_invalid_typed_env_defaults(self) -> None:
        with (
            mock.patch.object(
                app.sys,
                "argv",
                ["codex_ping_report.py", "--doctor"],
            ),
            mock.patch.dict(
                app.os.environ,
                {
                    "CODEX_RPC_TIMEOUT": "broken-secret-value",
                    "CODEX_PRIMARY_WARN_PERCENT": "also-broken",
                },
            ),
        ):
            args = app.parse_args()

        self.assertEqual(args.rpc_timeout, app.DEFAULT_RPC_TIMEOUT)
        self.assertEqual(
            args.doctor_config_warnings,
            ("CODEX_RPC_TIMEOUT", "CODEX_PRIMARY_WARN_PERCENT"),
        )

    def test_primary_window_transition_classifies_open_and_unchanged(self) -> None:
        before = CodexAccountSnapshot(logged_in=True, requires_openai_auth=False)
        after = CodexAccountSnapshot(
            logged_in=True,
            requires_openai_auth=False,
            primary=CodexRateWindow("5h", 1, 123, 300),
        )
        self.assertEqual(app.primary_window_transition(before, after), "opened")
        self.assertEqual(app.primary_window_transition(after, after), "unchanged")

    def test_append_ping_observation_records_redacted_window_data(self) -> None:
        now = datetime.now().astimezone()
        run = app.CommandRun(
            "ping", "bash", 0, "pong", "session id: abc-123\n", Path("run.log"), now, now
        )
        before = CodexAccountSnapshot(
            logged_in=True,
            requires_openai_auth=False,
            primary=CodexRateWindow("5h", 0, 100, 300),
        )
        after = CodexAccountSnapshot(
            logged_in=True,
            requires_openai_auth=False,
            primary=CodexRateWindow("5h", 2, 200, 300),
        )
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "run.log"
            transition = app.append_ping_observation(
                log_path, "/usr/bin/codex", run, before, after, None
            )
            observation = log_path.read_text(encoding="utf-8")

        self.assertEqual(transition, "changed")
        self.assertIn('"session_id": "abc-123"', observation)
        self.assertIn('"before_primary"', observation)
        self.assertNotIn("email", observation)

    def test_diagnostics_reports_unit_schedule_and_failure_streak(self) -> None:
        with (
            mock.patch.object(app, "systemd_user_service_status", return_value="✅ service"),
            mock.patch.object(app, "optional_service_status", return_value="✅ optional service"),
            mock.patch.object(
                app, "build_kittylitter_health_summary", return_value="✅ Kittylitter"
            ),
            mock.patch.object(app, "build_t3_connect_health_summary", return_value="T3\n✅ T3"),
            mock.patch.object(
                app, "systemd_user_property", side_effect=["tomorrow", "yesterday", "success"]
            ),
            mock.patch.object(app, "user_lingering_status", return_value="yes"),
            mock.patch.object(
                app, "read_scheduled_failure_state", return_value={"consecutive_failures": 2}
            ),
        ):
            summary = app.build_diagnostics_summary()

        self.assertIn("Linger utente: yes", summary)
        self.assertIn("Prossimo ping: tomorrow", summary)
        self.assertIn("Errori consecutivi timer: 2", summary)

    def test_parse_reset_credits_sorts_by_expiry(self) -> None:
        parsed = parse_reset_credits(
            {
                "available_count": 2,
                "credits": [
                    {
                        "status": "available",
                        "granted_at": "2026-06-18T00:49:39.667670Z",
                        "expires_at": "2026-07-18T00:49:39.667670Z",
                    },
                    {
                        "status": "available",
                        "granted_at": "2026-06-12T05:04:42.267905Z",
                        "expires_at": "2026-07-12T05:04:42.267905Z",
                    },
                ],
            }
        )

        self.assertEqual(parsed.available_count, 2)
        self.assertEqual(len(parsed.credits), 2)
        self.assertLess(parsed.credits[0].expires_at or 0, parsed.credits[1].expires_at or 0)

    def test_format_reset_credits_minimal(self) -> None:
        parsed = parse_reset_credits(
            {
                "available_count": 1,
                "credits": [
                    {
                        "status": "available",
                        "granted_at": "2026-06-12T05:04:42.267905Z",
                        "expires_at": "2026-07-12T05:04:42.267905Z",
                    }
                ],
            }
        )

        formatted = format_reset_credits_minimal(parsed)

        self.assertIn("Reset manuali · 1 disponibile", formatted)
        self.assertIn("1. ", formatted)
        self.assertNotIn("grant", formatted)
        self.assertIn(" · ~30d", formatted)
        self.assertNotIn("available ·", formatted)
        self.assertIn("\n   ↳⌛", formatted)

    def test_format_reset_credits_minimal_preserves_other_statuses(self) -> None:
        parsed = parse_reset_credits(
            {"available_count": 0, "credits": [{"status": "expired"}, {"status": "unknown"}]}
        )

        formatted = format_reset_credits_minimal(parsed)

        self.assertIn("expired · n/a", formatted)
        self.assertIn("unknown · n/a", formatted)
        self.assertNotIn(" · ~", formatted)

    def test_format_reset_credits_minimal_duration(self) -> None:
        for duration, expected in ((8 * 86400 - 5, "~8d"), (3599, "~60m"), (0, None), (-1, None)):
            with self.subTest(duration=duration):
                parsed = parse_reset_credits(
                    {
                        "credits": [
                            {
                                "status": "available",
                                "granted_at": 1700000000,
                                "expires_at": 1700000000 + duration,
                            }
                        ]
                    }
                )
                formatted = format_reset_credits_minimal(parsed)
                if expected is None:
                    self.assertNotIn(" · ~", formatted)
                else:
                    self.assertIn(f" · {expected}", formatted)

    def test_format_timestamp_compact_preserves_other_years_and_timezone(self) -> None:
        now = datetime(2026, 12, 31, 12).astimezone()
        same_year = datetime(2026, 12, 1, 13, 14, 15).astimezone()
        next_year = datetime(2027, 1, 1, 13, 14, 15).astimezone()

        self.assertEqual(format_timestamp_compact(None, now), "n/a")
        self.assertEqual(
            format_timestamp_compact(int(same_year.timestamp()), now),
            same_year.strftime("%d/%m %H:%M:%S %Z"),
        )
        self.assertEqual(
            format_timestamp_compact(int(next_year.timestamp()), now),
            next_year.strftime("%d/%m/%Y %H:%M:%S %Z"),
        )

    def test_format_credits_with_allowance_minimal(self) -> None:
        limit = CodexIndividualLimit(
            limit=1000,
            used=1023.7056776285172,
            remaining_percent=0,
            reset_at=1785542401,
        )

        formatted = format_credits_with_allowance_minimal(
            CodexCredits(has_credits=True, unlimited=False, balance=None),
            limit,
        )

        self.assertEqual(
            formatted,
            "💳 Crediti individuali: 0 residui · 1000 assegnati",
        )

    def test_build_alerts_warns_for_expiring_reset_credit(self) -> None:
        expires_at = (datetime.now().astimezone() + timedelta(days=2)).isoformat()
        reset_credits = parse_reset_credits(
            {
                "available_count": 1,
                "credits": [
                    {
                        "status": "available",
                        "granted_at": "2026-06-12T05:04:42.267905Z",
                        "expires_at": expires_at,
                    }
                ],
            }
        )
        snapshot = CodexAccountSnapshot(
            logged_in=True,
            requires_openai_auth=False,
            reset_credits=reset_credits,
        )

        alerts = build_alerts(snapshot, 90, 95, 7)

        self.assertEqual(len(alerts), 1)
        self.assertIn("Reset credit expires soon:", alerts[0])
        self.assertIn("Reset manuale in scadenza:", format_alert_minimal(alerts[0]))

    def test_build_alerts_uses_weekly_threshold_for_weekly_primary(self) -> None:
        snapshot = CodexAccountSnapshot(
            logged_in=True,
            requires_openai_auth=False,
            primary=CodexRateWindow(
                label="weekly", used_percent=92, reset_at=None, window_duration_mins=10080
            ),
        )

        alerts = build_alerts(snapshot, 90, 95, 0)

        self.assertEqual(alerts, [])

    def test_parse_allowed_user_ids(self) -> None:
        self.assertEqual(telegram_client.parse_allowed_user_ids("[1, 2]"), {1, 2})
        self.assertEqual(telegram_client.parse_allowed_user_ids("3,4"), {3, 4})
        self.assertEqual(telegram_client.parse_allowed_user_ids(""), set())

    def test_parse_allowed_chat_ids_uses_the_configured_target_by_default(self) -> None:
        self.assertEqual(telegram_client.parse_allowed_chat_ids("", "-123"), {-123})
        self.assertEqual(telegram_client.parse_allowed_chat_ids("[1, -2]", "-123"), {1, -2})

    def test_full_summary_exposes_protocol_compatibility_warning(self) -> None:
        now = datetime.now().astimezone()
        run = type(
            "Run",
            (),
            {
                "finished_at": now,
                "returncode": 0,
                "command": "status-only",
                "shell": "n/a",
                "stdout": "",
                "stderr": "",
            },
        )()
        snapshot = CodexAccountSnapshot(
            logged_in=True,
            requires_openai_auth=False,
            compatibility_warnings=("alternate payload",),
        )

        summary = build_full_summary(run, snapshot, [])

        self.assertIn("Codex compatibility warnings:", summary)
        self.assertIn("- alternate payload", summary)


if __name__ == "__main__":
    unittest.main()
