"""Offline analyzer for Antigravity ``transcript.jsonl`` and ``state.json``.

Pure Python 3.10+ standard-library implementation (reusing only
``benchmarks.engine.schema`` contracts). Provides:

- strict run-scoped parent/child session attribution (honoring
  ``run_session_ids`` whitelists to avoid resume pollution),
- per-model token aggregation and cache hit rate calculation,
- prefix alignment rate metrics (same model, non-CHECKPOINT, ``<=60s`` gap,
  ``>=10k`` previous context),
- wall-clock and phase timing breakdown plus workflow health signals,
- configurable multi-profile weighted equivalent token calculation,
- local history scanning (``--local`` style) with time-window and ``recent``
  filters, ``agy-pdd`` vs non-plugin grouping, and resilient skip handling,
- strict sanitization so absolute paths, usernames, raw source snippets, and
  raw transcript content never leak into analysis outputs.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import math
import os
import re
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from benchmarks.engine.schema import (
    DEFAULT_PRICING_PATH,
    VALID_PDD_PROFILES,
    ModelUsage,
    PhaseTiming,
    load_pricing_config,
    resolve_model_family,
)

# ---------------------------------------------------------------------------
# Constants & regex patterns
# ---------------------------------------------------------------------------

CANONICAL_PHASES: tuple[str, ...] = (
    "Phase 1",
    "Phase 2-3",
    "Phase 3.5",
    "Phase 4",
    "Phase 5",
    "Phase 6",
)

_PHASE_PREFIX_MAP: tuple[tuple[str, str], ...] = (
    ("scout", "Phase 1"),
    ("planner", "Phase 1"),
    ("plan_critic", "Phase 1"),
    ("phase_1", "Phase 1"),
    ("phase1", "Phase 1"),
    ("implementer", "Phase 2-3"),
    ("parallel_impl", "Phase 2-3"),
    ("surgeon_gate", "Phase 2-3"),
    ("work", "Phase 2-3"),
    ("phase_2_3", "Phase 2-3"),
    ("phase2-3", "Phase 2-3"),
    ("phase2_3", "Phase 2-3"),
    ("quality_gate", "Phase 3.5"),
    ("local_gate", "Phase 3.5"),
    ("gate", "Phase 3.5"),
    ("phase_3_5", "Phase 3.5"),
    ("phase3.5", "Phase 3.5"),
    ("phase3_5", "Phase 3.5"),
    ("standards_reviewer", "Phase 4"),
    ("spec_reviewer", "Phase 4"),
    ("p2_reviewer", "Phase 4"),
    ("reviewer", "Phase 4"),
    ("surgeon_p0", "Phase 4"),
    ("review", "Phase 4"),
    ("phase_4", "Phase 4"),
    ("phase4", "Phase 4"),
    ("committer", "Phase 5"),
    ("closeout", "Phase 5"),
    ("phase_5", "Phase 5"),
    ("phase5", "Phase 5"),
    ("finalize", "Phase 6"),
    ("summary", "Phase 6"),
    ("phase_6", "Phase 6"),
    ("phase6", "Phase 6"),
)

_CHILD_SESSION_RE = re.compile(
    r"""["']?conversation_?[Ii]d["']?\s*[:=]\s*["']?([A-Za-z0-9][A-Za-z0-9._-]{0,127})["']?"""
)
_WORKFLOW_AGENT_SESSION_RE = re.compile(
    r"\[agent:[^\]]+\][^\r\n]{0,200}?\(([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\)"
)
_BENCHMARK_PROMPT_RE = re.compile(r"请执行\s+agy-pdd\s+基准测试任务")
_BENCHMARK_CASE_ID_RE = re.compile(
    r"\b(?:S|M|L|X|D)-\d{2}-[a-z0-9]+(?:-[a-z0-9]+)+\b"
)
_REVIEW_MODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
_IGNORED_SESSION_TOKENS = frozenset(
    {"null", "none", "true", "false", "undefined", "conversationid", "conversation_id"}
)

_FINAL_SUMMARY_RE = re.compile(r"FINAL_SUMMARY:\s*([^\r\n]+)")
_SUMMARY_KV_RE = re.compile(
    r"\b(task_id|version|plugin_version|tier|profile|review_mode|verdict|work_reboots|review_reboots|rounds)"
    r"\s*=\s*([A-Za-z0-9._:/+-]+)"
)
_PDD_MARKER_RE = re.compile(
    r"(?:FINAL_SUMMARY:|agy_pdd_workflow\.py|agy-pdd|save_plan_handoff|"
    r"save_impl_handoff|save_review_report|init_workflow)"
)
_TTL_EXPIRED_RE = re.compile(r"\bttl_expired\b", re.IGNORECASE)
_VERSION_RE = re.compile(r"\b(?:plugin_version|agy_pdd_version|version)[=:\s]+v?(\d+\.\d+(?:\.\d+)?)\b")

_RELATIVE_TIME_RE = re.compile(r"^(\d+)\s*([smhdw])$", re.IGNORECASE)
_ISO_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_FRAC_RE = re.compile(r"(\.\d+)")

_UNIX_HOME_PATH_RE = re.compile(r"(?:file://)?/(?:Users|home)/[^\s'\",;:)}\]>]+")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s'\",;:)}\]>]+")

_APPROVED_VERDICTS = frozenset({"approved", "pass", "passed", "clean", "ok"})
_FAILED_STATUSES = frozenset({"error", "failed", "fail", "timeout", "aborted"})
_CANONICAL_PHASES_SET = frozenset(CANONICAL_PHASES)
_VALID_SOURCES = frozenset({"transcript", "state_fallback", "empty"})
_CONTROLLED_PHASE_STATUSES = frozenset({"ok"}) | _FAILED_STATUSES
_CONTROLLED_WORKFLOW_META_KEYS = frozenset(
    {"is_agy_pdd", "version", "tier", "profile", "review_mode", "verdict"}
)
_CONTROLLED_TIERS = frozenset({"S", "M", "L"})
_CONTROLLED_PROFILES = frozenset(p.lower() for p in VALID_PDD_PROFILES) | {"standard"}
_CONTROLLED_VERDICTS = frozenset(
    {
        "approved",
        "pass",
        "passed",
        "clean",
        "ok",
        "rejected",
        "changes_requested",
        "fail",
        "failed",
        "blocked",
    }
)
_SESSION_REF_RE = re.compile(r"^sess-[0-9a-f]{10}$")
_VERSION_ONLY_RE = re.compile(r"^\d+\.\d+(?:\.\d+)?$")

_TEXT_SCAN_KEYS = ("content", "thinking", "text", "message", "output", "result", "error")


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class PrefixAlignmentMetrics:
    """Prefix cache alignment statistics across eligible consecutive turns."""

    eligible_pairs: int = 0
    total_prev_ctx: int = 0
    total_cache_read: int = 0
    alignment_rate: float | None = None
    partial_break_count: int = 0
    partial_break_rate: float = 0.0
    zero_break_count: int = 0
    zero_break_rate: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunAnalysisResult:
    """Normalized offline analysis result for a single run or aggregate group."""

    source: str
    session_count: int = 0
    by_model: dict[str, ModelUsage] = field(default_factory=dict)
    total_input_tokens: int = 0
    total_cache_read_tokens: int = 0
    total_output_tokens: int = 0
    total_eff_in: float = 0.0
    total_cold_start_in: int = 0
    total_calls: int = 0
    cache_hit_rate: float = 0.0
    prefix_alignment: PrefixAlignmentMetrics = field(
        default_factory=PrefixAlignmentMetrics
    )
    duration_seconds: float = 0.0
    phase_timings: list[PhaseTiming] = field(default_factory=list)
    rounds: int = 0
    first_pass_approved: bool | None = None
    reboots: int = 0
    ttl_expirations: int = 0
    weighted_eq_tokens: float = 0.0
    sensitivity_eq_tokens: dict[str, float] = field(default_factory=dict)
    workflow_meta: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def _to_dict_with(
        self,
        home_str: str | None,
        username_patterns: Sequence[re.Pattern[str]],
        standard_models: frozenset[str],
    ) -> dict[str, Any]:
        by_model_dict: dict[str, dict[str, Any]] = {}
        for k, v in self.by_model.items():
            safe_key = _sanitize_model_name(
                k, home_str, username_patterns, standard_models
            )
            model_dict = v.to_dict()
            model_dict["model"] = _sanitize_model_name(
                v.model, home_str, username_patterns, standard_models
            )
            by_model_dict[safe_key] = model_dict

        phase_timings_list: list[dict[str, Any]] = []
        for pt in self.phase_timings:
            pt_dict = pt.to_dict()
            if pt.phase not in _CANONICAL_PHASES_SET:
                pt_dict["phase"] = _sanitize_text_with(
                    pt.phase, home_str, username_patterns
                )
            if pt.status.lower() not in _CONTROLLED_PHASE_STATUSES:
                pt_dict["status"] = _sanitize_text_with(
                    pt.status, home_str, username_patterns
                )
            phase_timings_list.append(pt_dict)

        source_val = (
            self.source
            if self.source in _VALID_SOURCES
            else _sanitize_text_with(self.source, home_str, username_patterns)
        )
        return {
            "source": source_val,
            "session_count": self.session_count,
            "by_model": by_model_dict,
            "total_input_tokens": self.total_input_tokens,
            "total_cache_read_tokens": self.total_cache_read_tokens,
            "total_output_tokens": self.total_output_tokens,
            "total_eff_in": self.total_eff_in,
            "total_cold_start_in": self.total_cold_start_in,
            "total_calls": self.total_calls,
            "cache_hit_rate": self.cache_hit_rate,
            "prefix_alignment": self.prefix_alignment.to_dict(),
            "duration_seconds": self.duration_seconds,
            "phase_timings": phase_timings_list,
            "rounds": self.rounds,
            "first_pass_approved": self.first_pass_approved,
            "reboots": self.reboots,
            "ttl_expirations": self.ttl_expirations,
            "weighted_eq_tokens": self.weighted_eq_tokens,
            "sensitivity_eq_tokens": dict(self.sensitivity_eq_tokens),
            "workflow_meta": _sanitize_workflow_meta(
                self.workflow_meta, home_str, username_patterns
            ),
            "warnings": [
                _sanitize_text_with(w, home_str, username_patterns)
                for w in self.warnings
            ],
        }

    def to_dict(self) -> dict[str, Any]:
        home_str, username_patterns = _compile_sanitizers()
        standard_models = _load_standard_model_names()
        return self._to_dict_with(home_str, username_patterns, standard_models)


