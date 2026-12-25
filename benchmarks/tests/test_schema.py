"""Unit tests for benchmarks.engine.schema and benchmarks/pricing.json (stdlib only)."""

from __future__ import annotations

import ast
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.engine.schema import (
    ArmSpec,
    BaselineSnapshot,
    BenchmarkRunSummary,
    CaseRunRecord,
    CaseSpec,
    DEFAULT_PRICING_PATH,
    GradeResult,
    ModelUsage,
    PhaseTiming,
    SchemaValidationError,
    load_pricing_config,
    parse_arm_spec,
    resolve_model_family,
    validate_case_spec,
)


def _load_display_to_cli_model() -> dict[str, str]:
    workflow_path = REPO_ROOT / "scripts" / "agy_pdd_workflow.py"
    source = workflow_path.read_text(encoding="utf-8")
    match = re.search(r"DISPLAY_TO_CLI_MODEL\s*=\s*(\{.*?\})", source, re.DOTALL)
    if not match:
        raise AssertionError("DISPLAY_TO_CLI_MODEL not found in scripts/agy_pdd_workflow.py")
    mapping = ast.literal_eval(match.group(1))
    assert isinstance(mapping, dict)
    return {str(k): str(v) for k, v in mapping.items()}


DISPLAY_TO_CLI_MODEL = _load_display_to_cli_model()


class TestPricingConfig(unittest.TestCase):
    def setUp(self) -> None:
        self.pricing = load_pricing_config(DEFAULT_PRICING_PATH)

    def test_structure_and_sensitivity_profiles(self) -> None:
        self.assertEqual(self.pricing["default_profile"], "standard")
        profiles = self.pricing["sensitivity_profiles"]
        self.assertGreaterEqual(len(profiles), 3)
        for name in ("standard", "conservative_cache", "high_output_premium"):
            self.assertIn(name, profiles)
            p = profiles[name]
            self.assertIn("token_weights", p)
            self.assertIn("family_multipliers", p)
            for wk in ("uncached_input", "cache_read", "output"):
                self.assertIn(wk, p["token_weights"])
            for fk in (
                "helium",
                "hydrogen",
                "neon",
                "carbon",
                "orchestrator",
                "zero_token",
                "unknown",
            ):
                self.assertIn(fk, p["family_multipliers"])

        self.assertEqual(
            profiles["standard"]["token_weights"],
            {"uncached_input": 1.0, "cache_read": 0.1, "output": 5.0},
        )
        self.assertEqual(profiles["standard"]["family_multipliers"]["neon"], 3.0)
        self.assertEqual(profiles["conservative_cache"]["token_weights"]["cache_read"], 0.25)
        self.assertEqual(profiles["high_output_premium"]["token_weights"]["output"], 8.0)

    def test_covers_all_display_and_cli_models(self) -> None:
        for display_name, cli_id in DISPLAY_TO_CLI_MODEL.items():
            fam_display = resolve_model_family(display_name, self.pricing)
            fam_cli = resolve_model_family(cli_id, self.pricing)
            self.assertNotEqual(
                fam_display,
                "unknown",
                f"display name not mapped: {display_name}",
            )
            self.assertEqual(
                fam_display,
                fam_cli,
                f"mismatch for {display_name} vs {cli_id}",
            )

        self.assertEqual(
            resolve_model_family("Orchestrator (Neon)", self.pricing), "orchestrator"
        )
        self.assertEqual(
            resolve_model_family("gemini-pro-orchestrator-neon", self.pricing),
            "orchestrator",
        )
        self.assertEqual(
            resolve_model_family("0-token-gatekeeper", self.pricing), "zero_token"
        )
        self.assertEqual(resolve_model_family("flash_lite", self.pricing), "helium")
        self.assertEqual(resolve_model_family("flash", self.pricing), "helium")
        self.assertEqual(resolve_model_family("pro", self.pricing), "neon")
        self.assertEqual(resolve_model_family("inherit", self.pricing), "unknown")
        self.assertEqual(resolve_model_family("future-model-xyz", self.pricing), "unknown")

    def test_load_pricing_config_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            with self.assertRaises(SchemaValidationError):
                load_pricing_config(missing)

            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"default_profile": "standard"}), encoding="utf-8")
            with self.assertRaises(SchemaValidationError):
                load_pricing_config(bad)

            base_valid = json.loads(json.dumps(self.pricing))
            bad_payloads = []

            # Non-dict profile entry
            p = json.loads(json.dumps(base_valid))
            p["sensitivity_profiles"]["standard"] = "invalid"
            bad_payloads.append(("non_dict_profile", p))

            # Missing token_weights
            p = json.loads(json.dumps(base_valid))
            del p["sensitivity_profiles"]["standard"]["token_weights"]
            bad_payloads.append(("missing_token_weights", p))

            # Missing required token_weights key
            p = json.loads(json.dumps(base_valid))
            del p["sensitivity_profiles"]["standard"]["token_weights"]["output"]
            bad_payloads.append(("missing_output_weight", p))

            # Negative / bool / string token_weights value
            for bad_val in (-0.1, True, "1.0"):
                p = json.loads(json.dumps(base_valid))
                p["sensitivity_profiles"]["standard"]["token_weights"]["cache_read"] = bad_val
                bad_payloads.append((f"bad_weight_{bad_val!r}", p))

            # Missing family_multipliers
            p = json.loads(json.dumps(base_valid))
            del p["sensitivity_profiles"]["standard"]["family_multipliers"]
            bad_payloads.append(("missing_family_multipliers", p))

            # Missing required family multiplier key
            p = json.loads(json.dumps(base_valid))
            del p["sensitivity_profiles"]["standard"]["family_multipliers"]["neon"]
            bad_payloads.append(("missing_neon_multiplier", p))

            # Missing unknown_family multiplier key
            p = json.loads(json.dumps(base_valid))
            del p["sensitivity_profiles"]["standard"]["family_multipliers"]["unknown"]
            bad_payloads.append(("missing_unknown_multiplier", p))

            # Negative / bool / string family_multipliers value
            for bad_val in (-1.0, False, "2.0"):
                p = json.loads(json.dumps(base_valid))
                p["sensitivity_profiles"]["standard"]["family_multipliers"]["helium"] = bad_val
                bad_payloads.append((f"bad_multiplier_{bad_val!r}", p))

            for label, payload in bad_payloads:
                with self.subTest(pricing_case=label):
                    bad.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(SchemaValidationError):
                        load_pricing_config(bad)


