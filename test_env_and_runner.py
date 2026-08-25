"""Tests for local configuration and command execution."""

from __future__ import annotations

import os
import signal
import stat
import shlex
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import codex_ping_report as report


class EnvironmentTest(unittest.TestCase):
    def test_parse_env_values_and_comments(self) -> None:
        self.assertEqual(report._parse_env_value("plain # comment"), "plain")
        self.assertEqual(report._parse_env_value("'value # kept'"), "value # kept")
        self.assertEqual(report._parse_env_value(r'"line\nnext"'), "line\nnext")

    def test_load_env_file_preserves_existing_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                "# ignored\nexport NEW_VALUE='hello world'\nEXISTING=new\nBROKEN\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"EXISTING": "old"}, clear=True):
                report.load_env_file(env_file)
                self.assertEqual(os.environ["NEW_VALUE"], "hello world")
                self.assertEqual(os.environ["EXISTING"], "old")

    def test_load_env_file_can_override(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text("VALUE=replaced\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"VALUE": "original"}, clear=True):
                report.load_env_file(env_file, override=True)
                self.assertEqual(os.environ["VALUE"], "replaced")

    def test_parse_env_bool(self) -> None:
        for value in ("1", "TRUE", "yes", "on"):
            self.assertTrue(report.parse_env_bool(value))
        for value in ("0", "false", "NO", "off"):
            self.assertFalse(report.parse_env_bool(value, True))
        self.assertTrue(report.parse_env_bool("unknown", True))

    def test_cleanup_expired_logs_preserves_recent_and_non_regular_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            log_dir = Path(directory)
            expired = log_dir / "codex_ping-expired.log"
            recent = log_dir / "codex_ping-recent.log"
            unrelated = log_dir / "unrelated.log"
            expired.write_text("expired", encoding="utf-8")
            recent.write_text("recent", encoding="utf-8")
            unrelated.write_text("unrelated", encoding="utf-8")
            old_time = time.time() - 3 * 86400
            os.utime(expired, (old_time, old_time))

            removed = report.cleanup_expired_logs(log_dir, 2)

            self.assertEqual(removed, 1)
            self.assertFalse(expired.exists())
            self.assertTrue(recent.exists())
            self.assertTrue(unrelated.exists())

    def test_listener_lock_uses_runtime_directory_and_releases(self) -> None:
        with (
            tempfile.TemporaryDirectory() as runtime_dir,
            mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime_dir}, clear=False),
        ):
            descriptor, path = report.acquire_listener_lock()
            self.assertEqual(path.parent, Path(runtime_dir))
            self.assertTrue(stat.S_ISREG(path.stat().st_mode))
            with self.assertRaises(report.ListenerAlreadyRunningError):
                report.acquire_listener_lock()
            report.release_lock(descriptor)
            descriptor, _ = report.acquire_listener_lock()
            report.release_lock(descriptor)

    def test_ping_lock_uses_a_distinct_lock_file(self) -> None:
        with (
            tempfile.TemporaryDirectory() as runtime_dir,
            mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime_dir}, clear=False),
        ):
            descriptor, path = report.acquire_ping_lock()
            self.assertIn("codex-ping-execution", path.name)
            with self.assertRaises(report.PingAlreadyRunningError):
                report.acquire_ping_lock()
            report.release_lock(descriptor)

    def test_scheduled_failure_state_alerts_once_per_streak(self) -> None:
        with (
            tempfile.TemporaryDirectory() as state_dir,
            mock.patch.dict(os.environ, {"XDG_STATE_HOME": state_dir}, clear=False),
        ):
            self.assertEqual(report.record_scheduled_result(False), (1, False))
            self.assertEqual(report.record_scheduled_result(False), (2, True))
            self.assertEqual(report.record_scheduled_result(False), (3, False))
            self.assertEqual(report.record_scheduled_result(True), (0, False))
            self.assertEqual(report.read_scheduled_failure_state()["consecutive_failures"], 0)