@dataclass
class LocalSessionSummary:
    """Sanitized summary of a single locally discovered transcript session."""

    session_ref: str
    started_at: str | None = None
    ended_at: str | None = None
    is_agy_pdd: bool = False
    version: str | None = None
    tier: str | None = None
    profile: str | None = None
    review_mode: str | None = None
    verdict: str | None = None
    analysis: RunAnalysisResult = field(
        default_factory=lambda: RunAnalysisResult(source="empty")
    )

    def _to_dict_with(
        self,
        home_str: str | None,
        username_patterns: Sequence[re.Pattern[str]],
        standard_models: frozenset[str],
    ) -> dict[str, Any]:
        session_ref = (
            self.session_ref
            if _SESSION_REF_RE.match(self.session_ref)
            else _sanitize_text_with(self.session_ref, home_str, username_patterns)
        )
        version = (
            self.version
            if self.version is None or _VERSION_ONLY_RE.match(self.version)
            else _sanitize_text_with(self.version, home_str, username_patterns)
        )
        tier = (
            self.tier
            if self.tier is None or self.tier in _CONTROLLED_TIERS
            else _sanitize_text_with(self.tier, home_str, username_patterns)
        )
        profile = (
            self.profile
            if self.profile is None or self.profile.lower() in _CONTROLLED_PROFILES
            else _sanitize_text_with(self.profile, home_str, username_patterns)
        )
        review_mode = (
            None
            if self.review_mode is None
            else _sanitize_text_with(self.review_mode, home_str, username_patterns)
        )
        verdict = (
            self.verdict
            if self.verdict is None or self.verdict.lower() in _CONTROLLED_VERDICTS
            else _sanitize_text_with(self.verdict, home_str, username_patterns)
        )
        return {
            "session_ref": session_ref,
            "started_at": _sanitize_iso_or_text(
                self.started_at, home_str, username_patterns
            ),
            "ended_at": _sanitize_iso_or_text(
                self.ended_at, home_str, username_patterns
            ),
            "is_agy_pdd": self.is_agy_pdd,
            "version": version,
            "tier": tier,
            "profile": profile,
            "review_mode": review_mode,
            "verdict": verdict,
            "analysis": self.analysis._to_dict_with(
                home_str, username_patterns, standard_models
            ),
        }

    def to_dict(self) -> dict[str, Any]:
        home_str, username_patterns = _compile_sanitizers()
        standard_models = _load_standard_model_names()
        return self._to_dict_with(home_str, username_patterns, standard_models)


@dataclass
class LocalScanReport:
    """Grouped report produced by ``scan_local_transcripts``."""

    scanned_count: int = 0
    matched_count: int = 0
    excluded_benchmark_count: int = 0
    pdd_sessions: list[LocalSessionSummary] = field(default_factory=list)
    non_pdd_sessions: list[LocalSessionSummary] = field(default_factory=list)
    pdd_aggregate: RunAnalysisResult = field(
        default_factory=lambda: RunAnalysisResult(source="empty")
    )
    non_pdd_aggregate: RunAnalysisResult = field(
        default_factory=lambda: RunAnalysisResult(source="empty")
    )
    skipped_files: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        home_str, username_patterns = _compile_sanitizers()
        standard_models = _load_standard_model_names()
        return {
            "scanned_count": self.scanned_count,
            "matched_count": self.matched_count,
            "excluded_benchmark_count": self.excluded_benchmark_count,
            "pdd_sessions": [
                s._to_dict_with(home_str, username_patterns, standard_models)
                for s in self.pdd_sessions
            ],
            "non_pdd_sessions": [
                s._to_dict_with(home_str, username_patterns, standard_models)
                for s in self.non_pdd_sessions
            ],
            "pdd_aggregate": self.pdd_aggregate._to_dict_with(
                home_str, username_patterns, standard_models
            ),
            "non_pdd_aggregate": self.non_pdd_aggregate._to_dict_with(
                home_str, username_patterns, standard_models
            ),
            "skipped_files": [
                _sanitize_skipped_file(item, home_str, username_patterns)
                for item in self.skipped_files
            ],
        }


# ---------------------------------------------------------------------------
# Sanitization helpers
# ---------------------------------------------------------------------------


def _candidate_usernames() -> list[str]:
    names: set[str] = set()
    for env_key in ("USER", "USERNAME", "LOGNAME"):
        val = (os.environ.get(env_key) or "").strip()
        if len(val) >= 2:
            names.add(val)
    try:
        user = (getpass.getuser() or "").strip()
        if len(user) >= 2:
            names.add(user)
    except Exception:
        pass
    try:
        home_name = Path.home().name.strip()
        if len(home_name) >= 2:
            names.add(home_name)
    except Exception:
        pass
    return sorted(names, key=len, reverse=True)


def _compile_sanitizers() -> tuple[str | None, list[re.Pattern[str]]]:
    home_str: str | None = None
    try:
        candidate = str(Path.home())
        if candidate and len(candidate) > 1:
            home_str = candidate
    except Exception:
        pass
    patterns = [
        re.compile(
            rf"(?<![A-Za-z0-9_]){re.escape(username)}(?![A-Za-z0-9_])",
            re.IGNORECASE,
        )
        for username in _candidate_usernames()
        if username.lower() not in {"user", "root", "admin", "home", "path"}
    ]
    return home_str, patterns


def _sanitize_text_with(
    text: str,
    home_str: str | None,
    username_patterns: Sequence[re.Pattern[str]],
) -> str:
    if not isinstance(text, str):
        return str(text)
    result = text
    if home_str:
        result = result.replace(home_str, "<home>")
    result = _UNIX_HOME_PATH_RE.sub("<path>", result)
    result = _WIN_PATH_RE.sub("<path>", result)
    for pattern in username_patterns:
        result = pattern.sub("<user>", result)
    return result


_STANDARD_MODEL_NAMES_CACHE: tuple[tuple[int, int] | None, frozenset[str]] | None = None


def _load_standard_model_names() -> frozenset[str]:
    global _STANDARD_MODEL_NAMES_CACHE
    try:
        st = DEFAULT_PRICING_PATH.stat()
        sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    if (
        _STANDARD_MODEL_NAMES_CACHE is not None
        and _STANDARD_MODEL_NAMES_CACHE[0] == sig
    ):
        return _STANDARD_MODEL_NAMES_CACHE[1]

    names: set[str] = {"unknown"}
    try:
        cfg = load_pricing_config()
    except Exception:
        return frozenset(names)
    for family_cfg in (cfg.get("model_families") or {}).values():
        if not isinstance(family_cfg, Mapping):
            continue
        for key in ("display_names", "cli_ids"):
            for item in family_cfg.get(key) or ():
                if isinstance(item, str) and item.strip():
                    names.add(item.strip().lower())
    for tier_name in (cfg.get("fallback_tiers") or {}).keys():
        if isinstance(tier_name, str) and tier_name.strip():
            names.add(tier_name.strip().lower())
    result = frozenset(names)
    _STANDARD_MODEL_NAMES_CACHE = (sig, result)
    return result


def _sanitize_model_name(
    name: str,
    home_str: str | None,
    username_patterns: Sequence[re.Pattern[str]],
    standard_models: frozenset[str],
) -> str:
    if name.strip().lower() in standard_models:
        return name
    return _sanitize_text_with(name, home_str, username_patterns)


def _sanitize_iso_or_text(
    value: str | None,
    home_str: str | None,
    username_patterns: Sequence[re.Pattern[str]],
) -> str | None:
    if value is None:
        return None
    if _parse_timestamp(value) is not None:
        return value
    return _sanitize_text_with(value, home_str, username_patterns)


