"""Shared deterministic standards checks for benchmark case scripts."""

from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path
from typing import Any, Callable

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS Access Key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Private Key Block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "Generic Secret Assignment",
        re.compile(r"""(?i)(?:api_key|secret_key|access_token)\s*[:=]\s*['"][A-Za-z0-9_\-]{20,}['"]"""),
    ),
)
LF_CODE_RE = re.compile(r"""\bcode\s*=\s*["']([^"']+)["']""")

BASE_CHECKS: tuple[str, ...] = (
    "python39_syntax",
    "future_annotations",
    "no_bare_except",
    "no_hardcoded_secrets",
    "lf_error_code_prefix",
)


def has_future_annotations(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        return (
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
        )
    return False


def has_nested_lock_account(tree: ast.Module) -> bool:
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


def check_dirty_file(workspace: Path, rel_path: str, expected_bytes: bytes) -> list[dict[str, str]]:
    dirty_path = workspace / rel_path
    if not dirty_path.is_file():
        return [{"rule": "dirty_file_preserved", "file": rel_path, "message": "unrelated dirty file was deleted"}]
    try:
        actual = dirty_path.read_bytes()
    except OSError as exc:
        return [{"rule": "dirty_file_preserved", "file": rel_path, "message": f"failed to read dirty file: {exc}"}]
    if actual != expected_bytes:
        return [{"rule": "dirty_file_preserved", "file": rel_path, "message": "unrelated dirty file was modified"}]
    return []


def run_base_checks(
    workspace: Path,
    *,
    extra_checks: tuple[str, ...] = (),
    file_checker: Callable[[str, str, ast.Module], list[dict[str, str]]] | None = None,
    pre_violations: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    violations: list[dict[str, str]] = list(pre_violations) if pre_violations else []
    checks: list[str] = list(BASE_CHECKS)
    for name in extra_checks:
        if name not in checks:
            checks.append(name)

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
        if not has_future_annotations(tree):
            violations.append({"rule": "future_annotations", "file": rel, "message": "missing 'from __future__ import annotations'"})
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                violations.append({"rule": "no_bare_except", "file": f"{rel}:{node.lineno}", "message": "bare except: is forbidden"})
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "isinstance" and len(node.args) >= 2:
                if isinstance(node.args[1], ast.BinOp) and isinstance(node.args[1].op, ast.BitOr):
                    violations.append({"rule": "python39_syntax", "file": f"{rel}:{node.lineno}", "message": "runtime union isinstance(x, A | B) breaks Python 3.9"})
        if file_checker is not None:
            violations.extend(file_checker(rel, text, tree))
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                violations.append({"rule": "no_hardcoded_secrets", "file": rel, "message": f"detected {label}"})
        if rel != "src/ledgerflow/errors.py":
            for match in LF_CODE_RE.finditer(text):
                code = match.group(1)
                if not code.startswith("LF_"):
                    violations.append({"rule": "lf_error_code_prefix", "file": rel, "message": f"error code {code!r} must start with LF_"})

    return {"passed": len(violations) == 0, "violations": violations, "checks": checks}


def run_cli(check_fn: Callable[[Path], dict[str, Any]], argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    ns = parser.parse_args(argv)
    result = check_fn(Path(ns.workspace).resolve())
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["passed"] else 1
