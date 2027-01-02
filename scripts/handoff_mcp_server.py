#!/usr/bin/env python3
"""Zero-dependency MCP stdio server for the agy-pdd (反重力拼多多) Antigravity plugin (v2).

Manages the deterministic, cache-first, tier-routed workflow state machine under
`<workspace>/.handoff/<task-id>/`:
  - Tiered model & effort routing (`S` / `M` / `L` / `auto` x `economy` / `balanced` / `lean` / `quality`)
  - Baseline git snapshot (`base_head`, `initial_dirty_files`) & repo standards discovery
  - Plan contract verification (`save_plan_handoff`: AC checks, existing file verification, commands)
  - Implementation handoff with staged+unstaged+untracked diff stats & out-of-plan file detection
  - Deterministic union-merged dual-axis Review report persistence & P0/P1 blocking gate
  - Selective document loading (`get_workflow_state(docs_filter=...)`) to prevent context bloat
  - Dynamic `agy` CLI bridge (`run_cli_stage`) reading tier-configured models from `state.json`
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

PLUGIN_DATA_DIR: Path | None = None
OBSERVABILITY_APP_URI = "ui://agy-pdd/observability.html"
OBSERVABILITY_APP_MIME = "text/html;profile=mcp-app"


def _load_observability_module():
    obs_path = Path(__file__).resolve().parent / "observability.py"
    if not obs_path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("agy_pdd_observability_mcp", str(obs_path))
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    except Exception:
        return None
    return None


def _resolve_mcp_telemetry_dir(explicit_dir: str = "") -> Path:
    obs_mod = _load_observability_module()
    if obs_mod is not None:
        return obs_mod.resolve_telemetry_dir(explicit_dir)
    if explicit_dir:
        return Path(explicit_dir).expanduser().resolve()
    return (Path.home() / ".gemini" / "config" / "plugin-data" / "agy-pdd" / "telemetry").resolve()


def _load_observability_app_html() -> str:
    override = (os.environ.get("AGY_PDD_OBS_APP_HTML") or "").strip()
    if override:
        p = Path(override).expanduser()
        if p.is_file():
            return p.read_text(encoding="utf-8")
    asset = Path(__file__).resolve().parent.parent / "assets" / "observability-app.html"
    if asset.is_file():
        return asset.read_text(encoding="utf-8")
    return "<!doctype html><html><body><p>AGY PDD Observability UI asset missing.</p></body></html>"


def _load_plugin_version() -> str:
    manifest_path = Path(__file__).resolve().parent.parent / "plugin.json"
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        ver = str(data.get("version", "")).strip()
        if ver:
            return ver
    except Exception:
        pass
    return "2.1.3"


SERVER_INFO = {
    "name": "agy-pdd-handoff-orchestrator",
    "version": _load_plugin_version(),
}
PROTOCOL_VERSION = "2024-11-05"

STANDARDS_CANDIDATES = (
    "AGENTS.md",
    "CLAUDE.md",
    "CODING_STANDARDS.md",
    "CONTRIBUTING.md",
    "STYLE_GUIDE.md",
    ".github/CONTRIBUTING.md",
    "docs/CODING_STANDARDS.md",
)

# Display name <-> CLI model ID mapping (verified against `agy models`)
DISPLAY_TO_CLI_MODEL: dict[str, str] = {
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

# Guard against ambiguous tier aliases that AGY may misroute to tiered fallback models
TIER_ALIAS_TO_CLI_MODEL: dict[str, str] = {
    "pro": "gemini-4-neon-high",
    "flash": "gemini-helium-high",
    "flash_lite": "gemini-helium-low",
    "flash-lite": "gemini-helium-low",
}

# Tier x Profile model routing matrix (persistent Work Agent & Reviewer lock model/effort per session)
TIER_MODEL_MATRIX: dict[str, dict[str, dict[str, str]]] = {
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
S_TIER_KEYWORDS = (
    "typo", "文案", "注释", "单测", "日志", "配置", "小修复", "热修", "bugfix", "hotfix",
    "rename", "lint", "format", "readme", "doc", "文档",
)


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def slugify(text: str, max_len: int = 32) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    if not cleaned:
        cleaned = "task"
    return cleaned[:max_len].strip("-") or "task"


def resolve_workspace(workspace_path: str | None) -> Path:
    if workspace_path:
        return Path(workspace_path).expanduser().resolve()
    return Path.cwd().resolve()


def handoff_root(workspace: Path) -> Path:
    return workspace / ".handoff"


def active_pointer_path(workspace: Path) -> Path:
    return handoff_root(workspace) / ".active-workflow.json"


def task_dir(workspace: Path, task_id: str) -> Path:
    safe_id = re.sub(r"[^a-zA-Z0-9._-]", "", task_id)
    if not safe_id or safe_id in (".", ".."):
        raise ValueError(f"Invalid task_id: {task_id!r}")
    return handoff_root(workspace) / safe_id


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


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
    if not text:
        return False
    if _matches_any_keyword(text, L_TIER_KEYWORDS):
        return True
    return any(pat.search(text) for pat in L_TIER_COMBO_PATTERNS)


def infer_tier(requirement: str, requested_tier: str | None = None) -> str:
    norm = (requested_tier or "auto").strip().upper()
    if norm in ("S", "M", "L"):
        return norm
    # Avoid false Tier-L escalation on detailed PRD text (>400 chars) or casual mentions
    # like "双模块架构"/"支付宝账号"/"沿用现有鉴权" without high-risk change actions.
    if _matches_tier_l(requirement):
        return "L"
    if _matches_any_keyword(requirement, S_TIER_KEYWORDS) and len(requirement) < 200:
        return "S"
    return "M"


def resolve_models(tier: str, profile: str = "balanced") -> tuple[dict[str, str], dict[str, str]]:
    prof = profile.strip().lower() if profile else "balanced"
    if prof not in TIER_MODEL_MATRIX:
        prof = "balanced"
    t = tier.strip().upper() if tier else "M"
    if t not in ("S", "M", "L"):
        t = "M"
    display_models = dict(TIER_MODEL_MATRIX[prof][t])
    cli_models = {k: DISPLAY_TO_CLI_MODEL.get(v, v) for k, v in display_models.items()}
    return display_models, cli_models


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


def discover_standards_files(workspace: Path) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    routed_candidates: list[str] = []
    routed_seen: set[str] = set()
    for rel in STANDARDS_CANDIDATES:
        p = workspace / rel
        if not p.is_file() or rel in seen:
            continue
        seen.add(rel)
        found.append(rel)
        if p.name in ROUTED_STANDARDS_SOURCES:
            try:
                body = p.read_text(encoding="utf-8", errors="replace").strip()
            except Exception:
                body = ""
            if body:
                for r_rel in _extract_routed_markdown_paths(workspace, p, body):
                    if r_rel not in seen and r_rel not in routed_seen:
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
        if r_rel not in seen:
            seen.add(r_rel)
            found.append(r_rel)
    return found


def _run_git_raw(workspace: Path, git_args: list[str], timeout: int = 30) -> tuple[int, str, str]:
    if not shutil.which("git"):
        return 127, "", "git binary not found"
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", *git_args],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", str(exc)


def _run_git(workspace: Path, git_args: list[str], timeout: int = 8) -> tuple[int, str]:
    rc, out, _ = _run_git_raw(workspace, git_args, timeout=timeout)
    return rc, out.rstrip("\r\n")


SAFE_ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template"}
SECRET_FILE_SUFFIXES = {".json", ".yaml", ".yml", ".key", ".pem", ".p12", ".pfx", ".toml", ".ini", ".env"}
COMMIT_TYPES = ("feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore", "revert")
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


def _build_commit_message_fallback(requirement: str, changed_files: list[str], task_id: str) -> dict[str, str]:
    """0-Token deterministic Chinese Conventional Commit fallback aligned with agy_pdd_workflow.py."""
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
    subject = clean_req[:60].strip() if clean_req else f"完成任务 {task_id}"
    if len(changed_files) > 10:
        body = f"涉及文件：{', '.join(changed_files[:10])} 等 {len(changed_files)} 个文件"
    elif changed_files:
        body = f"涉及文件：{', '.join(changed_files)}"
    else:
        body = ""
    return {"commit_type": ctype, "scope": "", "subject": subject, "body": body}


def _assemble_commit_message(commit_data: dict[str, Any], ai_model: str) -> str:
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


def _is_secret_file_path(rel_path: str) -> bool:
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


def _cleanup_task_handoff(workspace: Path, tid: str) -> dict[str, Any]:
    root = handoff_root(workspace)
    tdir = task_dir(workspace, tid)
    removed_task_dir = False
    removed_pointer = False
    removed_root = False

    if tdir.exists():
        shutil.rmtree(tdir)
        removed_task_dir = True

    ptr = active_pointer_path(workspace)
    if ptr.exists():
        should_remove_ptr = False
        try:
            ptr_data = read_json(ptr)
            ptr_tid = str(ptr_data.get("task_id") or "").strip()
            if ptr_tid == tid or (ptr_tid and not (root / ptr_tid).exists()):
                should_remove_ptr = True
        except Exception:
            should_remove_ptr = False
        if should_remove_ptr:
            ptr.unlink()
            removed_pointer = True

    if root.exists() and not any(root.iterdir()):
        root.rmdir()
        removed_root = True

    return {
        "cleaned": removed_task_dir or removed_pointer or removed_root,
        "task_dir_removed": removed_task_dir,
        "active_pointer_removed": removed_pointer,
        "handoff_root_removed": removed_root,
    }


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
) -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
    """Scan active sibling .handoff/*/state.json dirs and return (claims_map, sibling_meta_map)."""
    hroot = ws / ".handoff"
    if not hroot.is_dir():
        return {}, {}
    cur_tid = str(current_task_id or "").strip()
    claim_map: dict[str, set[str]] = {}
    sibling_meta: dict[str, dict[str, Any]] = {}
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
            sib_state = read_json(st_path)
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
) -> dict[str, Any]:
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


def _collect_known_task_files(state: dict[str, Any] | None) -> list[str]:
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
    git_baseline: dict[str, Any] | None = None,
    known_task_files: list[str] | set[str] | None = None,
) -> dict[str, Any]:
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


def capture_git_baseline(workspace: Path) -> dict[str, Any]:
    rc_head, head = _run_git(workspace, ["rev-parse", "HEAD"])
    rc_branch, branch = _run_git(workspace, ["rev-parse", "--abbrev-ref", "HEAD"])
    rc_status, status = _run_git(workspace, ["status", "--porcelain", "-uall"])
    initial_dirty = _parse_porcelain_paths(status) if rc_status == 0 else []
    initial_dirty_hashes = {
        _normalize_rel_path(p): _hash_workspace_file(workspace, p)
        for p in initial_dirty
        if _normalize_rel_path(p)
    }
    return {
        "is_git_repo": rc_head == 0 or rc_branch == 0,
        "base_head": head.strip() if rc_head == 0 else "",
        "branch": branch.strip() if rc_branch == 0 else "",
        "initial_dirty_files": initial_dirty,
        "initial_dirty_hashes": initial_dirty_hashes,
    }


def _compact_git_baseline_for_response(
    git_baseline: dict[str, Any] | None,
    max_dirty_preview: int = 20,
) -> dict[str, Any]:
    """Build a compact git_baseline view for MCP responses while full hashes remain in state.json."""
    bl = git_baseline if isinstance(git_baseline, dict) else {}
    dirty_files = list(bl.get("initial_dirty_files") or [])
    dirty_hashes = bl.get("initial_dirty_hashes") if isinstance(bl.get("initial_dirty_hashes"), dict) else {}
    limit = max(0, int(max_dirty_preview))
    truncated = len(dirty_files) > limit
    compact: dict[str, Any] = {
        "is_git_repo": bool(bl.get("is_git_repo", False)),
        "base_head": str(bl.get("base_head") or ""),
        "branch": str(bl.get("branch") or ""),
        "initial_dirty_count": len(dirty_files),
        "initial_dirty_files": dirty_files[:limit] if truncated else dirty_files,
        "initial_dirty_hashes_count": len(dirty_hashes),
    }
    if truncated:
        compact["initial_dirty_truncated"] = True
        compact["initial_dirty_omitted_count"] = len(dirty_files) - limit
    return compact


def capture_git_summary(
    workspace: Path,
    initial_dirty_files: list[str] | None = None,
    git_baseline: dict[str, Any] | None = None,
    known_task_files: list[str] | set[str] | None = None,
    *,
    current_task_id: str | None = None,
    planned_files: list[str] | set[str] | None = None,
    owned_files: list[str] | set[str] | None = None,
    owned_file_hashes: dict[str, str] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "branch": "",
        "status": "",
        "diff_stat": "",
        "staged_diff_stat": "",
        "untracked_files": [],
        "changed_files": [],
        "isolated_dirty_count": 0,
        "head_drifted": False,
        "overlap_included_files": [],
        "overlap_reasons": {},
        "sibling_excluded_files": [],
        "sibling_excluded_map": {},
        "external_excluded_files": [],
        "equivalent_shared_files": [],
        "equivalent_shared_map": {},
        "cleaned_untracked_owned_files": [],
        "sibling_conflict_files": [],
        "sibling_conflict_map": {},
        "externally_modified_task_files": [],
    }
    if not shutil.which("git"):
        return result

    rc_b, branch = _run_git(workspace, ["rev-parse", "--abbrev-ref", "HEAD"])
    if rc_b == 0:
        result["branch"] = branch.strip()

    initial_list = list(
        initial_dirty_files
        if initial_dirty_files is not None
        else ((git_baseline or {}).get("initial_dirty_files") or [])
    )
    all_paths: list[str] = []
    raw_status_lines: list[str] = []
    rc_s, porcelain = _run_git(workspace, ["status", "--porcelain", "-uall"])
    if rc_s == 0 and porcelain:
        raw_status_lines = [
            line for line in porcelain.splitlines()
            if _extract_porcelain_entry_paths(line)
        ]
        all_paths = _parse_porcelain_paths(porcelain)

    all_untracked: list[str] = []
    rc_ut, untracked = _run_git(workspace, ["ls-files", "--others", "--exclude-standard"])
    if rc_ut == 0 and untracked:
        all_untracked = [
            f for f in untracked.splitlines()
            if f.strip() and not _is_ignored_git_path(f)
        ]

    overlap_info = _resolve_overlap_dirty_paths(
        workspace,
        [*all_paths, *all_untracked],
        initial_list,
        git_baseline=git_baseline,
        known_task_files=known_task_files,
    )
    overlap_included = list(overlap_info["overlap_included_files"])
    overlap_set = set(overlap_included)
    result["head_drifted"] = bool(overlap_info["head_drifted"])

    baseline_task_paths = [
        p for p in all_paths
        if not _is_initial_dirty(p, initial_list) or _normalize_rel_path(p) in overlap_set
    ]
    baseline_task_untracked = [
        f for f in all_untracked
        if not _is_initial_dirty(f, initial_list) or _normalize_rel_path(f) in overlap_set
    ]

    concurrent_info = _resolve_concurrent_isolation(
        workspace,
        [*baseline_task_paths, *baseline_task_untracked],
        current_task_id=current_task_id,
        planned_files=planned_files,
        owned_files=owned_files,
        owned_file_hashes=owned_file_hashes,
    )
    excluded_set = set(concurrent_info["sibling_excluded_files"]) | set(concurrent_info["external_excluded_files"])
    task_paths = [p for p in baseline_task_paths if _normalize_rel_path(p) not in excluded_set]
    task_untracked = [f for f in baseline_task_untracked if _normalize_rel_path(f) not in excluded_set]
    result["overlap_included_files"] = [
        p for p in overlap_included if _normalize_rel_path(p) not in excluded_set
    ]
    result["overlap_reasons"] = {
        k: v for k, v in (overlap_info.get("overlap_reasons") or {}).items()
        if _normalize_rel_path(k) not in excluded_set
    }
    result["changed_files"] = task_paths
    result["untracked_files"] = task_untracked
    result["sibling_excluded_files"] = list(concurrent_info["sibling_excluded_files"])
    result["sibling_excluded_map"] = dict(concurrent_info["sibling_excluded_map"])
    result["external_excluded_files"] = list(concurrent_info["external_excluded_files"])
    result["equivalent_shared_files"] = list(concurrent_info["equivalent_shared_files"])
    result["equivalent_shared_map"] = dict(concurrent_info["equivalent_shared_map"])
    result["cleaned_untracked_owned_files"] = list(concurrent_info["cleaned_untracked_owned_files"])
    result["sibling_conflict_files"] = list(concurrent_info["sibling_conflict_files"])
    result["sibling_conflict_map"] = dict(concurrent_info["sibling_conflict_map"])
    result["externally_modified_task_files"] = list(concurrent_info["externally_modified_task_files"])

    task_path_set = {
        _normalize_rel_path(p) for p in [*task_paths, *task_untracked] if _normalize_rel_path(p)
    }
    task_status_lines = [
        line for line in raw_status_lines
        if any(_normalize_rel_path(p) in task_path_set for p in _extract_porcelain_entry_paths(line))
    ]
    isolated_dirty_count = max(0, len(raw_status_lines) - len(task_status_lines))
    result["isolated_dirty_count"] = isolated_dirty_count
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
        result["status"] = "\n".join(task_status_lines) + "\n# (+" + "; ".join(iso_notes) + ")"
    else:
        result["status"] = "\n".join(task_status_lines)

    if task_paths:
        rc_u, diff_stat = _run_git(workspace, ["diff", "--stat", "--", *task_paths])
        if rc_u == 0:
            result["diff_stat"] = diff_stat
        rc_c, staged_stat = _run_git(workspace, ["diff", "--cached", "--stat", "--", *task_paths])
        if rc_c == 0:
            result["staged_diff_stat"] = staged_stat

    return result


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


def validate_plan_contract(
    workspace: Path,
    content: str,
    planned_files: list[str] | None = None,
    verify_commands: list[str] | None = None,
    fast_verify_commands: list[str] | None = None,
    full_verify_commands: list[str] | None = None,
    parallel_groups: list[dict[str, Any]] | None = None,
    target_ranges: list[str] | None = None,
) -> dict[str, Any]:
    """Deterministic 0-token contract check on 01-plan-handoff.md."""
    ac_ids = sorted(set(re.findall(r"\bAC-\d+\b", content)))
    warnings: list[str] = []
    if not ac_ids:
        warnings.append("Plan Handoff missing numbered acceptance criteria (expected AC-1, AC-2, ...).")
    plan_chars = len(content or "")
    if plan_chars > PLAN_MAX_RECOMMENDED_CHARS:
        warnings.append(
            f"Plan markdown length ({plan_chars} chars) exceeds recommended budget ({PLAN_MAX_RECOMMENDED_CHARS} chars); "
            "keep concise to avoid downstream multi-agent context amplification."
        )

    placeholder_patterns = ("<command>", "<test command>", "<lint", "运行测试", "运行相关测试", "tbd", "todo")

    def _filter_cmds(raw_cmds: list[str] | None) -> list[str]:
        kept: list[str] = []
        for raw in raw_cmds or []:
            if not isinstance(raw, str) or not raw.strip():
                continue
            cmd = raw.strip()
            if any(pat in cmd.lower() for pat in placeholder_patterns):
                warnings.append(f"Verification command looks like a placeholder: {cmd!r}")
                continue
            err = _check_invalid_unittest_k_expr(cmd)
            if err:
                warnings.append(err)
                continue
            kept.append(cmd)
        return kept

    clean_verify = _filter_cmds(verify_commands)
    clean_fast = _filter_cmds(fast_verify_commands)
    clean_full = _filter_cmds(full_verify_commands)

    norm_planned: list[str] = []
    missing_existing: list[str] = []
    for raw in planned_files or []:
        entry = str(raw).strip()
        if not entry:
            continue
        is_new = entry.startswith("new:") or entry.startswith("create:") or "(new)" in entry.lower()
        clean_path = re.sub(r"^(new:|create:)\s*", "", entry, flags=re.IGNORECASE).split(" ", 1)[0].strip("`")
        if clean_path:
            norm_planned.append(clean_path)
            if not is_new and not (workspace / clean_path).exists():
                missing_existing.append(clean_path)

    if missing_existing:
        warnings.append(
            f"Planned existing file(s) not found in workspace (verify path or mark new): {', '.join(missing_existing)}"
        )

    # Validate parallel_groups disjointness if provided
    valid_parallel_groups: list[dict[str, Any]] = []
    seen_group_files: set[str] = set()
    overlap_detected = False
    for idx, grp in enumerate(parallel_groups or []):
        if not isinstance(grp, dict):
            continue
        g_files = [str(f).strip() for f in (grp.get("files") or []) if str(f).strip()]
        if not g_files:
            continue
        if seen_group_files.intersection(g_files):
            overlap_detected = True
        seen_group_files.update(g_files)
        valid_parallel_groups.append(
            {
                "name": str(grp.get("name") or f"group-{idx + 1}"),
                "files": g_files,
                "goal": str(grp.get("goal") or ""),
            }
        )
    if overlap_detected:
        warnings.append("parallel_groups contain overlapping file sets; parallel implementation will be disabled.")
        valid_parallel_groups = []

    clean_target_ranges = [
        str(r).strip()
        for r in (target_ranges or [])
        if isinstance(r, str) and str(r).strip()
    ]

    return {
        "contract_ok": len(warnings) == 0,
        "warnings": warnings,
        "plan_chars": plan_chars,
        "ac_ids": ac_ids,
        "planned_files": sorted(set(norm_planned)),
        "missing_existing_files": missing_existing,
        "verify_commands": clean_verify,
        "fast_verify_commands": clean_fast,
        "full_verify_commands": clean_full,
        "parallel_groups": valid_parallel_groups,
        "target_ranges": clean_target_ranges,
    }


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
    return re.sub(r"/+", "/", p)


def _parse_issue_location(text: str) -> tuple[str, int, int] | None:
    body = _strip_issue_axis_prefix(text)
    if not body:
        return None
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


def _extract_issue_tokens(text: str, norm_path: str = "") -> tuple[set[str], set[str]]:
    body = _strip_issue_axis_prefix(text)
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


def _normalize_issue_list(items: list[Any] | None, prefix: str | None = None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        text = str(raw).strip()
        if not text:
            continue
        if prefix and not (
            text.startswith("[Standards]") or text.startswith("[Spec]") or text.startswith("[Standards+Spec]")
        ):
            text = f"{prefix} {text}"
        key = re.sub(r"\s+", " ", text).lower()
        if key not in seen:
            seen.add(key)
            out.append(text)
    return out


def merge_dual_axis_issues(
    combined: list[Any] | None,
    standards: list[Any] | None,
    spec: list[Any] | None,
) -> tuple[list[str], list[str], list[str]]:
    """Deterministic union + cross-axis same-location merge within a single severity."""
    std_clean = _normalize_issue_list(standards, "[Standards]")
    spec_clean = _normalize_issue_list(spec, "[Spec]")
    comb_clean = _normalize_issue_list(combined, None)

    merged: list[str] = []
    seen_key_to_idx: dict[str, int] = {}

    def _add(item: str) -> None:
        key = re.sub(r"\s+", " ", item).lower()
        bare_key = re.sub(r"^\[(?:standards\+spec|standards|spec)\]\s*", "", key)
        hit_idx = seen_key_to_idx.get(bare_key)
        if hit_idx is None:
            hit_idx = seen_key_to_idx.get(key)
        if hit_idx is not None:
            existing = merged[hit_idx]
            if (_extract_issue_axes(existing) | _extract_issue_axes(item)) == {"Standards", "Spec"}:
                merged[hit_idx] = f"[Standards+Spec] {_strip_issue_axis_prefix(existing)}"
            return
        idx = len(merged)
        merged.append(item)
        seen_key_to_idx[key] = idx
        seen_key_to_idx[bare_key] = idx

    for item in std_clean:
        _add(item)
    for item in spec_clean:
        _add(item)
    for item in comb_clean:
        _add(item)

    # Backfill axis lists if caller only passed tagged items in combined list
    if not std_clean:
        std_clean = [x for x in merged if x.startswith("[Standards]") or x.startswith("[Standards+Spec]")]
    if not spec_clean:
        spec_clean = [x for x in merged if x.startswith("[Spec]") or x.startswith("[Standards+Spec]")]

    merged = _merge_within_bucket(merged)
    return merged, std_clean, spec_clean


def merge_dual_axis_all_severities(
    p0_inputs: tuple[list[Any] | None, list[Any] | None, list[Any] | None],
    p1_inputs: tuple[list[Any] | None, list[Any] | None, list[Any] | None],
    p2_inputs: tuple[list[Any] | None, list[Any] | None, list[Any] | None],
) -> tuple[
    tuple[list[str], list[str], list[str]],
    tuple[list[str], list[str], list[str]],
    tuple[list[str], list[str], list[str]],
]:
    """Cross-axis and cross-severity (P0 > P1 > P2) merge preserving per-axis raw lists."""
    p0_merged, std_p0, spec_p0 = merge_dual_axis_issues(*p0_inputs)
    p1_merged, std_p1, spec_p1 = merge_dual_axis_issues(*p1_inputs)
    p2_merged, std_p2, spec_p2 = merge_dual_axis_issues(*p2_inputs)

    p1_merged = _promote_against_higher(p0_merged, p1_merged)
    p2_merged = _promote_against_higher(p0_merged, p2_merged)
    p2_merged = _promote_against_higher(p1_merged, p2_merged)
    p0_merged = _merge_within_bucket(p0_merged)
    p1_merged = _merge_within_bucket(p1_merged)
    p2_merged = _merge_within_bucket(p2_merged)

    return (
        (p0_merged, std_p0, spec_p0),
        (p1_merged, std_p1, spec_p1),
        (p2_merged, std_p2, spec_p2),
    )


def resolve_task_id(workspace: Path, task_id: str | None) -> str:
    if task_id:
        return task_id
    ptr = active_pointer_path(workspace)
    if ptr.exists():
        data = read_json(ptr)
        if data.get("task_id"):
            return str(data["task_id"])
    raise ValueError("No task_id provided and no active workflow found in .handoff/.active-workflow.json")


def tool_init_workflow(args: dict[str, Any]) -> dict[str, Any]:
    workspace = resolve_workspace(args.get("workspace_path"))
    requirement = str(args.get("requirement", "")).strip()
    if not requirement:
        raise ValueError("requirement is required")

    title = str(args.get("title") or requirement[:60]).strip()
    max_rounds = int(args.get("max_rounds") or 3)
    if max_rounds < 1 or max_rounds > 10:
        raise ValueError("max_rounds must be between 1 and 10")

    tier = infer_tier(requirement, args.get("tier"))
    profile = str(args.get("profile") or "balanced").strip().lower()
    if profile not in TIER_MODEL_MATRIX:
        raise ValueError(f"profile must be one of: {', '.join(TIER_MODEL_MATRIX)}")

    blocking_policy = str(args.get("blocking_policy") or "P0+P1").strip().upper()
    if blocking_policy not in ("P0+P1", "P0"):
        raise ValueError("blocking_policy must be 'P0+P1' or 'P0'")

    display_models, cli_models = resolve_models(tier, profile)
    git_baseline = capture_git_baseline(workspace)
    standards_files = discover_standards_files(workspace)

    custom_id = args.get("task_id")
    if custom_id:
        tid = str(custom_id).strip()
    else:
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
        tid = f"{stamp}-{slugify(title)}"

    tdir = task_dir(workspace, tid)
    tdir.mkdir(parents=True, exist_ok=True)

    state: dict[str, Any] = {
        "task_id": tid,
        "title": title,
        "requirement": requirement,
        "workspace_path": str(workspace),
        "status": "PLANNING",
        "round": 1,
        "max_rounds": max_rounds,
        "tier": tier,
        "profile": profile,
        "blocking_policy": blocking_policy,
        "models": cli_models,
        "model_display_names": display_models,
        "context_policy": {
            "cache_ttl_seconds": 600,
            "cache_ttl_tiered": True,
            "cross_session_prefix_cache_ttl_seconds": 180,
            "context_watermark_tokens": 140000,
            "local_gate_fix_watermark_tokens": 135000,
            "single_session_review_max_tokens": 35000,
            "dual_session_patch_bytes": 75000,
            "dual_session_raw_patch_bytes": 120000,
            "dual_session_raw_min_prod_patch_bytes": 15000,
            "dual_session_min_files": 10,
            "dual_session_min_files_prod_patch_bytes": 35000,
            "r1_single_turn_max_bytes": 15000,
            "r1_single_turn_max_prod_files": 3,
            "r1_tier_m_single_turn_max_prod_files": 8,
            "r1_tier_m_single_turn_max_prod_bytes": 30000,
            "r1_tier_m_single_turn_max_payload_tokens": 28000,
            "p2_light_work_max_items": 2,
            "p2_light_work_localized_max_items": 4,
            "p2_single_turn_max_bytes": 30000,
            "p2_single_turn_prod_max_bytes": 18000,
            "r2_reboot_single_turn_max_prod_bytes": 15000,
            "r2_warm_single_turn_max_prod_bytes": 15000,
            "standards_max_chars": 18000,
            "work_standards_max_chars": 8000,
            "recheck_standards_max_chars": 4000,
            "target_range_context_lines": 15,
            "target_range_max_file_chars": 14000,
            "target_range_max_total_chars": 38000,
            "target_range_coalesce_max_lines": 260,
            "work_callee_max_total_chars": 10000,
            "new_file_inline_max_chars": 24000,
            "prod_func_context_max_chars": 16000,
            "callee_contract_max_chars": 8000,
            "test_diff_inline_max_bytes": 6000,
            "local_gate_mode": "auto",
            "local_gate_parallel_grace_seconds": 10.0,
            "inline_diff_max_bytes": 25000,
        },
        "git_baseline": git_baseline,
        "standards_files": standards_files,
        "plan_contract": None,
        "failed_verify_cmd_sigs": [],
        "sessions": {
            "planner_session_id": None,
            "implementer_session_id": None,
            "reviewer_session_ids": [],
        },
        "artifacts": {
            "plan_handoff": None,
            "impl_handoffs": [],
            "reviews": [],
            "diffs": [],
        },
        "last_review": None,
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
    }

    write_json(tdir / "state.json", state)
    write_json(
        active_pointer_path(workspace),
        {
            "task_id": tid,
            "state_path": str(tdir / "state.json"),
            "updated_at": state["updated_at"],
        },
    )

    compact_baseline = _compact_git_baseline_for_response(git_baseline)
    compact_state = {k: v for k, v in state.items() if k != "git_baseline"}

    return {
        "ok": True,
        "task_id": tid,
        "tier": tier,
        "profile": profile,
        "handoff_dir": str(tdir),
        "state_path": str(tdir / "state.json"),
        "agy_cli_available": bool(shutil.which("agy")),
        "standards_files": standards_files,
        "git_baseline": compact_baseline,
        "state": compact_state,
    }


def tool_save_plan_handoff(args: dict[str, Any]) -> dict[str, Any]:
    workspace = resolve_workspace(args.get("workspace_path"))
    tid = resolve_task_id(workspace, args.get("task_id"))
    content = str(args.get("content", "")).strip()
    if not content:
        raise ValueError("content is required")

    tdir = task_dir(workspace, tid)
    state_path = tdir / "state.json"
    if not state_path.exists():
        raise FileNotFoundError(f"Workflow state not found: {state_path}")

    state = read_json(state_path)
    plan_file = tdir / "01-plan-handoff.md"
    plan_file.write_text(content + "\n", encoding="utf-8")

    # Allow planner to refine tier after inspecting the repository
    new_tier = str(args.get("tier") or "").strip().upper()
    if new_tier in ("S", "M", "L") and new_tier != state.get("tier"):
        profile = str(state.get("profile") or "balanced")
        display_models, cli_models = resolve_models(new_tier, profile)
        state["tier"] = new_tier
        state["models"] = cli_models
        state["model_display_names"] = display_models

    contract = validate_plan_contract(
        workspace=workspace,
        content=content,
        planned_files=args.get("planned_files"),
        verify_commands=args.get("verify_commands"),
        fast_verify_commands=args.get("fast_verify_commands"),
        full_verify_commands=args.get("full_verify_commands"),
        parallel_groups=args.get("parallel_groups"),
        target_ranges=args.get("target_ranges"),
    )
    state["plan_contract"] = contract
    state["status"] = "READY_FOR_IMPL"
    state["artifacts"]["plan_handoff"] = str(plan_file.relative_to(workspace))
    if args.get("planner_session_id"):
        state["sessions"]["planner_session_id"] = str(args["planner_session_id"])
    state["updated_at"] = utc_now_iso()
    write_json(state_path, state)

    return {
        "ok": True,
        "task_id": tid,
        "tier": state.get("tier", "M"),
        "status": state["status"],
        "plan_handoff_path": str(plan_file),
        "relative_path": state["artifacts"]["plan_handoff"],
        "plan_contract": contract,
    }


def tool_save_impl_handoff(args: dict[str, Any]) -> dict[str, Any]:
    workspace = resolve_workspace(args.get("workspace_path"))
    tid = resolve_task_id(workspace, args.get("task_id"))
    content = str(args.get("content", "")).strip()
    if not content:
        raise ValueError("content is required")

    tdir = task_dir(workspace, tid)
    state_path = tdir / "state.json"
    if not state_path.exists():
        raise FileNotFoundError(f"Workflow state not found: {state_path}")

    state = read_json(state_path)
    round_num = int(args.get("round") or state.get("round") or 1)
    include_git = args.get("include_git_summary", True)
    git_baseline = state.get("git_baseline") or {}
    initial_dirty = git_baseline.get("initial_dirty_files") or []
    known_task_files = _collect_known_task_files(state)

    final_content = content
    git_summary = (
        capture_git_summary(
            workspace,
            initial_dirty,
            git_baseline=git_baseline,
            known_task_files=known_task_files,
            current_task_id=tid,
            planned_files=(state.get("plan_contract") or {}).get("planned_files") or [],
            owned_files=state.get("owned_files"),
            owned_file_hashes=state.get("owned_file_hashes"),
        )
        if include_git
        else {}
    )

    planned_files = set((state.get("plan_contract") or {}).get("planned_files") or [])
    changed_files = git_summary.get("changed_files") or []
    out_of_plan_files = sorted(f for f in changed_files if planned_files and f not in planned_files)

    if include_git and (
        git_summary.get("status")
        or git_summary.get("diff_stat")
        or git_summary.get("staged_diff_stat")
        or git_summary.get("untracked_files")
    ):
        appendix = ["\n\n---\n## 附录：自动采集的 Git 变更范围"]
        if git_summary.get("branch"):
            appendix.append(f"- **Branch**: `{git_summary['branch']}`")
        if git_summary.get("status"):
            appendix.append(f"\n### `git status --porcelain`\n```text\n{git_summary['status']}\n```")
        if git_summary.get("diff_stat"):
            appendix.append(f"\n### `git diff --stat` (Unstaged)\n```text\n{git_summary['diff_stat']}\n```")
        if git_summary.get("staged_diff_stat"):
            appendix.append(f"\n### `git diff --cached --stat` (Staged)\n```text\n{git_summary['staged_diff_stat']}\n```")
        if git_summary.get("untracked_files"):
            ut_text = "\n".join(f"- `{f}`" for f in git_summary["untracked_files"])
            appendix.append(f"\n### 新增未跟踪文件\n{ut_text}")
        if git_summary.get("overlap_included_files"):
            ov_reasons = git_summary.get("overlap_reasons") or {}
            ov_text = "\n".join(
                f"- `{f}` (`{ov_reasons.get(f, 'overlap')}`)"
                for f in git_summary["overlap_included_files"]
            )
            drift_note = "（检测到 HEAD 相对 base_head 漂移）" if git_summary.get("head_drifted") else ""
            appendix.append(f"\n### 重叠脏文件已纳入本任务范围{drift_note}\n{ov_text}")
        if git_summary.get("sibling_excluded_files"):
            sib_map = git_summary.get("sibling_excluded_map") or {}
            appendix.append(
                "\n### 已隔离活跃兄弟任务文件\n"
                + "\n".join(f"- `{f}` (sibling={sib_map.get(f, [])})" for f in git_summary["sibling_excluded_files"])
            )
        if git_summary.get("external_excluded_files"):
            appendix.append(
                "\n### 已隔离外部并发文件\n"
                + "\n".join(f"- `{f}`" for f in git_summary["external_excluded_files"])
            )
        if git_summary.get("equivalent_shared_files"):
            eq_map = git_summary.get("equivalent_shared_map") or {}
            appendix.append(
                "\n### 等价共享文件（逐字节一致且兄弟均在稳定态，已放行）\n"
                + "\n".join(f"- `{f}` (sibling={eq_map.get(f, [])})" for f in git_summary["equivalent_shared_files"])
            )
        if git_summary.get("cleaned_untracked_owned_files"):
            appendix.append(
                "\n### 已清理未跟踪临时产物（已安全忽略）\n"
                + "\n".join(f"- `{f}`" for f in git_summary["cleaned_untracked_owned_files"])
            )
        if git_summary.get("sibling_conflict_files"):
            conf_map = git_summary.get("sibling_conflict_map") or {}
            appendix.append(
                "\n### ⚠️ 并发共享冲突文件\n"
                + "\n".join(f"- `{f}` (sibling={conf_map.get(f, [])})" for f in git_summary["sibling_conflict_files"])
            )
        if git_summary.get("externally_modified_task_files"):
            appendix.append(
                "\n### ⚠️ Work 窗口外被篡改的本任务文件\n"
                + "\n".join(f"- `{f}`" for f in git_summary["externally_modified_task_files"])
            )
        if out_of_plan_files:
            oop_text = "\n".join(f"- `{f}`" for f in out_of_plan_files)
            appendix.append(f"\n### 越界改动预警（不在 Plan 预设清单中）\n{oop_text}")
        final_content += "\n".join(appendix)

    impl_file = tdir / f"02-impl-handoff-r{round_num}.md"
    impl_file.write_text(final_content + "\n", encoding="utf-8")

    rel = str(impl_file.relative_to(workspace))
    impl_list: list[str] = state["artifacts"].setdefault("impl_handoffs", [])
    if rel not in impl_list:
        impl_list.append(rel)

    state["round"] = round_num
    state["status"] = "READY_FOR_REVIEW"
    if args.get("implementer_session_id"):
        state["sessions"]["implementer_session_id"] = str(args["implementer_session_id"])
    state["last_impl"] = {
        "round": round_num,
        "impl_path": rel,
        "tests_passed": bool(args.get("tests_passed", True)),
        "changed_files": changed_files,
        "out_of_plan_files": out_of_plan_files,
        "updated_at": utc_now_iso(),
    }
    state["updated_at"] = utc_now_iso()
    write_json(state_path, state)

    return {
        "ok": True,
        "task_id": tid,
        "round": round_num,
        "status": state["status"],
        "impl_handoff_path": str(impl_file),
        "relative_path": rel,
        "git_summary": git_summary,
        "out_of_plan_files": out_of_plan_files,
    }


def tool_save_review_report(args: dict[str, Any]) -> dict[str, Any]:
    workspace = resolve_workspace(args.get("workspace_path"))
    tid = resolve_task_id(workspace, args.get("task_id"))
    content = str(args.get("content", "")).strip()
    if not content:
        raise ValueError("content is required")

    tdir = task_dir(workspace, tid)
    state_path = tdir / "state.json"
    if not state_path.exists():
        raise FileNotFoundError(f"Workflow state not found: {state_path}")

    state = read_json(state_path)
    blocking_policy = str(args.get("blocking_policy") or state.get("blocking_policy") or "P0+P1").upper()
    round_num = int(args.get("round") or state.get("round") or 1)
    max_rounds = int(state.get("max_rounds") or 3)

    p2_combined = args.get("p2_issues")
    p2_std_in = args.get("standards_p2_issues")
    p2_spec_in = args.get("spec_p2_issues")
    inherit_arg = args.get("inherit_previous_p2")
    inherit_previous_p2 = (round_num >= 2) if inherit_arg is None else bool(inherit_arg)
    if inherit_previous_p2:
        prev_p2 = list((state.get("last_review") or {}).get("p2_issues") or [])
        if prev_p2:
            prev_std_p2 = [
                x for x in prev_p2
                if str(x).strip().startswith(("[Standards]", "[Standards+Spec]"))
            ]
            prev_spec_p2 = [
                x for x in prev_p2
                if str(x).strip().startswith(("[Spec]", "[Standards+Spec]"))
            ]
            p2_combined = [*prev_p2, *(p2_combined or [])]
            p2_std_in = [*prev_std_p2, *(p2_std_in or [])]
            p2_spec_in = [*prev_spec_p2, *(p2_spec_in or [])]

    (
        (p0_issues, standards_p0, spec_p0),
        (p1_issues, standards_p1, spec_p1),
        (p2_issues, standards_p2, spec_p2),
    ) = merge_dual_axis_all_severities(
        (args.get("p0_issues"), args.get("standards_p0_issues"), args.get("spec_p0_issues")),
        (args.get("p1_issues"), args.get("standards_p1_issues"), args.get("spec_p1_issues")),
        (p2_combined, p2_std_in, p2_spec_in),
    )

    requested_verdict = str(args.get("verdict", "")).strip().upper()
    if blocking_policy == "P0":
        blocking_count = len(p0_issues)
        standards_passed = len(standards_p0) == 0
        spec_passed = len(spec_p0) == 0
    else:
        blocking_count = len(p0_issues) + len(p1_issues)
        standards_passed = (len(standards_p0) + len(standards_p1)) == 0
        spec_passed = (len(spec_p0) + len(spec_p1)) == 0

    if blocking_count > 0:
        verdict = "CHANGES_REQUESTED"
    elif requested_verdict in ("APPROVED", "CHANGES_REQUESTED"):
        verdict = requested_verdict
    else:
        verdict = "APPROVED"

    review_file = tdir / f"03-review-r{round_num}.md"
    review_file.write_text(content + "\n", encoding="utf-8")

    rel = str(review_file.relative_to(workspace))
    rev_list: list[str] = state["artifacts"].setdefault("reviews", [])
    if rel not in rev_list:
        rev_list.append(rel)

    if verdict == "APPROVED" and blocking_count == 0:
        new_status = "APPROVED"
        next_round = round_num
    elif round_num >= max_rounds:
        new_status = "ESCALATED"
        next_round = round_num
    else:
        new_status = "CHANGES_REQUESTED"
        next_round = round_num + 1

    reviewer_session_id = args.get("reviewer_session_id")
    if reviewer_session_id:
        rev_sessions: list[str] = state.setdefault("sessions", {}).setdefault("reviewer_session_ids", [])
        sid = str(reviewer_session_id)
        if sid not in rev_sessions:
            rev_sessions.append(sid)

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
        "standards_p0_count": len(standards_p0),
        "spec_p0_count": len(spec_p0),
        "p1_count": len(p1_issues),
        "standards_p1_count": len(standards_p1),
        "spec_p1_count": len(spec_p1),
        "blocking_count": blocking_count,
        "p2_count": len(p2_issues),
        "p0_issues": p0_issues,
        "standards_p0_issues": standards_p0,
        "spec_p0_issues": spec_p0,
        "p1_issues": p1_issues,
        "standards_p1_issues": standards_p1,
        "spec_p1_issues": spec_p1,
        "p2_issues": p2_issues,
        "standards_p2_issues": standards_p2,
        "spec_p2_issues": spec_p2,
        "review_path": rel,
        "reviewed_at": utc_now_iso(),
    }
    state["updated_at"] = utc_now_iso()
    write_json(state_path, state)

    return {
        "ok": True,
        "task_id": tid,
        "reviewed_round": round_num,
        "next_round": next_round,
        "verdict": verdict,
        "blocking_policy": blocking_policy,
        "standards_passed": standards_passed,
        "spec_passed": spec_passed,
        "p0_count": len(p0_issues),
        "standards_p0_count": len(standards_p0),
        "spec_p0_count": len(spec_p0),
        "p1_count": len(p1_issues),
        "standards_p1_count": len(standards_p1),
        "spec_p1_count": len(spec_p1),
        "blocking_count": blocking_count,
        "p2_count": len(p2_issues),
        "p2_issues": p2_issues,
        "status": new_status,
        "must_bounce_back": new_status == "CHANGES_REQUESTED",
        "review_path": str(review_file),
        "relative_path": rel,
    }


def tool_get_workflow_state(args: dict[str, Any]) -> dict[str, Any]:
    workspace = resolve_workspace(args.get("workspace_path"))
    tid = resolve_task_id(workspace, args.get("task_id"))
    include_docs = bool(args.get("include_docs", True))
    raw_filter = args.get("docs_filter")

    tdir = task_dir(workspace, tid)
    state_path = tdir / "state.json"
    if not state_path.exists():
        raise FileNotFoundError(f"Workflow state not found: {state_path}")

    state = read_json(state_path)
    out: dict[str, Any] = {
        "ok": True,
        "task_id": tid,
        "agy_cli_available": bool(shutil.which("agy")),
        "state": state,
    }

    if include_docs:
        wanted = {"plan", "impl", "review"}
        if isinstance(raw_filter, list) and len(raw_filter) > 0:
            wanted = {str(x).strip().lower() for x in raw_filter}

        docs: dict[str, str | None] = {}
        if "plan" in wanted:
            plan_rel = state["artifacts"].get("plan_handoff")
            docs["plan_handoff"] = (
                (workspace / plan_rel).read_text(encoding="utf-8")
                if plan_rel and (workspace / plan_rel).exists()
                else None
            )
        if "impl" in wanted:
            impls = state["artifacts"].get("impl_handoffs") or []
            docs["latest_impl_handoff"] = (
                (workspace / impls[-1]).read_text(encoding="utf-8")
                if impls and (workspace / impls[-1]).exists()
                else None
            )
        if "review" in wanted:
            revs = state["artifacts"].get("reviews") or []
            docs["latest_review"] = (
                (workspace / revs[-1]).read_text(encoding="utf-8")
                if revs and (workspace / revs[-1]).exists()
                else None
            )
        out["docs"] = docs

    return out


def tool_list_workflows(args: dict[str, Any]) -> dict[str, Any]:
    workspace = resolve_workspace(args.get("workspace_path"))
    root = handoff_root(workspace)
    items: list[dict[str, Any]] = []
    if root.exists():
        for entry in sorted(root.iterdir(), reverse=True):
            sp = entry / "state.json"
            if entry.is_dir() and sp.exists():
                try:
                    st = read_json(sp)
                    items.append(
                        {
                            "task_id": st.get("task_id"),
                            "title": st.get("title"),
                            "tier": st.get("tier", "M"),
                            "profile": st.get("profile", "balanced"),
                            "status": st.get("status"),
                            "round": st.get("round"),
                            "max_rounds": st.get("max_rounds"),
                            "updated_at": st.get("updated_at"),
                        }
                    )
                except Exception:
                    continue
    return {"ok": True, "workspace_path": str(workspace), "workflows": items}


def build_cli_stage_command(
    agy_bin: str,
    stage: str,
    prompt: str,
    state: dict[str, Any],
    model_override: str | None = None,
    resume_reviewer: bool = False,
) -> list[str]:
    """Build exact `agy` CLI invocation honoring tier models & warm cache session reuse."""
    models = state.get("models") or {}
    stage_to_role = {
        "scout": "scout",
        "plan": "planner",
        "implement": "implementer",
        "fix": "implementer",
        "surgeon": "surgeon",
        "review": "reviewer",
        "review_standards": "standards_reviewer",
        "review_spec": "spec_reviewer",
    }
    role_key = stage_to_role[stage]
    raw_model = str(model_override or models.get(role_key) or models.get("reviewer") or "gemini-4-neon-medium").strip()
    cli_model = DISPLAY_TO_CLI_MODEL.get(raw_model) or TIER_ALIAS_TO_CLI_MODEL.get(raw_model.lower(), raw_model)

    cmd = [agy_bin, "-p", prompt, "--output-format", "json", "--model", cli_model]
    if stage in ("plan", "scout"):
        cmd.append("--mode=plan")
    elif stage == "fix":
        impl_sid = (state.get("sessions") or {}).get("implementer_session_id")
        if impl_sid:
            cmd.extend(["--resume", str(impl_sid)])
    elif stage in ("review", "review_standards", "review_spec") and resume_reviewer:
        rev_sids = (state.get("sessions") or {}).get("reviewer_session_ids") or []
        if rev_sids:
            cmd.extend(["--resume", str(rev_sids[-1])])
    return cmd


def tool_run_cli_stage(args: dict[str, Any]) -> dict[str, Any]:
    """Optional bridge for tier-routed model pinning via local `agy` CLI."""
    agy_bin = shutil.which("agy")
    if not agy_bin:
        return {
            "ok": False,
            "agy_cli_available": False,
            "error": (
                "Antigravity CLI (`agy`) is not installed on PATH. "
                "Use Antigravity App's native `/run-workflow` with "
                "`scripts/agy_pdd_workflow.py` or the modular `/plan-handoff`, "
                "`/impl-handoff`, `/review-handoff` skills instead."
            ),
        }

    workspace = resolve_workspace(args.get("workspace_path"))
    tid = resolve_task_id(workspace, args.get("task_id"))
    stage = str(args.get("stage", "")).strip().lower()
    prompt = str(args.get("prompt", "")).strip()
    timeout_sec = int(args.get("timeout_seconds") or 600)
    model_override = args.get("model")
    resume_reviewer = bool(args.get("resume_reviewer", False))

    valid_stages = ("scout", "plan", "implement", "fix", "surgeon", "review", "review_standards", "review_spec")
    if stage not in valid_stages:
        raise ValueError(f"stage must be one of: {', '.join(valid_stages)}")
    if not prompt:
        raise ValueError("prompt is required")

    tdir = task_dir(workspace, tid)
    state_path = tdir / "state.json"
    state = read_json(state_path)

    cmd = build_cli_stage_command(
        agy_bin=agy_bin,
        stage=stage,
        prompt=prompt,
        state=state,
        model_override=str(model_override) if model_override else None,
        resume_reviewer=resume_reviewer,
    )

    proc = subprocess.run(
        cmd,
        cwd=str(workspace),
        capture_output=True,
        text=True,
        timeout=timeout_sec,
    )

    parsed_out: Any = None
    session_id = None
    if proc.stdout.strip():
        try:
            parsed_out = json.loads(proc.stdout)
            if isinstance(parsed_out, dict):
                session_id = parsed_out.get("session_id") or parsed_out.get("conversation_id")
        except json.JSONDecodeError:
            parsed_out = proc.stdout.strip()

    if session_id:
        sessions = state.setdefault("sessions", {})
        if stage == "plan":
            sessions["planner_session_id"] = str(session_id)
        elif stage in ("review", "review_standards", "review_spec"):
            rev_sessions: list[str] = sessions.setdefault("reviewer_session_ids", [])
            if str(session_id) not in rev_sessions:
                rev_sessions.append(str(session_id))
        elif stage in ("implement", "fix"):
            sessions["implementer_session_id"] = str(session_id)
        state["updated_at"] = utc_now_iso()
        write_json(state_path, state)

    return {
        "ok": proc.returncode == 0,
        "agy_cli_available": True,
        "stage": stage,
        "command": cmd,
        "exit_code": proc.returncode,
        "session_id": session_id,
        "output": parsed_out,
        "stderr": proc.stderr.strip()[:2000],
    }


def tool_cleanup_workflow(args: dict[str, Any]) -> dict[str, Any]:
    workspace = resolve_workspace(args.get("workspace_path"))
    tid = resolve_task_id(workspace, args.get("task_id"))
    info = _cleanup_task_handoff(workspace, tid)
    return {
        "ok": True,
        "task_id": tid,
        "workspace_path": str(workspace),
        **info,
    }


def tool_finalize_workflow(args: dict[str, Any]) -> dict[str, Any]:
    workspace = resolve_workspace(args.get("workspace_path"))
    tid = resolve_task_id(workspace, args.get("task_id"))
    tdir = task_dir(workspace, tid)
    state_path = tdir / "state.json"
    if not state_path.exists():
        raise FileNotFoundError(f"Workflow state not found: {state_path}")

    state = read_json(state_path)
    if str(state.get("status") or "").upper() != "APPROVED":
        return {
            "ok": False,
            "task_id": tid,
            "status": "BLOCKED_NOT_APPROVED",
            "current_status": state.get("status"),
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_NOT_APPROVED",
            "cleaned": False,
            "error": f"finalize_workflow requires task status APPROVED, got {state.get('status')!r} for task_id={tid!r}.",
        }
    auto_commit = bool(args.get("auto_commit", True))
    auto_push = bool(args.get("auto_push", True))
    auto_cleanup = bool(args.get("auto_cleanup", True))
    commit_message = str(args.get("commit_message") or "").strip()

    git_baseline = state.get("git_baseline") or capture_git_baseline(workspace)
    initial_dirty = git_baseline.get("initial_dirty_files") or []
    is_git_repo = bool(git_baseline.get("is_git_repo", False))
    if not is_git_repo:
        rc_gw, _, _ = _run_git_raw(workspace, ["rev-parse", "--is-inside-work-tree"])
        is_git_repo = rc_gw == 0

    if not is_git_repo:
        clean_info = _cleanup_task_handoff(workspace, tid) if auto_cleanup else {"cleaned": False}
        res = {
            "ok": True,
            "task_id": tid,
            "status": "NON_GIT_CLEANED" if auto_cleanup else "NON_GIT_SKIPPED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_NON_GIT",
            "cleaned": bool(clean_info.get("cleaned", False)),
            "cleanup_detail": clean_info,
        }
        if not auto_cleanup:
            state["closeout"] = {**res, "updated_at": utc_now_iso()}
            state["updated_at"] = utc_now_iso()
            write_json(state_path, state)
        return res

    git_summary = capture_git_summary(
        workspace,
        initial_dirty,
        git_baseline=git_baseline,
        known_task_files=_collect_known_task_files(state),
        current_task_id=tid,
        planned_files=(state.get("plan_contract") or {}).get("planned_files") or [],
        owned_files=state.get("owned_files"),
        owned_file_hashes=state.get("owned_file_hashes"),
    )
    task_files = list(git_summary.get("changed_files") or [])
    untracked_files = list(git_summary.get("untracked_files") or [])
    sibling_excluded_files = list(git_summary.get("sibling_excluded_files") or [])
    sibling_excluded_map = dict(git_summary.get("sibling_excluded_map") or {})
    external_excluded_files = list(git_summary.get("external_excluded_files") or [])
    equivalent_shared_files = list(git_summary.get("equivalent_shared_files") or [])
    equivalent_shared_map = dict(git_summary.get("equivalent_shared_map") or {})
    cleaned_untracked_owned_files = list(git_summary.get("cleaned_untracked_owned_files") or [])
    sibling_conflict_files = list(git_summary.get("sibling_conflict_files") or [])
    sibling_conflict_map = dict(git_summary.get("sibling_conflict_map") or {})
    externally_modified_files = list(git_summary.get("externally_modified_task_files") or [])
    conflict_files = sorted(set([*sibling_conflict_files, *externally_modified_files]))
    sibling_tasks = sorted({t for tids in sibling_conflict_map.values() for t in tids})
    overlap_meta = {
        "head_drifted": bool(git_summary.get("head_drifted", False)),
        "overlap_included_files": list(git_summary.get("overlap_included_files") or []),
        "overlap_reasons": dict(git_summary.get("overlap_reasons") or {}),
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
            "ok": False,
            "task_id": tid,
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
            **overlap_meta,
        }
        state["closeout"] = {**res, "updated_at": utc_now_iso()}
        state["updated_at"] = utc_now_iso()
        write_json(state_path, state)
        return res

    if not task_files:
        clean_info = _cleanup_task_handoff(workspace, tid) if auto_cleanup else {"cleaned": False}
        res = {
            "ok": True,
            "task_id": tid,
            "status": "NO_CHANGES_CLEANED" if auto_cleanup else "NO_CHANGES_SKIPPED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_NO_CHANGES",
            "cleaned": bool(clean_info.get("cleaned", False)),
            "cleanup_detail": clean_info,
            **overlap_meta,
        }
        if not auto_cleanup:
            state["closeout"] = {**res, "updated_at": utc_now_iso()}
            state["updated_at"] = utc_now_iso()
            write_json(state_path, state)
        return res

    secret_hits = sorted({f for f in [*task_files, *untracked_files] if _is_secret_file_path(f)})
    if secret_hits:
        res = {
            "ok": False,
            "task_id": tid,
            "status": "BLOCKED_SECRET_FILE",
            "secret_files": secret_hits,
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_BLOCKED",
            "cleaned": False,
            "error": f"Refusing to commit potential secret file(s): {', '.join(secret_hits)}",
            **overlap_meta,
        }
        state["closeout"] = {**res, "updated_at": utc_now_iso()}
        state["updated_at"] = utc_now_iso()
        write_json(state_path, state)
        return res

    if not auto_commit:
        res = {
            "ok": True,
            "task_id": tid,
            "status": "COMMIT_SKIPPED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_DISABLED",
            "cleaned": False,
            **overlap_meta,
        }
        state["closeout"] = {**res, "updated_at": utc_now_iso()}
        state["updated_at"] = utc_now_iso()
        write_json(state_path, state)
        return res

    if not commit_message:
        req_text = str(state.get("requirement") or state.get("title") or tid)
        ai_model = (
            str(state.get("primary_implementer_model") or "").strip()
            or (state.get("model_display_names") or {}).get("implementer")
            or (state.get("models") or {}).get("implementer")
            or "Gemini Helium (High)"
        )
        fb_data = _build_commit_message_fallback(req_text, task_files, tid)
        commit_message = _assemble_commit_message(fb_data, ai_model)

    rc_cached, cached_out, _ = _run_git_raw(workspace, ["diff", "--cached", "--name-only"])
    cached_files = [line.strip() for line in cached_out.splitlines() if line.strip()] if rc_cached == 0 else []
    unrelated_staged = [f for f in cached_files if not _path_in_task_files(f, task_files)]

    rc_idx, idx_out, _ = _run_git_raw(workspace, ["ls-files"])
    index_files = {line.strip() for line in idx_out.splitlines() if line.strip()} if rc_idx == 0 else set()
    stageable_files = [
        p for p in task_files
        if (workspace / p).exists() or (workspace / p).is_symlink() or p in index_files
    ] if rc_idx == 0 else task_files
    if stageable_files:
        rc_add, add_out, add_err = _run_git_raw(workspace, ["add", "-A", "--", *stageable_files], timeout=30)
    else:
        rc_add, add_out, add_err = 0, "", ""
    if rc_add != 0:
        err_msg = (add_err or add_out).strip()[:2000]
        res = {
            "ok": False,
            "task_id": tid,
            "status": "COMMIT_FAILED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_COMMIT_FAILED",
            "cleaned": False,
            "error": f"git add failed: {err_msg}",
            **overlap_meta,
        }
        state["closeout"] = {**res, "updated_at": utc_now_iso()}
        state["updated_at"] = utc_now_iso()
        write_json(state_path, state)
        return res

    commit_cmd = (
        ["commit", "--only", "-m", commit_message, "--", *task_files]
        if unrelated_staged
        else ["commit", "-m", commit_message]
    )
    rc_cm, cm_out, cm_err = _run_git_raw(workspace, commit_cmd, timeout=60)
    if rc_cm != 0:
        err_msg = (cm_err or cm_out).strip()[:2000]
        res = {
            "ok": False,
            "task_id": tid,
            "status": "COMMIT_FAILED",
            "committed": False,
            "commit_sha": "",
            "push_status": "SKIPPED_COMMIT_FAILED",
            "cleaned": False,
            "error": f"git commit failed: {err_msg}",
            **overlap_meta,
        }
        state["closeout"] = {**res, "updated_at": utc_now_iso()}
        state["updated_at"] = utc_now_iso()
        write_json(state_path, state)
        return res

    rc_sha, sha_out, _ = _run_git_raw(workspace, ["rev-parse", "--short", "HEAD"])
    commit_sha = sha_out.strip() if rc_sha == 0 else ""

    push_status = "SKIPPED_DISABLED"
    push_error = ""
    if auto_push:
        rc_rem, rem_out, _ = _run_git_raw(workspace, ["remote"])
        remotes = [r.strip() for r in rem_out.splitlines() if r.strip()] if rc_rem == 0 else []
        if not remotes:
            push_status = "SKIPPED_NO_REMOTE"
        else:
            rc_up, up_out, _ = _run_git_raw(workspace, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
            if rc_up == 0 and up_out.strip():
                push_cmd = ["push"]
            else:
                rc_br, br_out, _ = _run_git_raw(workspace, ["rev-parse", "--abbrev-ref", "HEAD"])
                cur_branch = br_out.strip() if rc_br == 0 else ""
                if not cur_branch or cur_branch == "HEAD":
                    push_cmd = []
                    push_status = "PUSH_FAILED"
                    push_error = "Detached HEAD: cannot push without branch name"
                else:
                    target_remote = "origin" if "origin" in remotes else remotes[0]
                    push_cmd = ["push", "-u", target_remote, cur_branch]
            if push_cmd:
                rc_p, p_out, p_err = _run_git_raw(workspace, push_cmd, timeout=60)
                if rc_p == 0:
                    push_status = "PUSHED"
                else:
                    push_status = "PUSH_FAILED"
                    push_error = (p_err or p_out).strip()[:2000]

    clean_info = _cleanup_task_handoff(workspace, tid) if auto_cleanup else {"cleaned": False}
    final_status = "PUSH_FAILED" if push_status == "PUSH_FAILED" else "COMPLETED"
    res = {
        "ok": final_status == "COMPLETED",
        "task_id": tid,
        "status": final_status,
        "committed": True,
        "commit_sha": commit_sha,
        "commit_message": commit_message,
        "push_status": push_status,
        "push_error": push_error,
        "cleaned": bool(clean_info.get("cleaned", False)),
        "cleanup_detail": clean_info,
        "committed_files": task_files,
        **overlap_meta,
    }
    try:
        obs_mod = _load_observability_module()
        if obs_mod is not None:
            tdir_tel = _resolve_mcp_telemetry_dir(str(args.get("telemetry_dir") or ""))
            ev_list = obs_mod.read_events_jsonl(tdir / "events.jsonl") if tdir.exists() else []
            rec = obs_mod.build_run_ledger_record(
                run_id=f"{tid}@mcp-finalize",
                task_id=tid,
                workspace_root=workspace,
                state=state,
                closeout_result=res,
                final_review=state.get("last_review") if isinstance(state.get("last_review"), dict) else {},
                events=ev_list,
            )
            obs_mod.append_run_ledger(tdir_tel, rec, events=ev_list)
    except Exception:
        pass
    if not auto_cleanup:
        state["closeout"] = {**res, "updated_at": utc_now_iso()}
        state["updated_at"] = utc_now_iso()
        write_json(state_path, state)
    return res


def tool_get_workflow_observability(args: dict[str, Any]) -> dict[str, Any]:
    obs_mod = _load_observability_module()
    if obs_mod is None:
        return {"ok": False, "error": "observability module unavailable"}
    explicit_ws = str(args.get("workspace_path") or "").strip()
    workspace = resolve_workspace(explicit_ws or None)
    tdir_tel = _resolve_mcp_telemetry_dir(str(args.get("telemetry_dir") or ""))
    requested_tid = str(args.get("task_id") or "").strip()
    events_limit = int(args.get("events_limit", 100))
    runs_limit = int(args.get("runs_limit", 20))

    active_runs = obs_mod.list_active_runs(tdir_tel)
    live_status: dict[str, Any] | None = None
    events: list[dict[str, Any]] = []
    state_obj: dict[str, Any] | None = None
    resolved_tid = requested_tid

    if not resolved_tid:
        # 1) Try local workspace active pointer first if explicit workspace or local .handoff exists
        try:
            resolved_tid = resolve_task_id(workspace, None)
        except Exception:
            resolved_tid = ""
        # 2) If opened globally (no workspace_path) and no local .handoff, auto-pick latest active run across workspaces
        if not resolved_tid and active_runs:
            top_active = active_runs[0]
            resolved_tid = str(top_active.get("task_id") or "")
            live_status = top_active
            act_ws = str(top_active.get("workspace_path") or "").strip()
            if act_ws and Path(act_ws).is_dir():
                workspace = Path(act_ws).resolve()

    if resolved_tid:
        tdir_task = task_dir(workspace, resolved_tid)
        sp = tdir_task / "state.json"
        if sp.is_file():
            try:
                state_obj = read_json(sp)
            except Exception:
                state_obj = None
        lsp = tdir_task / "live-status.json"
        if lsp.is_file():
            try:
                live_status = read_json(lsp)
            except Exception:
                pass
        if live_status is None:
            for ar in active_runs:
                if ar.get("task_id") == resolved_tid:
                    live_status = ar
                    break
        ev_file = tdir_task / "events.jsonl"
        if ev_file.is_file():
            events = obs_mod.read_events_jsonl(ev_file, limit=events_limit)
        else:
            safe_id = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in resolved_tid)
            events = obs_mod.read_events_jsonl(tdir_tel / "events" / f"{safe_id}.jsonl", limit=events_limit)

    ledger_summary = obs_mod.query_runs_ledger(
        tdir_tel,
        workspace=str(workspace) if bool(args.get("workspace_only", False)) else "",
        profile=str(args.get("profile") or ""),
        tier=str(args.get("tier") or ""),
        limit=runs_limit,
    )
    # 3) If still no resolved_tid (no active run), fall back to the most recent archived run so panel is populated
    if not resolved_tid and (ledger_summary.get("recent_runs") or []):
        latest = ledger_summary["recent_runs"][0]
        resolved_tid = str(latest.get("task_id") or "")
        if resolved_tid:
            safe_id = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in resolved_tid)
            events = obs_mod.read_events_jsonl(tdir_tel / "events" / f"{safe_id}.jsonl", limit=events_limit)

    sessions_src = (state_obj or {}).get("sessions")
    if not sessions_src and resolved_tid:
        for r in ledger_summary.get("recent_runs") or []:
            if r.get("task_id") == resolved_tid:
                sessions_src = r.get("sessions")
                break
    session_links = obs_mod.collect_session_links(sessions_src)

    return {
        "ok": True,
        "task_id": resolved_tid,
        "workspace_path": str(workspace),
        "telemetry_dir": str(tdir_tel),
        "active_runs": active_runs,
        "live_status": live_status,
        "session_links": session_links,
        "events_count": len(events),
        "events": events,
        "ledger_summary": ledger_summary,
        "settings": obs_mod.load_settings(tdir_tel),
    }


def tool_open_observability_panel(args: dict[str, Any]) -> dict[str, Any]:
    """Entrypoint tool for Antigravity MCP App (aux_pane & global sidebar)."""
    return tool_get_workflow_observability(args or {})


def tool_save_observability_settings(args: dict[str, Any]) -> dict[str, Any]:
    """App-only tool called from the MCP App Settings tab to persist Layer 1/2 config."""
    obs_mod = _load_observability_module()
    if obs_mod is None:
        return {"ok": False, "error": "observability module unavailable"}
    tdir_tel = _resolve_mcp_telemetry_dir(str((args or {}).get("telemetry_dir") or ""))
    saved = obs_mod.save_settings(args or {}, telemetry_dir=tdir_tel)
    return {
        "ok": True,
        "telemetry_dir": str(tdir_tel),
        "settings": saved,
    }


def tool_test_observability_notification(args: dict[str, Any]) -> dict[str, Any]:
    """App-only tool called from the MCP App Settings tab to test notification channels."""
    obs_mod = _load_observability_module()
    if obs_mod is None:
        return {"ok": False, "error": "observability module unavailable"}
    tdir_tel = _resolve_mcp_telemetry_dir(str((args or {}).get("telemetry_dir") or ""))
    cfg = obs_mod.load_settings(tdir_tel)
    a = args or {}
    disp = obs_mod.NotificationDispatcher(
        webhook_url=str(a.get("notify_webhook_url") if a.get("notify_webhook_url") is not None else cfg.get("notify_webhook_url", "")),
        notify_macos=bool(a.get("notify_macos") if a.get("notify_macos") is not None else cfg.get("notify_macos", False)),
        notify_cmd=str(a.get("notify_cmd") if a.get("notify_cmd") is not None else cfg.get("notify_cmd", "")),
        notify_events=["all"],
        timeout_seconds=float(a.get("notify_timeout_seconds") or cfg.get("notify_timeout_seconds", 5.0)),
    )
    if not disp.enabled:
        return {
            "ok": True,
            "sent": False,
            "channels": [],
            "message": "未开启任何通知通道（请先勾选 macOS 通知或填写 Webhook / 自定义命令）",
        }
    res = disp.dispatch(
        "workflow_end",
        "AGY PDD 测试通知",
        "这是一条来自 AGY PDD 观测与设置面板的测试消息。",
        task_id="test-notification",
        status="TEST",
        payload={"test": True},
    )
    return {"ok": True, **res}


def tool_render_observability_dashboard(args: dict[str, Any]) -> dict[str, Any]:
    obs_mod = _load_observability_module()
    if obs_mod is None:
        return {"ok": False, "error": "observability module unavailable"}
    obs_data = tool_get_workflow_observability(args)
    if not obs_data.get("ok"):
        return obs_data
    tdir_tel = Path(obs_data["telemetry_dir"])
    summary = obs_data["ledger_summary"]
    resolved_tid = str(obs_data.get("task_id") or "")
    current_task: dict[str, Any] | None = None
    if resolved_tid:
        for r in summary.get("recent_runs") or []:
            if r.get("task_id") == resolved_tid:
                current_task = r
                break
    if current_task is None and obs_data.get("live_status"):
        current_task = dict(obs_data["live_status"])
    html_doc = obs_mod.render_observability_dashboard_html(
        current_task=current_task,
        events=obs_data.get("events") or [],
        ledger_summary=summary,
    )
    explicit_out = str(args.get("output_path") or "").strip()
    if explicit_out:
        out_path = Path(explicit_out).expanduser().resolve()
    else:
        fname = f"dashboard-{resolved_tid}.html" if resolved_tid else "dashboard.html"
        safe_fname = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in fname)
        out_path = (tdir_tel / safe_fname).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_doc, encoding="utf-8")
    res: dict[str, Any] = {
        "ok": True,
        "task_id": resolved_tid,
        "dashboard_path": str(out_path),
        "session_links": obs_data.get("session_links") or [],
        "total_runs": summary.get("total_runs", 0),
        "overall_cache_hit_rate": summary.get("overall_cache_hit_rate", 0.0),
        "total_eff_in": summary.get("total_eff_in", 0),
    }
    if bool(args.get("include_html", False)):
        res["html"] = html_doc
    return res


TOOLS: list[dict[str, Any]] = [
    {
        "name": "init_workflow",
        "description": "Initialize a new AGY PDD workflow under <workspace>/.handoff/<task-id>/ with tier-routed models, git baseline, and repo standards discovery.",
        "inputSchema": {
            "type": "object",
            "required": ["requirement"],
            "properties": {
                "workspace_path": {"type": "string", "description": "Repository root path (defaults to cwd)."},
                "requirement": {"type": "string", "description": "User feature or bug-fix requirement."},
                "title": {"type": "string", "description": "Optional short human-readable task title."},
                "task_id": {"type": "string", "description": "Optional custom kebab-case task identifier."},
                "tier": {"type": "string", "enum": ["auto", "S", "M", "L"], "default": "auto"},
                "profile": {"type": "string", "enum": ["economy", "balanced", "lean", "quality"], "default": "balanced"},
                "blocking_policy": {"type": "string", "enum": ["P0+P1", "P0"], "default": "P0+P1"},
                "max_rounds": {"type": "integer", "default": 3, "minimum": 1, "maximum": 10},
            },
        },
    },
    {
        "name": "save_plan_handoff",
        "description": (
            "Save Stage 1 Plan Handoff markdown to 01-plan-handoff.md with deterministic contract validation "
            "and advance state to READY_FOR_IMPL. Contract requirements to pass on the first call: "
            "(1) content MUST include numbered acceptance criteria formatted as AC-1, AC-2, ...; "
            "(2) planned_files must list existing workspace-relative paths or prefix newly created files with 'new:'; "
            "(3) verify commands must be real executable commands (no placeholders, no pytest boolean operators 'not'/'and'/'or' inside unittest -k)."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["content"],
            "properties": {
                "workspace_path": {"type": "string"},
                "task_id": {"type": "string"},
                "content": {
                    "type": "string",
                    "description": "Full Markdown content of 01-plan-handoff.md. MUST include numbered acceptance criteria (AC-1, AC-2, ...) to pass deterministic contract validation on the first call.",
                },
                "tier": {"type": "string", "enum": ["S", "M", "L"], "description": "Optional tier refinement after exploring repo."},
                "planned_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": "Workspace-relative target files; prefix newly created files with 'new:' (e.g. 'new:src/foo.py').",
                },
                "verify_commands": {"type": "array", "items": {"type": "string"}, "default": []},
                "fast_verify_commands": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": "Real executable targeted test/lint commands (no placeholders; avoid pytest booleans inside unittest -k).",
                },
                "full_verify_commands": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": "Real executable full-suite verification commands run by Phase 3.5 Local Gate (no placeholders).",
                },
                "parallel_groups": {"type": "array", "items": {"type": "object"}, "default": []},
                "target_ranges": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": "Optional target code line ranges (e.g. 'src/foo.py:100-180') for 0-token Work R1 pre-injection.",
                },
                "planner_session_id": {"type": "string"},
            },
        },
    },
    {
        "name": "save_impl_handoff",
        "description": "Save Stage 3 Implementation Handoff markdown (auto-appending staged+unstaged+untracked git summary and out-of-plan file warnings) and advance state to READY_FOR_REVIEW.",
        "inputSchema": {
            "type": "object",
            "required": ["content"],
            "properties": {
                "workspace_path": {"type": "string"},
                "task_id": {"type": "string"},
                "round": {"type": "integer", "minimum": 1},
                "content": {"type": "string", "description": "Full Markdown content of 02-impl-handoff-r<round>.md."},
                "tests_passed": {"type": "boolean", "default": True},
                "include_git_summary": {"type": "boolean", "default": True},
                "implementer_session_id": {"type": "string"},
            },
        },
    },
    {
        "name": "save_review_report",
        "description": "Save Stage 4 Dual-Axis (Standards + Spec) Review Report with union-merged axis counts and deterministic blocking gate.",
        "inputSchema": {
            "type": "object",
            "required": ["content", "verdict"],
            "properties": {
                "workspace_path": {"type": "string"},
                "task_id": {"type": "string"},
                "round": {"type": "integer", "minimum": 1},
                "verdict": {"type": "string", "enum": ["APPROVED", "CHANGES_REQUESTED"]},
                "blocking_policy": {"type": "string", "enum": ["P0+P1", "P0"]},
                "p0_issues": {"type": "array", "items": {"type": "string"}, "default": []},
                "standards_p0_issues": {"type": "array", "items": {"type": "string"}, "default": []},
                "spec_p0_issues": {"type": "array", "items": {"type": "string"}, "default": []},
                "p1_issues": {"type": "array", "items": {"type": "string"}, "default": []},
                "standards_p1_issues": {"type": "array", "items": {"type": "string"}, "default": []},
                "spec_p1_issues": {"type": "array", "items": {"type": "string"}, "default": []},
                "p2_issues": {"type": "array", "items": {"type": "string"}, "default": []},
                "standards_p2_issues": {"type": "array", "items": {"type": "string"}, "default": []},
                "spec_p2_issues": {"type": "array", "items": {"type": "string"}, "default": []},
                "inherit_previous_p2": {
                    "type": "boolean",
                    "description": "Whether to inherit and deduplicate previous round's p2_issues (defaults to true for round >= 2, false for round == 1).",
                },
                "reviewer_session_id": {"type": "string"},
                "content": {"type": "string", "description": "Full Markdown content of 03-review-r<round>.md."},
            },
        },
    },
    {
        "name": "get_workflow_state",
        "description": "Retrieve workflow state.json and optionally selected Handoff documents (use docs_filter to avoid redundant context bloat).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_path": {"type": "string"},
                "task_id": {"type": "string"},
                "include_docs": {"type": "boolean", "default": True},
                "docs_filter": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["plan", "impl", "review"]},
                    "description": "Optional subset of documents to load (e.g. ['review'] for R2 fixes).",
                },
            },
        },
    },
    {
        "name": "list_workflows",
        "description": "List all AGY PDD workflows in <workspace>/.handoff/.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_path": {"type": "string"},
            },
        },
    },
    {
        "name": "run_cli_stage",
        "description": "Optional: Execute a workflow stage via local `agy` CLI using tier-configured models from state.json (with optional model override and warm reviewer reuse on R2+).",
        "inputSchema": {
            "type": "object",
            "required": ["stage", "prompt"],
            "properties": {
                "workspace_path": {"type": "string"},
                "task_id": {"type": "string"},
                "stage": {
                    "type": "string",
                    "enum": ["scout", "plan", "implement", "fix", "surgeon", "review", "review_standards", "review_spec"],
                },
                "prompt": {"type": "string"},
                "model": {"type": "string", "description": "Optional explicit model display name or CLI ID override."},
                "resume_reviewer": {"type": "boolean", "default": False, "description": "Reuse persistent independent reviewer session on R2+ for prefix cache hit."},
                "timeout_seconds": {"type": "integer", "default": 600},
            },
        },
    },
    {
        "name": "cleanup_workflow",
        "description": "Deterministically remove .handoff/<task-id>/, clear matching .active-workflow.json, and remove empty .handoff/ directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_path": {"type": "string"},
                "task_id": {"type": "string"},
            },
        },
    },
    {
        "name": "finalize_workflow",
        "description": "Deterministic 0-token safe closeout: secret guard, baseline-isolated staging/commit (--only when unrelated staged files exist), safe push (-u if no upstream), and cleanup ONLY after commit succeeds.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_path": {"type": "string"},
                "task_id": {"type": "string"},
                "commit_message": {"type": "string", "description": "Optional Conventional Commit message; falls back to 0-token Chinese template if omitted."},
                "auto_commit": {"type": "boolean", "default": True},
                "auto_push": {"type": "boolean", "default": True},
                "auto_cleanup": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "open_observability_panel",
        "title": "AGY PDD 观测",
        "description": "Open the interactive AGY PDD Observability & Notification Settings UI panel in Antigravity (side pane or full-page sidebar).",
        "_meta": {
            "ui": {"resourceUri": OBSERVABILITY_APP_URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "aux_pane", "title": "AGY PDD 观测与设置"},
                    {"type": "global", "title": "AGY PDD 观测"},
                ]
            },
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_path": {"type": "string"},
                "task_id": {"type": "string"},
                "telemetry_dir": {"type": "string"},
            },
        },
    },
    {
        "name": "save_observability_settings",
        "title": "Save AGY PDD Observability Settings",
        "description": "App-only: persist Layer 1/2 observability and notification settings to settings.json.",
        "_meta": {"ui": {"visibility": ["app"]}},
        "inputSchema": {
            "type": "object",
            "properties": {
                "telemetry_dir": {"type": "string"},
                "observability_enabled": {"type": "boolean"},
                "notify_macos": {"type": "boolean"},
                "notify_webhook_url": {"type": "string"},
                "notify_cmd": {"type": "string"},
                "notify_events": {"type": "array", "items": {"type": "string"}},
                "notify_timeout_seconds": {"type": "number"},
            },
        },
    },
    {
        "name": "test_observability_notification",
        "title": "Test AGY PDD Notification",
        "description": "App-only: send a test notification through configured Layer 2 channels.",
        "_meta": {"ui": {"visibility": ["app"]}},
        "inputSchema": {
            "type": "object",
            "properties": {
                "telemetry_dir": {"type": "string"},
                "notify_macos": {"type": "boolean"},
                "notify_webhook_url": {"type": "string"},
                "notify_cmd": {"type": "string"},
                "notify_timeout_seconds": {"type": "number"},
            },
        },
    },
    {
        "name": "get_workflow_observability",
        "description": "Read-only observability inspection: returns live workflow status (live-status.json), structured event timeline (events.jsonl), clickable conversation:// subagent links, and cross-run ledger summary (runs.jsonl).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_path": {"type": "string"},
                "task_id": {"type": "string"},
                "telemetry_dir": {"type": "string"},
                "workspace_only": {"type": "boolean", "default": False},
                "profile": {"type": "string"},
                "tier": {"type": "string"},
                "events_limit": {"type": "integer", "default": 100},
                "runs_limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "render_observability_dashboard",
        "description": "Render a self-contained zero-CDN interactive HTML observability dashboard (phase timeline, model/cache bars, subagent conversation:// links, and filterable cross-run history) to disk.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_path": {"type": "string"},
                "task_id": {"type": "string"},
                "telemetry_dir": {"type": "string"},
                "workspace_only": {"type": "boolean", "default": False},
                "output_path": {"type": "string"},
                "include_html": {"type": "boolean", "default": False},
            },
        },
    },
]

TOOL_HANDLERS = {
    "init_workflow": tool_init_workflow,
    "save_plan_handoff": tool_save_plan_handoff,
    "save_impl_handoff": tool_save_impl_handoff,
    "save_review_report": tool_save_review_report,
    "get_workflow_state": tool_get_workflow_state,
    "list_workflows": tool_list_workflows,
    "run_cli_stage": tool_run_cli_stage,
    "cleanup_workflow": tool_cleanup_workflow,
    "finalize_workflow": tool_finalize_workflow,
    "open_observability_panel": tool_open_observability_panel,
    "save_observability_settings": tool_save_observability_settings,
    "test_observability_notification": tool_test_observability_notification,
    "get_workflow_observability": tool_get_workflow_observability,
    "render_observability_dashboard": tool_render_observability_dashboard,
}


def send_response(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_request(req: dict[str, Any]) -> None:
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}

    if req_id is None:
        return

    if method == "initialize":
        send_response(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": SERVER_INFO,
                },
            }
        )
        return

    if method == "ping":
        send_response({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return

    if method == "resources/list":
        send_response(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "resources": [
                        {
                            "uri": OBSERVABILITY_APP_URI,
                            "name": "AGY PDD Observability & Settings",
                            "description": "Interactive AGY PDD observability dashboard and Layer 2 notification settings UI.",
                            "mimeType": OBSERVABILITY_APP_MIME,
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                },
            }
        )
        return

    if method == "resources/read":
        uri = str(params.get("uri") or "")
        if uri != OBSERVABILITY_APP_URI:
            send_response(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown resource URI: {uri}"},
                }
            )
            return
        send_response(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "contents": [
                        {
                            "uri": OBSERVABILITY_APP_URI,
                            "mimeType": OBSERVABILITY_APP_MIME,
                            "text": _load_observability_app_html(),
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                },
            }
        )
        return

    if method == "tools/list":
        send_response({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        return

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        handler = TOOL_HANDLERS.get(name)
        if not handler:
            send_response(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }
            )
            return
        try:
            payload = handler(arguments)
            send_response(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(payload, ensure_ascii=False, indent=2),
                            }
                        ],
                        "structuredContent": payload,
                        "isError": not bool(payload.get("ok", True)),
                    },
                }
            )
        except Exception as exc:
            send_response(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                        "isError": True,
                    },
                }
            )
        return

    send_response(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    )


def main() -> None:
    global PLUGIN_DATA_DIR
    parser = argparse.ArgumentParser(description="AGY PDD MCP stdio server")
    parser.add_argument("--data-dir", default=os.environ.get("PLUGIN_DATA", ""), help="Persistent plugin data dir")
    parsed = parser.parse_args()
    if parsed.data_dir:
        PLUGIN_DATA_DIR = Path(parsed.data_dir).expanduser().resolve()

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(req, dict):
            handle_request(req)


if __name__ == "__main__":
    main()
