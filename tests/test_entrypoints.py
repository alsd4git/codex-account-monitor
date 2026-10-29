"""Exercise public command paths without contacting Codex or Telegram."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codex_account_monitor.cli import report

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class EntrypointTest(unittest.TestCase):
    def test_module_commands_offer_help_without_running_actions(self) -> None:
        modules = (
            "codex_account_monitor",
            "codex_account_monitor.cli.resets",
            "codex_account_monitor.cli.weekly_watch",
            "codex_account_monitor.installers.install_cron",
            "codex_account_monitor.installers.install_systemd_user",
            "codex_account_monitor.installers.install_systemd_ping_timer",
            "codex_account_monitor.installers.install_systemd_reset_watch",
            "codex_account_monitor.installers.install_systemd_weekly_watch",
            "codex_account_monitor.installers.install_codex_remote_control_systemd_user",
        )
        with tempfile.TemporaryDirectory() as directory:
            env = {**os.environ, "CODEX_PING_ENV_FILE": str(Path(directory) / "absent.env")}
            for module in modules:
                with self.subTest(module=module):
                    result = subprocess.run(
                        [sys.executable, "-m", module, "--help"],
                        cwd=PROJECT_ROOT,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("usage:", result.stdout)
                    self.assertEqual(result.stderr, "")

    def test_existing_script_paths_work_outside_the_repository(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = {**os.environ, "CODEX_PING_ENV_FILE": str(Path(directory) / "absent.env")}
            for script in ("codex_ping_report.py", "codex_resets.py", "codex_weekly_watch.py"):
                with self.subTest(script=script):
                    result = subprocess.run(
                        [sys.executable, str(PROJECT_ROOT / script), "--help"],
                        cwd=directory,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("usage:", result.stdout)
                    self.assertEqual(result.stderr, "")

    def test_default_env_is_loaded_from_repository_root(self) -> None:
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(report, "warn_if_env_file_permissions_unsafe"),
            mock.patch.object(report, "load_env_file") as load,
        ):
            report.load_local_env()
        load.assert_called_once_with(PROJECT_ROOT / ".env", override=False)


if __name__ == "__main__":
    unittest.main()
