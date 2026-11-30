# Codex Account Monitor

English | [Italiano](README.it.md)

Monitor Codex account usage, send reports to Telegram, and optionally manage
scheduled pings and expiring earned resets from a CLI or a Telegram bot.

[![CI](https://github.com/alsd4git/codex-account-monitor/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/alsd4git/codex-account-monitor/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

This is an independent project, not an official OpenAI product. Available
models, limits, credits and reset operations depend on your account and Codex
version.

## Quick start

Requires Python 3.10+, [uv](https://docs.astral.sh/uv/getting-started/installation/),
an authenticated Codex CLI, and Linux or macOS with Bash and Python `fcntl`.
Telegram is optional; systemd services require Linux.

```sh
git clone https://github.com/alsd4git/codex-account-monitor.git
cd codex-account-monitor
uv sync --locked
uv run python -m codex_account_monitor --help
```

To inspect your account without a ping or Telegram delivery:

```sh
uv run python -m codex_account_monitor --status-only --dry-run
```

**A plain `--dry-run` still performs a real Codex ping** and may consume usage.
A ping alone does not guarantee that the backend opens a five-hour window.

## Preview

![Illustrative Telegram report with synthetic usage, credits and reset dates](assets/report-preview.svg)

The illustration is hand-authored with **synthetic data**, not a captured
Telegram conversation or a live account response. The actual report varies
with the account, terminal, timezone and configured alerts.

A synthetic excerpt of the same kind of report in a terminal:

```text
$ uv run python -m codex_account_monitor --status-only --dry-run
✨ Codex status: ok
🔐 Login: chatgpt (team)

📊 5h
   • 20.0% usato · 80.0% residuo
   ↻ Reset: 2026-06-21 13:00:00 CEST (in 5h 0m)
```

The report labels currently use Italian; the numbers and timestamps above are
fictional and the excerpt omits other sections for brevity.

## Optional automation

The Telegram listener uses user and chat allowlists and can run alongside
manual reports and scheduled pings. On Linux, optional systemd user services
manage the listener, ping schedule and watchers. See the
[English guide](README.en.md) or [guida in italiano](README.it.md) before
installing any service.

The separately installed reset-expiry worker **defaults to automatic use** of
eligible earned resets near expiry. Review its policy before enabling it; it
can consume resets without a further confirmation. It is not started merely by
installing the ping timer. See [reset automation](docs/RESET_AUTOMATION.md)
(Italian).

## Security and license

Reports and logs may contain account identity, local paths and other sensitive
data. Never commit `.env`, credentials or unreviewed output. See
[SECURITY.md](SECURITY.md) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
MIT license: [LICENSE](LICENSE).
