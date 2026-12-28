"""0-Token unit tests for benchmarks.engine.runner (T-08)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from benchmarks.engine.runner import (
    DEFAULT_CASES_DIR,
    DiscoveredCase,
    ExecutionOutcome,
    RunnerError,
    _cleanup_prepared,
    _slugify,
    compute_pass_at_k,
    compute_run_aggregates,
    discover_cases,
    execute_case_run,
    grade_case_run,
    load_manifest,
    parse_conversation_id,
    prepare_case_run,
    resolve_arm,
    resolve_baseline_cli_model,
    run_benchmark,
    summarize_numeric,
)
from benchmarks.engine.schema import CaseRunRecord, GradeResult, load_pricing_config

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{textwrap.dedent(body)}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _is_pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _make_synthetic_transcript(brain_dir: Path, session_id: str) -> Path:
    tx_path = brain_dir / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    tx_path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "created_at": "2026-12-25T10:00:00Z",
            "model": "Gemini Helium (Medium)",
            "input_tokens": 2000,
            "cache_read_tokens": 8000,
            "output_tokens": 400,
        },
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 2,
            "created_at": "2026-12-25T10:00:15Z",
            "model": "Gemini Helium (Medium)",
            "input_tokens": 500,
            "cache_read_tokens": 9500,
            "output_tokens": 200,
        },
    ]
    tx_path.write_text(
        "\n".join(json.dumps(e) for e in events) + "\n",
        encoding="utf-8",
    )
    return tx_path


class TestDiscoverAndArmResolution(unittest.TestCase):
    def test_discover_cases_suites_and_tiers(self) -> None:
        full = discover_cases(DEFAULT_CASES_DIR, suite="full")
        self.assertEqual(len(full), 9)

        smoke = discover_cases(DEFAULT_CASES_DIR, suite="smoke")
        self.assertEqual(
            [c.case_spec.case_id for c in smoke],
            ["M-01-tier-m-light", "S-01-tier-s-bugfix"],
        )

        core = discover_cases(DEFAULT_CASES_DIR, suite="core")
        self.assertEqual(len(core), 6)

        discriminative = discover_cases(DEFAULT_CASES_DIR, suite="discriminative")
        self.assertEqual(
            [c.case_spec.case_id for c in discriminative],
            [
                "D-01-semantic-defect-blind-review",
                "D-02-ambiguous-rootcause-disguised-risk",
                "D-03-large-repo-contract-migration",
            ],
        )

        tier_s = discover_cases(DEFAULT_CASES_DIR, tiers=["S"])
        self.assertEqual([c.case_spec.case_id for c in tier_s], ["S-01-tier-s-bugfix"])

        tier_m = discover_cases(DEFAULT_CASES_DIR, tiers=["M"])
        self.assertEqual(
            [c.case_spec.case_id for c in tier_m],
            [
                "D-01-semantic-defect-blind-review",
                "D-02-ambiguous-rootcause-disguised-risk",
                "M-01-tier-m-light",
                "M-02-tier-m-heavy",
            ],
        )

        tier_l = discover_cases(DEFAULT_CASES_DIR, tiers=["L"])
        self.assertEqual(
            [c.case_spec.case_id for c in tier_l],
            ["D-03-large-repo-contract-migration", "L-01-tier-l-arch"],
        )

        tier_x = discover_cases(DEFAULT_CASES_DIR, tiers=["X"])
        self.assertEqual(
            [c.case_spec.case_id for c in tier_x],
            ["X-01-review-r2-defect", "X-02-skip-plan-p2-fix"],
        )

        exact = discover_cases(DEFAULT_CASES_DIR, case_ids=["S-01-tier-s-bugfix"])
        self.assertEqual(len(exact), 1)

    def test_resolve_arm_and_baseline_model_override(self) -> None:
        default_base = resolve_arm("baseline")
        self.assertEqual(default_base.kind, "baseline")
        self.assertEqual(default_base.raw, "baseline:neon-high")
        self.assertEqual(default_base.model, "neon")
        self.assertEqual(default_base.effort, "high")

        overridden = resolve_arm("baseline", baseline_model="helium-medium")
        self.assertEqual(overridden.raw, "baseline:helium-medium")

        display_override = resolve_arm("baseline:neon-high", baseline_model="Gemini Neon (Low)")
        self.assertEqual(display_override.raw, "baseline:neon-low")

        pricing = load_pricing_config()
        model_id, effort = resolve_baseline_cli_model(default_base, pricing=pricing)
        self.assertEqual(model_id, "gemini-4-neon-high")
        self.assertEqual(effort, "high")

        model_id2, effort2 = resolve_baseline_cli_model(overridden, pricing=pricing)
        self.assertEqual(model_id2, "gemini-helium-medium")
        self.assertEqual(effort2, "medium")

        # P2-4: custom hyphenated model names must not emit invalid --effort
        custom_arm = resolve_arm("baseline:my-custom-model")
        custom_model, custom_effort = resolve_baseline_cli_model(custom_arm, pricing=pricing)
        self.assertEqual(custom_model, "my-custom-model")
        self.assertIsNone(custom_effort)

        custom_with_effort = resolve_arm("baseline:my-custom-high")
        cm2, ce2 = resolve_baseline_cli_model(custom_with_effort, pricing=pricing)
        self.assertEqual(cm2, "my-custom")
        self.assertEqual(ce2, "high")

    def test_slugify_and_run_benchmark_prechecks(self) -> None:
        # P2-1: reject pure dot segments and strip surrounding dots/hyphens
        for bad in (".", "..", "...", "   ", "-.-"):
            with self.assertRaises(RunnerError):
                _slugify(bad)
        self.assertEqual(_slugify("..run-01.."), "run-01")

        # P2-5: timeout_seconds <= 0 fails fast before executing cases
        for bad_timeout in (0, -5, float("nan")):
            with self.assertRaises(RunnerError):
                run_benchmark(case_ids=["S-01-tier-s-bugfix"], timeout_seconds=bad_timeout)

        # P2-1 via run_benchmark
        with self.assertRaises(RunnerError):
            run_benchmark(case_ids=["S-01-tier-s-bugfix"], run_id="..")

        # P2-3: duplicate parsed arm specs are deduplicated in order
        with tempfile.TemporaryDirectory(prefix="agy-pdd-dedup-") as tmp:
            tdir = Path(tmp)
            mock_agy = _write_executable(
                tdir / "mock_agy.py",
                """
                import json
                print(json.dumps({"conversation_id": "dup-check-1"}))
                """,
            )
            summary = run_benchmark(
                case_ids=["S-01-tier-s-bugfix"],
                arms=["baseline", "baseline:neon-high", "pdd:balanced", "pdd:balanced"],
                runs_dir=tdir / "runs",
                run_id="dedup-test",
                agy_bin=str(mock_agy),
                timeout_seconds=10,
            )
            self.assertEqual(summary.arms, ["baseline:neon-high", "pdd:balanced"])
            self.assertEqual(len(summary.records), 2)

    def test_parse_conversation_id_formats(self) -> None:
        self.assertEqual(
            parse_conversation_id(json.dumps({"conversation_id": "abc-123"})),
            "abc-123",
        )
        self.assertEqual(
            parse_conversation_id(json.dumps({"result": {"conversationId": "nested-456"}})),
            "nested-456",
        )
        ndjson = (
            '{"type":"progress","step":1}\n'
            '{"type":"done","metadata":{"session_id":"nd-789"}}\n'
        )
        self.assertEqual(parse_conversation_id(ndjson), "nd-789")
        self.assertIsNone(parse_conversation_id("not json at all"))


class TestPrepareExecuteGrade(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="agy-pdd-test-runner-")
        self.tmp_dir = Path(self._tmp.name)
        self.s01 = discover_cases(DEFAULT_CASES_DIR, case_ids=["S-01-tier-s-bugfix"])[0]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_four_arm_types_and_forced_safety_overrides(self) -> None:
        cases = [
            ("pdd:balanced", "pdd"),
            ("pdd@HEAD:economy", "pdd_ref"),
            ("pdd:balanced:override=auto_push=true;auto_cleanup=true;max_rounds=2", "pdd_override"),
            ("baseline:neon-high", "baseline"),
        ]
        for arm_str, label in cases:
            run_dir = self.tmp_dir / f"run-{label}"
            prepared = prepare_case_run(
                self.s01.case_spec,
                self.s01.case_dir,
                arm_str,
                run_dir,
                timeout_seconds=123,
                repo_root=REPO_ROOT,
            )
            try:
                self.assertTrue(prepared.manifest_path.is_file())
                reloaded = load_manifest(run_dir)
                self.assertEqual(reloaded.arm.raw, arm_str)
                self.assertIn("--print-timeout", prepared.cli_args)
                self.assertIn("123s", prepared.cli_args)

                if arm_str.startswith("pdd"):
                    self.assertNotIn("--disable-slash-commands", prepared.cli_args)
                    self.assertIs(prepared.workflow_args["auto_push"], False)
                    self.assertIs(prepared.workflow_args["auto_cleanup"], False)
                    self.assertIsNotNone(prepared.script_path)
                    self.assertTrue(prepared.script_path.is_file())
                    self.assertIn(str(prepared.script_path), prepared.prompt)
                    self.assertIn(str(prepared.workspace_dir), prepared.prompt)
                    if label == "pdd_ref":
                        self.assertEqual(prepared.script_git_ref, "HEAD")
                        self.assertIsNotNone(prepared.script_temp_dir)
                        self.assertTrue(prepared.script_temp_dir.is_dir())
                    if label == "pdd_override":
                        self.assertEqual(prepared.workflow_args["max_rounds"], 2)
                else:
                    self.assertIn("--disable-slash-commands", prepared.cli_args)
                    self.assertIn("--model", prepared.cli_args)
                    idx = prepared.cli_args.index("--model")
                    self.assertEqual(prepared.cli_args[idx + 1], "gemini-4-neon-high")
                    self.assertIn("--effort", prepared.cli_args)
                    eidx = prepared.cli_args.index("--effort")
                    self.assertEqual(prepared.cli_args[eidx + 1], "high")
                    self.assertEqual(prepared.workflow_args, {})
            finally:
                _cleanup_prepared(prepared)

    def test_mock_cli_prepare_execute_grade_roundtrip(self) -> None:
        brain_dir = self.tmp_dir / "brain"
        sid = "11111111-2222-3333-4444-555555555555"
        _make_synthetic_transcript(brain_dir, sid)

        mock_agy = _write_executable(
            self.tmp_dir / "mock_agy.py",
            f"""
            import json, os, sys
            from pathlib import Path
            # Record argv for verification
            Path({str(self.tmp_dir / "captured_args.json")!r}).write_text(
                json.dumps(sys.argv[1:]), encoding="utf-8"
            )
            ws = Path.cwd()
            hd = ws / ".handoff" / "s01-mock"
            hd.mkdir(parents=True, exist_ok=True)
            (hd / "state.json").write_text(json.dumps({{
                "task_id": "s01-mock",
                "status": "APPROVED",
                "tier": "S",
                "round": 1,
            }}), encoding="utf-8")
            print(json.dumps({{"conversation_id": {sid!r}, "status": "ok"}}))
            """,
        )

        run_dir = self.tmp_dir / "mock-run"
        prepared = prepare_case_run(
            self.s01.case_spec,
            self.s01.case_dir,
            "pdd:balanced",
            run_dir,
            timeout_seconds=30,
        )
        try:
            outcome = execute_case_run(prepared, agy_bin=str(mock_agy), timeout_seconds=10.0)
            self.assertEqual(outcome.status, "completed")
            self.assertEqual(outcome.conversation_id, sid)
            self.assertGreater(outcome.duration_seconds, 0.0)
            self.assertTrue((run_dir / "execution.json").is_file())

            captured = json.loads((self.tmp_dir / "captured_args.json").read_text(encoding="utf-8"))
            self.assertIn("-p", captured)
            self.assertIn("--output-format", captured)
            self.assertIn("json", captured)

            record = grade_case_run(prepared, outcome, brain_dir=brain_dir)
            self.assertEqual(record.conversation_id, sid)
            self.assertEqual(record.metrics_source, "transcript")
            self.assertGreater(record.weighted_eq_tokens, 0.0)
            self.assertTrue((run_dir / "result.json").is_file())
            # Unfixed fixture repo fails hidden tests -> quality gate False
            self.assertIsNotNone(record.grade)
            self.assertFalse(record.grade.quality_gate_passed)

            # Manual handoff style: reload manifest + grade without execution object
            reloaded = load_manifest(run_dir)
            manual_record = grade_case_run(
                reloaded,
                execution=None,
                conversation_id=sid,
                brain_dir=brain_dir,
            )
            self.assertEqual(manual_record.conversation_id, sid)
        finally:
            _cleanup_prepared(prepared)

    def test_timeout_kills_process_group_and_does_not_block_batch(self) -> None:
        child_pid_file = self.tmp_dir / "grandchild.pid"
        timeout_agy = _write_executable(
            self.tmp_dir / "timeout_agy.py",
            f"""
            import json, os, subprocess, sys, time
            if "hang" in " ".join(sys.argv):
                child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
                pid_path = {str(child_pid_file)!r}
                tmp_path = pid_path + ".tmp"
                with open(tmp_path, "w", encoding="utf-8") as fh:
                    fh.write(str(child.pid))
                    fh.flush()
                os.replace(tmp_path, pid_path)
                time.sleep(30)
            print(json.dumps({{"conversation_id": "ok-after-timeout"}}))
            """,
        )

        # Single timeout execution check
        run_dir = self.tmp_dir / "timeout-single"
        prepared = prepare_case_run(
            self.s01.case_spec,
            self.s01.case_dir,
            "baseline:neon-high",
            run_dir,
            timeout_seconds=10,
        )
        # Inject marker so mock triggers hang
        prepared.cli_args[-1] = "please hang now"
        try:
            start = time.monotonic()
            timeout_sec = 2.0 if os.name == "nt" else 1.0
            outcome = execute_case_run(prepared, agy_bin=str(timeout_agy), timeout_seconds=timeout_sec)
            elapsed = time.monotonic() - start
            self.assertEqual(outcome.status, "TIMEOUT")
            self.assertLess(elapsed, 8.0 if os.name == "nt" else 5.0)
            # Confirm grandchild process was terminated with process group
            self.assertTrue(
                child_pid_file.is_file(),
                "timeout_agy should have atomically written grandchild.pid before timeout",
            )
            gpid = int(child_pid_file.read_text(encoding="utf-8").strip())
            time.sleep(0.15)
            self.assertFalse(_is_pid_alive(gpid), f"grandchild pid {gpid} should have been killed")

            record = grade_case_run(prepared, outcome)
            self.assertEqual(record.status, "TIMEOUT")
            self.assertIsNotNone(record.grade)
            self.assertFalse(record.grade.quality_gate_passed)
            self.assertTrue(any("timed out" in r for r in record.grade.failure_reasons))
        finally:
            _cleanup_prepared(prepared)

        # Batch continues across subsequent cases even when one times out
        counter_file = self.tmp_dir / "counter.txt"
        batch_agy = _write_executable(
            self.tmp_dir / "batch_agy.py",
            f"""
            import json, os, time
            cf_path = {str(counter_file)!r}
            if os.path.isfile(cf_path):
                with open(cf_path, "r", encoding="utf-8") as fh:
                    n = int(fh.read().strip()) + 1
            else:
                n = 1
            tmp_path = cf_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                fh.write(str(n))
                fh.flush()
            os.replace(tmp_path, cf_path)
            if n == 1:
                time.sleep(10)
            print(json.dumps({{"conversation_id": f"batch-{{n}}"}}))
            """,
        )
        runs_dir = self.tmp_dir / "runs"
        summary = run_benchmark(
            cases_dir=DEFAULT_CASES_DIR,
            runs_dir=runs_dir,
            case_ids=["S-01-tier-s-bugfix", "X-01-review-r2-defect"],
            arms=["baseline:neon-high", "pdd:balanced"],
            repeats=1,
            timeout_seconds=1.0,
            agy_bin=str(batch_agy),
            run_id="batch-timeout-test",
        )
        # S-01 runs both arms (2); X-01 only allows pdd (1) -> total 3 records
        self.assertEqual(len(summary.records), 3)
        self.assertEqual(summary.records[0].status, "TIMEOUT")
        self.assertEqual(summary.records[1].status, "completed")
        self.assertEqual(summary.records[2].status, "completed")
        self.assertTrue((runs_dir / "batch-timeout-test" / "summary.json").is_file())

    def test_error_status_forces_quality_gate_failure(self) -> None:
        # Case 1: process never started (returncode is None)
        run_dir_launch = self.tmp_dir / "error-launch"
        prepared_launch = prepare_case_run(
            self.s01.case_spec,
            self.s01.case_dir,
            "baseline:neon-high",
            run_dir_launch,
            timeout_seconds=10,
        )
        try:
            outcome_launch = ExecutionOutcome(
                status="error",
                returncode=None,
                duration_seconds=0.01,
                error="failed to launch 'missing-agy': No such file",
            )
            with mock.patch("benchmarks.engine.runner.grade_workspace") as mock_gw:
                rec_launch = grade_case_run(prepared_launch, outcome_launch)
                mock_gw.assert_not_called()
            self.assertEqual(rec_launch.status, "error")
            self.assertIsNotNone(rec_launch.grade)
            self.assertFalse(rec_launch.grade.quality_gate_passed)
            self.assertTrue(
                any("failed to start" in r and "QUALITY_FAIL" in r for r in rec_launch.grade.failure_reasons)
            )
        finally:
            _cleanup_prepared(prepared_launch)

        # Case 2: non-zero exit code even when workspace tests pass
        run_dir_rc = self.tmp_dir / "error-rc"
        prepared_rc = prepare_case_run(
            self.s01.case_spec,
            self.s01.case_dir,
            "baseline:neon-high",
            run_dir_rc,
            timeout_seconds=10,
        )
        try:
            outcome_rc = ExecutionOutcome(
                status="error",
                returncode=2,
                duration_seconds=1.2,
                error="agy exited with rc=2: crash",
            )
            passing_grade = GradeResult(
                case_id=self.s01.case_spec.case_id,
                arm="baseline:neon-high",
                quality_gate_passed=True,
                hidden_tests_total=5,
                hidden_tests_passed=5,
                details={"kept_diagnostic": True},
            )
            with mock.patch("benchmarks.engine.runner.grade_workspace", return_value=passing_grade):
                rec_rc = grade_case_run(prepared_rc, outcome_rc)
            self.assertEqual(rec_rc.status, "error")
            self.assertIsNotNone(rec_rc.grade)
            self.assertFalse(rec_rc.grade.quality_gate_passed)
            self.assertEqual(rec_rc.grade.hidden_tests_passed, 5)
            self.assertTrue(rec_rc.grade.details.get("kept_diagnostic"))
            self.assertTrue(
                any("exited with error" in r and "QUALITY_FAIL" in r for r in rec_rc.grade.failure_reasons)
            )
        finally:
            _cleanup_prepared(prepared_rc)


class TestRepeatsAggregation(unittest.TestCase):
    def test_summarize_numeric_and_pass_at_k(self) -> None:
        stats = summarize_numeric([10.0, 20.0, 30.0, 40.0])
        self.assertEqual(stats["count"], 4)
        self.assertEqual(stats["median"], 25.0)
        self.assertEqual(stats["p25"], 17.5)
        self.assertEqual(stats["p75"], 32.5)
        self.assertEqual(stats["min"], 10.0)
        self.assertEqual(stats["max"], 40.0)

        self.assertEqual(compute_pass_at_k(3, 0, 3), 0.0)
        self.assertEqual(compute_pass_at_k(3, 1, 1), round(1 / 3, 6))
        self.assertEqual(compute_pass_at_k(3, 1, 2), round(2 / 3, 6))
        self.assertEqual(compute_pass_at_k(3, 1, 3), 1.0)
        self.assertEqual(compute_pass_at_k(3, 2, 2), 1.0)

    def test_compute_run_aggregates_repeats_3(self) -> None:
        records = [
            CaseRunRecord(
                case_id="S-01-tier-s-bugfix",
                arm="pdd:balanced",
                repeat_index=i,
                status="completed",
                duration_seconds=dur,
                weighted_eq_tokens=eq,
                sensitivity_eq_tokens={"standard": eq, "conservative_cache": eq * 0.9},
                cache_hit_rate=hit,
                grade=GradeResult(
                    case_id="S-01-tier-s-bugfix",
                    arm="pdd:balanced",
                    quality_gate_passed=passed,
                ),
                metadata={"expected_tier": "S"},
            )
            for i, (dur, eq, hit, passed) in enumerate(
                [
                    (10.0, 100.0, 0.80, False),
                    (20.0, 200.0, 0.85, True),
                    (30.0, 300.0, 0.90, True),
                ]
            )
        ]
        agg = compute_run_aggregates(records, repeats=3)
        entry = agg["by_case_arm"]["S-01-tier-s-bugfix::pdd:balanced"]
        self.assertEqual(entry["total_count"], 3)
        self.assertEqual(entry["pass_count"], 2)
        self.assertAlmostEqual(entry["pass_at_1"], round(2 / 3, 6))
        self.assertEqual(entry["pass_at_k"], 1.0)
        self.assertEqual(entry["weighted_eq_tokens"]["median"], 200.0)
        self.assertEqual(entry["weighted_eq_tokens"]["p25"], 150.0)
        self.assertEqual(entry["weighted_eq_tokens"]["p75"], 250.0)
        self.assertEqual(entry["duration_seconds"]["median"], 20.0)
        self.assertEqual(entry["cache_hit_rate"]["median"], 0.85)
        self.assertEqual(entry["sensitivity_eq_tokens"]["conservative_cache"]["median"], 180.0)

    def test_by_arm_pass_at_k_averages_per_case(self) -> None:
        # P2-2: Case A passes 3/3 (pass@3=1.0), Case B passes 0/3 (pass@3=0.0) -> mean=0.5 (not pooled 0.95)
        records = []
        for cid, flags in [("S-01-tier-s-bugfix", [True, True, True]), ("M-01-tier-m-light", [False, False, False])]:
            for idx, ok in enumerate(flags):
                records.append(
                    CaseRunRecord(
                        case_id=cid,
                        arm="pdd:balanced",
                        repeat_index=idx,
                        status="completed",
                        duration_seconds=10.0,
                        weighted_eq_tokens=100.0,
                        grade=GradeResult(case_id=cid, arm="pdd:balanced", quality_gate_passed=ok),
                        metadata={"expected_tier": cid.split("-")[0]},
                    )
                )
        agg = compute_run_aggregates(records, repeats=3)
        self.assertEqual(agg["by_case_arm"]["S-01-tier-s-bugfix::pdd:balanced"]["pass_at_k"], 1.0)
        self.assertEqual(agg["by_case_arm"]["M-01-tier-m-light::pdd:balanced"]["pass_at_k"], 0.0)
        self.assertEqual(agg["by_arm"]["pdd:balanced"]["pass_at_k"], 0.5)

    def test_lean_profile_and_pdd_wrapper_model(self) -> None:
        s01 = discover_cases(DEFAULT_CASES_DIR, case_ids=["S-01-tier-s-bugfix"])[0]
        with tempfile.TemporaryDirectory(prefix="agy-pdd-lean-wrap-") as tmp:
            tdir = Path(tmp)
            p_lean = prepare_case_run(s01.case_spec, s01.case_dir, "pdd:lean", tdir / "lean", repo_root=REPO_ROOT)
            try:
                self.assertEqual(p_lean.workflow_args["profile"], "lean")
                self.assertNotIn("wrapper_model", p_lean.workflow_args)
                self.assertNotIn("wrapper_agent", p_lean.workflow_args)
                self.assertIn("--agent", p_lean.cli_args)
                aidx = p_lean.cli_args.index("--agent")
                self.assertEqual(p_lean.cli_args[aidx + 1], "pdd-lean-launcher")
                self.assertIn("--model", p_lean.cli_args)
                idx = p_lean.cli_args.index("--model")
                self.assertEqual(p_lean.cli_args[idx + 1], "gemini-helium-low")
                self.assertIn("--effort", p_lean.cli_args)
                eidx = p_lean.cli_args.index("--effort")
                self.assertEqual(p_lean.cli_args[eidx + 1], "low")
            finally:
                _cleanup_prepared(p_lean)

            p_lean_no_wrap = prepare_case_run(
                s01.case_spec,
                s01.case_dir,
                "pdd:lean:override=wrapper_agent=none",
                tdir / "lean-nowrap",
                repo_root=REPO_ROOT,
            )
            try:
                self.assertNotIn("wrapper_agent", p_lean_no_wrap.workflow_args)
                self.assertNotIn("--agent", p_lean_no_wrap.cli_args)
            finally:
                _cleanup_prepared(p_lean_no_wrap)

            # Safety boundary: use_slim_agents=false MUST NOT auto-attach pdd-lean-launcher
            p_lean_noslim = prepare_case_run(
                s01.case_spec,
                s01.case_dir,
                "pdd:lean:override=use_slim_agents=false",
                tdir / "lean-noslim",
                repo_root=REPO_ROOT,
            )
            try:
                self.assertIs(p_lean_noslim.workflow_args["use_slim_agents"], False)
                self.assertNotIn("--agent", p_lean_noslim.cli_args)
            finally:
                _cleanup_prepared(p_lean_noslim)

            # Safety boundary: historical git_ref MUST NOT auto-attach pdd-lean-launcher
            p_hist = prepare_case_run(
                s01.case_spec,
                s01.case_dir,
                "pdd@HEAD:lean",
                tdir / "lean-hist",
                repo_root=REPO_ROOT,
            )
            try:
                self.assertNotIn("--agent", p_hist.cli_args)
            finally:
                _cleanup_prepared(p_hist)

            p_bal = prepare_case_run(s01.case_spec, s01.case_dir, "pdd:balanced", tdir / "bal", repo_root=REPO_ROOT)
            try:
                self.assertNotIn("--model", p_bal.cli_args)
                self.assertNotIn("--agent", p_bal.cli_args)
            finally:
                _cleanup_prepared(p_bal)

            p_bal_slim = prepare_case_run(
                s01.case_spec,
                s01.case_dir,
                "pdd:balanced:override=use_slim_agents=true",
                tdir / "bal-slim",
                repo_root=REPO_ROOT,
            )
            try:
                self.assertIs(p_bal_slim.workflow_args["use_slim_agents"], True)
                self.assertIn("--agent", p_bal_slim.cli_args)
                self.assertEqual(p_bal_slim.cli_args[p_bal_slim.cli_args.index("--agent") + 1], "pdd-lean-launcher")
            finally:
                _cleanup_prepared(p_bal_slim)

            p_ov = prepare_case_run(
                s01.case_spec,
                s01.case_dir,
                "pdd:balanced:override=wrapper_model=helium-low;max_rounds=2",
                tdir / "ov",
                repo_root=REPO_ROOT,
            )
            try:
                self.assertNotIn("wrapper_model", p_ov.workflow_args)
                self.assertEqual(p_ov.workflow_args["max_rounds"], 2)
                idx = p_ov.cli_args.index("--model")
                self.assertEqual(p_ov.cli_args[idx + 1], "gemini-helium-low")
            finally:
                _cleanup_prepared(p_ov)

            p_econ = prepare_case_run(
                s01.case_spec,
                s01.case_dir,
                "pdd:economy",
                tdir / "econ",
                repo_root=REPO_ROOT,
            )
            try:
                self.assertEqual(p_econ.workflow_args["profile"], "economy")
                self.assertIn("--agent", p_econ.cli_args)
                self.assertEqual(p_econ.cli_args[p_econ.cli_args.index("--agent") + 1], "pdd-lean-launcher")
                self.assertIn("--model", p_econ.cli_args)
                self.assertEqual(p_econ.cli_args[p_econ.cli_args.index("--model") + 1], "gemini-helium-low")
            finally:
                _cleanup_prepared(p_econ)

    def test_run_benchmark_parallel_workers_preserves_order_and_speedup(self) -> None:
        with self.assertRaises(RunnerError):
            run_benchmark(case_ids=["S-01-tier-s-bugfix"], workers=0)

        with tempfile.TemporaryDirectory(prefix="agy-pdd-par-") as tmp:
            tdir = Path(tmp)
            mock_agy = _write_executable(
                tdir / "mock_agy.py",
                """
                import json, time
                time.sleep(0.35)
                print(json.dumps({"conversation_id": "par-check"}))
                """,
            )
            t0 = time.monotonic()
            summary = run_benchmark(
                suite="smoke",
                arms=["baseline:neon-high", "pdd:balanced"],
                workers=4,
                runs_dir=tdir / "runs",
                run_id="par-test",
                agy_bin=str(mock_agy),
                timeout_seconds=10,
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(len(summary.records), 4)
            # Deterministic order matches cases x arms regardless of completion order
            self.assertEqual(
                [(r.case_id, r.arm) for r in summary.records],
                [
                    ("M-01-tier-m-light", "baseline:neon-high"),
                    ("M-01-tier-m-light", "pdd:balanced"),
                    ("S-01-tier-s-bugfix", "baseline:neon-high"),
                    ("S-01-tier-s-bugfix", "pdd:balanced"),
                ],
            )
            # 4 tasks x 0.35s in parallel should finish well under 4x serial time
            self.assertLess(elapsed, 15.0 if os.name == "nt" else 3.0)
            saved = json.loads((tdir / "runs" / "par-test" / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(len(saved["records"]), 4)


if __name__ == "__main__":
    unittest.main()
