"""Tests for read-only T3 Connect health probes."""

from __future__ import annotations

import json
import unittest
from unittest import mock

import codex_ping_report


class T3HealthTest(unittest.TestCase):
    @staticmethod
    def response(payload: dict[str, object], status: int = 200) -> mock.MagicMock:
        response = mock.MagicMock()
        response.__enter__.return_value.status = status
        response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
        return response

    def test_summary_reports_local_service_and_relay_probes(self) -> None:
        with (
            mock.patch.object(
                codex_ping_report,
                "systemd_user_service_status",
                return_value="✅ t3code.service: active, enabled",
            ),
            mock.patch.object(
                codex_ping_report,
                "urlopen",
                side_effect=[
                    self.response({"id": "private-environment-id"}),
                    self.response({"ok": True, "service": "relay"}),
                ],
            ) as urlopen,
        ):
            summary = codex_ping_report.build_t3_connect_health_summary()

        self.assertIn("✅ t3code.service: active, enabled", summary)
        self.assertIn("✅ endpoint ambiente locale: HTTP 200", summary)
        self.assertIn("✅ relay T3: healthy", summary)
        self.assertIn("non verifica il tunnel autenticato", summary)
        self.assertNotIn("private-environment-id", summary)
        self.assertEqual(urlopen.call_count, 2)

    def test_summary_reports_failed_probes_without_leaking_exception(self) -> None:
        with (
            mock.patch.object(
                codex_ping_report,
                "systemd_user_service_status",
                return_value="❌ t3code.service: inactive, enabled",
            ),
            mock.patch.object(
                codex_ping_report,
                "urlopen",
                side_effect=TimeoutError("private endpoint details"),
            ),
        ):
            summary = codex_ping_report.build_t3_connect_health_summary()

        self.assertIn("❌ endpoint ambiente locale non raggiungibile", summary)
        self.assertIn("❌ relay T3 non healthy/raggiungibile", summary)
        self.assertNotIn("private endpoint details", summary)

    def test_kittylitter_probe_uses_bounded_read_only_cli_call(self) -> None:
        result = mock.Mock(returncode=0)
        with mock.patch.object(codex_ping_report.subprocess, "run", return_value=result) as run:
            summary = codex_ping_report.build_kittylitter_health_summary()

        self.assertEqual(summary, "✅ Kittylitter probe Iroh: raggiungibile")
        run.assert_called_once_with(
            ["kittylitter", "probe", "--timeout-secs", "5", "--linger-secs", "0"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=10,
        )


if __name__ == "__main__":
    unittest.main()
