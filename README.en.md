# Codex Account Monitor: English guide

English | [Italiano](README.it.md) | [Home](README.md)

[![CI](https://github.com/alsd4git/codex-account-monitor/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/alsd4git/codex-account-monitor/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

Codex Account Monitor reads account status, rate limits, individual credits
and earned reset availability when exposed by Codex. It can run a real ping,
send a report to Telegram, listen for authorized commands and install optional
Linux user services. It is not an official OpenAI product; API payloads and
features can change across Codex versions and account plans.

## Requirements and setup

- Python 3.10 or later, [uv](https://docs.astral.sh/uv/getting-started/installation/)
  and an authenticated `codex` executable in `PATH`.
- Linux or macOS with Bash and Python `fcntl`; native Windows is unsupported.
  The systemd installers require Linux and a working user bus.
- Telegram is optional. The installed model must be available to your account.

```sh
git clone https://github.com/alsd4git/codex-account-monitor.git
cd codex-account-monitor
uv sync --locked
uv run python -m codex_account_monitor --help
```

Copy the example only when you need Telegram or non-default configuration:

```sh
cp .env.example .env
chmod 600 .env
```

`.env` is loaded from the clone root, including under systemd. To use another
file, set `CODEX_PING_ENV_FILE` or pass `--env-file` to the installers. Keep
tokens and private account information out of Git. The `telegram-bot-core`
dependency is public and pinned in `uv.lock`.

## Reports and diagnostics

```sh
# Account read only; no ping or Telegram message.
uv run python -m codex_account_monitor --status-only --dry-run

# The same read as JSON. Output can contain account identity and local paths.
uv run python -m codex_account_monitor --status-only --dry-run --json

# Local diagnostics; does not ping, send messages or restart services.
uv run python -m codex_account_monitor --doctor

# Real Codex ping; sends Telegram when configured.
uv run python -m codex_account_monitor
```

For the report command, `--dry-run` only disables Telegram delivery: **without
`--status-only` it still executes a real ping and may consume usage**. The
backend may not open a five-hour window even after a successful response; the
report compares the observed before/after state where possible. `full` report
format includes more details and command output; see `.env.example`.

The temporary log is removed after a run unless `--keep-log` is selected.
Retained logs can contain sensitive data. `CODEX_PING_LOG_RETENTION_DAYS`
controls retention; `0` disables expiry cleanup. Do not share reports or logs
without reviewing them. See [SECURITY.md](SECURITY.md).

## Telegram

Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and an explicit
`TELEGRAM_ALLOWED_USER_IDS` list in the local `.env`. The chat allowlist is
configured by `TELEGRAM_ALLOWED_CHAT_IDS` and defaults to `TELEGRAM_CHAT_ID`.
Both user and chat authorization are required for listener commands. See
`.env.example` for syntax and additional settings.

```sh
# Register the bot command menu without starting the listener.
uv run python -m codex_account_monitor --sync-telegram-commands

# Foreground listener; stop with Ctrl-C.
uv run python -m codex_account_monitor --listen
```

| Command | Action |
| --- | --- |
| `/status [full]` | Read account status and limits without a ping. |
| `/credits [full]` | Read credits and earned reset details. |
| `/resets` | Inspect reset policies and available actions. |
| `/ping [full]` | Execute a real ping and inspect the observed window transition. |
| `/services [diag]` | Inspect services; `diag` adds local diagnostics. |
| `/remote [status\|restart]` | Inspect or explicitly restart the known remote-control service. |
| `/help` | Show help. |

The listener uses long polling and can coexist with manual and timer-based
report delivery. Use only one listener for a bot; do not also configure a
webhook or another listener on a different host. Local locks prevent concurrent
listeners and overlapping pings on the same host. There is no arbitrary command
execution through Telegram.

## Scheduled services

The systemd installer supports `listener`, `ping`, `weekly-watch`,
`reset-watch` and `remote-control`. Preview each operation before installing:

```sh
uv run python -m codex_account_monitor.installers.systemd --help
uv run python -m codex_account_monitor.installers.systemd listener --dry-run
uv run python -m codex_account_monitor.installers.systemd ping --dry-run
```

Without `--dry-run`, the selected installer writes, enables and normally starts
its user service or timer; `--no-start` installs without starting. For example:

```sh
uv run python -m codex_account_monitor.installers.systemd listener
uv run python -m codex_account_monitor.installers.systemd ping
systemctl --user status codex-ping-bot.service
systemctl --user list-timers codex-ping.timer
journalctl --user -u codex-ping.service -f
```

The default ping schedule is 08:00, 13:05 and 18:10 local time; systemd may
delay execution according to timer accuracy. Enable user lingering if services
must run after reboot without an interactive login:

```sh
loginctl enable-linger "$USER"
```

The optional weekly watcher polls every five minutes and may run a real ping
when it detects a weekly reset; the first cycle initializes state only. It is
independent of the ping timer. Remote-control is a separate service: a running
process does not prove that the remote channel is reachable, and no periodic
blind restart is installed. A legacy cron installer is also available:

```sh
uv run python -m codex_account_monitor.installers.install_cron --dry-run
```

## Earned reset expiry

The separately installed reset worker has an **automatic default**: it warns
approximately 30 minutes before expiry and attempts to use eligible resets
approximately five minutes before expiry. Per-account and per-reset overrides
can change this. The worker is not enabled by installing the ping timer.

```sh
# Read reset state and persist local references; does not consume a reset.
uv run python -m codex_account_monitor.cli.resets list

# Simulate without consuming resets, sending notifications or writing reset state.
uv run python -m codex_account_monitor.cli.resets --dry-run simulate

# Preview the separate worker installation without enabling it.
uv run python -m codex_account_monitor.installers.systemd reset-watch --dry-run
```

The reset CLI's `--dry-run` is distinct from the report command's flag. Real
`use`, due worker ticks and reconciliation can consume earned resets. Use only
one automated reset manager per account; locks do not coordinate other tools.
See [reset automation](docs/RESET_AUTOMATION.md) for all modes, overrides,
Telegram buttons and operational caveats (currently in Italian).

## Compatibility and development

The report uses Codex app-server account and rate-limit RPCs. Availability of
individual limits and reset credits depends on the account and CLI version. A
best-effort, authenticated ChatGPT endpoint is used as a read fallback for
reports when the RPC does not expose reset credits; redirects are rejected.
Do not treat this integration as a stable public API.

```sh
uv sync --locked --dev
uv run ruff format --check .
uv run ruff check .
uv run python -m unittest discover -v
```

Tests use mocked Codex and Telegram responses. For detailed operations,
compatibility aliases and troubleshooting, see the
[operational reference](docs/OPERATIONS.it.md), currently in Italian. Security reports and disclosure are described in
[SECURITY.md](SECURITY.md); third-party licensing is in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
