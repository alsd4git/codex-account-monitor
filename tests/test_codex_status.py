"""Tests for Codex protocol compatibility and endpoint parsing."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codex_account_monitor import codex_status

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "codex_protocol"


def load_protocol_fixture(name: str) -> dict[str, object]:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def build_snapshot_from_fixtures(account_fixture: str, rate_fixture: str):
    return codex_status.build_account_snapshot(
        {
            "responses": {
                2: load_protocol_fixture(account_fixture),
                3: load_protocol_fixture(rate_fixture),
            }
        }
    )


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
    def test_consume_preflight_accepts_supported_data_envelopes(self):
        for wrapped in ((2,), (3,), (2, 3, 5)):
            with self.subTest(wrapped=wrapped):
                process = self.reset_process()
                rows = [json.loads(line) for line in process.stdout.getvalue().splitlines()]
                for row in rows:
                    if row["id"] in wrapped:
                        row["result"] = {"data": row["result"]}
                process.stdout = io.StringIO("".join(json.dumps(row) + "\n" for row in rows))
                with mock.patch.object(codex_status.subprocess, "Popen", return_value=process):
                    result = codex_status.call_codex_app_server(
                        1,
                        "/synthetic/codex",
                        consume={"creditId": "synthetic-credit", "idempotencyKey": "synthetic-key"},
                        expected_account_id="synthetic-account",
                    )
                self.assertIn("account/rateLimitResetCredit/consume", process.stdin.getvalue())
                self.assertEqual(
                    codex_status.rpc_result_payload(result["responses"][5])["accountId"],
                    "synthetic-account",
                )

    def test_wrapped_mismatched_account_still_blocks_consumption(self):
        process = self.reset_process(account="different-account")
        rows = [json.loads(line) for line in process.stdout.getvalue().splitlines()]
        for row in rows:
            row["result"] = {"data": row["result"]} if row["id"] in {2, 3} else row["result"]
        process.stdout = io.StringIO("".join(json.dumps(row) + "\n" for row in rows))
        with mock.patch.object(codex_status.subprocess, "Popen", return_value=process):
            with self.assertRaises(RuntimeError):
                codex_status.call_codex_app_server(
                    1,
                    "/synthetic/codex",
                    consume={"creditId": "synthetic-credit", "idempotencyKey": "synthetic-key"},
                    expected_account_id="synthetic-account",
                )
        self.assertNotIn("account/rateLimitResetCredit/consume", process.stdin.getvalue())

    def test_rpc_reset_credits_prefer_rpc_over_legacy_http(self) -> None:
        payload = {
            "availableCount": 2,
            "credits": [
                {
                    "id": "synthetic-reset",
                    "resetType": "codexRateLimits",
                    "status": "available",
                    "grantedAt": 2_000_000_000,
                    "expiresAt": 2_000_001_800,
                }
            ],
        }
        snapshot = codex_status.build_account_snapshot(
            {
                "responses": {
                    2: {"result": {"account": {"type": "chatgpt"}}},
                    3: {"result": {"rateLimitResetCredits": payload}},
                }
            }
        )
        with mock.patch.object(codex_status, "fetch_reset_credits") as http:
            enriched = codex_status.add_reset_credits(snapshot, 2)
        http.assert_not_called()
        self.assertEqual(enriched.reset_credits.available_count, 2)
        self.assertEqual(enriched.reset_credits.credits[0].expires_at, 2_000_001_800)
        self.assertEqual(enriched.reset_credits.credits[0].credit_id, "synthetic-reset")

    def reset_process(self, account="synthetic-account"):
        process = FakeProcess()
        rows = [
            {"id": 1, "result": {}},
            {"id": 2, "result": {"account": {"type": "chatgpt"}}},
            {"id": 3, "result": {"accountId": account}},
            {"id": 4, "result": {"outcome": "reset"}},
            {"id": 5, "result": {"accountId": account, "ordinaryUsageAllowed": True}},
        ]
        process.stdout = io.StringIO("".join(json.dumps(row) + "\n" for row in rows))
        return process

    def test_consume_rpc_is_account_bound_and_refreshes_afterwards(self):
        process = self.reset_process()
        params = {
            "creditId": "synthetic-credit",
            "idempotencyKey": "00000000-0000-4000-8000-000000000001",
        }
        with mock.patch.object(codex_status.subprocess, "Popen", return_value=process):
            payload = codex_status.call_codex_app_server(
                1, "/synthetic/codex", consume=params, expected_account_id="synthetic-account"
            )
        written = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        self.assertEqual(written[-2]["method"], "account/rateLimitResetCredit/consume")
        self.assertEqual(written[-2]["params"], params)
        self.assertEqual(written[-1]["method"], "account/rateLimits/read")
        self.assertEqual(payload["responses"][5]["result"]["accountId"], "synthetic-account")

    def test_consume_rpc_refuses_changed_account_before_sending(self):
        process = self.reset_process(account="different-synthetic-account")
        with mock.patch.object(codex_status.subprocess, "Popen", return_value=process):
            with self.assertRaises(RuntimeError):
                codex_status.call_codex_app_server(
                    1,
                    "/synthetic/codex",
                    consume={"creditId": "fake", "idempotencyKey": "fake-key"},
                    expected_account_id="synthetic-account",
                )
        self.assertNotIn("account/rateLimitResetCredit/consume", process.stdin.getvalue())

    def test_snapshot_parses_current_payload(self) -> None:
        snapshot = build_snapshot_from_fixtures(
            "account_read_chatgpt.json", "rate_limits_with_credits.json"
        )
        self.assertTrue(snapshot.logged_in)
        self.assertEqual(snapshot.primary.used_percent, 25.5)
        self.assertEqual(snapshot.secondary.label, "weekly")
        self.assertEqual(snapshot.compatibility_warnings, ())

    def test_snapshot_labels_windows_from_fixture_durations(self) -> None:
        snapshot = build_snapshot_from_fixtures(
            "account_read_chatgpt.json", "rate_limits_duration_override.json"
        )

        self.assertEqual(snapshot.primary.label, "weekly")

    def test_snapshot_parses_individual_allowance(self) -> None:
        snapshot = build_snapshot_from_fixtures(
            "account_read_chatgpt.json", "rate_limits_with_credits.json"
        )

        self.assertTrue(snapshot.credits.has_credits)
        self.assertIsNone(snapshot.credits.balance)
        self.assertEqual(snapshot.individual_limit.limit, 1000)
        self.assertEqual(snapshot.individual_limit.remaining, 0)
        self.assertEqual(snapshot.individual_limit.reset_at, 1785542401)

    def test_snapshot_accepts_envelopes_snake_case_and_flat_rates(self) -> None:
        snapshot = build_snapshot_from_fixtures(
            "account_read_data_envelope.json", "rate_limits_data_envelope_flat.json"
        )
        self.assertTrue(snapshot.logged_in)
        self.assertEqual(snapshot.primary.used_percent, 8)
        self.assertEqual(len(snapshot.compatibility_warnings), 3)

    def test_snapshot_accepts_unknown_limit_id(self) -> None:
        snapshot = build_snapshot_from_fixtures(
            "account_read_chatgpt.json", "rate_limits_unknown_id.json"
        )
        self.assertEqual(snapshot.secondary.used_percent, 40)
        self.assertIn(
            "unrecognized limit id 'renamed'",
            " ".join(snapshot.compatibility_warnings),
        )

    def test_snapshot_rejects_ambiguous_unknown_limit_ids(self) -> None:
        snapshot = build_snapshot_from_fixtures(
            "account_read_chatgpt.json", "rate_limits_ambiguous_unknown_ids.json"
        )
        self.assertIsNone(snapshot.primary)
        self.assertIn("multiple unknown limit ids", " ".join(snapshot.compatibility_warnings))

    def test_snapshot_warns_on_malformed_flat_rate_payload(self) -> None:
        snapshot = build_snapshot_from_fixtures(
            "account_read_chatgpt.json", "rate_limits_malformed_flat.json"
        )
        self.assertIsNone(snapshot.primary)
        self.assertIn("malformed rate-limits payload", " ".join(snapshot.compatibility_warnings))

    def test_snapshot_warns_on_unknown_rate_shape(self) -> None:
        snapshot = build_snapshot_from_fixtures(
            "account_read_chatgpt.json", "rate_limits_unknown_shape.json"
        )
        self.assertIn("unrecognized rate-limits payload", snapshot.compatibility_warnings[0])

    def test_reset_credit_fixtures_cover_available_and_empty_payloads(self) -> None:
        available_payload = load_protocol_fixture("reset_credits_available.json")
        available = codex_status.parse_reset_credits(available_payload["data"])
        self.assertEqual(available.available_count, 1)
        self.assertEqual(len(available.credits), 1)
        self.assertEqual(available.credits[0].status, "available")

        empty = codex_status.parse_reset_credits(load_protocol_fixture("reset_credits_empty.json"))
        unavailable = codex_status.parse_reset_credits(
            load_protocol_fixture("reset_credits_unavailable.json")
        )
        self.assertEqual(empty.available_count, 0)
        self.assertEqual(empty.credits, ())
        self.assertIsNone(unavailable.available_count)
        self.assertEqual(unavailable.credits, ())

    def test_fetch_reset_credits_accepts_data_envelope_and_custom_url(self) -> None:
        payload = load_protocol_fixture("reset_credits_available.json")
        with (
            mock.patch.object(
                codex_status,
                "load_codex_auth_tokens",
                return_value={"access_token": "secret", "account_id": "acct"},
            ),
            mock.patch.object(codex_status.request, "build_opener") as build_opener,
            mock.patch.dict(
                os.environ,
                {
                    "CODEX_RESET_CREDITS_URL": "https://example.test/reset",
                    "CODEX_ALLOW_CUSTOM_RESET_CREDITS_URL": "true",
                },
            ),
        ):
            build_opener.return_value.open.return_value = Response(payload)
            parsed = codex_status.fetch_reset_credits(4)

        self.assertEqual(parsed.available_count, 1)
        handler = build_opener.call_args.args[0]
        self.assertIsInstance(handler, codex_status._NoAuthenticatedRedirects)
        opened = build_opener.return_value.open
        opened.assert_called_once()
        request_arg = opened.call_args.args[0]
        self.assertEqual(opened.call_args.kwargs["timeout"], 4)
        self.assertEqual(request_arg.full_url, "https://example.test/reset")
        self.assertEqual(request_arg.get_header("Authorization"), "Bearer secret")
        self.assertNotIn("secret", str(request_arg.full_url))

    def test_reset_credit_redirect_is_rejected_before_followup_request(self) -> None:
        handler = codex_status._NoAuthenticatedRedirects()
        original = codex_status.request.Request(
            "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits",
            headers={"Authorization": "Bearer mock-secret", "ChatGPT-Account-ID": "acct"},
        )
        for target in (
            "https://untrusted.example/collect",
            "http://untrusted.example/collect",
            "https://chatgpt.com/somewhere-else",
        ):
            with self.subTest(target=target):
                self.assertIsNone(
                    handler.redirect_request(
                        original, None, 302, "Found", {"Location": target}, target
                    )
                )
                # HTTPRedirectHandler itself returns None; the opener's default
                # error handler is responsible for raising the final HTTPError.
                self.assertIsNone(
                    handler.http_error_302(
                        original, io.BytesIO(b""), 302, "Found", {"Location": target}
                    )
                )

    def test_reset_credit_http_redirect_remains_best_effort_unavailable(self) -> None:
        from urllib import error

        redirect = error.HTTPError(
            "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits",
            302,
            "Found",
            {"Location": "https://untrusted.example/collect"},
            io.BytesIO(b""),
        )
        with (
            mock.patch.object(
                codex_status,
                "load_codex_auth_tokens",
                return_value={"access_token": "mock-secret", "account_id": "acct"},
            ),
            mock.patch.object(codex_status.request, "build_opener") as build_opener,
        ):
            build_opener.return_value.open.side_effect = redirect
            with self.assertRaises(error.HTTPError):
                codex_status.fetch_reset_credits(4)

        build_opener.return_value.open.assert_called_once()
        self.assertTrue(redirect.closed)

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
