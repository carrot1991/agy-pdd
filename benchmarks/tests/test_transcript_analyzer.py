"""Unit tests for benchmarks.engine.transcript_analyzer (Ticket T-04)."""

from __future__ import annotations

import ast
import getpass
import importlib.util
import json
import os
import re
import stat
import sys
import sysconfig
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from pathlib import Path

from benchmarks import engine
from benchmarks.engine.schema import ModelUsage, load_pricing_config
from benchmarks.engine.transcript_analyzer import (
    LocalScanReport,
    PrefixAlignmentMetrics,
    RunAnalysisResult,
    analyze_run,
    calculate_weighted_eq_tokens,
    collect_run_session_ids,
    compute_prefix_alignment,
    resolve_brain_dir,
    sanitize_payload,
    sanitize_text,
    scan_local_transcripts,
)


def _write_transcript(brain_root: Path, session_id: str, lines: list[object]) -> Path:
    tx_path = brain_root / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    tx_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = [
        line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)
        for line in lines
    ]
    tx_path.write_text("\n".join(rendered) + "\n", encoding="utf-8")
    return tx_path


def _planner_event(
    step_index: int,
    ts: str,
    model: str,
    inp: int,
    cache: int,
    out: int,
    *,
    content: str = "",
    thinking: str = "",
    tool_calls: list[dict] | None = None,
) -> dict:
    event: dict = {
        "type": "PLANNER_RESPONSE",
        "step_index": step_index,
        "created_at": ts,
        "model": model,
        "input_tokens": inp,
        "cache_read_tokens": cache,
        "output_tokens": out,
    }
    if content:
        event["content"] = content
    if thinking:
        event["thinking"] = thinking
    if tool_calls is not None:
        event["tool_calls"] = tool_calls
    return event


class TranscriptAnalyzerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.brain = Path(self._tmp.name) / "brain"
        self.brain.mkdir(parents=True, exist_ok=True)
        self.pricing = load_pricing_config()

    def tearDown(self) -> None:
        # Restore permissions for any chmod 000 files before cleanup.
        for path in self.brain.rglob("*"):
            try:
                mode = path.stat().st_mode
                if not (mode & stat.S_IRUSR) or not (mode & stat.S_IWUSR):
                    path.chmod(mode | stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass
        self._tmp.cleanup()

    def test_resolve_brain_dir_precedence(self) -> None:
        explicit = self.brain / "custom"
        self.assertEqual(resolve_brain_dir(explicit), explicit)

        app_dir = Path(self._tmp.name) / "agy_data"
        with mock.patch.dict(
            os.environ,
            {"AGY_APP_DATA_DIR": str(app_dir), "ANTIGRAVITY_APP_DATA_DIR": "/ignored"},
            clear=False,
        ):
            self.assertEqual(resolve_brain_dir(), app_dir / "brain")

        alt_dir = Path(self._tmp.name) / "alt_data"
        with mock.patch.dict(
            os.environ,
            {"AGY_APP_DATA_DIR": "", "ANTIGRAVITY_APP_DATA_DIR": str(alt_dir)},
            clear=False,
        ):
            self.assertEqual(resolve_brain_dir(), alt_dir / "brain")

    def test_collect_run_session_ids_recursive_and_cycle_safe(self) -> None:
        _write_transcript(
            self.brain,
            "parent-1",
            [
                _planner_event(
                    1,
                    "2026-12-25T10:00:00Z",
                    "Gemini Neon (High)",
                    1000,
                    0,
                    100,
                    tool_calls=[
                        {
                            "name": "invoke_subagent",
                            "result": {"conversationId": "child-1"},
                        },
                        {
                            "name": "run_workflow",
                            "result": 'started {"conversation_id": "child-2"}',
                        },
                    ],
                )
            ],
        )
        _write_transcript(
            self.brain,
            "child-1",
            [
                _planner_event(
                    1,
                    "2026-12-25T10:00:10Z",
                    "Gemini Helium (High)",
                    500,
                    0,
                    50,
                    tool_calls=[
                        {"name": "invoke_subagent", "result": {"conversationId": "grand-1"}},
                        {"name": "invoke_subagent", "result": {"conversationId": "parent-1"}},
                    ],
                )
            ],
        )
        _write_transcript(
            self.brain,
            "grand-1",
            [
                _planner_event(
                    1,
                    "2026-12-25T10:00:20Z",
                    "Gemini Helium (High)",
                    200,
                    0,
                    20,
                    tool_calls=[
                        {"name": "invoke_subagent", "result": {"conversationId": "too-deep-1"}},
                    ],
                )
            ],
        )
        state = {
            "sessions": {
                "planner": "parent-1",
                "bad_slash": "a/b",
                "bad_backslash": "a\\b",
                "bad_dotdot": "../escape",
                "extras": ["extra-1", "../bad"],
            }
        }
        collected = collect_run_session_ids(state=state, brain_dir=self.brain, max_depth=2)
        self.assertEqual(collected, ["parent-1", "extra-1", "child-1", "child-2", "grand-1"])
        self.assertNotIn("too-deep-1", collected)

    def test_collect_run_session_ids_strict_whitelist_prevents_resume_pollution(self) -> None:
        _write_transcript(
            self.brain,
            "hist-0",
            [_planner_event(1, "2026-12-24T08:00:00Z", "Gemini Neon (High)", 99999, 0, 9999)],
        )
        _write_transcript(
            self.brain,
            "run-1",
            [
                _planner_event(
                    1,
                    "2026-12-25T10:00:00Z",
                    "Gemini Neon (High)",
                    1000,
                    0,
                    100,
                    tool_calls=[{"name": "invoke_subagent", "result": {"conversationId": "hist-0"}}],
                )
            ],
        )
        state = {
            "sessions": {"old": "hist-0", "curr": "run-1"},
            "run_session_ids": ["run-1", "../evil", "a/b", "run-1"],
        }
        self.assertEqual(collect_run_session_ids(state=state, brain_dir=self.brain), ["run-1"])
        self.assertEqual(
            collect_run_session_ids(
                conversation_id="hist-0",
                state=state,
                run_session_ids=["run-2"],
                brain_dir=self.brain,
            ),
            ["run-2"],
        )
        self.assertEqual(
            collect_run_session_ids(state=state, run_session_ids=[], brain_dir=self.brain),
            [],
        )

    def test_prefix_alignment_rules_and_partition_invariant(self) -> None:
        events = {
            "s1": [
                # Out-of-order step_index to verify sorting.
                _planner_event(2, "2026-12-25T10:00:30Z", "Gemini Neon (High)", 1000, 19000, 100),  # ratio=19000/20000=0.95 (aligned)
                _planner_event(1, "2026-12-25T10:00:00Z", "Gemini Neon (High)", 20000, 0, 100),
                _planner_event(3, "2026-12-25T10:01:00Z", "Gemini Neon (High)", 10000, 10000, 100),  # ratio=10000/20000=0.50 (partial)
                _planner_event(4, "2026-12-25T10:01:30Z", "Gemini Neon (High)", 20000, 0, 100),  # ratio=0/20000=0.00 (zero)
                # Cross-model pair (excluded)
                _planner_event(5, "2026-12-25T10:01:40Z", "Gemini Helium (High)", 20000, 0, 100),
                # Gap > 60s (excluded)
                _planner_event(6, "2026-12-25T10:03:00Z", "Gemini Helium (High)", 15000, 5000, 100),
                # Isolate <10k test case with a CHECKPOINT so 6->7 does not pair
                {"type": "CHECKPOINT", "step_index": 7, "created_at": "2026-12-25T10:03:05Z"},
                # Previous ctx < 10k (excluded)
                _planner_event(8, "2026-12-25T10:03:10Z", "Gemini Helium (High)", 5000, 0, 50),
                _planner_event(9, "2026-12-25T10:03:20Z", "Gemini Helium (High)", 15000, 0, 50),
                # CHECKPOINT breaks continuity (excluded)
                {"type": "CHECKPOINT", "step_index": 10, "created_at": "2026-12-25T10:03:25Z"},
                _planner_event(11, "2026-12-25T10:03:30Z", "Gemini Helium (High)", 12000, 0, 50),
                # Negative dt (excluded)
                _planner_event(12, "2026-12-25T10:03:20Z", "Gemini Helium (High)", 12000, 0, 50),
            ]
        }
        pa = compute_prefix_alignment(events)
        self.assertEqual(pa.eligible_pairs, 3)
        self.assertEqual(pa.total_prev_ctx, 60000)
        self.assertEqual(pa.total_cache_read, 29000)
        self.assertEqual(pa.alignment_rate, round(29000 / 60000, 4))
        self.assertEqual(pa.partial_break_count, 1)
        self.assertEqual(pa.partial_break_rate, round(1 / 3, 4))
        self.assertEqual(pa.zero_break_count, 1)
        self.assertEqual(pa.zero_break_rate, round(1 / 3, 4))
        aligned_count = pa.eligible_pairs - pa.partial_break_count - pa.zero_break_count
        self.assertEqual(aligned_count + pa.partial_break_count + pa.zero_break_count, pa.eligible_pairs)

        empty_pa = compute_prefix_alignment({"s_empty": []})
        self.assertEqual(empty_pa, PrefixAlignmentMetrics())
        self.assertIsNone(empty_pa.alignment_rate)

    def test_checkpoint_without_step_index_breaks_continuity_across_scales(self) -> None:
        # Scenario A: line numbers (50, 51, 52) much larger than step_index (5, 6)
        tx_high_order = _write_transcript(
            self.brain,
            "ckpt-scale-a",
            [
                *[
                    {"type": "TOOL_OUTPUT", "content": f"pad {i}"}
                    for i in range(50)
                ],
                _planner_event(5, "2026-12-25T10:00:00Z", "Gemini Neon (High)", 20000, 0, 100),
                # CHECKPOINT omits step_index at line 51
                {"type": "CHECKPOINT", "created_at": "2026-12-25T10:00:10Z"},
                _planner_event(6, "2026-12-25T10:00:20Z", "Gemini Neon (High)", 1000, 19000, 100),
            ],
        )
        # Scenario B: line numbers (0, 1, 2) much smaller than step_index (10, 11)
        tx_low_order = _write_transcript(
            self.brain,
            "ckpt-scale-b",
            [
                _planner_event(10, "2026-12-25T10:01:00Z", "Gemini Neon (High)", 18000, 0, 100),
                # CHECKPOINT omits step_index at line 1
                {"type": "CHECKPOINT", "created_at": "2026-12-25T10:01:10Z"},
                _planner_event(11, "2026-12-25T10:01:20Z", "Gemini Neon (High)", 1000, 17000, 100),
            ],
        )
        self.assertTrue(tx_high_order.is_file() and tx_low_order.is_file())

        res_a = analyze_run(conversation_id="ckpt-scale-a", brain_dir=self.brain, pricing=self.pricing)
        self.assertEqual(res_a.prefix_alignment.eligible_pairs, 0)
        self.assertIsNone(res_a.prefix_alignment.alignment_rate)
        self.assertEqual(res_a.total_cold_start_in, 20000)

        res_b = analyze_run(conversation_id="ckpt-scale-b", brain_dir=self.brain, pricing=self.pricing)
        self.assertEqual(res_b.prefix_alignment.eligible_pairs, 0)
        self.assertIsNone(res_b.prefix_alignment.alignment_rate)
        self.assertEqual(res_b.total_cold_start_in, 18000)

        # Direct call without _order field preserves caller order when step_index is absent
        pa_direct = compute_prefix_alignment(
            {
                "s_direct": [
                    _planner_event(10, "2026-12-25T10:02:00Z", "Gemini Neon (High)", 20000, 0, 100),
                    {"type": "CHECKPOINT", "created_at": "2026-12-25T10:02:05Z"},
                    _planner_event(11, "2026-12-25T10:02:10Z", "Gemini Neon (High)", 1000, 19000, 100),
                ]
            }
        )
        self.assertEqual(pa_direct.eligible_pairs, 0)

        # Boolean step_index is rejected and must not be sorted as int 1
        pa_bool = compute_prefix_alignment(
            {
                "s_bool": [
                    _planner_event(10, "2026-12-25T10:03:00Z", "Gemini Neon (High)", 20000, 0, 100),
                    {"type": "CHECKPOINT", "step_index": True, "created_at": "2026-12-25T10:03:05Z"},
                    _planner_event(11, "2026-12-25T10:03:10Z", "Gemini Neon (High)", 1000, 19000, 100),
                ]
            }
        )
        self.assertEqual(pa_bool.eligible_pairs, 0)

    def test_analyze_run_multimodel_hand_verified_metrics(self) -> None:
        # Parent session: Neon (2 turns)
        _write_transcript(
            self.brain,
            "sess-parent",
            [
                _planner_event(
                    1,
                    "2026-12-25T10:00:00Z",
                    "Gemini Neon (High)",
                    5000,
                    0,
                    500,
                    content="def secret_source_code(): return '/Users/alice/private/key.pem'",
                    thinking="Internal thought referencing /home/bob/secret",
                    tool_calls=[
                        {"name": "invoke_subagent", "result": {"conversationId": "sess-child"}}
                    ],
                ),
                _planner_event(
                    2,
                    "2026-12-25T10:00:40Z",
                    "Gemini Neon (High)",
                    0,
                    20000,
                    500,
                    content=(
                        "FINAL_SUMMARY: task_id=t-04, tier=M, profile=standard, "
                        "review_mode=dual-session-parallel, verdict=APPROVED, "
                        "p0_count=0, p1_count=0, p2_count=0, work_reboots=1, review_reboots=0"
                    ),
                ),
            ],
        )
        # Child session: Helium (2 turns, eligible prefix alignment pair)
        _write_transcript(
            self.brain,
            "sess-child",
            [
                _planner_event(1, "2026-12-25T10:01:00Z", "Gemini Helium (High)", 10000, 0, 1000),
                _planner_event(2, "2026-12-25T10:01:30Z", "Gemini Helium (High)", 0, 90000, 1000),
            ],
        )
        # Historical session that must be ignored via run_session_ids
        _write_transcript(
            self.brain,
            "sess-old",
            [_planner_event(1, "2026-12-24T00:00:00Z", "Gemini Neon (High)", 50000, 0, 5000)],
        )

        state = {
            "task_id": "t-04",
            "plugin_version": "2.4.0",
            "tier": "M",
            "profile": "standard",
            "rounds": 1,
            "sessions": {"old": "sess-old", "main": "sess-parent", "work": "sess-child"},
            "run_session_ids": ["sess-parent", "sess-child"],
            "metrics": {
                "work_reboots": 1,
                "review_reboots": 2,
                "prefix_cache_decisions": [
                    {"stage": "work", "action": "ttl_expired_reboot", "reason": "ttl expired"}
                ],
                "phases": {
                    "scouts": {"duration_seconds": 12.5, "status": "ok"},
                    "planner": {"duration_seconds": 20.0, "status": "ok"},
                    "implementer": {"duration_seconds": 40.5, "status": "ok"},
                    "gate": {"duration_seconds": 5.0, "status": "ok"},
                    "standards_reviewer": {"duration_seconds": 10.0, "status": "ok"},
                    "spec_reviewer": {"duration_seconds": 15.0, "status": "failed"},
                    "committer": {"duration_seconds": 3.0, "status": "ok"},
                    "finalize": {"duration_seconds": 2.0, "status": "ok"},
                },
            },
        }
        result = analyze_run(state=state, brain_dir=self.brain, pricing=self.pricing)
        self.assertEqual(result.source, "transcript")
        self.assertEqual(result.session_count, 2)
        self.assertEqual(result.duration_seconds, 90.0)
        self.assertEqual(result.total_calls, 4)
        self.assertEqual(result.total_cold_start_in, 15000)

        helium = result.by_model["Gemini Helium (High)"]
        self.assertEqual(helium.input_tokens, 10000)
        self.assertEqual(helium.cache_read_tokens, 90000)
        self.assertEqual(helium.output_tokens, 2000)
        self.assertEqual(helium.eff_in, 19000.0)
        self.assertEqual(helium.cold_start_in, 10000)
        self.assertEqual(helium.calls, 2)
        self.assertEqual(helium.cache_hit_rate, 0.9)

        neon = result.by_model["Gemini Neon (High)"]
        self.assertEqual(neon.input_tokens, 5000)
        self.assertEqual(neon.cache_read_tokens, 20000)
        self.assertEqual(neon.output_tokens, 1000)
        self.assertEqual(neon.eff_in, 7000.0)
        self.assertEqual(neon.cold_start_in, 5000)
        self.assertEqual(neon.calls, 2)
        self.assertEqual(neon.cache_hit_rate, 0.8)

        self.assertEqual(result.total_input_tokens, 15000)
        self.assertEqual(result.total_cache_read_tokens, 110000)
        self.assertEqual(result.total_output_tokens, 3000)
        self.assertEqual(result.total_eff_in, 26000.0)
        self.assertEqual(result.cache_hit_rate, round(110000 / 125000, 4))

        # Only Helium's pair qualifies (prev_ctx = 10000 >= 10000, dt=30s).
        self.assertEqual(result.prefix_alignment.eligible_pairs, 1)
        self.assertEqual(result.prefix_alignment.total_prev_ctx, 10000)
        self.assertEqual(result.prefix_alignment.total_cache_read, 90000)
        self.assertEqual(result.prefix_alignment.alignment_rate, 9.0)

        # Hand-verified sensitivity profiles:
        # standard: Helium=(10000+9000+10000)*1=29000, Neon=(5000+2000+5000)*3=36000 -> 65000.0
        # conservative_cache: Helium=(10000+22500+8000)*1=40500, Neon=(5000+5000+4000)*2=28000 -> 68500.0
        # high_output_premium: Helium=(10000+9000+16000)*1=35000, Neon=(5000+2000+8000)*4=60000 -> 95000.0
        self.assertEqual(result.weighted_eq_tokens, 65000.0)
        self.assertEqual(
            result.sensitivity_eq_tokens,
            {
                "standard": 65000.0,
                "conservative_cache": 68500.0,
                "high_output_premium": 95000.0,
            },
        )

        # Phase timings mapped to canonical phases in order
        phase_map = {pt.phase: (pt.duration_seconds, pt.status) for pt in result.phase_timings}
        self.assertEqual(
            [pt.phase for pt in result.phase_timings],
            ["Phase 1", "Phase 2-3", "Phase 3.5", "Phase 4", "Phase 5", "Phase 6"],
        )
        self.assertEqual(phase_map["Phase 1"], (32.5, "ok"))
        self.assertEqual(phase_map["Phase 2-3"], (40.5, "ok"))
        self.assertEqual(phase_map["Phase 3.5"], (5.0, "ok"))
        self.assertEqual(phase_map["Phase 4"], (25.0, "failed"))
        self.assertEqual(phase_map["Phase 5"], (3.0, "ok"))
        self.assertEqual(phase_map["Phase 6"], (2.0, "ok"))

        self.assertEqual(result.rounds, 1)
        self.assertTrue(result.first_pass_approved)
        self.assertEqual(result.reboots, 3)
        self.assertEqual(result.ttl_expirations, 1)
        self.assertEqual(
            result.workflow_meta,
            {
                "is_agy_pdd": True,
                "version": "2.4.0",
                "tier": "M",
                "profile": "standard",
                "review_mode": "dual-session-parallel",
                "verdict": "APPROVED",
            },
        )
        self._assert_sanitized(result.to_dict(), extra_forbidden=("secret_source_code", "key.pem"))

    def test_state_fallback_and_empty_graceful_degradation(self) -> None:
        state_path = Path(self._tmp.name) / "state.json"
        state = {
            "task_id": "t-fb",
            "tier": "S",
            "profile": "economy",
            "rounds": 2,
            "final_review": {"verdict": "APPROVED"},
            "sessions": {"main": "missing-session"},
            "metrics": {
                "total_duration_seconds": 42.5,
                "calls": 7,
                "cold_start_in": 3000,
                "work_reboots": 1,
                "review_reboots": 1,
                "phases": {
                    "implementer": {"duration_seconds": 30.0, "status": "ok"},
                    "reviewer": {"duration_seconds": 12.5, "status": "ok"},
                },
                "by_model": {
                    "Gemini Helium (Medium)": {
                        "input_tokens": 4000,
                        "cache_read_tokens": 16000,
                        "output_tokens": 1000,
                    }
                },
            },
        }
        state_path.write_text(json.dumps(state), encoding="utf-8")

        res = analyze_run(state_path=state_path, brain_dir=self.brain, pricing=self.pricing)
        self.assertEqual(res.source, "state_fallback")
        self.assertEqual(res.duration_seconds, 42.5)
        self.assertEqual(res.total_calls, 7)
        self.assertEqual(res.total_cold_start_in, 3000)
        self.assertEqual(res.total_eff_in, 5600.0)
        self.assertEqual(res.cache_hit_rate, 0.8)
        self.assertEqual(res.rounds, 2)
        self.assertFalse(res.first_pass_approved)
        self.assertEqual(res.reboots, 2)
        self.assertIsNone(res.prefix_alignment.alignment_rate)
        self.assertTrue(any("state.json" in w for w in res.warnings))

        empty = analyze_run(conversation_id="nope", brain_dir=self.brain, pricing=self.pricing)
        self.assertEqual(empty.source, "empty")
        self.assertEqual(empty.total_calls, 0)
        self.assertEqual(empty.weighted_eq_tokens, 0.0)

    def test_scan_local_transcripts_windows_grouping_and_skipped_files(self) -> None:
        now = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)
        # 1. Recent agy-pdd session (today, 1h ago)
        _write_transcript(
            self.brain,
            "pdd-recent",
            [
                _planner_event(
                    1,
                    (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
                    "Gemini Neon (High)",
                    2000,
                    0,
                    200,
                    content="plugin_version=2.5.1\nsecret_code_line = '/Users/charlie/repo/app.py'",
                ),
                _planner_event(
                    2,
                    (now - timedelta(minutes=59, seconds=30)).isoformat().replace("+00:00", "Z"),
                    "Gemini Neon (High)",
                    1000,
                    1900,
                    200,
                    content=(
                        "FINAL_SUMMARY: task_id=t-09, tier=L, profile=quality, "
                        "review_mode=dual-session-parallel, verdict=APPROVED, "
                        "work_reboots=0, review_reboots=1"
                    ),
                ),
            ],
        )
        # 2. Recent non-pdd session (today, 2h ago)
        _write_transcript(
            self.brain,
            "plain-recent",
            [
                _planner_event(
                    1,
                    (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (High)",
                    1500,
                    0,
                    300,
                    content="normal chat mentioning C:\\Users\\dave\\notes.txt",
                )
            ],
        )
        # 3. Older non-pdd session (10 days ago)
        _write_transcript(
            self.brain,
            "plain-old",
            [
                _planner_event(
                    1,
                    (now - timedelta(days=10)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (High)",
                    500,
                    0,
                    100,
                )
            ],
        )
        # 4. Corrupt JSONL
        _write_transcript(self.brain, "corrupt-sess", ["not json {{{", "also bad"])
        # 5. Truncated single-line JSONL
        _write_transcript(self.brain, "truncated-sess", ['{"type": "PLANNER_RESPONSE", "input_t'])
        # 6. Unreadable (chmod 000) JSONL
        unreadable = _write_transcript(
            self.brain,
            "perm-denied",
            [_planner_event(1, now.isoformat(), "Gemini Helium (High)", 100, 0, 10)],
        )
        unreadable.chmod(0)

        # Full scan (check skip handling on chmod 000 when platform actually blocks reads)
        expect_perm_skip = False
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            try:
                with open(unreadable, "r", encoding="utf-8"):
                    expect_perm_skip = False
            except PermissionError:
                expect_perm_skip = True
        report = scan_local_transcripts(brain_dir=self.brain, pricing=self.pricing, now=now)
        self.assertEqual(report.scanned_count, 6)
        expected_skips = 3 if expect_perm_skip else 2
        self.assertEqual(len(report.skipped_files), expected_skips)
        self.assertEqual(len(report.pdd_sessions), 1)
        self.assertEqual(report.pdd_sessions[0].version, "2.5.1")
        self.assertEqual(report.pdd_sessions[0].tier, "L")
        self.assertEqual(report.pdd_sessions[0].profile, "quality")
        self.assertEqual(report.pdd_sessions[0].review_mode, "dual-session-parallel")
        self.assertEqual(report.pdd_sessions[0].verdict, "APPROVED")
        self.assertEqual(report.pdd_aggregate.session_count, 1)
        self.assertEqual(report.non_pdd_aggregate.session_count, 2 if expect_perm_skip else 3)

        # Relative window: 7d
        report_7d = scan_local_transcripts(
            brain_dir=self.brain, since="7d", pricing=self.pricing, now=now
        )
        self.assertEqual(len(report_7d.pdd_sessions), 1)
        self.assertEqual(len(report_7d.non_pdd_sessions), 1 if expect_perm_skip else 2)

        # Relative window: 24h & today
        report_24h = scan_local_transcripts(
            brain_dir=self.brain, since="24h", pricing=self.pricing, now=now
        )
        self.assertEqual(report_24h.matched_count, 2 if expect_perm_skip else 3)
        report_today = scan_local_transcripts(
            brain_dir=self.brain, since="today", until="today", pricing=self.pricing, now=now
        )
        self.assertEqual(report_today.matched_count, 2 if expect_perm_skip else 3)

        # ISO since/until
        iso_since = (now - timedelta(hours=1, minutes=30)).isoformat()
        iso_until = (now - timedelta(minutes=30)).isoformat()
        report_iso = scan_local_transcripts(
            brain_dir=self.brain,
            since=iso_since,
            until=iso_until,
            pricing=self.pricing,
            now=now,
        )
        self.assertEqual(report_iso.matched_count, 1)
        self.assertEqual(report_iso.pdd_sessions[0].is_agy_pdd, True)

        # recent=1 truncation
        report_recent = scan_local_transcripts(
            brain_dir=self.brain, recent=1, pricing=self.pricing, now=now
        )
        self.assertEqual(report_recent.matched_count, 1)
        recent_sessions = (
            report_recent.pdd_sessions
            if expect_perm_skip
            else report_recent.non_pdd_sessions
        )
        self.assertEqual(len(recent_sessions), 1)
        self.assertTrue(recent_sessions[0].session_ref.startswith("sess-"))

        self._assert_sanitized(
            report.to_dict(),
            extra_forbidden=("secret_code_line", "pdd-recent", "plain-recent", "corrupt-sess"),
        )

    def test_calculate_weighted_eq_tokens_direct_and_unknown(self) -> None:
        by_model = {
            "0-token-gate": ModelUsage(model="0-token-gate", input_tokens=9999, cache_read_tokens=0, output_tokens=999),
            "mystery-model-xyz": ModelUsage(model="mystery-model-xyz", input_tokens=1000, cache_read_tokens=0, output_tokens=200),
        }
        default_val, sens = calculate_weighted_eq_tokens(by_model, pricing=self.pricing)
        # unknown multiplier = 1.5 across all profiles
        # standard: (1000*1 + 200*5)*1.5 = 3000.0
        # conservative_cache: (1000*1 + 200*4)*1.5 = 2700.0
        # high_output_premium: (1000*1 + 200*8)*1.5 = 3900.0
        self.assertEqual(default_val, 3000.0)
        self.assertEqual(
            sens,
            {
                "standard": 3000.0,
                "conservative_cache": 2700.0,
                "high_output_premium": 3900.0,
            },
        )

    def test_sanitize_helpers(self) -> None:
        current_user = getpass.getuser()
        sample = {
            "msg": f"open /Users/{current_user}/secret/file.py and /home/alice/x and C:\\Users\\bob\\k.txt",
            "user": f"owned by {current_user}",
        }
        cleaned = sanitize_payload(sample)
        self._assert_sanitized(cleaned)
        self.assertEqual(sanitize_text("clean-metric-ok"), "clean-metric-ok")

    def test_to_dict_preserves_schema_keys_and_enums_on_username_collision(self) -> None:
        from benchmarks.engine.schema import PhaseTiming
        from benchmarks.engine.transcript_analyzer import (
            LocalScanReport,
            LocalSessionSummary,
            RunAnalysisResult,
        )

        for colliding_user in ("standard", "ok"):
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "USER": colliding_user,
                        "USERNAME": colliding_user,
                        "LOGNAME": colliding_user,
                    },
                    clear=False,
                ),
                mock.patch("getpass.getuser", return_value=colliding_user),
            ):
                analysis = RunAnalysisResult(
                    source="transcript",
                    session_count=1,
                    by_model={
                        "Gemini Neon (High)": ModelUsage(
                            model="Gemini Neon (High)",
                            input_tokens=1000,
                            cache_read_tokens=500,
                            output_tokens=200,
                            eff_in=1050.0,
                            cold_start_in=1000,
                            calls=1,
                            cache_hit_rate=0.3333,
                        ),
                        f"/Users/{colliding_user}/local-model": ModelUsage(
                            model=f"/Users/{colliding_user}/local-model",
                            input_tokens=100,
                            cache_read_tokens=0,
                            output_tokens=50,
                            eff_in=100.0,
                            cold_start_in=100,
                            calls=1,
                            cache_hit_rate=0.0,
                        ),
                    },
                    phase_timings=[
                        PhaseTiming(phase="Phase 1", duration_seconds=12.5, status="ok"),
                        PhaseTiming(
                            phase=f"custom /home/{colliding_user}/step",
                            duration_seconds=3.0,
                            status=f"err_{colliding_user}",
                        ),
                    ],
                    sensitivity_eq_tokens={
                        "standard": 1234.0,
                        "conservative_cache": 1100.0,
                        "high_output_premium": 1500.0,
                    },
                    workflow_meta={
                        "is_agy_pdd": True,
                        "version": "2.5.1",
                        "tier": "L",
                        "profile": "quality",
                        "verdict": "ok",
                        "note": f"owned by {colliding_user} at /Users/{colliding_user}/repo/a.py",
                    },
                    warnings=[
                        f"failed to load /Users/{colliding_user}/file.jsonl for {colliding_user}"
                    ],
                )
                summary = LocalSessionSummary(
                    session_ref="sess-0123456789",
                    started_at="2026-12-25T10:00:00+00:00",
                    ended_at="2026-12-25T10:01:00+00:00",
                    is_agy_pdd=True,
                    version="2.5.1",
                    tier="L",
                    profile="quality",
                    review_mode="dual-session-parallel",
                    verdict="ok",
                    analysis=analysis,
                )
                report = LocalScanReport(
                    scanned_count=1,
                    matched_count=1,
                    pdd_sessions=[summary],
                    pdd_aggregate=analysis,
                    skipped_files=[
                        {
                            "session_ref": "sess-abcdef0123",
                            "reason": f"io_error at C:\\Users\\{colliding_user}\\x.jsonl by {colliding_user}",
                        }
                    ],
                )

                with mock.patch(
                    "benchmarks.engine.transcript_analyzer.sanitize_payload",
                    side_effect=AssertionError("to_dict must not invoke sanitize_payload"),
                ):
                    data = report.to_dict()

                agg = data["pdd_aggregate"]
                self.assertIn("source", agg)
                self.assertEqual(agg["source"], "transcript")
                self.assertIn("standard", agg["sensitivity_eq_tokens"])
                self.assertEqual(agg["sensitivity_eq_tokens"]["standard"], 1234.0)
                self.assertEqual(agg["phase_timings"][0]["phase"], "Phase 1")
                self.assertEqual(agg["phase_timings"][0]["status"], "ok")
                self.assertIn("Gemini Neon (High)", agg["by_model"])
                self.assertNotIn(f"/Users/{colliding_user}/local-model", agg["by_model"])
                self.assertIn("<path>", agg["by_model"])
                self.assertEqual(agg["workflow_meta"]["verdict"], "ok")
                self.assertEqual(agg["workflow_meta"]["tier"], "L")
                self.assertEqual(agg["workflow_meta"]["profile"], "quality")
                self.assertNotIn(colliding_user, agg["workflow_meta"]["note"])
                self.assertNotIn("/Users/", agg["workflow_meta"]["note"])
                self.assertNotIn(colliding_user, agg["warnings"][0])
                self.assertNotIn("/Users/", agg["warnings"][0])
                self.assertEqual(data["pdd_sessions"][0]["verdict"], "ok")
                self.assertEqual(data["skipped_files"][0]["session_ref"], "sess-abcdef0123")
                self.assertIn("reason", data["skipped_files"][0])
                self.assertNotIn("C:\\", data["skipped_files"][0]["reason"])
                self.assertNotIn(colliding_user, data["skipped_files"][0]["reason"])
                self.assertNotIn("/home/", agg["phase_timings"][1]["phase"])
                self.assertIn("custom <path>", agg["phase_timings"][1]["phase"])

    def test_collect_run_session_ids_rejects_bare_str_and_bytes(self) -> None:
        with self.assertRaises(TypeError):
            collect_run_session_ids(run_session_ids="sess-abc", brain_dir=self.brain)
        with self.assertRaises(TypeError):
            collect_run_session_ids(run_session_ids=b"sess-abc", brain_dir=self.brain)  # type: ignore[arg-type]

    def test_safe_float_and_state_fallback_bounds(self) -> None:
        state = {
            "task_id": "t-nan",
            "metrics": {
                "total_duration_seconds": float("nan"),
                "by_model": {
                    "Gemini Helium (Medium)": {
                        "input_tokens": 1000,
                        "cache_read_tokens": 3000,
                        "output_tokens": 500,
                        "eff_in": float("inf"),
                        "cache_hit_rate": 1.5,
                    },
                    "Gemini Neon (High)": {
                        "input_tokens": 2000,
                        "cache_read_tokens": 2000,
                        "output_tokens": 100,
                        "eff_in": -50.0,
                        "cache_hit_rate": float("nan"),
                    },
                },
            },
        }
        res = analyze_run(state=state, brain_dir=self.brain, pricing=self.pricing)
        self.assertEqual(res.source, "state_fallback")
        self.assertEqual(res.duration_seconds, 0.0)
        helium = res.by_model["Gemini Helium (Medium)"]
        self.assertEqual(helium.eff_in, 1300.0)
        self.assertEqual(helium.cache_hit_rate, 0.75)
        neon = res.by_model["Gemini Neon (High)"]
        self.assertEqual(neon.eff_in, 2200.0)
        self.assertEqual(neon.cache_hit_rate, 0.5)

    def test_authoritative_ttl_expirations_not_overridden_by_text(self) -> None:
        _write_transcript(
            self.brain,
            "sess-ttl",
            [
                _planner_event(
                    1,
                    "2026-12-25T10:00:00Z",
                    "Gemini Helium (High)",
                    1000,
                    0,
                    100,
                    content="We discussed ttl_expired handling in the design doc twice: ttl_expired.",
                ),
            ],
        )
        # Explicit ttl_expirations=0 in metrics wins over text mentions
        state_zero = {
            "task_id": "t-ttl-0",
            "run_session_ids": ["sess-ttl"],
            "metrics": {"ttl_expirations": 0},
        }
        res_zero = analyze_run(state=state_zero, brain_dir=self.brain, pricing=self.pricing)
        self.assertEqual(res_zero.ttl_expirations, 0)

        # Authoritative empty prefix_cache_decisions list wins over text mentions
        state_empty_decisions = {
            "task_id": "t-ttl-list",
            "run_session_ids": ["sess-ttl"],
            "metrics": {"prefix_cache_decisions": []},
        }
        res_empty = analyze_run(
            state=state_empty_decisions, brain_dir=self.brain, pricing=self.pricing
        )
        self.assertEqual(res_empty.ttl_expirations, 0)

        # When neither authoritative key exists in metrics, transcript regex fallback applies
        state_no_auth = {"task_id": "t-ttl-fb", "run_session_ids": ["sess-ttl"], "metrics": {}}
        res_fb = analyze_run(state=state_no_auth, brain_dir=self.brain, pricing=self.pricing)
        self.assertEqual(res_fb.ttl_expirations, 2)

    def test_map_phase_name_handles_lowercase_spaced_names(self) -> None:
        from benchmarks.engine.transcript_analyzer import _map_phase_name

        self.assertEqual(_map_phase_name("phase 1"), "Phase 1")
        self.assertEqual(_map_phase_name("Phase 2-3"), "Phase 2-3")
        self.assertEqual(_map_phase_name("phase 2-3: impl"), "Phase 2-3")
        self.assertEqual(_map_phase_name("phase 3.5"), "Phase 3.5")
        self.assertEqual(_map_phase_name("phase 4"), "Phase 4")
        self.assertEqual(_map_phase_name("phase 5"), "Phase 5")
        self.assertEqual(_map_phase_name("phase 6"), "Phase 6")
        self.assertEqual(_map_phase_name("local gate"), "Phase 3.5")

    def test_safe_path_checks_handle_permission_error(self) -> None:
        from benchmarks.engine.transcript_analyzer import (
            _extract_child_session_ids_from_transcript,
            _load_state_file,
        )

        # _extract_child_session_ids_from_transcript degrades to []
        with mock.patch.object(Path, "is_file", side_effect=PermissionError("denied")):
            self.assertEqual(
                _extract_child_session_ids_from_transcript(
                    self.brain / "sess-x" / "transcript.jsonl", "sess-x"
                ),
                [],
            )

        # _load_state_file records warning and returns None
        warnings: list[str] = []
        with mock.patch.object(Path, "is_file", side_effect=PermissionError("denied")):
            self.assertIsNone(_load_state_file(Path(self._tmp.name) / "state.json", warnings))
        self.assertTrue(any("stat_error:PermissionError" in w for w in warnings))

        # analyze_run skips unreadable transcript stat and degrades gracefully
        with mock.patch.object(Path, "is_file", side_effect=PermissionError("denied")):
            res = analyze_run(
                state={"run_session_ids": ["sess-x"], "metrics": {}},
                brain_dir=self.brain,
                pricing=self.pricing,
            )
        self.assertEqual(res.source, "empty")
        self.assertTrue(any("stat_error:PermissionError" in w for w in res.warnings))

        # scan_local_transcripts handles PermissionError on brain_root.is_dir()
        with mock.patch.object(Path, "is_dir", side_effect=PermissionError("denied")):
            report = scan_local_transcripts(brain_dir=self.brain, pricing=self.pricing)
        self.assertEqual(report.matched_count, 0)
        self.assertEqual(len(report.skipped_files), 1)
        self.assertIn("stat_error:PermissionError", report.skipped_files[0]["reason"])

    def test_standard_model_names_cached_and_profiles_from_schema(self) -> None:
        from benchmarks.engine import schema as engine_schema
        from benchmarks.engine import transcript_analyzer as ta
        from benchmarks.engine.transcript_analyzer import RunAnalysisResult

        expected_profiles = {p.lower() for p in engine_schema.VALID_PDD_PROFILES} | {"standard"}
        self.assertEqual(ta._CONTROLLED_PROFILES, expected_profiles)

        ta._STANDARD_MODEL_NAMES_CACHE = None
        analysis = RunAnalysisResult(source="empty")
        with mock.patch.object(
            ta, "load_pricing_config", wraps=ta.load_pricing_config
        ) as spy:
            analysis.to_dict()
            analysis.to_dict()
            self.assertEqual(spy.call_count, 1)

    def test_ast_stdlib_only_imports(self) -> None:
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

        module_path = Path(engine.__file__).resolve().parent / "transcript_analyzer.py"
        tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertTrue(
                        _is_stdlib_module(top), f"non-stdlib import: {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod.startswith("benchmarks.engine.schema"):
                    continue
                top = mod.split(".")[0]
                self.assertTrue(
                    _is_stdlib_module(top), f"non-stdlib import-from: {mod}"
                )

    def test_engine_reexports_preserved(self) -> None:
        for sym in (
            "ModelUsage",
            "PhaseTiming",
            "load_pricing_config",
            "prepare_workspace",
            "RunAnalysisResult",
            "PrefixAlignmentMetrics",
            "LocalSessionSummary",
            "LocalScanReport",
            "analyze_run",
            "scan_local_transcripts",
            "collect_run_session_ids",
            "compute_prefix_alignment",
            "calculate_weighted_eq_tokens",
            "resolve_brain_dir",
            "sanitize_text",
            "sanitize_payload",
        ):
            self.assertTrue(hasattr(engine, sym), f"missing export: {sym}")

    def test_scan_local_transcripts_multi_root_preserves_first_root(self) -> None:
        now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
        root_desktop = Path(self._tmp.name) / "desktop_brain"
        root_cli = Path(self._tmp.name) / "cli_brain"
        _write_transcript(
            root_desktop,
            "desk-sess-1",
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=20)).isoformat().replace("+00:00", "Z"),
                    "Gemini Neon (High)",
                    3000,
                    0,
                    400,
                    content="FINAL_SUMMARY: task_id=d-1, tier=M, profile=balanced, review_mode=single-session-two-turn, verdict=APPROVED",
                )
            ],
        )
        _write_transcript(
            root_cli,
            "cli-sess-1",
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (Low)",
                    1000,
                    0,
                    150,
                    content="normal cli chat",
                )
            ],
        )
        with mock.patch(
            "benchmarks.engine.transcript_analyzer.resolve_brain_dirs",
            return_value=[root_desktop, root_cli],
        ):
            report = scan_local_transcripts(pricing=self.pricing, now=now)

        self.assertEqual(report.scanned_count, 2)
        self.assertEqual(report.matched_count, 2)
        self.assertEqual(len(report.pdd_sessions), 1)
        self.assertEqual(len(report.non_pdd_sessions), 1)
        self.assertEqual(report.pdd_sessions[0].tier, "M")
        self.assertEqual(report.pdd_sessions[0].profile, "balanced")

    def test_scan_local_transcripts_groups_children_truncated_full_orphans_and_cycles(self) -> None:
        now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
        child_worker = "11111111-2222-3333-4444-555555555551"
        child_reviewer = "11111111-2222-3333-4444-555555555552"
        parent_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

        parent_tx = _write_transcript(
            self.brain,
            parent_id,
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (Low)",
                    1500,
                    0,
                    100,
                    content=f"run_workflow started\n- [agent:pdd-lean-worker] Work Agent: done ({child_worker}): ok",
                ),
                {
                    **_planner_event(
                        2,
                        (now - timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
                        "Gemini Helium (Low)",
                        200,
                        1500,
                        120,
                        content="truncated workflow summary...",
                    ),
                    "truncated_fields": ["content"],
                },
            ],
        )
        # Sibling transcript_full.jsonl holds the truncated reviewer child ID and FINAL_SUMMARY.
        full_path = parent_tx.with_name("transcript_full.jsonl")
        full_path.write_text(
            json.dumps(
                {
                    "type": "TOOL_RESULT",
                    "content": (
                        f"- [agent:pdd-lean-reviewer] Reviewer: done, turn 2 ({child_reviewer}): ok\n"
                        "FINAL_SUMMARY: task_id=real-1, tier=M, profile=balanced, "
                        "review_mode=dual-session-parallel, verdict=APPROVED, rounds=1, work_reboots=0, review_reboots=0"
                    ),
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        _write_transcript(
            self.brain,
            child_worker,
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=9)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (High)",
                    8000,
                    0,
                    900,
                )
            ],
        )
        _write_transcript(
            self.brain,
            child_reviewer,
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=6)).isoformat().replace("+00:00", "Z"),
                    "Gemini Neon (High)",
                    12000,
                    0,
                    1100,
                )
            ],
        )
        # Orphan session (no parent present) + 2-node mutual cycle
        _write_transcript(
            self.brain,
            "orphan-session",
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (High)",
                    2000,
                    0,
                    200,
                )
            ],
        )
        cyc_a = "22222222-2222-3333-4444-555555555551"
        cyc_b = "22222222-2222-3333-4444-555555555552"
        _write_transcript(
            self.brain,
            cyc_a,
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=45)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (Medium)",
                    1000,
                    0,
                    100,
                    content=f'{{"conversationId": "{cyc_b}"}}',
                )
            ],
        )
        _write_transcript(
            self.brain,
            cyc_b,
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=44)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (Medium)",
                    1000,
                    0,
                    100,
                    content=f'{{"conversationId": "{cyc_a}"}}',
                )
            ],
        )

        grouped = scan_local_transcripts(
            brain_dir=self.brain, pricing=self.pricing, now=now, group_children=True
        )
        self.assertEqual(grouped.scanned_count, 6)
        self.assertEqual(len(grouped.pdd_sessions), 1)
        pdd_top = grouped.pdd_sessions[0]
        self.assertEqual(pdd_top.tier, "M")
        self.assertEqual(pdd_top.profile, "balanced")
        self.assertEqual(pdd_top.review_mode, "dual-session-parallel")
        self.assertEqual(pdd_top.analysis.session_count, 3)
        self.assertEqual(pdd_top.analysis.total_calls, 4)
        self.assertIn("Gemini Neon (High)", pdd_top.analysis.by_model)
        self.assertIn("Gemini Helium (High)", pdd_top.analysis.by_model)
        # Orphan + 1 collapsed cycle root = 2 non-pdd roots
        self.assertEqual(len(grouped.non_pdd_sessions), 2)

        flat = scan_local_transcripts(
            brain_dir=self.brain, pricing=self.pricing, now=now, group_children=False
        )
        self.assertEqual(flat.matched_count, 6)

    def test_scan_local_transcripts_excludes_benchmarks_and_ignores_template_literals(self) -> None:
        now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
        # Benchmark run 1: standard runner prompt header
        _write_transcript(
            self.brain,
            "bench-run-1",
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=15)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (Low)",
                    1200,
                    0,
                    150,
                    content="请执行 agy-pdd 基准测试任务 `S-01-tier-s-bugfix`",
                )
            ],
        )
        # Benchmark run 2: ledgerflow + case id across events
        _write_transcript(
            self.brain,
            "bench-run-2",
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=14)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (High)",
                    2000,
                    0,
                    200,
                    content="working on ledgerflow repo",
                ),
                _planner_event(
                    2,
                    (now - timedelta(minutes=13)).isoformat().replace("+00:00", "Z"),
                    "Gemini Helium (High)",
                    500,
                    2000,
                    100,
                    content="case M-01-tier-m-light completed",
                ),
            ],
        )
        # Dev session reading agy_pdd_workflow.py template literal (must NOT parse {tier}/{profile})
        _write_transcript(
            self.brain,
            "dev-template-read",
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=12)).isoformat().replace("+00:00", "Z"),
                    "Gemini Neon (High)",
                    5000,
                    0,
                    400,
                    content='FINAL_SUMMARY: task_id={task_id}, tier={tier}, profile={profile}, review_mode={review_mode}',
                )
            ],
        )
        # Real business PDD run
        _write_transcript(
            self.brain,
            "real-biz-pdd",
            [
                _planner_event(
                    1,
                    (now - timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
                    "Gemini Neon (High)",
                    4000,
                    0,
                    500,
                    content="FINAL_SUMMARY: task_id=biz-9, tier=M, profile=lean, review_mode=gate-only-skip-review, verdict=APPROVED",
                )
            ],
        )

        report = scan_local_transcripts(
            brain_dir=self.brain,
            pricing=self.pricing,
            now=now,
            exclude_benchmarks=True,
        )
        self.assertEqual(report.excluded_benchmark_count, 2)
        self.assertEqual(report.matched_count, 2)
        # dev-template-read mentions FINAL_SUMMARY: so it's grouped as pdd, but its {tier}/{profile} placeholders must stay None
        self.assertEqual(len(report.pdd_sessions), 2)
        real_biz = [s for s in report.pdd_sessions if s.tier == "M"]
        tmpl_read = [s for s in report.pdd_sessions if s.tier is None]
        self.assertEqual(len(real_biz), 1)
        self.assertEqual(real_biz[0].profile, "lean")
        self.assertEqual(len(tmpl_read), 1)
        self.assertIsNone(tmpl_read[0].tier)
        self.assertIsNone(tmpl_read[0].profile)
        self.assertIsNone(tmpl_read[0].review_mode)
        self.assertEqual(report.to_dict()["excluded_benchmark_count"], 2)

    def _assert_sanitized(
        self, payload: object, *, extra_forbidden: tuple[str, ...] = ()
    ) -> None:
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertIsNone(re.search(r"/Users/|/home/|[A-Za-z]:\\", serialized), serialized)
        current_user = getpass.getuser()
        if len(current_user) >= 2 and current_user.lower() not in {"user", "root", "admin"}:
            self.assertIsNone(
                re.search(rf"(?<![A-Za-z0-9_]){re.escape(current_user)}(?![A-Za-z0-9_])", serialized, re.IGNORECASE),
                serialized,
            )
        for token in extra_forbidden:
            self.assertNotIn(token, serialized)


if __name__ == "__main__":
    unittest.main()
