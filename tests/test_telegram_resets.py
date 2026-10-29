"""Interactive reset authorization and shared command routing."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from telegram_bot_core import TelegramAccessPolicy, TelegramApiError

from codex_account_monitor import telegram_resets
from codex_account_monitor.installers import install_systemd_reset_watch
from codex_account_monitor.reset_policy import keyboard


class TelegramResetTest(unittest.TestCase):
    def test_reset_card_retries_transient_telegram_failure(self):
        rate_limit = TelegramApiError(
            "sendMessage", "Too Many Requests", error_code=429, retry_after=1
        )
        with (
            mock.patch.object(
                telegram_resets.telegram_client,
                "post_json",
                side_effect=[{"ok": True}, rate_limit, {"ok": True}],
            ) as post,
            mock.patch.object(telegram_resets.telegram_client.time, "sleep") as sleep,
        ):
            telegram_resets.send_view(self.args, 10, {"text": "summary", "cards": [self.card]})
        self.assertEqual(post.call_count, 3)
        sleep.assert_called_once_with(1)
        self.assertEqual(post.call_args.args[2]["reply_markup"], keyboard(self.card))

    def setUp(self):
        self.args = SimpleNamespace(telegram_token="synthetic-token")
        self.policy = TelegramAccessPolicy(frozenset({1}), frozenset({10}))
        self.card = {"token": "abcdefghijkl", "revision": 3, "text": "synthetic reset"}

    def query(self, user=1, chat=10, action="use"):
        return {
            "id": "synthetic-query",
            "from": {"id": user},
            "message": {"chat": {"id": chat}},
            "data": f"rs:{action}:abcdefghijkl:3",
        }

    def test_both_user_and_chat_must_be_authorized_before_manager_is_called(self):
        for user, chat in ((2, 10), (1, 11)):
            with (
                mock.patch.object(telegram_resets.codex_resets, "manager") as manager,
                mock.patch.object(telegram_resets.telegram_client, "post_json") as post,
            ):
                telegram_resets.handle_callback(self.args, self.query(user, chat), self.policy)
            manager.assert_not_called()
            self.assertEqual(post.call_args.args[1], "answerCallbackQuery")

    def test_use_callback_shares_cli_engine_and_acknowledges_first(self):
        order = []
        with (
            mock.patch.object(telegram_resets.codex_resets, "manager") as manager,
            mock.patch.object(
                telegram_resets.telegram_client,
                "post_json",
                side_effect=lambda *args: order.append("ack"),
            ),
            mock.patch.object(telegram_resets, "send_view"),
        ):
            manager.return_value.run.side_effect = lambda *args, **kwargs: (
                order.append("run") or {"text": "ok", "cards": []}
            )
            telegram_resets.handle_callback(self.args, self.query(), self.policy)
        manager.return_value.run.assert_called_once_with(["use", "abcdefghijkl"], revision=3)
        self.assertEqual(order, ["ack", "run"])

    def test_unknown_or_injected_callback_is_ignored(self):
        query = self.query()
        query["data"] = "rs:use:$(touch malicious):3"
        with (
            mock.patch.object(telegram_resets.codex_resets, "manager") as manager,
            mock.patch.object(telegram_resets.telegram_client, "post_json"),
        ):
            telegram_resets.handle_callback(self.args, query, self.policy)
        manager.assert_not_called()

    def test_schedule_button_validates_revision_before_presenting_choices(self):
        with (
            mock.patch.object(telegram_resets.codex_resets, "manager") as manager,
            mock.patch.object(telegram_resets.telegram_client, "post_json") as post,
        ):
            manager.return_value.run.return_value = {"cards": [self.card]}
            telegram_resets.handle_callback(self.args, self.query(action="schedule"), self.policy)
        self.assertEqual(post.call_args.args[1], "sendMessage")
        self.assertIn("inline_keyboard", post.call_args.args[2]["reply_markup"])

    def test_buttons_fit_telegram_callback_size_limit(self):
        for row in keyboard(self.card)["inline_keyboard"]:
            for button in row:
                self.assertLessEqual(len(button["callback_data"].encode()), 64)

    def test_reset_worker_is_separate_and_dry_run_never_installs(self):
        service, timer = install_systemd_reset_watch.unit_text(
            "/tools with spaces/uv", "/env with spaces/.env"
        )
        self.assertIn("python -m codex_account_monitor.cli.resets tick", service)
        self.assertIn("UMask=0077", service)
        self.assertIn("OnCalendar=*-*-* *:*:00,30", timer)
        with (
            mock.patch("sys.argv", ["installer", "--dry-run"]),
            mock.patch.object(
                install_systemd_reset_watch.systemd_utils, "install_user_units"
            ) as install,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(install_systemd_reset_watch.main(), 0)
        install.assert_not_called()


if __name__ == "__main__":
    unittest.main()