class TestCaseSpecValidation(unittest.TestCase):
    def _valid_case_dict(self) -> dict:
        return {
            "case_id": "S-01-tier-s-bugfix",
            "title": "Idempotency key normalization fix",
            "expected_tier": "S",
            "kind": "bugfix",
            "suite_tags": ["smoke", "tier-s"],
            "prompt_file": "benchmarks/cases/S-01/prompt.md",
            "hidden_tests_dir": "benchmarks/cases/S-01/hidden_tests",
            "standards_check_script": "benchmarks/cases/S-01/standards_checks.py",
            "timeout_seconds": 300,
            "preset_dirty_files": {"notes.tmp": "keep me"},
            "preset_patch": None,
            "preset_handoff_dir": None,
            "defect_manifest": None,
            "expected_routing_hints": {"plan_model": "Gemini Helium (High)"},
            "workflow_args": {"tier": "auto"},
            "applicable_arms": ["pdd:balanced", "baseline:helium-high"],
        }

    def test_valid_round_trip(self) -> None:
        spec = validate_case_spec(self._valid_case_dict())
        self.assertEqual(spec.case_id, "S-01-tier-s-bugfix")
        self.assertEqual(spec.timeout_seconds, 300)
        restored = CaseSpec.from_dict(spec.to_dict())
        self.assertEqual(restored, spec)

    def test_invalid_cases_raise(self) -> None:
        cases = [
            ("missing_case_id", lambda d: d.pop("case_id")),
            ("bad_tier", lambda d: d.__setitem__("expected_tier", "XL")),
            ("bad_kind", lambda d: d.__setitem__("kind", "unknown")),
            ("empty_tags", lambda d: d.__setitem__("suite_tags", [])),
            ("zero_timeout", lambda d: d.__setitem__("timeout_seconds", 0)),
            ("bool_timeout", lambda d: d.__setitem__("timeout_seconds", True)),
            ("traversal_prompt", lambda d: d.__setitem__("prompt_file", "../secret.md")),
            ("abs_hidden_dir", lambda d: d.__setitem__("hidden_tests_dir", "/etc/passwd")),
            (
                "dirty_traversal",
                lambda d: d.__setitem__("preset_dirty_files", {"../bad.txt": "x"}),
            ),
        ]
        for label, mutator in cases:
            with self.subTest(label=label):
                data = self._valid_case_dict()
                mutator(data)
                with self.assertRaises(SchemaValidationError):
                    validate_case_spec(data)


