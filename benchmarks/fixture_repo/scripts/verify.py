#!/usr/bin/env python3
"""Dual-mode verification runner for ledgerflow fixture repository."""

from __future__ import annotations

import argparse
import os
import py_compile
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_py_compile() -> int:
    targets: list[Path] = []
    for subdir in ("src", "tests", "scripts"):
        root = REPO_ROOT / subdir
        if root.is_dir():
            targets.extend(sorted(root.rglob("*.py")))
    for path in targets:
        try:
            py_compile.compile(str(path), doraise=True)
        except py_compile.PyCompileError as exc:
            print(f"[verify] py_compile failed for {path}: {exc}", file=sys.stderr)
            return 1
    print(f"[verify] py_compile ok ({len(targets)} files)")
    return 0


def _run_unittest(args: list[str]) -> int:
    env = dict(os.environ)
    src_str = str(REPO_ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_str}{os.pathsep}{existing}" if existing else src_str
    cmd = [sys.executable, "-m", "unittest", *args]
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env)
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify ledgerflow fixture repo")
    parser.add_argument(
        "--mode",
        choices=("fast", "full"),
        default="fast",
        help="Verification mode: fast unit tests or full compile + all tests",
    )
    ns = parser.parse_args(argv)
    start = time.monotonic()

    if ns.mode == "fast":
        rc = _run_unittest(["tests.test_fast_unit", "-v"])
    else:
        rc = _run_py_compile()
        if rc == 0:
            rc = _run_unittest(["discover", "-s", "tests", "-p", "test_*.py", "-v"])

    elapsed = time.monotonic() - start
    print(f"[verify] mode={ns.mode} rc={rc} elapsed={elapsed:.3f}s")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
