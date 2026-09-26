"""Unit tests for pure parsing and formatting helpers."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta
import tempfile
from pathlib import Path
from unittest import mock

import telegram_client
import codex_ping_report as app
from telegram_bot_core import TelegramAccessPolicy
from codex_status import (
    CodexAccountSnapshot,
    CodexCredits,
    CodexIndividualLimit,
    CodexRateWindow,
    parse_reset_credits,
)
from report_format import (
    build_alerts,
    build_full_summary,
    format_alert_minimal,
    format_credits_with_allowance_minimal,
    format_reset_credits_minimal,
)


class CodexPingHelpersTest(unittest.TestCase):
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

    def test_telegram_help_uses_the_registered_command_definitions(self) -> None:
        help_text = app.telegram_help_text()

        self.assertIn("/status [full] - Legge login, crediti e limiti", help_text)
        self.assertIn("/remote [status|restart] - Gestisce Codex remote-control", help_text)
        self.assertNotIn("/fullping", help_text)
        self.assertNotIn("/restartremote", help_text)

    def test_sync_telegram_commands_uses_canonical_definitions(self) -> None:
        with mock.patch.object(telegram_client, "set_commands") as set_commands:
            app.sync_telegram_commands("TOKEN")

        set_commands.assert_called_once_with("TOKEN", list(app.TELEGRAM_COMMANDS))

    def test_command_registry_only_publishes_canonical_commands(self) -> None:
        self.assertEqual(
            [item["command"] for item in app.TELEGRAM_COMMANDS],
            ["status", "credits", "ping", "services", "remote", "help"],
        )

    def test_resolve_telegram_command_supports_arguments_suffixes_and_legacy_aliases(self) -> None:
        self.assertEqual(
            app.resolve_telegram_command("/status@my_bot full"),
            ("status", ("full",)),
        )
        self.assertEqual(
            app.resolve_telegram_command("/fullstatus"),
            ("status", ("full",)),
        )
        self.assertEqual(
            app.resolve_telegram_command("/fullresetcredits"),
            ("credits", ("legacy-reset",)),
        )
        self.assertEqual(
            app.resolve_telegram_command("/resetcredits"),
            ("credits", ("legacy-reset",)),
        )
        self.assertEqual(
            app.resolve_telegram_command("/restartremote"),
            ("remote", ("restart",)),
        )
        self.assertEqual(app.resolve_telegram_command("/start"), ("help", ()))
        self.assertEqual(
            app.resolve_telegram_command("/start@my_bot deep-link-token"), ("help", ())
        )

    def test_plain_remote_is_read_only_status(self) -> None:
        self.assertEqual(app.resolve_telegram_command("/remote"), ("remote", ()))

    def test_start_deep_link_payload_still_returns_the_help_guide(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {
            "from": {"id": 1},
            "chat": {"id": 10},
            "text": "/start@my_bot deep-link-token",
        }

        with mock.patch.object(telegram_client, "send_message") as send_message:
            app.handle_telegram_message(args, message, policy)

        send_message.assert_called_once_with("TOKEN", 10, app.telegram_help_text())

    def test_handle_telegram_message_rejects_unauthorized_user_before_routing(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {"from": {"id": 2}, "chat": {"id": 10}, "text": "/status"}

        with mock.patch.object(telegram_client, "send_message") as send_message:
            app.handle_telegram_message(args, message, policy)

        send_message.assert_not_called()

    def test_handle_remote_restart_routes_to_explicit_restart_action(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {"from": {"id": 1}, "chat": {"id": 10}, "text": "/remote restart"}

        with (
            mock.patch.object(
                app, "restart_codex_remote_control_service", return_value="restarted"
            ) as restart,
            mock.patch.object(telegram_client, "send_message") as send_message,
        ):
            app.handle_telegram_message(args, message, policy)

        restart.assert_called_once_with()
        send_message.assert_called_once_with("TOKEN", 10, "restarted")

    def test_handle_status_full_routes_to_full_status_report(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(
            telegram_token="TOKEN",
            keep_log=False,
            log_retention_days=14,
        )
        message = {"from": {"id": 1}, "chat": {"id": 10}, "text": "/status full"}
        result = mock.Mock(
            summary="full status",
            log_path=Path("status.log"),
            exit_code=0,
        )

        with (
            mock.patch.object(app, "run_report", return_value=result) as run_report,
            mock.patch.object(telegram_client, "send_report") as send_report,
            mock.patch.object(app, "finalize_log") as finalize_log,
        ):
            app.handle_telegram_message(args, message, policy)

        run_report.assert_called_once_with(args, status_only=True, report_format="full")
        send_report.assert_called_once_with(
            "TOKEN", "10", "full status", Path("status.log"), "full"
        )
        finalize_log.assert_called_once_with(Path("status.log"), False, 14)

    def test_handle_credits_full_routes_to_complete_credit_summary(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {"from": {"id": 1}, "chat": {"id": 10}, "text": "/credits full"}

        with (
            mock.patch.object(
                app, "build_credits_summary", return_value="full credits"
            ) as build_credits_summary,
            mock.patch.object(app, "build_full_reset_credits_summary") as legacy_summary,
            mock.patch.object(telegram_client, "send_message") as send_message,
        ):
            app.handle_telegram_message(args, message, policy)

        build_credits_summary.assert_called_once_with(args, full=True)
        legacy_summary.assert_not_called()
        send_message.assert_called_once_with("TOKEN", 10, "full credits")

    def test_legacy_reset_credit_aliases_keep_their_existing_summary(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")

        for command in ("/fullresetcredits", "/resetcredits"):
            message = {"from": {"id": 1}, "chat": {"id": 10}, "text": command}
            with (
                mock.patch.object(app, "build_credits_summary") as build_credits_summary,
                mock.patch.object(
                    app, "build_full_reset_credits_summary", return_value="reset details"
                ) as legacy_summary,
                mock.patch.object(telegram_client, "send_message") as send_message,
            ):
                app.handle_telegram_message(args, message, policy)

            build_credits_summary.assert_not_called()
            legacy_summary.assert_called_once_with(args)
            send_message.assert_called_once_with("TOKEN", 10, "reset details")

    def test_full_credits_summary_keeps_balance_allowance_and_full_reset_details(self) -> None:
        now = datetime.now().astimezone()
        reset_credits = parse_reset_credits(
            {
                "available_count": 1,
                "credits": [
                    {
                        "status": "available",
                        "granted_at": now.isoformat(),
                        "expires_at": (now + timedelta(days=10)).isoformat(),
                    }
                ],
            }
        )
        snapshot = CodexAccountSnapshot(
            logged_in=True,
            requires_openai_auth=False,
            credits=CodexCredits(has_credits=True, unlimited=False, balance=42),
            individual_limit=CodexIndividualLimit(
                limit=1000, used=400, remaining_percent=60, reset_at=None
            ),
            reset_credits=reset_credits,
        )
        args = mock.Mock(shell="bash", rpc_timeout=5, reset_credits_timeout=5)

        with (
            mock.patch.object(
                app, "resolve_codex_binary_with_warning", return_value=("/usr/bin/codex", None)
            ),
            mock.patch.object(app, "call_codex_app_server", return_value={}),
            mock.patch.object(app, "build_account_snapshot", return_value=snapshot),
            mock.patch.object(app, "add_reset_credits", return_value=snapshot),
        ):
            summary = app.build_credits_summary(args, full=True)

        self.assertIn("Crediti: 42 residui", summary)
        self.assertIn("Crediti individuali: 600 residui · 1000 assegnati", summary)
        self.assertIn("Reset crediti individuali: n/a", summary)
        self.assertIn("Reset manuali: 1 disponibile", summary)
        self.assertIn("available: granted", summary)

    def test_unknown_command_returns_canonical_help(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {"from": {"id": 1}, "chat": {"id": 10}, "text": "/doesnotexist"}

        with mock.patch.object(telegram_client, "send_message") as send_message:
            app.handle_telegram_message(args, message, policy)

        reply = send_message.call_args.args[2]
        self.assertIn("Comando non riconosciuto.", reply)
        self.assertIn("/status [full]", reply)
        self.assertNotIn("/fullstatus", reply)

    def test_diagnostics_reports_unit_schedule_and_failure_streak(self) -> None:
        with (
            mock.patch.object(app, "systemd_user_service_status", return_value="✅ service"),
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
        self.assertIn("available · grant", formatted)
        self.assertIn("scade", formatted)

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
