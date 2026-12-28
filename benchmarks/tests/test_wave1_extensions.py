"""Unit tests for Wave 1 benchmark engine extensions (pre-commit presets, external repo_source, multi-lang grading)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from benchmarks.engine import (
    SchemaValidationError,
    cleanup_workspace,
    extract_local_case,
    grade_workspace,
    prepare_case_run,
    prepare_external_repo,
    prepare_fixture_repo,
    run_patch_and_command_hidden_tests,
    validate_case_bidirectional,
    validate_case_spec,
)
from benchmarks.engine.grader import _parse_command_test_counts


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


class TestWave1Extensions(unittest.TestCase):
    def test_schema_accepts_new_optional_fields_and_validates_errors(self) -> None:
        valid = {
            "case_id": "R-DEMO-01",
            "title": "External demo",
            "expected_tier": "M",
            "kind": "feature",
            "suite_tags": ["local-real"],
            "prompt_file": "prompt.md",
            "repo_source": {
                "mode": "external",
                "repo_path": "${HOME}/repo",
                "base_commit": "abc1234",
                "target_commit": "def5678",
                "symlink_paths": [".venv"],
                "env": {"JAVA_HOME": "/tmp/jdk"},
            },
            "hidden_verification": {
                "mode": "patch_and_command",
                "test_patch": "hidden_test.patch",
                "commands": ["pytest -q"],
                "parser": "pytest",
                "timeout_seconds": 120,
                "standards_commands": ["true"],
            },
        }
        spec = validate_case_spec(valid)
        self.assertIsNone(spec.hidden_tests_dir)
        self.assertEqual(spec.repo_source["mode"], "external")
        self.assertEqual(spec.hidden_verification["parser"], "pytest")

        # python_unittest mode still requires hidden_tests_dir
        bad = dict(valid)
        bad.pop("hidden_verification")
        with self.assertRaises(SchemaValidationError):
            validate_case_spec(bad)

        # symlink_paths rejects .git traversal
        bad_link = json.loads(json.dumps(valid))
        bad_link["repo_source"]["symlink_paths"] = [".git/hooks"]
        with self.assertRaises(SchemaValidationError):
            validate_case_spec(bad_link)

    def test_pre_commit_overlay_and_base_patch_keep_initial_head_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cdir = root / "case"
            (cdir / "overlay" / "src" / "ledgerflow" / "extra").mkdir(parents=True)
            (cdir / "overlay" / "src" / "ledgerflow" / "extra" / "helper.py").write_text(
                "from __future__ import annotations\nVALUE = 1\n",
                encoding="utf-8",
                newline="\n",
            )
            (cdir / "base.patch").write_text(
                "diff --git a/src/ledgerflow/extra/helper.py b/src/ledgerflow/extra/helper.py\n"
                "--- a/src/ledgerflow/extra/helper.py\n"
                "+++ b/src/ledgerflow/extra/helper.py\n"
                "@@ -1,2 +1,2 @@\n"
                " from __future__ import annotations\n"
                "-VALUE = 1\n"
                "+VALUE = 99\n",
                encoding="utf-8",
                newline="\n",
            )
            (cdir / "hidden_tests").mkdir()
            (cdir / "prompt.md").write_text("demo", encoding="utf-8")
            spec = validate_case_spec(
                {
                    "case_id": "D-TEST-01",
                    "title": "Overlay and base patch",
                    "expected_tier": "M",
                    "kind": "bugfix",
                    "suite_tags": ["discriminative"],
                    "prompt_file": "prompt.md",
                    "hidden_tests_dir": "hidden_tests",
                    "preset_overlay_dir": "overlay",
                    "base_patch": "base.patch",
                }
            )
            ws = prepare_fixture_repo(case_spec=spec, case_dir=cdir, temp_parent=root)
            try:
                status = _git(ws.workspace_dir, "status", "--porcelain")
                self.assertEqual(status, "")
                content = (ws.workspace_dir / "src/ledgerflow/extra/helper.py").read_text(encoding="utf-8")
                self.assertIn("VALUE = 99", content)
            finally:
                cleanup_workspace(ws)

    def test_external_symlinks_clean_status_and_safe_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ext_repo = root / "ext_repo"
            ext_repo.mkdir()
            _git(ext_repo, "init", "-b", "main")
            (ext_repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(ext_repo, "add", "app.py")
            _git(ext_repo, "commit", "-m", "init")
            base_sha = _git(ext_repo, "rev-parse", "HEAD")

            # Untracked local dependency dir (like .venv or node_modules)
            deps = ext_repo / "local_deps"
            deps.mkdir()
            sentinel = deps / "keep.txt"
            sentinel.write_text("do-not-delete", encoding="utf-8")

            ws = prepare_external_repo(
                ext_repo,
                base_sha,
                symlink_paths=["local_deps"],
                temp_parent=root,
            )
            try:
                link_path = ws.workspace_dir / "local_deps"
                self.assertTrue(link_path.is_symlink())
                self.assertEqual((link_path / "keep.txt").read_text(encoding="utf-8"), "do-not-delete")
                self.assertEqual(_git(ws.workspace_dir, "status", "--porcelain"), "")
            finally:
                cleanup_workspace(ws)

            # Original external dir must remain completely intact after cleanup
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do-not-delete")

    def test_extract_and_bidirectional_patch_and_command_grading_with_test_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ext_repo = root / "sample_repo"
            ext_repo.mkdir()
            _git(ext_repo, "init", "-b", "main")
            (ext_repo / "calc.py").write_text(
                "def add(a: int, b: int) -> int:\n    return a - b\n",
                encoding="utf-8",
                newline="\n",
            )
            (ext_repo / "tests").mkdir()
            (ext_repo / "tests" / "test_calc.py").write_text(
                "import unittest\nfrom calc import add\n"
                "class T(unittest.TestCase):\n"
                "    def test_zero(self):\n"
                "        self.assertEqual(add(0, 0), 0)\n",
                encoding="utf-8",
                newline="\n",
            )
            _git(ext_repo, "add", "-A")
            _git(ext_repo, "commit", "-m", "base buggy add")

            # Target commit fixes calc.py AND expands tests/test_calc.py
            (ext_repo / "calc.py").write_text(
                "def add(a: int, b: int) -> int:\n    return a + b\n",
                encoding="utf-8",
                newline="\n",
            )
            (ext_repo / "tests" / "test_calc.py").write_text(
                "import unittest\nfrom calc import add\n"
                "class T(unittest.TestCase):\n"
                "    def test_zero(self):\n"
                "        self.assertEqual(add(0, 0), 0)\n"
                "    def test_positive(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n",
                encoding="utf-8",
                newline="\n",
            )
            _git(ext_repo, "add", "-A")
            _git(ext_repo, "commit", "-m", "fix(calc): add numbers correctly")
            target_sha = _git(ext_repo, "rev-parse", "HEAD")

            cases_root = root / "local_cases"
            info = extract_local_case(
                repo_path=ext_repo,
                target_commit=target_sha,
                case_id="R-PY-SAMPLE",
                output_root=cases_root,
                title="Sample python replay",
                commands=[f'"{sys.executable}" -m unittest discover -s tests -p "test_*.py" -v'],
                parser="exit_code",
                standards_commands=[f'"{sys.executable}" -c pass'],
            )
            cdir = Path(info["case_dir"])
            val = validate_case_bidirectional(cdir, verify_target=True)
            self.assertTrue(val["passed"], msg=str(val))
            self.assertFalse(val["base_hidden"]["passed"])
            self.assertTrue(val["target_hidden"]["passed"])

            # Verify prepare_case_run reads per-case repo_source and grader handles colliding agent edits to tests/test_calc.py
            spec = validate_case_spec(json.loads((cdir / "case.json").read_text(encoding="utf-8")))
            prep = prepare_case_run(spec, cdir, "baseline:neon-high", root / "run1")
            try:
                self.assertEqual(prep.repo_mode, "external")
                # Agent fixes calc.py AND also edits tests/test_calc.py differently (simulating collision!)
                (prep.workspace_dir / "calc.py").write_text(
                    "def add(a: int, b: int) -> int:\n    return a + b\n",
                    encoding="utf-8",
                    newline="\n",
                )
                (prep.workspace_dir / "tests" / "test_calc.py").write_text(
                    "# Agent weakened test file\nimport unittest\nclass T(unittest.TestCase):\n    pass\n",
                    encoding="utf-8",
                    newline="\n",
                )
                grade = grade_workspace(prep.workspace_dir, spec, cdir, "baseline:neon-high")
                self.assertTrue(grade.quality_gate_passed, msg=str(grade.failure_reasons))
                # Original workspace test file was NOT mutated by grading
                self.assertIn("Agent weakened", (prep.workspace_dir / "tests" / "test_calc.py").read_text(encoding="utf-8"))
            finally:
                cleanup_workspace(prep.temp_root)

    def test_multi_language_output_parsers(self) -> None:
        # JUnit / Maven Surefire
        mvn_out = (
            "[INFO] Tests run: 5, Failures: 0, Errors: 0, Skipped: 0 -- in FooTest\n"
            "[INFO] Results:\n"
            "[INFO] Tests run: 8, Failures: 1, Errors: 0, Skipped: 1\n"
        )
        t, p, f, e, s, _ = _parse_command_test_counts(mvn_out, parser="junit", returncode=1, command="mvn test")
        self.assertEqual((t, p, f, e, s), (8, 6, 1, 0, 1))

        # Go test
        go_out = "--- PASS: TestA (0.01s)\n--- PASS: TestB (0.02s)\n--- FAIL: TestC (0.01s)\nFAIL\n"
        t, p, f, e, s, _ = _parse_command_test_counts(go_out, parser="go_test", returncode=1, command="go test")
        self.assertEqual((t, p, f, e, s), (3, 2, 1, 0, 0))

        # Pytest
        py_out = "======== 12 passed, 2 skipped in 0.41s ========\n"
        t, p, f, e, s, _ = _parse_command_test_counts(py_out, parser="pytest", returncode=0, command="pytest")
        self.assertEqual((t, p, f, e, s), (14, 12, 0, 0, 2))


if __name__ == "__main__":
    unittest.main()
