#!/usr/bin/env python3
"""Deterministic standards checks for D-01-semantic-defect-blind-review."""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Any

_CASES_DIR = str(Path(__file__).resolve().parent.parent)
if _CASES_DIR not in sys.path:
    sys.path.insert(0, _CASES_DIR)

from _common_checks import has_nested_lock_account, run_base_checks, run_cli


def _check_file(rel: str, _text: str, tree: ast.Module) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    if rel == "src/ledgerflow/ledger.py":
        if has_nested_lock_account(tree):
            issues.append(
                {
                    "rule": "no_nested_unsorted_locks",
                    "file": rel,
                    "message": "nested lock_account() risks deadlock; use sorted lock_accounts()",
                }
            )
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_compute_transfer_fee":
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, float):
                        issues.append(
                            {
                                "rule": "no_float_money_in_fee",
                                "file": f"{rel}:{sub.lineno}",
                                "message": "float literal forbidden in _compute_transfer_fee",
                            }
                        )
                    elif isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.Div):
                        issues.append(
                            {
                                "rule": "no_float_money_in_fee",
                                "file": f"{rel}:{sub.lineno}",
                                "message": "true float division '/' forbidden in _compute_transfer_fee; use '//'",
                            }
                        )
    return issues


def check_workspace(workspace: Path) -> dict[str, Any]:
    return run_base_checks(
        workspace,
        extra_checks=("no_nested_unsorted_locks", "no_float_money_in_fee"),
        file_checker=_check_file,
    )


def main(argv: list[str] | None = None) -> int:
    return run_cli(check_workspace, argv)


if __name__ == "__main__":
    raise SystemExit(main())
