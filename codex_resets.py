#!/usr/bin/env python3
"""Compatibility entry point for existing commands and installed services."""

from codex_account_monitor.cli.resets import main

if __name__ == "__main__":
    raise SystemExit(main())
