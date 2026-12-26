"""Sanitized baseline snapshots, multi-dimensional comparison, and Markdown reports (T-09).

Zero external dependencies: Python 3.9+ standard library only.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from benchmarks.engine.schema import (
    BaselineSnapshot,
    BenchmarkRunSummary,
    CaseRunRecord,
    ModelUsage,
    SCHEMA_VERSION,
    SchemaValidationError,
    load_pricing_config,
)
from benchmarks.engine.transcript_analyzer import (
    LocalScanReport,
    LocalSessionSummary,
    RunAnalysisResult,
    analyze_run,
    calculate_weighted_eq_tokens,
    sanitize_payload,
    sanitize_text,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_BASELINES_DIR = REPO_ROOT / "benchmarks" / "baselines"

_UNIX_HOME_RE = re.compile(r"(?:file://)?/(?:Users|home)/[^\s'\",;:)}\]>]+")
_WIN_HOME_RE = re.compile(r"[A-Za-z]:\\Users\\[^\s'\",;:)}\]>]+", re.IGNORECASE)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SENSITIVE_KEYS = frozenset(
    {
        "conversation_id",
        "conversationId",
        "session_id",
        "sessionId",
        "workspace_dir",
        "temp_root",
        "bare_remote_dir",
        "stdout_path",
        "stderr_path",
        "manifest_path",
        "script_temp_dir",
        "script_path",
        "external_repo_path",
        "case_dir",
        "run_dir",
    }
)


class ReporterError(RuntimeError):
    """Raised when loading, sanitizing, or comparing benchmark artifacts fails."""


# ---------------------------------------------------------------------------
# Deep sanitization
# ---------------------------------------------------------------------------


def _scrub_string(value: str, raw_session_ids: Sequence[str]) -> str:
    cleaned = sanitize_text(value)
    for sid in raw_session_ids:
        if sid and len(sid) >= 4:
            cleaned = cleaned.replace(sid, "<session>")
    cleaned = _UNIX_HOME_RE.sub("<path>", cleaned)
    cleaned = _WIN_HOME_RE.sub("<path>", cleaned)
    cleaned = _UUID_RE.sub("<session>", cleaned)
    return cleaned


def deep_sanitize(obj: Any, *, raw_session_ids: Sequence[str] = ()) -> Any:
    """Recursively strip sensitive keys, local paths, usernames, and raw session IDs."""
    pre = sanitize_payload(obj)

    def _walk(node: Any) -> Any:
        if isinstance(node, str):
            return _scrub_string(node, raw_session_ids)
        if isinstance(node, Mapping):
            out: dict[str, Any] = {}
            for k, v in node.items():
                key_str = str(k)
                if key_str in _SENSITIVE_KEYS:
                    continue
                safe_key = _scrub_string(key_str, raw_session_ids)
                out[safe_key] = _walk(v)
            return out
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, tuple):
            return [_walk(item) for item in node]
        return node

    return _walk(pre)


def _median(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def _merge_by_model(items: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for bucket_map in items:
        if not isinstance(bucket_map, Mapping):
            continue
        for model_key, usage in bucket_map.items():
            if not isinstance(usage, Mapping):
                continue
            target = merged.setdefault(
                str(model_key),
                {
                    "model": str(usage.get("model") or model_key),
                    "input_tokens": 0,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                    "eff_in": 0.0,
                    "cold_start_in": 0,
                    "calls": 0,
                    "cache_hit_rate": 0.0,
                },
            )
            target["input_tokens"] += int(usage.get("input_tokens") or 0)
            target["cache_read_tokens"] += int(usage.get("cache_read_tokens") or 0)
            target["output_tokens"] += int(usage.get("output_tokens") or 0)
            target["eff_in"] += float(usage.get("eff_in") or 0.0)
            target["cold_start_in"] += int(usage.get("cold_start_in") or 0)
            target["calls"] += int(usage.get("calls") or 0)
    for target in merged.values():
        denom = target["input_tokens"] + target["cache_read_tokens"]
        target["cache_hit_rate"] = (
            round(target["cache_read_tokens"] / denom, 4) if denom > 0 else 0.0
        )
        target["eff_in"] = round(target["eff_in"], 2)
    return merged


def _record_tier(record: CaseRunRecord) -> str:
    explicit = str(record.metadata.get("expected_tier") or "").strip().upper()
    if record.case_id.upper().startswith("X-"):
        return "X"
    if explicit:
        return explicit
    prefix = record.case_id.split("-", 1)[0].upper()
    return prefix if prefix in {"S", "M", "L", "X"} else "OTHER"


def _build_case_arm_entry(
    recs: Sequence[CaseRunRecord],
    pricing: dict[str, Any],
) -> dict[str, Any]:
    total = len(recs)
    passed = sum(1 for r in recs if r.grade is not None and r.grade.quality_gate_passed)
    by_model_merged = _merge_by_model(
        [{k: v.to_dict() for k, v in r.by_model.items()} for r in recs]
    )
    if total > 1:
        for target in by_model_merged.values():
            target["input_tokens"] = int(round(target["input_tokens"] / total))
            target["cache_read_tokens"] = int(round(target["cache_read_tokens"] / total))
            target["output_tokens"] = int(round(target["output_tokens"] / total))
            target["eff_in"] = round(target["eff_in"] / total, 2)
            target["cold_start_in"] = int(round(target["cold_start_in"] / total))
            target["calls"] = int(round(target["calls"] / total))
            denom = target["input_tokens"] + target["cache_read_tokens"]
            target["cache_hit_rate"] = (
                round(target["cache_read_tokens"] / denom, 4) if denom > 0 else 0.0
            )
    # Average per-run raw totals for apples-to-apples comparison across repeat counts
    calls = round(
        sum(
            int(r.metadata.get("total_calls", sum(u.calls for u in r.by_model.values())))
            for r in recs
        )
        / total,
        2,
    ) if total else 0.0
    eff_in = round(
        sum(
            float(r.metadata.get("total_eff_in", sum(u.eff_in for u in r.by_model.values())))
            for r in recs
        )
        / total,
        2,
    ) if total else 0.0
    cold_start_in = round(
        sum(
            float(
                r.metadata.get(
                    "total_cold_start_in",
                    sum(u.cold_start_in for u in r.by_model.values()),
                )
            )
            for r in recs
        )
        / total,
        2,
    ) if total else 0.0
    sens_keys = list(pricing.get("sensitivity_profiles", {}).keys())
    for r in recs:
        for k in r.sensitivity_eq_tokens.keys():
            if k not in sens_keys:
                sens_keys.append(k)
    sens_medians = {
        k: round(
            _median([r.sensitivity_eq_tokens[k] for r in recs if k in r.sensitivity_eq_tokens]),
            2,
        )
        for k in sens_keys
        if any(k in r.sensitivity_eq_tokens for r in recs)
    }
    prefix_vals = [
        float(r.prefix_alignment_rate)
        for r in recs
        if r.prefix_alignment_rate is not None
    ]
    r1_vals = [
        1.0 if bool(r.metadata.get("first_pass_approved")) else 0.0
        for r in recs
        if r.metadata.get("first_pass_approved") is not None
    ]
    phase_map: dict[str, list[float]] = defaultdict(list)
    for r in recs:
        for pt in r.phase_timings:
            phase_map[pt.phase].append(float(pt.duration_seconds))
    phase_medians = {
        phase: round(_median(vals), 3) for phase, vals in sorted(phase_map.items())
    }
    failure_reasons: list[str] = []
    for r in recs:
        if r.grade is not None and not r.grade.quality_gate_passed:
            for reason in r.grade.failure_reasons:
                if reason not in failure_reasons:
                    failure_reasons.append(reason)

    return {
        "case_id": recs[0].case_id,
        "arm": recs[0].arm,
        "tier": _record_tier(recs[0]),
        "total_count": total,
        "pass_count": passed,
        "quality_gate_passed": (total > 0 and passed == total),
        "weighted_eq_tokens": round(_median([r.weighted_eq_tokens for r in recs]), 2),
        "sensitivity_eq_tokens": sens_medians,
        "duration_seconds": round(_median([r.duration_seconds for r in recs]), 3),
        "phase_timings": phase_medians,
        "calls": calls,
        "eff_in": eff_in,
        "cold_start_in": cold_start_in,
        "cache_hit_rate": round(_median([r.cache_hit_rate for r in recs]), 4),
        "prefix_alignment_rate": (
            round(_median(prefix_vals), 4) if prefix_vals else None
        ),
        "reboots": round(_median([float(r.reboots) for r in recs]), 2),
        "r1_pass_rate": round(sum(r1_vals) / len(r1_vals), 4) if r1_vals else None,
        "by_model": by_model_merged,
        "failure_reasons": failure_reasons,
    }


def _load_summary(run_source: BenchmarkRunSummary | Path | str) -> BenchmarkRunSummary:
    if isinstance(run_source, BenchmarkRunSummary):
        return run_source
    target = Path(run_source).resolve()
    summary_path = target / "summary.json" if target.is_dir() else target
    if not summary_path.is_file():
        raise ReporterError(f"summary.json not found: {summary_path}")
    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReporterError(f"failed to load summary {summary_path}: {exc}") from exc
    return BenchmarkRunSummary.from_dict(data)


def _format_pct(delta_pct: float | None) -> str:
    if delta_pct is None:
        return "—"
    sign = "+" if delta_pct > 0 else ""
    return f"{sign}{delta_pct:.1f}%"


def _delta_pct(before: float, after: float) -> float | None:
    if before == 0:
        if after == 0:
            return 0.0
        return None
    return round(((after - before) / before) * 100.0, 2)


# ---------------------------------------------------------------------------
# Stage 1: Snapshot
# ---------------------------------------------------------------------------


def _render_snapshot_markdown(snapshot: BaselineSnapshot) -> str:
    lines: list[str] = [
        f"# 基准基线快照：{snapshot.name}",
        "",
        f"- **Schema 版本**：`{snapshot.schema_version}`",
        f"- **插件版本**：`{snapshot.plugin_version or 'unknown'}`",
        f"- **Git Commit**：`{snapshot.git_commit or 'unknown'}`",
        f"- **创建时间**：`{snapshot.created_at}`",
        f"- **已脱敏（sanitized）**：`{snapshot.sanitized}`",
        f"- **覆盖 Arm**：{', '.join(f'`{a}`' for a in snapshot.arms) or '—'}",
        f"- **覆盖用例**：{', '.join(f'`{c}`' for c in snapshot.cases) or '—'}",
        "",
        "## 分用例与 Arm 汇总",
        "",
        "| Case | Tier | Arm | 质量门禁 | 加权 Eq Tokens | 耗时 (s) | Calls | 缓存命中率 | 前缀对齐率 | Reboots |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    by_case_arm = snapshot.aggregates.get("by_case_arm") or {}
    for _, entry in sorted(by_case_arm.items()):
        if not isinstance(entry, Mapping):
            continue
        gate = "PASS" if entry.get("quality_gate_passed") else "⚠️ FAIL"
        prefix = entry.get("prefix_alignment_rate")
        prefix_str = f"{float(prefix) * 100:.1f}%" if prefix is not None else "—"
        lines.append(
            f"| `{entry.get('case_id', '')}` | {entry.get('tier', '')} | `{entry.get('arm', '')}` "
            f"| {gate} | {float(entry.get('weighted_eq_tokens') or 0.0):,.1f} "
            f"| {float(entry.get('duration_seconds') or 0.0):.2f} "
            f"| {float(entry.get('calls') or 0.0):.1f} "
            f"| {float(entry.get('cache_hit_rate') or 0.0) * 100:.1f}% "
            f"| {prefix_str} | {float(entry.get('reboots') or 0.0):.1f} |"
        )
    lines.append("")
    return "\n".join(lines)


def create_snapshot(
    run_source: BenchmarkRunSummary | Path | str,
    name: str,
    *,
    baselines_dir: Path | str = DEFAULT_BASELINES_DIR,
    pricing: dict[str, Any] | None = None,
) -> tuple[BaselineSnapshot, Path, Path]:
    """Create a strictly sanitized baseline snapshot JSON + Markdown pair."""
    if not _SAFE_NAME_RE.match(name):
        raise ReporterError(
            f"invalid snapshot name {name!r}: expected alphanumeric/._- without path separators"
        )
    summary = _load_summary(run_source)
    pricing_cfg = pricing if pricing is not None else load_pricing_config()

    raw_session_ids = [
        r.conversation_id for r in summary.records if isinstance(r.conversation_id, str) and r.conversation_id
    ]

    grouped: dict[str, list[CaseRunRecord]] = defaultdict(list)
    for rec in summary.records:
        grouped[f"{rec.case_id}::{rec.arm}"].append(rec)

    by_case_arm: dict[str, Any] = {}
    for key, recs in sorted(grouped.items()):
        by_case_arm[key] = _build_case_arm_entry(recs, pricing_cfg)

    raw_aggregates: dict[str, Any] = {
        "source_aggregates": dict(summary.aggregates),
        "records_count": len(summary.records),
        "by_case_arm": by_case_arm,
    }
    clean_aggregates = deep_sanitize(raw_aggregates, raw_session_ids=raw_session_ids)
    clean_arms = [str(deep_sanitize(a, raw_session_ids=raw_session_ids)) for a in summary.arms]
    clean_cases = [str(deep_sanitize(c, raw_session_ids=raw_session_ids)) for c in summary.cases]

    snapshot = BaselineSnapshot(
        schema_version=SCHEMA_VERSION,
        name=name,
        created_at=str(deep_sanitize(summary.created_at, raw_session_ids=raw_session_ids)),
        plugin_version=str(
            deep_sanitize(summary.plugin_version, raw_session_ids=raw_session_ids)
        ),
        git_commit=str(deep_sanitize(summary.git_commit, raw_session_ids=raw_session_ids)),
        arms=clean_arms,
        cases=clean_cases,
        aggregates=clean_aggregates,
        sanitized=True,
    )

    out_dir = Path(baselines_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{name}.json"
    md_path = out_dir / f"{name}.md"

    serialized = json.dumps(snapshot.to_dict(), ensure_ascii=False, indent=2) + "\n"
    md_text = _scrub_string(_render_snapshot_markdown(snapshot), raw_session_ids)

    json_path.write_text(serialized, encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    return snapshot, json_path, md_path


# ---------------------------------------------------------------------------
# Stage 2: Comparison engine
# ---------------------------------------------------------------------------


def _analyze_transcript_file(
    tx_path: Path,
    pricing: dict[str, Any],
) -> RunAnalysisResult:
    tmp_root = Path(tempfile.mkdtemp(prefix="agy-pdd-txcmp-"))
    try:
        sid = "cmp-session-0"
        target = tmp_root / sid / ".system_generated" / "logs" / "transcript.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tx_path, target)
        return analyze_run(conversation_id=sid, brain_dir=tmp_root, pricing=pricing)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def _normalize_entries_from_source(
    source: BenchmarkRunSummary | BaselineSnapshot | Path | str,
    arm_filter: str | None,
    pricing: dict[str, Any],
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Load any supported comparison source into ``(label, {case_id: entry})``."""
    # Case 1: in-memory dataclass objects
    if isinstance(source, BaselineSnapshot):
        by_ca = source.aggregates.get("by_case_arm") or {}
        return _select_case_arm_entries(
            f"snapshot:{source.name}",
            by_ca,
            arm_filter,
        )
    if isinstance(source, BenchmarkRunSummary):
        grouped: dict[str, list[CaseRunRecord]] = defaultdict(list)
        for rec in source.records:
            grouped[f"{rec.case_id}::{rec.arm}"].append(rec)
        by_ca = {k: _build_case_arm_entry(v, pricing) for k, v in grouped.items()}
        return _select_case_arm_entries(
            f"run:{source.run_id or 'summary'}",
            by_ca,
            arm_filter,
        )

    target = Path(source).resolve()
    if target.is_dir():
        summary_file = target / "summary.json"
        if summary_file.is_file():
            return _normalize_entries_from_source(summary_file, arm_filter, pricing)
        tx_file = target / ".system_generated" / "logs" / "transcript.jsonl"
        if tx_file.is_file():
            return _normalize_entries_from_source(tx_file, arm_filter, pricing)
        raise ReporterError(f"unsupported comparison directory: {target}")

    if not target.is_file():
        raise ReporterError(f"comparison source not found: {target}")

    if target.suffix == ".jsonl":
        analysis = _analyze_transcript_file(target, pricing)
        entry = {
            "case_id": target.stem,
            "arm": arm_filter or "transcript",
            "tier": str((analysis.workflow_meta or {}).get("tier") or "ALL").upper(),
            "total_count": 1,
            "pass_count": 1,
            "quality_gate_passed": True,
            "weighted_eq_tokens": round(analysis.weighted_eq_tokens, 2),
            "sensitivity_eq_tokens": dict(analysis.sensitivity_eq_tokens),
            "duration_seconds": round(analysis.duration_seconds, 3),
            "phase_timings": {pt.phase: round(pt.duration_seconds, 3) for pt in analysis.phase_timings},
            "calls": float(analysis.total_calls),
            "eff_in": round(analysis.total_eff_in, 2),
            "cold_start_in": float(analysis.total_cold_start_in),
            "cache_hit_rate": round(analysis.cache_hit_rate, 4),
            "prefix_alignment_rate": analysis.prefix_alignment.alignment_rate,
            "reboots": float(analysis.reboots),
            "r1_pass_rate": (
                1.0 if analysis.first_pass_approved is True
                else (0.0 if analysis.first_pass_approved is False else None)
            ),
            "by_model": {k: v.to_dict() for k, v in analysis.by_model.items()},
            "failure_reasons": [],
        }
        return f"transcript:{target.name}", {target.stem: entry}

    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReporterError(f"failed to parse JSON source {target}: {exc}") from exc

    if isinstance(data, dict) and data.get("sanitized") is True and "records" not in data:
        snap = BaselineSnapshot.from_dict(data)
        return _normalize_entries_from_source(snap, arm_filter, pricing)
    try:
        summary = BenchmarkRunSummary.from_dict(data)
        return _normalize_entries_from_source(summary, arm_filter, pricing)
    except SchemaValidationError as exc:
        raise ReporterError(f"unsupported JSON artifact {target}: {exc}") from exc


