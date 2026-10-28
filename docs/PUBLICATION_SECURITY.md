# Publication checklist

See [the audit record](PUBLICATION_AUDIT.md) for tested versions, scan scope,
privacy findings and the remaining owner decisions. This checklist alone does
not record completion or authorize publication.

- MIT license applies to the project code; `telegram-bot-core` is an independently MIT-licensed dependency.
- Confirm the tracked and full historical Git object graphs have no Codex session files, bearer tokens, Telegram bot tokens, `.env` instances, personal logs, or internal hostnames. A text-only API diff review is not a substitute for scanning a full clone (for example with Gitleaks).
- Keep `.env`, retained stdout/stderr logs, local status JSON, credentials and systemd service overrides out of Git; `.gitignore` is not protection for files already tracked.
- Codex RPC payload shapes and account endpoints are implementation details, not a stable third-party API. Document compatibility caveats without distributing real authenticated captures.
- Ensure examples are synthetic, verify the license provenance of all dependencies, run unit tests and check CI before changing visibility.
- Do not start listeners, cron/systemd timers, real Codex pings or Telegram deliveries merely to verify publication readiness.
