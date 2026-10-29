"""Tests for read-only T3 Connect health probes."""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from codex_account_monitor.cli import report as codex_ping_report


class T3HealthTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(
            codex_ping_report, "systemd_user_property", return_value="loaded"
        )
        self.load_state = patcher.start()
        self.addCleanup(patcher.stop)

    def test_optional_t3_absent_skips_network_probes(self) -> None:
        self.load_state.return_value = "not-found"
        with (
            mock.patch.dict(os.environ, {"CODEX_T3_ENVIRONMENT_URL": ""}),
            mock.patch.object(
                codex_ping_report,
                "systemd_user_service_status",
                return_value="❌ t3code.service: inactive, not-found",
            ),
            mock.patch.object(codex_ping_report, "urlopen") as urlopen,
        ):
            summary = codex_ping_report.build_t3_connect_health_summary()
        self.assertIn("non installato (opzionale)", summary)
        self.assertNotIn("❌", summary)
        urlopen.assert_not_called()

    def test_custom_t3_endpoint_is_probed_without_local_service(self) -> None:
        self.load_state.return_value = "not-found"
        endpoint = "http://127.0.0.1:4773/.well-known/t3/environment"
        with (
            mock.patch.dict(os.environ, {"CODEX_T3_ENVIRONMENT_URL": endpoint}),
            mock.patch.object(
                codex_ping_report,
                "systemd_user_service_status",
                return_value="❌ t3code.service: inactive, not-found",
            ),
            mock.patch.object(
                codex_ping_report, "_probe_json_endpoint", return_value=True
            ) as probe,
        ):
            summary = codex_ping_report.build_t3_connect_health_summary()
        probe.assert_any_call(endpoint)
        self.assertIn("✅ endpoint ambiente locale", summary)

    def test_probe_rejects_file_urls_and_embedded_credentials(self) -> None:
        with mock.patch.object(codex_ping_report, "urlopen") as urlopen:
            for url in (
                "file:///etc/passwd",
                "https://user:password@example.org/health",
                "https:///health",
            ):
                with self.subTest(url=url):
                    self.assertFalse(codex_ping_report._probe_json_endpoint(url))
        urlopen.assert_not_called()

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
