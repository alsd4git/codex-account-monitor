# Third-party software

Codex Account Monitor is MIT-licensed; see [LICENSE](LICENSE).

The runtime dependency [telegram-bot-core](https://github.com/alsd4git/telegram-bot-core)
is independently MIT-licensed. The project selects tag `v0.2.0`; `uv.lock` pins
commit `7a5278528ed637d75cdcc5a8984ac5f1b730f6e7`. Its license remains in the
installed dependency. No dependency source or binary is vendored here.

Python, uv, Codex CLI, systemd, cron, Kittylitter and T3 are separately installed
tools with their own terms. Ruff is a development dependency, not a runtime
requirement. This repository does not distribute these tools or grant access
to an OpenAI account, model or paid plan.
