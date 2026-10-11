# Codex protocol fixtures

These small, anonymized payloads document response shapes accepted by
`codex_status.py`. They contain no account identifiers, emails, or tokens.

- `account_read_chatgpt.json`: standard authenticated account response.
- `account_read_data_envelope.json`: account response wrapped in `data` and
  using the snake-case auth field.
- `rate_limits_with_credits.json`: primary and weekly limits, credits, and an
  individual allowance.
- `rate_limits_duration_override.json`: duration metadata that overrides the
  positional primary-window label.
- `rate_limits_data_envelope_flat.json`: wrapped flat-rate response.
- `rate_limits_unknown_id.json` and `rate_limits_ambiguous_unknown_ids.json`:
  forward-compatible and ambiguous limit IDs.
- `rate_limits_malformed_flat.json` and `rate_limits_unknown_shape.json`:
  malformed and unrecognized responses that should produce warnings.
- `reset_credits_available.json`, `reset_credits_empty.json`, and
  `reset_credits_unavailable.json`: available, explicitly empty, and
  unavailable reset-credit results.
