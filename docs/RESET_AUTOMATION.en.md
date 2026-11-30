# Expiring resets

English | [Italiano](RESET_AUTOMATION.md)

The manager uses Codex earned resets. It does not purchase credits or modify
the user's or workspace's monetary allowance. The CLI, bot and worker share
policy, state, account checks and redemption logic. Refill is not required and
its code is not included. The protocol and outcomes are documented by
[OpenAI](https://learn.chatgpt.com/docs/app-server#auth-endpoints).

## Defaults and precedence

The default mode is **auto**: a notice is sent approximately 30 minutes before
expiry and redemption is attempted approximately 5 minutes before expiry.
The notice does not require a response to authorize the automatic attempt.

Precedence is: individual reset override, currently authenticated account
policy, saved global policy, then environment default. An explicitly scheduled
reset keeps its time when account mode changes. `skip` disables that reset;
`mode TOKEN inherit` removes its override and schedule. Account policies are
remembered across login or workspace changes, but the worker acts only on the
account authenticated in the CLI. A new account inherits the global default,
normally `auto`.

Use only one automatic redemption system per account. The lock coordinates
this bot, CLI and worker, but not Refill or other programs with their own state.

```dotenv
CODEX_RESET_MODE=auto
CODEX_RESET_NOTICE_MINUTES=30
CODEX_RESET_MARGIN_MINUTES=5
```

Modes are `auto`, `confirm` and `off`. In `confirm`, the notice requires you
to use or schedule the reset. In `off`, there is no automatic redemption or
advance notice for that reset, but explicit manual `use` remains available.
Minute values are integers: `0 < margin < notice <= 10080`. A persisted
override takes precedence over the environment; `inherit` removes it. Resets
without an expiry are visible and can be used manually, but are not redeemed
by the automatic expiry worker.

Global configuration can be changed without login or RPC availability.
Account and reset configuration require a fresh read to identify the target.
Turning off the global default does not remove existing explicit overrides or
cancel an already authorized attempt with an uncertain outcome.

## CLI and Telegram

Run `uv run python -m codex_account_monitor.cli.resets list` or `/resets` to
obtain short, stable reset references for the current login. These references
are local to the manager; they are not credentials or IDs to invent manually.

| Arguments after `uv run python -m codex_account_monitor.cli.resets` | Telegram message | Effect |
| --- | --- | --- |
| `list` | `/resets` or `/resets list` | List quota, expiries and effective policies |
| `use TOKEN` | `/resets use TOKEN` | Redeem that reset now |
| `skip TOKEN` | `/resets skip TOKEN` | Exclude the reset from automation |
| `auto TOKEN` | `/resets auto TOKEN` | Restore automatic redemption near expiry |
| `at TOKEN HH:MM` | `/resets at TOKEN HH:MM` | Schedule today at a local time |
| `at TOKEN ISO_DATE` | `/resets at TOKEN ISO_DATE` | Schedule with an explicit date and offset |
| `in TOKEN MINUTES` | `/resets in TOKEN MINUTES` | Schedule in N minutes |
| `mode account off` | `/resets mode account off` | Override the current account |
| `mode global confirm` | `/resets mode global confirm` | Set the global default to confirmation |
| `mode TOKEN confirm` | `/resets mode TOKEN confirm` | Require confirmation for one reset |
| `mode account inherit` | `/resets mode account inherit` | Restore the global default |
| `config account margin 3` | `/resets config account margin 3` | Set a 3-minute account margin |
| `config global notice 45` | `/resets config global notice 45` | Set a 45-minute global notice |
| `config account notice inherit` | `/resets config account notice inherit` | Remove the account notice override |
| `simulate` | `/resets simulate` | Simulate the cycle without actions, state changes or notifications |
| `tick` | `/resets tick` | Run a real cycle; it can redeem resets |
| `reconcile` | `/resets reconcile` | Reconcile an uncertain attempt using the same key |
| `resume` | `/resets resume` | Re-enable a suspended account after checking access |

The `global`, `account` and `TOKEN` targets accept
`mode auto|confirm|off|inherit`. `config global|account notice|margin VALUE`
accepts a number or `inherit`. Scheduled times must be in the future and before
expiry. A full date requires an offset, for example
`2026-12-01T09:00:00+01:00`. `HH:MM` means today; a past time is not silently
moved to tomorrow. Near a DST change, prefer an ISO date with an explicit offset.

`list` stores only local references and state; it does not redeem resets or
send notifications. `use` and `reconcile` print the outcome and send a Telegram
notification when configured. `tick` runs the full operational cycle. CLI
output supports `--json`; `--state-file` selects another state file.
`--dry-run` also simulates mutating actions without redeeming, sending Telegram
or writing state. Do not reuse references created only in a simulation. The
ping report's separate `--dry-run` only disables Telegram delivery.

## Buttons

Notices and `/resets` show `Usa ora`, `Non usare`, `Usa a scadenza (auto)` and
`Programma`. The last button offers one or five minutes, or a time entered
with `/resets at ...`. Bot messages and button labels remain in Italian. No
Mini App or public HTTP port is required.

Callbacks require both user and chat allowlists and are bound to the reset,
current account and state revision. Old, duplicate or unauthorized clicks,
and clicks on unavailable resets, do not trigger redemption. On restart the
listener handles pending callbacks even when it discards old text commands.
A cancellation takes effect when the bot confirms it was saved. A click made
while the listener is offline could arrive after the worker has executed a
due action.

Update the command menu with:

```sh
uv run python -m codex_account_monitor --sync-telegram-commands
```

Restart the listener to load newly added callback support.

## Optional systemd worker

The worker is separate from the listener, daily pings and weekly watcher.
Installing and enabling it starts the automatic policy and can redeem a reset
already close to expiry. Copying code or setting environment values alone does
not start it.

Preview:

```sh
uv run python -m codex_account_monitor.installers.systemd reset-watch --dry-run
```

To disable automation for the current account first:

```sh
uv run python -m codex_account_monitor.cli.resets mode account off
```

Install and inspect on Linux with a systemd user manager:

```sh
uv run python -m codex_account_monitor.installers.systemd reset-watch
systemctl --user list-timers codex-reset-watch.timer
journalctl --user -u codex-reset-watch.service -f
```

`--env-file /path/to/.env` keeps configuration outside the clone; otherwise the
env file next to the Python entrypoint is read. `--no-start` installs and
enables the timer without starting it now; it may start at the next boot.

The timer checks every 30 seconds with `AccuracySec=1s`. The worker uses its
cache when no deadlines are near and refreshes discovery RPC at least every
five minutes. Due events trigger a fresh read. These checks do not consume
inference usage. Notices are approximate because of discovery, network and host
availability. A five-minute margin does not guarantee redemption if the host
or network is unavailable until expiry.

To stop only this automation:

```sh
systemctl --user disable --now codex-reset-watch.timer
```

A oneshot already started may still be running; stopping the timer does not
cancel redemption already accepted by the backend. The existing weekly watcher
continues to detect resets and may send a ping on its next check.

## Persistence and failures

Private state is stored in `~/.local/state/codex_ping_report/resets.json` with
file mode `0600`, newly created directories at `0700`, and a lock shared by the
CLI, bot and worker. `CODEX_RESET_STATE_FILE` changes the path. Do not share
this file: it contains account references, credits and idempotency keys. It
does not contain OAuth or Telegram tokens.

Before redemption, the manager rechecks the account, credit and workspace or
spending restrictions. The RPC transport checks login and account again before
sending the request. Automatic redemption never uses the legacy HTTP endpoint:
the manager stops if account or RPC details are unavailable. Normal reports
retain the read-only HTTP fallback for older CLIs.

The idempotency key is saved and synchronized to disk before the request. A
timeout or unknown outcome leaves the attempt pending; `reconcile` and later
cycles reuse that key without selecting a second credit. Policy changes for an
account with a pending attempt are rejected until reconciliation. Do not delete
state to resolve a timeout.

`reset` and `alreadyRedeemed` indicate redemption or confirmation of the same
attempt. `nothingToReset` and `noCredit` are not shown as successful redemptions.
If the credit remains available, the worker retries after at least one minute,
until expiry. If redemption is confirmed but ordinary access is not restored,
other redemptions are suspended. `resume` requires a fresh read confirming
that ordinary access is allowed.

Notifications and outcomes use a persistent queue. A Telegram error does not
retry redemption: the message is retained for later delivery. An uncertain
network result may produce a duplicate notification. Telegram unavailability
does not disable an existing automatic policy; `confirm` mode still requires
the requested confirmation.

## Verification

Reset tests mock the backend and Telegram, including redemption, account
changes, timeouts and reconciliation, duplicate or unauthorized clicks,
persistent overrides, schedules and failed notification delivery.

```sh
uv sync --locked --dev
uv run ruff format --check .
uv run ruff check .
uv run python -m unittest discover -v
```

To check the local CLI's read contract without writing state or redeeming:

```sh
uv run python -m codex_account_monitor.cli.resets --dry-run --json list
```
