# Codex Account Monitor: operational reference

English | [Italiano](OPERATIONS.it.md)

This reference covers configuration, compatibility and service operations. For
setup, see the [English guide](../README.en.md) or
[guida italiana](../README.it.md).

[![CI](https://github.com/alsd4git/codex-account-monitor/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/alsd4git/codex-account-monitor/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](../LICENSE)

The monitor can run a Codex ping, capture temporary stdout and stderr, read
authentication and account limits, and send a compact or full Telegram report.
Credit and earned reset data are shown when exposed by the account and backend.

## Requirements

- Python 3.10 or later, [uv](https://docs.astral.sh/uv/getting-started/installation/)
  and an authenticated `codex` executable in `PATH`.
- Linux or macOS with Bash and Python `fcntl`. Native Windows is unsupported;
  systemd units require Linux.
- Telegram is optional. When `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are
  configured, reports can be sent to that chat. A run does not create a chat.
- Temporary logs are removed after the run unless `--keep-log` is selected.

See [SECURITY.md](../SECURITY.md) for output privacy and vulnerability reports,
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) for third-party licenses and
[PUBLICATION_AUDIT.md](PUBLICATION_AUDIT.md) for the publication audit.

## First run

```bash
git clone https://github.com/alsd4git/codex-account-monitor.git
cd codex-account-monitor
uv sync --locked
uv run python -m codex_account_monitor --help
```

`--help` does not access the account or send messages. The repository and its
public MIT-licensed `telegram-bot-core` dependency must be accessible. The
dependency is pinned in `uv.lock`. `.env` is optional. To read account status
without running a ping, use `--status-only --dry-run`. A plain `--dry-run`
still runs the ping and may consume usage.

## Local environment

The program loads `.env` from the clone root, including when started as a
Python module. `CODEX_PING_ENV_FILE` selects another file.

```bash
cp .env.example .env
chmod 600 .env
```

Example configuration. Replace placeholders locally and do not commit them:

```bash
CODEX_PING_COMMAND="codex exec --ephemeral --skip-git-repo-check --ignore-user-config --model gpt-6-luna -C /tmp -c 'model_reasoning_effort=\"low\"' ping"
TELEGRAM_BOT_TOKEN='...'
TELEGRAM_CHAT_ID='<chat_id>'
TELEGRAM_ALLOWED_USER_IDS='[123456789]'
TELEGRAM_ALLOWED_CHAT_IDS='[-1001234567890]'
CODEX_PING_REPORT_FORMAT='minimal'
CODEX_PING_KEEP_LOG='0'
CODEX_PING_LOG_RETENTION_DAYS='14'
CODEX_RESET_CREDITS_TIMEOUT='20'
CODEX_PRIMARY_WARN_PERCENT='90'
CODEX_WEEKLY_WARN_PERCENT='95'
CODEX_RESET_CREDIT_WARN_DAYS='7'
```

`CODEX_ACCOUNT_METHOD` and `CODEX_RATE_LIMITS_METHOD` can override RPC names for
compatibility. `CODEX_RESET_CREDITS_URL` accepts HTTPS on `chatgpt.com` and its
subdomains. A trusted proxy also requires
`CODEX_ALLOW_CUSTOM_RESET_CREDITS_URL=true` because it receives a bearer token.

```bash
export CODEX_PING_ENV_FILE=/absolute/path/to/your/envfile
export CODEX_BIN=/path/to/codex
```

`CODEX_BIN` is useful when cron has a limited `PATH`. If the configured file
is missing or not executable, the program tries `PATH` and the login shell,
and reports the fallback. Update or remove `CODEX_BIN` to clear the warning.

## Using `uv`

```bash
# Real ping. Sends Telegram when configured.
uv run python -m codex_account_monitor

# Real ping, without Telegram delivery.
uv run python -m codex_account_monitor --dry-run

# Local diagnostics, without a ping, service restart or message.
uv run python -m codex_account_monitor --doctor

# Account read without a ping or Telegram delivery.
uv run python -m codex_account_monitor --status-only --dry-run
uv run python -m codex_account_monitor --status-only --dry-run --json
```

`--doctor` checks Codex, Telegram configuration, user units and required
directories. The reset endpoint check is best-effort and needs local login.

- `--status-only` does not run `codex exec` and does not open a 5h window.
- A real ping aims to open or update the window, but `pong` does not guarantee
  that the backend opened it. The report warns if the before/after probe cannot
  verify the window.
- For the report command, `--dry-run` only disables Telegram delivery.
- `CODEX_PING_KEEP_LOG=1` retains the temporary log. Real ping logs include
  `[telemetry]` with the resolved executable, session ID and before/after 5h
  snapshots. `transition` is `opened`, `changed`, `unchanged`, `disappeared`
  or `unavailable`.
- `CODEX_PING_LOG_RETENTION_DAYS=14` removes older retained logs; `0` disables
  retention cleanup. Logs and JSON may contain account identity or local paths.
- `CODEX_RESET_CREDIT_WARN_DAYS` controls expiry warnings; `0` disables them.

## Expiring resets

The separate [reset automation guide](RESET_AUTOMATION.md) documents the CLI,
Telegram buttons, policies and overrides. That guide is currently in Italian.
The default policy is **automatic**: warn approximately 30 minutes before
expiry and attempt to consume an eligible reset approximately five minutes
before expiry. Reset and account overrides take precedence. The separately
installed worker is not enabled by installing the ping timer.

```bash
uv run python -m codex_account_monitor.cli.resets list
uv run python -m codex_account_monitor.cli.resets --dry-run simulate
uv run python -m codex_account_monitor.installers.systemd reset-watch --dry-run
```

`list` reads the account and persists local references. `simulate` with
`--dry-run` does not consume resets, send notifications or modify reset state.
This flag has a different meaning from the report command's `--dry-run`.

## Scheduled pings

The systemd user timer is the recommended scheduler. It logs through
`journalctl`, can recover a missed run after boot, and replaces the cron block
managed by this project without changing other cron entries. It sends a
consecutive-failure alert after the second failed scheduled run, without
repeating it for the same failure sequence.

```bash
# Preview, then install and start the timer.
uv run python -m codex_account_monitor.installers.systemd ping --dry-run
uv run python -m codex_account_monitor.installers.systemd ping

# Or specify an environment file outside the clone.
uv run python -m codex_account_monitor.installers.systemd ping --env-file "/path/with spaces/codex.env"

systemctl --user list-timers codex-ping.timer
systemctl --user start codex-ping.service
journalctl --user -u codex-ping.service -f
```

The default local times are 08:00, 13:05 and 18:10. The afternoon schedules
allow a margin after expected window boundaries, but systemd can delay a run
by up to `AccuracySec=1min`. The timer does not schedule service restarts.

### Optional weekly reset watcher

The independent weekly watcher polls `account/rateLimits/read` every five
minutes. It stores the last observed reset and detects a scheduled advance, a
significant earlier expiry or a sharp drop in weekly usage. On detection it
runs a real ping and sends the normal Telegram report. If the ping fails, the
next check retries. State includes the timestamp, exit code and observed 5h
transition. The first cycle initializes state without running `codex exec`.

```bash
uv run python -m codex_account_monitor.installers.systemd weekly-watch --dry-run
uv run python -m codex_account_monitor.installers.systemd weekly-watch
systemctl --user list-timers codex-weekly-watch.timer
journalctl --user -u codex-weekly-watch.service -f
systemctl --user disable --now codex-weekly-watch.timer
```

State is stored in `~/.local/state/codex_ping_report/weekly-reset.json` and a
runtime lock prevents concurrent runs. `Persistent=true` catches up on missed
checks after reboot; `AccuracySec=30s` bounds timer scheduling slack. The
backend does not separately acknowledge a 5h window opening. The real ping
and its before/after telemetry do not guarantee that the window opened.

## Legacy cron

```bash
# Preview or install the project-managed cron block.
uv run python -m codex_account_monitor.installers.install_cron --dry-run
uv run python -m codex_account_monitor.installers.install_cron

# Use an external environment file.
uv run python -m codex_account_monitor.installers.install_cron --env-file "/path/with spaces/codex.env"

# Remove only this project's managed block.
uv run python -m codex_account_monitor.installers.install_cron --remove
```

The installer quotes the environment file path and sets `CODEX_PING_ENV_FILE`
in the cron entry. For a manually managed entry at 08:00:

```cron
0 8 * * * cd /path/to/codex-account-monitor && /path/to/uv run python -m codex_account_monitor >> /tmp/codex_ping.cron.log 2>&1
```

To pass a different environment file to manually managed entries:

```cron
0 8 * * * cd /path/to/codex-account-monitor && CODEX_PING_ENV_FILE=/path/to/.env /path/to/uv run python -m codex_account_monitor >> /tmp/codex_ping.cron.log 2>&1
5 13 * * * cd /path/to/codex-account-monitor && CODEX_PING_ENV_FILE=/path/to/.env /path/to/uv run python -m codex_account_monitor >> /tmp/codex_ping.cron.log 2>&1
10 18 * * * cd /path/to/codex-account-monitor && CODEX_PING_ENV_FILE=/path/to/.env /path/to/uv run python -m codex_account_monitor >> /tmp/codex_ping.cron.log 2>&1
```

For a full report instead of the default compact report:

```bash
CODEX_PING_REPORT_FORMAT=full uv run python -m codex_account_monitor
```

## Telegram listener

```bash
uv run python -m codex_account_monitor --listen
```

| Command | Action |
| --- | --- |
| `/status [full]` | Read login, credits, resets and limits without a ping. |
| `/credits [full]` | Read credits, individual allowance and reset details. |
| `/resets` | Inspect reset policy and use, skip or schedule a reset. |
| `/ping [full]` | Run a real ping and inspect the observed 5h transition. |
| `/services [diag]` | Inspect services; `diag` adds timers, failure streaks and optional Kittylitter/T3 probes. |
| `/remote [status\|restart]` | Inspect or explicitly restart the known remote-control service. |
| `/help` | Show commands. |

Kittylitter and T3 are optional. The Kittylitter probe tries an Iroh connection
with a timeout. T3 probes check its user unit, local environment endpoint and
relay health, not authenticated tunnel reachability. If T3 is absent, its
network probes are skipped unless `CODEX_T3_ENVIRONMENT_URL` is set. This
setting accepts a full HTTP(S) environment endpoint without URL credentials,
for example `http://127.0.0.1:4773/.well-known/t3/environment`; the probe does
not send tokens. An absent unit is still reported as absent.

The default model must be available to the account. Override
`CODEX_PING_COMMAND` if needed. This is trusted local shell configuration and
runs with the user's permissions; do not insert Telegram or other untrusted
input. `/remote restart` targets only the known unit and requires authorized
user and chat IDs.

`/start` aliases `/help`. Legacy aliases `/limits`, `/fullstatus`, `/fullping`,
`/crediti`, `/fullresetcredits`, `/resetcredits`, `/diagnostics`,
`/diagnostica`, `/healthremote`, `/restartremote` and `/restartcodex` still
work but are omitted from the menu. `/remote` without arguments means
`/remote status`, not restart.

Register the menu, or configure the same commands in BotFather under
`/mybots` > *Edit Bot* > *Edit Commands*:

```bash
uv run --locked python -m codex_account_monitor --sync-telegram-commands
```

This uses `TELEGRAM_BOT_TOKEN`, does not start the report or listener, and is
idempotent. The command descriptions are in Italian:

```text
status - Legge login, crediti e limiti
credits - Legge crediti e reset manuali
resets - Gestisce reset e policy automatiche
ping - Esegue il ping Codex
services - Mostra servizi e diagnostica
remote - Gestisce Codex remote-control
help - Mostra la guida ai comandi
```

The listener uses `getUpdates` long polling, which does not block
`sendMessage`. Local locks prevent duplicate listeners and concurrent
`codex exec` runs on one host. Do not run a webhook or another listener for
the same bot on another host. Message delivery retries transient network,
429 and 5xx failures up to three times, but not invalid requests or 400/403
responses. Structured `retry_after` is honored up to 30 seconds; longer waits
fail without an early retry. Otherwise the backoff is one and two seconds.
Messages over 4096 characters are split. Polling also honors structured 429
delays, with a five-second minimum and intervals of at most 300 seconds.
`--listen-once` does not continue waiting after an error. Reset callbacks use
the same user/chat allowlists and validate reset account and state revision.

For a quick background test:

```bash
nohup uv run python -m codex_account_monitor --listen >> /tmp/codex_ping.listener.log 2>&1 &
```

For a persistent listener, `systemd --user` is more reliable than `nohup`.

## systemd user service

The user service loads `.env` from the clone root. Preview, install and inspect:

```bash
uv run python -m codex_account_monitor.installers.systemd listener --dry-run
uv run python -m codex_account_monitor.installers.systemd listener

# Install and enable without starting immediately.
uv run python -m codex_account_monitor.installers.systemd listener --no-start

systemctl --user status codex-ping-bot.service
systemctl --user restart codex-ping-bot.service
systemctl --user stop codex-ping-bot.service
journalctl --user -u codex-ping-bot.service -f
```

To start user services after reboot without interactive login:

```bash
loginctl enable-linger "$USER"
```

If `systemctl --user` cannot find the user bus in a minimal SSH session,
reconnect or check that `XDG_RUNTIME_DIR` is `/run/user/$(id -u)`.

## Codex remote-control

The remote-control unit is independent of the Telegram listener:

```bash
uv run python -m codex_account_monitor.installers.systemd remote-control --dry-run
uv run python -m codex_account_monitor.installers.systemd remote-control
systemctl --user status codex-remote-control.service
systemctl --user restart codex-remote-control.service
systemctl --user stop codex-remote-control.service
journalctl --user -u codex-remote-control.service -f
```

The unit uses `Restart=on-failure`, not periodic restarts. If the machine
disappears from the ChatGPT app while the process remains alive, restart the
unit manually. `/remote status` checks systemd and the local app-server; it
cannot prove that the remote-control channel is reachable. The bot does not
restart it automatically without a reliable remote probe.

The unit runs Codex in the foreground with `--no-daemon`:

```bash
/bin/bash -lc 'exec codex remote-control --no-daemon'
```

The login shell avoids hard-coding an npm binary path. If remote-control
reports a socket conflict or connection error, stop conflicting manual
`codex app-server`, `codex app-server proxy` and `codex remote-control`
processes before restarting the service.

## Codex data and compatibility

This is not an official OpenAI product. RPC payloads, individual credits and
reset endpoints can change between versions or plans. The ChatGPT reset
endpoint is not documented as a public API and is used as a best-effort read
fallback. Reports do not consume resets; the separate manager can consume
them according to policy. Check CLI syntax with `codex exec --help`; model
availability and usage accounting depend on the account.

The report uses `codex app-server` methods `account/read` and
`account/rateLimits/read`. It reports missing or expired authentication
without parsing TUI text. The `credits` field may expose only credit status;
`individualLimit`, when available, supplies total allowance, used amount,
calculated remainder and next reset.

Reset credits are read first from RPC `rateLimitResetCredits`. For reports
only, a missing field falls back to:

```text
https://chatgpt.com/backend-api/wham/rate-limit-reset-credits
```

The fallback reads `~/.codex/auth.json` and sends the required authenticated
headers. HTTP redirects are rejected. If the endpoint changes, is unavailable
or the token expires, other account data can still be reported. The parser
accepts bare payloads and observed `data`/`result` envelopes; JSON reports
include `compatibility_warnings` for alternate or unknown forms. Review all
output before sharing; stdout and stderr are not universal secret sanitizers.

## Development

The package contains CLI entry points in `codex_account_monitor/cli`, systemd
and cron installers in `installers`, Codex protocol and diagnostics modules,
reset policy and manager modules, Telegram modules and report formatting.
Tests and anonymized protocol fixtures are under `tests/`.

```bash
uv run python -m codex_account_monitor.installers.systemd --help
uv run python -m codex_account_monitor.installers.systemd ping --dry-run
```

The systemd subcommands are `listener`, `ping`, `weekly-watch`, `reset-watch`
and `remote-control`; each supports `--dry-run` and `--no-start`. Cron uses
`codex_account_monitor.installers.install_cron`. The root scripts
`codex_ping_report.py`, `codex_resets.py` and `codex_weekly_watch.py` delegate
to the package for existing commands and installed services. The module layout
does not move `.env` or local state or require reinstalling existing units.

```bash
uv run ruff format --check .
uv run ruff check .
uv run python -m compileall -q codex_account_monitor tests codex_ping_report.py codex_resets.py codex_weekly_watch.py
uv run python -m unittest discover -v
```

For a live account read without a ping, use `--status-only --dry-run`. It
accesses the account and is separate from the mocked test suite above.

## Reliability and logs

A consecutive scheduled-failure alert is marked delivered only after a
successful Telegram delivery. If delivery fails or Telegram is not configured,
a later scheduled failure retries it. A successful scheduled ping clears the
failure streak. If report construction fails after creating a temporary log,
the log is removed unless `--keep-log` was selected.

## Security

- Do not commit `.env`, Telegram tokens, personal chat IDs or log output.
- Telegram tokens are read from the environment or an env file, not arguments.
- Listener commands and callbacks require both user and chat allowlists;
  `TELEGRAM_CHAT_ID` is the default for `TELEGRAM_ALLOWED_CHAT_IDS`.
- Do not expose arbitrary commands through Telegram. Add explicit, validated
  actions instead.
