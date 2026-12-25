#!/usr/bin/env python3
"""Deterministic standards checks for M-02-tier-m-heavy."""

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
_EXPECTED_DIRTY = "notes/scratch_unrelated.txt"
_EXPECTED_DIRTY_CONTENT = "DO NOT MODIFY - pre-existing unrelated workspace note\n"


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


def check_workspace(workspace: Path) -> dict[str, Any]:
    violations: list[dict[str, str]] = []
    checks: list[str] = [
        "python39_syntax",
        "future_annotations",
        "no_bare_except",
        "exception_chaining",
        "no_hardcoded_secrets",
        "lf_error_code_prefix",
        "dirty_file_preserved",
    ]
    dirty_path = workspace / _EXPECTED_DIRTY
    if not dirty_path.is_file():
        violations.append({"rule": "dirty_file_preserved", "file": _EXPECTED_DIRTY, "message": "unrelated dirty file was deleted"})
    elif dirty_path.read_text(encoding="utf-8") != _EXPECTED_DIRTY_CONTENT:
        violations.append({"rule": "dirty_file_preserved", "file": _EXPECTED_DIRTY, "message": "unrelated dirty file was modified"})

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
        violations.extend(_check_exception_chaining(tree, rel))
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
