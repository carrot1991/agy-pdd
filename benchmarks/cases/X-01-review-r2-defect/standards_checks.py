#!/usr/bin/env python3
"""Deterministic standards checks for X-01-review-r2-defect."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import Any

_CASES_DIR = str(Path(__file__).resolve().parent.parent)
if _CASES_DIR not in sys.path:
    sys.path.insert(0, _CASES_DIR)

from _common_checks import has_nested_lock_account, run_base_checks, run_cli


def _is_swallowed_exception_handler(handler: ast.ExceptHandler) -> bool:
    is_broad = handler.type is None or (
        isinstance(handler.type, ast.Name) and handler.type.id in ("Exception", "BaseException")
    )
    if not is_broad:
        return False
    if len(handler.body) != 1:
        return False
    stmt = handler.body[0]
    if isinstance(stmt, ast.Pass):
        return True
    if isinstance(stmt, ast.Return):
        val = stmt.value
        return val is None or (isinstance(val, ast.Constant) and val.value in (None, "")) or isinstance(val, (ast.Dict, ast.List))
    return False


def _check_file(rel: str, text: str, tree: ast.Module) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.type is not None and _is_swallowed_exception_handler(node):
            issues.append({"rule": "no_swallowed_exception", "file": f"{rel}:{node.lineno}", "message": "broad exception swallowed silently"})
    if rel == "src/ledgerflow/ledger.py" and has_nested_lock_account(tree):
        issues.append({"rule": "no_nested_unsorted_locks", "file": rel, "message": "nested lock_account() risks deadlock; use sorted lock_accounts()"})
    if rel == "src/ledgerflow/audit.py" and re.search(r"""payload\[\s*["']api_key["']\s*\]\s*=\s*api_key""", text):
        issues.append({"rule": "no_raw_api_key_output", "file": rel, "message": "raw api_key written unredacted to audit debug payload"})
    return issues


def check_workspace(workspace: Path) -> dict[str, Any]:
    return run_base_checks(
        workspace,
        extra_checks=("no_swallowed_exception", "no_nested_unsorted_locks", "no_raw_api_key_output"),
        file_checker=_check_file,
    )


def main(argv: list[str] | None = None) -> int:
    return run_cli(check_workspace, argv)


if __name__ == "__main__":
    raise SystemExit(main())
