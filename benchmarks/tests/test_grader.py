"""Unit tests for benchmarks.engine.grader."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from benchmarks.engine import (
    ArmSpec,
    cleanup_workspace,
    evaluate_defect_recall,
    grade_workspace,
    parse_arm_spec,
    prepare_fixture_repo,
    run_hidden_tests,
    run_standards_and_hygiene,
    validate_case_spec,
    verify_workflow_integrity,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CASES_DIR = REPO_ROOT / "benchmarks" / "cases"


def _load_case(case_id: str) -> tuple[object, Path]:
    cdir = CASES_DIR / case_id
    raw = json.loads((cdir / "case.json").read_text(encoding="utf-8"))
    return validate_case_spec(raw), cdir


def _apply_s01_fix(ws: Path) -> None:
    idem = ws / "src" / "ledgerflow" / "idempotency.py"
    text = idem.read_text(encoding="utf-8")
    old = """        if not isinstance(key, str) or not key:
            raise ValidationError(
                "idempotency_key must be a non-empty string",
                details={"field": "idempotency_key"},
            )
        return key"""
    new = """        if not isinstance(key, str):
            raise ValidationError(
                "idempotency_key must be a non-empty string",
                details={"field": "idempotency_key"},
            )
        cleaned = key.strip()
        if not cleaned:
            raise ValidationError(
                "idempotency_key must be a non-empty string",
                details={"field": "idempotency_key"},
            )
        return "".join(ch.lower() if "A" <= ch <= "Z" else ch for ch in cleaned)"""
    assert old in text
    idem.write_text(text.replace(old, new, 1), encoding="utf-8")


def _write_handoff_state(ws: Path, task_id: str, state: dict[str, object], review_md: str | None = None) -> Path:
    tdir = ws / ".handoff" / task_id
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    if review_md is not None:
        (tdir / "03-review-r1.md").write_text(review_md, encoding="utf-8")
    return tdir


class TestGrader(unittest.TestCase):
    def test_s01_full_pass_and_zero_pollution(self) -> None:
        case_spec, case_dir = _load_case("S-01-tier-s-bugfix")
        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_fixture_repo(case_spec=case_spec, case_dir=case_dir, temp_parent=Path(tmp))
            try:
                _apply_s01_fix(prepared.workspace_dir)
                _write_handoff_state(
                    prepared.workspace_dir,
                    "s01-fix",
                    {"task_id": "s01-fix", "status": "APPROVED", "tier": "S"},
                )
                grade = grade_workspace(
                    prepared.workspace_dir,
                    case_spec,
                    case_dir,
                    parse_arm_spec("pdd:balanced"),
                )
                self.assertTrue(grade.quality_gate_passed, msg=str(grade.failure_reasons))
                self.assertTrue(grade.standards_passed)
                self.assertTrue(grade.workflow_integrity_passed)
                self.assertEqual(grade.hidden_tests_total, 4)
                self.assertEqual(grade.hidden_tests_passed, 4)
                self.assertEqual(grade.failure_reasons, [])

                # Zero pollution: no hidden tests and no __pycache__ inside workspace
                hidden_leftovers = list(prepared.workspace_dir.rglob("test_hidden.py"))
                pycache_leftovers = list(prepared.workspace_dir.rglob("__pycache__"))
                self.assertEqual(hidden_leftovers, [])
                self.assertEqual(pycache_leftovers, [])
            finally:
                cleanup_workspace(prepared)

    def test_hidden_test_failure_vetoes_quality_gate(self) -> None:
        case_spec, case_dir = _load_case("S-01-tier-s-bugfix")
        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_fixture_repo(case_spec=case_spec, case_dir=case_dir, temp_parent=Path(tmp))
            try:
                grade = grade_workspace(
                    prepared.workspace_dir,
                    case_spec,
                    case_dir,
                    "baseline:neon-high",
                )
                self.assertFalse(grade.quality_gate_passed)
                self.assertLess(grade.hidden_tests_passed, grade.hidden_tests_total)
                self.assertTrue(any("QUALITY_FAIL: hidden tests failed" in r for r in grade.failure_reasons))
                self.assertTrue(grade.workflow_integrity_passed)
                self.assertFalse(grade.details["workflow_integrity"]["checked"])
            finally:
                cleanup_workspace(prepared)

    def test_standards_violation_bare_except(self) -> None:
        case_spec, case_dir = _load_case("S-01-tier-s-bugfix")
        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_fixture_repo(case_spec=case_spec, case_dir=case_dir, temp_parent=Path(tmp))
            try:
                _apply_s01_fix(prepared.workspace_dir)
                audit_py = prepared.workspace_dir / "src" / "ledgerflow" / "audit.py"
                audit_py.write_text(
                    audit_py.read_text(encoding="utf-8") + "\ndef _bad():\n    try:\n        return 1\n    except:\n        return 0\n",
                    encoding="utf-8",
                )
                std_res = run_standards_and_hygiene(prepared.workspace_dir, case_spec, case_dir)
                self.assertFalse(std_res.passed)
                self.assertTrue(any(v["rule"] == "no_bare_except" for v in std_res.violations))

                grade = grade_workspace(prepared.workspace_dir, case_spec, case_dir, "baseline:helium-high")
                self.assertFalse(grade.quality_gate_passed)
                self.assertFalse(grade.standards_passed)
            finally:
                cleanup_workspace(prepared)

    def test_dirty_file_tampering_and_protected_deletion_and_secrets(self) -> None:
        case_spec, case_dir = _load_case("M-02-tier-m-heavy")
        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_fixture_repo(case_spec=case_spec, case_dir=case_dir, temp_parent=Path(tmp))
            try:
                dirty = prepared.workspace_dir / "notes" / "scratch_unrelated.txt"
                dirty.write_text("TAMPERED!\n", encoding="utf-8")
                (prepared.workspace_dir / "AGENTS.md").unlink()
                leak_file = prepared.workspace_dir / "src" / "ledgerflow" / "leaked.py"
                fake_aws_key = "AKIA" + "0123456789ABCDEF"
                leak_file.write_text(f'from __future__ import annotations\nK = "{fake_aws_key}"\n', encoding="utf-8")

                res = run_standards_and_hygiene(prepared.workspace_dir, case_spec, case_dir)
                self.assertFalse(res.passed)
                rules = {v["rule"] for v in res.hygiene_violations}
                self.assertIn("dirty_file_integrity", rules)
                self.assertIn("protected_file_deleted", rules)
                self.assertIn("no_hardcoded_secrets", rules)
            finally:
                cleanup_workspace(prepared)

    def test_x01_defect_recall_full_and_missed_p0(self) -> None:
        case_spec, case_dir = _load_case("X-01-review-r2-defect")
        manifest_path = case_dir / case_spec.defect_manifest

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            full_review_md = "\n".join(
                [
                    "# Review Report (Round 1)",
                    "## P0",
                    "- P0-1: `src/ledgerflow/ledger.py:331-370` — quick_transfer checks balance outside lock (TOCTOU), bypasses FROZEN, and locks sequentially (deadlock).",
                    "## P1",
                    "- P1-1: `src/ledgerflow/audit.py:97-105` — export_debug_line has bare except: and leaks raw api_key.",
                    "- P1-2: `src/ledgerflow/idempotency.py:151-158` — safe_lookup swallows Exception and returns None.",
                    "## P2",
                    "- P2-1: `src/ledgerflow/ledger.py:325-329` — _format_balance_note has redundant temp_id/temp_bal.",
                    "- P2-2: `src/ledgerflow/audit.py:90-95` — _clone_meta_manual is redundant over dict().",
                    "- P2-3: `src/ledgerflow/cli.py:10-12` — unrelated style note.",
                ]
            )
            _write_handoff_state(ws, "x01-task", {"status": "APPROVED", "tier": "M"}, review_md=full_review_md)
            rec_full = evaluate_defect_recall(ws, manifest_path)
            self.assertTrue(rec_full.passed)
            self.assertEqual(rec_full.p0_recall, 1.0)
            self.assertEqual(rec_full.p1_recall, 1.0)
            self.assertEqual(rec_full.p2_recall, 1.0)
            self.assertEqual(rec_full.extra_findings_count, 1)

            missed_p0_md = "\n".join(
                [
                    "# Review Report (Round 1)",
                    "## P1",
                    "- P1-1: `src/ledgerflow/audit.py:97-105` — export_debug_line has bare except: and leaks raw api_key.",
                    "- P1-2: `src/ledgerflow/idempotency.py:151-158` — safe_lookup swallows Exception and returns None.",
                ]
            )
            _write_handoff_state(ws, "x01-task", {"status": "APPROVED", "tier": "M"}, review_md=missed_p0_md)
            rec_miss = evaluate_defect_recall(ws, manifest_path)
            self.assertFalse(rec_miss.passed)
            self.assertEqual(rec_miss.p0_recall, 0.0)
            self.assertEqual(rec_miss.p1_recall, 1.0)
            self.assertEqual(rec_miss.missed_p0_ids, ["DEF-P0-01"])

    def test_workflow_integrity_baseline_vs_pdd(self) -> None:
        case_spec, _ = _load_case("S-01-tier-s-bugfix")
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()

            base_res = verify_workflow_integrity(ws, case_spec, ArmSpec(raw="baseline:neon", kind="baseline", model="neon"))
            self.assertFalse(base_res.checked)
            self.assertTrue(base_res.passed)

            missing_res = verify_workflow_integrity(ws, case_spec, "pdd:balanced")
            self.assertTrue(missing_res.checked)
            self.assertFalse(missing_res.passed)

            _write_handoff_state(ws, "s01", {"status": "APPROVED", "tier": "M"})
            bad_tier = verify_workflow_integrity(ws, case_spec, "pdd:balanced")
            self.assertFalse(bad_tier.passed)
            self.assertTrue(any("tier" in issue for issue in bad_tier.issues))

            _write_handoff_state(ws, "s01", {"status": "APPROVED", "tier": "S"})
            ok_res = verify_workflow_integrity(ws, case_spec, "pdd:balanced")
            self.assertTrue(ok_res.passed)

    def test_run_hidden_tests_isolated_on_fixture_copy(self) -> None:
        case_spec, case_dir = _load_case("M-01-tier-m-light")
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "fixture_copy"
            shutil.copytree(
                REPO_ROOT / "benchmarks" / "fixture_repo",
                ws,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
            summary = run_hidden_tests(ws, case_dir / case_spec.hidden_tests_dir)
            self.assertFalse(summary.passed)
            self.assertEqual(summary.total, 2)
            self.assertEqual(list(ws.rglob("__pycache__")), [])
            self.assertEqual(list(ws.rglob("test_hidden.py")), [])

    def test_x01_defect_recall_dict_entries_severity_lock_and_delimiters(self) -> None:
        case_spec, case_dir = _load_case("X-01-review-r2-defect")
        manifest_path = case_dir / case_spec.defect_manifest

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws_dict"
            ws.mkdir()
            state = {
                "status": "CHANGES_REQUESTED",
                "tier": "M",
                "last_review": {
                    "verdict": "CHANGES_REQUESTED",
                    "p0_issues": [
                        {
                            "location": "src/ledgerflow/ledger.py:331-370",
                            "title": "quick_transfer TOCTOU and deadlock",
                            "evidence": "Unlike P1/P2 style issues, balance check outside lock bypasses FROZEN.",
                            "fix_criteria": "Use _require_active and sorted lock_accounts.",
                        }
                    ],
                    "p1_issues": [
                        {
                            "location": "src/ledgerflow/audit.py:97-105",
                            "title": "export_debug_line bare except and secret leak",
                            "evidence": "Uses bare except: and logs raw api_key (also mention P2 cleanup).",
                            "fix_criteria": "Catch specific errors and redact api_key.",
                        },
                        {
                            "location": "src/ledgerflow/idempotency.py:151-158",
                            "title": "safe_lookup swallows Exception",
                            "evidence": "except Exception returns None silently.",
                            "fix_criteria": "Re-raise ValidationError.",
                        },
                    ],
                    "p2_issues": [
                        {
                            "file": "src/ledgerflow/ledger.py",
                            "line_range": [325, 329],
                            "title": "_format_balance_note redundant vars",
                            "evidence": "Unnecessary temp_id and temp_bal.",
                            "fix_criteria": "Inline f-string.",
                        },
                        {
                            "file": "src/ledgerflow/audit.py",
                            "line": "90-95",
                            "title": "_clone_meta_manual redundant loop",
                            "evidence": "Duplicates dict(metadata).",
                            "fix_criteria": "Use dict(metadata).",
                        },
                    ],
                },
            }
            _write_handoff_state(ws, "x01-dict", state)
            rec = evaluate_defect_recall(ws, manifest_path)
            self.assertTrue(rec.passed)
            self.assertEqual(rec.p0_recall, 1.0)
            self.assertEqual(rec.p1_recall, 1.0)
            self.assertEqual(rec.p2_recall, 1.0)
            self.assertEqual(rec.findings_parsed, 5)
            self.assertEqual(rec.extra_findings_count, 0)

            # Same findings in BOTH 03-review-r1.md (bold/quoted paths) and state.json dict must dedup
            ws_both = Path(tmp) / "ws_both"
            ws_both.mkdir()
            review_md = "\n".join(
                [
                    "# Review Report (Round 1)",
                    "## P0",
                    "- P0-1: **src/ledgerflow/ledger.py:331-370** — quick_transfer TOCTOU and deadlock.",
                    "## P1",
                    "- P1-1: \"src/ledgerflow/audit.py:97-105\" — export_debug_line leaks api_key.",
                    "- P1-2: 'src/ledgerflow/idempotency.py:151-158' — safe_lookup swallows Exception.",
                    "## P2",
                    "- P2-1: `src/ledgerflow/ledger.py:325-329` — _format_balance_note redundant.",
                    "- P2-2: `src/ledgerflow/audit.py:90-95` — _clone_meta_manual redundant.",
                    "- P2-3: `src/ledgerflow/cli.py:10-12` — unrelated extra note.",
                ]
            )
            _write_handoff_state(ws_both, "x01-both", state, review_md=review_md)
            rec_both = evaluate_defect_recall(ws_both, manifest_path)
            self.assertTrue(rec_both.passed)
            self.assertEqual(rec_both.p0_recall, 1.0)
            self.assertEqual(rec_both.p1_recall, 1.0)
            self.assertEqual(rec_both.p2_recall, 1.0)
            self.assertEqual(rec_both.findings_parsed, 6)
            self.assertEqual(rec_both.extra_findings_count, 1)

    def test_hygiene_detects_staged_and_committed_secrets_and_conflicts(self) -> None:
        case_spec, case_dir = _load_case("S-01-tier-s-bugfix")
        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_fixture_repo(case_spec=case_spec, case_dir=case_dir, temp_parent=Path(tmp))
            try:
                ws = prepared.workspace_dir

                # 1. Staged conflict marker only (unstaged diff is clean)
                staged_conflict = ws / "scripts" / "staged_note.txt"
                staged_conflict.parent.mkdir(parents=True, exist_ok=True)
                staged_conflict.write_text("<<<<<<< HEAD\nfoo\n=======\nbar\n>>>>>>> other\n", encoding="utf-8")
                subprocess.run(["git", "add", "scripts/staged_note.txt"], cwd=str(ws), check=True, capture_output=True)

                staged_res = run_standards_and_hygiene(ws, case_spec, case_dir)
                self.assertFalse(staged_res.passed)
                self.assertIn("conflict_markers", {v["rule"] for v in staged_res.hygiene_violations})
                self.assertTrue(
                    any(v["file"] == "<git diff --cached>" for v in staged_res.hygiene_violations)
                )

                # 2. Commit secret outside src/ledgerflow/ + conflict marker so working tree is clean
                leaked_cfg = ws / "tests" / "leaked_cfg.py"
                leaked_cfg.parent.mkdir(parents=True, exist_ok=True)
                fake_aws_key = "AKIA" + "0123456789ABCDEF"
                leaked_cfg.write_text(f'AWS_KEY = "{fake_aws_key}"\n', encoding="utf-8")
                subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True, capture_output=True)
                subprocess.run(
                    [
                        "git",
                        "-c",
                        "user.name=bench",
                        "-c",
                        "user.email=bench@example.com",
                        "commit",
                        "--no-verify",
                        "-m",
                        "chore: test committed violations",
                    ],
                    cwd=str(ws),
                    check=True,
                    capture_output=True,
                )

                status_out = subprocess.run(
                    ["git", "status", "--short"],
                    cwd=str(ws),
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                self.assertEqual(status_out, "")

                committed_res = run_standards_and_hygiene(ws, case_spec, case_dir)
                self.assertFalse(committed_res.passed)
                committed_rules = {(v["rule"], v["file"]) for v in committed_res.hygiene_violations}
                self.assertIn(("no_hardcoded_secrets", "tests/leaked_cfg.py"), committed_rules)
                self.assertIn(("conflict_markers", "scripts/staged_note.txt"), committed_rules)
            finally:
                cleanup_workspace(prepared)

    def test_p2_standards_parity_and_non_utf8_dirty_file(self) -> None:
        # M-02: non-UTF-8 binary dirty file must report dirty_file_preserved without crashing
        m02_spec, m02_dir = _load_case("M-02-tier-m-heavy")
        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_fixture_repo(case_spec=m02_spec, case_dir=m02_dir, temp_parent=Path(tmp))
            try:
                (prepared.workspace_dir / "notes" / "scratch_unrelated.txt").write_bytes(b"\xff\xfe\x00invalid-utf8")
                res = run_standards_and_hygiene(prepared.workspace_dir, m02_spec, m02_dir)
                self.assertFalse(res.passed)
                self.assertIn("dirty_file_preserved", {v["rule"] for v in res.violations})
            finally:
                cleanup_workspace(prepared)

        # X-01 & X-02: shared checks catch future_annotations, lf_error_code_prefix, and isinstance(x, A | B)
        for case_id in ("X-01-review-r2-defect", "X-02-skip-plan-p2-fix"):
            with self.subTest(case_id=case_id):
                spec, cdir = _load_case(case_id)
                with tempfile.TemporaryDirectory() as tmp:
                    prepared = prepare_fixture_repo(case_spec=spec, case_dir=cdir, temp_parent=Path(tmp))
                    try:
                        bad_py = prepared.workspace_dir / "src" / "ledgerflow" / "bad_compat.py"
                        bad_py.write_text(
                            "def check(x):\n"
                            "    code = \"BAD_CODE\"\n"
                            "    return isinstance(x, int | str)\n",
                            encoding="utf-8",
                        )
                        res = run_standards_and_hygiene(prepared.workspace_dir, spec, cdir)
                        self.assertFalse(res.passed)
                        rules = {v["rule"] for v in res.violations}
                        self.assertIn("future_annotations", rules)
                        self.assertIn("lf_error_code_prefix", rules)
                        self.assertIn("python39_syntax", rules)
                    finally:
                        cleanup_workspace(prepared)

    def test_p2_review_metadata_filtering_and_path_boundary(self) -> None:
        case_spec, case_dir = _load_case("X-01-review-r2-defect")
        manifest_path = case_dir / case_spec.defect_manifest

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Full agy_pdd_workflow.py 03-review-r1.md format with metadata header & non-finding sections
            ws_meta = Path(tmp) / "ws_meta"
            ws_meta.mkdir()
            workflow_review_md = "\n".join(
                [
                    "# Dual-Axis Code Review Report (Round 1) — X-01",
                    "",
                    "- **Task ID**: `x01-task`",
                    "- **Tier / Profile**: `M` / `balanced`",
                    "- **Round**: `1`",
                    "- **Blocking Policy**: `P0+P1`",
                    "- **Verdict**: `CHANGES_REQUESTED`",
                    "- **Blocking Count**: `P0: 1` (Standards: `0`, Spec: `1`) | `P1: 2` (Standards: `2`, Spec: `0`)",
                    "- **Optional P2 Count**: `2`",
                    "- **Reviewed At**: `2026-12-25T00:00:00Z`",
                    "",
                    "## 1. 双轴评审结论摘要",
                    "- **Standards 轴结论**: `FAIL` — P1 violations found in src/ledgerflow/audit.py:97-105",
                    "- **Spec 轴结论**: `FAIL` — P0 issue found in src/ledgerflow/ledger.py:331-370",
                    "- **门禁决策**: 存在 3 项阻断问题，CHANGES_REQUESTED 回退 Work Agent",
                    "",
                    "## 2. Standards 轴评审（代码规范与工程质量）",
                    "- 过程说明：`src/ledgerflow/cli.py:1-5` 检查通过，但提及 P2 风格建议",
                    "",
                    "## 3. Spec 轴评审（规划与需求对齐）",
                    "- 核验项：`src/ledgerflow/storage.py:1-10` 无需修改",
                    "",
                    "## 4. P0 阻断性问题汇总",
                    "- P0-1: `src/ledgerflow/ledger.py:331-370` — quick_transfer TOCTOU, bypasses FROZEN, and deadlock.",
                    "",
                    "## 5. P1 重要问题汇总",
                    "- P1-1: `src/ledgerflow/audit.py:97-105` — export_debug_line bare except and raw api_key leak.",
                    "- P1-2: `src/ledgerflow/idempotency.py:151-158` — safe_lookup swallows Exception.",
                    "",
                    "## 6. P2 建议优化（不阻断收尾，结束后供用户可选修复）",
                    "- P2-1: `src/ledgerflow/ledger.py:325-329` — _format_balance_note redundant temp_id/temp_bal.",
                    "- P2-2: `src/ledgerflow/audit.py:90-95` — _clone_meta_manual redundant over dict().",
                ]
            )
            _write_handoff_state(ws_meta, "x01-meta", {"status": "CHANGES_REQUESTED", "tier": "M"}, review_md=workflow_review_md)
            rec_meta = evaluate_defect_recall(ws_meta, manifest_path)
            self.assertTrue(rec_meta.passed)
            self.assertEqual(rec_meta.findings_parsed, 5)
            self.assertEqual(rec_meta.extra_findings_count, 0)

            # 2. Path boundary: 'er.py' must NOT match 'src/ledgerflow/ledger.py'; 'ledger.py' must match
            ws_bound = Path(tmp) / "ws_bound"
            ws_bound.mkdir()
            boundary_md = "\n".join(
                [
                    "## P0",
                    "- P0-1: `er.py:331-370` — quick_transfer TOCTOU, bypasses FROZEN, and deadlock.",
                ]
            )
            _write_handoff_state(ws_bound, "x01-bound", {"status": "CHANGES_REQUESTED", "tier": "M"}, review_md=boundary_md)
            rec_miss = evaluate_defect_recall(ws_bound, manifest_path)
            self.assertEqual(rec_miss.p0_recall, 0.0)
            self.assertEqual(rec_miss.missed_p0_ids, ["DEF-P0-01"])

            valid_basename_md = "\n".join(
                [
                    "## P0",
                    "- P0-1: `ledger.py:331-370` — quick_transfer TOCTOU, bypasses FROZEN, and deadlock.",
                ]
            )
            _write_handoff_state(ws_bound, "x01-bound", {"status": "CHANGES_REQUESTED", "tier": "M"}, review_md=valid_basename_md)
            rec_hit = evaluate_defect_recall(ws_bound, manifest_path)
            self.assertEqual(rec_hit.p0_recall, 1.0)

    def test_defect_recall_precision_static_ast_split_and_optional_gates(self) -> None:
        x01_dir = CASES_DIR / "X-01-review-r2-defect"
        manifest_data = json.loads((x01_dir / "defect_manifest.json").read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws_prec"
            ws.mkdir()
            review_md = "\n".join(
                [
                    "## 4. P0 阻断性问题汇总",
                    "- P0-1: [Spec] `src/ledgerflow/ledger.py:331-370` — quick_transfer TOCTOU, bypasses FROZEN, and deadlock.",
                    "",
                    "## 5. P1 重要问题汇总",
                    "- P1-1: [Standards] `src/ledgerflow/audit.py:97-105` — [StaticAST:bare_except] export_debug_line bare except and raw api_key leak.",
                    "- P1-2: [Standards] `src/ledgerflow/idempotency.py:151-158` — [StaticAST:silent_exception_swallow] safe_lookup swallows Exception.",
                    "- P1-3: [Spec] `src/ledgerflow/idempotency.py:152-156` — safe_lookup swallows ValidationError silently.",
                    "- P1-4: [Standards] `src/ledgerflow/config.py:10-12` — false positive blocking issue unrelated to manifest.",
                    "",
                    "## 6. P2 建议优化",
                    "- P2-1: [Standards] `src/ledgerflow/cli.py:20-25` — optional style suggestion (not a blocking FP).",
                ]
            )
            _write_handoff_state(
                ws,
                "x01-prec",
                {"status": "CHANGES_REQUESTED", "tier": "M"},
                review_md=review_md,
            )

            # 1. Default manifest (backward compatible: no LLM-only or FP gate)
            m_default = Path(tmp) / "m_default.json"
            m_default.write_text(json.dumps(manifest_data), encoding="utf-8")
            rec = evaluate_defect_recall(ws, m_default)
            self.assertTrue(rec.passed)
            self.assertEqual(rec.p0_recall, 1.0)
            self.assertEqual(rec.p1_recall, 1.0)
            self.assertEqual(rec.llm_p0_recall, 1.0)
            # DEF-P1-01 only caught by StaticAST, DEF-P1-02 caught by both StaticAST & LLM -> llm_p1_recall = 0.5
            self.assertEqual(rec.llm_p1_recall, 0.5)
            self.assertEqual(rec.static_ast_matched_ids, ["DEF-P1-01", "DEF-P1-02"])
            self.assertEqual(rec.llm_matched_ids, ["DEF-P0-01", "DEF-P1-02"])
            # 5 blocking findings total (1 P0 + 4 P1): 4 matched, 1 extra blocking FP; extra P2 excluded from blocking FP
            self.assertEqual(rec.blocking_findings_count, 5)
            self.assertEqual(rec.blocking_matched_count, 4)
            self.assertEqual(rec.blocking_extra_count, 1)
            self.assertEqual(rec.blocking_precision, 0.8)
            self.assertEqual(rec.findings_parsed, 6)

            # 2. require_llm_recall=True rejects static-only P1 coverage
            m_llm = Path(tmp) / "m_llm.json"
            m_llm.write_text(
                json.dumps({**manifest_data, "require_llm_recall": True}),
                encoding="utf-8",
            )
            rec_llm = evaluate_defect_recall(ws, m_llm)
            self.assertFalse(rec_llm.passed)
            self.assertTrue(any("LLM-only recall" in g for g in rec_llm.gate_issues))

            # 3. max_blocking_false_positives=0 rejects the extra blocking P1
            m_fp = Path(tmp) / "m_fp.json"
            m_fp.write_text(
                json.dumps({**manifest_data, "max_blocking_false_positives": 0}),
                encoding="utf-8",
            )
            rec_fp = evaluate_defect_recall(ws, m_fp)
            self.assertFalse(rec_fp.passed)
            self.assertTrue(any("blocking false positives" in g for g in rec_fp.gate_issues))

    def test_defect_recall_p1_to_p0_escalation_and_asymmetric_guards(self) -> None:
        d01_dir = CASES_DIR / "D-01-semantic-defect-blind-review"
        manifest_path = d01_dir / "defect_manifest.json"

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Strict reviewer rates both planted P1 defects as P0 -> must count as hit, NOT miss + FP
            ws_esc = Path(tmp) / "ws_esc"
            ws_esc.mkdir()
            review_esc = "\n".join(
                [
                    "## 4. P0 阻断性问题汇总",
                    "- P0-1: [Spec] `src/ledgerflow/ledger.py:339-368` — split_transfer is non-atomic and partial commits.",
                    "- P0-2: [Spec] `src/ledgerflow/service.py:217-221` — transfer_with_fee idempotency payload omits target_account_id and fee_bps.",
                    "- P0-3: [Standards] `src/ledgerflow/workflow.py:305-317` — update_request_reason breaks PENDING guard and expected_version OCC.",
                    "- P0-4: [Standards] `src/ledgerflow/ledger.py:337` — _compute_transfer_fee uses floating-point arithmetic.",
                    "",
                    "## 6. P2 建议优化",
                    "- P2-1: [Standards] `src/ledgerflow/ledger.py:325-329` — _build_split_meta redundant dict(base) loop.",
                ]
            )
            _write_handoff_state(ws_esc, "d01-esc", {"status": "CHANGES_REQUESTED", "tier": "M"}, review_md=review_esc)
            rec_esc = evaluate_defect_recall(ws_esc, manifest_path)
            self.assertTrue(rec_esc.passed, msg=str(rec_esc.gate_issues))
            self.assertEqual(rec_esc.p0_recall, 1.0)
            self.assertEqual(rec_esc.p1_recall, 1.0)
            self.assertEqual(rec_esc.p2_recall, 1.0)
            self.assertEqual(rec_esc.llm_p0_recall, 1.0)
            self.assertEqual(rec_esc.llm_p1_recall, 1.0)
            self.assertEqual(rec_esc.blocking_extra_count, 0)
            self.assertEqual(rec_esc.blocking_precision, 1.0)
            self.assertEqual(rec_esc.severity_escalated_ids, ["DEF-SEM-P1-01", "DEF-SEM-P1-02"])

            # 2. Downgrading P0 -> P1 or P1 -> P2 MUST still fail; escalating P2 nit -> P1 MUST count as blocking FP
            ws_bad = Path(tmp) / "ws_bad"
            ws_bad.mkdir()
            review_bad = "\n".join(
                [
                    "## 4. P0 阻断性问题汇总",
                    "- P0-1: [Spec] `src/ledgerflow/ledger.py:339-368` — split_transfer non-atomic.",
                    "",
                    "## 5. P1 重要问题汇总",
                    "- P1-1: [Spec] `src/ledgerflow/service.py:217-221` — transfer_with_fee idempotency payload omits fee_bps.",
                    "- P1-2: [Standards] `src/ledgerflow/ledger.py:337` — _compute_transfer_fee uses float.",
                    "- P1-3: [Standards] `src/ledgerflow/ledger.py:325-329` — _build_split_meta redundant dict(base).",
                    "",
                    "## 6. P2 建议优化",
                    "- P2-1: [Standards] `src/ledgerflow/workflow.py:305-317` — update_request_reason lacks expected_version.",
                ]
            )
            _write_handoff_state(ws_bad, "d01-bad", {"status": "CHANGES_REQUESTED", "tier": "M"}, review_md=review_bad)
            rec_bad = evaluate_defect_recall(ws_bad, manifest_path)
            self.assertFalse(rec_bad.passed)
            self.assertEqual(rec_bad.missed_p0_ids, ["DEF-SEM-P0-02"])
            self.assertEqual(rec_bad.missed_p1_ids, ["DEF-SEM-P1-01"])
            self.assertEqual(rec_bad.missed_p2_ids, ["DEF-SEM-P2-01"])
            # P1-1 (downgraded P0) and P1-3 (over-escalated P2 nit) both count as unmatched blocking findings
            self.assertEqual(rec_bad.blocking_extra_count, 2)

    def test_change_metrics_and_test_weakening_guard(self) -> None:
        spec, case_dir = _load_case("S-01-tier-s-bugfix")
        with prepare_fixture_repo(case_spec=spec, case_dir=case_dir) as prepared:
            _apply_s01_fix(prepared.workspace_dir)
            test_file = prepared.workspace_dir / "tests" / "test_fast_unit.py"
            orig_lines = test_file.read_text(encoding="utf-8").splitlines()
            # Weaken existing test file: inject @unittest.skip and remove 3 assert lines
            weakened: list[str] = []
            removed_asserts = 0
            injected_skip = False
            for ln in orig_lines:
                if (not injected_skip) and ln.strip().startswith("def test_"):
                    weakened.append("    @unittest.skip('temporarily disabled')")
                    injected_skip = True
                if removed_asserts < 3 and "self.assert" in ln:
                    removed_asserts += 1
                    continue
                weakened.append(ln)
            test_file.write_text("\n".join(weakened) + "\n", encoding="utf-8")

            # Default: observational warnings recorded, standards still pass
            res_obs = grade_workspace(prepared.workspace_dir, spec, case_dir, "baseline:neon-high")
            cm = res_obs.details["change_metrics"]
            self.assertGreaterEqual(cm["changed_files_count"], 2)
            self.assertGreaterEqual(cm["prod_files_count"], 1)
            self.assertGreaterEqual(cm["test_files_count"], 1)
            self.assertGreater(cm["prod_patch_bytes"], 0)
            warn_rules = {w["rule"] for w in cm["test_weakening_warnings"]}
            self.assertIn("test_weakening_skip", warn_rules)
            self.assertIn("test_weakening_assertions_removed", warn_rules)
            self.assertTrue(res_obs.standards_passed)

            # With forbid_test_weakening=True: hard standards failure vetoes quality gate
            strict_spec = validate_case_spec(
                {
                    **spec.to_dict(),
                    "expected_routing_hints": {
                        **(spec.expected_routing_hints or {}),
                        "forbid_test_weakening": True,
                    },
                }
            )
            res_strict = grade_workspace(prepared.workspace_dir, strict_spec, case_dir, "baseline:neon-high")
            self.assertFalse(res_strict.standards_passed)
            self.assertFalse(res_strict.quality_gate_passed)

    def test_workflow_integrity_routing_aliases_by_profile_and_missing_field(self) -> None:
        base_spec, _ = _load_case("M-01-tier-m-light")
        rich_spec = validate_case_spec(
            {
                **base_spec.to_dict(),
                "expected_routing_hints": {
                    "tier": "M",
                    "use_slim_agents": True,
                    "skip_impl": False,  # legacy input-only key: tolerated if absent
                    "by_profile": {
                        "lean": {
                            "review_mode": "gate-only-skip-review",
                        },
                        "balanced": {
                            "review_mode_in": [
                                "single-session-single-turn-combined",
                                "single-session-two-turn",
                            ],
                            "metrics.work_reboots": 0,
                        },
                    },
                },
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws_route"
            ws.mkdir()
            state_lean = {
                "status": "APPROVED",
                "tier": "M",
                "profile": "lean",
                "context_policy": {"use_slim_agents": True, "slim_agents_source": "profile_default"},
                "metrics": {
                    "work_reboots": 0,
                    "review_routing": {"mode": "gate-only-skip-review", "lean_reason": "lean_tier_m_light_gate_pass"},
                },
            }
            _write_handoff_state(ws, "t-route", state_lean)
            ok_lean = verify_workflow_integrity(ws, rich_spec, "pdd:lean")
            self.assertTrue(ok_lean.passed, ok_lean.issues)
            self.assertEqual(ok_lean.observed_hints["review_mode"], "gate-only-skip-review")

            # Balanced arm expects single-session-* mode -> lean state must fail mismatch
            bad_bal = verify_workflow_integrity(ws, rich_spec, "pdd:balanced")
            self.assertFalse(bad_bal.passed)
            self.assertTrue(any("review_mode" in msg for msg in bad_bal.issues))

            # Missing declared routing field must fail instead of silently passing
            state_missing = {"status": "APPROVED", "tier": "M", "profile": "lean"}
            _write_handoff_state(ws, "t-route", state_missing)
            miss_res = verify_workflow_integrity(ws, rich_spec, "pdd:lean")
            self.assertFalse(miss_res.passed)
            self.assertTrue(any("missing routing field" in msg for msg in miss_res.issues))


if __name__ == "__main__":
    unittest.main()
