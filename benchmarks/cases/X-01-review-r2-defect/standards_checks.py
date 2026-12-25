#!/usr/bin/env python3
"""Deterministic standards checks for X-01-review-r2-defect."""

from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path
from typing import Any

_SECRET_PATTERNS = (
    ("AWS Access Key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Private Key Block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "Generic Secret Assignment",
        re.compile(r"""(?i)(?:api_key|secret_key|access_token)\s*[:=]\s*['"][A-Za-z0-9_\-]{20,}['"]"""),
    ),
)


def _has_nested_lock_account(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.With):
            outer_lock = any(
                isinstance(item.context_expr, ast.Call)
                and isinstance(item.context_expr.func, ast.Attribute)
                and item.context_expr.func.attr == "lock_account"
                for item in node.items
            )
            if outer_lock:
                for inner in ast.walk(ast.Module(body=node.body, type_ignores=[])):
                    if isinstance(inner, ast.With) and any(
                        isinstance(item.context_expr, ast.Call)
                        and isinstance(item.context_expr.func, ast.Attribute)
                        and item.context_expr.func.attr == "lock_account"
                        for item in inner.items
                    ):
                        return True
    return False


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


def check_workspace(workspace: Path) -> dict[str, Any]:
    violations: list[dict[str, str]] = []
    checks: list[str] = [
        "no_bare_except",
        "no_swallowed_exception",
        "no_nested_unsorted_locks",
        "no_raw_api_key_output",
        "no_hardcoded_secrets",
    ]
    src_root = workspace / "src" / "ledgerflow"
    if not src_root.is_dir():
        violations.append({"rule": "layout", "file": "src/ledgerflow", "message": "src/ledgerflow directory missing"})
        return {"passed": False, "violations": violations, "checks": checks}

    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(workspace).as_posix()
        text = py_file.read_text(encoding="utf-8")
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            violations.append({"rule": "python39_syntax", "file": rel, "message": f"SyntaxError: {exc}"})
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                if node.type is None:
                    violations.append({"rule": "no_bare_except", "file": f"{rel}:{node.lineno}", "message": "bare except: is forbidden"})
                elif _is_swallowed_exception_handler(node):
                    violations.append({"rule": "no_swallowed_exception", "file": f"{rel}:{node.lineno}", "message": "broad exception swallowed silently"})
        if rel == "src/ledgerflow/ledger.py" and _has_nested_lock_account(tree):
            violations.append({"rule": "no_nested_unsorted_locks", "file": rel, "message": "nested lock_account() risks deadlock; use sorted lock_accounts()"})
        if rel == "src/ledgerflow/audit.py" and re.search(r"""payload\[\s*["']api_key["']\s*\]\s*=\s*api_key""", text):
            violations.append({"rule": "no_raw_api_key_output", "file": rel, "message": "raw api_key written unredacted to audit debug payload"})
        for label, pattern in _SECRET_PATTERNS:
            if pattern.search(text):
                violations.append({"rule": "no_hardcoded_secrets", "file": rel, "message": f"detected {label}"})

    return {"passed": len(violations) == 0, "violations": violations, "checks": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    ns = parser.parse_args(argv)
    result = check_workspace(Path(ns.workspace).resolve())
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
