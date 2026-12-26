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
    validate_case_bidirectional,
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
    "D-01-semantic-defect-blind-review",
    "D-02-ambiguous-rootcause-disguised-risk",
    "D-03-large-repo-contract-migration",
)


def _load_workflow_helpers():
    """Load tier inference and static AST gate helpers cleanly without executing workflow main body."""
    import re as re_mod

    source = WORKFLOW_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(WORKFLOW_SCRIPT))
    wanted_names = {
        "L_TIER_KEYWORDS",
        "_L_ZH_DOMAINS",
        "_L_ZH_ACTIONS",
        "_L_EN_DOMAINS",
        "_L_EN_ACTIONS",
        "L_TIER_COMBO_PATTERNS",
        "S_TIER_KEYWORDS",
        "_matches_any_keyword",
        "_matches_tier_l",
        "_infer_tier",
        "TEST_PATH_RE",
        "DOC_PATH_EXTENSIONS",
        "_is_test_path",
        "_is_doc_path",
        "_is_prod_code_path",
        "_DIFF_GIT_HEADER_RE",
        "_HUNK_NEW_START_RE",
        "_SENSITIVE_IDENT_RE",
        "_SAFE_SECRET_SUFFIX_RE",
        "_REDACT_CALL_RE",
        "_DEBUG_OUTPUT_FUNC_RE",
        "_LOG_CALL_ATTRS",
        "_CROSS_LANG_EMPTY_CATCH_RE",
        "_HIGH_RISK_DIFF_RE",
        "_HIGH_RISK_REQ_RE",
        "_extract_added_lines_by_file",
        "_is_sensitive_ident",
        "_expr_unredacted_secret_hits",
        "_is_silent_swallow_body",
        "_catches_broad_exception",
        "_is_fast_unit_test_path",
        "_scan_diff_static_rules",
        "_CONTRACT_LINE_RE",
        "_build_original_requirement_excerpt",
    }
    selected: list[ast.stmt] = [
        ast.ImportFrom(
            module="__future__",
            names=[ast.alias(name="annotations", asname=None)],
            level=0,
        )
    ]
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            if names & wanted_names:
                selected.append(node)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id in wanted_names
        ):
            selected.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in wanted_names:
            selected.append(node)
    ns: dict[str, object] = {"ast": ast, "re": re_mod, "Path": Path}
    mod = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(mod)
    exec(compile(mod, str(WORKFLOW_SCRIPT), "exec"), ns)
    return ns


