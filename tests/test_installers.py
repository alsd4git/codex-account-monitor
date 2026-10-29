"""Tests for cron and systemd installers without changing the host."""

from __future__ import annotations

import argparse
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codex_account_monitor import systemd_utils
from codex_account_monitor.installers import install_cron as cron_installer
from codex_account_monitor.installers import systemd as installer


class CronInstallerTest(unittest.TestCase):
    def test_ping_installers_share_three_default_times(self) -> None:
        self.assertEqual(cron_installer.DEFAULT_TIMES, ("08:00", "13:05", "18:10"))
        args = installer.parse_args(["ping"])
        timer = installer.build_units(args)[args.timer_name]
        for time in cron_installer.DEFAULT_TIMES:
            self.assertIn(f"OnCalendar=*-*-* {time}:00", timer)

    def test_build_block_quotes_every_shell_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="codex ping ") as directory:
            with mock.patch.object(cron_installer, "PROJECT_ROOT", Path(directory)):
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
            with mock.patch.object(installer, "PROJECT_ROOT", Path(directory)):
                args = installer.parse_args(["listener", "--uv-bin", "/opt/uv tools/uv"])
                unit = installer.build_units(args)[args.service_name]
            self.assertIn(
                "WorkingDirectory=" + str(Path(directory).resolve()).replace(" ", "\\x20"), unit
            )
            self.assertIn(
                'ExecStart="/opt/uv tools/uv" run python -m codex_account_monitor --listen', unit
            )

    def test_listener_unit_uses_systemd_escaping_not_shell_escaping(self) -> None:
        args = installer.parse_args(
            ["listener", "--uv-bin", '/opt/uv "quoted"/owner\'s/%stable/uv']
        )
        unit = installer.build_units(args)[args.service_name]
        self.assertIn('ExecStart="/opt/uv \\"quoted\\"/owner\'s/%%stable/uv" run', unit)
        self.assertNotIn("'\\\"'\\\"'", unit)

    def test_all_jobs_install_expected_units_in_temporary_home(self) -> None:
        for name, job in installer.JOBS.items():
            for no_start in (False, True):
                with (
                    self.subTest(job=name, no_start=no_start),
                    tempfile.TemporaryDirectory() as home,
                    mock.patch.object(Path, "home", return_value=Path(home)),
                    mock.patch.object(systemd_utils, "run_systemctl") as systemctl,
                    mock.patch.object(installer, "remove_managed_cron") as remove_cron,
                    mock.patch("builtins.print"),
                ):
                    argv = [name] + (["--no-start"] if no_start else [])
                    self.assertEqual(installer.main(argv), 0)
                    unit_dir = Path(home) / ".config/systemd/user"
                    self.assertEqual(
                        {p.name for p in unit_dir.iterdir()},
                        {job.service, job.timer} if job.timer else {job.service},
                    )
                    enabled = job.timer or job.service
                    expected = [mock.call("daemon-reload"), mock.call("enable", enabled)]
                    if not no_start:
                        expected.append(mock.call("restart", enabled))
                    self.assertEqual(systemctl.call_args_list, expected)
                    self.assertEqual(remove_cron.call_count, int(name == "ping"))

    def test_every_job_dry_run_never_installs_or_changes_cron(self) -> None:
        for name in installer.JOBS:
            with (
                self.subTest(job=name),
                mock.patch.object(systemd_utils, "install_user_units") as install,
                mock.patch.object(installer, "remove_managed_cron") as remove_cron,
                mock.patch("builtins.print") as output,
            ):
                self.assertEqual(installer.main([name, "--dry-run"]), 0)
                install.assert_not_called()
                remove_cron.assert_not_called()
                self.assertTrue(output.called)

    def test_invalid_names_and_times_fail_before_installation(self) -> None:
        cases = (
            ["listener", "--service-name", "../escape.service"],
            ["ping", "--timer-name", "../escape.timer"],
            ["listener", "--service-name", "a.service\nExecStart=unsafe"],
            ["ping", "--service-name", "wrong.timer"],
            ["ping", "--time", "25:00"],
            ["listener", "--uv-bin", " "],
        )
        for argv in cases:
            with (
                self.subTest(argv=argv),
                mock.patch.object(systemd_utils, "install_user_units") as install,
                mock.patch.object(installer, "remove_managed_cron") as remove_cron,
            ):
                with self.assertRaises((ValueError, argparse.ArgumentTypeError)):
                    installer.main(argv)
                install.assert_not_called()
                remove_cron.assert_not_called()

    def test_remote_control_keeps_foreground_and_restart_settings(self) -> None:
        args = installer.parse_args(["remote-control"])
        unit = installer.build_units(args)[args.service_name]
        for setting in (
            "Type=simple",
            "exec codex remote-control --no-daemon",
            "Restart=on-failure",
            "StartLimitIntervalSec=300",
            "KillSignal=SIGINT",
            "TimeoutStopSec=20",
        ):
            self.assertIn(setting, unit)
        self.assertNotIn("WorkingDirectory=", unit)

    def test_ping_schedule_env_and_custom_unit_names(self) -> None:
        args = installer.parse_args(
            [
                "ping",
                "--uv-bin",
                "/opt/uv tools/uv",
                "--service-name",
                "test-ping.service",
                "--timer-name",
                "test-ping.timer",
                "--time",
                "08:00",
                "--time",
                "13:05",
                "--time",
                "18:10",
                "--env-file",
                "/tmp/codex ping.env",
            ]
        )
        units = installer.build_units(args)
        service, timer = units[args.service_name], units[args.timer_name]
        self.assertIn('ExecStart="/opt/uv tools/uv" run', service)
        self.assertIn("python -m codex_account_monitor --scheduled", service)
        self.assertIn('Environment="CODEX_PING_ENV_FILE=/tmp/codex ping.env"', service)
        for time in ("08:00", "13:05", "18:10"):
            self.assertIn(f"OnCalendar=*-*-* {time}:00", timer)
        self.assertIn("Unit=test-ping.service", timer)
        self.assertIn("Persistent=true", timer)

    def test_ping_can_keep_managed_cron(self) -> None:
        with (
            mock.patch.object(systemd_utils, "install_user_units", return_value={}),
            mock.patch.object(installer, "remove_managed_cron") as remove_cron,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(installer.main(["ping", "--keep-cron"]), 0)
        remove_cron.assert_not_called()

    def test_cron_migration_preserves_unrelated_entries(self) -> None:
        old = "MAILTO=ops@example.invalid\n" + cron_installer.build_block(
            ["08:00"], "/tools/uv", "/tmp/codex_ping.cron.log"
        )
        with (
            mock.patch.object(cron_installer, "current_crontab", return_value=old),
            mock.patch.object(cron_installer, "install_crontab") as install,
        ):
            installer.remove_managed_cron()
        install.assert_called_once_with("MAILTO=ops@example.invalid\n")

    def test_watchers_preserve_intervals_timeouts_and_reset_permissions(self) -> None:
        cases = (
            ("weekly-watch", "*-*-* *:00/5:00", "30s", "2min"),
            ("reset-watch", "*-*-* *:*:00,30", "1s", "4min"),
        )
        for name, calendar, accuracy, timeout in cases:
            with self.subTest(job=name):
                args = installer.parse_args([name, "--env-file", "/env with spaces/.env"])
                units = installer.build_units(args)
                service, timer = units[args.service_name], units[args.timer_name]
                self.assertIn(f"OnCalendar={calendar}", timer)
                self.assertIn(f"AccuracySec={accuracy}", timer)
                self.assertIn(f"TimeoutStartSec={timeout}", service)
                self.assertIn('Environment="CODEX_PING_ENV_FILE=/env with spaces/.env"', service)
                if name == "reset-watch":
                    self.assertIn("UMask=0077", service)
                    self.assertIn("python -m codex_account_monitor.cli.resets tick", service)


if __name__ == "__main__":
    unittest.main()