class CommandRunnerTest(unittest.TestCase):
    def test_run_command_captures_output_and_log(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "run.log"
            result = report.run_command(
                "printf stdout; printf stderr >&2; exit 7", "bash", 5, log_path
            )

            self.assertEqual(result.returncode, 7)
            self.assertEqual(result.stdout, "stdout")
            self.assertEqual(result.stderr, "stderr")
            log = log_path.read_text(encoding="utf-8")
            self.assertIn("[returncode] 7", log)
            self.assertIn("\n[stdout]\nstdout", log)
            self.assertIn("\n[stderr]\nstderr", log)

    def test_run_command_maps_timeout_to_124(self) -> None:
        process = mock.Mock(returncode=-signal.SIGTERM, pid=1234)
        process.communicate.side_effect = [
            subprocess.TimeoutExpired("cmd", 1),
            ("partial", "problem"),
        ]
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(report.subprocess, "Popen", return_value=process),
            mock.patch.object(report.os, "killpg") as killpg,
        ):
            result = report.run_command("slow", "bash", 1, Path(directory) / "run.log")

        killpg.assert_called_once_with(1234, signal.SIGTERM)
        process.communicate.assert_has_calls([mock.call(timeout=1), mock.call(timeout=1)])
        self.assertEqual(result.returncode, 124)
        self.assertIn("command timed out", result.stderr)

    def test_run_command_terminates_child_process_group(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp_dir = Path(directory)
            child_pid_path = temp_dir / "child.pid"
            term_marker = temp_dir / "child.term"
            child_script = temp_dir / "child.sh"
            child_script.write_text(
                f"echo $$ > {shlex.quote(str(child_pid_path))}\n"
                f"trap 'echo terminated > {shlex.quote(str(term_marker))}; exit 0' TERM\n"
                "while :; do sleep 1; done\n",
                encoding="utf-8",
            )
            command = f"bash {shlex.quote(str(child_script))} & wait"

            started = time.monotonic()
            result = report.run_command(command, "bash", 1, temp_dir / "run.log")

            self.assertEqual(result.returncode, 124)
            self.assertLess(time.monotonic() - started, 4)
            self.assertTrue(child_pid_path.is_file())
            self.assertTrue(term_marker.is_file(), "the child did not receive SIGTERM")

    def test_run_command_escalates_timeout_to_sigkill(self) -> None:
        process = mock.Mock(returncode=-signal.SIGKILL, pid=1234)
        process.communicate.side_effect = [
            subprocess.TimeoutExpired("cmd", 1),
            subprocess.TimeoutExpired("cmd", 1),
            ("partial", "problem"),
        ]
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(report.subprocess, "Popen", return_value=process),
            mock.patch.object(report.os, "killpg") as killpg,
        ):
            result = report.run_command("stuck", "bash", 1, Path(directory) / "run.log")

        self.assertEqual(
            killpg.call_args_list,
            [mock.call(1234, signal.SIGTERM), mock.call(1234, signal.SIGKILL)],
        )
        self.assertEqual(result.returncode, 124)

    def test_run_command_normalizes_byte_output_when_pipes_remain_open(self) -> None:
        process = mock.Mock(returncode=-signal.SIGKILL, pid=1234)
        process.stdout = mock.Mock()
        process.stderr = mock.Mock()
        final_timeout = subprocess.TimeoutExpired(
            "cmd",
            1,
            output=b"partial \xff output",
            stderr=b"problem \xfe",
        )
        process.communicate.side_effect = [
            subprocess.TimeoutExpired("cmd", 1),
            subprocess.TimeoutExpired("cmd", 1),
            final_timeout,
        ]
        process.wait.side_effect = subprocess.TimeoutExpired("cmd", 1)

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(report.subprocess, "Popen", return_value=process),
            mock.patch.object(report.os, "killpg"),
        ):
            log_path = Path(directory) / "run.log"
            result = report.run_command("stuck", "bash", 1, log_path)
            log = log_path.read_text(encoding="utf-8")

        self.assertEqual(result.returncode, 124)
        self.assertEqual(result.stdout, "partial � output")
        self.assertIn("problem �", result.stderr)
        self.assertIn("partial � output", log)
        process.stdout.close.assert_called_once()
        process.stderr.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
