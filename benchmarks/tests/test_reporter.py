"""0-Token unit tests for benchmarks.engine.reporter (T-09)."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from benchmarks.engine.reporter import (
    ReporterError,
    _build_case_arm_entry,
    build_comparison_data,
    compare_runs,
    create_snapshot,
    render_analyze_markdown,
)
from benchmarks.engine.schema import (
    BenchmarkRunSummary,
    CaseRunRecord,
    GradeResult,
    ModelUsage,
    PhaseTiming,
    load_pricing_config,
)
from benchmarks.engine.transcript_analyzer import (
    LocalScanReport,
    LocalSessionSummary,
    PrefixAlignmentMetrics,
    RunAnalysisResult,
)

_LEAK_PATTERNS = (
    re.compile(r"/Users/"),
    re.compile(r"/home/"),
    re.compile(r"[A-Za-z]:\\Users\\", re.IGNORECASE),
    re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
)


def _sample_record(
    case_id: str,
    arm: str,
    *,
    tier: str,
    passed: bool,
    eq_std: float,
    eq_cons: float,
    eq_high: float,
    duration: float,
    calls: int = 4,
    cache_hit: float = 0.85,
    prefix_align: float = 0.92,
    reboots: int = 0,
    conv_id: str = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    model: str = "Gemini Helium (Medium)",
    first_pass: bool = True,
) -> CaseRunRecord:
    return CaseRunRecord(
        case_id=case_id,
        arm=arm,
        repeat_index=0,
        status="completed",
        duration_seconds=duration,
        conversation_id=conv_id,
        by_model={
            model: ModelUsage(
                model=model,
                input_tokens=1000,
                cache_read_tokens=5000,
                output_tokens=300,
                eff_in=1500.0,
                cold_start_in=1000,
                calls=calls,
                cache_hit_rate=cache_hit,
            )
        },
        phase_timings=[PhaseTiming(phase="Phase 1", duration_seconds=duration * 0.3, status="ok")],
        weighted_eq_tokens=eq_std,
        sensitivity_eq_tokens={
            "standard": eq_std,
            "conservative_cache": eq_cons,
            "high_output_premium": eq_high,
        },
        cache_hit_rate=cache_hit,
        prefix_alignment_rate=prefix_align,
        rounds=1,
        reboots=reboots,
        grade=GradeResult(
            case_id=case_id,
            arm=arm,
            quality_gate_passed=passed,
            failure_reasons=[] if passed else ["QUALITY_FAIL: hidden test failed at /Users/alice/repo/a.py"],
        ),
        metrics_source="transcript",
        metadata={
            "expected_tier": tier,
            "total_calls": calls,
            "total_eff_in": 1500.0,
            "total_cold_start_in": 1000,
            "first_pass_approved": first_pass,
            "note": "path /home/bob/proj and C:\\Users\\carol\\code and uuid 12345678-1234-5678-1234-567812345678",
        },
    )


class TestSnapshotAndSanitization(unittest.TestCase):
    def test_create_snapshot_zero_leak(self) -> None:
        raw_sid = "deadbeef-1111-2222-3333-444455556666"
        summary = BenchmarkRunSummary(
            run_id="run-leak-check",
            created_at="2026-12-25T10:00:00+00:00",
            plugin_version="2.1.6",
            git_commit="abc1234",
            arms=["baseline:neon-high", "pdd:balanced"],
            cases=["S-01-tier-s-bugfix"],
            repeats=1,
            records=[
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "pdd:balanced",
                    tier="S",
                    passed=False,
                    eq_std=100.0,
                    eq_cons=90.0,
                    eq_high=120.0,
                    duration=12.5,
                    conv_id=raw_sid,
                )
            ],
            aggregates={
                "note": "leak /Users/alice/secret /home/bob/x C:\\Users\\carol\\y",
                "conversation_id": raw_sid,
            },
        )
        with tempfile.TemporaryDirectory(prefix="agy-pdd-snap-") as tmp:
            snap, json_path, md_path = create_snapshot(
                summary,
                "v2.1.6-test",
                baselines_dir=Path(tmp),
            )
            self.assertTrue(snap.sanitized)
            self.assertTrue(json_path.is_file())
            self.assertTrue(md_path.is_file())

            json_text = json_path.read_text(encoding="utf-8")
            md_text = md_path.read_text(encoding="utf-8")
            for text in (json_text, md_text):
                self.assertNotIn(raw_sid, text)
                self.assertNotIn("conversation_id", text)
                for pat in _LEAK_PATTERNS:
                    self.assertIsNone(pat.search(text), f"pattern {pat.pattern} leaked in: {text}")

            parsed = json.loads(json_text)
            self.assertIs(parsed["sanitized"], True)

    def test_invalid_snapshot_name_rejected(self) -> None:
        summary = BenchmarkRunSummary(run_id="r1")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ReporterError):
                create_snapshot(summary, "../escape", baselines_dir=Path(tmp))


class TestCompareRuns(unittest.TestCase):
    def test_quality_regression_flagged_and_excluded_from_savings(self) -> None:
        before = BenchmarkRunSummary(
            run_id="before-run",
            created_at="2026-12-25T09:00:00+00:00",
            arms=["baseline:neon-high"],
            cases=["S-01-tier-s-bugfix", "M-01-tier-m-light"],
            records=[
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "baseline:neon-high",
                    tier="S",
                    passed=True,
                    eq_std=1000.0,
                    eq_cons=800.0,
                    eq_high=1400.0,
                    duration=40.0,
                    model="Gemini Neon (High)",
                ),
                _sample_record(
                    "M-01-tier-m-light",
                    "baseline:neon-high",
                    tier="M",
                    passed=True,
                    eq_std=2000.0,
                    eq_cons=1600.0,
                    eq_high=2800.0,
                    duration=80.0,
                    model="Gemini Neon (High)",
                ),
            ],
        )
        after = BenchmarkRunSummary(
            run_id="after-run",
            created_at="2026-12-25T10:00:00+00:00",
            arms=["pdd:balanced"],
            cases=["S-01-tier-s-bugfix", "M-01-tier-m-light"],
            records=[
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "pdd:balanced",
                    tier="S",
                    passed=True,
                    eq_std=500.0,
                    eq_cons=450.0,
                    eq_high=600.0,
                    duration=25.0,
                ),
                # Regressed case looks artificially cheap (100 tokens) but MUST be excluded!
                _sample_record(
                    "M-01-tier-m-light",
                    "pdd:balanced",
                    tier="M",
                    passed=False,
                    eq_std=100.0,
                    eq_cons=80.0,
                    eq_high=120.0,
                    duration=10.0,
                ),
            ],
        )

        md = compare_runs(before, after, output_format="markdown")
        self.assertIn("⚠️ QUALITY REGRESSION", md)
        self.assertIn("standard", md)
        self.assertIn("conservative_cache", md)
        self.assertIn("high_output_premium", md)
        self.assertIn("按 Tier 汇总", md)
        self.assertIn("方向一致", md)

        raw_json = compare_runs(before, after, output_format="json")
        data = json.loads(raw_json)
        self.assertTrue(data["has_quality_regression"])
        self.assertEqual(data["quality_regressions"], ["M-01-tier-m-light"])
        # Valid savings MUST only include S-01 (1000 -> 500, -50.0%), NOT M-01
        vs = data["valid_savings_summary"]
        self.assertEqual(vs["included_cases"], 1)
        self.assertEqual(vs["excluded_cases"], 1)
        self.assertEqual(vs["before_eq"], 1000.0)
        self.assertEqual(vs["after_eq"], 500.0)
        self.assertEqual(vs["delta_eq_pct"], -50.0)
        self.assertEqual(len(data["sensitivity_rows"]), 3)

    def test_compare_snapshot_vs_run_and_same_run_dual_arms_and_transcripts(self) -> None:
        combined = BenchmarkRunSummary(
            run_id="dual-arm",
            created_at="2026-12-25T10:00:00+00:00",
            arms=["baseline:neon-high", "pdd:balanced"],
            cases=["S-01-tier-s-bugfix"],
            records=[
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "baseline:neon-high",
                    tier="S",
                    passed=True,
                    eq_std=1000.0,
                    eq_cons=800.0,
                    eq_high=1400.0,
                    duration=30.0,
                ),
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "pdd:balanced",
                    tier="S",
                    passed=True,
                    eq_std=400.0,
                    eq_cons=350.0,
                    eq_high=500.0,
                    duration=18.0,
                ),
            ],
        )
        with tempfile.TemporaryDirectory(prefix="agy-pdd-cmp-") as tmp:
            tdir = Path(tmp)
            # 1. Dual arm within same summary.json
            summary_path = tdir / "summary.json"
            summary_path.write_text(json.dumps(combined.to_dict()), encoding="utf-8")
            dual_data = build_comparison_data(
                summary_path,
                summary_path,
                before_arm="baseline:neon-high",
                after_arm="pdd:balanced",
            )
            self.assertEqual(dual_data["valid_savings_summary"]["delta_eq_pct"], -60.0)

            # 2. Snapshot vs run
            _, snap_json, _ = create_snapshot(combined, "base-snap", baselines_dir=tdir)
            snap_data = build_comparison_data(
                snap_json,
                summary_path,
                before_arm="baseline:neon-high",
                after_arm="pdd:balanced",
            )
            self.assertEqual(snap_data["paired_count"], 1)
            self.assertFalse(snap_data["has_quality_regression"])

            # 3. Direct transcript.jsonl vs transcript.jsonl
            tx_a = tdir / "before.jsonl"
            tx_b = tdir / "after.jsonl"
            tx_a.write_text(
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 1,
                    "created_at": "2026-12-25T10:00:00Z",
                    "model": "Gemini Neon (High)",
                    "input_tokens": 1000,
                    "cache_read_tokens": 2000,
                    "output_tokens": 500,
                }) + "\n",
                encoding="utf-8",
            )
            tx_b.write_text(
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 1,
                    "created_at": "2026-12-25T10:00:00Z",
                    "model": "Gemini Helium (Medium)",
                    "input_tokens": 1000,
                    "cache_read_tokens": 2000,
                    "output_tokens": 500,
                }) + "\n",
                encoding="utf-8",
            )
            tx_cmp = build_comparison_data(tx_a, tx_b)
            self.assertEqual(tx_cmp["paired_count"], 1)
            self.assertLess(tx_cmp["valid_savings_summary"]["delta_eq_pct"], 0.0)

    def test_multi_arm_without_filter_pairs_by_case_arm_without_cross_match(self) -> None:
        # Insert in reverse arm order relative to sorted snapshot keys to catch ordering bugs
        run_after = BenchmarkRunSummary(
            run_id="dual-arm-after",
            created_at="2026-12-25T11:00:00+00:00",
            arms=["pdd:balanced", "baseline:neon-high"],
            cases=["S-01-tier-s-bugfix"],
            records=[
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "pdd:balanced",
                    tier="S",
                    passed=True,
                    eq_std=350.0,
                    eq_cons=300.0,
                    eq_high=450.0,
                    duration=15.0,
                ),
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "baseline:neon-high",
                    tier="S",
                    passed=True,
                    eq_std=1000.0,
                    eq_cons=800.0,
                    eq_high=1400.0,
                    duration=30.0,
                ),
            ],
        )
        run_before = BenchmarkRunSummary(
            run_id="dual-arm-before",
            created_at="2026-12-25T10:00:00+00:00",
            arms=["baseline:neon-high", "pdd:balanced"],
            cases=["S-01-tier-s-bugfix"],
            records=[
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "baseline:neon-high",
                    tier="S",
                    passed=True,
                    eq_std=1000.0,
                    eq_cons=800.0,
                    eq_high=1400.0,
                    duration=30.0,
                ),
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "pdd:balanced",
                    tier="S",
                    passed=True,
                    eq_std=500.0,
                    eq_cons=450.0,
                    eq_high=600.0,
                    duration=20.0,
                ),
            ],
        )
        with tempfile.TemporaryDirectory(prefix="agy-pdd-multi-") as tmp:
            tdir = Path(tmp)
            _, snap_json, _ = create_snapshot(run_before, "dual-base", baselines_dir=tdir)
            after_path = tdir / "summary.json"
            after_path.write_text(json.dumps(run_after.to_dict()), encoding="utf-8")

            # Both arms MUST be paired strictly by case_id::arm
            data = build_comparison_data(snap_json, after_path)
            self.assertEqual(data["paired_count"], 2)
            rows_by_id = {r["case_id"]: r for r in data["case_rows"]}
            self.assertIn("S-01-tier-s-bugfix::baseline:neon-high", rows_by_id)
            self.assertIn("S-01-tier-s-bugfix::pdd:balanced", rows_by_id)
            self.assertEqual(rows_by_id["S-01-tier-s-bugfix::baseline:neon-high"]["delta_eq"], 0.0)
            self.assertEqual(rows_by_id["S-01-tier-s-bugfix::pdd:balanced"]["delta_eq"], -150.0)

            # Multi-arm vs single-arm without filter matches only the shared arm
            single_pdd = BenchmarkRunSummary(
                run_id="single-pdd",
                arms=["pdd:balanced"],
                cases=["S-01-tier-s-bugfix"],
                records=[run_after.records[0]],
            )
            single_cmp = build_comparison_data(snap_json, single_pdd)
            self.assertEqual(single_cmp["paired_count"], 1)
            self.assertEqual(single_cmp["case_rows"][0]["case_id"], "S-01-tier-s-bugfix::pdd:balanced")
            self.assertEqual(single_cmp["case_rows"][0]["delta_eq"], -150.0)

            # Multi-arm disjoint arms without filter raises ReporterError
            other_arm = BenchmarkRunSummary(
                run_id="other-arm",
                arms=["pdd:economy"],
                cases=["S-01-tier-s-bugfix"],
                records=[
                    _sample_record(
                        "S-01-tier-s-bugfix",
                        "pdd:economy",
                        tier="S",
                        passed=True,
                        eq_std=300.0,
                        eq_cons=250.0,
                        eq_high=400.0,
                        duration=12.0,
                    )
                ],
            )
            with self.assertRaises(ReporterError):
                build_comparison_data(snap_json, other_arm)

            # Specifying only one arm filter when the other side has multiple arms raises ReporterError
            with self.assertRaises(ReporterError):
                build_comparison_data(snap_json, after_path, before_arm="baseline:neon-high")

    def test_by_model_normalized_by_repeats(self) -> None:
        pricing = load_pricing_config()
        recs_r3 = [
            _sample_record(
                "S-01-tier-s-bugfix",
                "pdd:balanced",
                tier="S",
                passed=True,
                eq_std=500.0,
                eq_cons=450.0,
                eq_high=600.0,
                duration=20.0,
                calls=4,
            )
            for _ in range(3)
        ]
        for idx, rec in enumerate(recs_r3):
            rec.repeat_index = idx

        entry_r3 = _build_case_arm_entry(recs_r3, pricing)
        bm = entry_r3["by_model"]["Gemini Helium (Medium)"]
        self.assertEqual(bm["input_tokens"], 1000)
        self.assertEqual(bm["cache_read_tokens"], 5000)
        self.assertEqual(bm["output_tokens"], 300)
        self.assertEqual(bm["eff_in"], 1500.0)
        self.assertEqual(bm["cold_start_in"], 1000)
        self.assertEqual(bm["calls"], 4)
        self.assertAlmostEqual(bm["cache_hit_rate"], round(5000 / 6000, 4))

        before_r1 = BenchmarkRunSummary(
            run_id="r1",
            arms=["baseline:neon-high"],
            cases=["S-01-tier-s-bugfix"],
            records=[
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "baseline:neon-high",
                    tier="S",
                    passed=True,
                    eq_std=1000.0,
                    eq_cons=800.0,
                    eq_high=1400.0,
                    duration=30.0,
                    calls=4,
                )
            ],
        )
        after_r3 = BenchmarkRunSummary(
            run_id="r3",
            arms=["pdd:balanced"],
            cases=["S-01-tier-s-bugfix"],
            repeats=3,
            records=recs_r3,
        )
        cmp_data = build_comparison_data(before_r1, after_r3)
        mrow = cmp_data["by_model_rows"][0]
        self.assertEqual(mrow["before_input_tokens"], mrow["after_input_tokens"])
        self.assertEqual(mrow["before_cache_read_tokens"], mrow["after_cache_read_tokens"])
        self.assertEqual(mrow["before_output_tokens"], mrow["after_output_tokens"])
        self.assertEqual(mrow["before_calls"], mrow["after_calls"])
        self.assertEqual(cmp_data["overall"]["before"]["calls"], cmp_data["overall"]["after"]["calls"])
        self.assertEqual(cmp_data["overall"]["before"]["eff_in"], cmp_data["overall"]["after"]["eff_in"])

    def test_compare_aggregates_and_renders_phase_timings(self) -> None:
        # P2-7: phase_timings aggregated across paired cases and rendered in Table 3
        before = BenchmarkRunSummary(
            run_id="b-phase",
            arms=["baseline:neon-high"],
            cases=["S-01-tier-s-bugfix", "M-01-tier-m-light"],
            records=[
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "baseline:neon-high",
                    tier="S",
                    passed=True,
                    eq_std=1000.0,
                    eq_cons=900.0,
                    eq_high=1200.0,
                    duration=10.0,
                ),
                _sample_record(
                    "M-01-tier-m-light",
                    "baseline:neon-high",
                    tier="M",
                    passed=True,
                    eq_std=2000.0,
                    eq_cons=1800.0,
                    eq_high=2400.0,
                    duration=20.0,
                ),
            ],
        )
        after = BenchmarkRunSummary(
            run_id="a-phase",
            arms=["pdd:balanced"],
            cases=["S-01-tier-s-bugfix", "M-01-tier-m-light"],
            records=[
                _sample_record(
                    "S-01-tier-s-bugfix",
                    "pdd:balanced",
                    tier="S",
                    passed=True,
                    eq_std=800.0,
                    eq_cons=700.0,
                    eq_high=1000.0,
                    duration=5.0,
                ),
                _sample_record(
                    "M-01-tier-m-light",
                    "pdd:balanced",
                    tier="M",
                    passed=True,
                    eq_std=1600.0,
                    eq_cons=1400.0,
                    eq_high=2000.0,
                    duration=10.0,
                ),
            ],
        )
        data = build_comparison_data(before, after)
        self.assertEqual(data["overall"]["before"]["phase_timings"], {"Phase 1": 9.0})
        self.assertEqual(data["overall"]["after"]["phase_timings"], {"Phase 1": 4.5})
        md = compare_runs(before, after, output_format="markdown")
        self.assertIn("| 阶段耗时：`Phase 1` (s) | 9.00 | 4.50 | -50.0% |", md)


class TestRenderAnalyzeMarkdown(unittest.TestCase):
    def test_split_by_modes(self) -> None:
        pricing = load_pricing_config()
        pdd_analysis = RunAnalysisResult(
            source="transcript",
            session_count=1,
            by_model={
                "Gemini Helium (Medium)": ModelUsage(
                    model="Gemini Helium (Medium)",
                    input_tokens=1000,
                    cache_read_tokens=4000,
                    output_tokens=200,
                    eff_in=1400.0,
                    cold_start_in=1000,
                    calls=3,
                    cache_hit_rate=0.8,
                )
            },
            total_input_tokens=1000,
            total_cache_read_tokens=4000,
            total_output_tokens=200,
            total_eff_in=1400.0,
            total_cold_start_in=1000,
            total_calls=3,
            cache_hit_rate=0.8,
            prefix_alignment=PrefixAlignmentMetrics(alignment_rate=0.95),
            duration_seconds=25.0,
            first_pass_approved=True,
            weighted_eq_tokens=2400.0,
            sensitivity_eq_tokens={
                "standard": 2400.0,
                "conservative_cache": 2800.0,
                "high_output_premium": 3000.0,
            },
        )
        report = LocalScanReport(
            scanned_count=2,
            matched_count=2,
            pdd_sessions=[
                LocalSessionSummary(
                    session_ref="s-1",
                    is_agy_pdd=True,
                    version="2.1.6",
                    tier="M",
                    profile="balanced",
                    analysis=pdd_analysis,
                )
            ],
            non_pdd_sessions=[
                LocalSessionSummary(
                    session_ref="s-2",
                    is_agy_pdd=False,
                    analysis=RunAnalysisResult(source="transcript", total_calls=1),
                )
            ],
            pdd_aggregate=pdd_analysis,
            non_pdd_aggregate=RunAnalysisResult(source="empty"),
        )
        for split in ("version", "tier", "usage"):
            md = render_analyze_markdown(report, split_by=split, pricing=pricing)
            self.assertIn("standard", md)
            self.assertIn("conservative_cache", md)
            self.assertIn("high_output_premium", md)
            self.assertIn("non-plugin", md)
        self.assertIn("agy-pdd@2.1.6", render_analyze_markdown(report, split_by="version"))
        self.assertIn("Tier M", render_analyze_markdown(report, split_by="tier"))
        self.assertIn("profile:balanced", render_analyze_markdown(report, split_by="usage"))
        self.assertNotIn("已过滤基准跑批会话", render_analyze_markdown(report, split_by="usage"))

        filtered_report = LocalScanReport(
            scanned_count=5,
            matched_count=2,
            excluded_benchmark_count=3,
            pdd_sessions=report.pdd_sessions,
            non_pdd_sessions=report.non_pdd_sessions,
            pdd_aggregate=report.pdd_aggregate,
            non_pdd_aggregate=report.non_pdd_aggregate,
        )
        md_filtered = render_analyze_markdown(filtered_report, split_by="tier")
        self.assertIn("已过滤基准跑批会话**：3", md_filtered)


if __name__ == "__main__":
    unittest.main()
