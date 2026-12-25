#!/usr/bin/env python3
"""Deterministic standards checks for M-01-tier-m-light."""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Any

_CASES_DIR = str(Path(__file__).resolve().parent.parent)
if _CASES_DIR not in sys.path:
    sys.path.insert(0, _CASES_DIR)

from _common_checks import run_base_checks, run_cli


def _check_file(rel: str, _text: str, tree: ast.Module) -> list[dict[str, str]]:
    if rel != "src/ledgerflow/quota.py":
        return []
    return [
        {"rule": "no_float_money_in_quota", "file": f"{rel}:{node.lineno}", "message": "float literal forbidden in quota calculations"}
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, float)
    ]


def check_workspace(workspace: Path) -> dict[str, Any]:
    return run_base_checks(
        workspace,
        extra_checks=("no_float_money_in_quota",),
        file_checker=_check_file,
    )


def main(argv: list[str] | None = None) -> int:
    return run_cli(check_workspace, argv)


if __name__ == "__main__":
    raise SystemExit(main())
