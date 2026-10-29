"""Tests for the read-only local doctor command."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from codex_account_monitor import codex_doctor


class CodexDoctorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.args = Namespace(
            shell="bash",
            rpc_timeout=2,
            reset_credits_timeout=2,
            telegram_token="telegram-secret",
            telegram_chat_id="987654",
            telegram_allowed_user_ids="123",
            telegram_allowed_chat_ids="987654",
            doctor_config_warnings=(),
        )

    def test_idle_oneshot_is_healthy_when_timer_is_active_and_last_run_succeeded(self) -> None:
        with (
            mock.patch.object(
                codex_doctor,
                "systemd_user_service_status",
                return_value="✅ codex-ping.timer: active, enabled",
            ),
            mock.patch.object(
                codex_doctor,
                "systemd_user_property",
                side_effect=["success", "0", "Thu 2026-10-22 08:00:05 CEST"],
            ),
        ):
            status = codex_doctor._expected_oneshot_status("codex-ping.service")

        self.assertEqual(
            status,
            "inactive between runs; codex-ping.timer active; last run succeeded",
        )

    def test_idle_oneshot_is_not_healthy_when_last_run_failed(self) -> None:
        with (
            mock.patch.object(
                codex_doctor,
                "systemd_user_service_status",
                return_value="✅ codex-weekly-watch.timer: active, enabled",
            ),
            mock.patch.object(
                codex_doctor,
                "systemd_user_property",
                side_effect=["exit-code", "1"],
            ),
        ):
            status = codex_doctor._expected_oneshot_status("codex-weekly-watch.service")

        self.assertIsNone(status)

    def test_reports_healthy_probes_without_exposing_private_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            env_file = root / ".env"
            env_file.touch()
            state_dir = root / "state" / "codex_ping_report"
            state_dir.mkdir(parents=True)
            with (
                mock.patch.dict(
                    os.environ,
                    {"CODEX_PING_ENV_FILE": str(env_file), "XDG_STATE_HOME": str(root / "state")},
                ),
                mock.patch.object(
                    codex_doctor,
                    "resolve_codex_binary_with_warning",
                    return_value=("/usr/bin/codex", None),
                ),
                mock.patch.object(
                    codex_doctor.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(
                        ["codex", "--version"], 0, stdout="codex 1.2.3\n", stderr=""
                    ),
                ),
                mock.patch.object(
                    codex_doctor,
                    "call_codex_app_server",
                    return_value={"account": "private@example.com"},
                ),
                mock.patch.object(
                    codex_doctor,
                    "build_account_snapshot",
                    return_value=SimpleNamespace(auth_problem=False, logged_in=True),
                ),
                mock.patch.object(
                    codex_doctor,
                    "systemd_user_service_status",
                    return_value="✅ service: active, enabled",
                ),
                mock.patch.object(codex_doctor, "user_lingering_status", return_value="yes"),
                mock.patch.object(codex_doctor.codex_status, "fetch_reset_credits"),
            ):
                summary = codex_doctor.build_doctor_summary(self.args, root / "default.env")

        self.assertIn("[OK] Codex CLI: /usr/bin/codex; codex 1.2.3", summary)
        self.assertIn("[OK] Codex app-server/login: authenticated", summary)
        self.assertIn("[OK] Telegram user allowlist: 1 valid IDs", summary)
        self.assertIn("[OK] User lingering: yes", summary)
        self.assertIn("[OK] Reset-credit endpoint: reachable; response parsed", summary)
        self.assertIn("[OK] State directory:", summary)
        self.assertNotIn("telegram-secret", summary)
        self.assertNotIn("987654", summary)
        self.assertNotIn("private@example.com", summary)

    def test_unavailable_checks_do_not_stop_remaining_probes_or_leak_errors(self) -> None:
        self.args.doctor_config_warnings = ("CODEX_RPC_TIMEOUT",)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "CODEX_PING_ENV_FILE": str(root / "missing.env"),
                        "XDG_STATE_HOME": str(root / "missing-state"),
                    },
                ),
                mock.patch.object(
                    codex_doctor,
                    "resolve_codex_binary_with_warning",
                    side_effect=FileNotFoundError("private path"),
                ),
                mock.patch.object(
                    codex_doctor.telegram_client,
                    "parse_allowed_user_ids",
                    side_effect=ValueError("telegram-secret"),
                ),
                mock.patch.object(
                    codex_doctor.telegram_client,
                    "parse_allowed_chat_ids",
                    return_value=set(),
                ),
                mock.patch.object(
                    codex_doctor,
                    "systemd_user_service_status",
                    side_effect=OSError("private bus detail"),
                ),
                mock.patch.object(
                    codex_doctor,
                    "user_lingering_status",
                    side_effect=RuntimeError("private login detail"),
                ),
                mock.patch.object(
                    codex_doctor.codex_status,
                    "fetch_reset_credits",
                    side_effect=RuntimeError("Bearer telegram-secret"),
                ),
            ):
                summary = codex_doctor.build_doctor_summary(self.args, root / "default.env")

        self.assertIn("[UNAVAILABLE] Codex CLI", summary)
        self.assertIn("[UNAVAILABLE] Codex app-server/login", summary)
        self.assertIn("[WARN] Environment file:", summary)
        self.assertIn(
            "[WARN] Typed environment settings: invalid values ignored for CODEX_RPC_TIMEOUT",
            summary,
        )
        self.assertIn("[WARN] Telegram user allowlist: invalid configuration", summary)
        self.assertIn("[UNAVAILABLE] systemd --user codex-ping-bot.service", summary)
        self.assertIn("[UNAVAILABLE] User lingering", summary)
        self.assertIn("[UNAVAILABLE] Reset-credit endpoint", summary)
        self.assertIn("[OK] Log directory:", summary)
        self.assertNotIn("telegram-secret", summary)
        self.assertNotIn("private path", summary)
        self.assertNotIn("private bus detail", summary)

    def test_unreadable_env_file_is_reported_without_stopping_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with (
                mock.patch.dict(os.environ, {"CODEX_PING_ENV_FILE": str(root / ".env")}),
                mock.patch.object(
                    codex_doctor,
                    "resolve_codex_binary_with_warning",
                    side_effect=FileNotFoundError,
                ),
                mock.patch.object(
                    codex_doctor,
                    "systemd_user_service_status",
                    return_value="✅ service: active, enabled",
                ),
                mock.patch.object(codex_doctor, "user_lingering_status", return_value="yes"),
                mock.patch.object(codex_doctor.codex_status, "fetch_reset_credits"),
            ):
                summary = codex_doctor.build_doctor_summary(
                    self.args, root / "default.env", "PermissionError"
                )

        self.assertIn("[WARN] Environment file:", summary)
        self.assertIn("could not be read (PermissionError)", summary)
        self.assertIn("[OK] User lingering: yes", summary)


if __name__ == "__main__":
    unittest.main()
