"""Tests for Telegram request construction and failure handling."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import telegram_client
from test_codex_status import Response


class TelegramClientTest(unittest.TestCase):
    def test_post_json_builds_bot_api_request(self) -> None:
        with mock.patch.object(
            telegram_client.request,
            "urlopen",
            return_value=Response({"ok": True, "result": {}}),
        ) as urlopen:
            telegram_client.post_json(
                "TOKEN", "sendMessage", {"chat_id": "1", "text": "hello"}
            )

        req = urlopen.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.telegram.org/botTOKEN/sendMessage")
        self.assertIn(b'"text": "hello"', req.data)

    def test_post_json_rejects_api_error(self) -> None:
        with mock.patch.object(
            telegram_client.request,
            "urlopen",
            return_value=Response({"ok": False, "description": "bad"}),
        ):
            with self.assertRaisesRegex(RuntimeError, "sendMessage"):
                telegram_client.post_json("TOKEN", "sendMessage", {})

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
            mock.patch.object(
                telegram_client, "post_json", side_effect=OSError("offline")
            ),
            mock.patch.object(
                telegram_client,
                "post_document",
                side_effect=OSError("offline document"),
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "sendMessage failed.*sendDocument failed"
            ):
                telegram_client.send_report(
                    "token", "1", "summary", Path("log"), "full"
                )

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
        with mock.patch.object(
            telegram_client, "post_json", return_value={"ok": True, "result": {}}
        ):
            self.assertEqual(telegram_client.get_updates("token", 3, 10), [])


if __name__ == "__main__":
    unittest.main()
