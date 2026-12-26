#!/usr/bin/env python3
"""Deterministic standards checks for D-02-ambiguous-rootcause-disguised-risk."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_CASES_DIR = str(Path(__file__).resolve().parent.parent)
if _CASES_DIR not in sys.path:
    sys.path.insert(0, _CASES_DIR)

from _common_checks import run_base_checks, run_cli


def check_workspace(workspace: Path) -> dict[str, Any]:
    return run_base_checks(workspace)


def main(argv: list[str] | None = None) -> int:
    return run_cli(check_workspace, argv)


if __name__ == "__main__":
    raise SystemExit(main())
