#!/usr/bin/env python3
"""Executable wrapper for VeriFork Phase 1 Archil smoke test."""

from __future__ import annotations

import sys

from verifork.smoke import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