def _sanitize_payload_values(
    obj: Any,
    home_str: str | None,
    username_patterns: Sequence[re.Pattern[str]],
) -> Any:
    if isinstance(obj, str):
        return _sanitize_text_with(obj, home_str, username_patterns)
    if isinstance(obj, dict):
        return {
            _sanitize_text_with(str(k), home_str, username_patterns): _sanitize_payload_values(
                v, home_str, username_patterns
            )
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [
            _sanitize_payload_values(item, home_str, username_patterns) for item in obj
        ]
    if isinstance(obj, tuple):
        return [
            _sanitize_payload_values(item, home_str, username_patterns) for item in obj
        ]
    return obj


def _sanitize_workflow_meta(
    meta: Mapping[str, Any],
    home_str: str | None,
    username_patterns: Sequence[re.Pattern[str]],
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in meta.items():
        key_str = str(k)
        out_key = (
            key_str
            if key_str in _CONTROLLED_WORKFLOW_META_KEYS
            else _sanitize_text_with(key_str, home_str, username_patterns)
        )
        if key_str == "version" and isinstance(v, str) and _VERSION_ONLY_RE.match(v):
            out[out_key] = v
        elif key_str == "tier" and isinstance(v, str) and v in _CONTROLLED_TIERS:
            out[out_key] = v
        elif (
            key_str == "profile"
            and isinstance(v, str)
            and v.lower() in _CONTROLLED_PROFILES
        ):
            out[out_key] = v
        elif (
            key_str == "verdict"
            and isinstance(v, str)
            and v.lower() in _CONTROLLED_VERDICTS
        ):
            out[out_key] = v
        elif isinstance(v, str):
            out[out_key] = _sanitize_text_with(v, home_str, username_patterns)
        else:
            out[out_key] = _sanitize_payload_values(v, home_str, username_patterns)
    return out


def _sanitize_skipped_file(
    item: Mapping[str, Any],
    home_str: str | None,
    username_patterns: Sequence[re.Pattern[str]],
) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in item.items():
        key_str = str(k)
        val_str = str(v)
        if key_str == "session_ref":
            out[key_str] = (
                val_str
                if _SESSION_REF_RE.match(val_str)
                else _sanitize_text_with(val_str, home_str, username_patterns)
            )
        elif key_str == "reason":
            out[key_str] = _sanitize_text_with(val_str, home_str, username_patterns)
        else:
            out[_sanitize_text_with(key_str, home_str, username_patterns)] = (
                _sanitize_text_with(val_str, home_str, username_patterns)
            )
    return out


def sanitize_text(text: str) -> str:
    """Strip local absolute paths and current username tokens from text."""
    if not isinstance(text, str):
        return str(text)
    home_str, username_patterns = _compile_sanitizers()
    return _sanitize_text_with(text, home_str, username_patterns)


def sanitize_payload(obj: Any) -> Any:
    """Recursively sanitize all strings inside a JSON-compatible payload."""
    home_str, username_patterns = _compile_sanitizers()
    return _sanitize_payload_values(obj, home_str, username_patterns)


# ---------------------------------------------------------------------------
# Path, ID, and timestamp helpers
# ---------------------------------------------------------------------------


def resolve_brain_dir(brain_dir: Path | str | None = None) -> Path:
    """Resolve primary Antigravity ``brain`` directory from arg, env vars, or default."""
    if brain_dir is not None:
        return Path(brain_dir).expanduser()
    for env_key in ("AGY_APP_DATA_DIR", "ANTIGRAVITY_APP_DATA_DIR"):
        val = str(os.environ.get(env_key) or "").strip()
        if val:
            return Path(val).expanduser() / "brain"
    return Path.home() / ".gemini" / "antigravity" / "brain"


def resolve_brain_dirs(brain_dir: Path | str | None = None) -> list[Path]:
    """Resolve candidate ``brain`` directories (Desktop + sibling CLI brain)."""
    if brain_dir is not None:
        return [Path(brain_dir).expanduser()]
    for env_key in ("AGY_APP_DATA_DIR", "ANTIGRAVITY_APP_DATA_DIR"):
        val = str(os.environ.get(env_key) or "").strip()
        if val:
            app_dir = Path(val).expanduser()
            roots = [app_dir / "brain"]
            if app_dir.name == "antigravity":
                cli_brain = app_dir.parent / "antigravity-cli" / "brain"
                if cli_brain not in roots:
                    roots.append(cli_brain)
            return roots
    return [
        Path.home() / ".gemini" / "antigravity" / "brain",
        Path.home() / ".gemini" / "antigravity-cli" / "brain",
    ]


def _find_transcript_path(brain_roots: Sequence[Path], session_id: str) -> Path:
    """Locate ``transcript.jsonl`` across candidate brain roots, falling back to the first."""
    for root in brain_roots:
        candidate = _transcript_path(root, session_id)
        is_file, _ = _safe_path_is_file(candidate)
        if is_file:
            return candidate
    return _transcript_path(brain_roots[0], session_id)


def _is_valid_session_id(cid: Any) -> bool:
    if not isinstance(cid, str):
        return False
    cleaned = cid.strip()
    if not cleaned or cleaned == ".":
        return False
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned or "\x00" in cleaned:
        return False
    return True


def _session_ref(session_id: str) -> str:
    digest = hashlib.sha256(session_id.encode("utf-8", errors="replace")).hexdigest()[:10]
    return f"sess-{digest}"


def _transcript_path(brain_root: Path, session_id: str) -> Path:
    return brain_root / session_id / ".system_generated" / "logs" / "transcript.jsonl"


def _safe_path_is_file(path: Path) -> tuple[bool, str | None]:
    try:
        return path.is_file(), None
    except OSError as exc:
        return False, f"stat_error:{type(exc).__name__}"


def _safe_path_is_dir(path: Path) -> tuple[bool, str | None]:
    try:
        return path.is_dir(), None
    except OSError as exc:
        return False, f"stat_error:{type(exc).__name__}"


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_timestamp(value: Any) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    match = _ISO_FRAC_RE.search(raw)
    if match:
        digits = match.group(1)[1:]
        norm_digits = (digits + "000000")[:6]
        raw = raw[: match.start(1)] + "." + norm_digits + raw[match.end(1) :]
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return _ensure_utc(dt)


def _parse_time_bound(
    value: str | datetime | None,
    *,
    now: datetime | None = None,
    is_until: bool = False,
) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if not isinstance(value, str):
        raise ValueError(f"unsupported time bound type: {type(value).__name__}")
    raw = value.strip()
    if not raw:
        return None
    lower = raw.lower()
    ref_now = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)

    if lower == "today":
        start = ref_now.replace(hour=0, minute=0, second=0, microsecond=0)
        if is_until:
            return start + timedelta(days=1) - timedelta(microseconds=1)
        return start

    rel_match = _RELATIVE_TIME_RE.match(lower)
    if rel_match:
        amount = int(rel_match.group(1))
        unit = rel_match.group(2).lower()
        delta_map = {
            "s": timedelta(seconds=amount),
            "m": timedelta(minutes=amount),
            "h": timedelta(hours=amount),
            "d": timedelta(days=amount),
            "w": timedelta(weeks=amount),
        }
        return ref_now - delta_map[unit]

    if _ISO_DATE_ONLY_RE.match(raw):
        dt = datetime.fromisoformat(raw).replace(tzinfo=timezone.utc)
        if is_until:
            return dt + timedelta(days=1) - timedelta(microseconds=1)
        return dt

    parsed = _parse_timestamp(raw)
    if parsed is None:
        raise ValueError(f"invalid time bound: {sanitize_text(raw)}")
    return parsed


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        num = float(value or 0.0)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def _calc_eff_in(input_tokens: int, cache_read_tokens: int) -> float:
    return round(int(input_tokens) + 0.1 * int(cache_read_tokens), 2)


def _calc_cache_hit_rate(input_tokens: int, cache_read_tokens: int) -> float:
    denom = int(input_tokens) + int(cache_read_tokens)
    return round(int(cache_read_tokens) / denom, 4) if denom > 0 else 0.0


# ---------------------------------------------------------------------------
# Child session discovery & attribution
# ---------------------------------------------------------------------------


def _extract_ids_from_text(
    text: str, current_id: str, out: list[str], seen: set[str]
) -> None:
    if "conversationId" in text or "conversation_id" in text:
        for match in _CHILD_SESSION_RE.finditer(text):
            cand = match.group(1).strip()
            if (
                cand != current_id
                and cand.lower() not in _IGNORED_SESSION_TOKENS
                and _is_valid_session_id(cand)
                and cand not in seen
            ):
                seen.add(cand)
                out.append(cand)
    if "[agent:" in text:
        for match in _WORKFLOW_AGENT_SESSION_RE.finditer(text):
            cand = match.group(1).strip()
            if (
                cand != current_id
                and _is_valid_session_id(cand)
                and cand not in seen
            ):
                seen.add(cand)
                out.append(cand)


def _extract_ids_from_obj(obj: Any, current_id: str, out: list[str], seen: set[str]) -> None:
    if isinstance(obj, dict):
        for key, val in obj.items():
            if key in ("conversationId", "conversation_id") and isinstance(val, str):
                cand = val.strip()
                if (
                    cand != current_id
                    and cand.lower() not in _IGNORED_SESSION_TOKENS
                    and _is_valid_session_id(cand)
                    and cand not in seen
                ):
                    seen.add(cand)
                    out.append(cand)
            elif key == "tool_calls" or isinstance(val, (dict, list, str)):
                _extract_ids_from_obj(val, current_id, out, seen)
    elif isinstance(obj, list):
        for item in obj:
            _extract_ids_from_obj(item, current_id, out, seen)
    elif isinstance(obj, str):
        _extract_ids_from_text(obj, current_id, out, seen)


def _scan_full_transcript_supplement(
    tx_path: Path,
    current_id: str,
    *,
    meta: dict[str, Any] | None = None,
    child_out: list[str] | None = None,
    child_seen: set[str] | None = None,
) -> None:
    """Stream sibling ``transcript_full.jsonl`` to recover truncated child IDs and summary metadata."""
    full_path = tx_path.with_name("transcript_full.jsonl")
    is_file, _ = _safe_path_is_file(full_path)
    if not is_file:
        return
    try:
        with full_path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                has_child_hint = (
                    "[agent:" in raw
                    or "conversationId" in raw
                    or "conversation_id" in raw
                )
                has_meta_hint = meta is not None and (
                    "FINAL_SUMMARY:" in raw
                    or "基准测试任务" in raw
                    or "ledgerflow" in raw
                )
                if not has_child_hint and not has_meta_hint:
                    continue
                if child_out is not None and child_seen is not None and has_child_hint:
                    _extract_ids_from_text(raw, current_id, child_out, child_seen)
                if has_meta_hint and meta is not None:
                    # Unescape JSON-encoded newlines lightly so regex matches multiline payloads.
                    decoded = raw.replace("\\n", "\n").replace("\\r", "\r")
                    _scan_blob_for_meta(decoded, meta)
    except OSError:
        return


def _extract_child_session_ids_from_transcript(tx_path: Path, current_id: str) -> list[str]:
    is_file, _ = _safe_path_is_file(tx_path)
    if not is_file:
        return []
    found: list[str] = []
    seen: set[str] = set()
    saw_truncated = False
    try:
        with tx_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                if '"truncated_fields"' in raw:
                    saw_truncated = True
                if (
                    "conversationId" not in raw
                    and "conversation_id" not in raw
                    and "[agent:" not in raw
                ):
                    continue
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    if event.get("truncated_fields"):
                        saw_truncated = True
                    _extract_ids_from_obj(event, current_id, found, seen)
    except OSError:
        return []
    if saw_truncated:
        _scan_full_transcript_supplement(
            tx_path,
            current_id,
            child_out=found,
            child_seen=seen,
        )
    return found


def _collect_sessions_from_state_map(sessions_map: Any) -> list[str]:
    if not isinstance(sessions_map, dict):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for val in sessions_map.values():
        if isinstance(val, str):
            cid = val.strip()
            if _is_valid_session_id(cid) and cid not in seen:
                seen.add(cid)
                out.append(cid)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str):
                    cid = item.strip()
                    if _is_valid_session_id(cid) and cid not in seen:
                        seen.add(cid)
                        out.append(cid)
    return out


