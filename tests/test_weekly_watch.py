"""Tests for the weekly reset watcher state machine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from codex_account_monitor.cli import weekly_watch as watcher


class WeeklyWatchTest(unittest.TestCase):
    def test_default_state_file_honors_xdg_state_home(self) -> None:
        with mock.patch.dict(
            watcher.os.environ, {"XDG_STATE_HOME": "/tmp/codex-state"}, clear=False
        ):
            self.assertEqual(
                watcher.default_state_file(),
                Path("/tmp/codex-state/codex_ping_report/weekly-reset.json"),
            )

    def test_weekly_reset_at_prefers_weekly_window(self) -> None:
        snapshot = SimpleNamespace(
            primary=SimpleNamespace(label="5h", reset_at=100),
            secondary=SimpleNamespace(label="weekly", reset_at=200),
        )
        self.assertEqual(watcher.weekly_reset_at(snapshot), 200)

    def test_weekly_reset_at_falls_back_when_windows_are_reordered(self) -> None:
        snapshot = SimpleNamespace(
            primary=SimpleNamespace(label="weekly", reset_at=200),
            secondary=SimpleNamespace(label="5h", reset_at=100),
        )
        self.assertEqual(watcher.weekly_reset_at(snapshot), 200)

    def test_reset_detected_for_early_scheduled_and_usage_resets(self) -> None:
        threshold = watcher.RESET_AT_CHANGE_THRESHOLD_SECONDS
        self.assertEqual(
            watcher.reset_detection_reason(10_000, 10_000 - threshold, 0.0, 0.0),
            "reset_at_moved_earlier",
        )
        self.assertEqual(
            watcher.reset_detection_reason(10_000, 10_000 + threshold, 0.0, 0.0),
            "reset_at_advanced",
        )
        self.assertEqual(
            watcher.reset_detection_reason(10_000, 10_001, 45.0, 0.0),
            "weekly_usage_dropped",
        )
        self.assertIsNone(watcher.reset_detection_reason(10_000, 10_001, 0.0, 0.0))
        self.assertIsNone(watcher.reset_detection_reason(None, 20_000, 0.0, 0.0))

    def test_state_is_written_atomically_with_restricted_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "weekly-reset.json"
            watcher.save_state(path, {"last_reset_at": 123})
            self.assertEqual(watcher.load_state(path), {"last_reset_at": 123})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
