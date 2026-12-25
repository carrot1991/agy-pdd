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
            shutil.copytree(REPO_ROOT / "benchmarks" / "fixture_repo", ws)
            summary = run_hidden_tests(ws, case_dir / case_spec.hidden_tests_dir)
            self.assertFalse(summary.passed)
            self.assertEqual(summary.total, 2)
            self.assertEqual(list(ws.rglob("__pycache__")), [])
            self.assertEqual(list(ws.rglob("test_hidden.py")), [])


if __name__ == "__main__":
    unittest.main()
