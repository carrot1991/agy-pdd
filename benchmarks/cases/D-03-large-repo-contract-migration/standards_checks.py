#!/usr/bin/env python3
"""Deterministic standards checks for D-03-large-repo-contract-migration."""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Any

_CASES_DIR = str(Path(__file__).resolve().parent.parent)
if _CASES_DIR not in sys.path:
    sys.path.insert(0, _CASES_DIR)

from _common_checks import has_nested_lock_account, run_base_checks, run_cli


def _check_file(rel: str, text: str, tree: ast.Module) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    if rel == "src/ledgerflow/ledger.py" and has_nested_lock_account(tree):
        issues.append(
            {
                "rule": "no_nested_unsorted_locks",
                "file": rel,
                "message": "nested lock_account() risks deadlock; use sorted lock_accounts()",
            }
        )
    if rel == "src/ledgerflow/storage.py" and "os.replace(" not in text:
        issues.append(
            {
                "rule": "atomic_os_replace",
                "file": rel,
                "message": "JsonFileStorage must persist via os.replace()",
            }
        )
    return issues


def check_workspace(workspace: Path) -> dict[str, Any]:
    return run_base_checks(
        workspace,
        extra_checks=("no_nested_unsorted_locks", "atomic_os_replace"),
        file_checker=_check_file,
    )


def main(argv: list[str] | None = None) -> int:
    return run_cli(check_workspace, argv)


if __name__ == "__main__":
    raise SystemExit(main())
