"""AGY PDD (反重力拼多多 · 快/好/省) Antigravity Dynamic Workflow (/run-workflow) script (v2.3.2).

Cache-First, Tier-Routed, Context-Budgeted Architecture:
  0. Deterministic Pre-Flight (0 Token):
     - Auto-detects or loads `tier` (S/M/L) & `profile` (economy/balanced/quality)
     - Captures `git_baseline` (`base_head`, `initial_dirty_files`) and repo standards excerpt
  1. Phase 1 — Tiered Planning (skipped automatically when `skip_plan=True`, `p2_fix`, `closeout_only`, or plan exists):
     - L tier: parallel `Helium (Low)` read-only Scouts -> `Neon (High)` Architect (+ optional Plan Critique)
     - M tier: `Neon (Medium)` Planner with pre-injected repo layout & standards
     - S tier: `Helium (High)` lightweight Planner
     - Deterministic 0-token plan contract validation (AC count, existing file checks, verify commands)
  2. Phase 2-3 — Cache-Locked Work Agent Implementation (+ optional L-tier disjoint `parallel_groups` / P2 fix continuation):
     - Work Agent locks `(model, effort)` for the entire persistent session (zero mid-session cache reset)
     - Injects repo standards upfront to maximize first-pass approval rate
  3. Phase 3.5 — 0-Token Deterministic Local Quality Gate (before ANY LLM Review):
     - Enforces `tests_passed`, runs `full_verify_commands` with log compression, checks `git diff --check`,
       secret regex guard, and `out_of_plan_files`
     - Fails -> bounces straight back to Work Agent at 0 LLM Review cost (escalates to 1-shot Surgeon after 2 fails)
  4. Phase 4 — Cache-First, Context-Budgeted Independent Dual-Axis Review + 0-Token Python Gatekeeper:
     - Dynamic split by measured payload size: `<= 35k` tokens (S/M) -> single isolated persistent Reviewer
       executing Turn 1 Standards -> Turn 2 Spec (~90% prefix cache reuse); `> 35k` or L tier -> parallel
       dual Reviewers with byte-for-byte identical static prefix (Layer 1 + Layer 2) and axis role at tail
     - Zero LLM Gatekeeper: deterministic Python merges axes, deduplicates, enforces P0/P1 gate, renders
       `03-review-r<N>.md`, and updates `state.json`
     - Round >= 2 / P2 Fix: TTL (<270s) + Watermark (<140k tokens) guard decides Warm Reuse vs Checkpoint Clean Reboot;
       already-PASS axes without touched scope are skipped; Scope Lock forbids new subjective P1s on untouched code
  5. Phase 5 — Bounce-Back Fix with TTL+Watermark Guard & Compact Surgeon Escalation:
     - Warm reuse appends ONLY blocking P0/P1 delta (never re-dumps full plan/impl docs)
     - Persistent P0 stall escalates to a compact 1-shot `Neon` Surgeon without invalidating Work Agent cache
  6. Phase 6 — Ultra-Lean Auto Closeout (when APPROVED & P0=P1=P2=0, P2-fix APPROVED, or `closeout_only=True`):
     - 1-shot tool-less `Gemini Helium (Low)` generates Chinese Conventional Commit (with 0-token template fallback)
     - Python 0-Token assembles English AI trailers (`AI-Coding`/`AI-Agent`/`AI-Model: <implementer model>`)
     - Secret file guard, baseline-isolated staging (`git add -A -- <task_files>`), safe commit (`--only` if unrelated staged),
       safe push (`-u` when no upstream), fault-tolerant `.handoff/<task-id>/` cleanup ONLY after commit succeeds
"""

# Built-ins injected by Antigravity's Dynamic Workflows runtime:
#   phase(name), log(*args), agent(...), parallel(...), tokens_used(...), args, WORKSPACES

import ast
import asyncio
import datetime as dt
import difflib
import hashlib
import importlib.util
import inspect
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

# ---------------------------------------------------------------------------
# 0. Configuration, Model Routing Matrix & Deterministic Helpers (Stdlib-only)
# ---------------------------------------------------------------------------
STANDARDS_CANDIDATES = (
    "AGENTS.md",
    "CLAUDE.md",
    "CODING_STANDARDS.md",
    "CONTRIBUTING.md",
    "STYLE_GUIDE.md",
    ".github/CONTRIBUTING.md",
    "docs/CODING_STANDARDS.md",
)

_NO_INCREMENTAL_DIFF_MARKER = "(本轮 patch 与上一轮无差异)"

DISPLAY_TO_CLI_MODEL = {
    "Gemini Neon (XHigh)": "gemini-4-neon-xhigh",
    "Gemini Neon (High)": "gemini-4-neon-high",
    "Gemini Neon (Medium)": "gemini-4-neon-medium",
    "Gemini Neon (Low)": "gemini-4-neon-low",
    "Gemini Carbon (High)": "gemini-4-carbon-high",
    "Gemini Carbon (Medium)": "gemini-4-carbon-medium",
    "Gemini Carbon (Low)": "gemini-4-carbon-low",
    "Gemini Helium (XHigh)": "gemini-helium-xhigh",
    "Gemini Helium (High)": "gemini-helium-high",
    "Gemini Helium (Medium)": "gemini-helium-medium",
    "Gemini Helium (Low)": "gemini-helium-low",
    "Gemini Hydrogen (High)": "gemini-4-hydrogen-high",
    "Gemini Hydrogen (Medium)": "gemini-4-hydrogen-medium",
    "Gemini Hydrogen (Low)": "gemini-4-hydrogen-low",
    "Orchestrator (Neon)": "gemini-pro-orchestrator-neon",
    "Orchestrator (Carbon)": "gemini-pro-orchestrator",
}

WORKFLOW_MODEL_TIERS = ("inherit", "flash_lite", "flash", "pro")

# Antigravity `run_workflow` `agent(..., type_name=..., model=...)` honors exact
# display model names (e.g. "Gemini Helium (High)" -> gemini-helium-high,
# "Gemini Neon (Medium)" -> gemini-4-neon-medium, "Gemini Helium (Low)" -> gemini-helium-low)
# when `type_name="self"` OR when a slim custom agent omits `model:` in its frontmatter.
# IMPORTANT: Custom agents with `model:` in frontmatter OVERRIDE `agent(..., model=...)` / `invoke_subagent(Model=...)`
# (and generic aliases like "pro"/"flash" may be misrouted by AGY to tiered fallback models),
# so all subagents MUST omit `model:` and default mode uses `"self"` with explicit display names.
# `MODEL_TO_WORKFLOW_TIER` is retained for state observability only; fallback uses `EXPLICIT_MODEL_FALLBACK_MAP`.
SLIM_WORKER_AGENT = "pdd-lean-worker"
SLIM_REVIEWER_AGENT = "pdd-lean-reviewer"
_AGENT_RESOLUTION_ERROR_RE = re.compile(
    r"(?:failed to resolve agent|subagent\s+[\"']?[^\"'\s]+[\"']?\s+not found|"
    r"not found or not allowed to be invoked|unknown agent|invalid agent type|unknown type_name)",
    re.IGNORECASE,
)
MODEL_TO_WORKFLOW_TIER = {
    "Gemini Neon (XHigh)": "pro",
    "Gemini Neon (High)": "pro",
    "Gemini Neon (Medium)": "pro",
    "Gemini Neon (Low)": "pro",
    "Gemini Carbon (High)": "pro",
    "Gemini Carbon (Medium)": "pro",
    "Gemini Carbon (Low)": "pro",
    "Gemini Helium (XHigh)": "flash",
    "Gemini Helium (High)": "flash",
    "Gemini Helium (Medium)": "flash",
    "Gemini Helium (Low)": "flash_lite",
    "Gemini Hydrogen (High)": "flash",
    "Gemini Hydrogen (Medium)": "flash",
    "Gemini Hydrogen (Low)": "flash_lite",
    "Orchestrator (Neon)": "pro",
    "Orchestrator (Carbon)": "pro",
}

# Explicit model-to-model fallback chain: NEVER emit generic tier aliases ("pro"/"flash"/"flash_lite"),
# which AGY may silently misroute to tiered models (e.g. "pro" -> helium-tiered-xhigh, "flash" -> hydrogen-tiered-high).
EXPLICIT_MODEL_FALLBACK_MAP = {
    "Gemini Neon (XHigh)": "Gemini Neon (High)",
    "Gemini Neon (High)": "Gemini Neon (Medium)",
    "Gemini Neon (Medium)": "Gemini Helium (High)",
    "Gemini Neon (Low)": "Gemini Helium (High)",
    "Gemini Carbon (High)": "Gemini Carbon (Medium)",
    "Gemini Carbon (Medium)": "Gemini Helium (High)",
    "Gemini Carbon (Low)": "Gemini Helium (High)",
    "Orchestrator (Neon)": "Gemini Neon (High)",
    "Orchestrator (Carbon)": "Gemini Carbon (High)",
    "Gemini Helium (XHigh)": "Gemini Helium (High)",
    "Gemini Helium (High)": "Gemini Helium (Medium)",
    "Gemini Helium (Medium)": "Gemini Helium (Low)",
    "Gemini Helium (Low)": None,
    "Gemini Hydrogen (High)": "Gemini Hydrogen (Medium)",
    "Gemini Hydrogen (Medium)": "Gemini Hydrogen (Low)",
    "Gemini Hydrogen (Low)": "Gemini Helium (Low)",
}

TIER_ALIAS_TO_EXPLICIT_MODEL = {
    "pro": "Gemini Neon (High)",
    "flash": "Gemini Helium (High)",
    "flash_lite": "Gemini Helium (Low)",
    "flash-lite": "Gemini Helium (Low)",
}

# Kept as backwards-compatible aliases mapped strictly to explicit display models.
MODEL_FALLBACK_TIER = EXPLICIT_MODEL_FALLBACK_MAP
TIER_DOWNGRADE_MAP = {
    "pro": "Gemini Helium (High)",
    "flash": "Gemini Helium (Low)",
}

TIER_MODEL_MATRIX = {
    "balanced": {
        "S": {
            "scout": "Gemini Helium (Low)",
            "planner": "Gemini Helium (High)",
            "plan_critic": "Gemini Helium (High)",
            "implementer": "Gemini Helium (Medium)",
            "surgeon": "Gemini Neon (Medium)",
            "reviewer": "Gemini Neon (Medium)",
            "p2_reviewer": "Gemini Helium (High)",
            "standards_reviewer": "Gemini Neon (Medium)",
            "spec_reviewer": "Gemini Neon (Medium)",
            "committer": "Gemini Helium (Low)",
        },
        "M": {
            "scout": "Gemini Helium (Low)",
            "planner": "Gemini Helium (High)",
            "plan_critic": "Gemini Neon (Medium)",
            "implementer": "Gemini Helium (High)",
            "surgeon": "Gemini Neon (High)",
            "reviewer": "Gemini Neon (High)",
            "p2_reviewer": "Gemini Neon (Medium)",
            "standards_reviewer": "Gemini Neon (High)",
            "spec_reviewer": "Gemini Neon (Medium)",
            "committer": "Gemini Helium (Low)",
        },
        "L": {
            "scout": "Gemini Helium (Low)",
            "planner": "Gemini Neon (High)",
            "plan_critic": "Gemini Neon (Medium)",
            "implementer": "Gemini Helium (High)",
            "surgeon": "Gemini Neon (High)",
            "reviewer": "Gemini Neon (High)",
            "p2_reviewer": "Gemini Neon (Medium)",
            "standards_reviewer": "Gemini Neon (High)",
            "spec_reviewer": "Gemini Neon (High)",
            "committer": "Gemini Helium (Low)",
        },
    },
    "economy": {
        "S": {
            "scout": "Gemini Helium (Low)",
            "planner": "Gemini Helium (Medium)",
            "plan_critic": "Gemini Helium (Medium)",
            "implementer": "Gemini Helium (Medium)",
            "surgeon": "Gemini Neon (Low)",
            "reviewer": "Gemini Helium (High)",
            "p2_reviewer": "Gemini Helium (Medium)",
            "standards_reviewer": "Gemini Helium (High)",
            "spec_reviewer": "Gemini Helium (High)",
            "committer": "Gemini Helium (Low)",
        },
        "M": {
            "scout": "Gemini Helium (Low)",
            "planner": "Gemini Neon (Low)",
            "plan_critic": "Gemini Helium (High)",
            "implementer": "Gemini Helium (Medium)",
            "surgeon": "Gemini Neon (Medium)",
            "reviewer": "Gemini Neon (Medium)",
            "p2_reviewer": "Gemini Helium (High)",
            "standards_reviewer": "Gemini Neon (Medium)",
            "spec_reviewer": "Gemini Helium (High)",
            "committer": "Gemini Helium (Low)",
        },
        "L": {
            "scout": "Gemini Helium (Low)",
            "planner": "Gemini Neon (Medium)",
            "plan_critic": "Gemini Neon (Low)",
            "implementer": "Gemini Helium (High)",
            "surgeon": "Gemini Neon (High)",
            "reviewer": "Gemini Neon (High)",
            "p2_reviewer": "Gemini Neon (Medium)",
            "standards_reviewer": "Gemini Neon (High)",
            "spec_reviewer": "Gemini Neon (Medium)",
            "committer": "Gemini Helium (Low)",
        },
    },
    "lean": {
        "S": {
            "scout": "Gemini Helium (Medium)",
            "planner": "Gemini Helium (Medium)",
            "plan_critic": "Gemini Helium (Medium)",
            "implementer": "Gemini Helium (Medium)",
            "surgeon": "Gemini Neon (Medium)",
            "reviewer": "Gemini Helium (Medium)",
            "p2_reviewer": "Gemini Helium (Medium)",
            "standards_reviewer": "Gemini Helium (Medium)",
            "spec_reviewer": "Gemini Helium (Medium)",
            "committer": "Gemini Helium (Low)",
        },
        "M": {
            "scout": "Gemini Helium (High)",
            "planner": "Gemini Helium (High)",
            "plan_critic": "Gemini Helium (High)",
            "implementer": "Gemini Helium (High)",
            "surgeon": "Gemini Neon (Medium)",
            "reviewer": "Gemini Helium (High)",
            "p2_reviewer": "Gemini Helium (High)",
            "standards_reviewer": "Gemini Helium (High)",
            "spec_reviewer": "Gemini Helium (High)",
            "committer": "Gemini Helium (Low)",
        },
        "L": {
            "scout": "Gemini Helium (High)",
            "planner": "Gemini Helium (High)",
            "plan_critic": "Gemini Helium (High)",
            "implementer": "Gemini Helium (High)",
            "surgeon": "Gemini Neon (High)",
            "reviewer": "Gemini Neon (High)",
            "p2_reviewer": "Gemini Helium (High)",
            "standards_reviewer": "Gemini Neon (High)",
            "spec_reviewer": "Gemini Neon (High)",
            "committer": "Gemini Helium (Low)",
        },
    },
    "quality": {
        "S": {
            "scout": "Gemini Helium (Low)",
            "planner": "Gemini Neon (Medium)",
            "plan_critic": "Gemini Neon (Low)",
            "implementer": "Gemini Helium (High)",
            "surgeon": "Gemini Neon (High)",
            "reviewer": "Gemini Neon (High)",
            "p2_reviewer": "Gemini Neon (Medium)",
            "standards_reviewer": "Gemini Neon (High)",
            "spec_reviewer": "Gemini Neon (Medium)",
            "committer": "Gemini Helium (Low)",
        },
        "M": {
            "scout": "Gemini Helium (Low)",
            "planner": "Gemini Neon (High)",
            "plan_critic": "Gemini Neon (Medium)",
            "implementer": "Gemini Helium (High)",
            "surgeon": "Gemini Neon (High)",
            "reviewer": "Gemini Neon (High)",
            "p2_reviewer": "Gemini Neon (High)",
            "standards_reviewer": "Gemini Neon (High)",
            "spec_reviewer": "Gemini Neon (High)",
            "committer": "Gemini Helium (Low)",
        },
        "L": {
            "scout": "Gemini Helium (Medium)",
            "planner": "Gemini Neon (High)",
            "plan_critic": "Gemini Neon (High)",
            "implementer": "Gemini Helium (High)",
            "surgeon": "Gemini Neon (XHigh)",
            "reviewer": "Gemini Neon (High)",
            "p2_reviewer": "Gemini Neon (High)",
            "standards_reviewer": "Gemini Neon (High)",
            "spec_reviewer": "Gemini Neon (High)",
            "committer": "Gemini Helium (Low)",
        },
    },
}

L_TIER_KEYWORDS = (
    "架构重构", "系统重构", "核心重构", "架构改造", "架构升级",
    "全量重写", "全量重构", "全量迁移", "数据库迁移", "表结构迁移", "数据迁移",
    "分布式事务", "分布式锁", "并发竞态", "高并发改造", "核心引擎",
    "核心鉴权改造", "鉴权体系重构", "权限体系重构",
    "支付链路", "支付核心", "账务系统", "账务核心", "清结算", "资金链路",
    "多模块重构", "跨服务重构", "安全漏洞修复", "底层重写",
    "architecture redesign", "system rewrite", "full rewrite",
    "database migration", "schema migration", "distributed transaction",
    "distributed lock", "race condition", "auth refactor",
    "security architecture", "payment pipeline", "payment core", "core engine",
)
_L_ZH_DOMAINS = r"(?:架构|鉴权|认证|权限|支付|账务|资金|安全|数据库|并发|分布式|多模块|核心链路)"
_L_ZH_ACTIONS = r"(?:重构|重写|迁移|改造|拆分|升级改造|重新设计|从零搭建|替换底层)"
_L_EN_DOMAINS = r"\b(?:architecture|auth|authentication|authorization|payment|billing|security|database|concurrency|distributed)\b"
_L_EN_ACTIONS = r"\b(?:refactor|rewrite|redesign|migrate|overhaul)\b"
L_TIER_COMBO_PATTERNS = (
    re.compile(rf"{_L_ZH_DOMAINS}.{{0,12}}{_L_ZH_ACTIONS}"),
    re.compile(rf"{_L_ZH_ACTIONS}.{{0,12}}{_L_ZH_DOMAINS}"),
    re.compile(rf"{_L_EN_ACTIONS}.{{0,24}}{_L_EN_DOMAINS}", re.IGNORECASE),
    re.compile(rf"{_L_EN_DOMAINS}.{{0,24}}{_L_EN_ACTIONS}", re.IGNORECASE),
)
S_TIER_KEYWORDS = (
    "typo", "文案", "注释", "单测", "日志", "配置", "小修复", "热修", "bugfix", "hotfix",
    "rename", "lint", "format", "readme", "doc", "文档",
)

SECRET_PATTERNS = (
    ("AWS Access Key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Private Key Block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("Generic Secret Assignment", re.compile(r"""(?i)(?:api_key|secret_key|access_token)\s*[:=]\s*['"][A-Za-z0-9_\-]{20,}['"]""")),
)

STANDARDS_SMELL_BASELINE = """Fowler Code Smells 启发式基线（仓库已有规范文档优先；跳过已由 linter/formatter 强制检查的项）：
- Mysterious Name / Duplicated Code / Feature Envy / Data Clumps / Primitive Obsession
- Repeated Switches / Shotgun Surgery / Divergent Change / Speculative Generality
- Message Chains / Middle Man / Refused Bequest"""


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _slugify(text: str, max_len: int = 32) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return (cleaned[:max_len].strip("-") or "task") if cleaned else "task"


def _est_tokens(text: str) -> int:
    """Conservative token estimator (~3 chars per token to safely cover mixed CJK + code)."""
    return max(1, (len(text) + 2) // 3) if text else 0


def _matches_any_keyword(text: str, keywords: tuple[str, ...]) -> bool:
    lowered = text.lower()
    for kw in keywords:
        if kw.isascii():
            if re.search(rf"\b{re.escape(kw)}\b", lowered):
                return True
        elif kw in lowered:
            return True
    return False


def _matches_tier_l(text: str) -> bool:
    """High-precision Tier L matcher requiring explicit high-risk phrase or domain+action co-occurrence."""
    if not text:
        return False
    if _matches_any_keyword(text, L_TIER_KEYWORDS):
        return True
    return any(pat.search(text) for pat in L_TIER_COMBO_PATTERNS)


def _infer_tier(req: str, requested: str) -> str:
    norm = (requested or "auto").strip().upper()
    if norm in ("S", "M", "L"):
        return norm
    # Do NOT escalate to Tier L merely because a pasted PRD/Confluence brief is >400 chars
    # or casually mentions words like "架构"/"支付"/"鉴权" without high-risk change actions.
    if _matches_tier_l(req):
        return "L"
    if _matches_any_keyword(req, S_TIER_KEYWORDS) and len(req) < 200:
        return "S"
    return "M"


def _resolve_workflow_model_tier(model_spec: str) -> str:
    """Normalize any display name, CLI model ID, or tier alias into a valid run_workflow model tier."""
    spec = (model_spec or "").strip()
    if not spec:
        return "inherit"
    lowered = spec.lower()
    if lowered in WORKFLOW_MODEL_TIERS:
        return lowered
    if spec in MODEL_TO_WORKFLOW_TIER:
        return MODEL_TO_WORKFLOW_TIER[spec]
    for display_name, cli_id in DISPLAY_TO_CLI_MODEL.items():
        if lowered == display_name.lower() or lowered == cli_id.lower():
            return MODEL_TO_WORKFLOW_TIER.get(display_name, "inherit")
    if "flash_lite" in lowered or "flash-lite" in lowered:
        return "flash_lite"
    if ("helium" in lowered or "hydrogen" in lowered) and "low" in lowered:
        return "flash_lite"
    if "helium" in lowered or "hydrogen" in lowered or "flash" in lowered:
        return "flash"
    if any(k in lowered for k in ("neon", "carbon", "orchestrator", "pro")):
        return "pro"
    return "inherit"


def _normalize_explicit_model(model_spec: str) -> str:
    """Normalize ambiguous tier aliases ('pro'/'flash'/'flash_lite') to explicit display models."""
    spec = (model_spec or "").strip()
    if not spec:
        return ""
    return TIER_ALIAS_TO_EXPLICIT_MODEL.get(spec.lower(), spec)


def _resolve_model_fallback(current_model: str) -> str | None:
    """Resolve next explicit fallback model without ever emitting generic tier aliases ('pro'/'flash'/'flash_lite')."""
    spec = (current_model or "").strip()
    if not spec:
        return None
    if spec in EXPLICIT_MODEL_FALLBACK_MAP:
        return EXPLICIT_MODEL_FALLBACK_MAP[spec]
    lowered = spec.lower()
    for display_name, cli_id in DISPLAY_TO_CLI_MODEL.items():
        if lowered == display_name.lower() or lowered == cli_id.lower():
            return EXPLICIT_MODEL_FALLBACK_MAP.get(display_name)
    return TIER_DOWNGRADE_MAP.get(lowered)


def _resolve_workflow_models(display_models: dict[str, str]) -> dict[str, str]:
    return {role: _resolve_workflow_model_tier(spec) for role, spec in display_models.items()}


def _parse_use_slim_agents_arg(raw_val: object) -> bool | None:
    """Parse explicit `use_slim_agents` argument: bool | 'true'/'false' -> bool; None/'auto'/'' -> None."""
    if raw_val is None:
        return None
    if isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, str):
        norm = raw_val.strip().lower()
        if not norm or norm == "auto":
            return None
        if norm in ("true", "1", "yes", "on"):
            return True
        if norm in ("false", "0", "no", "off"):
            return False
    raise ValueError(f"Invalid use_slim_agents={raw_val!r}; expected bool, 'auto', or None.")


def _normalize_extra_constraints(raw_val: object, max_chars: int = 2000) -> str:
    """Normalize optional `extra_constraints` (str or list[str]) into a compact injected block."""
    if raw_val is None:
        return ""
    if isinstance(raw_val, list):
        items = [str(item).strip() for item in raw_val if str(item).strip()]
        text = "\n".join(f"- {item}" if not item.startswith(("-", "*", "•")) else item for item in items)
    else:
        text = str(raw_val).strip()
    if not text:
        return ""
    if len(text) > max_chars:
        return text[: max_chars - 24].rstrip() + "\n...(extra_constraints clipped)"
    return text


def _is_agent_resolution_error(exc: Exception) -> bool:
    """Detect custom agent lookup/permission errors so slim agents safely fall back to `type_name='self'`."""
    return bool(_AGENT_RESOLUTION_ERROR_RE.search(str(exc or "")))


def _resolve_use_slim_agents(
    raw_arg: object,
    prev_context_policy: object,
    profile_name: str,
) -> tuple[bool, str]:
    """Resolve effective `use_slim_agents` and decision source.

    Precedence:
      1. Explicit caller argument (`True`/`False`, not `None`/`"auto"`) -> `explicit_arg`
      2. Inherited boolean from existing task `state["context_policy"]["use_slim_agents"]` -> `state_inherited`
      3. Profile fallback (`lean`/`economy` -> True, `balanced`/`quality` -> False) -> `profile_default`
    """
    explicit = _parse_use_slim_agents_arg(raw_arg)
    if explicit is not None:
        return explicit, "explicit_arg"
    if isinstance(prev_context_policy, dict) and isinstance(prev_context_policy.get("use_slim_agents"), bool):
        return bool(prev_context_policy["use_slim_agents"]), "state_inherited"
    return (profile_name in ("lean", "economy")), "profile_default"


DEFAULT_LOCAL_GATE_TIMEOUT_SECONDS = 90
DEFAULT_FULL_VERIFY_TIMEOUT_SECONDS = 240


def _coerce_explicit_timeout_seconds(name: str, val: object) -> int:
    """Validate and coerce an explicit timeout argument to >= 1s; fail fast on bool/non-finite."""
    if isinstance(val, bool):
        raise ValueError(f"Invalid {name}={val!r}; expected positive integer seconds, not bool.")
    if isinstance(val, float) and not math.isfinite(val):
        raise ValueError(f"Invalid {name}={val!r}; expected finite positive integer seconds.")
    try:
        parsed = int(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {name}={val!r}; expected positive integer seconds.") from exc
    return max(1, parsed)


def _coerce_persisted_timeout_seconds(val: object) -> int | None:
    """Safely read a persisted numeric timeout from state.json, returning None if invalid."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    return max(1, int(val))


def _resolve_gate_timeouts(
    raw_local_timeout: object,
    raw_full_timeout: object,
    prev_context_policy: object = None,
) -> tuple[int, int]:
    """Resolve `(local_gate_timeout_seconds, full_verify_timeout_seconds)`.

    Precedence & backward compatibility:
      - Default (neither arg provided): `fast=90s`, `full=240s` (inheriting persisted
        values from `prev_context_policy` on resume when available).
      - Explicit `local_gate_timeout_seconds` ONLY (legacy single-timeout override, e.g.
        `local_gate_timeout_seconds=1` in tests): applies to both fast and full unless
        `full_verify_timeout_seconds` is also explicitly specified.
      - Explicit `full_verify_timeout_seconds`: always respected directly.
    """
    prev = prev_context_policy if isinstance(prev_context_policy, dict) else {}
    has_local = raw_local_timeout is not None
    has_full = raw_full_timeout is not None

    prev_local = _coerce_persisted_timeout_seconds(prev.get("local_gate_timeout_seconds"))
    if has_local:
        local_t = _coerce_explicit_timeout_seconds("local_gate_timeout_seconds", raw_local_timeout)
    elif prev_local is not None:
        local_t = prev_local
    else:
        local_t = DEFAULT_LOCAL_GATE_TIMEOUT_SECONDS

    prev_full = _coerce_persisted_timeout_seconds(prev.get("full_verify_timeout_seconds"))
    if has_full:
        full_t = _coerce_explicit_timeout_seconds("full_verify_timeout_seconds", raw_full_timeout)
    elif has_local:
        full_t = local_t
    elif prev_full is not None:
        full_t = prev_full
    else:
        full_t = max(local_t, DEFAULT_FULL_VERIFY_TIMEOUT_SECONDS)

    return local_t, full_t


def _read_agent_tokens(handle) -> dict[str, int] | None:
    """Read real per-agent token usage via run_workflow's built-in `tokens_used(handle)` when available."""
    if handle is None:
        return None
    fn = globals().get("tokens_used")
    if not callable(fn):
        return None
    try:
        raw = fn(handle)
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    inp = int(raw.get("input_tokens") or 0)
    out = int(raw.get("output_tokens") or 0)
    cache = int(raw.get("cache_read_tokens") or 0)
    tot = int(raw.get("total_tokens") or (inp + out + cache))
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_tokens": cache,
        "total_tokens": tot,
    }


def _resolve_antigravity_app_data_dir() -> Path:
    for env_key in ("AGY_APP_DATA_DIR", "ANTIGRAVITY_APP_DATA_DIR"):
        val = str(os.environ.get(env_key) or "").strip()
        if val:
            return Path(val).expanduser()
    return Path.home() / ".gemini" / "antigravity"


def _read_transcript_planner_stats(conversation_id: str | None) -> dict[str, int] | None:
    """Parse local transcript.jsonl PLANNER_RESPONSE usage into calls, cold_start_in, cold_start_cache, and last_active_tokens."""
    cid = str(conversation_id or "").strip()
    if not cid or "/" in cid or "\\" in cid or ".." in cid:
        return None
    transcript_path = (
        _resolve_antigravity_app_data_dir()
        / "brain"
        / cid
        / ".system_generated"
        / "logs"
        / "transcript.jsonl"
    )
    try:
        if not transcript_path.is_file():
            return None
        calls = 0
        cold_start_in: int | None = None
        cold_start_cache: int | None = None
        last_active: int | None = None
        with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(obj, dict) or obj.get("type") != "PLANNER_RESPONSE":
                    continue
                try:
                    inp = int(obj.get("input_tokens") or 0)
                    cache = int(obj.get("cache_read_tokens") or 0)
                except (TypeError, ValueError):
                    continue
                total_active = inp + cache
                if total_active <= 0:
                    continue
                calls += 1
                if cold_start_in is None:
                    cold_start_in = inp
                    cold_start_cache = cache
                last_active = total_active
        if calls == 0:
            return None
        return {
            "calls": calls,
            "cold_start_in": cold_start_in or 0,
            "cold_start_cache": cold_start_cache or 0,
            "last_active_tokens": last_active or 0,
        }
    except Exception:
        return None


def _read_transcript_active_context_tokens(conversation_id: str | None) -> int | None:
    """Read last valid PLANNER_RESPONSE active context (input_tokens + cache_read_tokens) from local transcript.jsonl."""
    stats = _read_transcript_planner_stats(conversation_id)
    return stats["last_active_tokens"] if stats is not None else None


def _calc_eff_in(input_tokens: int, cache_read_tokens: int) -> int:
    """Compute effective billable input tokens: new_in + 0.1 * cache_read."""
    return int(round(int(input_tokens or 0) + 0.1 * int(cache_read_tokens or 0)))


def _read_transcript_call_stats(conversation_id: str | None) -> dict[str, int] | None:
    """Read total PLANNER_RESPONSE calls, first input_tokens (cold_start_in), and first cache_read_tokens (cold_start_cache)."""
    stats = _read_transcript_planner_stats(conversation_id)
    if stats is None:
        return None
    return {
        "calls": stats["calls"],
        "cold_start_in": stats["cold_start_in"],
        "cold_start_cache": stats["cold_start_cache"],
    }


def _collect_session_ids(sessions_map: dict) -> list[str]:
    """Collect deduplicated string conversation IDs from state['sessions'] (str and list[str])."""
    if not isinstance(sessions_map, dict):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for val in sessions_map.values():
        if isinstance(val, str):
            cid = val.strip()
            if cid and cid not in seen:
                seen.add(cid)
                out.append(cid)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str):
                    cid = item.strip()
                    if cid and cid not in seen:
                        seen.add(cid)
                        out.append(cid)
    return out


def _format_usage_metrics(
    usage: dict[str, int] | None,
    duration_seconds: float | None = None,
    model: str | None = None,
) -> dict:
    u = usage or {}
    inp = int(u.get("input_tokens") or 0)
    cache = int(u.get("cache_read_tokens") or 0)
    out = int(u.get("output_tokens") or 0)
    tot = int(u.get("total_tokens") or (inp + cache + out))
    tot_in = inp + cache
    hit_rate = round(cache / tot_in, 4) if tot_in > 0 else 0.0
    result = {
        "input_tokens": inp,
        "cache_read_tokens": cache,
        "output_tokens": out,
        "total_tokens": tot,
        "cache_hit_rate": hit_rate,
        "eff_in": _calc_eff_in(inp, cache),
    }
    if duration_seconds is not None:
        result["duration_seconds"] = round(max(0.0, duration_seconds), 2)
    clean_model = str(model or "").strip()
    if clean_model:
        result["model"] = clean_model
    return result


def _format_by_model_summary(by_model: dict) -> str:
    """Format deterministic per-model token & cache hit summary for FINAL_SUMMARY."""
    if not isinstance(by_model, dict) or not by_model:
        return ""
    parts: list[str] = []
    for model in sorted(by_model.keys()):
        bucket = by_model.get(model)
        if not isinstance(bucket, dict):
            continue
        inp = int(bucket.get("input_tokens") or 0)
        cache = int(bucket.get("cache_read_tokens") or 0)
        out = int(bucket.get("output_tokens") or 0)
        tot = int(bucket.get("total_tokens") or (inp + cache + out))
        if tot > 0:
            tot_in = inp + cache
            hit_pct = (cache / tot_in * 100.0) if tot_in > 0 else 0.0
            parts.append(f"{model}: new={inp}, cache={cache} [{hit_pct:.1f}%], out={out}")
        elif str(model).startswith("0-token-"):
            parts.append(f"{model}: 0tok")
    return ", by_model(" + "; ".join(parts) + ")" if parts else ""


def _record_session_id(sessions: dict, key: str, handle, multi: bool = False) -> None:
    cid = getattr(handle, "conversation_id", None) if handle is not None else None
    if not cid:
        return
    cid_str = str(cid)
    if multi:
        arr = sessions.setdefault(key, [])
        if cid_str not in arr:
            arr.append(cid_str)
    else:
        sessions[key] = cid_str


def _extract_model_overrides(overrides: dict) -> dict[str, str]:
    tier_alias_map = {
        "pro": "Gemini Neon (High)",
        "flash": "Gemini Helium (High)",
        "flash_lite": "Gemini Helium (Low)",
        "flash-lite": "Gemini Helium (Low)",
    }
    alias_map = {
        "scout": overrides.get("scout_model"),
        "planner": overrides.get("planner_model"),
        "plan_critic": overrides.get("plan_critic_model"),
        "implementer": overrides.get("implementer_model") or overrides.get("work_model") or overrides.get("impl_model"),
        "surgeon": overrides.get("surgeon_model"),
        "reviewer": overrides.get("reviewer_model"),
        "p2_reviewer": overrides.get("p2_reviewer_model"),
        "standards_reviewer": overrides.get("standards_reviewer_model") or overrides.get("reviewer_model"),
        "spec_reviewer": overrides.get("spec_reviewer_model") or overrides.get("reviewer_model"),
        "committer": overrides.get("commit_model"),
    }
    normalized: dict[str, str] = {}
    for k, v in alias_map.items():
        if not v:
            continue
        raw = str(v).strip()
        if not raw:
            continue
        normalized[k] = tier_alias_map.get(raw.lower(), raw)
    return normalized


def _resolve_tier_models(tier_val: str, profile_val: str, overrides: dict) -> dict:
    prof = profile_val if profile_val in TIER_MODEL_MATRIX else "balanced"
    t = tier_val if tier_val in ("S", "M", "L") else "M"
    resolved = dict(TIER_MODEL_MATRIX[prof][t])
    resolved.update(_extract_model_overrides(overrides))
    return resolved


_MODEL_EFFORT_RANKS = {
    "Low": 1,
    "Medium": 2,
    "High": 3,
    "XHigh": 4,
}
_MODEL_DISPLAY_RE = re.compile(r"^(.+?)\s+\((Low|Medium|High|XHigh)\)$")


def _parse_epoch_ts(val: object) -> float | None:
    """Parse finite non-negative UTC epoch seconds from numeric or ISO-8601 values."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        return num if (math.isfinite(num) and num >= 0.0) else None
    if isinstance(val, str):
        raw = val.strip()
        if not raw:
            return None
        try:
            num = float(raw)
            return num if (math.isfinite(num) and num >= 0.0) else None
        except ValueError:
            pass
        try:
            parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            ts = parsed.timestamp()
            return ts if (math.isfinite(ts) and ts >= 0.0) else None
        except Exception:
            return None
    return None


def _record_model_activity(
    model_last_active: dict,
    model_name: str | None,
    now_epoch: float | None = None,
) -> None:
    """Record wall-clock completion timestamp for an active model to enable cross-session prefix cache tracking."""
    if not isinstance(model_last_active, dict):
        return
    clean = str(model_name or "").strip()
    if not clean or clean.lower() in ("inherit", "unknown") or clean.lower().startswith("0-token-"):
        return
    ts = _parse_epoch_ts(time.time() if now_epoch is None else now_epoch)
    if ts is None:
        return
    prev = _parse_epoch_ts(model_last_active.get(clean))
    model_last_active[clean] = round(max(prev, ts) if prev is not None else ts, 3)


def _get_model_warm_age_seconds(
    model_last_active: dict | None,
    model_name: str | None,
    now_epoch: float | None = None,
) -> float | None:
    """Return elapsed seconds since `model_name` last completed a turn, or None if unseen."""
    if not isinstance(model_last_active, dict):
        return None
    clean = str(model_name or "").strip()
    if not clean:
        return None
    prev = _parse_epoch_ts(model_last_active.get(clean))
    if prev is None:
        return None
    now = _parse_epoch_ts(time.time() if now_epoch is None else now_epoch)
    if now is None:
        return None
    return round(max(0.0, now - prev), 3)


def _is_model_prefix_warm(
    model_last_active: dict | None,
    model_name: str | None,
    ttl_seconds: int,
    now_epoch: float | None = None,
) -> tuple[bool, float | None]:
    """Check whether `model_name` is within the cross-session system prefix cache TTL window."""
    if int(ttl_seconds or 0) <= 0:
        return False, None
    age = _get_model_warm_age_seconds(model_last_active, model_name, now_epoch=now_epoch)
    return (age is not None and age < float(ttl_seconds)), age


_MODEL_FAMILY_RANKS = {
    "Gemini Helium": 1,
    "Gemini Hydrogen": 1,
    "Gemini Carbon": 2,
    "Gemini Neon": 2,
    "Orchestrator": 2,
}


def _parse_model_family_effort(model_name: str | None) -> tuple[str, int]:
    """Extract (model_family, effort_rank) from exact display names like 'Gemini Helium (High)'."""
    clean = str(model_name or "").strip()
    m = _MODEL_DISPLAY_RE.match(clean)
    if not m:
        return "", 0
    return m.group(1).strip(), int(_MODEL_EFFORT_RANKS.get(m.group(2), 0))


def _is_stronger_model(candidate: str, current: str) -> bool:
    """Return True if exact display model `candidate` is strictly stronger than `current`."""
    cand_fam, cand_eff = _parse_model_family_effort(candidate)
    curr_fam, curr_eff = _parse_model_family_effort(current)
    if not cand_fam or not curr_fam:
        return False
    return (_MODEL_FAMILY_RANKS.get(cand_fam, 0), cand_eff) > (
        _MODEL_FAMILY_RANKS.get(curr_fam, 0),
        curr_eff,
    )


def _select_warm_same_family_model(
    model_last_active: dict | None,
    default_model: str,
    ttl_seconds: int,
    *,
    max_effort_rank: int = 3,
    allow_upgrade: bool = True,
    now_epoch: float | None = None,
) -> tuple[str, dict]:
    """Prefer an already-warm same-family model to harvest cross-session system prefix cache (~29.5k/session).

    Never crosses model families (e.g. Helium -> Neon), never downgrades below `default_model`'s effort,
    and never upgrades past `max_effort_rank` (default 3 = High, excluding XHigh).
    When `allow_upgrade=False` (e.g. under Stage 3 slim agents where system prefix is only ~3.4k),
    never upgrades effort (e.g. Medium -> High) just for cross-session prefix reuse.
    """
    default_clean = str(default_model or "").strip()
    if int(ttl_seconds or 0) <= 0 or not default_clean:
        return default_clean, {"reused": False, "same_as_default": True, "reason": "disabled"}

    def_warm, def_age = _is_model_prefix_warm(
        model_last_active, default_clean, ttl_seconds, now_epoch=now_epoch
    )
    if def_warm:
        return default_clean, {
            "reused": True,
            "same_as_default": True,
            "from_model": default_clean,
            "to_model": default_clean,
            "warm_age_seconds": round(def_age or 0.0, 1),
            "reason": "default_already_warm",
        }

    if not allow_upgrade:
        return default_clean, {"reused": False, "same_as_default": True, "reason": "slim_no_upgrade"}

    def_fam, def_rank = _parse_model_family_effort(default_clean)
    if not def_fam or def_rank <= 0 or not isinstance(model_last_active, dict):
        return default_clean, {"reused": False, "same_as_default": True, "reason": "cold"}

    candidates: list[tuple[int, float, str]] = []
    for cand_key in model_last_active.keys():
        cand_name = str(cand_key or "").strip()
        if not cand_name or cand_name == default_clean:
            continue
        c_fam, c_rank = _parse_model_family_effort(cand_name)
        if c_fam != def_fam or not (def_rank <= c_rank <= max_effort_rank):
            continue
        c_warm, c_age = _is_model_prefix_warm(
            model_last_active, cand_name, ttl_seconds, now_epoch=now_epoch
        )
        if c_warm and c_age is not None:
            candidates.append((c_rank, c_age, cand_name))

    if not candidates:
        return default_clean, {"reused": False, "same_as_default": True, "reason": "cold"}

    _, best_age, best_name = min(candidates, key=lambda item: (item[0], item[1], item[2]))
    return best_name, {
        "reused": True,
        "same_as_default": False,
        "from_model": default_clean,
        "to_model": best_name,
        "warm_age_seconds": round(best_age, 1),
        "reason": "warm_same_family_cache",
    }


def _run_git_raw(ws: Path, git_args: list[str], timeout: int = 30) -> tuple[int, str, str]:
    if not shutil.which("git"):
        return 127, "", "git binary not found"
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", *git_args],
            cwd=str(ws),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", str(exc)


def _run_git(ws: Path, git_args: list[str], timeout: int = 10) -> tuple[int, str]:
    rc, out, _ = _run_git_raw(ws, git_args, timeout=timeout)
    return rc, out


SAFE_ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template"}
SECRET_FILE_SUFFIXES = {".json", ".yaml", ".yml", ".key", ".pem", ".p12", ".pfx", ".toml", ".ini", ".env"}
COMMIT_TYPES = ("feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore", "revert")


def _is_secret_file_path(rel_path: str) -> bool:
    """Block committing secret/credential files while allowing templates and normal source code."""
    name = Path(rel_path.replace("\\", "/")).name.lower()
    if not name or name in SAFE_ENV_EXAMPLES:
        return False
    if name == ".env" or (name.startswith(".env.") and name not in SAFE_ENV_EXAMPLES):
        return True
    if name == "credentials.json":
        return True
    if name in ("id_rsa", "id_ed25519") or (
        (name.startswith("id_rsa.") or name.startswith("id_ed25519.")) and not name.endswith(".pub")
    ):
        return True
    if name.endswith((".pem", ".key", ".p12", ".pfx")):
        return True
    if "secret" in name and Path(name).suffix in SECRET_FILE_SUFFIXES:
        return True
    return False


def _path_in_task_files(rel_path: str, task_paths: list[str]) -> bool:
    norm_p = rel_path.replace("\\", "/").strip("/")
    for tp in task_paths:
        norm_tp = tp.replace("\\", "/").strip("/")
        if norm_p == norm_tp or (tp.endswith("/") and norm_p.startswith(norm_tp + "/")):
            return True
    return False


def _build_commit_message_fallback(requirement: str, changed_files: list[str], task_id: str) -> dict:
    """0-Token deterministic Chinese Conventional Commit fallback when committer LLM fails."""
    req_low = (requirement or "").lower()
    if any(k in req_low for k in ("fix", "bug", "修复", "问题", "报错", "异常")):
        ctype = "fix"
    elif changed_files and all(_is_doc_path(f) for f in changed_files):
        ctype = "docs"
    elif changed_files and all(_is_test_path(f) for f in changed_files):
        ctype = "test"
    else:
        ctype = "feat"
    clean_req = re.sub(r"\s+", " ", (requirement or task_id).strip()).strip("。.!?")
    subject = (clean_req[:60].strip() if clean_req else f"完成任务 {task_id}")
    if len(changed_files) > 10:
        body = f"涉及文件：{', '.join(changed_files[:10])} 等 {len(changed_files)} 个文件"
    elif changed_files:
        body = f"涉及文件：{', '.join(changed_files)}"
    else:
        body = ""
    return {"commit_type": ctype, "scope": "", "subject": subject, "body": body}


def _validate_suggested_commit(raw: object) -> dict | None:
    """Validate optional Work Agent `suggested_commit` dict for 0-Token Phase 6 reuse."""
    if not isinstance(raw, dict):
        return None
    ctype = str(raw.get("commit_type") or "").strip().lower()
    if ctype not in COMMIT_TYPES:
        return None
    raw_subject = re.sub(r"\s+", " ", str(raw.get("subject") or "")).strip().rstrip("。.!?")
    if not raw_subject or re.match(r"^\s*AI-(Coding|Agent|Model)\s*:", raw_subject, flags=re.IGNORECASE):
        return None
    subject = raw_subject[:72].rstrip()
    scope = re.sub(r"[()\r\n]+", "", str(raw.get("scope") or "")).strip()
    raw_body = str(raw.get("body") or "").strip()
    body_lines = [
        line for line in raw_body.splitlines()
        if not re.match(r"^\s*AI-(Coding|Agent|Model)\s*:", line, flags=re.IGNORECASE)
    ]
    body = "\n".join(body_lines).strip()
    return {"commit_type": ctype, "scope": scope, "subject": subject, "body": body}


def _assemble_commit_message(commit_data: dict, ai_model: str) -> str:
    """0-Token assembly of Conventional Commit message + mandatory English AI trailer lines."""
    ctype = str(commit_data.get("commit_type") or "chore").strip().lower()
    if ctype not in COMMIT_TYPES:
        ctype = "chore"
    scope = re.sub(r"[()\r\n]+", "", str(commit_data.get("scope") or "")).strip()
    subject = re.sub(r"\s+", " ", str(commit_data.get("subject") or "完成任务改动")).strip().rstrip("。.!?")
    if len(subject) > 72:
        subject = subject[:72].rstrip()
    header = f"{ctype}({scope}): {subject}" if scope else f"{ctype}: {subject}"

    raw_body = str(commit_data.get("body") or "").strip()
    body_lines = [
        line for line in raw_body.splitlines()
        if not re.match(r"^\s*AI-(Coding|Agent|Model)\s*:", line, flags=re.IGNORECASE)
    ]
    body = "\n".join(body_lines).strip()

    trailers = "\n".join([
        "AI-Coding: true",
        "AI-Agent: Antigravity",
        f"AI-Model: {ai_model or 'unknown'}",
    ])
    if body:
        return f"{header}\n\n{body}\n\n{trailers}"
    return f"{header}\n\n{trailers}"


def _cleanup_task_handoff(ws: Path, tid: str) -> dict:
    """Remove `.handoff/<task-id>/`, clear matching `.active-workflow.json`, and drop empty `.handoff/`."""
    handoff_root = ws / ".handoff"
    safe_tid = re.sub(r"[^a-zA-Z0-9._-]", "", tid or "")
    tdir = handoff_root / safe_tid if safe_tid and safe_tid not in (".", "..") else None
    removed_task_dir = False
    removed_pointer = False
    removed_root = False

    if tdir and tdir.exists():
        shutil.rmtree(tdir)
        removed_task_dir = True

    ptr_path = handoff_root / ".active-workflow.json"
    if ptr_path.exists():
        should_remove_ptr = False
        try:
            ptr_data = json.loads(ptr_path.read_text(encoding="utf-8"))
            ptr_tid = str(ptr_data.get("task_id") or "").strip()
            if ptr_tid == tid or (ptr_tid and not (handoff_root / ptr_tid).exists()):
                should_remove_ptr = True
        except Exception:
            should_remove_ptr = False
        if should_remove_ptr:
            ptr_path.unlink()
            removed_pointer = True

    if handoff_root.exists() and not any(handoff_root.iterdir()):
        handoff_root.rmdir()
        removed_root = True

    return {
        "cleaned": removed_task_dir or removed_pointer or removed_root,
        "task_dir_removed": removed_task_dir,
        "active_pointer_removed": removed_pointer,
        "handoff_root_removed": removed_root,
    }


def _resolve_selected_p2_issues(available_p2: list[str], fix_all: bool, fix_items: list) -> list[str]:
    """Resolve user-selected P2 items by 1-based index, `P2-N` label, or exact/substring text."""
    if not available_p2:
        raise ValueError("Latest review has no P2 issues to fix.")
    if fix_all:
        return list(available_p2)
    selected: list[str] = []
    seen_idx: set[int] = set()
    for raw in fix_items:
        if isinstance(raw, bool):
            continue
        if isinstance(raw, int):
            if 1 <= raw <= len(available_p2) and (raw - 1) not in seen_idx:
                seen_idx.add(raw - 1)
                selected.append(available_p2[raw - 1])
            continue
        text = str(raw).strip()
        if not text:
            continue
        m_num = re.fullmatch(r"(?:p2-)?(\d+)", text, flags=re.IGNORECASE)
        if m_num:
            idx_1 = int(m_num.group(1))
            if 1 <= idx_1 <= len(available_p2) and (idx_1 - 1) not in seen_idx:
                seen_idx.add(idx_1 - 1)
                selected.append(available_p2[idx_1 - 1])
            continue
        m_pref = re.match(r"^(?:-\s*)?p2-(\d+)\s*[:：]\s*(.+)$", text, flags=re.IGNORECASE)
        if m_pref:
            pref_idx = int(m_pref.group(1))
            match_text = m_pref.group(2).strip()
            text_low = match_text.lower()
            if 1 <= pref_idx <= len(available_p2) and (pref_idx - 1) not in seen_idx:
                cand = available_p2[pref_idx - 1]
                if cand.strip().lower() == text_low or text_low in cand.lower():
                    seen_idx.add(pref_idx - 1)
                    selected.append(cand)
                    continue
        else:
            text_low = text.lower()
        for idx0, issue in enumerate(available_p2):
            if idx0 in seen_idx:
                continue
            if issue.strip().lower() == text_low or text_low in issue.lower():
                seen_idx.add(idx0)
                selected.append(issue)
    if not selected:
        raise ValueError(
            f"No matching P2 issues found for p2_fix_items={fix_items!r} "
            f"(valid 1-based range: 1..{len(available_p2)})."
        )
    return selected


IGNORED_PATH_PARTS = {".handoff", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def _is_ignored_git_path(rel_path: str) -> bool:
    parts = [p for p in rel_path.strip("/").split("/") if p]
    return bool(parts) and any(p in IGNORED_PATH_PARTS for p in parts)


def _normalize_rel_path(rel_path: str) -> str:
    norm = str(rel_path or "").replace("\\", "/").lstrip("/")
    while norm.startswith("./"):
        norm = norm[2:].lstrip("/")
    return norm.rstrip("/")


def _is_initial_dirty(rel_path: str, initial_dirty_list: list[str]) -> bool:
    norm = _normalize_rel_path(rel_path)
    for init in initial_dirty_list:
        norm_init = _normalize_rel_path(init)
        if norm == norm_init:
            return True
        if init.endswith("/") and norm_init and norm.startswith(norm_init + "/"):
            return True
    return False


def _hash_workspace_file(ws: Path, rel_path: str) -> str:
    """Compute deterministic content fingerprint for a workspace-relative path."""
    norm = _normalize_rel_path(rel_path)
    if not norm or ".." in norm.split("/"):
        return "unreadable"
    target = ws / norm
    try:
        if target.is_symlink():
            link_target = os.readlink(target)
            digest = hashlib.sha256(link_target.encode("utf-8", errors="surrogateescape")).hexdigest()
            return f"symlink:{digest}"
        if not target.exists():
            return "deleted"
        if target.is_dir():
            return "dir"
        if not target.is_file():
            return "unreadable"
        h = hashlib.sha256()
        with target.open("rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except (OSError, ValueError):
        return "unreadable"


def _normalize_task_file_list(items: list[str] | set[str] | None) -> list[str]:
    """Normalize planned/owned file path lists, stripping optional new:/create: prefixes."""
    out: set[str] = set()
    for item in items or []:
        raw = str(item or "").strip()
        low = raw.lower()
        if low.startswith("new:"):
            raw = raw[4:].strip()
        elif low.startswith("create:"):
            raw = raw[7:].strip()
        norm = _normalize_rel_path(raw)
        if norm and not _is_ignored_git_path(norm):
            out.add(norm)
    return sorted(out)


def _snapshot_workspace_dirty_hashes(ws: Path) -> dict[str, str]:
    """Snapshot normalized dirty/untracked workspace file paths to SHA-256 content fingerprints."""
    paths: set[str] = set()
    rc_s, porcelain = _run_git(ws, ["status", "--porcelain", "-uall"])
    if rc_s == 0 and porcelain:
        for p in _parse_porcelain_paths(porcelain):
            np = _normalize_rel_path(p)
            if np and not _is_ignored_git_path(np):
                paths.add(np)
    rc_ut, untracked_raw = _run_git(ws, ["ls-files", "--others", "--exclude-standard"])
    if rc_ut == 0 and untracked_raw:
        for line in untracked_raw.splitlines():
            np = _normalize_rel_path(line)
            if np and not _is_ignored_git_path(np):
                paths.add(np)
    return {p: _hash_workspace_file(ws, p) for p in sorted(paths)}


_EQUIVALENT_STABLE_STATUSES = frozenset({"APPROVED", "AWAITING_P2_DECISION"})
_EQUIVALENT_STABLE_CLOSEOUT_STATUSES = frozenset({"AWAITING_P2_DECISION", "BLOCKED_CONCURRENT_CONFLICT"})
_EQUIVALENT_ACTIVE_STATUSES = frozenset({
    "PLANNING",
    "READY_FOR_IMPL",
    "IMPLEMENTING",
    "FIXING",
    "REVIEWING",
    "READY_FOR_REVIEW",
    "CHANGES_REQUESTED",
})


def _parse_non_negative_int(val: object, default: int = 0) -> int:
    """Parse an integer config value, clamping invalid, bool, or negative inputs to 0."""
    if isinstance(val, bool) or val is None:
        return default
    try:
        parsed = int(val)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else 0


def _is_path_in_git_head(ws: Path, norm_p: str) -> bool:
    """Return True if norm_p exists in git HEAD (fail-closed True on unexpected git error)."""
    if not shutil.which("git"):
        return True
    rc_h, _, _ = _run_git_raw(ws, ["rev-parse", "--verify", "HEAD"], timeout=10)
    if rc_h != 0:
        # Only return False when confirmed inside a Git work tree with an explicit unborn HEAD.
        # Timeout (rc=1 with stderr), missing git (rc=127), or any other git error fails closed (True).
        if rc_h == 128:
            rc_wt, out_wt, _ = _run_git_raw(ws, ["rev-parse", "--is-inside-work-tree"], timeout=10)
            if rc_wt == 0 and out_wt.strip().lower() == "true":
                rc_sym, out_sym, _ = _run_git_raw(ws, ["symbolic-ref", "--quiet", "HEAD"], timeout=10)
                ref_name = out_sym.strip()
                if rc_sym == 0 and ref_name.startswith("refs/"):
                    rc_sr, _, err_sr = _run_git_raw(
                        ws, ["show-ref", "--verify", "--quiet", ref_name], timeout=10
                    )
                    if rc_sr == 1 and not err_sr.strip():
                        return False
        return True
    rc_lt, out_lt, _ = _run_git_raw(ws, ["ls-tree", "--name-only", "HEAD", "--", norm_p], timeout=10)
    if rc_lt != 0:
        return True
    return bool(out_lt.strip())


def _collect_sibling_task_metadata(
    ws: Path, current_task_id: str | None = None
) -> tuple[dict[str, list[str]], dict[str, dict]]:
    """Scan active sibling .handoff/*/state.json dirs and return (claims_map, sibling_meta_map)."""
    hroot = ws / ".handoff"
    if not hroot.is_dir():
        return {}, {}
    cur_tid = str(current_task_id or "").strip()
    claim_map: dict[str, set[str]] = {}
    sibling_meta: dict[str, dict] = {}
    try:
        children = sorted(hroot.iterdir(), key=lambda p: p.name)
    except OSError:
        return {}, {}
    for child in children:
        if not child.is_dir():
            continue
        if cur_tid and child.name == cur_tid:
            continue
        st_path = child / "state.json"
        if not st_path.is_file():
            continue
        try:
            sib_state = json.loads(st_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(sib_state, dict):
            continue
        sib_tid = str(sib_state.get("task_id") or child.name).strip() or child.name
        if cur_tid and sib_tid == cur_tid:
            continue
        closeout = sib_state.get("closeout")
        closeout_dict = closeout if isinstance(closeout, dict) else {}
        if closeout_dict.get("committed") is True:
            continue
        sib_raw_hashes = sib_state.get("owned_file_hashes")
        sib_norm_hashes: dict[str, str] = {}
        if isinstance(sib_raw_hashes, dict):
            for hk, hv in sib_raw_hashes.items():
                nhk = _normalize_rel_path(str(hk or ""))
                if nhk and isinstance(hv, str):
                    sib_norm_hashes[nhk] = hv
        sibling_meta[child.name] = {
            "task_id": sib_tid,
            "status": str(sib_state.get("status") or "").strip().upper(),
            "closeout_status": str(closeout_dict.get("status") or "").strip().upper(),
            "engine_active": bool(sib_state.get("engine_active")),
            "owned_file_hashes": sib_norm_hashes,
        }
        plan_contract = sib_state.get("plan_contract")
        raw_sib_planned = plan_contract.get("planned_files") if isinstance(plan_contract, dict) else []
        sib_planned = raw_sib_planned if isinstance(raw_sib_planned, list) else []
        raw_sib_owned = sib_state.get("owned_files")
        sib_owned = raw_sib_owned if isinstance(raw_sib_owned, list) else []
        for p in _normalize_task_file_list([*sib_planned, *sib_owned]):
            claim_map.setdefault(p, set()).add(child.name)
    return {p: sorted(tids) for p, tids in sorted(claim_map.items())}, sibling_meta


def _collect_sibling_task_claims(ws: Path, current_task_id: str | None = None) -> dict[str, list[str]]:
    """Scan active sibling .handoff/*/state.json dirs and map claimed paths -> sorted sibling task IDs."""
    claims, _ = _collect_sibling_task_metadata(ws, current_task_id)
    return claims


def _resolve_concurrent_isolation(
    ws: Path,
    candidate_paths: list[str],
    *,
    current_task_id: str | None = None,
    planned_files: list[str] | set[str] | None = None,
    owned_files: list[str] | set[str] | None = None,
    owned_file_hashes: dict[str, str] | None = None,
) -> dict:
    """Isolate sibling/external concurrent files and detect shared conflicts or post-window tampering."""
    sibling_claims, sibling_meta = _collect_sibling_task_metadata(ws, current_task_id)
    planned_set = set(_normalize_task_file_list(planned_files))
    tracking_enabled = owned_files is not None
    owned_set = set(_normalize_task_file_list(owned_files)) if tracking_enabled else set()
    current_scope_set = planned_set | owned_set
    norm_owned_hashes: dict[str, str] = {}
    if isinstance(owned_file_hashes, dict):
        for rk, rv in owned_file_hashes.items():
            nk = _normalize_rel_path(str(rk or ""))
            if nk and isinstance(rv, str):
                norm_owned_hashes[nk] = rv

    sibling_excluded: set[str] = set()
    sibling_excluded_map: dict[str, list[str]] = {}
    external_excluded: set[str] = set()
    sibling_conflicts: set[str] = set()
    sibling_conflict_map: dict[str, list[str]] = {}
    equivalent_shared: set[str] = set()
    equivalent_shared_map: dict[str, list[str]] = {}

    for raw_p in candidate_paths:
        norm_p = _normalize_rel_path(raw_p)
        if not norm_p:
            continue
        sib_owners = sibling_claims.get(norm_p)
        in_current_scope = norm_p in current_scope_set
        if sib_owners:
            if in_current_scope:
                disk_hash = _hash_workspace_file(ws, norm_p)
                cur_owned_hash = norm_owned_hashes.get(norm_p, "")
                valid_disk_hash = bool(disk_hash) and disk_hash not in ("deleted", "unreadable", "dir")
                all_sibs_match = valid_disk_hash and cur_owned_hash == disk_hash and all(
                    (
                        isinstance(meta := sibling_meta.get(sid), dict)
                        and meta.get("owned_file_hashes", {}).get(norm_p) == disk_hash
                        and not meta.get("engine_active")
                        and meta.get("status") not in _EQUIVALENT_ACTIVE_STATUSES
                        and (
                            meta.get("status") in _EQUIVALENT_STABLE_STATUSES
                            or meta.get("closeout_status") in _EQUIVALENT_STABLE_CLOSEOUT_STATUSES
                        )
                    )
                    for sid in sib_owners
                )
                if all_sibs_match:
                    equivalent_shared.add(norm_p)
                    equivalent_shared_map[norm_p] = list(sib_owners)
                else:
                    sibling_conflicts.add(norm_p)
                    sibling_conflict_map[norm_p] = list(sib_owners)
            else:
                sibling_excluded.add(norm_p)
                sibling_excluded_map[norm_p] = list(sib_owners)
        elif tracking_enabled and not in_current_scope:
            external_excluded.add(norm_p)

    externally_modified: list[str] = []
    cleaned_untracked: list[str] = []
    if norm_owned_hashes:
        for norm_p, expected_hash in sorted(norm_owned_hashes.items()):
            actual_hash = _hash_workspace_file(ws, norm_p)
            if actual_hash != expected_hash:
                if (
                    actual_hash == "deleted"
                    and norm_p not in planned_set
                    and not _is_path_in_git_head(ws, norm_p)
                ):
                    cleaned_untracked.append(norm_p)
                else:
                    externally_modified.append(norm_p)

    return {
        "sibling_claims": sibling_claims,
        "sibling_excluded_files": sorted(sibling_excluded),
        "sibling_excluded_map": {k: sibling_excluded_map[k] for k in sorted(sibling_excluded_map)},
        "external_excluded_files": sorted(external_excluded),
        "equivalent_shared_files": sorted(equivalent_shared),
        "equivalent_shared_map": {k: equivalent_shared_map[k] for k in sorted(equivalent_shared_map)},
        "cleaned_untracked_owned_files": sorted(set(cleaned_untracked)),
        "sibling_conflict_files": sorted(sibling_conflicts),
        "sibling_conflict_map": {k: sibling_conflict_map[k] for k in sorted(sibling_conflict_map)},
        "externally_modified_task_files": sorted(set(externally_modified)),
    }


def _collect_known_task_files(state: dict | None) -> list[str]:
    """Collect normalized task file paths from planned_files, owned_files, and last_impl.changed_files."""
    if not isinstance(state, dict):
        return []
    known: set[str] = set(_normalize_task_file_list((state.get("plan_contract") or {}).get("planned_files")))
    known.update(_normalize_task_file_list(state.get("owned_files")))
    for item in (state.get("last_impl") or {}).get("changed_files") or []:
        norm = _normalize_rel_path(str(item or ""))
        if norm:
            known.add(norm)
    return sorted(known)


def _resolve_overlap_dirty_paths(
    ws: Path,
    candidate_paths: list[str],
    initial_list: list[str],
    git_baseline: dict | None = None,
    known_task_files: list[str] | set[str] | None = None,
) -> dict:
    """Decide which initial_dirty_files must be included due to content changes or HEAD drift."""
    baseline = git_baseline if isinstance(git_baseline, dict) else {}
    base_head = str(baseline.get("base_head") or "").strip()
    raw_hashes = baseline.get("initial_dirty_hashes")
    initial_hashes: dict[str, str] = {}
    if isinstance(raw_hashes, dict):
        for k, v in raw_hashes.items():
            nk = _normalize_rel_path(str(k or ""))
            if nk and isinstance(v, str):
                initial_hashes[nk] = v

    known_set: set[str] = set()
    for kp in known_task_files or []:
        raw_kp = str(kp or "").strip()
        if raw_kp.startswith("new:"):
            raw_kp = raw_kp[4:].strip()
        norm_kp = _normalize_rel_path(raw_kp)
        if norm_kp:
            known_set.add(norm_kp)

    head_drifted = False
    diff_ok = False
    committed_since_base: set[str] = set()
    if base_head:
        rc_ch, curr_head_raw = _run_git(ws, ["rev-parse", "HEAD"])
        curr_head = curr_head_raw.strip() if rc_ch == 0 else ""
        head_drifted = bool(curr_head and curr_head != base_head)
        if head_drifted:
            rc_df, diff_names = _run_git(ws, ["diff", "--name-only", f"{base_head}..HEAD"])
            diff_ok = rc_df == 0
            if diff_ok and diff_names:
                for line in diff_names.splitlines():
                    nf = _normalize_rel_path(line)
                    if nf:
                        committed_since_base.add(nf)

    overlap_reasons: dict[str, str] = {}
    seen: set[str] = set()
    for p in candidate_paths:
        norm_p = _normalize_rel_path(p)
        if not norm_p or norm_p in seen:
            continue
        seen.add(norm_p)
        if not _is_initial_dirty(p, initial_list):
            continue
        base_hash = initial_hashes.get(norm_p)
        if base_hash is not None and _hash_workspace_file(ws, p) != base_hash:
            overlap_reasons[norm_p] = "head_drifted+hash_changed" if head_drifted else "hash_changed"
            continue
        if head_drifted:
            if norm_p in committed_since_base:
                overlap_reasons[norm_p] = "head_drifted+committed_and_modified"
            elif norm_p in known_set and (base_hash is None or not diff_ok):
                overlap_reasons[norm_p] = "head_drifted+known_task_file"

    return {
        "head_drifted": head_drifted,
        "overlap_included_files": sorted(overlap_reasons.keys()),
        "overlap_reasons": overlap_reasons,
    }


def _extract_porcelain_entry_paths(line: str) -> list[str]:
    if len(line) < 4 or not line.strip():
        return []
    status_xy = line[:2]
    raw = line[3:].strip()
    if " -> " in raw and ("R" in status_xy or "C" in status_xy):
        src, dst = raw.split(" -> ", 1)
        candidates = [dst.strip().strip('"')]
        if "R" in status_xy:
            candidates.insert(0, src.strip().strip('"'))
    else:
        candidates = [raw.strip('"')]
    return [p for p in candidates if p and not _is_ignored_git_path(p)]


def _parse_porcelain_paths(porcelain: str) -> list[str]:
    paths: list[str] = []
    for line in porcelain.splitlines():
        paths.extend(_extract_porcelain_entry_paths(line))
    return sorted(set(paths))


def _capture_git_baseline(ws: Path) -> dict:
    rc_h, head = _run_git(ws, ["rev-parse", "HEAD"])
    rc_b, branch = _run_git(ws, ["rev-parse", "--abbrev-ref", "HEAD"])
    rc_s, status = _run_git(ws, ["status", "--porcelain", "-uall"])
    initial_dirty = _parse_porcelain_paths(status) if rc_s == 0 else []
    initial_dirty_hashes = {
        _normalize_rel_path(p): _hash_workspace_file(ws, p)
        for p in initial_dirty
        if _normalize_rel_path(p)
    }
    return {
        "is_git_repo": rc_h == 0 or rc_b == 0,
        "base_head": head.strip() if rc_h == 0 else "",
        "branch": branch.strip() if rc_b == 0 else "",
        "initial_dirty_files": initial_dirty,
        "initial_dirty_hashes": initial_dirty_hashes,
    }


ROUTED_STANDARDS_SOURCES = {"AGENTS.md", "CLAUDE.md"}
_CORE_STD_NAMES = {"core.md", "rules.md", "coding.md", "standards.md", "security.md"}
_HIGH_PRIORITY_STD_NAMES = {
    "agents.md", "claude.md", "coding_standards.md", "contributing.md", "style_guide.md",
}
_HIGH_PRIORITY_STD_PREFIXES = (".claude/rules/", "agent-rules/", ".cursor/rules/", ".github/")
_HIGH_PRIORITY_STD_TOKENS = {
    "security", "coding", "style", "guardrail", "rule", "rules",
    "standard", "standards", "convention", "conventions", "lint", "testing", "quality",
}
_HIGH_PRIORITY_STD_SUBSTRS = (
    "security", "coding", "guardrail", "standard", "convention", "testing", "quality",
)
_LOW_PRIORITY_STD_PREFIXES = (
    "knowledge/", "prompts/", "docs/business/", "docs/product/", "docs/ops/",
    "docs/support/", "scripts/prompts/", "personas/", "playbooks/",
    "docs/", "templates/", "wiki/",
)
_LOW_PRIORITY_STD_NAMES = {
    "glossary.md", "domain.md", "identity.md", "business.md",
    "persona.md", "product.md", "prd.md", "faq.md", "onboarding.md",
    "prompt.md", "system_prompt.md", "role.md", "sop.md",
    "playbook.md", "script.md", "scripts.md", "handbook.md",
}
_NON_CODING_KNOWLEDGE_PREFIXES = (
    "knowledge/", "prompts/", "docs/business/", "docs/product/", "docs/ops/",
    "docs/support/", "scripts/prompts/", "personas/", "playbooks/",
)
_ROUTED_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)#\s]+\.md)(?:#[^)]*)?\)", re.IGNORECASE)
_ROUTED_MD_TICK_RE = re.compile(r"`([^`\r\n]+?\.md)`", re.IGNORECASE)


def _classify_standards_priority(rel_path: str) -> int:
    """Classify standards markdown priority: 0=coding/engineering/security, 1=neutral, 2=business/domain docs."""
    norm = rel_path.replace("\\", "/").strip("/")
    low = norm.lower()
    name = Path(norm).name.lower()
    # Priority 0 MUST be evaluated before Priority 2 so e.g. docs/CODING_STANDARDS.md stays Priority 0.
    if norm in STANDARDS_CANDIDATES or name in _HIGH_PRIORITY_STD_NAMES:
        return 0
    if low.startswith(_HIGH_PRIORITY_STD_PREFIXES):
        return 0
    tokens = {tok for tok in re.split(r"[^a-z0-9]+", low) if tok}
    if low.startswith(_NON_CODING_KNOWLEDGE_PREFIXES):
        # Under non-coding knowledge dirs, avoid elevating business/role docs via generic words (rule/rules/style/standard).
        if tokens & {"security", "coding", "guardrail"}:
            return 0
        return 2
    if name in _CORE_STD_NAMES:
        return 0
    if tokens & _HIGH_PRIORITY_STD_TOKENS:
        return 0
    if any(sub in name for sub in _HIGH_PRIORITY_STD_SUBSTRS):
        return 0
    if low.startswith(_LOW_PRIORITY_STD_PREFIXES) or name in _LOW_PRIORITY_STD_NAMES:
        return 2
    return 1


def _extract_routed_markdown_paths(ws: Path, source_file: Path, content: str) -> list[str]:
    """Safely extract relative `.md` rule files referenced one-level deep from AGENTS.md / CLAUDE.md."""
    if source_file.name not in ROUTED_STANDARDS_SOURCES:
        return []
    try:
        ws_root = ws.resolve()
    except Exception:
        return []
    raw_candidates: list[str] = []
    for pat in (_ROUTED_MD_LINK_RE, _ROUTED_MD_TICK_RE):
        for m in pat.finditer(content or ""):
            raw = m.group(1).strip().strip("<>").strip()
            if raw:
                raw_candidates.append(raw)
    try:
        source_rel = source_file.resolve().relative_to(ws_root).as_posix()
    except Exception:
        source_rel = source_file.name

    seen: set[str] = set()
    extracted: list[str] = []
    for raw in raw_candidates:
        low = raw.lower()
        if low.startswith(("http://", "https://", "mailto:", "file://")):
            continue
        if raw.startswith(("/", "\\", "~")) or re.match(r"^[a-zA-Z]:[\\/]", raw):
            continue
        cleaned = raw.split("#", 1)[0].split("?", 1)[0].strip().replace("\\", "/")
        if not cleaned or not cleaned.lower().endswith(".md"):
            continue
        if ".." in cleaned.split("/"):
            continue
        candidate = source_file.parent / cleaned
        if not candidate.is_file():
            alt = ws / cleaned
            if alt.is_file():
                candidate = alt
            else:
                continue
        try:
            resolved = candidate.resolve()
            if not resolved.is_relative_to(ws_root) or not resolved.is_file():
                continue
            rel_posix = resolved.relative_to(ws_root).as_posix()
        except Exception:
            continue
        if rel_posix == source_rel or rel_posix in seen:
            continue
        seen.add(rel_posix)
        extracted.append(rel_posix)
    return [
        rel
        for _, rel in sorted(
            enumerate(extracted),
            key=lambda item: (
                _classify_standards_priority(item[1]),
                0 if Path(item[1]).name.lower() in _CORE_STD_NAMES else 1,
                item[0],
            ),
        )
    ]


def _extract_markdown_toc_after(
    raw_text: str,
    start_char_offset: int,
    max_headings: int = 30,
) -> list[str]:
    headings: list[str] = []
    extra = 0
    char_pos = 0
    fence_marker: str | None = None
    for lineno, line in enumerate(raw_text.splitlines(keepends=True), start=1):
        stripped = line.lstrip()
        if fence_marker is None:
            if stripped.startswith("```"):
                fence_marker = "```"
            elif stripped.startswith("~~~"):
                fence_marker = "~~~"
            elif char_pos + len(line.rstrip("\r\n")) > start_char_offset:
                m = re.match(r"^(#{1,3})\s+(.+?)\s*$", line.rstrip("\r\n"))
                if m:
                    if len(headings) < max_headings:
                        headings.append(f"{m.group(1)} {m.group(2)} (L{lineno})")
                    else:
                        extra += 1
        elif stripped.startswith(fence_marker):
            fence_marker = None
        char_pos += len(line)
    if extra > 0:
        headings.append(f"... (+{extra} more headings)")
    return headings


def _collect_standards_excerpt(ws: Path, max_total_chars: int = 18000) -> tuple[list[str], str]:
    ordered_entries: list[tuple[str, str]] = []
    seen_files: set[str] = set()
    routed_candidates: list[str] = []
    routed_seen: set[str] = set()

    for rel in STANDARDS_CANDIDATES:
        p = ws / rel
        if not p.is_file() or rel in seen_files:
            continue
        try:
            body = p.read_text(encoding="utf-8", errors="replace").rstrip()
        except Exception:
            body = ""
        seen_files.add(rel)
        ordered_entries.append((rel, body))
        if p.name in ROUTED_STANDARDS_SOURCES and body.strip():
            for r_rel in _extract_routed_markdown_paths(ws, p, body):
                if r_rel not in seen_files and r_rel not in routed_seen:
                    routed_seen.add(r_rel)
                    routed_candidates.append(r_rel)

    routed_sorted = [
        rel
        for _, rel in sorted(
            enumerate(routed_candidates),
            key=lambda item: (
                _classify_standards_priority(item[1]),
                0 if Path(item[1]).name.lower() in _CORE_STD_NAMES else 1,
                item[0],
            ),
        )
    ]
    for r_rel in routed_sorted:
        if r_rel in seen_files:
            continue
        rp = ws / r_rel
        if not rp.is_file():
            continue
        try:
            r_body = rp.read_text(encoding="utf-8", errors="replace").rstrip()
        except Exception:
            r_body = ""
        seen_files.add(r_rel)
        ordered_entries.append((r_rel, r_body))

    found: list[str] = []
    chunks: list[str] = []
    used = 0
    is_low_budget = max_total_chars <= 6000
    for idx, (rel, body) in enumerate(ordered_entries):
        found.append(rel)
        if not body.strip():
            continue
        remaining = max_total_chars - used
        prio = _classify_standards_priority(rel)
        if prio == 2:
            chunk = f"### `{rel}` (业务/领域知识文档，按需定向 `read_file`)"
            chunks.append(chunk)
            used += len(chunk)
            continue
        if remaining <= 200:
            if is_low_budget:
                chunk = f"### `{rel}` (路径已发现，超内联预算，请仅按需定向 `read_file`)"
            else:
                toc = _extract_markdown_toc_after(body, 0)
                toc_block = ("\n剩余章节索引:\n" + "\n".join(f"- {h}" for h in toc)) if toc else ""
                chunk = f"### `{rel}` (路径已发现，超内联预算，请仅按需定向 `read_file`){toc_block}"
            chunks.append(chunk)
            used += len(chunk)
            continue
        remaining_high = sum(
            1 for r, b in ordered_entries[idx:] if b.strip() and _classify_standards_priority(r) == 0
        )
        file_budget = remaining
        if prio == 0 and remaining_high > 1:
            if is_low_budget:
                file_budget = min(remaining, max(600, remaining // remaining_high))
            else:
                reserve_each = min(4000, max(600, remaining // remaining_high))
                file_budget = min(
                    remaining,
                    max(reserve_each, remaining - (remaining_high - 1) * reserve_each - 400),
                )
        clipped = body[:file_budget]
        if len(body) > file_budget:
            if is_low_budget:
                clipped += f"\n... [truncated; full file at `{rel}`, 请仅按需定向 `read_file`]"
            else:
                toc = _extract_markdown_toc_after(body, file_budget)
                toc_block = ("\n剩余章节索引:\n" + "\n".join(f"- {h}" for h in toc)) if toc else ""
                clipped += f"\n... [truncated; full file at `{rel}`, 请仅按需定向 `read_file`]{toc_block}"
        chunk = f"### `{rel}`\n{clipped}"
        chunks.append(chunk)
        used += len(clipped)
    if not chunks:
        return found, "（仓库未发现显式规范文档，遵循既有代码风格与工程安全/正确性底线。）"
    return found, "\n\n".join(chunks)


def _collect_repo_layout(ws: Path, max_entries: int = 80) -> str:
    skip_dirs = {".git", ".handoff", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target", ".next"}
    lines: list[str] = []
    try:
        top_entries = sorted(ws.iterdir(), key=lambda p: (not p.is_dir(), p.name))
    except Exception:
        return "(unable to list workspace)"
    for entry in top_entries:
        if entry.name in skip_dirs:
            continue
        if entry.is_dir():
            try:
                children = sorted(
                    c.name + ("/" if c.is_dir() else "")
                    for c in entry.iterdir()
                    if c.name not in skip_dirs
                )[:12]
            except Exception:
                children = []
            lines.append(f"- {entry.name}/ ({', '.join(children)})" if children else f"- {entry.name}/")
        else:
            lines.append(f"- {entry.name}")
        if len(lines) >= max_entries:
            lines.append("- ... (truncated)")
            break
    return "\n".join(lines) or "(empty workspace)"


def _run_quick_cmd(ws: Path, cmd: list[str], timeout: int = 2) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, cwd=str(ws), capture_output=True, text=True, timeout=timeout)
        combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        return proc.returncode, combined
    except Exception:
        return 1, ""


def _xml_local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_java_major(ver: str) -> int | None:
    raw = str(ver or "").strip().strip('"').strip("'")
    if not raw or "${" in raw:
        return None
    m = re.match(r"^(\d+)(?:\.(\d+))?", raw)
    if not m:
        return None
    first = int(m.group(1))
    if first == 1 and m.group(2) is not None:
        return int(m.group(2))
    return first


def _resolve_maven_local_repo() -> Path:
    default_repo = Path.home() / ".m2" / "repository"
    settings_path = Path.home() / ".m2" / "settings.xml"
    if not settings_path.is_file():
        return default_repo
    try:
        root = ET.fromstring(settings_path.read_text(encoding="utf-8", errors="replace")[:64000])
        for child in root:
            if _xml_local_tag(child.tag) == "localRepository" and child.text and child.text.strip():
                return Path(child.text.strip()).expanduser()
    except Exception:
        pass
    return default_repo


def _parse_single_pom_java_info(pom_path: Path) -> dict:
    try:
        raw = pom_path.read_text(encoding="utf-8", errors="replace")[:1048576]
    except Exception:
        return {"parse_error": True, "raw": ""}
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {"parse_error": True, "raw": raw}

    info: dict = {
        "parse_error": False,
        "group_id": "",
        "artifact_id": "",
        "version": "",
        "parent": None,
        "properties": {},
        "compiler": {},
    }

    def _scan_plugins(plugins_el: ET.Element, target_cfg: dict[str, str]) -> None:
        for plugin_el in plugins_el:
            if _xml_local_tag(plugin_el.tag) != "plugin":
                continue
            artifact = ""
            cfg_el = None
            for p_child in plugin_el:
                ptag = _xml_local_tag(p_child.tag)
                if ptag == "artifactId" and p_child.text:
                    artifact = p_child.text.strip()
                elif ptag == "configuration":
                    cfg_el = p_child
            if artifact == "maven-compiler-plugin" and cfg_el is not None:
                for c_child in cfg_el:
                    ctag = _xml_local_tag(c_child.tag)
                    if ctag in ("release", "target", "source") and c_child.text and c_child.text.strip():
                        target_cfg[ctag] = c_child.text.strip()

    pm_compiler: dict[str, str] = {}
    direct_compiler: dict[str, str] = {}

    for child in root:
        tag = _xml_local_tag(child.tag)
        if tag == "groupId" and child.text:
            info["group_id"] = child.text.strip()
        elif tag == "artifactId" and child.text:
            info["artifact_id"] = child.text.strip()
        elif tag == "version" and child.text:
            info["version"] = child.text.strip()
        elif tag == "parent":
            parent_d = {
                "groupId": "",
                "artifactId": "",
                "version": "",
                "has_relative_path": False,
                "relativePath": "",
            }
            for p_el in child:
                ptag = _xml_local_tag(p_el.tag)
                if ptag in ("groupId", "artifactId", "version") and p_el.text:
                    parent_d[ptag] = p_el.text.strip()
                elif ptag == "relativePath":
                    parent_d["has_relative_path"] = True
                    parent_d["relativePath"] = (p_el.text or "").strip()
            if parent_d["artifactId"] or parent_d["relativePath"]:
                info["parent"] = parent_d
        elif tag == "properties":
            for prop_el in child:
                if prop_el.text and prop_el.text.strip():
                    info["properties"][_xml_local_tag(prop_el.tag)] = prop_el.text.strip()
        elif tag == "build":
            for b_el in child:
                btag = _xml_local_tag(b_el.tag)
                if btag == "plugins":
                    _scan_plugins(b_el, direct_compiler)
                elif btag == "pluginManagement":
                    for pm_el in b_el:
                        if _xml_local_tag(pm_el.tag) == "plugins":
                            _scan_plugins(pm_el, pm_compiler)

    merged_compiler = dict(pm_compiler)
    merged_compiler.update(direct_compiler)
    info["compiler"] = merged_compiler
    return info


def _find_maven_parent_pom(cur_pom: Path, parent_info: dict, m2_repo: Path) -> Path | None:
    p_gid = str(parent_info.get("groupId") or "").strip()
    p_aid = str(parent_info.get("artifactId") or "").strip()
    p_ver = str(parent_info.get("version") or "").strip()
    has_rel = bool(parent_info.get("has_relative_path"))
    rel_text = str(parent_info.get("relativePath") or "").strip()

    # 1. Local relativePath lookup (default ../pom.xml when tag is omitted; skipped when explicitly empty)
    if (not has_rel) or rel_text:
        cand_rel = rel_text if has_rel else "../pom.xml"
        try:
            cand = (cur_pom.parent / cand_rel).resolve()
            if cand.is_dir():
                cand = cand / "pom.xml"
            if cand.is_file() and cand != cur_pom.resolve():
                parsed = _parse_single_pom_java_info(cand)
                if not parsed.get("parse_error"):
                    c_aid = parsed.get("artifact_id") or ""
                    c_gid = parsed.get("group_id") or ((parsed.get("parent") or {}).get("groupId") or "")
                    if (not p_aid or c_aid == p_aid) and (not p_gid or not c_gid or c_gid == p_gid):
                        return cand
        except Exception:
            pass

    # 2. Local Maven repository lookup (~/.m2/repository or settings.xml <localRepository>)
    if not (p_gid and p_aid and p_ver) or any("${" in x for x in (p_gid, p_aid, p_ver)):
        return None
    try:
        ver_dir = m2_repo.joinpath(*p_gid.split("."), p_aid, p_ver)
        exact = ver_dir / f"{p_aid}-{p_ver}.pom"
        if exact.is_file():
            return exact
        if p_ver.endswith("-SNAPSHOT") and ver_dir.is_dir():
            snaps = [p for p in ver_dir.glob("*.pom") if p.is_file()]
            if snaps:
                snaps.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
                return snaps[0]
    except Exception:
        pass
    return None


def _resolve_maven_java_version(
    ws: Path,
    *,
    max_depth: int = 4,
    m2_repo: Path | None = None,
) -> tuple[str, str]:
    """Resolve effective Maven target Java version across pom.xml and up to max_depth parent POMs."""
    pom_path = ws / "pom.xml"
    if not pom_path.is_file():
        return "", ""

    repo_root = m2_repo if m2_repo is not None else _resolve_maven_local_repo()
    chain: list[tuple[str, dict]] = []
    visited_paths: set[Path] = set()
    visited_coords: set[tuple[str, str, str]] = set()
    cur_pom: Path | None = pom_path
    cur_label = "pom.xml"

    for depth in range(max_depth + 1):
        if cur_pom is None:
            break
        try:
            resolved_p = cur_pom.resolve()
        except Exception:
            break
        if resolved_p in visited_paths:
            break
        visited_paths.add(resolved_p)

        info = _parse_single_pom_java_info(resolved_p)
        if info.get("parse_error"):
            if depth == 0:
                m_ver = re.search(
                    r"<(?:java\.version|maven\.compiler\.(?:release|target|source))>\s*([0-9][0-9.]*)\s*<",
                    str(info.get("raw") or ""),
                )
                if m_ver:
                    return m_ver.group(1).strip(), "pom.xml"
            break

        chain.append((cur_label, info))
        parent_info = info.get("parent")
        if not parent_info or depth >= max_depth:
            break
        coord = (
            str(parent_info.get("groupId") or ""),
            str(parent_info.get("artifactId") or ""),
            str(parent_info.get("version") or ""),
        )
        if any(coord) and coord in visited_coords:
            break
        if any(coord):
            visited_coords.add(coord)
        next_pom = _find_maven_parent_pom(resolved_p, parent_info, repo_root)
        if next_pom is None:
            break
        coord_label = ":".join(x for x in coord if x)
        cur_label = f"parent {coord_label}" if coord_label else f"parent {next_pom.name}"
        cur_pom = next_pom

    if not chain:
        return "", ""

    # Merge properties and compiler config root-to-leaf so child overrides parent
    merged_props: dict[str, tuple[str, str]] = {}
    merged_compiler: dict[str, tuple[str, str]] = {}
    for label, info in reversed(chain):
        for k, v in (info.get("properties") or {}).items():
            merged_props[k] = (v, label)
        for k, v in (info.get("compiler") or {}).items():
            merged_compiler[k] = (v, label)

    def _expand_val(val: str, src_label: str) -> tuple[str, str]:
        cur_val = str(val or "").strip()
        cur_src = src_label
        for _ in range(4):
            m = re.fullmatch(r"\$\{([^}]+)\}", cur_val)
            if not m:
                break
            prop_key = m.group(1).strip()
            if prop_key not in merged_props:
                return "", ""
            cur_val, cur_src = merged_props[prop_key]
            cur_val = cur_val.strip()
        if not cur_val or "${" in cur_val or not re.fullmatch(r"\d+(?:\.\d+)*", cur_val):
            return "", ""
        return cur_val, cur_src

    candidates: list[tuple[str, str]] = []
    if "release" in merged_compiler:
        candidates.append(merged_compiler["release"])
    if "maven.compiler.release" in merged_props:
        candidates.append(merged_props["maven.compiler.release"])
    for k in ("target", "source"):
        if k in merged_compiler:
            candidates.append(merged_compiler[k])
    for k in ("maven.compiler.target", "maven.compiler.source", "java.version"):
        if k in merged_props:
            candidates.append(merged_props[k])

    for raw_val, src_label in candidates:
        resolved_val, resolved_src = _expand_val(raw_val, src_label)
        if resolved_val:
            return resolved_val, resolved_src
    return "", ""


def _collect_build_env_hint(ws: Path) -> str:
    """Phase 0 0-Token build/runtime probe so Planner & Work Agent avoid wasting turns on env discovery."""
    hints: list[str] = []

    pom_path = ws / "pom.xml"
    if pom_path.is_file():
        req_java, req_java_src = _resolve_maven_java_version(ws)
        rc_j, j_out = _run_quick_cmd(ws, ["java", "-version"])
        active_java = ""
        if rc_j == 0 and j_out:
            first_line = j_out.splitlines()[0].strip()
            m_act = re.search(r'"([^"]+)"', first_line)
            active_java = m_act.group(1) if m_act else first_line
        mvn_bin = "./mvnw" if (ws / "mvnw").is_file() else ("mvn" if shutil.which("mvn") else "")
        line = f"- **Java / Maven**: build=`{mvn_bin or 'mvn'}`"
        if req_java:
            if req_java_src and req_java_src != "pom.xml":
                line += f", 目标 Java 版本=`{req_java}` (继承自 `{req_java_src}`)"
            else:
                line += f", `pom.xml` 目标版本=`{req_java}`"
        if active_java:
            line += f", 当前默认 `java`=`{active_java}`"
        # Detect JDK version mismatch and surface exact resolved JAVA_HOME prefix (macOS) or warning
        req_major = _parse_java_major(req_java)
        act_major = _parse_java_major(active_java)
        if req_major is not None and act_major is not None and req_major != act_major:
            resolved_jh = ""
            if Path("/usr/libexec/java_home").is_file():
                jh_arg = f"1.{req_major}" if req_major <= 8 else str(req_major)
                rc_jh, jh_out = _run_quick_cmd(ws, ["/usr/libexec/java_home", "-F", "-v", jh_arg])
                cand_jh = jh_out.splitlines()[0].strip() if (rc_jh == 0 and jh_out.strip()) else ""
                if cand_jh and Path(cand_jh).is_dir():
                    resolved_jh = cand_jh
            if resolved_jh:
                line += f" -> **版本不一致，Maven 校验命令必须加前缀** `JAVA_HOME={shlex.quote(resolved_jh)}`"
            else:
                line += f" -> **版本不一致（目标 Java {req_major} vs 当前 `{active_java}`），请切换兼容 JDK 后再执行 Maven 测试**"
        hints.append(line)

    pkg_path = ws / "package.json"
    if pkg_path.is_file():
        try:
            pkg = json.loads(pkg_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            pkg = {}
        if (ws / "pnpm-lock.yaml").is_file():
            pm = "pnpm"
        elif (ws / "yarn.lock").is_file():
            pm = "yarn"
        elif (ws / "bun.lockb").is_file() or (ws / "bun.lock").is_file():
            pm = "bun"
        else:
            pm = "npm"
        scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
        interesting = [k for k in ("test", "test:unit", "lint", "typecheck", "check", "build") if k in scripts]
        rc_n, n_out = _run_quick_cmd(ws, ["node", "-v"])
        node_v = n_out.splitlines()[0].strip() if rc_n == 0 and n_out else ""
        hint = f"- **Node / JS**: pm=`{pm}`"
        if node_v:
            hint += f", node=`{node_v}`"
        if interesting:
            hint += f", 可用 scripts={interesting}"
        hints.append(hint)

    if any((ws / f).is_file() for f in ("pyproject.toml", "pytest.ini", "requirements.txt", "setup.py")):
        py_bin = next(
            (p for p in (".venv/bin/python", "venv/bin/python") if (ws / p).is_file()),
            "python3",
        )
        hints.append(f"- **Python**: 推荐解释器=`{py_bin}`")

    if (ws / "go.mod").is_file():
        rc_g, g_out = _run_quick_cmd(ws, ["go", "version"])
        hints.append(f"- **Go**: `{g_out.splitlines()[0].strip()}`" if rc_g == 0 and g_out else "- **Go**: `go.mod` detected")

    if (ws / "Cargo.toml").is_file():
        rc_r, r_out = _run_quick_cmd(ws, ["cargo", "--version"])
        hints.append(f"- **Rust**: `{r_out.splitlines()[0].strip()}`" if rc_r == 0 and r_out else "- **Rust**: `Cargo.toml` detected")

    return "\n".join(hints)


_SAFE_VERIFY_CMD_PREFIXES = (
    "python3 ",
    "python ",
    "pytest",
    "npm test",
    "npm run ",
    "pnpm ",
    "yarn ",
    "mvn ",
    "./mvnw ",
    "gradle ",
    "./gradlew ",
    "go test",
    "cargo test",
    "make test",
)
_UNSAFE_VERIFY_SHELL_TOKENS = (";", "|", "`", "$(", ">", "<", "rm -", "sudo ")
_REQ_FILE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_/\-])([A-Za-z0-9_.\-/]+\.(?:py|js|ts|tsx|jsx|java|go|rs|rb|c|cc|cpp|h|hpp|cs|php|kt|swift|sh|json|yaml|yml|toml|md))(?![A-Za-z0-9_\-])"
)
_LEAN_WALK_SKIP_DIRS = {
    ".git", ".handoff", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", "target", ".pytest_cache", ".mypy_cache", ".ruff_cache",
}


def _is_safe_discovered_verify_cmd(cmd: str) -> bool:
    s = (cmd or "").strip()
    if not s or len(s) > 220:
        return False
    if any(tok in s for tok in _UNSAFE_VERIFY_SHELL_TOKENS):
        return False
    if _check_invalid_unittest_k_expr(s):
        return False
    body = s
    if body.startswith(("PYTHONPATH=", "JAVA_HOME=")):
        m_env = re.match(r"^(?:PYTHONPATH|JAVA_HOME)=(?:'[^']*'|\"[^\"]*\"|[^\s'\"])+\s+(.+)$", body)
        if not m_env:
            return False
        body = m_env.group(1).strip()
    return any(body.startswith(pref) for pref in _SAFE_VERIFY_CMD_PREFIXES)


def _discover_verify_commands(ws: Path, standards_excerpt: str = "") -> tuple[list[str], list[str]]:
    """0-Token deterministic verification command discovery for inline-plan & lean preflight."""
    fast_cmds: list[str] = []
    full_cmds: list[str] = []

    def _add_unique(bucket: list[str], cmd: str) -> None:
        if cmd not in bucket:
            bucket.append(cmd)

    # Layer 1: Explicit verification commands declared in root AGENTS.md / CLAUDE.md
    doc_texts: list[str] = []
    for fname in ("AGENTS.md", "CLAUDE.md"):
        p = ws / fname
        if p.is_file():
            try:
                doc_texts.append(p.read_text(encoding="utf-8", errors="replace")[:16000])
            except Exception:
                pass
    if not doc_texts and standards_excerpt:
        doc_texts.append(standards_excerpt[:16000])

    for doc in doc_texts:
        in_verify_sec = False
        for raw_line in doc.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith("#"):
                h_low = stripped.lower()
                in_verify_sec = any(k in h_low for k in ("verif", "test", "command", "gate", "验证", "测试", "校验", "门禁"))
                continue
            low = stripped.lower()
            line_looks_verify = in_verify_sec or any(
                k in low for k in ("fast loop", "full gate", "verify", "test command", "快速", "全量", "门禁", "单测")
            )
            if not line_looks_verify or "`" not in stripped:
                continue
            for m in re.finditer(r"`([^`\r\n]+)`", stripped):
                cand = m.group(1).strip()
                if not _is_safe_discovered_verify_cmd(cand):
                    continue
                is_fast = any(k in low or k in cand.lower() for k in ("fast", "unit", "quick", "快速"))
                is_full = any(k in low or k in cand.lower() for k in ("full", "all", "gate", "integration", "全量"))
                if is_fast and not is_full:
                    _add_unique(fast_cmds, cand)
                elif is_full and not is_fast:
                    _add_unique(full_cmds, cand)
                else:
                    _add_unique(fast_cmds, cand)
                    _add_unique(full_cmds, cand)

    if fast_cmds and not full_cmds:
        full_cmds = list(fast_cmds)
    elif full_cmds and not fast_cmds:
        fast_cmds = list(full_cmds)
    if fast_cmds or full_cmds:
        return fast_cmds[:3], full_cmds[:3]

    # Layer 2: Repo structure deterministic fallback
    verify_py = ws / "scripts" / "verify.py"
    if verify_py.is_file():
        try:
            vsrc = verify_py.read_text(encoding="utf-8", errors="replace")[:4000]
        except Exception:
            vsrc = ""
        if "--mode" in vsrc and "fast" in vsrc and "full" in vsrc:
            return ["python3 scripts/verify.py --mode fast"], ["python3 scripts/verify.py --mode full"]
        return ["python3 scripts/verify.py"], ["python3 scripts/verify.py"]

    if (ws / "tests").is_dir():
        py_bin = next((p for p in (".venv/bin/python", "venv/bin/python") if (ws / p).is_file()), "python3")
        prefix = "PYTHONPATH=src " if (ws / "src").is_dir() else ""
        cmd = f"{prefix}{py_bin} -m unittest discover -s tests"
        return [cmd], [cmd]

    pkg_path = ws / "package.json"
    if pkg_path.is_file():
        try:
            pkg = json.loads(pkg_path.read_text(encoding="utf-8", errors="replace"))
            test_sc = str(((pkg.get("scripts") or {}).get("test")) or "").strip()
            if test_sc and "no test specified" not in test_sc.lower():
                return ["npm test"], ["npm test"]
        except Exception:
            pass

    if (ws / "go.mod").is_file():
        return ["go test ./..."], ["go test ./..."]
    if (ws / "Cargo.toml").is_file():
        return ["cargo test"], ["cargo test"]

    return [], []


def _index_workspace_rel_files(ws: Path, max_files: int = 2000, max_depth: int = 5) -> list[str]:
    indexed: list[str] = []
    root_depth = len(ws.parts)
    for cur, dirs, files in os.walk(ws):
        cur_p = Path(cur)
        depth = len(cur_p.parts) - root_depth
        dirs[:] = sorted(d for d in dirs if d not in _LEAN_WALK_SKIP_DIRS and not d.startswith("."))
        if depth >= max_depth:
            dirs[:] = []
        for fn in sorted(files):
            if fn.startswith("."):
                continue
            rel = str((cur_p / fn).relative_to(ws)).replace("\\", "/")
            indexed.append(rel)
            if len(indexed) >= max_files:
                return indexed
    return indexed


def _extract_requirement_target_files(ws: Path, requirement: str, max_files: int = 10) -> list[str]:
    """Extract existing workspace files explicitly referenced in requirement text (0-Token)."""
    if not requirement:
        return []
    repo_files = _index_workspace_rel_files(ws)
    if not repo_files:
        return []
    repo_set = set(repo_files)
    found: list[str] = []
    seen: set[str] = set()
    for m in _REQ_FILE_TOKEN_RE.finditer(requirement):
        cand = m.group(1).strip().lstrip("./").replace("\\", "/")
        if not cand or ".." in cand.split("/") or cand.startswith("/") or _is_secret_file_path(cand):
            continue
        matches: list[str] = []
        if cand in repo_set:
            matches = [cand]
        else:
            suffix_hits = [p for p in repo_files if p.endswith("/" + cand)]
            if 1 <= len(suffix_hits) <= 2:
                non_tests = [p for p in suffix_hits if not _is_test_path(p)]
                matches = non_tests or suffix_hits
        for hit in matches:
            if hit not in seen and not _is_secret_file_path(hit):
                seen.add(hit)
                found.append(hit)
                if len(found) >= max_files:
                    return found
    return found


def _summarize_py_ast_skeleton(rel_path: str, src: str) -> str:
    try:
        tree = ast.parse(src, filename=rel_path)
    except SyntaxError:
        return ""
    lines_out: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            end_l = getattr(node, "end_lineno", node.lineno) or node.lineno
            bases = [ast.unparse(b) for b in node.bases] if hasattr(ast, "unparse") else []
            base_s = f"({', '.join(bases)})" if bases else ""
            lines_out.append(f"L{node.lineno}-L{end_l}: class {node.name}{base_s}")
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    s_end = getattr(sub, "end_lineno", sub.lineno) or sub.lineno
                    arg_s = ast.unparse(sub.args) if hasattr(ast, "unparse") else "..."
                    ret_s = f" -> {ast.unparse(sub.returns)}" if (sub.returns and hasattr(ast, "unparse")) else ""
                    kw = "async def" if isinstance(sub, ast.AsyncFunctionDef) else "def"
                    lines_out.append(f"  L{sub.lineno}-L{s_end}: {kw} {sub.name}({arg_s}){ret_s}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_l = getattr(node, "end_lineno", node.lineno) or node.lineno
            arg_s = ast.unparse(node.args) if hasattr(ast, "unparse") else "..."
            ret_s = f" -> {ast.unparse(node.returns)}" if (node.returns and hasattr(ast, "unparse")) else ""
            kw = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            lines_out.append(f"L{node.lineno}-L{end_l}: {kw} {node.name}({arg_s}){ret_s}")
    return "\n".join(lines_out)


def _collect_lean_code_context(
    ws: Path,
    target_files: list[str],
    *,
    max_file_chars: int = 8000,
    max_total_chars: int = 20000,
    include_src_skeleton: bool = False,
) -> str:
    """0-Token pre-injection of targeted files (<=180L full numbered, >180L AST skeleton) for lean mode."""
    blocks: list[str] = []
    used = 0
    seen: set[str] = set()

    def _append_block(blk: str) -> bool:
        nonlocal used
        if not blk:
            return False
        if used + len(blk) > max_total_chars:
            return False
        blocks.append(blk)
        used += len(blk)
        return True

    for rel in target_files or []:
        norm = str(rel).strip().lstrip("./").replace("\\", "/")
        if not norm or norm in seen or _is_secret_file_path(norm):
            continue
        seen.add(norm)
        p = (ws / norm).resolve()
        try:
            p.relative_to(ws.resolve())
        except ValueError:
            continue
        if not p.is_file():
            continue
        try:
            raw = p.read_bytes()
        except Exception:
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="replace")
        file_lines = text.splitlines()
        if len(file_lines) <= 180 and len(text) <= max_file_chars:
            numbered = "\n".join(f"{i:4d}: {ln}" for i, ln in enumerate(file_lines, start=1))
            blk = (
                f"### `{norm}` (COMPLETE — {len(file_lines)} 行已完整预注入，严禁重复 `read_file`)\n"
                f"```\n{numbered}\n```"
            )
            if not _append_block(blk) and norm.endswith(".py"):
                skel = _summarize_py_ast_skeleton(norm, text)
                if skel:
                    _append_block(f"### `{norm}` (AST 符号骨架，共 {len(file_lines)} 行)\n```text\n{skel[:max_file_chars]}\n```")
        elif norm.endswith(".py"):
            skel = _summarize_py_ast_skeleton(norm, text)
            if skel:
                _append_block(f"### `{norm}` (AST 符号骨架，共 {len(file_lines)} 行；按行号有界 `read_file`)\n```text\n{skel[:max_file_chars]}\n```")

    if include_src_skeleton and used < max_total_chars - 1000:
        repo_files = _index_workspace_rel_files(ws, max_files=500, max_depth=4)
        py_src = [
            f for f in repo_files
            if f.endswith(".py") and f not in seen and _is_prod_code_path(f) and not f.endswith("__init__.py")
        ]
        py_src.sort(key=lambda f: (0 if f.startswith("src/") else 1, f))
        for rel in py_src[:15]:
            p = ws / rel
            if not p.is_file():
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            skel = _summarize_py_ast_skeleton(rel, text)
            if not skel:
                continue
            blk = f"### `{rel}` (AST 骨架，{len(text.splitlines())} 行)\n```text\n{skel[:2500]}\n```"
            if not _append_block(blk):
                break

    return "\n\n".join(blocks)


def _should_use_inline_plan(
    profile: str,
    tier: str,
    requirement: str,
    discovered_files: list[str],
    inline_plan_mode: str = "auto",
) -> tuple[bool, str]:
    mode = (inline_plan_mode or "off").strip().lower()
    if mode == "off":
        return False, "inline_plan_off"
    if mode == "force":
        return True, "inline_plan_forced"
    if profile != "lean":
        return False, "non_lean_profile"
    if _HIGH_RISK_REQ_RE.search(requirement or ""):
        return False, "lean_high_risk_require_plan"
    if tier == "S":
        return True, "lean_tier_s_inline"
    if tier == "M":
        has_numbered_spec = bool(re.search(r"(?:^|\n)\s*(?:\d+[.)、]|-\s+\*\*)", requirement or ""))
        if len(discovered_files) >= 1 or (len(requirement or "") >= 300 and has_numbered_spec):
            return True, f"lean_tier_m_clear_spec(files={len(discovered_files)})"
        return False, "lean_tier_m_ambiguous_light_plan"
    return False, "lean_tier_l_light_plan"


TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:test|tests|__tests__|spec|specs)/|"
    r"(?:Test|Tests|Spec|IT)\.(?:java|kt|scala|cs)$|"
    r"(?:_test\.go|\.test\.[jt]sx?|\.spec\.[jt]sx?)$|"
    r"(?:^|/)test_[^/]+\.py$|"
    r"(?:^|/)[^/]+_test\.py$",
    flags=re.IGNORECASE,
)


DOC_PATH_EXTENSIONS = (".md", ".markdown", ".mdx", ".txt", ".rst", ".adoc", ".asciidoc")


def _is_test_path(rel_path: str) -> bool:
    return bool(TEST_PATH_RE.search(rel_path.replace("\\", "/")))


def _is_doc_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").strip().lower()
    return norm.endswith(DOC_PATH_EXTENSIONS)


def _is_prod_code_path(rel_path: str) -> bool:
    return (not _is_test_path(rel_path)) and (not _is_doc_path(rel_path))


def _split_unified_diff_by_file(diff_text: str, kind_label: str) -> list[dict]:
    """Split a unified `git diff` into per-file sections with prod/test classification."""
    sections: list[dict] = []
    if not diff_text or not diff_text.strip():
        return sections
    chunks = re.split(r"(?m)^(?=diff --git )", diff_text.strip())
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        first_line = chunk.splitlines()[0]
        m = re.match(r"^diff --git a/(.+?) b/(.+)$", first_line)
        rel = m.group(2).strip('"') if m else "unknown"
        tagged = f"### {kind_label}: {rel}\n{chunk}"
        sections.append({
            "path": rel,
            "is_test": _is_test_path(rel),
            "kind": kind_label,
            "text": tagged,
            "bytes": len(tagged.encode("utf-8")),
        })
    return sections


def _summarize_large_new_file_outline(rel: str, text: str, max_symbols: int = 40, max_chars: int = 1800) -> str:
    """0-Token compact structural outline for large untracked files (> new_file_inline_max_chars)."""
    lines = text.splitlines()
    items: list[str] = []
    if rel.lower().endswith(".py"):
        try:
            tree = ast.parse(text, filename=rel)
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
                    items.append(f"- L{node.lineno}-L{end_ln} class `{node.name}`")
                    for sub in node.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            s_end = getattr(sub, "end_lineno", sub.lineno) or sub.lineno
                            kind = "async def" if isinstance(sub, ast.AsyncFunctionDef) else "def"
                            items.append(f"  - L{sub.lineno}-L{s_end} {kind} `{node.name}.{sub.name}`")
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
                    kind = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                    items.append(f"- L{node.lineno}-L{end_ln} {kind} `{node.name}`")
        except SyntaxError:
            items = []
    if not items:
        decl_re = re.compile(
            r"^\s*(?:export\s+)?(?:default\s+)?(?:public|private|protected|internal|static|async|override|final|abstract|\s)*"
            r"(?:class|interface|type|enum|struct|trait|function|func|fn|def|async\s+def)\s+([A-Za-z_][A-Za-z0-9_]*)"
        )
        for idx, line in enumerate(lines, start=1):
            m = decl_re.match(line)
            if m:
                items.append(f"- L{idx} `{line.strip()[:100]}`")
    if not items:
        preview = "\n".join(f"{ln:4d} | {lines[ln - 1]}" for ln in range(1, min(len(lines), 16) + 1))
        return f"（未解析到顶层符号，首 {min(len(lines), 16)} 行预览）\n```text\n{preview}\n```"
    kept = items[:max_symbols]
    if len(items) > max_symbols:
        kept.append(f"- ... (+{len(items) - max_symbols} more symbols)")
    out = "\n".join(kept)
    if len(out) > max_chars:
        out = out[:max_chars] + "\n- ... [outline truncated]"
    return out


_HUNK_HEADER_RE = re.compile(r"^@@\s+-\d+(?:,\d+)?\s+\+(\d+)(?:,(\d+))?\s+@@")
_GENERIC_FUNC_HEADER_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:public|private|protected|internal|static|async|override|final|abstract|virtual|inline|\s)*"
    r"(?:(?:function|func|fn|def)\s+[A-Za-z_][A-Za-z0-9_]*|(?:[A-Za-z_][A-Za-z0-9_<>,\[\]\s\.\*?]*\s+)?[A-Za-z_][A-Za-z0-9_]*\s*\([^;]*\)\s*(?:->\s*[^\s{]+)?\s*\{)"
)


def _extract_modified_function_context(
    ws: Path,
    diff_bundle: dict,
    max_file_chars: int = 6000,
    max_total_chars: int = 16000,
    max_func_lines: int = 140,
) -> str:
    """0-Token enclosing function/method body extraction for modified production files beyond -U6 visibility."""
    if max_total_chars <= 0 or max_file_chars <= 0:
        return ""
    ws_root = ws.resolve()
    entries = list((diff_bundle or {}).get("file_patches") or [])
    if not entries:
        return ""

    touched_by_file: dict[str, set[int]] = {}
    visible_by_file: dict[str, list[tuple[int, int]]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("kind") not in ("Staged Diff (-U6)", "Unstaged Diff (-U6)"):
            continue
        rel = str(entry.get("path") or "").strip().replace("\\", "/")
        if not rel or not _is_prod_code_path(rel) or _is_secret_file_path(rel):
            continue
        diff_text = str(entry.get("text") or "")
        if not diff_text:
            continue
        cur_new = 0
        in_hunk = False
        for line in diff_text.splitlines():
            hm = _HUNK_HEADER_RE.match(line)
            if hm:
                h_start = int(hm.group(1))
                h_count = int(hm.group(2)) if hm.group(2) is not None else 1
                cur_new = h_start
                in_hunk = True
                if h_count > 0:
                    visible_by_file.setdefault(rel, []).append((h_start, h_start + h_count - 1))
                continue
            if not in_hunk:
                continue
            if line.startswith("+++ ") or line.startswith("--- ") or line.startswith("diff --git "):
                in_hunk = False
                continue
            if line.startswith("+"):
                touched_by_file.setdefault(rel, set()).add(max(1, cur_new))
                cur_new += 1
            elif line.startswith("-"):
                touched_by_file.setdefault(rel, set()).add(max(1, cur_new))
            elif line.startswith(" "):
                cur_new += 1
            elif line.startswith("\\"):
                continue

    if not touched_by_file:
        return ""

    def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
        if not spans:
            return []
        ordered = sorted(spans)
        merged = [ordered[0]]
        for s, e in ordered[1:]:
            if s <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
            else:
                merged.append((s, e))
        return merged

    def _is_fully_visible(span: tuple[int, int], vis_merged: list[tuple[int, int]]) -> bool:
        s, e = span
        return any(vs <= s and e <= ve for vs, ve in vis_merged)

    intervals_by_file: dict[str, list[tuple[int, int]]] = {}
    for rel in sorted(touched_by_file.keys()):
        cand = ws_root / rel
        if not cand.is_file():
            continue
        try:
            resolved = cand.resolve()
            resolved_rel = resolved.relative_to(ws_root).as_posix()
        except Exception:
            continue
        if _is_secret_file_path(resolved_rel):
            continue
        try:
            raw_bytes = resolved.read_bytes()
            if b"\x00" in raw_bytes[:1024]:
                continue
            src = raw_bytes.decode("utf-8", errors="replace")
        except Exception:
            continue
        src_lines = src.splitlines()
        total_lines = len(src_lines)
        if total_lines == 0:
            continue
        vis_merged = _merge_spans(visible_by_file.get(rel) or [])
        touched_lines = sorted(ln for ln in touched_by_file[rel] if 1 <= ln <= total_lines)
        if not touched_lines:
            continue

        func_spans: list[tuple[int, int]] = []
        if resolved_rel.lower().endswith(".py"):
            try:
                tree = ast.parse(src, filename=resolved_rel)
                fn_nodes: list[tuple[int, int]] = []
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        start_ln = node.lineno
                        if getattr(node, "decorator_list", None):
                            dec_lines = [getattr(d, "lineno", start_ln) for d in node.decorator_list]
                            start_ln = min([start_ln, *dec_lines])
                        end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
                        if end_ln >= start_ln:
                            fn_nodes.append((start_ln, end_ln))
                grouped_touched: dict[tuple[int, int], list[int]] = {}
                for tln in touched_lines:
                    enclosing = [sp for sp in fn_nodes if sp[0] <= tln <= sp[1]]
                    if not enclosing:
                        continue
                    # Pick innermost enclosing function/method (never whole 600-line class)
                    best = min(enclosing, key=lambda sp: (sp[1] - sp[0], -sp[0]))
                    grouped_touched.setdefault(best, []).append(tln)
                for (fs, fe), tlist in sorted(grouped_touched.items()):
                    if fe - fs + 1 > max_func_lines:
                        # Cluster widely separated edits inside giant functions instead of dropping trailing edits
                        sorted_t = sorted(set(tlist))
                        clusters: list[list[int]] = [[sorted_t[0]]]
                        for tln in sorted_t[1:]:
                            if tln - clusters[-1][0] <= max_func_lines // 2:
                                clusters[-1].append(tln)
                            else:
                                clusters.append([tln])
                        # Always include function signature header if first cluster doesn't cover it
                        per_cluster_budget = max(30, max_func_lines // max(1, len(clusters)))
                        hdr_end = min(fe, fs + 2)
                        if clusters[0][0] - fs > per_cluster_budget // 2 and not _is_fully_visible((fs, hdr_end), vis_merged):
                            func_spans.append((fs, hdr_end))
                        for cl in clusters:
                            half = max(12, (per_cluster_budget - (cl[-1] - cl[0] + 1)) // 2)
                            cs = max(fs, cl[0] - half)
                            ce = min(fe, cl[-1] + half)
                            if ce - cs + 1 > per_cluster_budget:
                                ce = min(fe, cs + per_cluster_budget - 1)
                            if not _is_fully_visible((cs, ce), vis_merged):
                                func_spans.append((cs, ce))
                    else:
                        span = (fs, fe)
                        if not _is_fully_visible(span, vis_merged):
                            func_spans.append(span)
            except SyntaxError:
                func_spans = []
        else:
            # Lightweight brace-language enclosing function scan (JS/TS/Java/Go/Rust/C/C++/etc.)
            covered_until = 0
            for tln in touched_lines:
                if tln <= covered_until:
                    continue
                header_ln = None
                for probe in range(tln, max(0, tln - 60), -1):
                    line_txt = src_lines[probe - 1]
                    if _GENERIC_FUNC_HEADER_RE.match(line_txt) and not re.match(r"^\s*(?:if|for|while|switch|catch|else)\b", line_txt):
                        header_ln = probe
                        break
                if header_ln is None:
                    continue
                depth = 0
                seen_open = False
                max_probe_end = min(total_lines, header_ln + max_func_lines - 1)
                end_ln = max_probe_end
                for probe in range(header_ln, max_probe_end + 1):
                    ltxt = src_lines[probe - 1]
                    if "{" in ltxt:
                        seen_open = True
                    depth += ltxt.count("{") - ltxt.count("}")
                    if seen_open and depth <= 0:
                        end_ln = probe
                        break
                if end_ln >= tln:
                    covered_until = max(covered_until, end_ln)
                    if not _is_fully_visible((header_ln, end_ln), vis_merged):
                        func_spans.append((header_ln, end_ln))

        if func_spans:
            intervals_by_file[resolved_rel] = _merge_spans(func_spans)

    if not intervals_by_file:
        return ""
    return _render_source_excerpts(
        ws_root,
        intervals_by_file,
        context_lines=0,
        max_file_chars=max_file_chars,
        max_total_chars=max_total_chars,
        truncate_label="prod-func-context",
        prod_first=True,
        include_omitted_manifest=False,
    )


def _merge_line_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    ordered = sorted(spans)
    merged = [ordered[0]]
    for s, e in ordered[1:]:
        if s <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _is_span_covered(span: tuple[int, int], vis_merged: list[tuple[int, int]]) -> bool:
    s, e = span
    return any(vs <= s and e <= ve for vs, ve in vis_merged)


_RENDERED_EXCERPT_HDR_RE = re.compile(
    r"^###\s+`([^`]+)`\s+\(L(\d+)-L(\d+)(\s+·\s+COMPLETE)?\)",
    re.MULTILINE,
)


def _extract_rendered_excerpt_spans(rendered_text: str) -> tuple[dict[str, list[tuple[int, int]]], set[str]]:
    """Parse ``### `path` (Ls-Le[ · COMPLETE])`` headers emitted by ``_render_source_excerpts``."""
    spans: dict[str, list[tuple[int, int]]] = {}
    complete_files: set[str] = set()
    if not rendered_text:
        return spans, complete_files
    for m in _RENDERED_EXCERPT_HDR_RE.finditer(rendered_text):
        rel = m.group(1).strip().replace("\\", "/")
        s_ln, e_ln = int(m.group(2)), int(m.group(3))
        if s_ln <= e_ln:
            spans.setdefault(rel, []).append((s_ln, e_ln))
        if m.group(4):
            complete_files.add(rel)
    return {k: _merge_line_spans(v) for k, v in spans.items()}, complete_files


def _collect_diff_touched_and_visible(
    diff_bundle: dict,
    *,
    prod_only: bool = True,
) -> tuple[dict[str, set[int]], dict[str, list[tuple[int, int]]]]:
    """Collect touched line numbers and already-visible line spans per file from ``diff_bundle``."""
    touched_by_file: dict[str, set[int]] = {}
    visible_by_file: dict[str, list[tuple[int, int]]] = {}
    for entry in list((diff_bundle or {}).get("file_patches") or []):
        if not isinstance(entry, dict):
            continue
        rel = str(entry.get("path") or "").strip().replace("\\", "/")
        if not rel or _is_secret_file_path(rel):
            continue
        if prod_only and not _is_prod_code_path(rel):
            continue
        kind = str(entry.get("kind") or "")
        if kind in ("Staged Diff (-U6)", "Unstaged Diff (-U6)"):
            diff_text = str(entry.get("text") or "")
            if not diff_text:
                continue
            cur_new = 0
            in_hunk = False
            for line in diff_text.splitlines():
                hm = _HUNK_HEADER_RE.match(line)
                if hm:
                    h_start = int(hm.group(1))
                    h_count = int(hm.group(2)) if hm.group(2) is not None else 1
                    cur_new = h_start
                    in_hunk = True
                    if h_count > 0:
                        visible_by_file.setdefault(rel, []).append((h_start, h_start + h_count - 1))
                    continue
                if not in_hunk:
                    continue
                if line.startswith("+++ ") or line.startswith("--- ") or line.startswith("diff --git "):
                    in_hunk = False
                    continue
                if line.startswith("+"):
                    touched_by_file.setdefault(rel, set()).add(max(1, cur_new))
                    cur_new += 1
                elif line.startswith("-"):
                    touched_by_file.setdefault(rel, set()).add(max(1, cur_new))
                elif line.startswith(" "):
                    cur_new += 1
        elif kind == "New Untracked File":
            raw_text = str(entry.get("text") or "")
            # Strip synthetic "### New Untracked File: ..." header line
            body_lines = raw_text.splitlines()[1:] if raw_text.startswith("### New Untracked File:") else raw_text.splitlines()
            n_lines = len(body_lines)
            if n_lines > 0:
                touched_by_file.setdefault(rel, set()).update(range(1, n_lines + 1))
                if entry.get("complete_inlined"):
                    visible_by_file.setdefault(rel, []).append((1, n_lines))
    return touched_by_file, {k: _merge_line_spans(v) for k, v in visible_by_file.items()}


def _resolve_py_module_path(
    ws_root: Path,
    importer_rel: str,
    module: str | None,
    level: int = 0,
) -> str | None:
    """Resolve an intra-repo Python import target to a safe workspace-relative path."""
    mod_parts = [p for p in (module or "").split(".") if p]
    candidates: list[Path] = []
    if level > 0:
        base = (ws_root / importer_rel).parent
        for _ in range(level - 1):
            base = base.parent
        target_base = base.joinpath(*mod_parts) if mod_parts else base
        candidates.extend([target_base.with_suffix(".py"), target_base / "__init__.py"])
    else:
        if not mod_parts:
            return None
        roots = [ws_root, ws_root / "src"]
        # Also probe ancestor directories of importer_rel (e.g. monorepo/packages/x/src)
        imp_parent = (ws_root / importer_rel).parent
        for anc in [imp_parent, *imp_parent.parents]:
            try:
                anc.resolve().relative_to(ws_root)
            except Exception:
                break
            if anc not in roots:
                roots.append(anc)
        for root in roots:
            target_base = root.joinpath(*mod_parts)
            candidates.append(target_base.with_suffix(".py"))
            candidates.append(target_base / "__init__.py")

    for cand in candidates:
        try:
            if not cand.is_file():
                continue
            resolved = cand.resolve()
            rel = resolved.relative_to(ws_root).as_posix()
        except Exception:
            continue
        if _is_secret_file_path(rel):
            continue
        return rel
    return None


def _parse_py_file_cached(
    ws_root: Path,
    rel: str,
    cache: dict[str, tuple[list[str], ast.Module] | None],
) -> tuple[list[str], ast.Module] | None:
    if rel in cache:
        return cache[rel]
    if not rel.lower().endswith(".py") or _is_secret_file_path(rel):
        cache[rel] = None
        return None
    try:
        cand = (ws_root / rel).resolve()
        cand.relative_to(ws_root)
        if not cand.is_file():
            cache[rel] = None
            return None
        raw = cand.read_bytes()
        if b"\x00" in raw[:1024]:
            cache[rel] = None
            return None
        src = raw.decode("utf-8", errors="replace")
        tree = ast.parse(src, filename=rel)
        res = (src.splitlines(), tree)
        cache[rel] = res
        return res
    except Exception:
        cache[rel] = None
        return None


def _extract_py_annotation_name(ann: ast.AST | None) -> str | None:
    """Extract primary class/type identifier from a Python type annotation AST."""
    if ann is None:
        return None
    if isinstance(ann, ast.Name):
        return ann.id
    if isinstance(ann, ast.Attribute):
        return ann.attr
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        raw = ann.value.strip()
        if not raw:
            return None
        try:
            parsed = ast.parse(raw, mode="eval").body
            return _extract_py_annotation_name(parsed)
        except SyntaxError:
            m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", raw)
            return m.group(1) if m else None
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        left = _extract_py_annotation_name(ann.left)
        if left and left != "None":
            return left
        return _extract_py_annotation_name(ann.right)
    if isinstance(ann, ast.Subscript):
        base = _extract_py_annotation_name(ann.value)
        if base in ("Optional", "Union", "Annotated"):
            sl = ann.slice
            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            for elt in elts:
                nm = _extract_py_annotation_name(elt)
                if nm and nm != "None":
                    return nm
        return base
    return None


def _py_node_span(node: ast.AST, max_lines: int = 60) -> tuple[int, int]:
    start_ln = int(getattr(node, "lineno", 1) or 1)
    decs = getattr(node, "decorator_list", None) or []
    if decs:
        start_ln = min([start_ln, *(int(getattr(d, "lineno", start_ln) or start_ln) for d in decs)])
    end_ln = int(getattr(node, "end_lineno", start_ln) or start_ln)
    if max_lines > 0 and (end_ln - start_ln + 1) > max_lines:
        end_ln = start_ln + max_lines - 1
    return start_ln, max(start_ln, end_ln)


def _is_py_abstract_or_stub_method(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in fn.decorator_list or []:
        nm = _extract_py_annotation_name(dec)
        if nm and "abstractmethod" in nm:
            return True
    stmts = list(fn.body or [])
    if stmts and isinstance(stmts[0], ast.Expr) and isinstance(stmts[0].value, ast.Constant) and isinstance(stmts[0].value.value, str):
        stmts = stmts[1:]
    if not stmts:
        return True
    if len(stmts) == 1:
        st = stmts[0]
        if isinstance(st, ast.Pass):
            return True
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant) and st.value.value is Ellipsis:
            return True
        if isinstance(st, ast.Raise):
            exc = st.exc
            if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
                return True
            if isinstance(exc, ast.Call) and isinstance(exc.func, ast.Name) and exc.func.id == "NotImplementedError":
                return True
    return False


def _find_py_symbol_spans(
    tree: ast.Module,
    symbol_name: str,
    *,
    attr_name: str | None = None,
    max_lines: int = 60,
    skip_trivial_classes: bool = True,
) -> list[tuple[int, int]]:
    """Locate span(s) of a Python function/class or Class.method (with ABC -> concrete subclass penetration)."""
    spans: list[tuple[int, int]] = []
    top_classes: dict[str, ast.ClassDef] = {}
    top_funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            top_classes[node.name] = node
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            top_funcs[node.name] = node

    if attr_name is None:
        if symbol_name in top_funcs:
            spans.append(_py_node_span(top_funcs[symbol_name], max_lines=max_lines))
            return spans
        cls = top_classes.get(symbol_name)
        if cls is not None:
            methods = [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            if skip_trivial_classes and not methods:
                return []
            init_fn = next((m for m in methods if m.name == "__init__"), None)
            cls_s, cls_e = _py_node_span(cls, max_lines=0)
            if (cls_e - cls_s + 1) <= max_lines:
                spans.append((cls_s, cls_e))
            elif init_fn is not None:
                spans.append(_py_node_span(init_fn, max_lines=max_lines))
            else:
                spans.append(_py_node_span(cls, max_lines=max_lines))
        return spans

    cls = top_classes.get(symbol_name)
    if cls is None:
        return []
    method_node = next(
        (n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == attr_name),
        None,
    )
    if method_node is None:
        # Check same-file base classes
        for base in cls.bases:
            bn = _extract_py_annotation_name(base)
            if bn and bn in top_classes:
                method_node = next(
                    (n for n in top_classes[bn].body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == attr_name),
                    None,
                )
                if method_node is not None:
                    break
    if method_node is None:
        return []

    spans.append(_py_node_span(method_node, max_lines=max_lines))
    if _is_py_abstract_or_stub_method(method_node):
        # Penetrate ABC / stub to first concrete subclass in the same file so Reviewer sees real locking/flush semantics
        concrete_candidates: list[tuple[int, ast.FunctionDef | ast.AsyncFunctionDef]] = []
        for other in tree.body:
            if not isinstance(other, ast.ClassDef) or other.name == symbol_name:
                continue
            inherits = any(_extract_py_annotation_name(b) == symbol_name for b in other.bases)
            for item in other.body:
                if (
                    isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and item.name == attr_name
                    and not _is_py_abstract_or_stub_method(item)
                ):
                    concrete_candidates.append((0 if inherits else 1, item))
                    break
        if concrete_candidates:
            concrete_candidates.sort(key=lambda pair: (pair[0], pair[1].lineno))
            spans.append(_py_node_span(concrete_candidates[0][1], max_lines=min(45, max_lines)))
    return spans


def _extract_callee_contract_context(
    ws: Path,
    diff_bundle: dict,
    *,
    already_visible_by_file: dict[str, list[tuple[int, int]]] | None = None,
    max_file_chars: int = 3500,
    max_total_chars: int = 8000,
    max_callee_lines: int = 60,
) -> tuple[str, list[str]]:
    """0-Token AST extraction of intra-repo callee contracts referenced by modified/added production Python code.

    Returns ``(rendered_markdown, injected_headers)`` with strict deduplication against spans already
    visible in the ``-U6`` diff, ``COMPLETE`` new files, or ``_extract_modified_function_context``.
    Non-Python files and syntax errors degrade cleanly to ``("", [])``.
    """
    if max_total_chars <= 0 or max_file_chars <= 0:
        return "", []
    ws_root = ws.resolve()
    touched_by_file, diff_visible = _collect_diff_touched_and_visible(diff_bundle, prod_only=True)
    if not touched_by_file:
        return "", []

    vis_merged_by_file: dict[str, list[tuple[int, int]]] = {}
    for rel, spans in diff_visible.items():
        vis_merged_by_file.setdefault(rel, []).extend(spans)
    for rel, spans in (already_visible_by_file or {}).items():
        vis_merged_by_file.setdefault(rel, []).extend(spans)
    vis_merged_by_file = {k: _merge_line_spans(v) for k, v in vis_merged_by_file.items()}

    ast_cache: dict[str, tuple[list[str], ast.Module] | None] = {}
    # Candidate entries: (priority, target_rel, symbol_name, attr_name)
    candidates: list[tuple[int, str, str, str | None]] = []
    seen_targets: set[tuple[str, str, str | None]] = set()

    def _add_candidate(priority: int, target_rel: str, sym: str, attr: str | None) -> None:
        if not target_rel or _is_secret_file_path(target_rel) or not _is_prod_code_path(target_rel):
            return
        key = (target_rel, sym, attr)
        if key not in seen_targets:
            seen_targets.add(key)
            candidates.append((priority, target_rel, sym, attr))

    for rel in sorted(touched_by_file.keys()):
        if not rel.lower().endswith(".py"):
            continue
        parsed = _parse_py_file_cached(ws_root, rel, ast_cache)
        if parsed is None:
            continue
        _lines, tree = parsed
        t_lines = touched_by_file[rel]

        # Build local import map: alias -> (target_rel, original_symbol_or_None)
        import_map: dict[str, tuple[str, str | None]] = {}
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    tgt = _resolve_py_module_path(ws_root, rel, alias.name, 0)
                    if tgt:
                        local_name = alias.asname or alias.name.split(".")[0]
                        import_map[local_name] = (tgt, None)
            elif isinstance(node, ast.ImportFrom):
                base_mod = node.module or ""
                lvl = int(node.level or 0)
                base_tgt = _resolve_py_module_path(ws_root, rel, base_mod, lvl) if (base_mod or lvl > 0) else None
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    local_name = alias.asname or alias.name
                    sub_mod = f"{base_mod}.{alias.name}" if base_mod else alias.name
                    sub_tgt = _resolve_py_module_path(ws_root, rel, sub_mod, lvl)
                    if base_tgt and not (sub_tgt and sub_tgt != base_tgt and base_tgt.endswith("/__init__.py")):
                        import_map[local_name] = (base_tgt, alias.name)
                    elif sub_tgt:
                        import_map[local_name] = (sub_tgt, None)
                    elif base_tgt:
                        import_map[local_name] = (base_tgt, alias.name)

        top_funcs = {
            n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        top_classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}

        def _extract_class_attr_types(cls_node: ast.ClassDef) -> dict[str, str]:
            attr_types: dict[str, str] = {}
            for item in cls_node.body:
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    tn = _extract_py_annotation_name(item.annotation)
                    if tn:
                        attr_types[item.target.id] = tn
            init_fn = next(
                (n for n in cls_node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "__init__"),
                None,
            )
            if init_fn is not None:
                param_types: dict[str, str] = {}
                all_args = [*init_fn.args.posonlyargs, *init_fn.args.args, *init_fn.args.kwonlyargs]
                for arg in all_args:
                    tn = _extract_py_annotation_name(arg.annotation)
                    if tn:
                        param_types[arg.arg] = tn
                for sub in ast.walk(init_fn):
                    if isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Attribute):
                        if isinstance(sub.target.value, ast.Name) and sub.target.value.id == "self":
                            tn = _extract_py_annotation_name(sub.annotation)
                            if tn:
                                attr_types[sub.target.attr] = tn
                    elif isinstance(sub, ast.Assign):
                        val_type: str | None = None
                        if isinstance(sub.value, ast.Name) and sub.value.id in param_types:
                            val_type = param_types[sub.value.id]
                        elif isinstance(sub.value, ast.Call):
                            val_type = _extract_py_annotation_name(sub.value.func)
                        if val_type:
                            for tgt_node in sub.targets:
                                if (
                                    isinstance(tgt_node, ast.Attribute)
                                    and isinstance(tgt_node.value, ast.Name)
                                    and tgt_node.value.id == "self"
                                ):
                                    attr_types[tgt_node.attr] = val_type
            return attr_types

        def _scan_calls_in_node(
            scan_node: ast.AST,
            enclosing_cls: ast.ClassDef | None,
            cls_attr_types: dict[str, str],
        ) -> None:
            for sub in ast.walk(scan_node):
                if not isinstance(sub, ast.Call):
                    continue
                fn = sub.func
                # Case 1: self.<attr>.<method>(...)
                if (
                    isinstance(fn, ast.Attribute)
                    and isinstance(fn.value, ast.Attribute)
                    and isinstance(fn.value.value, ast.Name)
                    and fn.value.value.id == "self"
                ):
                    attr_name = fn.value.attr
                    method_name = fn.attr
                    cls_name = cls_attr_types.get(attr_name)
                    if cls_name:
                        if cls_name in import_map:
                            tgt_rel, orig_sym = import_map[cls_name]
                            _add_candidate(0, tgt_rel, orig_sym or cls_name, method_name)
                        elif cls_name in top_classes:
                            _add_candidate(1, rel, cls_name, method_name)
                    continue
                # Case 2: self.<method>(...)
                if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id == "self":
                    if enclosing_cls is not None:
                        _add_candidate(1, rel, enclosing_cls.name, fn.attr)
                    continue
                # Case 3: ImportedFunc(...) or same-file helper(...)
                if isinstance(fn, ast.Name):
                    if fn.id in import_map:
                        tgt_rel, orig_sym = import_map[fn.id]
                        if orig_sym:
                            _add_candidate(0, tgt_rel, orig_sym, None)
                    elif fn.id in top_funcs:
                        _add_candidate(2, rel, fn.id, None)
                    continue
                # Case 4: ImportedCls.method(...) or ImportedMod.func(...)
                if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id in import_map:
                    tgt_rel, orig_sym = import_map[fn.value.id]
                    if orig_sym is None:
                        _add_candidate(0, tgt_rel, fn.attr, None)
                    else:
                        _add_candidate(0, tgt_rel, orig_sym, fn.attr)

        for node in tree.body:
            ns_ln = int(getattr(node, "lineno", 0) or 0)
            ne_ln = int(getattr(node, "end_lineno", ns_ln) or ns_ln)
            if not any(ns_ln <= ln <= ne_ln for ln in t_lines):
                continue
            if isinstance(node, ast.ClassDef):
                attr_types = _extract_class_attr_types(node)
                for item in node.body:
                    is_ln = int(getattr(item, "lineno", 0) or 0)
                    ie_ln = int(getattr(item, "end_lineno", is_ln) or is_ln)
                    if any(is_ln <= ln <= ie_ln for ln in t_lines):
                        _scan_calls_in_node(item, node, attr_types)
            else:
                _scan_calls_in_node(node, None, {})

    if not candidates:
        return "", []

    # Resolve AST spans in strict priority order, filtering spans already visible in diff/func_ctx
    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3] or ""))
    intervals_by_file: dict[str, list[tuple[int, int]]] = {}
    est_total = 0
    for _prio, target_rel, sym, attr in candidates:
        if est_total >= max_total_chars + 1500:
            break
        parsed = _parse_py_file_cached(ws_root, target_rel, ast_cache)
        if parsed is None:
            continue
        src_lines, tree = parsed
        sym_spans = _find_py_symbol_spans(tree, sym, attr_name=attr, max_lines=max_callee_lines)
        vis_merged = vis_merged_by_file.get(target_rel) or []
        for sp in sym_spans:
            if _is_span_covered(sp, vis_merged):
                continue
            existing_file_spans = _merge_line_spans(intervals_by_file.get(target_rel) or [])
            if _is_span_covered(sp, existing_file_spans):
                continue
            intervals_by_file.setdefault(target_rel, []).append(sp)
            span_chars = sum(len(src_lines[i - 1]) + 8 for i in range(sp[0], min(sp[1], len(src_lines)) + 1)) + 64
            est_total += span_chars

    if not intervals_by_file:
        return "", []

    rendered = _render_source_excerpts(
        ws_root,
        intervals_by_file,
        context_lines=0,
        max_file_chars=max_file_chars,
        max_total_chars=max_total_chars,
        truncate_label="callee-contract",
        prod_first=True,
        include_omitted_manifest=False,
    )
    if not rendered:
        return "", []
    headers = [
        f"{m.group(1)} (L{m.group(2)}-L{m.group(3)})"
        for m in _RENDERED_EXCERPT_HDR_RE.finditer(rendered)
    ]
    return rendered, headers


_TEST_ASSERT_LINE_RE = re.compile(
    r"\b(?:assert|self\.assert\w+|expect\s*\(|pytest\.raises|assertRaises)\b"
)
_TEST_WEAKEN_RE = re.compile(
    r"(?:@(?:unittest\.)?skip\b|skipTest\s*\(|pytest\.mark\.(?:skip|skipif|xfail)\b|"
    r"\btime\.sleep\s*\(|\basyncio\.sleep\s*\(|\.(?:skip|only)\s*\(|\bx(?:it|describe|test)\s*\(|"
    r"@Disabled\b|@Ignore\b)"
)
_NON_PY_TEST_DECL_RE = re.compile(
    r"^\s*(?:(?:async\s+)?(?:it|test|describe)\s*\(\s*['\"`]([^'\"`]+)['\"`]|"
    r"func\s+(Test[A-Za-z0-9_]+)\s*\(|"
    r"(?:public\s+|private\s+)?void\s+(test[A-Za-z0-9_]+)\s*\()"
)
_TEST_IGNORED_CALLS = frozenset({
    "len", "str", "int", "float", "bool", "dict", "list", "set", "tuple", "range", "enumerate",
    "sorted", "min", "max", "sum", "any", "all", "isinstance", "issubclass", "type", "print",
    "Path", "TemporaryDirectory", "MagicMock", "Mock", "patch", "loads", "dumps",
})


def _summarize_test_diff_entry(
    ws: Path,
    entry: dict,
    patch_rel: str,
    *,
    threshold_bytes: int = 6000,
) -> str | None:
    """0-Token structured digest for large passing test diffs with strict anti-weakening circuit breakers.

    Returns ``None`` (caller falls back to verbatim raw diff) whenever test weakening,
    net assertion deletion, skip/sleep insertion, or parse failure is detected.
    """
    if not isinstance(entry, dict) or not entry.get("is_test"):
        return None
    rel = str(entry.get("path") or "").strip().replace("\\", "/")
    if not rel or _is_secret_file_path(rel):
        return None
    raw_diff = str(entry.get("text") or "")
    if not raw_diff:
        return None
    kind = str(entry.get("kind") or "")
    is_new_file = kind == "New Untracked File"

    added_lines = 0
    removed_lines = 0
    added_asserts = 0
    removed_asserts = 0
    touched_new_lines: set[int] = set()
    added_body_lines: list[str] = []

    if is_new_file:
        body_lines = raw_diff.splitlines()[1:] if raw_diff.startswith("### New Untracked File:") else raw_diff.splitlines()
        added_lines = len(body_lines)
        for idx, ltxt in enumerate(body_lines, start=1):
            touched_new_lines.add(idx)
            added_body_lines.append(ltxt)
            if _TEST_ASSERT_LINE_RE.search(ltxt):
                added_asserts += 1
            if _TEST_WEAKEN_RE.search(ltxt):
                return None
    else:
        cur_new = 0
        in_hunk = False
        for line in raw_diff.splitlines():
            hm = _HUNK_HEADER_RE.match(line)
            if hm:
                cur_new = int(hm.group(1))
                in_hunk = True
                continue
            if not in_hunk:
                continue
            if line.startswith("+++ ") or line.startswith("--- ") or line.startswith("diff --git "):
                in_hunk = False
                continue
            if line.startswith("+"):
                added_lines += 1
                code_ln = line[1:]
                touched_new_lines.add(max(1, cur_new))
                added_body_lines.append(code_ln)
                if _TEST_ASSERT_LINE_RE.search(code_ln):
                    added_asserts += 1
                if _TEST_WEAKEN_RE.search(code_ln):
                    return None
                cur_new += 1
            elif line.startswith("-"):
                removed_lines += 1
                code_ln = line[1:]
                touched_new_lines.add(max(1, cur_new))
                if _TEST_ASSERT_LINE_RE.search(code_ln):
                    removed_asserts += 1
            elif line.startswith(" "):
                cur_new += 1

    # Circuit breaker: never compress when net assertions decreased
    if removed_asserts > added_asserts:
        return None

    raw_bytes = int(entry.get("prompt_bytes") or entry.get("bytes") or len(raw_diff.encode("utf-8")))
    bullets: list[str] = []
    ws_root = ws.resolve()
    fpath = ws_root / rel

    if rel.lower().endswith(".py") and fpath.is_file():
        try:
            resolved = fpath.resolve()
            resolved.relative_to(ws_root)
            src = resolved.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src, filename=rel)
        except Exception:
            return None

        fn_entries: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_entries.append((node.name, node))
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        fn_entries.append((f"{node.name}.{item.name}", item))

        for label, fn in fn_entries:
            fs, fe = _py_node_span(fn, max_lines=0)
            hit_count = sum(1 for ln in touched_new_lines if fs <= ln <= fe)
            if hit_count == 0:
                continue
            raises: list[str] = []
            calls: list[str] = []
            assert_cnt = 0
            for sub in ast.walk(fn):
                if isinstance(sub, ast.Assert):
                    assert_cnt += 1
                elif isinstance(sub, ast.Call):
                    cf = sub.func
                    cname = cf.attr if isinstance(cf, ast.Attribute) else (cf.id if isinstance(cf, ast.Name) else "")
                    if not cname:
                        continue
                    if cname in ("assertRaises", "assertRaisesRegex", "raises"):
                        assert_cnt += 1
                        if sub.args:
                            exc_nm = _extract_py_annotation_name(sub.args[0])
                            if exc_nm and exc_nm not in raises:
                                raises.append(exc_nm)
                    elif cname.startswith("assert"):
                        assert_cnt += 1
                    elif cname not in _TEST_IGNORED_CALLS and not cname.startswith("_") and cname not in calls:
                        calls.append(cname)
            parts = [f"- `{label}` (L{fs}-L{fe}, touched~{hit_count}L)", f"asserts={assert_cnt}"]
            if raises:
                parts.append(f"raises=[{', '.join(raises[:8])}]")
            if calls:
                parts.append(f"calls=[{', '.join(calls[:8])}]")
            bullets.append(" | ".join(parts))
    else:
        seen_names: set[str] = set()
        for ltxt in added_body_lines:
            m = _NON_PY_TEST_DECL_RE.match(ltxt)
            if m:
                nm = next((g for g in m.groups() if g), "")
                if nm and nm not in seen_names:
                    seen_names.add(nm)
                    bullets.append(f"- `{nm}`")

    if not bullets:
        return None

    header = (
        f"### Test Diff Summary: {rel} (+{added_lines}/-{removed_lines} lines, raw={raw_bytes}B > 预算 {threshold_bytes}B；"
        f"Phase 3.5 本地门禁全绿且无弱化信号，完整测试 Diff 见 `{patch_rel}`，仅怀疑覆盖缺口时按行号有界 `read_file`)"
    )
    if len(bullets) > 25:
        bullets = [*bullets[:25], f"- ... (+{len(bullets) - 25} more test functions)"]
    return header + "\n" + "\n".join(bullets)


def _capture_task_diff_bundle(
    ws: Path,
    initial_dirty: list[str],
    new_file_inline_max_chars: int = 24000,
    git_baseline: dict | None = None,
    known_task_files: list[str] | set[str] | None = None,
    *,
    current_task_id: str | None = None,
    planned_files: list[str] | set[str] | None = None,
    owned_files: list[str] | set[str] | None = None,
    owned_file_hashes: dict[str, str] | None = None,
) -> dict:
    """Capture staged + unstaged + newly untracked net changes with -U6 function-aware context."""
    initial_list = list(
        initial_dirty
        if initial_dirty is not None
        else ((git_baseline or {}).get("initial_dirty_files") or [])
    )
    rc_s, porcelain = _run_git(ws, ["status", "--porcelain", "-uall"])
    rc_b, branch = _run_git(ws, ["rev-parse", "--abbrev-ref", "HEAD"])
    raw_status_lines = [
        line for line in porcelain.splitlines()
        if _extract_porcelain_entry_paths(line)
    ] if rc_s == 0 else []
    all_paths = _parse_porcelain_paths(porcelain) if rc_s == 0 else []

    rc_ut, untracked_raw = _run_git(ws, ["ls-files", "--others", "--exclude-standard"])
    all_untracked = [
        f for f in untracked_raw.splitlines()
        if f.strip() and not _is_ignored_git_path(f)
    ] if rc_ut == 0 else []

    overlap_info = _resolve_overlap_dirty_paths(
        ws,
        [*all_paths, *all_untracked],
        initial_list,
        git_baseline=git_baseline,
        known_task_files=known_task_files,
    )
    overlap_included = list(overlap_info["overlap_included_files"])
    overlap_set = set(overlap_included)

    baseline_task_paths = [
        p for p in all_paths
        if not _is_initial_dirty(p, initial_list) or _normalize_rel_path(p) in overlap_set
    ]
    baseline_untracked = [
        f for f in all_untracked
        if not _is_initial_dirty(f, initial_list) or _normalize_rel_path(f) in overlap_set
    ]

    concurrent_info = _resolve_concurrent_isolation(
        ws,
        [*baseline_task_paths, *baseline_untracked],
        current_task_id=current_task_id,
        planned_files=planned_files,
        owned_files=owned_files,
        owned_file_hashes=owned_file_hashes,
    )
    excluded_set = set(concurrent_info["sibling_excluded_files"]) | set(concurrent_info["external_excluded_files"])
    task_paths = [p for p in baseline_task_paths if _normalize_rel_path(p) not in excluded_set]
    untracked = [f for f in baseline_untracked if _normalize_rel_path(f) not in excluded_set]
    filtered_overlap_included = [
        p for p in overlap_included if _normalize_rel_path(p) not in excluded_set
    ]
    filtered_overlap_reasons = {
        k: v for k, v in (overlap_info.get("overlap_reasons") or {}).items()
        if _normalize_rel_path(k) not in excluded_set
    }

    task_path_set = {
        _normalize_rel_path(p) for p in [*task_paths, *untracked] if _normalize_rel_path(p)
    }
    task_status_lines = [
        line for line in raw_status_lines
        if any(_normalize_rel_path(p) in task_path_set for p in _extract_porcelain_entry_paths(line))
    ]
    isolated_dirty_count = max(0, len(raw_status_lines) - len(task_status_lines))
    sib_excl_cnt = len(concurrent_info["sibling_excluded_files"])
    ext_excl_cnt = len(concurrent_info["external_excluded_files"])
    base_excl_cnt = max(0, isolated_dirty_count - sib_excl_cnt - ext_excl_cnt)
    iso_notes: list[str] = []
    if base_excl_cnt > 0:
        iso_notes.append(f"{base_excl_cnt} pre-existing dirty file(s) isolated by git_baseline")
    if sib_excl_cnt > 0:
        iso_notes.append(f"{sib_excl_cnt} sibling task file(s) isolated")
    if ext_excl_cnt > 0:
        iso_notes.append(f"{ext_excl_cnt} external concurrent file(s) isolated")
    if task_status_lines and iso_notes:
        filtered_status_text = "\n".join(task_status_lines) + "\n# (+" + "; ".join(iso_notes) + ")"
    else:
        filtered_status_text = "\n".join(task_status_lines)

    if task_paths:
        rc_us, unstaged_stat = _run_git(ws, ["diff", "--stat", "--", *task_paths])
        rc_cs, staged_stat = _run_git(ws, ["diff", "--cached", "--stat", "--", *task_paths])
    else:
        rc_us, unstaged_stat = 0, ""
        rc_cs, staged_stat = 0, ""

    patch_parts: list[str] = []
    file_patches: list[dict] = []
    if task_paths:
        rc_cu, staged_diff = _run_git(ws, ["diff", "--cached", "-U6", "--", *task_paths])
        if rc_cu == 0 and staged_diff.strip():
            patch_parts.append("### Staged Diff (-U6)\n" + staged_diff.strip())
            file_patches.extend(_split_unified_diff_by_file(staged_diff, "Staged Diff (-U6)"))
        rc_uu, unstaged_diff = _run_git(ws, ["diff", "-U6", "--", *task_paths])
        if rc_uu == 0 and unstaged_diff.strip():
            patch_parts.append("### Unstaged Diff (-U6)\n" + unstaged_diff.strip())
            file_patches.extend(_split_unified_diff_by_file(unstaged_diff, "Unstaged Diff (-U6)"))

    disk_patch_cap = max(60000, int(new_file_inline_max_chars or 24000))
    for rel in untracked[:30]:
        fpath = ws / rel
        if not fpath.is_file():
            continue
        try:
            raw_bytes = fpath.read_bytes()
            if b"\x00" in raw_bytes[:1024]:
                part = f"### New Binary File: {rel} ({len(raw_bytes)} bytes)"
                patch_parts.append(part)
                file_patches.append({
                    "path": rel,
                    "is_test": _is_test_path(rel),
                    "kind": "New Binary File",
                    "text": part,
                    "prompt_text": part,
                    "bytes": len(part.encode("utf-8")),
                    "prompt_bytes": len(part.encode("utf-8")),
                })
                continue
            raw_text = raw_bytes.decode("utf-8", errors="replace")
            line_count = len(raw_text.splitlines())
            disk_text = raw_text
            if len(disk_text) > disk_patch_cap:
                disk_text = disk_text[:disk_patch_cap] + f"\n... [truncated at {disk_patch_cap} chars; full file at `{rel}`]"
            part = f"### New Untracked File: {rel}\n{disk_text}"
            if new_file_inline_max_chars > 0 and len(raw_text) <= new_file_inline_max_chars:
                prompt_part = (
                    f"### New Untracked File: {rel} (COMPLETE — {line_count} lines, "
                    f"已完整内联，严禁再次 `read_file` 重读本文件)\n{raw_text}"
                )
            else:
                outline = _summarize_large_new_file_outline(rel, raw_text)
                prompt_part = (
                    f"### New Untracked File: {rel} (INDEX ONLY — {line_count} lines / {len(raw_bytes)}B "
                    f"> 完整内联上限 {new_file_inline_max_chars}c，未做半截截断内联防双重读；请按需定向 `read_file` 局部区间)\n{outline}"
                )
            patch_parts.append(part)
            file_patches.append({
                "path": rel,
                "is_test": _is_test_path(rel),
                "kind": "New Untracked File",
                "text": part,
                "prompt_text": prompt_part,
                "bytes": len(part.encode("utf-8")),
                "prompt_bytes": len(prompt_part.encode("utf-8")),
                "complete_inlined": bool(new_file_inline_max_chars > 0 and len(raw_text) <= new_file_inline_max_chars),
            })
        except Exception:
            continue

    full_patch = "\n\n".join(patch_parts)
    return {
        "branch": branch.strip() if rc_b == 0 else "",
        "status": filtered_status_text,
        "diff_stat": unstaged_stat.strip() if rc_us == 0 else "",
        "staged_diff_stat": staged_stat.strip() if rc_cs == 0 else "",
        "untracked_files": untracked,
        "changed_files": task_paths,
        "isolated_dirty_count": isolated_dirty_count,
        "full_patch": full_patch,
        "patch_bytes": len(full_patch.encode("utf-8")),
        "file_patches": file_patches,
        "head_drifted": bool(overlap_info["head_drifted"]),
        "overlap_included_files": filtered_overlap_included,
        "overlap_reasons": filtered_overlap_reasons,
        "sibling_excluded_files": list(concurrent_info["sibling_excluded_files"]),
        "sibling_excluded_map": dict(concurrent_info["sibling_excluded_map"]),
        "external_excluded_files": list(concurrent_info["external_excluded_files"]),
        "equivalent_shared_files": list(concurrent_info["equivalent_shared_files"]),
        "equivalent_shared_map": dict(concurrent_info["equivalent_shared_map"]),
        "cleaned_untracked_owned_files": list(concurrent_info["cleaned_untracked_owned_files"]),
        "sibling_conflict_files": list(concurrent_info["sibling_conflict_files"]),
        "sibling_conflict_map": dict(concurrent_info["sibling_conflict_map"]),
        "externally_modified_task_files": list(concurrent_info["externally_modified_task_files"]),
    }


def _summarize_diff_stat(diff_bundle: dict) -> str:
    """Extract compact summary line from diff_stat/staged_diff_stat."""
    if not isinstance(diff_bundle, dict):
        return ""
    for key in ("diff_stat", "staged_diff_stat"):
        raw = str(diff_bundle.get(key) or "").strip()
        if not raw:
            continue
        last_line = raw.splitlines()[-1].strip()
        if last_line:
            return last_line
    return ""


def _format_change_overview(changed_files: list[str], max_paths: int = 5) -> str:
    """Format compact changed_files overview like 3[a.py, b.py, c.py] or 7[a.py, ..., e.py, +2 more]."""
    files = [str(f).strip() for f in (changed_files or []) if str(f).strip()]
    count = len(files)
    if count == 0:
        return "0"
    if count <= max_paths:
        return f"{count}[{', '.join(files)}]"
    return f"{count}[{', '.join(files[:max_paths])}, +{count - max_paths} more]"


def _extract_prod_patch_text(patch_text: str, exclude_docs: bool = False) -> str:
    """Keep only non-test (and optionally non-doc) file sections from a task diff bundle patch string."""
    if not patch_text or not patch_text.strip():
        return ""
    prod_parts: list[str] = []
    cur_lines: list[str] = []
    cur_excluded = False
    in_section = False
    seen_header = False

    def _is_excluded(rel_path: str) -> bool:
        return (not _is_prod_code_path(rel_path)) if exclude_docs else _is_test_path(rel_path)

    def _flush() -> None:
        if in_section and cur_lines and not cur_excluded:
            prod_parts.append("\n".join(cur_lines))

    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            _flush()
            seen_header = True
            in_section = True
            m = re.match(r"^diff --git a/(.+?) b/(.+)$", line)
            rel = m.group(2).strip('"') if m else "unknown"
            cur_excluded = _is_excluded(rel)
            cur_lines = [line]
        elif line.startswith("### New Untracked File: "):
            _flush()
            seen_header = True
            in_section = True
            rel = line[len("### New Untracked File: "):].strip()
            cur_excluded = _is_excluded(rel)
            cur_lines = [line]
        elif line.startswith("### New Binary File: "):
            _flush()
            seen_header = True
            in_section = True
            rel = re.sub(r"\s*\(\d+\s*bytes\)$", "", line[len("### New Binary File: "):].strip())
            cur_excluded = _is_excluded(rel)
            cur_lines = [line]
        elif line.startswith("### Staged Diff") or line.startswith("### Unstaged Diff"):
            _flush()
            seen_header = True
            in_section = False
            cur_lines = []
        elif in_section:
            cur_lines.append(line)
    _flush()
    if not seen_header:
        return patch_text
    return "\n".join(prod_parts)


def _extract_patch_sections_by_file(patch_text: str) -> dict[str, str]:
    """Map relative file paths in a captured diff bundle to their combined patch text."""
    sections: dict[str, list[str]] = {}
    cur_path = ""
    cur_lines: list[str] = []

    def _flush() -> None:
        if cur_path and cur_lines:
            sections.setdefault(cur_path, []).append("\n".join(cur_lines))

    for line in (patch_text or "").splitlines():
        if line.startswith("diff --git "):
            _flush()
            m = _DIFF_GIT_HEADER_RE.match(line)
            cur_path = (m.group(2) if m else "").strip()
            cur_lines = [line]
        elif line.startswith("### New Untracked File: "):
            _flush()
            cur_path = line[len("### New Untracked File: "):].strip()
            cur_lines = [line]
        elif line.startswith("### New Binary File: "):
            _flush()
            cur_path = re.sub(r"\s*\(\d+\s*bytes\)$", "", line[len("### New Binary File: "):].strip())
            cur_lines = [line]
        elif line.startswith("### Staged Diff") or line.startswith("### Unstaged Diff"):
            _flush()
            cur_path = ""
            cur_lines = []
        elif cur_path:
            cur_lines.append(line)
    _flush()
    return {k: "\n".join(v) for k, v in sections.items()}


_SNAPSHOT_OVERSIZED_SENTINEL = "__AGY_PDD_SNAPSHOT_OVERSIZED__"


def _capture_round_file_snapshot(
    ws: Path,
    changed_files: list[str] | set[str] | tuple[str, ...],
    max_file_bytes: int = 262_144,
) -> dict[str, str | None]:
    """Capture 0-Token per-file text snapshot for changed non-secret, non-binary files in a round."""
    ws_root = ws.resolve()
    snap: dict[str, str | None] = {}
    for raw_rel in sorted({str(p or "").strip().replace("\\", "/") for p in (changed_files or []) if str(p or "").strip()}):
        rel = _normalize_rel_path(raw_rel)
        if not rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel) or ".." in Path(rel).parts:
            continue
        if _is_secret_file_path(rel):
            continue
        cand = ws_root / rel
        if not cand.exists():
            snap[rel] = None
            continue
        if not cand.is_file():
            continue
        try:
            resolved = cand.resolve()
            resolved_rel = resolved.relative_to(ws_root).as_posix()
        except Exception:
            continue
        if _is_secret_file_path(resolved_rel):
            continue
        try:
            raw_bytes = resolved.read_bytes()
        except Exception:
            continue
        if b"\x00" in raw_bytes[:1024]:
            continue
        if max_file_bytes > 0 and len(raw_bytes) > max_file_bytes:
            snap[resolved_rel] = _SNAPSHOT_OVERSIZED_SENTINEL
            continue
        snap[resolved_rel] = raw_bytes.decode("utf-8", errors="replace")
    return snap


def _save_round_file_snapshot(path: Path, round_num: int, snapshot: dict[str, str | None]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "round": int(round_num),
        "files": snapshot,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _load_round_file_snapshot(path: Path) -> dict[str, str | None] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        return None
    out: dict[str, str | None] = {}
    for k, v in data["files"].items():
        if isinstance(k, str) and (v is None or isinstance(v, str)):
            out[k] = v
    return out


def _read_git_head_file_text(ws: Path | None, rel_path: str, max_file_bytes: int = 262_144) -> str | None:
    if ws is None or not rel_path or _is_secret_file_path(rel_path):
        return None
    try:
        rc, out, _ = _run_git_raw(ws, ["show", f"HEAD:{rel_path}"])
    except Exception:
        return None
    if rc != 0:
        return None
    raw = out.encode("utf-8", errors="replace")
    if b"\x00" in raw[:1024]:
        return None
    if max_file_bytes > 0 and len(raw) > max_file_bytes:
        return _SNAPSHOT_OVERSIZED_SENTINEL
    return out


def _read_workspace_file_text_safe(ws: Path | None, rel_path: str, max_file_bytes: int = 262_144) -> str | None:
    if ws is None or not rel_path or _is_secret_file_path(rel_path):
        return None
    ws_root = ws.resolve()
    cand = ws_root / rel_path
    if not cand.is_file():
        return None
    try:
        resolved = cand.resolve()
        resolved_rel = resolved.relative_to(ws_root).as_posix()
        if _is_secret_file_path(resolved_rel):
            return None
        raw = resolved.read_bytes()
    except Exception:
        return None
    if b"\x00" in raw[:1024]:
        return None
    if max_file_bytes > 0 and len(raw) > max_file_bytes:
        return _SNAPSHOT_OVERSIZED_SENTINEL
    return raw.decode("utf-8", errors="replace")


def _compute_snapshot_incremental_diff(
    prev_snapshot: dict[str, str | None],
    curr_snapshot: dict[str, str | None],
    *,
    prev_round: int = 1,
    curr_round: int = 2,
    prev_patch: str = "",
    curr_patch: str = "",
    ws: Path | None = None,
    prod_only: bool = False,
    context_lines: int = 4,
    max_chars: int = 16000,
) -> tuple[str, int, list[str]]:
    """Compute real per-file unified diff between two round snapshots (production files prioritized)."""
    all_paths = sorted(
        set(prev_snapshot.keys()) | set(curr_snapshot.keys()),
        key=lambda p: (0 if _is_prod_code_path(p) else (1 if _is_test_path(p) else 2), p),
    )
    prev_patch_map: dict[str, str] | None = None
    curr_patch_map: dict[str, str] | None = None

    file_sections: list[tuple[str, str, int, int]] = []
    changed_files: list[str] = []
    for rel in all_paths:
        if prod_only and not _is_prod_code_path(rel):
            continue
        in_prev = rel in prev_snapshot
        in_curr = rel in curr_snapshot
        if in_prev:
            prev_val = prev_snapshot[rel]
        else:
            prev_val = _read_git_head_file_text(ws, rel)
        if in_curr:
            curr_val = curr_snapshot[rel]
        else:
            curr_val = _read_workspace_file_text_safe(ws, rel)

        if prev_val == _SNAPSHOT_OVERSIZED_SENTINEL or curr_val == _SNAPSHOT_OVERSIZED_SENTINEL:
            if prev_patch_map is None:
                prev_patch_map = _extract_patch_sections_by_file(prev_patch)
                curr_patch_map = _extract_patch_sections_by_file(curr_patch)
            p_sec = (prev_patch_map or {}).get(rel, "")
            c_sec = (curr_patch_map or {}).get(rel, "")
            if p_sec == c_sec:
                continue
            delta_lines = list(
                difflib.unified_diff(
                    p_sec.splitlines(),
                    c_sec.splitlines(),
                    fromfile=f"a/{rel} (R{prev_round} patch)",
                    tofile=f"b/{rel} (R{curr_round} patch)",
                    n=3,
                    lineterm="",
                )
            )
        else:
            if prev_val == curr_val:
                continue
            from_label = "/dev/null" if prev_val is None else f"a/{rel} (R{prev_round})"
            to_label = "/dev/null" if curr_val is None else f"b/{rel} (R{curr_round})"
            delta_lines = list(
                difflib.unified_diff(
                    (prev_val or "").splitlines(),
                    (curr_val or "").splitlines(),
                    fromfile=from_label,
                    tofile=to_label,
                    n=context_lines,
                    lineterm="",
                )
            )
        if not delta_lines:
            continue
        adds = sum(1 for ln in delta_lines if ln.startswith("+") and not ln.startswith("+++ "))
        dels = sum(1 for ln in delta_lines if ln.startswith("-") and not ln.startswith("--- "))
        changed_files.append(rel)
        file_sections.append((rel, "\n".join(delta_lines), adds, dels))

    if not file_sections:
        return _NO_INCREMENTAL_DIFF_MARKER, 0, []

    full_text = "\n".join(sec for _, sec, _, _ in file_sections)
    raw_bytes = len(full_text.encode("utf-8"))
    if max_chars <= 0 or len(full_text) <= max_chars:
        return full_text, raw_bytes, sorted(changed_files)

    kept: list[str] = []
    omitted_notes: list[str] = []
    used = 0
    for idx, (rel, sec, adds, dels) in enumerate(file_sections):
        sep = 1 if kept else 0
        if used + sep + len(sec) <= max_chars:
            kept.append(sec)
            used += sep + len(sec)
        elif idx == 0:
            kept.append(sec[:max_chars] + "\n... [incremental diff truncated]")
            used = max_chars
        else:
            omitted_notes.append(
                f"... [omitted from incremental diff due to budget: {rel} (+{adds}/-{dels} lines); use bounded read_file if needed]"
            )
    rendered = "\n".join(kept)
    if omitted_notes:
        rendered = rendered + "\n" + "\n".join(omitted_notes)
    return rendered, raw_bytes, sorted(changed_files)


def _compute_incremental_changed_files(
    prev_patch: str,
    curr_patch: str,
    *,
    prev_snapshot: dict[str, str | None] | None = None,
    curr_snapshot: dict[str, str | None] | None = None,
    ws: Path | None = None,
) -> list[str]:
    """Return sorted relative file paths whose content changed between rounds."""
    if prev_snapshot is not None and curr_snapshot is not None:
        _, _, changed = _compute_snapshot_incremental_diff(
            prev_snapshot,
            curr_snapshot,
            prev_patch=prev_patch,
            curr_patch=curr_patch,
            ws=ws,
            max_chars=0,
        )
        return changed
    prev_map = _extract_patch_sections_by_file(prev_patch)
    curr_map = _extract_patch_sections_by_file(curr_patch)
    return sorted(p for p in (set(prev_map) | set(curr_map)) if prev_map.get(p) != curr_map.get(p))


def _compute_prod_incremental_bytes(
    prev_patch: str,
    curr_patch: str,
    *,
    prev_snapshot: dict[str, str | None] | None = None,
    curr_snapshot: dict[str, str | None] | None = None,
    prev_round: int = 1,
    curr_round: int = 2,
    ws: Path | None = None,
) -> int:
    """Compute UTF-8 byte size of incremental unified diff across production files only."""
    if prev_snapshot is not None and curr_snapshot is not None:
        _, raw_bytes, _ = _compute_snapshot_incremental_diff(
            prev_snapshot,
            curr_snapshot,
            prev_round=prev_round,
            curr_round=curr_round,
            prev_patch=prev_patch,
            curr_patch=curr_patch,
            ws=ws,
            prod_only=True,
            max_chars=0,
        )
        return raw_bytes
    prev_prod = _extract_prod_patch_text(prev_patch)
    curr_prod = _extract_prod_patch_text(curr_patch)
    if not prev_prod and not curr_prod:
        return 0
    if not prev_prod:
        return len(curr_prod.encode("utf-8"))
    if not curr_prod:
        return len(prev_prod.encode("utf-8"))
    delta = "\n".join(
        difflib.unified_diff(
            prev_prod.splitlines(),
            curr_prod.splitlines(),
            fromfile="prev-prod.patch",
            tofile="curr-prod.patch",
            n=3,
            lineterm="",
        )
    )
    if not delta.strip():
        return 0
    return len(delta.encode("utf-8"))


def _compute_incremental_patch_with_bytes(
    prev_patch: str,
    curr_patch: str,
    max_chars: int = 16000,
    *,
    prev_snapshot: dict[str, str | None] | None = None,
    curr_snapshot: dict[str, str | None] | None = None,
    prev_round: int = 1,
    curr_round: int = 2,
    ws: Path | None = None,
) -> tuple[str, int]:
    if prev_snapshot is not None and curr_snapshot is not None:
        rendered, raw_bytes, _ = _compute_snapshot_incremental_diff(
            prev_snapshot,
            curr_snapshot,
            prev_round=prev_round,
            curr_round=curr_round,
            prev_patch=prev_patch,
            curr_patch=curr_patch,
            ws=ws,
            max_chars=max_chars,
        )
        return rendered, raw_bytes
    if not prev_patch:
        return curr_patch[:max_chars], len(curr_patch.encode("utf-8"))
    delta = "\n".join(
        difflib.unified_diff(
            prev_patch.splitlines(),
            curr_patch.splitlines(),
            fromfile="prev-round.patch",
            tofile="curr-round.patch",
            n=3,
            lineterm="",
        )
    )
    if not delta.strip():
        return _NO_INCREMENTAL_DIFF_MARKER, 0
    raw_bytes = len(delta.encode("utf-8"))
    if len(delta) > max_chars:
        return delta[:max_chars] + "\n... [incremental diff truncated]", raw_bytes
    return delta, raw_bytes


def _compute_incremental_patch(prev_patch: str, curr_patch: str, max_chars: int = 16000) -> str:
    return _compute_incremental_patch_with_bytes(prev_patch, curr_patch, max_chars=max_chars)[0]


def _compress_cmd_output(stdout: str, stderr: str, exit_code: int, max_err_chars: int = 6000) -> str:
    combined = ((stdout or "") + ("\n" + stderr if stderr else "")).strip()
    if not combined:
        return "(no output)"
    if exit_code == 0:
        lines = combined.splitlines()
        tail = lines[-20:]
        prefix = f"... ({len(lines) - 20} earlier lines omitted)\n" if len(lines) > 20 else ""
        return prefix + "\n".join(tail)
    if len(combined) > max_err_chars:
        return f"... ({len(combined) - max_err_chars} leading chars omitted)\n" + combined[-max_err_chars:]
    return combined


_DIFF_GIT_HEADER_RE = re.compile(r'^diff --git "?a/(.+?)"? "?b/(.+?)"?$')
_TEST_EXEMPT_SECRET_LABELS = frozenset({"Generic Secret Assignment"})


def _scan_diff_for_secrets(diff_bundle: dict) -> tuple[list[str], list[str]]:
    """Scan added diff lines per file; downgrade Generic Secret Assignment in test paths to warnings."""
    patch_text = str(diff_bundle.get("full_patch") or "")
    sections: list[tuple[str, list[str]]] = []
    cur_path = ""
    cur_lines: list[str] = []
    in_hunk = False
    in_untracked = False

    def _flush() -> None:
        if cur_lines:
            sections.append((cur_path, cur_lines.copy()))
            cur_lines.clear()

    for line in patch_text.splitlines():
        if line.startswith("### New Untracked File: "):
            _flush()
            cur_path = line[len("### New Untracked File: "):].strip().strip('"').replace("\\", "/")
            in_hunk = False
            in_untracked = True
            continue
        if (
            line.startswith("### Staged Diff")
            or line.startswith("### Unstaged Diff")
            or line.startswith("### New Binary File: ")
        ):
            _flush()
            cur_path = ""
            in_hunk = False
            in_untracked = False
            continue
        m_git = _DIFF_GIT_HEADER_RE.match(line)
        if m_git:
            _flush()
            cur_path = m_git.group(2).strip().strip('"').replace("\\", "/")
            in_hunk = False
            in_untracked = False
            continue
        if not in_untracked and line.startswith("@@ "):
            in_hunk = True
            continue
        if not in_hunk and not in_untracked and line.startswith("+++ "):
            raw = line[4:].strip().strip('"')
            if raw.startswith("b/"):
                raw = raw[2:]
            raw = raw.replace("\\", "/")
            if raw != "/dev/null":
                if cur_lines and raw != cur_path:
                    _flush()
                cur_path = raw
            continue
        if line.startswith("+") and (in_hunk or in_untracked or not line.startswith("+++")):
            cur_lines.append(line[1:])
    _flush()

    failures: list[str] = []
    warnings: list[str] = []
    seen_failures: set[tuple[str, str]] = set()
    seen_warnings: set[tuple[str, str]] = set()
    for rel_path, lines in sections:
        blob = "\n".join(lines)
        for label, pattern in SECRET_PATTERNS:
            if not pattern.search(blob):
                continue
            key = (label, rel_path)
            if label in _TEST_EXEMPT_SECRET_LABELS and rel_path and _is_test_path(rel_path):
                if key not in seen_warnings:
                    seen_warnings.add(key)
                    warnings.append(
                        f"Potential hardcoded secret fixture in test file `{rel_path}` ({label}); "
                        "downgraded to non-blocking warning."
                    )
            else:
                if key not in seen_failures:
                    seen_failures.add(key)
                    loc_hint = f" in `{rel_path}`" if rel_path else ""
                    failures.append(
                        f"Potential hardcoded secret detected in diff{loc_hint} ({label}). Remove or externalize it."
                    )
    return failures, warnings


_HUNK_NEW_START_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_SENSITIVE_IDENT_RE = re.compile(
    r"(?:^|_)(?:api_key|secret_key|secret|password|passwd|access_token|private_key|auth_token|authorization)(?:$|_)",
    re.IGNORECASE,
)
_SAFE_SECRET_SUFFIX_RE = re.compile(
    r"(?:_hash|_masked|_redacted|_len|_length|_exists|_present|_name|_key_id|_keys|_fields|_names|_pattern|_regex)$",
    re.IGNORECASE,
)
_REDACT_CALL_RE = re.compile(r"(?:redact|mask|sanitize|scrub|obfuscate)", re.IGNORECASE)
_DEBUG_OUTPUT_FUNC_RE = re.compile(r"(?:debug|export|format|log|dump|render|print)", re.IGNORECASE)
_LOG_CALL_ATTRS = {"debug", "info", "warning", "warn", "error", "critical", "exception", "log"}
_CROSS_LANG_EMPTY_CATCH_RE = re.compile(r"\bcatch\s*\([^)]*\)\s*\{\s*\}")
_HIGH_RISK_DIFF_RE = re.compile(
    r"\b(?:threading|RLock|Lock|Semaphore|Condition|asyncio\.Lock|multiprocessing|os\.replace|eval|exec|subprocess|synchronized|ReentrantLock|sync\.Mutex|sync\.RWMutex|pickle\.loads?|yaml\.unsafe_load|dangerouslySetInnerHTML)\b|shell\s*=\s*True|(?i:\bSELECT\b[^\n]{0,80}\bFOR\s+UPDATE\b|\bALTER\s+TABLE\b|\bDROP\s+TABLE\b)"
)
_HIGH_RISK_REQ_RE = re.compile(
    r"(?:并发|竞态|死锁|锁序|分布式锁|状态机|鉴权|权限体系|越权|清结算|数据库迁移|表结构迁移|安全漏洞|注入漏洞|加解密|密钥轮换|concurrency|deadlock|race condition|distributed lock|state machine|auth(?:entication|orization)?\s+(?:refactor|flow|system|middleware|rewrite|bypass)|rbac|oauth|jwt|sql injection|privilege escalation|xss|csrf|ssrf|schema migration)",
    re.IGNORECASE,
)
_STATE_MUTATION_REQ_RE = re.compile(
    r"(?:批量|原子|回滚|事务|幂等|脱敏|持久化|冻结|转账|状态机|并发|锁|配额|审计|"
    r"batch|atomic|rollback|transaction|idempoten|redact|sanitiz|persist|freeze|transfer|quota|audit|lock|concurren)",
    re.IGNORECASE,
)


def _needs_cross_layer_contract_check(
    tier: str,
    requirement: str,
    target_files: list[str] | None = None,
) -> bool:
    """Return True when Tier L or multi-file/state-mutating Tier M benefits from shift-left contract self-checks."""
    t = str(tier or "").strip().upper()
    if t == "L":
        return True
    if t != "M":
        return False
    prod_targets = [f for f in (target_files or []) if _is_prod_code_path(str(f))]
    if len(prod_targets) >= 3:
        return True
    req_txt = requirement or ""
    return bool(_HIGH_RISK_REQ_RE.search(req_txt) or _STATE_MUTATION_REQ_RE.search(req_txt))


def _extract_added_lines_by_file(diff_bundle: dict) -> dict[str, set[int]]:
    """Map each modified/untracked relative file path to 1-based line numbers added in this task diff."""
    patch_text = str(diff_bundle.get("full_patch") or "")
    added: dict[str, set[int]] = {}
    cur_path = ""
    cur_lineno = 0
    in_hunk = False
    in_untracked = False

    for line in patch_text.splitlines():
        if line.startswith("### New Untracked File: "):
            cur_path = line[len("### New Untracked File: "):].strip().strip('"').replace("\\", "/")
            cur_lineno = 1
            in_hunk = False
            in_untracked = True
            continue
        if (
            line.startswith("### Staged Diff")
            or line.startswith("### Unstaged Diff")
            or line.startswith("### New Binary File: ")
        ):
            cur_path = ""
            cur_lineno = 0
            in_hunk = False
            in_untracked = False
            continue
        m_git = _DIFF_GIT_HEADER_RE.match(line)
        if m_git:
            cur_path = m_git.group(2).strip().strip('"').replace("\\", "/")
            cur_lineno = 0
            in_hunk = False
            in_untracked = False
            continue
        if not in_untracked and line.startswith("+++ "):
            raw = line[4:].strip().strip('"')
            if raw.startswith("b/"):
                raw = raw[2:]
            raw = raw.replace("\\", "/")
            if raw != "/dev/null":
                cur_path = raw
            continue
        if not in_untracked and line.startswith("@@ "):
            mh = _HUNK_NEW_START_RE.match(line)
            if mh:
                cur_lineno = int(mh.group(1))
                in_hunk = True
            continue
        if not cur_path:
            continue
        if in_untracked:
            if line.startswith("+"):
                added.setdefault(cur_path, set()).add(cur_lineno)
                cur_lineno += 1
        elif in_hunk:
            if line.startswith("+") and not line.startswith("+++"):
                added.setdefault(cur_path, set()).add(cur_lineno)
                cur_lineno += 1
            elif line.startswith("-") and not line.startswith("---"):
                continue
            elif line.startswith(" ") or line == "":
                cur_lineno += 1
    return added


def _is_sensitive_ident(name: str) -> bool:
    s = (name or "").strip()
    if not s:
        return False
    if _SAFE_SECRET_SUFFIX_RE.search(s):
        return False
    return bool(_SENSITIVE_IDENT_RE.search(s))


def _expr_unredacted_secret_hits(expr: ast.AST | None) -> list[str]:
    if expr is None:
        return []
    hits: list[str] = []

    def _walk(node: ast.AST) -> None:
        if isinstance(node, ast.Call):
            callee = ""
            if isinstance(node.func, ast.Name):
                callee = node.func.id
            elif isinstance(node.func, ast.Attribute):
                callee = node.func.attr
            if callee and _REDACT_CALL_RE.search(callee):
                return
            if isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and _is_sensitive_ident(arg0.value):
                    hits.append(arg0.value)
            for a in node.args:
                _walk(a)
            for kw in node.keywords:
                if kw.value is not None:
                    _walk(kw.value)
            if isinstance(node.func, ast.Attribute):
                _walk(node.func.value)
            return
        if isinstance(node, ast.Name):
            if _is_sensitive_ident(node.id):
                hits.append(node.id)
            return
        if isinstance(node, ast.Attribute):
            if _is_sensitive_ident(node.attr):
                hits.append(node.attr)
            _walk(node.value)
            return
        if isinstance(node, ast.Subscript):
            sl = node.slice
            if isinstance(sl, ast.Constant) and isinstance(sl.value, str) and _is_sensitive_ident(sl.value):
                hits.append(sl.value)
            _walk(node.value)
            return
        if isinstance(node, ast.JoinedStr):
            for val in node.values:
                if isinstance(val, ast.FormattedValue):
                    _walk(val.value)
            return
        for child in ast.iter_child_nodes(node):
            _walk(child)

    _walk(expr)
    out: list[str] = []
    for h in hits:
        if h not in out:
            out.append(h)
    return out


def _is_silent_swallow_body(body: list[ast.stmt]) -> str | None:
    if len(body) != 1:
        return None
    stmt = body[0]
    if isinstance(stmt, ast.Pass):
        return "pass"
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
        return "..."
    if isinstance(stmt, ast.Return):
        val = stmt.value
        if val is None:
            return "return None"
        if isinstance(val, ast.Constant) and val.value in (None, False, ""):
            return f"return {val.value!r}"
        if isinstance(val, ast.Dict) and not val.keys:
            return "return {}"
        if isinstance(val, ast.List) and not val.elts:
            return "return []"
    return None


def _catches_broad_exception(exc_type: ast.expr | None) -> bool:
    if exc_type is None:
        return False
    if isinstance(exc_type, ast.Name):
        return exc_type.id in ("Exception", "BaseException")
    if isinstance(exc_type, ast.Tuple):
        return any(isinstance(e, ast.Name) and e.id in ("Exception", "BaseException") for e in exc_type.elts)
    return False


def _is_fast_unit_test_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lower()
    if not norm.endswith(".py"):
        return False
    base = norm.rsplit("/", 1)[-1]
    return (
        base.startswith("test_fast")
        or "fast_unit" in base
        or "/fast_unit/" in norm
    )


def _scan_diff_static_rules(ws: Path, diff_bundle: dict) -> list[dict]:
    """Phase 3.5 0-Token Static AST Gate: scans newly added/modified production lines and fast-unit sleep hygiene."""
    added_by_file = _extract_added_lines_by_file(diff_bundle)
    issues: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    ws_resolved = ws.resolve()

    def _emit(severity: str, rule: str, location: str, title: str, evidence: str, fix_criteria: str) -> None:
        key = (rule, location)
        if key in seen_keys:
            return
        seen_keys.add(key)
        issues.append({
            "severity": severity,
            "rule": rule,
            "location": location,
            "title": title,
            "evidence": evidence,
            "fix_criteria": fix_criteria,
        })

    for rel_path in sorted(added_by_file.keys()):
        added_lines = added_by_file[rel_path]
        is_prod = _is_prod_code_path(rel_path)
        is_fast_unit = _is_fast_unit_test_path(rel_path)
        if not added_lines or (not is_prod and not is_fast_unit):
            continue
        fpath = (ws / rel_path).resolve()
        try:
            fpath.relative_to(ws_resolved)
        except ValueError:
            continue
        if not fpath.is_file():
            continue
        try:
            src = fpath.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        src_lines = src.splitlines()

        def _line_has_noqa(lineno: int) -> bool:
            if 1 <= lineno <= len(src_lines):
                return "noqa" in src_lines[lineno - 1].lower()
            return False

        if is_fast_unit and not is_prod:
            try:
                ftree = ast.parse(src, filename=rel_path)
            except SyntaxError:
                continue
            sleep_aliases: set[str] = set()
            time_aliases: set[str] = {"time"}
            for node in ast.walk(ftree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "time":
                            time_aliases.add(alias.asname or "time")
                elif isinstance(node, ast.ImportFrom) and node.module == "time":
                    for alias in node.names:
                        if alias.name == "sleep":
                            sleep_aliases.add(alias.asname or "sleep")
            for node in ast.walk(ftree):
                if not isinstance(node, ast.Call):
                    continue
                ln = int(getattr(node, "lineno", 0) or 0)
                if ln not in added_lines or _line_has_noqa(ln):
                    continue
                is_time_sleep = (
                    (isinstance(node.func, ast.Attribute) and node.func.attr == "sleep"
                     and isinstance(node.func.value, ast.Name) and node.func.value.id in time_aliases)
                    or (isinstance(node.func, ast.Name) and node.func.id in sleep_aliases)
                )
                if is_time_sleep:
                    _emit(
                        "P1",
                        "fast_unit_wall_clock_sleep",
                        f"{rel_path}:{ln}",
                        "快速单元测试禁止使用 wall-clock time.sleep",
                        f"新增快速单元测试代码 `{rel_path}:{ln}` 调用了 `time.sleep(...)`，违反快速单元测试确定性规范且易引发测试卡顿/抖动。",
                        "移除 fast unit test 中的 `time.sleep`；需要模拟时间推进时注入确定性时钟（如 `now_fn`/clock），需要多线程并发验证时移入集成测试并使用 `threading.Barrier`/`Event` 同步。",
                    )
            continue

        if rel_path.endswith(".py"):
            try:
                tree = ast.parse(src, filename=rel_path)
            except SyntaxError as exc:
                ln = int(getattr(exc, "lineno", None) or 1)
                _emit(
                    "P0",
                    "python_syntax_error",
                    f"{rel_path}:{ln}",
                    f"Python 语法错误: {exc.msg}",
                    f"{rel_path}:{ln} 无法通过 Python AST 解析（{exc.msg}）。",
                    "修复语法错误并确保文件可通过 python3 -m py_compile 校验。",
                )
                continue

            def _visit_scope(node: ast.AST, func_name: str = "", func_redacts: bool = False) -> None:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fn = node.name
                    has_redact = bool(_REDACT_CALL_RE.search(fn))
                    if not has_redact:
                        for sub in ast.walk(node):
                            if isinstance(sub, ast.Call):
                                cname = sub.func.id if isinstance(sub.func, ast.Name) else (
                                    sub.func.attr if isinstance(sub.func, ast.Attribute) else ""
                                )
                                if cname and _REDACT_CALL_RE.search(cname):
                                    has_redact = True
                                    break
                    for child in ast.iter_child_nodes(node):
                        _visit_scope(child, fn, has_redact)
                    return

                if isinstance(node, ast.ExceptHandler):
                    ln = int(getattr(node, "lineno", 0) or 0)
                    body_lines = {int(getattr(st, "lineno", 0) or 0) for st in node.body}
                    touched = (ln in added_lines) or bool(body_lines.intersection(added_lines))
                    if touched and not _line_has_noqa(ln):
                        if node.type is None:
                            _emit(
                                "P1",
                                "bare_except",
                                f"{rel_path}:{ln}",
                                "禁止使用裸 except: 捕获所有异常",
                                f"新增代码 `{rel_path}:{ln}` 使用了裸 `except:`（bare except），会屏蔽系统退出与未知故障。",
                                "改为捕获明确的异常类型，必要时保留异常链（raise ... from exc）或显式上报错误。",
                            )
                        elif _catches_broad_exception(node.type):
                            swallow = _is_silent_swallow_body(node.body)
                            if swallow:
                                _emit(
                                    "P1",
                                    "silent_exception_swallow",
                                    f"{rel_path}:{ln}",
                                    f"except Exception 静默吞异常（{swallow}）",
                                    f"新增代码 `{rel_path}:{ln}` 捕获广义 `except Exception` 后静默执行 `{swallow}`，吞掉底层异常且未记录或重抛。",
                                    "不要静默吞掉广义异常；输入校验/领域不变量错误与底层存储/IO 故障必须向上传播或保留异常链重抛（禁止静默返回 None/默认值），仅对明确可恢复的非校验窄异常做局部处理。",
                                )

                if isinstance(node, ast.Call):
                    ln = int(getattr(node, "lineno", 0) or 0)
                    if ln in added_lines and not _line_has_noqa(ln):
                        is_log_or_print = (
                            (isinstance(node.func, ast.Name) and node.func.id == "print")
                            or (isinstance(node.func, ast.Attribute) and node.func.attr in _LOG_CALL_ATTRS)
                        )
                        if is_log_or_print:
                            call_hits: list[str] = []
                            for a in node.args:
                                call_hits.extend(_expr_unredacted_secret_hits(a))
                            for kw in node.keywords:
                                call_hits.extend(_expr_unredacted_secret_hits(kw.value))
                            uniq_hits = list(dict.fromkeys(call_hits))
                            if uniq_hits:
                                _emit(
                                    "P1",
                                    "unredacted_secret_output",
                                    f"{rel_path}:{ln}",
                                    f"日志/打印输出包含未脱敏敏感字段（{', '.join(uniq_hits)}）",
                                    f"新增代码 `{rel_path}:{ln}` 直接向日志/标准输出写入未脱敏字段 `{', '.join(uniq_hits)}`（未调用 redact/mask 脱敏），存在密钥泄露风险。",
                                    "在输出前使用脱敏函数（redact/mask）处理敏感字段，或移除敏感信息输出。",
                                )

                if isinstance(node, ast.Return) and func_name and (not func_redacts) and _DEBUG_OUTPUT_FUNC_RE.search(func_name):
                    ln = int(getattr(node, "lineno", 0) or 0)
                    if ln in added_lines and not _line_has_noqa(ln) and node.value is not None:
                        is_formatted_str = (
                            isinstance(node.value, ast.JoinedStr)
                            or (isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute) and node.value.func.attr == "format")
                            or (isinstance(node.value, ast.BinOp) and isinstance(node.value.op, (ast.Mod, ast.Add)))
                        )
                        if is_formatted_str:
                            ret_hits = _expr_unredacted_secret_hits(node.value)
                            if ret_hits:
                                _emit(
                                    "P1",
                                    "unredacted_secret_output",
                                    f"{rel_path}:{ln}",
                                    f"调试/导出函数 `{func_name}` 输出未脱敏敏感字段（{', '.join(ret_hits)}）",
                                    f"新增代码 `{rel_path}:{ln}` 在 `{func_name}` 中直接格式化输出未脱敏敏感字段 `{', '.join(ret_hits)}`（未做 redact/mask 脱敏），存在密钥泄露风险。",
                                    "输出前先通过脱敏工具对敏感字段脱敏，或剔除敏感字段输出。",
                                )

                for child in ast.iter_child_nodes(node):
                    _visit_scope(child, func_name, func_redacts)

            _visit_scope(tree)
        elif rel_path.endswith((".js", ".ts", ".tsx", ".jsx", ".java", ".go")):
            for ln in sorted(added_lines):
                if 1 <= ln <= len(src_lines):
                    line_txt = src_lines[ln - 1]
                    if "noqa" in line_txt.lower():
                        continue
                    if _CROSS_LANG_EMPTY_CATCH_RE.search(line_txt):
                        _emit(
                            "P1",
                            "empty_catch_block",
                            f"{rel_path}:{ln}",
                            "空的 catch 块静默吞异常",
                            f"新增代码 `{rel_path}:{ln}` 包含空 catch 块，会静默忽略异常。",
                            "显式处理、记录或重抛捕获的异常。",
                        )

    return issues


def _merge_static_issues_into_axis(axis_res: dict, static_issues: list[dict] | None) -> None:
    """Deterministically merge 0-Token Phase 3.5 static AST issues into Standards axis with ±3-line dedup."""
    if not static_issues or not isinstance(axis_res, dict):
        return
    for sev_key, target_sev in (("p0_issues", "P0"), ("p1_issues", "P1")):
        existing = list(axis_res.get(sev_key) or [])
        existing_locs = [_parse_issue_location(json.dumps(x, ensure_ascii=False) if isinstance(x, dict) else str(x)) for x in existing]
        to_prepend: list[dict] = []
        for si in static_issues:
            if str(si.get("severity") or "P1").upper() != target_sev:
                continue
            s_loc = _parse_issue_location(str(si.get("location") or ""))
            dup = False
            if s_loc is not None:
                for e_loc in existing_locs:
                    if e_loc is not None and e_loc[0] == s_loc[0] and not (e_loc[2] < s_loc[1] - 3 or s_loc[2] < e_loc[1] - 3):
                        dup = True
                        break
            if not dup:
                to_prepend.append({
                    "location": str(si.get("location") or ""),
                    "title": f"[StaticAST:{si.get('rule', 'rule')}] {si.get('title', '')}",
                    "evidence": str(si.get("evidence") or ""),
                    "fix_criteria": str(si.get("fix_criteria") or ""),
                })
        if to_prepend:
            axis_res[sev_key] = [*to_prepend, *existing]
            axis_res["passed"] = False


def _has_high_risk_signals(requirement: str, diff_bundle: dict, tier: str) -> tuple[bool, str]:
    if str(tier or "").upper() == "L":
        return True, "tier_l"
    if _HIGH_RISK_REQ_RE.search(requirement or ""):
        return True, "high_risk_requirement_keyword"
    prod_patch = _extract_prod_patch_text(str(diff_bundle.get("full_patch") or ""), exclude_docs=True)
    added_prod_lines = "\n".join(
        ln[1:] for ln in prod_patch.splitlines() if ln.startswith("+") and not ln.startswith("+++")
    )
    m = _HIGH_RISK_DIFF_RE.search(added_prod_lines)
    if m:
        return True, f"high_risk_diff_signal({m.group(0)})"
    return False, "clean"


def _decide_lean_review_mode(
    *,
    tier: str,
    lean_review_policy: str,
    skip_impl: bool,
    p2_fix_mode: bool,
    force_dual_session_review: bool,
    gate_res: dict,
    oop_files: list[str],
    prod_changed_file_count: int,
    prod_patch_bytes: int,
    inc_prod_bytes: int,
    selected_p2_count: int,
    requirement: str,
    diff_bundle: dict,
    max_prod_files: int,
    max_prod_bytes: int,
    lean_dual_patch_bytes: int,
) -> tuple[str, str, str]:
    """Decide lean Phase 4 review routing: returns (mode, reason, escalate_target_model).

    Escalation policy (never downgrades, respects explicit user overrides at call site):
    - Tier L (non-P2, or P2 with direct diff/req high-risk signal): ``Gemini Neon (High)``
    - Tier L localized P2 without direct diff/req high-risk signal: ``Gemini Neon (Medium)``
    - Tier S/M with any high-risk requirement or diff signal: ``Gemini Neon (Medium)``
    - Clean Tier S/M: ``""`` (no escalation)
    """
    is_tier_l = str(tier or "").upper() == "L"
    high_risk, risk_reason = _has_high_risk_signals(requirement, diff_bundle, tier)
    if is_tier_l:
        if p2_fix_mode:
            direct_risk, _ = _has_high_risk_signals(requirement, diff_bundle, "M")
            escalate_model = "Gemini Neon (High)" if direct_risk else "Gemini Neon (Medium)"
        else:
            escalate_model = "Gemini Neon (High)"
    elif high_risk:
        escalate_model = "Gemini Neon (Medium)"
    else:
        escalate_model = ""

    if force_dual_session_review or (lean_dual_patch_bytes > 0 and prod_patch_bytes > lean_dual_patch_bytes):
        return "dual-session-parallel", "force_or_huge_patch", escalate_model

    if skip_impl:
        return "single-session-lean-defect", f"skip_impl_direct_review({risk_reason})", escalate_model

    if lean_review_policy != "auto":
        policy_reason = f"policy_{lean_review_policy}" + (f"+{risk_reason}" if high_risk else "")
        return "single-session-lean-defect", policy_reason, escalate_model

    has_executed_cmds = len(gate_res.get("cmd_results") or []) > 0 or bool(gate_res.get("pending_full_commands"))
    if (not gate_res.get("passed")) or (not has_executed_cmds) or bool(oop_files):
        risk_suffix = f", risk={risk_reason}" if high_risk else ""
        return (
            "single-session-lean-defect",
            f"gate_guard(passed={gate_res.get('passed')}, cmds={has_executed_cmds}, oop={len(oop_files)}{risk_suffix})",
            escalate_model,
        )

    if high_risk:
        return "single-session-lean-defect", f"high_risk_circuit_breaker({risk_reason})", escalate_model

    if p2_fix_mode:
        eff_p2_prod_bytes = inc_prod_bytes if inc_prod_bytes > 0 else prod_patch_bytes
        if selected_p2_count <= 4 and prod_changed_file_count <= max_prod_files and eff_p2_prod_bytes <= min(8000, max_prod_bytes):
            return "gate-only-skip-review", "lean_localized_p2_gate_pass", ""
        return "single-session-lean-defect", "lean_p2_exceeds_skip_threshold", ""

    if tier == "S":
        if prod_changed_file_count <= 2 and prod_patch_bytes <= min(8000, max_prod_bytes):
            return "gate-only-skip-review", "lean_tier_s_gate_pass", ""
        return "single-session-lean-defect", "lean_tier_s_exceeds_skip_threshold", ""

    if tier == "M":
        if prod_changed_file_count <= max_prod_files and prod_patch_bytes <= max_prod_bytes:
            return "gate-only-skip-review", "lean_tier_m_light_gate_pass", ""
        return "single-session-lean-defect", f"lean_tier_m_heavy(files={prod_changed_file_count}, bytes={prod_patch_bytes})", ""

    return "single-session-lean-defect", "lean_tier_l_mandatory_review", escalate_model or "Gemini Neon (High)"


def _format_timeout_failure(
    cmd: str,
    cmd_timeout: int,
    log_rel: str,
    partial_tail: str,
    timeout_arg_name: str = "full_verify_timeout_seconds",
) -> str:
    """Format a deterministic timeout failure with actionable hang-vs-slow-suite guidance."""
    if timeout_arg_name == "local_gate_timeout_seconds":
        hint = (
            f"(Hint: 当前超时的是快门禁命令，请区分两类超时原因：① 若命令已输出成功但进程因残留句柄/MessageChannel/定时器挂起不退出，"
            f"② 若业务代码无误、仅因快门禁正常耗时超过单命令 {cmd_timeout}s 上限——如需通过 `updated_full_verify_commands` 自愈，"
            f"必须返回包含全部全量校验覆盖的完整 `full_verify_commands` 列表（切勿仅回传修正后的快门禁子命令以免覆盖丢弃全量测试套件；"
            f"引擎会自动同步剔除失效的快门禁命令），且切勿仅在 `summary` 中口头说明而不回传，或由调用方调大 `{timeout_arg_name}`。)"
        )
    else:
        hint = (
            f"(Hint: 请区分两类超时原因：① 若命令已输出成功但进程因残留句柄/MessageChannel/定时器挂起不退出，"
            f"请在返回 JSON 的 `updated_full_verify_commands` 中为该命令补全显式退出如 `process.exit(0)`；"
            f"② 若业务代码无误、仅因测试套件正常耗时超过单命令 {cmd_timeout}s 上限，请在 "
            f"`updated_full_verify_commands` 中返回按包/模块拆分的等价无遗漏命令列表"
            f"（切勿仅在 `summary` 中口头说明而不回传 `updated_full_verify_commands`，否则下一轮仍会重复超时），"
            f"或由调用方调大 `{timeout_arg_name}`。)"
        )
    return (
        f"Verification command timed out (>{cmd_timeout}s): `{cmd}`\n"
        f"Log: `{log_rel}`\n"
        f"Partial output before timeout:\n{partial_tail}\n"
        f"{hint}"
    )


def _run_local_quality_gate(
    ws: Path,
    tdir: Path,
    round_num: int,
    attempt: int,
    impl_tests_passed: bool,
    verify_commands: list[str],
    diff_bundle: dict,
    planned_files: list[str],
    execute_commands: bool = True,
    cmd_timeout: int = DEFAULT_LOCAL_GATE_TIMEOUT_SECONDS,
    enable_static_ast_gate: bool = True,
    static_audit_collect: bool = False,
    timeout_arg_name: str = "local_gate_timeout_seconds",
) -> dict:
    """Phase 3.5: 0-Token deterministic local gate before ANY LLM Review."""
    failures: list[str] = []
    hard_non_cmd_failures: list[str] = []
    warnings: list[str] = []
    cmd_results: list[dict] = []
    timed_out_commands: list[str] = []
    failed_commands: list[str] = []
    static_issues: list[dict] = []

    # 1. git diff --check (conflict markers / whitespace errors)
    rc_chk, out_chk = _run_git(ws, ["diff", "--check", "--", ".", ":(exclude).handoff"])
    if rc_chk not in (0, 127) and out_chk.strip():
        msg = f"`git diff --check` detected issues:\n{out_chk.strip()[:1500]}"
        failures.append(msg)
        hard_non_cmd_failures.append(msg)

    # 2. Hardcoded secret scan on added lines grouped by diff file path
    secret_failures, secret_warnings = _scan_diff_for_secrets(diff_bundle)
    failures.extend(secret_failures)
    hard_non_cmd_failures.extend(secret_failures)
    warnings.extend(secret_warnings)

    # 2b. 0-Token Static AST rules on newly added/modified production code lines
    if enable_static_ast_gate:
        static_issues = _scan_diff_static_rules(ws, diff_bundle)
        if static_issues:
            if static_audit_collect:
                warnings.append(
                    f"Phase 3.5 Static AST audit collected {len(static_issues)} issue(s) to merge into Review report."
                )
            else:
                for si in static_issues:
                    msg = (
                        f"[StaticAST:{si['rule']}] {si['severity']} `{si['location']}` — {si['title']} | "
                        f"证据: {si['evidence']} | 修复标准: {si['fix_criteria']}"
                    )
                    failures.append(msg)
                    hard_non_cmd_failures.append(msg)

    # 3. Out-of-plan files check (warning injected into Review & Impl Handoff)
    planned_set = set(planned_files or [])
    changed = diff_bundle.get("changed_files") or []
    out_of_plan = sorted(f for f in changed if planned_set and f not in planned_set)
    if out_of_plan:
        warnings.append(f"Modified files outside Plan file list: {', '.join(out_of_plan)}")

    # 4. Run declared verification commands with live progress logs & compressed output
    if execute_commands and verify_commands:
        logs_dir = tdir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        total_cmds = len(verify_commands)
        for idx, cmd in enumerate(verify_commands, start=1):
            cmd_preview = cmd if len(cmd) <= 140 else (cmd[:137] + "...")
            log(f"[Local Gate R{round_num} Try {attempt}] running cmd {idx}/{total_cmds} (timeout={cmd_timeout}s): {cmd_preview}")
            t_cmd = time.monotonic()
            log_file = logs_dir / f"gate-r{round_num}-try{attempt}-cmd{idx}.log"
            try:
                proc = subprocess.run(
                    cmd,
                    shell=True,
                    cwd=str(ws),
                    capture_output=True,
                    text=True,
                    timeout=cmd_timeout,
                )
                elapsed = time.monotonic() - t_cmd
                rc = proc.returncode
                raw_log = (proc.stdout or "") + ("\n--- STDERR ---\n" + proc.stderr if proc.stderr else "")
                log_file.write_text(raw_log, encoding="utf-8")
                summary = _compress_cmd_output(proc.stdout, proc.stderr, rc)
                cmd_results.append({
                    "command": cmd,
                    "exit_code": rc,
                    "elapsed_seconds": round(elapsed, 2),
                    "summary": summary,
                    "log_path": str(log_file.relative_to(ws)),
                })
                log(f"[Local Gate R{round_num} Try {attempt}] cmd {idx}/{total_cmds} -> {'PASS' if rc == 0 else f'FAIL(exit={rc})'} ({elapsed:.1f}s)")
                if rc != 0:
                    failed_commands.append(cmd)
                    failures.append(
                        f"Verification command failed (exit={rc}): `{cmd}`\n"
                        f"Log: `{log_file.relative_to(ws)}`\n{summary}"
                    )
            except subprocess.TimeoutExpired as exc:
                elapsed = time.monotonic() - t_cmd
                timed_out_commands.append(cmd)
                failed_commands.append(cmd)
                partial_out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                partial_err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
                raw_log = partial_out + ("\n--- STDERR ---\n" + partial_err if partial_err else "")
                log_file.write_text(raw_log + f"\n--- TIMEOUT after {cmd_timeout}s ---\n", encoding="utf-8")
                partial_tail = _compress_cmd_output(partial_out, partial_err, 124, max_err_chars=1500)
                cmd_results.append({
                    "command": cmd,
                    "exit_code": 124,
                    "elapsed_seconds": round(elapsed, 2),
                    "summary": f"TIMEOUT (>{cmd_timeout}s)\n{partial_tail}",
                    "log_path": str(log_file.relative_to(ws)),
                })
                log(f"[Local Gate R{round_num} Try {attempt}] cmd {idx}/{total_cmds} -> TIMEOUT (>{cmd_timeout}s)")
                failures.append(
                    _format_timeout_failure(
                        cmd=cmd,
                        cmd_timeout=cmd_timeout,
                        log_rel=str(log_file.relative_to(ws)),
                        partial_tail=partial_tail,
                        timeout_arg_name=timeout_arg_name,
                    )
                )
            except Exception as exc:
                failed_commands.append(cmd)
                failures.append(f"Verification command error `{cmd}`: {exc}")

    # Deterministic local gate takes precedence over stale self-reported tests_passed=False
    # ONLY when at least one verify command actually executed, all passed, and no hard non-command failure exists.
    if not impl_tests_passed:
        if execute_commands and cmd_results and (not failed_commands) and (not hard_non_cmd_failures):
            override_msg = (
                "Work Agent reported tests_passed=False; overridden because all deterministic local gate commands passed."
            )
            warnings.append(override_msg)
            log(f"[Local Gate R{round_num} Try {attempt}] {override_msg}")
        else:
            failures.append("Work Agent reported `tests_passed=False`. All tests/checks must pass before Review.")

    cmd_failure_sigs = _extract_gate_cmd_failure_sigs(cmd_results)
    return {
        "passed": len(failures) == 0,
        "failures": failures,
        "hard_non_cmd_failures": hard_non_cmd_failures,
        "impl_reported_failed": not impl_tests_passed,
        "cmd_failure_sigs": cmd_failure_sigs,
        "env_blocker_only": False,
        "env_blocker_summary": "",
        "warnings": warnings,
        "out_of_plan_files": out_of_plan,
        "cmd_results": cmd_results,
        "timed_out_commands": timed_out_commands,
        "failed_commands": failed_commands,
        "static_issues": static_issues,
        "static_audit_collect": bool(static_audit_collect and bool(static_issues)),
    }


def _format_sibling_surgeon_guard(diff_bundle_arg: dict | None) -> str:
    """Format strict read-only boundary rule listing active sibling task files for Surgeon prompts."""
    if not isinstance(diff_bundle_arg, dict):
        return ""
    sib_files = list(diff_bundle_arg.get("sibling_excluded_files") or [])
    if not sib_files:
        return ""
    sib_map = diff_bundle_arg.get("sibling_excluded_map") or {}
    bullets = "\n".join(
        f"- `{f}` (sibling={sib_map.get(f, [])})"
        for f in sib_files
    )
    return (
        "\n\n## 活跃兄弟任务隔离文件（严禁建议或指挥修改）\n"
        f"{bullets}\n"
        "**硬规则**：严禁建议、指示或指挥修改上述任何活跃兄弟任务文件；"
        "若报错仅源于活跃兄弟任务在同包/同模块写入中的半成品文件，"
        "不得将其列为本任务 `target_files`，也不得下令跨边界修改。"
    )


def _match_path_in_error_text(text_norm: str, rel_path: str) -> bool:
    """Return True if normalized relative path appears as a distinct path token in error text."""
    p = _normalize_rel_path(rel_path)
    if not p or not text_norm:
        return False
    pattern = rf"(?<![A-Za-z0-9_-]){re.escape(p)}(?![A-Za-z0-9_.-])"
    return bool(re.search(pattern, text_norm))


def _detect_transient_sibling_gate_interference(
    gate_res: dict,
    diff_bundle: dict,
    task_scope_files: set[str],
    ws: Path | None = None,
) -> list[str]:
    """Return active sibling files referenced by a failed gate when no task file or hard non-cmd failure is hit."""
    if gate_res.get("hard_non_cmd_failures"):
        return []
    sib_files = [
        np for f in (diff_bundle.get("sibling_excluded_files") or [])
        if (np := _normalize_rel_path(str(f or "")))
    ]
    if not sib_files:
        return []
    chunks: list[str] = []
    for f in (gate_res.get("failures") or []):
        if f:
            chunks.append(str(f))
    for cr in (gate_res.get("cmd_results") or []):
        if not isinstance(cr, dict):
            continue
        if int(cr.get("exit_code") or 0) == 0:
            continue
        if cr.get("summary"):
            chunks.append(str(cr["summary"]))
        log_rel = str(cr.get("log_path") or "").strip()
        if ws is not None and log_rel:
            lp = ws / log_rel
            try:
                if lp.is_file():
                    raw = lp.read_text(encoding="utf-8", errors="replace")
                    if len(raw) > 32768:
                        raw = raw[:16384] + "\n" + raw[-16384:]
                    chunks.append(raw)
            except OSError:
                pass
    if not chunks:
        return []
    combined = "\n".join(chunks).replace("\\", "/")
    norm_scope = {_normalize_rel_path(str(p or "")) for p in (task_scope_files or set()) if _normalize_rel_path(str(p or ""))}
    sib_hits = sorted({p for p in sib_files if _match_path_in_error_text(combined, p)})
    if not sib_hits:
        return []
    own_hits = {p for p in norm_scope if _match_path_in_error_text(combined, p)}
    if own_hits:
        return []
    return sib_hits


class _ParallelFullGateTask:
    """Background runner for extra full_verify_commands overlapping with Phase 4 Review to preserve Work TTL."""

    def __init__(
        self,
        ws: Path,
        tdir: Path,
        round_num: int,
        attempt: int,
        commands: list[str],
        cmd_timeout: int,
    ) -> None:
        self.ws = ws
        self.tdir = tdir
        self.round_num = round_num
        self.attempt = attempt
        self.commands = list(commands or [])
        self.cmd_timeout = int(cmd_timeout)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._cancelled = threading.Event()
        self._done = threading.Event()
        self._thread: threading.Thread | None = None
        self._result: dict = {
            "passed": True,
            "cancelled": False,
            "failures": [],
            "cmd_results": [],
            "timed_out_commands": [],
            "failed_commands": [],
            "event_logs": [],
        }

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name=f"agy-pdd-full-gate-r{self.round_num}", daemon=True)
        self._thread.start()

    def is_done(self) -> bool:
        return self._done.is_set()

    def _terminate_proc(self, proc: subprocess.Popen) -> None:
        if os.name == "posix":
            # With start_new_session=True, pgid == proc.pid even after parent shell exits while grandchildren hold pipes
            pgid = proc.pid
            try:
                os.killpg(pgid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                if proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
            if proc.poll() is None:
                try:
                    proc.wait(timeout=1.5)
                except Exception:
                    pass
            else:
                time.sleep(0.05)
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            try:
                proc.wait(timeout=2.0)
            except Exception:
                pass
            return

        if proc.poll() is not None:
            return
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=2.0)
            except Exception:
                pass

    def _run(self) -> None:
        failures: list[str] = []
        cmd_results: list[dict] = []
        timed_out_commands: list[str] = []
        failed_commands: list[str] = []
        event_logs: list[str] = []
        logs_dir = self.tdir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        total_cmds = len(self.commands)
        try:
            for idx, cmd in enumerate(self.commands, start=1):
                if self._cancelled.is_set():
                    break
                cmd_preview = cmd if len(cmd) <= 140 else (cmd[:137] + "...")
                event_logs.append(
                    f"[Local Gate R{self.round_num} Try {self.attempt} Full] running cmd {idx}/{total_cmds} "
                    f"(timeout={self.cmd_timeout}s): {cmd_preview}"
                )
                t_cmd = time.monotonic()
                log_file = logs_dir / f"gate-r{self.round_num}-try{self.attempt}-full-cmd{idx}.log"
                proc: subprocess.Popen | None = None
                try:
                    with self._lock:
                        if self._cancelled.is_set():
                            break
                        proc = subprocess.Popen(
                            cmd,
                            shell=True,
                            cwd=str(self.ws),
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            start_new_session=(os.name == "posix"),
                        )
                        self._proc = proc
                    try:
                        stdout, stderr = proc.communicate(timeout=self.cmd_timeout)
                        elapsed = time.monotonic() - t_cmd
                        if self._cancelled.is_set():
                            break
                        rc = proc.returncode if proc.returncode is not None else 1
                        raw_log = (stdout or "") + ("\n--- STDERR ---\n" + stderr if stderr else "")
                        log_file.write_text(raw_log, encoding="utf-8")
                        summary = _compress_cmd_output(stdout or "", stderr or "", rc)
                        cmd_results.append({
                            "command": cmd,
                            "exit_code": rc,
                            "elapsed_seconds": round(elapsed, 2),
                            "summary": summary,
                            "log_path": str(log_file.relative_to(self.ws)),
                        })
                        event_logs.append(
                            f"[Local Gate R{self.round_num} Try {self.attempt} Full] cmd {idx}/{total_cmds} -> "
                            f"{'PASS' if rc == 0 else f'FAIL(exit={rc})'} ({elapsed:.1f}s)"
                        )
                        if rc != 0:
                            failed_commands.append(cmd)
                            failures.append(
                                f"Verification command failed (exit={rc}): `{cmd}`\n"
                                f"Log: `{log_file.relative_to(self.ws)}`\n{summary}"
                            )
                    except subprocess.TimeoutExpired:
                        elapsed = time.monotonic() - t_cmd
                        self._terminate_proc(proc)
                        try:
                            partial_out, partial_err = proc.communicate(timeout=2.0)
                        except Exception:
                            partial_out, partial_err = "", ""
                        if self._cancelled.is_set():
                            break
                        timed_out_commands.append(cmd)
                        failed_commands.append(cmd)
                        raw_log = (partial_out or "") + ("\n--- STDERR ---\n" + partial_err if partial_err else "")
                        log_file.write_text(raw_log + f"\n--- TIMEOUT after {self.cmd_timeout}s ---\n", encoding="utf-8")
                        partial_tail = _compress_cmd_output(partial_out or "", partial_err or "", 124, max_err_chars=1500)
                        cmd_results.append({
                            "command": cmd,
                            "exit_code": 124,
                            "elapsed_seconds": round(elapsed, 2),
                            "summary": f"TIMEOUT (>{self.cmd_timeout}s)\n{partial_tail}",
                            "log_path": str(log_file.relative_to(self.ws)),
                        })
                        event_logs.append(
                            f"[Local Gate R{self.round_num} Try {self.attempt} Full] cmd {idx}/{total_cmds} -> "
                            f"TIMEOUT (>{self.cmd_timeout}s)"
                        )
                        failures.append(
                            _format_timeout_failure(
                                cmd=cmd,
                                cmd_timeout=self.cmd_timeout,
                                log_rel=str(log_file.relative_to(self.ws)),
                                partial_tail=partial_tail,
                                timeout_arg_name="full_verify_timeout_seconds",
                            )
                        )
                except Exception as exc:
                    if proc is not None:
                        self._terminate_proc(proc)
                    if not self._cancelled.is_set():
                        failed_commands.append(cmd)
                        failures.append(f"Verification command error `{cmd}`: {exc}")
                finally:
                    if proc is not None:
                        if proc.poll() is None or self._cancelled.is_set():
                            self._terminate_proc(proc)
                        for stream in (proc.stdout, proc.stderr):
                            if stream is not None:
                                try:
                                    stream.close()
                                except Exception:
                                    pass
                    with self._lock:
                        if self._proc is proc:
                            self._proc = None
        finally:
            self._result = {
                "passed": (not self._cancelled.is_set()) and len(failures) == 0,
                "cancelled": self._cancelled.is_set(),
                "failures": failures,
                "hard_non_cmd_failures": [],
                "cmd_failure_sigs": _extract_gate_cmd_failure_sigs(cmd_results),
                "cmd_results": cmd_results,
                "timed_out_commands": timed_out_commands,
                "failed_commands": failed_commands,
                "event_logs": event_logs,
            }
            self._done.set()

    def wait_sync(self, timeout: float | None = None) -> dict | None:
        if self._done.wait(timeout=timeout):
            return dict(self._result)
        return None

    async def await_result(self) -> dict:
        if not self._done.is_set():
            await asyncio.to_thread(self._done.wait)
        return dict(self._result)

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            self._terminate_proc(proc)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)


def _sync_fast_verify_commands_on_adopt(
    fast_cmds: list[str],
    old_full_cmds: list[str],
    new_full_cmds: list[str],
    prev_failed_cmd_sigs: set[str] | None = None,
) -> tuple[list[str], bool]:
    """Sync fast_verify_cmds when Work Agent self-heals full_verify_commands.

    Removes fast commands that were either superseded out of old_full_cmds or failed on
    the preceding gate attempt (unless still present in new_full_cmds). When all fast
    entries were stale, falls back to new_full_cmds so _split_gate_commands will not keep
    executing an obsolete failing command ahead of the adopted replacement.
    """
    clean_fast = [str(c).strip() for c in (fast_cmds or []) if str(c).strip()]
    clean_new = [str(c).strip() for c in (new_full_cmds or []) if str(c).strip()]
    if not clean_fast or not clean_new:
        return clean_fast, False
    old_full_sigs = {_normalize_verify_cmd_sig(c) for c in (old_full_cmds or []) if _normalize_verify_cmd_sig(c)}
    new_full_sigs = {_normalize_verify_cmd_sig(c) for c in clean_new if _normalize_verify_cmd_sig(c)}
    removed_full_sigs = old_full_sigs - new_full_sigs
    stale_sigs = (removed_full_sigs | (set(prev_failed_cmd_sigs) if prev_failed_cmd_sigs else set())) - new_full_sigs
    if not stale_sigs:
        return clean_fast, False
    remaining = [c for c in clean_fast if _normalize_verify_cmd_sig(c) not in stale_sigs]
    if len(remaining) == len(clean_fast):
        return clean_fast, False
    synced = remaining if remaining else list(clean_new)
    return synced, synced != clean_fast


def _split_gate_commands(
    fast_cmds: list[str],
    full_cmds: list[str],
    local_gate_mode: str = "auto",
    execute_commands: bool = True,
) -> tuple[list[str], list[str]]:
    """Split gate commands into (synchronous pre-review cmds, parallel full cmds)."""
    clean_full = [str(c).strip() for c in (full_cmds or []) if str(c).strip()]
    clean_fast = [str(c).strip() for c in (fast_cmds or []) if str(c).strip()]
    if (not execute_commands) or local_gate_mode == "serial" or (not clean_fast) or (not clean_full):
        return clean_full, []
    fast_sigs = {_normalize_verify_cmd_sig(c) for c in clean_fast if _normalize_verify_cmd_sig(c)}
    extra_full = [c for c in clean_full if _normalize_verify_cmd_sig(c) not in fast_sigs]
    if not extra_full:
        return clean_full, []
    return clean_fast, extra_full


def _merge_gate_results(base_gate: dict, full_res: dict) -> dict:
    """Merge completed parallel full_verify results into a Round's gate_res dict."""
    merged = dict(base_gate or {})
    merged["failures"] = list(merged.get("failures") or []) + list(full_res.get("failures") or [])
    merged["hard_non_cmd_failures"] = (
        list(merged.get("hard_non_cmd_failures") or []) + list(full_res.get("hard_non_cmd_failures") or [])
    )
    merged_sigs = dict(merged.get("cmd_failure_sigs") or {})
    merged_sigs.update(full_res.get("cmd_failure_sigs") or _extract_gate_cmd_failure_sigs(full_res.get("cmd_results") or []))
    merged["cmd_failure_sigs"] = merged_sigs
    merged["cmd_results"] = list(merged.get("cmd_results") or []) + list(full_res.get("cmd_results") or [])
    merged["timed_out_commands"] = list(merged.get("timed_out_commands") or []) + list(full_res.get("timed_out_commands") or [])
    merged["failed_commands"] = list(merged.get("failed_commands") or []) + list(full_res.get("failed_commands") or [])
    merged["pending_full_commands"] = []
    merged["passed"] = (not full_res.get("cancelled")) and len(merged["failures"]) == 0
    return merged


def _format_local_gate_summary(gate_res: dict) -> str:
    """Format compact, deterministic Phase 3.5 local gate summary for shared static prefix."""
    passed = bool(gate_res.get("passed"))
    warnings = gate_res.get("warnings") or ["无"]
    env_only_suffix = " (known_env_blocker_only=True)" if gate_res.get("env_blocker_only") else ""
    lines = [f"Local Gate Passed: {passed}{env_only_suffix} | Warnings: {warnings}"]
    if gate_res.get("env_blocker_only") and gate_res.get("env_blocker_summary"):
        lines.append(
            f"- 已知宿主机环境阻塞（已由独立 Surgeon 核验与本次 Diff 无关；0 新增代码回归，请 Reviewer 复核）: "
            f"{str(gate_res['env_blocker_summary'])[:320]}"
        )
    cmd_results = gate_res.get("cmd_results") or []
    has_passed_cmd = False
    for cr in cmd_results:
        if not isinstance(cr, dict):
            continue
        raw_cmd = str(cr.get("command") or "")
        cmd_disp = (raw_cmd[:117] + "...") if len(raw_cmd) > 120 else raw_cmd
        raw_rc = cr.get("exit_code")
        rc = int(raw_rc) if raw_rc is not None else -1
        if rc == 0:
            has_passed_cmd = True
            status_str = "PASS"
        else:
            status_str = f"FAIL(exit={rc})"
        elapsed = float(cr.get("elapsed_seconds") or 0.0)
        log_path = str(cr.get("log_path") or "")
        lines.append(f"- 已执行校验命令: `{cmd_disp}` -> {status_str} ({elapsed:.1f}s, log: `{log_path}`)")
    pending_full = [str(c).strip() for c in (gate_res.get("pending_full_commands") or []) if str(c).strip()]
    if pending_full:
        lines.append(
            f"- 并行运行中的全量门禁命令（Phase 4 结束后确定性汇合且必须通过后才允许 APPROVED/Closeout，严禁在 Reviewer 内重复执行）: {pending_full}"
        )
    if has_passed_cmd:
        lines.append(
            "（以上标注 PASS 的本地门禁命令已基于本轮最新代码快照真实执行通过，非有充分怀疑或最小定向复现需要，"
            "严禁重复运行上述全量校验命令；如需查看输出请直接按需读取对应 log 文件）"
        )
    return "\n".join(lines)


_CONTRACT_LINE_RE = re.compile(
    r"`[^`]+`|\b(?:def|class|interface|type|func)\s+\w+|->|\w+\s*\([^)]*=|\bAC-\d+\b|\b[A-Z]{2,}_[A-Z0-9_]+\b|Error\b|Exception\b"
)


def _build_original_requirement_excerpt(
    requirement: str,
    *,
    task_id: str = "",
    max_chars: int = 6000,
) -> str:
    """Build a bounded excerpt of the original user requirement for downstream Work/Spec agents.

    Prevents Planner compression ('telephone game') from silently dropping explicit API signatures,
    parameter names (positional vs keyword), return types, constants, or domain invariants.
    """
    raw = str(requirement or "").strip()
    if not raw or max_chars <= 0:
        return ""
    if task_id and raw == str(task_id).strip():
        return ""
    if len(raw) <= max_chars:
        return raw

    head_budget = max(400, int(max_chars * 0.65))
    head = raw[:head_budget]
    last_nl = head.rfind("\n")
    if last_nl > head_budget // 2:
        head = head[:last_nl]
    tail = raw[len(head):]
    contract_lines: list[str] = []
    seen_lines: set[str] = set()
    used_tail = 0
    tail_budget = max(200, max_chars - len(head) - 180)
    for ln in tail.splitlines():
        s = ln.strip()
        if not s or not _CONTRACT_LINE_RE.search(s):
            continue
        if s in seen_lines:
            continue
        if used_tail + len(s) + 1 > tail_budget:
            break
        seen_lines.add(s)
        contract_lines.append(s)
        used_tail += len(s) + 1
    if contract_lines:
        return (
            f"{head}\n\n... [原始需求较长，后文已折叠并保留关键接口/签名/契约行] ...\n"
            + "\n".join(contract_lines)
        )
    return head + "\n... [原始需求较长已截断，请结合上方规划文档核验]"


def _build_compact_plan_summary(plan_text: str, plan_path_str: str, max_chars: int = 3500) -> str:
    """Compact long plan markdown to numbered AC lines + file path to avoid downstream token amplification."""
    if len(plan_text) <= max_chars:
        return plan_text
    ac_lines = [
        line.strip()
        for line in plan_text.splitlines()
        if re.search(r"\bAC-\d+\b", line)
    ]
    if ac_lines:
        summary = (
            f"（完整规划较长，已精简为 AC 摘要；完整文件位于 `{plan_path_str}`，仅按需有界 `read_file`）\n"
            + "\n".join(ac_lines[:40])
        )
        if len(summary) > max_chars:
            summary = summary[:max_chars] + f"\n... [truncated; full plan at `{plan_path_str}`]"
        return summary
    return (
        plan_text[:max_chars]
        + f"\n... [truncated; full plan at `{plan_path_str}`，仅按需有界 `read_file`]"
    )


def _strip_volatile_plan_headers(plan_text: str) -> str:
    """Remove volatile timestamp lines so static prefix stays byte-stable across turns/sessions."""
    return "\n".join(
        line for line in plan_text.splitlines()
        if not re.match(r"^\s*-\s*\*\*(Created At|Updated At)\*\*:", line, flags=re.IGNORECASE)
    ).strip()


def _format_structured_issues(items: list, axis_tag: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items or []:
        if isinstance(item, dict):
            loc = str(item.get("location") or item.get("file") or "").strip()
            title = str(item.get("title") or item.get("description") or "").strip()
            evidence = str(item.get("evidence") or "").strip()
            fix = str(item.get("fix_criteria") or "").strip()
            parts = [p for p in (f"`{loc}`" if loc else "", title) if p]
            line = " — ".join(parts) if parts else json.dumps(item, ensure_ascii=False)
            if evidence:
                line += f" | 证据: {evidence}"
            if fix:
                line += f" | 修复标准: {fix}"
        else:
            line = str(item).strip()
        if not line:
            continue
        if not (line.startswith("[Standards]") or line.startswith("[Spec]")):
            line = f"[{axis_tag}] {line}"
        key = re.sub(r"\s+", " ", line).lower()
        if key not in seen:
            seen.add(key)
            out.append(line)
    return out


def _normalize_verify_cmd_sig(cmd: str) -> str:
    return re.sub(r"\s+", " ", str(cmd or "").strip())


def _resolve_workspace_root(
    wf_args: dict | None,
    workspaces,
    *,
    cwd: Path | None = None,
) -> tuple[Path, str, Path | None]:
    """Resolve target workspace root honoring explicit args > run_workflow(Cwd=...) > WORKSPACES[0].

    Antigravity's run_workflow runtime sets process CWD to `Cwd` when explicitly passed,
    else `WORKSPACES[0]`. Checking `WORKSPACES[0]` first previously shadowed explicit `Cwd`.
    """
    ws_list: list[Path] = []
    for raw_ws in (workspaces or ()):
        s = str(raw_ws or "").strip()
        if s:
            ws_list.append(Path(s).expanduser().resolve())
    primary_ws = ws_list[0] if ws_list else None

    explicit_raw = str((wf_args or {}).get("workspace_root") or (wf_args or {}).get("workspace_path") or "").strip()
    if explicit_raw:
        explicit_path = Path(explicit_raw).expanduser().resolve()
        if not explicit_path.is_dir():
            raise FileNotFoundError(
                f"Explicit workspace_root does not exist or is not a directory: {explicit_path}"
            )
        return explicit_path, "explicit_arg", primary_ws

    cwd_path = (Path(cwd) if cwd is not None else Path.cwd()).expanduser().resolve()
    if not ws_list:
        return cwd_path, "cwd", None
    if cwd_path == primary_ws:
        return primary_ws, "default", primary_ws
    if cwd_path in ws_list:
        return cwd_path, "cwd_workspace", primary_ws

    invalid_exact: set[Path] = {Path("/").resolve(), Path.home().resolve()}
    for exact_sys in ("/tmp", "/var"):
        try:
            p_sys = Path(exact_sys)
            if p_sys.exists():
                invalid_exact.add(p_sys.resolve())
        except Exception:
            pass
    invalid_prefixes: list[Path] = []
    for pref_sys in ("/Applications", "/System", "/usr"):
        try:
            p_pref = Path(pref_sys)
            if p_pref.exists():
                invalid_prefixes.append(p_pref.resolve())
        except Exception:
            pass
    is_invalid_cwd = (
        (not cwd_path.is_dir())
        or (cwd_path.parent == cwd_path)
        or (cwd_path in invalid_exact)
        or any(cwd_path == pref or pref in cwd_path.parents for pref in invalid_prefixes)
    )
    if not is_invalid_cwd:
        return cwd_path, "cwd_override", primary_ws
    return primary_ws, "workspaces_fallback", primary_ws


_FAILURE_SIGNAL_LINE_RE = re.compile(
    r"(?:^|\s)(?:FAIL:|ERROR:|FAILED\b|E\s+|panic:)|"
    r"\b(?:AssertionError|ValueError|TypeError|KeyError|AttributeError|ImportError|"
    r"ModuleNotFoundError|SyntaxError|NameError|RuntimeError|PermissionError|"
    r"FileNotFoundError|OSError|ConnectionError|ConnectionRefusedError|Error:|Exception:)|"
    r'"errors"|源码未挂载|文件系统并非只读',
    flags=re.IGNORECASE,
)
_VOLATILE_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b")
_VOLATILE_DUR_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|sec|secs|seconds)\b", flags=re.IGNORECASE)
_VOLATILE_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_VOLATILE_HEX_RE = re.compile(r"\b0x[0-9a-fA-F]{4,}\b")
_VOLATILE_TMP_RE = re.compile(r"(?:/private)?(?:/tmp|/var/folders)/[^\s'\"`,;)\]]+")


def _normalize_failure_text(summary: str) -> str:
    raw_lines = [ln.strip() for ln in str(summary or "").splitlines() if ln.strip()]
    signal_lines = [ln for ln in raw_lines if _FAILURE_SIGNAL_LINE_RE.search(ln)]
    selected = signal_lines if signal_lines else raw_lines[-12:]
    cleaned: list[str] = []
    seen: set[str] = set()
    for ln in selected:
        norm = _VOLATILE_TS_RE.sub("<TS>", ln)
        norm = _VOLATILE_DUR_RE.sub("<DUR>", norm)
        norm = _VOLATILE_UUID_RE.sub("<UUID>", norm)
        norm = _VOLATILE_HEX_RE.sub("<HEX>", norm)
        norm = _VOLATILE_TMP_RE.sub("<TMP>", norm)
        norm = re.sub(r"\s+", " ", norm).strip()
        if norm and norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
    return "\n".join(cleaned)[:2000]


def _normalize_cmd_failure_signature(cmd: str, exit_code: int, summary: str) -> str:
    cmd_sig = _normalize_verify_cmd_sig(cmd)
    norm_err = _normalize_failure_text(summary)
    err_hash = hashlib.sha256(norm_err.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"{cmd_sig}|rc={int(exit_code)}|{err_hash}"


def _extract_gate_cmd_failure_sigs(cmd_results: list[dict] | None) -> dict[str, dict]:
    sigs: dict[str, dict] = {}
    for cr in (cmd_results or []):
        if not isinstance(cr, dict):
            continue
        raw_rc = cr.get("exit_code")
        rc = int(raw_rc) if raw_rc is not None else -1
        if rc in (0, 124):
            continue
        cmd = str(cr.get("command") or "").strip()
        if not cmd:
            continue
        summary = str(cr.get("summary") or "")
        sig = _normalize_cmd_failure_signature(cmd, rc, summary)
        sigs[sig] = {
            "command": cmd,
            "cmd_sig": _normalize_verify_cmd_sig(cmd),
            "exit_code": rc,
            "log_path": str(cr.get("log_path") or ""),
            "preview": summary[:400],
        }
    return sigs


def _evaluate_known_env_gate_failures(gate_res: dict | None, known_env_map: dict | None) -> dict:
    g = gate_res if isinstance(gate_res, dict) else {}
    known = known_env_map if isinstance(known_env_map, dict) else {}
    hard_non_cmd = list(g.get("hard_non_cmd_failures") or [])
    timed_out = list(g.get("timed_out_commands") or [])
    cmd_sigs = g.get("cmd_failure_sigs")
    if not isinstance(cmd_sigs, dict):
        cmd_sigs = _extract_gate_cmd_failure_sigs(g.get("cmd_results") or [])
    matched_sigs = [s for s in cmd_sigs if s in known]
    unmatched_sigs = [s for s in cmd_sigs if s not in known]
    env_only = (
        (not hard_non_cmd)
        and (not timed_out)
        and bool(cmd_sigs)
        and (len(unmatched_sigs) == 0)
    )
    return {
        "env_only": env_only,
        "matched_sigs": matched_sigs,
        "unmatched_sigs": unmatched_sigs,
        "hard_non_cmd": hard_non_cmd,
        "timed_out": timed_out,
        "cmd_sigs": cmd_sigs,
    }


def _record_surgeon_env_blockers(
    known_env_map: dict,
    gate_res: dict | None,
    surgeon_res: dict | None,
    *,
    verified_by: str,
    round_num: int,
) -> list[str]:
    """Persist Surgeon-verified env blocker fingerprints with strict Fail-Closed guards."""
    if not isinstance(surgeon_res, dict) or not isinstance(gate_res, dict):
        return []
    category = str(surgeon_res.get("failure_category") or "code_defect").strip().lower()
    if category != "env_blocker":
        return []
    if gate_res.get("hard_non_cmd_failures") or gate_res.get("timed_out_commands"):
        return []
    cmd_sigs = gate_res.get("cmd_failure_sigs")
    if not isinstance(cmd_sigs, dict):
        cmd_sigs = _extract_gate_cmd_failure_sigs(gate_res.get("cmd_results") or [])
    if not cmd_sigs:
        return []
    declared_cmds = [
        _normalize_verify_cmd_sig(c)
        for c in (surgeon_res.get("env_blocker_commands") or [])
        if _normalize_verify_cmd_sig(c)
    ]
    recorded: list[str] = []
    root_cause = str(surgeon_res.get("root_cause") or "").strip()[:600]
    for sig, meta in cmd_sigs.items():
        csig = str(meta.get("cmd_sig") or "")
        if declared_cmds:
            matched = any(dc == csig or (len(dc) >= 6 and (dc in csig or csig in dc)) for dc in declared_cmds)
            if not matched:
                continue
        known_env_map[sig] = {
            "command": str(meta.get("command") or ""),
            "exit_code": int(meta.get("exit_code") or 1),
            "root_cause": root_cause,
            "verified_by": verified_by,
            "round": int(round_num),
            "recorded_at": _utc_now(),
        }
        recorded.append(sig)
    return recorded


def _check_invalid_unittest_k_expr(cmd: str) -> str | None:
    """Reject pytest-style boolean expressions (not/and/or) passed to Python unittest -k."""
    if not cmd or not re.search(r"\bunittest\b", cmd):
        return None
    exprs: list[str] = []
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        tokens = list(lexer)
        segments: list[list[str]] = [[]]
        for tok in tokens:
            if tok and all(ch in ";&|" for ch in tok):
                segments.append([])
            else:
                segments[-1].append(tok)
        for seg in segments:
            if not any(re.search(r"\bunittest\b", t) for t in seg):
                continue
            i = 0
            while i < len(seg):
                tok = seg[i]
                if tok == "-k" and i + 1 < len(seg):
                    exprs.append(seg[i + 1])
                    i += 2
                    continue
                if tok.startswith("-k="):
                    exprs.append(tok[3:])
                elif tok.startswith("-k") and len(tok) > 2:
                    exprs.append(tok[2:])
                i += 1
    except ValueError:
        for seg in re.split(r"\s*(?:&&|\|\||;|\|)\s*", cmd):
            if not re.search(r"\bunittest\b", seg):
                continue
            for m in re.finditer(r"(?:^|\s)-k(?:=|\s+)?(?:\"([^\"]+)\"|'([^']+)'|(\S+))", seg):
                exprs.append(m.group(1) or m.group(2) or m.group(3) or "")
    for expr in exprs:
        if re.search(r"(?:^|\s)not\s+|\s+(?:and|or)\s+", expr, flags=re.IGNORECASE):
            return (
                f"Invalid unittest -k expression {expr!r} in command {cmd!r}: Python unittest -k only "
                f"supports substring/fnmatch patterns, not pytest boolean operators (not/and/or). "
                f"Use explicit test module/file paths or switch to pytest."
            )
    return None


PLAN_MAX_RECOMMENDED_CHARS = 7500


def _validate_plan_contract(ws: Path, plan_md: str, planned_files: list[str], fast_cmds: list[str], full_cmds: list[str], parallel_groups: list[dict], target_ranges: list[str] | None = None, callee_ranges: list[str] | None = None) -> dict:
    ac_ids = sorted(set(re.findall(r"\bAC-\d+\b", plan_md)))
    warnings: list[str] = []
    if not ac_ids:
        warnings.append("Plan missing numbered AC items (AC-1, AC-2...).")
    plan_chars = len(plan_md or "")
    if plan_chars > PLAN_MAX_RECOMMENDED_CHARS:
        warnings.append(
            f"Plan markdown length ({plan_chars} chars) exceeds recommended budget ({PLAN_MAX_RECOMMENDED_CHARS} chars); "
            "keep concise to avoid downstream multi-agent context amplification."
        )
    norm_files: list[str] = []
    missing_existing: list[str] = []
    for raw in planned_files or []:
        entry = str(raw).strip()
        if not entry:
            continue
        is_new = entry.startswith("new:") or entry.startswith("create:") or "(new)" in entry.lower()
        clean = re.sub(r"^(new:|create:)\s*", "", entry, flags=re.IGNORECASE).split(" ", 1)[0].strip("`")
        if clean:
            norm_files.append(clean)
            if not is_new and not (ws / clean).exists():
                missing_existing.append(clean)
    if missing_existing:
        warnings.append(f"Planned existing file(s) missing: {', '.join(missing_existing)}")

    placeholder = ("<command>", "<test command>", "<lint", "运行测试", "运行相关测试", "tbd", "todo")
    clean_fast: list[str] = []
    for c in (fast_cmds or []):
        if not isinstance(c, str) or not c.strip() or any(p in c.lower() for p in placeholder):
            continue
        cmd = c.strip()
        err = _check_invalid_unittest_k_expr(cmd)
        if err:
            warnings.append(err)
            continue
        clean_fast.append(cmd)
    clean_full: list[str] = []
    for c in (full_cmds or []):
        if not isinstance(c, str) or not c.strip() or any(p in c.lower() for p in placeholder):
            continue
        cmd = c.strip()
        err = _check_invalid_unittest_k_expr(cmd)
        if err:
            warnings.append(err)
            continue
        clean_full.append(cmd)

    valid_groups: list[dict] = []
    seen_files: set[str] = set()
    overlap = False
    for idx, g in enumerate(parallel_groups or []):
        if not isinstance(g, dict):
            continue
        g_files = [str(f).strip() for f in (g.get("files") or []) if str(f).strip()]
        if not g_files:
            continue
        if seen_files.intersection(g_files):
            overlap = True
        seen_files.update(g_files)
        valid_groups.append({"name": str(g.get("name") or f"group-{idx + 1}"), "files": g_files, "goal": str(g.get("goal") or "")})
    if overlap:
        warnings.append("Overlapping parallel_groups detected; falling back to single Work Agent.")
        valid_groups = []

    clean_target_ranges = [
        str(r).strip()
        for r in (target_ranges or [])
        if isinstance(r, str) and str(r).strip()
    ]
    clean_callee_ranges = [
        str(r).strip()
        for r in (callee_ranges or [])
        if isinstance(r, str) and str(r).strip()
    ]

    return {
        "contract_ok": len(warnings) == 0,
        "warnings": warnings,
        "plan_chars": plan_chars,
        "ac_ids": ac_ids,
        "planned_files": sorted(set(norm_files)),
        "missing_existing_files": missing_existing,
        "fast_verify_commands": clean_fast,
        "full_verify_commands": clean_full,
        "parallel_groups": valid_groups,
        "target_ranges": clean_target_ranges,
        "callee_ranges": clean_callee_ranges,
    }


def _coerce_str_list(raw) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        s = raw.strip()
        return [s] if s else []
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if x is not None and str(x).strip()]
    return []


def _extract_markdown_title(plan_md: str, max_chars: int = 80) -> str:
    """Extract first Markdown heading (or first non-empty line) as a clean fallback title."""
    first_non_empty = ""
    for line in (plan_md or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if not first_non_empty:
            first_non_empty = s
        if s.startswith("#"):
            cleaned = re.sub(r"^#+\s*", "", s).strip()
            if cleaned:
                return cleaned[:max_chars]
    return first_non_empty[:max_chars]


def _prepare_inline_b2_plan_contract(
    ws: Path,
    plan_content: str,
    wf_args: dict,
    standards_excerpt: str = "",
) -> dict:
    """Validate inline B2 plan_content + args in Phase 0 before writing any .handoff files."""
    raw_planned = _coerce_str_list(wf_args.get("planned_files"))
    raw_verify_fallback = _coerce_str_list(wf_args.get("verify_commands"))
    raw_fast = _coerce_str_list(wf_args.get("fast_verify_commands")) or list(raw_verify_fallback)
    raw_full = _coerce_str_list(wf_args.get("full_verify_commands")) or list(raw_verify_fallback) or list(raw_fast)
    raw_target_ranges = _coerce_str_list(wf_args.get("target_ranges"))
    raw_callee_ranges = _coerce_str_list(wf_args.get("callee_ranges"))
    raw_parallel_groups = (
        list(wf_args.get("parallel_groups") or [])
        if isinstance(wf_args.get("parallel_groups"), list)
        else []
    )
    contract = _validate_plan_contract(
        ws,
        plan_content,
        raw_planned,
        raw_fast,
        raw_full,
        raw_parallel_groups,
        target_ranges=raw_target_ranges,
        callee_ranges=raw_callee_ranges,
    )
    if not contract["ac_ids"]:
        raise ValueError(
            "Inline B2 plan_content must include numbered acceptance criteria (AC-1, AC-2...) "
            "to pass deterministic contract validation."
        )
    if contract["missing_existing_files"]:
        raise ValueError(
            "Inline B2 planned_files contains missing existing file(s) "
            f"(prefix newly created files with 'new:'): {', '.join(contract['missing_existing_files'])}"
        )
    if raw_fast and not contract["fast_verify_commands"]:
        reason = "; ".join(contract["warnings"]) or "placeholder or invalid verify command"
        raise ValueError(f"Inline B2 fast_verify_commands rejected by contract validation: {reason}")
    if raw_full and not contract["full_verify_commands"]:
        reason = "; ".join(contract["warnings"]) or "placeholder or invalid verify command"
        raise ValueError(f"Inline B2 full_verify_commands rejected by contract validation: {reason}")
    if not raw_fast and not raw_full:
        disc_fast, disc_full = _discover_verify_commands(ws, standards_excerpt)
        if disc_fast or disc_full:
            contract["fast_verify_commands"] = disc_fast
            contract["full_verify_commands"] = disc_full or disc_fast
    return contract


def _persist_state(ws: Path, tid: str, state: dict) -> Path:
    tdir = ws / ".handoff" / tid
    tdir.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _utc_now()
    state_path = tdir / "state.json"
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ptr_path = ws / ".handoff" / ".active-workflow.json"
    ptr_path.write_text(
        json.dumps({"task_id": tid, "state_path": str(state_path), "updated_at": state["updated_at"]}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return state_path


def _write_impl_handoff(
    ws: Path,
    tid: str,
    round_num: int,
    state: dict,
    impl_res: dict,
    diff_bundle: dict,
    gate_res: dict | None = None,
    preserve_suggested_commit: bool = False,
    preserve_status: bool = False,
) -> str:
    tdir = ws / ".handoff" / tid
    impl_file = tdir / f"02-impl-handoff-r{round_num}.md"
    raw_impl_md = str(impl_res.get("impl_markdown") or "").strip()
    raw_summary = str(impl_res.get("summary") or "").strip()
    if raw_impl_md:
        body = raw_impl_md
    else:
        changed_list = diff_bundle.get("changed_files") or []
        changed_line = (
            f"\n\n- **变更文件 ({len(changed_list)})**: "
            + ", ".join(f"`{f}`" for f in changed_list[:20])
            + (f" (+{len(changed_list) - 20} more)" if len(changed_list) > 20 else "")
            if changed_list
            else ""
        )
        if raw_summary:
            body = f"# Implementation Handoff (Round {round_num})\n\n{raw_summary}{changed_line}"
        else:
            body = f"# Implementation Handoff (Round {round_num}){changed_line}"
    appendix = ["\n\n---\n## 附录：自动采集的 Git 变更与本地门禁"]
    if diff_bundle.get("branch"):
        appendix.append(f"- **Branch**: `{diff_bundle['branch']}`")
    if diff_bundle.get("status"):
        appendix.append(f"\n### `git status --porcelain`\n```text\n{diff_bundle['status']}\n```")
    if diff_bundle.get("diff_stat"):
        appendix.append(f"\n### `git diff --stat` (Unstaged)\n```text\n{diff_bundle['diff_stat']}\n```")
    if diff_bundle.get("staged_diff_stat"):
        appendix.append(f"\n### `git diff --cached --stat` (Staged)\n```text\n{diff_bundle['staged_diff_stat']}\n```")
    if diff_bundle.get("untracked_files"):
        appendix.append("\n### 新增未跟踪文件\n" + "\n".join(f"- `{f}`" for f in diff_bundle["untracked_files"]))
    if diff_bundle.get("sibling_excluded_files"):
        sib_map = diff_bundle.get("sibling_excluded_map") or {}
        appendix.append(
            "\n### 已隔离活跃兄弟任务文件\n"
            + "\n".join(
                f"- `{f}` (sibling={sib_map.get(f, [])})"
                for f in diff_bundle["sibling_excluded_files"]
            )
        )
    if diff_bundle.get("external_excluded_files"):
        appendix.append(
            "\n### 已隔离外部并发文件（Work 窗口外写入）\n"
            + "\n".join(f"- `{f}`" for f in diff_bundle["external_excluded_files"])
        )
    if diff_bundle.get("equivalent_shared_files"):
        eq_map = diff_bundle.get("equivalent_shared_map") or {}
        appendix.append(
            "\n### 等价共享文件（逐字节一致且兄弟均在稳定态，已放行）\n"
            + "\n".join(
                f"- `{f}` (sibling={eq_map.get(f, [])})"
                for f in diff_bundle["equivalent_shared_files"]
            )
        )
    if diff_bundle.get("cleaned_untracked_owned_files"):
        appendix.append(
            "\n### 已清理未跟踪临时产物（已安全忽略）\n"
            + "\n".join(f"- `{f}`" for f in diff_bundle["cleaned_untracked_owned_files"])
        )
    if diff_bundle.get("sibling_conflict_files"):
        conf_map = diff_bundle.get("sibling_conflict_map") or {}
        appendix.append(
            "\n### ⚠️ 并发共享冲突文件\n"
            + "\n".join(
                f"- `{f}` (sibling={conf_map.get(f, [])})"
                for f in diff_bundle["sibling_conflict_files"]
            )
        )
    if diff_bundle.get("externally_modified_task_files"):
        appendix.append(
            "\n### ⚠️ Work 窗口外被篡改的本任务文件\n"
            + "\n".join(f"- `{f}`" for f in diff_bundle["externally_modified_task_files"])
        )
    if gate_res:
        appendix.append(f"\n### Phase 3.5 本地确定性门禁\n- **Passed**: `{gate_res['passed']}`")
        if gate_res.get("env_blocker_only"):
            appendix.append(
                f"- **Known Env Blocker Only**: `True` — {str(gate_res.get('env_blocker_summary') or '已由独立 Surgeon 核验为与本次 Diff 无关的环境阻塞')[:400]}"
            )
        if gate_res.get("out_of_plan_files"):
            appendix.append("- **越界改动文件**: " + ", ".join(f"`{f}`" for f in gate_res["out_of_plan_files"]))
        for cr in gate_res.get("cmd_results") or []:
            appendix.append(f"- `{cr['command']}` -> exit `{cr['exit_code']}` (log: `{cr['log_path']}`)")
    impl_file.write_text(body + "\n".join(appendix) + "\n", encoding="utf-8")
    rel = str(impl_file.relative_to(ws))
    impl_list = state["artifacts"].setdefault("impl_handoffs", [])
    if rel not in impl_list:
        impl_list.append(rel)
    prev_last_impl = state.get("last_impl") if isinstance(state.get("last_impl"), dict) else {}
    validated_sc = _validate_suggested_commit(impl_res.get("suggested_commit"))
    if validated_sc is None and preserve_suggested_commit:
        validated_sc = _validate_suggested_commit(prev_last_impl.get("suggested_commit"))
    state["round"] = round_num
    if not preserve_status:
        state["status"] = "READY_FOR_REVIEW"
    if gate_res and gate_res.get("cmd_results"):
        recorded_tests_passed = bool(gate_res.get("passed"))
    else:
        recorded_tests_passed = bool(impl_res.get("tests_passed", True)) and (
            bool(gate_res.get("passed")) if gate_res else True
        )
    last_impl_obj = {
        "round": round_num,
        "impl_path": rel,
        "tests_passed": recorded_tests_passed,
        "changed_files": diff_bundle.get("changed_files") or [],
        "branch": str(diff_bundle.get("branch") or ""),
        "diff_stat_summary": _summarize_diff_stat(diff_bundle),
        "out_of_plan_files": (gate_res or {}).get("out_of_plan_files") or [],
        "summary": str(impl_res.get("summary") or "").strip()[:500],
        "updated_at": _utc_now(),
    }
    if validated_sc is not None:
        last_impl_obj["suggested_commit"] = validated_sc
    state["last_impl"] = last_impl_obj
    _persist_state(ws, tid, state)
    return rel


_ISSUE_LOC_RE = re.compile(
    r"(?<![:/\w])`?((?:\./|\.\\)*[A-Za-z0-9_.\-/\\]+\.[A-Za-z0-9]+):L?(\d+)(?:(?:-|\.\.|–)L?(\d+)(?![A-Za-z0-9_]))?`?"
)
_ISSUE_AXIS_PREFIX_RE = re.compile(r"^(?:\[(?:Standards\+Spec|Standards|Spec)\]\s*)+")
_ISSUE_ID_STOPWORDS = frozenset({
    "standards", "spec", "file", "line", "error", "fix", "evidence", "title",
    "true", "false", "none", "null", "the", "and", "for", "with", "not", "this",
    "that", "from", "should", "must", "need", "needs", "check", "use", "using",
    "via", "when", "into", "add", "missing", "issue", "issues", "warning",
    "fail", "failed", "pass", "passed", "code", "test", "tests", "def", "class",
    "return", "import", "var", "let", "const", "function", "method", "param",
    "args", "kwargs", "value", "type", "str", "int", "bool", "dict", "list",
    "set", "tuple", "criteria",
})
_ISSUE_CJK_STOPWORDS = frozenset({
    "证据", "修复", "标准", "问题", "建议", "代码", "文件", "行号", "需要",
    "应该", "必须", "缺乏", "导致", "可能", "存在", "没有", "未做", "进行",
    "通过", "修改", "添加", "增加", "删除", "避免", "使用", "确保", "检查",
    "处理", "场景", "函数", "方法", "变量", "参数", "返回", "边界", "异常",
    "逻辑", "实现", "模块", "当前", "这里", "该处", "上述", "以下",
})


def _strip_issue_axis_prefix(text: str) -> str:
    return _ISSUE_AXIS_PREFIX_RE.sub("", str(text or "").strip()).strip()


def _extract_issue_axes(text: str) -> set[str]:
    s = str(text or "").strip()
    if s.startswith("[Standards+Spec]"):
        return {"Standards", "Spec"}
    if s.startswith("[Standards]"):
        return {"Standards"}
    if s.startswith("[Spec]"):
        return {"Spec"}
    return set()


def _normalize_issue_path(raw_path: str) -> str:
    p = str(raw_path or "").strip().strip("`'\"").replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    p = re.sub(r"/+", "/", p)
    return p


def _parse_issue_location(text: str) -> tuple[str, int, int] | None:
    body = _strip_issue_axis_prefix(text)
    if not body:
        return None
    # Check structured leading backtick location first for high precision
    m_lead = re.match(r"^`([^`]+)`(?:\s*(?:—|–|:|-)\s*|\s|$)", body)
    candidates = [m_lead.group(1)] if m_lead else []
    candidates.append(body)
    for cand in candidates:
        m = _ISSUE_LOC_RE.search(cand)
        if not m:
            continue
        raw_p = m.group(1)
        if "://" in raw_p:
            continue
        norm_p = _normalize_issue_path(raw_p)
        if not norm_p:
            continue
        s = int(m.group(2))
        e = int(m.group(3)) if m.group(3) else s
        return (norm_p, min(s, e), max(s, e))
    return None


_P2_HEAVY_KEYWORDS_RE = re.compile(
    r"(?:重构|refactor(?:ing)?|架构|architecture|拆分模块|跨模块|重写|rewrite|"
    r"并发|concurren(?:cy|t)|死锁|竞态|race\s*condition|分布式锁|迁移|migration|"
    r"schema\s*变更|数据库变更|事务|transaction|状态机|state\s*machine)",
    flags=re.IGNORECASE,
)


def _is_localized_p2_batch(
    items: list[str],
    max_span_lines: int = 30,
    max_distinct_files: int = 4,
    max_prod_files: int = 3,
) -> bool:
    """Return True when all P2 items are tight, localized, single-point edits without heavy refactors."""
    if not items:
        return False
    files: set[str] = set()
    prod_files: set[str] = set()
    for raw in items:
        text = str(raw or "").strip()
        if not text or _P2_HEAVY_KEYWORDS_RE.search(text):
            return False
        loc = _parse_issue_location(text)
        if not loc:
            return False
        norm_p, start_l, end_l = loc
        if (end_l - start_l) > max_span_lines:
            return False
        files.add(norm_p)
        if _is_prod_code_path(norm_p):
            prod_files.add(norm_p)
    return len(files) <= max_distinct_files and len(prod_files) <= max_prod_files


def _extract_issue_tokens(text: str, norm_path: str = "") -> tuple[set[str], set[str]]:
    body = _strip_issue_axis_prefix(text)
    # Remove matched location token so matching ignores identical filenames/line numbers
    body = _ISSUE_LOC_RE.sub(" ", body, count=1)
    path_parts = {
        tok.lower()
        for tok in re.split(r"[/._\-]+", norm_path or "")
        if len(tok) >= 3
    }
    identifiers: set[str] = set()
    for tick_m in re.finditer(r"`([^`]+)`", body):
        for id_m in re.finditer(r"[A-Za-z_][A-Za-z0-9_]{2,}", tick_m.group(1)):
            tok = id_m.group(0).lower()
            if tok not in _ISSUE_ID_STOPWORDS and tok not in path_parts:
                identifiers.add(tok)
    for id_m in re.finditer(r"[A-Za-z_][A-Za-z0-9_]{2,}", body):
        tok = id_m.group(0).lower()
        if tok not in _ISSUE_ID_STOPWORDS and tok not in path_parts:
            identifiers.add(tok)
    terms: set[str] = set(identifiers)
    for cjk_m in re.finditer(r"[\u4e00-\u9fff]{2,}", body):
        run = cjk_m.group(0)
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in _ISSUE_CJK_STOPWORDS:
                terms.add(bg)
    return identifiers, terms


def _can_cross_axis_merge(
    item_a: str,
    item_b: str,
    loc_a: tuple[str, int, int] | None,
    loc_b: tuple[str, int, int] | None,
) -> bool:
    if not loc_a or not loc_b or loc_a[0] != loc_b[0]:
        return False
    axes_a = _extract_issue_axes(item_a)
    axes_b = _extract_issue_axes(item_b)
    if (axes_a | axes_b) != {"Standards", "Spec"} or axes_a == axes_b:
        return False
    dist = max(0, max(loc_a[1], loc_b[1]) - min(loc_a[2], loc_b[2]))
    if dist > 5:
        return False
    id_a, term_a = _extract_issue_tokens(item_a, loc_a[0])
    id_b, term_b = _extract_issue_tokens(item_b, loc_b[0])
    id_overlap = len(id_a & id_b)
    term_overlap = len(term_a & term_b)
    denom = max(1, min(len(term_a), len(term_b)))
    overlap_ratio = term_overlap / denom
    if dist == 0:
        return id_overlap >= 1 or term_overlap >= 2 or overlap_ratio >= 0.25
    return id_overlap >= 1 or (term_overlap >= 2 and overlap_ratio >= 0.30)


def _merge_cross_axis_items(
    primary: str,
    secondary: str,
    loc_p: tuple[str, int, int],
    loc_s: tuple[str, int, int],
) -> str:
    us = min(loc_p[1], loc_s[1])
    ue = max(loc_p[2], loc_s[2])
    union_loc = f"{loc_p[0]}:{us}" if us == ue else f"{loc_p[0]}:{us}-{ue}"
    p_body = _strip_issue_axis_prefix(primary)
    s_body = _strip_issue_axis_prefix(secondary)
    p_body = _ISSUE_LOC_RE.sub(f"`{union_loc}`", p_body, count=1)

    sec_label = "Spec" if _extract_issue_axes(secondary) == {"Spec"} else (
        "Standards" if _extract_issue_axes(secondary) == {"Standards"} else "另一轴"
    )
    p_low = re.sub(r"\s+", " ", p_body).lower()
    s_parts = [part.strip() for part in s_body.split(" | ") if part.strip()]
    extras: list[str] = []
    for part in s_parts:
        clean_part = _ISSUE_LOC_RE.sub("", part, count=1).strip(" `—–:-")
        if not clean_part:
            continue
        if re.sub(r"\s+", " ", clean_part).lower() in p_low:
            continue
        extras.append(part if (part.startswith("证据:") or part.startswith("修复标准:")) else f"{sec_label}: {clean_part}")
    merged_body = p_body + (" | " + " | ".join(extras) if extras else "")
    return f"[Standards+Spec] {merged_body}"


def _normalize_issue_desc_no_loc(text: str) -> str:
    body = _strip_issue_axis_prefix(text)
    body = _ISSUE_LOC_RE.sub("", body, count=1)
    body = body.strip(" `—–:-：")
    return re.sub(r"\s+", " ", body).strip().lower()


def _can_same_axis_or_shifted_p2_merge(
    old_item: str,
    new_item: str,
    loc_old: tuple[str, int, int] | None,
    loc_new: tuple[str, int, int] | None,
    max_line_shift: int = 40,
) -> bool:
    if not loc_old or not loc_new or loc_old[0] != loc_new[0]:
        return False
    axes_old = _extract_issue_axes(old_item)
    axes_new = _extract_issue_axes(new_item)
    dist = max(0, max(loc_old[1], loc_new[1]) - min(loc_old[2], loc_new[2]))
    desc_old = _normalize_issue_desc_no_loc(old_item)
    desc_new = _normalize_issue_desc_no_loc(new_item)
    strictly_disjoint = (axes_old == {"Standards"} and axes_new == {"Spec"}) or (
        axes_old == {"Spec"} and axes_new == {"Standards"}
    )
    if strictly_disjoint:
        if dist <= 5:
            return False
        return bool(desc_old and desc_old == desc_new)
    if desc_old and desc_old == desc_new:
        return True
    shift = min(abs(loc_old[1] - loc_new[1]), dist)
    if shift > max_line_shift:
        return False
    id_a, term_a = _extract_issue_tokens(old_item, loc_old[0])
    id_b, term_b = _extract_issue_tokens(new_item, loc_new[0])
    id_overlap = len(id_a & id_b)
    term_overlap = len(term_a & term_b)
    overlap_ratio = term_overlap / max(1, min(len(term_a), len(term_b)))
    return overlap_ratio >= 0.55 and (term_overlap >= 3 or (id_overlap >= 1 and term_overlap >= 2))


def _dedup_p2_line_shifted(items: list[str], max_line_shift: int = 40) -> list[str]:
    out: list[str] = []
    locs: list[tuple[str, int, int] | None] = []
    for item in items:
        loc = _parse_issue_location(item)
        hit_idx = -1
        if loc is not None:
            for idx, existing in enumerate(out):
                if _can_same_axis_or_shifted_p2_merge(
                    existing, item, locs[idx], loc, max_line_shift=max_line_shift
                ):
                    hit_idx = idx
                    break
        if hit_idx >= 0:
            axes_union = _extract_issue_axes(out[hit_idx]) | _extract_issue_axes(item)
            chosen = item
            if axes_union == {"Standards", "Spec"} and not chosen.strip().startswith("[Standards+Spec]"):
                chosen = f"[Standards+Spec] {_strip_issue_axis_prefix(chosen)}"
            out[hit_idx] = chosen
            locs[hit_idx] = loc
        else:
            out.append(item)
            locs.append(loc)
    return out


def _render_source_excerpts(
    ws_root: Path,
    intervals_by_file: dict[str, list[tuple[int, int]]],
    context_lines: int,
    max_file_chars: int,
    max_total_chars: int,
    truncate_label: str,
    prod_first: bool = False,
    include_omitted_manifest: bool = False,
    coalesce_small_file_max_lines: int = 0,
    coalesce_coverage_max_lines: int = 360,
    coalesce_coverage_ratio: float = 0.55,
) -> str:
    """Render merged ±context_lines numbered source snippets within per-file and total char budgets.

    When ``coalesce_small_file_max_lines > 0``, uses a two-pass slack-funded algorithm so small
    (or high-coverage) production files expand to full ``COMPLETE`` blocks only from remaining
    total budget slack—never evicting base planned target anchors of other files.
    """
    if not intervals_by_file:
        return ""

    ordered_paths = (
        sorted(intervals_by_file.keys(), key=lambda p: (1 if _is_test_path(p) else 0, p))
        if prod_first
        else sorted(intervals_by_file.keys())
    )

    def _render_section(rel_p: str, file_lines: list[str], s_ln: int, e_ln: int, complete_tag: bool = False) -> str:
        snippet_lines = [f"{ln:4d} | {file_lines[ln - 1]}" for ln in range(s_ln, e_ln + 1)]
        suffix = " · COMPLETE" if complete_tag else ""
        return f"### `{rel_p}` (L{s_ln}-L{e_ln}{suffix})\n```text\n" + "\n".join(snippet_lines) + "\n```"

    # Pre-merge ranges per valid file so budget truncation can emit an exact omitted-ranges manifest
    prepared: list[tuple[str, list[str], list[tuple[int, int]]]] = []
    for rel_path in ordered_paths:
        fpath = (ws_root / rel_path).resolve()
        try:
            raw_bytes = fpath.read_bytes()
            if b"\x00" in raw_bytes[:1024]:
                continue
            lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
        except Exception:
            continue
        if not lines:
            continue
        total_lines = len(lines)
        expanded = sorted(
            (rs, re_)
            for s, e in intervals_by_file[rel_path]
            if s <= total_lines
            for rs, re_ in [(max(1, s - context_lines), min(total_lines, e + context_lines))]
            if rs <= re_
        )
        if not expanded:
            continue
        merged_ranges: list[tuple[int, int]] = []
        for s, e in expanded:
            if merged_ranges and s <= merged_ranges[-1][1] + 1:
                merged_ranges[-1] = (merged_ranges[-1][0], max(merged_ranges[-1][1], e))
            else:
                merged_ranges.append((s, e))
        prepared.append((rel_path, lines, merged_ranges))

    mark_complete = coalesce_small_file_max_lines > 0
    if mark_complete and prepared and max_total_chars > 0:
        # Pass 1: reserve guaranteed base cost of every file's merged anchors
        base_lens: list[int] = []
        for rel_path, lines, merged_ranges in prepared:
            total_lines = len(lines)
            base_block = "\n\n".join(
                _render_section(
                    rel_path,
                    lines,
                    s,
                    e,
                    complete_tag=(len(merged_ranges) == 1 and s == 1 and e == total_lines),
                )
                for s, e in merged_ranges
            )
            base_lens.append(min(max_file_chars, len(base_block)))
        base_total = sum(base_lens) + 2 * max(0, len(prepared) - 1)
        slack = max(0, max_total_chars - base_total)

        # Pass 2: expand eligible small/high-coverage production files strictly from slack (smallest delta first)
        if slack > 0:
            candidates: list[tuple[int, int]] = []
            for idx, (rel_path, lines, merged_ranges) in enumerate(prepared):
                if _is_test_path(rel_path) or _is_doc_path(rel_path):
                    continue
                total_lines = len(lines)
                if len(merged_ranges) == 1 and merged_ranges[0] == (1, total_lines):
                    continue
                covered_lines = sum(e - s + 1 for s, e in merged_ranges)
                eligible = (total_lines <= coalesce_small_file_max_lines) or (
                    coalesce_coverage_max_lines > 0
                    and total_lines <= coalesce_coverage_max_lines
                    and (covered_lines / total_lines) >= coalesce_coverage_ratio
                )
                if not eligible:
                    continue
                full_sec = _render_section(rel_path, lines, 1, total_lines, complete_tag=True)
                full_len = len(full_sec)
                if full_len > max_file_chars:
                    continue
                delta = max(0, full_len - base_lens[idx])
                candidates.append((delta, idx))
            candidates.sort()
            for delta, idx in candidates:
                if delta <= slack:
                    rel_path, lines, _ = prepared[idx]
                    prepared[idx] = (rel_path, lines, [(1, len(lines))])
                    slack -= delta

    blocks: list[str] = []
    omitted_ranges: list[str] = []
    total_used = 0
    total_budget_hit = False
    for file_idx, (rel_path, lines, merged_ranges) in enumerate(prepared):
        if total_used >= max_total_chars:
            total_budget_hit = True
            for rem_rel, _rem_lines, rem_ranges in prepared[file_idx:]:
                for rs, re_ in rem_ranges:
                    omitted_ranges.append(f"{rem_rel}:L{rs}-L{re_}")
            blocks.append(f"... [{truncate_label} excerpts truncated at total budget {max_total_chars} chars]")
            break

        file_budget = min(max_file_chars, max_total_chars - total_used)
        file_parts: list[str] = []
        file_used = 0
        total_lines = len(lines)
        for r_idx, (s, e) in enumerate(merged_ranges):
            is_full_file = mark_complete and s == 1 and e == total_lines
            section = _render_section(rel_path, lines, s, e, complete_tag=is_full_file)
            if file_used + len(section) > file_budget:
                remain = max(0, file_budget - file_used - 80)
                if remain > 120:
                    if is_full_file:
                        section = _render_section(rel_path, lines, s, e, complete_tag=False)
                    nl_pos = section.rfind("\n", 0, remain)
                    clipped = section[:nl_pos] if nl_pos > 40 else section[:remain]
                    file_parts.append(clipped + f"\n... [truncated; `{rel_path}`]\n```")
                    shown_lines = [
                        int(m.group(1))
                        for ln_txt in clipped.splitlines()
                        if (m := re.match(r"^\s*(\d+)\s*\|", ln_txt))
                    ]
                    if not shown_lines:
                        omitted_ranges.append(f"{rel_path}:L{s}-L{e}")
                    elif shown_lines[-1] < e:
                        omitted_ranges.append(f"{rel_path}:L{shown_lines[-1] + 1}-L{e}")
                    for os_, oe_ in merged_ranges[r_idx + 1:]:
                        omitted_ranges.append(f"{rel_path}:L{os_}-L{oe_}")
                else:
                    for os_, oe_ in merged_ranges[r_idx:]:
                        omitted_ranges.append(f"{rel_path}:L{os_}-L{oe_}")
                break
            file_parts.append(section)
            file_used += len(section)
        if file_parts:
            block = "\n\n".join(file_parts)
            blocks.append(block)
            total_used += len(block)

    if include_omitted_manifest and omitted_ranges:
        manifest_items = [f"- `{item}`" for item in omitted_ranges[:30]]
        if len(omitted_ranges) > 30:
            manifest_items.append(f"- ... (+{len(omitted_ranges) - 30} more)")
        blocks.append(
            "### 未注入的目标锚点清单（超出预注入预算，请仅针对以下区间按精确行号单轮并行 `read_file` 补读）\n"
            + "\n".join(manifest_items)
        )
    elif omitted_ranges and not total_budget_hit:
        blocks.append(
            f"... [{truncate_label} omitted {len(omitted_ranges)} range(s) due to budget cap]"
        )

    return "\n\n".join(blocks)


def _extract_failure_source_excerpts(
    ws: Path,
    failure_text: str,
    context_lines: int = 30,
    max_file_chars: int = 4000,
    max_total_chars: int = 8000,
) -> str:
    """0-Token extraction of ±context_lines source snippets for file:line refs in gate failures."""
    text = str(failure_text or "")
    if not text.strip():
        return ""
    ws_root = ws.resolve()
    intervals_by_file: dict[str, list[tuple[int, int]]] = {}

    def _add_candidate(raw_path: str, start_l: int, end_l: int | None = None) -> None:
        cleaned = str(raw_path or "").strip().strip("`'\"()").replace("\\", "/")
        if not cleaned or "://" in cleaned:
            return
        try:
            s = int(start_l)
            e = int(end_l) if end_l is not None else s
        except (TypeError, ValueError):
            return
        if s <= 0 and e <= 0:
            return
        s, e = max(1, min(s, e)), max(1, max(s, e))
        if cleaned.startswith("/") or re.match(r"^[A-Za-z]:/", cleaned):
            try:
                rel_path = Path(cleaned).resolve().relative_to(ws_root).as_posix()
            except (ValueError, OSError):
                return
        else:
            rel_path = _normalize_issue_path(cleaned)
            if not rel_path or ".." in Path(rel_path).parts:
                return
            cand = ws_root / rel_path
            if not cand.is_file():
                return
            try:
                rel_path = cand.resolve().relative_to(ws_root).as_posix()
            except (ValueError, OSError):
                return
        if not rel_path or _is_secret_file_path(rel_path):
            return
        if not (ws_root / rel_path).is_file():
            return
        intervals_by_file.setdefault(rel_path, []).append((s, e))

    for m_py in re.finditer(r'File\s+"([^"]+)",\s+line\s+(\d+)', text):
        _add_candidate(m_py.group(1), int(m_py.group(2)))
    for m_abs in re.finditer(r"((?:/[A-Za-z0-9_.\-]+)+\.[A-Za-z0-9]+):(\d+)(?:(?:-|\.\.|–)(\d+))?", text):
        _add_candidate(m_abs.group(1), int(m_abs.group(2)), int(m_abs.group(3)) if m_abs.group(3) else None)
    for m_loc in _ISSUE_LOC_RE.finditer(text):
        _add_candidate(m_loc.group(1), int(m_loc.group(2)), int(m_loc.group(3)) if m_loc.group(3) else None)

    if not intervals_by_file:
        return ""
    return _render_source_excerpts(
        ws_root,
        intervals_by_file,
        context_lines=context_lines,
        max_file_chars=max_file_chars,
        max_total_chars=max_total_chars,
        truncate_label="failure-source",
    )


def _extract_issue_source_excerpts(
    ws: Path,
    issues: list[str],
    context_lines: int = 40,
    max_file_chars: int = 6000,
    max_total_chars: int = 16000,
) -> str:
    """0-Token extraction of merged ±context_lines numbered source snippets for issue locations."""
    ws_root = ws.resolve()
    intervals_by_file: dict[str, list[tuple[int, int]]] = {}
    for item in issues or []:
        loc = _parse_issue_location(str(item))
        if not loc:
            continue
        rel_raw, start, end = loc
        rel_path = _normalize_issue_path(rel_raw)
        if not rel_path or rel_path.startswith("/") or re.match(r"^[A-Za-z]:", rel_path):
            continue
        if ".." in Path(rel_path).parts:
            continue
        if _is_secret_file_path(rel_path):
            continue
        cand = ws_root / rel_path
        if not cand.is_file():
            continue
        try:
            resolved = cand.resolve()
            resolved_rel = resolved.relative_to(ws_root).as_posix()
        except Exception:
            continue
        if _is_secret_file_path(resolved_rel):
            continue
        intervals_by_file.setdefault(resolved_rel, []).append((start, end))

    return _render_source_excerpts(
        ws_root,
        intervals_by_file,
        context_lines=context_lines,
        max_file_chars=max_file_chars,
        max_total_chars=max_total_chars,
        truncate_label="source",
    )


_TARGET_RANGE_RE = re.compile(r"^\s*`?(.+?):L?(\d+)(?:\s*-\s*L?(\d+))?`?\s*$")


def _extract_target_range_excerpts(
    ws: Path,
    target_ranges: list[str] | None,
    context_lines: int = 15,
    max_file_chars: int = 14000,
    max_total_chars: int = 38000,
    coalesce_small_file_max_lines: int = 0,
    coalesce_coverage_max_lines: int = 360,
    coalesce_coverage_ratio: float = 0.55,
) -> str:
    """0-Token extraction of merged ±context_lines numbered source snippets for planned target_ranges."""
    if not target_ranges:
        return ""
    ws_root = ws.resolve()
    intervals_by_file: dict[str, list[tuple[int, int]]] = {}
    for raw in target_ranges:
        if not isinstance(raw, str):
            continue
        m = _TARGET_RANGE_RE.match(raw.strip())
        if not m:
            continue
        rel_raw = m.group(1).strip().strip("`").replace("\\", "/")
        while rel_raw.startswith("./"):
            rel_raw = rel_raw[2:]
        if not rel_raw or rel_raw.startswith("/") or re.match(r"^[A-Za-z]:", rel_raw):
            continue
        if ".." in Path(rel_raw).parts:
            continue
        if _is_secret_file_path(rel_raw):
            continue
        start = int(m.group(2))
        end = int(m.group(3)) if m.group(3) is not None else start
        if start > end:
            start, end = end, start
        if end < 1:
            continue
        start = max(1, start)
        cand = ws_root / rel_raw
        if not cand.is_file():
            continue
        try:
            resolved = cand.resolve()
            resolved_rel = resolved.relative_to(ws_root).as_posix()
        except Exception:
            continue
        if _is_secret_file_path(resolved_rel):
            continue
        intervals_by_file.setdefault(resolved_rel, []).append((start, end))

    return _render_source_excerpts(
        ws_root,
        intervals_by_file,
        context_lines=context_lines,
        max_file_chars=max_file_chars,
        max_total_chars=max_total_chars,
        truncate_label="target",
        prod_first=True,
        include_omitted_manifest=True,
        coalesce_small_file_max_lines=coalesce_small_file_max_lines,
        coalesce_coverage_max_lines=coalesce_coverage_max_lines,
        coalesce_coverage_ratio=coalesce_coverage_ratio,
    )


_CALLEE_INFRA_NAME_RE = re.compile(
    r"(?:storage|store|audit|quota|idempotenc|lock|auth|tx|transaction|db|repo|cache|client|state|config|guard|ledger)",
    re.IGNORECASE,
)


def _extract_work_callee_excerpts(
    ws: Path,
    planned_files: list[str] | None,
    callee_ranges: list[str] | None,
    *,
    already_injected_text: str = "",
    context_lines: int = 8,
    max_file_chars: int = 4500,
    max_total_chars: int = 10000,
    small_callee_max_lines: int = 160,
) -> str:
    """0-Token read-only dependency contract pre-injection for Work Agent R1.

    Combines Planner-declared ``callee_ranges`` (highest priority) with 0-Token AST
    intra-repo import backfill from ``planned_files``, strictly excluding files/spans
    already injected in ``r1_target_excerpts`` and all secret/binary/out-of-repo files.
    """
    if max_total_chars <= 0 or max_file_chars <= 0:
        return ""
    ws_root = ws.resolve()
    already_spans, already_complete = _extract_rendered_excerpt_spans(already_injected_text)
    planned_set = {
        _normalize_rel_path(re.sub(r"^(?:new:|create:)\s*", "", str(p).strip(), flags=re.IGNORECASE).split(" ", 1)[0].strip("`"))
        for p in (planned_files or [])
        if str(p).strip()
    }

    intervals_by_file: dict[str, list[tuple[int, int]]] = {}
    explicit_files: set[str] = set()

    # Source 1: Planner-declared explicit callee_ranges
    for raw in (callee_ranges or []):
        if not isinstance(raw, str):
            continue
        m = _TARGET_RANGE_RE.match(raw.strip())
        if not m:
            continue
        rel_raw = m.group(1).strip().strip("`").replace("\\", "/")
        while rel_raw.startswith("./"):
            rel_raw = rel_raw[2:]
        if not rel_raw or rel_raw.startswith("/") or re.match(r"^[A-Za-z]:", rel_raw):
            continue
        if ".." in Path(rel_raw).parts or _is_secret_file_path(rel_raw):
            continue
        start = max(1, int(m.group(2)))
        end = int(m.group(3)) if m.group(3) is not None else start
        if start > end:
            start, end = end, start
        cand = ws_root / rel_raw
        if not cand.is_file():
            continue
        try:
            resolved_rel = cand.resolve().relative_to(ws_root).as_posix()
        except Exception:
            continue
        if _is_secret_file_path(resolved_rel) or resolved_rel in already_complete:
            continue
        if _is_span_covered((start, end), already_spans.get(resolved_rel) or []):
            continue
        intervals_by_file.setdefault(resolved_rel, []).append((start, end))
        explicit_files.add(resolved_rel)

    # Source 2: 0-Token AST intra-repo import backfill from planned production Python files
    ast_cache: dict[str, tuple[list[str], ast.Module] | None] = {}
    ref_counts: dict[str, int] = {}
    for p_rel in sorted(planned_set):
        if not p_rel.lower().endswith(".py") or not _is_prod_code_path(p_rel):
            continue
        parsed = _parse_py_file_cached(ws_root, p_rel, ast_cache)
        if parsed is None:
            continue
        _lines, tree = parsed
        file_deps: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    tgt = _resolve_py_module_path(ws_root, p_rel, alias.name, 0)
                    if tgt:
                        file_deps.add(tgt)
            elif isinstance(node, ast.ImportFrom):
                base_mod = node.module or ""
                lvl = int(node.level or 0)
                if base_mod or lvl > 0:
                    tgt = _resolve_py_module_path(ws_root, p_rel, base_mod, lvl)
                    if tgt:
                        file_deps.add(tgt)
        for dep in file_deps:
            if (
                dep in planned_set
                or dep in already_complete
                or dep in explicit_files
                or not _is_prod_code_path(dep)
                or _is_secret_file_path(dep)
                or dep.endswith("/__init__.py")
                or dep == "__init__.py"
            ):
                continue
            ref_counts[dep] = ref_counts.get(dep, 0) + 1

    if ref_counts:
        ranked_deps: list[tuple[int, int, int, str, int]] = []
        for dep, cnt in ref_counts.items():
            parsed = _parse_py_file_cached(ws_root, dep, ast_cache)
            if parsed is None:
                continue
            dep_lines, _dep_tree = parsed
            n_lines = len(dep_lines)
            if n_lines == 0:
                continue
            infra_hit = 0 if _CALLEE_INFRA_NAME_RE.search(dep) else 1
            ranked_deps.append((infra_hit, -cnt, n_lines, dep, n_lines))
        ranked_deps.sort()
        est_auto = 0
        for _infra, _neg_cnt, _n_l, dep, n_lines in ranked_deps[:5]:
            if est_auto >= max_total_chars:
                break
            parsed = _parse_py_file_cached(ws_root, dep, ast_cache)
            if parsed is None:
                continue
            dep_lines, dep_tree = parsed
            if n_lines <= small_callee_max_lines:
                sp = (1, n_lines)
                if not _is_span_covered(sp, already_spans.get(dep) or []):
                    intervals_by_file.setdefault(dep, []).append(sp)
                    est_auto += sum(len(l) + 8 for l in dep_lines) + 80
            else:
                # Larger dependency module: inject top interface class / key locking or commit methods (capped <=110 lines)
                key_spans: list[tuple[int, int]] = []
                used_lines = 0
                for node in dep_tree.body:
                    if isinstance(node, ast.ClassDef):
                        # Include class header + key methods matching infra/commit/lock/record/check/reserve/get/put
                        for item in node.body:
                            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                                if re.search(
                                    r"(?:lock|commit|flush|record|check|consume|reserve|release|hash|validate|put_|append_|get_|set_)",
                                    item.name,
                                    re.IGNORECASE,
                                ):
                                    sp = _py_node_span(item, max_lines=35)
                                    sp_len = sp[1] - sp[0] + 1
                                    if used_lines + sp_len <= 110:
                                        key_spans.append(sp)
                                        used_lines += sp_len
                if not key_spans:
                    key_spans = [(1, min(n_lines, 90))]
                for sp in _merge_line_spans(key_spans):
                    if not _is_span_covered(sp, already_spans.get(dep) or []):
                        intervals_by_file.setdefault(dep, []).append(sp)
                        est_auto += sum(len(dep_lines[i - 1]) + 8 for i in range(sp[0], min(sp[1], n_lines) + 1)) + 64

    if not intervals_by_file:
        return ""
    return _render_source_excerpts(
        ws_root,
        intervals_by_file,
        context_lines=context_lines,
        max_file_chars=max_file_chars,
        max_total_chars=max_total_chars,
        truncate_label="callee",
        prod_first=True,
        include_omitted_manifest=False,
        coalesce_small_file_max_lines=small_callee_max_lines,
        coalesce_coverage_max_lines=0,
    )


def _deterministic_gatekeeper_merge(
    ws: Path,
    tid: str,
    round_num: int,
    max_rounds_val: int,
    state: dict,
    standards_res: dict,
    spec_res: dict,
    reviewer_label: str,
    review_mode: str,
    inherit_prev_p2: bool = False,
) -> dict:
    """0-Token Deterministic Gatekeeper: merges dual-axis findings, renders 03-review-r<N>.md, updates state."""
    blocking_policy = str(state.get("blocking_policy") or "P0+P1").upper()

    std_p0 = _format_structured_issues(standards_res.get("p0_issues"), "Standards")
    spec_p0 = _format_structured_issues(spec_res.get("p0_issues"), "Spec")
    std_p1 = _format_structured_issues(standards_res.get("p1_issues"), "Standards")
    spec_p1 = _format_structured_issues(spec_res.get("p1_issues"), "Spec")
    std_p2 = _format_structured_issues(standards_res.get("p2_issues"), "Standards")
    spec_p2 = _format_structured_issues(spec_res.get("p2_issues"), "Spec")

    def _dedup(xs: list[str]) -> list[str]:
        out: list[str] = []
        seen_to_idx: dict[str, int] = {}
        title_to_idx: dict[str, tuple[int, bool]] = {}
        for x in xs:
            body = re.sub(r"\s+", " ", _strip_issue_axis_prefix(x)).strip()
            k = body.lower()
            if k in seen_to_idx:
                prev_idx = seen_to_idx[k]
                prev_item = out[prev_idx]
                pm = _ISSUE_AXIS_PREFIX_RE.match(prev_item.strip())
                cm = _ISSUE_AXIS_PREFIX_RE.match(x.strip())
                prev_axes = set(re.findall(r"standards|spec", pm.group(0).lower())) if pm else set()
                cur_axes = set(re.findall(r"standards|spec", cm.group(0).lower())) if cm else set()
                if (prev_axes | cur_axes) == {"standards", "spec"}:
                    out[prev_idx] = f"[Standards+Spec] {_strip_issue_axis_prefix(prev_item)}"
                continue
            is_structured = bool(re.match(r"^`[^`]+`\s*—\s*", body)) or (" | 证据:" in body) or (" | 修复标准:" in body)
            title_part = re.sub(r"^`[^`]+`\s*—\s*", "", body).split(" | 证据:", 1)[0].split(" | 修复标准:", 1)[0].strip().lower()
            if title_part and title_part in title_to_idx:
                prev_idx, prev_structured = title_to_idx[title_part]
                if is_structured and not prev_structured:
                    out[prev_idx] = x
                    title_to_idx[title_part] = (prev_idx, True)
                    seen_to_idx[k] = prev_idx
                    continue
                if not is_structured:
                    continue
            idx = len(out)
            out.append(x)
            seen_to_idx[k] = idx
            if title_part and title_part not in title_to_idx:
                title_to_idx[title_part] = (idx, is_structured)
        return out

    def _merge_within_bucket(items: list[str]) -> list[str]:
        merged: list[str] = []
        locs: list[tuple[str, int, int] | None] = []
        for item in items:
            loc = _parse_issue_location(item)
            hit_idx = -1
            if loc is not None:
                for idx, existing in enumerate(merged):
                    if _can_cross_axis_merge(existing, item, locs[idx], loc):
                        hit_idx = idx
                        break
            if hit_idx >= 0 and locs[hit_idx] is not None and loc is not None:
                merged[hit_idx] = _merge_cross_axis_items(merged[hit_idx], item, locs[hit_idx], loc)
                locs[hit_idx] = (loc[0], min(locs[hit_idx][1], loc[1]), max(locs[hit_idx][2], loc[2]))
            else:
                merged.append(item)
                locs.append(loc)
        return merged

    def _promote_against_higher(higher: list[str], lower: list[str]) -> list[str]:
        h_locs = [_parse_issue_location(x) for x in higher]
        kept: list[str] = []
        for item in lower:
            loc = _parse_issue_location(item)
            hit_idx = -1
            if loc is not None:
                for idx, h_item in enumerate(higher):
                    if _can_cross_axis_merge(h_item, item, h_locs[idx], loc):
                        hit_idx = idx
                        break
            if hit_idx >= 0 and h_locs[hit_idx] is not None and loc is not None:
                higher[hit_idx] = _merge_cross_axis_items(higher[hit_idx], item, h_locs[hit_idx], loc)
                h_locs[hit_idx] = (loc[0], min(h_locs[hit_idx][1], loc[1]), max(h_locs[hit_idx][2], loc[2]))
            else:
                kept.append(item)
        return kept

    prev_p2 = list((state.get("last_review") or {}).get("p2_issues") or []) if inherit_prev_p2 else []
    p0_issues = _merge_within_bucket(_dedup([*std_p0, *spec_p0]))
    p1_raw = _promote_against_higher(p0_issues, _dedup([*std_p1, *spec_p1]))
    p1_issues = _merge_within_bucket(p1_raw)
    p2_deduped = _dedup_p2_line_shifted(_dedup([*prev_p2, *std_p2, *spec_p2]))
    p2_raw = _promote_against_higher(p0_issues, p2_deduped)
    p2_raw = _promote_against_higher(p1_issues, p2_raw)
    p2_issues = _merge_within_bucket(p2_raw)

    if blocking_policy == "P0":
        blocking_count = len(p0_issues)
        standards_passed = len(std_p0) == 0
        spec_passed = len(spec_p0) == 0
    else:
        blocking_count = len(p0_issues) + len(p1_issues)
        standards_passed = (len(std_p0) + len(std_p1)) == 0
        spec_passed = (len(spec_p0) + len(spec_p1)) == 0

    verdict = "APPROVED" if blocking_count == 0 else "CHANGES_REQUESTED"
    if verdict == "APPROVED":
        new_status = "APPROVED"
        next_round = round_num
    elif round_num >= max_rounds_val:
        new_status = "ESCALATED"
        next_round = round_num
    else:
        new_status = "CHANGES_REQUESTED"
        next_round = round_num + 1

    def _bullets(xs: list[str]) -> str:
        return "\n".join(f"- {item}" for item in xs) if xs else "无"

    def _render_axis_markdown(
        axis_res: dict,
        axis_passed: bool,
        axis_p0: list[str],
        axis_p1: list[str],
        axis_p2: list[str],
    ) -> str:
        raw_md = str(axis_res.get("markdown_report") or "").strip()
        if raw_md:
            return raw_md
        summary_txt = str(axis_res.get("summary") or "").strip() or ("本轴未发现阻断问题。" if axis_passed else "详见下方 P0/P1 清单。")
        status_label = "PASS" if axis_passed else "FAIL"
        return (
            f"- **结论**: `{status_label}`（P0: `{len(axis_p0)}` | P1: `{len(axis_p1)}` | P2: `{len(axis_p2)}`）\n"
            f"- **摘要**: {summary_txt}"
            + ("" if axis_passed else "\n- **明细**: 见下方第 4–6 节结构化问题清单（0-Token Gatekeeper 自动渲染）。")
        )

    std_md_body = _render_axis_markdown(standards_res, standards_passed, std_p0, std_p1, std_p2)
    spec_md_body = _render_axis_markdown(spec_res, spec_passed, spec_p0, spec_p1, spec_p2)

    md = f"""# Dual-Axis Code Review Report (Round {round_num}) — {state.get("title", tid)}

- **Task ID**: `{tid}`
- **Tier / Profile**: `{state.get("tier", "M")}` / `{state.get("profile", "balanced")}`
- **Round**: `{round_num}`
- **Reviewer Model**: `{reviewer_label}`
- **Review Mode**: `{review_mode}` (0-Token Deterministic Gatekeeper)
- **Blocking Policy**: `{blocking_policy}`
- **Verdict**: `{verdict}`
- **Blocking Count**: `P0: {len(p0_issues)}` (Standards: `{len(std_p0)}`, Spec: `{len(spec_p0)}`) | `P1: {len(p1_issues)}` (Standards: `{len(std_p1)}`, Spec: `{len(spec_p1)}`)
- **Optional P2 Count**: `{len(p2_issues)}`
- **Reviewed At**: `{_utc_now()}`

## 1. 双轴评审结论摘要
- **Standards 轴结论**: `{"PASS" if standards_passed else "FAIL"}` — {standards_res.get("summary", "")}
- **Spec 轴结论**: `{"PASS" if spec_passed else "FAIL"}` — {spec_res.get("summary", "")}
- **门禁决策**: {"阻断项已清零，APPROVED 收尾（P2 汇报给用户可选修复）" if verdict == "APPROVED" else f"存在 {blocking_count} 项阻断问题，CHANGES_REQUESTED 回退 Work Agent"}

## 2. Standards 轴评审（代码规范与工程质量）
{std_md_body}

## 3. Spec 轴评审（规划与需求对齐）
{spec_md_body}

## 4. P0 阻断性问题汇总
{_bullets(p0_issues)}

## 5. P1 重要问题汇总
{_bullets(p1_issues)}

## 6. P2 建议优化（不阻断收尾，结束后供用户可选修复）
{_bullets(p2_issues)}
"""
    tdir = ws / ".handoff" / tid
    review_file = tdir / f"03-review-r{round_num}.md"
    review_file.write_text(md, encoding="utf-8")
    rel = str(review_file.relative_to(ws))
    rev_list = state["artifacts"].setdefault("reviews", [])
    if rel not in rev_list:
        rev_list.append(rel)

    state["status"] = new_status
    state["round"] = next_round
    state["last_review"] = {
        "round": round_num,
        "verdict": verdict,
        "dual_axis": True,
        "blocking_policy": blocking_policy,
        "standards_passed": standards_passed,
        "spec_passed": spec_passed,
        "p0_count": len(p0_issues),
        "standards_p0_count": len(std_p0),
        "spec_p0_count": len(spec_p0),
        "p1_count": len(p1_issues),
        "standards_p1_count": len(std_p1),
        "spec_p1_count": len(spec_p1),
        "blocking_count": blocking_count,
        "p2_count": len(p2_issues),
        "p0_issues": p0_issues,
        "standards_p0_issues": std_p0,
        "spec_p0_issues": spec_p0,
        "p1_issues": p1_issues,
        "standards_p1_issues": std_p1,
        "spec_p1_issues": spec_p1,
        "p2_issues": p2_issues,
        "review_path": rel,
        "reviewed_at": _utc_now(),
    }
    _persist_state(ws, tid, state)

    return {
        "round": round_num,
        "verdict": verdict,
        "status": new_status,
        "standards_passed": standards_passed,
        "spec_passed": spec_passed,
        "p0_count": len(p0_issues),
        "p1_count": len(p1_issues),
        "p2_count": len(p2_issues),
        "blocking_count": blocking_count,
        "p0_issues": p0_issues,
        "p1_issues": p1_issues,
        "p2_issues": p2_issues,
        "standards_p0_count": len(std_p0),
        "spec_p0_count": len(spec_p0),
        "standards_p1_count": len(std_p1),
        "spec_p1_count": len(spec_p1),
        "review_path": rel,
    }


def _schema_signature(schema: dict | None) -> str:
    """Compute a deterministic canonical digest for a tool output schema."""
    if not isinstance(schema, dict):
        return ""
    try:
        raw = json.dumps(schema, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        raw = str(schema)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


class ManagedSession:
    """Cache-Aware Persistent Agent Session enforcing turn_t0 tiered TTL + Context Watermark (<140k) guard.

    Never switches model tier on a live session (which would invalidate 100% of prefix cache).
    Measures active context via local `transcript.jsonl` (`input_tokens + cache_read_tokens` of the
    last valid PLANNER_RESPONSE), falling back to `tokens_used(handle)` and then heuristic estimation,
    and performs a Checkpoint Clean Reboot when prefix age exceeds tiered TTL or watermark is reached.
    """

    def __init__(
        self,
        role_base: str,
        type_name: str,
        model: str,
        ttl_seconds: int,
        watermark_tokens: int,
        display_model: str | None = None,
        ttl_tiered: bool = True,
        ttl_context_tiers: tuple[tuple[int | None, int], ...] | None = None,
        on_turn_complete=None,
        resolve_type_name=None,
        on_agent_fallback=None,
    ):
        self.role_base = role_base
        self.type_name = type_name
        self.resolve_type_name = resolve_type_name
        self.on_agent_fallback = on_agent_fallback
        # Pass exact display model directly (normalizing any legacy tier alias) when using
        # `type_name="self"` or slim custom agents that omit `model:` in frontmatter.
        self.model = _normalize_explicit_model(model) or "inherit"
        self.display_model = _normalize_explicit_model(display_model or model) or self.model
        self.ttl_seconds = ttl_seconds
        self.ttl_tiered = bool(ttl_tiered)
        self.ttl_context_tiers = ttl_context_tiers
        self.on_turn_complete = on_turn_complete
        self.watermark_tokens = watermark_tokens
        self.handle = None
        self.last_active_ts = 0.0
        self.last_turn_start_ts = 0.0
        self.est_tokens = 0
        self.ctx_source = "estimated"
        self.last_usage: dict[str, int] | None = None
        self.retired_usage: dict[str, int] = {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "total_tokens": 0,
        }
        self.turns = 0
        self.reboots = 0
        self.conversation_ids: list[str] = []
        self.total_duration_seconds = 0.0
        self.locked_schema_sig: str | None = None
        self.on_reboot = None

    def matches_schema(self, schema: dict | None) -> bool:
        """Return True when the live session has not locked a different finish-tool schema."""
        if self.handle is None or not self.locked_schema_sig:
            return True
        return self.locked_schema_sig == _schema_signature(schema)

    def _capture_conversation_id(self) -> None:
        cid = getattr(self.handle, "conversation_id", None) if self.handle is not None else None
        if cid and str(cid) not in self.conversation_ids:
            self.conversation_ids.append(str(cid))

    def _retire_current_usage(self) -> None:
        usage = _read_agent_tokens(self.handle) or self.last_usage
        if usage:
            for k in self.retired_usage:
                self.retired_usage[k] += int(usage.get(k) or 0)
        self.last_usage = None

    def total_usage(self) -> dict[str, int]:
        live = _read_agent_tokens(self.handle) or self.last_usage or {}
        return {
            k: self.retired_usage[k] + int(live.get(k) or 0)
            for k in self.retired_usage
        }

    def effective_ttl_seconds(self, ctx_tokens: int | None = None) -> int:
        base_ttl = int(self.ttl_seconds)
        if not self.ttl_tiered:
            return base_ttl
        ctx = self.est_tokens if ctx_tokens is None else int(ctx_tokens)
        tiers = self.ttl_context_tiers or (
            (100_000, 600),
            (150_000, 540),
            (None, 480),
        )
        cap = base_ttl
        for upper, tier_ttl in tiers:
            if upper is None or ctx < upper:
                cap = int(tier_ttl)
                break
        return min(base_ttl, cap)

    def can_warm_reuse(
        self,
        now_ts: float,
        incoming_tokens: int,
        watermark_override: int | None = None,
    ) -> tuple[bool, str]:
        if self.handle is None:
            return False, "cold_start"
        idle = max(0.0, now_ts - self.last_active_ts)
        prefix_age = max(0.0, now_ts - self.last_turn_start_ts) if self.last_turn_start_ts > 0 else idle
        eff_ttl = self.effective_ttl_seconds()
        if idle >= eff_ttl:
            return (
                False,
                f"ttl_expired(idle={idle:.0f}s>={eff_ttl}s, prefix_age={prefix_age:.0f}s, "
                f"eff_ttl={eff_ttl}s, ctx={self.est_tokens})",
            )
        effective_watermark = watermark_override if watermark_override is not None else self.watermark_tokens
        projected = self.est_tokens + incoming_tokens
        if projected >= effective_watermark:
            return False, f"watermark_exceeded({projected}>={effective_watermark}, {self.ctx_source})"
        return (
            True,
            f"warm_reuse(idle={idle:.0f}s, prefix_age={prefix_age:.0f}s, eff_ttl={eff_ttl}s, "
            f"ctx={self.est_tokens} [{self.ctx_source}])",
        )

    async def run_turn(
        self,
        warm_prompt: str,
        cold_prompt: str,
        schema: dict,
        turn_label: str,
        watermark_override: int | None = None,
    ) -> tuple[dict, str]:
        now_ts = time.monotonic()
        warm_ok, reason = self.can_warm_reuse(
            now_ts,
            _est_tokens(warm_prompt),
            watermark_override=watermark_override,
        )
        if warm_ok:
            prompt_to_send = warm_prompt
        else:
            if self.handle is not None:
                self._retire_current_usage()
                self.reboots += 1
                _obs_emit(
                    "session_reboot",
                    data={
                        "role": self.role_base,
                        "reason": reason,
                        "reboots": self.reboots,
                        "est_tokens": self.est_tokens,
                        "ctx_source": self.ctx_source,
                    },
                )
            if callable(self.resolve_type_name):
                self.type_name = str(self.resolve_type_name() or "self")
            suffix = f" [Checkpoint #{self.reboots}]" if self.reboots > 0 else ""
            self.handle = agent(
                role=f"{self.role_base}{suffix}",
                type_name=self.type_name,
                workspace="inherit",
                model=self.model,
            )
            self.est_tokens = 4500 if self.type_name != "self" else 12000
            self.ctx_source = "estimated"
            self.last_turn_start_ts = 0.0
            self.locked_schema_sig = None
            prompt_to_send = cold_prompt

        req_schema_sig = _schema_signature(schema)
        if warm_ok and self.locked_schema_sig and req_schema_sig and req_schema_sig != self.locked_schema_sig:
            log(
                f"[Schema Cache Guard] {self.role_base} {turn_label}: schema changed on warm session "
                f"({self.locked_schema_sig} -> {req_schema_sig}); prefix cache may reset"
            )
        self.locked_schema_sig = req_schema_sig or self.locked_schema_sig

        turn_t0 = time.monotonic()
        try:
            res = await self.handle(prompt_to_send, schema=schema)
        except Exception as exc:
            if self.type_name != "self" and _is_agent_resolution_error(exc):
                failed_type = self.type_name
                if callable(self.on_agent_fallback):
                    self.on_agent_fallback(failed_type, exc)
                self._capture_conversation_id()
                self._retire_current_usage()
                self.type_name = "self"
                self.handle = agent(
                    role=f"{self.role_base} [Fallback:self]",
                    type_name="self",
                    workspace="inherit",
                    model=self.model,
                )
                self.est_tokens = 12000
                self.ctx_source = "estimated"
                self.last_turn_start_ts = 0.0
                warm_ok = False
                turn_t0 = time.monotonic()
                try:
                    res = await self.handle(cold_prompt, schema=schema)
                    reason = "fallback_agent(self)"
                except Exception as exc_after_agent_fb:
                    exc = exc_after_agent_fb
                    err_lower = str(exc).lower()
                    fallback = _resolve_model_fallback(self.model)
                    if fallback and fallback != self.model and any(k in err_lower for k in ("model", "invalid", "unsupported", "entitlement", "quota")):
                        log(f"[Model Fallback] {self.role_base}: {self.model} -> {fallback} ({exc})")
                        self._capture_conversation_id()
                        self._retire_current_usage()
                        self.model = fallback
                        self.handle = agent(
                            role=f"{self.role_base} [Fallback:{fallback}]",
                            type_name="self",
                            workspace="inherit",
                            model=fallback,
                        )
                        self.est_tokens = 12000
                        self.ctx_source = "estimated"
                        self.last_turn_start_ts = 0.0
                        warm_ok = False
                        turn_t0 = time.monotonic()
                        res = await self.handle(cold_prompt, schema=schema)
                        reason = f"fallback(self,{fallback})"
                    else:
                        self._capture_conversation_id()
                        raise
            else:
                err_lower = str(exc).lower()
                fallback = _resolve_model_fallback(self.model)
                if fallback and fallback != self.model and any(k in err_lower for k in ("model", "invalid", "unsupported", "entitlement", "quota")):
                    log(f"[Model Fallback] {self.role_base}: {self.model} -> {fallback} ({exc})")
                    self._capture_conversation_id()
                    self._retire_current_usage()
                    self.model = fallback
                    self.handle = agent(
                        role=f"{self.role_base} [Fallback:{fallback}]",
                        type_name=self.type_name,
                        workspace="inherit",
                        model=fallback,
                    )
                    self.est_tokens = 4500 if self.type_name != "self" else 12000
                    self.ctx_source = "estimated"
                    self.last_turn_start_ts = 0.0
                    warm_ok = False
                    turn_t0 = time.monotonic()
                    res = await self.handle(cold_prompt, schema=schema)
                    reason = f"fallback({fallback})"
                else:
                    self._capture_conversation_id()
                    raise

        now_done = time.monotonic()
        self.total_duration_seconds += max(0.0, now_done - turn_t0)
        self._capture_conversation_id()
        self.last_active_ts = now_done
        self.last_turn_start_ts = turn_t0
        self.turns += 1
        if callable(self.on_turn_complete):
            self.on_turn_complete(self.model)
        res_est = _est_tokens(json.dumps(res, ensure_ascii=False))
        usage = _read_agent_tokens(self.handle)
        if usage and (
            usage["input_tokens"] > 0
            or usage["cache_read_tokens"] > 0
            or usage["output_tokens"] > 0
            or usage["total_tokens"] > 0
        ):
            self.last_usage = usage
        transcript_stats = _read_transcript_planner_stats(
            getattr(self.handle, "conversation_id", None)
        )
        transcript_active = transcript_stats["last_active_tokens"] if transcript_stats is not None else None
        cold_cache_hit = (
            int(transcript_stats.get("cold_start_cache") or 0)
            if (not warm_ok and transcript_stats is not None)
            else 0
        )
        usage_note = ""
        if usage and (usage["input_tokens"] + usage["cache_read_tokens"]) > 0:
            tot_in = usage["input_tokens"] + usage["cache_read_tokens"]
            hit_pct = usage["cache_read_tokens"] / tot_in * 100.0
            usage_note = f", cache_hit={hit_pct:.1f}%, out={usage['output_tokens']}"
        elif usage and usage["output_tokens"] > 0:
            usage_note = f", out={usage['output_tokens']}"
        prefix_cache_note = f", prefix_cache={cold_cache_hit}" if cold_cache_hit > 0 else ""
        if transcript_active is not None and transcript_active > 0:
            self.est_tokens = transcript_active + res_est
            self.ctx_source = "measured_transcript"
        elif usage and usage["input_tokens"] > 0:
            self.est_tokens = usage["input_tokens"] + res_est
            self.ctx_source = "measured"
        else:
            self.est_tokens += _est_tokens(prompt_to_send) + res_est + 2500
            self.ctx_source = "estimated"
        log(
            f"[Session:{self.role_base}] {turn_label} -> {reason} "
            f"(model={self.model}, ctx={self.est_tokens} [{self.ctx_source}]{usage_note}{prefix_cache_note})"
        )
        return res, reason


# ---------------------------------------------------------------------------
# 1. Input Parsing & Pre-Flight Initialization (Phase 0)
# ---------------------------------------------------------------------------
requirement = str(args.get("requirement") or "").strip()
task_id = str(args.get("task_id") or "").strip()
plan_path = str(args.get("plan_handoff_path") or args.get("plan_path") or "").strip()
plan_content = str(args.get("plan_content") or args.get("plan_markdown") or "").strip()
has_inline_b2_plan = bool(plan_content)
explicit_title = str(args.get("title") or "").strip()
skip_impl = bool(args.get("skip_impl", False))
raw_p2_fix_items = args.get("p2_fix_items")
if isinstance(raw_p2_fix_items, (str, int)) and not isinstance(raw_p2_fix_items, bool):
    p2_fix_items = [raw_p2_fix_items]
elif isinstance(raw_p2_fix_items, list):
    p2_fix_items = list(raw_p2_fix_items)
else:
    p2_fix_items = []
p2_fix_all = bool(args.get("p2_fix_all", False))
p2_fix_mode = p2_fix_all or bool(p2_fix_items)
closeout_only = bool(args.get("closeout_only", False))
auto_commit = bool(args.get("auto_commit", True))
auto_push = bool(args.get("auto_push", True))
auto_cleanup = bool(args.get("auto_cleanup", True))
commit_model_override = _normalize_explicit_model(str(args.get("commit_model") or ""))

if closeout_only and p2_fix_mode:
    raise ValueError("Cannot combine closeout_only=True with p2_fix_all/p2_fix_items.")
if p2_fix_mode and skip_impl:
    raise ValueError("Cannot combine skip_impl=True with p2_fix_all/p2_fix_items.")
if has_inline_b2_plan and (closeout_only or p2_fix_mode or skip_impl):
    raise ValueError("Cannot combine plan_content with skip_impl/p2_fix/closeout_only.")
if has_inline_b2_plan and plan_path:
    raise ValueError("Cannot combine plan_content with plan_handoff_path/plan_path.")

skip_plan = bool(args.get("skip_plan", False)) or skip_impl or p2_fix_mode or closeout_only or has_inline_b2_plan
explicit_max_rounds = args.get("max_rounds") is not None
max_rounds = int(args.get("max_rounds", 3))
max_gate_retries = int(args.get("max_gate_retries", 2))
run_local_gate = bool(args.get("run_local_gate", True))
raw_local_gate_timeout_arg = args.get("local_gate_timeout_seconds")
raw_full_verify_timeout_arg = args.get("full_verify_timeout_seconds")
local_gate_mode = str(args.get("local_gate_mode") or "auto").strip().lower()
if local_gate_mode not in ("auto", "serial"):
    raise ValueError(f"Invalid local_gate_mode={local_gate_mode!r}; expected 'auto' or 'serial'.")
local_gate_parallel_grace_seconds = max(0.0, float(args.get("local_gate_parallel_grace_seconds", 10.0)))
raw_sibling_gate_retry_delay_arg = args.get("sibling_gate_retry_delay_seconds")
profile = str(args.get("profile") or "balanced").strip().lower()
raw_auto_fix_p2_max_arg = args.get("auto_fix_p2_max_items")
raw_auto_fix_p2_loc_arg = args.get("auto_fix_p2_localized_only")
raw_same_session_plan_mode = args.get("same_session_plan_mode")
same_session_plan_mode = (
    "same_model" if raw_same_session_plan_mode is None else str(raw_same_session_plan_mode).strip().lower()
)
if same_session_plan_mode not in ("same_model", "off"):
    raise ValueError(
        f"Invalid same_session_plan_mode={same_session_plan_mode!r}; expected 'same_model' or 'off'."
    )
requested_tier = str(args.get("tier") or "auto").strip()
blocking_policy = str(args.get("blocking_policy") or "P0+P1").strip().upper()
cache_ttl_seconds = int(args.get("cache_ttl_seconds", 600))
cache_ttl_tiered = bool(args.get("cache_ttl_tiered", True))
cross_session_prefix_cache_ttl_seconds = max(0, int(args.get("cross_session_prefix_cache_ttl_seconds", 180)))
context_watermark_tokens = int(args.get("context_watermark_tokens", 140_000))
local_gate_fix_watermark_tokens = int(args.get("local_gate_fix_watermark_tokens", 135_000))
localized_fix_watermark_tokens = int(args.get("localized_fix_watermark_tokens", 200_000))
same_round_turn2_watermark_tokens = int(args.get("same_round_turn2_watermark_tokens", 180_000))
single_session_review_max_tokens = int(args.get("single_session_review_max_tokens", 35_000))
dual_session_patch_bytes = int(args.get("dual_session_patch_bytes", 75_000))
dual_session_raw_patch_bytes = int(args.get("dual_session_raw_patch_bytes", 120_000))
dual_session_raw_min_prod_patch_bytes = int(args.get("dual_session_raw_min_prod_patch_bytes", 15_000))
dual_session_min_files = int(args.get("dual_session_min_files", 10))
dual_session_min_files_prod_patch_bytes = int(args.get("dual_session_min_files_prod_patch_bytes", 35_000))
r1_single_turn_max_bytes = int(args.get("r1_single_turn_max_bytes", 15_000))
r1_single_turn_max_prod_files = int(args.get("r1_single_turn_max_prod_files", 3))
r1_tier_m_single_turn_max_prod_files = int(args.get("r1_tier_m_single_turn_max_prod_files", 8))
r1_tier_m_single_turn_max_prod_bytes = int(args.get("r1_tier_m_single_turn_max_prod_bytes", 30_000))
r1_tier_m_single_turn_max_payload_tokens = int(args.get("r1_tier_m_single_turn_max_payload_tokens", 28_000))
p2_light_work_max_items = int(args.get("p2_light_work_max_items", 2))
p2_light_work_localized_max_items = int(args.get("p2_light_work_localized_max_items", 4))
p2_single_turn_max_bytes = int(args.get("p2_single_turn_max_bytes", 30_000))
p2_single_turn_prod_max_bytes = int(args.get("p2_single_turn_prod_max_bytes", 18_000))
r2_reboot_single_turn_max_prod_bytes = int(args.get("r2_reboot_single_turn_max_prod_bytes", 15_000))
r2_warm_single_turn_max_prod_bytes = int(args.get("r2_warm_single_turn_max_prod_bytes", 15_000))
standards_max_chars = int(args.get("standards_max_chars", 18000))
work_standards_max_chars = int(args.get("work_standards_max_chars", 8000))
recheck_standards_max_chars = int(args.get("recheck_standards_max_chars", 4000))
target_range_context_lines = int(args.get("target_range_context_lines", 15))
target_range_max_file_chars = int(args.get("target_range_max_file_chars", 14000))
target_range_max_total_chars = int(args.get("target_range_max_total_chars", 38000))
target_range_coalesce_max_lines = int(args.get("target_range_coalesce_max_lines", 260))
work_callee_max_total_chars = int(args.get("work_callee_max_total_chars", 10000))
new_file_inline_max_chars = int(args.get("new_file_inline_max_chars", 24000))
prod_func_context_max_chars = int(args.get("prod_func_context_max_chars", 16000))
callee_contract_max_chars = int(args.get("callee_contract_max_chars", 8000))
test_diff_inline_max_bytes = int(args.get("test_diff_inline_max_bytes", 6000))
inline_diff_max_bytes = int(args.get("inline_diff_max_bytes", 45_000))
force_dual_session_review = bool(args.get("force_dual_session_review", False))
commit_mode = str(args.get("commit_mode") or "auto").strip().lower()
if commit_mode not in ("auto", "llm", "template"):
    raise ValueError(f"Invalid commit_mode={commit_mode!r}; expected 'auto', 'llm', or 'template'.")
raw_use_slim_agents_arg = args.get("use_slim_agents")
_parse_use_slim_agents_arg(raw_use_slim_agents_arg)
raw_extra_constraints_arg = args.get("extra_constraints")
wf_start_ts = time.monotonic()

workspace_root, workspace_root_source, primary_workspace = _resolve_workspace_root(args, WORKSPACES)
is_external_workspace = bool(primary_workspace is not None and workspace_root != primary_workspace)
enable_local_gate_env_blocker_memory = bool(args.get("enable_local_gate_env_blocker_memory", True))

# Resolve existing active workflow when skipping plan OR when invoked bare (no requirement / task_id / plan_path / plan_content)
if not task_id and (not has_inline_b2_plan) and (skip_plan or plan_path or not requirement):
    active_ptr = workspace_root / ".handoff" / ".active-workflow.json"
    if active_ptr.exists():
        ptr_data = json.loads(active_ptr.read_text(encoding="utf-8"))
        cand_tid = str(ptr_data.get("task_id") or "").strip()
        cand_state_path = workspace_root / ".handoff" / cand_tid / "state.json" if cand_tid else None
        cand_plan_path = workspace_root / ".handoff" / cand_tid / "01-plan-handoff.md" if cand_tid else None
        if skip_plan or plan_path:
            task_id = cand_tid
        elif cand_tid and cand_state_path and cand_state_path.exists() and cand_plan_path and cand_plan_path.exists():
            cand_state = json.loads(cand_state_path.read_text(encoding="utf-8"))
            if str(cand_state.get("status") or "").upper() != "APPROVED":
                task_id = cand_tid
                plan_path = str(cand_plan_path.relative_to(workspace_root))
                skip_plan = True

if task_id and not plan_path and not has_inline_b2_plan:
    candidate = workspace_root / ".handoff" / task_id / "01-plan-handoff.md"
    if candidate.exists():
        plan_path = str(candidate.relative_to(workspace_root))
        skip_plan = True
elif plan_path:
    resolved_plan = Path(plan_path)
    if not resolved_plan.is_absolute():
        resolved_plan = workspace_root / resolved_plan
    if not resolved_plan.exists():
        raise FileNotFoundError(f"Plan handoff file not found: {resolved_plan}")
    skip_plan = True

if skip_plan and not has_inline_b2_plan:
    if not task_id:
        raise ValueError(
            "skip_plan=True (or p2_fix/closeout_only) requires an initialized workflow task_id "
            "(call init_workflow + save_plan_handoff first, or pass args['plan_content'] / args['task_id'])."
        )
    state_file = workspace_root / ".handoff" / task_id / "state.json"
    if not state_file.exists():
        raise FileNotFoundError(f"Workflow state not found for task_id={task_id!r}: {state_file}")
    if not closeout_only and not plan_path:
        raise ValueError(
            f"skip_plan=True requires an existing plan file for task_id={task_id!r} "
            "(expected .handoff/<task-id>/01-plan-handoff.md or args['plan_handoff_path'])."
        )
elif not requirement and not has_inline_b2_plan:
    raise ValueError(
        "Missing required workflow argument: provide args['requirement'] to run planning, "
        "args['plan_content'] for one-shot B2 execution, or an existing args['task_id'] / args['plan_handoff_path'] with skip_plan=True."
    )

phase("0. Pre-Flight Context, Tier & Baseline Discovery (0 Token)")
inline_b2_title = (
    explicit_title or _extract_markdown_title(plan_content) or requirement[:60]
    if has_inline_b2_plan
    else (explicit_title or requirement[:60])
)
if has_inline_b2_plan and not requirement:
    requirement = inline_b2_title or task_id
standards_files, standards_excerpt = _collect_standards_excerpt(workspace_root, max_total_chars=standards_max_chars)
inline_b2_contract: dict | None = None
if has_inline_b2_plan:
    inline_b2_contract = _prepare_inline_b2_plan_contract(
        workspace_root,
        plan_content,
        args,
        standards_excerpt=standards_excerpt,
    )
if not task_id:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    task_id = f"{stamp}-{_slugify((inline_b2_title or requirement)[:60])}"

task_dir = workspace_root / ".handoff" / task_id
state_path = task_dir / "state.json"
_, work_standards_excerpt = _collect_standards_excerpt(workspace_root, max_total_chars=work_standards_max_chars)
_, compact_standards_excerpt = _collect_standards_excerpt(workspace_root, max_total_chars=recheck_standards_max_chars)
repo_layout = _collect_repo_layout(workspace_root)
build_env_hint = _collect_build_env_hint(workspace_root)
phase_metrics: dict[str, dict] = {}
one_shot_counters: dict[str, int] = {"calls": 0}
run_session_ids: list[str] = []


def _load_observability_module():
    candidates: list[Path] = []
    try:
        frame = inspect.currentframe()
        if frame is not None and frame.f_code and frame.f_code.co_filename:
            candidates.append(Path(frame.f_code.co_filename).resolve().parent / "observability.py")
    except Exception:
        pass
    g_file = globals().get("__file__")
    if g_file:
        candidates.append(Path(str(g_file)).resolve().parent / "observability.py")
    candidates.append(Path.home() / ".gemini" / "config" / "plugins" / "agy-pdd" / "scripts" / "observability.py")
    for cand in candidates:
        if cand.is_file():
            try:
                spec = importlib.util.spec_from_file_location("agy_pdd_observability", str(cand))
                if spec is not None and spec.loader is not None:
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    return mod
            except Exception:
                continue
    return None


_obs_mod = _load_observability_module()
_obs_recorder = None


def _obs_emit(event: str, *, phase_name: str | None = None, round_num: int | None = None, data: dict | None = None) -> None:
    if _obs_recorder is not None:
        try:
            _obs_recorder.emit(event, phase=phase_name, round_num=round_num, data=data)
        except Exception:
            pass


def _obs_notify(event: str, title: str, message: str, *, status: str = "", payload: dict | None = None) -> None:
    if _obs_recorder is not None:
        try:
            _obs_recorder.notify(event, title, message, status=status, payload=payload)
        except Exception:
            pass


def _record_run_session_id(cid) -> None:
    if not cid:
        return
    cid_str = str(cid).strip()
    if cid_str and cid_str not in run_session_ids:
        run_session_ids.append(cid_str)

if state_path.exists():
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if not requirement:
        requirement = str(state.get("requirement") or state.get("title") or task_id)
    tier = _infer_tier(requirement, requested_tier if requested_tier.lower() != "auto" else str(state.get("tier") or "auto"))
    if args.get("profile") is None and state.get("profile"):
        profile = str(state["profile"]).strip().lower()
    if args.get("blocking_policy") is None and state.get("blocking_policy"):
        blocking_policy = str(state["blocking_policy"]).upper()
    git_baseline = state.get("git_baseline")
    if not git_baseline:
        git_baseline = _capture_git_baseline(workspace_root)
        if skip_impl:
            # Only exclude task-scoped files under review from initial_dirty_files; keep unrelated dirty files isolated.
            plan_text_for_scope = ""
            if plan_path:
                rp_scope = Path(plan_path) if Path(plan_path).is_absolute() else (workspace_root / plan_path)
                if rp_scope.is_file():
                    try:
                        plan_text_for_scope = rp_scope.read_text(encoding="utf-8", errors="replace")
                    except Exception:
                        plan_text_for_scope = ""
            scope_files = set(_collect_known_task_files(state))
            scope_files.update(
                _extract_requirement_target_files(workspace_root, f"{requirement}\n{plan_text_for_scope}", max_files=30)
            )
            if scope_files:
                git_baseline["initial_dirty_files"] = [
                    p for p in (git_baseline.get("initial_dirty_files") or [])
                    if _normalize_rel_path(p) not in scope_files
                ]
                orig_hashes = git_baseline.get("initial_dirty_hashes") or {}
                git_baseline["initial_dirty_hashes"] = {
                    k: v for k, v in orig_hashes.items()
                    if _normalize_rel_path(k) not in scope_files
                }
            else:
                git_baseline["initial_dirty_files"] = []
                git_baseline["initial_dirty_hashes"] = {}
else:
    tier = _infer_tier(requirement, requested_tier)
    git_baseline = _capture_git_baseline(workspace_root)
    state = {
        "task_id": task_id,
        "title": inline_b2_title or requirement[:60],
        "requirement": requirement,
        "workspace_path": str(workspace_root),
        "status": "PLANNING",
        "round": 1,
        "max_rounds": max_rounds,
        "tier": tier,
        "profile": profile,
        "blocking_policy": blocking_policy,
        "git_baseline": git_baseline,
        "standards_files": standards_files,
        "plan_contract": None,
        "failed_verify_cmd_sigs": [],
        "sessions": {"planner_session_id": None, "implementer_session_id": None, "reviewer_session_ids": []},
        "artifacts": {"plan_handoff": None, "impl_handoffs": [], "reviews": [], "diffs": []},
        "last_review": None,
        "created_at": _utc_now(),
        "updated_at": _utc_now(),
    }

models = _resolve_tier_models(tier, profile, args)
if _obs_mod is not None:
    try:
        _obs_tel_dir = args.get("telemetry_dir") or ""
        _obs_saved = _obs_mod.load_settings(_obs_tel_dir)
        _obs_dispatcher = _obs_mod.NotificationDispatcher(
            webhook_url=str(args.get("notify_webhook_url") if args.get("notify_webhook_url") is not None else _obs_saved.get("notify_webhook_url", "")),
            notify_macos=bool(args.get("notify_macos") if args.get("notify_macos") is not None else _obs_saved.get("notify_macos", False)),
            notify_cmd=str(args.get("notify_cmd") if args.get("notify_cmd") is not None else _obs_saved.get("notify_cmd", "")),
            notify_events=args.get("notify_events") if args.get("notify_events") is not None else _obs_saved.get("notify_events"),
            timeout_seconds=float(args.get("notify_timeout_seconds") if args.get("notify_timeout_seconds") is not None else _obs_saved.get("notify_timeout_seconds", 5.0)),
        )
        _obs_recorder = _obs_mod.ObservabilityRecorder(
            task_id=task_id,
            task_dir=task_dir,
            workspace_root=workspace_root,
            tier=tier,
            profile=profile,
            telemetry_dir=_obs_tel_dir,
            dispatcher=_obs_dispatcher,
            enabled=bool(args.get("observability_enabled") if args.get("observability_enabled") is not None else _obs_saved.get("observability_enabled", True)),
        )
        _orig_phase_fn = globals().get("phase")
        if callable(_orig_phase_fn):
            def _obs_phase_wrapper(name: str):
                if _obs_recorder is not None:
                    _obs_recorder.record_phase(name)
                return _orig_phase_fn(name)

            globals()["phase"] = _obs_phase_wrapper

        _obs_emit(
            "workflow_start",
            phase_name="0. Pre-Flight",
            round_num=int(state.get("round") or 1),
            data={
                "tier": tier,
                "profile": profile,
                "title": str(state.get("title") or task_id)[:120],
                "skip_plan": bool(skip_plan),
                "skip_impl": bool(skip_impl),
            },
        )
    except Exception:
        _obs_recorder = None
is_lean_profile = (profile == "lean")
if raw_auto_fix_p2_max_arg is None:
    if profile == "balanced":
        auto_fix_p2_max_items = 4
        auto_fix_p2_localized_only = True if raw_auto_fix_p2_loc_arg is None else bool(raw_auto_fix_p2_loc_arg)
    else:
        auto_fix_p2_max_items = 0
        auto_fix_p2_localized_only = False if raw_auto_fix_p2_loc_arg is None else bool(raw_auto_fix_p2_loc_arg)
else:
    auto_fix_p2_max_items = _parse_non_negative_int(raw_auto_fix_p2_max_arg, 0)
    auto_fix_p2_localized_only = False if raw_auto_fix_p2_loc_arg is None else bool(raw_auto_fix_p2_loc_arg)
if is_lean_profile and (not explicit_max_rounds):
    max_rounds = 2
explicit_enable_scouts = "enable_scouts" in args and args.get("enable_scouts") is not None
enable_scouts = bool(args.get("enable_scouts", tier == "L" and not is_lean_profile))
scout_auto_max_files = int(args.get("scout_auto_max_files", 60))
enable_plan_critique = bool(args.get("enable_plan_critique", tier == "L" and profile == "quality"))
plan_max_chars = int(
    args.get(
        "plan_max_chars",
        2500 if is_lean_profile else (3500 if tier in ("S", "M") else (6000 if profile == "quality" else 4500)),
    )
)
collect_p2 = bool(args.get("collect_p2", not is_lean_profile))
inline_plan_mode = str(args.get("inline_plan_mode") or ("auto" if is_lean_profile else "off")).strip().lower()
requirement_passthrough_max_chars = int(args.get("requirement_passthrough_max_chars", 6000))
original_req_excerpt = _build_original_requirement_excerpt(
    requirement,
    task_id=task_id,
    max_chars=requirement_passthrough_max_chars,
)
compact_req_excerpt = _build_original_requirement_excerpt(
    requirement,
    task_id=task_id,
    max_chars=min(2500, requirement_passthrough_max_chars),
)
if inline_plan_mode not in ("auto", "force", "off"):
    raise ValueError(f"Invalid inline_plan_mode={inline_plan_mode!r}; expected 'auto', 'force', or 'off'.")
lean_review_policy = str(args.get("lean_review_policy") or ("auto" if is_lean_profile else "full")).strip().lower()
if lean_review_policy not in ("auto", "always", "full"):
    raise ValueError(f"Invalid lean_review_policy={lean_review_policy!r}; expected 'auto', 'always', or 'full'.")
enable_static_ast_gate = bool(args.get("enable_static_ast_gate", True))
lean_skip_review_max_prod_files = int(args.get("lean_skip_review_max_prod_files", 3))
lean_skip_review_max_prod_bytes = int(args.get("lean_skip_review_max_prod_bytes", 15_000))
lean_dual_session_patch_bytes = int(args.get("lean_dual_session_patch_bytes", 80_000))
if closeout_only and isinstance(state.get("model_display_names"), dict):
    merged_models = dict(models)
    merged_models.update({k: _normalize_explicit_model(str(v)) for k, v in state["model_display_names"].items() if v})
    merged_models.update(_extract_model_overrides(args))
    models = merged_models
wf_models = _resolve_workflow_models(models)
commit_model = commit_model_override or models.get("committer", "Gemini Helium (Low)")
state["tier"] = tier
state["profile"] = profile
state["blocking_policy"] = blocking_policy
state["max_rounds"] = max_rounds
state["workspace_path"] = str(workspace_root)
state["workspace_root_source"] = workspace_root_source
if not isinstance(state.get("known_env_gate_failures"), dict):
    state["known_env_gate_failures"] = {}
state["standards_files"] = standards_files
state["git_baseline"] = git_baseline
state["model_display_names"] = models
state["models"] = {k: DISPLAY_TO_CLI_MODEL.get(v, v) for k, v in models.items()}
state["workflow_model_tiers"] = wf_models

prev_context_policy = state.get("context_policy") if isinstance(state.get("context_policy"), dict) else None
local_gate_timeout_seconds, full_verify_timeout_seconds = _resolve_gate_timeouts(
    raw_local_gate_timeout_arg,
    raw_full_verify_timeout_arg,
    prev_context_policy,
)
if raw_sibling_gate_retry_delay_arg is not None:
    try:
        sibling_gate_retry_delay_seconds = max(0.0, float(raw_sibling_gate_retry_delay_arg))
    except (TypeError, ValueError):
        sibling_gate_retry_delay_seconds = 10.0
elif isinstance(prev_context_policy, dict) and prev_context_policy.get("sibling_gate_retry_delay_seconds") is not None:
    try:
        sibling_gate_retry_delay_seconds = max(0.0, float(prev_context_policy["sibling_gate_retry_delay_seconds"]))
    except (TypeError, ValueError):
        sibling_gate_retry_delay_seconds = 10.0
else:
    sibling_gate_retry_delay_seconds = 10.0
use_slim_agents, slim_agents_source = _resolve_use_slim_agents(
    raw_use_slim_agents_arg,
    prev_context_policy,
    profile,
)
extra_constraints = (
    _normalize_extra_constraints(raw_extra_constraints_arg)
    if raw_extra_constraints_arg is not None
    else _normalize_extra_constraints(state.get("extra_constraints"))
)
if extra_constraints:
    state["extra_constraints"] = extra_constraints

slim_agent_runtime = {
    "enabled": bool(use_slim_agents),
    "source": slim_agents_source,
}


def _resolve_agent_type(role_kind: str) -> str:
    if not slim_agent_runtime["enabled"]:
        return "self"
    return SLIM_WORKER_AGENT if role_kind == "worker" else SLIM_REVIEWER_AGENT


def _workflow_agent_type_label() -> str:
    return (
        f"slim({SLIM_WORKER_AGENT},{SLIM_REVIEWER_AGENT})"
        if slim_agent_runtime["enabled"]
        else "self"
    )


def _trigger_slim_agent_fallback(failed_type: str, exc: Exception) -> None:
    if not slim_agent_runtime["enabled"]:
        return
    slim_agent_runtime["enabled"] = False
    slim_agent_runtime["source"] = "fallback_self"
    state["workflow_agent_type"] = "self"
    if isinstance(state.get("context_policy"), dict):
        state["context_policy"]["use_slim_agents"] = False
        state["context_policy"]["slim_agents_source"] = "fallback_self"
    if state_path.exists():
        _persist_state(workspace_root, task_id, state)
    log(f"[Slim Agent Fallback] {failed_type} -> self (0-Token safe downgrade: {exc})")


def _cold_context_header(*, include_workspace_root: bool = True, include_constraints: bool = True) -> str:
    parts: list[str] = []
    if include_workspace_root and (slim_agent_runtime["enabled"] or is_external_workspace):
        ws_hdr = f"Workspace root: {workspace_root}"
        if is_external_workspace:
            ws_hdr += (
                f"\n[Cross-Workspace Mode] 目标仓库根目录与默认会话工作区（{primary_workspace}）不同："
                f'所有 `run_command` 必须先 `cd "{workspace_root}" && ...`；'
                f"所有 `read_file`/`edit_file`/`write_file` 必须使用 `{workspace_root}` 下的绝对路径；"
                f"下文中的相对路径（含 `.handoff/...`）均相对于 `{workspace_root}` 解析。"
            )
        parts.append(ws_hdr)
    if include_constraints and extra_constraints:
        parts.append(f"## 额外约束与个人全局规则摘要（主会话透传，必须遵守）\n{extra_constraints}")
    return ("\n\n".join(parts) + "\n\n") if parts else ""


async def _await_oneshot_agent(
    prompt_text: str,
    *,
    schema: dict,
    role: str,
    model: str,
    role_kind: str,
):
    exec_type = _resolve_agent_type(role_kind)
    exec_model = _normalize_explicit_model(model) or "inherit"
    handle = agent(
        prompt_text,
        schema=schema,
        role=role,
        type_name=exec_type,
        workspace="inherit",
        model=exec_model,
    )
    try:
        res = await handle
        return handle, res
    except Exception as exc:
        if exec_type != "self" and _is_agent_resolution_error(exc):
            _trigger_slim_agent_fallback(exec_type, exc)
            fb_handle = agent(
                prompt_text,
                schema=schema,
                role=f"{role} [Fallback:self]",
                type_name="self",
                workspace="inherit",
                model=exec_model,
            )
            res = await fb_handle
            return fb_handle, res
        raise


state["workflow_agent_type"] = _workflow_agent_type_label()
state.setdefault("failed_verify_cmd_sigs", [])
failed_verify_cmd_sigs: set[str] = {
    _normalize_verify_cmd_sig(c) for c in (state.get("failed_verify_cmd_sigs") or []) if _normalize_verify_cmd_sig(c)
}
state.setdefault("sessions", {"planner_session_id": None, "implementer_session_id": None, "reviewer_session_ids": []})
raw_model_active = state.get("model_last_active_at")
model_last_active_at: dict[str, float] = {}
if isinstance(raw_model_active, dict):
    for mk, mv in raw_model_active.items():
        _record_model_activity(model_last_active_at, mk, now_epoch=mv)
state["model_last_active_at"] = model_last_active_at
prefix_cache_decisions: list[dict] = []


def _on_model_turn_complete(active_model: str) -> None:
    _record_model_activity(model_last_active_at, active_model)


def _record_warm_prefix_reuse(stage: str, log_label: str, info: dict) -> None:
    prefix_cache_decisions.append({
        "stage": stage,
        "action": "reuse_warm_same_family",
        "from_model": info["from_model"],
        "to_model": info["to_model"],
        "warm_age_seconds": info["warm_age_seconds"],
        "ttl_seconds": cross_session_prefix_cache_ttl_seconds,
    })
    log(
        f"[Prefix Cache Reuse] {log_label} {info['from_model']} -> {info['to_model']} "
        f"(warm age={info['warm_age_seconds']:.0f}s < {cross_session_prefix_cache_ttl_seconds}s, "
        "preserving cross-session system prefix cache)"
    )


state["context_policy"] = {
    "cache_ttl_seconds": cache_ttl_seconds,
    "cache_ttl_tiered": cache_ttl_tiered,
    "cross_session_prefix_cache_ttl_seconds": cross_session_prefix_cache_ttl_seconds,
    "context_watermark_tokens": context_watermark_tokens,
    "local_gate_fix_watermark_tokens": local_gate_fix_watermark_tokens,
    "localized_fix_watermark_tokens": localized_fix_watermark_tokens,
    "same_round_turn2_watermark_tokens": same_round_turn2_watermark_tokens,
    "single_session_review_max_tokens": single_session_review_max_tokens,
    "dual_session_patch_bytes": dual_session_patch_bytes,
    "dual_session_raw_patch_bytes": dual_session_raw_patch_bytes,
    "dual_session_raw_min_prod_patch_bytes": dual_session_raw_min_prod_patch_bytes,
    "dual_session_min_files": dual_session_min_files,
    "dual_session_min_files_prod_patch_bytes": dual_session_min_files_prod_patch_bytes,
    "r1_single_turn_max_bytes": r1_single_turn_max_bytes,
    "r1_single_turn_max_prod_files": r1_single_turn_max_prod_files,
    "r1_tier_m_single_turn_max_prod_files": r1_tier_m_single_turn_max_prod_files,
    "r1_tier_m_single_turn_max_prod_bytes": r1_tier_m_single_turn_max_prod_bytes,
    "r1_tier_m_single_turn_max_payload_tokens": r1_tier_m_single_turn_max_payload_tokens,
    "p2_light_work_max_items": p2_light_work_max_items,
    "p2_light_work_localized_max_items": p2_light_work_localized_max_items,
    "auto_fix_p2_max_items": auto_fix_p2_max_items,
    "auto_fix_p2_localized_only": auto_fix_p2_localized_only,
    "same_session_plan_mode": same_session_plan_mode,
    "sibling_gate_retry_delay_seconds": sibling_gate_retry_delay_seconds,
    "p2_single_turn_max_bytes": p2_single_turn_max_bytes,
    "p2_single_turn_prod_max_bytes": p2_single_turn_prod_max_bytes,
    "r2_reboot_single_turn_max_prod_bytes": r2_reboot_single_turn_max_prod_bytes,
    "r2_warm_single_turn_max_prod_bytes": r2_warm_single_turn_max_prod_bytes,
    "standards_max_chars": standards_max_chars,
    "work_standards_max_chars": work_standards_max_chars,
    "recheck_standards_max_chars": recheck_standards_max_chars,
    "target_range_context_lines": target_range_context_lines,
    "target_range_max_file_chars": target_range_max_file_chars,
    "target_range_max_total_chars": target_range_max_total_chars,
    "target_range_coalesce_max_lines": target_range_coalesce_max_lines,
    "work_callee_max_total_chars": work_callee_max_total_chars,
    "new_file_inline_max_chars": new_file_inline_max_chars,
    "prod_func_context_max_chars": prod_func_context_max_chars,
    "callee_contract_max_chars": callee_contract_max_chars,
    "test_diff_inline_max_bytes": test_diff_inline_max_bytes,
    "local_gate_mode": local_gate_mode,
    "local_gate_parallel_grace_seconds": local_gate_parallel_grace_seconds,
    "inline_diff_max_bytes": inline_diff_max_bytes,
    "local_gate_timeout_seconds": local_gate_timeout_seconds,
    "full_verify_timeout_seconds": full_verify_timeout_seconds,
    "commit_mode": commit_mode,
    "enable_scouts": enable_scouts,
    "scout_auto_max_files": scout_auto_max_files,
    "enable_plan_critique": enable_plan_critique,
    "plan_max_chars": plan_max_chars,
    "collect_p2": collect_p2,
    "inline_plan_mode": inline_plan_mode,
    "lean_review_policy": lean_review_policy,
    "enable_static_ast_gate": enable_static_ast_gate,
    "enable_local_gate_env_blocker_memory": enable_local_gate_env_blocker_memory,
    "lean_skip_review_max_prod_files": lean_skip_review_max_prod_files,
    "lean_skip_review_max_prod_bytes": lean_skip_review_max_prod_bytes,
    "lean_dual_session_patch_bytes": lean_dual_session_patch_bytes,
    "use_slim_agents": slim_agent_runtime["enabled"],
    "slim_agents_source": slim_agent_runtime["source"],
    "slim_worker_agent": SLIM_WORKER_AGENT,
    "slim_reviewer_agent": SLIM_REVIEWER_AGENT,
    "has_extra_constraints": bool(extra_constraints),
}

# Validate mode-specific preconditions before running any agents
selected_p2_items: list[str] = []
if closeout_only and str(state.get("status") or "").upper() != "APPROVED":
    raise ValueError(
        f"closeout_only=True requires task status APPROVED, got {state.get('status')!r} for task_id={task_id!r}."
    )
if p2_fix_mode:
    if str(state.get("status") or "").upper() != "APPROVED":
        raise ValueError(
            f"p2_fix_mode requires task status APPROVED, got {state.get('status')!r} for task_id={task_id!r}."
        )
    last_rev = state.get("last_review") or {}
    p0_cnt = int(last_rev.get("p0_count") if last_rev.get("p0_count") is not None else len(last_rev.get("p0_issues") or []))
    p1_cnt = int(last_rev.get("p1_count") if last_rev.get("p1_count") is not None else len(last_rev.get("p1_issues") or []))
    if p0_cnt != 0 or p1_cnt != 0 or last_rev.get("p0_issues") or last_rev.get("p1_issues"):
        raise ValueError(
            f"p2_fix_mode requires P0=0 and P1=0 in latest review, got P0={p0_cnt}, P1={p1_cnt} for task_id={task_id!r}."
        )
    avail_p2 = list(last_rev.get("p2_issues") or [])
    selected_p2_items = _resolve_selected_p2_issues(avail_p2, p2_fix_all, p2_fix_items)

p2_work_downgraded = False
p2_work_downgrade_reason = ""
if (
    p2_fix_mode
    and p2_light_work_max_items > 0
    and profile != "quality"
    and (not bool(_extract_model_overrides(args).get("implementer")))
    and models.get("implementer") == "Gemini Helium (High)"
):
    if len(selected_p2_items) <= p2_light_work_max_items:
        p2_work_downgrade_reason = "count"
    elif (
        p2_light_work_localized_max_items > p2_light_work_max_items
        and len(selected_p2_items) <= p2_light_work_localized_max_items
        and _is_localized_p2_batch(selected_p2_items)
    ):
        p2_work_downgrade_reason = "localized"
if not str(state.get("primary_implementer_model") or "").strip():
    if (not p2_fix_mode) or bool(p2_work_downgrade_reason):
        state["primary_implementer_model"] = str(models.get("implementer") or "Gemini Helium (High)")
if p2_work_downgrade_reason:
    src_warm, src_age = _is_model_prefix_warm(
        model_last_active_at,
        "Gemini Helium (High)",
        cross_session_prefix_cache_ttl_seconds,
    )
    dst_warm, _ = _is_model_prefix_warm(
        model_last_active_at,
        "Gemini Helium (Medium)",
        cross_session_prefix_cache_ttl_seconds,
    )
    guard_blocks_downgrade = (not slim_agent_runtime["enabled"]) and src_warm and (not dst_warm)
    if slim_agent_runtime["enabled"] and src_warm and (not dst_warm):
        prefix_cache_decisions.append({
            "stage": "p2_work_downgrade",
            "action": "bypass_guard_slim",
            "from_model": "Gemini Helium (High)",
            "to_model": "Gemini Helium (Medium)",
            "orig_reason": p2_work_downgrade_reason,
            "warm_age_seconds": round(src_age or 0.0, 1),
            "ttl_seconds": cross_session_prefix_cache_ttl_seconds,
        })
        log(
            f"[P2 Work Downgrade] bypassed Prefix Cache Guard under use_slim_agents=True "
            f"(source age={src_age or 0.0:.0f}s < {cross_session_prefix_cache_ttl_seconds}s)"
        )
    if guard_blocks_downgrade:
        orig_reason = p2_work_downgrade_reason
        p2_work_downgrade_reason = "skipped_warm_prefix_cache"
        prefix_cache_decisions.append({
            "stage": "p2_work_downgrade",
            "action": "skip_downgrade",
            "from_model": "Gemini Helium (High)",
            "to_model": "Gemini Helium (High)",
            "avoided_cold_model": "Gemini Helium (Medium)",
            "orig_reason": orig_reason,
            "warm_age_seconds": round(src_age or 0.0, 1),
            "ttl_seconds": cross_session_prefix_cache_ttl_seconds,
        })
        log(
            f"[Prefix Cache Guard] skipped P2 work downgrade (Gemini Helium (High) -> Gemini Helium (Medium), "
            f"orig_reason={orig_reason}): source warm (age={src_age or 0.0:.0f}s < "
            f"{cross_session_prefix_cache_ttl_seconds}s), preserving cross-session system prefix cache"
        )
    else:
        models["implementer"] = "Gemini Helium (Medium)"
        if is_lean_profile and not _extract_model_overrides(args).get("p2_reviewer"):
            models["p2_reviewer"] = "Gemini Helium (Medium)"
        wf_models = _resolve_workflow_models(models)
        state["model_display_names"] = models
        state["models"] = {k: DISPLAY_TO_CLI_MODEL.get(v, v) for k, v in models.items()}
        state["workflow_model_tiers"] = wf_models
        p2_work_downgraded = True
        log(
            f"[P2 Work Downgrade] p2_work_downgraded=True reason={p2_work_downgrade_reason} "
            f"selected_count={len(selected_p2_items)} "
            f"(max={p2_light_work_max_items}, localized_max={p2_light_work_localized_max_items}) profile={profile} "
            f"implementer: Gemini Helium (High) -> Gemini Helium (Medium)"
        )
state["p2_work_downgraded"] = p2_work_downgraded
state["p2_work_downgrade_reason"] = p2_work_downgrade_reason

log(
    f"[Pre-Flight] task_id={task_id} workspace_root={workspace_root}({workspace_root_source}) "
    f"tier={tier} profile={profile} policy={blocking_policy} "
    f"models(plan={models['planner']}, work={models['implementer']}, rev={models['reviewer']}, p2_rev={models.get('p2_reviewer') or models['reviewer']}, commit={commit_model}) "
    f"agent_type={_workflow_agent_type_label()} slim_agents={slim_agent_runtime['enabled']}({slim_agent_runtime['source']}) "
    f"skip_plan={skip_plan} skip_impl={skip_impl} p2_fix={p2_fix_mode} closeout_only={closeout_only} "
    f"standards={standards_files}"
    + (f" extra_constraints={len(extra_constraints)}c" if extra_constraints else "")
    + (f" build_env=detected" if build_env_hint else "")
)

# ---------------------------------------------------------------------------
# 2. Structured Schemas
# ---------------------------------------------------------------------------
SCOUT_SCHEMA = {
    "type": "object",
    "required": ["focus", "relevant_files", "key_symbols", "test_commands", "brief_markdown"],
    "properties": {
        "focus": {"type": "string"},
        "relevant_files": {"type": "array", "items": {"type": "string"}},
        "key_symbols": {"type": "array", "items": {"type": "string"}},
        "test_commands": {"type": "array", "items": {"type": "string"}},
        "verified_fast_commands": {"type": "array", "items": {"type": "string"}},
        "verified_full_commands": {"type": "array", "items": {"type": "string"}},
        "env_pitfalls": {"type": "array", "items": {"type": "string"}},
        "brief_markdown": {"type": "string"},
    },
}

PLAN_SCHEMA = {
    "type": "object",
    "required": ["plan_markdown", "planned_files", "fast_verify_commands", "full_verify_commands", "summary"],
    "properties": {
        "plan_markdown": {
            "type": "string",
            "description": "Compact structured Plan Handoff (strictly <= plan_max_chars: target <=3500 chars for Tier S/M, <=2500 for lean, <=6000 for Tier L). Focus on file:start-end anchors, interface contracts, numbered AC-1..N, and risks; never write full implementation code or verbose prose.",
        },
        "recommended_tier": {"type": "string", "enum": ["S", "M", "L"]},
        "planned_files": {"type": "array", "items": {"type": "string"}},
        "fast_verify_commands": {"type": "array", "items": {"type": "string"}},
        "full_verify_commands": {"type": "array", "items": {"type": "string"}},
        "parallel_groups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "files": {"type": "array", "items": {"type": "string"}},
                    "goal": {"type": "string"},
                },
            },
        },
        "target_ranges": {
            "type": "array",
            "items": {"type": "string"},
        },
        "callee_ranges": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional read-only key dependency/callee contract ranges (up to 6, e.g. ['src/pkg/audit.py:55-95']) called by planned changes, for 0-Token read-only pre-injection into Work Agent R1.",
        },
        "summary": {"type": "string"},
    },
}

PLAN_CRITIQUE_SCHEMA = {
    "type": "object",
    "required": ["approved", "critical_gaps", "addendum_markdown"],
    "properties": {
        "approved": {"type": "boolean"},
        "critical_gaps": {"type": "array", "items": {"type": "string"}},
        "addendum_markdown": {"type": "string"},
    },
}

IMPL_SCHEMA = {
    "type": "object",
    "required": ["round", "tests_passed", "impl_markdown", "summary"],
    "properties": {
        "round": {"type": "integer"},
        "tests_passed": {"type": "boolean"},
        "impl_markdown": {"type": "string"},
        "summary": {"type": "string"},
        "env_blockers": {
            "type": "array",
            "items": {"type": "string"},
        },
        "updated_full_verify_commands": {
            "type": "array",
            "items": {"type": "string"},
        },
        "suggested_commit": {
            "type": "object",
            "required": ["commit_type", "subject"],
            "properties": {
                "commit_type": {"type": "string", "enum": list(COMMIT_TYPES)},
                "scope": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
            },
        },
    },
}

LEAN_IMPL_SCHEMA = {
    "type": "object",
    "required": ["round", "tests_passed", "summary"],
    "properties": {
        "round": {"type": "integer"},
        "tests_passed": {"type": "boolean"},
        "summary": {"type": "string"},
        "impl_markdown": {"type": "string"},
        "env_blockers": {
            "type": "array",
            "items": {"type": "string"},
        },
        "planned_files": {
            "type": "array",
            "items": {"type": "string"},
        },
        "updated_full_verify_commands": {
            "type": "array",
            "items": {"type": "string"},
        },
        "suggested_commit": {
            "type": "object",
            "required": ["commit_type", "subject"],
            "properties": {
                "commit_type": {"type": "string", "enum": list(COMMIT_TYPES)},
                "scope": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
            },
        },
    },
}

compact_impl_handoff = profile != "quality"
active_impl_schema = LEAN_IMPL_SCHEMA if compact_impl_handoff else IMPL_SCHEMA
SAME_SESSION_WORK_SCHEMA = {
    "type": "object",
    "required": ["summary"],
    "properties": {
        **PLAN_SCHEMA["properties"],
        **active_impl_schema["properties"],
    },
}

ISSUE_ITEM_SCHEMA = {
    "anyOf": [
        {"type": "string"},
        {
            "type": "object",
            "required": ["location", "title", "evidence", "fix_criteria"],
            "properties": {
                "location": {"type": "string"},
                "title": {"type": "string"},
                "evidence": {"type": "string"},
                "fix_criteria": {"type": "string"},
            },
        },
    ]
}

AXIS_REVIEW_SCHEMA = {
    "type": "object",
    "required": ["axis", "passed", "p0_issues", "p1_issues", "p2_issues", "summary"],
    "properties": {
        "axis": {"type": "string", "enum": ["standards", "spec"]},
        "passed": {"type": "boolean"},
        "p0_issues": {"type": "array", "items": ISSUE_ITEM_SCHEMA},
        "p1_issues": {"type": "array", "items": ISSUE_ITEM_SCHEMA},
        "p2_issues": {"type": "array", "items": {"type": "string"}},
        "markdown_report": {
            "type": "string",
            "description": "Optional brief note (omit or leave empty string ''); 0-Token Gatekeeper deterministically renders the full Markdown report from summary + p0/p1/p2 arrays.",
        },
        "summary": {
            "type": "string",
            "description": "Concise 1-2 sentence verdict summary (<=160 chars).",
        },
    },
}

COMBINED_DUAL_AXIS_REVIEW_SCHEMA = {
    "type": "object",
    "required": ["standards", "spec"],
    "properties": {
        "standards": AXIS_REVIEW_SCHEMA,
        "spec": AXIS_REVIEW_SCHEMA,
    },
}

LEAN_DEFECT_REVIEW_SCHEMA = {
    "type": "object",
    "required": ["passed", "p0_issues", "p1_issues", "summary"],
    "properties": {
        "passed": {"type": "boolean"},
        "p0_issues": {"type": "array", "items": ISSUE_ITEM_SCHEMA},
        "p1_issues": {"type": "array", "items": ISSUE_ITEM_SCHEMA},
        "p2_issues": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
}

SURGEON_SCHEMA = {
    "type": "object",
    "required": ["root_cause", "fix_steps", "target_files"],
    "properties": {
        "root_cause": {"type": "string"},
        "fix_steps": {"type": "array", "items": {"type": "string"}},
        "target_files": {"type": "array", "items": {"type": "string"}},
        "failure_category": {
            "type": "string",
            "enum": ["code_defect", "env_blocker"],
        },
        "env_blocker_commands": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
}

COMMIT_MSG_SCHEMA = {
    "type": "object",
    "required": ["commit_type", "subject"],
    "properties": {
        "commit_type": {"type": "string", "enum": list(COMMIT_TYPES)},
        "scope": {"type": "string"},
        "subject": {"type": "string"},
        "body": {"type": "string"},
    },
}


async def _execute_phase6_closeout(impl_summary_text: str, suggested_commit_raw: object = None) -> dict:
    """Phase 6: ultra-lean 0-token Work Agent commit / 1-shot commit message / 0-token template + safe git."""
    reused_suggested_commit = None
    if commit_mode == "auto":
        reused_suggested_commit = _validate_suggested_commit(suggested_commit_raw)
        if reused_suggested_commit is None:
            reused_suggested_commit = _validate_suggested_commit((state.get("last_impl") or {}).get("suggested_commit"))
    use_work_agent_commit = (commit_mode == "auto") and (reused_suggested_commit is not None)
    use_template_commit = (commit_mode == "template") or (commit_mode == "auto" and not use_work_agent_commit and profile in ("economy", "lean"))
    effective_commit_model = commit_model
    cm_prefix_info: dict = {}
    if (not use_work_agent_commit) and (not use_template_commit) and (not commit_model_override):
        effective_commit_model, cm_prefix_info = _select_warm_same_family_model(
            model_last_active_at,
            commit_model,
            cross_session_prefix_cache_ttl_seconds,
            max_effort_rank=3,
            allow_upgrade=(not slim_agent_runtime["enabled"]),
        )
    cm_phase_label = (
        "0-token-work-agent"
        if use_work_agent_commit
        else ("0-token-template" if use_template_commit else effective_commit_model)
    )
    phase(f"6. Ultra-Lean Closeout ({cm_phase_label} + 0-Token Safe Git)")
    initial_dirty = git_baseline.get("initial_dirty_files") or []
    is_git_repo = bool(git_baseline.get("is_git_repo", False))
    if not is_git_repo:
        rc_gw, _, _ = _run_git_raw(workspace_root, ["rev-parse", "--is-inside-work-tree"])
        is_git_repo = rc_gw == 0

    if not is_git_repo:
        clean_info = _cleanup_task_handoff(workspace_root, task_id) if auto_cleanup else {"cleaned": False}
        res = {
            "status": "NON_GIT_CLEANED" if auto_cleanup else "NON_GIT_SKIPPED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_NON_GIT",
            "cleaned": bool(clean_info.get("cleaned", False)),
            "updated_at": _utc_now(),
        }
        if not auto_cleanup:
            state["closeout"] = res
            _persist_state(workspace_root, task_id, state)
        return res

    diff_bundle_c = _capture_task_diff_bundle(
        workspace_root,
        initial_dirty,
        git_baseline=git_baseline,
        known_task_files=_collect_known_task_files(state),
        current_task_id=task_id,
        planned_files=(state.get("plan_contract") or {}).get("planned_files") or [],
        owned_files=state.get("owned_files"),
        owned_file_hashes=state.get("owned_file_hashes"),
    )
    task_files = list(diff_bundle_c.get("changed_files") or [])
    untracked_files = list(diff_bundle_c.get("untracked_files") or [])
    overlap_included = list(diff_bundle_c.get("overlap_included_files") or [])
    overlap_reasons = dict(diff_bundle_c.get("overlap_reasons") or {})
    sibling_excluded_files = list(diff_bundle_c.get("sibling_excluded_files") or [])
    sibling_excluded_map = dict(diff_bundle_c.get("sibling_excluded_map") or {})
    external_excluded_files = list(diff_bundle_c.get("external_excluded_files") or [])
    equivalent_shared_files = list(diff_bundle_c.get("equivalent_shared_files") or [])
    equivalent_shared_map = dict(diff_bundle_c.get("equivalent_shared_map") or {})
    cleaned_untracked_owned_files = list(diff_bundle_c.get("cleaned_untracked_owned_files") or [])
    sibling_conflict_files = list(diff_bundle_c.get("sibling_conflict_files") or [])
    sibling_conflict_map = dict(diff_bundle_c.get("sibling_conflict_map") or {})
    externally_modified_files = list(diff_bundle_c.get("externally_modified_task_files") or [])
    conflict_files = sorted(set([*sibling_conflict_files, *externally_modified_files]))
    sibling_tasks = sorted({t for tids in sibling_conflict_map.values() for t in tids})
    if overlap_included:
        log(
            f"[Closeout] included overlap dirty file(s): {overlap_included} "
            f"(reasons={overlap_reasons}, head_drifted={bool(diff_bundle_c.get('head_drifted'))})"
        )
    if sibling_excluded_files:
        log(f"[Closeout] isolated sibling task file(s): {sibling_excluded_files} (map={sibling_excluded_map})")
    if external_excluded_files:
        log(f"[Closeout] isolated external concurrent file(s): {external_excluded_files}")
    if equivalent_shared_files:
        log(f"[Closeout] allowed equivalent shared file(s): {equivalent_shared_files} (map={equivalent_shared_map})")
    if cleaned_untracked_owned_files:
        log(f"[Closeout] ignored cleaned untracked owned artifact(s): {cleaned_untracked_owned_files}")
    closeout_meta = {
        "branch": str(diff_bundle_c.get("branch") or "").strip(),
        "changed_files": list(task_files),
        "diff_stat_summary": _summarize_diff_stat(diff_bundle_c),
        "head_drifted": bool(diff_bundle_c.get("head_drifted", False)),
        "overlap_included_files": overlap_included,
        "overlap_reasons": overlap_reasons,
        "sibling_excluded_files": sibling_excluded_files,
        "sibling_excluded_map": sibling_excluded_map,
        "external_excluded_files": external_excluded_files,
        "equivalent_shared_files": equivalent_shared_files,
        "equivalent_shared_map": equivalent_shared_map,
        "cleaned_untracked_owned_files": cleaned_untracked_owned_files,
    }

    if sibling_conflict_files or externally_modified_files:
        err_parts: list[str] = []
        if sibling_conflict_files:
            err_parts.append(
                f"shared file conflict with active sibling task(s) {sibling_tasks}: {', '.join(sibling_conflict_files)}"
            )
        if externally_modified_files:
            err_parts.append(
                f"task owned file(s) modified outside Work window: {', '.join(externally_modified_files)}"
            )
        res = {
            "status": "BLOCKED_CONCURRENT_CONFLICT",
            "conflict_files": conflict_files,
            "sibling_tasks": sibling_tasks,
            "sibling_conflict_files": sibling_conflict_files,
            "sibling_conflict_map": sibling_conflict_map,
            "externally_modified_files": externally_modified_files,
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_BLOCKED",
            "cleaned": False,
            "error": "Refusing to commit due to concurrent conflict: " + "; ".join(err_parts),
            **closeout_meta,
            "updated_at": _utc_now(),
        }
        state["closeout"] = res
        _persist_state(workspace_root, task_id, state)
        log(
            f"[Closeout BLOCKED_CONCURRENT_CONFLICT] conflict_files={conflict_files} "
            f"sibling_tasks={sibling_tasks} externally_modified_files={externally_modified_files}"
        )
        return res

    if not task_files:
        clean_info = _cleanup_task_handoff(workspace_root, task_id) if auto_cleanup else {"cleaned": False}
        res = {
            "status": "NO_CHANGES_CLEANED" if auto_cleanup else "NO_CHANGES_SKIPPED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_NO_CHANGES",
            "cleaned": bool(clean_info.get("cleaned", False)),
            **closeout_meta,
            "updated_at": _utc_now(),
        }
        if not auto_cleanup:
            state["closeout"] = res
            _persist_state(workspace_root, task_id, state)
        return res

    # Secret file guard over both porcelain task_files and expanded untracked_files
    secret_hits = sorted({f for f in [*task_files, *untracked_files] if _is_secret_file_path(f)})
    if secret_hits:
        res = {
            "status": "BLOCKED_SECRET_FILE",
            "secret_files": secret_hits,
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_BLOCKED",
            "cleaned": False,
            "error": f"Refusing to commit potential secret file(s): {', '.join(secret_hits)}",
            **closeout_meta,
            "updated_at": _utc_now(),
        }
        state["closeout"] = res
        _persist_state(workspace_root, task_id, state)
        log(f"[Closeout BLOCKED] Secret file(s) detected: {secret_hits}")
        return res

    if not auto_commit:
        res = {
            "status": "COMMIT_SKIPPED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_DISABLED",
            "cleaned": False,
            **closeout_meta,
            "updated_at": _utc_now(),
        }
        state["closeout"] = res
        _persist_state(workspace_root, task_id, state)
        log("[Closeout] auto_commit=False -> skipped commit, push, and cleanup.")
        return res

    # 1-shot tool-less committer LLM call with strict compact context
    req_clip = (requirement or task_id)[:400]
    impl_clip = (impl_summary_text or "")[:600]
    stat_clip = (diff_bundle_c.get("diff_stat") or diff_bundle_c.get("status") or "")[:1500]
    patch_clip = (diff_bundle_c.get("full_patch") or "")[:6000]
    commit_prompt = f"""你是极省模型的 Git 提交信息生成器。
严格规则：
1. **禁止调用任何工具**，直接依据下方紧凑上下文输出符合 Schema 的 JSON。
2. 遵循 Conventional Commits：`commit_type` 仅选允许枚举；`subject`（≤72 字符）与可选 `body` **强制使用中文**。
3. **不要**包含 `AI-Coding` / `AI-Agent` / `AI-Model` 标签（将由引擎确定性拼装）。

需求摘要：
{req_clip}

实施摘要：
{impl_clip}

变更文件：
{task_files}

Diff 统计：
{stat_clip}

核心 Patch（截断）：
```diff
{patch_clip}
```"""

    commit_data = None
    t_cm = time.monotonic()
    cm_handle = None
    if use_work_agent_commit:
        used_commit_model = "0-token-work-agent"
        commit_data = reused_suggested_commit
        phase_metrics["committer"] = _format_usage_metrics(
            {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            time.monotonic() - t_cm,
            model=used_commit_model,
        )
        log("[Closeout] commit_mode=auto -> reusing Work Agent suggested_commit (0-token-work-agent)")
    elif use_template_commit:
        used_commit_model = "0-token-template"
        commit_data = _build_commit_message_fallback(requirement, task_files, task_id)
        phase_metrics["committer"] = _format_usage_metrics(
            {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            time.monotonic() - t_cm,
            model=used_commit_model,
        )
        log(f"[Closeout] commit_mode={commit_mode} profile={profile} -> using 0-token Conventional Commit template")
    else:
        used_commit_model = effective_commit_model
        if cm_prefix_info.get("reused") and not cm_prefix_info.get("same_as_default"):
            _record_warm_prefix_reuse("committer", "Phase 6 Committer", cm_prefix_info)
        try:
            one_shot_counters["calls"] += 1
            cm_handle, commit_data = await _await_oneshot_agent(
                _cold_context_header(include_workspace_root=False) + commit_prompt,
                schema=COMMIT_MSG_SCHEMA,
                role=f"Committer ({effective_commit_model})",
                model=effective_commit_model,
                role_kind="reviewer",
            )
            _record_model_activity(model_last_active_at, used_commit_model)
        except Exception as exc:
            err_low = str(exc).lower()
            fallback_cm = _resolve_model_fallback(effective_commit_model)
            if fallback_cm and fallback_cm != effective_commit_model and any(k in err_low for k in ("model", "invalid", "unsupported", "entitlement", "quota")):
                try:
                    log(f"[Committer Fallback] {effective_commit_model} -> {fallback_cm} ({exc})")
                    used_commit_model = fallback_cm
                    one_shot_counters["calls"] += 1
                    cm_handle, commit_data = await _await_oneshot_agent(
                        _cold_context_header(include_workspace_root=False) + commit_prompt,
                        schema=COMMIT_MSG_SCHEMA,
                        role=f"Committer ({fallback_cm})",
                        model=fallback_cm,
                        role_kind="reviewer",
                    )
                    _record_model_activity(model_last_active_at, used_commit_model)
                except Exception as exc2:
                    log(f"[Committer Fallback Failed] using 0-token template: {exc2}")
            else:
                log(f"[Committer LLM Failed] using 0-token template: {exc}")

        if cm_handle is not None:
            _record_session_id(state.setdefault("sessions", {}), "committer_session_id", cm_handle, multi=False)
            _record_run_session_id(getattr(cm_handle, "conversation_id", None))
            phase_metrics["committer"] = _format_usage_metrics(
                _read_agent_tokens(cm_handle), time.monotonic() - t_cm, model=used_commit_model
            )

    if not isinstance(commit_data, dict) or not str(commit_data.get("subject") or "").strip():
        commit_data = _build_commit_message_fallback(requirement, task_files, task_id)
        used_commit_model = "0-token-template"
        if cm_handle is None and "committer" not in phase_metrics:
            phase_metrics["committer"] = _format_usage_metrics(
                {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0},
                time.monotonic() - t_cm,
                model=used_commit_model,
            )
        log("[Closeout] used 0-token Conventional Commit fallback template")

    commit_ai_model = str(state.get("primary_implementer_model") or models.get("implementer") or "Gemini Helium (High)")
    commit_msg = _assemble_commit_message(commit_data, commit_ai_model)

    # Detect unrelated pre-staged files BEFORE staging task_files
    rc_cached, cached_out, _ = _run_git_raw(workspace_root, ["diff", "--cached", "--name-only"])
    cached_files = [line.strip() for line in cached_out.splitlines() if line.strip()] if rc_cached == 0 else []
    unrelated_staged = [f for f in cached_files if not _path_in_task_files(f, task_files)]

    # Safe stage (handles additions, modifications, deletions, and already-staged git mv/git rm sources)
    rc_idx, idx_out, _ = _run_git_raw(workspace_root, ["ls-files"])
    index_files = {line.strip() for line in idx_out.splitlines() if line.strip()} if rc_idx == 0 else set()
    stageable_files = [
        p for p in task_files
        if (workspace_root / p).exists() or (workspace_root / p).is_symlink() or p in index_files
    ] if rc_idx == 0 else task_files
    if stageable_files:
        rc_add, add_out, add_err = _run_git_raw(workspace_root, ["add", "-A", "--", *stageable_files], timeout=30)
    else:
        rc_add, add_out, add_err = 0, "", ""
    if rc_add != 0:
        err_msg = (add_err or add_out).strip()[:2000]
        res = {
            "status": "COMMIT_FAILED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_COMMIT_FAILED",
            "cleaned": False,
            "error": f"git add failed: {err_msg}",
            "commit_message": commit_msg,
            "commit_model": used_commit_model,
            **closeout_meta,
            "updated_at": _utc_now(),
        }
        state["closeout"] = res
        _persist_state(workspace_root, task_id, state)
        log(f"[Closeout COMMIT_FAILED] git add failed: {err_msg}")
        return res

    # Safe commit (no --no-verify, no --amend, no git config edits)
    commit_cmd = ["commit", "--only", "-m", commit_msg, "--", *task_files] if unrelated_staged else ["commit", "-m", commit_msg]
    rc_cm, cm_out, cm_err = _run_git_raw(workspace_root, commit_cmd, timeout=60)
    if rc_cm != 0:
        err_msg = (cm_err or cm_out).strip()[:2000]
        res = {
            "status": "COMMIT_FAILED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_COMMIT_FAILED",
            "cleaned": False,
            "error": f"git commit failed: {err_msg}",
            "commit_message": commit_msg,
            "commit_model": used_commit_model,
            **closeout_meta,
            "updated_at": _utc_now(),
        }
        state["closeout"] = res
        _persist_state(workspace_root, task_id, state)
        log(f"[Closeout COMMIT_FAILED] {err_msg}")
        return res

    rc_sha, sha_out, _ = _run_git_raw(workspace_root, ["rev-parse", "--short", "HEAD"])
    commit_sha = sha_out.strip() if rc_sha == 0 else ""
    log(f"[Closeout COMMITTED] sha={commit_sha} only_mode={bool(unrelated_staged)} files={len(task_files)}")

    # Safe push (no --force, no --force-with-lease)
    push_status = "SKIPPED_DISABLED"
    push_error = ""
    if auto_push:
        rc_rem, rem_out, _ = _run_git_raw(workspace_root, ["remote"])
        remotes = [r.strip() for r in rem_out.splitlines() if r.strip()] if rc_rem == 0 else []
        if not remotes:
            push_status = "SKIPPED_NO_REMOTE"
        else:
            rc_up, up_out, _ = _run_git_raw(workspace_root, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
            if rc_up == 0 and up_out.strip():
                push_cmd = ["push"]
            else:
                rc_br, br_out, _ = _run_git_raw(workspace_root, ["rev-parse", "--abbrev-ref", "HEAD"])
                cur_branch = br_out.strip() if rc_br == 0 else ""
                if not cur_branch or cur_branch == "HEAD":
                    push_cmd = []
                    push_status = "PUSH_FAILED"
                    push_error = "Detached HEAD: cannot push without branch name"
                else:
                    target_remote = "origin" if "origin" in remotes else remotes[0]
                    push_cmd = ["push", "-u", target_remote, cur_branch]
            if push_cmd:
                rc_p, p_out, p_err = _run_git_raw(workspace_root, push_cmd, timeout=60)
                if rc_p == 0:
                    push_status = "PUSHED"
                else:
                    push_status = "PUSH_FAILED"
                    push_error = (p_err or p_out).strip()[:2000]
        log(f"[Closeout PUSH] status={push_status}" + (f" error={push_error}" if push_error else ""))

    # Cleanup ONLY after git commit succeeded
    clean_info = _cleanup_task_handoff(workspace_root, task_id) if auto_cleanup else {"cleaned": False}
    final_status = "PUSH_FAILED" if push_status == "PUSH_FAILED" else "COMPLETED"
    res = {
        "status": final_status,
        "committed": True,
        "commit_sha": commit_sha,
        "commit_message": commit_msg,
        "commit_model": used_commit_model,
        "push_status": push_status,
        "push_error": push_error,
        "cleaned": bool(clean_info.get("cleaned", False)),
        "cleanup_detail": clean_info,
        "committed_files": task_files,
        **closeout_meta,
        "updated_at": _utc_now(),
    }
    if not auto_cleanup:
        state["closeout"] = res
        _persist_state(workspace_root, task_id, state)
    return res

active_full_gate_task: _ParallelFullGateTask | None = None
try:
    state["engine_active"] = True
    state["engine_pid"] = os.getpid()
    _persist_state(workspace_root, task_id, state)

    # ---------------------------------------------------------------------------
    # 3. Phase 1: Tiered Planning (+ L-tier Scout & Critique) or Reuse/Inline Plan
    # ---------------------------------------------------------------------------
    inline_plan_used = False
    inline_plan_reason = ""
    zero_token_preflight_used = False
    lean_preflight_code_context = ""
    discovered_req_files: list[str] = []
    discovered_fast_cmds: list[str] = []
    discovered_full_cmds: list[str] = []

    if not closeout_only and not skip_plan:
        discovered_req_files = _extract_requirement_target_files(workspace_root, requirement)
        inline_plan_used, inline_plan_reason = _should_use_inline_plan(
            profile,
            tier,
            requirement,
            discovered_req_files,
            inline_plan_mode=inline_plan_mode,
        )
        if (
            (not inline_plan_used)
            and tier == "L"
            and enable_scouts
            and (not explicit_enable_scouts)
            and profile != "quality"
            and scout_auto_max_files > 0
        ):
            indexed_files = _index_workspace_rel_files(workspace_root)
            if len(indexed_files) <= scout_auto_max_files:
                discovered_fast_cmds, discovered_full_cmds = _discover_verify_commands(workspace_root, standards_excerpt)
                if discovered_req_files or discovered_fast_cmds or discovered_full_cmds:
                    enable_scouts = False
                    zero_token_preflight_used = True
                    state["context_policy"]["enable_scouts"] = False
                    log(
                        f"[Preflight 0-Token] Tier L skipped LLM Scouts (files={len(indexed_files)} <= {scout_auto_max_files}, "
                        f"targets={len(discovered_req_files)}, cmds={len(discovered_fast_cmds)}/{len(discovered_full_cmds)})"
                    )
        if inline_plan_used or ((is_lean_profile or zero_token_preflight_used) and not enable_scouts):
            if not (discovered_fast_cmds or discovered_full_cmds):
                discovered_fast_cmds, discovered_full_cmds = _discover_verify_commands(workspace_root, standards_excerpt)

    work_session = None
    same_session_plan_used = False
    same_session_plan_usage: dict[str, int] | None = None
    same_session_plan_duration = 0.0
    if closeout_only:
        phase("1-5. Skip Planning, Impl & Review (closeout_only=True)")
        plan_markdown = ""
        if plan_path:
            rp = Path(plan_path) if Path(plan_path).is_absolute() else (workspace_root / plan_path)
            if rp.exists():
                plan_markdown = rp.read_text(encoding="utf-8")
        static_plan_text = _strip_volatile_plan_headers(plan_markdown)
        plan_contract = state.get("plan_contract") or {}
        planned_files = plan_contract.get("planned_files") or []
        fast_verify_cmds = plan_contract.get("fast_verify_commands") or []
        full_verify_cmds = plan_contract.get("full_verify_commands") or plan_contract.get("verify_commands") or fast_verify_cmds
        parallel_groups = plan_contract.get("parallel_groups") or []
        log(f"[Closeout Only] task_id={task_id} status={state.get('status')} -> jumping directly to Phase 6 Closeout")
    elif has_inline_b2_plan:
        phase("1. Materialize Inline B2 Plan Handoff (0-Token, Planner Skipped)")
        plan_markdown = plan_content
        plan_file = task_dir / "01-plan-handoff.md"
        plan_file.parent.mkdir(parents=True, exist_ok=True)
        plan_file.write_text(plan_markdown + "\n", encoding="utf-8")
        plan_path = str(plan_file.relative_to(workspace_root))
        plan_contract = inline_b2_contract or {}
        if explicit_title or (inline_b2_title and not state.get("title")):
            state["title"] = explicit_title or inline_b2_title
        state["plan_contract"] = plan_contract
        state["status"] = "READY_FOR_IMPL"
        state["artifacts"]["plan_handoff"] = plan_path
        _persist_state(workspace_root, task_id, state)
        warn_suffix = f" warnings={len(plan_contract['warnings'])}" if plan_contract.get("warnings") else ""
        log(
            f"[Plan Materialized 0-Token] task_id={task_id} -> {plan_path} "
            f"(B2 one-shot, ac={len(plan_contract.get('ac_ids') or [])}, "
            f"planned={len(plan_contract.get('planned_files') or [])}, "
            f"ranges={len(plan_contract.get('target_ranges') or [])}{warn_suffix})"
        )
    elif skip_plan:
        phase("1. Reuse Existing Plan Handoff (Planner Skipped)")
        resolved_plan_file = Path(plan_path) if Path(plan_path).is_absolute() else (workspace_root / plan_path)
        plan_markdown = resolved_plan_file.read_text(encoding="utf-8")
        plan_contract = state.get("plan_contract") or _validate_plan_contract(
            workspace_root, plan_markdown, [], [], [], []
        )
        if not (
            plan_contract.get("full_verify_commands")
            or plan_contract.get("verify_commands")
            or plan_contract.get("fast_verify_commands")
        ):
            disc_fast, disc_full = _discover_verify_commands(workspace_root, standards_excerpt)
            if disc_fast or disc_full:
                plan_contract["fast_verify_commands"] = disc_fast
                plan_contract["full_verify_commands"] = disc_full or disc_fast
        state["plan_contract"] = plan_contract
        state["artifacts"]["plan_handoff"] = str(resolved_plan_file.relative_to(workspace_root)) if resolved_plan_file.is_relative_to(workspace_root) else str(resolved_plan_file)
        _persist_state(workspace_root, task_id, state)
        log(f"[Plan Reused] task_id={task_id} -> {plan_path}")
    elif inline_plan_used:
        phase(f"1. Inline Plan-Then-Act (0-Token Preflight · Tier {tier} · {inline_plan_reason})")
        lean_preflight_code_context = _collect_lean_code_context(
            workspace_root,
            discovered_req_files,
            max_file_chars=8000,
            max_total_chars=20000,
            include_src_skeleton=False,
        )
        hint_files_md = "\n".join(f"- `{f}`" for f in discovered_req_files) if discovered_req_files else "- （由 Work Agent 在首轮内联确认）"
        fast_md = "\n".join(f"- `{c}`" for c in discovered_fast_cmds) if discovered_fast_cmds else "- （由 Work Agent 自测并回填）"
        full_md = "\n".join(f"- `{c}`" for c in discovered_full_cmds) if discovered_full_cmds else "- （由 Work Agent 自测并回填）"
        plan_markdown = f"""# Inline Plan Handoff — {state.get("title", task_id)}

- **Task ID**: `{task_id}`
- **Plan Mode**: `inline-plan-then-act` ({inline_plan_reason})
- **Tier / Profile**: `{tier}` / `{profile}`

## 需求原文
{requirement}

## Phase 0 自动识别目标文件提示（仅供参考，允许补充同任务测试与关联文件）
{hint_files_md}

## Phase 0 自动探测校验命令
- **Fast Verify**:
{fast_md}
- **Full Verify**:
{full_md}

## 验收标准
- AC-1: 完整满足上方需求原文全部功能与边界要求，严格遵守仓库编码规范与未触碰脏文件隔离。
- AC-2: 通过全部快速与全量本地验证命令，且 0 静态规范告警。
"""
        plan_file = task_dir / "01-plan-handoff.md"
        plan_file.parent.mkdir(parents=True, exist_ok=True)
        plan_file.write_text(plan_markdown.strip() + "\n", encoding="utf-8")
        plan_path = str(plan_file.relative_to(workspace_root))
        plan_contract = _validate_plan_contract(
            workspace_root,
            plan_markdown,
            [],  # Keep planned_files open until Work Agent R1 confirms exact modified files
            discovered_fast_cmds,
            discovered_full_cmds,
            [],
            [],
        )
        plan_contract["inline_plan"] = True
        plan_contract["inline_plan_reason"] = inline_plan_reason
        plan_contract["preflight_hint_files"] = list(discovered_req_files)
        state["plan_contract"] = plan_contract
        state["status"] = "READY_FOR_IMPL"
        state["artifacts"]["plan_handoff"] = plan_path
        _persist_state(workspace_root, task_id, state)
        log(
            f"[Inline Plan 0-Token] {plan_path} reason={inline_plan_reason} "
            f"hint_files={len(discovered_req_files)} fast_cmds={len(discovered_fast_cmds)} full_cmds={len(discovered_full_cmds)}"
        )
    else:
        scout_brief = ""
        if tier == "L" and enable_scouts:
            scout_exec_model = models["scout"]
            phase(f"1a. Parallel Read-Only Codebase Scouts ({scout_exec_model})")
            scout_tasks = [
                (
                    "Codebase & Call-Graph Scout",
                    f"""你是高信噪比只读摸底侦察员（严禁修改文件）。请针对需求快速扫描代码结构、受影响模块、核心接口签名与真实调用链：

需求：{requirement}

仓库顶层结构：
{repo_layout}

要求：
1. 仅读取与需求强相关的模块、接口定义与调用方，跳过 lockfile / 构建产物 / 无关目录；探索未知长度或 >300 行较大文件时优先使用 `quick_outline` / `read_slices`（可用时）定位符号与行号，再执行有界 `read_file(StartLine, EndLine)`。
2. 必须在 `key_symbols` / `brief_markdown` 中给出精确 `file:start-end` 行号范围、核心接口/符号签名、真实调用链与潜在耦合点，控制在 1500 字以内。""",
                ),
                (
                    "Tests & Conventions Scout",
                    f"""你是高信噪比只读摸底侦察员（严禁修改文件）。请快速核实当前仓库的构建/Lint/单测框架、真实可执行命令与同模块测试样例：

需求：{requirement}

已发现规范摘要（禁止重复通读已内联文件）：
{standards_excerpt}

要求：
1. 找出现有的测试目录、1 个同模块代表性单测文件及真实可运行的快速单测命令与全量校验命令。
2. 实测并返回可干净退出的 `verified_fast_commands` 与 `verified_full_commands`（同步回填 `test_commands`），并将发现的环境坑位写入 `env_pitfalls`。
3. 禁止编造占位命令，控制在 1000 字以内。
4. 严禁把超时转后台（未自然退出）的命令记为「已实测 exit 0」；若使用 `node -e` 探测或构造校验命令，末尾必须显式加 `process.exit(0)`，且调用 `finish` 前必须用 `manage_task(Action="kill")` 清理所有残留后台任务。""",
                ),
            ]
            scout_hdr = _cold_context_header()
            t_scouts = time.monotonic()
            one_shot_counters["calls"] += len(scout_tasks)

            async def _run_scout_item(item: tuple[str, str]):
                return await _await_oneshot_agent(
                    scout_hdr + item[1],
                    schema=SCOUT_SCHEMA,
                    role=f"{item[0]} ({scout_exec_model})",
                    model=scout_exec_model,
                    role_kind="reviewer",
                )

            scout_pairs = await parallel(scout_tasks, _run_scout_item)
            scout_handles = [p[0] for p in scout_pairs]
            scout_results = [p[1] for p in scout_pairs]
            _record_model_activity(model_last_active_at, scout_exec_model)
            scouts_usage = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}
            for sh in scout_handles:
                _record_session_id(state["sessions"], "scout_session_ids", sh, multi=True)
                _record_run_session_id(getattr(sh, "conversation_id", None))
                su = _read_agent_tokens(sh)
                if su:
                    for k in scouts_usage:
                        scouts_usage[k] += su[k]
            phase_metrics["scouts"] = _format_usage_metrics(
                scouts_usage, time.monotonic() - t_scouts, model=scout_exec_model
            )
            scout_chunks: list[str] = []
            for r in scout_results:
                lines = [
                    f"### Scout: {r['focus']}",
                    f"- Relevant files: {r['relevant_files']}",
                    f"- Test cmds: {r['test_commands']}",
                ]
                if r.get("verified_fast_commands"):
                    lines.append(f"- Verified fast cmds: {r['verified_fast_commands']}")
                if r.get("verified_full_commands"):
                    lines.append(f"- Verified full cmds: {r['verified_full_commands']}")
                if r.get("env_pitfalls"):
                    lines.append(f"- Env pitfalls: {r['env_pitfalls']}")
                lines.append(r["brief_markdown"])
                scout_chunks.append("\n".join(lines))
            scout_brief = "\n\n".join(scout_chunks)[:12000]
            log(f"[Scouts] collected ~{_est_tokens(scout_brief)} tokens brief")

        if (not scout_brief) and (is_lean_profile or zero_token_preflight_used):
            lean_l_skel = _collect_lean_code_context(
                workspace_root,
                discovered_req_files,
                max_file_chars=6000,
                max_total_chars=16000,
                include_src_skeleton=True,
            )
            lean_l_cmds_block = ""
            if discovered_fast_cmds or discovered_full_cmds:
                lean_l_cmds_block = (
                    f"\n- Phase 0 自动探测 `fast_verify_commands`: {discovered_fast_cmds}\n"
                    f"- Phase 0 自动探测 `full_verify_commands`: {discovered_full_cmds}（可直接复用，严禁重复试跑全量测试）"
                )
            if lean_l_skel or lean_l_cmds_block:
                scout_brief = f"### 0-Token 静态预检（替代并行 Scout）{lean_l_cmds_block}\n\n{lean_l_skel}"[:12000]
                log(f"[Preflight 0-Token] collected ~{_est_tokens(scout_brief)} tokens static skeleton for Tier {tier} Planner")

        planner_exec_model = models["planner"]
        if (
            tier == "M"
            and profile == "balanced"
            and (not bool(_extract_model_overrides(args).get("planner")))
            and _HIGH_RISK_REQ_RE.search(requirement or "")
            and _is_stronger_model("Gemini Neon (Medium)", planner_exec_model)
        ):
            planner_exec_model = "Gemini Neon (Medium)"
            log("[Planner Escalation] Tier M high-risk requirement -> Gemini Neon (Medium)")
        phase(f"1. Plan & Plan Handoff ({planner_exec_model} · Tier {tier})")
        build_env_block = f"\n\n## 构建与测试环境基线（Phase 0 自动探测）\n{build_env_hint}" if build_env_hint else ""
        plan_budget_note = (
            f"硬目标 `<= {plan_max_chars:,}` 字符（约 <= 1,500 tokens），严禁写冗长背景复述、完整实现代码或大段复抄原文"
            if (is_lean_profile or tier in ("S", "M"))
            else f"硬目标 `<= {plan_max_chars:,}` 字符（严禁写完整实现代码或冗长背景复述），超 `7,500` 字符将触发契约告警"
        )
        needs_planner_contract_check = (
            (tier == "L" and not enable_plan_critique)
            or (tier == "M" and _needs_cross_layer_contract_check(tier, requirement, discovered_req_files))
        )
        contract_check_title = (
            "Tier L 架构自检红线（已替代独立 Plan Critic；落盘前在思考内完成核对，并将关键约束简明写入「关键契约与防漏」，严禁展开冗长正文）"
            if tier == "L"
            else "跨层与原子性契约自检红线（落盘前在思考内完成核对，并将关键约束简明写入「关键契约与防漏」，严禁展开冗长正文）"
        )
        tier_l_self_check_note = (
            f"\n6. **{contract_check_title}**："
            "① **写前全量前置校验（Fail-Before-Write）**：若流程在加锁或写入持久化状态后调用下游钩子（审计/日志/事件/配额/回调），必须核查被调函数入参前置条件并要求于加锁与状态变更前完成全部校验，杜绝写后抛错破坏原子性或误释放幂等键；"
            "② **跨层单一归一化与异常链**：若 Service/CLI/API 层与领域 Engine/Model 层共同消费多形态结构化输入（如模型对象与 Mapping/dict），必须指定单一共享校验与归一化入口，确保幂等指纹与核心执行行为一致且保留 `raise ... from exc` 异常链；"
            "③ **原子提交与并发原语对齐**：多实体更新/持久化须复用既有原子提交原语（如 `commit_*`/统一排序锁/单次落盘边界）与同类单笔实现，避免逐条零散写导致并发读撕裂；"
            "④ **全仓调用方与验证闭环**：核对签名/校验变更波及的调用方与既有测试，并确保每条 `AC-*`（含失败回滚与非法入参）具备确定性快速/全量验证路径。"
            if needs_planner_contract_check
            else ""
        )
        plan_prompt = f"""{_cold_context_header()}## 仓库既有编码与工程规范（静态基线，方案必须严格遵循；已内联核心规范摘要，禁止重复通读已内联文件或整文件通读超长上下文文档）
{standards_excerpt}

## 仓库目录结构概览
{repo_layout}{build_env_block}
{f'''
## 只读摸底摘要（Scout Brief — 请直接复用已实测校验命令，仅按 Scout 行号有界核验 2-3 个核心点）
{scout_brief}

**复用 Scout 纪律**：
- 直接复用 Test Scout 已实测通过的 `Verified fast cmds` / `Verified full cmds`，**禁止重复执行环境试探命令**；
- 仅对 2-3 个最核心改动点结合 Scout 精确 `file:start-end` 行号做有界 `read_file(StartLine, EndLine)` 核验（探索未知长度或 >300 行较大文件时优先使用 `quick_outline` / `read_slices`（可用时）定位符号与行号），**严禁重复通读 Scout 已摘录的无关或大文件**。''' if scout_brief else ''}

---
请按只读 `/plan` 规范为以下需求输出结构化、无歧义的 **Plan Handoff**（严禁修改业务源代码，也无需手动调用 MCP 落盘，返回结构化 JSON 后由工作流引擎确定性落盘与契约校验）：

- **Task ID**: `{task_id}`
- **当前判定等级**: `Tier {tier}`（若核验代码后认为复杂度更高或更低，可在 `recommended_tier` 中修正为 `S`/`M`/`L`）
- **需求**: {requirement}

输出要求：
1. **只读探索预算纪律（控轮次、防窗口滚雪球）**：
   - 探索 `> 400` 行较大文件时，先用 `quick_outline(mode="skeleton")` 或 `rg` 定位目标符号与行号，随后**仅对目标函数/配置段落执行有界 `read_file(StartLine, EndLine)`（单文件累计读取原则上 `<= 300` 行），严禁先看 skeleton 又分多段整文件通读**；
   - **规划阶段严禁通读完整测试文件正文（如 `tests/test_*.py` / `*.spec.*`）**：仅通过目录结构或测试入口脚本确认校验命令与待增/待改测试文件名即可，将具体单测阅读留给 Work Agent；
   - 只读命令探查（`rg` / `find` / `pytest --collect-only` 等）**必须加路径过滤或输出截断（如 `| head -n 40`）**，严禁把万字节列表灌入上下文；
   - 目标在 **`<= 3–4` 轮只读探查内**完成规划；若需求已附带明确目标模块/文件/行号的审计或交接文档，仅聚焦目标文件与直接调用方，**严禁漫游无关部署脚本或外围模块**。
2. `plan_markdown` 必须保持紧凑精炼（**{plan_budget_note}**；聚焦契约、文件清单、关键符号/行号锚点与编号 `AC-*`，**禁止预写大段完整实现代码或大段复抄输入交接文档原文**），内容包含：目标与背景、改动范围与文件清单（新建文件标注 `new:`；对每个既有目标文件与待改测试文件须提供精确 `file:start-end` 行号锚点及关键函数/符号签名摘录，供 Work Agent 有界核验）、技术方案与接口/数据契约、分步实施清单、带编号的验收标准（`AC-1`, `AC-2`...）、必跑验证命令、非目标（Out of Scope）与风险。
   - **公开接口契约防衰减（硬约束）**：若用户需求中显式给出了公开函数/方法签名、参数名（含关键字参数如 `reference=None`、位置参数顺序）、返回值类型、常量名或错误码，必须在 `plan_markdown` 中逐字完整保留，**严禁用 `(...)` 缩写省略或擅自改名**。
   - **迁移/重命名/替换类防漏**：若需求涉及路径、环境变量、常量或配置迁移/重命名/替换，**必须全仓检索所有调用方、测试与白名单配置并纳入文件清单与 `target_ranges`**。
3. `planned_files` 列出所有预期改动/新建的相对文件路径（新建文件前加 `new:`）；同步填写可选字段 `target_ranges`（形如 `["path/to/file.py:100-180", ...]`），尽量覆盖全部待改核心函数/配置区间，供引擎在 Work R1 0-Token 预注入目标锚点源码摘录；若改动需调用未修改模块的关键原语（如审计记录、幂等、配额、存储锁/原子提交），可将其只读契约区间填入可选字段 `callee_ranges`（上限 6 条）供只读预注入。
4. `fast_verify_commands` 填写秒级定向单测/Lint 命令（供开发循环内高频验证及 Phase 3.5 快速前置门禁）；`full_verify_commands` 填写完整构建/测试门禁命令（禁止写 `<command>` 等占位符；每条命令必须可自行干净退出并返回 exit code，临时 `node -e` 命令须显式包含 `process.exit(0)`，禁止写入会挂起事件循环或常驻的命令；**严禁在 Python `unittest -k` 中混用 pytest 布尔表达式如 `not`/`and`/`or`**（应显式指定模块/文件路径或改用 `pytest`）；**禁止在规划阶段执行耗时全量基线测试套件**，仅允许带输出上限的 `--collect-only`、单用例或语法检查（如 `py_compile`）做一次快速可执行性核验；若发现开发机环境依赖导致的既有失败用例或已知破损基线目录，**禁止将其保留在 `full_verify_commands` 中**，应输出当前环境可稳定通过的确定性测试命令或明确区分环境依赖项）。
5. 若为 L 级且存在文件集合严格不重叠的独立子模块，可在 `parallel_groups` 中声明并行分组，否则留空数组。{tier_l_self_check_note}"""

        t_plan = time.monotonic()
        use_same_session_plan = (
            same_session_plan_mode == "same_model"
            and tier == "M"
            and profile == "balanced"
            and (not enable_scouts)
            and (not enable_plan_critique)
            and planner_exec_model == models["implementer"]
        )
        if use_same_session_plan:
            work_session = ManagedSession(
                role_base=f"Work Agent ({models['implementer']})",
                type_name=_resolve_agent_type("worker"),
                model=models["implementer"],
                ttl_seconds=cache_ttl_seconds,
                watermark_tokens=context_watermark_tokens,
                display_model=models["implementer"],
                ttl_tiered=cache_ttl_tiered,
                on_turn_complete=_on_model_turn_complete,
                resolve_type_name=lambda: _resolve_agent_type("worker"),
                on_agent_fallback=_trigger_slim_agent_fallback,
            )
            ro_plan_prompt = (
                plan_prompt
                + "\n\n> **同会话只读规划门禁（0-Token Fail-Closed）**：本轮（Turn 1 · `Plan R0`）**严格只读探索**，"
                "严禁调用 `edit_file` / `write_file` 或经 shell 修改、创建、删除任何文件（工作区变更将立即中止）；"
                "请在返回 JSON 中完整填写规划字段：`plan_markdown`、`planned_files`、`fast_verify_commands`、`full_verify_commands`、`summary`（及可选 `recommended_tier`/`target_ranges`/`callee_ranges`/`parallel_groups`）。"
            )
            pre_plan_hashes = _snapshot_workspace_dirty_hashes(workspace_root)
            pre_plan_siblings = _collect_sibling_task_claims(workspace_root, task_id)
            plan_res, _ = await work_session.run_turn(ro_plan_prompt, ro_plan_prompt, SAME_SESSION_WORK_SCHEMA, "Plan R0")
            post_plan_hashes = _snapshot_workspace_dirty_hashes(workspace_root)
            post_plan_siblings = _collect_sibling_task_claims(workspace_root, task_id)
            sibling_plan_paths: set[str] = set()
            for src_map in (pre_plan_siblings, post_plan_siblings):
                for sp in src_map.keys():
                    ns_p = _normalize_rel_path(str(sp or ""))
                    if ns_p:
                        sibling_plan_paths.add(ns_p)
            plan_mutated_files: list[str] = []
            for p in sorted(set(pre_plan_hashes) | set(post_plan_hashes)):
                if pre_plan_hashes.get(p) == post_plan_hashes.get(p):
                    continue
                if p in sibling_plan_paths:
                    continue
                if p in pre_plan_hashes and p not in post_plan_hashes:
                    if _hash_workspace_file(workspace_root, p) == pre_plan_hashes[p]:
                        continue
                plan_mutated_files.append(p)
            if plan_mutated_files:
                ro_err = (
                    f"[Same-Session Plan Read-Only Violation] Phase 1 (Plan R0) mutated "
                    f"{len(plan_mutated_files)} workspace file(s): {plan_mutated_files[:10]}. "
                    "Aborting Fail-Closed!"
                )
                log(ro_err)
                raise RuntimeError(ro_err)
            plan_cid = work_session.conversation_ids[-1] if work_session.conversation_ids else None
            if plan_cid:
                state["sessions"]["planner_session_id"] = str(plan_cid)
                _record_run_session_id(plan_cid)
            raw_plan_tok = _read_agent_tokens(work_session.handle) or work_session.last_usage
            same_session_plan_usage = dict(raw_plan_tok) if isinstance(raw_plan_tok, dict) else None
            same_session_plan_duration = time.monotonic() - t_plan
            same_session_plan_used = True
            state["same_session_plan_used"] = True
            active_impl_schema = SAME_SESSION_WORK_SCHEMA
            phase_metrics["planner"] = _format_usage_metrics(
                same_session_plan_usage, same_session_plan_duration, model=planner_exec_model
            )
            log(f"[Same-Session Plan] Tier M same-model Plan-Then-Act active (model={planner_exec_model}, cid={plan_cid})")
        else:
            one_shot_counters["calls"] += 1
            plan_handle, plan_res = await _await_oneshot_agent(
                plan_prompt,
                schema=PLAN_SCHEMA,
                role=f"Planner ({planner_exec_model})",
                model=planner_exec_model,
                role_kind="reviewer",
            )
            _record_model_activity(model_last_active_at, planner_exec_model)
            _record_session_id(state["sessions"], "planner_session_id", plan_handle, multi=False)
            _record_run_session_id(getattr(plan_handle, "conversation_id", None))
            phase_metrics["planner"] = _format_usage_metrics(
                _read_agent_tokens(plan_handle), time.monotonic() - t_plan, model=planner_exec_model
            )

        plan_markdown = str(plan_res.get("plan_markdown") or "").strip()
        rec_tier = str(plan_res.get("recommended_tier") or "").strip().upper()
        if rec_tier in ("S", "M", "L") and rec_tier != tier and requested_tier.lower() == "auto":
            log(f"[Tier Refined] {tier} -> {rec_tier} by Planner")
            tier = rec_tier
            models = _resolve_tier_models(tier, profile, args)
            wf_models = _resolve_workflow_models(models)
            state["tier"] = tier
            state["model_display_names"] = models
            state["models"] = {k: DISPLAY_TO_CLI_MODEL.get(v, v) for k, v in models.items()}
            state["workflow_model_tiers"] = wf_models
            state["primary_implementer_model"] = str(models.get("implementer") or "Gemini Helium (High)")

        _obs_emit(
            "plan_done",
            round_num=1,
            data={"tier": tier, "profile": profile, "planner_model": planner_exec_model},
        )
        _obs_notify(
            "plan_done",
            f"AGY PDD 规划完成 ({tier}/{profile})",
            f"任务 {task_id} 规划完成，进入编码实施阶段。",
            status="PLANNING_DONE",
            payload={"task_id": task_id, "tier": tier, "profile": profile},
        )

        # Optional L-tier lightweight pre-implementation Plan Critique
        if tier == "L" and enable_plan_critique:
            critic_exec_model = models["plan_critic"]
            if profile != "economy" and not _extract_model_overrides(args).get("plan_critic"):
                critic_chosen, critic_info = _select_warm_same_family_model(
                    model_last_active_at,
                    critic_exec_model,
                    cross_session_prefix_cache_ttl_seconds,
                    max_effort_rank=3,
                    allow_upgrade=(not slim_agent_runtime["enabled"]),
                )
                if critic_info.get("reused") and not critic_info.get("same_as_default"):
                    critic_exec_model = critic_chosen
                    _record_warm_prefix_reuse("plan_critic", "Phase 1b Plan Critic", critic_info)
            phase(f"1b. Pre-Impl Plan Critique ({critic_exec_model})")
            critic_req_block = (
                f"\n\n## 原始用户需求（核对规划是否遗漏显式签名、参数名、返回类型或硬性约束）\n{original_req_excerpt}"
                if original_req_excerpt
                else ""
            )
            critique_prompt = f"""{_cold_context_header()}## 仓库规范基线（已内联核心规范摘要，禁止重复通读已内联文件）
{standards_excerpt}{critic_req_block}

## 待审技术规划（Plan Handoff）
{plan_markdown}

---
你是独立视角的轻量架构挑刺审查员（严禁改代码，单轮快速审查）。请重点检查该方案是否存在：
1. 规划遗漏或缩写省略了原始用户需求中显式指定的公开方法签名、参数名、返回类型、常量名或硬性不变量；
2. 遗漏的调用方、破坏性兼容变更或边界条件漏洞；
3. 并发竞态、数据一致性或安全隐患；
4. 不可执行的验收标准或遗漏的关键测试覆盖。
约束：仅在确有关键疑点时执行 `<= 2` 轮有界并行 `read_file`（**严禁通读全仓或大单测正文**）；仅报告真正会引发返工的 `critical_gaps`（无关键漏洞则 `approved=true`），`addendum_markdown` 严格控制在 `<= 1,500` 字符内。"""
            t_crit = time.monotonic()
            one_shot_counters["calls"] += 1
            critique_handle, critique_res = await _await_oneshot_agent(
                critique_prompt,
                schema=PLAN_CRITIQUE_SCHEMA,
                role=f"Plan Critic ({critic_exec_model})",
                model=critic_exec_model,
                role_kind="reviewer",
            )
            _record_model_activity(model_last_active_at, critic_exec_model)
            _record_session_id(state["sessions"], "plan_critic_session_id", critique_handle, multi=False)
            _record_run_session_id(getattr(critique_handle, "conversation_id", None))
            phase_metrics["plan_critic"] = _format_usage_metrics(
                _read_agent_tokens(critique_handle), time.monotonic() - t_crit, model=critic_exec_model
            )
            if not critique_res.get("approved") and critique_res.get("critical_gaps"):
                gaps_md = "\n".join(f"- {g}" for g in critique_res["critical_gaps"])
                addendum = critique_res.get("addendum_markdown") or ""
                plan_markdown += f"\n\n---\n## Plan Critique 补充约束（实施前必遵守）\n{gaps_md}\n\n{addendum}".strip()
                log(f"[Plan Critique] folded {len(critique_res['critical_gaps'])} critical gap(s) into Plan Handoff")
            else:
                log("[Plan Critique] APPROVED (no critical gaps)")

        plan_file = task_dir / "01-plan-handoff.md"
        plan_file.parent.mkdir(parents=True, exist_ok=True)
        plan_file.write_text(plan_markdown + "\n", encoding="utf-8")
        plan_path = str(plan_file.relative_to(workspace_root))

        plan_contract = _validate_plan_contract(
            workspace_root,
            plan_markdown,
            plan_res.get("planned_files") or [],
            plan_res.get("fast_verify_commands") or [],
            plan_res.get("full_verify_commands") or [],
            plan_res.get("parallel_groups") or [],
            plan_res.get("target_ranges") or [],
            plan_res.get("callee_ranges") or [],
        )
        state["plan_contract"] = plan_contract
        state["status"] = "READY_FOR_IMPL"
        state["artifacts"]["plan_handoff"] = plan_path
        _persist_state(workspace_root, task_id, state)
        log(
            f"[Plan Saved] {plan_path} ac={len(plan_contract['ac_ids'])} "
            f"planned_files={len(plan_contract['planned_files'])} warnings={len(plan_contract['warnings'])}"
        )

    static_plan_text = _strip_volatile_plan_headers(plan_markdown) if not closeout_only else static_plan_text
    plan_contract = state.get("plan_contract") or {}
    planned_files = plan_contract.get("planned_files") or []
    fast_verify_cmds = plan_contract.get("fast_verify_commands") or []
    full_verify_cmds = plan_contract.get("full_verify_commands") or plan_contract.get("verify_commands") or fast_verify_cmds
    parallel_groups = plan_contract.get("parallel_groups") or []

    # ---------------------------------------------------------------------------
    # 4. Phase 2-3: Cache-Locked Work Agent Implementation (+ Optional L-tier Parallel Groups / P2 Fix)
    # ---------------------------------------------------------------------------
    if work_session is None or work_session.model != models["implementer"]:
        if work_session is not None and work_session.model != models["implementer"]:
            log(
                f"[Same-Session Plan] Planner refined implementer model "
                f"{work_session.model} -> {models['implementer']}; launching fresh Work session."
            )
            same_session_plan_used = False
            same_session_plan_usage = None
            same_session_plan_duration = 0.0
            state["same_session_plan_used"] = False
            active_impl_schema = LEAN_IMPL_SCHEMA if compact_impl_handoff else IMPL_SCHEMA
        work_session = ManagedSession(
            role_base=f"Work Agent ({models['implementer']})",
            type_name=_resolve_agent_type("worker"),
            model=models["implementer"],
            ttl_seconds=cache_ttl_seconds,
            watermark_tokens=context_watermark_tokens,
            display_model=models["implementer"],
            ttl_tiered=cache_ttl_tiered,
            on_turn_complete=_on_model_turn_complete,
            resolve_type_name=lambda: _resolve_agent_type("worker"),
            on_agent_fallback=_trigger_slim_agent_fallback,
        )

    def _record_work_window_ownership(
        pre_hashes: dict[str, str],
        post_hashes: dict[str, str],
        window_label: str = "",
        *,
        preserve_disk_state: bool = False,
        pre_sibling_claims: dict[str, list[str]] | None = None,
    ) -> dict:
        """Diff pre/post dirty hashes, skip sibling-exclusive paths, and persist owned_files + owned_file_hashes."""
        changed_paths: list[str] = []
        skipped_committed_clean: list[str] = []
        post_disk_hashes: dict[str, str] = {}
        for p in sorted(set(pre_hashes) | set(post_hashes)):
            if pre_hashes.get(p) == post_hashes.get(p):
                continue
            # If a previously dirty file vanished from post_hashes solely because another
            # session committed it cleanly with identical on-disk content, do not claim it.
            if p in pre_hashes and p not in post_hashes:
                cur_hash = _hash_workspace_file(workspace_root, p)
                post_disk_hashes[p] = cur_hash
                if cur_hash == pre_hashes[p]:
                    skipped_committed_clean.append(p)
                    continue
            changed_paths.append(p)
        if preserve_disk_state and not changed_paths:
            return {"window_mutated": [], "added_owned": [], "skipped_sibling": []}
        sibling_claims: dict[str, list[str]] = {}
        post_sibling_claims = _collect_sibling_task_claims(workspace_root, task_id)
        for src in (pre_sibling_claims or {}, post_sibling_claims):
            for k, tids in src.items():
                nk = _normalize_rel_path(str(k or ""))
                if not nk:
                    continue
                bucket = sibling_claims.setdefault(nk, [])
                for tid in tids:
                    if tid not in bucket:
                        bucket.append(tid)
        planned_set = set(_normalize_task_file_list(planned_files))
        planned_set.update(_normalize_task_file_list((state.get("plan_contract") or {}).get("planned_files")))
        existing_owned = state.get("owned_files")
        if (not isinstance(existing_owned, list)) and (not changed_paths):
            return {"window_mutated": [], "added_owned": [], "skipped_sibling": []}
        owned_set = set(_normalize_task_file_list(existing_owned)) if isinstance(existing_owned, list) else set()
        owned_hashes: dict[str, str] = {}
        if isinstance(state.get("owned_file_hashes"), dict):
            for k, v in state["owned_file_hashes"].items():
                nk = _normalize_rel_path(str(k or ""))
                if nk and isinstance(v, str):
                    owned_hashes[nk] = v

        added: list[str] = []
        skipped_sibling: list[str] = []
        for p in changed_paths:
            if p in sibling_claims and p not in planned_set and p not in owned_set:
                skipped_sibling.append(p)
                continue
            if p not in owned_set:
                added.append(p)
            owned_set.add(p)
            owned_hashes[p] = (
                post_hashes[p]
                if p in post_hashes
                else post_disk_hashes.get(p, _hash_workspace_file(workspace_root, p))
            )

        state["owned_files"] = sorted(owned_set)
        state["owned_file_hashes"] = {k: owned_hashes[k] for k in sorted(owned_hashes)}
        if preserve_disk_state and state_path.exists():
            try:
                disk_state = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(disk_state, dict):
                    disk_state["owned_files"] = list(state["owned_files"])
                    disk_state["owned_file_hashes"] = dict(state["owned_file_hashes"])
                    _persist_state(workspace_root, task_id, disk_state)
                else:
                    _persist_state(workspace_root, task_id, state)
            except Exception:
                _persist_state(workspace_root, task_id, state)
        else:
            _persist_state(workspace_root, task_id, state)
        if added or skipped_sibling or skipped_committed_clean:
            log(
                f"[Ownership {window_label or 'Work'}] owned={len(state['owned_files'])} "
                f"(+{len(added)}: {added[:10]})"
                + (f" skipped_sibling={skipped_sibling[:10]}" if skipped_sibling else "")
                + (f" skipped_committed_clean={skipped_committed_clean[:10]}" if skipped_committed_clean else "")
            )
        return {
            "window_mutated": changed_paths,
            "added_owned": added,
            "skipped_sibling": skipped_sibling,
        }

    async def _run_work_turn_tracked(
        warm_prompt: str,
        cold_prompt: str,
        schema: dict,
        turn_label: str,
        watermark_override: int | None = None,
    ) -> tuple[dict, str]:
        pre_hashes = _snapshot_workspace_dirty_hashes(workspace_root)
        pre_sibling_claims = _collect_sibling_task_claims(workspace_root, task_id)
        failed = False
        try:
            return await work_session.run_turn(
                warm_prompt,
                cold_prompt,
                schema,
                turn_label,
                watermark_override=watermark_override,
            )
        except Exception:
            failed = True
            raise
        finally:
            post_hashes = _snapshot_workspace_dirty_hashes(workspace_root)
            _record_work_window_ownership(
                pre_hashes,
                post_hashes,
                turn_label,
                preserve_disk_state=failed,
                pre_sibling_claims=pre_sibling_claims,
            )

    start_round = 1
    if p2_fix_mode:
        start_round = int((state.get("last_review") or {}).get("round") or state.get("round") or 1) + 1
    loop_end_round = start_round + max_rounds - 1
    if p2_fix_mode:
        state["max_rounds"] = loop_end_round
        _persist_state(workspace_root, task_id, state)

    single_reviewer = None
    standards_reviewer = None
    spec_reviewer = None
    auto_p2_reviewer = None
    auto_p2_fix_executed = False
    review_mode = ""
    review_routing_metrics: dict = {}
    prev_patch_text = ""
    prev_file_snapshot: dict[str, str | None] | None = None
    prev_snapshot_round = 0
    prev_changed_files: set[str] = set()
    prev_standards_passed = False
    prev_spec_passed = False
    approved_oop_files: set[str] = set()
    prev_p0_keys: set[str] = set()
    final_review = state.get("last_review") if closeout_only else None
    impl_res = {"summary": ""}
    diff_bundle: dict = {}
    gate_res: dict = {"passed": True, "warnings": [], "out_of_plan_files": []}
    impl_handoff_rel = ""
    closeout_result: dict = {
        "status": "SKIPPED",
        "committed": False,
        "commit_sha": "",
        "push_status": "SKIPPED",
        "cleaned": False,
    }

    if not closeout_only:
        parallel_notes = ""
        work_original_req_block = (
            f"\n\n## 原始用户需求（接口签名、参数名、返回类型与硬性约束权威真相源；如与下方规划摘要存在缩写或遗漏，必须严格以原始需求为准）\n{original_req_excerpt}"
            if (original_req_excerpt and not inline_plan_used)
            else ""
        )
        work_cold_req_block = (
            f"\n\n## 原始用户需求摘要（接口签名与硬性约束权威真相源）\n{compact_req_excerpt}"
            if (compact_req_excerpt and (not inline_plan_used or len(static_plan_text) > 4000))
            else ""
        )
        if not skip_impl and not p2_fix_mode and tier == "L" and len(parallel_groups) >= 2:
            par_exec_model = models["implementer"]
            phase(f"2a. Disjoint Sub-Module Parallel Implementation ({par_exec_model} x{len(parallel_groups)})")

            def _build_group_prompt(grp: dict) -> str:
                return f"""{_cold_context_header()}## 仓库既有规范基线（静态前缀；已内联核心规范摘要，禁止重复通读已内联文件或整文件通读超长上下文文档）
{work_standards_excerpt}{work_original_req_block}

## 完整技术规划（Plan Handoff）
{static_plan_text}

---
你是 L 级并行实施子工（严格只修改分配给本分组的文件，严禁越界修改其他分组文件）：
- **分组名称**: `{grp['name']}`
- **专属文件列表**: {grp['files']}
- **子目标**: {grp['goal']}

要求：
1. 只读必要上下游接口，探索未知长度或 >300 行较大文件时优先使用 `quick_outline` / `read_slices`（可用时）定位符号与行号，并优先按 Plan `file:start-end` 行号锚点使用有界 `read_file(StartLine, EndLine)` 核验（严禁对 >800 行既有大文件无界逐段通读），精准实施本分组代码与单测。
2. 运行本分组快速验证命令（如有：{fast_verify_cmds}），结束前用 `manage_task(Action="kill")` 清理所有残留后台任务。
3. 返回精简实施摘要（无需手动调用 MCP 落盘）。"""

            t_par = time.monotonic()
            one_shot_counters["calls"] += len(parallel_groups)

            async def _run_group_item(g: dict):
                return await _await_oneshot_agent(
                    _build_group_prompt(g),
                    schema=IMPL_SCHEMA,
                    role=f"Parallel Worker:{g['name']} ({par_exec_model})",
                    model=par_exec_model,
                    role_kind="worker",
                )

            pre_par_hashes = _snapshot_workspace_dirty_hashes(workspace_root)
            pre_par_sibling_claims = _collect_sibling_task_claims(workspace_root, task_id)
            par_failed = False
            try:
                grp_pairs = await parallel(parallel_groups, _run_group_item)
            except Exception:
                par_failed = True
                raise
            finally:
                post_par_hashes = _snapshot_workspace_dirty_hashes(workspace_root)
                _record_work_window_ownership(
                    pre_par_hashes,
                    post_par_hashes,
                    "Parallel Impl",
                    preserve_disk_state=par_failed,
                    pre_sibling_claims=pre_par_sibling_claims,
                )
            grp_handles = [p[0] for p in grp_pairs]
            grp_results = [p[1] for p in grp_pairs]
            _record_model_activity(model_last_active_at, par_exec_model)
            par_usage = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}
            for gh in grp_handles:
                _record_session_id(state["sessions"], "parallel_worker_session_ids", gh, multi=True)
                _record_run_session_id(getattr(gh, "conversation_id", None))
                gu = _read_agent_tokens(gh)
                if gu:
                    for k in par_usage:
                        par_usage[k] += gu[k]
            phase_metrics["parallel_impl"] = _format_usage_metrics(
                par_usage, time.monotonic() - t_par, model=par_exec_model
            )
            parallel_notes = "\n".join(f"- `{g['name']}`: {r['summary']} (tests_passed={r['tests_passed']})" for g, r in zip(parallel_groups, grp_results))
            log(f"[Parallel Impl] completed {len(grp_results)} disjoint sub-module groups")

        work_build_env_block = f"\n\n## 构建与测试环境基线（Phase 0 自动探测）\n{build_env_hint}" if build_env_hint else ""
        work_hdr = _cold_context_header()
        work_static_prefix = f"""{work_hdr}## 仓库既有编码与工程规范（静态基线，编码必须严格遵循；已内联核心规范摘要，禁止重复通读已内联文件或整文件通读超长上下文文档）
{work_standards_excerpt}{work_build_env_block}{work_original_req_block}

## 技术规划文档（`{plan_path}`）
{static_plan_text}"""
        compact_work_plan_text = (
            _build_compact_plan_summary(static_plan_text, plan_path, max_chars=3500)
            if len(static_plan_text) > 4000
            else static_plan_text
        )
        work_cold_fix_static_prefix = f"""{work_hdr}## 仓库既有编码与工程规范（静态基线，编码必须严格遵循；已内联核心规范摘要，禁止重复通读已内联文件或整文件通读超长上下文文档）
{work_standards_excerpt}{work_build_env_block}{work_cold_req_block}

## 技术规划摘要（`{plan_path}`）
{compact_work_plan_text}"""
        p2_work_static_prefix = f"""{work_hdr}## 仓库既有编码与工程规范（紧凑基线，编码必须严格遵循；完整文件按需有界 `read_file`）
{compact_standards_excerpt}{work_build_env_block}

## 技术规划文档（`{plan_path}`）
{compact_work_plan_text}"""
        active_full_verify_note = (
            f"\n- **当前最新生效全量门禁命令（`full_verify_commands`）**: {full_verify_cmds}"
            "（禁止将其改回初始规划中的旧命令；常规修复回合无需返回 `updated_full_verify_commands`）"
            if full_verify_cmds
            else ""
        )

        def _render_verify_instruction_fix() -> str:
            if run_local_gate and fast_verify_cmds:
                return (
                    f"仅需跑通快速定向校验 `{fast_verify_cmds}` 确认修复生效，**无需重复跑全量门禁**（Phase 3.5 会自动统一执行）。"
                )
            return (
                f"先跑快速定向校验 `{fast_verify_cmds or ['(受影响单测)']}`，确认通过后再跑全量校验 `{full_verify_cmds or ['(全量校验)']}`。"
            )

        if run_local_gate and fast_verify_cmds:
            verify_instruction_r1 = (
                f"开发循环及提交前仅需跑通快速定向验证命令：`{fast_verify_cmds}`；"
                f"**无需重复运行耗时的全量门禁命令**（Phase 3.5 本地确定性门禁将在你返回后自动统一执行一次全量校验，失败则 0 Review Token 打回）。"
            )
        else:
            verify_instruction_r1 = (
                f"迭代开发期优先运行快速定向命令：`{fast_verify_cmds or ['(按规划测试命令)']}`；"
                f"准备提交前必须跑通全量校验命令：`{full_verify_cmds or ['(按规划测试命令)']}`。"
            )

        prev_commit_context_block = ""
        if p2_fix_mode:
            prev_diff_bundle = _capture_task_diff_bundle(
                workspace_root,
                git_baseline.get("initial_dirty_files") or [],
                new_file_inline_max_chars=new_file_inline_max_chars,
                git_baseline=git_baseline,
                known_task_files=_collect_known_task_files(state),
                current_task_id=task_id,
                planned_files=(state.get("plan_contract") or {}).get("planned_files") or [],
                owned_files=state.get("owned_files"),
                owned_file_hashes=state.get("owned_file_hashes"),
            )
            if prev_diff_bundle.get("overlap_included_files"):
                log(
                    f"[P2 Fix R{start_round}] included overlap dirty file(s): "
                    f"{prev_diff_bundle['overlap_included_files']} "
                    f"(reasons={prev_diff_bundle.get('overlap_reasons')}, "
                    f"head_drifted={bool(prev_diff_bundle.get('head_drifted'))})"
                )
            prev_patch_file = task_dir / "diffs" / f"r{start_round - 1}.patch"
            if prev_patch_file.exists():
                prev_patch_text = prev_patch_file.read_text(encoding="utf-8", errors="replace").strip()
            prev_file_snapshot = _load_round_file_snapshot(task_dir / "diffs" / f"r{start_round - 1}.snapshot.json")
            prev_snapshot_round = (start_round - 1) if prev_file_snapshot is not None else 0
            prev_last_impl = state.get("last_impl") if isinstance(state.get("last_impl"), dict) else {}
            prev_changed_files = set(prev_last_impl.get("changed_files") or prev_diff_bundle.get("changed_files") or [])
            prev_suggested_commit = _validate_suggested_commit(prev_last_impl.get("suggested_commit"))
            prev_core_summary = str(prev_last_impl.get("summary") or "").strip()
            prev_req_summary = str(requirement or state.get("title") or "").strip()[:400]
            prev_commit_lines = [
                "## 前序主干任务摘要与已持久化 suggested_commit（合并提交信息基准）",
                f"- **核心需求摘要**: {prev_req_summary or '(无)'}",
            ]
            if prev_core_summary:
                prev_commit_lines.append(f"- **前序实施摘要**: {prev_core_summary[:500]}")
            if prev_suggested_commit:
                prev_commit_lines.append(
                    "- **已持久化前序 `suggested_commit`**:\n```json\n"
                    + json.dumps(prev_suggested_commit, ensure_ascii=False, indent=2)
                    + "\n```"
                )
            else:
                prev_commit_lines.append("- **已持久化前序 `suggested_commit`**: (无，请依据核心需求摘要与本轮净变更合成完整任务提交信息)")
            prev_commit_context_block = "\n".join(prev_commit_lines)
            selected_p2_bullets = "\n".join(f"- P2-{i}: {item}" for i, item in enumerate(selected_p2_items, start=1))
            p2_issue_excerpts = _extract_issue_source_excerpts(workspace_root, selected_p2_items)
            p2_excerpt_block = (
                f"\n\n## 待修复 P2 问题源码摘录（0-Token 预注入 ±40 行；严禁对已预注入文件执行无界整文件 `read_file`）\n{p2_issue_excerpts}"
                if p2_issue_excerpts
                else ""
            )
            phase(f"2-3. Work Agent P2 Fix Continuation ({models['implementer']} · Round {start_round})")
            p2_fix_prompt = f"""{p2_work_static_prefix}

{prev_commit_context_block}

## 当前仓库净变更概览（保留原 git_baseline）
{prev_diff_bundle.get("diff_stat") or prev_diff_bundle.get("status") or "(clean)"}{active_full_verify_note}{p2_excerpt_block}

---
你是持久代码实施工程师（Work Agent，锁定模型 `{models['implementer']}`，任务 `{task_id}`，**P2 顺手修复续跑 Round {start_round}**）：
用户已选定顺手修复以下 P2 建议项：
{selected_p2_bullets}

要求：
1. **严格仅修复上述选定的 P2 项**，探索未知长度或 >300 行较大文件时优先使用 `quick_outline` / `read_slices`（可用时）定位符号与行号，再按 Plan `file:start-end` 行号锚点使用有界 `read_file(StartLine, EndLine)` 核验（严禁对 >800 行既有大文件无界逐段通读；**已预注入源码摘录的文件严禁执行无界整文件 `read_file`**，仅在确需追踪调用方/外部定义时按精确行号区间或 `read_slices` 读取），不得破坏既有 AC、不得顺手修改无关代码或未选修的其他 P2。
2. {_render_verify_instruction_fix()}（若确认失败严格属于与本次改动无关的宿主机缺失环境/只读挂载/外部服务阻塞且严禁弱化断言，可在可选字段 `env_blockers` 写明简短原因，将由独立 Surgeon 核验。）
3. 结束回合前必须用 `manage_task(Action="kill")` 清理所有非守护残留后台任务，且无需手动调用 `save_impl_handoff`。
4. 返回 JSON 结构结果（{f'`round={start_round}`、`tests_passed`、`summary` ≤120 字概括修复要点，**`impl_markdown` 留空 `""` 由引擎基于 Git Diff 与门禁日志 0-Token 自动渲染**' if compact_impl_handoff else f'`round={start_round}`、`tests_passed`、`impl_markdown` 逐条写明所选 P2 修复证据、`summary`'}），并顺手在可选字段 `suggested_commit` 中给出中文 Conventional Commit 建议（**必须合并概括整个任务：前序核心改动 + 本轮 P2 修复**，`commit_type`、`scope`、`subject` ≤72 字符、`body`；**禁止仅描述本轮 P2 局部补丁**；禁止带 `AI-Coding`/`AI-Agent`/`AI-Model` 标签）。"""
            impl_res, _ = await _run_work_turn_tracked(p2_fix_prompt, p2_fix_prompt, active_impl_schema, f"P2 Fix R{start_round}")
            log(f"[P2 Fix Started] task_id={task_id} start_round={start_round} selected_count={len(selected_p2_items)}")
        elif skip_impl:
            phase("2-3. Skip Initial Work Agent Implementation (Resume at Phase 3.5 Local Gate)")
            existing_impl_r1 = task_dir / "02-impl-handoff-r1.md"
            reused_md = existing_impl_r1.read_text(encoding="utf-8").strip() if existing_impl_r1.exists() else (
                "断点续跑（`skip_impl=True`）：直接沿用当前工作区已完成的业务代码与单测改动，进入 Phase 3.5 本地确定性门禁与双轴评审。"
            )
            impl_res = {
                "round": 1,
                "tests_passed": True,
                "impl_markdown": reused_md,
                "summary": "Resumed at Phase 3.5 with existing workspace implementation (skip_impl=True).",
            }
            log(f"[Impl Skipped] task_id={task_id} -> jumping directly to Phase 3.5 Local Gate & Review")
        else:
            r1_target_excerpts = _extract_target_range_excerpts(
                workspace_root,
                plan_contract.get("target_ranges") or [],
                context_lines=target_range_context_lines,
                max_file_chars=target_range_max_file_chars,
                max_total_chars=target_range_max_total_chars,
                coalesce_small_file_max_lines=target_range_coalesce_max_lines,
            )
            r1_callee_excerpts = _extract_work_callee_excerpts(
                workspace_root,
                planned_files or discovered_req_files,
                plan_contract.get("callee_ranges") or [],
                already_injected_text=r1_target_excerpts or lean_preflight_code_context,
                max_total_chars=work_callee_max_total_chars,
            )
            if r1_callee_excerpts:
                log(f"[Work Callee 0-Token] pre-injected ~{len(r1_callee_excerpts)} chars read-only dependency contracts")
            r1_target_excerpt_block = (
                f"\n\n## 目标代码锚点源码摘录（0-Token 预注入；**标注 `COMPLETE` 的文件已完整注入，严禁再次 `read_file`**；其余已预注入范围禁止无界整文件重读或重复 `read_file`；若下方含「未注入的目标锚点清单」，仅针对该清单或外部调用方单轮并行按精确行号补读）\n{r1_target_excerpts}"
                if r1_target_excerpts
                else (
                    f"\n\n## 目标文件 0-Token 预注入代码与骨架（标注 `COMPLETE` 的文件严禁重复 `read_file`；仅对骨架文件按精确行号单轮并行补读）\n{lean_preflight_code_context}"
                    if lean_preflight_code_context
                    else ""
                )
            )
            r1_callee_excerpt_block = (
                f"\n\n## 关键被调依赖只读契约摘录（0-Token 预注入 · **只读参考，严禁修改未列入 `planned_files` 的下列文件**；标注 `COMPLETE` 与已预注入范围禁止重复 `read_file`）\n{r1_callee_excerpts}"
                if r1_callee_excerpts
                else ""
            )
            r1_preinject_guard = (
                "（**标注 `COMPLETE` 的文件与已预注入范围禁止重复 `read_file` 或无界整文件重读**，仅针对未注入目标锚点清单或外部调用方单轮并行按精确行号补读）"
                if (r1_target_excerpts or lean_preflight_code_context or r1_callee_excerpts)
                else ""
            )
            work_contract_self_check = (
                "\n5. **提交前跨层契约自检（防 R1 打回）**：调用 `finish` 前核对 ① 所有写后钩子（审计/事件/配额/回调）的入参校验均已前置到加锁与写存储之前；② 跨层多形态输入（模型对象/Mapping）经由同一共享函数校验与归一化再计算幂等负载，且异常链保留 `raise ... from exc`；③ 多实体提交复用既有原子原语，且未触碰任何只读依赖文件或无关脏文件。"
                if _needs_cross_layer_contract_check(tier, requirement, planned_files or discovered_req_files)
                else ""
            )
            initial_dirty_guard = (
                f"\n- **严禁触碰无关预置脏文件**：{git_baseline.get('initial_dirty_files') or []}"
                if (inline_plan_used and (git_baseline.get("initial_dirty_files") or []))
                else ""
            )
            inline_plan_guidance = (
                f"\n- **单会话 Plan-Then-Act 模式**：本次已省略独立规划会话，请在思考中快速确认改动清单与边界后直接编码并补齐单测，返回 JSON 时可顺手在 `planned_files` 中列出实际改动/新建文件路径。{initial_dirty_guard}"
                if inline_plan_used
                else ""
            )
            phase(f"2-3. Work Agent Implement & Local Verify ({models['implementer']} · Round 1)")
            impl_r1_prompt = f"""{work_static_prefix}{r1_target_excerpt_block}{r1_callee_excerpt_block}
{f'''
## 并行子模块已完成进展（请完成集成联调与全量验证）
{parallel_notes}''' if parallel_notes else ''}

---
你是持久代码实施工程师（Work Agent，锁定模型 `{models['implementer']}`，任务 `{task_id}`，Round 1）：{inline_plan_guidance}
1. 严格按上述规划、原始用户需求与仓库规范实施代码改动并补充/更新必要测试（若「原始用户需求」中显式给出了公开函数签名、参数名含关键字/位置参数形式、返回类型或常量名，必须逐字严格对齐，严禁以规划摘要中的缩写替代），探索未知长度或 >300 行较大文件时优先使用 `quick_outline` / `read_slices`（可用时）定位符号与行号，再按 Plan `file:start-end` 行号锚点使用有界 `read_file(StartLine, EndLine)` 核验（严禁对 >800 行既有大文件无界逐段通读）{r1_preinject_guard}，**调用 `edit_file` 时 `Target` 必须包含足够唯一的周边上下文（如所属类/函数签名）确保仅命中 1 处，禁止用高频短行做 `Target`**，**禁止随意扩大改动范围**。
2. {verify_instruction_r1}（若实测发现规划的 `full_verify_commands` 自身存在语法或环境缺陷，可在返回 JSON 的可选字段 `updated_full_verify_commands` 中回传已实测通过的替代命令列表，引擎将在 Phase 3.5 前核验黑名单与语法后采纳；**严禁回传已知失败命令**。若确系与本次改动无关的宿主机环境/只读挂载/外部服务阻塞且严禁弱化安全断言，如实设 `tests_passed=false` 并在可选字段 `env_blockers` 中说明，由独立 Surgeon 核验。）
3. 保持上下文紧凑、批处理与排障收敛（消除 `<2048` 尾部缓存回退税）：单文件多处修改合并为一次 `edit_file(Edits=[...])`，跨文件改动同轮并行发出 `edit_file`，随后将构建/vet/测试/校验合并为**单条复合 `run_command`**（`&&`/`;`），严禁连续发出单条低增量 `run_command`/`edit_file`/`read_file`；**同会话严禁重复 `read_file` 已读且未被外部修改的文件**；多点只读探查优先同轮并行 `read_file` 或合并单条组合 shell 命令（禁逐轮单条 `grep`/`javap`）；新写单测前先一次性查清同模块 Fixture 与依赖签名；测试通过时只保留最后 20 行摘要，失败时先一次性读全未截断报错栈（如 Surefire XML / `-DtrimStackTrace=false`）收齐根因再批量修复重跑（严禁仅为看栈重复跑构建）；结束回合前必须用 `manage_task(Action="kill")` 清理所有非守护残留后台任务，且无需手动调用 `save_impl_handoff`（由工作流引擎自动采集完整 git diff 并落盘）。
4. 返回 JSON 结构结果（{'`round=1`、`tests_passed`、`summary` ≤120 字，**`impl_markdown` 留空 `""` 由引擎基于 Git Diff 与门禁日志 0-Token 自动渲染**' if compact_impl_handoff else '`round=1`、`tests_passed`、`impl_markdown`、`summary`'}），并顺手在可选字段 `suggested_commit` 中给出中文 Conventional Commit 建议（`commit_type`、`scope`、`subject` ≤72 字符、`body`；禁止带 `AI-Coding`/`AI-Agent`/`AI-Model` 标签）。{work_contract_self_check}"""

            if same_session_plan_used and work_session.handle is not None and work_session.model == models["implementer"]:
                ac_ids_str = ", ".join(plan_contract.get("ac_ids") or []) or "(详见 01-plan-handoff.md)"
                warm_impl_r1_prompt = f"""Phase 1（`Plan R0`）已通过 0-Token 只读门禁与 Plan 契约校验并落盘 `{plan_path}`（上轮已读代码、规范与目录结构均保留在当前热缓存中，**严禁重复 `read_file` 上轮已读且未修改的文件**）。

- **已校验契约摘要**: `AC=[{ac_ids_str}]` · `planned_files={planned_files}` · `fast_verify_commands={fast_verify_cmds}` · `full_verify_commands={full_verify_cmds}`{f' · warnings={plan_contract.get("warnings")}' if plan_contract.get("warnings") else ''}

请立即在同一会话转入 **Phase 2 实施（Round 1）**：
1. 严格按上轮已确定的规划与契约实施全部改动与测试；**消除 `<2048` 尾部回退税**：单文件多处改动用一次 `edit_file(Edits=[...])`，跨文件改动同轮并行 `edit_file`，构建/vet/测试合并为**单条复合 `run_command`**（`&&`/`;`）；禁止扩大改动范围。
2. {verify_instruction_r1}（若实测发现规划的 `full_verify_commands` 自身存在语法或环境缺陷，可在 `updated_full_verify_commands` 回传替代命令列表；若确系宿主机环境阻塞，如实设 `tests_passed=false` 并填写 `env_blockers`。）
3. 结束回合前用 `manage_task(Action="kill")` 清理所有非守护残留后台任务，无需手动调用 `save_impl_handoff`。
4. 返回 JSON 结构结果（{'必填 `round=1`、`tests_passed`、`summary` ≤120 字，**`impl_markdown` 留空 `""`**' if compact_impl_handoff else '必填 `round=1`、`tests_passed`、`impl_markdown`、`summary`'}；无需重复填写规划字段），并顺手给出 `suggested_commit`（中文 Conventional Commit；禁止带 `AI-Coding`/`AI-Agent`/`AI-Model` 标签）。{work_contract_self_check}"""
                impl_res, _ = await _run_work_turn_tracked(warm_impl_r1_prompt, impl_r1_prompt, active_impl_schema, "Implement R1")
            else:
                impl_res, _ = await _run_work_turn_tracked(impl_r1_prompt, impl_r1_prompt, active_impl_schema, "Implement R1")


    def _update_failed_verify_sigs_from_gate(g_res: dict) -> None:
        passed_sigs = {
            _normalize_verify_cmd_sig(cr.get("command") or "")
            for cr in (g_res.get("cmd_results") or [])
            if cr.get("exit_code") == 0 and _normalize_verify_cmd_sig(cr.get("command") or "")
        }
        new_failed_sigs = {
            _normalize_verify_cmd_sig(fc)
            for fc in (g_res.get("failed_commands") or [])
            if _normalize_verify_cmd_sig(fc)
        }
        prev_failed_sigs = set(failed_verify_cmd_sigs)
        failed_verify_cmd_sigs.difference_update(passed_sigs)
        failed_verify_cmd_sigs.update(new_failed_sigs)
        if failed_verify_cmd_sigs != prev_failed_sigs:
            state["failed_verify_cmd_sigs"] = sorted(failed_verify_cmd_sigs)
            _persist_state(workspace_root, task_id, state)

    def _build_local_gate_fix_prompts(
        round_num: int,
        failure_text: str,
        surgeon_advice: str,
        bundle: dict,
        prev_impl_summary: str = "",
    ) -> tuple[str, str]:
        gate_failure_excerpts = _extract_failure_source_excerpts(
            workspace_root,
            failure_text,
            context_lines=30,
            max_file_chars=4000,
            max_total_chars=8000,
        )
        gate_excerpt_block = (
            f"\n\n## 报错点源码摘录（0-Token 预注入 ±30 行；禁止重复 `read_file` 已预注入未变更区间）\n{gate_failure_excerpts}"
            if gate_failure_excerpts
            else ""
        )
        warm_gate_fix = f"""Phase 3.5 本地确定性质量门禁未通过（未消耗 Review 额度），请直接修复以下硬性失败项并重新跑通校验：

{failure_text}{surgeon_advice}{gate_excerpt_block}

要求：
1. 若为业务代码或测试缺陷，批量一次性修复全部失败项并重新跑通校验：单文件多处修改合并为一次 `edit_file(Edits=[...])`，跨文件改动同轮并行发出 `edit_file`，构建/vet/测试合并为**单条复合 `run_command`**（`&&`/`;`），**严禁重读同会话已读且未变更的文件**（并发/线程测试须放入集成测试并用 `threading.Barrier`/`Event` 同步且防死锁自终止，严禁在快速单元测试中使用 `time.sleep`）；
2. 若确认业务代码无误、仅因 `full_verify_commands` 校验命令自身存在环境缺陷或正常耗时超过单命令超时上限（例如 `node -e` 缺少 `process.exit(0)` 导致挂起超时，或全量测试套件耗时超限需按包/模块拆分为等价无遗漏子命令），请在返回 JSON 的可选字段 `updated_full_verify_commands` 中提供修正后的完整命令列表（切忌手改 `.handoff/state.json`，亦勿仅在 `summary` 中口头说明而不回传，由工作流引擎自动采纳并重验）；若确认失败严格属于与本次改动无关的宿主机缺失环境/只读挂载阻塞且严禁弱化安全断言，如实设 `tests_passed=false` 并在 `env_blockers` 中说明（勿空耗多轮盲探）；
3. 结束前用 `manage_task(Action="kill")` 清理所有非守护残留后台任务，返回最新 JSON（{f'`round={round_num}`、`tests_passed`、`summary` ≤120 字概括修复要点，**`impl_markdown` 留空 `""` 由引擎自动渲染**' if compact_impl_handoff else f'`round={round_num}`、`tests_passed`、`impl_markdown`、`summary`'}），并顺手在可选字段 `suggested_commit` 中给出中文 Conventional Commit 建议（{"**必须合并概括整个任务：前序核心改动 + 本轮 P2 修复**，禁止仅描述本轮 P2 局部补丁；" if p2_fix_mode else ""}`commit_type`、`scope`、`subject` ≤72 字符、`body`；禁止带 `AI-Coding`/`AI-Agent`/`AI-Model` 标签）。"""

        p2_commit_reboot_block = f"\n\n{prev_commit_context_block}" if (p2_fix_mode and prev_commit_context_block) else ""
        prev_summary_line = (
            f"\n- **前序 Work Agent 摘要（防冷重启重复探查）**: {str(prev_impl_summary).strip()[:320]}"
            if str(prev_impl_summary or "").strip()
            else ""
        )
        cold_gate_fix = f"""{p2_work_static_prefix if p2_fix_mode else work_cold_fix_static_prefix}{p2_commit_reboot_block}

## 当前仓库变更概览
{bundle.get("diff_stat") or bundle.get("status")}{prev_summary_line}

---
{warm_gate_fix}"""
        return warm_gate_fix, cold_gate_fix

    async def _ensure_local_gate_and_handoff(
        round_num: int,
        current_impl_res: dict,
        preserve_suggested_commit: bool = False,
        allow_parallel_full: bool = True,
        initial_gate_fails: int = 0,
        initial_prev_timeout_sig: tuple[str, tuple[str, ...], tuple[str, ...]] | None = None,
        allow_adopt_updated_cmds: bool = False,
        handoff_round_if_changed: int | None = None,
        baseline_patch_for_round: str | None = None,
    ) -> tuple[dict, dict, dict, str, _ParallelFullGateTask | None]:
        """Run Phase 3.5 0-Token local gate (with optional grace-window parallel full_verify); bounce back on failure."""
        consecutive_gate_fails = int(initial_gate_fails)
        latest_impl = current_impl_res
        prev_timeout_sig: tuple[str, tuple[str, ...], tuple[str, ...]] | None = initial_prev_timeout_sig
        prev_fail_state: tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]] | None = None
        prev_failed_cmd_sigs: set[str] = set()
        surgeon_called_for_sigs: set[tuple[str, ...]] = set()
        if not isinstance(state.get("known_env_gate_failures"), dict):
            state["known_env_gate_failures"] = {}
        known_env_map: dict = state["known_env_gate_failures"]

        def _format_known_env_summary(matched_sigs: list[str]) -> str:
            causes: list[str] = []
            for s in matched_sigs:
                rc = str((known_env_map.get(s) or {}).get("root_cause") or "").strip()
                if rc and rc not in causes:
                    causes.append(rc)
            return "；".join(causes)[:600] if causes else "已由独立 Surgeon 核验为与本次 Diff 无关的宿主机环境阻塞"

        def _build_prioritized_failure_text(g_res: dict, env_eval_obj: dict) -> str:
            matched_set = set(env_eval_obj.get("matched_sigs") or [])
            if not matched_set:
                return "\n\n".join(f"- {f}" for f in (g_res.get("failures") or []))
            matched_cmds = {
                str((env_eval_obj.get("cmd_sigs") or {}).get(s, {}).get("command") or "")
                for s in matched_set
            }
            new_items: list[str] = []
            known_items: list[str] = []
            for f in (g_res.get("failures") or []):
                if any(mc and f"`{mc}`" in f for mc in matched_cmds):
                    known_items.append(f)
                else:
                    new_items.append(f)
            parts: list[str] = []
            if new_items:
                parts.append("### 新增/待修复失败项（必修）\n" + "\n\n".join(f"- {x}" for x in new_items))
            if known_items:
                parts.append(
                    "### 已知宿主机环境阻塞（前轮已由独立 Surgeon 核验与本次改动无关，严禁弱化安全断言绕过）\n"
                    + "\n\n".join(f"- {x[:300]}" for x in known_items)
                )
            return "\n\n".join(parts) if parts else "\n\n".join(f"- {f}" for f in (g_res.get("failures") or []))

        async def _invoke_gate_surgeon(
            failure_text_arg: str,
            diff_bundle_arg: dict,
            *,
            attempt_tag: str,
            work_env_claims_arg: list[str] | None = None,
        ) -> tuple[dict, str, str]:
            surgeon_exec_model = models["surgeon"]
            phase(f"3.5b. Surgeon Escalation on Local Gate ({attempt_tag} · {surgeon_exec_model})")
            _obs_emit(
                "surgeon_escalated",
                round_num=round_num,
                data={"stage": "local_gate", "attempt": attempt_tag, "model": surgeon_exec_model},
            )
            claim_block = ""
            if work_env_claims_arg:
                claim_bullets = "\n".join(f"- {c[:240]}" for c in work_env_claims_arg[:6])
                claim_block = (
                    "\n\n## Work Agent 主动上报的宿主机环境阻塞声明（必须独立核实，严禁盲信）\n"
                    f"{claim_bullets}\n"
                    "请独立核对报错日志与本次 Diff：若**全部**失败命令均确属与本次改动无关的宿主机缺失环境/只读挂载/外部服务前提，且修改代码或弱化断言不可行/被禁止，请返回 `failure_category=\"env_blocker\"` 并在 `env_blocker_commands` 中列出对应失败命令；若存在**任何**可由本次改动引起或可合法修复的代码/测试缺陷，必须返回 `failure_category=\"code_defect\"`。"
                )
            else:
                claim_block = (
                    "\n\n若核实**全部**失败命令均确属与本次 Diff 完全无关的宿主机缺失环境/只读挂载/外部服务前提且严禁弱化安全断言，请返回 `failure_category=\"env_blocker\"` 并在 `env_blocker_commands` 列出对应命令；否则返回 `failure_category=\"code_defect\"`。"
                )
            sibling_guard_block = _format_sibling_surgeon_guard(diff_bundle_arg)
            surgeon_prompt = f"""{_cold_context_header()}你是短上下文外科手术诊断专家（严禁直接大改代码，仅定位根因与最小补丁方案；结束前清理所有残留后台任务）。

## 核心规划摘要
{static_plan_text[:6000]}

## 当前变更统计
{diff_bundle_arg.get("diff_stat") or diff_bundle_arg.get("status")}{sibling_guard_block}

## 失败的本地质量门禁报错
{failure_text_arg}{claim_block}

请直接读取报错指向的 1-3 个核心文件定位根因，输出精确的 `root_cause`、`target_files`、`fix_steps` 以及 `failure_category`（`"code_defect"` 或 `"env_blocker"`）和 `env_blocker_commands`。"""
            t_sg = time.monotonic()
            one_shot_counters["calls"] += 1
            surgeon_handle, surgeon_res = await _await_oneshot_agent(
                surgeon_prompt,
                schema=SURGEON_SCHEMA,
                role=f"Surgeon ({surgeon_exec_model})",
                model=surgeon_exec_model,
                role_kind="reviewer",
            )
            _record_model_activity(model_last_active_at, surgeon_exec_model)
            _record_session_id(state["sessions"], "surgeon_session_ids", surgeon_handle, multi=True)
            _record_run_session_id(getattr(surgeon_handle, "conversation_id", None))
            phase_metrics[f"surgeon_gate_r{round_num}_{attempt_tag}"] = _format_usage_metrics(
                _read_agent_tokens(surgeon_handle), time.monotonic() - t_sg, model=surgeon_exec_model
            )
            advice = (
                f"\n\n### 外科手术诊断建议（来自 {surgeon_exec_model}）\n"
                f"- **根因**: {surgeon_res['root_cause']}\n"
                f"- **目标文件**: {surgeon_res['target_files']}\n"
                + "\n".join(f"- 步骤: {s}" for s in surgeon_res["fix_steps"])
            )
            return surgeon_res, advice, surgeon_exec_model
        sibling_retry_used = False
        while True:
            # Support self-healing verify commands returned by Work Agent (R1 initial impl, gate-fix bounce-back, or folded async-gate fix)
            # guarded by syntax check and task-level failed_verify_cmd_sigs blacklist.
            updated_cmds = [str(c).strip() for c in (latest_impl.get("updated_full_verify_commands") or []) if str(c).strip()]
            is_r1_initial_impl = (round_num == 1 and not p2_fix_mode and not skip_impl and consecutive_gate_fails == 0)
            can_adopt_updated_cmds = (
                is_r1_initial_impl
                or (consecutive_gate_fails > 0)
                or (not full_verify_cmds)
                or allow_adopt_updated_cmds
            )
            adopted = False
            new_updated_sigs = {_normalize_verify_cmd_sig(c) for c in updated_cmds if _normalize_verify_cmd_sig(c)}
            has_stale_failed_fast = bool(
                consecutive_gate_fails > 0
                and prev_failed_cmd_sigs
                and any(
                    (sig := _normalize_verify_cmd_sig(c)) in prev_failed_cmd_sigs and sig not in new_updated_sigs
                    for c in fast_verify_cmds
                )
            )
            if updated_cmds and (updated_cmds != full_verify_cmds or has_stale_failed_fast):
                invalid_syntax_msgs = [msg for c in updated_cmds if (msg := _check_invalid_unittest_k_expr(c))]
                active_sigs = {
                    _normalize_verify_cmd_sig(c)
                    for c in full_verify_cmds
                    if _normalize_verify_cmd_sig(c)
                }
                blacklisted_cmds = [
                    c for c in updated_cmds
                    if (sig := _normalize_verify_cmd_sig(c)) in failed_verify_cmd_sigs and sig not in active_sigs
                ]
                if invalid_syntax_msgs:
                    log(
                        f"[Local Gate R{round_num}] rejected updated_full_verify_commands due to invalid syntax: "
                        f"{invalid_syntax_msgs!r}"
                    )
                elif blacklisted_cmds:
                    log(
                        f"[Local Gate R{round_num}] rejected updated_full_verify_commands containing blacklisted "
                        f"failed command(s): {blacklisted_cmds!r}"
                    )
                elif can_adopt_updated_cmds:
                    old_full_snapshot = list(full_verify_cmds)
                    full_changed = updated_cmds != full_verify_cmds
                    if full_changed:
                        full_verify_cmds[:] = updated_cmds
                        state.setdefault("plan_contract", {})["full_verify_commands"] = list(full_verify_cmds)
                    synced_fast, fast_changed = _sync_fast_verify_commands_on_adopt(
                        fast_verify_cmds,
                        old_full_snapshot,
                        full_verify_cmds,
                        prev_failed_cmd_sigs=(prev_failed_cmd_sigs if consecutive_gate_fails > 0 else None),
                    )
                    if fast_changed:
                        fast_verify_cmds[:] = synced_fast
                        state.setdefault("plan_contract", {})["fast_verify_commands"] = list(fast_verify_cmds)
                    if full_changed or fast_changed:
                        _persist_state(workspace_root, task_id, state)
                        adopted = True
                        if full_changed:
                            log(f"[Local Gate R{round_num}] adopted {len(full_verify_cmds)} updated full_verify_commands from Work Agent")
                        if fast_changed:
                            log(f"[Local Gate R{round_num}] synced {len(fast_verify_cmds)} fast_verify_commands with updated full_verify_commands")
                else:
                    log(
                        f"[Local Gate R{round_num}] ignored updated_full_verify_commands on non-gate-fix turn "
                        f"(kept active {full_verify_cmds!r}; ignored {updated_cmds!r})"
                    )
            if not adopted and state_path.exists():
                try:
                    disk_state = json.loads(state_path.read_text(encoding="utf-8"))
                    disk_pc = disk_state.get("plan_contract") or {}
                    disk_cmds = disk_pc.get("full_verify_commands") or []
                    disk_fast_cmds = disk_pc.get("fast_verify_commands") or []
                    old_full_snapshot = list(full_verify_cmds)
                    reloaded_full = False
                    if disk_cmds and disk_cmds != full_verify_cmds:
                        full_verify_cmds[:] = list(disk_cmds)
                        state.setdefault("plan_contract", {})["full_verify_commands"] = list(full_verify_cmds)
                        reloaded_full = True
                        log(f"[Local Gate R{round_num}] hot-reloaded {len(full_verify_cmds)} full_verify_commands from state.json")
                    if disk_fast_cmds and disk_fast_cmds != fast_verify_cmds:
                        fast_verify_cmds[:] = list(disk_fast_cmds)
                        state.setdefault("plan_contract", {})["fast_verify_commands"] = list(fast_verify_cmds)
                        log(f"[Local Gate R{round_num}] hot-reloaded {len(fast_verify_cmds)} fast_verify_commands from state.json")
                    elif reloaded_full:
                        synced_fast, fast_changed = _sync_fast_verify_commands_on_adopt(
                            fast_verify_cmds,
                            old_full_snapshot,
                            full_verify_cmds,
                        )
                        if fast_changed:
                            fast_verify_cmds[:] = synced_fast
                            state.setdefault("plan_contract", {})["fast_verify_commands"] = list(fast_verify_cmds)
                            log(f"[Local Gate R{round_num}] synced {len(fast_verify_cmds)} fast_verify_commands after hot-reload")
                except Exception:
                    pass

            diff_bundle = _capture_task_diff_bundle(
                workspace_root,
                git_baseline.get("initial_dirty_files") or [],
                new_file_inline_max_chars=new_file_inline_max_chars,
                git_baseline=git_baseline,
                known_task_files=_collect_known_task_files(state),
                current_task_id=task_id,
                planned_files=(state.get("plan_contract") or {}).get("planned_files") or [],
                owned_files=state.get("owned_files"),
                owned_file_hashes=state.get("owned_file_hashes"),
            )
            if diff_bundle.get("sibling_excluded_files"):
                log(
                    f"[Local Gate R{round_num}] isolated sibling task file(s): "
                    f"{diff_bundle['sibling_excluded_files']} (map={diff_bundle.get('sibling_excluded_map')})"
                )
            if diff_bundle.get("external_excluded_files"):
                log(
                    f"[Local Gate R{round_num}] isolated external concurrent file(s): "
                    f"{diff_bundle['external_excluded_files']}"
                )
            if diff_bundle.get("equivalent_shared_files"):
                log(
                    f"[Local Gate R{round_num}] allowed equivalent shared file(s): "
                    f"{diff_bundle['equivalent_shared_files']} (map={diff_bundle.get('equivalent_shared_map')})"
                )
            if diff_bundle.get("cleaned_untracked_owned_files"):
                log(
                    f"[Local Gate R{round_num}] ignored cleaned untracked owned artifact(s): "
                    f"{diff_bundle['cleaned_untracked_owned_files']}"
                )
            if diff_bundle.get("overlap_included_files"):
                log(
                    f"[Local Gate R{round_num}] included overlap dirty file(s): "
                    f"{diff_bundle['overlap_included_files']} "
                    f"(reasons={diff_bundle.get('overlap_reasons')}, "
                    f"head_drifted={bool(diff_bundle.get('head_drifted'))})"
                )
            handoff_round = (
                handoff_round_if_changed
                if (
                    handoff_round_if_changed is not None
                    and baseline_patch_for_round is not None
                    and (diff_bundle.get("full_patch") or "") != baseline_patch_for_round
                )
                else round_num
            )

            # Anti-deadlock guard: never blindly re-run the exact same hanging command(s) when neither
            # code diff nor verify commands changed since the previous timeout.
            curr_sig = (diff_bundle.get("full_patch") or "", tuple(fast_verify_cmds), tuple(full_verify_cmds))
            if prev_timeout_sig is not None and curr_sig == prev_timeout_sig:
                deadlock_gate = {
                    "passed": False,
                    "failures": [
                        "Local Gate anti-deadlock stop: previous timed-out verify command(s) and workspace diff "
                        "are both unchanged. Skipped redundant timeout cycle; inspect diagnostic in impl handoff."
                    ],
                    "warnings": ["Skipped duplicate hanging verify command (anti-deadlock)."],
                    "out_of_plan_files": sorted(
                        f for f in (diff_bundle.get("changed_files") or []) if planned_files and f not in set(planned_files)
                    ),
                    "cmd_results": [],
                    "timed_out_commands": [],
                    "failed_commands": [],
                }
                impl_rel = _write_impl_handoff(
                    workspace_root, task_id, handoff_round, state, latest_impl, diff_bundle, deadlock_gate,
                    preserve_suggested_commit=preserve_suggested_commit,
                )
                log(f"[Local Gate R{round_num}] ANTI-DEADLOCK STOP -> unchanged diff & hanging command; skipping redundant retry -> {impl_rel}")
                return latest_impl, diff_bundle, deadlock_gate, impl_rel, None

            if (not planned_files) and inline_plan_used and isinstance(latest_impl.get("planned_files"), list):
                adopted_pf = [
                    re.sub(r"^(new:|create:)\s*", "", str(p).strip(), flags=re.IGNORECASE).split(" ", 1)[0].strip("`")
                    for p in latest_impl.get("planned_files") or []
                    if str(p).strip()
                ]
                if adopted_pf:
                    planned_files[:] = sorted(set(adopted_pf))
                    state.setdefault("plan_contract", {})["planned_files"] = list(planned_files)
                    _persist_state(workspace_root, task_id, state)

            effective_mode = local_gate_mode if allow_parallel_full else "serial"
            pre_cmds, extra_full_cmds = _split_gate_commands(
                fast_verify_cmds,
                full_verify_cmds,
                local_gate_mode=effective_mode,
                execute_commands=run_local_gate,
            )

            is_static_audit_collect = bool(
                skip_impl and round_num == start_round and consecutive_gate_fails == 0
            )
            pre_runs_full_suite = not bool(extra_full_cmds)
            pre_cmd_timeout = full_verify_timeout_seconds if pre_runs_full_suite else local_gate_timeout_seconds
            pre_timeout_arg_name = "full_verify_timeout_seconds" if pre_runs_full_suite else "local_gate_timeout_seconds"
            gate_res = _run_local_quality_gate(
                ws=workspace_root,
                tdir=task_dir,
                round_num=round_num,
                attempt=consecutive_gate_fails + 1,
                impl_tests_passed=bool(latest_impl.get("tests_passed", True)),
                verify_commands=pre_cmds,
                diff_bundle=diff_bundle,
                planned_files=planned_files,
                execute_commands=run_local_gate,
                cmd_timeout=pre_cmd_timeout,
                enable_static_ast_gate=enable_static_ast_gate,
                static_audit_collect=is_static_audit_collect,
                timeout_arg_name=pre_timeout_arg_name,
            )
            _update_failed_verify_sigs_from_gate(gate_res)

            if gate_res["passed"] and extra_full_cmds:
                bg_task = _ParallelFullGateTask(
                    ws=workspace_root,
                    tdir=task_dir,
                    round_num=round_num,
                    attempt=consecutive_gate_fails + 1,
                    commands=extra_full_cmds,
                    cmd_timeout=full_verify_timeout_seconds,
                )
                bg_task.start()
                grace = max(0.0, float(local_gate_parallel_grace_seconds))
                try:
                    done_res = (await asyncio.to_thread(bg_task.wait_sync, grace)) if grace > 0 else None
                except BaseException:
                    bg_task.cancel()
                    raise
                if done_res is not None:
                    for ev in done_res.get("event_logs") or []:
                        log(ev)
                    gate_res = _merge_gate_results(gate_res, done_res)
                    _update_failed_verify_sigs_from_gate(gate_res)
                    if gate_res["passed"]:
                        impl_rel = _write_impl_handoff(
                            workspace_root, task_id, handoff_round, state, latest_impl, diff_bundle, gate_res,
                            preserve_suggested_commit=preserve_suggested_commit,
                        )
                        log(f"[Local Gate R{round_num}] PASS -> {impl_rel} (changed={len(diff_bundle['changed_files'])}, patch={diff_bundle['patch_bytes']}B)")
                        return latest_impl, diff_bundle, gate_res, impl_rel, None
                    # Fast failure / short timeout inside grace window -> fall through to 0-Review-Token bounce-back!
                else:
                    gate_res["pending_full_commands"] = list(extra_full_cmds)
                    gate_res["parallel_full_gate"] = True
                    impl_rel = _write_impl_handoff(
                        workspace_root, task_id, handoff_round, state, latest_impl, diff_bundle, gate_res,
                        preserve_suggested_commit=preserve_suggested_commit,
                    )
                    log(
                        f"[Local Gate R{round_num}] FAST_PASS -> {impl_rel} "
                        f"(changed={len(diff_bundle['changed_files'])}, patch={diff_bundle['patch_bytes']}B); "
                        f"overlapping {len(extra_full_cmds)} full_verify cmd(s) with Phase 4 Review "
                        f"(grace={grace:.1f}s, TTL protection)"
                    )
                    return latest_impl, diff_bundle, gate_res, impl_rel, bg_task
            elif gate_res["passed"]:
                impl_rel = _write_impl_handoff(
                    workspace_root, task_id, handoff_round, state, latest_impl, diff_bundle, gate_res,
                    preserve_suggested_commit=preserve_suggested_commit,
                )
                log(f"[Local Gate R{round_num}] PASS -> {impl_rel} (changed={len(diff_bundle['changed_files'])}, patch={diff_bundle['patch_bytes']}B)")
                return latest_impl, diff_bundle, gate_res, impl_rel, None

            prev_timeout_sig = curr_sig if gate_res.get("timed_out_commands") else None
            env_eval = (
                _evaluate_known_env_gate_failures(gate_res, known_env_map)
                if enable_local_gate_env_blocker_memory
                else {
                    "env_only": False,
                    "matched_sigs": [],
                    "unmatched_sigs": list((gate_res.get("cmd_failure_sigs") or {}).keys()),
                    "hard_non_cmd": list(gate_res.get("hard_non_cmd_failures") or []),
                    "timed_out": list(gate_res.get("timed_out_commands") or []),
                    "cmd_sigs": dict(gate_res.get("cmd_failure_sigs") or {}),
                }
            )
            if enable_local_gate_env_blocker_memory and env_eval["env_only"]:
                known_summary = _format_known_env_summary(env_eval["matched_sigs"])
                gate_res["env_blocker_only"] = True
                gate_res["env_blocker_summary"] = known_summary
                gate_res.setdefault("warnings", []).append(
                    f"Phase 3.5 matched {len(env_eval['matched_sigs'])} previously verified host env blocker(s); 0 new code failures."
                )
                impl_rel = _write_impl_handoff(
                    workspace_root, task_id, handoff_round, state, latest_impl, diff_bundle, gate_res,
                    preserve_suggested_commit=preserve_suggested_commit,
                )
                log(
                    f"[Local Gate R{round_num}] KNOWN_ENV_BLOCKER "
                    f"(0 new failures; matched {len(env_eval['matched_sigs'])} known fingerprint(s)) -> proceeding to Review ({impl_rel})"
                )
                return latest_impl, diff_bundle, gate_res, impl_rel, None

            if (
                (not sibling_retry_used)
                and sibling_gate_retry_delay_seconds > 0
                and (not gate_res.get("timed_out_commands"))
            ):
                sib_interference_hits = _detect_transient_sibling_gate_interference(
                    gate_res,
                    diff_bundle,
                    set(_normalize_task_file_list([*planned_files, *(state.get("owned_files") or [])])),
                    ws=workspace_root,
                )
                if sib_interference_hits:
                    sibling_retry_used = True
                    log(
                        f"[Local Gate R{round_num}] TRANSIENT_SIBLING_RETRY "
                        f"(hits={sib_interference_hits}, delay={sibling_gate_retry_delay_seconds:.1f}s): "
                        "retried once before bounce-back/Surgeon"
                    )
                    await asyncio.sleep(sibling_gate_retry_delay_seconds)
                    continue

            curr_patch_hash = hashlib.sha256((diff_bundle.get("full_patch") or "").encode("utf-8", errors="replace")).hexdigest()[:16]
            curr_cmd_sig_tuple = tuple(sorted((env_eval["cmd_sigs"] or {}).keys()))
            curr_hard_tuple = tuple(env_eval["hard_non_cmd"])
            curr_fail_state = (
                curr_patch_hash,
                tuple(fast_verify_cmds),
                tuple(full_verify_cmds),
                curr_cmd_sig_tuple,
                curr_hard_tuple,
            )
            if (
                prev_fail_state is not None
                and curr_fail_state == prev_fail_state
                and (not gate_res.get("timed_out_commands"))
                and (curr_cmd_sig_tuple in surgeon_called_for_sigs or consecutive_gate_fails >= max_gate_retries)
            ):
                impl_rel = _write_impl_handoff(
                    workspace_root, task_id, handoff_round, state, latest_impl, diff_bundle, gate_res,
                    preserve_suggested_commit=preserve_suggested_commit,
                )
                log(
                    f"[Local Gate R{round_num}] NO-PROGRESS STOP -> unchanged diff, commands & failure fingerprint; "
                    f"proceeding to Review with recorded failures -> {impl_rel}"
                )
                return latest_impl, diff_bundle, gate_res, impl_rel, None
            prev_fail_state = curr_fail_state
            prev_failed_cmd_sigs = {
                _normalize_verify_cmd_sig(c)
                for c in (gate_res.get("failed_commands") or [])
                if _normalize_verify_cmd_sig(c)
            }

            consecutive_gate_fails += 1
            log(f"[Local Gate R{round_num}] FAIL (attempt {consecutive_gate_fails}/{max_gate_retries}): {len(gate_res['failures'])} failure(s)")
            _obs_emit(
                "gate_result",
                round_num=round_num,
                data={
                    "passed": False,
                    "attempt": consecutive_gate_fails,
                    "failures": len(gate_res["failures"]),
                },
            )
            _obs_notify(
                "gate_fail",
                f"AGY PDD 本地门禁失败 (R{round_num})",
                f"任务 {task_id} 本地门禁第 {consecutive_gate_fails} 次失败（{len(gate_res['failures'])} 项），已打回修复。",
                status="GATE_FAILED",
                payload={"task_id": task_id, "round": round_num, "failures": len(gate_res["failures"])},
            )
            if consecutive_gate_fails > max_gate_retries:
                impl_rel = _write_impl_handoff(
                    workspace_root, task_id, handoff_round, state, latest_impl, diff_bundle, gate_res,
                    preserve_suggested_commit=preserve_suggested_commit,
                )
                log(f"[Local Gate R{round_num}] Exhausted local retries; proceeding to Review with recorded failures.")
                return latest_impl, diff_bundle, gate_res, impl_rel, None

            failure_text = _build_prioritized_failure_text(gate_res, env_eval)
            surgeon_advice = ""
            work_env_claims = [str(x).strip() for x in (latest_impl.get("env_blockers") or []) if str(x).strip()]
            should_fast_audit_env = bool(
                enable_local_gate_env_blocker_memory
                and consecutive_gate_fails == 1
                and work_env_claims
                and (not env_eval["hard_non_cmd"])
                and (not env_eval["timed_out"])
                and bool(env_eval["cmd_sigs"])
                and (curr_cmd_sig_tuple not in surgeon_called_for_sigs)
            )
            should_standard_surgeon = bool(
                consecutive_gate_fails >= 2
                and (curr_cmd_sig_tuple not in surgeon_called_for_sigs)
            )
            if should_fast_audit_env or should_standard_surgeon:
                attempt_tag = "env_audit" if should_fast_audit_env else str(consecutive_gate_fails)
                surgeon_res, surgeon_advice, surgeon_exec_model = await _invoke_gate_surgeon(
                    failure_text,
                    diff_bundle,
                    attempt_tag=attempt_tag,
                    work_env_claims_arg=(work_env_claims if should_fast_audit_env else None),
                )
                surgeon_called_for_sigs.add(curr_cmd_sig_tuple)
                if enable_local_gate_env_blocker_memory:
                    recorded_sigs = _record_surgeon_env_blockers(
                        known_env_map,
                        gate_res,
                        surgeon_res,
                        verified_by=surgeon_exec_model,
                        round_num=round_num,
                    )
                    if recorded_sigs:
                        state["known_env_gate_failures"] = known_env_map
                        _persist_state(workspace_root, task_id, state)
                        env_eval_after = _evaluate_known_env_gate_failures(gate_res, known_env_map)
                        if env_eval_after["env_only"]:
                            gate_res["env_blocker_only"] = True
                            gate_res["env_blocker_summary"] = str(surgeon_res.get("root_cause") or "")[:600]
                            gate_res.setdefault("warnings", []).append(
                                f"Surgeon ({surgeon_exec_model}) verified {len(recorded_sigs)} host env blocker(s) unrelated to diff."
                            )
                            impl_rel = _write_impl_handoff(
                                workspace_root, task_id, handoff_round, state, latest_impl, diff_bundle, gate_res,
                                preserve_suggested_commit=preserve_suggested_commit,
                            )
                            log(
                                f"[Local Gate R{round_num}] ENV_BLOCKER_VERIFIED "
                                f"(Surgeon confirmed {len(recorded_sigs)} failure fingerprint(s) unrelated to diff; "
                                f"skipping redundant LocalGateFix -> Review: {impl_rel})"
                            )
                            return latest_impl, diff_bundle, gate_res, impl_rel, None
                        failure_text = _build_prioritized_failure_text(gate_res, env_eval_after)
                    elif should_fast_audit_env:
                        log(
                            f"[Local Gate R{round_num}] Surgeon rejected Work Agent env_blocker claim -> "
                            f"{surgeon_res.get('failure_category') or 'code_defect'}; bouncing to LocalGateFix with Surgeon guidance"
                        )

            phase(f"3.5. Local Gate Fast Fix Bounce-Back (0 Review Token · R{round_num} Try {consecutive_gate_fails})")
            warm_gate_fix, cold_gate_fix = _build_local_gate_fix_prompts(
                round_num,
                failure_text,
                surgeon_advice,
                diff_bundle,
                prev_impl_summary=str(latest_impl.get("summary") or ""),
            )

            latest_impl, _ = await _run_work_turn_tracked(
                warm_gate_fix,
                cold_gate_fix,
                active_impl_schema,
                f"LocalGateFix R{round_num}.{consecutive_gate_fails}",
                watermark_override=local_gate_fix_watermark_tokens,
            )


    if not closeout_only:
        impl_res, diff_bundle, gate_res, impl_handoff_rel, active_full_gate_task = await _ensure_local_gate_and_handoff(
            start_round, impl_res, preserve_suggested_commit=bool(skip_impl or p2_fix_mode)
        )

    # ---------------------------------------------------------------------------
    # 5. Phase 4 & 5: Cache-First Dual-Axis Review + 0-Token Gatekeeper + Fix Loop
    # ---------------------------------------------------------------------------


    def _build_diff_context_block(
        bundle: dict,
        patch_rel: str,
        *,
        gate_passed: bool = False,
        allow_test_summary: bool = False,
        protected_test_paths: set[str] | None = None,
    ) -> str:
        raw_entries = list(bundle.get("file_patches") or [])
        func_ctx = (
            _extract_modified_function_context(
                workspace_root,
                bundle,
                max_total_chars=prod_func_context_max_chars,
            )
            if prod_func_context_max_chars > 0
            else ""
        )
        func_ctx_spans, _ = _extract_rendered_excerpt_spans(func_ctx)
        callee_ctx, callee_headers = (
            _extract_callee_contract_context(
                workspace_root,
                bundle,
                already_visible_by_file=func_ctx_spans,
                max_total_chars=callee_contract_max_chars,
            )
            if callee_contract_max_chars > 0
            else ("", [])
        )
        if callee_ctx:
            log(f"[Callee Contract 0-Token] pre-injected ~{len(callee_ctx)} chars ({len(callee_headers)} section(s))")

        func_ctx_block = (
            f"\n\n### 生产变更函数完整上下文（0-Token 预注入；已覆盖超出 -U6 视野的改动函数完整体，严禁对已完整展示的函数重复 `read_file`）\n{func_ctx}"
            if func_ctx
            else ""
        )
        callee_ctx_block = (
            f"\n\n### 生产变更调用的同仓关键依赖契约（0-Token 预注入；已覆盖改动代码直接调用的内部方法/校验/锁原语，严禁重复 `read_file`）\n{callee_ctx}"
            if callee_ctx
            else ""
        )
        extra_ctx_block = func_ctx_block + callee_ctx_block
        func_ctx_headers = [
            f"{m.group(1)} (L{m.group(2)}-L{m.group(3)})"
            for m in _RENDERED_EXCERPT_HDR_RE.finditer(func_ctx)
        ] if func_ctx else []
        if not func_ctx_headers and func_ctx:
            func_ctx_headers = re.findall(r"^####\s+`([^`]+)`", func_ctx, flags=re.MULTILINE)

        # Scheme 2B: budget-summarize large passing test diffs with anti-weakening circuit breakers
        entries: list[dict] = []
        summarized_tests: list[str] = []
        saved_test_bytes = 0
        protected_set = {_normalize_rel_path(p) for p in (protected_test_paths or set()) if p}
        for e in raw_entries:
            e_copy = dict(e)
            ep_norm = _normalize_rel_path(str(e_copy.get("path") or ""))
            e_bytes = int(e_copy.get("prompt_bytes") or e_copy.get("bytes") or len(str(e_copy.get("prompt_text") or e_copy.get("text") or "").encode("utf-8")))
            if (
                allow_test_summary
                and gate_passed
                and test_diff_inline_max_bytes > 0
                and e_copy.get("is_test")
                and ep_norm not in protected_set
                and e_bytes > test_diff_inline_max_bytes
            ):
                summary_txt = _summarize_test_diff_entry(
                    workspace_root,
                    e_copy,
                    patch_rel,
                    threshold_bytes=test_diff_inline_max_bytes,
                )
                if summary_txt:
                    s_bytes = len(summary_txt.encode("utf-8"))
                    if s_bytes < e_bytes:
                        e_copy["prompt_text"] = summary_txt
                        e_copy["prompt_bytes"] = s_bytes
                        e_copy["complete_inlined"] = False
                        e_copy["test_summarized"] = True
                        summarized_tests.append(ep_norm)
                        saved_test_bytes += e_bytes - s_bytes
            entries.append(e_copy)
        if summarized_tests:
            log(f"[Test Diff Budget] summarized={summarized_tests} saved_bytes={saved_test_bytes}")

        def _format_inlined_manifest(inlined_entries: list[dict]) -> str:
            manifest_lines: list[str] = []
            for e in inlined_entries:
                ep = str(e.get("path") or "")
                if not ep:
                    continue
                if e.get("test_summarized"):
                    manifest_lines.append(f"- `{ep}`（单测结构化摘要已内联，完整测试 Diff 见 `{patch_rel}`）")
                elif e.get("complete_inlined"):
                    manifest_lines.append(f"- `{ep}`（COMPLETE 完整文件已内联，禁重读）")
                else:
                    manifest_lines.append(f"- `{ep}`（-U6 净变更 Diff 已内联）")
            if func_ctx_headers:
                manifest_lines.append(f"- 已完整内联生产函数体（禁重复 `read_file`）: {', '.join(f'`{h}`' for h in func_ctx_headers[:24])}")
            if callee_headers:
                manifest_lines.append(f"- 已内联被调依赖契约（禁重复 `read_file`）: {', '.join(f'`{h}`' for h in callee_headers[:24])}")
            if not manifest_lines:
                return ""
            return (
                "### 已内联文件与函数覆盖清单（0-Token；严禁对已完整内联内容重复 `read_file`，严禁对同一文件读两遍）\n"
                + "\n".join(manifest_lines)
                + "\n\n"
            )

        effective_prompt_bytes = (
            sum(int(e.get("prompt_bytes") or e.get("bytes") or len(str(e.get("prompt_text") or e.get("text") or "").encode("utf-8"))) for e in entries)
            if entries
            else int(bundle.get("patch_bytes") or 0)
        )
        if effective_prompt_bytes <= inline_diff_max_bytes:
            if entries:
                rendered_parts = [str(e.get("prompt_text") or e.get("text") or "") for e in entries]
                prompt_patch = "\n\n".join(p for p in rendered_parts if p) or "(empty diff)"
            else:
                prompt_patch = bundle.get("full_patch") or "(empty diff)"
            manifest_block = _format_inlined_manifest(entries)
            return f"""{manifest_block}### 变更文件与状态
```text
{bundle.get("status") or "(clean)"}
```
### 任务净变更 Diff（-U6 函数上下文；新增文件 `<= {new_file_inline_max_chars}c` 完整内联防双重读，超限仅输出符号索引；完整文件亦保存于 `{patch_rel}`）
```diff
{prompt_patch}
```{extra_ctx_block}"""

        # Production-first tiered inlining: inline production source diffs first up to budget,
        # then test diffs if space remains, and index omitted large files instead of dropping all diffs.
        if entries:
            ordered = [e for e in entries if not e.get("is_test")] + [e for e in entries if e.get("is_test")]
            inlined_texts: list[str] = []
            inlined_meta: list[dict] = []
            omitted_lines: list[str] = []
            used_bytes = 0
            for idx, entry in enumerate(ordered):
                entry_text = str(entry.get("prompt_text") or entry.get("text") or "")
                entry_bytes = int(entry.get("prompt_bytes") or len(entry_text.encode("utf-8")))
                tag = "test" if entry.get("is_test") else "prod"
                if used_bytes + entry_bytes <= inline_diff_max_bytes:
                    inlined_texts.append(entry_text)
                    inlined_meta.append(entry)
                    used_bytes += entry_bytes
                elif idx == 0 and not entry.get("is_test"):
                    # Ensure Reviewer always sees at least the leading production file within UTF-8 byte budget
                    raw_for_clip = entry_text
                    if entry.get("complete_inlined"):
                        raw_for_clip = re.sub(
                            r"\(COMPLETE — [^\n)]+\)",
                            f"(TRUNCATED — 超分层预算，完整内容请见 `{patch_rel}` 或按需 `read_file`)",
                            raw_for_clip,
                            count=1,
                        )
                    byte_cap = max(2000, inline_diff_max_bytes)
                    clipped_body = raw_for_clip.encode("utf-8")[:byte_cap].decode("utf-8", errors="ignore")
                    clipped = clipped_body + f"\n... [truncated; full diff at `{patch_rel}`]"
                    inlined_texts.append(clipped)
                    used_bytes += len(clipped.encode("utf-8"))
                    omitted_lines.append(f"- `{entry['path']}` ({entry_bytes}B, `{tag}`, 已截断，完整见 `{patch_rel}`)")
                else:
                    omitted_lines.append(f"- `{entry['path']}` ({entry_bytes}B, `{tag}`, 未内联，按需 `read_file` 或查 `{patch_rel}`)")

            omitted_block = "\n".join(omitted_lines) or "- 无"
            manifest_block = _format_inlined_manifest(inlined_meta)
            return f"""{manifest_block}### 变更文件与分层内联策略（总 Diff {bundle['patch_bytes']}B > 阈值 {inline_diff_max_bytes}B，已优先内联生产代码）
- **完整补丁文件**: `{patch_rel}`
- **变更文件清单**: {bundle.get("changed_files") or []}
- **未内联的大体积文件（多为单测或大文件，按需 `read_file` 核验）**:
{omitted_block}
```text
{bundle.get("diff_stat") or ""}
{bundle.get("staged_diff_stat") or ""}
```
### 优先内联 Diff（生产代码优先，-U6 上下文，已内联 {used_bytes}B）
```diff
{chr(10).join(inlined_texts) or "(empty diff)"}
```{extra_ctx_block}"""

        return f"""### 变更文件与统计（Diff 体积 {bundle['patch_bytes']}B 超过内联阈值 {inline_diff_max_bytes}B，已分层落盘防窗口膨胀）
- **完整补丁文件**: `{patch_rel}`（请按需分段 `read_file` 或直读重点修改函数体）
- **变更文件清单**: {bundle.get("changed_files") or []}
```text
{bundle.get("diff_stat") or ""}
{bundle.get("staged_diff_stat") or ""}
```{extra_ctx_block}"""


    _reviewer_noise_guard = (
        "- **定向读取防窗口膨胀与防双重读**：优先基于内联 Diff、上方「生产变更函数完整上下文」与「生产变更调用的同仓关键依赖契约」；**对标注 `COMPLETE` 已完整内联的新文件、已预注入完整函数体及已内联被调依赖契约的代码，严禁再次 `read_file` 重读**；"
        "**对上方已完整内联 Diff 的文件严禁执行无界整文件 `read_file`**，"
        "仅在上下文不足需核验外部调用方或未展示的外围逻辑时按精确局部行号范围 `read_file(StartLine, EndLine)` 读取；"
        "探索未知长度或 >300 行较大文件时优先使用 `quick_outline` / `read_slices`（可用时）定位符号与行号，"
        "再执行有界 `read_file(StartLine, EndLine)` 仅读取变更涉及的函数或类完整上下文，**严禁对大文件（>800 行）逐段整文件通读**；\n"
        "- **信息收集与深度推理严格两段式（硬限 <= 1 轮并行补读，严禁二次深思考）**：变更文件清单、Diff 快照、生产改动函数完整上下文、同仓关键依赖契约与 Phase 3.5 门禁状态均已前置注入，"
        "**严禁重复执行 `git status`、`git branch`、`git log`、`ls` 或已通过/并行运行中的门禁命令，严禁对同一文件反复 `read_file` 两遍，非必要严禁通读完整测试文件正文**；"
        "若已有内联上下文足够判断，**0 补读直接推理输出 JSON**；若确需核验缺失的外部调用方/契约，**在 Call #1 极短思考内一次性并行发出全部 `read_file`（严禁在 Call #1 展开深度推理后再追加第 2 轮 `read_file` 触发二次重想）**，"
        "收到 Call #1 结果后**必须直接收敛输出评审 JSON（`finish`）**，将 R1 评审耗时压至 `<200s` 以保全 Work Agent `270s` TTL；\n"
        "- **复用本地门禁结果**：上方已提供 Phase 3.5 本地门禁已通过/并行运行中的命令、耗时与日志路径，"
        "**非有充分怀疑严禁重复执行已通过的全量测试/校验命令**（含并行运行中的全量门禁，必要时仅查日志或跑最小定向单点验证）；\n"
        "- **高信噪比输出收敛（0-Token 报告渲染，压降高价输出 Token）**：**`markdown_report` 请留空 `\"\"`（或不传），由 0-Token Gatekeeper 根据 `summary` 与 `p0_issues`/`p1_issues`/`p2_issues` 确定性渲染完整评审报告**；"
        "`summary` 严格控制在 1–2 句（≤160 字），**严禁逐文件/逐行复述已通过代码、严禁大段抄录原 Diff/源码块或重复展开问题数组**。"
    )

    _p2_string_format_note = (
        "`p2_issues` 必须为纯字符串数组（如 `\"file.py:42 — 建议...\"`，严禁返回对象），"
        "且仅收录需要修改代码的可行动改进建议；经核验属合理必要适配、无需修改的说明仅写入 `markdown_report`。"
    )
    _p01_object_format_note = (
        "`p0_issues` / `p1_issues` 必须提供 `location`（`file:line`）、`title`、`evidence` 与 `fix_criteria` 4 字段对象"
        "（或完整含证据字符串）；" + _p2_string_format_note
    )

    def _format_static_audit_block(static_issues: list[dict] | None) -> str:
        if not static_issues:
            return ""
        s_lines = [
            f"  - [{it.get('severity', 'P1')}] `{it.get('location', '')}` — {it.get('title', '')} ({it.get('rule', '')}; 修复标准: {it.get('fix_criteria', '')})"
            for it in static_issues
        ]
        return (
            "\n- **Phase 3.5 0-Token 静态 AST 门禁已确证问题（引擎会自动合并入评审报告，你无需重复检索这些行，严禁对这些已确证 P1 项重复上报、擅自升格为 P0 或给出与之矛盾的修复建议；请聚焦逻辑/并发/状态机/业务语义与 AC 缺漏）**:\n"
            + "\n".join(s_lines)
        )

    def _build_standards_tail(
        round_num: int,
        is_recheck: bool,
        prev_blocking: list[str],
        inc_diff: str,
        p2_recheck_items: list[str] | None = None,
        gate_summary: str = "",
        static_issues: list[dict] | None = None,
    ) -> str:
        gate_block = f"- **本轮本地门禁（Round {round_num}）**: {gate_summary}\n" if (is_recheck and gate_summary) else ""
        static_block = _format_static_audit_block(static_issues) if (not is_recheck) else ""
        if p2_recheck_items:
            p2_bullets = "\n".join(f"  - P2-{i}: {item}" for i, item in enumerate(p2_recheck_items, start=1))
            return f"""---
### 复审任务指令（Standards 轴 · Round {round_num} · P2 顺手修复严格范围锁定）
本轮为 **P2 顺手修复续跑双轴复审**，严格遵守 **P2 严格范围锁定**：
- **本轮用户选修的 P2 项（必核验）**:
{p2_bullets}
{gate_block}- **本轮增量 Diff（r{round_num - 1} -> r{round_num}）**:
```diff
{inc_diff}
```
要求：
1. 核心核验：① 上述选修 P2 项是否已彻底修复（若未修复或敷衍绕过，**标记为 P1 打回**）；② 本次 P2 改动是否引入新的 P0/P1 规范或逻辑回归（直读被修改函数完整上下文）。
2. **严格范围锁定**：严禁对未改动的老代码或用户未选修的其余 P2 项开新 P1，严禁发散新的主观 P2 建议。
3. **返回格式约束**：{_p01_object_format_note}
{_reviewer_noise_guard}
4. 返回 JSON（`axis="standards"`）。"""
        if not is_recheck:
            return f"""---
### 评审任务指令（Standards 轴 · 代码规范与工程质量）
你是全新独立上下文的 **Standards 轴代码审查员**（严禁修改业务代码），负责第 {round_num} 轮评审：{static_block}
1. 基于上述已前置注入的静态规范、变更文件清单、净变更 Diff 与 Phase 3.5 已通过门禁结果直接审查代码；**严禁重复执行 `git status` / `git branch` / `git log` / `ls` 或已通过门禁命令**；**将所有必需的只读源码核验合并在单轮内并行批量发出**（目标 `<200s` 保全 Work Agent `270s` TTL）；**对存在复杂逻辑/并发/资源生命周期的改动块，务必有界读取所在完整函数体/类上下文**，绝不仅凭孤立几行 Diff 下结论。
{_reviewer_noise_guard}
2. 重点排查：违反仓库文档规范、逻辑 Bug、安全漏洞（注入/越权/密钥泄露）、数据损坏、并发竞态、破坏性接口变更，以及下述启发式基线（跳过已由 linter/formatter 强制检查的纯格式项）：
{STANDARDS_SMELL_BASELINE}
3. **证据门槛与返回格式（强制）**：{_p01_object_format_note} 缺乏实证的主观风格/命名建议一律归入 `p2_issues`。
4. 返回 JSON（`axis="standards"`）。"""
        return f"""---
### 复审任务指令（Standards 轴 · Round {round_num} · Scope Lock）
本轮为增量复审，严格遵守 **Scope Lock（复审范围锁定）**：
- **上一轮未清零阻断项**:
{chr(10).join(f'  - {x}' for x in prev_blocking) or '  - 无'}
{gate_block}- **本轮增量 Diff（r{round_num - 1} -> r{round_num}）**:
```diff
{inc_diff}
```
要求：
1. 逐条核验上一轮 `[Standards]` 阻断项是否彻底修复，并直读被修改函数的最新完整上下文检查是否引入新回归。
2. **禁止对未改动的老代码新开主观 P1**；仅当上一轮问题未彻底修复或本轮修复引入新缺陷时才报 P0/P1。
3. **返回格式约束**：{_p01_object_format_note}
{_reviewer_noise_guard}
4. 返回 JSON（`axis="standards"`）。"""


    def _build_recheck_cold_prefix(
        bundle: dict,
        patch_rel: str,
        gate_summary_text: str,
    ) -> str:
        plan_summary = _build_compact_plan_summary(static_plan_text, plan_path, max_chars=3000)

        stat_parts = [
            s for s in (bundle.get("diff_stat") or "", bundle.get("staged_diff_stat") or "") if s.strip()
        ]
        stat_block = "\n".join(stat_parts) if stat_parts else (bundle.get("status") or "(clean)")

        recheck_req_block = (
            f"\n\n## [Layer 1 · Static] 原始用户需求摘要（Spec 权威真相源）\n{compact_req_excerpt}"
            if (compact_req_excerpt and not p2_fix_mode)
            else ""
        )
        return f"""{_cold_context_header()}## [Layer 1 · Static] 仓库编码规范与工程基线（紧凑摘要；完整文件按需有界 `read_file`）
{compact_standards_excerpt}{recheck_req_block}

## [Layer 1 · Static] 精简规划 / AC 摘要（`{plan_path}`）
{plan_summary}

## [Layer 2 · Round Context · Recheck Lightweight] 复审轻量化上下文快照
- **实施交接文档**: `{impl_handoff_rel}`
- **实施摘要**: {impl_res.get("summary", "")}
- **本地门禁**: {gate_summary_text}
- **变更文件清单**: {bundle.get("changed_files") or []}
- **完整基线补丁路径**: `{patch_rel}`（仅按需查单段，严禁整文件通读）
```text
{stat_block}
```"""


    def _build_spec_tail(
        round_num: int,
        is_recheck: bool,
        prev_blocking: list[str],
        inc_diff: str,
        oop_files: list[str],
        p2_recheck_items: list[str] | None = None,
        gate_summary: str = "",
        dedup_from_turn1: bool = False,
        same_session_turn2: bool = False,
    ) -> str:
        oop_line = f"- **自动检出越界改动文件（不在 Plan 清单中）**: {oop_files}" if oop_files else "- **越界改动检查**: 无明显越界文件"
        gate_block = f"- **本轮本地门禁（Round {round_num}）**: {gate_summary}\n" if (is_recheck and gate_summary) else ""
        turn1_dedup_note = "- **增量 Diff 与待核验清单（去重）**: 本轮增量 Diff 与待核验清单已在 Turn 1 上文完整提供，此处不重复注入，请直接复用上文内容执行 Spec 轴独立核验。"
        turn2_reuse_note = (
            "\n- **同会话 Turn 2 复用约束**: 直接复用 Turn 1 已核验的源码上下文与 Phase 3.5 门禁/git 状态，"
            "严禁重复执行 `git status` / `git branch` 或重读 Turn 1 已完整读取的文件"
            "（仅对 Turn 1 未读过或 Spec 轴需额外核验的特定行号范围做有界读取）。"
            if same_session_turn2
            else ""
        )
        if p2_recheck_items:
            if dedup_from_turn1:
                recheck_body = f"{gate_block}{turn1_dedup_note}"
            else:
                p2_bullets = "\n".join(f"  - P2-{i}: {item}" for i, item in enumerate(p2_recheck_items, start=1))
                recheck_body = f"""- **本轮用户选修的 P2 项（必核验）**:
{p2_bullets}
{gate_block}- **本轮增量 Diff（r{round_num - 1} -> r{round_num}）**:
```diff
{inc_diff}
```"""
            return f"""---
### 复审任务指令（Spec 轴 · Round {round_num} · P2 顺手修复严格范围锁定）
本轮为 **P2 顺手修复续跑双轴复审**（**严禁被 Standards 轴掩盖**），严格遵守 **P2 严格范围锁定**：
{oop_line}{turn2_reuse_note}
{recheck_body}
要求：
1. 核心核验：① 上述选修 P2 项是否彻底按要求落实（若未修复或敷衍绕过，**标记为 P1 打回**）；② 本次 P2 改动是否破坏既有 `AC-*` 或引入范围蔓延。
2. **严格范围锁定**：严禁对未改动的老代码或用户未选修的其余 P2 项开新 P1，严禁发散新的主观 P2 建议。
3. **返回格式约束**：{_p01_object_format_note}
{_reviewer_noise_guard}
4. 返回 JSON（`axis="spec"`）。"""
        if not is_recheck:
            return f"""---
### 评审任务指令（Spec 轴 · 需求与规划规格对齐）
你是独立视角的 **Spec 轴代码审查员**（严禁修改业务代码，**绝不被 Standards 轴结论掩盖或干扰**），负责第 {round_num} 轮评审：
{oop_line}{turn2_reuse_note}
1. 逐条对照上方「原始用户需求」（如已提供）、`01-plan-handoff.md` 与全部 `AC-*` 验收标准及实际代码改动（必要时有界读取核验关键函数行为），核查：
   (a) 缺失或仅部分实现的原始需求 / 规划 / AC；
   (b) 公开方法签名、参数名（含位置/关键字参数）、返回类型、常量名或错误码与原始用户需求不符（严禁因规划摘要缩写而放行签名偏差）；
   (c) 未经规划要求的范围蔓延（scope creep）；
   (d) 表面实现但行为逻辑、边界条件或接口契约与需求/规划不符的缺陷。
{_reviewer_noise_guard}
2. **证据门槛与返回格式（强制）**：每条 `p0_issues` / `p1_issues` 必须引用对应 `AC-*`/规划条目并提供 `location`、`title`、`evidence`、`fix_criteria` 4 字段对象（或完整含证据字符串）；{_p2_string_format_note} 说明微调类归入 `p2_issues`。
3. 返回 JSON（`axis="spec"`）；`markdown_report` 留空 `""`（由 0-Token Gatekeeper 渲染），全部 AC 达成时 `summary` 1 句话收口，缺失或偏离项直接写入 `p0_issues`/`p1_issues`。"""
        if dedup_from_turn1:
            recheck_body = f"{gate_block}{turn1_dedup_note}"
        else:
            recheck_body = f"""- **上一轮未清零阻断项**:
{chr(10).join(f'  - {x}' for x in prev_blocking) or '  - 无'}
{gate_block}- **本轮增量 Diff（r{round_num - 1} -> r{round_num}）**:
```diff
{inc_diff}
```"""
        return f"""---
### 复审任务指令（Spec 轴 · Round {round_num} · Scope Lock）
本轮为增量复审（**严禁被 Standards 轴掩盖**），严格遵守 **Scope Lock（复审范围锁定）**：
{oop_line}{turn2_reuse_note}
{recheck_body}
要求：
1. 逐条核验上一轮 `[Spec]` 阻断项与对应 AC 是否彻底达成，并检查本轮修复是否破坏既有 AC 或引入范围蔓延。
2. **禁止对未改动的老代码新开主观 P1**。
3. **返回格式约束**：{_p01_object_format_note}
{_reviewer_noise_guard}
4. 返回 JSON（`axis="spec"`）。"""


    def _build_p2_combined_tail(
        round_num: int,
        inc_diff: str,
        oop_files: list[str],
        p2_recheck_items: list[str],
        gate_summary: str = "",
    ) -> str:
        oop_line = f"- **自动检出越界改动文件（不在 Plan 清单中）**: {oop_files}" if oop_files else "- **越界改动检查**: 无明显越界文件"
        gate_block = f"- **本轮本地门禁（Round {round_num}）**: {gate_summary}\n" if gate_summary else ""
        p2_bullets = "\n".join(f"  - P2-{i}: {item}" for i, item in enumerate(p2_recheck_items, start=1))
        return f"""---
### 复审任务指令（单 Turn 独立双轴合并复审 · Standards 轴 + Spec 轴 · Round {round_num} · P2 顺手修复严格范围锁定）
本轮为 **P2 顺手修复续跑轻量单 Turn 双轴合并复审**，请在本回合内分别独立完成 **Standards 轴** 与 **Spec 轴** 两份核验并写入各自顶层字段（`standards` 与 `spec`），**严禁两轴互相掩盖**，严格遵守 **P2 严格范围锁定**：
{oop_line}
- **本轮用户选修的 P2 项（必核验）**:
{p2_bullets}
{gate_block}- **本轮增量 Diff（r{round_num - 1} -> r{round_num}）**:
```diff
{inc_diff}
```
要求：
1. **Standards 轴（写入 `standards`，`axis="standards"`）**：独立核验 ① 上述选修 P2 项是否已彻底修复（若未修复或敷衍绕过，**标记为 P1 打回**）；② 本次 P2 改动是否引入新的 P0/P1 规范或逻辑回归（直读被修改函数完整上下文）。
2. **Spec 轴（写入 `spec`，`axis="spec"`）**：独立核验 ① 上述选修 P2 项是否彻底按要求落实（若未修复或敷衍绕过，**标记为 P1 打回**）；② 本次 P2 改动是否破坏既有 `AC-*` 或引入范围蔓延。
3. **严格范围锁定**：严禁对未改动的老代码或用户未选修的其余 P2 项开新 P1，严禁发散新的主观 P2 建议。
4. **证据门槛与返回格式约束**：两轴各自的 {_p01_object_format_note}
{_reviewer_noise_guard}
5. 返回 JSON（顶层必填 `standards` 与 `spec` 两个独立对象，分别设 `axis="standards"` 与 `axis="spec"`）。"""


    def _build_r1_combined_tail(
        round_num: int,
        oop_files: list[str],
        static_issues: list[dict] | None = None,
    ) -> str:
        oop_line = f"- **自动检出越界改动文件（不在 Plan 清单中）**: {oop_files}" if oop_files else "- **越界改动检查**: 无明显越界文件"
        static_block = _format_static_audit_block(static_issues)
        return f"""---
### 评审任务指令（单 Turn 独立双轴合并评审 · Standards 轴 + Spec 轴 · Round {round_num}）
本轮为 **Tier {tier} 轻载荷首轮单 Turn 双轴合并评审**，请在本回合内分别独立完成 **Standards 轴** 与 **Spec 轴** 两份核验并写入各自顶层字段（`standards` 与 `spec`），**严禁两轴互相掩盖**：
{oop_line}{static_block}
要求：
1. **Standards 轴（写入 `standards`，`axis="standards"`）**：重点排查违反仓库文档规范、逻辑 Bug、安全漏洞、数据损坏、并发竞态、破坏性接口变更及下述启发式基线（跳过已由 linter/formatter 强制检查的纯格式项）：
{STANDARDS_SMELL_BASELINE}
2. **Spec 轴（写入 `spec`，`axis="spec"`）**：同时对照上方「原始用户需求」（如已提供）与 `Plan Handoff` 中的 `AC-*`，逐项核验完成度、公开方法签名/参数名/返回类型对齐（严禁因规划缩写漏审签名偏差）、越界改动与遗漏测试。
3. **证据门槛与返回格式约束**：两轴各自的 {_p01_object_format_note}
{_reviewer_noise_guard}
4. 返回 JSON（顶层必填 `standards` 与 `spec` 两个独立对象，分别设 `axis="standards"` 与 `axis="spec"`）。"""


    def _build_r2_recheck_combined_tail(
        round_num: int,
        prev_blocking_all: list[str],
        inc_diff: str,
        oop_files: list[str],
        gate_summary: str = "",
        warm_reuse: bool = False,
    ) -> str:
        oop_line = f"- **自动检出越界改动文件（不在 Plan 清单中）**: {oop_files}" if oop_files else "- **越界改动检查**: 无明显越界文件"
        gate_block = f"- **本轮本地门禁（Round {round_num}）**: {gate_summary}\n" if gate_summary else ""
        prev_items = "\n".join(f"  - {item}" for item in prev_blocking_all) if prev_blocking_all else "  - （无上一轮阻断项记录）"
        mode_intro = (
            "本轮在既有热会话中执行 **单会话单 Turn 独立双轴合并复审**（直接复用上轮已读上下文，严禁重读未改动完整文件；下方为真实按文件增量 Diff，行号与当前源码严格对应）。"
            if warm_reuse
            else "本轮因双轴既有 Reviewer 会话均已冷过期且本轮生产净增量较小，已自动收敛为 **单会话单 Turn 双轴合并复审**。"
        )
        return f"""---
### 复审任务指令（单 Turn 独立双轴合并复审 · Standards 轴 + Spec 轴 · Round {round_num} · Scope Lock）
{mode_intro}请在本回合内分别独立完成 **Standards 轴** 与 **Spec 轴** 两份核验并写入各自顶层字段（`standards` 与 `spec`），**严禁两轴互相掩盖**，严格遵守 **Scope Lock**：
{oop_line}
- **上一轮待核验阻断项清单（必逐条核验）**:
{prev_items}
{gate_block}- **本轮增量 Diff（r{round_num - 1} -> r{round_num}）**:
```diff
{inc_diff}
```
要求：
1. **Standards 轴（写入 `standards`，`axis="standards"`）**：独立核验 ① 上一轮阻断项是否已彻底修复（未修复继续打回）；② 本轮修复增量是否引入新的 P0/P1 规范或逻辑回归（仅在增量 Diff 视野不足时按精确行号有界补读被修改函数）。
2. **Spec 轴（写入 `spec`，`axis="spec"`）**：独立核验 ① 上一轮阻断项与对应 `AC-*` 是否彻底达成；② 本轮修复是否破坏既有 `AC-*` 或引入范围蔓延。
3. **Scope Lock 约束**：禁止对未改动的老代码新开主观 P1，仅围绕上一轮阻断项闭环与本轮修复引入的新回归给出证据结论。
4. **证据门槛与返回格式约束**：两轴各自的 {_p01_object_format_note}
{_reviewer_noise_guard}
5. 返回 JSON（顶层必填 `standards` 与 `spec` 两个独立对象，分别设 `axis="standards"` 与 `axis="spec"`）。"""


    def _build_lean_defect_tail(
        round_num: int,
        is_recheck: bool,
        prev_blocking: list[str],
        inc_diff: str,
        oop_files: list[str],
        p2_recheck_items: list[str] | None = None,
        static_issues: list[dict] | None = None,
        gate_summary: str = "",
    ) -> str:
        oop_line = f"- **自动检出越界改动文件（不在 Plan 清单中）**: {oop_files}" if oop_files else "- **越界改动检查**: 无越界文件"
        gate_block = f"- **本轮本地门禁（Round {round_num}）**: {gate_summary}\n" if (is_recheck and gate_summary) else ""
        static_block = ""
        if static_issues:
            s_lines = [
                f"  - [{it.get('severity', 'P1')}] `{it.get('location', '')}` — {it.get('title', '')} ({it.get('rule', '')})"
                for it in static_issues
            ]
            static_block = (
                "\n- **Phase 3.5 0-Token 静态 AST 门禁已确证问题（引擎会自动合并入评审报告，你无需重复检索这些行，严禁对这些已确证 P1 项重复上报或擅自升格为 P0；请聚焦逻辑/并发/状态机/业务语义与 AC 缺漏）**:\n"
                + "\n".join(s_lines)
            )
        p2_rule = (
            "4. **P2 策略**: 允许收录少量高价值可行动 `p2_issues`（纯字符串数组）。"
            if collect_p2
            else "4. **极简输出（严禁 P2 噪音）**: `p2_issues` 一律返回空数组 `[]`，不收集命名/注释/风格建议；**当 `passed=true` 时 `summary` 限 1 句话（≤80 字），严禁复述通过代码或抄写 AC 列表**。"
        )
        if p2_recheck_items:
            p2_bullets = "\n".join(f"  - P2-{i}: {item}" for i, item in enumerate(p2_recheck_items, start=1))
            return f"""---
### 精简复审指令（Lean Defect-First · Round {round_num} · P2 范围锁定）
{oop_line}{static_block}
- **本轮选修 P2 项**:
{p2_bullets}
{gate_block}- **本轮增量 Diff**:
```diff
{inc_diff}
```
要求：
1. 仅核验上述选修 P2 是否彻底修复（未修复报 P1）及是否引入新 P0/P1 回归或破坏 AC；严禁对未改动老代码开新 P1。
2. 每条 `p0_issues` / `p1_issues` 必须提供 `location`（`file:line`）、`title`、`evidence`、`fix_criteria`。
3. {_reviewer_noise_guard}
{p2_rule}
5. 返回极简 JSON（`passed`, `p0_issues`, `p1_issues`, `p2_issues`, `summary`）。"""
        if is_recheck:
            prev_items = "\n".join(f"  - {item}" for item in prev_blocking) if prev_blocking else "  - 无"
            return f"""---
### 精简增量复审指令（Lean Defect-First · Round {round_num} · Scope Lock）
{oop_line}{static_block}
- **上一轮待核验阻断项**:
{prev_items}
{gate_block}- **本轮增量 Diff（r{round_num - 1} -> r{round_num}）**:
```diff
{inc_diff}
```
要求：
1. 逐条核验上一轮阻断项是否彻底修复，并检查本次增量修复是否引入新 P0/P1 回归或破坏既有 AC；**严禁对未改动老代码新开主观 P1**。
2. 每条 `p0_issues` / `p1_issues` 必须提供 `location`（`file:line`）、`title`、`evidence`、`fix_criteria`。
3. {_reviewer_noise_guard}
{p2_rule}
5. 返回极简 JSON（`passed`, `p0_issues`, `p1_issues`, `p2_issues`, `summary`）。"""
        return f"""---
### 精简缺陷猎手评审指令（Lean Defect-First · 单 Turn 合并 Standards + Spec · Round {round_num}）
你是独立上下文的高信噪比代码评审员（严禁改代码）。请单回合内合并核验 **工程规范/正确性（Standards）** 与 **需求/AC 对齐（Spec）**，仅拦截真正会导致故障、安全/并发竞态、严重违反仓库硬规范或 AC 缺失/越界的 **P0/P1 阻断项**：
{oop_line}{static_block}
要求：
1. **重点猎杀**：逻辑 Bug、并发竞态/锁序死锁/TOCTOU、安全漏洞/密钥泄露、错误处理静默吞异常、破坏性兼容变更、公开方法签名/参数名/返回类型与原始用户需求偏差、核心 AC 缺失或偏离、越界污染无关文件。
2. **证据门槛**：每条 `p0_issues` / `p1_issues` 必须提供精确 `location`（`file:line`）、`title`、`evidence` 与 `fix_criteria`。
3. {_reviewer_noise_guard}
{p2_rule}
5. 返回极简 JSON（`passed`, `p0_issues`, `p1_issues`, `p2_issues`, `summary`）。"""


    pending_veto_recheck_notes: list[str] = []
    for round_num in ([] if closeout_only else range(start_round, loop_end_round + 1)):
        # Save round diff patch & per-file source snapshot deterministically
        diffs_dir = task_dir / "diffs"
        diffs_dir.mkdir(parents=True, exist_ok=True)
        patch_file = diffs_dir / f"r{round_num}.patch"
        curr_patch_text = diff_bundle.get("full_patch") or ""
        patch_file.write_text(curr_patch_text + "\n", encoding="utf-8")
        curr_file_snapshot = _capture_round_file_snapshot(workspace_root, diff_bundle.get("changed_files") or [])
        _save_round_file_snapshot(diffs_dir / f"r{round_num}.snapshot.json", round_num, curr_file_snapshot)
        patch_rel = str(patch_file.relative_to(workspace_root))
        if patch_rel not in state["artifacts"].setdefault("diffs", []):
            state["artifacts"]["diffs"].append(patch_rel)

        has_prod_changes_in_round = any(_is_prod_code_path(p) for p in (diff_bundle.get("changed_files") or []))
        prev_blocking_for_guard = (
            [*(final_review.get("p0_issues") or []), *(final_review.get("p1_issues") or [])]
            if (final_review and not (p2_fix_mode and round_num == start_round))
            else []
        )
        protected_test_paths: set[str] = set()
        for b_item in prev_blocking_for_guard:
            b_loc = _parse_issue_location(str(b_item))
            if b_loc and _is_test_path(b_loc[0]):
                protected_test_paths.add(_normalize_rel_path(b_loc[0]))
        allow_test_summary_now = (
            bool(gate_res.get("passed"))
            and (active_full_gate_task is None)
            and (not gate_res.get("static_issues"))
            and (not skip_impl)
            and (not p2_fix_mode)
            and profile != "quality"
            and has_prod_changes_in_round
        )
        diff_block = _build_diff_context_block(
            diff_bundle,
            patch_rel,
            gate_passed=bool(gate_res.get("passed")),
            allow_test_summary=allow_test_summary_now,
            protected_test_paths=protected_test_paths,
        )
        gate_summary = _format_local_gate_summary(gate_res)

        # Frozen Static Shared Prefix (Layer 1 + Layer 2)
        rev_hdr = _cold_context_header()
        review_original_req_block = (
            f"\n\n## [Layer 1 · Static] 原始用户需求（Spec 权威真相源；严禁因规划摘要缩写而漏审用户显式指定的公开签名、参数名、返回类型或硬性约束）\n{original_req_excerpt}"
            if (original_req_excerpt and not inline_plan_used and not p2_fix_mode)
            else ""
        )
        shared_static_prefix = f"""{rev_hdr}## [Layer 1 · Static] 仓库编码规范与工程基线（已内联核心规范摘要，禁止重复通读已内联文件或整文件通读超长上下文文档）
{standards_excerpt}{review_original_req_block}

## [Layer 1 · Static] 技术规划文档（`{plan_path}`）
{static_plan_text}

## [Layer 2 · Round Context] 实施摘要与净变更快照
- **实施交接文档**: `{impl_handoff_rel}`
- **实施摘要**: {impl_res.get("summary", "")}
- **本地门禁**: {gate_summary}

{diff_block}"""
        # Spec axis prefix keeps the exact Layer 1 heading structure for byte parity when standards fit compact budget.
        spec_static_prefix = f"""{rev_hdr}## [Layer 1 · Static] 仓库编码规范与工程基线（已内联核心规范摘要，禁止重复通读已内联文件或整文件通读超长上下文文档）
{compact_standards_excerpt}{review_original_req_block}

## [Layer 1 · Static] 技术规划文档（`{plan_path}`）
{static_plan_text}

## [Layer 2 · Round Context] 实施摘要与净变更快照
- **实施交接文档**: `{impl_handoff_rel}`
- **实施摘要**: {impl_res.get("summary", "")}
- **本地门禁**: {gate_summary}

{diff_block}"""

        curr_changed_files = set(diff_bundle.get("changed_files") or [])
        is_first_loop_round = round_num == start_round
        is_p2_first_recheck = p2_fix_mode and is_first_loop_round
        inc_diff, inc_diff_raw_bytes = (
            _compute_incremental_patch_with_bytes(
                prev_patch_text,
                curr_patch_text,
                prev_snapshot=prev_file_snapshot,
                curr_snapshot=curr_file_snapshot,
                prev_round=prev_snapshot_round or (round_num - 1),
                curr_round=round_num,
                ws=workspace_root,
            )
            if (round_num >= 2 and (prev_patch_text or prev_file_snapshot is not None))
            else ("", 0)
        )
        prev_blocking_all = [*(final_review.get("p0_issues") or []), *(final_review.get("p1_issues") or [])] if (final_review and not is_p2_first_recheck) else []
        if pending_veto_recheck_notes:
            prev_blocking_all = [*prev_blocking_all, *pending_veto_recheck_notes]
            pending_veto_recheck_notes = []
        oop_files = gate_res.get("out_of_plan_files") or []

        is_recheck_round = (not is_first_loop_round) or p2_fix_mode
        has_real_inc_diff = bool(inc_diff.strip()) and inc_diff.strip() != _NO_INCREMENTAL_DIFF_MARKER
        use_recheck_cold_prefix = is_recheck_round and has_real_inc_diff
        active_cold_prefix = (
            _build_recheck_cold_prefix(diff_bundle, patch_rel, gate_summary)
            if use_recheck_cold_prefix
            else shared_static_prefix
        )
        spec_active_cold_prefix = (
            active_cold_prefix
            if use_recheck_cold_prefix
            else spec_static_prefix
        )

        # Decide Review Architecture on first loop round by measured payload tokens + patch bytes + tier
        if is_first_loop_round:
            payload_tokens = _est_tokens(active_cold_prefix)
            cumulative_patch_bytes = int(diff_bundle.get("patch_bytes") or 0)
            routing_patch_bytes = (
                inc_diff_raw_bytes
                if use_recheck_cold_prefix
                else cumulative_patch_bytes
            )
            p2_rev_model = models.get("p2_reviewer") or models.get("reviewer") or "Gemini Neon (Medium)"
            explicit_overrides = _extract_model_overrides(args)
            has_explicit_p2_rev_override = bool(explicit_overrides.get("p2_reviewer")) or (
                (not models.get("p2_reviewer")) and bool(explicit_overrides.get("reviewer"))
            )
            if p2_fix_mode and profile != "economy" and not has_explicit_p2_rev_override:
                p2_rev_chosen, p2_rev_info = _select_warm_same_family_model(
                    model_last_active_at,
                    p2_rev_model,
                    cross_session_prefix_cache_ttl_seconds,
                    max_effort_rank=3,
                    allow_upgrade=(not slim_agent_runtime["enabled"]),
                )
                if p2_rev_info.get("reused") and not p2_rev_info.get("same_as_default"):
                    p2_rev_model = p2_rev_chosen
                    _record_warm_prefix_reuse("p2_reviewer", "Phase 4 p2_reviewer", p2_rev_info)
            single_rev_model = p2_rev_model if p2_fix_mode else models["reviewer"]
            std_rev_model = p2_rev_model if p2_fix_mode else models["standards_reviewer"]
            spec_rev_model = p2_rev_model if p2_fix_mode else models["spec_reviewer"]
            changed_file_count = len(curr_changed_files)
            prod_changed_files = [p for p in curr_changed_files if _is_prod_code_path(p)]
            prod_changed_file_count = len(prod_changed_files)
            inc_prod_bytes = (
                _compute_prod_incremental_bytes(
                    prev_patch_text,
                    curr_patch_text,
                    prev_snapshot=prev_file_snapshot,
                    curr_snapshot=curr_file_snapshot,
                    prev_round=prev_snapshot_round or (round_num - 1),
                    curr_round=round_num,
                    ws=workspace_root,
                )
                if use_recheck_cold_prefix
                else 0
            )
            prod_patch_bytes = (
                inc_prod_bytes
                if use_recheck_cold_prefix
                else len(_extract_prod_patch_text(curr_patch_text, exclude_docs=True).encode("utf-8"))
            )
            multi_file_dual = (
                (not p2_fix_mode)
                and is_first_loop_round
                and prod_changed_file_count >= dual_session_min_files
                and prod_patch_bytes >= dual_session_min_files_prod_patch_bytes
            )
            effective_prod_max_bytes = min(p2_single_turn_prod_max_bytes, p2_single_turn_max_bytes)
            p2_combined_size_ok = (
                p2_single_turn_max_bytes > 0
                and (
                    inc_diff_raw_bytes <= p2_single_turn_max_bytes
                    or inc_prod_bytes <= effective_prod_max_bytes
                )
            )
            use_p2_single_turn_combined = (
                p2_fix_mode
                and is_p2_first_recheck
                and (not force_dual_session_review)
                and tier != "L"
                and payload_tokens <= single_session_review_max_tokens
                and has_real_inc_diff
                and p2_combined_size_ok
            )
            raw_patch_exceeds_cap = (
                dual_session_raw_patch_bytes > 0
                and routing_patch_bytes > dual_session_raw_patch_bytes
                and prod_patch_bytes >= max(0, dual_session_raw_min_prod_patch_bytes)
            )
            prod_patch_exceeds_dual = (
                dual_session_patch_bytes > 0
                and prod_patch_bytes > dual_session_patch_bytes
            )
            use_r1_tier_s_single_turn_combined = (
                tier == "S"
                and r1_single_turn_max_bytes > 0
                and 0 < routing_patch_bytes <= r1_single_turn_max_bytes
                and prod_changed_file_count <= r1_single_turn_max_prod_files
                and payload_tokens <= single_session_review_max_tokens
            )
            use_r1_tier_m_single_turn_combined = (
                tier == "M"
                and profile != "quality"
                and r1_tier_m_single_turn_max_prod_bytes > 0
                and routing_patch_bytes > 0
                and (not raw_patch_exceeds_cap)
                and prod_patch_bytes <= r1_tier_m_single_turn_max_prod_bytes
                and prod_changed_file_count <= r1_tier_m_single_turn_max_prod_files
                and payload_tokens <= min(r1_tier_m_single_turn_max_payload_tokens, single_session_review_max_tokens)
            )
            use_r1_single_turn_combined = (
                (not p2_fix_mode)
                and is_first_loop_round
                and (not force_dual_session_review)
                and (not multi_file_dual)
                and (use_r1_tier_s_single_turn_combined or use_r1_tier_m_single_turn_combined)
            )
            lean_route_mode = ""
            lean_route_reason = ""
            lean_escalate_model = ""
            lean_applied_escalation = ""
            if is_lean_profile:
                lean_route_mode, lean_route_reason, lean_escalate_model = _decide_lean_review_mode(
                    tier=tier,
                    lean_review_policy=lean_review_policy,
                    skip_impl=skip_impl,
                    p2_fix_mode=p2_fix_mode,
                    force_dual_session_review=force_dual_session_review,
                    gate_res=gate_res,
                    oop_files=oop_files,
                    prod_changed_file_count=prod_changed_file_count,
                    prod_patch_bytes=prod_patch_bytes,
                    inc_prod_bytes=inc_prod_bytes,
                    selected_p2_count=len(selected_p2_items),
                    requirement=requirement,
                    diff_bundle=diff_bundle,
                    max_prod_files=lean_skip_review_max_prod_files,
                    max_prod_bytes=lean_skip_review_max_prod_bytes,
                    lean_dual_patch_bytes=lean_dual_session_patch_bytes,
                )
                if lean_escalate_model:
                    has_single_rev_override = (
                        has_explicit_p2_rev_override
                        if p2_fix_mode
                        else bool(explicit_overrides.get("reviewer"))
                    )
                    has_std_rev_override = (
                        has_explicit_p2_rev_override
                        if p2_fix_mode
                        else bool(explicit_overrides.get("standards_reviewer"))
                    )
                    has_spec_rev_override = (
                        has_explicit_p2_rev_override
                        if p2_fix_mode
                        else bool(explicit_overrides.get("spec_reviewer"))
                    )
                    if (not has_single_rev_override) and _is_stronger_model(lean_escalate_model, single_rev_model):
                        single_rev_model = lean_escalate_model
                        lean_applied_escalation = lean_escalate_model
                    if (not has_std_rev_override) and _is_stronger_model(lean_escalate_model, std_rev_model):
                        std_rev_model = lean_escalate_model
                        lean_applied_escalation = lean_escalate_model
                    if (not has_spec_rev_override) and _is_stronger_model(lean_escalate_model, spec_rev_model):
                        spec_rev_model = lean_escalate_model
                        lean_applied_escalation = lean_escalate_model

            use_gate_only_skip_review = is_lean_profile and lean_route_mode == "gate-only-skip-review"
            use_lean_single_turn_defect = is_lean_profile and lean_route_mode == "single-session-lean-defect"
            use_single_turn_combined = (not use_gate_only_skip_review) and (not use_lean_single_turn_defect) and (use_p2_single_turn_combined or use_r1_single_turn_combined)
            use_dual_sessions = (
                (not use_gate_only_skip_review)
                and (not use_lean_single_turn_defect)
                and (not use_single_turn_combined)
                and (
                    force_dual_session_review
                    or (tier == "L" and profile == "quality")
                    or payload_tokens > single_session_review_max_tokens
                    or prod_patch_exceeds_dual
                    or raw_patch_exceeds_cap
                    or multi_file_dual
                )
            )
            if use_gate_only_skip_review:
                review_mode = "gate-only-skip-review"
                reviewer_label = "0-token-local-gate"
            elif use_lean_single_turn_defect:
                review_mode = "single-session-lean-defect"
                single_reviewer = ManagedSession(
                    role_base=f"Lean Defect Reviewer ({single_rev_model})",
                    type_name=_resolve_agent_type("reviewer"),
                    model=single_rev_model,
                    ttl_seconds=cache_ttl_seconds,
                    watermark_tokens=context_watermark_tokens,
                    display_model=single_rev_model,
                    ttl_tiered=cache_ttl_tiered,
                    on_turn_complete=_on_model_turn_complete,
                    resolve_type_name=lambda: _resolve_agent_type("reviewer"),
                    on_agent_fallback=_trigger_slim_agent_fallback,
                )
                reviewer_label = single_rev_model
            elif use_dual_sessions:
                review_mode = "dual-session-parallel"
                standards_reviewer = ManagedSession(
                    role_base=f"Standards Reviewer ({std_rev_model})",
                    type_name=_resolve_agent_type("reviewer"),
                    model=std_rev_model,
                    ttl_seconds=cache_ttl_seconds,
                    watermark_tokens=context_watermark_tokens,
                    display_model=std_rev_model,
                    ttl_tiered=cache_ttl_tiered,
                    on_turn_complete=_on_model_turn_complete,
                    resolve_type_name=lambda: _resolve_agent_type("reviewer"),
                    on_agent_fallback=_trigger_slim_agent_fallback,
                )
                spec_reviewer = ManagedSession(
                    role_base=f"Spec Reviewer ({spec_rev_model})",
                    type_name=_resolve_agent_type("reviewer"),
                    model=spec_rev_model,
                    ttl_seconds=cache_ttl_seconds,
                    watermark_tokens=context_watermark_tokens,
                    display_model=spec_rev_model,
                    ttl_tiered=cache_ttl_tiered,
                    on_turn_complete=_on_model_turn_complete,
                    resolve_type_name=lambda: _resolve_agent_type("reviewer"),
                    on_agent_fallback=_trigger_slim_agent_fallback,
                )
                reviewer_label = f"Standards={std_rev_model}, Spec={spec_rev_model}"
            elif use_single_turn_combined:
                review_mode = "single-session-single-turn-combined"
                single_reviewer = ManagedSession(
                    role_base=f"Dual-Axis Reviewer ({single_rev_model})",
                    type_name=_resolve_agent_type("reviewer"),
                    model=single_rev_model,
                    ttl_seconds=cache_ttl_seconds,
                    watermark_tokens=context_watermark_tokens,
                    display_model=single_rev_model,
                    ttl_tiered=cache_ttl_tiered,
                    on_turn_complete=_on_model_turn_complete,
                    resolve_type_name=lambda: _resolve_agent_type("reviewer"),
                    on_agent_fallback=_trigger_slim_agent_fallback,
                )
                reviewer_label = single_rev_model
            else:
                review_mode = "single-session-two-turn"
                single_reviewer = ManagedSession(
                    role_base=f"Dual-Axis Reviewer ({single_rev_model})",
                    type_name=_resolve_agent_type("reviewer"),
                    model=single_rev_model,
                    ttl_seconds=cache_ttl_seconds,
                    watermark_tokens=context_watermark_tokens,
                    display_model=single_rev_model,
                    ttl_tiered=cache_ttl_tiered,
                    on_turn_complete=_on_model_turn_complete,
                    resolve_type_name=lambda: _resolve_agent_type("reviewer"),
                    on_agent_fallback=_trigger_slim_agent_fallback,
                )
                reviewer_label = single_rev_model
            review_routing_metrics = {
                "mode": review_mode,
                "total_files": changed_file_count,
                "prod_files": prod_changed_file_count,
                "routing_patch_bytes": routing_patch_bytes,
                "prod_patch_bytes": prod_patch_bytes,
            }
            if lean_route_reason:
                review_routing_metrics["lean_reason"] = lean_route_reason
            if lean_applied_escalation:
                review_routing_metrics["lean_escalated_model"] = lean_applied_escalation
            if inline_plan_used:
                review_routing_metrics["inline_plan_reason"] = inline_plan_reason
            log(
                f"[Review Routing] payload~{payload_tokens} tokens (threshold={single_session_review_max_tokens}) "
                f"patch_bytes={routing_patch_bytes} (raw_threshold={dual_session_raw_patch_bytes}, raw_min_prod={dual_session_raw_min_prod_patch_bytes}) "
                f"files={changed_file_count} (min_files={dual_session_min_files}) "
                f"prod_files={prod_changed_file_count} prod_patch_bytes={prod_patch_bytes} "
                f"(threshold={dual_session_patch_bytes}, min_prod_patch={dual_session_min_files_prod_patch_bytes}) "
                f"r1_single_turn_max_bytes={r1_single_turn_max_bytes} "
                f"r1_tier_m_single_turn_max_prod_files={r1_tier_m_single_turn_max_prod_files} "
                f"r1_tier_m_single_turn_max_prod_bytes={r1_tier_m_single_turn_max_prod_bytes} "
                f"r1_tier_m_single_turn_max_payload_tokens={r1_tier_m_single_turn_max_payload_tokens} "
                f"r2_warm_single_turn_max_prod_bytes={r2_warm_single_turn_max_prod_bytes} "
                f"p2_single_turn_max_bytes={p2_single_turn_max_bytes} "
                f"p2_single_turn_prod_max_bytes={p2_single_turn_prod_max_bytes} "
                f"inc_prod_bytes={inc_prod_bytes} "
                f"tier={tier} -> mode={review_mode}"
                + (f" lean_reason={lean_route_reason}" if lean_route_reason else "")
                + (f" lean_escalated={lean_applied_escalation}" if lean_applied_escalation else "")
                + (f" p2_rev={p2_rev_model}" if p2_fix_mode else "")
                + (f" prefix=recheck-light total_patch_bytes={cumulative_patch_bytes}" if use_recheck_cold_prefix else "")
            )

        # Subsequent round Axis Skip Logic: P2 first recheck ALWAYS runs both axes; later bounce-back skips passed axes.
        # Track approved OOP files across rounds so a file already reviewed & approved by Spec in R(k) does not
        # endlessly re-trigger Spec in R(k+1) when no new files or unapproved OOP files were introduced.
        newly_added_files = curr_changed_files - prev_changed_files
        unapproved_oop_files = list(oop_files) if is_first_loop_round else [f for f in oop_files if f not in approved_oop_files]
        effective_oop_files = list(oop_files) if (is_first_loop_round or is_p2_first_recheck) else unapproved_oop_files
        run_standards = is_first_loop_round or (not prev_standards_passed) or bool(newly_added_files)
        run_spec = is_first_loop_round or (not prev_spec_passed) or bool(newly_added_files) or bool(unapproved_oop_files)
        p2_recheck_arg = selected_p2_items if is_p2_first_recheck else None

        # Scheme 1: R2+ single-session routing — if ONLY one axis needs recheck, transition to
        # single-session-two-turn for 0-Token Axis Skip; if BOTH axes need recheck on a small
        # incremental prod patch (non-L, non-quality), keep/converge to warm single-turn combined.
        r2_warm_combined_recheck = False
        if (not is_first_loop_round) and review_mode in ("single-session-single-turn-combined", "single-session-two-turn"):
            r2_inc_prod_bytes_warm = (
                _compute_prod_incremental_bytes(
                    prev_patch_text,
                    curr_patch_text,
                    prev_snapshot=prev_file_snapshot,
                    curr_snapshot=curr_file_snapshot,
                    prev_round=prev_snapshot_round or (round_num - 1),
                    curr_round=round_num,
                    ws=workspace_root,
                )
                if has_real_inc_diff
                else 0
            )
            can_r2_warm_combined = (
                (not p2_fix_mode)
                and run_standards
                and run_spec
                and single_reviewer is not None
                and single_reviewer.matches_schema(COMBINED_DUAL_AXIS_REVIEW_SCHEMA)
                and tier != "L"
                and profile != "quality"
                and (not force_dual_session_review)
                and r2_warm_single_turn_max_prod_bytes > 0
                and has_real_inc_diff
                and 0 < r2_inc_prod_bytes_warm <= r2_warm_single_turn_max_prod_bytes
            )
            if can_r2_warm_combined:
                r2_warm_combined_recheck = True
                prev_mode_label = review_mode
                review_mode = "single-session-single-turn-combined"
                review_routing_metrics["r2_warm_combined"] = True
                review_routing_metrics["mode"] = review_mode
                log(
                    f"[Review Routing] R{round_num} warm single-turn combined recheck "
                    f"(from={prev_mode_label}, inc_prod_bytes={r2_inc_prod_bytes_warm}, "
                    f"max={r2_warm_single_turn_max_prod_bytes})"
                )
            elif review_mode == "single-session-single-turn-combined":
                review_mode = "single-session-two-turn"
                log(
                    f"[Review Routing] R{round_num} transition single-session-single-turn-combined -> "
                    "single-session-two-turn (reuse warm session)"
                )

        # P1-4: Pure test-only incremental R2+ re-review downgrade (0-risk guard: only when EVERY
        # file in inc_diff is a test file, inc_prod_bytes == 0, newly_added_files are test-only,
        # local gate passed, AND all unresolved prev_blocking_all locations are in test files).
        test_only_rev_model = ""
        if (
            (not is_first_loop_round)
            and (not p2_fix_mode)
            and (not is_lean_profile)
            and has_real_inc_diff
            and bool(gate_res.get("passed"))
            and (not bool(_extract_model_overrides(args).get("reviewer")))
            and (not bool(_extract_model_overrides(args).get("standards_reviewer")))
            and (not bool(_extract_model_overrides(args).get("spec_reviewer")))
            and all(_is_test_path(f) for f in newly_added_files)
            and (not unapproved_oop_files)
        ):
            inc_file_paths = _compute_incremental_changed_files(
                prev_patch_text,
                curr_patch_text,
                prev_snapshot=prev_file_snapshot,
                curr_snapshot=curr_file_snapshot,
                ws=workspace_root,
            )
            inc_prod_only_bytes = _compute_prod_incremental_bytes(
                prev_patch_text,
                curr_patch_text,
                prev_snapshot=prev_file_snapshot,
                curr_snapshot=curr_file_snapshot,
                prev_round=prev_snapshot_round or (round_num - 1),
                curr_round=round_num,
                ws=workspace_root,
            )
            prev_blocking_locs = [_parse_issue_location(item) for item in prev_blocking_all]
            all_prev_in_tests = bool(prev_blocking_locs) and all(
                (loc is not None and _is_test_path(loc[0])) for loc in prev_blocking_locs
            )
            if inc_file_paths and inc_prod_only_bytes == 0 and all(_is_test_path(p) for p in inc_file_paths) and all_prev_in_tests:
                cand_test_rev = (
                    "Gemini Neon (Medium)"
                    if (tier == "L" or profile == "quality")
                    else "Gemini Helium (High)"
                )
                base_rev = models.get("standards_reviewer") or models.get("reviewer") or "Gemini Neon (High)"
                if _is_stronger_model(base_rev, cand_test_rev):
                    test_only_rev_model = cand_test_rev
                    log(
                        f"[Review Routing] R{round_num} test-only incremental re-review -> {test_only_rev_model} "
                        f"(inc_test_files={inc_file_paths}, inc_prod_bytes=0, all_prev_blocking_in_tests=True)"
                    )

        # Optimization 2: On R2+, when dual-session-parallel has BOTH axes expired (neither warm-reusable)
        # and the incremental production patch is small, converge to 1 single-turn combined session
        # to avoid paying double ~38k cold-start base tax.
        r2_converged_combined_tail: str | None = None
        if (
            (not is_first_loop_round)
            and (not p2_fix_mode)
            and review_mode == "dual-session-parallel"
            and tier != "L"
            and (not force_dual_session_review)
            and r2_reboot_single_turn_max_prod_bytes > 0
            and run_standards
            and run_spec
            and standards_reviewer is not None
            and spec_reviewer is not None
            and has_real_inc_diff
        ):
            probe_now_ts = time.monotonic()
            probe_inc_tokens = _est_tokens(inc_diff)
            std_warm_ok, _ = standards_reviewer.can_warm_reuse(probe_now_ts, probe_inc_tokens)
            spec_warm_ok, _ = spec_reviewer.can_warm_reuse(probe_now_ts, probe_inc_tokens)
            if (not std_warm_ok) and (not spec_warm_ok):
                r2_inc_prod_bytes = _compute_prod_incremental_bytes(
                    prev_patch_text,
                    curr_patch_text,
                    prev_snapshot=prev_file_snapshot,
                    curr_snapshot=curr_file_snapshot,
                    prev_round=prev_snapshot_round or (round_num - 1),
                    curr_round=round_num,
                    ws=workspace_root,
                )
                if 0 < r2_inc_prod_bytes <= r2_reboot_single_turn_max_prod_bytes:
                    cand_r2_tail = _build_r2_recheck_combined_tail(
                        round_num,
                        prev_blocking_all,
                        inc_diff,
                        oop_files,
                    )
                    if _est_tokens(active_cold_prefix + "\n\n" + cand_r2_tail) <= single_session_review_max_tokens:
                        r2_conv_model = models["standards_reviewer"]
                        review_mode = "single-session-single-turn-combined"
                        if single_reviewer is None:
                            single_reviewer = ManagedSession(
                                role_base=f"Dual-Axis Reviewer ({r2_conv_model})",
                                type_name=_resolve_agent_type("reviewer"),
                                model=r2_conv_model,
                                ttl_seconds=cache_ttl_seconds,
                                watermark_tokens=context_watermark_tokens,
                                display_model=r2_conv_model,
                                ttl_tiered=cache_ttl_tiered,
                                on_turn_complete=_on_model_turn_complete,
                                resolve_type_name=lambda: _resolve_agent_type("reviewer"),
                                on_agent_fallback=_trigger_slim_agent_fallback,
                            )
                        reviewer_label = r2_conv_model
                        r2_converged_combined_tail = cand_r2_tail
                        review_routing_metrics["r2_converged_from"] = "dual-session-parallel"
                        review_routing_metrics["mode"] = review_mode
                        log(
                            f"[Review Routing] R{round_num} converge dual-session-parallel -> "
                            f"single-session-single-turn-combined (both axes expired, "
                            f"inc_prod_bytes={r2_inc_prod_bytes}, model={r2_conv_model})"
                        )

        phase(f"4. Independent Dual-Axis Review ({review_mode} · Round {round_num})")
        state["status"] = "REVIEWING"
        _persist_state(workspace_root, task_id, state)

        if test_only_rev_model:
            recheck_light_prefix = _build_recheck_cold_prefix(diff_bundle, patch_rel, gate_summary)
            t_tr = time.monotonic()
            one_shot_counters["calls"] += 1
            if run_standards and not run_spec:
                tr_tail = _build_standards_tail(round_num, True, prev_blocking_all, inc_diff, gate_summary=gate_summary)
                tr_handle, standards_res = await _await_oneshot_agent(
                    recheck_light_prefix + "\n\n" + tr_tail,
                    schema=AXIS_REVIEW_SCHEMA,
                    role=f"Test-Only Standards Recheck ({test_only_rev_model} · R{round_num})",
                    model=test_only_rev_model,
                    role_kind="reviewer",
                )
                standards_res = dict(standards_res) if isinstance(standards_res, dict) else {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["Test-only recheck invalid payload"], "p2_issues": [], "summary": "Invalid payload"}
                standards_res["axis"] = "standards"
                spec_res = {
                    "axis": "spec",
                    "passed": True,
                    "p0_issues": [],
                    "p1_issues": [],
                    "p2_issues": [],
                    "markdown_report": "上一轮已 PASS，本轮仅改测试文件且无未审批越界文件，增量跳过（0 Token）。",
                    "summary": "Inherited PASS (axis skipped on test-only incremental re-review).",
                }
                log(f"[Axis Skip R{round_num}] Spec axis inherited PASS (0 Token)")
            elif run_spec and not run_standards:
                tr_tail = _build_spec_tail(round_num, True, prev_blocking_all, inc_diff, effective_oop_files, gate_summary=gate_summary)
                tr_handle, spec_res = await _await_oneshot_agent(
                    recheck_light_prefix + "\n\n" + tr_tail,
                    schema=AXIS_REVIEW_SCHEMA,
                    role=f"Test-Only Spec Recheck ({test_only_rev_model} · R{round_num})",
                    model=test_only_rev_model,
                    role_kind="reviewer",
                )
                spec_res = dict(spec_res) if isinstance(spec_res, dict) else {"axis": "spec", "passed": False, "p0_issues": [], "p1_issues": ["Test-only recheck invalid payload"], "p2_issues": [], "summary": "Invalid payload"}
                spec_res["axis"] = "spec"
                standards_res = {
                    "axis": "standards",
                    "passed": True,
                    "p0_issues": [],
                    "p1_issues": [],
                    "p2_issues": [],
                    "markdown_report": "上一轮已 PASS，本轮仅改测试文件，增量跳过（0 Token）。",
                    "summary": "Inherited PASS (axis skipped on test-only incremental re-review).",
                }
                log(f"[Axis Skip R{round_num}] Standards axis inherited PASS (0 Token)")
            else:
                tr_tail = _build_r2_recheck_combined_tail(round_num, prev_blocking_all, inc_diff, effective_oop_files, gate_summary=gate_summary)
                tr_handle, comb_tr = await _await_oneshot_agent(
                    recheck_light_prefix + "\n\n" + tr_tail,
                    schema=COMBINED_DUAL_AXIS_REVIEW_SCHEMA,
                    role=f"Test-Only Dual-Axis Recheck ({test_only_rev_model} · R{round_num})",
                    model=test_only_rev_model,
                    role_kind="reviewer",
                )
                raw_s = comb_tr.get("standards") if isinstance(comb_tr, dict) else None
                raw_p = comb_tr.get("spec") if isinstance(comb_tr, dict) else None
                standards_res = dict(raw_s) if isinstance(raw_s, dict) else {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["Test-only recheck missing standards"], "p2_issues": [], "summary": "Missing standards"}
                standards_res["axis"] = "standards"
                spec_res = dict(raw_p) if isinstance(raw_p, dict) else {"axis": "spec", "passed": False, "p0_issues": [], "p1_issues": ["Test-only recheck missing spec"], "p2_issues": [], "summary": "Missing spec"}
                spec_res["axis"] = "spec"
            _record_model_activity(model_last_active_at, test_only_rev_model)
            _record_session_id(state["sessions"], "reviewer_session_ids", tr_handle, multi=True)
            _record_run_session_id(getattr(tr_handle, "conversation_id", None))
            phase_metrics[f"reviewer_test_only_r{round_num}"] = _format_usage_metrics(
                _read_agent_tokens(tr_handle), time.monotonic() - t_tr, model=test_only_rev_model
            )
        elif review_mode == "gate-only-skip-review":
            # Ensure any background full_verify gate has completed before deterministic approval.
            if active_full_gate_task is not None:
                log(f"[Local Gate R{round_num} Async] awaiting parallel full_verify before gate-only-skip-review...")
                full_res = await active_full_gate_task.await_result()
                active_full_gate_task = None
                for ev in full_res.get("event_logs") or []:
                    log(ev)
                gate_res = _merge_gate_results(gate_res, full_res)
                _update_failed_verify_sigs_from_gate(gate_res)
                impl_handoff_rel = _write_impl_handoff(
                    workspace_root, task_id, round_num, state, impl_res, diff_bundle, gate_res,
                    preserve_suggested_commit=True,
                    preserve_status=bool(gate_res["passed"]),
                )
                if not gate_res["passed"]:
                    # Full gate failed -> VETO skip-review, bounce back to Work Agent and switch to LLM review if code changes.
                    state["status"] = "FIXING"
                    _persist_state(workspace_root, task_id, state)
                    veto_failure_text = "\n\n".join(f"- {f}" for f in gate_res["failures"])
                    veto_timeout_sig = (
                        (curr_patch_text, tuple(fast_verify_cmds), tuple(full_verify_cmds))
                        if gate_res.get("timed_out_commands")
                        else None
                    )
                    phase(f"3.5. Async Full Gate Veto Fix Bounce-Back ({models['implementer']} · R{round_num})")
                    warm_veto_fix, cold_veto_fix = _build_local_gate_fix_prompts(
                        round_num, veto_failure_text, "", diff_bundle
                    )
                    veto_impl_res, _ = await _run_work_turn_tracked(
                        warm_veto_fix,
                        cold_veto_fix,
                        active_impl_schema,
                        f"AsyncGateVetoFix R{round_num}",
                        watermark_override=local_gate_fix_watermark_tokens,
                    )
                    veto_impl_res, veto_diff_bundle, veto_gate_res, veto_impl_rel, _ = await _ensure_local_gate_and_handoff(
                        round_num,
                        veto_impl_res,
                        preserve_suggested_commit=True,
                        allow_parallel_full=False,
                        initial_gate_fails=1,
                        initial_prev_timeout_sig=veto_timeout_sig,
                        allow_adopt_updated_cmds=True,
                        handoff_round_if_changed=(round_num + 1 if round_num < loop_end_round else round_num),
                        baseline_patch_for_round=curr_patch_text,
                    )
                    impl_res = veto_impl_res
                    diff_bundle = veto_diff_bundle
                    gate_res = veto_gate_res
                    impl_handoff_rel = veto_impl_rel
                    if not gate_res["passed"]:
                        final_review = _deterministic_gatekeeper_merge(
                            ws=workspace_root,
                            tid=task_id,
                            round_num=round_num,
                            max_rounds_val=round_num,
                            state=state,
                            standards_res={
                                "axis": "standards",
                                "passed": False,
                                "p0_issues": list(gate_res.get("failures") or ["Async full_verify gate failed"]),
                                "p1_issues": [],
                                "p2_issues": [],
                                "markdown_report": "并行全量门禁失败，拒绝免审放行。",
                                "summary": "VETOED by full_verify gate.",
                            },
                            spec_res={
                                "axis": "spec",
                                "passed": True,
                                "p0_issues": [],
                                "p1_issues": [],
                                "p2_issues": [],
                                "markdown_report": "已由全量门禁拦截。",
                                "summary": "Halted by full_verify gate.",
                            },
                            reviewer_label="0-token-local-gate",
                            review_mode="gate-only-skip-review",
                            inherit_prev_p2=False,
                        )
                        log(f"[Escalated] Task {task_id} vetoed before gate-only-skip-review at Round {round_num}.")
                        break
            executed_cmds = [str(cr.get("command") or "") for cr in (gate_res.get("cmd_results") or [])]
            gate_note = (
                f"Lean 档门禁直通（{lean_route_reason or 'gate_pass'}，0 LLM Review Token）："
                f"已通过 {len(executed_cmds)} 条本地测试校验，0 静态 AST 规范违规，0 越界文件，未命中高危并发/安全信号。"
            )
            standards_res = {
                "axis": "standards",
                "passed": True,
                "p0_issues": [],
                "p1_issues": [],
                "p2_issues": [],
                "markdown_report": gate_note,
                "summary": "PASS (0-Token Local Gate + Static AST clean).",
            }
            spec_res = {
                "axis": "spec",
                "passed": True,
                "p0_issues": [],
                "p1_issues": [],
                "p2_issues": [],
                "markdown_report": "免审直通：已验证全部本地测试与改动范围边界。",
                "summary": "PASS (0-Token gate-only-skip-review).",
            }
            log(f"[Lean Gate Skip Review R{round_num}] 0 LLM Review Token ({lean_route_reason}, cmds={len(executed_cmds)})")
        elif review_mode == "single-session-lean-defect":
            assert single_reviewer is not None
            lean_tail = _build_lean_defect_tail(
                round_num,
                not is_first_loop_round,
                prev_blocking_all,
                inc_diff,
                oop_files,
                p2_recheck_items=p2_recheck_arg,
                static_issues=gate_res.get("static_issues") if gate_res.get("static_audit_collect") else None,
                gate_summary=gate_summary,
            )
            lean_warm = lean_tail if not is_first_loop_round else (active_cold_prefix + "\n\n" + lean_tail)
            lean_cold = active_cold_prefix + "\n\n" + lean_tail
            lean_res, _ = await single_reviewer.run_turn(
                lean_warm,
                lean_cold,
                LEAN_DEFECT_REVIEW_SCHEMA,
                f"Lean Defect Review R{round_num}",
            )
            lean_p0 = list(lean_res.get("p0_issues") or []) if isinstance(lean_res, dict) else []
            lean_p1 = list(lean_res.get("p1_issues") or []) if isinstance(lean_res, dict) else []
            lean_p2 = (
                list(lean_res.get("p2_issues") or [])
                if (isinstance(lean_res, dict) and collect_p2)
                else []
            )
            lean_summary = str((lean_res or {}).get("summary") or "").strip() if isinstance(lean_res, dict) else ""
            lean_passed = bool((lean_res or {}).get("passed", len(lean_p0) == 0 and len(lean_p1) == 0)) if isinstance(lean_res, dict) else False
            standards_res = {
                "axis": "standards",
                "passed": lean_passed,
                "p0_issues": lean_p0,
                "p1_issues": lean_p1,
                "p2_issues": lean_p2,
                "markdown_report": lean_summary or ("无阻断项，合并快审通过。" if lean_passed else "详见下方 P0/P1 清单。"),
                "summary": lean_summary or ("PASS" if lean_passed else "CHANGES_REQUESTED"),
            }
            spec_res = {
                "axis": "spec",
                "passed": lean_passed,
                "p0_issues": [],
                "p1_issues": [],
                "p2_issues": [],
                "markdown_report": "已合并至 Lean Defect-First 单回合双轴评审。",
                "summary": "Merged into Lean Defect-First review.",
            }
        elif review_mode == "single-session-single-turn-combined":
            assert single_reviewer is not None
            if r2_warm_combined_recheck:
                # Warm session receives append-only incremental tail (carrying gate_summary);
                # cold_prompt is used only if TTL/watermark triggers a clean checkpoint reboot.
                combined_warm = _build_r2_recheck_combined_tail(
                    round_num,
                    prev_blocking_all,
                    inc_diff,
                    effective_oop_files,
                    gate_summary=gate_summary,
                    warm_reuse=True,
                )
                combined_cold = active_cold_prefix + "\n\n" + _build_r2_recheck_combined_tail(
                    round_num,
                    prev_blocking_all,
                    inc_diff,
                    effective_oop_files,
                    gate_summary="",
                    warm_reuse=False,
                )
            else:
                # active_cold_prefix already carries the full gate_summary; omit duplicate gate_block in tail.
                if p2_fix_mode:
                    combined_tail = _build_p2_combined_tail(
                        round_num,
                        inc_diff,
                        oop_files,
                        selected_p2_items,
                    )
                elif r2_converged_combined_tail is not None:
                    combined_tail = r2_converged_combined_tail
                else:
                    combined_tail = _build_r1_combined_tail(
                        round_num,
                        effective_oop_files,
                        static_issues=gate_res.get("static_issues") if gate_res.get("static_audit_collect") else None,
                    )
                combined_warm = active_cold_prefix + "\n\n" + combined_tail
                combined_cold = combined_warm
            combined_res, _ = await single_reviewer.run_turn(
                combined_warm,
                combined_cold,
                COMBINED_DUAL_AXIS_REVIEW_SCHEMA,
                f"Combined Dual-Axis R{round_num}",
            )
            raw_std = combined_res.get("standards") if isinstance(combined_res, dict) else None
            raw_spec = combined_res.get("spec") if isinstance(combined_res, dict) else None
            missing_std_msg = "Combined review missing standards object"
            missing_spec_msg = "Combined review missing spec object"
            standards_res = (
                dict(raw_std)
                if isinstance(raw_std, dict)
                else {
                    "axis": "standards",
                    "passed": False,
                    "p0_issues": [missing_std_msg] if blocking_policy == "P0" else [],
                    "p1_issues": [] if blocking_policy == "P0" else [missing_std_msg],
                    "p2_issues": [],
                    "markdown_report": "",
                    "summary": "Missing standards payload",
                }
            )
            standards_res["axis"] = "standards"
            spec_res = (
                dict(raw_spec)
                if isinstance(raw_spec, dict)
                else {
                    "axis": "spec",
                    "passed": False,
                    "p0_issues": [missing_spec_msg] if blocking_policy == "P0" else [],
                    "p1_issues": [] if blocking_policy == "P0" else [missing_spec_msg],
                    "p2_issues": [],
                    "markdown_report": "",
                    "summary": "Missing spec payload",
                }
            )
            spec_res["axis"] = "spec"
        elif review_mode == "single-session-two-turn":
            assert single_reviewer is not None
            if run_standards:
                std_tail = _build_standards_tail(
                    round_num,
                    not is_first_loop_round,
                    prev_blocking_all,
                    inc_diff,
                    p2_recheck_items=p2_recheck_arg,
                    gate_summary=gate_summary,
                    static_issues=gate_res.get("static_issues") if (is_first_loop_round and gate_res.get("static_audit_collect")) else None,
                )
                std_warm = std_tail if not is_first_loop_round else (active_cold_prefix + "\n\n" + std_tail)
                std_cold = active_cold_prefix + "\n\n" + std_tail
                standards_res, _ = await single_reviewer.run_turn(std_warm, std_cold, AXIS_REVIEW_SCHEMA, f"Standards R{round_num}")
            else:
                standards_res = {
                    "axis": "standards",
                    "passed": True,
                    "p0_issues": [],
                    "p1_issues": [],
                    "p2_issues": [],
                    "markdown_report": "上一轮已 PASS，本轮未新增文件，增量跳过（0 Token）。",
                    "summary": "Inherited PASS (axis skipped on incremental re-review).",
                }
                log(f"[Axis Skip R{round_num}] Standards axis inherited PASS (0 Token)")

            if run_spec:
                can_dedup_turn2 = bool(
                    run_standards
                    and single_reviewer.handle is not None
                    and ((not is_first_loop_round) or bool(p2_recheck_arg))
                )
                is_same_session_turn2 = bool(run_standards and single_reviewer.handle is not None)
                spec_warm = _build_spec_tail(
                    round_num,
                    not is_first_loop_round,
                    prev_blocking_all,
                    inc_diff,
                    effective_oop_files,
                    p2_recheck_items=p2_recheck_arg,
                    gate_summary=gate_summary,
                    dedup_from_turn1=can_dedup_turn2,
                    same_session_turn2=is_same_session_turn2,
                )
                spec_cold = active_cold_prefix + "\n\n" + _build_spec_tail(
                    round_num,
                    not is_first_loop_round,
                    prev_blocking_all,
                    inc_diff,
                    effective_oop_files,
                    p2_recheck_items=p2_recheck_arg,
                    gate_summary=gate_summary,
                    dedup_from_turn1=False,
                    same_session_turn2=False,
                )
                # In single-session mode, Turn 2 reuses Turn 1's warmed prefix cache (~90% hit)
                # with a relaxed same-round watermark to avoid idle=0s cold restarts.
                turn2_watermark = (
                    max(context_watermark_tokens, same_round_turn2_watermark_tokens)
                    if (run_standards and single_reviewer.handle is not None)
                    else None
                )
                spec_res, _ = await single_reviewer.run_turn(
                    spec_warm,
                    spec_cold,
                    AXIS_REVIEW_SCHEMA,
                    f"Spec R{round_num}",
                    watermark_override=turn2_watermark,
                )
            else:
                spec_res = {
                    "axis": "spec",
                    "passed": True,
                    "p0_issues": [],
                    "p1_issues": [],
                    "p2_issues": [],
                    "markdown_report": "上一轮已 PASS，本轮无越界或新增文件，增量跳过（0 Token）。",
                    "summary": "Inherited PASS (axis skipped on incremental re-review).",
                }
                log(f"[Axis Skip R{round_num}] Spec axis inherited PASS (0 Token)")
        else:
            assert standards_reviewer is not None and spec_reviewer is not None

            async def _run_std_axis() -> dict:
                if not run_standards:
                    log(f"[Axis Skip R{round_num}] Standards axis inherited PASS (0 Token)")
                    return {
                        "axis": "standards",
                        "passed": True,
                        "p0_issues": [],
                        "p1_issues": [],
                        "p2_issues": [],
                        "markdown_report": "上一轮已 PASS，本轮未新增文件，增量跳过（0 Token）。",
                        "summary": "Inherited PASS (axis skipped on incremental re-review).",
                    }
                std_tail = _build_standards_tail(
                    round_num,
                    not is_first_loop_round,
                    prev_blocking_all,
                    inc_diff,
                    p2_recheck_items=p2_recheck_arg,
                    gate_summary=gate_summary,
                    static_issues=gate_res.get("static_issues") if (is_first_loop_round and gate_res.get("static_audit_collect")) else None,
                )
                std_warm = std_tail if not is_first_loop_round else (active_cold_prefix + "\n\n" + std_tail)
                std_cold = active_cold_prefix + "\n\n" + std_tail
                res, _ = await standards_reviewer.run_turn(std_warm, std_cold, AXIS_REVIEW_SCHEMA, f"Standards R{round_num}")
                return res

            async def _run_spec_axis() -> dict:
                if not run_spec:
                    log(f"[Axis Skip R{round_num}] Spec axis inherited PASS (0 Token)")
                    return {
                        "axis": "spec",
                        "passed": True,
                        "p0_issues": [],
                        "p1_issues": [],
                        "p2_issues": [],
                        "markdown_report": "上一轮已 PASS，本轮无越界或新增文件，增量跳过（0 Token）。",
                        "summary": "Inherited PASS (axis skipped on incremental re-review).",
                    }
                spec_tail = _build_spec_tail(round_num, not is_first_loop_round, prev_blocking_all, inc_diff, effective_oop_files, p2_recheck_items=p2_recheck_arg, gate_summary=gate_summary)
                spec_warm = spec_tail if not is_first_loop_round else (spec_active_cold_prefix + "\n\n" + spec_tail)
                spec_cold = spec_active_cold_prefix + "\n\n" + spec_tail
                res, _ = await spec_reviewer.run_turn(spec_warm, spec_cold, AXIS_REVIEW_SCHEMA, f"Spec R{round_num}")
                return res

            standards_res, spec_res = await parallel(
                [_run_std_axis, _run_spec_axis],
                lambda fn: fn(),
            )

        # Merge Phase 3.5 0-Token static AST findings collected in audit_collect mode (e.g. skip_impl=True)
        if gate_res.get("static_audit_collect") and gate_res.get("static_issues"):
            _merge_static_issues_into_axis(standards_res, gate_res.get("static_issues"))

        # 0-Token Deterministic Gatekeeper Merge & State Persistence
        final_review = _deterministic_gatekeeper_merge(
            ws=workspace_root,
            tid=task_id,
            round_num=round_num,
            max_rounds_val=loop_end_round,
            state=state,
            standards_res=standards_res,
            spec_res=spec_res,
            reviewer_label=reviewer_label,
            review_mode=review_mode,
            inherit_prev_p2=(round_num >= 2 and not p2_fix_mode and collect_p2),
        )
        prev_patch_text = curr_patch_text
        prev_file_snapshot = curr_file_snapshot
        prev_snapshot_round = round_num
        prev_changed_files = curr_changed_files
        prev_standards_passed = final_review["standards_passed"]
        prev_spec_passed = final_review["spec_passed"]
        if prev_spec_passed and oop_files:
            approved_oop_files.update(oop_files)

        p0_count = final_review["p0_count"]
        p1_count = final_review["p1_count"]
        p2_count = final_review["p2_count"]
        blocking_count = final_review["blocking_count"]
        verdict = final_review["verdict"]

        log(
            f"[Gatekeeper 0-Token R{round_num}] verdict={verdict} p0={p0_count} "
            f"(standards={final_review['standards_p0_count']}, spec={final_review['spec_p0_count']}) "
            f"p1={p1_count} (standards={final_review['standards_p1_count']}, spec={final_review['spec_p1_count']}) "
            f"p2={p2_count} -> {final_review['review_path']}"
        )
        _obs_emit(
            "review_verdict",
            round_num=round_num,
            data={
                "verdict": verdict,
                "mode": review_mode,
                "p0": p0_count,
                "p1": p1_count,
                "p2": p2_count,
                "standards_p0": final_review["standards_p0_count"],
                "standards_p1": final_review["standards_p1_count"],
                "spec_p0": final_review["spec_p0_count"],
                "spec_p1": final_review["spec_p1_count"],
            },
        )
        _obs_notify(
            "review_verdict",
            f"AGY PDD 评审结论 R{round_num}: {verdict}",
            f"任务 {task_id} ({review_mode})：P0={p0_count}, P1={p1_count}, P2={p2_count}",
            status=verdict,
            payload={"task_id": task_id, "round": round_num, "verdict": verdict, "p0": p0_count, "p1": p1_count, "p2": p2_count},
        )

        if verdict == "APPROVED" and blocking_count == 0:
            if active_full_gate_task is not None:
                log(f"[Local Gate R{round_num} Async] awaiting parallel full_verify before APPROVED...")
                full_res = await active_full_gate_task.await_result()
                active_full_gate_task = None
                for ev in full_res.get("event_logs") or []:
                    log(ev)
                gate_res = _merge_gate_results(gate_res, full_res)
                _update_failed_verify_sigs_from_gate(gate_res)
                impl_handoff_rel = _write_impl_handoff(
                    workspace_root, task_id, round_num, state, impl_res, diff_bundle, gate_res,
                    preserve_suggested_commit=True,
                    preserve_status=bool(gate_res["passed"]),
                )
                if gate_res["passed"]:
                    log(f"[Local Gate R{round_num} Async] PASS (overlapped with Phase 4 Review)")
                else:
                    async_known_map = state.get("known_env_gate_failures") if isinstance(state.get("known_env_gate_failures"), dict) else {}
                    async_env_eval = (
                        _evaluate_known_env_gate_failures(gate_res, async_known_map)
                        if enable_local_gate_env_blocker_memory
                        else {"env_only": False, "matched_sigs": []}
                    )
                    if enable_local_gate_env_blocker_memory and async_env_eval["env_only"]:
                        gate_res["env_blocker_only"] = True
                        gate_res["env_blocker_summary"] = "；".join(
                            dict.fromkeys(
                                str((async_known_map.get(s) or {}).get("root_cause") or "").strip()
                                for s in async_env_eval["matched_sigs"]
                                if str((async_known_map.get(s) or {}).get("root_cause") or "").strip()
                            )
                        )[:600]
                        gate_res.setdefault("warnings", []).append(
                            f"Async full_verify matched {len(async_env_eval['matched_sigs'])} known host env blocker(s); 0 new regressions."
                        )
                        impl_handoff_rel = _write_impl_handoff(
                            workspace_root, task_id, round_num, state, impl_res, diff_bundle, gate_res,
                            preserve_suggested_commit=True,
                            preserve_status=True,
                        )
                        log(
                            f"[Local Gate R{round_num} Async] KNOWN_ENV_BLOCKER "
                            f"(0 new regressions; matched {len(async_env_eval['matched_sigs'])} known fingerprint(s)) -> allowing APPROVED"
                        )
                    else:
                        log(
                            f"[Local Gate R{round_num} Async] VETO APPROVED -> "
                            f"{len(gate_res['failures'])} full_verify failure(s); bouncing back to Work Agent"
                        )
                        state["status"] = "FIXING"
                        _persist_state(workspace_root, task_id, state)
                        veto_failure_text = "\n\n".join(f"- {f}" for f in gate_res["failures"])
                        veto_timeout_sig = (
                            (curr_patch_text, tuple(fast_verify_cmds), tuple(full_verify_cmds))
                            if gate_res.get("timed_out_commands")
                            else None
                        )
                        phase(f"3.5. Async Full Gate Veto Fix Bounce-Back ({models['implementer']} · R{round_num})")
                        warm_veto_fix, cold_veto_fix = _build_local_gate_fix_prompts(
                            round_num,
                            veto_failure_text,
                            "",
                            diff_bundle,
                            prev_impl_summary=str(impl_res.get("summary") or ""),
                        )
                        veto_impl_res, _ = await _run_work_turn_tracked(
                            warm_veto_fix,
                            cold_veto_fix,
                            active_impl_schema,
                            f"AsyncGateVetoFix R{round_num}",
                            watermark_override=local_gate_fix_watermark_tokens,
                        )
                        veto_impl_res, veto_diff_bundle, veto_gate_res, veto_impl_rel, _ = await _ensure_local_gate_and_handoff(
                            round_num,
                            veto_impl_res,
                            preserve_suggested_commit=True,
                            allow_parallel_full=False,
                            initial_gate_fails=1,
                            initial_prev_timeout_sig=veto_timeout_sig,
                            allow_adopt_updated_cmds=True,
                            handoff_round_if_changed=(round_num + 1 if round_num < loop_end_round else round_num),
                            baseline_patch_for_round=curr_patch_text,
                        )
                        impl_res = veto_impl_res
                        diff_bundle = veto_diff_bundle
                        gate_res = veto_gate_res
                        impl_handoff_rel = veto_impl_rel
                        new_patch_after_veto = diff_bundle.get("full_patch") or ""
                        if (gate_res["passed"] or gate_res.get("env_blocker_only")) and new_patch_after_veto == curr_patch_text:
                            state["status"] = "APPROVED"
                            _persist_state(workspace_root, task_id, state)
                            reason_tag = "full_verify PASS" if gate_res["passed"] else "verified host env_blocker_only"
                            log(f"[Local Gate R{round_num} Async] VETO RESOLVED (no code diff change; {reason_tag}) -> APPROVED")
                            log(f"[Done] Task {task_id} APPROVED with 0 blocking issues at Round {round_num} (optional P2={p2_count}).")
                            break
                        if (gate_res["passed"] or gate_res.get("env_blocker_only")) and round_num < loop_end_round:
                            prev_standards_passed = False
                            prev_spec_passed = False
                            pending_veto_recheck_notes = [
                                f"[LocalGate] Round {round_num} 并行全量门禁 VETO 失败后，Work Agent 已修改代码并完成全量校验（新交接：`{impl_handoff_rel}`）；请重点核验本次增量修复是否符合规范且未破坏既有 AC。"
                            ]
                            log(f"[Local Gate R{round_num} Async] VETO fixed with code diff -> continuing to Round {round_num + 1} incremental re-review")
                            continue
                        final_review = dict(final_review)
                        final_review["verdict"] = "ESCALATED"
                        final_review["blocking_count"] = max(1, len(gate_res.get("failures") or []))
                        state["status"] = "ESCALATED"
                        state["last_review"] = final_review
                        _persist_state(workspace_root, task_id, state)
                        log(
                            f"[Escalated] Task {task_id} vetoed by parallel full_verify at Round {round_num} "
                            f"(gate_passed={gate_res['passed']})."
                        )
                        break

            log(f"[Done] Task {task_id} APPROVED with 0 blocking issues at Round {round_num} (optional P2={p2_count}).")
            break

        async_gate_failures_block = ""
        folded_async_timeout_sig: tuple[str, tuple[str, ...], tuple[str, ...]] | None = None
        if active_full_gate_task is not None:
            if active_full_gate_task.is_done():
                full_res = active_full_gate_task.wait_sync(0.0) or {}
                active_full_gate_task = None
                for ev in full_res.get("event_logs") or []:
                    log(ev)
                gate_res = _merge_gate_results(gate_res, full_res)
                _update_failed_verify_sigs_from_gate(gate_res)
                if round_num >= loop_end_round:
                    impl_handoff_rel = _write_impl_handoff(
                        workspace_root, task_id, round_num, state, impl_res, diff_bundle, gate_res,
                        preserve_suggested_commit=True,
                        preserve_status=True,
                    )
                if not gate_res["passed"]:
                    log(f"[Local Gate R{round_num} Async] FAIL detected during Review -> folding into Phase 5 Fix")
                    if full_res.get("timed_out_commands"):
                        folded_async_timeout_sig = (curr_patch_text, tuple(fast_verify_cmds), tuple(full_verify_cmds))
                    async_gate_failures_block = (
                        "\n- **并行全量门禁同步检出失败项（请在本轮一并修复；若确系命令环境缺陷或全量套件正常耗时超单命令超时需等价拆包，务必在 `updated_full_verify_commands` 中返回修正后的完整命令列表，勿仅口头说明）**：\n"
                        + "\n".join(f"  - {f}" for f in (full_res.get("failures") or []))
                    )
            else:
                log(
                    f"[Local Gate R{round_num} Async] cancelling in-flight full_verify "
                    "(Review requested changes -> freeing workspace & preserving Work Agent TTL)"
                )
                active_full_gate_task.cancel()
                active_full_gate_task = None

        if round_num >= loop_end_round:
            log(
                f"[Escalated] Task {task_id} still has {p0_count} P0 and {p1_count} P1 issue(s) "
                f"after {round_num} rounds."
            )
            break

        # Phase 5: Bounce-Back Fix with TTL+Watermark Guard & Persistent P0 Surgeon Escalation
        next_round = round_num + 1
        p0_issues = final_review["p0_issues"]
        p1_issues = final_review["p1_issues"]
        curr_p0_keys = {re.sub(r"\s+", " ", x).lower() for x in p0_issues}
        repeated_p0 = bool(prev_p0_keys and curr_p0_keys.intersection(prev_p0_keys))
        prev_p0_keys = curr_p0_keys

        state["status"] = "FIXING"
        _persist_state(workspace_root, task_id, state)

        surgeon_block = ""
        if (round_num - start_round + 1) >= 2 and (repeated_p0 or p0_count > 0):
            surgeon_exec_model = models["surgeon"]
            phase(f"5a. Surgeon Escalation for Persistent P0 ({surgeon_exec_model} · Round {next_round})")
            sibling_guard_p0 = _format_sibling_surgeon_guard(diff_bundle)
            surgeon_prompt = f"""{_cold_context_header()}你是短上下文外科手术专家（不替换主 Work Agent 缓存，只产出精确根因与最小补丁方案）。

## 规划关键约束
{static_plan_text[:6000]}{sibling_guard_p0}

## 持续未清零的 P0 问题
{chr(10).join(f'- {x}' for x in p0_issues)}

## 当前增量变更
```diff
{inc_diff or curr_patch_text[:8000]}
```
请直接读取相关 1-3 个核心文件，输出 `root_cause`、`target_files` 和可一步到位的 `fix_steps`。"""
            t_sg2 = time.monotonic()
            one_shot_counters["calls"] += 1
            s_handle, s_res = await _await_oneshot_agent(
                surgeon_prompt,
                schema=SURGEON_SCHEMA,
                role=f"Surgeon ({surgeon_exec_model})",
                model=surgeon_exec_model,
                role_kind="reviewer",
            )
            _record_model_activity(model_last_active_at, surgeon_exec_model)
            _record_session_id(state["sessions"], "surgeon_session_ids", s_handle, multi=True)
            _record_run_session_id(getattr(s_handle, "conversation_id", None))
            phase_metrics[f"surgeon_p0_r{next_round}"] = _format_usage_metrics(
                _read_agent_tokens(s_handle), time.monotonic() - t_sg2, model=surgeon_exec_model
            )
            surgeon_block = (
                f"\n\n### 外科手术诊断方案（来自 {surgeon_exec_model}）\n"
                f"- **根因**: {s_res['root_cause']}\n"
                f"- **目标文件**: {s_res['target_files']}\n"
                + "\n".join(f"- 修复步骤: {step}" for step in s_res["fix_steps"])
            )

        phase(f"5. Blocking Fix Bounce-Back ({models['implementer']} · Round {next_round})")
        p0_bullets = "\n".join(f"- [P0] {item}" for item in p0_issues) or "- 无"
        p1_bullets = "\n".join(f"- [P1] {item}" for item in p1_issues) or "- 无"

        active_full_verify_note = (
            (
                f"\n- **当前最新生效全量门禁命令（`full_verify_commands`）**: {full_verify_cmds}"
                + (
                    "（本轮含并行全量门禁失败折叠项：若确系命令环境缺陷或全量套件超时需等价拆包，务必在 `updated_full_verify_commands` 中返回修正后的完整命令列表，禁止回填已失败黑名单命令）"
                    if async_gate_failures_block
                    else "（禁止将其改回初始规划中的旧命令；常规修复回合无需返回 `updated_full_verify_commands`）"
                )
            )
            if full_verify_cmds
            else ""
        )
        # Append-Only Warm Fix Prompt (NEVER re-dump full plan/impl docs into warm Work Agent!)
        warm_fix_prompt = f"""独立双轴 Code Review（Round {round_num}）发现 {blocking_count} 项必修复阻断问题（报告：`{final_review['review_path']}`），请在本会话直接增量修复（**无需重读全量 Plan 或上一轮 Impl Handoff**）：

- **P0 阻断性问题**：
{p0_bullets}
- **P1 重要问题**{"（门禁必修复）" if blocking_policy != "P0" else "（当前 P0-only 策略可选）"}：
{p1_bullets}{async_gate_failures_block}{surgeon_block}{active_full_verify_note}

要求：
1. 逐条彻底修复全部必修复项，单文件多处改动合并为一次 `edit_file(Edits=[...])`，跨文件改动同轮并行 `edit_file`，校验合并为**单条复合 `run_command`**（`&&`/`;`），**同会话严禁重读已读未变更文件**（P2 暂不改动，留待收尾后汇报用户；若新增并发/线程测试须放入集成测试并用 `threading.Barrier`/`Event` 同步且防死锁自终止，严禁在快速单元测试中使用 `time.sleep`）。
2. {_render_verify_instruction_fix()}（若确认失败严格属于与本次改动无关的宿主机缺失环境/只读挂载/外部服务阻塞且严禁弱化断言，可在可选字段 `env_blockers` 中说明，由独立 Surgeon 核验。）
3. 返回 JSON（{f'`round={next_round}`、`tests_passed`、`summary` ≤120 字概括修复要点，**`impl_markdown` 留空 `""` 由引擎基于 Git Diff 与门禁日志 0-Token 自动渲染**' if compact_impl_handoff else f'`round={next_round}`、`tests_passed`、`impl_markdown` 逐条列出修复证据、`summary`'}），并顺手在可选字段 `suggested_commit` 中给出中文 Conventional Commit 建议（{"**必须合并概括整个任务：前序核心改动 + 本轮 P2 修复**，禁止仅描述本轮 P2 局部补丁；" if p2_fix_mode else ""}`commit_type`、`scope`、`subject` ≤72 字符、`body`；禁止带 `AI-Coding`/`AI-Agent`/`AI-Model` 标签）。"""

        p2_commit_reboot_block = f"\n\n{prev_commit_context_block}" if (p2_fix_mode and prev_commit_context_block) else ""
        fix_target_issues = list(p0_issues) + (list(p1_issues) if blocking_policy != "P0" else [])
        cold_issue_excerpts = _extract_issue_source_excerpts(workspace_root, fix_target_issues)
        cold_excerpt_block = (
            f"\n\n## 待修复阻断问题源码摘录（0-Token 预注入 ±40 行；严禁对已预注入文件执行无界整文件 `read_file`，仅在确需追踪调用方/外部定义时按精确行号区间或 `read_slices` 读取）\n{cold_issue_excerpts}"
            if cold_issue_excerpts
            else ""
        )
        # Compact Checkpoint Reboot Prompt (only used if Work Agent cache TTL expired or context > watermark)
        cold_fix_prompt = f"""{p2_work_static_prefix if p2_fix_mode else work_cold_fix_static_prefix}{p2_commit_reboot_block}

## 当前仓库净变更概览（Checkpoint Clean Reboot）
{diff_bundle.get("diff_stat") or diff_bundle.get("status")}{cold_excerpt_block}

---
{warm_fix_prompt}"""

        fix_wm_override = (
            localized_fix_watermark_tokens
            if (0 < len(fix_target_issues) <= 4 and _is_localized_p2_batch(fix_target_issues))
            else None
        )
        impl_res, _ = await _run_work_turn_tracked(
            warm_fix_prompt,
            cold_fix_prompt,
            active_impl_schema,
            f"Fix R{next_round}",
            watermark_override=fix_wm_override,
        )
        impl_res, diff_bundle, gate_res, impl_handoff_rel, active_full_gate_task = await _ensure_local_gate_and_handoff(
            next_round,
            impl_res,
            preserve_suggested_commit=bool(p2_fix_mode),
            allow_adopt_updated_cmds=bool(async_gate_failures_block),
            initial_prev_timeout_sig=folded_async_timeout_sig,
        )

    final_review = final_review or {
        "verdict": str(state.get("status") or ""),
        "p0_count": 0,
        "p1_count": 0,
        "p2_count": 0,
        "p2_issues": [],
        "review_path": "",
    }
    final_p2 = list((final_review or {}).get("p2_issues") or [])
    final_verdict = str((final_review or {}).get("verdict") or "").upper()
    final_p0_cnt = int((final_review or {}).get("p0_count") or 0)
    final_p1_cnt = int((final_review or {}).get("p1_count") or 0)
    final_p2_cnt = int((final_review or {}).get("p2_count") or len(final_p2))

    # Option 2B: Single-pass warm-cache in-run P2 fix + incremental re-review when auto_fix_p2_max_items > 0
    auto_p2_base_eligible = (
        auto_fix_p2_max_items > 0
        and (not auto_p2_fix_executed)
        and (not closeout_only)
        and (not p2_fix_mode)
        and active_full_gate_task is None
        and final_verdict == "APPROVED"
        and final_p0_cnt == 0
        and final_p1_cnt == 0
        and 0 < final_p2_cnt <= auto_fix_p2_max_items
    )
    auto_p2_localized_ok = (not auto_fix_p2_localized_only) or _is_localized_p2_batch(final_p2)
    if auto_p2_base_eligible and not auto_p2_localized_ok:
        log(
            "[Auto P2 Fix] skipped: non-localized P2 batch under "
            "auto_fix_p2_localized_only=True; pausing at AWAITING_P2_DECISION"
        )
    if auto_p2_base_eligible and auto_p2_localized_ok:
        auto_p2_fix_executed = True
        auto_p2_items = list(final_p2)
        auto_p2_round = int(state.get("round") or start_round) + 1
        state["status"] = "FIXING"
        state["auto_p2_fix_executed"] = True
        _persist_state(workspace_root, task_id, state)
        phase(f"5. Auto P2 Warm Fix ({models['implementer']} · Round {auto_p2_round} · {len(auto_p2_items)}/{auto_fix_p2_max_items} item(s))")
        auto_p2_bullets = "\n".join(f"- P2-{idx}: {item}" for idx, item in enumerate(auto_p2_items, start=1))
        prev_sc_validated = _validate_suggested_commit(
            impl_res.get("suggested_commit") or (state.get("last_impl") or {}).get("suggested_commit")
        )
        auto_p2_commit_note = (
            f"\n- **前序核心提交建议（请合并概括整个任务，勿仅写本轮 P2 补丁）**: "
            f"`{prev_sc_validated['commit_type']}` / `{prev_sc_validated.get('scope', '')}` / `{prev_sc_validated['subject']}`"
            if prev_sc_validated
            else ""
        )
        warm_auto_p2_prompt = f"""常规双轴评审已达成 `APPROVED`（P0=0, P1=0），且触发了 `auto_fix_p2_max_items={auto_fix_p2_max_items}` 单次热缓存自动 P2 闭环。请在本会话直接顺手修复以下 {len(auto_p2_items)} 项 P2 建议（**仅修以下选定项，严禁顺带改动无关代码**）：

{auto_p2_bullets}{auto_p2_commit_note}

要求：
1. 逐条彻底修复上述 P2 项，保持原有 AC 行为不变且不引入回归。
2. {_render_verify_instruction_fix()}
3. 返回 JSON（`round={auto_p2_round}`、`tests_passed`、`summary` ≤120 字概括修复要点，**`impl_markdown` 留空 `""`**），并顺手在 `suggested_commit` 中返回合并概括整个任务的中文 Conventional Commit 建议（禁止带 `AI-Coding`/`AI-Agent`/`AI-Model` 标签）。"""
        auto_p2_excerpts = _extract_issue_source_excerpts(workspace_root, auto_p2_items)
        auto_p2_excerpt_block = (
            f"\n\n## 待修复 P2 源码摘录（0-Token 预注入 ±40 行）\n{auto_p2_excerpts}"
            if auto_p2_excerpts
            else ""
        )
        cold_auto_p2_prompt = f"""{work_cold_fix_static_prefix}

## 当前仓库净变更概览（Checkpoint Clean Reboot）
{diff_bundle.get("diff_stat") or diff_bundle.get("status")}{auto_p2_excerpt_block}

---
{warm_auto_p2_prompt}"""
        log(
            f"[Auto P2 Fix] triggered inline warm P2 loop at R{auto_p2_round} "
            f"(p2_count={len(auto_p2_items)} <= auto_fix_p2_max_items={auto_fix_p2_max_items})"
        )
        auto_p2_wm_override = (
            localized_fix_watermark_tokens
            if (0 < len(auto_p2_items) <= 4 and _is_localized_p2_batch(auto_p2_items))
            else None
        )
        impl_res, _ = await _run_work_turn_tracked(
            warm_auto_p2_prompt,
            cold_auto_p2_prompt,
            active_impl_schema,
            f"AutoP2Fix R{auto_p2_round}",
            watermark_override=auto_p2_wm_override,
        )
        impl_res, diff_bundle, gate_res, impl_handoff_rel, _ = await _ensure_local_gate_and_handoff(
            auto_p2_round,
            impl_res,
            preserve_suggested_commit=True,
            allow_parallel_full=False,
        )
        auto_diffs_dir = task_dir / "diffs"
        auto_diffs_dir.mkdir(parents=True, exist_ok=True)
        auto_patch_text = diff_bundle.get("full_patch") or ""
        auto_patch_file = auto_diffs_dir / f"r{auto_p2_round}.patch"
        auto_patch_file.write_text(auto_patch_text + "\n", encoding="utf-8")
        auto_snapshot = _capture_round_file_snapshot(workspace_root, diff_bundle.get("changed_files") or [])
        _save_round_file_snapshot(auto_diffs_dir / f"r{auto_p2_round}.snapshot.json", auto_p2_round, auto_snapshot)
        auto_patch_rel = str(auto_patch_file.relative_to(workspace_root))
        if auto_patch_rel not in state["artifacts"].setdefault("diffs", []):
            state["artifacts"]["diffs"].append(auto_patch_rel)

        if not (gate_res.get("passed") or gate_res.get("env_blocker_only")):
            auto_gate_fail_review = _deterministic_gatekeeper_merge(
                ws=workspace_root,
                tid=task_id,
                round_num=auto_p2_round,
                max_rounds_val=auto_p2_round,
                state=state,
                standards_res={
                    "axis": "standards",
                    "passed": False,
                    "p0_issues": list(gate_res.get("failures") or ["Auto P2 fix local gate failed"]),
                    "p1_issues": [],
                    "p2_issues": [],
                    "markdown_report": "自动 P2 修复后本地确定性门禁未通过，阻止自动收尾。",
                    "summary": "Auto P2 fix blocked by local gate failure.",
                },
                spec_res={
                    "axis": "spec",
                    "passed": True,
                    "p0_issues": [],
                    "p1_issues": [],
                    "p2_issues": [],
                    "markdown_report": "已由本地门禁拦截。",
                    "summary": "Halted by local gate.",
                },
                reviewer_label="0-token-local-gate",
                review_mode="auto-p2-local-gate-blocked",
                inherit_prev_p2=False,
            )
            final_review = auto_gate_fail_review
            log(f"[Auto P2 Fix] local gate failed after R{auto_p2_round}; halting before auto closeout.")
        else:
            auto_inc_diff, _ = _compute_incremental_patch_with_bytes(
                prev_patch_text,
                auto_patch_text,
                prev_snapshot=prev_file_snapshot,
                curr_snapshot=auto_snapshot,
                prev_round=prev_snapshot_round or (auto_p2_round - 1),
                curr_round=auto_p2_round,
                ws=workspace_root,
            )
            auto_gate_summary = _format_local_gate_summary(gate_res)
            auto_oop_files = gate_res.get("out_of_plan_files") or []
            auto_p2_tail = _build_p2_combined_tail(
                auto_p2_round,
                auto_inc_diff,
                auto_oop_files,
                auto_p2_items,
                gate_summary=auto_gate_summary,
            )
            auto_p2_cold_prefix = _build_recheck_cold_prefix(diff_bundle, auto_patch_rel, auto_gate_summary)
            auto_p2_cold_prompt = auto_p2_cold_prefix + "\n\n" + auto_p2_tail

            # Prefer warm reuse of existing single_reviewer; otherwise fall back to standards_reviewer (dual-session-parallel)
            can_reuse_single_warm = False
            target_warm_rev = None
            if single_reviewer is not None:
                warm_ok_rev, _ = single_reviewer.can_warm_reuse(time.monotonic(), _est_tokens(auto_p2_tail))
                if warm_ok_rev:
                    can_reuse_single_warm = True
                    target_warm_rev = single_reviewer
            elif standards_reviewer is not None:
                warm_ok_std, _ = standards_reviewer.can_warm_reuse(time.monotonic(), _est_tokens(auto_p2_tail))
                if warm_ok_std:
                    can_reuse_single_warm = True
                    target_warm_rev = standards_reviewer

            if can_reuse_single_warm and target_warm_rev is not None:
                target_p2_rev = target_warm_rev
                auto_rev_label = target_warm_rev.display_model
                auto_p2_review_mode = "single-session-single-turn-combined"
                rev_kind_label = "active reviewer" if target_warm_rev is single_reviewer else "active standards_reviewer"
                log(f"[Auto P2 Fix] warm-reusing {rev_kind_label} session ({auto_rev_label}) for R{auto_p2_round}")
            else:
                auto_p2_rev_model = models.get("p2_reviewer") or models.get("reviewer") or "Gemini Neon (Medium)"
                explicit_overrides_auto = _extract_model_overrides(args)
                has_explicit_p2_rev_auto = bool(explicit_overrides_auto.get("p2_reviewer")) or (
                    (not models.get("p2_reviewer")) and bool(explicit_overrides_auto.get("reviewer"))
                )
                if profile != "economy" and not has_explicit_p2_rev_auto:
                    chosen_auto_rev, chosen_auto_info = _select_warm_same_family_model(
                        model_last_active_at,
                        auto_p2_rev_model,
                        cross_session_prefix_cache_ttl_seconds,
                        max_effort_rank=3,
                        allow_upgrade=(not slim_agent_runtime["enabled"]),
                    )
                    if chosen_auto_info.get("reused") and not chosen_auto_info.get("same_as_default"):
                        auto_p2_rev_model = chosen_auto_rev
                        _record_warm_prefix_reuse("auto_p2_reviewer", "Auto P2 Fix reviewer", chosen_auto_info)
                auto_p2_reviewer = ManagedSession(
                    role_base=f"Auto P2 Reviewer ({auto_p2_rev_model})",
                    type_name=_resolve_agent_type("reviewer"),
                    model=auto_p2_rev_model,
                    ttl_seconds=cache_ttl_seconds,
                    watermark_tokens=context_watermark_tokens,
                    display_model=auto_p2_rev_model,
                    ttl_tiered=cache_ttl_tiered,
                    on_turn_complete=_on_model_turn_complete,
                    resolve_type_name=lambda: _resolve_agent_type("reviewer"),
                    on_agent_fallback=_trigger_slim_agent_fallback,
                )
                target_p2_rev = auto_p2_reviewer
                auto_rev_label = auto_p2_rev_model
                auto_p2_review_mode = "single-session-single-turn-combined"
                log(f"[Auto P2 Fix] launching p2_reviewer ({auto_rev_label}) for R{auto_p2_round}")

            phase(f"4. Auto P2 Incremental Re-Review ({auto_rev_label} · Round {auto_p2_round})")
            if is_lean_profile:
                auto_lean_tail = _build_lean_defect_tail(
                    auto_p2_round,
                    True,
                    [],
                    auto_inc_diff,
                    auto_oop_files,
                    p2_recheck_items=auto_p2_items,
                    gate_summary=auto_gate_summary,
                )
                auto_lean_res, _ = await target_p2_rev.run_turn(
                    auto_lean_tail if can_reuse_single_warm else (auto_p2_cold_prefix + "\n\n" + auto_lean_tail),
                    auto_p2_cold_prefix + "\n\n" + auto_lean_tail,
                    LEAN_DEFECT_REVIEW_SCHEMA,
                    f"Auto P2 Lean Review R{auto_p2_round}",
                )
                lp0 = list(auto_lean_res.get("p0_issues") or []) if isinstance(auto_lean_res, dict) else []
                lp1 = list(auto_lean_res.get("p1_issues") or []) if isinstance(auto_lean_res, dict) else []
                lp2 = list(auto_lean_res.get("p2_issues") or []) if (isinstance(auto_lean_res, dict) and collect_p2) else []
                lsum = str((auto_lean_res or {}).get("summary") or "").strip() if isinstance(auto_lean_res, dict) else ""
                lpass = bool((auto_lean_res or {}).get("passed", len(lp0) == 0 and len(lp1) == 0)) if isinstance(auto_lean_res, dict) else False
                auto_std_res = {
                    "axis": "standards",
                    "passed": lpass,
                    "p0_issues": lp0,
                    "p1_issues": lp1,
                    "p2_issues": lp2,
                    "markdown_report": lsum or ("自动 P2 复审通过。" if lpass else "详见下方 P0/P1 清单。"),
                    "summary": lsum or ("PASS" if lpass else "CHANGES_REQUESTED"),
                }
                auto_spec_res = {
                    "axis": "spec",
                    "passed": lpass,
                    "p0_issues": [],
                    "p1_issues": [],
                    "p2_issues": [],
                    "markdown_report": "已合并至 Auto P2 Lean 单回合复审。",
                    "summary": "Merged into Auto P2 Lean review.",
                }
                auto_p2_review_mode = "single-session-lean-defect"
            else:
                warm_rev_axis_locked = (
                    can_reuse_single_warm
                    and target_warm_rev is not None
                    and target_warm_rev.matches_schema(AXIS_REVIEW_SCHEMA)
                    and (not target_warm_rev.matches_schema(COMBINED_DUAL_AXIS_REVIEW_SCHEMA))
                )
                if warm_rev_axis_locked:
                    log(
                        f"[Auto P2 Fix] schema-locked warm reuse (AXIS_REVIEW_SCHEMA) on "
                        f"{rev_kind_label} ({auto_rev_label}) for R{auto_p2_round}"
                    )
                    axis_locked_p2_prompt = (
                        auto_p2_tail
                        + "\n\n> **热缓存 Schema 锁定（单 Turn 合并复审）**：为保持本会话前缀缓存 100% 命中，请沿用既有单轴 JSON 结构输出"
                        "（`axis=\"standards\"`），在同一对象内汇总 Standards 与 Spec 双轴关于上述 P2 改动与回归的全部结论（`passed`、`p0_issues`、`p1_issues`、`p2_issues`、`summary`）。"
                    )
                    axis_locked_cold_prompt = auto_p2_cold_prefix + "\n\n" + axis_locked_p2_prompt
                    auto_axis_res, _ = await target_p2_rev.run_turn(
                        axis_locked_p2_prompt,
                        axis_locked_cold_prompt,
                        AXIS_REVIEW_SCHEMA,
                        f"Auto P2 Axis-Locked Review R{auto_p2_round}",
                    )
                    ap0 = list(auto_axis_res.get("p0_issues") or []) if isinstance(auto_axis_res, dict) else []
                    ap1 = list(auto_axis_res.get("p1_issues") or []) if isinstance(auto_axis_res, dict) else []
                    ap2 = list(auto_axis_res.get("p2_issues") or []) if (isinstance(auto_axis_res, dict) and collect_p2) else []
                    asum = str((auto_axis_res or {}).get("summary") or "").strip() if isinstance(auto_axis_res, dict) else ""
                    apass = (
                        bool(auto_axis_res.get("passed", len(ap0) == 0 and len(ap1) == 0))
                        if isinstance(auto_axis_res, dict)
                        else False
                    )
                    auto_std_res = {
                        "axis": "standards",
                        "passed": apass,
                        "p0_issues": ap0,
                        "p1_issues": ap1,
                        "p2_issues": ap2,
                        "markdown_report": asum or ("自动 P2 热缓存复审通过。" if apass else "详见下方 P0/P1 清单。"),
                        "summary": asum or ("PASS" if apass else "CHANGES_REQUESTED"),
                    }
                    auto_spec_res = {
                        "axis": "spec",
                        "passed": apass,
                        "p0_issues": [],
                        "p1_issues": [],
                        "p2_issues": [],
                        "markdown_report": "已合并至 Schema 锁定单回合 Auto P2 复审。",
                        "summary": "Merged into schema-locked single-turn Auto P2 review.",
                    }
                else:
                    auto_comb_res, _ = await target_p2_rev.run_turn(
                        auto_p2_tail if can_reuse_single_warm else auto_p2_cold_prompt,
                        auto_p2_cold_prompt,
                        COMBINED_DUAL_AXIS_REVIEW_SCHEMA,
                        f"Auto P2 Combined Review R{auto_p2_round}",
                    )
                    raw_std_a = auto_comb_res.get("standards") if isinstance(auto_comb_res, dict) else None
                    raw_spec_a = auto_comb_res.get("spec") if isinstance(auto_comb_res, dict) else None
                    auto_std_res = (
                        dict(raw_std_a)
                        if isinstance(raw_std_a, dict)
                        else {
                            "axis": "standards",
                            "passed": False,
                            "p0_issues": ["Combined review missing standards object"] if blocking_policy == "P0" else [],
                            "p1_issues": [] if blocking_policy == "P0" else ["Combined review missing standards object"],
                            "p2_issues": [],
                            "markdown_report": "",
                            "summary": "Missing standards payload",
                        }
                    )
                    auto_std_res["axis"] = "standards"
                    auto_spec_res = (
                        dict(raw_spec_a)
                        if isinstance(raw_spec_a, dict)
                        else {
                            "axis": "spec",
                            "passed": False,
                            "p0_issues": ["Combined review missing spec object"] if blocking_policy == "P0" else [],
                            "p1_issues": [] if blocking_policy == "P0" else ["Combined review missing spec object"],
                            "p2_issues": [],
                            "markdown_report": "",
                            "summary": "Missing spec payload",
                        }
                    )
                    auto_spec_res["axis"] = "spec"

            final_review = _deterministic_gatekeeper_merge(
                ws=workspace_root,
                tid=task_id,
                round_num=auto_p2_round,
                max_rounds_val=auto_p2_round,
                state=state,
                standards_res=auto_std_res,
                spec_res=auto_spec_res,
                reviewer_label=auto_rev_label,
                review_mode=auto_p2_review_mode,
                inherit_prev_p2=False,
            )
            review_mode = auto_p2_review_mode
            log(
                f"[Auto P2 Gatekeeper R{auto_p2_round}] verdict={final_review['verdict']} "
                f"p0={final_review['p0_count']} p1={final_review['p1_count']} p2={final_review['p2_count']} "
                f"-> {final_review['review_path']}"
            )
        final_p2 = list((final_review or {}).get("p2_issues") or [])
        final_verdict = str((final_review or {}).get("verdict") or "").upper()
        final_p0_cnt = int((final_review or {}).get("p0_count") or 0)
        final_p1_cnt = int((final_review or {}).get("p1_count") or 0)
        final_p2_cnt = int((final_review or {}).get("p2_count") or len(final_p2))

    should_auto_closeout = (
        closeout_only
        or ((p2_fix_mode or auto_p2_fix_executed) and final_verdict == "APPROVED" and final_p0_cnt == 0 and final_p1_cnt == 0)
        or (not p2_fix_mode and not auto_p2_fix_executed and final_verdict == "APPROVED" and final_p0_cnt == 0 and final_p1_cnt == 0 and final_p2_cnt == 0)
    )
    should_pause_for_p2 = (
        not closeout_only
        and not p2_fix_mode
        and not auto_p2_fix_executed
        and final_verdict == "APPROVED"
        and final_p0_cnt == 0
        and final_p1_cnt == 0
        and final_p2_cnt > 0
    )

    rev_reboots = (
        (single_reviewer.reboots if single_reviewer else 0)
        + (standards_reviewer.reboots if standards_reviewer else 0)
        + (spec_reviewer.reboots if spec_reviewer else 0)
        + (auto_p2_reviewer.reboots if auto_p2_reviewer else 0)
    )

    # Preserve fallback model changes on normal runs without letting p2_fix_mode downgrade overwrite primary model
    if (not p2_fix_mode) and (not closeout_only) and work_session.turns > 0 and work_session.model:
        state["primary_implementer_model"] = work_session.model

    # Execute Phase 6 closeout (or pause/skip) BEFORE sampling tokens_used() so Committer tokens are included!
    if should_auto_closeout:
        impl_sum_for_commit = str(impl_res.get("summary") or (state.get("last_impl") or {}).get("summary") or "")
        closeout_result = await _execute_phase6_closeout(
            impl_sum_for_commit, suggested_commit_raw=impl_res.get("suggested_commit")
        )
    elif should_pause_for_p2:
        closeout_result = {
            "status": "AWAITING_P2_DECISION",
            "pending_p2_count": final_p2_cnt,
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_AWAITING_P2",
            "cleaned": False,
            "updated_at": _utc_now(),
        }
        state["closeout"] = closeout_result
        _persist_state(workspace_root, task_id, state)
        log(f"[Closeout Paused] task_id={task_id} APPROVED with {final_p2_cnt} optional P2 issue(s); keeping .handoff/ for user decision.")
        _obs_emit("awaiting_p2", data={"p2_count": final_p2_cnt})
        _obs_notify(
            "awaiting_p2",
            f"AGY PDD 等待 P2 决策 ({final_p2_cnt} 条)",
            f"任务 {task_id} 已 APPROVED，存在 {final_p2_cnt} 条可选 P2 建议等待决策。",
            status="AWAITING_P2_DECISION",
            payload={"task_id": task_id, "p2_count": final_p2_cnt},
        )
    else:
        closeout_result = {
            "status": "SKIPPED_NOT_APPROVED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED",
            "cleaned": False,
            "updated_at": _utc_now(),
        }
        state["closeout"] = closeout_result
        _persist_state(workspace_root, task_id, state)

    # Persist real session IDs and per-phase + by-model + workflow token/timing metrics (including Committer)
    sessions_map = state.setdefault("sessions", {"planner_session_id": None, "implementer_session_id": None, "reviewer_session_ids": []})
    if work_session.conversation_ids:
        sessions_map["implementer_session_id"] = work_session.conversation_ids[-1]
        sessions_map["implementer_session_ids"] = list(work_session.conversation_ids)
        for cid in work_session.conversation_ids:
            _record_run_session_id(cid)
    rev_cids: list[str] = []
    for r_sess in (single_reviewer, standards_reviewer, spec_reviewer, auto_p2_reviewer):
        if r_sess is not None:
            for cid in r_sess.conversation_ids:
                if cid not in rev_cids:
                    rev_cids.append(cid)
                _record_run_session_id(cid)
    if rev_cids:
        sessions_map["reviewer_session_ids"] = rev_cids

    if not closeout_only:
        impl_total_usage = work_session.total_usage()
        impl_total_dur = work_session.total_duration_seconds
        if same_session_plan_used and same_session_plan_usage:
            impl_total_usage = {
                k: max(0, int(impl_total_usage.get(k) or 0) - int(same_session_plan_usage.get(k) or 0))
                for k in impl_total_usage
            }
            impl_total_dur = max(0.0, impl_total_dur - same_session_plan_duration)
        phase_metrics["implementer"] = _format_usage_metrics(
            impl_total_usage, impl_total_dur, model=work_session.model
        )
    if single_reviewer is not None:
        phase_metrics["reviewer"] = _format_usage_metrics(
            single_reviewer.total_usage(), single_reviewer.total_duration_seconds, model=single_reviewer.model
        )
    if standards_reviewer is not None:
        phase_metrics["standards_reviewer"] = _format_usage_metrics(
            standards_reviewer.total_usage(), standards_reviewer.total_duration_seconds, model=standards_reviewer.model
        )
    if spec_reviewer is not None:
        phase_metrics["spec_reviewer"] = _format_usage_metrics(
            spec_reviewer.total_usage(), spec_reviewer.total_duration_seconds, model=spec_reviewer.model
        )
    if auto_p2_reviewer is not None:
        phase_metrics["auto_p2_reviewer"] = _format_usage_metrics(
            auto_p2_reviewer.total_usage(), auto_p2_reviewer.total_duration_seconds, model=auto_p2_reviewer.model
        )


    def _resolve_phase_model_label(phase_key: str, phase_metric: dict | None = None) -> str:
        if isinstance(phase_metric, dict):
            frozen_model = str(phase_metric.get("model") or "").strip()
            if frozen_model:
                return frozen_model
        if phase_key == "implementer":
            return work_session.model
        if phase_key == "reviewer" and single_reviewer is not None:
            return single_reviewer.model
        if phase_key == "standards_reviewer" and standards_reviewer is not None:
            return standards_reviewer.model
        if phase_key == "spec_reviewer" and spec_reviewer is not None:
            return spec_reviewer.model
        if phase_key == "auto_p2_reviewer" and auto_p2_reviewer is not None:
            return auto_p2_reviewer.model
        if phase_key == "committer":
            default_cm = "0-token-template" if (commit_mode == "template" or (commit_mode == "auto" and profile in ("economy", "lean"))) else commit_model
            return str(closeout_result.get("commit_model") or default_cm)
        if phase_key == "parallel_impl":
            return models.get("implementer", "")
        if phase_key.startswith("surgeon"):
            return models.get("surgeon", "")
        if phase_key.startswith("scout"):
            return models.get("scout", "")
        if phase_key == "plan_critic":
            return models.get("plan_critic", "")
        if phase_key.startswith("planner"):
            return models.get("planner", "")
        return "unknown"


    by_model: dict[str, dict] = {}
    for pk, pm in phase_metrics.items():
        if not isinstance(pm, dict):
            continue
        ml = _resolve_phase_model_label(pk, pm) or "unknown"
        bucket = by_model.setdefault(ml, {
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration_seconds": 0.0,
            "phases": [],
        })
        for tok_k in ("input_tokens", "cache_read_tokens", "output_tokens", "total_tokens"):
            bucket[tok_k] += int(pm.get(tok_k) or 0)
        bucket["duration_seconds"] = round(bucket["duration_seconds"] + float(pm.get("duration_seconds") or 0.0), 2)
        bucket["phases"].append(pk)

    for bucket in by_model.values():
        tot_in = bucket["input_tokens"] + bucket["cache_read_tokens"]
        bucket["cache_hit_rate"] = round(bucket["cache_read_tokens"] / tot_in, 4) if tot_in > 0 else 0.0
        bucket["eff_in"] = _calc_eff_in(bucket["input_tokens"], bucket["cache_read_tokens"])
    by_model_str = _format_by_model_summary(by_model)

    wf_usage_fn = globals().get("tokens_used")
    wf_usage_raw = None
    wf_usage_str = ""
    if callable(wf_usage_fn):
        try:
            wf_u = wf_usage_fn()
            if isinstance(wf_u, dict) and int(wf_u.get("total_tokens") or 0) > 0:
                wf_usage_raw = {
                    "input_tokens": int(wf_u.get("input_tokens") or 0),
                    "cache_read_tokens": int(wf_u.get("cache_read_tokens") or 0),
                    "output_tokens": int(wf_u.get("output_tokens") or 0),
                    "total_tokens": int(wf_u.get("total_tokens") or 0),
                }
                u_tot_in = wf_usage_raw["input_tokens"] + wf_usage_raw["cache_read_tokens"]
                u_hit = (wf_usage_raw["cache_read_tokens"] / u_tot_in * 100.0) if u_tot_in > 0 else 0.0
                wf_usage_str = (
                    f", tokens(new_in={wf_usage_raw['input_tokens']}, "
                    f"cache={wf_usage_raw['cache_read_tokens']} [{u_hit:.1f}%], "
                    f"out={wf_usage_raw['output_tokens']})"
                )
        except Exception:
            wf_usage_raw = None
            wf_usage_str = ""

    wf_eff_in = (
        _calc_eff_in(wf_usage_raw["input_tokens"], wf_usage_raw["cache_read_tokens"])
        if wf_usage_raw
        else sum(int(b.get("eff_in") or 0) for b in by_model.values())
    )
    all_cids = list(run_session_ids)
    tx_calls = 0
    tx_cold_start_in = 0
    tx_cold_start_cache = 0
    tx_hits = 0
    for cid in all_cids:
        cs = _read_transcript_call_stats(cid)
        if cs is not None:
            tx_hits += 1
            tx_calls += int(cs.get("calls") or 0)
            tx_cold_start_in += int(cs.get("cold_start_in") or 0)
            tx_cold_start_cache += int(cs.get("cold_start_cache") or 0)
    fallback_calls = (
        work_session.turns
        + (single_reviewer.turns if single_reviewer is not None else 0)
        + (standards_reviewer.turns if standards_reviewer is not None else 0)
        + (spec_reviewer.turns if spec_reviewer is not None else 0)
        + int(one_shot_counters["calls"])
    )
    if tx_hits > 0:
        total_calls = tx_calls
        calls_source = "transcript"
        cold_start_in = tx_cold_start_in
        cold_start_cache = tx_cold_start_cache
    else:
        total_calls = fallback_calls
        calls_source = "fallback"
        cold_start_in = 0
        cold_start_cache = 0

    last_impl_meta = state.get("last_impl") if isinstance(state.get("last_impl"), dict) else {}
    summary_branch = str(
        diff_bundle.get("branch")
        or closeout_result.get("branch")
        or last_impl_meta.get("branch")
        or ""
    ).strip()
    if not summary_branch:
        rc_sb, sb_out = _run_git(workspace_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        summary_branch = sb_out.strip() if rc_sb == 0 else ""
    summary_changed_files = list(
        diff_bundle.get("changed_files")
        or closeout_result.get("changed_files")
        or last_impl_meta.get("changed_files")
        or []
    )
    change_overview_str = _format_change_overview(summary_changed_files)
    diff_stat_summary = (
        _summarize_diff_stat(diff_bundle)
        or str(closeout_result.get("diff_stat_summary") or "")
        or str(last_impl_meta.get("diff_stat_summary") or "")
    )
    change_summary = {
        "branch": summary_branch,
        "changed_files": summary_changed_files,
        "changed_file_count": len(summary_changed_files),
        "overview": change_overview_str,
        "diff_stat_summary": diff_stat_summary,
    }

    total_wf_dur = time.monotonic() - wf_start_ts
    state["model_last_active_at"] = dict(model_last_active_at)
    state["metrics"] = {
        "total_duration_seconds": round(max(0.0, total_wf_dur), 2),
        "work_reboots": work_session.reboots,
        "review_reboots": rev_reboots,
        "workflow_total": _format_usage_metrics(wf_usage_raw, total_wf_dur) if wf_usage_raw else None,
        "calls": total_calls,
        "calls_source": calls_source,
        "cold_start_in": cold_start_in,
        "cold_start_cache": cold_start_cache,
        "eff_in": wf_eff_in,
        "prefix_cache_decisions": list(prefix_cache_decisions),
        "review_routing": review_routing_metrics,
        "change_summary": change_summary,
        "phases": phase_metrics,
        "by_model": by_model,
    }
    if state_path.exists():
        _persist_state(workspace_root, task_id, state)

    if _obs_recorder is not None and bool(closeout_result.get("cleaned", False)):
        _obs_recorder.mark_cleaned()
    _obs_emit(
        "closeout_result",
        data={
            "status": closeout_result.get("status", ""),
            "committed": bool(closeout_result.get("committed", False)),
            "commit_sha": closeout_result.get("commit_sha", ""),
            "push_status": closeout_result.get("push_status", "SKIPPED"),
            "cleaned": bool(closeout_result.get("cleaned", False)),
        },
    )
    _obs_emit(
        "workflow_end",
        data={
            "verdict": final_review["verdict"],
            "duration_seconds": round(max(0.0, total_wf_dur), 2),
            "eff_in": wf_eff_in,
            "calls": total_calls,
            "work_reboots": work_session.reboots,
            "review_reboots": rev_reboots,
            "closeout_status": closeout_result.get("status", ""),
        },
    )
    if _obs_recorder is not None:
        try:
            _obs_recorder.archive_run(
                state=state,
                closeout_result=closeout_result,
                final_review=final_review,
                review_mode=review_mode or "closeout-only",
            )
        except Exception:
            pass
    _obs_notify(
        "workflow_end",
        f"AGY PDD 完成: {final_review['verdict']} ({closeout_result.get('status', '')})",
        f"任务 {task_id} ({tier}/{profile}) 耗时 {round(max(0.0, total_wf_dur), 1)}s，eff_in={wf_eff_in}，commit={closeout_result.get('commit_sha', '-')}",
        status=str(closeout_result.get("status") or final_review["verdict"]),
        payload={
            "task_id": task_id,
            "verdict": final_review["verdict"],
            "duration_seconds": round(max(0.0, total_wf_dur), 2),
            "eff_in": wf_eff_in,
            "commit_sha": closeout_result.get("commit_sha", ""),
        },
    )

    log(
        f"CLOSEOUT_RESULT: status={closeout_result['status']}, committed={closeout_result.get('committed', False)}, "
        f"commit_sha={closeout_result.get('commit_sha', '')}, push_status={closeout_result.get('push_status', 'SKIPPED')}, "
        f"cleaned={closeout_result.get('cleaned', False)}"
        + (f", error={closeout_result['error']}" if closeout_result.get("error") else "")
        + (f", push_error={closeout_result['push_error']}" if closeout_result.get("push_error") else "")
        + (f", secret_files={closeout_result['secret_files']}" if closeout_result.get("secret_files") else "")
        + (f", conflict_files={closeout_result['conflict_files']}" if closeout_result.get("conflict_files") else "")
        + (f", sibling_tasks={closeout_result['sibling_tasks']}" if closeout_result.get("sibling_tasks") else "")
        + (f", externally_modified_files={closeout_result['externally_modified_files']}" if closeout_result.get("externally_modified_files") else "")
        + (f", sibling_excluded_files={closeout_result['sibling_excluded_files']}" if closeout_result.get("sibling_excluded_files") else "")
        + (f", external_excluded_files={closeout_result['external_excluded_files']}" if closeout_result.get("external_excluded_files") else "")
        + (f", equivalent_shared_files={closeout_result['equivalent_shared_files']}" if closeout_result.get("equivalent_shared_files") else "")
        + (f", cleaned_untracked_owned_files={closeout_result['cleaned_untracked_owned_files']}" if closeout_result.get("cleaned_untracked_owned_files") else "")
    )

    obs_parts = [f"calls={total_calls}", f"cold_start_in={cold_start_in}"]
    if cold_start_cache > 0:
        obs_parts.append(f"cold_start_cache={cold_start_cache}")
    obs_parts.append(f"eff_in={wf_eff_in}")
    obs_summary = "obs(" + ", ".join(obs_parts) + ")"
    log(
        f"FINAL_SUMMARY: task_id={task_id}, tier={tier}, profile={profile}, review_mode={review_mode or 'closeout-only'}, "
        f"slim_agents={slim_agent_runtime['enabled']}({slim_agent_runtime['source']}), "
        f"verdict={final_review['verdict']}, p0_count={final_p0_cnt}, "
        f"p1_count={final_p1_cnt}, p2_count={final_p2_cnt}, "
        f"work_reboots={work_session.reboots}, review_reboots={rev_reboots}, "
        f"closeout_status={closeout_result['status']}, commit_sha={closeout_result.get('commit_sha', '')}, "
        f"push_status={closeout_result.get('push_status', 'SKIPPED')}, cleaned={closeout_result.get('cleaned', False)}, "
        f"branch={summary_branch}, changed_files={change_overview_str}, "
        + (f"workspace_root={workspace_root}, " if is_external_workspace else "")
        + f"review={final_review.get('review_path', '')}{wf_usage_str}{by_model_str}, "
        f"{obs_summary}"
    )
    if final_p2 and not ((p2_fix_mode or closeout_only) and closeout_result.get("cleaned")):
        log("OPTIONAL_P2_ISSUES:\n" + "\n".join(f"- P2-{idx}: {item}" for idx, item in enumerate(final_p2, start=1)))
finally:
    if "_orig_phase_fn" in locals() and callable(_orig_phase_fn):
        globals()["phase"] = _orig_phase_fn
    if active_full_gate_task is not None:
        try:
            active_full_gate_task.cancel()
        except Exception:
            pass
        active_full_gate_task = None
    if state_path.exists():
        try:
            _exit_state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            _exit_state = state
        _exit_state["engine_active"] = False
        _exit_state["engine_pid"] = None
        if model_last_active_at or isinstance(_exit_state.get("model_last_active_at"), dict):
            merged_active: dict[str, float] = {}
            if isinstance(_exit_state.get("model_last_active_at"), dict):
                for mk, mv in _exit_state["model_last_active_at"].items():
                    _record_model_activity(merged_active, mk, now_epoch=mv)
            for mk, mv in model_last_active_at.items():
                _record_model_activity(merged_active, mk, now_epoch=mv)
            _exit_state["model_last_active_at"] = merged_active
        state["engine_active"] = False
        state["engine_pid"] = None
        try:
            _persist_state(workspace_root, task_id, _exit_state)
        except Exception:
            pass
