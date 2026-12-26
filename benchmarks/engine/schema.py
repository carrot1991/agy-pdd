"""Data contracts, validation, and pricing helpers for agy-pdd benchmarks.

Zero external dependencies: Python 3.10+ standard library only.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

SCHEMA_VERSION = "1.0"
DEFAULT_PRICING_PATH = Path(__file__).resolve().parent.parent / "pricing.json"

VALID_TIERS: tuple[str, ...] = ("S", "M", "L")
VALID_CASE_KINDS: tuple[str, ...] = (
    "feature",
    "bugfix",
    "refactor",
    "review_defect",
    "continuation",
)
VALID_ARM_KINDS: tuple[str, ...] = ("pdd", "baseline")
VALID_PDD_PROFILES: tuple[str, ...] = ("balanced", "economy", "lean", "quality")
VALID_REPO_MODES: tuple[str, ...] = ("fixture", "external")
VALID_HIDDEN_VERIFICATION_MODES: tuple[str, ...] = (
    "python_unittest",
    "patch_and_command",
)
VALID_HIDDEN_TEST_PARSERS: tuple[str, ...] = (
    "auto",
    "junit",
    "go_test",
    "pytest",
    "node_tap",
    "exit_code",
)

_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/\-^~]+$")
_INT_RE = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?\d+\.\d+$")
_CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")
_OVERRIDE_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")


class SchemaValidationError(ValueError):
    """Raised when benchmark schema, case spec, arm spec, or pricing data is invalid."""


def _require_non_empty_str(data: dict[str, Any], key: str, *, context: str = "") -> str:
    value = data.get(key)
    prefix = f"{context}: " if context else ""
    if not isinstance(value, str) or not value.strip():
        raise SchemaValidationError(f"{prefix}field '{key}' must be a non-empty string")
    return value.strip()


def _validate_safe_rel_path(value: Any, key: str, *, allow_none: bool = False) -> str | None:
    if value is None:
        if allow_none:
            return None
        raise SchemaValidationError(f"field '{key}' must be a non-empty relative path string")
    if not isinstance(value, str) or not value.strip():
        raise SchemaValidationError(f"field '{key}' must be a non-empty relative path string")
    raw = value.strip()
    if raw.startswith("/") or raw.startswith("\\") or "\x00" in raw:
        raise SchemaValidationError(f"field '{key}' must be a relative path: {raw!r}")
    # Reject Windows drive letters like C:\foo
    if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha():
        raise SchemaValidationError(f"field '{key}' must be a relative path: {raw!r}")
    normalized = raw.replace("\\", "/")
    parts = PurePosixPath(normalized).parts
    if ".." in parts:
        raise SchemaValidationError(f"field '{key}' must not contain '..' path traversal: {raw!r}")
    return normalized


def _validate_str_list(
    value: Any,
    key: str,
    *,
    non_empty: bool = False,
) -> list[str]:
    if not isinstance(value, list):
        raise SchemaValidationError(f"field '{key}' must be a list of strings")
    result: list[str] = []
    for idx, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise SchemaValidationError(
                f"field '{key}[{idx}]' must be a non-empty string"
            )
        result.append(item.strip())
    if non_empty and not result:
        raise SchemaValidationError(f"field '{key}' must be a non-empty list of strings")
    return result


def _validate_dict(value: Any, key: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SchemaValidationError(f"field '{key}' must be a mapping")
    return dict(value)


def _validate_int(
    data: dict[str, Any],
    key: str,
    *,
    default: int = 0,
    min_value: int | None = None,
    context: str = "",
) -> int:
    prefix = f"{context}: " if context else ""
    value = data.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool):
        raise SchemaValidationError(f"{prefix}field '{key}' must be an integer")
    if min_value is not None and value < min_value:
        raise SchemaValidationError(
            f"{prefix}field '{key}' must be >= {min_value}"
        )
    return value


def _validate_float(
    data: dict[str, Any],
    key: str,
    *,
    default: float | None = 0.0,
    allow_none: bool = False,
    required: bool = False,
    min_value: float | None = None,
    context: str = "",
) -> float | None:
    prefix = f"{context}: " if context else ""
    if required and key not in data:
        raise SchemaValidationError(f"{prefix}field '{key}' must be a number")
    value = data.get(key, default)
    if value is None:
        if allow_none:
            return None
        raise SchemaValidationError(f"{prefix}field '{key}' must be a number")
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise SchemaValidationError(f"{prefix}field '{key}' must be a number")
    num = float(value)
    if min_value is not None and num < min_value:
        raise SchemaValidationError(
            f"{prefix}field '{key}' must be >= {min_value}"
        )
    return num


def _validate_bool(
    data: dict[str, Any],
    key: str,
    *,
    default: bool | None = None,
    required: bool = False,
    context: str = "",
) -> bool:
    prefix = f"{context}: " if context else ""
    if required and key not in data:
        raise SchemaValidationError(f"{prefix}field '{key}' must be a boolean")
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise SchemaValidationError(f"{prefix}field '{key}' must be a boolean")
    return value


def _coerce_scalar(raw_value: str) -> bool | int | float | str:
    lowered = raw_value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if _INT_RE.match(raw_value):
        return int(raw_value)
    if _FLOAT_RE.match(raw_value):
        return float(raw_value)
    return raw_value


def _parse_override_pairs(expr: str) -> dict[str, Any]:
    if not expr or not expr.strip():
        raise SchemaValidationError("override expression must not be empty")
    parsed: dict[str, Any] = {}
    tokens = [tok.strip() for tok in re.split(r"[;,]", expr) if tok.strip()]
    if not tokens:
        raise SchemaValidationError(f"override expression has no valid key=value pairs: {expr!r}")
    for token in tokens:
        if "=" not in token:
            raise SchemaValidationError(
                f"invalid override entry {token!r}: expected 'key=value'"
            )
        k, v = token.split("=", 1)
        key = k.strip()
        val_str = v.strip()
        if not key or not _OVERRIDE_KEY_RE.match(key):
            raise SchemaValidationError(f"invalid override key: {key!r}")
        parsed[key] = _coerce_scalar(val_str)
    return parsed


@dataclass
class CaseSpec:
    """Declarative specification for a single benchmark case."""

    case_id: str
    title: str
    expected_tier: str
    kind: str
    suite_tags: list[str]
    prompt_file: str
    hidden_tests_dir: str | None = None
    standards_check_script: str | None = None
    timeout_seconds: int = 600
    preset_dirty_files: dict[str, str] = field(default_factory=dict)
    preset_patch: str | None = None
    preset_handoff_dir: str | None = None
    defect_manifest: str | None = None
    expected_routing_hints: dict[str, Any] = field(default_factory=dict)
    workflow_args: dict[str, Any] = field(default_factory=dict)
    applicable_arms: list[str] = field(default_factory=list)
    base_patch: str | None = None
    preset_overlay_dir: str | None = None
    repo_source: dict[str, Any] = field(default_factory=dict)
    hidden_verification: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CaseSpec:
        return validate_case_spec(data)


@dataclass
class ArmSpec:
    """Parsed benchmark arm specification (pdd or baseline)."""

    raw: str
    kind: str
    profile: str | None = None
    git_ref: str | None = None
    model: str | None = None
    effort: str | None = None
    overrides: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ArmSpec:
        if not isinstance(data, dict):
            raise SchemaValidationError("ArmSpec data must be a mapping")
        raw = _require_non_empty_str(data, "raw", context="ArmSpec")
        kind = _require_non_empty_str(data, "kind", context="ArmSpec")
        if kind not in VALID_ARM_KINDS:
            raise SchemaValidationError(
                f"ArmSpec: invalid kind {kind!r}, expected one of {VALID_ARM_KINDS}"
            )
        profile = data.get("profile")
        if profile is not None:
            if not isinstance(profile, str) or profile not in VALID_PDD_PROFILES:
                raise SchemaValidationError(
                    f"ArmSpec: invalid profile {profile!r}, expected one of {VALID_PDD_PROFILES}"
                )
        git_ref = data.get("git_ref")
        if git_ref is not None:
            if not isinstance(git_ref, str) or not _is_valid_git_ref(git_ref):
                raise SchemaValidationError(f"ArmSpec: invalid git_ref {git_ref!r}")
        model = data.get("model")
        if model is not None and (not isinstance(model, str) or not model.strip()):
            raise SchemaValidationError("ArmSpec: 'model' must be a non-empty string or None")
        effort = data.get("effort")
        if effort is not None and (not isinstance(effort, str) or not effort.strip()):
            raise SchemaValidationError("ArmSpec: 'effort' must be a non-empty string or None")
        if kind == "pdd":
            if profile is None:
                raise SchemaValidationError(
                    "ArmSpec: 'profile' is required when kind == 'pdd'"
                )
        else:  # kind == "baseline"
            if model is None:
                raise SchemaValidationError(
                    "ArmSpec: 'model' is required when kind == 'baseline'"
                )
            if git_ref is not None:
                raise SchemaValidationError(
                    "ArmSpec: 'git_ref' is forbidden when kind == 'baseline'"
                )
        overrides = _validate_dict(data.get("overrides"), "overrides")
        return cls(
            raw=raw,
            kind=kind,
            profile=profile,
            git_ref=git_ref,
            model=model.strip() if isinstance(model, str) else None,
            effort=effort.strip() if isinstance(effort, str) else None,
            overrides=overrides,
        )


@dataclass
class ModelUsage:
    """Aggregated token usage for a single model bucket."""

    model: str
    input_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    eff_in: float = 0.0
    cold_start_in: int = 0
    calls: int = 0
    cache_hit_rate: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModelUsage:
        if not isinstance(data, dict):
            raise SchemaValidationError("ModelUsage data must be a mapping")
        model = _require_non_empty_str(data, "model", context="ModelUsage")
        eff_in = _validate_float(data, "eff_in", default=0.0, context="ModelUsage")
        cache_hit_rate = _validate_float(
            data, "cache_hit_rate", default=0.0, context="ModelUsage"
        )
        assert eff_in is not None and cache_hit_rate is not None
        return cls(
            model=model,
            input_tokens=_validate_int(data, "input_tokens", context="ModelUsage"),
            cache_read_tokens=_validate_int(
                data, "cache_read_tokens", context="ModelUsage"
            ),
            output_tokens=_validate_int(data, "output_tokens", context="ModelUsage"),
            eff_in=eff_in,
            cold_start_in=_validate_int(data, "cold_start_in", context="ModelUsage"),
            calls=_validate_int(data, "calls", context="ModelUsage"),
            cache_hit_rate=cache_hit_rate,
        )


@dataclass
class PhaseTiming:
    """Wall-clock timing for a single workflow phase."""

    phase: str
    duration_seconds: float
    status: str = "ok"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PhaseTiming:
        if not isinstance(data, dict):
            raise SchemaValidationError("PhaseTiming data must be a mapping")
        phase = _require_non_empty_str(data, "phase", context="PhaseTiming")
        duration = _validate_float(
            data,
            "duration_seconds",
            required=True,
            min_value=0.0,
            context="PhaseTiming",
        )
        assert duration is not None
        status = data.get("status", "ok")
        if not isinstance(status, str) or not status.strip():
            raise SchemaValidationError("PhaseTiming: 'status' must be a non-empty string")
        return cls(phase=phase, duration_seconds=duration, status=status.strip())


@dataclass
class GradeResult:
    """Objective grading outcome for a single case run."""

    case_id: str
    arm: str
    quality_gate_passed: bool
    hidden_tests_total: int = 0
    hidden_tests_passed: int = 0
    standards_passed: bool = True
    workflow_integrity_passed: bool = True
    p0_recall: float | None = None
    p1_recall: float | None = None
    failure_reasons: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GradeResult:
        if not isinstance(data, dict):
            raise SchemaValidationError("GradeResult data must be a mapping")
        case_id = _require_non_empty_str(data, "case_id", context="GradeResult")
        arm = _require_non_empty_str(data, "arm", context="GradeResult")
        quality_gate_passed = _validate_bool(
            data, "quality_gate_passed", required=True, context="GradeResult"
        )
        p0_recall = _validate_float(
            data, "p0_recall", default=None, allow_none=True, context="GradeResult"
        )
        p1_recall = _validate_float(
            data, "p1_recall", default=None, allow_none=True, context="GradeResult"
        )
        failure_reasons = _validate_str_list(
            data.get("failure_reasons", []), "failure_reasons"
        )
        details = _validate_dict(data.get("details"), "details")
        return cls(
            case_id=case_id,
            arm=arm,
            quality_gate_passed=quality_gate_passed,
            hidden_tests_total=_validate_int(
                data, "hidden_tests_total", context="GradeResult"
            ),
            hidden_tests_passed=_validate_int(
                data, "hidden_tests_passed", context="GradeResult"
            ),
            standards_passed=_validate_bool(
                data, "standards_passed", default=True, context="GradeResult"
            ),
            workflow_integrity_passed=_validate_bool(
                data,
                "workflow_integrity_passed",
                default=True,
                context="GradeResult",
            ),
            p0_recall=p0_recall,
            p1_recall=p1_recall,
            failure_reasons=failure_reasons,
            details=details,
        )


@dataclass
class CaseRunRecord:
    """Execution, cost, cache, and grading record for one (case, arm, repeat)."""

    case_id: str
    arm: str
    repeat_index: int = 0
    status: str = "completed"
    duration_seconds: float = 0.0
    conversation_id: str | None = None
    by_model: dict[str, ModelUsage] = field(default_factory=dict)
    phase_timings: list[PhaseTiming] = field(default_factory=list)
    weighted_eq_tokens: float = 0.0
    sensitivity_eq_tokens: dict[str, float] = field(default_factory=dict)
    cache_hit_rate: float = 0.0
    prefix_alignment_rate: float | None = None
    rounds: int = 0
    reboots: int = 0
    grade: GradeResult | None = None
    metrics_source: str = "transcript"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "arm": self.arm,
            "repeat_index": self.repeat_index,
            "status": self.status,
            "duration_seconds": self.duration_seconds,
            "conversation_id": self.conversation_id,
            "by_model": {k: v.to_dict() for k, v in self.by_model.items()},
            "phase_timings": [pt.to_dict() for pt in self.phase_timings],
            "weighted_eq_tokens": self.weighted_eq_tokens,
            "sensitivity_eq_tokens": dict(self.sensitivity_eq_tokens),
            "cache_hit_rate": self.cache_hit_rate,
            "prefix_alignment_rate": self.prefix_alignment_rate,
            "rounds": self.rounds,
            "reboots": self.reboots,
            "grade": self.grade.to_dict() if self.grade is not None else None,
            "metrics_source": self.metrics_source,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CaseRunRecord:
        if not isinstance(data, dict):
            raise SchemaValidationError("CaseRunRecord data must be a mapping")
        case_id = _require_non_empty_str(data, "case_id", context="CaseRunRecord")
        arm = _require_non_empty_str(data, "arm", context="CaseRunRecord")
        raw_by_model = _validate_dict(data.get("by_model"), "by_model")
        by_model = {k: ModelUsage.from_dict(v) for k, v in raw_by_model.items()}
        raw_timings = data.get("phase_timings", [])
        if not isinstance(raw_timings, list):
            raise SchemaValidationError("CaseRunRecord: 'phase_timings' must be a list")
        phase_timings = [PhaseTiming.from_dict(item) for item in raw_timings]
        raw_sens = _validate_dict(data.get("sensitivity_eq_tokens"), "sensitivity_eq_tokens")
        sensitivity_eq_tokens: dict[str, float] = {}
        for k, v in raw_sens.items():
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                raise SchemaValidationError(
                    f"CaseRunRecord: sensitivity_eq_tokens[{k!r}] must be a number"
                )
            sensitivity_eq_tokens[str(k)] = float(v)
        raw_grade = data.get("grade")
        grade = GradeResult.from_dict(raw_grade) if raw_grade is not None else None
        duration_seconds = _validate_float(
            data, "duration_seconds", default=0.0, context="CaseRunRecord"
        )
        weighted_eq_tokens = _validate_float(
            data, "weighted_eq_tokens", default=0.0, context="CaseRunRecord"
        )
        cache_hit_rate = _validate_float(
            data, "cache_hit_rate", default=0.0, context="CaseRunRecord"
        )
        prefix_align = _validate_float(
            data,
            "prefix_alignment_rate",
            default=None,
            allow_none=True,
            context="CaseRunRecord",
        )
        assert (
            duration_seconds is not None
            and weighted_eq_tokens is not None
            and cache_hit_rate is not None
        )
        return cls(
            case_id=case_id,
            arm=arm,
            repeat_index=_validate_int(data, "repeat_index", context="CaseRunRecord"),
            status=str(data.get("status", "completed")),
            duration_seconds=duration_seconds,
            conversation_id=data.get("conversation_id"),
            by_model=by_model,
            phase_timings=phase_timings,
            weighted_eq_tokens=weighted_eq_tokens,
            sensitivity_eq_tokens=sensitivity_eq_tokens,
            cache_hit_rate=cache_hit_rate,
            prefix_alignment_rate=prefix_align,
            rounds=_validate_int(data, "rounds", context="CaseRunRecord"),
            reboots=_validate_int(data, "reboots", context="CaseRunRecord"),
            grade=grade,
            metrics_source=str(data.get("metrics_source", "transcript")),
            metadata=_validate_dict(data.get("metadata"), "metadata"),
        )


@dataclass
class BenchmarkRunSummary:
    """Top-level summary for a benchmark run."""

    schema_version: str = SCHEMA_VERSION
    run_id: str = ""
    created_at: str = ""
    plugin_version: str = ""
    git_commit: str = ""
    arms: list[str] = field(default_factory=list)
    cases: list[str] = field(default_factory=list)
    repeats: int = 1
    records: list[CaseRunRecord] = field(default_factory=list)
    aggregates: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "created_at": self.created_at,
            "plugin_version": self.plugin_version,
            "git_commit": self.git_commit,
            "arms": list(self.arms),
            "cases": list(self.cases),
            "repeats": self.repeats,
            "records": [r.to_dict() for r in self.records],
            "aggregates": dict(self.aggregates),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BenchmarkRunSummary:
        if not isinstance(data, dict):
            raise SchemaValidationError("BenchmarkRunSummary data must be a mapping")
        raw_records = data.get("records", [])
        if not isinstance(raw_records, list):
            raise SchemaValidationError("BenchmarkRunSummary: 'records' must be a list")
        repeats = _validate_int(
            data, "repeats", default=1, min_value=1, context="BenchmarkRunSummary"
        )
        return cls(
            schema_version=str(data.get("schema_version", SCHEMA_VERSION)),
            run_id=str(data.get("run_id", "")),
            created_at=str(data.get("created_at", "")),
            plugin_version=str(data.get("plugin_version", "")),
            git_commit=str(data.get("git_commit", "")),
            arms=_validate_str_list(data.get("arms", []), "arms"),
            cases=_validate_str_list(data.get("cases", []), "cases"),
            repeats=repeats,
            records=[CaseRunRecord.from_dict(item) for item in raw_records],
            aggregates=_validate_dict(data.get("aggregates"), "aggregates"),
        )


@dataclass
class BaselineSnapshot:
    """Sanitized version-controlled baseline snapshot."""

    schema_version: str = SCHEMA_VERSION
    name: str = ""
    created_at: str = ""
    plugin_version: str = ""
    git_commit: str = ""
    arms: list[str] = field(default_factory=list)
    cases: list[str] = field(default_factory=list)
    aggregates: dict[str, Any] = field(default_factory=dict)
    sanitized: bool = True

    def __post_init__(self) -> None:
        if self.sanitized is not True:
            raise SchemaValidationError(
                "BaselineSnapshot: 'sanitized' must be True"
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BaselineSnapshot:
        if not isinstance(data, dict):
            raise SchemaValidationError("BaselineSnapshot data must be a mapping")
        if data.get("sanitized") is not True:
            raise SchemaValidationError(
                "BaselineSnapshot: 'sanitized' must be explicitly True"
            )
        return cls(
            schema_version=str(data.get("schema_version", SCHEMA_VERSION)),
            name=str(data.get("name", "")),
            created_at=str(data.get("created_at", "")),
            plugin_version=str(data.get("plugin_version", "")),
            git_commit=str(data.get("git_commit", "")),
            arms=_validate_str_list(data.get("arms", []), "arms"),
            cases=_validate_str_list(data.get("cases", []), "cases"),
            aggregates=_validate_dict(data.get("aggregates"), "aggregates"),
            sanitized=True,
        )


def _is_valid_git_ref(ref: str) -> bool:
    if not ref or ".." in ref or ref.startswith("-") or ref.endswith("/"):
        return False
    return bool(_GIT_REF_RE.match(ref))


def _validate_str_map(value: Any, key: str) -> dict[str, str]:
    raw = _validate_dict(value, key)
    result: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            raise SchemaValidationError(f"field '{key}' keys must be non-empty strings")
        if not isinstance(v, str):
            raise SchemaValidationError(f"field '{key}[{k!r}]' must be a string")
        result[k.strip()] = v
    return result


def _validate_repo_source(value: Any) -> dict[str, Any]:
    raw = _validate_dict(value, "repo_source")
    if not raw:
        return {}
    default_mode = "external" if raw.get("repo_path") else "fixture"
    mode = str(raw.get("mode") or default_mode).strip().lower()
    if mode not in VALID_REPO_MODES:
        raise SchemaValidationError(
            f"CaseSpec.repo_source: invalid mode {mode!r}, expected one of {VALID_REPO_MODES}"
        )
    out: dict[str, Any] = {"mode": mode}
    if mode == "external":
        repo_path = _require_non_empty_str(raw, "repo_path", context="CaseSpec.repo_source")
        base_commit = _require_non_empty_str(raw, "base_commit", context="CaseSpec.repo_source")
        if not _is_valid_git_ref(base_commit):
            raise SchemaValidationError(
                f"CaseSpec.repo_source: invalid base_commit git ref {base_commit!r}"
            )
        out["repo_path"] = repo_path
        out["base_commit"] = base_commit
        if raw.get("target_commit") is not None:
            target_commit = _require_non_empty_str(
                raw, "target_commit", context="CaseSpec.repo_source"
            )
            if not _is_valid_git_ref(target_commit):
                raise SchemaValidationError(
                    f"CaseSpec.repo_source: invalid target_commit git ref {target_commit!r}"
                )
            out["target_commit"] = target_commit
        if "symlink_paths" in raw and raw["symlink_paths"] is not None:
            raw_links = _validate_str_list(raw["symlink_paths"], "repo_source.symlink_paths")
            cleaned_links: list[str] = []
            for item in raw_links:
                safe = _validate_safe_rel_path(item, "repo_source.symlink_paths")
                assert safe is not None
                if PurePosixPath(safe).parts and PurePosixPath(safe).parts[0] == ".git":
                    raise SchemaValidationError(
                        f"CaseSpec.repo_source.symlink_paths must not reference .git: {item!r}"
                    )
                cleaned_links.append(safe)
            out["symlink_paths"] = cleaned_links
    if "env" in raw and raw["env"] is not None:
        out["env"] = _validate_str_map(raw["env"], "repo_source.env")
    return out


def _validate_hidden_verification(value: Any) -> dict[str, Any]:
    raw = _validate_dict(value, "hidden_verification")
    if not raw:
        return {}
    mode = str(raw.get("mode") or "python_unittest").strip().lower()
    if mode not in VALID_HIDDEN_VERIFICATION_MODES:
        raise SchemaValidationError(
            f"CaseSpec.hidden_verification: invalid mode {mode!r}, "
            f"expected one of {VALID_HIDDEN_VERIFICATION_MODES}"
        )
    out: dict[str, Any] = {"mode": mode}
    if mode == "patch_and_command":
        commands = _validate_str_list(
            raw.get("commands"), "hidden_verification.commands", non_empty=True
        )
        out["commands"] = commands
        test_patch = _validate_safe_rel_path(
            raw.get("test_patch"), "hidden_verification.test_patch", allow_none=True
        )
        test_files_dir = _validate_safe_rel_path(
            raw.get("test_files_dir"), "hidden_verification.test_files_dir", allow_none=True
        )
        if test_patch is not None:
            out["test_patch"] = test_patch
        if test_files_dir is not None:
            out["test_files_dir"] = test_files_dir
        parser = str(raw.get("parser") or "auto").strip().lower()
        if parser not in VALID_HIDDEN_TEST_PARSERS:
            raise SchemaValidationError(
                f"CaseSpec.hidden_verification: invalid parser {parser!r}, "
                f"expected one of {VALID_HIDDEN_TEST_PARSERS}"
            )
        out["parser"] = parser
        if raw.get("timeout_seconds") is not None:
            t_val = raw["timeout_seconds"]
            if not isinstance(t_val, int) or isinstance(t_val, bool) or t_val <= 0:
                raise SchemaValidationError(
                    "CaseSpec.hidden_verification: 'timeout_seconds' must be a positive integer"
                )
            out["timeout_seconds"] = t_val
        if "env" in raw and raw["env"] is not None:
            out["env"] = _validate_str_map(raw["env"], "hidden_verification.env")
        if "standards_commands" in raw and raw["standards_commands"] is not None:
            out["standards_commands"] = _validate_str_list(
                raw["standards_commands"], "hidden_verification.standards_commands"
            )
    return out


def validate_case_spec(data: dict[str, Any]) -> CaseSpec:
    """Validate a raw case specification mapping and return a ``CaseSpec``."""
    if not isinstance(data, dict):
        raise SchemaValidationError("CaseSpec data must be a mapping")

    case_id = _require_non_empty_str(data, "case_id", context="CaseSpec")
    if not _CASE_ID_RE.match(case_id):
        raise SchemaValidationError(
            f"CaseSpec: invalid case_id {case_id!r} (expected alphanumeric/._-)"
        )
    title = _require_non_empty_str(data, "title", context="CaseSpec")
    expected_tier = _require_non_empty_str(data, "expected_tier", context="CaseSpec")
    if expected_tier not in VALID_TIERS:
        raise SchemaValidationError(
            f"CaseSpec: invalid expected_tier {expected_tier!r}, expected one of {VALID_TIERS}"
        )
    kind = _require_non_empty_str(data, "kind", context="CaseSpec")
    if kind not in VALID_CASE_KINDS:
        raise SchemaValidationError(
            f"CaseSpec: invalid kind {kind!r}, expected one of {VALID_CASE_KINDS}"
        )
    suite_tags = _validate_str_list(data.get("suite_tags"), "suite_tags", non_empty=True)
    prompt_file = _validate_safe_rel_path(data.get("prompt_file"), "prompt_file")
    hidden_verification = _validate_hidden_verification(data.get("hidden_verification"))
    hv_mode = str(hidden_verification.get("mode") or "python_unittest")
    hidden_tests_dir = _validate_safe_rel_path(
        data.get("hidden_tests_dir"),
        "hidden_tests_dir",
        allow_none=(hv_mode == "patch_and_command"),
    )
    standards_check_script = _validate_safe_rel_path(
        data.get("standards_check_script"),
        "standards_check_script",
        allow_none=True,
    )

    timeout_seconds = data.get("timeout_seconds", 600)
    if (
        not isinstance(timeout_seconds, int)
        or isinstance(timeout_seconds, bool)
        or timeout_seconds <= 0
    ):
        raise SchemaValidationError(
            "CaseSpec: 'timeout_seconds' must be a positive integer"
        )

    raw_dirty = _validate_dict(data.get("preset_dirty_files"), "preset_dirty_files")
    preset_dirty_files: dict[str, str] = {}
    for rel_path, content in raw_dirty.items():
        safe_path = _validate_safe_rel_path(rel_path, "preset_dirty_files key")
        assert safe_path is not None
        if not isinstance(content, str):
            raise SchemaValidationError(
                f"CaseSpec: preset_dirty_files[{safe_path!r}] content must be a string"
            )
        preset_dirty_files[safe_path] = content

    preset_patch = _validate_safe_rel_path(
        data.get("preset_patch"), "preset_patch", allow_none=True
    )
    preset_handoff_dir = _validate_safe_rel_path(
        data.get("preset_handoff_dir"), "preset_handoff_dir", allow_none=True
    )
    defect_manifest = _validate_safe_rel_path(
        data.get("defect_manifest"), "defect_manifest", allow_none=True
    )
    base_patch = _validate_safe_rel_path(
        data.get("base_patch"), "base_patch", allow_none=True
    )
    preset_overlay_dir = _validate_safe_rel_path(
        data.get("preset_overlay_dir"), "preset_overlay_dir", allow_none=True
    )
    repo_source = _validate_repo_source(data.get("repo_source"))

    expected_routing_hints = _validate_dict(
        data.get("expected_routing_hints"), "expected_routing_hints"
    )
    workflow_args = _validate_dict(data.get("workflow_args"), "workflow_args")
    applicable_arms = _validate_str_list(
        data.get("applicable_arms", []), "applicable_arms"
    )

    assert prompt_file is not None
    return CaseSpec(
        case_id=case_id,
        title=title,
        expected_tier=expected_tier,
        kind=kind,
        suite_tags=suite_tags,
        prompt_file=prompt_file,
        hidden_tests_dir=hidden_tests_dir,
        standards_check_script=standards_check_script,
        timeout_seconds=timeout_seconds,
        preset_dirty_files=preset_dirty_files,
        preset_patch=preset_patch,
        preset_handoff_dir=preset_handoff_dir,
        defect_manifest=defect_manifest,
        expected_routing_hints=expected_routing_hints,
        workflow_args=workflow_args,
        applicable_arms=applicable_arms,
        base_patch=base_patch,
        preset_overlay_dir=preset_overlay_dir,
        repo_source=repo_source,
        hidden_verification=hidden_verification,
    )


def parse_arm_spec(raw: str) -> ArmSpec:
    """Parse an arm specification string into an ``ArmSpec``.

    Supported forms:
      - ``pdd:balanced`` / ``pdd:economy`` / ``pdd:quality``
      - ``pdd@v2.1.6:economy``
      - ``pdd:balanced:override=cache_ttl_tiered=false;max_rounds=2``
      - ``pdd:balanced:override=k1=v1,k2=v2``
      - ``baseline:neon-high`` / ``baseline:helium-high`` / ``baseline:neon``
    """
    if not isinstance(raw, str) or not raw.strip():
        raise SchemaValidationError("arm spec must be a non-empty string")
    cleaned = raw.strip()
    if any(ch.isspace() for ch in cleaned):
        raise SchemaValidationError(f"arm spec must not contain whitespace: {raw!r}")

    parts = cleaned.split(":")
    if len(parts) < 2:
        raise SchemaValidationError(
            f"invalid arm spec {raw!r}: expected '<kind>:<spec>'"
        )

    head = parts[0]
    git_ref: str | None = None
    if "@" in head:
        kind, ref_part = head.split("@", 1)
        if not _is_valid_git_ref(ref_part):
            raise SchemaValidationError(
                f"invalid git_ref {ref_part!r} in arm spec {raw!r}"
            )
        git_ref = ref_part
    else:
        kind = head

    if kind not in VALID_ARM_KINDS:
        raise SchemaValidationError(
            f"unknown arm kind {kind!r} in {raw!r}; expected one of {VALID_ARM_KINDS}"
        )

    if kind == "pdd":
        profile = parts[1]
        if profile not in VALID_PDD_PROFILES:
            raise SchemaValidationError(
                f"invalid pdd profile {profile!r} in {raw!r}; "
                f"expected one of {VALID_PDD_PROFILES}"
            )
        overrides: dict[str, Any] = {}
        for extra in parts[2:]:
            if not extra.startswith("override="):
                raise SchemaValidationError(
                    f"invalid pdd modifier {extra!r} in {raw!r}; expected 'override=k=v'"
                )
            overrides.update(_parse_override_pairs(extra[len("override="):]))
        return ArmSpec(
            raw=cleaned,
            kind="pdd",
            profile=profile,
            git_ref=git_ref,
            model=None,
            effort=None,
            overrides=overrides,
        )

    # baseline arm
    if git_ref is not None:
        raise SchemaValidationError(
            f"baseline arm spec must not include @git_ref: {raw!r}"
        )
    if len(parts) != 2:
        raise SchemaValidationError(
            f"invalid baseline arm spec {raw!r}: expected 'baseline:<model>' or 'baseline:<model>-<effort>'"
        )
    target = parts[1]
    if not target:
        raise SchemaValidationError(f"baseline arm spec missing model: {raw!r}")
    if "-" in target:
        model, effort = target.rsplit("-", 1)
        if not model or not effort:
            raise SchemaValidationError(
                f"invalid baseline model-effort {target!r} in {raw!r}"
            )
    else:
        model, effort = target, None
    return ArmSpec(
        raw=cleaned,
        kind="baseline",
        profile=None,
        git_ref=None,
        model=model,
        effort=effort,
        overrides={},
    )


def load_pricing_config(path: Path | str | None = None) -> dict[str, Any]:
    """Load and minimally validate the benchmark pricing configuration JSON."""
    pricing_path = Path(path) if path is not None else DEFAULT_PRICING_PATH
    if not pricing_path.is_file():
        raise SchemaValidationError(f"pricing config not found: {pricing_path}")
    try:
        data = json.loads(pricing_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SchemaValidationError(
            f"failed to load pricing config {pricing_path}: {exc}"
        ) from exc

    if not isinstance(data, dict):
        raise SchemaValidationError("pricing config root must be a JSON object")
    default_profile = data.get("default_profile")
    profiles = data.get("sensitivity_profiles")
    if not isinstance(default_profile, str) or not default_profile:
        raise SchemaValidationError("pricing config missing valid 'default_profile'")
    if not isinstance(profiles, dict) or not profiles:
        raise SchemaValidationError(
            "pricing config missing non-empty 'sensitivity_profiles'"
        )
    if default_profile not in profiles:
        raise SchemaValidationError(
            f"default_profile {default_profile!r} not found in 'sensitivity_profiles'"
        )
    model_families = data.get("model_families")
    if not isinstance(model_families, dict) or not model_families:
        raise SchemaValidationError(
            "pricing config missing non-empty 'model_families'"
        )
    unknown_family = data.get("unknown_family", "unknown")
    if not isinstance(unknown_family, str) or not unknown_family.strip():
        raise SchemaValidationError(
            "pricing config 'unknown_family' must be a non-empty string"
        )
    required_token_weight_keys = ("uncached_input", "cache_read", "output")
    required_family_keys = tuple(model_families.keys()) + (
        (unknown_family,) if unknown_family not in model_families else ()
    )
    for profile_name, profile_cfg in profiles.items():
        if not isinstance(profile_cfg, dict):
            raise SchemaValidationError(
                f"sensitivity_profiles[{profile_name!r}] must be a JSON object"
            )
        token_weights = profile_cfg.get("token_weights")
        if not isinstance(token_weights, dict):
            raise SchemaValidationError(
                f"sensitivity_profiles[{profile_name!r}].token_weights must be a JSON object"
            )
        for weight_key in required_token_weight_keys:
            _validate_float(
                token_weights,
                weight_key,
                required=True,
                min_value=0.0,
                context=f"sensitivity_profiles[{profile_name!r}].token_weights",
            )
        family_multipliers = profile_cfg.get("family_multipliers")
        if not isinstance(family_multipliers, dict):
            raise SchemaValidationError(
                f"sensitivity_profiles[{profile_name!r}].family_multipliers must be a JSON object"
            )
        for family_key in required_family_keys:
            if family_key not in family_multipliers:
                raise SchemaValidationError(
                    f"sensitivity_profiles[{profile_name!r}].family_multipliers: "
                    f"missing required key {family_key!r}"
                )
        for family_key in family_multipliers:
            _validate_float(
                family_multipliers,
                family_key,
                required=True,
                min_value=0.0,
                context=f"sensitivity_profiles[{profile_name!r}].family_multipliers",
            )
    return data


def resolve_model_family(model_name: str, pricing: dict[str, Any]) -> str:
    """Resolve a display name, CLI ID, fallback tier, or 0-token bucket to a family name."""
    unknown = str(pricing.get("unknown_family", "unknown"))
    if not isinstance(model_name, str) or not model_name.strip():
        return unknown
    normalized = model_name.strip().lower()

    families = pricing.get("model_families")
    if not isinstance(families, dict):
        return unknown

    # 1. Check zero_token prefix buckets first (e.g. "0-token-gate")
    zero_cfg = families.get("zero_token")
    if isinstance(zero_cfg, dict):
        for pat in zero_cfg.get("patterns", []):
            if isinstance(pat, str) and pat and normalized.startswith(pat.lower()):
                return "zero_token"

    # 2. Exact match against display_names or cli_ids (prevents Orchestrator (Neon) -> neon)
    for family, cfg in families.items():
        if not isinstance(cfg, dict):
            continue
        for key in ("display_names", "cli_ids"):
            for entry in cfg.get(key, []):
                if isinstance(entry, str) and entry.strip().lower() == normalized:
                    return str(family)

    # 3. Fallback tier names (flash_lite, flash, pro, inherit)
    fallback_tiers = pricing.get("fallback_tiers")
    if isinstance(fallback_tiers, dict):
        for tier, mapped_family in fallback_tiers.items():
            if isinstance(tier, str) and tier.strip().lower() == normalized:
                return str(mapped_family)

    # 4. Pattern match (prefer orchestrator before neon/carbon if overlapping)
    ordered_families = sorted(
        families.items(),
        key=lambda item: (0 if item[0] == "orchestrator" else 1, item[0]),
    )
    for family, cfg in ordered_families:
        if family == "zero_token" or not isinstance(cfg, dict):
            continue
        for pat in cfg.get("patterns", []):
            if isinstance(pat, str) and pat and pat.lower() in normalized:
                return str(family)

    return unknown
