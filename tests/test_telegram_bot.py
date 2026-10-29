"""Tests for Telegram bot command routing and listener orchestration."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from telegram_bot_core import TelegramAccessPolicy, TelegramApiError

from codex_account_monitor import telegram_bot, telegram_client


class DummyPingAlreadyRunningError(RuntimeError):
    pass


def handlers(**overrides):
    values = {
        "build_services_summary": mock.Mock(return_value="services"),
        "build_diagnostics_summary": mock.Mock(return_value="diagnostics"),
        "build_remote_control_health_summary": mock.Mock(return_value="remote status"),
        "restart_remote_control": mock.Mock(return_value="restarted"),
        "build_credits_summary": mock.Mock(return_value="credits"),
        "build_full_reset_credits_summary": mock.Mock(return_value="full credits"),
        "run_report": mock.Mock(),
        "finalize_log": mock.Mock(),
        "ping_already_running_error": DummyPingAlreadyRunningError,
    }
    values.update(overrides)
    return telegram_bot.BotHandlers(**values)


class TelegramBotTest(unittest.TestCase):
    def test_resets_text_command_routes_to_same_adapter(self):
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        with mock.patch.object(telegram_bot.telegram_resets, "handle_command") as handle:
            telegram_bot.handle_telegram_message(
                args,
                {"from": {"id": 1}, "chat": {"id": 10}, "text": "/resets skip abc"},
                policy,
                handlers(),
            )
        handle.assert_called_once_with(args, 10, ("skip", "abc"))

    def test_listener_lock_uses_runtime_directory_and_releases(self) -> None:
        with (
            tempfile.TemporaryDirectory() as runtime_dir,
            mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime_dir}, clear=False),
        ):
            descriptor, path = telegram_bot.acquire_listener_lock()
            self.assertEqual(path.parent, Path(runtime_dir))
            self.assertTrue(stat.S_ISREG(path.stat().st_mode))
            with self.assertRaises(telegram_bot.ListenerAlreadyRunningError):
                telegram_bot.acquire_listener_lock()
            telegram_bot.release_listener_lock(descriptor)
            descriptor, _ = telegram_bot.acquire_listener_lock()
            telegram_bot.release_listener_lock(descriptor)

    def test_help_uses_registered_command_definitions(self) -> None:
        help_text = telegram_bot.telegram_help_text()

        self.assertIn("/status [full] - Legge login, crediti e limiti", help_text)
        self.assertIn("/remote [status|restart] - Gestisce Codex remote-control", help_text)
        self.assertNotIn("/fullping", help_text)
        self.assertNotIn("/restartremote", help_text)

    def test_sync_commands_uses_canonical_definitions(self) -> None:
        with mock.patch.object(telegram_client, "set_commands") as set_commands:
            telegram_bot.sync_telegram_commands("TOKEN")

        set_commands.assert_called_once_with("TOKEN", list(telegram_bot.TELEGRAM_COMMANDS))

    def test_command_registry_only_publishes_canonical_commands(self) -> None:
        self.assertEqual(
            [item["command"] for item in telegram_bot.TELEGRAM_COMMANDS],
            ["status", "credits", "resets", "ping", "services", "remote", "help"],
        )

    def test_resolve_command_supports_arguments_suffixes_and_legacy_aliases(self) -> None:
        self.assertEqual(
            telegram_bot.resolve_telegram_command("/status@my_bot full"),
            ("status", ("full",)),
        )
        self.assertEqual(
            telegram_bot.resolve_telegram_command("/fullstatus"),
            ("status", ("full",)),
        )
        self.assertEqual(
            telegram_bot.resolve_telegram_command("/restartremote"),
            ("remote", ("restart",)),
        )
        self.assertEqual(telegram_bot.resolve_telegram_command("/start"), ("help", ()))
        self.assertEqual(
            telegram_bot.resolve_telegram_command("/start@my_bot deep-link-token"),
            ("help", ()),
        )

    def test_start_deep_link_payload_returns_the_help_guide(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {
            "from": {"id": 1},
            "chat": {"id": 10},
            "text": "/start@my_bot deep-link-token",
        }

        with mock.patch.object(telegram_client, "send_message") as send_message:
            telegram_bot.handle_telegram_message(args, message, policy, handlers())

        send_message.assert_called_once_with("TOKEN", 10, telegram_bot.telegram_help_text())

    def test_credits_full_routes_to_complete_credit_summary(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {"from": {"id": 1}, "chat": {"id": 10}, "text": "/credits full"}
        bot_handlers = handlers()

        with mock.patch.object(telegram_client, "send_message") as send_message:
            telegram_bot.handle_telegram_message(args, message, policy, bot_handlers)

        bot_handlers.build_credits_summary.assert_called_once_with(args, full=True)
        bot_handlers.build_full_reset_credits_summary.assert_not_called()
        send_message.assert_called_once_with("TOKEN", 10, "credits")

    def test_legacy_reset_credit_aliases_keep_their_existing_summary(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        bot_handlers = handlers()

        for command in ("/fullresetcredits", "/resetcredits"):
            message = {"from": {"id": 1}, "chat": {"id": 10}, "text": command}
            with mock.patch.object(telegram_client, "send_message") as send_message:
                telegram_bot.handle_telegram_message(args, message, policy, bot_handlers)

            bot_handlers.build_full_reset_credits_summary.assert_called_with(args)
            send_message.assert_called_once_with("TOKEN", 10, "full credits")

        self.assertEqual(bot_handlers.build_full_reset_credits_summary.call_count, 2)

    def test_plain_remote_is_read_only_status(self) -> None:
        self.assertEqual(
            telegram_bot.resolve_telegram_command("/remote"),
            ("remote", ()),
        )

    def test_unauthorized_user_is_rejected_before_routing(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {"from": {"id": 2}, "chat": {"id": 10}, "text": "/status"}
        bot_handlers = handlers()

        with mock.patch.object(telegram_client, "send_message") as send_message:
            telegram_bot.handle_telegram_message(args, message, policy, bot_handlers)

        send_message.assert_not_called()
        bot_handlers.run_report.assert_not_called()

    def test_unauthorized_chat_is_rejected_before_routing(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {"from": {"id": 1}, "chat": {"id": 11}, "text": "/status"}
        bot_handlers = handlers()

        with mock.patch.object(telegram_client, "send_message") as send_message:
            telegram_bot.handle_telegram_message(args, message, policy, bot_handlers)

        send_message.assert_not_called()
        bot_handlers.run_report.assert_not_called()

    def test_remote_restart_routes_to_explicit_restart_action(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {"from": {"id": 1}, "chat": {"id": 10}, "text": "/remote restart"}
        bot_handlers = handlers()

        with mock.patch.object(telegram_client, "send_message") as send_message:
            telegram_bot.handle_telegram_message(args, message, policy, bot_handlers)

        bot_handlers.restart_remote_control.assert_called_once_with()
        send_message.assert_called_once_with("TOKEN", 10, "restarted")

    def test_status_full_routes_to_full_status_report(self) -> None:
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
        bot_handlers = handlers(run_report=mock.Mock(return_value=result))

        with mock.patch.object(telegram_client, "send_report") as send_report:
            telegram_bot.handle_telegram_message(args, message, policy, bot_handlers)

        bot_handlers.run_report.assert_called_once_with(
            args,
            status_only=True,
            report_format="full",
        )
        send_report.assert_called_once_with(
            "TOKEN",
            "10",
            "full status",
            Path("status.log"),
            "full",
        )
        bot_handlers.finalize_log.assert_called_once_with(Path("status.log"), False, 14)

    def test_unknown_command_returns_canonical_help(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {"from": {"id": 1}, "chat": {"id": 10}, "text": "/doesnotexist"}

        with mock.patch.object(telegram_client, "send_message") as send_message:
            telegram_bot.handle_telegram_message(args, message, policy, handlers())

        reply = send_message.call_args.args[2]
        self.assertIn("Comando non riconosciuto.", reply)
        self.assertIn("/status [full]", reply)
        self.assertNotIn("/fullstatus", reply)

    def test_ping_in_progress_is_reported_without_delivery(self) -> None:
        policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        args = mock.Mock(telegram_token="TOKEN")
        message = {"from": {"id": 1}, "chat": {"id": 10}, "text": "/ping"}
        bot_handlers = handlers(
            run_report=mock.Mock(side_effect=DummyPingAlreadyRunningError()),
        )

        with (
            mock.patch.object(telegram_client, "send_message") as send_message,
            mock.patch.object(telegram_client, "send_report") as send_report,
        ):
            telegram_bot.handle_telegram_message(args, message, policy, bot_handlers)

        send_message.assert_called_once()
        send_report.assert_not_called()


class TelegramPollingTest(unittest.TestCase):
    def test_startup_drain_processes_callback_cancellations(self):
        query = {"id": "synthetic-callback", "data": "synthetic"}
        with (
            mock.patch.object(
                telegram_client,
                "get_updates",
                side_effect=[[{"update_id": 7, "callback_query": query}], []],
            ),
            mock.patch.object(telegram_bot.telegram_resets, "handle_callback") as handle,
        ):
            telegram_bot.run_telegram_listener_unlocked(
                self.listener_args(telegram_replay_updates=False, listen_once=True), handlers()
            )
        self.assertEqual(handle.call_count, 1)
        self.assertEqual(handle.call_args.args[1], query)

    def listener_args(self, **overrides):
        values = {
            "telegram_token": "TOKEN",
            "telegram_allowed_user_ids": "1",
            "telegram_allowed_chat_ids": "10",
            "telegram_chat_id": "10",
            "telegram_replay_updates": True,
            "telegram_poll_timeout": 30,
            "listen_once": False,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def run_poll(self, failure: Exception):
        with (
            mock.patch.object(
                telegram_client, "get_updates", side_effect=[failure, KeyboardInterrupt()]
            ) as updates,
            mock.patch.object(telegram_bot.time, "sleep") as sleep,
        ):
            result = telegram_bot.run_telegram_listener_unlocked(self.listener_args(), handlers())
        self.assertEqual(result, 0)
        self.assertEqual(updates.call_count, 2)
        return sleep

    def test_polling_429_uses_telegram_retry_after(self) -> None:
        failure = TelegramApiError(
            "getUpdates", "Too Many Requests", error_code=429, retry_after=12
        )
        sleep = self.run_poll(failure)
        sleep.assert_called_once_with(12)

    def test_polling_429_without_retry_after_uses_minimum_backoff(self) -> None:
        failure = TelegramApiError("getUpdates", "Too Many Requests", error_code=429)
        sleep = self.run_poll(failure)
        sleep.assert_called_once_with(telegram_bot.POLL_FAILURE_BACKOFF_SECONDS)

    def test_large_polling_flood_wait_is_split_into_bounded_intervals(self) -> None:
        with mock.patch.object(telegram_bot.time, "sleep") as sleep:
            waited = telegram_bot.sleep_poll_rate_limit(
                telegram_bot.MAX_POLL_SLEEP_SECONDS * 2 + 17
            )

        self.assertEqual(waited, telegram_bot.MAX_POLL_SLEEP_SECONDS * 2 + 17)
        self.assertEqual(
            sleep.call_args_list,
            [
                mock.call(telegram_bot.MAX_POLL_SLEEP_SECONDS),
                mock.call(telegram_bot.MAX_POLL_SLEEP_SECONDS),
                mock.call(17),
            ],
        )

    def test_listen_once_does_not_sleep_or_retry_after_rate_limit(self) -> None:
        failure = TelegramApiError(
            "getUpdates", "Too Many Requests", error_code=429, retry_after=60
        )
        with (
            mock.patch.object(telegram_client, "get_updates", side_effect=failure) as updates,
            mock.patch.object(telegram_bot.time, "sleep") as sleep,
        ):
            result = telegram_bot.run_telegram_listener_unlocked(
                self.listener_args(listen_once=True), handlers()
            )

        self.assertEqual(result, 0)
        updates.assert_called_once()
        sleep.assert_not_called()

    def test_initial_update_drain_honors_rate_limit_before_processing(self) -> None:
        failure = TelegramApiError(
            "getUpdates", "Too Many Requests", error_code=429, retry_after=17
        )
        with (
            mock.patch.object(
                telegram_client,
                "get_updates",
                side_effect=[failure, [{"update_id": 41}], KeyboardInterrupt()],
            ) as updates,
            mock.patch.object(telegram_bot.time, "sleep") as sleep,
        ):
            result = telegram_bot.run_telegram_listener_unlocked(
                self.listener_args(telegram_replay_updates=False), handlers()
            )

        self.assertEqual(result, 0)
        self.assertEqual(
            updates.call_args_list,
            [
                mock.call("TOKEN", None, 0),
                mock.call("TOKEN", None, 0),
                mock.call("TOKEN", 42, 30),
            ],
        )
        sleep.assert_called_once_with(17)

    def test_regular_polling_error_keeps_short_backoff(self) -> None:
        sleep = self.run_poll(RuntimeError("Temporary proxy error"))
        sleep.assert_called_once_with(telegram_bot.POLL_FAILURE_BACKOFF_SECONDS)


if __name__ == "__main__":
    unittest.main()