def _select_case_arm_entries(
    base_label: str,
    by_ca: Mapping[str, Any],
    arm_filter: str | None,
) -> tuple[str, dict[str, dict[str, Any]]]:
    entries: list[dict[str, Any]] = [
        dict(v) for v in by_ca.values() if isinstance(v, Mapping)
    ]
    if arm_filter:
        filtered = [e for e in entries if str(e.get("arm")) == arm_filter]
        if not filtered:
            available = sorted({str(e.get("arm")) for e in entries})
            raise ReporterError(
                f"arm {arm_filter!r} not found in {base_label}; available={available}"
            )
        entries = filtered
        label = f"{base_label} [{arm_filter}]"
        key_by_case_arm = False
    else:
        arms_present = sorted({str(e.get("arm")) for e in entries})
        label = f"{base_label} [{arms_present[0]}]" if len(arms_present) == 1 else base_label
        key_by_case_arm = len(arms_present) > 1

    by_key: dict[str, dict[str, Any]] = {}
    for e in sorted(
        entries,
        key=lambda item: (str(item.get("case_id") or ""), str(item.get("arm") or "")),
    ):
        cid = str(e.get("case_id") or "")
        arm = str(e.get("arm") or "")
        key = f"{cid}::{arm}" if key_by_case_arm else cid
        if cid and key not in by_key:
            by_key[key] = e
    return label, by_key


