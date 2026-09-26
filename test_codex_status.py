"""Tests for Codex protocol compatibility and endpoint parsing."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import codex_status


class Response:
    def __init__(self, payload: object) -> None:
        self.body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self.body


class RecordingStdin(io.StringIO):
    def close(self) -> None:
        """Keep written RPC requests available for assertions."""


class FakeProcess:
    def __init__(self) -> None:
        messages = [
            {"id": 1, "result": {}},
            {"id": 2, "result": {"account": {"type": "chatgpt"}}},
            {"id": 3, "result": {"rateLimits": {"primary": {"usedPercent": 12}}}},
        ]
        self.stdin = RecordingStdin()
        self.stdout = io.StringIO("".join(json.dumps(item) + "\n" for item in messages))
        self.stderr = io.StringIO("")
        self.returncode = 0

    def terminate(self) -> None:
        return None

    def kill(self) -> None:
        return None

    def wait(self, timeout=None) -> int:
        return 0


class CodexStatusTest(unittest.TestCase):
    def test_snapshot_parses_current_payload(self) -> None:
        snapshot = codex_status.build_account_snapshot(
            {
                "responses": {
                    2: {"result": {"account": {"type": "chatgpt", "email": "a@example.test"}}},
                    3: {"result": {"rateLimits": {"primary": {"usedPercent": "25.5"}}}},
                }
            }
        )
        self.assertTrue(snapshot.logged_in)
        self.assertEqual(snapshot.primary.used_percent, 25.5)
        self.assertEqual(snapshot.compatibility_warnings, ())

    def test_snapshot_labels_windows_from_duration(self) -> None:
        snapshot = codex_status.build_account_snapshot(
            {
                "responses": {
                    2: {"result": {"account": {"type": "chatgpt"}}},
                    3: {
                        "result": {
                            "rateLimits": {
                                "primary": {
                                    "usedPercent": 88,
                                    "windowDurationMins": 10080,
                                }
                            }
                        }
                    },
                }
            }
        )

        self.assertEqual(snapshot.primary.label, "weekly")

    def test_snapshot_parses_individual_allowance(self) -> None:
        snapshot = codex_status.build_account_snapshot(
            {
                "responses": {
                    2: {"result": {"account": {"type": "chatgpt"}}},
                    3: {
                        "result": {
                            "rateLimits": {
                                "credits": {"hasCredits": True, "balance": None},
                                "individualLimit": {
                                    "limit": "1000",
                                    "used": "1023.7056776285172",
                                    "remainingPercent": 0,
                                    "resetsAt": 1785542401,
                                },
                            }
                        }
                    },
                }
            }
        )

        self.assertEqual(snapshot.individual_limit.limit, 1000)
        self.assertEqual(snapshot.individual_limit.remaining, 0)
        self.assertEqual(snapshot.individual_limit.reset_at, 1785542401)

    def test_snapshot_accepts_envelopes_snake_case_and_flat_rates(self) -> None:
        snapshot = codex_status.build_account_snapshot(
            {
                "responses": {
                    2: {
                        "result": {
                            "data": {
                                "account": {"type": "api"},
                                "requires_openai_auth": False,
                            }
                        }
                    },
                    3: {"result": {"data": {"primary": {"usedPercent": 8}}}},
                }
            }
        )
        self.assertTrue(snapshot.logged_in)
        self.assertEqual(snapshot.primary.used_percent, 8)
        self.assertEqual(len(snapshot.compatibility_warnings), 3)

    def test_snapshot_accepts_unknown_limit_id(self) -> None:
        snapshot = codex_status.build_account_snapshot(
            {
                "responses": {
                    2: {"result": {"account": {"type": "chatgpt"}}},
                    3: {
                        "result": {
                            "rateLimitsByLimitId": {"renamed": {"secondary": {"usedPercent": 40}}}
                        }
                    },
                }
            }
        )
        self.assertEqual(snapshot.secondary.used_percent, 40)
        self.assertIn(
            "unrecognized limit id 'renamed'",
            " ".join(snapshot.compatibility_warnings),
        )

    def test_snapshot_rejects_ambiguous_unknown_limit_ids(self) -> None:
        snapshot = codex_status.build_account_snapshot(
            {
                "responses": {
                    2: {"result": {"account": {"type": "chatgpt"}}},
                    3: {
                        "result": {
                            "rateLimitsByLimitId": {
                                "alpha": {"primary": {"usedPercent": 10}},
                                "beta": {"primary": {"usedPercent": 90}},
                            }
                        }
                    },
                }
            }
        )
        self.assertIsNone(snapshot.primary)
        self.assertIn("multiple unknown limit ids", " ".join(snapshot.compatibility_warnings))

    def test_snapshot_warns_on_malformed_flat_rate_payload(self) -> None:
        snapshot = codex_status.build_account_snapshot(
            {
                "responses": {
                    2: {"result": {"account": {"type": "chatgpt"}}},
                    3: {"result": {"primary": None}},
                }
            }
        )
        self.assertIsNone(snapshot.primary)
        self.assertIn("malformed rate-limits payload", " ".join(snapshot.compatibility_warnings))

    def test_snapshot_warns_on_unknown_rate_shape(self) -> None:
        snapshot = codex_status.build_account_snapshot(
            {"responses": {2: {"result": {}}, 3: {"result": {"future": {}}}}}
        )
        self.assertIn("unrecognized rate-limits payload", snapshot.compatibility_warnings[0])

    def test_fetch_reset_credits_accepts_data_envelope_and_custom_url(self) -> None:
        with (
            mock.patch.object(
                codex_status,
                "load_codex_auth_tokens",
                return_value={"access_token": "secret", "account_id": "acct"},
            ),
            mock.patch.object(
                codex_status.request,
                "urlopen",
                return_value=Response({"data": {"available_count": 1, "credits": []}}),
            ) as urlopen,
            mock.patch.dict(
                os.environ,
                {
                    "CODEX_RESET_CREDITS_URL": "https://example.test/reset",
                    "CODEX_ALLOW_CUSTOM_RESET_CREDITS_URL": "true",
                },
            ),
        ):
            parsed = codex_status.fetch_reset_credits(4)

        self.assertEqual(parsed.available_count, 1)
        request_arg = urlopen.call_args.args[0]
        self.assertEqual(request_arg.full_url, "https://example.test/reset")
        self.assertNotIn("secret", str(request_arg.full_url))

    def test_fetch_reset_credits_rejects_an_untrusted_override(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"CODEX_RESET_CREDITS_URL": "https://example.test/reset"},
            clear=True,
        ):
            with self.assertRaisesRegex(RuntimeError, "trusted proxy"):
                codex_status.validate_reset_credits_endpoint("https://example.test/reset")

    def test_load_auth_tokens_rejects_incomplete_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "auth.json"
            path.write_text('{"tokens": {"access_token": "token"}}', encoding="utf-8")
            with mock.patch.dict(os.environ, {"CODEX_AUTH_FILE": str(path)}):
                with self.assertRaisesRegex(RuntimeError, "account_id"):
                    codex_status.load_codex_auth_tokens()

    def test_rpc_uses_configurable_methods(self) -> None:
        process = FakeProcess()
        with (
            mock.patch.object(codex_status.subprocess, "Popen", return_value=process),
            mock.patch.dict(
                os.environ,
                {
                    "CODEX_ACCOUNT_METHOD": "account/custom",
                    "CODEX_RATE_LIMITS_METHOD": "rates/custom",
                },
            ),
        ):
            result = codex_status.call_codex_app_server(1, "/usr/bin/codex")

        sent = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        self.assertIsNone(result["error"])
        self.assertIn("account/custom", [item["method"] for item in sent])
        self.assertIn("rates/custom", [item["method"] for item in sent])

    def test_resolve_codex_binary_falls_back_when_configured_path_is_missing(self) -> None:
        with (
            mock.patch.dict(os.environ, {"CODEX_BIN": "/missing/codex"}, clear=False),
            mock.patch.object(codex_status.shutil, "which", return_value="/usr/local/bin/codex"),
        ):
            resolved, warning = codex_status.resolve_codex_binary_with_warning("bash")

        self.assertEqual(resolved, "/usr/local/bin/codex")
        self.assertIsNotNone(warning)
        self.assertIn("/missing/codex", warning)
        self.assertIn("/usr/local/bin/codex", warning)


if __name__ == "__main__":
    unittest.main()
