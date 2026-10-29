"""Tests for Telegram request construction and failure handling."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib import error

from telegram_bot_core import TelegramApiError

from codex_account_monitor import telegram_client


class TelegramClientTest(unittest.TestCase):
    def test_keyboard_is_attached_only_to_last_split_message(self):
        markup = {"inline_keyboard": [[{"text": "Use", "callback_data": "synthetic"}]]}
        with mock.patch.object(telegram_client, "post_json", return_value={"ok": True}) as post:
            telegram_client.send_message("token", "1", "x" * 5000, reply_markup=markup)
        self.assertEqual(post.call_count, 2)
        self.assertNotIn("reply_markup", post.call_args_list[0].args[2])
        self.assertEqual(post.call_args_list[1].args[2]["reply_markup"], markup)

    def test_send_message_splits_long_text_without_losing_content(self) -> None:
        text = "x" * (telegram_client.MAX_MESSAGE_CHARACTERS + 17)
        with mock.patch.object(
            telegram_client, "post_json", return_value={"ok": True}
        ) as post_json:
            response = telegram_client.send_message("token", "1", text)

        chunks = [call.args[2]["text"] for call in post_json.call_args_list]
        self.assertEqual(response, {"ok": True})
        self.assertEqual(len(chunks), 2)
        self.assertEqual("".join(chunks), text)
        self.assertTrue(
            all(len(chunk) <= telegram_client.MAX_MESSAGE_CHARACTERS for chunk in chunks)
        )

    def test_post_json_delegates_to_shared_bot_api_client(self) -> None:
        with mock.patch.object(telegram_client, "TelegramBotApi") as api:
            telegram_client.post_json("TOKEN", "sendMessage", {"chat_id": "1", "text": "hello"})

        api.assert_called_once_with("TOKEN")
        api.return_value.call.assert_called_once_with(
            "sendMessage", {"chat_id": "1", "text": "hello"}
        )

    def test_post_json_rejects_api_error(self) -> None:
        with mock.patch.object(
            telegram_client.TelegramBotApi,
            "call",
            side_effect=RuntimeError("sendMessage: bad"),
        ):
            with self.assertRaisesRegex(RuntimeError, "sendMessage"):
                telegram_client.post_json("TOKEN", "sendMessage", {})

    def test_set_commands_delegates_to_shared_bot_api_client(self) -> None:
        commands = [{"command": "help", "description": "Mostra la guida"}]
        with mock.patch.object(telegram_client, "post_json") as post_json:
            telegram_client.set_commands("TOKEN", commands)

        post_json.assert_called_once_with("TOKEN", "setMyCommands", {"commands": commands})

    def test_full_report_attempts_message_and_document(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "log.txt"
            log.write_text("log", encoding="utf-8")
            with (
                mock.patch.object(telegram_client, "post_json") as post_json,
                mock.patch.object(telegram_client, "post_document") as post_document,
            ):
                telegram_client.send_report("token", "1", "summary", log, "full")

        post_json.assert_called_once()
        post_document.assert_called_once()

    def test_send_report_aggregates_delivery_errors(self) -> None:
        with (
            mock.patch.object(telegram_client, "post_json", side_effect=OSError("offline")),
            mock.patch.object(
                telegram_client,
                "post_document",
                side_effect=OSError("offline document"),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "sendMessage failed.*sendDocument failed"):
                telegram_client.send_report("token", "1", "summary", Path("log"), "full")

    def test_send_message_retries_a_transient_transport_error(self) -> None:
        with (
            mock.patch.object(
                telegram_client,
                "post_json",
                side_effect=[OSError("offline"), {"ok": True}],
            ) as post_json,
            mock.patch.object(telegram_client.time, "sleep") as sleep,
        ):
            telegram_client.send_message("token", "1", "summary")

        self.assertEqual(post_json.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_post_document_rejects_an_oversized_log_before_reading_it(self) -> None:
        log = Path("oversized.log")
        with mock.patch.object(
            Path,
            "stat",
            return_value=mock.Mock(st_size=telegram_client.MAX_DOCUMENT_BYTES + 1),
        ):
            with self.assertRaisesRegex(RuntimeError, "refusing to upload"):
                telegram_client.post_document("token", "1", "summary", log)

    def test_get_updates_normalizes_invalid_result(self) -> None:
        with mock.patch.object(telegram_client.TelegramBotApi, "get_updates", return_value=[]):
            self.assertEqual(telegram_client.get_updates("token", 3, 10), [])

    def test_structured_429_honors_retry_after_before_retrying(self) -> None:
        rate_limit = TelegramApiError(
            "sendMessage",
            "Too Many Requests",
            error_code=429,
            parameters={"retry_after": 7},
            retry_after=7,
        )
        with (
            mock.patch.object(
                telegram_client, "post_json", side_effect=[rate_limit, {"ok": True}]
            ) as post_json,
            mock.patch.object(telegram_client.time, "sleep") as sleep,
        ):
            result = telegram_client.send_message("token", "1", "summary")

        self.assertEqual(result, {"ok": True})
        self.assertEqual(post_json.call_count, 2)
        sleep.assert_called_once_with(7)

    def test_structured_429_without_retry_after_uses_existing_backoff(self) -> None:
        rate_limit = TelegramApiError("sendMessage", "Too Many Requests", error_code=429)
        with (
            mock.patch.object(
                telegram_client, "post_json", side_effect=[rate_limit, {"ok": True}]
            ) as post_json,
            mock.patch.object(telegram_client.time, "sleep") as sleep,
        ):
            telegram_client.send_message("token", "1", "summary")

        self.assertEqual(post_json.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_long_retry_after_fails_without_sleeping_or_premature_retry(self) -> None:
        rate_limit = TelegramApiError(
            "sendMessage",
            "Too Many Requests",
            error_code=429,
            retry_after=telegram_client.MAX_TELEGRAM_RETRY_AFTER_SECONDS + 1,
        )
        with (
            mock.patch.object(telegram_client, "post_json", side_effect=rate_limit) as post_json,
            mock.patch.object(telegram_client.time, "sleep") as sleep,
        ):
            with self.assertRaises(TelegramApiError):
                telegram_client.send_message("token", "1", "summary")

        self.assertEqual(post_json.call_count, 1)
        sleep.assert_not_called()

    def test_structured_rate_limit_retry_attempts_remain_bounded(self) -> None:
        rate_limit = TelegramApiError("sendMessage", "Too Many Requests", error_code=429)
        with (
            mock.patch.object(telegram_client, "post_json", side_effect=rate_limit) as post_json,
            mock.patch.object(telegram_client.time, "sleep") as sleep,
        ):
            with self.assertRaises(TelegramApiError):
                telegram_client.send_message("token", "1", "summary")

        self.assertEqual(post_json.call_count, telegram_client.DELIVERY_ATTEMPTS)
        self.assertEqual(sleep.call_args_list, [mock.call(1), mock.call(2)])

    def test_bad_request_and_unauthorized_are_not_retried(self) -> None:
        for code in (400, 401, 403):
            with self.subTest(code=code):
                api_error = TelegramApiError("sendMessage", "Rejected", error_code=code)
                with (
                    mock.patch.object(
                        telegram_client, "post_json", side_effect=api_error
                    ) as post_json,
                    mock.patch.object(telegram_client.time, "sleep") as sleep,
                ):
                    with self.assertRaises(TelegramApiError):
                        telegram_client.send_message("token", "1", "summary")

                post_json.assert_called_once()
                sleep.assert_not_called()

    def test_structured_5xx_is_retried_with_short_backoff(self) -> None:
        api_error = TelegramApiError("sendMessage", "Server unavailable", error_code=503)
        with (
            mock.patch.object(
                telegram_client, "post_json", side_effect=[api_error, {"ok": True}]
            ) as post_json,
            mock.patch.object(telegram_client.time, "sleep") as sleep,
        ):
            telegram_client.send_message("token", "1", "summary")

        self.assertEqual(post_json.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_unrelated_api_errors_are_not_retried(self) -> None:
        with (
            mock.patch.object(
                telegram_client, "post_json", side_effect=RuntimeError("invalid API error")
            ) as post_json,
            mock.patch.object(telegram_client.time, "sleep") as sleep,
        ):
            with self.assertRaises(RuntimeError):
                telegram_client.send_message("token", "1", "summary")

        post_json.assert_called_once()
        sleep.assert_not_called()

    def test_unstructured_http_429_and_5xx_keep_legacy_retry_behavior(self) -> None:
        for code in (429, 502):
            with self.subTest(code=code):
                http_error = error.HTTPError(
                    "https://api.telegram.org/", code, "HTTP error", {}, None
                )
                with (
                    mock.patch.object(
                        telegram_client, "post_json", side_effect=[http_error, {"ok": True}]
                    ) as post_json,
                    mock.patch.object(telegram_client.time, "sleep") as sleep,
                ):
                    telegram_client.send_message("token", "1", "summary")

                self.assertEqual(post_json.call_count, 2)
                sleep.assert_called_once_with(1)
                self.assertTrue(http_error.closed)

    def test_full_report_document_429_uses_same_retry_policy(self) -> None:
        rate_limit = TelegramApiError(
            "sendDocument", "Too Many Requests", error_code=429, retry_after=3
        )
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "log.txt"
            log.write_text("log", encoding="utf-8")
            with (
                mock.patch.object(telegram_client, "post_json") as post_json,
                mock.patch.object(
                    telegram_client, "post_document", side_effect=[rate_limit, {"ok": True}]
                ) as post_document,
                mock.patch.object(telegram_client.time, "sleep") as sleep,
            ):
                telegram_client.send_report("token", "1", "summary", log, "full")

        post_json.assert_called_once()
        self.assertEqual(post_document.call_count, 2)
        sleep.assert_called_once_with(3)


if __name__ == "__main__":
    unittest.main()
