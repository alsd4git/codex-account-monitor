# Security and privacy

Report suspected vulnerabilities privately to the maintainer. Use GitHub's
private vulnerability reporting if it is available for this repository, or an
existing private contact channel. Do not attach real tokens, auth files, bot
URLs, account captures or retained logs to a public issue.

The listener executes commands as its operating-system user. Keep both Telegram
user and chat allowlists restrictive. An empty user allowlist prevents listener
startup; Telegram chat IDs are not a substitute for sender authorization.
Protect the adjacent `.env` with mode `600` and never mount Codex credentials
into an untrusted service. Configure a custom reset-credit proxy only if you
trust it with the Codex bearer token. Authenticated reset-credit requests reject
redirects; ordinary system proxy configuration still applies to HTTP requests.

Normal reports and JSON intentionally contain account email, plan, usage,
timestamps and local paths. Full reports and retained logs include the configured
shell command and its stdout/stderr, which may contain sensitive output. They
are not a general-purpose secret sanitizer. Share only reviewed, redacted output
and send full reports only to trusted Telegram chats. The local doctor avoids
printing bearer tokens, bot tokens and account email.

The optional reset-expiry worker defaults to automatic consumption near expiry.
Use per-account/per-reset overrides to change this policy before enabling its
timer. Telegram callback buttons enforce both allowlists, account binding and
state revisions. CLI has the authority of the local OS user. Reset state contains
private account/credit references and idempotency keys; preserve it across
timeouts and protect it like other account state. See
[reset automation](docs/RESET_AUTOMATION.en.md) for defaults and recovery semantics.

Read [the publication checklist](docs/PUBLICATION_SECURITY.md) and
[the audit record](docs/PUBLICATION_AUDIT.md) before changing visibility. Passing
a secret scanner does not establish that every historical value is public-safe.
