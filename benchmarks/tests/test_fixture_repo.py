"""Verification tests for T-02 ledgerflow fixture repository."""

from __future__ import annotations

import ast
import importlib.util
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURE_DIR = REPO_ROOT / "benchmarks" / "fixture_repo"
SRC_PKG_DIR = FIXTURE_DIR / "src" / "ledgerflow"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_script_module(module_name: str, script_path: Path):
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec for {script_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _load_workflow_standards_module(script_path: Path):
    """Load pure standards helpers from agy_pdd_workflow.py without top-level await."""
    source = script_path.read_text(encoding="utf-8")
    marker = "\ndef _collect_repo_layout("
    if marker not in source:
        raise RuntimeError("Could not locate _collect_repo_layout marker in agy_pdd_workflow.py")
    prefix = source.split(marker, 1)[0]
    mod = types.ModuleType("test_agy_pdd_workflow_standards")
    mod.__file__ = str(script_path)
    exec(compile(prefix, str(script_path), "exec"), mod.__dict__)
    return mod


def _is_stdlib_module(name: str) -> bool:
    if name in sys.builtin_module_names:
        return True
    stdlib_names = getattr(sys, "stdlib_module_names", None)
    if stdlib_names is not None:
        return name in stdlib_names
    spec = importlib.util.find_spec(name)
    if spec is None:
        return False
    origin = spec.origin or ""
    if origin in ("built-in", "frozen"):
        return True
    lowered = origin.lower()
    if "site-packages" in lowered or "dist-packages" in lowered:
        return False
    stdlib_dir = Path(sysconfig.get_paths()["stdlib"]).resolve()
    try:
        Path(origin).resolve().relative_to(stdlib_dir)
        return True
    except ValueError:
        return False


class TestFixtureRepo(unittest.TestCase):
    def test_module_count_and_line_budget(self) -> None:
        py_files = sorted(SRC_PKG_DIR.glob("*.py"))
        self.assertEqual(len(py_files), 12)
        total_lines = sum(
            len(path.read_text(encoding="utf-8").splitlines())
            for path in py_files
        )
        self.assertGreaterEqual(total_lines, 1500, f"expected >=1500 lines, got {total_lines}")
        self.assertLessEqual(total_lines, 2200, f"expected <=2200 lines, got {total_lines}")

    def test_zero_external_deps_and_coding_hygiene(self) -> None:
        for path in sorted(SRC_PKG_DIR.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
            self.assertIn(
                "from __future__ import annotations",
                source,
                f"missing future annotations in {path.name}",
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler):
                    self.assertIsNotNone(
                        node.type,
                        f"bare except: forbidden in {path.name}:{node.lineno}",
                    )
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        if top != "ledgerflow":
                            self.assertTrue(
                                _is_stdlib_module(top),
                                f"non-stdlib import '{top}' in {path.name}",
                            )
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        continue
                    if node.module is None:
                        continue
                    top = node.module.split(".", 1)[0]
                    if top != "ledgerflow":
                        self.assertTrue(
                            _is_stdlib_module(top),
                            f"non-stdlib import '{top}' in {path.name}",
                        )

    def test_standards_discovery_and_low_priority_truncation(self) -> None:
        glossary = FIXTURE_DIR / "docs" / "domain-glossary.md"
        self.assertTrue(glossary.is_file())
        self.assertGreaterEqual(len(glossary.read_text(encoding="utf-8")), 4000)

        mcp_mod = _load_script_module(
            "test_handoff_mcp_server",
            REPO_ROOT / "scripts" / "handoff_mcp_server.py",
        )
        wf_mod = _load_workflow_standards_module(
            REPO_ROOT / "scripts" / "agy_pdd_workflow.py",
        )

        discovered = mcp_mod.discover_standards_files(FIXTURE_DIR)
        expected = [
            "AGENTS.md",
            "agent-rules/coding-style.md",
            "agent-rules/error-handling.md",
            "agent-rules/concurrency.md",
            "docs/domain-glossary.md",
        ]
        for rel in expected:
            self.assertIn(rel, discovered)

        self.assertEqual(mcp_mod._classify_standards_priority("docs/domain-glossary.md"), 2)
        self.assertEqual(wf_mod._classify_standards_priority("docs/domain-glossary.md"), 2)
        for rel in expected[:4]:
            self.assertEqual(wf_mod._classify_standards_priority(rel), 0)

        found, excerpt = wf_mod._collect_standards_excerpt(FIXTURE_DIR, max_total_chars=18000)
        for rel in expected:
            self.assertIn(rel, found)
        self.assertIn("`docs/domain-glossary.md` (业务/领域知识文档，按需定向 `read_file`)", excerpt)
        self.assertNotIn("Account tiers express the commercial relationship", excerpt)
        self.assertIn("LF_", excerpt)
        self.assertIn("raise DomainError(...) from exc", excerpt)
        self.assertIn("sorted((src_id, dst_id))", excerpt)

    def test_verify_fast_and_full_modes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-pdd-fixture-verify-") as tmp:
            ws = Path(tmp) / "fixture_repo"
            shutil.copytree(
                FIXTURE_DIR,
                ws,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
            t0 = time.monotonic()
            fast_proc = subprocess.run(
                [sys.executable, "scripts/verify.py", "--mode", "fast"],
                cwd=str(ws),
                capture_output=True,
                text=True,
                timeout=15,
            )
            fast_elapsed = time.monotonic() - t0
            self.assertEqual(fast_proc.returncode, 0, fast_proc.stdout + fast_proc.stderr)
            max_fast = 3.0 if os.name == "nt" else 1.0
            self.assertLess(fast_elapsed, max_fast, f"fast mode took {fast_elapsed:.3f}s (>={max_fast}s)")

            full_proc = subprocess.run(
                [sys.executable, "scripts/verify.py", "--mode", "full"],
                cwd=str(ws),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(full_proc.returncode, 0, full_proc.stdout + full_proc.stderr)


if __name__ == "__main__":
    unittest.main()
