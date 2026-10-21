"""Tests for cron and systemd installers without changing the host."""

from __future__ import annotations

import argparse
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import install_codex_remote_control_systemd_user as remote_installer
import install_cron as cron_installer
import install_systemd_ping_timer as timer_installer
import install_systemd_user as systemd_installer
import install_systemd_weekly_watch as weekly_installer
import systemd_utils


class CronInstallerTest(unittest.TestCase):
    def test_ping_installers_share_three_default_times(self) -> None:
        self.assertEqual(cron_installer.DEFAULT_TIMES, ("08:00", "13:05", "18:10"))
        self.assertEqual(timer_installer.DEFAULT_TIMES, cron_installer.DEFAULT_TIMES)

    def test_build_block_quotes_every_shell_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="codex ping ") as directory:
            fake_module = Path(directory) / "install_cron.py"
            with mock.patch.object(cron_installer, "__file__", str(fake_module)):
                block = cron_installer.build_block(
                    ["08:05"],
                    "/opt/uv tools/uv",
                    "/tmp/codex ping.log",
                    "/tmp/codex ping.env",
                )

            self.assertIn("cd '" + str(Path(directory).resolve()) + "'", block)
        self.assertIn("'/opt/uv tools/uv' run", block)
        self.assertIn("CODEX_PING_ENV_FILE='/tmp/codex ping.env'", block)
        self.assertIn(">> '/tmp/codex ping.log' 2>&1", block)

    def test_build_block_escapes_percent_for_cron(self) -> None:
        block = cron_installer.build_block(["08:05"], "/opt/uv%stable", "/tmp/report%Y.log")

        self.assertIn(r"/opt/uv\%stable", block)
        self.assertIn(r"/tmp/report\%Y.log", block)

    def test_main_dry_run_does_not_install_crontab(self) -> None:
        args = argparse.Namespace(
            times=["09:30"],
            uv_bin="/usr/bin/uv",
            log_path="/tmp/report.log",
            env_file=None,
            dry_run=True,
            remove=False,
        )
        with (
            mock.patch.object(cron_installer, "parse_args", return_value=args),
            mock.patch.object(cron_installer, "current_crontab", return_value="MAILTO=a@b\n"),
            mock.patch.object(cron_installer, "install_crontab") as install,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(cron_installer.main(), 0)
        install.assert_not_called()

    def test_install_crontab_passes_contents_on_stdin(self) -> None:
        with mock.patch.object(cron_installer.subprocess, "run") as run:
            cron_installer.install_crontab("managed\n")
        run.assert_called_once_with(
            ["crontab", "-"],
            input="managed\n",
            text=True,
            encoding="utf-8",
            check=True,
        )


class SystemdInstallerTest(unittest.TestCase):
    def test_systemd_quote_escapes_backslash_quote_and_specifier(self) -> None:
        self.assertEqual(
            systemd_utils.systemd_quote('a\\b"c%d'),
            '"a\\\\b\\"c%%d"',
        )

    def test_shared_install_user_units_writes_and_activates_requested_unit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target_dir = Path(directory)
            systemctl = mock.Mock()

            installed = systemd_utils.install_user_units(
                {
                    "example.service": "[Service]\nType=oneshot\n",
                    "example.timer": "[Timer]\nPersistent=true\n",
                },
                "example.timer",
                False,
                target_dir=target_dir,
                systemctl=systemctl,
            )

            self.assertEqual(
                (target_dir / "example.service").read_text(encoding="utf-8"),
                "[Service]\nType=oneshot\n",
            )
            self.assertEqual(
                (target_dir / "example.timer").read_text(encoding="utf-8"),
                "[Timer]\nPersistent=true\n",
            )
            self.assertEqual(installed["example.timer"], target_dir / "example.timer")

        self.assertEqual(
            systemctl.call_args_list,
            [
                mock.call("daemon-reload"),
                mock.call("enable", "example.timer"),
                mock.call("restart", "example.timer"),
            ],
        )

    def test_shared_install_user_units_no_start_skips_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            systemctl = mock.Mock()
            systemd_utils.install_user_units(
                {"example.service": "[Service]\nType=simple\n"},
                "example.service",
                True,
                target_dir=Path(directory),
                systemctl=systemctl,
            )

        self.assertEqual(
            systemctl.call_args_list,
            [
                mock.call("daemon-reload"),
                mock.call("enable", "example.service"),
            ],
        )

    def test_listener_unit_quotes_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="codex ping ") as directory:
            fake_module = Path(directory) / "install_systemd_user.py"
            with mock.patch.object(systemd_installer, "__file__", str(fake_module)):
                unit = systemd_installer.unit_text("/opt/uv tools/uv")

            self.assertIn(
                "WorkingDirectory=" + str(Path(directory).resolve()).replace(" ", "\\x20"),
                unit,
            )
            self.assertIn('ExecStart="/opt/uv tools/uv" run', unit)
            self.assertIn(
                '"' + str(Path(directory).resolve() / "codex_ping_report.py") + '" --listen',
                unit,
            )

    def test_listener_unit_uses_systemd_escaping_not_shell_escaping(self) -> None:
        unit = systemd_installer.unit_text('/opt/uv "quoted"/owner\'s/%stable/uv')

        self.assertIn(
            'ExecStart="/opt/uv \\"quoted\\"/owner\'s/%%stable/uv" run',
            unit,
        )
        self.assertNotIn("'\\\"'\\\"'", unit)

    def test_listener_install_targets_temporary_home(self) -> None:
        args = argparse.Namespace(
            uv_bin="/usr/bin/uv",
            service_name="test-listener.service",
            no_start=False,
            dry_run=False,
        )
        with (
            tempfile.TemporaryDirectory() as home,
            mock.patch.object(systemd_installer, "parse_args", return_value=args),
            mock.patch.object(Path, "home", return_value=Path(home)),
            mock.patch.object(systemd_installer, "run_systemctl") as systemctl,
        ):
            self.assertEqual(systemd_installer.main(), 0)
            unit = Path(home) / ".config/systemd/user/test-listener.service"
            self.assertTrue(unit.is_file())
        self.assertEqual(
            systemctl.call_args_list,
            [
                mock.call("daemon-reload"),
                mock.call("enable", args.service_name),
                mock.call("restart", args.service_name),
            ],
        )

    def test_remote_control_no_start_does_not_restart(self) -> None:
        args = argparse.Namespace(service_name="test-remote.service", no_start=True, dry_run=False)
        with (
            tempfile.TemporaryDirectory() as home,
            mock.patch.object(remote_installer, "parse_args", return_value=args),
            mock.patch.object(Path, "home", return_value=Path(home)),
            mock.patch.object(remote_installer, "run_systemctl") as systemctl,
        ):
            self.assertEqual(remote_installer.main(), 0)
            unit = Path(home) / ".config/systemd/user/test-remote.service"
            self.assertTrue(unit.is_file())
        self.assertEqual(
            systemctl.call_args_list,
            [mock.call("daemon-reload"), mock.call("enable", args.service_name)],
        )

    def test_remote_control_unit_keeps_codex_in_foreground(self) -> None:
        unit = remote_installer.unit_text()

        self.assertIn("Type=simple", unit)
        self.assertIn("exec codex remote-control --no-daemon", unit)
        self.assertIn("Restart=on-failure", unit)

    def test_ping_timer_unit_uses_expected_schedule_and_quotes_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="codex ping ") as directory:
            fake_module = Path(directory) / "install_systemd_ping_timer.py"
            with mock.patch.object(timer_installer, "__file__", str(fake_module)):
                service, timer = timer_installer.unit_text(
                    "/opt/uv tools/uv",
                    "test-ping.service",
                    "test-ping.timer",
                    ["08:00", "13:05", "18:10"],
                    "/tmp/codex ping.env",
                )

        self.assertIn('ExecStart="/opt/uv tools/uv" run', service)
        self.assertIn('codex_ping_report.py" --scheduled', service)
        self.assertIn('Environment="CODEX_PING_ENV_FILE=/tmp/codex ping.env"', service)
        self.assertIn("OnCalendar=*-*-* 08:00:00", timer)
        self.assertIn("OnCalendar=*-*-* 13:05:00", timer)
        self.assertIn("OnCalendar=*-*-* 18:10:00", timer)
        self.assertIn("Persistent=true", timer)

    def test_ping_timer_install_removes_only_managed_cron(self) -> None:
        args = argparse.Namespace(
            times=["08:00"],
            uv_bin="/usr/bin/uv",
            service_name="test-ping.service",
            timer_name="test-ping.timer",
            env_file=None,
            keep_cron=False,
            no_start=False,
            dry_run=False,
        )
        with (
            tempfile.TemporaryDirectory() as home,
            mock.patch.object(timer_installer, "parse_args", return_value=args),
            mock.patch.object(Path, "home", return_value=Path(home)),
            mock.patch.object(timer_installer, "run_systemctl") as systemctl,
            mock.patch.object(timer_installer, "remove_managed_cron") as remove_cron,
        ):
            self.assertEqual(timer_installer.main(), 0)
            self.assertTrue((Path(home) / ".config/systemd/user/test-ping.service").is_file())
            self.assertTrue((Path(home) / ".config/systemd/user/test-ping.timer").is_file())
        remove_cron.assert_called_once()
        self.assertEqual(
            systemctl.call_args_list,
            [
                mock.call("daemon-reload"),
                mock.call("enable", args.timer_name),
                mock.call("restart", args.timer_name),
            ],
        )

    def test_weekly_watch_unit_uses_five_minute_calendar_and_quotes_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="codex ping ") as directory:
            fake_module = Path(directory) / "install_systemd_weekly_watch.py"
            with mock.patch.object(weekly_installer, "__file__", str(fake_module)):
                service, timer = weekly_installer.unit_text(
                    "/opt/uv tools/uv",
                    "test-weekly.service",
                    "test-weekly.timer",
                    "/tmp/codex ping.env",
                )

        self.assertIn('ExecStart="/opt/uv tools/uv" run', service)
        self.assertIn('codex_weekly_watch.py"', service)
        self.assertIn('Environment="CODEX_PING_ENV_FILE=/tmp/codex ping.env"', service)
        self.assertIn("OnCalendar=*-*-* *:00/5:00", timer)
        self.assertIn("Persistent=true", timer)
        self.assertIn("AccuracySec=30s", timer)

    def test_weekly_watch_install_targets_temporary_home(self) -> None:
        args = argparse.Namespace(
            uv_bin="/usr/bin/uv",
            service_name="test-weekly.service",
            timer_name="test-weekly.timer",
            env_file=None,
            no_start=False,
            dry_run=False,
        )
        with (
            tempfile.TemporaryDirectory() as home,
            mock.patch.object(weekly_installer, "parse_args", return_value=args),
            mock.patch.object(Path, "home", return_value=Path(home)),
            mock.patch.object(weekly_installer, "run_systemctl") as systemctl,
        ):
            self.assertEqual(weekly_installer.main(), 0)
            self.assertTrue((Path(home) / ".config/systemd/user/test-weekly.service").is_file())
            self.assertTrue((Path(home) / ".config/systemd/user/test-weekly.timer").is_file())
        self.assertEqual(
            systemctl.call_args_list,
            [
                mock.call("daemon-reload"),
                mock.call("enable", args.timer_name),
                mock.call("restart", args.timer_name),
            ],
        )


if __name__ == "__main__":
    unittest.main()
