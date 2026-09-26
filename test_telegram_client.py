"""Tests for Telegram request construction and failure handling."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import telegram_client


class TelegramClientTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
