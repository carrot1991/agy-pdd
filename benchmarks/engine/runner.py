"""Four-stage benchmark execution engine for agy-pdd (T-08).

Pipeline stages:
  1. ``prepare_case_run``: isolate workspace, resolve arm/script/prompt/args, write ``run_manifest.json``.
  2. ``execute_case_run``: invoke ``agy`` CLI in a new process group with timeout teardown.
  3. ``grade_case_run``: run objective grading + transcript/state analysis, write ``result.json``.
  4. ``run_benchmark``: orchestrate ``cases x arms x repeats`` with incremental checkpointing.

Zero external dependencies: Python 3.9+ standard library only.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from benchmarks.engine.grader import grade_workspace
from benchmarks.engine.repo_adapter import (
    ExportedWorkflowScript,
    PreparedWorkspace,
    cleanup_workspace,
    export_workflow_script,
    prepare_workspace,
    resolve_repo_source_path,
)
from benchmarks.engine.schema import (
    ArmSpec,
    BenchmarkRunSummary,
    CaseRunRecord,
    CaseSpec,
    GradeResult,
    SCHEMA_VERSION,
    load_pricing_config,
    parse_arm_spec,
    validate_case_spec,
)
from benchmarks.engine.transcript_analyzer import RunAnalysisResult, analyze_run

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CASES_DIR = REPO_ROOT / "benchmarks" / "cases"
DEFAULT_RUNS_DIR = REPO_ROOT / "benchmarks" / "runs"
DEFAULT_WORKFLOW_SCRIPT = REPO_ROOT / "scripts" / "agy_pdd_workflow.py"
DEFAULT_BASELINE_ARM = "baseline:neon-high"
DEFAULT_ARMS: tuple[str, ...] = ("baseline:neon-high", "pdd:balanced")
DEFAULT_LEAN_WRAPPER_MODEL = "helium-low"
DEFAULT_LEAN_WRAPPER_AGENT = "pdd-lean-launcher"

_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_CONVERSATION_ID_KEYS = (
    "conversation_id",
    "conversationId",
    "session_id",
    "sessionId",
)
_EFFORT_SUFFIXES = ("xhigh", "high", "medium", "low")


class RunnerError(RuntimeError):
    """Raised when benchmark discovery, preparation, execution, or grading fails."""


@dataclass
class DiscoveredCase:
    """Validated benchmark case paired with its directory on disk."""

    case_spec: CaseSpec
    case_dir: Path


@dataclass
class PreparedCaseRun:
    """Materialized isolated run ready for CLI execution or manual Desktop UI handoff."""

    case_spec: CaseSpec
    case_dir: Path
    arm: ArmSpec
    run_dir: Path
    repeat_index: int
    workspace_dir: Path
    temp_root: Path
    bare_remote_dir: Path | None
    repo_mode: str
    base_commit: str
    script_path: Path | None
    script_temp_dir: Path | None
    script_git_ref: str | None
    script_commit: str | None
    prompt: str
    workflow_args: dict[str, Any]
    cli_args: list[str]
    timeout_seconds: int
    manifest_path: Path
    env_overrides: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "case_id": self.case_spec.case_id,
            "case_spec": self.case_spec.to_dict(),
            "case_dir": str(self.case_dir),
            "arm": self.arm.to_dict(),
            "run_dir": str(self.run_dir),
            "repeat_index": self.repeat_index,
            "workspace_dir": str(self.workspace_dir),
            "temp_root": str(self.temp_root),
            "bare_remote_dir": str(self.bare_remote_dir) if self.bare_remote_dir else None,
            "repo_mode": self.repo_mode,
            "base_commit": self.base_commit,
            "script_path": str(self.script_path) if self.script_path else None,
            "script_temp_dir": str(self.script_temp_dir) if self.script_temp_dir else None,
            "script_git_ref": self.script_git_ref,
            "script_commit": self.script_commit,
            "prompt": self.prompt,
            "workflow_args": dict(self.workflow_args),
            "cli_args": list(self.cli_args),
            "timeout_seconds": self.timeout_seconds,
            "manifest_path": str(self.manifest_path),
            "env_overrides": dict(self.env_overrides),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PreparedCaseRun:
        if not isinstance(data, Mapping):
            raise RunnerError("manifest root must be a JSON object")
        case_spec = validate_case_spec(dict(data["case_spec"]))
        arm = ArmSpec.from_dict(dict(data["arm"]))
        bare_raw = data.get("bare_remote_dir")
        script_raw = data.get("script_path")
        script_tmp_raw = data.get("script_temp_dir")
        return cls(
            case_spec=case_spec,
            case_dir=Path(str(data["case_dir"])),
            arm=arm,
            run_dir=Path(str(data["run_dir"])),
            repeat_index=int(data.get("repeat_index", 0)),
            workspace_dir=Path(str(data["workspace_dir"])),
            temp_root=Path(str(data["temp_root"])),
            bare_remote_dir=Path(str(bare_raw)) if bare_raw else None,
            repo_mode=str(data.get("repo_mode", "fixture")),
            base_commit=str(data.get("base_commit", "")),
            script_path=Path(str(script_raw)) if script_raw else None,
            script_temp_dir=Path(str(script_tmp_raw)) if script_tmp_raw else None,
            script_git_ref=(
                str(data["script_git_ref"]) if data.get("script_git_ref") is not None else None
            ),
            script_commit=(
                str(data["script_commit"]) if data.get("script_commit") is not None else None
            ),
            prompt=str(data.get("prompt", "")),
            workflow_args=dict(data.get("workflow_args") or {}),
            cli_args=[str(x) for x in (data.get("cli_args") or [])],
            timeout_seconds=int(data.get("timeout_seconds", case_spec.timeout_seconds)),
            manifest_path=Path(str(data["manifest_path"])),
            env_overrides={
                str(k): str(v)
                for k, v in (data.get("env_overrides") or {}).items()
                if isinstance(k, str) and isinstance(v, str)
            },
        )


@dataclass
class ExecutionOutcome:
    """Result metadata recorded by ``execute_case_run``."""

    status: str
    returncode: int | None
    duration_seconds: float
    conversation_id: str | None = None
    stdout_path: Path | None = None
    stderr_path: Path | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "returncode": self.returncode,
            "duration_seconds": round(self.duration_seconds, 4),
            "conversation_id": self.conversation_id,
            "stdout_path": str(self.stdout_path) if self.stdout_path else None,
            "stderr_path": str(self.stderr_path) if self.stderr_path else None,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExecutionOutcome:
        return cls(
            status=str(data.get("status", "error")),
            returncode=(
                int(data["returncode"]) if data.get("returncode") is not None else None
            ),
            duration_seconds=float(data.get("duration_seconds", 0.0)),
            conversation_id=(
                str(data["conversation_id"]) if data.get("conversation_id") else None
            ),
            stdout_path=Path(str(data["stdout_path"])) if data.get("stdout_path") else None,
            stderr_path=Path(str(data["stderr_path"])) if data.get("stderr_path") else None,
            error=str(data["error"]) if data.get("error") is not None else None,
        )


# ---------------------------------------------------------------------------
# Case discovery & arm resolution helpers
# ---------------------------------------------------------------------------


def _slugify(value: str) -> str:
    slug = _SAFE_SLUG_RE.sub("-", value.strip()).strip("-.")
    if not slug or slug in {".", ".."}:
        raise RunnerError(f"invalid identifier/slug: {value!r}")
    return slug


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


def _read_plugin_version(repo_root: Path) -> str:
    plugin_json = repo_root / "plugin.json"
    try:
        data = json.loads(plugin_json.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("version"):
            return str(data["version"])
    except (OSError, json.JSONDecodeError):
        pass
    return ""


def _read_git_commit(repo_root: Path) -> str:
    git_bin = shutil.which("git")
    if not git_bin:
        return ""
    try:
        proc = subprocess.run(
            [git_bin, "rev-parse", "--short", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def discover_cases(
    cases_dir: Path | str = DEFAULT_CASES_DIR,
    *,
    suite: str | None = None,
    tiers: Sequence[str] | Iterable[str] | None = None,
    case_ids: Sequence[str] | Iterable[str] | None = None,
) -> list[DiscoveredCase]:
    """Discover, validate, and filter benchmark cases under ``cases_dir``."""
    root = Path(cases_dir).resolve()
    if not root.is_dir():
        raise RunnerError(f"cases directory not found: {root}")

    suite_norm = suite.strip().lower() if isinstance(suite, str) and suite.strip() else None
    tier_set = {
        str(t).strip().upper()
        for t in (tiers or ())
        if str(t).strip()
    }
    id_set = {
        str(c).strip()
        for c in (case_ids or ())
        if str(c).strip()
    }

    discovered: list[DiscoveredCase] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        case_file = entry / "case.json"
        if not case_file.is_file():
            continue
        try:
            raw = json.loads(case_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RunnerError(f"failed to load {case_file}: {exc}") from exc
        spec = validate_case_spec(raw)
        tags_lower = {t.lower() for t in spec.suite_tags}

        if suite_norm and suite_norm != "full":
            if suite_norm not in tags_lower:
                continue

        if tier_set:
            is_special = (
                spec.case_id.upper().startswith("X-") or "special" in tags_lower
            )
            matched_tier = (
                ("X" in tier_set and is_special)
                or (not is_special and spec.expected_tier.upper() in tier_set)
            )
            if not matched_tier:
                continue

        if id_set and spec.case_id not in id_set:
            continue

        discovered.append(DiscoveredCase(case_spec=spec, case_dir=entry))

    discovered.sort(key=lambda item: item.case_spec.case_id)
    return discovered


def _normalize_baseline_override(baseline_model: str) -> str:
    cleaned = baseline_model.strip()
    if not cleaned:
        raise RunnerError("baseline_model must not be empty")
    if cleaned.startswith("baseline:"):
        return cleaned
    # Allow display name like "Gemini Neon (High)"
    m = re.match(r"^(?:gemini\s+)?([A-Za-z0-9]+)\s*\(([A-Za-z]+)\)$", cleaned, re.IGNORECASE)
    if m:
        return f"baseline:{m.group(1).lower()}-{m.group(2).lower()}"
    return f"baseline:{cleaned}"


def resolve_arm(
    arm: ArmSpec | str,
    *,
    baseline_model: str | None = None,
) -> ArmSpec:
    """Resolve an ``ArmSpec`` string (supporting bare ``baseline`` shorthand)."""
    if isinstance(arm, ArmSpec):
        if arm.kind == "baseline" and baseline_model:
            return parse_arm_spec(_normalize_baseline_override(baseline_model))
        return arm
    raw = str(arm).strip()
    if not raw:
        raise RunnerError("arm spec must be a non-empty string")
    if raw == "baseline":
        target = (
            _normalize_baseline_override(baseline_model)
            if baseline_model
            else DEFAULT_BASELINE_ARM
        )
        return parse_arm_spec(target)
    parsed = parse_arm_spec(raw)
    if parsed.kind == "baseline" and baseline_model:
        return parse_arm_spec(_normalize_baseline_override(baseline_model))
    return parsed


def resolve_baseline_cli_model(
    arm: ArmSpec,
    pricing: dict[str, Any] | None = None,
) -> tuple[str, str | None]:
    """Map a parsed baseline ``ArmSpec`` to CLI ``(model, effort)`` via ``pricing.json``."""
    cfg = pricing if pricing is not None else load_pricing_config()
    families = cfg.get("model_families") if isinstance(cfg.get("model_families"), dict) else {}

    model_token = (arm.model or "").strip()
    effort_token = (arm.effort or "").strip().lower() or None
    combined = f"{model_token}-{effort_token}" if effort_token else model_token
    combined_lower = combined.lower()
    model_lower = model_token.lower()

    all_cli_ids: list[str] = []
    for fam_cfg in families.values():
        if not isinstance(fam_cfg, dict):
            continue
        for cid in fam_cfg.get("cli_ids") or ():
            if isinstance(cid, str) and cid.strip():
                all_cli_ids.append(cid.strip())

    # 1. Exact CLI ID match
    for cid in all_cli_ids:
        if cid.lower() == combined_lower:
            return cid, effort_token
    if not effort_token:
        for cid in all_cli_ids:
            if cid.lower() == model_lower:
                extracted_effort: str | None = None
                for suf in _EFFORT_SUFFIXES:
                    if cid.lower().endswith(f"-{suf}"):
                        extracted_effort = suf
                        break
                return cid, extracted_effort

    # 2. Match family pattern + effort suffix (e.g. neon-high -> gemini-4-neon-high)
    for fam_name, fam_cfg in families.items():
        if fam_name == "zero_token" or not isinstance(fam_cfg, dict):
            continue
        patterns = [str(p).lower() for p in (fam_cfg.get("patterns") or ()) if p]
        fam_cli_ids = [str(c).strip() for c in (fam_cfg.get("cli_ids") or ()) if c]
        if not fam_cli_ids:
            continue
        if model_lower == fam_name.lower() or any(p in model_lower for p in patterns):
            if effort_token:
                for cid in fam_cli_ids:
                    if cid.lower().endswith(f"-{effort_token}"):
                        return cid, effort_token
            # No matching effort or effort omitted: prefer -high, else first CLI id
            for cid in fam_cli_ids:
                if cid.lower().endswith("-high"):
                    return cid, effort_token
            return fam_cli_ids[0], effort_token

    # 3. Pass through raw model string for custom/external CLI models
    if effort_token and effort_token not in _EFFORT_SUFFIXES:
        return combined, None
    return (combined if effort_token and model_lower in {"gemini"} else model_token), effort_token


def is_arm_applicable(arm: ArmSpec, case_spec: CaseSpec) -> bool:
    """Return True if ``arm`` is allowed for ``case_spec``."""
    if not case_spec.applicable_arms:
        return True
    allowed = {a.strip() for a in case_spec.applicable_arms}
    return arm.kind in allowed or arm.raw in allowed


def resolve_pdd_wrapper_cli_model(
    arm: ArmSpec,
    *,
    pdd_wrapper_model: str | None = None,
    pricing: dict[str, Any] | None = None,
) -> tuple[str, str | None] | None:
    """Resolve optional CLI wrapper (model, effort) for a ``pdd`` arm.

    Priority: ``arm.overrides['wrapper_model']`` > explicit ``pdd_wrapper_model``
    > default ``helium-low`` when ``arm.profile == 'lean'`` > ``None`` (CLI default).
    Passing ``"default"`` or ``"none"`` explicitly disables wrapper pinning.
    """
    raw_override = arm.overrides.get("wrapper_model") if isinstance(arm.overrides, dict) else None
    raw_spec = str(raw_override).strip() if raw_override is not None else ""
    if not raw_spec and pdd_wrapper_model:
        raw_spec = str(pdd_wrapper_model).strip()
    if not raw_spec and arm.profile in {"lean", "economy"}:
        raw_spec = DEFAULT_LEAN_WRAPPER_MODEL
    if not raw_spec or raw_spec.lower() in {"default", "none", "auto"}:
        return None
    pseudo_arm = parse_arm_spec(_normalize_baseline_override(raw_spec))
    return resolve_baseline_cli_model(pseudo_arm, pricing=pricing)


def _is_slim_agents_enabled_for_arm(
    arm: ArmSpec,
    workflow_args: Mapping[str, Any] | None = None,
) -> bool:
    """Determine whether slim subagents are effectively enabled for a pdd arm."""
    raw = None
    if isinstance(workflow_args, Mapping) and "use_slim_agents" in workflow_args:
        raw = workflow_args.get("use_slim_agents")
    elif isinstance(arm.overrides, dict) and "use_slim_agents" in arm.overrides:
        raw = arm.overrides.get("use_slim_agents")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        norm = raw.strip().lower()
        if norm in {"true", "1", "yes", "on"}:
            return True
        if norm in {"false", "0", "no", "off"}:
            return False
    return arm.profile in {"lean", "economy"}


def resolve_pdd_wrapper_cli_agent(
    arm: ArmSpec,
    *,
    pdd_wrapper_agent: str | None = None,
    workflow_args: Mapping[str, Any] | None = None,
) -> str | None:
    """Resolve optional CLI ``--agent`` wrapper for a ``pdd`` arm.

    Priority: ``arm.overrides['wrapper_agent']`` > explicit ``pdd_wrapper_agent``
    > default ``pdd-lean-launcher`` ONLY when running current workspace script
    (no historical ``git_ref``) AND slim subagents are effectively enabled.
    Because ``pdd-lean-launcher`` strips default components and only declares
    ``pdd-lean-worker`` / ``pdd-lean-reviewer``, it cannot invoke ``type_name="self"``;
    therefore it is never auto-attached when ``use_slim_agents=False`` or on historical refs.
    Passing ``"default"``, ``"none"``, ``"off"``, or ``"auto"`` disables ``--agent`` pinning.
    """
    raw_override = arm.overrides.get("wrapper_agent") if isinstance(arm.overrides, dict) else None
    raw_spec = str(raw_override).strip() if raw_override is not None else ""
    if not raw_spec and pdd_wrapper_agent:
        raw_spec = str(pdd_wrapper_agent).strip()
    if raw_spec:
        if raw_spec.lower() in {"default", "none", "off", "auto"}:
            return None
        return raw_spec
    if arm.git_ref:
        return None
    if _is_slim_agents_enabled_for_arm(arm, workflow_args=workflow_args):
        return DEFAULT_LEAN_WRAPPER_AGENT
    return None


def _build_workflow_args(
    case_spec: CaseSpec,
    arm: ArmSpec,
    prompt_text: str,
) -> dict[str, Any]:
    merged: dict[str, Any] = dict(case_spec.workflow_args or {})
    merged.setdefault("requirement", prompt_text)
    if arm.profile is not None:
        merged["profile"] = arm.profile
    if arm.overrides:
        merged.update(dict(arm.overrides))
    merged.pop("wrapper_model", None)
    merged.pop("wrapper_agent", None)
    # Mandatory safety overrides: never push or clean up benchmark artifacts
    merged["auto_push"] = False
    merged["auto_cleanup"] = False
    return merged


def _build_pdd_prompt(
    case_spec: CaseSpec,
    workspace_dir: Path,
    script_path: Path,
    workflow_args: Mapping[str, Any],
) -> str:
    args_json = json.dumps(dict(workflow_args), ensure_ascii=False, indent=2)
    return (
        f"请执行 agy-pdd 基准测试任务 `{case_spec.case_id}`（{case_spec.title}）。\n\n"
        f"- 工作目录（Cwd）：`{workspace_dir}`\n"
        f"- 目标工作流脚本（ScriptPath）：`{script_path}`\n\n"
        "请调用 `run_workflow` 执行上述 `ScriptPath`，传入以下 `Args` 与 `Cwd`：\n"
        f"```json\n{args_json}\n```\n"
    )


def _build_cli_args(
    arm: ArmSpec,
    prompt: str,
    timeout_seconds: int,
    *,
    pdd_wrapper_model: str | None = None,
    pdd_wrapper_agent: str | None = None,
    workflow_args: Mapping[str, Any] | None = None,
    pricing: dict[str, Any] | None = None,
) -> list[str]:
    timeout_flag = f"{int(timeout_seconds)}s"
    if arm.kind == "pdd":
        cmd = [
            "--output-format",
            "json",
            "--mode",
            "auto",
            "--dangerously-skip-permissions",
        ]
        wrapper_agent = resolve_pdd_wrapper_cli_agent(
            arm,
            pdd_wrapper_agent=pdd_wrapper_agent,
            workflow_args=workflow_args,
        )
        if wrapper_agent:
            cmd.extend(["--agent", wrapper_agent])
        wrapper = resolve_pdd_wrapper_cli_model(
            arm,
            pdd_wrapper_model=pdd_wrapper_model,
            pricing=pricing,
        )
        if wrapper is not None:
            w_model, w_effort = wrapper
            cmd.extend(["--model", w_model])
            if w_effort:
                cmd.extend(["--effort", w_effort])
        cmd.extend(["--print-timeout", timeout_flag, "-p", prompt])
        return cmd
    model, effort = resolve_baseline_cli_model(arm, pricing=pricing)
    cmd = [
        "--output-format",
        "json",
        "--mode",
        "auto",
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
        "--model",
        model,
    ]
    if effort:
        cmd.extend(["--effort", effort])
    cmd.extend(["--print-timeout", timeout_flag, "-p", prompt])
    return cmd


# ---------------------------------------------------------------------------
# Stage 1: Prepare
# ---------------------------------------------------------------------------


def prepare_case_run(
    case_spec: CaseSpec,
    case_dir: Path | str,
    arm: ArmSpec | str,
    run_dir: Path | str,
    *,
    repeat_index: int = 0,
    repo_mode: str = "fixture",
    external_repo_path: Path | str | None = None,
    base_commit: str | None = None,
    baseline_model: str | None = None,
    pdd_wrapper_model: str | None = None,
    pdd_wrapper_agent: str | None = None,
    timeout_seconds: int | None = None,
    repo_root: Path | str = REPO_ROOT,
    pricing: dict[str, Any] | None = None,
) -> PreparedCaseRun:
    """Prepare an isolated workspace, prompt, workflow args, and ``run_manifest.json``."""
    cdir = Path(case_dir).resolve()
    rdir = Path(run_dir).resolve()
    root_repo = Path(repo_root).resolve()
    arm_spec = resolve_arm(arm, baseline_model=baseline_model)

    prompt_path = cdir / case_spec.prompt_file
    if not prompt_path.is_file():
        raise RunnerError(f"case prompt file not found: {prompt_path}")
    prompt_text = prompt_path.read_text(encoding="utf-8").strip()

    eff_timeout = int(timeout_seconds) if timeout_seconds is not None else int(case_spec.timeout_seconds)
    if eff_timeout <= 0:
        raise RunnerError(f"timeout_seconds must be > 0, got {eff_timeout}")

    exported: ExportedWorkflowScript | None = None
    workspace: PreparedWorkspace | None = None
    try:
        script_path: Path | None = None
        if arm_spec.kind == "pdd":
            if arm_spec.git_ref:
                exported = export_workflow_script(arm_spec.git_ref, repo_root=root_repo)
                script_path = exported.script_path
            else:
                script_path = (root_repo / "scripts" / "agy_pdd_workflow.py").resolve()
                if not script_path.is_file():
                    script_path = DEFAULT_WORKFLOW_SCRIPT

        eff_repo_mode = repo_mode
        eff_ext_path = external_repo_path
        eff_base_commit = base_commit
        eff_symlinks: list[str] | None = None
        env_overrides: dict[str, str] = {}
        case_repo_src = case_spec.repo_source if isinstance(case_spec.repo_source, dict) else {}
        if case_repo_src:
            raw_env = case_repo_src.get("env")
            if isinstance(raw_env, dict):
                for ek, ev in raw_env.items():
                    if isinstance(ek, str) and ek.strip() and isinstance(ev, str):
                        env_overrides[ek.strip()] = os.path.expanduser(os.path.expandvars(ev))
            if eff_repo_mode == "fixture" and eff_ext_path is None and case_repo_src.get("mode") == "external":
                eff_repo_mode = "external"
                eff_ext_path = resolve_repo_source_path(str(case_repo_src["repo_path"]))
                eff_base_commit = str(case_repo_src["base_commit"])
                if isinstance(case_repo_src.get("symlink_paths"), list):
                    eff_symlinks = [str(x) for x in case_repo_src["symlink_paths"]]

        workspace = prepare_workspace(
            mode=eff_repo_mode,
            external_repo_path=eff_ext_path,
            base_commit=eff_base_commit,
            case_spec=case_spec,
            case_dir=cdir,
            symlink_paths=eff_symlinks,
        )

        if arm_spec.kind == "pdd":
            assert script_path is not None
            workflow_args = _build_workflow_args(case_spec, arm_spec, prompt_text)
            rendered_prompt = _build_pdd_prompt(
                case_spec,
                workspace.workspace_dir,
                script_path,
                workflow_args,
            )
        else:
            workflow_args = {}
            rendered_prompt = prompt_text

        cli_args = _build_cli_args(
            arm_spec,
            rendered_prompt,
            eff_timeout,
            pdd_wrapper_model=pdd_wrapper_model,
            pdd_wrapper_agent=pdd_wrapper_agent,
            workflow_args=workflow_args,
            pricing=pricing,
        )
        rdir.mkdir(parents=True, exist_ok=True)
        manifest_path = rdir / "run_manifest.json"
        prepared = PreparedCaseRun(
            case_spec=case_spec,
            case_dir=cdir,
            arm=arm_spec,
            run_dir=rdir,
            repeat_index=int(repeat_index),
            workspace_dir=workspace.workspace_dir,
            temp_root=workspace.temp_root,
            bare_remote_dir=workspace.bare_remote_dir,
            repo_mode=workspace.source_mode,
            base_commit=workspace.base_commit,
            script_path=script_path,
            script_temp_dir=exported.temp_dir if exported is not None else None,
            script_git_ref=exported.git_ref if exported is not None else None,
            script_commit=exported.resolved_commit if exported is not None else None,
            prompt=rendered_prompt,
            workflow_args=workflow_args,
            cli_args=cli_args,
            timeout_seconds=eff_timeout,
            manifest_path=manifest_path,
            env_overrides=env_overrides,
        )
        _write_json(manifest_path, prepared.to_dict())
        return prepared
    except Exception:
        if workspace is not None:
            cleanup_workspace(workspace)
        if exported is not None:
            cleanup_workspace(exported)
        raise


def load_manifest(manifest_or_dir: Path | str) -> PreparedCaseRun:
    """Load a ``PreparedCaseRun`` from a manifest JSON path or run directory."""
    target = Path(manifest_or_dir).resolve()
    manifest_path = target / "run_manifest.json" if target.is_dir() else target
    if not manifest_path.is_file():
        raise RunnerError(f"run manifest not found: {manifest_path}")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunnerError(f"failed to parse manifest {manifest_path}: {exc}") from exc
    return PreparedCaseRun.from_dict(data)


# ---------------------------------------------------------------------------
# Stage 2: Execute
# ---------------------------------------------------------------------------


def _extract_conversation_id_from_obj(obj: Any) -> str | None:
    if isinstance(obj, Mapping):
        for key in _CONVERSATION_ID_KEYS:
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        for nested_key in ("result", "metadata", "session", "data"):
            nested = obj.get(nested_key)
            if nested is not None:
                found = _extract_conversation_id_from_obj(nested)
                if found:
                    return found
        for val in obj.values():
            if isinstance(val, (dict, list)):
                found = _extract_conversation_id_from_obj(val)
                if found:
                    return found
    elif isinstance(obj, list):
        for item in obj:
            found = _extract_conversation_id_from_obj(item)
            if found:
                return found
    return None


def parse_conversation_id(stdout_text: str) -> str | None:
    """Extract ``conversation_id`` from JSON or NDJSON CLI stdout."""
    stripped = (stdout_text or "").strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        found = _extract_conversation_id_from_obj(parsed)
        if found:
            return found
    except json.JSONDecodeError:
        pass

    for line in stripped.splitlines():
        candidate = line.strip()
        if not candidate or not candidate.startswith(("{", "[")):
            continue
        try:
            parsed_line = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        found = _extract_conversation_id_from_obj(parsed_line)
        if found:
            return found
    return None


def _terminate_process_group(proc: subprocess.Popen[str]) -> tuple[str, str]:
    """Terminate the process tree/group and drain pipes (POSIX and Windows)."""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            try:
                proc.kill()
            except OSError:
                pass
        try:
            stdout, stderr = proc.communicate(timeout=2.0)
            return stdout or "", stderr or ""
        except subprocess.TimeoutExpired:
            return "", ""

    try:
        pgid = os.getpgid(proc.pid)
    except (ProcessLookupError, PermissionError, OSError):
        pgid = None

    if pgid is not None:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    else:
        try:
            proc.terminate()
        except OSError:
            pass

    try:
        stdout, stderr = proc.communicate(timeout=1.0)
        return stdout or "", stderr or ""
    except subprocess.TimeoutExpired:
        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        else:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            stdout, stderr = proc.communicate(timeout=2.0)
            return stdout or "", stderr or ""
        except subprocess.TimeoutExpired:
            return "", ""


def execute_case_run(
    prepared: PreparedCaseRun,
    *,
    agy_bin: str = "agy",
    timeout_seconds: float | None = None,
) -> ExecutionOutcome:
    """Execute a prepared benchmark case via ``agy`` CLI with process-group timeout cleanup."""
    prepared.run_dir.mkdir(parents=True, exist_ok=True)
    stdout_path = prepared.run_dir / "stdout.log"
    stderr_path = prepared.run_dir / "stderr.log"
    exec_path = prepared.run_dir / "execution.json"

    eff_timeout = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else float(prepared.timeout_seconds)
    )
    if os.name == "nt" and Path(agy_bin).suffix.lower() == ".py":
        cmd = [sys.executable, agy_bin, *prepared.cli_args]
    else:
        resolved_bin = shutil.which(agy_bin) if (os.name == "nt" and not Path(agy_bin).is_file()) else None
        cmd = [resolved_bin or agy_bin, *prepared.cli_args]
    start_mono = time.monotonic()

    proc_env = dict(os.environ)
    if prepared.env_overrides:
        proc_env.update(prepared.env_overrides)

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(prepared.workspace_dir),
            env=proc_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=(os.name != "nt"),
        )
    except OSError as exc:
        elapsed = time.monotonic() - start_mono
        outcome = ExecutionOutcome(
            status="error",
            returncode=None,
            duration_seconds=elapsed,
            conversation_id=None,
            stdout_path=None,
            stderr_path=None,
            error=f"failed to launch {agy_bin!r}: {exc}",
        )
        _write_json(exec_path, outcome.to_dict())
        return outcome

    try:
        stdout_text, stderr_text = proc.communicate(timeout=eff_timeout)
        elapsed = time.monotonic() - start_mono
        stdout_text = stdout_text or ""
        stderr_text = stderr_text or ""
        stdout_path.write_text(stdout_text, encoding="utf-8")
        stderr_path.write_text(stderr_text, encoding="utf-8")
        conv_id = parse_conversation_id(stdout_text)
        status = "completed" if proc.returncode == 0 else "error"
        error_msg = None
        if proc.returncode != 0:
            snippet = (stderr_text or stdout_text).strip().splitlines()
            tail = snippet[-1][:240] if snippet else f"exit code {proc.returncode}"
            error_msg = f"agy exited with rc={proc.returncode}: {tail}"
        outcome = ExecutionOutcome(
            status=status,
            returncode=proc.returncode,
            duration_seconds=elapsed,
            conversation_id=conv_id,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            error=error_msg,
        )
    except subprocess.TimeoutExpired as exc:
        partial_out = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        partial_err = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        drained_out, drained_err = _terminate_process_group(proc)
        elapsed = time.monotonic() - start_mono
        stdout_text = partial_out + drained_out
        stderr_text = partial_err + drained_err
        stdout_path.write_text(stdout_text, encoding="utf-8")
        stderr_path.write_text(stderr_text, encoding="utf-8")
        conv_id = parse_conversation_id(stdout_text)
        outcome = ExecutionOutcome(
            status="TIMEOUT",
            returncode=proc.returncode,
            duration_seconds=elapsed,
            conversation_id=conv_id,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            error=f"execution timed out after {eff_timeout}s",
        )

    _write_json(exec_path, outcome.to_dict())
    return outcome


# ---------------------------------------------------------------------------
# Stage 3: Grade
# ---------------------------------------------------------------------------


def _discover_handoff_dir(workspace_dir: Path) -> Path | None:
    handoff_root = workspace_dir / ".handoff"
    if not handoff_root.is_dir():
        return None
    candidates: list[tuple[float, Path]] = []
    for entry in handoff_root.iterdir():
        if not entry.is_dir():
            continue
        state_file = entry / "state.json"
        if state_file.is_file():
            try:
                mtime = state_file.stat().st_mtime
            except OSError:
                mtime = 0.0
            candidates.append((mtime, entry))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    return candidates[0][1]


def _safe_analyze(
    conversation_id: str | None,
    state_path: Path | None,
    *,
    brain_dir: Path | str | None = None,
    pricing: dict[str, Any] | None = None,
) -> RunAnalysisResult:
    if conversation_id is None and state_path is None:
        return RunAnalysisResult(source="empty")
    try:
        return analyze_run(
            conversation_id=conversation_id,
            state_path=state_path,
            brain_dir=brain_dir,
            pricing=pricing,
        )
    except Exception as exc:
        return RunAnalysisResult(
            source="empty",
            warnings=[f"analysis failed: {type(exc).__name__}"],
        )


def grade_case_run(
    prepared: PreparedCaseRun,
    execution: ExecutionOutcome | None = None,
    *,
    conversation_id: str | None = None,
    workspace_dir: Path | str | None = None,
    brain_dir: Path | str | None = None,
    pricing: dict[str, Any] | None = None,
    timeout_seconds: int | None = None,
) -> CaseRunRecord:
    """Grade a completed (or manually executed) workspace and persist ``result.json``."""
    ws = (
        Path(workspace_dir).resolve()
        if workspace_dir is not None
        else prepared.workspace_dir.resolve()
    )
    exec_obj = execution
    if exec_obj is None:
        exec_file = prepared.run_dir / "execution.json"
        if exec_file.is_file():
            try:
                exec_obj = ExecutionOutcome.from_dict(
                    json.loads(exec_file.read_text(encoding="utf-8"))
                )
            except (OSError, json.JSONDecodeError, ValueError):
                exec_obj = None

    conv_id = conversation_id or (exec_obj.conversation_id if exec_obj else None)
    handoff_dir = _discover_handoff_dir(ws)
    state_path = (handoff_dir / "state.json") if handoff_dir is not None else None

    if exec_obj is not None and exec_obj.status == "TIMEOUT":
        grade = GradeResult(
            case_id=prepared.case_spec.case_id,
            arm=prepared.arm.raw,
            quality_gate_passed=False,
            failure_reasons=[
                f"QUALITY_FAIL: execution timed out ({exec_obj.error or 'TIMEOUT'})"
            ],
        )
        analysis = _safe_analyze(
            conv_id,
            state_path,
            brain_dir=brain_dir,
            pricing=pricing,
        )
        status = "TIMEOUT"
    elif exec_obj is not None and exec_obj.status == "error":
        if exec_obj.returncode is None:
            grade = GradeResult(
                case_id=prepared.case_spec.case_id,
                arm=prepared.arm.raw,
                quality_gate_passed=False,
                failure_reasons=[
                    f"QUALITY_FAIL: execution failed to start ({exec_obj.error or 'error'})"
                ],
            )
        else:
            grade = grade_workspace(
                ws,
                prepared.case_spec,
                prepared.case_dir,
                prepared.arm,
                timeout_seconds=timeout_seconds,
                handoff_dir=handoff_dir,
            )
            reason = (
                "QUALITY_FAIL: execution exited with error "
                f"({exec_obj.error or f'rc={exec_obj.returncode}'})"
            )
            grade.quality_gate_passed = False
            if reason not in grade.failure_reasons:
                grade.failure_reasons.append(reason)
        analysis = _safe_analyze(
            conv_id,
            state_path,
            brain_dir=brain_dir,
            pricing=pricing,
        )
        status = "error"
    else:
        grade = grade_workspace(
            ws,
            prepared.case_spec,
            prepared.case_dir,
            prepared.arm,
            timeout_seconds=timeout_seconds,
            handoff_dir=handoff_dir,
        )
        analysis = _safe_analyze(
            conv_id,
            state_path,
            brain_dir=brain_dir,
            pricing=pricing,
        )
        status = exec_obj.status if exec_obj is not None else "completed"

    duration = (
        exec_obj.duration_seconds
        if exec_obj is not None and exec_obj.duration_seconds > 0
        else analysis.duration_seconds
    )

    metadata: dict[str, Any] = {
        "expected_tier": prepared.case_spec.expected_tier,
        "suite_tags": list(prepared.case_spec.suite_tags),
        "total_calls": analysis.total_calls,
        "total_input_tokens": analysis.total_input_tokens,
        "total_cache_read_tokens": analysis.total_cache_read_tokens,
        "total_output_tokens": analysis.total_output_tokens,
        "total_eff_in": analysis.total_eff_in,
        "total_cold_start_in": analysis.total_cold_start_in,
        "first_pass_approved": analysis.first_pass_approved,
        "ttl_expirations": analysis.ttl_expirations,
        "repo_mode": prepared.repo_mode,
        "base_commit": prepared.base_commit,
    }
    if prepared.script_git_ref:
        metadata["script_git_ref"] = prepared.script_git_ref
    if prepared.script_commit:
        metadata["script_commit"] = prepared.script_commit
    if exec_obj is not None and exec_obj.error:
        metadata["error"] = exec_obj.error

    record = CaseRunRecord(
        case_id=prepared.case_spec.case_id,
        arm=prepared.arm.raw,
        repeat_index=prepared.repeat_index,
        status=status,
        duration_seconds=round(float(duration), 4),
        conversation_id=conv_id,
        by_model=analysis.by_model,
        phase_timings=analysis.phase_timings,
        weighted_eq_tokens=analysis.weighted_eq_tokens,
        sensitivity_eq_tokens=dict(analysis.sensitivity_eq_tokens),
        cache_hit_rate=analysis.cache_hit_rate,
        prefix_alignment_rate=analysis.prefix_alignment.alignment_rate,
        rounds=analysis.rounds,
        reboots=analysis.reboots,
        grade=grade,
        metrics_source=analysis.source,
        metadata=metadata,
    )
    _write_json(prepared.run_dir / "result.json", record.to_dict())
    return record


# ---------------------------------------------------------------------------
# Stage 4: Aggregation & orchestration
# ---------------------------------------------------------------------------


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def summarize_numeric(values: Sequence[float]) -> dict[str, float]:
    """Compute count, median, P25, P75, min, max for a numeric series."""
    if not values:
        return {
            "count": 0,
            "median": 0.0,
            "p25": 0.0,
            "p75": 0.0,
            "min": 0.0,
            "max": 0.0,
        }
    ordered = sorted(float(v) for v in values)
    return {
        "count": len(ordered),
        "median": round(_percentile(ordered, 0.5), 4),
        "p25": round(_percentile(ordered, 0.25), 4),
        "p75": round(_percentile(ordered, 0.75), 4),
        "min": round(ordered[0], 4),
        "max": round(ordered[-1], 4),
    }


def compute_pass_at_k(total: int, passed: int, k: int) -> float:
    """Compute unbiased Pass@k estimator."""
    if total <= 0 or k <= 0 or passed <= 0:
        return 0.0
    k_eff = min(k, total)
    failed = max(0, total - passed)
    if failed < k_eff:
        return 1.0
    return round(1.0 - (math.comb(failed, k_eff) / math.comb(total, k_eff)), 6)


def _aggregate_group(recs: Sequence[CaseRunRecord], *, k: int) -> dict[str, Any]:
    total = len(recs)
    passed = sum(
        1 for r in recs if r.grade is not None and r.grade.quality_gate_passed
    )
    k_eff = max(1, min(k, total)) if total > 0 else 1
    sensitivity_keys: list[str] = []
    seen_keys: set[str] = set()
    for r in recs:
        for sk in r.sensitivity_eq_tokens.keys():
            if sk not in seen_keys:
                seen_keys.add(sk)
                sensitivity_keys.append(sk)
    sensitivity_stats = {
        sk: summarize_numeric(
            [r.sensitivity_eq_tokens[sk] for r in recs if sk in r.sensitivity_eq_tokens]
        )
        for sk in sensitivity_keys
    }
    return {
        "total_count": total,
        "pass_count": passed,
        "pass_at_1": round(passed / total, 6) if total > 0 else 0.0,
        "pass_at_k": compute_pass_at_k(total, passed, k_eff),
        "k": k_eff,
        "weighted_eq_tokens": summarize_numeric([r.weighted_eq_tokens for r in recs]),
        "duration_seconds": summarize_numeric([r.duration_seconds for r in recs]),
        "cache_hit_rate": summarize_numeric([r.cache_hit_rate for r in recs]),
        "sensitivity_eq_tokens": sensitivity_stats,
    }


def compute_run_aggregates(
    records: Sequence[CaseRunRecord],
    *,
    repeats: int = 1,
) -> dict[str, Any]:
    """Compute per-(case, arm) and per-arm aggregate statistics."""
    by_case_arm_buckets: dict[str, list[CaseRunRecord]] = {}
    by_arm_buckets: dict[str, list[CaseRunRecord]] = {}
    for rec in records:
        ca_key = f"{rec.case_id}::{rec.arm}"
        by_case_arm_buckets.setdefault(ca_key, []).append(rec)
        by_arm_buckets.setdefault(rec.arm, []).append(rec)

    by_case_arm: dict[str, Any] = {}
    by_arm_case_pass_at_k: dict[str, list[float]] = {}
    for ca_key, recs in sorted(by_case_arm_buckets.items()):
        entry = _aggregate_group(recs, k=repeats)
        entry["case_id"] = recs[0].case_id
        entry["arm"] = recs[0].arm
        entry["expected_tier"] = str(recs[0].metadata.get("expected_tier") or "")
        by_case_arm[ca_key] = entry
        by_arm_case_pass_at_k.setdefault(recs[0].arm, []).append(float(entry["pass_at_k"]))

    by_arm: dict[str, Any] = {}
    for arm_key, recs in sorted(by_arm_buckets.items()):
        entry = _aggregate_group(recs, k=repeats)
        entry["arm"] = arm_key
        case_vals = by_arm_case_pass_at_k.get(arm_key) or []
        if case_vals:
            entry["pass_at_k"] = round(sum(case_vals) / len(case_vals), 6)
        by_arm[arm_key] = entry

    return {
        "repeats": int(repeats),
        "by_case_arm": by_case_arm,
        "by_arm": by_arm,
    }


def _cleanup_prepared(prepared: PreparedCaseRun) -> None:
    if prepared.temp_root.exists() or (
        prepared.bare_remote_dir is not None and prepared.bare_remote_dir.exists()
    ):
        cleanup_workspace(
            PreparedWorkspace(
                workspace_dir=prepared.workspace_dir,
                temp_root=prepared.temp_root,
                bare_remote_dir=prepared.bare_remote_dir,
                source_mode=prepared.repo_mode,
                base_commit=prepared.base_commit,
            )
        )
    if prepared.script_temp_dir is not None and prepared.script_temp_dir.exists():
        cleanup_workspace(
            ExportedWorkflowScript(
                script_path=prepared.script_path or prepared.script_temp_dir,
                temp_dir=prepared.script_temp_dir,
                git_ref=prepared.script_git_ref or "",
                resolved_commit=prepared.script_commit or "",
            )
        )


def _error_record(
    case_spec: CaseSpec,
    arm: ArmSpec,
    repeat_index: int,
    exc: Exception,
) -> CaseRunRecord:
    return CaseRunRecord(
        case_id=case_spec.case_id,
        arm=arm.raw,
        repeat_index=repeat_index,
        status="error",
        duration_seconds=0.0,
        grade=GradeResult(
            case_id=case_spec.case_id,
            arm=arm.raw,
            quality_gate_passed=False,
            failure_reasons=[f"QUALITY_FAIL: runner error ({type(exc).__name__}: {exc})"],
        ),
        metrics_source="empty",
        metadata={
            "expected_tier": case_spec.expected_tier,
            "suite_tags": list(case_spec.suite_tags),
            "error": str(exc),
        },
    )


def run_benchmark(
    *,
    cases_dir: Path | str = DEFAULT_CASES_DIR,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
    suite: str | None = None,
    tiers: Sequence[str] | Iterable[str] | None = None,
    case_ids: Sequence[str] | Iterable[str] | None = None,
    arms: Sequence[str] | None = None,
    baseline_model: str | None = None,
    pdd_wrapper_model: str | None = None,
    pdd_wrapper_agent: str | None = None,
    repeats: int = 1,
    workers: int = 1,
    repo_mode: str = "fixture",
    external_repo_path: Path | str | None = None,
    base_commit: str | None = None,
    timeout_seconds: float | None = None,
    agy_bin: str = "agy",
    run_id: str | None = None,
    brain_dir: Path | str | None = None,
    pricing: dict[str, Any] | None = None,
    keep_workspaces: bool = False,
    repo_root: Path | str = REPO_ROOT,
) -> BenchmarkRunSummary:
    """Orchestrate a full ``cases x arms x repeats`` benchmark batch with checkpointing."""
    if repeats < 1:
        raise RunnerError(f"repeats must be >= 1, got {repeats}")
    if workers < 1:
        raise RunnerError(f"workers must be >= 1, got {workers}")
    if timeout_seconds is not None and not (timeout_seconds > 0):
        raise RunnerError(f"timeout_seconds must be > 0, got {timeout_seconds}")

    cases = discover_cases(
        cases_dir,
        suite=suite,
        tiers=tiers,
        case_ids=case_ids,
    )
    if not cases:
        raise RunnerError("no benchmark cases matched the requested filters")

    raw_arms = list(arms) if arms else list(DEFAULT_ARMS)
    parsed_arms: list[ArmSpec] = []
    seen_arm_raws: set[str] = set()
    for a in raw_arms:
        parsed = resolve_arm(a, baseline_model=baseline_model)
        if parsed.raw in seen_arm_raws:
            continue
        seen_arm_raws.add(parsed.raw)
        parsed_arms.append(parsed)
    pricing_cfg = pricing if pricing is not None else load_pricing_config()

    now_utc = datetime.now(timezone.utc)
    resolved_run_id = (
        _slugify(run_id)
        if run_id
        else f"{now_utc.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    )
    batch_dir = Path(runs_dir).resolve() / resolved_run_id
    batch_dir.mkdir(parents=True, exist_ok=True)
    summary_path = batch_dir / "summary.json"

    root_repo = Path(repo_root).resolve()
    summary = BenchmarkRunSummary(
        schema_version=SCHEMA_VERSION,
        run_id=resolved_run_id,
        created_at=now_utc.isoformat(),
        plugin_version=_read_plugin_version(root_repo),
        git_commit=_read_git_commit(root_repo),
        arms=[a.raw for a in parsed_arms],
        cases=[c.case_spec.case_id for c in cases],
        repeats=int(repeats),
        records=[],
        aggregates={},
    )

    tasks: list[tuple[int, DiscoveredCase, ArmSpec, int, Path]] = []
    for disc in cases:
        for arm in parsed_arms:
            if not is_arm_applicable(arm, disc.case_spec):
                continue
            arm_slug = _slugify(arm.raw)
            for rep in range(int(repeats)):
                item_dir = batch_dir / f"{disc.case_spec.case_id}__{arm_slug}__r{rep}"
                tasks.append((len(tasks), disc, arm, rep, item_dir))

    def _run_one(
        task: tuple[int, DiscoveredCase, ArmSpec, int, Path],
    ) -> tuple[int, CaseRunRecord]:
        idx, disc, arm, rep, item_dir = task
        prepared: PreparedCaseRun | None = None
        try:
            prepared = prepare_case_run(
                disc.case_spec,
                disc.case_dir,
                arm,
                item_dir,
                repeat_index=rep,
                repo_mode=repo_mode,
                external_repo_path=external_repo_path,
                base_commit=base_commit,
                pdd_wrapper_model=pdd_wrapper_model,
                pdd_wrapper_agent=pdd_wrapper_agent,
                timeout_seconds=(
                    int(math.ceil(timeout_seconds))
                    if timeout_seconds is not None
                    else None
                ),
                repo_root=root_repo,
                pricing=pricing_cfg,
            )
            outcome = execute_case_run(
                prepared,
                agy_bin=agy_bin,
                timeout_seconds=timeout_seconds,
            )
            record = grade_case_run(
                prepared,
                outcome,
                brain_dir=brain_dir,
                pricing=pricing_cfg,
            )
        except Exception as exc:
            record = _error_record(disc.case_spec, arm, rep, exc)
            _write_json(item_dir / "result.json", record.to_dict())
        finally:
            if prepared is not None and not keep_workspaces:
                _cleanup_prepared(prepared)
        return idx, record

    indexed_records: dict[int, CaseRunRecord] = {}
    checkpoint_lock = threading.Lock()

    def _checkpoint(idx: int, record: CaseRunRecord) -> None:
        with checkpoint_lock:
            indexed_records[idx] = record
            summary.records = [indexed_records[i] for i in sorted(indexed_records)]
            summary.aggregates = compute_run_aggregates(
                summary.records,
                repeats=int(repeats),
            )
            _write_json(summary_path, summary.to_dict())

    effective_workers = min(int(workers), len(tasks)) if tasks else 1
    if effective_workers <= 1:
        for task in tasks:
            idx, record = _run_one(task)
            _checkpoint(idx, record)
    else:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=effective_workers,
            thread_name_prefix="agy-bench",
        ) as executor:
            futures = [executor.submit(_run_one, task) for task in tasks]
            for fut in concurrent.futures.as_completed(futures):
                idx, record = fut.result()
                _checkpoint(idx, record)

    summary.records = [indexed_records[i] for i in sorted(indexed_records)]
    summary.aggregates = compute_run_aggregates(summary.records, repeats=int(repeats))
    _write_json(summary_path, summary.to_dict())
    return summary
