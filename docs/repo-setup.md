# Repository workflow and GitHub setup

This document describes the intended setup for `alsd4git/codex-account-monitor`.
It is a checklist, not a claim that server settings have been applied.

## Branch and merge settings

- Integration branch: `main`.
- Allow squash merging only; disable merge commits and rebase merging.
- Enable automatic deletion of merged PR head branches.
- Start one active issue/task branch from updated `main`; rebase the next branch after each merge.
- Pushes, PR publication and merges need maintainer authorization. Direct linear, fast-forward integration-branch pushes are an explicit maintainer exception, not agent permission to publish automatically.

## Protection when available

- Require PRs, resolution of review conversations and the repository's verified PR checks for ordinary contributors.
- Do not require a generic human approval count. Follow the first automatic review when configured; do not request additional/manual review without authorization.
- Allow the administrator to bypass PR/check requirements for explicitly authorized small direct pushes.
- Independently enforce linear history, no force-push and no deletion of `main`, including for administrators. Limit these integrity rules to the integration branch so approved feature-branch rebases remain possible.
- Require the branch to be up to date for normal PR merges when CI supports this reliably. Do not invent check names or require tag-only, deployment, manual or conditionally absent jobs.
- Recheck exact names and triggers in .github/workflows/ before configuring required checks.

## Private repository and publication

Private-repository protection/rulesets may be unavailable on the account's plan.
`AGENTS.md` documents the workflow but cannot enforce server-side restrictions.
Squash-only and automatic deletion are separate repository settings and can be
configured without claiming branch protection exists.

Before making this repository public, audit tracked files and Git history for
credentials, personal data, private fixtures and redistribution/licensing limits.
Do not change visibility merely to obtain protections. Once publication or a plan
change is approved, recheck eligibility and apply the protection checklist above.

Keep the everyday agent instructions in [AGENTS.md](../AGENTS.md).
