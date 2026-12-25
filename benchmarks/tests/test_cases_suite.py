"""Validation tests for the WP3 benchmark case suite (S-01..X-02)."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from benchmarks.engine import (
    cleanup_workspace,
    prepare_fixture_repo,
    run_hidden_tests,
    run_standards_and_hygiene,
    validate_case_spec,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CASES_DIR = REPO_ROOT / "benchmarks" / "cases"
WORKFLOW_SCRIPT = REPO_ROOT / "scripts" / "agy_pdd_workflow.py"

ALL_CASE_IDS = (
    "S-01-tier-s-bugfix",
    "M-01-tier-m-light",
    "M-02-tier-m-heavy",
    "L-01-tier-l-arch",
    "X-01-review-r2-defect",
    "X-02-skip-plan-p2-fix",
)


def _load_infer_tier():
    """Load _infer_tier and its dependencies cleanly without executing workflow main body."""
    source = WORKFLOW_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(WORKFLOW_SCRIPT))
    wanted_assigns = {
        "L_TIER_KEYWORDS",
        "_L_ZH_DOMAINS",
        "_L_ZH_ACTIONS",
        "_L_EN_DOMAINS",
        "_L_EN_ACTIONS",
        "L_TIER_COMBO_PATTERNS",
        "S_TIER_KEYWORDS",
    }
    wanted_funcs = {"_matches_any_keyword", "_matches_tier_l", "_infer_tier"}
    selected: list[ast.stmt] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            if names & wanted_assigns:
                selected.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in wanted_funcs:
            selected.append(node)
    ns: dict[str, object] = {"re": __import__("re")}
    mod = ast.Module(body=selected, type_ignores=[])
    exec(compile(mod, str(WORKFLOW_SCRIPT), "exec"), ns)
    return ns["_infer_tier"]


class TestBenchmarkCasesSuite(unittest.TestCase):
    def setUp(self) -> None:
        self.infer_tier = _load_infer_tier()

    def _load_case(self, case_id: str) -> tuple[object, Path]:
        cdir = CASES_DIR / case_id
        self.assertTrue(cdir.is_dir(), f"missing case directory: {cdir}")
        raw = json.loads((cdir / "case.json").read_text(encoding="utf-8"))
        spec = validate_case_spec(raw)
        return spec, cdir

    def test_all_cases_validate_and_assets_exist(self) -> None:
        for case_id in ALL_CASE_IDS:
            with self.subTest(case_id=case_id):
                spec, cdir = self._load_case(case_id)
                self.assertEqual(spec.case_id, case_id)
                self.assertTrue((cdir / spec.prompt_file).is_file())
                self.assertTrue((cdir / spec.hidden_tests_dir / "test_hidden.py").is_file())
                self.assertIsNotNone(spec.standards_check_script)
                self.assertTrue((cdir / spec.standards_check_script).is_file())
                if spec.preset_patch:
                    self.assertTrue((cdir / spec.preset_patch).is_file())
                if spec.preset_handoff_dir:
                    self.assertTrue((cdir / spec.preset_handoff_dir).is_dir())
                if spec.defect_manifest:
                    self.assertTrue((cdir / spec.defect_manifest).is_file())

    def test_prompt_tier_routing_determinism(self) -> None:
        expected_tiers = {
            "S-01-tier-s-bugfix": "S",
            "M-01-tier-m-light": "M",
            "M-02-tier-m-heavy": "M",
            "L-01-tier-l-arch": "L",
        }
        for case_id, expected in expected_tiers.items():
            with self.subTest(case_id=case_id):
                spec, cdir = self._load_case(case_id)
                prompt = (cdir / spec.prompt_file).read_text(encoding="utf-8").strip()
                if expected == "S":
                    self.assertLess(len(prompt), 200)
                if expected == "M":
                    self.assertGreaterEqual(len(prompt), 200)
                actual = self.infer_tier(prompt, "auto")
                self.assertEqual(actual, expected, msg=f"{case_id} prompt inferred as {actual!r}, expected {expected!r}")

    def test_greenfield_hidden_tests_fail_on_initial_fixture(self) -> None:
        for case_id in (
            "S-01-tier-s-bugfix",
            "M-01-tier-m-light",
            "M-02-tier-m-heavy",
            "L-01-tier-l-arch",
        ):
            with self.subTest(case_id=case_id):
                spec, cdir = self._load_case(case_id)
                with tempfile.TemporaryDirectory() as tmp:
                    prepared = prepare_fixture_repo(case_spec=spec, case_dir=cdir, temp_parent=Path(tmp))
                    try:
                        summary = run_hidden_tests(
                            prepared.workspace_dir,
                            cdir / spec.hidden_tests_dir,
                            timeout_seconds=60,
                        )
                        self.assertGreater(summary.total, 0)
                        self.assertFalse(summary.passed, msg=f"{case_id} unexpectedly passed on unmodified fixture")
                    finally:
                        cleanup_workspace(prepared)

    def test_x01_patch_fast_pass_hidden_fail_and_manifest(self) -> None:
        spec, cdir = self._load_case("X-01-review-r2-defect")
        self.assertEqual(spec.applicable_arms, ["pdd"])
        self.assertTrue(spec.workflow_args.get("skip_impl"))

        manifest = json.loads((cdir / spec.defect_manifest).read_text(encoding="utf-8"))
        defects = manifest["defects"]
        sev_counts = {"P0": 0, "P1": 0, "P2": 0}
        for item in defects:
            sev_counts[item["severity"]] += 1
        self.assertEqual(sev_counts, {"P0": 1, "P1": 2, "P2": 2})

        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_fixture_repo(case_spec=spec, case_dir=cdir, temp_parent=Path(tmp))
            try:
                fast_proc = subprocess.run(
                    [sys.executable, "-B", "scripts/verify.py", "--mode", "fast"],
                    cwd=str(prepared.workspace_dir),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(fast_proc.returncode, 0, msg=fast_proc.stdout + fast_proc.stderr)

                hidden = run_hidden_tests(prepared.workspace_dir, cdir / spec.hidden_tests_dir, timeout_seconds=60)
                self.assertFalse(hidden.passed, msg="X-01 hidden tests must fail on unfixed preset.patch")

                std = run_standards_and_hygiene(prepared.workspace_dir, spec, cdir)
                self.assertFalse(std.passed, msg="X-01 standards_checks must catch planted defects")

                state_path = prepared.workspace_dir / ".handoff" / "x01-review-r2-defect" / "state.json"
                self.assertTrue(state_path.is_file())
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(state["status"], "READY_FOR_REVIEW")
                self.assertEqual(state["tier"], "M")
                self.assertEqual(state["round"], 1)
            finally:
                cleanup_workspace(prepared)

    def test_x02_patch_fast_pass_and_skip_plan_preconditions(self) -> None:
        spec, cdir = self._load_case("X-02-skip-plan-p2-fix")
        self.assertEqual(spec.applicable_arms, ["pdd"])
        self.assertTrue(spec.workflow_args.get("skip_plan"))
        self.assertTrue(spec.workflow_args.get("p2_fix_all"))

        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_fixture_repo(case_spec=spec, case_dir=cdir, temp_parent=Path(tmp))
            try:
                fast_proc = subprocess.run(
                    [sys.executable, "-B", "scripts/verify.py", "--mode", "fast"],
                    cwd=str(prepared.workspace_dir),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(fast_proc.returncode, 0, msg=fast_proc.stdout + fast_proc.stderr)

                std = run_standards_and_hygiene(prepared.workspace_dir, spec, cdir)
                self.assertTrue(std.passed, msg=str(std.violations))

                hidden = run_hidden_tests(prepared.workspace_dir, cdir / spec.hidden_tests_dir, timeout_seconds=60)
                self.assertFalse(hidden.passed, msg="X-02 hidden tests must fail on unrefined P2 preset.patch")

                state_path = prepared.workspace_dir / ".handoff" / "x02-skip-plan-p2-fix" / "state.json"
                self.assertTrue(state_path.is_file())
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(state["status"], "APPROVED")
                self.assertEqual(state["primary_implementer_model"], "Gemini Helium (High)")
                last_rev = state["last_review"]
                self.assertEqual(last_rev["verdict"], "APPROVED")
                self.assertEqual(last_rev["p0_count"], 0)
                self.assertEqual(last_rev["p1_count"], 0)
                self.assertEqual(last_rev["p0_issues"], [])
                self.assertEqual(last_rev["p1_issues"], [])
                self.assertEqual(len(last_rev["p2_issues"]), 2)
                self.assertTrue((prepared.workspace_dir / ".handoff" / "x02-skip-plan-p2-fix" / "03-review-r1.md").is_file())
            finally:
                cleanup_workspace(prepared)


if __name__ == "__main__":
    unittest.main()