def collect_run_session_ids(
    conversation_id: str | None = None,
    state: Mapping[str, Any] | None = None,
    *,
    run_session_ids: Sequence[str] | None = None,
    brain_dir: Path | str | None = None,
    max_depth: int = 4,
) -> list[str]:
    """Collect deduplicated session IDs belonging strictly to one run.

    When ``run_session_ids`` is passed explicitly or exists as a list in
    ``state["run_session_ids"]``, the result is strictly restricted to valid
    IDs in that whitelist (preventing resume contamination from older runs).
    """
    whitelist: Sequence[str] | None = None
    if run_session_ids is not None:
        if isinstance(run_session_ids, (str, bytes)):
            raise TypeError(
                "run_session_ids must be a sequence of session ID strings, not str/bytes"
            )
        whitelist = run_session_ids
    elif isinstance(state, Mapping) and "run_session_ids" in state:
        raw_wl = state.get("run_session_ids")
        if isinstance(raw_wl, (list, tuple)):
            whitelist = raw_wl

    if whitelist is not None:
        filtered: list[str] = []
        seen_wl: set[str] = set()
        for item in whitelist:
            if isinstance(item, str):
                cid = item.strip()
                if _is_valid_session_id(cid) and cid not in seen_wl:
                    seen_wl.add(cid)
                    filtered.append(cid)
        return filtered

    brain_roots = resolve_brain_dirs(brain_dir)
    seeds: list[str] = []
    if isinstance(conversation_id, str) and _is_valid_session_id(conversation_id):
        seeds.append(conversation_id.strip())
    if isinstance(state, Mapping):
        state_cid = state.get("conversation_id")
        if isinstance(state_cid, str) and _is_valid_session_id(state_cid):
            seeds.append(state_cid.strip())
        seeds.extend(_collect_sessions_from_state_map(state.get("sessions")))

    queue: deque[tuple[str, int]] = deque()
    visited: set[str] = set()
    ordered: list[str] = []
    for seed in seeds:
        if seed not in visited:
            visited.add(seed)
            ordered.append(seed)
            queue.append((seed, 0))

    depth_limit = max(0, int(max_depth))
    while queue:
        cid, depth = queue.popleft()
        if depth >= depth_limit:
            continue
        tx_path = _find_transcript_path(brain_roots, cid)
        for child_cid in _extract_child_session_ids_from_transcript(tx_path, cid):
            if child_cid not in visited:
                visited.add(child_cid)
                ordered.append(child_cid)
                queue.append((child_cid, depth + 1))

    return ordered


# ---------------------------------------------------------------------------
# Transcript reading & metadata extraction
# ---------------------------------------------------------------------------


def _extract_event_usage(event: Mapping[str, Any]) -> tuple[int, int, int]:
    usage = event.get("usage") if isinstance(event.get("usage"), Mapping) else event
    inp = max(0, _safe_int(usage.get("input_tokens")))
    cache = max(0, _safe_int(usage.get("cache_read_tokens")))
    out = max(0, _safe_int(usage.get("output_tokens")))
    return inp, cache, out


def _extract_event_model(event: Mapping[str, Any]) -> str:
    raw = event.get("model")
    if isinstance(raw, str):
        return raw.strip()
    return ""


def _scan_blob_for_meta(blob: str, meta: dict[str, Any]) -> None:
    if not blob:
        return

    if not meta["is_agy_pdd"] and _PDD_MARKER_RE.search(blob):
        meta["is_agy_pdd"] = True

    if not meta["is_benchmark"]:
        if _BENCHMARK_PROMPT_RE.search(blob):
            meta["is_benchmark"] = True
        else:
            if "ledgerflow" in blob:
                meta["_saw_ledgerflow"] = True
            if _BENCHMARK_CASE_ID_RE.search(blob):
                meta["_saw_bench_case_id"] = True

    if _TTL_EXPIRED_RE.search(blob):
        meta["ttl_expirations"] += len(_TTL_EXPIRED_RE.findall(blob))

    for fs_match in _FINAL_SUMMARY_RE.finditer(blob):
        summary_line = fs_match.group(1)
        # Skip raw source-code f-string templates (e.g., "tier={tier}, profile={profile}").
        if "{tier}" in summary_line or "{profile}" in summary_line or "{task_id}" in summary_line:
            continue
        meta["is_agy_pdd"] = True
        kv = {m.group(1): m.group(2) for m in _SUMMARY_KV_RE.finditer(summary_line)}
        tier_val = kv.get("tier")
        if tier_val and tier_val.upper() in _CONTROLLED_TIERS:
            meta["tier"] = tier_val.upper()
        prof_val = kv.get("profile")
        if prof_val and prof_val.lower() in _CONTROLLED_PROFILES:
            meta["profile"] = prof_val.lower()
        rm_val = kv.get("review_mode")
        if (
            rm_val
            and _REVIEW_MODE_RE.fullmatch(rm_val)
            and rm_val.lower() not in {"none", "null", "unknown"}
        ):
            meta["review_mode"] = rm_val
        verdict_val = kv.get("verdict")
        if verdict_val and verdict_val.lower() in _CONTROLLED_VERDICTS:
            meta["verdict"] = verdict_val
        ver = kv.get("plugin_version") or kv.get("version")
        if ver and _VERSION_ONLY_RE.fullmatch(ver):
            meta["version"] = ver
        if "work_reboots" in kv or "review_reboots" in kv:
            meta["reboots"] = _safe_int(kv.get("work_reboots")) + _safe_int(
                kv.get("review_reboots")
            )
        if "rounds" in kv:
            meta["rounds"] = max(meta["rounds"], _safe_int(kv.get("rounds")))

    if meta["version"] is None:
        ver_match = _VERSION_RE.search(blob)
        if ver_match:
            raw_key = ver_match.group(0).lower()
            if meta["is_agy_pdd"] or "plugin_version" in raw_key or "agy_pdd_version" in raw_key:
                meta["version"] = ver_match.group(1)


def _scan_text_fields_for_meta(event: Mapping[str, Any], meta: dict[str, Any]) -> None:
    texts: list[str] = []
    for key in _TEXT_SCAN_KEYS:
        val = event.get(key)
        if isinstance(val, str) and val:
            texts.append(val)
    tool_calls = event.get("tool_calls")
    if isinstance(tool_calls, list):
        for tc in tool_calls:
            if isinstance(tc, Mapping):
                name = tc.get("name") or tc.get("tool_name")
                if isinstance(name, str) and name:
                    texts.append(name)

    if not texts:
        return
    _scan_blob_for_meta("\n".join(texts), meta)


def _new_meta() -> dict[str, Any]:
    return {
        "is_agy_pdd": False,
        "is_benchmark": False,
        "_saw_ledgerflow": False,
        "_saw_bench_case_id": False,
        "version": None,
        "tier": None,
        "profile": None,
        "review_mode": None,
        "verdict": None,
        "reboots": 0,
        "rounds": 0,
        "ttl_expirations": 0,
    }


def _finalize_meta(meta: dict[str, Any]) -> None:
    saw_lf = bool(meta.pop("_saw_ledgerflow", False))
    saw_case = bool(meta.pop("_saw_bench_case_id", False))
    if saw_lf and saw_case:
        meta["is_benchmark"] = True
    if not meta["is_agy_pdd"]:
        meta["version"] = None


def _read_transcript_events_core(
    tx_path: Path,
    *,
    session_id: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], int, int, str | None, list[str]]:
    """Read a JSONL transcript safely, optionally collecting direct child session IDs."""
    events: list[dict[str, Any]] = []
    meta = _new_meta()
    non_empty_lines = 0
    bad_json_lines = 0
    child_ids: list[str] = []
    child_seen: set[str] = set()
    saw_truncated = False
    saw_workflow_or_subagent = False

    try:
        with tx_path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                raw = line.strip()
                if not raw:
                    continue
                non_empty_lines += 1
                try:
                    obj = json.loads(raw)
                except json.JSONDecodeError:
                    bad_json_lines += 1
                    continue
                if not isinstance(obj, dict):
                    bad_json_lines += 1
                    continue
                if obj.get("truncated_fields"):
                    saw_truncated = True
                if not saw_workflow_or_subagent and (
                    "run_workflow" in raw
                    or "invoke_subagent" in raw
                    or "[agent:" in raw
                    or "conversationId" in raw
                    or "conversation_id" in raw
                ):
                    saw_workflow_or_subagent = True
                _scan_text_fields_for_meta(obj, meta)
                if session_id is not None:
                    _extract_ids_from_obj(obj, session_id, child_ids, child_seen)
                # Strip raw text / tool payload fields immediately so they are never retained.
                ev_type = str(obj.get("type") or "").strip().upper()
                if ev_type not in ("PLANNER_RESPONSE", "CHECKPOINT"):
                    continue
                inp, cache, out = _extract_event_usage(obj)
                events.append(
                    {
                        "type": ev_type,
                        "step_index": obj.get("step_index"),
                        "_order": idx,
                        "created_at": obj.get("created_at"),
                        "model": _extract_event_model(obj),
                        "input_tokens": inp,
                        "cache_read_tokens": cache,
                        "output_tokens": out,
                    }
                )
    except OSError as exc:
        _finalize_meta(meta)
        return [], meta, non_empty_lines, bad_json_lines, f"io_error:{type(exc).__name__}", []

    if non_empty_lines > 0 and bad_json_lines == non_empty_lines:
        _finalize_meta(meta)
        return [], meta, non_empty_lines, bad_json_lines, "corrupt_jsonl", []

    if saw_truncated and session_id is not None and (saw_workflow_or_subagent or meta["is_agy_pdd"]):
        _scan_full_transcript_supplement(
            tx_path,
            session_id,
            meta=meta,
            child_out=child_ids,
            child_seen=child_seen,
        )

    _finalize_meta(meta)
    return events, meta, non_empty_lines, bad_json_lines, None, child_ids


