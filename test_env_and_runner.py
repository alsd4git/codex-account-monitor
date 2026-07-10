"""Tests for local configuration and command execution."""

from __future__ import annotations

import os
import subprocess
import tempfile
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
        process = mock.Mock(returncode=-9)
        process.communicate.side_effect = [
            subprocess.TimeoutExpired("cmd", 1),
            ("partial", "problem"),
        ]
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(report.subprocess, "Popen", return_value=process),
        ):
            result = report.run_command("slow", "bash", 1, Path(directory) / "run.log")

        process.kill.assert_called_once()
        self.assertEqual(result.returncode, 124)
        self.assertIn("command timed out", result.stderr)


if __name__ == "__main__":
    unittest.main()