class TestParseArmSpec(unittest.TestCase):
    def test_valid_variants(self) -> None:
        a1 = parse_arm_spec("pdd:balanced")
        self.assertEqual(a1.kind, "pdd")
        self.assertEqual(a1.profile, "balanced")
        self.assertIsNone(a1.git_ref)
        self.assertEqual(a1.overrides, {})

        a2 = parse_arm_spec("pdd@v2.1.6:economy")
        self.assertEqual(a2.git_ref, "v2.1.6")
        self.assertEqual(a2.profile, "economy")

        a_lean = parse_arm_spec("pdd:lean")
        self.assertEqual(a_lean.kind, "pdd")
        self.assertEqual(a_lean.profile, "lean")

        a3 = parse_arm_spec(
            "pdd:balanced:override=cache_ttl_tiered=false;max_rounds=2;ratio=0.75;label=exp1"
        )
        self.assertEqual(
            a3.overrides,
            {
                "cache_ttl_tiered": False,
                "max_rounds": 2,
                "ratio": 0.75,
                "label": "exp1",
            },
        )

        a4 = parse_arm_spec("pdd:quality:override=a=true,b=10")
        self.assertEqual(a4.overrides, {"a": True, "b": 10})

        b1 = parse_arm_spec("baseline:neon-high")
        self.assertEqual(b1.kind, "baseline")
        self.assertEqual(b1.model, "neon")
        self.assertEqual(b1.effort, "high")

        b2 = parse_arm_spec("baseline:helium-high")
        self.assertEqual(b2.model, "helium")
        self.assertEqual(b2.effort, "high")

        b3 = parse_arm_spec("baseline:neon")
        self.assertEqual(b3.model, "neon")
        self.assertIsNone(b3.effort)

        self.assertEqual(ArmSpec.from_dict(a3.to_dict()), a3)

    def test_invalid_inputs_raise(self) -> None:
        bad_inputs = [
            "",
            "   ",
            "pdd",
            "unknown:balanced",
            "pdd:ultra",
            "pdd@:balanced",
            "pdd@bad..ref:balanced",
            "pdd:balanced:foo=bar",
            "pdd:balanced:override=missing_equals",
            "pdd:balanced:override=",
            "baseline@v1.0:neon-high",
            "baseline:",
            "baseline:neon-high:extra",
            "pdd: balanced",
        ]
        for raw in bad_inputs:
            with self.subTest(raw=raw):
                with self.assertRaises(SchemaValidationError):
                    parse_arm_spec(raw)


