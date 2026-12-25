#!/usr/bin/env python3
"""Deterministic standards checks for M-02-tier-m-heavy."""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Any

_CASES_DIR = str(Path(__file__).resolve().parent.parent)
if _CASES_DIR not in sys.path:
    sys.path.insert(0, _CASES_DIR)

from _common_checks import check_dirty_file, run_base_checks, run_cli

_EXPECTED_DIRTY = "notes/scratch_unrelated.txt"
_EXPECTED_DIRTY_BYTES = b"DO NOT MODIFY - pre-existing unrelated workspace note\n"


def _check_exception_chaining(tree: ast.Module, rel: str) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            for inner in ast.walk(node):
                if isinstance(inner, ast.Raise) and inner.exc is not None and inner.cause is None:
                    if isinstance(inner.exc, ast.Call) and isinstance(inner.exc.func, ast.Name):
                        name = inner.exc.func.id
                        if name.endswith("Error") and name != "ValueError":
                            issues.append(
                                {
                                    "rule": "exception_chaining",
                                    "file": f"{rel}:{inner.lineno}",
                                    "message": f"raise {name}(...) inside except must use 'from exc'",
                                }
                            )
    return issues


def _check_file(rel: str, _text: str, tree: ast.Module) -> list[dict[str, str]]:
    return _check_exception_chaining(tree, rel)


def check_workspace(workspace: Path) -> dict[str, Any]:
    pre_violations = check_dirty_file(workspace, _EXPECTED_DIRTY, _EXPECTED_DIRTY_BYTES)
    return run_base_checks(
        workspace,
        extra_checks=("exception_chaining", "dirty_file_preserved"),
        file_checker=_check_file,
        pre_violations=pre_violations,
    )


def main(argv: list[str] | None = None) -> int:
    return run_cli(check_workspace, argv)


if __name__ == "__main__":
    raise SystemExit(main())
