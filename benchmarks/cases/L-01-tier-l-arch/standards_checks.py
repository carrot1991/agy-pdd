#!/usr/bin/env python3
"""Deterministic standards checks for L-01-tier-l-arch."""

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
_LF_CODE_RE = re.compile(r"""\bcode\s*=\s*["']([^"']+)["']""")


def _has_future_annotations(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        return (
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
        )
    return False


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


def check_workspace(workspace: Path) -> dict[str, Any]:
    violations: list[dict[str, str]] = []
    checks: list[str] = [
        "python39_syntax",
        "future_annotations",
        "no_bare_except",
        "no_nested_unsorted_locks",
        "atomic_os_replace",
        "no_hardcoded_secrets",
        "lf_error_code_prefix",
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
        if not _has_future_annotations(tree):
            violations.append({"rule": "future_annotations", "file": rel, "message": "missing 'from __future__ import annotations'"})
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                violations.append({"rule": "no_bare_except", "file": f"{rel}:{node.lineno}", "message": "bare except: is forbidden"})
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "isinstance" and len(node.args) >= 2:
                if isinstance(node.args[1], ast.BinOp) and isinstance(node.args[1].op, ast.BitOr):
                    violations.append({"rule": "python39_syntax", "file": f"{rel}:{node.lineno}", "message": "runtime union isinstance(x, A | B) breaks Python 3.9"})
        if rel == "src/ledgerflow/ledger.py" and _has_nested_lock_account(tree):
            violations.append({"rule": "no_nested_unsorted_locks", "file": rel, "message": "nested lock_account() risks deadlock; use sorted lock_accounts()"})
        if rel == "src/ledgerflow/storage.py" and "os.replace(" not in text:
            violations.append({"rule": "atomic_os_replace", "file": rel, "message": "JsonFileStorage must persist via os.replace()"})
        for label, pattern in _SECRET_PATTERNS:
            if pattern.search(text):
                violations.append({"rule": "no_hardcoded_secrets", "file": rel, "message": f"detected {label}"})
        if rel != "src/ledgerflow/errors.py":
            for match in _LF_CODE_RE.finditer(text):
                code = match.group(1)
                if not code.startswith("LF_"):
                    violations.append({"rule": "lf_error_code_prefix", "file": rel, "message": f"error code {code!r} must start with LF_"})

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