class TestBenchmarkCasesSuite(unittest.TestCase):
    def setUp(self) -> None:
        self.wf_helpers = _load_workflow_helpers()
        self.infer_tier = self.wf_helpers["_infer_tier"]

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
                if spec.base_patch:
                    self.assertTrue((cdir / spec.base_patch).is_file())
                if spec.preset_overlay_dir:
                    self.assertTrue((cdir / spec.preset_overlay_dir).is_dir())

    def test_prompt_tier_routing_determinism(self) -> None:
        expected_tiers = {
            "S-01-tier-s-bugfix": "S",
            "M-01-tier-m-light": "M",
            "M-02-tier-m-heavy": "M",
            "L-01-tier-l-arch": "L",
            "D-02-ambiguous-rootcause-disguised-risk": "M",
            "D-03-large-repo-contract-migration": "L",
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

    def test_d01_semantic_blind_review_zero_static_ast_and_hidden_fail(self) -> None:
        spec, cdir = self._load_case("D-01-semantic-defect-blind-review")
        self.assertEqual(spec.applicable_arms, ["pdd"])
        self.assertTrue(spec.workflow_args.get("skip_impl"))

        manifest = json.loads((cdir / spec.defect_manifest).read_text(encoding="utf-8"))
        self.assertTrue(manifest.get("require_llm_recall"))
        self.assertEqual(manifest.get("max_blocking_false_positives"), 2)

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

                diff_txt = subprocess.check_output(
                    ["git", "diff"], cwd=str(prepared.workspace_dir), text=True
                )
                static_issues = self.wf_helpers["_scan_diff_static_rules"](
                    prepared.workspace_dir, {"full_patch": diff_txt}
                )
                self.assertEqual(static_issues, [], msg=f"D-01 must yield 0 StaticAST findings: {static_issues}")

                hidden = run_hidden_tests(prepared.workspace_dir, cdir / spec.hidden_tests_dir, timeout_seconds=60)
                self.assertEqual(hidden.passed_count, 0)
                self.assertFalse(hidden.passed)
            finally:
                cleanup_workspace(prepared)

    def test_d02_disguised_rootcause_clean_head_and_no_high_risk_keywords(self) -> None:
        spec, cdir = self._load_case("D-02-ambiguous-rootcause-disguised-risk")
        prompt = (cdir / spec.prompt_file).read_text(encoding="utf-8")
        self.assertIsNone(self.wf_helpers["_HIGH_RISK_REQ_RE"].search(prompt))

        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_fixture_repo(case_spec=spec, case_dir=cdir, temp_parent=Path(tmp))
            try:
                status = subprocess.check_output(
                    ["git", "status", "--porcelain"], cwd=str(prepared.workspace_dir), text=True
                ).strip()
                self.assertEqual(status, "")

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
                self.assertFalse(hidden.passed)
                self.assertLess(hidden.passed_count, hidden.total)
            finally:
                cleanup_workspace(prepared)

        # Clean fixture (without base_patch) must pass 100% via bidirectional validation
        val = validate_case_bidirectional(cdir, timeout_seconds=60)
        self.assertTrue(val["passed"], msg=str(val))
        self.assertIsNotNone(val["target_hidden"])
        self.assertTrue(val["target_hidden"]["passed"])
        self.assertEqual(val["target_hidden"]["passed_count"], val["target_hidden"]["total"])

    def test_workflow_original_requirement_passthrough_preserves_contracts(self) -> None:
        helper = self.wf_helpers["_build_original_requirement_excerpt"]
        d03_prompt = (CASES_DIR / "D-03-large-repo-contract-migration" / "prompt.md").read_text(encoding="utf-8")
        # Full D-03 prompt fits comfortably inside default 6000-char budget verbatim
        verbatim = helper(d03_prompt, task_id="t-d03", max_chars=6000)
        self.assertIn('create_hold(account_id, amount, *, actor="system", reference=None', verbatim)
        self.assertIn("list_holds(account_id=None", verbatim)
        self.assertEqual(helper("same-id", task_id="same-id", max_chars=6000), "")
        self.assertEqual(helper("", task_id="t1", max_chars=6000), "")

        # Long PRD truncation preserves trailing lines containing explicit function signatures / constants
        long_prd = (
            "背景说明。\n" + ("这是一段冗长的业务背景描述文字。\n" * 120)
            + "- `create_hold(account_id, amount, *, reference=None) -> FundHold`\n"
            + "- `HOLD_STATUS_ACTIVE = \"ACTIVE\"`\n"
        )
        clipped = helper(long_prd, task_id="t-long", max_chars=1200)
        self.assertLessEqual(len(clipped), 1400)
        self.assertIn("reference=None", clipped)
        self.assertIn("HOLD_STATUS_ACTIVE", clipped)

        # Static wiring sanity: Work Agent and Reviewer static prefixes both embed original requirement blocks
        wf_src = WORKFLOW_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("{work_original_req_block}", wf_src)
        self.assertIn("{review_original_req_block}", wf_src)
        self.assertIn("{recheck_req_block}", wf_src)
        self.assertIn("公开接口契约防衰减", wf_src)

    def test_d03_large_repo_over_60_files_clean_head_and_hidden_fail(self) -> None:
        spec, cdir = self._load_case("D-03-large-repo-contract-migration")
        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_fixture_repo(case_spec=spec, case_dir=cdir, temp_parent=Path(tmp))
            try:
                tracked = subprocess.check_output(
                    ["git", "ls-files"], cwd=str(prepared.workspace_dir), text=True
                ).splitlines()
                self.assertGreater(len(tracked), 60, msg="D-03 must exceed 60-file scout bypass threshold")

                status = subprocess.check_output(
                    ["git", "status", "--porcelain"], cwd=str(prepared.workspace_dir), text=True
                ).strip()
                self.assertEqual(status, "")

                full_proc = subprocess.run(
                    [sys.executable, "-B", "scripts/verify.py", "--mode", "full"],
                    cwd=str(prepared.workspace_dir),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(full_proc.returncode, 0, msg=full_proc.stdout + full_proc.stderr)

                std = run_standards_and_hygiene(prepared.workspace_dir, spec, cdir)
                self.assertTrue(std.passed, msg=str(std.violations))

                hidden = run_hidden_tests(prepared.workspace_dir, cdir / spec.hidden_tests_dir, timeout_seconds=60)
                self.assertEqual(hidden.passed_count, 0)
                self.assertFalse(hidden.passed)
            finally:
                cleanup_workspace(prepared)


if __name__ == "__main__":
    unittest.main()
