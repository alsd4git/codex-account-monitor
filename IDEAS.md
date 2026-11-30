# Future ideas

## Telegram

- Extend inline buttons to other reports where they simplify an action.
- Consider explicit confirmation for remote-control restarts.
- Consider a cooldown for costly commands if the bot gains more users.

`telegram-bot-core` already supports inline keyboards and callbacks. The reset
manager uses them; extending buttons to other commands is a UX choice.

## Packaging

The project runs from a clone with `[tool.uv] package = false`. If entrypoints
grow, consider a packaged `src/codex_account_monitor/` layout and console scripts.

## Historical ping measurements

A manual `codex exec --json` comparison on 2026-05-28 measured 10,816 input,
49 output and 42 reasoning output tokens for the historical command; a minimal
command measured 5,304 input, 5 output and 0 reasoning output tokens. These
figures are not representative of current models or backend behavior. The old
textual `tokens used` output is not directly comparable to the JSON breakdown.
