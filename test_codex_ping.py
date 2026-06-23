"""Unit tests for pure parsing and formatting helpers."""

from __future__ import annotations

import unittest

import telegram_client
from report_format import format_reset_credits_minimal
from codex_status import parse_reset_credits


class CodexPingHelpersTest(unittest.TestCase):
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

        self.assertIn("Reset manuali: 1 disponibile", formatted)
        self.assertIn("Prossima scadenza:", formatted)

    def test_parse_allowed_user_ids(self) -> None:
        self.assertEqual(telegram_client.parse_allowed_user_ids("[1, 2]", "9"), {1, 2})
        self.assertEqual(telegram_client.parse_allowed_user_ids("3,4", "9"), {3, 4})
        self.assertEqual(telegram_client.parse_allowed_user_ids("", "123"), {123})


if __name__ == "__main__":
    unittest.main()
