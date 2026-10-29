"""Reset automation tests: no Codex process, Telegram call or real reset."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codex_account_monitor.reset_manager import ResetManager
from codex_account_monitor.reset_policy import Policy, StateStore, default_state_path


class Backend:
    def __init__(self, now):
        self.data = {
            "accountId": "synthetic-account",
            "ordinaryUsageAllowed": True,
            "rateLimits": {"limitId": "codex", "primary": {"usedPercent": 60}},
            "rateLimitResetCredits": {
                "availableCount": 1,
                "credits": [
                    {
                        "id": "synthetic-credit",
                        "resetType": "codexRateLimits",
                        "status": "available",
                        "expiresAt": now + 1800,
                    }
                ],
            },
        }
        self.calls = []
        self.applied = set()
        self.timeout_once = False
        self.outcome = "reset"

    def read(self):
        return copy.deepcopy(self.data)

    def consume(self, account, request):
        self.calls.append((account, copy.deepcopy(request)))
        key = request["idempotencyKey"]
        outcome = "alreadyRedeemed" if key in self.applied else self.outcome
        if outcome in {"reset", "alreadyRedeemed"}:
            self.applied.add(key)
            self.data["rateLimitResetCredits"]["credits"] = []
            self.data["rateLimitResetCredits"]["availableCount"] = 0
        if self.timeout_once:
            self.timeout_once = False
            raise TimeoutError("synthetic timeout after possible server commit")
        return outcome, self.read()


class ResetManagerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "state" / "resets.json"
        self.now = 2_000_000_000.0
        self.backend = Backend(self.now)
        self.notifications = []
        self.manager = ResetManager(
            StateStore(self.path),
            self.backend,
            clock=lambda: self.now,
            notify=self.notifications.append,
        )
        patcher = mock.patch.dict(
            "os.environ",
            {
                "CODEX_RESET_MODE": "auto",
                "CODEX_RESET_NOTICE_MINUTES": "30",
                "CODEX_RESET_MARGIN_MINUTES": "5",
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def token(self):
        return self.manager.run(["list"])["cards"][0]["token"]

    def test_default_auto_warns_then_consumes_at_five_minutes(self):
        self.manager.run(["tick"])
        self.assertEqual(len(self.notifications), 1)
        self.assertEqual(self.backend.calls, [])
        self.now += 1500
        result = self.manager.run(["tick"])
        self.assertIn("reset", result["text"])
        self.assertEqual(len(self.backend.calls), 1)
        self.manager.run(["tick"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_reset_override_precedes_account_and_global(self):
        token = self.token()
        self.manager.run(["mode", "global", "off"])
        self.manager.run(["mode", "account", "confirm"])
        self.manager.run(["auto", token])
        self.now += 1500
        self.manager.run(["tick"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_skip_and_confirm_never_automatically_consume(self):
        token = self.token()
        self.manager.run(["mode", "account", "confirm"])
        self.now += 1500
        self.manager.run(["tick"])
        self.manager.run(["skip", token])
        self.manager.run(["tick"])
        self.assertEqual(self.backend.calls, [])

    def test_dry_run_does_not_write_notify_or_consume(self):
        self.now += 1500
        self.manager.run(["tick"], dry_run=True)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.notifications, [])
        self.assertEqual(self.backend.calls, [])

    def test_timeout_is_reconciled_with_same_key_even_if_credit_disappeared(self):
        token = self.token()
        self.backend.timeout_once = True
        with self.assertRaises(TimeoutError):
            self.manager.run(["use", token])
        self.assertTrue(next(iter(StateStore(self.path).load()["accounts"].values()))["pending"])
        self.manager.run(["reconcile"])
        self.assertEqual(self.backend.calls[0], self.backend.calls[1])
        self.assertFalse(
            next(iter(StateStore(self.path).load()["accounts"].values())).get("pending")
        )

    def test_pending_attempt_blocks_new_policy_edits(self):
        token = self.token()
        self.backend.timeout_once = True
        with self.assertRaises(TimeoutError):
            self.manager.run(["use", token])
        with self.assertRaises(RuntimeError):
            self.manager.run(["mode", "account", "off"])

    def test_changed_account_cannot_act_on_old_token(self):
        token = self.token()
        self.backend.data["accountId"] = "another-synthetic-account"
        with self.assertRaises(ValueError):
            self.manager.run(["use", token])
        self.assertEqual(self.backend.calls, [])

    def test_double_click_and_stale_revision_are_rejected(self):
        card = self.manager.run(["list"])["cards"][0]
        self.manager.run(["skip", card["token"]], revision=card["revision"])
        with self.assertRaises(ValueError):
            self.manager.run(["use", card["token"]], revision=card["revision"])
        self.assertEqual(self.backend.calls, [])

    def test_custom_schedule_survives_restart_and_must_be_before_expiry(self):
        token = self.token()
        self.manager.run(["in", token, "2"])
        restarted = ResetManager(StateStore(self.path), self.backend, clock=lambda: self.now)
        self.now += 120
        restarted.run(["tick"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_invalid_schedule_and_policy_leave_state_unchanged(self):
        token = self.token()
        previous = self.path.read_bytes()
        for words in (["in", token, "100"], ["config", "account", "margin", "45"]):
            with self.assertRaises(ValueError):
                self.manager.run(words)
            self.assertEqual(previous, self.path.read_bytes())

    def test_workspace_restriction_blocks_consumption(self):
        token = self.token()
        self.backend.data["rateLimits"]["rateLimitReachedType"] = (
            "workspace_member_usage_limit_reached"
        )
        with self.assertRaises(RuntimeError):
            self.manager.run(["use", token])
        self.assertEqual(self.backend.calls, [])

    def test_failed_notification_is_retained_without_redeeming_twice(self):
        self.manager.notify = mock.Mock(side_effect=OSError("offline"))
        self.now += 1500
        self.manager.run(["tick"])
        self.assertEqual(len(self.backend.calls), 1)
        self.manager.notify = self.notifications.append
        self.now += 60
        self.manager.run(["tick"])
        self.assertEqual(len(self.backend.calls), 1)
        self.assertTrue(self.notifications)

    def test_unknown_restored_access_halts_further_consumption(self):
        token = self.token()
        self.backend.data["ordinaryUsageAllowed"] = False
        result = self.manager.run(["use", token])
        self.assertTrue(result["halted"])
        with self.assertRaises(ValueError):
            self.manager.run(["resume"])

    def test_corrupt_state_fails_closed(self):
        self.path.parent.mkdir()
        self.path.write_text("{broken")
        with self.assertRaises(ValueError):
            self.manager.run(["tick"])
        self.assertEqual(self.backend.calls, [])

    def test_lock_prevents_cli_scheduler_race(self):
        with StateStore(self.path).locked():
            with self.assertRaisesRegex(RuntimeError, "busy"):
                self.manager.run(["tick"])

    def test_idle_worker_avoids_rpc_and_state_is_owner_only(self):
        self.manager.run(["mode", "account", "off"])
        with mock.patch.object(self.backend, "read", side_effect=AssertionError("idle RPC")):
            self.manager.run(["tick"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_missing_credit_details_never_redeems(self):
        self.backend.data["rateLimitResetCredits"]["credits"] = None
        self.manager.run(["tick"])
        self.assertEqual(self.backend.calls, [])

    def test_nothing_to_reset_is_not_reported_as_successful_consumption(self):
        token = self.token()
        self.backend.outcome = "nothingToReset"
        result = self.manager.run(["use", token])
        self.assertIn("nothingToReset", result["text"])
        self.assertFalse(result["cards"] == [])

    def test_defaults_and_env_path(self):
        self.assertEqual(Policy().mode, "auto")
        with mock.patch.dict("os.environ", {"CODEX_RESET_STATE_FILE": str(self.path)}):
            self.assertEqual(default_state_path(), self.path)

    def test_global_off_can_be_set_without_rpc_or_login(self):
        with mock.patch.object(self.backend, "read", side_effect=AssertionError("no RPC required")):
            result = self.manager.run(["mode", "global", "off"])
        self.assertIn("Policy globale: off", result["text"])
        self.assertEqual(StateStore(self.path).load()["policy"]["mode"], "off")

    def test_account_changes_during_preflight_cancel_without_consuming(self):
        token = self.token()
        original = self.backend.read()
        changed = {**original, "accountId": "different-account-at-final-check"}
        with mock.patch.object(self.backend, "read", side_effect=[original, changed]):
            with self.assertRaises(RuntimeError):
                self.manager.run(["use", token])
        self.assertEqual(self.backend.calls, [])

    def test_expired_credit_and_missing_account_never_consume(self):
        token = self.token()
        self.now += 1801
        with self.assertRaises(ValueError):
            self.manager.run(["use", token])
        self.backend.data.pop("accountId")
        with self.assertRaises(RuntimeError):
            self.manager.run(["tick"])
        self.assertEqual(self.backend.calls, [])

    def test_unknown_outcome_keeps_key_and_notifies_once(self):
        token = self.token()
        self.backend.outcome = "synthetic-unknown-outcome"
        for words in (["use", token], ["reconcile"]):
            with self.assertRaises(RuntimeError):
                self.manager.run(words)
        self.assertEqual(self.backend.calls[0], self.backend.calls[1])
        self.assertEqual(len(self.notifications), 1)

    def test_off_policy_persists_per_account_and_auto_is_inherited_for_new_account(self):
        self.manager.run(["mode", "account", "off"])
        self.backend.data["accountId"] = "new-account"
        self.assertIn("· auto ·", self.manager.run(["list"])["text"])
        self.backend.data["accountId"] = "synthetic-account"
        self.assertIn("· off ·", self.manager.run(["list"])["text"])

    def test_invalid_inherited_timing_can_be_repaired_through_config(self):
        self.manager.run(["config", "account", "margin", "20"])
        with mock.patch.dict("os.environ", {"CODEX_RESET_NOTICE_MINUTES": "10"}):
            with self.assertRaises(ValueError):
                self.manager.run(["list"])
            self.manager.run(["config", "account", "margin", "3"])

    def test_simulate_alias_never_consumes_or_writes(self):
        self.now += 1500
        self.manager.run(["simulate"])
        self.assertFalse(self.path.exists())
        self.assertEqual(self.backend.calls, [])

    def test_due_consumption_precedes_slow_telegram_delivery(self):
        events = []
        self.now += 1500
        original_consume = self.backend.consume

        def consume(*args):
            events.append("consume")
            return original_consume(*args)

        self.backend.consume = consume
        self.manager.notify = lambda event: events.append("notify")
        self.manager.run(["tick"])
        self.assertEqual(events[0], "consume")

    def test_absolute_schedule_requires_offset_and_can_override_account_off(self):
        from datetime import datetime, timezone

        token = self.token()
        self.manager.run(["mode", "account", "off"])
        when = datetime.fromtimestamp(self.now + 60, timezone.utc).isoformat()
        self.manager.run(["at", token, when])
        self.now += 60
        self.manager.run(["tick"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_failed_notice_is_dropped_if_reset_was_skipped(self):
        token = self.token()
        self.manager.notify = mock.Mock(side_effect=OSError("offline"))
        self.manager.run(["tick"])
        self.manager.run(["skip", token])
        self.manager.notify = self.notifications.append
        self.now += 61
        self.manager.run(["tick"])
        self.assertEqual(self.notifications, [])


if __name__ == "__main__":
    unittest.main()