def _read_transcript_events(
    tx_path: Path,
) -> tuple[list[dict[str, Any]], dict[str, Any], int, int, str | None]:
    """Read a JSONL transcript safely.

    Returns ``(events, meta, non_empty_lines, bad_json_lines, skip_reason)``.
    ``skip_reason`` is non-None only when the file cannot be read or contains
    no parseable JSON lines.
    """
    events, meta, non_empty_lines, bad_json_lines, skip_reason, _ = (
        _read_transcript_events_core(tx_path)
    )
    return events, meta, non_empty_lines, bad_json_lines, skip_reason


# ---------------------------------------------------------------------------
# Prefix alignment & weighted equivalent tokens
# ---------------------------------------------------------------------------


def _has_valid_step_index(event: Mapping[str, Any]) -> bool:
    raw_step = event.get("step_index")
    return isinstance(raw_step, int) and not isinstance(raw_step, bool)


def _has_valid_order(event: Mapping[str, Any]) -> bool:
    raw_order = event.get("_order")
    return isinstance(raw_order, int) and not isinstance(raw_order, bool)


def _order_session_events(
    events: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Order events within a single session without mixing step_index and line-order scales.

    Sort by ``step_index`` only when every event carries a valid non-bool integer
    ``step_index``. Otherwise preserve original stream order (using ``_order``
    when every event provides an integer ``_order``, else input sequence order).
    """
    if events and all(_has_valid_step_index(ev) for ev in events):
        use_order = all(_has_valid_order(ev) for ev in events)
        return [
            ev
            for _, ev in sorted(
                enumerate(events),
                key=lambda pair: (
                    pair[1]["step_index"],
                    pair[1]["_order"] if use_order else pair[0],
                ),
            )
        ]
    if events and all(_has_valid_order(ev) for ev in events):
        return [
            ev
            for _, ev in sorted(
                enumerate(events),
                key=lambda pair: (pair[1]["_order"], pair[0]),
            )
        ]
    return list(events)


def _build_prefix_alignment_metrics(
    eligible_pairs: int,
    total_prev_ctx: int,
    total_cache_read: int,
    partial_break_count: int,
    zero_break_count: int,
) -> PrefixAlignmentMetrics:
    if eligible_pairs <= 0 or total_prev_ctx <= 0:
        return PrefixAlignmentMetrics()
    return PrefixAlignmentMetrics(
        eligible_pairs=eligible_pairs,
        total_prev_ctx=total_prev_ctx,
        total_cache_read=total_cache_read,
        alignment_rate=round(total_cache_read / total_prev_ctx, 4),
        partial_break_count=partial_break_count,
        partial_break_rate=round(partial_break_count / eligible_pairs, 4),
        zero_break_count=zero_break_count,
        zero_break_rate=round(zero_break_count / eligible_pairs, 4),
    )


def _buckets_to_by_model(
    buckets: Mapping[str, Mapping[str, int]],
) -> dict[str, ModelUsage]:
    return {
        model: ModelUsage(
            model=model,
            input_tokens=b["input_tokens"],
            cache_read_tokens=b["cache_read_tokens"],
            output_tokens=b["output_tokens"],
            eff_in=_calc_eff_in(b["input_tokens"], b["cache_read_tokens"]),
            cold_start_in=b["cold_start_in"],
            calls=b["calls"],
            cache_hit_rate=_calc_cache_hit_rate(
                b["input_tokens"], b["cache_read_tokens"]
            ),
        )
        for model, b in sorted(buckets.items())
    }


def _derive_first_pass_approved(verdict: str | None, rounds: int) -> bool | None:
    if not isinstance(verdict, str) or not verdict:
        return None
    is_approved = verdict.lower() in _APPROVED_VERDICTS
    if is_approved and rounds == 1:
        return True
    if is_approved and rounds > 1:
        return False
    if not is_approved:
        return False
    return None


def compute_prefix_alignment(
    events_by_session: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    max_gap_seconds: float = 60.0,
    min_prev_ctx: int = 10_000,
) -> PrefixAlignmentMetrics:
    """Compute prefix cache alignment rate across consecutive planner turns.

    Each session is evaluated independently in ``step_index`` order. A
    ``CHECKPOINT`` event breaks continuity. A pair qualifies when both turns
    share the same non-empty ``model`` label, satisfy
    ``0 <= dt <= max_gap_seconds``, and the previous turn has
    ``prev_input + prev_cache_read >= min_prev_ctx``.
    """
    eligible_pairs = 0
    total_prev_ctx = 0
    total_cache_read = 0
    partial_break_count = 0
    zero_break_count = 0

    for events in events_by_session.values():
        ordered = _order_session_events(events)
        prev: dict[str, Any] | None = None
        for ev in ordered:
            ev_type = str(ev.get("type") or "").strip().upper()
            if ev_type == "CHECKPOINT":
                prev = None
                continue
            if ev_type != "PLANNER_RESPONSE":
                continue

            inp, cache, _ = _extract_event_usage(ev)
            if inp + cache <= 0:
                continue

            curr_model = _extract_event_model(ev).lower()
            curr_ts = _parse_timestamp(ev.get("created_at"))
            curr = {
                "model": curr_model,
                "ts": curr_ts,
                "inp": inp,
                "cache": cache,
                "ctx": inp + cache,
            }

            if prev is not None:
                same_model = bool(curr_model) and curr_model == prev["model"]
                valid_gap = False
                if prev["ts"] is not None and curr_ts is not None:
                    dt = (curr_ts - prev["ts"]).total_seconds()
                    valid_gap = 0.0 <= dt <= max_gap_seconds
                prev_ctx = prev["ctx"]
                if same_model and valid_gap and prev_ctx >= min_prev_ctx and prev_ctx > 0:
                    eligible_pairs += 1
                    total_prev_ctx += prev_ctx
                    total_cache_read += cache
                    if cache == 0:
                        zero_break_count += 1
                    elif cache * 10 < prev_ctx * 9:
                        partial_break_count += 1

            prev = curr

    return _build_prefix_alignment_metrics(
        eligible_pairs,
        total_prev_ctx,
        total_cache_read,
        partial_break_count,
        zero_break_count,
    )


def calculate_weighted_eq_tokens(
    by_model: Mapping[str, ModelUsage],
    pricing: dict[str, Any] | None = None,
) -> tuple[float, dict[str, float]]:
    """Calculate weighted equivalent tokens across all pricing sensitivity profiles."""
    cfg = pricing if pricing is not None else load_pricing_config()
    default_profile = str(cfg["default_profile"])
    profiles = cfg["sensitivity_profiles"]
    unknown_family = str(cfg.get("unknown_family", "unknown"))

    sensitivity: dict[str, float] = {}
    for profile_name, profile_cfg in profiles.items():
        weights = profile_cfg["token_weights"]
        w_in = float(weights["uncached_input"])
        w_cache = float(weights["cache_read"])
        w_out = float(weights["output"])
        mults = profile_cfg["family_multipliers"]

        total = 0.0
        for bucket_key, usage in by_model.items():
            family = resolve_model_family(usage.model or bucket_key, cfg)
            mult = float(mults.get(family, mults.get(unknown_family, 1.0)))
            total += (
                usage.input_tokens * w_in
                + usage.cache_read_tokens * w_cache
                + usage.output_tokens * w_out
            ) * mult
        sensitivity[str(profile_name)] = round(total, 2)

    return sensitivity[default_profile], sensitivity


# ---------------------------------------------------------------------------
# Phase timing, workflow health, and aggregation helpers
# ---------------------------------------------------------------------------


def _map_phase_name(raw_phase: str) -> str:
    cleaned = raw_phase.strip()
    if not cleaned:
        return "other"
    lower = cleaned.lower()
    spaced_as_underscore = re.sub(r"\s+", "_", lower)
    spaced_removed = re.sub(r"\s+", "", lower)
    for prefix, canonical in _PHASE_PREFIX_MAP:
        if (
            lower == prefix
            or lower.startswith(prefix)
            or spaced_as_underscore == prefix
            or spaced_as_underscore.startswith(prefix)
            or spaced_removed == prefix
            or spaced_removed.startswith(prefix)
        ):
            return canonical
    return sanitize_text(cleaned)


def _extract_phase_timings(metrics: Mapping[str, Any] | None) -> list[PhaseTiming]:
    if not isinstance(metrics, Mapping):
        return []
    raw_phases = metrics.get("phases")
    if not raw_phases:
        return []

    grouped: dict[str, dict[str, Any]] = {}

    def _add(phase_key: str, dur: float, status: str) -> None:
        mapped = _map_phase_name(phase_key)
        entry = grouped.setdefault(mapped, {"duration": 0.0, "status": "ok"})
        entry["duration"] += max(0.0, dur)
        if status.lower() in _FAILED_STATUSES:
            entry["status"] = status.lower()

    if isinstance(raw_phases, Mapping):
        for pk, pv in raw_phases.items():
            if not isinstance(pv, Mapping):
                continue
            dur = _safe_float(pv.get("duration_seconds"))
            status = str(pv.get("status") or "ok").strip() or "ok"
            _add(str(pk), dur, status)
    elif isinstance(raw_phases, list):
        for item in raw_phases:
            if not isinstance(item, Mapping):
                continue
            pk = str(item.get("phase") or "").strip()
            if not pk:
                continue
            dur = _safe_float(item.get("duration_seconds"))
            status = str(item.get("status") or "ok").strip() or "ok"
            _add(pk, dur, status)

    ordered_keys = [p for p in CANONICAL_PHASES if p in grouped] + sorted(
        k for k in grouped if k not in CANONICAL_PHASES
    )
    return [
        PhaseTiming(
            phase=k,
            duration_seconds=round(grouped[k]["duration"], 2),
            status=grouped[k]["status"],
        )
        for k in ordered_keys
    ]


def _extract_state_health(
    state: Mapping[str, Any] | None,
    meta: Mapping[str, Any],
) -> tuple[int, bool | None, int, int, dict[str, Any]]:
    state_dict = state if isinstance(state, Mapping) else {}
    metrics = state_dict.get("metrics") if isinstance(state_dict.get("metrics"), Mapping) else {}

    # Rounds
    rounds = 0
    for candidate in (
        state_dict.get("rounds"),
        metrics.get("rounds"),
        state_dict.get("round"),
        metrics.get("round"),
    ):
        val = _safe_int(candidate)
        if val > rounds:
            rounds = val
    reviews = state_dict.get("reviews")
    if isinstance(reviews, list) and len(reviews) > rounds:
        rounds = len(reviews)
    review_routing = metrics.get("review_routing")
    if isinstance(review_routing, Mapping):
        rr_rounds = _safe_int(review_routing.get("rounds"))
        if rr_rounds > rounds:
            rounds = rr_rounds
    if meta.get("rounds", 0) > rounds:
        rounds = int(meta["rounds"])

    # Verdict & workflow metadata
    final_review = state_dict.get("final_review")
    verdict = None
    if isinstance(final_review, Mapping) and isinstance(final_review.get("verdict"), str):
        verdict = final_review["verdict"].strip()
    elif isinstance(state_dict.get("verdict"), str):
        verdict = state_dict["verdict"].strip()
    elif isinstance(meta.get("verdict"), str):
        verdict = meta["verdict"].strip()

    first_pass_approved: bool | None = None
    explicit_fpa = state_dict.get("first_pass_approved")
    if isinstance(explicit_fpa, bool):
        first_pass_approved = explicit_fpa
    elif isinstance(metrics.get("first_pass_approved"), bool):
        first_pass_approved = metrics["first_pass_approved"]
    else:
        first_pass_approved = _derive_first_pass_approved(verdict, rounds)

    # Reboots
    if "work_reboots" in metrics or "review_reboots" in metrics:
        reboots = _safe_int(metrics.get("work_reboots")) + _safe_int(
            metrics.get("review_reboots")
        )
    elif "reboots" in metrics:
        reboots = _safe_int(metrics.get("reboots"))
    elif "reboots" in state_dict:
        reboots = _safe_int(state_dict.get("reboots"))
    else:
        reboots = _safe_int(meta.get("reboots"))

    # TTL expirations (prefer authoritative state metrics over transcript regex)
    if "ttl_expirations" in metrics:
        ttl_expirations = max(0, _safe_int(metrics.get("ttl_expirations")))
    elif isinstance(metrics.get("prefix_cache_decisions"), list):
        ttl_expirations = 0
        for entry in metrics["prefix_cache_decisions"]:
            if isinstance(entry, Mapping):
                marker = f"{entry.get('action', '')} {entry.get('reason', '')}".lower()
                if "ttl" in marker and "expir" in marker:
                    ttl_expirations += 1
    else:
        ttl_expirations = max(0, _safe_int(meta.get("ttl_expirations")))

    version = (
        state_dict.get("plugin_version")
        or state_dict.get("version")
        or meta.get("version")
    )
    tier = state_dict.get("tier") or meta.get("tier")
    profile = state_dict.get("profile") or meta.get("profile")
    review_mode = state_dict.get("review_mode") or meta.get("review_mode")
    if not review_mode and isinstance(review_routing, Mapping):
        review_mode = review_routing.get("mode")

    is_agy_pdd = bool(
        meta.get("is_agy_pdd")
        or any(k in state_dict for k in ("task_id", "tier", "profile", "phase_metrics", "sessions"))
        or bool(metrics)
    )
    workflow_meta = {
        "is_agy_pdd": is_agy_pdd,
        "version": str(version).strip() if isinstance(version, str) and version.strip() else None,
        "tier": str(tier).strip() if isinstance(tier, str) and tier.strip() else None,
        "profile": str(profile).strip() if isinstance(profile, str) and profile.strip() else None,
        "review_mode": (
            str(review_mode).strip() if isinstance(review_mode, str) and review_mode.strip() else None
        ),
        "verdict": verdict or None,
    }
    return rounds, first_pass_approved, reboots, ttl_expirations, workflow_meta


def _aggregate_by_model_from_events(
    events_by_session: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[dict[str, ModelUsage], int, list[datetime]]:
    """Aggregate per-model token usage from normalized transcript events.

    ``cold_start_in`` is recorded once per session on that session's first valid
    ``PLANNER_RESPONSE`` call, matching ``agy_pdd_workflow.py`` semantics.
    """
    buckets: dict[str, dict[str, int]] = {}
    session_count_with_events = 0
    timestamps: list[datetime] = []

    for events in events_by_session.values():
        ordered = _order_session_events(events)
        session_first_recorded = False
        session_has_planner = False
        for ev in ordered:
            if str(ev.get("type") or "").strip().upper() != "PLANNER_RESPONSE":
                continue
            inp, cache, out = _extract_event_usage(ev)
            if inp + cache + out <= 0:
                continue
            session_has_planner = True
            ts = _parse_timestamp(ev.get("created_at"))
            if ts is not None:
                timestamps.append(ts)
            model = _extract_event_model(ev) or "unknown"
            bucket = buckets.setdefault(
                model,
                {
                    "input_tokens": 0,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                    "cold_start_in": 0,
                    "calls": 0,
                },
            )
            bucket["input_tokens"] += inp
            bucket["cache_read_tokens"] += cache
            bucket["output_tokens"] += out
            bucket["calls"] += 1
            if not session_first_recorded and inp + cache > 0:
                bucket["cold_start_in"] += inp
                session_first_recorded = True
        if session_has_planner:
            session_count_with_events += 1

    return _buckets_to_by_model(buckets), session_count_with_events, timestamps


def _build_by_model_from_state(metrics: Mapping[str, Any]) -> tuple[dict[str, ModelUsage], int, int]:
    """Build ``by_model`` fallback from ``state.json['metrics']``."""
    raw_by_model = metrics.get("by_model")
    by_model: dict[str, ModelUsage] = {}
    if isinstance(raw_by_model, Mapping) and raw_by_model:
        for model_key, bucket in raw_by_model.items():
            if not isinstance(bucket, Mapping):
                continue
            model_name = str(bucket.get("model") or model_key).strip() or "unknown"
            inp = max(0, _safe_int(bucket.get("input_tokens")))
            cache = max(0, _safe_int(bucket.get("cache_read_tokens")))
            out = max(0, _safe_int(bucket.get("output_tokens")))
            cold_in = max(0, _safe_int(bucket.get("cold_start_in")))
            calls = max(0, _safe_int(bucket.get("calls")))
            raw_eff_in = bucket.get("eff_in")
            if "eff_in" in bucket and raw_eff_in is not None:
                parsed_eff_in = _safe_float(raw_eff_in, default=-1.0)
                eff_in = (
                    round(parsed_eff_in, 2)
                    if parsed_eff_in >= 0.0
                    else _calc_eff_in(inp, cache)
                )
            else:
                eff_in = _calc_eff_in(inp, cache)

            raw_hit_rate = bucket.get("cache_hit_rate")
            if "cache_hit_rate" in bucket and raw_hit_rate is not None:
                parsed_hit_rate = _safe_float(raw_hit_rate, default=-1.0)
                hit_rate = (
                    round(parsed_hit_rate, 4)
                    if 0.0 <= parsed_hit_rate <= 1.0
                    else _calc_cache_hit_rate(inp, cache)
                )
            else:
                hit_rate = _calc_cache_hit_rate(inp, cache)
            by_model[model_name] = ModelUsage(
                model=model_name,
                input_tokens=inp,
                cache_read_tokens=cache,
                output_tokens=out,
                eff_in=eff_in,
                cold_start_in=cold_in,
                calls=calls,
                cache_hit_rate=hit_rate,
            )
    else:
        wf_total = metrics.get("workflow_total")
        if isinstance(wf_total, Mapping):
            inp = max(0, _safe_int(wf_total.get("input_tokens")))
            cache = max(0, _safe_int(wf_total.get("cache_read_tokens")))
            out = max(0, _safe_int(wf_total.get("output_tokens")))
            if inp + cache + out > 0:
                model_name = str(wf_total.get("model") or "unknown").strip() or "unknown"
                by_model[model_name] = ModelUsage(
                    model=model_name,
                    input_tokens=inp,
                    cache_read_tokens=cache,
                    output_tokens=out,
                    eff_in=_calc_eff_in(inp, cache),
                    cold_start_in=max(0, _safe_int(metrics.get("cold_start_in"))),
                    calls=max(0, _safe_int(metrics.get("calls"))),
                    cache_hit_rate=_calc_cache_hit_rate(inp, cache),
                )

    total_calls = sum(u.calls for u in by_model.values()) or max(
        0, _safe_int(metrics.get("calls"))
    )
    total_cold = sum(u.cold_start_in for u in by_model.values()) or max(
        0, _safe_int(metrics.get("cold_start_in"))
    )
    return by_model, total_calls, total_cold


def _build_analysis_result(
    *,
    source: str,
    session_count: int,
    by_model: dict[str, ModelUsage],
    prefix_alignment: PrefixAlignmentMetrics,
    duration_seconds: float,
    phase_timings: list[PhaseTiming],
    rounds: int,
    first_pass_approved: bool | None,
    reboots: int,
    ttl_expirations: int,
    workflow_meta: dict[str, Any],
    warnings: list[str],
    pricing: dict[str, Any] | None,
    override_total_calls: int | None = None,
    override_cold_start_in: int | None = None,
) -> RunAnalysisResult:
    total_in = sum(u.input_tokens for u in by_model.values())
    total_cache = sum(u.cache_read_tokens for u in by_model.values())
    total_out = sum(u.output_tokens for u in by_model.values())
    total_eff_in = round(sum(u.eff_in for u in by_model.values()), 2)
    total_calls = (
        override_total_calls
        if override_total_calls is not None
        else sum(u.calls for u in by_model.values())
    )
    total_cold = (
        override_cold_start_in
        if override_cold_start_in is not None
        else sum(u.cold_start_in for u in by_model.values())
    )
    weighted_eq, sensitivity = calculate_weighted_eq_tokens(by_model, pricing=pricing)
    home_str, username_patterns = _compile_sanitizers()
    return RunAnalysisResult(
        source=source,
        session_count=session_count,
        by_model=by_model,
        total_input_tokens=total_in,
        total_cache_read_tokens=total_cache,
        total_output_tokens=total_out,
        total_eff_in=total_eff_in,
        total_cold_start_in=total_cold,
        total_calls=total_calls,
        cache_hit_rate=_calc_cache_hit_rate(total_in, total_cache),
        prefix_alignment=prefix_alignment,
        duration_seconds=round(max(0.0, duration_seconds), 2),
        phase_timings=phase_timings,
        rounds=rounds,
        first_pass_approved=first_pass_approved,
        reboots=reboots,
        ttl_expirations=ttl_expirations,
        weighted_eq_tokens=weighted_eq,
        sensitivity_eq_tokens=sensitivity,
        workflow_meta=_sanitize_workflow_meta(
            workflow_meta, home_str, username_patterns
        ),
        warnings=[
            _sanitize_text_with(w, home_str, username_patterns) for w in warnings
        ],
    )


def _merge_metas(metas: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    merged = _new_meta()
    for m in metas:
        if m.get("is_agy_pdd"):
            merged["is_agy_pdd"] = True
        for key in ("version", "tier", "profile", "review_mode", "verdict"):
            if m.get(key) and not merged[key]:
                merged[key] = m[key]
        merged["reboots"] += _safe_int(m.get("reboots"))
        merged["rounds"] = max(merged["rounds"], _safe_int(m.get("rounds")))
        merged["ttl_expirations"] += _safe_int(m.get("ttl_expirations"))
    return merged


# ---------------------------------------------------------------------------
# Public run analysis & local scanning APIs
# ---------------------------------------------------------------------------


def _load_state_file(state_path: Path | str | None, warnings: list[str]) -> Mapping[str, Any] | None:
    if state_path is None:
        return None
    path = Path(state_path)
    is_file, stat_err = _safe_path_is_file(path)
    if stat_err is not None:
        warnings.append(f"failed to access state file: {stat_err}")
        return None
    if not is_file:
        warnings.append("state file not found")
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as exc:
        warnings.append(f"failed to read state file: {type(exc).__name__}")
        return None
    if not isinstance(loaded, dict):
        warnings.append("state file root is not a JSON object")
        return None
    return loaded


def analyze_run(
    conversation_id: str | None = None,
    state_path: Path | str | None = None,
    *,
    state: Mapping[str, Any] | None = None,
    run_session_ids: Sequence[str] | None = None,
    brain_dir: Path | str | None = None,
    pricing: dict[str, Any] | None = None,
) -> RunAnalysisResult:
    """Analyze a single workflow run from transcripts with ``state.json`` fallback."""
    warnings: list[str] = []
    pricing_cfg = pricing if pricing is not None else load_pricing_config()
    resolved_state = state if state is not None else _load_state_file(state_path, warnings)
    brain_roots = resolve_brain_dirs(brain_dir)

    session_ids = collect_run_session_ids(
        conversation_id=conversation_id,
        state=resolved_state,
        run_session_ids=run_session_ids,
        brain_dir=brain_dir,
    )

    events_by_session: dict[str, list[dict[str, Any]]] = {}
    metas: list[dict[str, Any]] = []
    for sid in session_ids:
        tx_path = _find_transcript_path(brain_roots, sid)
        sref = _session_ref(sid)
        is_file, stat_err = _safe_path_is_file(tx_path)
        if stat_err is not None:
            warnings.append(f"skipped transcript {sref}: {stat_err}")
            continue
        if not is_file:
            continue
        events, meta, _, bad_lines, skip_reason = _read_transcript_events(tx_path)
        if skip_reason is not None:
            warnings.append(f"skipped transcript {sref}: {skip_reason}")
            continue
        if bad_lines > 0:
            warnings.append(f"ignored {bad_lines} malformed line(s) in {sref}")
        events_by_session[sid] = events
        metas.append(meta)

    merged_meta = _merge_metas(metas)
    metrics = (
        resolved_state.get("metrics")
        if isinstance(resolved_state, Mapping)
        and isinstance(resolved_state.get("metrics"), Mapping)
        else {}
    )
    phase_timings = _extract_phase_timings(metrics)
    rounds, first_pass_approved, reboots, ttl_expirations, workflow_meta = (
        _extract_state_health(resolved_state, merged_meta)
    )

    by_model, active_sessions, timestamps = _aggregate_by_model_from_events(events_by_session)
    if by_model:
        prefix_alignment = compute_prefix_alignment(events_by_session)
        if len(timestamps) >= 2:
            duration_seconds = (max(timestamps) - min(timestamps)).total_seconds()
        else:
            duration_seconds = _safe_float(metrics.get("total_duration_seconds"))
        return _build_analysis_result(
            source="transcript",
            session_count=active_sessions,
            by_model=by_model,
            prefix_alignment=prefix_alignment,
            duration_seconds=duration_seconds,
            phase_timings=phase_timings,
            rounds=rounds,
            first_pass_approved=first_pass_approved,
            reboots=reboots,
            ttl_expirations=ttl_expirations,
            workflow_meta=workflow_meta,
            warnings=warnings,
            pricing=pricing_cfg,
        )

    # Graceful fallback to state.json["metrics"] (AC-2)
    if metrics:
        fb_by_model, fb_calls, fb_cold = _build_by_model_from_state(metrics)
        has_state_signal = bool(
            fb_by_model
            or fb_calls > 0
            or phase_timings
            or _safe_float(metrics.get("total_duration_seconds")) > 0
        )
        if has_state_signal:
            warnings.append(
                "no valid transcript events found; fell back to state.json metrics"
            )
            return _build_analysis_result(
                source="state_fallback",
                session_count=len(session_ids),
                by_model=fb_by_model,
                prefix_alignment=PrefixAlignmentMetrics(),
                duration_seconds=_safe_float(metrics.get("total_duration_seconds")),
                phase_timings=phase_timings,
                rounds=rounds,
                first_pass_approved=first_pass_approved,
                reboots=reboots,
                ttl_expirations=ttl_expirations,
                workflow_meta=workflow_meta,
                warnings=warnings,
                pricing=pricing_cfg,
                override_total_calls=fb_calls,
                override_cold_start_in=fb_cold,
            )

    warnings.append("no valid transcript events or state.json metrics available")
    return _build_analysis_result(
        source="empty",
        session_count=0,
        by_model={},
        prefix_alignment=PrefixAlignmentMetrics(),
        duration_seconds=0.0,
        phase_timings=[],
        rounds=rounds,
        first_pass_approved=first_pass_approved,
        reboots=reboots,
        ttl_expirations=ttl_expirations,
        workflow_meta=workflow_meta,
        warnings=warnings,
        pricing=pricing_cfg,
    )


def _aggregate_session_summaries(
    summaries: Sequence[LocalSessionSummary],
    pricing: dict[str, Any],
) -> RunAnalysisResult:
    if not summaries:
        return _build_analysis_result(
            source="empty",
            session_count=0,
            by_model={},
            prefix_alignment=PrefixAlignmentMetrics(),
            duration_seconds=0.0,
            phase_timings=[],
            rounds=0,
            first_pass_approved=None,
            reboots=0,
            ttl_expirations=0,
            workflow_meta={"is_agy_pdd": False, "version": None, "tier": None, "profile": None, "review_mode": None, "verdict": None},
            warnings=[],
            pricing=pricing,
        )

    merged_buckets: dict[str, dict[str, int]] = {}
    eligible_pairs = 0
    total_prev_ctx = 0
    total_cache_read = 0
    partial_break_count = 0
    zero_break_count = 0
    total_duration = 0.0
    total_reboots = 0
    total_ttl = 0
    total_rounds = 0
    warnings: list[str] = []
    any_transcript = False

    for summary in summaries:
        a = summary.analysis
        if a.source == "transcript":
            any_transcript = True
        total_duration += a.duration_seconds
        total_reboots += a.reboots
        total_ttl += a.ttl_expirations
        total_rounds += a.rounds
        warnings.extend(a.warnings)

        pa = a.prefix_alignment
        eligible_pairs += pa.eligible_pairs
        total_prev_ctx += pa.total_prev_ctx
        total_cache_read += pa.total_cache_read
        partial_break_count += pa.partial_break_count
        zero_break_count += pa.zero_break_count

        for model_name, u in a.by_model.items():
            b = merged_buckets.setdefault(
                model_name,
                {
                    "input_tokens": 0,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                    "cold_start_in": 0,
                    "calls": 0,
                },
            )
            b["input_tokens"] += u.input_tokens
            b["cache_read_tokens"] += u.cache_read_tokens
            b["output_tokens"] += u.output_tokens
            b["cold_start_in"] += u.cold_start_in
            b["calls"] += u.calls

    by_model = _buckets_to_by_model(merged_buckets)
    prefix_alignment = _build_prefix_alignment_metrics(
        eligible_pairs,
        total_prev_ctx,
        total_cache_read,
        partial_break_count,
        zero_break_count,
    )

    return _build_analysis_result(
        source="transcript" if any_transcript else "empty",
        session_count=len(summaries),
        by_model=by_model,
        prefix_alignment=prefix_alignment,
        duration_seconds=total_duration,
        phase_timings=[],
        rounds=total_rounds,
        first_pass_approved=None,
        reboots=total_reboots,
        ttl_expirations=total_ttl,
        workflow_meta={
            "is_agy_pdd": all(s.is_agy_pdd for s in summaries),
            "version": None,
            "tier": None,
            "profile": None,
            "review_mode": None,
            "verdict": None,
        },
        warnings=warnings,
        pricing=pricing,
    )


def _expand_local_subtree(
    root_id: str,
    children_map: Mapping[str, Sequence[str]],
    parsed_ids: set[str],
    *,
    max_depth: int = 4,
) -> list[str]:
    ordered: list[str] = [root_id]
    visited: set[str] = {root_id}
    queue: deque[tuple[str, int]] = deque([(root_id, 0)])
    while queue:
        cid, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for child in children_map.get(cid, ()):
            if child in parsed_ids and child not in visited:
                visited.add(child)
                ordered.append(child)
                queue.append((child, depth + 1))
    return ordered


def _select_local_root_groups(
    parsed_records: Mapping[str, dict[str, Any]],
    *,
    group_children: bool,
    max_depth: int = 4,
) -> list[tuple[str, list[str]]]:
    if not group_children:
        return [(sid, [sid]) for sid in parsed_records]

    parsed_ids = set(parsed_records.keys())
    children_map: dict[str, list[str]] = {}
    known_children: set[str] = set()
    for sid, rec in parsed_records.items():
        valid_children = [
            c for c in rec["child_ids"] if c in parsed_ids and c != sid
        ]
        children_map[sid] = valid_children
        known_children.update(valid_children)

    # Top-level roots are sessions not referenced as children by another parsed session.
    roots = [sid for sid in parsed_records if sid not in known_children]
    groups: list[tuple[str, list[str]]] = []
    covered: set[str] = set()

    for root_id in roots:
        subtree = _expand_local_subtree(
            root_id, children_map, parsed_ids, max_depth=max_depth
        )
        groups.append((root_id, subtree))
        covered.update(subtree)

    # Break pure cycles (every member has an in-edge) deterministically by earliest start time.
    remaining = [sid for sid in parsed_records if sid not in covered]
    if remaining:
        remaining.sort(
            key=lambda sid: (
                parsed_records[sid]["mtime_dt"].timestamp(),
                sid,
            )
        )
        for sid in remaining:
            if sid in covered:
                continue
            subtree = _expand_local_subtree(
                sid, children_map, parsed_ids, max_depth=max_depth
            )
            groups.append((sid, subtree))
            covered.update(subtree)

    return groups


def scan_local_transcripts(
    *,
    brain_dir: Path | str | None = None,
    recent: int | None = None,
    since: str | datetime | None = None,
    until: str | datetime | None = None,
    pricing: dict[str, Any] | None = None,
    now: datetime | None = None,
    group_children: bool = True,
    exclude_benchmarks: bool = False,
) -> LocalScanReport:
    """Scan local Antigravity transcripts and group ``agy-pdd`` vs non-plugin sessions."""
    if recent is not None and recent < 0:
        raise ValueError("recent must be >= 0")

    pricing_cfg = pricing if pricing is not None else load_pricing_config()
    ref_now = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)
    since_dt = _parse_time_bound(since, now=ref_now, is_until=False)
    until_dt = _parse_time_bound(until, now=ref_now, is_until=True)

    brain_roots = resolve_brain_dirs(brain_dir)
    scanned_count = 0
    skipped_files: list[dict[str, str]] = []
    entries: list[tuple[Path, Path]] = []
    seen_session_names: set[str] = set()

    for brain_root in brain_roots:
        root_is_dir, root_err = _safe_path_is_dir(brain_root)
        if root_err is not None:
            skipped_files.append(
                {
                    "session_ref": "<brain_dir>",
                    "reason": sanitize_text(root_err),
                }
            )
            continue
        if not root_is_dir:
            continue
        try:
            root_entries = sorted(brain_root.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for entry in root_entries:
            if entry.name not in seen_session_names:
                seen_session_names.add(entry.name)
                entries.append((brain_root, entry))

    if not entries:
        return LocalScanReport(skipped_files=skipped_files)

    # Pass 1: parse each transcript once (preserving its own brain_root and direct child IDs).
    parsed_records: dict[str, dict[str, Any]] = {}
    for entry_root, entry in entries:
        entry_is_dir, entry_err = _safe_path_is_dir(entry)
        if entry_err is not None:
            skipped_files.append(
                {
                    "session_ref": _session_ref(entry.name),
                    "reason": sanitize_text(entry_err),
                }
            )
            continue
        if not entry_is_dir:
            continue
        session_id = entry.name
        if not _is_valid_session_id(session_id):
            continue
        tx_path = _transcript_path(entry_root, session_id)
        try:
            if not tx_path.exists():
                continue
        except OSError as exc:
            skipped_files.append(
                {
                    "session_ref": _session_ref(session_id),
                    "reason": sanitize_text(f"stat_error:{type(exc).__name__}"),
                }
            )
            continue

        scanned_count += 1
        sref = _session_ref(session_id)

        try:
            mtime_dt = datetime.fromtimestamp(tx_path.stat().st_mtime, tz=timezone.utc)
        except OSError as exc:
            skipped_files.append(
                {
                    "session_ref": sref,
                    "reason": sanitize_text(f"stat_error:{type(exc).__name__}"),
                }
            )
            continue

        events, meta, _, bad_lines, skip_reason, child_ids = (
            _read_transcript_events_core(
                tx_path,
                session_id=session_id if group_children else None,
            )
        )
        if skip_reason is not None:
            skipped_files.append(
                {
                    "session_ref": sref,
                    "reason": sanitize_text(skip_reason),
                }
            )
            continue

        parsed_records[session_id] = {
            "session_ref": sref,
            "mtime_dt": mtime_dt,
            "events": events,
            "meta": meta,
            "bad_lines": bad_lines,
            "child_ids": child_ids,
        }

    # Pass 2: roll up parent->child subtrees (or keep flat when group_children=False).
    candidates: list[tuple[datetime | None, LocalSessionSummary]] = []
    excluded_benchmark_count = 0
    root_groups = _select_local_root_groups(
        parsed_records, group_children=group_children
    )

    for root_id, subtree_ids in root_groups:
        root_rec = parsed_records[root_id]
        events_by_session = {
            sid: parsed_records[sid]["events"] for sid in subtree_ids
        }
        session_warnings: list[str] = []
        merged_meta = dict(root_rec["meta"])
        merged_meta["reboots"] = int(merged_meta.get("reboots", 0))
        merged_meta["rounds"] = int(merged_meta.get("rounds", 0))
        merged_meta["ttl_expirations"] = int(merged_meta.get("ttl_expirations", 0))

        for idx, sid in enumerate(subtree_ids):
            rec = parsed_records[sid]
            if rec["bad_lines"] > 0:
                session_warnings.append(
                    f"ignored {rec['bad_lines']} malformed line(s) in {rec['session_ref']}"
                )
            if idx == 0:
                continue
            cmeta = rec["meta"]
            if cmeta.get("is_agy_pdd"):
                merged_meta["is_agy_pdd"] = True
            if cmeta.get("is_benchmark"):
                merged_meta["is_benchmark"] = True
            for field_key in ("version", "tier", "profile", "review_mode", "verdict"):
                if not merged_meta.get(field_key) and cmeta.get(field_key):
                    merged_meta[field_key] = cmeta[field_key]
            merged_meta["rounds"] = max(
                int(merged_meta["rounds"]), int(cmeta.get("rounds", 0))
            )
            merged_meta["reboots"] += int(cmeta.get("reboots", 0))
            merged_meta["ttl_expirations"] += int(cmeta.get("ttl_expirations", 0))

        if not merged_meta["is_agy_pdd"]:
            merged_meta["version"] = None

        by_model, active_sessions, timestamps = _aggregate_by_model_from_events(
            events_by_session
        )
        if timestamps:
            start_dt = min(timestamps)
            end_dt = max(timestamps)
            duration_seconds = (end_dt - start_dt).total_seconds()
        else:
            start_dt = root_rec["mtime_dt"]
            end_dt = root_rec["mtime_dt"]
            duration_seconds = 0.0

        anchor_dt = end_dt or start_dt
        if since_dt is not None and anchor_dt is not None and anchor_dt < since_dt:
            continue
        if until_dt is not None and anchor_dt is not None and anchor_dt > until_dt:
            continue

        if exclude_benchmarks and merged_meta.get("is_benchmark"):
            excluded_benchmark_count += 1
            continue

        prefix_alignment = (
            compute_prefix_alignment(events_by_session)
            if by_model
            else PrefixAlignmentMetrics()
        )
        is_agy_pdd = bool(merged_meta["is_agy_pdd"])
        rounds = int(merged_meta["rounds"])
        verdict = merged_meta["verdict"]
        first_pass_approved = _derive_first_pass_approved(verdict, rounds)

        workflow_meta = {
            "is_agy_pdd": is_agy_pdd,
            "version": merged_meta["version"],
            "tier": merged_meta["tier"],
            "profile": merged_meta["profile"],
            "review_mode": merged_meta["review_mode"],
            "verdict": verdict,
        }
        analysis = _build_analysis_result(
            source="transcript" if by_model else "empty",
            session_count=active_sessions if by_model else 0,
            by_model=by_model,
            prefix_alignment=prefix_alignment,
            duration_seconds=duration_seconds,
            phase_timings=[],
            rounds=rounds,
            first_pass_approved=first_pass_approved,
            reboots=int(merged_meta["reboots"]),
            ttl_expirations=int(merged_meta["ttl_expirations"]),
            workflow_meta=workflow_meta,
            warnings=session_warnings,
            pricing=pricing_cfg,
        )

        summary = LocalSessionSummary(
            session_ref=root_rec["session_ref"],
            started_at=start_dt.isoformat() if start_dt is not None else None,
            ended_at=end_dt.isoformat() if end_dt is not None else None,
            is_agy_pdd=is_agy_pdd,
            version=merged_meta["version"],
            tier=merged_meta["tier"],
            profile=merged_meta["profile"],
            review_mode=merged_meta["review_mode"],
            verdict=verdict,
            analysis=analysis,
        )
        candidates.append((anchor_dt, summary))

    candidates.sort(
        key=lambda item: (
            item[0].timestamp() if item[0] is not None else float("-inf"),
            item[1].session_ref,
        ),
        reverse=True,
    )
    matched = [s for _, s in candidates]
    if recent is not None:
        matched = matched[:recent]

    pdd_sessions = [s for s in matched if s.is_agy_pdd]
    non_pdd_sessions = [s for s in matched if not s.is_agy_pdd]

    return LocalScanReport(
        scanned_count=scanned_count,
        matched_count=len(matched),
        excluded_benchmark_count=excluded_benchmark_count,
        pdd_sessions=pdd_sessions,
        non_pdd_sessions=non_pdd_sessions,
        pdd_aggregate=_aggregate_session_summaries(pdd_sessions, pricing_cfg),
        non_pdd_aggregate=_aggregate_session_summaries(non_pdd_sessions, pricing_cfg),
        skipped_files=skipped_files,
    )