def _aggregate_entries(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if not entries:
        return {
            "count": 0,
            "pass_count": 0,
            "weighted_eq_tokens": 0.0,
            "sensitivity_eq_tokens": {},
            "duration_seconds": 0.0,
            "phase_timings": {},
            "calls": 0.0,
            "eff_in": 0.0,
            "cold_start_in": 0.0,
            "cache_hit_rate": 0.0,
            "prefix_alignment_rate": None,
            "reboots": 0.0,
            "r1_pass_rate": None,
            "by_model": {},
        }
    sens_keys: list[str] = []
    for e in entries:
        for k in (e.get("sensitivity_eq_tokens") or {}).keys():
            if k not in sens_keys:
                sens_keys.append(k)
    sens_totals = {
        k: round(
            sum(float((e.get("sensitivity_eq_tokens") or {}).get(k) or 0.0) for e in entries),
            2,
        )
        for k in sens_keys
    }
    prefix_vals = [
        float(e["prefix_alignment_rate"])
        for e in entries
        if e.get("prefix_alignment_rate") is not None
    ]
    r1_vals = [
        float(e["r1_pass_rate"])
        for e in entries
        if e.get("r1_pass_rate") is not None
    ]
    phase_keys = sorted(
        {
            str(k)
            for e in entries
            for k in (e.get("phase_timings") or {}).keys()
        }
    )
    phase_totals = {
        k: round(
            sum(float((e.get("phase_timings") or {}).get(k) or 0.0) for e in entries),
            3,
        )
        for k in phase_keys
    }
    return {
        "count": len(entries),
        "pass_count": sum(1 for e in entries if e.get("quality_gate_passed") is True),
        "weighted_eq_tokens": round(
            sum(float(e.get("weighted_eq_tokens") or 0.0) for e in entries), 2
        ),
        "sensitivity_eq_tokens": sens_totals,
        "duration_seconds": round(
            sum(float(e.get("duration_seconds") or 0.0) for e in entries), 3
        ),
        "phase_timings": phase_totals,
        "calls": round(sum(float(e.get("calls") or 0.0) for e in entries), 2),
        "eff_in": round(sum(float(e.get("eff_in") or 0.0) for e in entries), 2),
        "cold_start_in": round(
            sum(float(e.get("cold_start_in") or 0.0) for e in entries), 2
        ),
        "cache_hit_rate": round(
            sum(float(e.get("cache_hit_rate") or 0.0) for e in entries) / len(entries),
            4,
        ),
        "prefix_alignment_rate": (
            round(sum(prefix_vals) / len(prefix_vals), 4) if prefix_vals else None
        ),
        "reboots": round(sum(float(e.get("reboots") or 0.0) for e in entries), 2),
        "r1_pass_rate": (
            round(sum(r1_vals) / len(r1_vals), 4) if r1_vals else None
        ),
        "by_model": _merge_by_model([e.get("by_model") or {} for e in entries]),
    }


def _direction_consistency(sensitivity_rows: Sequence[Mapping[str, Any]]) -> str:
    signs: set[int] = set()
    for row in sensitivity_rows:
        pct = row.get("delta_pct")
        if pct is None:
            continue
        if float(pct) < -0.5:
            signs.add(-1)
        elif float(pct) > 0.5:
            signs.add(1)
        else:
            signs.add(0)
    if not signs:
        return "—"
    if len(signs) == 1:
        return "✅ 方向一致"
    if signs == {-1, 0} or signs == {1, 0}:
        return "✅ 方向一致（含持平）"
    return "⚠️ 方向分化"


def build_comparison_data(
    before: BenchmarkRunSummary | BaselineSnapshot | Path | str,
    after: BenchmarkRunSummary | BaselineSnapshot | Path | str,
    *,
    before_arm: str | None = None,
    after_arm: str | None = None,
    pricing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute structured multi-dimensional comparison between two benchmark sources."""
    pricing_cfg = pricing if pricing is not None else load_pricing_config()
    before_label, before_map = _normalize_entries_from_source(before, before_arm, pricing_cfg)
    after_label, after_map = _normalize_entries_from_source(after, after_arm, pricing_cfg)

    # Support direct transcript vs transcript even when filenames differ
    if (
        len(before_map) == 1
        and len(after_map) == 1
        and set(before_map.keys()) != set(after_map.keys())
        and before_label.startswith("transcript:")
        and after_label.startswith("transcript:")
    ):
        b_entry = next(iter(before_map.values()))
        a_entry = next(iter(after_map.values()))
        paired = [("session", b_entry, a_entry)]
    else:
        before_arms = {str(e.get("arm") or "") for e in before_map.values()}
        after_arms = {str(e.get("arm") or "") for e in after_map.values()}
        use_case_arm_key = (
            before_arm is None
            and after_arm is None
            and (len(before_arms) > 1 or len(after_arms) > 1)
        )
        if (
            (before_arm is not None and after_arm is None and len(after_arms) > 1)
            or (after_arm is not None and before_arm is None and len(before_arms) > 1)
        ):
            raise ReporterError(
                f"ambiguous multi-arm comparison between {before_label} "
                f"(arms={sorted(before_arms)}) and {after_label} "
                f"(arms={sorted(after_arms)}); pass both --before-arm and --after-arm explicitly"
            )
        if use_case_arm_key:
            b_norm = {
                f"{e.get('case_id')}::{e.get('arm')}": e
                for e in before_map.values()
                if e.get("case_id")
            }
            a_norm = {
                f"{e.get('case_id')}::{e.get('arm')}": e
                for e in after_map.values()
                if e.get("case_id")
            }
        else:
            b_norm = before_map
            a_norm = after_map

        all_ids = sorted(set(b_norm.keys()) | set(a_norm.keys()))
        paired = [
            (cid, b_norm[cid], a_norm[cid])
            for cid in all_ids
            if cid in b_norm and cid in a_norm
        ]
        if use_case_arm_key and not paired:
            raise ReporterError(
                f"no matching (case_id, arm) pairs between {before_label} "
                f"(arms={sorted(before_arms)}) and {after_label} "
                f"(arms={sorted(after_arms)}); pass --before-arm and --after-arm explicitly"
            )

    case_rows: list[dict[str, Any]] = []
    tier_buckets: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = defaultdict(list)
    quality_regressions: list[str] = []
    valid_before: list[dict[str, Any]] = []
    valid_after: list[dict[str, Any]] = []

    for cid, b, a in paired:
        b_pass = bool(b.get("quality_gate_passed"))
        a_pass = bool(a.get("quality_gate_passed"))
        regressed = not a_pass
        if regressed:
            quality_regressions.append(cid)
        else:
            valid_before.append(b)
            valid_after.append(a)

        tier = str(a.get("tier") or b.get("tier") or "OTHER")
        tier_buckets[tier].append((b, a))

        b_eq = float(b.get("weighted_eq_tokens") or 0.0)
        a_eq = float(a.get("weighted_eq_tokens") or 0.0)
        b_dur = float(b.get("duration_seconds") or 0.0)
        a_dur = float(a.get("duration_seconds") or 0.0)
        case_rows.append(
            {
                "case_id": cid,
                "tier": tier,
                "before_passed": b_pass,
                "after_passed": a_pass,
                "status": "⚠️ QUALITY REGRESSION" if regressed else "PASS",
                "excluded_from_savings": regressed,
                "before_eq": b_eq,
                "after_eq": a_eq,
                "delta_eq": round(a_eq - b_eq, 2),
                "delta_eq_pct": _delta_pct(b_eq, a_eq),
                "before_duration_s": b_dur,
                "after_duration_s": a_dur,
                "delta_duration_pct": _delta_pct(b_dur, a_dur),
                "before_calls": float(b.get("calls") or 0.0),
                "after_calls": float(a.get("calls") or 0.0),
                "before_eff_in": float(b.get("eff_in") or 0.0),
                "after_eff_in": float(a.get("eff_in") or 0.0),
                "before_cold_start_in": float(b.get("cold_start_in") or 0.0),
                "after_cold_start_in": float(a.get("cold_start_in") or 0.0),
                "before_cache_hit_rate": float(b.get("cache_hit_rate") or 0.0),
                "after_cache_hit_rate": float(a.get("cache_hit_rate") or 0.0),
                "before_prefix_alignment_rate": b.get("prefix_alignment_rate"),
                "after_prefix_alignment_rate": a.get("prefix_alignment_rate"),
                "before_reboots": float(b.get("reboots") or 0.0),
                "after_reboots": float(a.get("reboots") or 0.0),
                "before_r1_pass_rate": b.get("r1_pass_rate"),
                "after_r1_pass_rate": a.get("r1_pass_rate"),
                "failure_reasons": list(a.get("failure_reasons") or []),
            }
        )

    tier_rows: list[dict[str, Any]] = []
    for tier, pairs in sorted(tier_buckets.items()):
        bt = _aggregate_entries([p[0] for p in pairs])
        at = _aggregate_entries([p[1] for p in pairs])
        tier_rows.append(
            {
                "tier": tier,
                "count": len(pairs),
                "before_pass_count": bt["pass_count"],
                "after_pass_count": at["pass_count"],
                "before_eq": bt["weighted_eq_tokens"],
                "after_eq": at["weighted_eq_tokens"],
                "delta_eq_pct": _delta_pct(bt["weighted_eq_tokens"], at["weighted_eq_tokens"]),
                "before_duration_s": bt["duration_seconds"],
                "after_duration_s": at["duration_seconds"],
                "delta_duration_pct": _delta_pct(bt["duration_seconds"], at["duration_seconds"]),
            }
        )

    overall_before = _aggregate_entries([p[1] for p in paired])
    overall_after = _aggregate_entries([p[2] for p in paired])
    valid_b_agg = _aggregate_entries(valid_before)
    valid_a_agg = _aggregate_entries(valid_after)

    profile_order = list(pricing_cfg.get("sensitivity_profiles", {}).keys())
    for k in overall_before["sensitivity_eq_tokens"].keys():
        if k not in profile_order:
            profile_order.append(k)
    for k in overall_after["sensitivity_eq_tokens"].keys():
        if k not in profile_order:
            profile_order.append(k)

    sensitivity_rows: list[dict[str, Any]] = []
    for pname in profile_order:
        bv = float(valid_b_agg["sensitivity_eq_tokens"].get(pname, 0.0))
        av = float(valid_a_agg["sensitivity_eq_tokens"].get(pname, 0.0))
        if not valid_before and pname not in overall_before["sensitivity_eq_tokens"] and pname not in overall_after["sensitivity_eq_tokens"]:
            continue
        sensitivity_rows.append(
            {
                "profile": pname,
                "before_eq": bv,
                "after_eq": av,
                "delta_eq": round(av - bv, 2),
                "delta_pct": _delta_pct(bv, av) if valid_before else None,
            }
        )

    by_model_keys = sorted(
        set(overall_before["by_model"].keys()) | set(overall_after["by_model"].keys())
    )
    by_model_rows: list[dict[str, Any]] = []
    for mk in by_model_keys:
        bm = overall_before["by_model"].get(mk) or {}
        am = overall_after["by_model"].get(mk) or {}
        by_model_rows.append(
            {
                "model": mk,
                "before_input_tokens": int(bm.get("input_tokens") or 0),
                "after_input_tokens": int(am.get("input_tokens") or 0),
                "before_cache_read_tokens": int(bm.get("cache_read_tokens") or 0),
                "after_cache_read_tokens": int(am.get("cache_read_tokens") or 0),
                "before_output_tokens": int(bm.get("output_tokens") or 0),
                "after_output_tokens": int(am.get("output_tokens") or 0),
                "before_calls": int(bm.get("calls") or 0),
                "after_calls": int(am.get("calls") or 0),
            }
        )

    data: dict[str, Any] = {
        "before_label": before_label,
        "after_label": after_label,
        "paired_count": len(paired),
        "has_quality_regression": len(quality_regressions) > 0,
        "quality_regressions": quality_regressions,
        "case_rows": case_rows,
        "tier_rows": tier_rows,
        "valid_savings_summary": {
            "included_cases": len(valid_after),
            "excluded_cases": len(quality_regressions),
            "before_eq": valid_b_agg["weighted_eq_tokens"],
            "after_eq": valid_a_agg["weighted_eq_tokens"],
            "delta_eq": round(
                valid_a_agg["weighted_eq_tokens"] - valid_b_agg["weighted_eq_tokens"], 2
            ),
            "delta_eq_pct": (
                _delta_pct(valid_b_agg["weighted_eq_tokens"], valid_a_agg["weighted_eq_tokens"])
                if valid_before
                else None
            ),
            "before_eff_in": valid_b_agg["eff_in"],
            "after_eff_in": valid_a_agg["eff_in"],
            "before_cold_start_in": valid_b_agg["cold_start_in"],
            "after_cold_start_in": valid_a_agg["cold_start_in"],
            "direction_consistency": _direction_consistency(sensitivity_rows),
        },
        "overall": {
            "before": overall_before,
            "after": overall_after,
            "delta_eq_pct": _delta_pct(
                overall_before["weighted_eq_tokens"],
                overall_after["weighted_eq_tokens"],
            ),
            "delta_duration_pct": _delta_pct(
                overall_before["duration_seconds"],
                overall_after["duration_seconds"],
            ),
        },
        "sensitivity_rows": sensitivity_rows,
        "by_model_rows": by_model_rows,
    }
    return deep_sanitize(data)


def _render_compare_markdown(data: Mapping[str, Any]) -> str:
    lines: list[str] = [
        "# 基准对比报告",
        "",
        f"- **基线（Before）**：`{data['before_label']}`",
        f"- **候选（After）**：`{data['after_label']}`",
        f"- **对齐用例数**：{data['paired_count']}",
        "",
    ]

    if data.get("has_quality_regression"):
        regs = ", ".join(f"`{cid}`" for cid in data.get("quality_regressions") or [])
        lines.extend(
            [
                f"> ⚠️ QUALITY REGRESSION: 检测到 {len(data['quality_regressions'])} 个候选臂用例质量门禁未通过（{regs}），"
                "已触发一票否决，不计入“有效省额优化”结论。",
                "",
            ]
        )

    # Table 1: Overview & Quality Gate
    lines.extend(
        [
            "## 1. 总览与质量门禁",
            "",
            "| Case | Tier | Before 门禁 | After 门禁 | 结论 | Eq Tokens Δ% | 耗时 Δ% |",
            "|---|---|---|---|---|---:|---:|",
        ]
    )
    for row in data.get("case_rows") or []:
        b_gate = "PASS" if row["before_passed"] else "FAIL"
        a_gate = "PASS" if row["after_passed"] else "FAIL"
        lines.append(
            f"| `{row['case_id']}` | {row['tier']} | {b_gate} | {a_gate} "
            f"| {row['status']} | {_format_pct(row['delta_eq_pct'])} | {_format_pct(row['delta_duration_pct'])} |"
        )
    if data.get("tier_rows"):
        lines.extend(["", "### 按 Tier 汇总", "", "| Tier | 用例数 | Before 通过 | After 通过 | Eq Tokens Δ% | 耗时 Δ% |", "|---|---:|---:|---:|---:|---:|"])
        for trow in data["tier_rows"]:
            lines.append(
                f"| {trow['tier']} | {trow['count']} | {trow['before_pass_count']} | {trow['after_pass_count']} "
                f"| {_format_pct(trow['delta_eq_pct'])} | {_format_pct(trow['delta_duration_pct'])} |"
            )

    # Table 2: Cost (省)
    vs = data["valid_savings_summary"]
    lines.extend(
        [
            "",
            "## 2. 省（成本与多权重敏感性）",
            "",
            f"- **有效省额统计范围**：纳入 {vs['included_cases']} 个通过用例，排除 {vs['excluded_cases']} 个质量退化用例。",
            f"- **有效加权折算额度**：`{vs['before_eq']:,.1f}` → `{vs['after_eq']:,.1f}`（{_format_pct(vs['delta_eq_pct'])}）",
            f"- **有效 eff_in / cold_start_in**：`{vs['before_eff_in']:,.1f}` → `{vs['after_eff_in']:,.1f}` / "
            f"`{vs['before_cold_start_in']:,.0f}` → `{vs['after_cold_start_in']:,.0f}`",
            f"- **敏感性方向一致性**：{vs['direction_consistency']}",
            "",
            "### 3 组敏感性权重校验（仅含通过质量门禁用例）",
            "",
            "| 权重配置 | Before Eq Tokens | After Eq Tokens | Δ | Δ% |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for srow in data.get("sensitivity_rows") or []:
        lines.append(
            f"| `{srow['profile']}` | {srow['before_eq']:,.1f} | {srow['after_eq']:,.1f} "
            f"| {srow['delta_eq']:+,.1f} | {_format_pct(srow['delta_pct'])} |"
        )

    if data.get("by_model_rows"):
        lines.extend(
            [
                "",
                "### 分模型原始 Token 明细（全量对齐用例）",
                "",
                "| Model | Input (Before→After) | Cache Read (Before→After) | Output (Before→After) | Calls (Before→After) |",
                "|---|---:|---:|---:|---:|",
            ]
        )
        for mrow in data["by_model_rows"]:
            lines.append(
                f"| `{mrow['model']}` | {mrow['before_input_tokens']:,}→{mrow['after_input_tokens']:,} "
                f"| {mrow['before_cache_read_tokens']:,}→{mrow['after_cache_read_tokens']:,} "
                f"| {mrow['before_output_tokens']:,}→{mrow['after_output_tokens']:,} "
                f"| {mrow['before_calls']}→{mrow['after_calls']} |"
            )

    # Table 3: Speed & Cache (快)
    ob = data["overall"]["before"]
    oa = data["overall"]["after"]

    def _opt_pct(val: float | None) -> str:
        return f"{val * 100:.1f}%" if val is not None else "—"

    ob_phases = ob.get("phase_timings") or {}
    oa_phases = oa.get("phase_timings") or {}
    phase_rows: list[str] = []
    for phase in sorted(set(ob_phases.keys()) | set(oa_phases.keys())):
        bp = float(ob_phases.get(phase) or 0.0)
        ap = float(oa_phases.get(phase) or 0.0)
        phase_rows.append(
            f"| 阶段耗时：`{phase}` (s) | {bp:.2f} | {ap:.2f} | {_format_pct(_delta_pct(bp, ap))} |"
        )

    lines.extend(
        [
            "",
            "## 3. 快（速度、缓存与一次过审率）",
            "",
            "| 指标 | Before | After | Δ% |",
            "|---|---:|---:|---:|",
            f"| 端到端耗时 (s) | {ob['duration_seconds']:.2f} | {oa['duration_seconds']:.2f} | {_format_pct(data['overall']['delta_duration_pct'])} |",
            *phase_rows,
            f"| 总调用次数 (calls) | {ob['calls']:.1f} | {oa['calls']:.1f} | {_format_pct(_delta_pct(ob['calls'], oa['calls']))} |",
            f"| Prompt Cache 命中率 | {ob['cache_hit_rate'] * 100:.1f}% | {oa['cache_hit_rate'] * 100:.1f}% | — |",
            f"| 前缀对齐率 | {_opt_pct(ob['prefix_alignment_rate'])} | {_opt_pct(oa['prefix_alignment_rate'])} | — |",
            f"| 冷重启次数 (reboots) | {ob['reboots']:.1f} | {oa['reboots']:.1f} | — |",
            f"| R1 一次过审率 | {_opt_pct(ob['r1_pass_rate'])} | {_opt_pct(oa['r1_pass_rate'])} | — |",
            "",
        ]
    )
    return "\n".join(lines)


def compare_runs(
    before: BenchmarkRunSummary | BaselineSnapshot | Path | str,
    after: BenchmarkRunSummary | BaselineSnapshot | Path | str,
    *,
    before_arm: str | None = None,
    after_arm: str | None = None,
    pricing: dict[str, Any] | None = None,
    output_format: str = "markdown",
) -> str:
    """Compare two benchmark runs, snapshots, arms, or transcripts in Markdown or JSON."""
    fmt = output_format.strip().lower()
    if fmt not in ("markdown", "json"):
        raise ReporterError(f"unsupported output_format: {output_format!r} (expected 'markdown' or 'json')")
    data = build_comparison_data(
        before,
        after,
        before_arm=before_arm,
        after_arm=after_arm,
        pricing=pricing,
    )
    if fmt == "json":
        return json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    return _scrub_string(_render_compare_markdown(data), ())


# ---------------------------------------------------------------------------
# Stage 3: Offline local analysis Markdown rendering
# ---------------------------------------------------------------------------


def _summarize_session_group(
    sessions: Sequence[LocalSessionSummary],
    pricing: dict[str, Any],
) -> dict[str, Any]:
    merged_raw = _merge_by_model(
        [{k: v.to_dict() for k, v in s.analysis.by_model.items()} for s in sessions]
    )
    model_objs = {k: ModelUsage.from_dict(v) for k, v in merged_raw.items()}
    eq, sens = calculate_weighted_eq_tokens(model_objs, pricing=pricing) if model_objs else (0.0, {})
    total_calls = sum(s.analysis.total_calls for s in sessions)
    total_in = sum(s.analysis.total_input_tokens for s in sessions)
    total_cache = sum(s.analysis.total_cache_read_tokens for s in sessions)
    total_out = sum(s.analysis.total_output_tokens for s in sessions)
    total_eff = sum(s.analysis.total_eff_in for s in sessions)
    total_cold = sum(s.analysis.total_cold_start_in for s in sessions)
    total_dur = sum(s.analysis.duration_seconds for s in sessions)
    total_reboots = sum(s.analysis.reboots for s in sessions)
    denom = total_in + total_cache
    hit_rate = (total_cache / denom) if denom > 0 else 0.0
    align_vals = [
        s.analysis.prefix_alignment.alignment_rate
        for s in sessions
        if s.analysis.prefix_alignment.alignment_rate is not None
    ]
    r1_vals = [
        1.0 if s.analysis.first_pass_approved else 0.0
        for s in sessions
        if s.analysis.first_pass_approved is not None
    ]
    return {
        "count": len(sessions),
        "calls": total_calls,
        "eff_in": round(total_eff, 1),
        "cold_start_in": total_cold,
        "output_tokens": total_out,
        "cache_hit_rate": hit_rate,
        "prefix_alignment_rate": (sum(align_vals) / len(align_vals)) if align_vals else None,
        "weighted_eq_tokens": eq,
        "sensitivity_eq_tokens": sens,
        "duration_seconds": round(total_dur, 1),
        "reboots": total_reboots,
        "r1_pass_rate": (sum(r1_vals) / len(r1_vals)) if r1_vals else None,
    }


def render_analyze_markdown(
    report: LocalScanReport,
    *,
    split_by: str = "version",
    pricing: dict[str, Any] | None = None,
) -> str:
    """Render a sanitized Markdown summary for a ``LocalScanReport``."""
    mode = split_by.strip().lower()
    if mode not in ("version", "tier", "usage"):
        raise ReporterError(
            f"unsupported split_by {split_by!r} (expected 'version', 'tier', or 'usage')"
        )
    pricing_cfg = pricing if pricing is not None else load_pricing_config()

    lines: list[str] = [
        "# 本地轨迹离线分析报告（脱敏）",
        "",
        f"- **扫描会话总数**：{report.scanned_count}",
        f"- **匹配会话数**：{report.matched_count}（`agy-pdd`: {len(report.pdd_sessions)} / 非插件: {len(report.non_pdd_sessions)}）",
    ]
    if report.excluded_benchmark_count > 0:
        lines.append(f"- **已过滤基准跑批会话**：{report.excluded_benchmark_count}")
    lines.extend(
        [
            f"- **跳过异常文件**：{len(report.skipped_files)}",
            f"- **分组维度**：`{mode}`",
            "",
            "## 1. 核心概览",
            "",
            "| 分组 | 会话数 | Calls | eff_in | cold_start_in | 缓存命中率 | 前缀对齐率 | Eq Tokens | 耗时 (s) | Reboots | R1 过审率 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )

    groups: list[tuple[str, list[LocalSessionSummary]]] = []
    if mode == "version":
        buckets: dict[str, list[LocalSessionSummary]] = defaultdict(list)
        for s in report.pdd_sessions:
            buckets[s.version or "unknown"].append(s)
        for ver, items in sorted(buckets.items()):
            groups.append((f"agy-pdd@{ver}", items))
        if report.non_pdd_sessions:
            groups.append(("non-plugin", list(report.non_pdd_sessions)))
    elif mode == "tier":
        buckets = defaultdict(list)
        for s in report.pdd_sessions:
            buckets[s.tier or "unknown"].append(s)
        for tier, items in sorted(buckets.items()):
            groups.append((f"Tier {tier}", items))
        if report.non_pdd_sessions:
            groups.append(("non-plugin", list(report.non_pdd_sessions)))
    else:  # usage
        if report.pdd_sessions:
            groups.append(("agy-pdd (all)", list(report.pdd_sessions)))
            prof_buckets: dict[str, list[LocalSessionSummary]] = defaultdict(list)
            for s in report.pdd_sessions:
                prof_buckets[s.profile or "unknown"].append(s)
            for prof, items in sorted(prof_buckets.items()):
                groups.append((f"  profile:{prof}", items))
        if report.non_pdd_sessions:
            groups.append(("non-plugin", list(report.non_pdd_sessions)))

    if not groups:
        lines.append("| （无匹配会话） | 0 | 0 | 0 | 0 | 0.0% | — | 0.0 | 0.0 | 0 | — |")
    else:
        for label, items in groups:
            stat = _summarize_session_group(items, pricing_cfg)
            align_str = (
                f"{stat['prefix_alignment_rate'] * 100:.1f}%"
                if stat["prefix_alignment_rate"] is not None
                else "—"
            )
            r1_str = (
                f"{stat['r1_pass_rate'] * 100:.1f}%"
                if stat["r1_pass_rate"] is not None
                else "—"
            )
            lines.append(
                f"| `{label}` | {stat['count']} | {stat['calls']} | {stat['eff_in']:,.1f} "
                f"| {stat['cold_start_in']:,} | {stat['cache_hit_rate'] * 100:.1f}% "
                f"| {align_str} | {stat['weighted_eq_tokens']:,.1f} | {stat['duration_seconds']:.1f} "
                f"| {stat['reboots']} | {r1_str} |"
            )

    # Sensitivity table across all pdd sessions (plus non-pdd)
    lines.extend(
        [
            "",
            "## 2. 3 组敏感性权重汇总",
            "",
            "| 权重配置 | agy-pdd Eq Tokens | 非插件 Eq Tokens |",
            "|---|---:|---:|",
        ]
    )
    pdd_sens = report.pdd_aggregate.sensitivity_eq_tokens or {}
    non_sens = report.non_pdd_aggregate.sensitivity_eq_tokens or {}
    profile_keys = list(pricing_cfg.get("sensitivity_profiles", {}).keys())
    for k in profile_keys:
        lines.append(
            f"| `{k}` | {float(pdd_sens.get(k, 0.0)):,.1f} | {float(non_sens.get(k, 0.0)):,.1f} |"
        )
    lines.append("")
    return _scrub_string("\n".join(lines), ())