class TestDataclassRoundTrip(unittest.TestCase):
    def test_full_summary_and_baseline_round_trip(self) -> None:
        usage = ModelUsage(
            model="Gemini Helium (Medium)",
            input_tokens=1000,
            cache_read_tokens=4000,
            output_tokens=500,
            eff_in=1400.0,
            cold_start_in=1000,
            calls=3,
            cache_hit_rate=0.8,
        )
        timing = PhaseTiming(phase="phase_2_3", duration_seconds=12.5, status="ok")
        grade = GradeResult(
            case_id="S-01",
            arm="pdd:balanced",
            quality_gate_passed=True,
            hidden_tests_total=4,
            hidden_tests_passed=4,
            standards_passed=True,
            workflow_integrity_passed=True,
            p0_recall=1.0,
            p1_recall=1.0,
            failure_reasons=[],
            details={"note": "clean"},
        )
        record = CaseRunRecord(
            case_id="S-01",
            arm="pdd:balanced",
            repeat_index=0,
            status="completed",
            duration_seconds=25.0,
            conversation_id="conv-001",
            by_model={"Gemini Helium (Medium)": usage},
            phase_timings=[timing],
            weighted_eq_tokens=3900.0,
            sensitivity_eq_tokens={"standard": 3900.0},
            cache_hit_rate=0.8,
            prefix_alignment_rate=0.95,
            rounds=1,
            reboots=0,
            grade=grade,
            metrics_source="transcript",
            metadata={"tier": "S"},
        )
        summary = BenchmarkRunSummary(
            run_id="run-001",
            created_at="2026-12-25T13:00:00Z",
            plugin_version="2.2.0",
            git_commit="abc1234",
            arms=["pdd:balanced"],
            cases=["S-01"],
            repeats=1,
            records=[record],
            aggregates={"pdd:balanced": {"pass_rate": 1.0}},
        )
        restored = BenchmarkRunSummary.from_dict(summary.to_dict())
        self.assertEqual(restored, summary)

        snap = BaselineSnapshot(
            name="v2.2.0-baseline",
            created_at="2026-12-25T13:00:00Z",
            plugin_version="2.2.0",
            git_commit="abc1234",
            arms=["pdd:balanced"],
            cases=["S-01"],
            aggregates={"pdd:balanced": {"pass_rate": 1.0}},
            sanitized=True,
        )
        self.assertEqual(BaselineSnapshot.from_dict(snap.to_dict()), snap)

        with self.assertRaises(SchemaValidationError):
            BaselineSnapshot(name="unsafe", sanitized=False)
        with self.assertRaises(SchemaValidationError):
            BaselineSnapshot.from_dict({"name": "unsafe", "sanitized": False})
        with self.assertRaises(SchemaValidationError):
            BaselineSnapshot.from_dict({"name": "missing-flag"})
        with self.assertRaises(SchemaValidationError):
            BaselineSnapshot.from_dict({})

    def test_strict_from_dict_type_validation(self) -> None:
        bad_model_usages = [
            {"model": "m", "input_tokens": None},
            {"model": "m", "input_tokens": "abc"},
            {"model": "m", "input_tokens": True},
            {"model": "m", "cache_read_tokens": 1.5},
            {"model": "m", "eff_in": "nan_str"},
            {"model": "m", "eff_in": False},
            {"model": "m", "cache_hit_rate": None},
        ]
        for payload in bad_model_usages:
            with self.subTest(model_usage=payload):
                with self.assertRaises(SchemaValidationError):
                    ModelUsage.from_dict(payload)

        bad_grades = [
            {"case_id": "S-01", "arm": "pdd:balanced"},
            {
                "case_id": "S-01",
                "arm": "pdd:balanced",
                "quality_gate_passed": True,
                "hidden_tests_total": True,
            },
            {
                "case_id": "S-01",
                "arm": "pdd:balanced",
                "quality_gate_passed": True,
                "hidden_tests_passed": "2",
            },
            {
                "case_id": "S-01",
                "arm": "pdd:balanced",
                "quality_gate_passed": True,
                "standards_passed": "false",
            },
            {
                "case_id": "S-01",
                "arm": "pdd:balanced",
                "quality_gate_passed": True,
                "workflow_integrity_passed": 1,
            },
            {
                "case_id": "S-01",
                "arm": "pdd:balanced",
                "quality_gate_passed": True,
                "p0_recall": "bad",
            },
            {
                "case_id": "S-01",
                "arm": "pdd:balanced",
                "quality_gate_passed": True,
                "p1_recall": False,
            },
        ]
        for payload in bad_grades:
            with self.subTest(grade=payload):
                with self.assertRaises(SchemaValidationError):
                    GradeResult.from_dict(payload)

        bad_records = [
            {"case_id": "S-01", "arm": "pdd:balanced", "repeat_index": True},
            {"case_id": "S-01", "arm": "pdd:balanced", "rounds": "1"},
            {"case_id": "S-01", "arm": "pdd:balanced", "reboots": None},
            {"case_id": "S-01", "arm": "pdd:balanced", "duration_seconds": "fast"},
            {"case_id": "S-01", "arm": "pdd:balanced", "weighted_eq_tokens": False},
            {"case_id": "S-01", "arm": "pdd:balanced", "cache_hit_rate": None},
            {"case_id": "S-01", "arm": "pdd:balanced", "prefix_alignment_rate": "0.9"},
            {
                "case_id": "S-01",
                "arm": "pdd:balanced",
                "sensitivity_eq_tokens": {"standard": True},
            },
            {
                "case_id": "S-01",
                "arm": "pdd:balanced",
                "sensitivity_eq_tokens": {"standard": "bad"},
            },
        ]
        for payload in bad_records:
            with self.subTest(record=payload):
                with self.assertRaises(SchemaValidationError):
                    CaseRunRecord.from_dict(payload)

        bad_arms = [
            {"raw": "pdd:balanced", "kind": "pdd"},
            {"raw": "pdd:balanced", "kind": "pdd", "profile": None},
            {"raw": "baseline:neon-high", "kind": "baseline"},
            {"raw": "baseline:neon-high", "kind": "baseline", "model": None},
            {
                "raw": "baseline@v2.1.6:neon-high",
                "kind": "baseline",
                "model": "neon",
                "effort": "high",
                "git_ref": "v2.1.6",
            },
        ]
        for payload in bad_arms:
            with self.subTest(arm=payload):
                with self.assertRaises(SchemaValidationError):
                    ArmSpec.from_dict(payload)


if __name__ == "__main__":
    unittest.main()
