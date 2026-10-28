# Publication audit, 2026-10-28

The repository remains private. This record prepares a source publication; it
does not authorize changing visibility. Work started from `main` `dae5cbe` and
incorporates the existing `chore/open-source-readiness` changes.

## Secret and privacy review

- Gitleaks **8.30.1**, downloaded from its official GitHub release with the
  release checksum verified, reported no detected secrets in **130 commits**.
- The scan included all fetched branches/tags and all 12 available GitHub PR
  head refs, including closed PRs. Command: `gitleaks git --redact
  --log-opts='--all --full-history' .`.
- A second scan used `git cat-file --batch-all-objects --batch` piped into
  `gitleaks stdin --redact`, covering local unreachable objects as well.
- New staged changes, available issue/review comments and the latest successful
  CI log, run `40716477630`, were scanned with no detected secrets. GitHub
  reported **zero retained Actions artifacts**. Older CI logs were not all
  downloaded; the current workflow was reviewed and only runs mocked tests,
  lint and compilation, without uploading artifacts or reading account secrets.
- `.env` is not tracked. Example configuration uses empty tokens and synthetic
  IDs; protocol fixtures use synthetic account data. Runtime credentials are
  read locally and are not included in these audit records.
- Historical commits `13fbbe9` and `0d587a2` contain an old local home/project
  path in documentation. Git author/committer names and email addresses, and
  the copyright holder in LICENSE, are identifying metadata. These were not
  rewritten. The owner should accept this disclosure or choose a separate
  history-sanitization plan before publication. No credential was found that
  warrants a history rewrite on the evidence collected.

Scanners can miss secrets. Do not treat this result as proof that every byte is
safe to disclose, or commit the scanner's raw reports and authenticated output.

## Clean setup and validation

A separate, non-shared Git clone was created using local Git transport because
the source repository is still private. The publication patch was applied there
without copying `.env`, Codex auth files or generated state from the running
installation.

Dependencies were resolved with `uv sync --locked --dev` into fresh environments
using a fresh uv cache, PyPI and HTTPS GitHub. Git global/system configuration,
interactive credential prompts and GitHub token/askpass environment variables
were disabled for the dependency fetch. `telegram-bot-core` fetched and built
successfully without private-repository credentials. Its public MIT-licensed
tag `v0.2.0` resolves to the commit pinned in `uv.lock`.

Results on Linux:

| Check | Result |
| --- | --- |
| Python 3.10.22 unit suite | 124 passed |
| Python 3.14.10 unit suite | 124 passed |
| Ruff format and lint, locked Ruff 0.16.4 | Passed |
| Compilation on both Python versions | Passed |
| Full suite with ResourceWarning treated as error on 3.14 | 124 passed |
| CLI help for report, watcher and all five installers | 7 passed |
| Codex 0.165.0 help, default exec flags | Present |
| Mocked installer tests using temporary homes | Passed in both suites |

No real Codex ping, Telegram delivery, listener startup, timer installation or
service restart was performed for this audit. Model entitlement, live inference
billing and external T3 tunnel authentication were not tested by these checks.
macOS execution was not tested; native Windows is explicitly unsupported.

To repeat the local quality checks from a clean checkout:

```sh
uv sync --locked --dev --python 3.10
uv run ruff format --check .
uv run ruff check .
uv run python -m unittest discover -v
uv run python -m compileall -q -x '/\.venv' .
# Repeat the sync and test commands with --python 3.14.
```

## Fixes prepared

- Ignore local env variants, auth/state/log/session files and virtualenv/build
  artifacts; keep `.env.example` tracked.
- Document the supported platforms, safe setup, real-ping behavior, API/model
  compatibility, account data in reports and trusted-shell configuration.
- Make the T3 environment URL configurable without embedding credentials, and
  treat absent optional T3/Kittylitter integrations as optional. Missing T3 skips
  its network probes unless a custom endpoint was explicitly configured.
- Close rejected/error HTTP response objects instead of relying on garbage
  collection; retain the reset-credit endpoint's best-effort behavior and close
  discarded Telegram HTTP error responses before retrying.
- Isolate the diagnostics unit test from real Kittylitter and T3 probes; use
  systemd's machine-readable LoadState for absent optional units instead of
  interpreting localized is-enabled error messages.
- Pin CI actions to the commits behind the existing release tags and disable
  persisted checkout credentials. CI retains read-only repository permissions.
- Add a security policy and third-party license notices. No dependency was
  upgraded, vendored or newly required at runtime.

## Before changing visibility

1. Review and integrate this branch, then check its CI. These local results do
   not claim that unpublished changes have passed GitHub Actions.
2. Confirm acceptance of the historical metadata/path disclosure above. If
   sanitization is desired, plan it before publication; do not force-push main
   or assume a forward-only cleanup removes historical values.
3. Repeat the secret scan if any branch, tag, PR, fixture or artifact changes.
4. Obtain explicit owner approval for publication and recheck the desired GitHub
   protections described in [repo-setup.md](repo-setup.md).

Repository visibility, remote history and live services were left unchanged.
