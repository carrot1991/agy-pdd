#!/usr/bin/env python3
"""Local validator and comprehensive E2E test suite for the agy-pdd (反重力拼多多) Antigravity plugin (v2.3.2).

Checks:
  1. Official Antigravity v1 plugin.json schema & naming constraints
  2. Skills frontmatter (name matches directory), Agents frontmatter, Rules glob format
  3. mcp_config.json & hooks.json structure and script paths
  4. Workflow static architecture invariants (0-Token Gatekeeper, ManagedSession TTL/watermark, Phase 3.5 local gate)
  5. End-to-end MCP stdio JSON-RPC & real-git tests (tier routing, git baseline, plan contract,
     out-of-plan file detection, union-merged dual-axis review, docs_filter, CLI stage routing, Stop hook)
  6. Workflow E2E Scenario 1: M-tier skip-plan + Phase 3.5 gate intercept (0 review LLM tokens) +
     Single-Session Two-Turn Dual-Axis + 0-Token Gatekeeper + Warm Cache R2 reuse & Axis Skip
  7. Workflow E2E Scenario 2: TTL expiry -> Checkpoint Clean Reboot verification
  8. Workflow E2E Scenario 3: L-tier Scouts -> Architect -> Plan Critique -> Parallel Groups ->
     Dual-Session Parallel Reviewers (identical static prefix check) -> Surgeon escalation
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parent.parent

USER_DOC_FILES = (
    "README.md",
    "docs/architecture.md",
    "docs/configuration.md",
    "docs/benchmarks.md",
    "docs/development.md",
)


def _read_user_docs_text() -> str:
    parts: list[str] = []
    for rel in USER_DOC_FILES:
        fp = PLUGIN_ROOT / rel
        if fp.exists():
            parts.append(fp.read_text(encoding="utf-8"))
    return "\n\n".join(parts)


def _read_main_skill_bundle_text() -> str:
    """Return combined text of skills/agy-pdd/SKILL.md and its progressive-disclosure reference."""
    parts: list[str] = []
    for rel in (
        "skills/agy-pdd/SKILL.md",
        "skills/agy-pdd/references/workflow-reference.md",
    ):
        fp = PLUGIN_ROOT / rel
        if fp.exists():
            parts.append(fp.read_text(encoding="utf-8"))
    return "\n\n".join(parts)


def parse_frontmatter(md_path: Path) -> dict[str, str]:
    text = md_path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}
    fm: dict[str, str] = {}
    for line in text[4:end].splitlines():
        if ":" in line and not line.startswith(" ") and not line.startswith("-"):
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip().strip('"').strip("'")
    return fm


def validate_structure() -> list[str]:
    errors: list[str] = []

    manifest_path = PLUGIN_ROOT / "plugin.json"
    if not manifest_path.exists():
        return ["Missing plugin.json"]

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    allowed_keys = {
        "$schema",
        "name",
        "displayName",
        "description",
        "version",
        "disabled",
        "logo",
        "suggestedPrompts",
        "skills",
        "author",
        "homepage",
        "repository",
        "license",
        "keywords",
        "extensions",
    }
    extra = set(manifest.keys()) - allowed_keys
    if extra:
        errors.append(f"plugin.json has unsupported properties: {sorted(extra)}")

    name = manifest.get("name", "")
    if not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", name):
        errors.append(f"Invalid plugin name: {name!r}")
    for forbidden in ("antigravity", "gemini", "claude", "cursor"):
        if name.startswith(forbidden):
            errors.append(f"Plugin name must not start with {forbidden!r}")

    version = str(manifest.get("version", "")).strip()
    if not re.match(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$", version):
        errors.append(f"Invalid SemVer in plugin.json version: {version!r}")

    logo = manifest.get("logo")
    if logo and not (PLUGIN_ROOT / logo).exists():
        errors.append(f"Missing logo asset: {logo}")

    prompts = manifest.get("suggestedPrompts", [])
    if len(prompts) > 3:
        errors.append("suggestedPrompts must have at most 3 items")

    skills_dir = PLUGIN_ROOT / "skills"
    if skills_dir.exists():
        for skill_folder in skills_dir.iterdir():
            if not skill_folder.is_dir():
                continue
            skill_md = skill_folder / "SKILL.md"
            if not skill_md.exists():
                errors.append(f"Missing SKILL.md in {skill_folder.name}")
                continue
            fm = parse_frontmatter(skill_md)
            if fm.get("name") != skill_folder.name:
                errors.append(f"Skill frontmatter name {fm.get('name')!r} != dir {skill_folder.name!r}")
            if not fm.get("description"):
                errors.append(f"Skill {skill_folder.name} missing description")

    rules_dir = PLUGIN_ROOT / "rules"
    if rules_dir.exists():
        for rule_md in rules_dir.glob("*.md"):
            if rule_md.name in ("AGENTS.md", "GEMINI.md"):
                continue
            if rule_md.stat().st_size >= 24_000:
                errors.append(
                    f"rules/{rule_md.name} must stay under Antigravity 24,000-byte per-file rule cap "
                    f"(got {rule_md.stat().st_size} bytes)"
                )
            fm = parse_frontmatter(rule_md)
            if fm.get("trigger") == "glob" and not fm.get("globs"):
                errors.append(f"Rule {rule_md.name} uses trigger: glob without globs string")

    agents_dir = PLUGIN_ROOT / "agents"
    if agents_dir.exists():
        for agent_md in agents_dir.glob("*.md"):
            fm = parse_frontmatter(agent_md)
            if not fm.get("name") or not fm.get("description"):
                errors.append(f"Agent {agent_md.name} missing name or description")
            if fm.get("subagent") == "true" and "model" in fm:
                errors.append(
                    f"Subagent {agent_md.name} must omit frontmatter 'model:' "
                    f"(got {fm['model']!r}) to avoid overriding caller explicit model or triggering tier-alias misrouting"
                )
            elif fm.get("model") and fm["model"] not in ("inherit", "flash_lite", "flash", "pro"):
                errors.append(f"Agent {agent_md.name} has invalid model tier: {fm['model']!r}")
        for slim_name, expect_main, expect_sub in (
            ("pdd-lean-worker.md", "false", "true"),
            ("pdd-lean-reviewer.md", "false", "true"),
            ("pdd-lean-launcher.md", "true", "false"),
        ):
            slim_path = agents_dir / slim_name
            if not slim_path.exists():
                errors.append(f"Missing required slim agent: agents/{slim_name}")
                continue
            sfm = parse_frontmatter(slim_path)
            stxt = slim_path.read_text(encoding="utf-8")
            if "model" in sfm:
                errors.append(f"Slim agent {slim_name} must omit frontmatter 'model:' to honor run_workflow model=")
            if sfm.get("excludeDefaultComponents") != "true":
                errors.append(f"Slim agent {slim_name} must set excludeDefaultComponents: true")
            if sfm.get("inheritCustomizations") != "false":
                errors.append(f"Slim agent {slim_name} must set inheritCustomizations: false")
            if sfm.get("inheritMcp") != "false":
                errors.append(f"Slim agent {slim_name} must set inheritMcp: false")
            if sfm.get("mainAgent") != expect_main or sfm.get("subagent") != expect_sub:
                errors.append(
                    f"Slim agent {slim_name} expected mainAgent={expect_main}, subagent={expect_sub}; "
                    f"got mainAgent={sfm.get('mainAgent')}, subagent={sfm.get('subagent')}"
                )
            if slim_name == "pdd-lean-launcher.md":
                for req_dep in ("run_workflow", "pdd-lean-worker.md", "pdd-lean-reviewer.md"):
                    if req_dep not in stxt:
                        errors.append(f"Slim launcher {slim_name} missing required declaration: {req_dep}")

    hooks_path = PLUGIN_ROOT / "hooks.json"
    if hooks_path.exists():
        hooks_data = json.loads(hooks_path.read_text(encoding="utf-8"))
        for group_name, group_cfg in hooks_data.items():
            for ev in ("SessionStart", "PreInvocation", "PostInvocation", "Stop"):
                if ev in group_cfg:
                    if not isinstance(group_cfg[ev], list):
                        errors.append(f"hooks.json {group_name}.{ev} must be a list")
                    for h in group_cfg[ev]:
                        cmd = h.get("command", "")
                        if "${PLUGIN_ROOT}" in cmd:
                            errors.append(f"hooks.json {group_name}.{ev} should use relative ./scripts/... path, not ${{PLUGIN_ROOT}}")

    mcp_path = PLUGIN_ROOT / "mcp_config.json"
    if mcp_path.exists():
        mcp_data = json.loads(mcp_path.read_text(encoding="utf-8"))
        if "mcpServers" not in mcp_data:
            errors.append("mcp_config.json missing mcpServers key")

    workflow_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    if workflow_path.exists():
        wf_src = workflow_path.read_text(encoding="utf-8")
        try:
            compile(wf_src, str(workflow_path), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        except SyntaxError as exc:
            errors.append(f"agy_pdd_workflow.py has syntax error: {exc}")
        for required_token in (
            "class ManagedSession",
            "_deterministic_gatekeeper_merge",
            "_run_local_quality_gate",
            "TIER_MODEL_MATRIX",
            "EXPLICIT_MODEL_FALLBACK_MAP",
            "_normalize_explicit_model",
            "_resolve_workflow_model_tier",
            "_read_agent_tokens",
            "_collect_build_env_hint",
            "_resolve_maven_java_version",
            "_sync_fast_verify_commands_on_adopt",
            "_is_test_path",
            "skip_plan",
            "_is_secret_file_path",
            "_cleanup_task_handoff",
            "_execute_phase6_closeout",
            "_resolve_selected_p2_issues",
            "COMMIT_MSG_SCHEMA",
            "closeout_only",
            "p2_fix_all",
            "p2_fix_items",
            "engine_active",
            "engine_pid",
            "inherit_prev_p2",
            "watermark_override",
            "same_round_turn2_watermark_tokens",
            "dual_session_patch_bytes",
            "commit_mode",
            "0-token-template",
            "by_model",
            "_format_local_gate_summary",
            "_format_by_model_summary",
            "_reviewer_noise_guard",
            "cache_hit_rate",
            "_matches_tier_l",
            "L_TIER_COMBO_PATTERNS",
            "_validate_suggested_commit",
            "_extract_routed_markdown_paths",
            "0-token-work-agent",
            "suggested_commit",
            "verified_fast_commands",
            "verified_full_commands",
            "env_pitfalls",
            "p2_reviewer",
            "_build_recheck_cold_prefix",
            "_extract_markdown_toc_after",
            "dedup_from_turn1",
            "可行动改进建议",
            "file:start-end",
            "严禁对 >800 行既有大文件无界逐段通读",
            "_resolve_antigravity_app_data_dir",
            "_read_transcript_active_context_tokens",
            "measured_transcript",
            "local_gate_fix_watermark_tokens",
            "_classify_standards_priority",
            "recheck_standards_max_chars",
            "dual_session_min_files",
            "same_session_turn2",
            "_is_doc_path",
            "_is_prod_code_path",
            "dual_session_min_files_prod_patch_bytes",
            "dual_session_raw_patch_bytes",
            "r1_single_turn_max_bytes",
            "r1_single_turn_max_prod_files",
            "r1_tier_m_single_turn_max_prod_files",
            "r1_tier_m_single_turn_max_prod_bytes",
            "r1_tier_m_single_turn_max_payload_tokens",
            "r2_warm_single_turn_max_prod_bytes",
            "target_range_coalesce_max_lines",
            "_capture_round_file_snapshot",
            "_compute_snapshot_incremental_diff",
            "compact_impl_handoff",
            "p2_light_work_max_items",
            "p2_light_work_localized_max_items",
            "_is_localized_p2_batch",
            "高信噪比输出收敛",
            "_read_transcript_call_stats",
            "_calc_eff_in",
            "_collect_session_ids",
            "_summarize_diff_stat",
            "_format_change_overview",
            "_build_r1_combined_tail",
            "p2_work_downgraded",
            "last_turn_start_ts",
            "effective_ttl_seconds",
            "cache_ttl_tiered",
            "dual_session_raw_min_prod_patch_bytes",
            "_normalize_issue_desc_no_loc",
            "_can_same_axis_or_shifted_p2_merge",
            "_dedup_p2_line_shifted",
            "_scan_diff_for_secrets",
            "严禁执行无界整文件",
            "r2_reboot_single_turn_max_prod_bytes",
            "_build_r2_recheck_combined_tail",
            "primary_implementer_model",
            "run_session_ids",
            "_record_run_session_id",
            "_NON_CODING_KNOWLEDGE_PREFIXES",
            "_extract_target_range_excerpts",
            "standards_max_chars",
            "work_standards_max_chars",
            "work_standards_excerpt",
            "spec_static_prefix",
            "target_ranges",
            "禁止在规划阶段执行耗时全量基线测试套件",
            "禁止预写大段完整实现代码",
            "已预注入范围禁止无界整文件重读",
            "cross_session_prefix_cache_ttl_seconds",
            "model_last_active_at",
            "_select_warm_same_family_model",
            "cold_start_cache",
            "prefix_cache_decisions",
            "_hash_workspace_file",
            "initial_dirty_hashes",
            "_collect_known_task_files",
            "_resolve_overlap_dirty_paths",
            "overlap_included_files",
            "head_drifted",
            "LEAN_IMPL_SCHEMA",
            "LEAN_DEFECT_REVIEW_SCHEMA",
            "_discover_verify_commands",
            "_extract_requirement_target_files",
            "_collect_lean_code_context",
            "_should_use_inline_plan",
            "_scan_diff_static_rules",
            "_decide_lean_review_mode",
            "gate-only-skip-review",
            "single-session-lean-defect",
            "SLIM_WORKER_AGENT",
            "SLIM_REVIEWER_AGENT",
            "_resolve_use_slim_agents",
            "_normalize_extra_constraints",
            "_is_agent_resolution_error",
            "_await_oneshot_agent",
            "_cold_context_header",
            "slim_agents_source",
            "fallback_self",
            "extra_constraints",
        ):
            if required_token not in wf_src:
                errors.append(f"agy_pdd_workflow.py missing required v2 component: {required_token}")
        if "Review Gatekeeper R" in wf_src:
            errors.append("agy_pdd_workflow.py must NOT spawn an LLM Review Gatekeeper")

    mcp_path_py = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    if mcp_path_py.exists():
        mcp_src = mcp_path_py.read_text(encoding="utf-8")
        for mcp_tok in (
            "tool_cleanup_workflow",
            "tool_finalize_workflow",
            '"cleanup_workflow"',
            '"finalize_workflow"',
            "inherit_previous_p2",
            "_matches_tier_l",
            "_extract_routed_markdown_paths",
            "p2_reviewer",
            "dual_session_patch_bytes",
            "_classify_standards_priority",
            "local_gate_fix_watermark_tokens",
            "dual_session_min_files",
            "recheck_standards_max_chars",
            "_is_doc_path",
            "dual_session_min_files_prod_patch_bytes",
            "dual_session_raw_patch_bytes",
            "r1_single_turn_max_bytes",
            "r1_single_turn_max_prod_files",
            "r1_tier_m_single_turn_max_prod_files",
            "r1_tier_m_single_turn_max_prod_bytes",
            "r1_tier_m_single_turn_max_payload_tokens",
            "r2_warm_single_turn_max_prod_bytes",
            "target_range_coalesce_max_lines",
            "p2_light_work_max_items",
            "p2_light_work_localized_max_items",
            "cross_session_prefix_cache_ttl_seconds",
            "cache_ttl_tiered",
            "dual_session_raw_min_prod_patch_bytes",
            "r2_reboot_single_turn_max_prod_bytes",
            "primary_implementer_model",
            "_NON_CODING_KNOWLEDGE_PREFIXES",
            "standards_max_chars",
            "work_standards_max_chars",
            "target_ranges",
            "_hash_workspace_file",
            "initial_dirty_hashes",
            "_collect_known_task_files",
            "_resolve_overlap_dirty_paths",
            "overlap_included_files",
            "head_drifted",
        ):
            if mcp_tok not in mcp_src:
                errors.append(f"handoff_mcp_server.py missing v2.1.3 token: {mcp_tok}")

    guard_path_py = PLUGIN_ROOT / "scripts" / "handoff_stop_guard.py"
    if guard_path_py.exists():
        guard_src = guard_path_py.read_text(encoding="utf-8")
        for g_tok in ("engine_active", "engine_pid", "os.kill"):
            if g_tok not in guard_src:
                errors.append(f"handoff_stop_guard.py missing v2.1.1 token: {g_tok}")

    reviewer_md = PLUGIN_ROOT / "agents" / "planner-reviewer.md"
    if reviewer_md.exists():
        rev_src = reviewer_md.read_text(encoding="utf-8")
        for r_tok in (">800 行", "严禁重复执行已通过的全量测试/校验命令", "p2_issues", "verified_fast_commands", "file:start-end", "可行动改进建议"):
            if r_tok not in rev_src:
                errors.append(f"agents/planner-reviewer.md missing v2.1.3 discipline: {r_tok}")

    impl_md = PLUGIN_ROOT / "agents" / "code-implementer.md"
    if impl_md.exists():
        impl_src = impl_md.read_text(encoding="utf-8")
        for i_tok in ("suggested_commit", "file:start-end", "严禁对 >800 行既有大文件无界逐段通读"):
            if i_tok not in impl_src:
                errors.append(f"agents/code-implementer.md missing v2.1.3 guidance: {i_tok}")

    readme_md = PLUGIN_ROOT / "README.md"

    skill_md = PLUGIN_ROOT / "skills" / "agy-pdd" / "SKILL.md"
    skill_ref_md = PLUGIN_ROOT / "skills" / "agy-pdd" / "references" / "workflow-reference.md"
    if not skill_ref_md.exists():
        errors.append("Missing progressive-disclosure reference: skills/agy-pdd/references/workflow-reference.md")
    if skill_md.exists():
        skill_src = skill_md.read_text(encoding="utf-8")
        if skill_md.stat().st_size >= 16 * 1024:
            errors.append(f"skills/agy-pdd/SKILL.md must stay lean under 16KB (got {skill_md.stat().st_size} bytes)")
        for s_tok in (
            "git status --short",
            "use_slim_agents",
            "extra_constraints",
            "pdd-lean-launcher",
            "fallback_self",
            "/agy-pdd-lean",
            "/agy-pdd-economy",
            "/agy-pdd-quality",
            "严禁绕过编排闭环",
            "references/workflow-reference.md",
        ):
            if s_tok not in skill_src:
                errors.append(f"skills/agy-pdd/SKILL.md missing required token: {s_tok}")
        skill_bundle_src = _read_main_skill_bundle_text()
        for ref_tok in (
            "initial_dirty_hashes",
            "overlap_included_files",
            "并发脏工作区重叠守卫",
        ):
            if ref_tok not in skill_bundle_src:
                errors.append(f"skills/agy-pdd bundle missing required token: {ref_tok}")

    for prof in ("lean", "economy", "quality"):
        shortcut_name = f"agy-pdd-{prof}"
        shortcut_md = PLUGIN_ROOT / "skills" / shortcut_name / "SKILL.md"
        if not shortcut_md.exists():
            errors.append(f"Missing profile shortcut skill: skills/{shortcut_name}/SKILL.md")
            continue
        if shortcut_md.stat().st_size >= 6 * 1024:
            errors.append(
                f"skills/{shortcut_name}/SKILL.md must stay lightweight (<6KB, got {shortcut_md.stat().st_size} bytes)"
            )
        sc_src = shortcut_md.read_text(encoding="utf-8")
        for req_tok in (
            f'"profile": "{prof}"',
            "scripts/agy_pdd_workflow.py",
            "use_slim_agents",
            "../agy-pdd/SKILL.md",
            "../agy-pdd/references/workflow-reference.md",
            "严禁绕过闭环",
        ):
            if req_tok not in sc_src:
                errors.append(f"skills/{shortcut_name}/SKILL.md missing required token: {req_tok}")
        if prof == "lean" and ('"max_rounds": 3' in sc_src or "max_rounds=3" in sc_src):
            errors.append("skills/agy-pdd-lean/SKILL.md must not hardcode max_rounds=3 (lean defaults to 2)")

    proto_md = PLUGIN_ROOT / "rules" / "handoff-protocol.md"
    if proto_md.exists():
        proto_src = proto_md.read_text(encoding="utf-8")
        for p_tok in ("initial_dirty_hashes", "overlap_included_files", "base_head"):
            if p_tok not in proto_src:
                errors.append(f"rules/handoff-protocol.md missing overlap guard token: {p_tok}")
    badge_ver = version.replace("-", "--")
    if readme_md.exists():
        readme_text = readme_md.read_text(encoding="utf-8")
        if f"badge/Release-v{badge_ver}-" not in readme_text:
            errors.append(f"README.md missing synced release badge for v{version}")
        if f"### v{version}" not in readme_text:
            errors.append(f"README.md missing ### v{version} summary entry")
        for sub_doc in USER_DOC_FILES[1:]:
            if not (PLUGIN_ROOT / sub_doc).exists():
                errors.append(f"Missing sub-documentation file: {sub_doc}")
            elif sub_doc not in readme_text:
                errors.append(f"README.md missing link to sub-documentation: {sub_doc}")

    changelog_md = PLUGIN_ROOT / "CHANGELOG.md"
    if not changelog_md.exists():
        errors.append("Missing CHANGELOG.md")
    elif f"## [v{version}]" not in changelog_md.read_text(encoding="utf-8"):
        errors.append(f"CHANGELOG.md missing ## [v{version}] section")

    release_py = PLUGIN_ROOT / "scripts" / "release.py"
    if not release_py.exists():
        errors.append("Missing scripts/release.py")
    else:
        try:
            compile(release_py.read_text(encoding="utf-8"), str(release_py), "exec")
        except SyntaxError as exc:
            errors.append(f"scripts/release.py has syntax error: {exc}")

    return errors


def _init_temp_git_repo(ws: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=str(ws), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(ws), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(ws), check=True)
    (ws / "AGENTS.md").write_text("# Standards\nAlways add type hints.\n", encoding="utf-8")
    (ws / "app.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    (ws / "pre_dirty.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(ws), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(ws), check=True)
    # Create a pre-existing dirty file before workflow starts
    (ws / "pre_dirty.txt").write_text("dirty before workflow\n", encoding="utf-8")


def run_mcp_and_hook_tests() -> None:
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    hook_script = PLUGIN_ROOT / "scripts" / "handoff_stop_guard.py"

    # Also test build_cli_stage_command directly via importlib
    spec = importlib.util.spec_from_file_location("handoff_mcp_server", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)

        proc = subprocess.Popen(
            [sys.executable, str(mcp_script), "--data-dir", tmpdir],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        def rpc(req_id: int, method: str, params: dict) -> dict:
            assert proc.stdin and proc.stdout
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())

        def call_tool(req_id: int, name: str, arguments: dict) -> dict:
            resp = rpc(req_id, "tools/call", {"name": name, "arguments": arguments})
            return json.loads(resp["result"]["content"][0]["text"])

        expected_ver = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"]
        init_resp = rpc(1, "initialize", {})
        assert init_resp["result"]["serverInfo"]["version"] == expected_ver

        # 1. Init workflow with auto tier detection (M tier balanced) + git baseline + standards discovery
        (ws / "unrelated_staged.txt").write_text("wip before workflow\n", encoding="utf-8")
        subprocess.run(["git", "add", "unrelated_staged.txt"], cwd=str(ws), check=True)
        wf = call_tool(2, "init_workflow", {"workspace_path": tmpdir, "requirement": "Add greeting formatting helper", "max_rounds": 3})
        assert wf["ok"] is True
        assert wf["tier"] == "M"
        assert wf["standards_files"] == ["AGENTS.md"]
        assert "pre_dirty.txt" in wf["git_baseline"]["initial_dirty_files"]
        assert wf["state"]["models"]["planner"] == "gemini-helium-high"
        assert wf["state"]["models"]["implementer"] == "gemini-helium-high"
        assert wf["state"]["models"]["reviewer"] == "gemini-4-neon-high"
        assert wf["state"]["models"]["committer"] == "gemini-helium-low"
        tid = wf["task_id"]

        # Verify S-tier economy routing & long non-L PRD stays Tier M (no false L-tier escalation)
        wf_s = call_tool(3, "init_workflow", {"workspace_path": tmpdir, "requirement": "fix typo in readme", "profile": "economy"})
        assert wf_s["tier"] == "S"
        assert wf_s["state"]["models"]["implementer"] == "gemini-helium-medium"
        assert wf_s["state"]["models"]["reviewer"] == "gemini-helium-high"

        long_prd_req = "新增一个常规列表筛选与导出接口，支持按时间区间与状态过滤。" + ("补充详细业务口径说明与字段展示约定。" * 30)
        assert len(long_prd_req) > 500
        wf_long = call_tool(30, "init_workflow", {"workspace_path": tmpdir, "requirement": long_prd_req, "profile": "balanced"})
        assert wf_long["tier"] == "M", f"Detailed >400-char PRD without L keywords should stay Tier M, got {wf_long['tier']}"

        # Verify dynamic CLI command routing
        cli_cmd_plan = mcp_mod.build_cli_stage_command("/usr/bin/agy", "plan", "p", wf["state"])
        assert "--model" in cli_cmd_plan and "gemini-helium-high" in cli_cmd_plan and "--mode=plan" in cli_cmd_plan
        wf_state_with_sess = json.loads(json.dumps(wf["state"]))
        wf_state_with_sess["sessions"]["implementer_session_id"] = "impl-s1"
        wf_state_with_sess["sessions"]["reviewer_session_ids"] = ["rev-s1"]
        cli_cmd_fix = mcp_mod.build_cli_stage_command("/usr/bin/agy", "fix", "f", wf_state_with_sess)
        assert "gemini-helium-high" in cli_cmd_fix and "--resume" in cli_cmd_fix and "impl-s1" in cli_cmd_fix
        cli_cmd_rev_warm = mcp_mod.build_cli_stage_command("/usr/bin/agy", "review", "r", wf_state_with_sess, resume_reviewer=True)
        assert "--resume" in cli_cmd_rev_warm and "rev-s1" in cli_cmd_rev_warm

        # 2. Save Plan Handoff with contract validation (existing file + missing file warning + AC extraction)
        p = call_tool(
            4,
            "save_plan_handoff",
            {
                "workspace_path": tmpdir,
                "task_id": tid,
                "planned_files": ["app.py", "missing_file.py", "new:helper.py"],
                "fast_verify_commands": ["python3 -c 'print(1)'"],
                "full_verify_commands": ["<command>"],
                "content": "# Plan Handoff\n- [ ] AC-1: Format greeting.\n",
            },
        )
        assert p["status"] == "READY_FOR_IMPL"
        assert p["plan_contract"]["ac_ids"] == ["AC-1"]
        assert p["plan_contract"]["missing_existing_files"] == ["missing_file.py"]
        assert p["plan_contract"]["contract_ok"] is False  # caught missing_file.py & placeholder <command>

        # 3. Modify files (staged + unstaged + newly untracked + out-of-plan file) & Save Impl Handoff
        (ws / "app.py").write_text("def greet(name: str = 'world') -> str:\n    return f'hi {name}'\n", encoding="utf-8")
        (ws / "helper.py").write_text("def fmt(x: str) -> str:\n    return x.strip()\n", encoding="utf-8")
        (ws / "unplanned.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=str(ws), check=True)

        i1 = call_tool(5, "save_impl_handoff", {"workspace_path": tmpdir, "task_id": tid, "round": 1, "content": "# Impl R1\nDone."})
        assert i1["status"] == "READY_FOR_REVIEW"
        assert "unplanned.py" in i1["out_of_plan_files"]
        assert "pre_dirty.txt" not in i1["git_summary"]["changed_files"]
        assert i1["git_summary"]["staged_diff_stat"] != ""
        assert "helper.py" in i1["git_summary"]["untracked_files"]

        # 4. Dual-Axis Review with BOTH combined p0_issues AND axis-specific lists -> union-merge must NOT drop items!
        r1 = call_tool(
            6,
            "save_review_report",
            {
                "workspace_path": tmpdir,
                "task_id": tid,
                "round": 1,
                "verdict": "APPROVED",
                "p0_issues": ["[Standards] Missing null guard in app.py:1"],
                "standards_p0_issues": ["Missing null guard in app.py:1"],
                "spec_p0_issues": ["AC-1 empty name edge case fails"],
                "standards_p1_issues": ["Missing docstring in helper.py:1"],
                "content": "# Review R1\n## Standards 轴评审\n...\n## Spec 轴评审\n...",
            },
        )
        assert r1["verdict"] == "CHANGES_REQUESTED"
        assert r1["p0_count"] == 2  # union of both axes without dropping spec_p0_issues!
        assert r1["standards_p0_count"] == 1
        assert r1["spec_p0_count"] == 1
        assert r1["p1_count"] == 1
        assert r1["standards_passed"] is False and r1["spec_passed"] is False

        # 5. Test docs_filter in get_workflow_state (prevents full-doc context bloat)
        st_filtered = call_tool(7, "get_workflow_state", {"workspace_path": tmpdir, "task_id": tid, "docs_filter": ["review"]})
        assert set(st_filtered["docs"].keys()) == {"latest_review"}
        assert "Review R1" in st_filtered["docs"]["latest_review"]

        # Re-point active workflow to tid before testing stop hook
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": tid, "state_path": str(ws / ".handoff" / tid / "state.json")}),
            encoding="utf-8",
        )

        # 6. Stop hook dynamically reads tier & models, supports relative/missing state_path, and blocks on CHANGES_REQUESTED
        hook_block = subprocess.run(
            [sys.executable, str(hook_script)],
            input=json.dumps({"hookEventName": "Stop", "cwd": tmpdir}),
            capture_output=True,
            text=True,
            check=True,
        )
        hb_json = json.loads(hook_block.stdout)
        assert hb_json.get("decision") == "continue"
        assert "Tier M" in hb_json["reason"] and "Gemini Helium (High)" in hb_json["reason"]

        # Test relative state_path and fallback-by-task_id resilience in Stop hook
        for ptr_payload in (
            {"task_id": tid, "state_path": f".handoff/{tid}/state.json"},
            {"task_id": tid},
        ):
            (ws / ".handoff" / ".active-workflow.json").write_text(json.dumps(ptr_payload), encoding="utf-8")
            hb_rel = subprocess.run(
                [sys.executable, str(hook_script)],
                input=json.dumps({"hookEventName": "Stop", "cwd": tmpdir}),
                capture_output=True,
                text=True,
                check=True,
            )
            assert json.loads(hb_rel.stdout).get("decision") == "continue", f"Stop hook failed for ptr={ptr_payload}"

        # Restore absolute pointer for subsequent steps
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": tid, "state_path": str(ws / ".handoff" / tid / "state.json")}),
            encoding="utf-8",
        )

        # 6b. MCP finalize_workflow must reject non-APPROVED workflow and keep .handoff/ intact
        fin_blocked = call_tool(75, "finalize_workflow", {"workspace_path": tmpdir, "task_id": tid, "auto_push": False})
        assert fin_blocked["ok"] is False and fin_blocked["status"] == "BLOCKED_NOT_APPROVED", fin_blocked
        assert fin_blocked["committed"] is False and fin_blocked["cleaned"] is False
        assert (ws / ".handoff" / tid / "state.json").exists()
        assert json.loads((ws / ".handoff" / tid / "state.json").read_text(encoding="utf-8"))["status"] == "CHANGES_REQUESTED"

        # 7. Approve R2 with optional P2 -> Stop hook allows completion
        r2 = call_tool(
            8,
            "save_review_report",
            {
                "workspace_path": tmpdir,
                "task_id": tid,
                "round": 2,
                "verdict": "APPROVED",
                "p2_issues": ["[Standards] Minor naming polish"],
                "content": "# Review R2\nAll blocking resolved.",
            },
        )
        assert r2["verdict"] == "APPROVED" and r2["p2_count"] == 1
        hook_allow = subprocess.run(
            [sys.executable, str(hook_script)],
            input=json.dumps({"hookEventName": "Stop", "cwd": tmpdir}),
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(hook_allow.stdout) == {}

        # 8. Test MCP cleanup_workflow preserves sibling workflows and clears empty .handoff/
        other_tid = wf_s["task_id"]
        other_dir = ws / ".handoff" / other_tid
        assert other_dir.exists()
        cl_long = call_tool(9, "cleanup_workflow", {"workspace_path": tmpdir, "task_id": wf_long["task_id"]})
        assert cl_long["ok"] is True and cl_long["task_dir_removed"] is True and cl_long["handoff_root_removed"] is False
        assert (ws / ".handoff" / tid).exists() and other_dir.exists()

        # 9. Test MCP finalize_workflow: secret guard, hook failure, dirty/staged isolation, push & cleanup
        (ws / ".env").write_text("TOKEN=should-not-commit\n", encoding="utf-8")
        fin_secret = call_tool(10, "finalize_workflow", {"workspace_path": tmpdir, "task_id": tid, "auto_push": False})
        assert fin_secret["ok"] is False and fin_secret["status"] == "BLOCKED_SECRET_FILE"
        assert ".env" in fin_secret["secret_files"] and (ws / ".handoff" / tid).exists()
        (ws / ".env").unlink()

        # Allow .env.example and normal source file containing "secret"
        (ws / ".env.example").write_text("TOKEN=replace-me\n", encoding="utf-8")
        (ws / "secret_helper.py").write_text("def mask(v: str) -> str:\n    return '***'\n", encoding="utf-8")

        # Install failing pre-commit hook -> COMMIT_FAILED must keep .handoff/
        hook_file = ws / ".git" / "hooks" / "pre-commit"
        hook_file.write_text("#!/bin/sh\necho 'hook blocked' >&2\nexit 1\n", encoding="utf-8")
        hook_file.chmod(0o755)
        fin_hook = call_tool(11, "finalize_workflow", {"workspace_path": tmpdir, "task_id": tid, "auto_push": False})
        assert fin_hook["ok"] is False and fin_hook["status"] == "COMMIT_FAILED"
        assert "hook blocked" in fin_hook["error"] and (ws / ".handoff" / tid).exists()
        hook_file.unlink()

        # Pre-existing unrelated staged file (already in git_baseline.initial_dirty_files) verifies `--only` isolation
        with tempfile.TemporaryDirectory() as rem_dir:
            subprocess.run(["git", "init", "--bare", "-q", rem_dir], check=True)
            subprocess.run(["git", "remote", "add", "origin", rem_dir], cwd=str(ws), check=True)
            fin_ok = call_tool(12, "finalize_workflow", {"workspace_path": tmpdir, "task_id": tid, "auto_commit": True, "auto_push": True, "auto_cleanup": True})
            assert fin_ok["ok"] is True and fin_ok["status"] == "COMPLETED", f"Unexpected finalize result: {fin_ok}"
            assert fin_ok["committed"] is True and fin_ok["push_status"] == "PUSHED" and fin_ok["cleaned"] is True
            assert not (ws / ".handoff" / tid).exists()
            assert other_dir.exists()  # sibling task untouched
            committed_files = subprocess.run(["git", "show", "--name-only", "--pretty=format:", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.splitlines()
            assert "app.py" in committed_files and ".env.example" in committed_files and "secret_helper.py" in committed_files
            assert "pre_dirty.txt" not in committed_files and "unrelated_staged.txt" not in committed_files

        # Clean remaining sibling task -> empty .handoff/ directory should be removed
        cl_other = call_tool(13, "cleanup_workflow", {"workspace_path": tmpdir, "task_id": other_tid})
        assert cl_other["ok"] is True and cl_other["handoff_root_removed"] is True
        assert not (ws / ".handoff").exists()

        proc.terminate()
        proc.wait(timeout=5)


def _exec_workflow(
    wf_args: dict,
    ws: Path,
    fake_agent_cls,
    fake_tokens_used=None,
    *,
    cwd_override: Path | None = None,
) -> tuple[list[str], list[str]]:
    workflow_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = workflow_path.read_text(encoding="utf-8")
    phases: list[str] = []
    logs: list[str] = []

    async def fake_parallel(items, fn):
        return [await fn(item) for item in items]

    # Wrap top-level async workflow script via AST (preserves multiline string literals faithfully)
    tree = ast.parse(wf_src, filename=str(workflow_path), mode="exec")
    fn_def = ast.AsyncFunctionDef(
        name="_run_wf",
        args=ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]),
        body=tree.body,
        decorator_list=[],
    )
    wrapper_mod = ast.Module(body=[fn_def], type_ignores=[])
    ast.fix_missing_locations(wrapper_mod)
    ns = {
        "args": wf_args,
        "WORKSPACES": (str(ws),),
        "phase": lambda name: phases.append(name),
        "log": lambda *a: logs.append(" ".join(str(x) for x in a)),
        "agent": fake_agent_cls,
        "parallel": fake_parallel,
    }
    if fake_tokens_used is not None:
        ns["tokens_used"] = fake_tokens_used
    exec(compile(wrapper_mod, str(workflow_path), "exec"), ns)
    prev_cwd = os.getcwd()
    prev_tel = os.environ.get("AGY_PDD_TELEMETRY_DIR")
    target_cwd = cwd_override if cwd_override is not None else ws
    os.chdir(str(target_cwd))
    if not wf_args.get("telemetry_dir") and prev_tel is None:
        os.environ["AGY_PDD_TELEMETRY_DIR"] = str(Path(tempfile.gettempdir()) / "agy-pdd-validate-telemetry")
    try:
        asyncio.run(ns["_run_wf"]())
    finally:
        os.chdir(prev_cwd)
        if prev_tel is None:
            os.environ.pop("AGY_PDD_TELEMETRY_DIR", None)
        else:
            os.environ["AGY_PDD_TELEMETRY_DIR"] = prev_tel
    return phases, logs


def run_workflow_m_tier_cache_tests() -> None:
    """Scenario 1: M-tier skip_plan + Phase 3.5 local gate intercept (0 Review LLM tokens) +
    Single-Session Two-Turn Dual-Axis + 0-Token Gatekeeper + Warm Cache R2 reuse & Spec Axis Skip."""
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        tid = "20261222-m-tier-cache"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "state.json").write_text(
            json.dumps(
                {
                    "task_id": tid,
                    "title": "M-tier cache test",
                    "requirement": "Add greeting helper",
                    "tier": "M",
                    "profile": "balanced",
                    "status": "READY_FOR_IMPL",
                    "plan_contract": {
                        "ac_ids": ["AC-1"],
                        "planned_files": ["app.py"],
                        "fast_verify_commands": ["python3 -c 'print(\"fast ok\")'"],
                        "full_verify_commands": ["python3 -c 'import app; assert app.greet() == \"hello\"'"],
                        "parallel_groups": [],
                    },
                    "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
                }
            ),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan Handoff\n- [ ] AC-1: greet returns hello.\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}),
            encoding="utf-8",
        )

        trace: list[tuple[int, str, str, str, int]] = []  # (instance_id, type_name, role, model, prompt_len)
        instance_counter = [0]
        work_calls = [0]
        review_calls = [0]

        class FakeAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                instance_counter[0] += 1
                self.inst_id = instance_counter[0]
                self.type_name = type_name
                self.role = role
                self.model = model
                self.prompts: list[str] = []

            def _handle_turn(self, prompt_text: str) -> dict:
                self.prompts.append(prompt_text)
                trace.append((self.inst_id, self.type_name, self.role, str(self.model), len(prompt_text)))

                if "Work Agent" in self.role:
                    work_calls[0] += 1
                    if work_calls[0] == 1:
                        # First attempt intentionally fails local gate (`app.greet()` still returns 'hi')
                        return {"round": 1, "tests_passed": True, "impl_markdown": "# Impl R1 bad", "summary": "forgot to update greet"}
                    if work_calls[0] == 2:
                        # Local gate bounced back at 0 Review token cost! Fix app.py so local gate passes.
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'hello'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "# Impl R1 fixed", "summary": "fixed greet"}
                    # Round 2 P1 fix from Review
                    (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Return greeting.\"\"\"\n    return 'hello'\n", encoding="utf-8")
                    # Warm fix prompt must NOT re-dump full plan!
                    assert "Checkpoint Clean Reboot" not in prompt_text, "Expected warm append-only fix prompt"
                    return {"round": 2, "tests_passed": True, "impl_markdown": "# Impl R2 fixed P1", "summary": "added docstring"}

                if "Dual-Axis Reviewer" in self.role:
                    review_calls[0] += 1
                    if review_calls[0] == 1:
                        # R1 Turn 1: Standards Axis -> 1 P1 + 1 P2
                        return {
                            "axis": "standards",
                            "passed": False,
                            "p0_issues": [],
                            "p1_issues": [{"location": "app.py:1", "title": "Missing docstring", "evidence": "AGENTS.md rule", "fix_criteria": "Add docstring"}],
                            "p2_issues": [{"location": "app.py:2", "title": "Minor polish", "evidence": "style", "fix_criteria": "optional"}],
                            "markdown_report": "Standards R1 found 1 P1.",
                            "summary": "1 P1 found",
                        }
                    if review_calls[0] == 2:
                        # R1 Turn 2 (SAME instance! Warm cache hit!): Spec Axis -> PASS
                        assert "Layer 1 · Static" not in prompt_text, "Turn 2 Spec should reuse warm prefix without resending static layer"
                        return {
                            "axis": "spec",
                            "passed": True,
                            "p0_issues": [],
                            "p1_issues": [],
                            "p2_issues": [],
                            "markdown_report": "Spec R1 all AC passed.",
                            "summary": "All AC passed",
                        }
                    if review_calls[0] == 3:
                        # R2 Turn 1 (SAME instance! Warm cache hit!): Standards Re-Review -> PASS (Spec skipped!)
                        assert "Scope Lock" in prompt_text
                        return {
                            "axis": "standards",
                            "passed": True,
                            "p0_issues": [],
                            "p1_issues": [],
                            "p2_issues": ["Minor polish"],
                            "markdown_report": "Standards R2 verified fixed.",
                            "summary": "All clear",
                        }
                    raise AssertionError(f"Unexpected extra review call #{review_calls[0]} (Spec should be skipped on R2!)")

                raise AssertionError(f"Unexpected agent spawned: {self.role}")

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._handle_turn(prompt)

                return _turn()

        _, logs = _exec_workflow({"skip_plan": True, "max_rounds": 3, "r1_tier_m_single_turn_max_prod_bytes": 0, "auto_fix_p2_max_items": 0}, ws, FakeAgent)

        # Assertions:
        # 1. No LLM Gatekeeper ever spawned; all workflow agents use type_name="self" + exact model routing
        assert not any("Gatekeeper" in role for _, _, role, _, _ in trace)
        assert all(tn == "self" for _, tn, _, _, _ in trace), f"Workflow agents must use type_name='self' to avoid model:inherit override: {trace}"
        assert all(m == "Gemini Helium (High)" for _, _, role, m, _ in trace if "Work Agent" in role), f"M-tier Work Agent must route to Gemini Helium (High): {trace}"
        assert all(m == "Gemini Neon (High)" for _, _, role, m, _ in trace if "Dual-Axis Reviewer" in role), f"M-tier Reviewer must route to Gemini Neon (High): {trace}"
        # 2. Local gate intercepted attempt 1 BEFORE any Reviewer was called
        assert any("[Local Gate R1] FAIL" in l for l in logs)
        # 3. Exactly 2 agent instances total across entire 2-round workflow (1 persistent Work Agent + 1 persistent Dual-Axis Reviewer)!
        work_ids = {iid for iid, _, role, _, _ in trace if "Work Agent" in role}
        rev_ids = {iid for iid, _, role, _, _ in trace if "Dual-Axis Reviewer" in role}
        assert len(work_ids) == 1, f"Work Agent should stay warm without reboot: {trace}"
        assert len(rev_ids) == 1, f"Reviewer should stay warm across Turn 1->2 and R1->R2: {trace}"
        assert review_calls[0] == 3, f"Expected 3 review turns (R1 Std, R1 Spec, R2 Std; R2 Spec skipped), got {review_calls[0]}"
        assert any("[Axis Skip R2] Spec axis inherited PASS" in l for l in logs)
        assert any("APPROVED with 0 blocking issues at Round 2 (optional P2=1)" in l for l in logs)
        assert any("status=AWAITING_P2_DECISION" in l for l in logs)
        assert (tdir / "03-review-r2.md").exists()


def run_workflow_ttl_and_watermark_tests() -> None:
    """Scenario 2: Verify TTL expiration cleanly triggers Checkpoint Reboot instead of stale reuse."""
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        tid = "20261222-ttl-reboot"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "TTL test",
                "requirement": "Update greet",
                "tier": "S",
                "profile": "balanced",
                "status": "READY_FOR_IMPL",
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: ok\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}),
            encoding="utf-8",
        )

        work_inst_ids: list[int] = []
        rev_inst_ids: list[int] = []
        counter = [0]
        r_turn = [0]

        class FakeAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                counter[0] += 1
                self.iid = counter[0]
                self.role = role
                self.model = model

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        work_inst_ids.append(self.iid)
                        assert self.model == "Gemini Helium (Medium)"  # S-tier locked exact display model
                        return {"round": len(work_inst_ids), "tests_passed": True, "impl_markdown": "# Impl", "summary": "ok"}
                    rev_inst_ids.append(self.iid)
                    r_turn[0] += 1
                    if r_turn[0] == 1:
                        return {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["fix edge"], "p2_issues": [], "markdown_report": "r1", "summary": "1 p1"}
                    if r_turn[0] == 2:
                        return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r1", "summary": "ok"}
                    return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r2", "summary": "ok"}

                return _turn()

        # Setting cache_ttl_seconds=0 forces immediate TTL expiration -> must Checkpoint Reboot!
        _, logs = _exec_workflow({"skip_plan": True, "cache_ttl_seconds": 0, "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, FakeAgent)
        assert len(set(work_inst_ids)) == 2, f"Expected Checkpoint Reboot on expired TTL, got work_inst_ids={work_inst_ids}"
        assert len(set(rev_inst_ids)) == 3, f"Expected Checkpoint Reboot on expired TTL for reviewer, got rev_inst_ids={rev_inst_ids}"
        assert any("work_reboots=1" in l for l in logs)


def run_workflow_l_tier_full_tests() -> None:
    """Scenario 3: L-tier Scouts -> Architect -> Plan Critique -> Parallel Groups ->
    Parallel Dual-Axis Reviewers (identical static prefix!) -> Persistent P0 Surgeon Escalation."""
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)

        called_roles: list[tuple[str, str]] = []
        r1_dual_prefixes: list[str] = []
        std_round = [0]

        class FakeAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model

            def _exec(self, prompt_text: str) -> dict:
                called_roles.append((self.role, str(self.model)))
                if "Scout" in self.role:
                    return {"focus": self.role, "relevant_files": ["app.py"], "key_symbols": ["greet"], "test_commands": ["python3 -c 'print(1)'"], "brief_markdown": "Found app.py"}
                if "Planner" in self.role:
                    return {
                        "plan_markdown": "# Plan Handoff\n- [ ] AC-1: Secure auth architecture.\n",
                        "recommended_tier": "L",
                        "planned_files": ["app.py", "new:mod_a.py", "new:mod_b.py"],
                        "fast_verify_commands": ["python3 -c 'print(\"ok\")'"],
                        "full_verify_commands": ["python3 -c 'print(\"full ok\")'"],
                        "parallel_groups": [
                            {"name": "mod-a", "files": ["mod_a.py"], "goal": "Create mod A"},
                            {"name": "mod-b", "files": ["mod_b.py"], "goal": "Create mod B"},
                        ],
                        "summary": "L-tier plan ready",
                    }
                if "Plan Critic" in self.role:
                    return {"approved": False, "critical_gaps": ["Add rate-limit guard"], "addendum_markdown": "Ensure rate limit check."}
                if "Parallel Worker:" in self.role:
                    return {"round": 1, "tests_passed": True, "impl_markdown": "parallel done", "summary": f"{self.role} done"}
                if "Work Agent" in self.role:
                    return {"round": 1, "tests_passed": True, "impl_markdown": "integrated", "summary": "integrated"}
                if "Standards Reviewer" in self.role:
                    std_round[0] += 1
                    if std_round[0] == 1:
                        r1_dual_prefixes.append(prompt_text.split("---\n### 评审任务指令", 1)[0])
                        return {"axis": "standards", "passed": False, "p0_issues": ["[Standards] Race condition in app.py:1"], "p1_issues": [], "p2_issues": [], "markdown_report": "p0", "summary": "1 p0"}
                    if std_round[0] == 2:
                        # Persist same P0 into R2 to trigger Surgeon escalation!
                        return {"axis": "standards", "passed": False, "p0_issues": ["[Standards] Race condition in app.py:1"], "p1_issues": [], "p2_issues": [], "markdown_report": "p0 persists", "summary": "still 1 p0"}
                    return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "fixed", "summary": "clear"}
                if "Spec Reviewer" in self.role:
                    r1_dual_prefixes.append(prompt_text.split("---\n### 评审任务指令", 1)[0])
                    return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "spec ok", "summary": "clear"}
                if "Surgeon" in self.role:
                    return {"root_cause": "Missing lock around shared counter", "fix_steps": ["Wrap increment in threading.Lock"], "target_files": ["app.py"]}
                raise AssertionError(f"Unexpected role: {self.role}")

            def __await__(self):
                async def _run():
                    return self._exec(self.prompt or "")

                return _run().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._exec(prompt)

                return _turn()

        _, logs = _exec_workflow(
            {
                "requirement": "核心安全鉴权架构重构",
                "tier": "L",
                "profile": "balanced",
                "enable_scouts": True,
                "enable_plan_critique": True,
                "force_dual_session_review": True,
                "max_rounds": 3,
                "cross_session_prefix_cache_ttl_seconds": 0,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            FakeAgent,
        )

        role_names = [r for r, _ in called_roles]
        # Verify full L-tier stages executed with exact display model routing
        assert any("Scout" in r and m == "Gemini Helium (Low)" for r, m in called_roles)
        assert any("Planner" in r and m == "Gemini Neon (High)" for r, m in called_roles)
        assert any("Plan Critic" in r and m == "Gemini Neon (Medium)" for r, m in called_roles)
        assert sum(1 for r in role_names if r.startswith("Parallel Worker:")) == 2
        assert all(m == "Gemini Helium (High)" for r, m in called_roles if r.startswith("Parallel Worker:") or r.startswith("Work Agent"))
        assert any("Surgeon" in r and m == "Gemini Neon (High)" for r, m in called_roles), f"Expected Surgeon escalation: {called_roles}"
        # Verify byte-for-byte identical static prefix between parallel Standards & Spec Reviewers!
        assert len(r1_dual_prefixes) == 2 and r1_dual_prefixes[0] == r1_dual_prefixes[1], "Parallel dual-axis reviewers must share byte-identical static prefix!"
        assert any("review_mode=dual-session-parallel" in l for l in logs)
        assert any("verdict=APPROVED" in l for l in logs)


def run_workflow_bare_auto_skip_plan_tests() -> None:
    """Scenario 4: Bare Args={} auto-detects unfinished active workflow with 01-plan-handoff.md
    and skips Phase 1, while refusing to auto-reuse an already APPROVED workflow."""
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        tid = "20261222-bare-skip"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "Bare auto skip",
                "requirement": "Update greet",
                "tier": "S",
                "profile": "balanced",
                "status": "READY_FOR_IMPL",
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: ok\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}),
            encoding="utf-8",
        )

        roles: list[str] = []
        r_turn = [0]

        class FakeAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    roles.append(self.role)
                    if "Work Agent" in self.role:
                        return {"round": 1, "tests_passed": True, "impl_markdown": "done", "summary": "done"}
                    r_turn[0] += 1
                    axis = "standards" if r_turn[0] == 1 else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        # 1. Bare Args={} on READY_FOR_IMPL must auto-skip Phase 1 Planner and succeed!
        _, logs = _exec_workflow({"run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, FakeAgent)
        assert not any("Planner" in r for r in roles), f"Planner should be auto-skipped on bare invocation: {roles}"
        assert any("[Plan Reused]" in l for l in logs)
        assert any("verdict=APPROVED" in l for l in logs)

        # 2. Explicit profile override on bare continuation (simulates /agy-pdd-economy bare invocation)
        # Reset status back to READY_FOR_IMPL with balanced profile, then run with explicit profile="economy"
        st_reset = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        st_reset["status"] = "READY_FOR_IMPL"
        st_reset["profile"] = "balanced"
        (tdir / "state.json").write_text(json.dumps(st_reset), encoding="utf-8")
        roles.clear()
        r_turn[0] = 0
        _, logs_eco = _exec_workflow(
            {"profile": "economy", "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            FakeAgent,
        )
        st_after_eco = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert not any("Planner" in r for r in roles), f"Planner should be skipped on profile-overridden bare invocation: {roles}"
        assert st_after_eco.get("profile") == "economy", f"Expected explicit profile override to 'economy', got {st_after_eco.get('profile')!r}"
        assert any("profile=economy" in l for l in logs_eco), f"Expected profile=economy in logs: {logs_eco}"

        # 3. Now that state.json is APPROVED, bare Args={} must NOT auto-reuse finished workflow!
        failed_as_expected = False
        try:
            _exec_workflow({"run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, FakeAgent)
        except ValueError as exc:
            failed_as_expected = "Missing required workflow argument" in str(exc)
        assert failed_as_expected, "Bare Args={} must not auto-reuse an already APPROVED workflow!"


def run_workflow_measured_watermark_tests() -> None:
    """Scenario 5: Verify `tokens_used(handle)` measured context triggers Checkpoint Clean Reboot
    at >=100k watermark (even when TTL is fresh and JSON reply is tiny), and stays warm below 100k."""
    for simulated_work_in, expect_reboots in ((105_000, 1), (60_000, 0)):
        with tempfile.TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            _init_temp_git_repo(ws)
            tid = f"20261223-wm-{simulated_work_in}"
            tdir = ws / ".handoff" / tid
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "state.json").write_text(
                json.dumps({
                    "task_id": tid,
                    "title": "Measured watermark test",
                    "requirement": "Update greet",
                    "tier": "M",
                    "profile": "balanced",
                    "status": "READY_FOR_IMPL",
                    "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
                }),
                encoding="utf-8",
            )
            (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: ok\n", encoding="utf-8")
            (ws / ".handoff" / ".active-workflow.json").write_text(
                json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}),
                encoding="utf-8",
            )

            work_insts: list[int] = []
            work_prompts: list[str] = []
            counter = [0]
            r_turn = [0]
            usage_by_handle: dict[int, dict[str, int]] = {}

            class FakeAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    counter[0] += 1
                    self.iid = counter[0]
                    self.conversation_id = f"conv-{self.iid}"
                    self.role = role
                    self.model = model
                    usage_by_handle[self.iid] = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            work_insts.append(self.iid)
                            work_prompts.append(prompt)
                            # Simulate heavy multi-turn tool reads inside R1 with a tiny JSON finish payload
                            u = usage_by_handle[self.iid]
                            u["input_tokens"] += simulated_work_in if len(work_insts) == 1 else 15_000
                            u["cache_read_tokens"] += 500_000
                            u["output_tokens"] += 8_000
                            u["total_tokens"] = u["input_tokens"] + u["cache_read_tokens"] + u["output_tokens"]
                            return {"round": len(work_insts), "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        r_turn[0] += 1
                        u = usage_by_handle[self.iid]
                        u["input_tokens"] += 40_000 if r_turn[0] == 1 else 4_000
                        u["cache_read_tokens"] += 120_000
                        u["output_tokens"] += 3_000
                        u["total_tokens"] = u["input_tokens"] + u["cache_read_tokens"] + u["output_tokens"]
                        if r_turn[0] == 1:
                            return {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["fix edge"], "p2_issues": [], "markdown_report": "r1", "summary": "1 p1"}
                        if r_turn[0] == 2:
                            return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r1", "summary": "ok"}
                        return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r2", "summary": "ok"}

                    return _turn()

            def fake_tokens_used(handle=None):
                if handle is None:
                    return {
                        k: sum(u[k] for u in usage_by_handle.values())
                        for k in ("input_tokens", "output_tokens", "cache_read_tokens", "total_tokens")
                    }
                return dict(usage_by_handle.get(getattr(handle, "iid", -1), {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}))

            _, logs = _exec_workflow(
                {"skip_plan": True, "cache_ttl_seconds": 240, "context_watermark_tokens": 100_000, "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws,
                FakeAgent,
                fake_tokens_used=fake_tokens_used,
            )
            assert any("[measured]" in l for l in logs), f"Expected measured context logs: {logs}"
            assert any(f"work_reboots={expect_reboots}" in l for l in logs), f"Expected work_reboots={expect_reboots}: {logs}"
            assert len(set(work_insts)) == (1 + expect_reboots), f"work_insts={work_insts}"
            if expect_reboots == 1:
                assert any("watermark_exceeded" in l for l in logs), f"Expected watermark_exceeded log: {logs}"
                assert "Checkpoint Clean Reboot" in work_prompts[1]
            else:
                assert "Checkpoint Clean Reboot" not in work_prompts[1]
            # Verify P2-1: real sessions & metrics persisted into state.json
            saved_state = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert saved_state["sessions"]["implementer_session_id"] is not None
            assert len(saved_state["sessions"]["implementer_session_ids"]) == (1 + expect_reboots)
            assert len(saved_state["sessions"]["reviewer_session_ids"]) == 1
            assert saved_state["metrics"]["work_reboots"] == expect_reboots
            assert saved_state["metrics"]["workflow_total"]["input_tokens"] > 0
            assert "implementer" in saved_state["metrics"]["phases"]
            assert "reviewer" in saved_state["metrics"]["phases"]


def run_workflow_p1_p2_regression_tests() -> None:
    """Scenario 8: Verify P1-2 prod-first tiered diff inlining, P1-3 long-PRD tier M stability,
    P1-4A local-gate dedup instruction, P1-4B build env probe, and P2-1 planner session/metrics."""
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        # Add pom.xml + package.json markers to verify Phase 0 build env probe
        (ws / "pom.xml").write_text("<project><properties><java.version>1.8</java.version></properties></project>\n", encoding="utf-8")
        (ws / "package.json").write_text(json.dumps({"name": "demo", "scripts": {"test": "vitest", "lint": "eslint ."}}), encoding="utf-8")

        captured_prompts: dict[str, str] = {}
        counter = [0]

        class FakeAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                counter[0] += 1
                self.iid = counter[0]
                self.conversation_id = f"p12-conv-{self.iid}"
                self.prompt = prompt
                self.role = role
                self.model = model

            def _exec(self, prompt_text: str) -> dict:
                if "Planner" in self.role:
                    captured_prompts["planner"] = prompt_text
                    return {
                        "plan_markdown": "# Plan\n- [ ] AC-1: update app.py and add big test.\n",
                        "recommended_tier": "M",
                        "planned_files": ["app.py", "new:tests/test_big.py"],
                        "fast_verify_commands": ["python3 -c 'print(\"fast\")'"],
                        "full_verify_commands": ["python3 -c 'print(\"full\")'"],
                        "parallel_groups": [],
                        "summary": "plan ok",
                    }
                if "Work Agent" in self.role:
                    captured_prompts["work"] = prompt_text
                    # Modify production file (small) and create large test file (> inline_diff_max_bytes=1200)
                    (ws / "app.py").write_text("def greet() -> str:\n    return 'hello prod'\n", encoding="utf-8")
                    (ws / "tests").mkdir(exist_ok=True)
                    (ws / "tests" / "test_big.py").write_text(
                        "def test_big():\n" + ("    assert True  # padding line for size test\n" * 60),
                        encoding="utf-8",
                    )
                    return {"round": 1, "tests_passed": True, "impl_markdown": "impl ok", "summary": "impl ok"}
                if "Dual-Axis Reviewer" in self.role:
                    if "评审任务指令（Standards 轴" in prompt_text:
                        captured_prompts["reviewer_std"] = prompt_text
                        return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                    return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                raise AssertionError(f"Unexpected role: {self.role}")

            def __await__(self):
                async def _run():
                    return self._exec(self.prompt or "")

                return _run().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._exec(prompt)

                return _turn()

        long_req = "新增常规列表筛选与导出接口。" + ("补充详细业务口径和字段约定说明。" * 30)
        assert len(long_req) > 450

        _, logs = _exec_workflow(
            {"requirement": long_req, "tier": "auto", "inline_diff_max_bytes": 1200, "run_local_gate": True, "r1_tier_m_single_turn_max_prod_bytes": 0, "same_session_plan_mode": "off", "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            FakeAgent,
        )

        # P1-3: long requirement without L keywords stays Tier M (no Scout / Plan Critic)
        assert any("tier=M " in l for l in logs), f"Expected Tier M for long non-L PRD: {logs}"
        # P1-4B: Phase 0 build env probe injected into Planner & Work Agent
        assert "构建与测试环境基线" in captured_prompts["planner"]
        assert "Java / Maven" in captured_prompts["planner"] and "Node / JS" in captured_prompts["planner"]
        assert "构建与测试环境基线" in captured_prompts["work"]
        # P1-4A: run_local_gate=True avoids duplicating full_verify_commands in Work Agent
        assert "无需重复运行耗时的全量门禁命令" in captured_prompts["work"]
        # P1-2: Prod-first tiered diff inlining includes `app.py` diff while omitting large `tests/test_big.py`
        rev_p = captured_prompts["reviewer_std"]
        assert "优先内联生产代码" in rev_p
        assert "hello prod" in rev_p, "Production file diff must be inlined first!"
        assert "`tests/test_big.py`" in rev_p and "未内联" in rev_p
        # P2-1: Planner, Implementer, Reviewer conversation IDs persisted in state.json
        active = json.loads((ws / ".handoff" / ".active-workflow.json").read_text(encoding="utf-8"))
        st = json.loads(Path(active["state_path"]).read_text(encoding="utf-8"))
        assert st["sessions"]["planner_session_id"] == "p12-conv-1"
        assert st["sessions"]["implementer_session_id"] == "p12-conv-2"
        assert st["sessions"]["reviewer_session_ids"] == ["p12-conv-3"]
        assert "planner" in st["metrics"]["phases"] and "implementer" in st["metrics"]["phases"]


def run_workflow_v203_resilience_tests() -> None:
    """Scenario 9: Verify v2.0.3 Phase 3.5 timeout self-healing (`updated_full_verify_commands`),
    anti-deadlock stop on unchanged hanging command, and `skip_impl=True` breakpoint resume."""
    # Subcase A: Timeout -> Work Agent returns `updated_full_verify_commands` -> Gate PASSES without hanging again
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        tid = "20261223-v203-selfheal"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "Self heal timeout cmd",
                "requirement": "Update greet",
                "tier": "M",
                "profile": "balanced",
                "status": "READY_FOR_IMPL",
                "plan_contract": {
                    "ac_ids": ["AC-1"],
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -c 'print(\"fast ok\")'"],
                    "full_verify_commands": ["python3 -c 'import time, sys; print(\"COMPILE_OK_BEFORE_HANG\", flush=True); time.sleep(5)'"],
                    "parallel_groups": [],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: ok\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}),
            encoding="utf-8",
        )
        work_turns = [0]

        class SelfHealAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.type_name = type_name

            def __call__(self, prompt, schema=None):
                async def _turn():
                    assert self.type_name == "self"
                    if "Work Agent" in self.role:
                        work_turns[0] += 1
                        if work_turns[0] == 1:
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'healed'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "done"}
                        assert "COMPILE_OK_BEFORE_HANG" in prompt, "Timeout partial stdout should be surfaced to Work Agent!"
                        return {
                            "round": 1,
                            "tests_passed": True,
                            "impl_markdown": "fixed verify cmd",
                            "summary": "updated verify command",
                            "updated_full_verify_commands": ["python3 -c 'print(\"FAST_CLEAN_EXIT\")'"],
                        }
                    axis = "standards" if "评审任务指令（Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "local_gate_timeout_seconds": 1, "run_local_gate": True, "r1_tier_m_single_turn_max_prod_bytes": 0, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            SelfHealAgent,
        )
        assert any("TIMEOUT (>1s)" in l for l in logs), f"Expected timeout log: {logs}"
        assert any("adopted 1 updated full_verify_commands from Work Agent" in l for l in logs), f"Expected adopted cmd log: {logs}"
        assert any("[Local Gate R1] PASS" in l for l in logs), f"Expected gate pass after self-heal: {logs}"
        saved = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert saved["plan_contract"]["full_verify_commands"] == ["python3 -c 'print(\"FAST_CLEAN_EXIT\")'"]

    # Subcase B: Timeout -> Work Agent changes neither code nor command -> Anti-deadlock stops immediately!
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        tid = "20261223-v203-deadlock"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "Deadlock guard",
                "requirement": "Update greet",
                "tier": "M",
                "profile": "balanced",
                "status": "READY_FOR_IMPL",
                "plan_contract": {
                    "ac_ids": ["AC-1"],
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": ["python3 -c 'import time; time.sleep(5)'"],
                    "parallel_groups": [],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: ok\n", encoding="utf-8")

        class NoChangeAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        return {"round": 1, "tests_passed": True, "impl_markdown": "cannot fix env hang", "summary": "diagnosed"}
                    axis = "standards" if "评审任务指令（Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "local_gate_timeout_seconds": 1, "run_local_gate": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            NoChangeAgent,
        )
        assert sum(1 for l in logs if "TIMEOUT (>1s)" in l) == 1, f"Must not hang a second time on unchanged cmd: {logs}"
        assert any("ANTI-DEADLOCK STOP" in l for l in logs), f"Expected anti-deadlock log: {logs}"

    # Subcase C: `skip_impl=True` jumps straight to Phase 3.5 + Review with 0 Work Agent turns!
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'already implemented'\n", encoding="utf-8")
        tid = "20261223-v203-skipimpl"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "Skip impl resume",
                "requirement": "Update greet",
                "tier": "M",
                "profile": "balanced",
                "status": "READY_FOR_IMPL",
                "plan_contract": {
                    "ac_ids": ["AC-1"],
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": ["python3 -c 'import app; assert app.greet() == \"already implemented\"'"],
                    "parallel_groups": [],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: ok\n", encoding="utf-8")
        spawned: list[str] = []

        class ResumeAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                spawned.append(role)

            def __call__(self, prompt, schema=None):
                async def _turn():
                    req_fields = set((schema or {}).get("required") or [])
                    if {"standards", "spec"}.issubset(req_fields):
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    axis = "standards" if "评审任务指令（Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs = _exec_workflow({"task_id": tid, "skip_impl": True, "run_local_gate": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, ResumeAgent)
        assert not any("Work Agent" in r or "Planner" in r for r in spawned), f"skip_impl=True should not spawn Planner/Work Agent: {spawned}"
        assert any("[Impl Skipped]" in l for l in logs)
        assert any("[Local Gate R1] PASS" in l for l in logs)
        assert any("verdict=APPROVED" in l for l in logs)


def run_workflow_v210_closeout_and_p2_tests() -> None:
    """Scenario 10: v2.1.0 Phase 6 auto closeout, P2 pause, P2 fix loop (partial + regression + all),
    closeout_only, secret guard, hook fail, push fail, and 0-token commit message fallback."""

    def _setup_ready_repo(ws: Path, rem_dir: Path, tid: str) -> Path:
        subprocess.run(["git", "init", "--bare", "-q", str(rem_dir)], check=True)
        _init_temp_git_repo(ws)
        subprocess.run(["git", "remote", "add", "origin", str(rem_dir)], cwd=str(ws), check=True)
        (ws / "obsolete.txt").write_text("to delete\n", encoding="utf-8")
        subprocess.run(["git", "add", "obsolete.txt"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add obsolete"], cwd=str(ws), check=True)
        # Re-dirty pre_dirty.txt (tracked baseline dirty)
        (ws / "pre_dirty.txt").write_text("dirty before workflow\n", encoding="utf-8")
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "Greeting v2.1",
                "requirement": "更新问候语并清理废弃文件",
                "tier": "M",
                "profile": "balanced",
                "status": "READY_FOR_IMPL",
                "git_baseline": {
                    "is_git_repo": True,
                    "base_head": subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip(),
                    "branch": subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip(),
                    "initial_dirty_files": ["pre_dirty.txt"],
                },
                "plan_contract": {
                    "ac_ids": ["AC-1"],
                    "planned_files": ["app.py", "obsolete.txt", "new:note.txt"],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": ["python3 -c 'print(1)'"],
                    "parallel_groups": [],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: update greet.\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}),
            encoding="utf-8",
        )
        return tdir

    # Subcase A: P0=0, P1=0, P2=0 -> Auto Phase 6 (1x Helium Low committer + Chinese CC + AI Tags + --only + delete + push + cleanup)
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws = Path(tmpdir)
        rem = Path(rem_tmp)
        tid = "20261223-v210-auto-close"
        tdir_a = _setup_ready_repo(ws, rem, tid)
        (ws / "unrelated_staged.txt").write_text("unrelated wip\n", encoding="utf-8")
        subprocess.run(["git", "add", "unrelated_staged.txt"], cwd=str(ws), check=True)
        st_a = json.loads((tdir_a / "state.json").read_text(encoding="utf-8"))
        st_a["git_baseline"]["initial_dirty_files"].append("unrelated_staged.txt")
        (tdir_a / "state.json").write_text(json.dumps(st_a), encoding="utf-8")
        commit_calls: list[tuple[str, str]] = []

        class CleanAutoCloseAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model

            def _exec(self, prompt_text: str) -> dict:
                if "Work Agent" in self.role:
                    (ws / "app.py").write_text("def greet() -> str:\n    return 'v2.1'\n", encoding="utf-8")
                    (ws / "note.txt").write_text("added\n", encoding="utf-8")
                    (ws / "obsolete.txt").unlink()
                    return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "updated greet and cleaned obsolete"}
                if "Dual-Axis Reviewer" in self.role:
                    axis = "standards" if "评审任务指令（Standards 轴" in prompt_text else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                if "Committer" in self.role:
                    commit_calls.append((str(self.model), prompt_text))
                    assert "禁止调用任何工具" in prompt_text
                    return {"commit_type": "feat", "scope": "greet", "subject": "更新问候语并移除废弃文件", "body": "补充 note.txt 并删除 obsolete.txt。"}
                raise AssertionError(f"Unexpected role: {self.role}")

            def __await__(self):
                async def _run():
                    return self._exec(self.prompt or "")

                return _run().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._exec(prompt)

                return _turn()

        _, logs = _exec_workflow({"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0, "cross_session_prefix_cache_ttl_seconds": 0}, ws, CleanAutoCloseAgent)
        assert len(commit_calls) == 1 and commit_calls[0][0] == "Gemini Helium (Low)", f"commit_calls={commit_calls}"
        assert any("closeout_status=COMPLETED" in l and "push_status=PUSHED" in l and "cleaned=True" in l for l in logs), logs
        assert not (ws / ".handoff").exists(), ".handoff/ should be completely removed when empty"
        msg = subprocess.run(["git", "log", "-1", "--pretty=%B"], cwd=str(ws), capture_output=True, text=True, check=True).stdout
        assert "feat(greet): 更新问候语并移除废弃文件" in msg
        assert "AI-Coding: true" in msg and "AI-Agent: Antigravity" in msg and "AI-Model: Gemini Helium (High)" in msg
        local_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        remote_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(rem), capture_output=True, text=True, check=True).stdout.strip()
        assert local_head == remote_head
        committed = subprocess.run(["git", "show", "--name-only", "--pretty=format:", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.splitlines()
        assert set(committed) == {"app.py", "note.txt", "obsolete.txt"}, f"committed={committed}"
        assert "pre_dirty.txt" not in committed and "unrelated_staged.txt" not in committed

    # Subcase B + C: P2>0 pauses -> p2_fix_items=[1] runs R2 (both axes, strict lock, P1 bounce-back) -> R3 APPROVED -> Auto Phase 6
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws = Path(tmpdir)
        rem = Path(rem_tmp)
        tid = "20261223-v210-p2-loop"
        tdir = _setup_ready_repo(ws, rem, tid)
        spawned_b: list[str] = []

        class PauseOnP2Agent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                spawned_b.append(role)

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "r1 done"}
                    axis = "standards" if "评审任务指令（Standards 轴" in prompt else "spec"
                    p2s = ["Add docstring to greet", "Rename helper param"] if axis == "standards" else []
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": p2s, "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_b = _exec_workflow({"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0}, ws, PauseOnP2Agent)
        assert not any("Committer" in r for r in spawned_b), f"Must pause closeout when P2>0: {spawned_b}"
        assert (tdir / "state.json").exists() and (ws / ".handoff" / ".active-workflow.json").exists()
        st_b = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_b["closeout"]["status"] == "AWAITING_P2_DECISION" and st_b["closeout"]["pending_p2_count"] == 2
        assert any("P2-1:" in l and "P2-2:" in l for l in logs_b), logs_b

        # Now resume with p2_fix_items=[1], bare task_id auto-resolved from .active-workflow.json!
        rev_turns_c: list[tuple[str, str]] = []
        commit_calls_c = [0]

        class P2FixWithBounceAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model

            def _exec(self, prompt_text: str) -> dict:
                if "Work Agent" in self.role:
                    if "P2 顺手修复续跑 Round 2" in prompt_text:
                        assert "Add docstring to greet" in prompt_text
                        assert "Rename helper param" not in prompt_text
                        (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"temp\"\"\"\n    return 'hi'\n", encoding="utf-8")
                        return {"round": 2, "tests_passed": True, "impl_markdown": "r2 p2 fix", "summary": "fixed P2-1"}
                    # Phase 5 bounce-back Round 3
                    (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Return friendly greeting.\"\"\"\n    return 'hi'\n", encoding="utf-8")
                    return {"round": 3, "tests_passed": True, "impl_markdown": "r3 fixed p1", "summary": "improved docstring"}
                if "Dual-Axis Reviewer" in self.role:
                    rev_turns_c.append((self.role, prompt_text))
                    if len(rev_turns_c) == 1:
                        assert "P2 顺手修复严格范围锁定" in prompt_text and "Standards 轴" in prompt_text
                        return {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["Docstring too vague"], "p2_issues": [], "markdown_report": "p1", "summary": "1 p1"}
                    if len(rev_turns_c) == 2:
                        assert "P2 顺手修复严格范围锁定" in prompt_text and "Spec 轴" in prompt_text
                        return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                    # Round 3 Standards recheck -> Spec skipped -> APPROVED!
                    return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["Unselected residual note"], "markdown_report": "ok", "summary": "ok"}
                if "Committer" in self.role:
                    commit_calls_c[0] += 1
                    assert self.model == "Gemini Helium (Low)"
                    return {"commit_type": "refactor", "subject": "补全问候函数文档注释"}
                raise AssertionError(f"Unexpected role: {self.role}")

            def __await__(self):
                async def _run():
                    return self._exec(self.prompt or "")

                return _run().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._exec(prompt)

                return _turn()

        _, logs_c = _exec_workflow({"p2_fix_items": [1], "p2_single_turn_max_bytes": 0, "cross_session_prefix_cache_ttl_seconds": 0}, ws, P2FixWithBounceAgent)
        assert len(rev_turns_c) == 3, f"Expected R2 Std, R2 Spec, R3 Std (Spec skipped), got {len(rev_turns_c)}"
        assert any("[Axis Skip R3] Spec axis inherited PASS" in l for l in logs_c)
        assert commit_calls_c[0] == 1
        assert any("closeout_status=COMPLETED" in l and "cleaned=True" in l for l in logs_c), logs_c
        assert not (ws / ".handoff").exists()

    # Subcase D: p2_fix_all=True & closeout_only=True
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws = Path(tmpdir)
        rem = Path(rem_tmp)
        tid = "20261223-v210-closeout-only"
        tdir = _setup_ready_repo(ws, rem, tid)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'ready'\n", encoding="utf-8")
        st = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        st["status"] = "APPROVED"
        st["last_review"] = {"round": 1, "verdict": "APPROVED", "p0_count": 0, "p1_count": 0, "p2_count": 1, "p2_issues": ["[Standards] Nit"], "review_path": ""}
        (tdir / "state.json").write_text(json.dumps(st), encoding="utf-8")

        only_roles: list[str] = []

        class CloseoutOnlyAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model
                only_roles.append(f"{role}:{model}")

            def __await__(self):
                async def _run():
                    raise RuntimeError("simulated committer transient error")

                return _run().__await__()

        _, logs_d = _exec_workflow({"closeout_only": True}, ws, CloseoutOnlyAgent)
        assert len(only_roles) == 1 and "Committer" in only_roles[0] and "Gemini Helium (Low)" in only_roles[0], only_roles
        assert any("0-token Conventional Commit fallback template" in l for l in logs_d), logs_d
        assert any("closeout_status=COMPLETED" in l and "push_status=PUSHED" in l and "cleaned=True" in l for l in logs_d), logs_d
        assert not (ws / ".handoff").exists()
        fb_msg = subprocess.run(["git", "log", "-1", "--pretty=%B"], cwd=str(ws), capture_output=True, text=True, check=True).stdout
        assert "AI-Coding: true" in fb_msg and "AI-Model: Gemini Helium (High)" in fb_msg

    # Subcase E: p2_fix_all=True fixes ALL P2 items and auto-closes out
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws = Path(tmpdir)
        rem = Path(rem_tmp)
        tid = "20261223-v210-p2-all"
        tdir = _setup_ready_repo(ws, rem, tid)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
        st = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        st["status"] = "APPROVED"
        st["last_review"] = {"round": 1, "verdict": "APPROVED", "p0_count": 0, "p1_count": 0, "p2_count": 2, "p2_issues": ["[Standards] P2 alpha", "[Spec] P2 beta"], "review_path": ""}
        (tdir / "state.json").write_text(json.dumps(st), encoding="utf-8")

        class P2AllAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role

            def _exec(self, prompt_text: str) -> dict:
                if "Work Agent" in self.role:
                    assert "P2 alpha" in prompt_text and "P2 beta" in prompt_text
                    (ws / "app.py").write_text("def greet() -> str:\n    return 'all fixed'\n", encoding="utf-8")
                    return {"round": 2, "tests_passed": True, "impl_markdown": "fixed all", "summary": "fixed both P2"}
                if "Dual-Axis Reviewer" in self.role:
                    if "单 Turn 独立双轴合并复审" in prompt_text:
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    axis = "standards" if "Standards 轴" in prompt_text else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                if "Committer" in self.role:
                    return {"commit_type": "style", "subject": "完成全部可选优化项"}
                raise AssertionError(self.role)

            def __await__(self):
                async def _run():
                    return self._exec(self.prompt or "")

                return _run().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._exec(prompt)

                return _turn()

        _, logs_e = _exec_workflow({"task_id": tid, "p2_fix_all": True}, ws, P2AllAgent)
        assert any("closeout_status=COMPLETED" in l and "cleaned=True" in l for l in logs_e), logs_e
        assert not (ws / ".handoff").exists()

    # Subcase F: Fault tolerance — hook fail preserves .handoff/; push conflict keeps commit AND cleans .handoff/
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws = Path(tmpdir)
        rem = Path(rem_tmp)
        tid = "20261223-v210-faults"
        tdir = _setup_ready_repo(ws, rem, tid)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'fault-test'\n", encoding="utf-8")
        st = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        st["status"] = "APPROVED"
        (tdir / "state.json").write_text(json.dumps(st), encoding="utf-8")

        class DummyCommitAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt

            def __await__(self):
                async def _run():
                    return {"commit_type": "fix", "subject": "容错测试提交"}

                return _run().__await__()

        hook_file = ws / ".git" / "hooks" / "pre-commit"
        hook_file.write_text("#!/bin/sh\necho 'lint failed' >&2\nexit 1\n", encoding="utf-8")
        hook_file.chmod(0o755)
        _, logs_hf = _exec_workflow({"task_id": tid, "closeout_only": True}, ws, DummyCommitAgent)
        assert any("closeout_status=COMMIT_FAILED" in l and "cleaned=False" in l for l in logs_hf), logs_hf
        assert (tdir / "state.json").exists()
        hook_file.unlink()

        # Workflow-side secret file guard (.env) blocks commit and preserves .handoff/
        secret_file = ws / ".env"
        secret_file.write_text("API_SECRET=dummy-test-value\n", encoding="utf-8")
        _, logs_sec = _exec_workflow({"task_id": tid, "closeout_only": True}, ws, DummyCommitAgent)
        assert any("closeout_status=BLOCKED_SECRET_FILE" in l and "cleaned=False" in l for l in logs_sec), logs_sec
        assert (tdir / "state.json").exists(), ".handoff/ must be preserved when blocked by secret file"
        secret_file.unlink()

        # Advance bare remote via a clone so push fails non-fast-forward
        with tempfile.TemporaryDirectory() as clone_tmp:
            subprocess.run(["git", "push", "-q", "-u", "origin", "HEAD"], cwd=str(ws), check=True)
            subprocess.run(["git", "clone", "-q", str(rem), clone_tmp], check=True)
            subprocess.run(["git", "config", "user.email", "other@example.com"], cwd=clone_tmp, check=True)
            subprocess.run(["git", "config", "user.name", "Other"], cwd=clone_tmp, check=True)
            (Path(clone_tmp) / "remote_only.txt").write_text("conflict\n", encoding="utf-8")
            subprocess.run(["git", "add", "remote_only.txt"], cwd=clone_tmp, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "remote ahead"], cwd=clone_tmp, check=True)
            subprocess.run(["git", "push", "-q", "origin", "HEAD"], cwd=clone_tmp, check=True)

        _, logs_pf = _exec_workflow({"task_id": tid, "closeout_only": True}, ws, DummyCommitAgent)
        assert any("closeout_status=PUSH_FAILED" in l and "push_status=PUSH_FAILED" in l and "cleaned=True" in l for l in logs_pf), logs_pf
        assert not (ws / ".handoff").exists(), "Commit succeeded -> .handoff/ must still be cleaned on push failure"
        assert "容错测试提交" in subprocess.run(["git", "log", "-1", "--pretty=%s"], cwd=str(ws), capture_output=True, text=True, check=True).stdout

    # Subcase G: R2 P1 regressions — non-APPROVED/non-zero P0/P1 p2_fix guards, R2+ max_rounds Stop Hook,
    # Chinese filenames (core.quotepath=false), git mv rename atomicity (--only), and untracked dir baseline (-uall)
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws = Path(tmpdir)
        rem = Path(rem_tmp)
        tid = "20261223-v210-r2-guards"
        tdir = _setup_ready_repo(ws, rem, tid)

        # Create pre-existing untracked dir containing .env BEFORE baseline capture
        (ws / "local_dir").mkdir()
        (ws / "local_dir" / ".env").write_text("LOCAL_SECRET=ignore-me\n", encoding="utf-8")
        # Tracked file to rename via git mv during task + unrelated pre-staged file
        (ws / "old_mod.py").write_text("VAL = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "old_mod.py"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add old_mod"], cwd=str(ws), check=True)
        (ws / "unrelated_staged.txt").write_text("keep staged\n", encoding="utf-8")
        subprocess.run(["git", "add", "unrelated_staged.txt"], cwd=str(ws), check=True)

        # Capture real baseline via MCP helper (-uall must expand local_dir/.env)
        import importlib.util
        spec_mcp = importlib.util.spec_from_file_location("handoff_mcp_check", PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py")
        mcp_mod = importlib.util.module_from_spec(spec_mcp)
        spec_mcp.loader.exec_module(mcp_mod)
        real_baseline = mcp_mod.capture_git_baseline(ws)
        assert "local_dir/.env" in real_baseline["initial_dirty_files"], real_baseline
        assert "local_dir/" not in real_baseline["initial_dirty_files"], real_baseline

        st_g = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        st_g["git_baseline"] = real_baseline

        # Negative guards: p2_fix_mode rejects CHANGES_REQUESTED, ESCALATED, and APPROVED-with-P1
        for bad_status, bad_p0, bad_p1 in (
            ("CHANGES_REQUESTED", 0, 1),
            ("ESCALATED", 1, 0),
            ("APPROVED", 0, 1),
        ):
            st_bad = dict(st_g)
            st_bad["status"] = bad_status
            st_bad["last_review"] = {
                "round": 2,
                "verdict": bad_status,
                "p0_count": bad_p0,
                "p1_count": bad_p1,
                "p2_count": 1,
                "p0_issues": ["[Standards] P0"] if bad_p0 else [],
                "p1_issues": ["[Spec] P1"] if bad_p1 else [],
                "p2_issues": ["[Standards] P2 nit"],
            }
            (tdir / "state.json").write_text(json.dumps(st_bad), encoding="utf-8")
            try:
                _exec_workflow({"task_id": tid, "p2_fix_all": True}, ws, DummyCommitAgent)
                raise AssertionError(f"Expected ValueError for status={bad_status}, p0={bad_p0}, p1={bad_p1}")
            except ValueError:
                pass

        # R2 APPROVED -> p2_fix_items=[1] starts at R3 (loop_end_round=5), R3 P1 bounce keeps Stop Hook blocking (4 <= 5),
        # R4 passes and auto-commits Chinese file + atomic git mv rename without unrelated_staged.txt or local_dir/.env
        st_ok = dict(st_g)
        st_ok["status"] = "APPROVED"
        st_ok["round"] = 2
        st_ok["max_rounds"] = 3
        st_ok["last_review"] = {
            "round": 2,
            "verdict": "APPROVED",
            "p0_count": 0,
            "p1_count": 0,
            "p2_count": 1,
            "p0_issues": [],
            "p1_issues": [],
            "p2_issues": ["[Standards] Rename module and add Chinese doc"],
            "review_path": "",
        }
        (tdir / "state.json").write_text(json.dumps(st_ok), encoding="utf-8")

        hook_script = PLUGIN_ROOT / "scripts" / "handoff_stop_guard.py"
        rev_g_calls = [0]

        class R2GuardsAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role

            def _exec(self, prompt_text: str) -> dict:
                if "Work Agent" in self.role:
                    if "P2 顺手修复续跑 Round 3" in prompt_text:
                        st_mid = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
                        assert st_mid["max_rounds"] == 5, f"Expected synced max_rounds=5, got {st_mid['max_rounds']}"
                        subprocess.run(["git", "mv", "old_mod.py", "new_mod.py"], cwd=str(ws), check=True)
                        (ws / "说明.md").write_text("# 中文说明\n", encoding="utf-8")
                        return {"round": 3, "tests_passed": True, "impl_markdown": "renamed + doc", "summary": "r3 p2 fix"}
                    # Round 4 bounce-back: live engine sets status=FIXING & engine_active=True so Stop Hook passes through `{}`;
                    # when engine is inactive (crashed/manual) with CHANGES_REQUESTED, Stop Hook still blocks (round=4 <= max_rounds=5).
                    raw_bounce = (tdir / "state.json").read_text(encoding="utf-8")
                    st_bounce = json.loads(raw_bounce)
                    assert st_bounce["status"] == "FIXING" and st_bounce["round"] == 4 and st_bounce["max_rounds"] == 5, st_bounce
                    assert st_bounce.get("engine_active") is True and isinstance(st_bounce.get("engine_pid"), int), st_bounce
                    hb_live = subprocess.run(
                        [sys.executable, str(hook_script)],
                        input=json.dumps({"hookEventName": "Stop", "cwd": str(ws)}),
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                    assert json.loads(hb_live.stdout) == {}, f"Stop hook must allow live engine FIXING state: {hb_live.stdout}"
                    st_inactive = dict(st_bounce, status="CHANGES_REQUESTED", engine_active=False, engine_pid=None)
                    (tdir / "state.json").write_text(json.dumps(st_inactive), encoding="utf-8")
                    try:
                        hb = subprocess.run(
                            [sys.executable, str(hook_script)],
                            input=json.dumps({"hookEventName": "Stop", "cwd": str(ws)}),
                            capture_output=True,
                            text=True,
                            check=True,
                        )
                        assert json.loads(hb.stdout).get("decision") == "continue", f"Stop hook failed to block inactive R4 bounce: {hb.stdout}"
                    finally:
                        (tdir / "state.json").write_text(raw_bounce, encoding="utf-8")
                    (ws / "说明.md").write_text("# 中文说明（已完善）\n", encoding="utf-8")
                    return {"round": 4, "tests_passed": True, "impl_markdown": "fixed p1", "summary": "r4 fix"}
                if "Dual-Axis Reviewer" in self.role:
                    rev_g_calls[0] += 1
                    if rev_g_calls[0] == 1:
                        return {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["说明文档内容过简"], "p2_issues": [], "markdown_report": "p1", "summary": "1 p1"}
                    if rev_g_calls[0] == 2:
                        return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                    return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                if "Committer" in self.role:
                    return {"commit_type": "docs", "subject": "重命名模块并补充中文说明文档"}
                raise AssertionError(f"Unexpected role: {self.role}")

            def __await__(self):
                async def _run():
                    return self._exec(self.prompt or "")

                return _run().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._exec(prompt)

                return _turn()

        _, logs_g = _exec_workflow({"task_id": tid, "p2_fix_items": [1], "max_rounds": 3}, ws, R2GuardsAgent)
        assert any("closeout_status=COMPLETED" in l and "push_status=PUSHED" in l and "cleaned=True" in l for l in logs_g), logs_g
        assert not (ws / ".handoff").exists()
        show_ns = subprocess.run(
            ["git", "-c", "core.quotepath=false", "show", "--name-status", "--pretty=format:", "HEAD"],
            cwd=str(ws),
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert "说明.md" in show_ns, show_ns
        assert ("R100\told_mod.py\tnew_mod.py" in show_ns) or ("old_mod.py" in show_ns and "new_mod.py" in show_ns), show_ns
        assert "unrelated_staged.txt" not in show_ns and "local_dir/.env" not in show_ns, show_ns
        still_staged = subprocess.run(
            ["git", "-c", "core.quotepath=false", "diff", "--cached", "--name-only"],
            cwd=str(ws),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        assert still_staged == ["unrelated_staged.txt"], f"Expected unrelated_staged.txt to stay staged, got {still_staged}"

        # Also verify legacy baseline with folded directory entry 'local_dir/' filters out 'local_dir/.env'
        filtered_legacy = mcp_mod.capture_git_summary(ws, ["local_dir/", "unrelated_staged.txt"])
        assert "local_dir/.env" not in filtered_legacy["untracked_files"], filtered_legacy
        assert "local_dir/.env" not in filtered_legacy["changed_files"], filtered_legacy


def run_workflow_v211_p0_p1_fixes_tests() -> None:
    """Scenario 11: v2.1.1 P0+P1 fixes — Stop Hook engine_active/pid guard & REVIEWING/FIXING states,
    multi-round P2 inheritance (+ MCP inherit_previous_p2), same-round Turn 2 watermark exemption &
    large-patch dual-session routing, post-Phase-6 Committer metrics/by_model & economy 0-token commit mode."""
    import os

    hook_script = PLUGIN_ROOT / "scripts" / "handoff_stop_guard.py"
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"

    def _run_hook(ws: Path) -> dict:
        proc = subprocess.run(
            [sys.executable, str(hook_script)],
            input=json.dumps({"hookEventName": "Stop", "cwd": str(ws)}),
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    def _setup_repo(ws: Path, tid: str, rem: Path | None = None, profile: str = "balanced") -> Path:
        _init_temp_git_repo(ws)
        if rem is not None:
            subprocess.run(["git", "init", "--bare", "-q", str(rem)], check=True)
            subprocess.run(["git", "remote", "add", "origin", str(rem)], cwd=str(ws), check=True)
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "v2.1.1 test",
                "requirement": "更新问候语并验证 v2.1.1 修复",
                "tier": "M",
                "profile": profile,
                "status": "READY_FOR_IMPL",
                "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": ["pre_dirty.txt"]},
                "plan_contract": {
                    "ac_ids": ["AC-1"],
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": ["python3 -c 'print(1)'"],
                    "parallel_groups": [],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: update greet.\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}),
            encoding="utf-8",
        )
        return tdir

    # 11a. AC-1: Stop Hook engine_active + engine_pid liveness + REVIEWING/FIXING + exception finally cleanup
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261223-v211-guard"
        tdir = _setup_repo(ws, tid)
        st_path = tdir / "state.json"

        # Spawn & reap a short-lived process to get a guaranteed-dead PID
        dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
        dead_proc.wait(timeout=5)
        dead_pid = dead_proc.pid

        base_st = json.loads(st_path.read_text(encoding="utf-8"))
        base_st.update({
            "status": "CHANGES_REQUESTED",
            "round": 2,
            "max_rounds": 3,
            "last_review": {"p0_issues": [], "p1_issues": ["[Standards] fix bug"], "review_path": ".handoff/r1.md"},
        })

        # Alive PID -> pass through {}
        st_path.write_text(json.dumps({**base_st, "engine_active": True, "engine_pid": os.getpid()}), encoding="utf-8")
        assert _run_hook(ws) == {}, "Alive engine_pid must pass through Stop Hook"

        # Missing / non-int PID -> tolerant pass through {}
        for bad_pid in (None, "not-an-int", True):
            st_path.write_text(json.dumps({**base_st, "engine_active": True, "engine_pid": bad_pid}), encoding="utf-8")
            assert _run_hook(ws) == {}, f"Missing/non-int engine_pid={bad_pid!r} must pass through"

        # Dead PID -> stale crash residue MUST block (including FIXING / REVIEWING states)
        st_path.write_text(json.dumps({**base_st, "engine_active": True, "engine_pid": dead_pid}), encoding="utf-8")
        assert _run_hook(ws).get("decision") == "continue", "Dead engine_pid must still trigger Stop Hook block"
        for active_status in ("FIXING", "REVIEWING"):
            st_path.write_text(json.dumps({**base_st, "status": active_status, "engine_active": True, "engine_pid": os.getpid()}), encoding="utf-8")
            assert _run_hook(ws) == {}, f"Alive engine_pid in {active_status} must pass through Stop Hook"
            st_path.write_text(json.dumps({**base_st, "status": active_status, "engine_active": True, "engine_pid": dead_pid}), encoding="utf-8")
            assert _run_hook(ws).get("decision") == "continue", f"Dead engine_pid in {active_status} must trigger Stop Hook block"

        # engine_active=False -> block
        st_path.write_text(json.dumps({**base_st, "engine_active": False, "engine_pid": None}), encoding="utf-8")
        assert _run_hook(ws).get("decision") == "continue", "Inactive engine must trigger Stop Hook block"

        # Exception inside workflow while in FIXING must clear engine_active=False & engine_pid=None via finally,
        # and Stop Hook MUST still return decision="continue" for the unresolved P0/P1.
        st_path.write_text(json.dumps({**base_st, "status": "READY_FOR_IMPL", "engine_active": False, "engine_pid": None}), encoding="utf-8")

        class ExplodingAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _boom():
                    st_live = json.loads(st_path.read_text(encoding="utf-8"))
                    assert st_live.get("engine_active") is True and st_live.get("engine_pid") == os.getpid()
                    st_live["status"] = "FIXING"
                    st_path.write_text(json.dumps(st_live), encoding="utf-8")
                    raise RuntimeError("simulated crash inside Work Agent")

                return _boom()

        raised = False
        try:
            _exec_workflow({"task_id": tid, "skip_plan": True}, ws, ExplodingAgent)
        except RuntimeError:
            raised = True
        assert raised, "Expected ExplodingAgent to raise"
        st_after_err = json.loads(st_path.read_text(encoding="utf-8"))
        assert st_after_err.get("engine_active") is False and st_after_err.get("engine_pid") is None, st_after_err
        assert st_after_err.get("status") == "FIXING", st_after_err
        assert _run_hook(ws).get("decision") == "continue", f"Exception exit in FIXING must still block Stop Hook: {st_after_err}"

    # 11b. AC-2: Multi-round P2 inheritance (workflow + MCP save_review_report)
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws = Path(tmpdir)
        rem = Path(rem_tmp)
        tid = "20261223-v211-p2-inherit"
        tdir = _setup_repo(ws, tid, rem=rem)
        observed_states: list[tuple[str, str, bool]] = []
        r_calls = [0]

        class P2InheritAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role

            def _exec(self, prompt_text: str) -> dict:
                st_cur = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
                if "Work Agent" in self.role:
                    observed_states.append(("work", st_cur["status"], bool(st_cur.get("engine_active"))))
                    (ws / "app.py").write_text("def greet() -> str:\n    return 'v2.1.1'\n", encoding="utf-8")
                    return {"round": 1 if "Round 1" in prompt_text else 2, "tests_passed": True, "impl_markdown": "ok", "summary": "done"}
                if "Dual-Axis Reviewer" in self.role:
                    r_calls[0] += 1
                    observed_states.append(("review", st_cur["status"], bool(st_cur.get("engine_active"))))
                    if r_calls[0] == 1:
                        return {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["Fix edge case"], "p2_issues": ["Legacy P2 polish"], "markdown_report": "r1 std", "summary": "1 p1 1 p2"}
                    if r_calls[0] == 2:
                        return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r1 spec", "summary": "ok"}
                    # R2 Scope Lock returns p2_issues=[] -> MUST inherit R1 P2!
                    return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r2 std", "summary": "ok"}
                raise AssertionError(f"Should NOT spawn {self.role} when inherited P2 pauses closeout!")

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._exec(prompt)

                return _turn()

        _, logs_inh = _exec_workflow({"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0}, ws, P2InheritAgent)
        assert any(kind == "review" and st == "REVIEWING" and active for kind, st, active in observed_states), observed_states
        assert any(kind == "work" and st == "FIXING" and active for kind, st, active in observed_states), observed_states
        st_inh = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_inh["engine_active"] is False and st_inh["engine_pid"] is None
        assert st_inh["closeout"]["status"] == "AWAITING_P2_DECISION" and st_inh["closeout"]["pending_p2_count"] == 1
        assert st_inh["last_review"]["p2_issues"] == ["[Standards] Legacy P2 polish"], st_inh["last_review"]
        assert "Legacy P2 polish" in (tdir / "03-review-r2.md").read_text(encoding="utf-8")
        assert any("P2-1: [Standards] Legacy P2 polish" in l for l in logs_inh), logs_inh

        # Follow up with p2_fix_all=True -> inherit_prev_p2=False -> passes cleanly and closes out!
        class P2FixAllAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role

            def _exec(self, prompt_text: str) -> dict:
                if "Work Agent" in self.role:
                    (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Greet user.\"\"\"\n    return 'v2.1.1'\n", encoding="utf-8")
                    return {"round": 3, "tests_passed": True, "impl_markdown": "fixed p2", "summary": "p2 fixed"}
                if "Dual-Axis Reviewer" in self.role:
                    if "单 Turn 独立双轴合并复审" in prompt_text:
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    axis = "standards" if "Standards 轴" in prompt_text else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                if "Committer" in self.role:
                    return {"commit_type": "style", "subject": "落实遗留 P2 优化建议"}
                raise AssertionError(f"Unexpected role: {self.role}")

            def __await__(self):
                async def _run():
                    return self._exec(self.prompt or "")

                return _run().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._exec(prompt)

                return _turn()

        _, logs_done = _exec_workflow({"task_id": tid, "p2_fix_all": True}, ws, P2FixAllAgent)
        assert any("closeout_status=COMPLETED" in l and "p2_count=0" in l and "cleaned=True" in l for l in logs_done), logs_done
        assert not (ws / ".handoff").exists()

    # MCP save_review_report inherit_previous_p2 contract
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_v211", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        wf = mcp_mod.tool_init_workflow({"workspace_path": tmpdir, "requirement": "Test MCP P2 inherit"})
        tid = wf["task_id"]
        r1 = mcp_mod.tool_save_review_report({
            "workspace_path": tmpdir, "task_id": tid, "round": 1, "verdict": "CHANGES_REQUESTED",
            "standards_p1_issues": ["Fix P1"],
            "standards_p2_issues": ["Old P2 A"],
            "spec_p2_issues": ["Old P2 B"],
            "content": "# R1",
        })
        assert r1["p2_count"] == 2
        r2 = mcp_mod.tool_save_review_report({
            "workspace_path": tmpdir, "task_id": tid, "round": 2, "verdict": "APPROVED",
            "standards_p2_issues": ["Old P2 A", "New P2 C"],
            "content": "# R2",
        })
        assert r2["p2_count"] == 3, f"Expected inherited+deduped 3 P2s, got {r2['p2_issues']}"
        assert "[Standards] Old P2 A" in r2["p2_issues"] and "[Spec] Old P2 B" in r2["p2_issues"] and "[Standards] New P2 C" in r2["p2_issues"]
        r3 = mcp_mod.tool_save_review_report({
            "workspace_path": tmpdir, "task_id": tid, "round": 3, "verdict": "APPROVED",
            "inherit_previous_p2": False,
            "content": "# R3",
        })
        assert r3["p2_count"] == 0, r3

    # 11c. AC-3: Same-round Turn 2 watermark exemption (135k warm reuse, R2 cross-round reboots at >=100k) + large-patch dual routing
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261223-v211-turn2-wm"
        tdir = _setup_repo(ws, tid)
        usage_map: dict[int, dict[str, int]] = {}
        ctr = [0]
        rt = [0]
        rev_ids: list[int] = []

        class Turn2WatermarkAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                ctr[0] += 1
                self.iid = ctr[0]
                self.conversation_id = f"wm-{self.iid}"
                self.role = role
                usage_map[self.iid] = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}

            def __call__(self, prompt, schema=None):
                async def _turn():
                    u = usage_map[self.iid]
                    if "Work Agent" in self.role:
                        u["input_tokens"] += 15_000
                        u["total_tokens"] = u["input_tokens"]
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    rt[0] += 1
                    rev_ids.append(self.iid)
                    if rt[0] == 1:
                        # Turn 1 Standards ends at 135k (>=100k, <180k)
                        u["input_tokens"] += 135_000
                        u["total_tokens"] = u["input_tokens"]
                        return {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["Need fix"], "p2_issues": [], "markdown_report": "r1", "summary": "1 p1"}
                    if rt[0] == 2:
                        # Turn 2 Spec MUST warm-reuse same session (same iid) because of same_round_turn2_watermark_tokens=180k!
                        u["input_tokens"] += 5_000
                        u["total_tokens"] = u["input_tokens"]
                        return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r1", "summary": "ok"}
                    # Cross-round R2 Standards MUST reboot (new iid) under context_watermark_tokens=100k!
                    u["input_tokens"] += 10_000
                    u["total_tokens"] = u["input_tokens"]
                    return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r2", "summary": "ok"}

                return _turn()

        def fake_tok_wm(handle=None):
            if handle is None:
                return {k: sum(u[k] for u in usage_map.values()) for k in ("input_tokens", "cache_read_tokens", "output_tokens", "total_tokens")}
            return dict(usage_map.get(getattr(handle, "iid", -1), {}))

        _, logs_wm = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "context_watermark_tokens": 100_000,
                "same_round_turn2_watermark_tokens": 180_000,
                "r1_tier_m_single_turn_max_prod_bytes": 0,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            Turn2WatermarkAgent,
            fake_tokens_used=fake_tok_wm,
        )
        assert rev_ids[0] == rev_ids[1], f"Same-round Turn 2 must warm reuse Turn 1 session: {rev_ids}"
        assert rev_ids[2] != rev_ids[0], f"Cross-round R2 must reboot under 100k watermark: {rev_ids}"
        assert any("review_reboots=1" in l for l in logs_wm), logs_wm

    # Large patch_bytes > dual_session_patch_bytes (50_000) routes to dual-session-parallel
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261223-v211-large-patch"
        tdir = _setup_repo(ws, tid)
        # Modify tracked app.py so git diff -U6 captures >50KB (single untracked files are capped at 12KB in diff bundle)
        (ws / "app.py").write_text(
            "def greet() -> str:\n    return 'large'\n\nDATA = [\n"
            + ("    'padding_line_for_dual_session_routing_check',\n" * 1800)
            + "]\n",
            encoding="utf-8",
        )

        class DualRouteAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    axis = "standards" if "Standards Reviewer" in self.role else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_dp = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            DualRouteAgent,
        )
        assert any("mode=dual-session-parallel" in l and "patch_bytes=" in l and "threshold=75000" in l for l in logs_dp), logs_dp

    # 11d. AC-4: Post-Phase-6 Committer tokens included in FINAL_SUMMARY + by_model + economy/template 0-token commit
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws = Path(tmpdir)
        rem = Path(rem_tmp)
        tid = "20261223-v211-metrics"
        tdir = _setup_repo(ws, tid, rem=rem, profile="balanced")
        usage_m: dict[int, dict[str, int]] = {}
        cm_ctr = [0]

        class MetricsOrderAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                cm_ctr[0] += 1
                self.iid = cm_ctr[0]
                self.conversation_id = f"m-{self.iid}"
                self.prompt = prompt
                self.role = role
                self.model = model
                usage_m[self.iid] = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}

            def _exec(self, prompt_text: str) -> dict:
                u = usage_m[self.iid]
                if "Work Agent" in self.role:
                    (ws / "app.py").write_text("def greet() -> str:\n    return 'metrics'\n", encoding="utf-8")
                    u.update({"input_tokens": 10_000, "cache_read_tokens": 5_000, "output_tokens": 1_000, "total_tokens": 16_000})
                    return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                if "Dual-Axis Reviewer" in self.role:
                    u["input_tokens"] += 4_000
                    u["cache_read_tokens"] += 2_000
                    u["output_tokens"] += 500
                    u["total_tokens"] = u["input_tokens"] + u["cache_read_tokens"] + u["output_tokens"]
                    axis = "standards" if "Standards 轴" in prompt_text else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                if "Committer" in self.role:
                    u.update({"input_tokens": 33_600, "cache_read_tokens": 0, "output_tokens": 2_000, "total_tokens": 35_600})
                    return {"commit_type": "feat", "subject": "验证指标统计包含提交阶段"}
                raise AssertionError(f"Unexpected role: {self.role}")

            def __await__(self):
                async def _run():
                    return self._exec(self.prompt or "")

                return _run().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._exec(prompt)

                return _turn()

        def fake_tok_m(handle=None):
            if handle is None:
                return {k: sum(u[k] for u in usage_m.values()) for k in ("input_tokens", "cache_read_tokens", "output_tokens", "total_tokens")}
            return dict(usage_m.get(getattr(handle, "iid", -1), {}))

        _, logs_m = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "commit_mode": "llm", "r1_tier_m_single_turn_max_prod_bytes": 0, "cross_session_prefix_cache_ttl_seconds": 0, "auto_cleanup": False},
            ws,
            MetricsOrderAgent,
            fake_tokens_used=fake_tok_m,
        )
        # Expected new_in = 10_000 (work) + 8_000 (rev 2 turns) + 33_600 (committer) = 51_600
        assert any("tokens(new_in=51600," in l for l in logs_m), f"FINAL_SUMMARY must include Committer tokens: {logs_m}"
        st_m = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_m["metrics"]["phases"]["committer"]["total_tokens"] == 35_600, st_m["metrics"]["phases"]
        assert "Gemini Helium (Low)" in st_m["metrics"]["by_model"], st_m["metrics"]["by_model"]
        assert st_m["metrics"]["by_model"]["Gemini Helium (Low)"]["total_tokens"] == 35_600
        assert st_m["engine_active"] is False and st_m["engine_pid"] is None

    # economy profile (default commit_mode="auto") & explicit commit_mode="template" skip Committer LLM
    for prof, cm_arg in (("economy", "auto"), ("balanced", "template")):
        with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
            ws = Path(tmpdir)
            rem = Path(rem_tmp)
            tid = f"20261223-v211-tpl-{prof}"
            _setup_repo(ws, tid, rem=rem, profile=prof)
            spawned_roles: list[str] = []

            class NoCommitterAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    spawned_roles.append(role)

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text(f"def greet() -> str:\n    return '{prof}'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        if "Dual-Axis Reviewer" in self.role:
                            axis = "standards" if "Standards 轴" in prompt else "spec"
                            return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                        raise AssertionError(f"Committer LLM must be skipped in {prof}/{cm_arg}: {self.role}")

                    return _turn()

            _, logs_tpl = _exec_workflow(
                {"task_id": tid, "skip_plan": True, "profile": prof, "commit_mode": cm_arg, "r1_tier_m_single_turn_max_prod_bytes": 0},
                ws,
                NoCommitterAgent,
            )
            assert not any("Committer" in r for r in spawned_roles), spawned_roles
            assert any("0-token Conventional Commit template" in l for l in logs_tpl), logs_tpl
            assert any("closeout_status=COMPLETED" in l and "push_status=PUSHED" in l and "cleaned=True" in l for l in logs_tpl), logs_tpl
            assert not (ws / ".handoff").exists()

    # Invalid commit_mode must raise ValueError
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261223-v211-bad-cm"
        _setup_repo(ws, tid)
        bad_raised = False
        try:
            _exec_workflow({"task_id": tid, "skip_plan": True, "commit_mode": "invalid_mode"}, ws, object)
        except ValueError:
            bad_raised = True
        assert bad_raised, "Expected invalid commit_mode to raise ValueError"

    # 11e. v2.1.1 P2 polish regressions: _dedup order-independence, engine_active inside try:, FIXING before Phase 5a Surgeon
    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    assert wf_src.count('state["engine_active"] = True') == 1, "engine_active=True must appear only once"
    try_idx = wf_src.index("\ntry:\n")
    active_idx = wf_src.index('state["engine_active"] = True')
    assert active_idx > try_idx and active_idx - try_idx < 120, "engine_active=True must sit at the head of main try: block"
    fixing_idx = wf_src.index('state["status"] = "FIXING"', try_idx)
    surgeon_phase_idx = wf_src.index('phase(f"5a. Surgeon Escalation for Persistent P0', try_idx)
    assert fixing_idx < surgeon_phase_idx, "Phase 5 must transition state['status'] to 'FIXING' before Phase 5a Surgeon"

    # Verify _dedup keeps structured entry regardless of order via direct regex-sliced execution
    # (agy_pdd_workflow.py uses top-level `await` for run_workflow, so whole-file ast.parse is invalid)
    dedup_m = re.search(
        r"(    def _dedup\(xs: list\[str\]\) -> list\[str\]:\n(?:        .*\n|\n)+?        return out)",
        wf_src,
    )
    assert dedup_m, "_dedup not found in agy_pdd_workflow.py"
    dedup_ns: dict = {"re": re}
    wf_tree = ast.parse(wf_src)
    for node in wf_tree.body:
        name = node.name if isinstance(node, ast.FunctionDef) else (
            node.targets[0].id
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
            else None
        )
        if name in {"_ISSUE_AXIS_PREFIX_RE", "_strip_issue_axis_prefix"}:
            exec(compile(ast.get_source_segment(wf_src, node), "agy_pdd_workflow.py", "exec"), dedup_ns)
    exec(__import__("textwrap").dedent(dedup_m.group(1)), dedup_ns)
    _dedup_fn = dedup_ns["_dedup"]
    bare_item = "[Standards] Legacy polish"
    struct_item = "[Spec] `app.py:12` — Legacy polish | 证据: missing doc | 修复标准: add docstring"
    assert _dedup_fn([bare_item, struct_item]) == [struct_item], f"bare-then-structured failed: {_dedup_fn([bare_item, struct_item])}"
    assert _dedup_fn([struct_item, bare_item]) == [struct_item], f"structured-then-bare failed: {_dedup_fn([struct_item, bare_item])}"
    struct_item_b = "[Standards] `other.py:3` — Legacy polish | 证据: other | 修复标准: fix other"
    assert _dedup_fn([struct_item, struct_item_b]) == [struct_item, struct_item_b]

    # Verify agy-pdd skill bundle documents prod_patch_bytes > 75KB dual-session auto-routing in both table and param description
    skill_lines = _read_main_skill_bundle_text().splitlines()
    assert any("Phase 4 R1" in l and "prod_patch_bytes > 75KB" in l for l in skill_lines), "SKILL bundle routing table missing prod_patch_bytes > 75KB"
    assert any("force_dual_session_review" in l and "prod_patch_bytes > 75KB" in l for l in skill_lines), "SKILL bundle force_dual_session_review missing prod_patch_bytes > 75KB"


def run_workflow_v212_prompt_and_metrics_tests() -> None:
    """Scenario 12: v2.1.2 — _format_local_gate_summary, Reviewer prompt noise guards (R1/R2/P2),
    by_model cache_hit_rate, FINAL_SUMMARY by_model(...) formatting & version sync."""
    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")

    # 12a. Unit tests for top-level _format_local_gate_summary & _format_by_model_summary
    fn_ns: dict = {}
    for fn_name in ("_format_local_gate_summary", "_format_by_model_summary"):
        m = re.search(rf"^(def {fn_name}\b.*?\n(?:[ \t]+.*\n|\n)+?)(?=\n\S|\Z)", wf_src, re.M)
        assert m, f"{fn_name} not found at top level of agy_pdd_workflow.py"
        exec(m.group(1), fn_ns)

    fmt_gate = fn_ns["_format_local_gate_summary"]
    fmt_bm = fn_ns["_format_by_model_summary"]

    empty_g = fmt_gate({"passed": True, "warnings": [], "cmd_results": []})
    assert empty_g == "Local Gate Passed: True | Warnings: ['无']", empty_g
    assert "严禁重复运行" not in empty_g

    long_cmd = "python3 -c '" + ("x" * 140) + "'"
    mixed_g = fmt_gate({
        "passed": False,
        "warnings": ["out-of-plan"],
        "cmd_results": [
            {"command": long_cmd, "exit_code": 0, "elapsed_seconds": 1.24, "log_path": ".handoff/t/logs/gate-r1-1.log"},
            {"command": "pytest -q", "exit_code": 2, "elapsed_seconds": 3.5, "log_path": ".handoff/t/logs/gate-r1-2.log"},
        ],
    })
    assert mixed_g.splitlines()[0] == "Local Gate Passed: False | Warnings: ['out-of-plan']"
    assert "..." in mixed_g and long_cmd not in mixed_g
    assert "-> PASS (1.2s, log: `.handoff/t/logs/gate-r1-1.log`)" in mixed_g
    assert "-> FAIL(exit=2) (3.5s, log: `.handoff/t/logs/gate-r1-2.log`)" in mixed_g
    assert "以上标注 PASS 的本地门禁命令" in mixed_g
    assert "严禁重复运行上述全量校验命令" in mixed_g

    fail_only_g = fmt_gate({
        "passed": False,
        "warnings": [],
        "cmd_results": [{"command": "pytest", "exit_code": 1, "elapsed_seconds": 0.4, "log_path": "a.log"}],
    })
    assert "FAIL(exit=1)" in fail_only_g and "严禁重复运行" not in fail_only_g

    assert fmt_bm({}) == ""
    bm_str = fmt_bm({
        "Gemini Neon (High)": {"input_tokens": 2000, "cache_read_tokens": 6000, "output_tokens": 500, "total_tokens": 8500},
        "Gemini Helium (High)": {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 100, "total_tokens": 100},
        "0-token-template": {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "empty-unused": {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    })
    assert bm_str == (
        ", by_model(0-token-template: 0tok; "
        "Gemini Helium (High): new=0, cache=0 [0.0%], out=100; "
        "Gemini Neon (High): new=2000, cache=6000 [75.0%], out=500)"
    ), bm_str

    # 12b. Version sync check across all doc/script entrypoints (SSOT: plugin.json)
    ssot_ver = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"]
    ssot_badge_ver = ssot_ver.replace("-", "--")
    for rel, expected in (
        ("scripts/agy_pdd_workflow.py", f"(v{ssot_ver})"),
        ("scripts/handoff_stop_guard.py", f"(v{ssot_ver})"),
        ("skills/agy-pdd/SKILL.md", f"（v{ssot_ver}）"),
        ("rules/handoff-protocol.md", f"（v{ssot_ver}）"),
        ("README.md", f"badge/Release-v{ssot_badge_ver}-"),
        ("CHANGELOG.md", f"## [v{ssot_ver}]"),
    ):
        assert expected in (PLUGIN_ROOT / rel).read_text(encoding="utf-8"), f"{rel} missing {expected}"

    # 12c. E2E: R1 dual-session identical prefix + gate details + R2 Scope Lock + metrics/FINAL_SUMMARY
    def _setup_v212_repo(ws: Path, tid: str, rem: Path | None = None) -> Path:
        _init_temp_git_repo(ws)
        if rem is not None:
            subprocess.run(["git", "init", "--bare", "-q", str(rem)], check=True)
            subprocess.run(["git", "remote", "add", "origin", str(rem)], cwd=str(ws), check=True)
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid, "title": "v2.1.2 test", "requirement": "验证 v2.1.2 降噪与分模型统计",
                "tier": "M", "profile": "balanced", "status": "READY_FOR_IMPL",
                "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": ["pre_dirty.txt"]},
                "plan_contract": {
                    "ac_ids": ["AC-1"], "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": ["python3 -c 'print(42)'"],
                    "parallel_groups": [],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: update greet.\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}), encoding="utf-8")
        return tdir

    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws, rem = Path(tmpdir), Path(rem_tmp)
        tid = "20261223-v212-e2e"
        tdir = _setup_v212_repo(ws, tid, rem=rem)
        captured_prompts: list[tuple[str, str]] = []
        usage_map: dict[int, dict[str, int]] = {}
        ctr = [0]
        std_round = [0]

        class V212Agent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                ctr[0] += 1
                self.iid = ctr[0]
                self.conversation_id = f"v212-{self.iid}"
                self.role = role
                usage_map[self.iid] = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}

            def __call__(self, prompt, schema=None):
                async def _turn():
                    captured_prompts.append((self.role, prompt))
                    u = usage_map[self.iid]
                    if "Work Agent" in self.role:
                        u["input_tokens"] += 1000
                        u["cache_read_tokens"] += 3000
                        u["output_tokens"] += 200
                        u["total_tokens"] = u["input_tokens"] + u["cache_read_tokens"] + u["output_tokens"]
                        (ws / "app.py").write_text(f"def greet() -> str:\n    return 'v{std_round[0]}'\n", encoding="utf-8")
                        return {"round": std_round[0] + 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    if "Standards Reviewer" in self.role:
                        std_round[0] += 1
                        u["input_tokens"] += 2000
                        u["cache_read_tokens"] += 2000
                        u["output_tokens"] += 300
                        u["total_tokens"] = u["input_tokens"] + u["cache_read_tokens"] + u["output_tokens"]
                        if std_round[0] == 1:
                            return {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": [{"location": "app.py:2", "title": "fix literal", "evidence": "bad return", "fix_criteria": "return v1"}], "p2_issues": [], "markdown_report": "r1", "summary": "p1"}
                        return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r2", "summary": "ok"}
                    if "Spec Reviewer" in self.role:
                        u["input_tokens"] += 2000
                        u["cache_read_tokens"] += 6000
                        u["output_tokens"] += 300
                        u["total_tokens"] = u["input_tokens"] + u["cache_read_tokens"] + u["output_tokens"]
                        return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                    raise AssertionError(f"Unexpected role: {self.role}")
                return _turn()

        def fake_tok(handle=None):
            if handle is None:
                return {k: sum(u[k] for u in usage_map.values()) for k in ("input_tokens", "cache_read_tokens", "output_tokens", "total_tokens")}
            return dict(usage_map.get(getattr(handle, "iid", -1), {}))

        _, logs = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "force_dual_session_review": True, "commit_mode": "template", "auto_cleanup": False},
            ws, V212Agent, fake_tokens_used=fake_tok,
        )
        std_r1 = [p for r, p in captured_prompts if "Standards Reviewer" in r and "评审任务指令（Standards 轴" in p]
        spec_r1 = [p for r, p in captured_prompts if "Spec Reviewer" in r and "评审任务指令（Spec 轴" in p]
        std_r2 = [p for r, p in captured_prompts if "Standards Reviewer" in r and "Scope Lock" in p]
        assert len(std_r1) == 1 and len(spec_r1) == 1 and len(std_r2) == 1
        assert std_r1[0].split("---\n### 评审任务指令")[0] == spec_r1[0].split("---\n### 评审任务指令")[0]
        for pr in (std_r1[0], spec_r1[0], std_r2[0]):
            assert "严禁对大文件（>800 行）逐段整文件通读" in pr
            assert "严禁重复执行已通过的全量测试/校验命令" in pr
        for pr in (std_r1[0], spec_r1[0]):
            assert "已执行校验命令:" in pr and "-> PASS (" in pr and "gate-r1-" in pr and "严禁重复运行上述全量校验命令" in pr
        assert "本轮本地门禁（Round 2）" in std_r2[0] and "gate-r2-" in std_r2[0] and "-> PASS (" in std_r2[0]

        st = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        bm = st["metrics"]["by_model"]
        assert bm["Gemini Helium (High)"]["cache_hit_rate"] == 0.75, bm
        assert bm["Gemini Neon (High)"]["cache_hit_rate"] == 0.5, bm
        assert bm["Gemini Neon (Medium)"]["cache_hit_rate"] == 0.75, bm
        assert bm["0-token-template"]["cache_hit_rate"] == 0.0, bm
        fin_lines = [l for l in logs if l.startswith("FINAL_SUMMARY:")]
        assert len(fin_lines) == 1, logs
        assert (
            "tokens(new_in=" in fin_lines[0]
            and ", by_model(0-token-template: 0tok; "
            "Gemini Helium (High): new=2000, cache=6000 [75.0%], out=400; "
            "Gemini Neon (High): new=4000, cache=4000 [50.0%], out=600; "
            "Gemini Neon (Medium): new=2000, cache=6000 [75.0%], out=300)" in fin_lines[0]
        ), fin_lines[0]

    # 12d. E2E: P2 strict recheck prompts also contain both noise guards
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws, rem = Path(tmpdir), Path(rem_tmp)
        tid = "20261223-v212-p2"
        _setup_v212_repo(ws, tid, rem=rem)
        p2_prompts: list[str] = []

        class P2SeedAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'p2'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": (["add docstring"] if axis == "standards" else []), "markdown_report": "ok", "summary": "ok"}
                return _turn()

        _exec_workflow({"task_id": tid, "skip_plan": True}, ws, P2SeedAgent)

        class P2CheckAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Hi.\"\"\"\n    return 'p2'\n", encoding="utf-8")
                        return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    p2_prompts.append(prompt)
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                return _turn()

        _exec_workflow({"task_id": tid, "p2_fix_all": True, "commit_mode": "template", "p2_single_turn_max_bytes": 0}, ws, P2CheckAgent)
        assert len(p2_prompts) == 2 and all("P2 顺手修复严格范围锁定" in p for p in p2_prompts)
        for p in p2_prompts:
            assert "严禁对大文件（>800 行）逐段整文件通读" in p
            assert "严禁重复执行已通过的全量测试/校验命令" in p


def run_workflow_v213_fixes_and_savings_tests() -> None:
    """Scenario 13: v2.1.3 — frozen phase model attribution ([Tier Refined] + fallback),
    p2_issues schema/prompt alignment, tightened Tier-L matching, Work Agent suggested_commit
    0-token reuse (incl. closeout_only), routed standards safe expansion, and Scout->Planner dedup."""
    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_v213", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    # Extract top-level helpers & schemas from agy_pdd_workflow.py without running the workflow body
    helper_ns: dict = {
        "re": re, "json": json, "Path": Path,
        "COMMIT_TYPES": ("feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore", "revert"),
        "STANDARDS_CANDIDATES": (
            "AGENTS.md", "CLAUDE.md", "CODING_STANDARDS.md", "CONTRIBUTING.md",
            "STYLE_GUIDE.md", ".github/CONTRIBUTING.md", "docs/CODING_STANDARDS.md",
        ),
    }
    wf_tree = ast.parse(wf_src, filename="agy_pdd_workflow.py", type_comments=False)
    wanted_names = {
        "L_TIER_KEYWORDS", "_L_ZH_DOMAINS", "_L_ZH_ACTIONS", "_L_EN_DOMAINS", "_L_EN_ACTIONS",
        "L_TIER_COMBO_PATTERNS", "S_TIER_KEYWORDS",
        "ROUTED_STANDARDS_SOURCES", "_CORE_STD_NAMES", "_ROUTED_MD_LINK_RE", "_ROUTED_MD_TICK_RE",
        "_HIGH_PRIORITY_STD_NAMES", "_HIGH_PRIORITY_STD_PREFIXES", "_HIGH_PRIORITY_STD_TOKENS",
        "_HIGH_PRIORITY_STD_SUBSTRS", "_LOW_PRIORITY_STD_PREFIXES", "_LOW_PRIORITY_STD_NAMES",
        "_NON_CODING_KNOWLEDGE_PREFIXES",
        "_matches_any_keyword", "_matches_tier_l", "_infer_tier",
        "_format_usage_metrics", "_format_by_model_summary",
        "_validate_suggested_commit", "_classify_standards_priority",
        "_extract_routed_markdown_paths", "_extract_markdown_toc_after", "_collect_standards_excerpt",
        "_format_structured_issues",
        "SCOUT_SCHEMA", "IMPL_SCHEMA", "ISSUE_ITEM_SCHEMA", "AXIS_REVIEW_SCHEMA",
    }
    for node in wf_tree.body:
        name = None
        if isinstance(node, ast.FunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        if name in wanted_names:
            seg = ast.get_source_segment(wf_src, node)
            assert seg, f"Unable to extract {name}"
            exec(compile(seg, "agy_pdd_workflow.py", "exec"), helper_ns)

    # 13a. AC-3: Tightened Tier L matching (exact parity between workflow and MCP)
    infer_wf = helper_ns["_infer_tier"]
    infer_mcp = mcp_mod.infer_tier
    m_cases = [
        "双模块架构新增导出按钮",
        "绑定支付宝账号并展示脱敏信息",
        "沿用现有鉴权新增列表筛选接口",
        "重构单一工具函数",
        "新增普通安全提示与表单校验",
    ]
    l_cases = [
        "核心安全鉴权架构重构",
        "数据库迁移",
        "分布式事务",
        "支付链路全量重写",
        "Refactor core auth architecture",
        "修复支付回调并发竞态",
        "对订单权限体系进行重新设计",
        "migrate production database schema",
    ]
    for text in m_cases:
        assert infer_wf(text, "auto") == "M", f"Expected M for {text!r}, got {infer_wf(text, 'auto')}"
        assert infer_mcp(text, "auto") == "M", f"MCP mismatch M for {text!r}"
    for text in l_cases:
        assert infer_wf(text, "auto") == "L", f"Expected L for {text!r}, got {infer_wf(text, 'auto')}"
        assert infer_mcp(text, "auto") == "L", f"MCP mismatch L for {text!r}"
    assert infer_wf("修复 README 错别字", "auto") == "S" and infer_mcp("修复 README 错别字", "auto") == "S"
    for explicit in ("S", "M", "L"):
        assert infer_wf("双模块架构", explicit) == explicit and infer_mcp("双模块架构", explicit) == explicit

    # 13b. AC-2: p2_issues schema is pure string array, p0/p1 keep ISSUE_ITEM_SCHEMA, legacy dict compat intact
    axis_schema = helper_ns["AXIS_REVIEW_SCHEMA"]
    assert axis_schema["properties"]["p2_issues"] == {"type": "array", "items": {"type": "string"}}, axis_schema
    assert axis_schema["properties"]["p0_issues"]["items"] == helper_ns["ISSUE_ITEM_SCHEMA"]
    assert axis_schema["properties"]["p1_issues"]["items"] == helper_ns["ISSUE_ITEM_SCHEMA"]
    fmt_issues = helper_ns["_format_structured_issues"]
    compat = fmt_issues([
        {"location": "a.py:1", "title": "legacy dict", "evidence": "ev", "fix_criteria": "fx"},
        "a.py:2 — plain string",
    ], "Standards")
    assert len(compat) == 2 and "legacy dict" in compat[0] and "plain string" in compat[1]
    assert "`p2_issues` 必须为纯字符串数组" in wf_src

    # 13c. AC-6: SCOUT_SCHEMA optional fields
    scout_schema = helper_ns["SCOUT_SCHEMA"]
    for opt_k in ("verified_fast_commands", "verified_full_commands", "env_pitfalls"):
        assert opt_k in scout_schema["properties"] and opt_k not in scout_schema["required"]

    # 13d. AC-4 unit checks: _validate_suggested_commit & _format_by_model_summary 0-token-*
    val_sc = helper_ns["_validate_suggested_commit"]
    assert val_sc(None) is None
    assert val_sc({"commit_type": "invalid", "subject": "ok"}) is None
    assert val_sc({"commit_type": "feat", "subject": "   "}) is None
    assert val_sc({"commit_type": "feat", "subject": "AI-Coding: true"}) is None
    sc_ok = val_sc({
        "commit_type": "FIX",
        "scope": "工作流(核心)\n",
        "subject": "修复模型归因错误" + ("啊" * 80) + "。",
        "body": "补充说明\nAI-Model: Fake\nAI-Coding: false\n细节",
    })
    assert sc_ok is not None and sc_ok["commit_type"] == "fix" and sc_ok["scope"] == "工作流核心"
    assert len(sc_ok["subject"]) == 72 and "AI-Model" not in sc_ok["body"] and "AI-Coding" not in sc_ok["body"]
    assert helper_ns["_format_by_model_summary"]({
        "0-token-work-agent": {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "0-token-template": {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    }) == ", by_model(0-token-template: 0tok; 0-token-work-agent: 0tok)"

    # 13e. AC-5: Safe routed standards expansion & traversal/URL/symlink blocking
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as outside_tmp:
        ws = Path(tmpdir)
        outside = Path(outside_tmp)
        secret_md = outside / "secret.md"
        secret_md.write_text("TOP SECRET", encoding="utf-8")
        (ws / "agent-rules").mkdir()
        (ws / "agent-rules" / "extra.md").write_text("# Extra Rules\n" + ("E" * 600), encoding="utf-8")
        (ws / "agent-rules" / "core.md").write_text("# Core Rules\nAlways validate inputs.", encoding="utf-8")
        link_escape = ws / "agent-rules" / "escape.md"
        try:
            link_escape.symlink_to(secret_md)
            has_symlink = True
        except OSError:
            has_symlink = False
        agents_text = (
            "# Repo Guide\n"
            "See [extra](agent-rules/extra.md#sec), `agent-rules/core.md`, `agent-rules/core.md`.\n"
            "Ignore `../outside/secret.md`, `/etc/passwd.md`, `https://example.com/a.md`, "
            "`file:///tmp/x.md`, `missing.md`"
            + (", `agent-rules/escape.md`" if has_symlink else "")
            + ".\n"
        )
        (ws / "AGENTS.md").write_text(agents_text, encoding="utf-8")
        std_files, excerpt = helper_ns["_collect_standards_excerpt"](ws, max_total_chars=520)
        mcp_files = mcp_mod.discover_standards_files(ws)
        assert std_files == ["AGENTS.md", "agent-rules/core.md", "agent-rules/extra.md"], std_files
        assert mcp_files == std_files, mcp_files
        assert "# Core Rules" in excerpt and "TOP SECRET" not in excerpt
        assert "truncated" in excerpt or "超内联预算" in excerpt
        skill_src = (PLUGIN_ROOT / "skills" / "agy-pdd" / "SKILL.md").read_text(encoding="utf-8")
        assert 'tier="M"' in skill_src and "勿提前大范围通读 `agent-rules/`" in skill_src

    # 13f. AC-1 & AC-6 E2E: [Tier Refined] L->M frozen planner model + Scout->Planner dedup prompts
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws, rem = Path(tmpdir), Path(rem_tmp)
        _init_temp_git_repo(ws)
        subprocess.run(["git", "init", "--bare", "-q", str(rem)], check=True)
        subprocess.run(["git", "remote", "add", "origin", str(rem)], cwd=str(ws), check=True)
        usage_map: dict[int, dict[str, int]] = {}
        ctr = [0]
        captured: list[tuple[str, str]] = []

        class TierRefineAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                ctr[0] += 1
                self.iid = ctr[0]
                self.role = role
                self.model = model
                self.conversation_id = f"v213-tr-{self.iid}"
                self._init_prompt = prompt or ""
                usage_map[self.iid] = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}

            def _exec(self, prompt: str):
                captured.append((self.role, prompt))
                u = usage_map[self.iid]
                if "Scout" in self.role:
                    u["input_tokens"] += 1200
                    u["output_tokens"] += 100
                    u["total_tokens"] = 1300
                    return {
                        "focus": "tests" if "Tests" in self.role else "code",
                        "relevant_files": ["app.py"],
                        "key_symbols": ["app.py:1-2 greet()"],
                        "test_commands": ["python3 -c 'print(1)'"],
                        "verified_fast_commands": ["python3 -c 'print(1)'"],
                        "verified_full_commands": ["python3 -c 'print(2)'"],
                        "env_pitfalls": ["none observed"],
                        "brief_markdown": "app.py:1-2 defines greet()",
                    }
                if "Planner" in self.role:
                    u["input_tokens"] += 5000
                    u["cache_read_tokens"] += 1000
                    u["output_tokens"] += 400
                    u["total_tokens"] = 6400
                    return {
                        "plan_markdown": "# Plan\n- AC-1: update greet\n",
                        "recommended_tier": "M",
                        "planned_files": ["app.py"],
                        "fast_verify_commands": ["python3 -c 'print(1)'"],
                        "full_verify_commands": ["python3 -c 'print(2)'"],
                        "parallel_groups": [],
                        "summary": "downgraded L->M",
                    }
                if "Work Agent" in self.role:
                    u["input_tokens"] += 3000
                    u["output_tokens"] += 200
                    u["total_tokens"] = 3200
                    (ws / "app.py").write_text("def greet() -> str:\n    return 'v213'\n", encoding="utf-8")
                    return {
                        "round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok",
                        "suggested_commit": {"commit_type": "feat", "scope": "问候", "subject": "更新问候语为 v213", "body": "验证 0-Token 提交复用"},
                    }
                if "Dual-Axis Reviewer" in self.role:
                    u["input_tokens"] += 2000
                    u["cache_read_tokens"] += 2000
                    u["output_tokens"] += 150
                    u["total_tokens"] = u["input_tokens"] + u["cache_read_tokens"] + u["output_tokens"]
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                raise AssertionError(f"Unexpected agent (Committer should be 0-token!): {self.role}")

            def __await__(self):
                async def _run():
                    return self._exec(self._init_prompt)
                return _run().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._exec(prompt)
                return _turn()

        def fake_tok(handle=None):
            if handle is None:
                return {k: sum(u[k] for u in usage_map.values()) for k in ("input_tokens", "cache_read_tokens", "output_tokens", "total_tokens")}
            return dict(usage_map.get(getattr(handle, "iid", -1), {}))

        _, logs = _exec_workflow(
            {"requirement": "核心安全鉴权架构重构", "tier": "auto", "r1_tier_m_single_turn_max_prod_bytes": 0, "auto_cleanup": False},
            ws, TierRefineAgent, fake_tokens_used=fake_tok,
        )
        tdirs = [p for p in (ws / ".handoff").iterdir() if p.is_dir()]
        assert len(tdirs) == 1
        st = json.loads((tdirs[0] / "state.json").read_text(encoding="utf-8"))
        # Planner ran as Gemini Neon (High) BEFORE refining L->M (which switched M planner to Neon Medium)
        assert st["tier"] == "M"
        assert st["metrics"]["phases"]["planner"]["model"] == "Gemini Neon (High)", st["metrics"]["phases"]["planner"]
        assert st["metrics"]["phases"]["scouts"]["model"] == "Gemini Helium (Low)"
        assert st["metrics"]["phases"]["committer"]["model"] == "0-token-work-agent"
        bm = st["metrics"]["by_model"]
        assert bm["Gemini Neon (High)"]["total_tokens"] == 6400 + 4150 * 2, bm
        assert "Gemini Neon (Medium)" not in bm, bm
        assert bm["0-token-work-agent"]["total_tokens"] == 0
        assert st["closeout"]["commit_model"] == "0-token-work-agent"
        commit_msg = subprocess.run(["git", "log", "-1", "--pretty=%B"], cwd=str(ws), capture_output=True, text=True, check=True).stdout
        assert "feat(问候): 更新问候语为 v213" in commit_msg and "AI-Model: Gemini Helium (High)" in commit_msg
        fin = [l for l in logs if l.startswith("FINAL_SUMMARY:")][0]
        assert "0-token-work-agent: 0tok" in fin, fin
        # AC-6 prompt assertions
        planner_p = [p for r, p in captured if "Planner" in r][0]
        assert "Verified fast cmds:" in planner_p and "Verified full cmds:" in planner_p and "Env pitfalls:" in planner_p
        assert "禁止重复执行环境试探命令" in planner_p and "file:start-end" in planner_p
        scout_prompts = [p for r, p in captured if "Scout" in r]
        assert any("file:start-end" in p for p in scout_prompts)
        assert any("verified_fast_commands" in p and "env_pitfalls" in p for p in scout_prompts)

    # 13g. AC-4 E2E: AWAITING_P2_DECISION -> closeout_only=True reuses persisted suggested_commit
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws, rem = Path(tmpdir), Path(rem_tmp)
        _init_temp_git_repo(ws)
        subprocess.run(["git", "init", "--bare", "-q", str(rem)], check=True)
        subprocess.run(["git", "remote", "add", "origin", str(rem)], cwd=str(ws), check=True)
        tid = "20261223-v213-p2-sc"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        (tdir / "state.json").write_text(json.dumps({
            "task_id": tid, "title": "p2 sc", "requirement": "p2 sc test", "tier": "M", "profile": "balanced",
            "status": "READY_FOR_IMPL",
            "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": ["pre_dirty.txt"]},
            "plan_contract": {"ac_ids": ["AC-1"], "planned_files": ["app.py"], "fast_verify_commands": [], "full_verify_commands": ["python3 -c 'print(1)'"], "parallel_groups": []},
            "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
        }), encoding="utf-8")
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: ok\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}), encoding="utf-8")

        class SeedP2SuggestedAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'p2sc'\n", encoding="utf-8")
                        return {
                            "round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok",
                            "suggested_commit": {"commit_type": "feat", "scope": "p2", "subject": "持久化提交建议复用", "body": ""},
                        }
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": (["app.py:1 — 补充注释"] if axis == "standards" else []), "markdown_report": "ok", "summary": "ok"}
                return _turn()

        _exec_workflow({"task_id": tid, "skip_plan": True, "auto_fix_p2_max_items": 0}, ws, SeedP2SuggestedAgent)
        st_pause = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_pause["closeout"]["status"] == "AWAITING_P2_DECISION"
        assert st_pause["last_impl"]["suggested_commit"]["subject"] == "持久化提交建议复用"

        class FailIfCalledAgent:
            def __init__(self, *a, **kw):
                raise AssertionError(f"No LLM should be called in closeout_only with persisted suggested_commit: {kw}")

        _, logs_co = _exec_workflow({"task_id": tid, "closeout_only": True, "auto_cleanup": False}, ws, FailIfCalledAgent)
        st_co = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_co["closeout"]["commit_model"] == "0-token-work-agent"
        cmsg = subprocess.run(["git", "log", "-1", "--pretty=%B"], cwd=str(ws), capture_output=True, text=True, check=True).stdout
        assert "feat(p2): 持久化提交建议复用" in cmsg
        assert any("0-token-work-agent: 0tok" in l for l in logs_co), logs_co

    # 13h. AC-4 fallback: invalid suggested_commit falls back to 0-token-template in economy; commit_mode=llm ignores suggested_commit
    for mode, prof, expect_llm in (("auto", "economy", False), ("llm", "balanced", True)):
        with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
            ws, rem = Path(tmpdir), Path(rem_tmp)
            _init_temp_git_repo(ws)
            subprocess.run(["git", "init", "--bare", "-q", str(rem)], check=True)
            subprocess.run(["git", "remote", "add", "origin", str(rem)], cwd=str(ws), check=True)
            tid = f"20261223-v213-fb-{mode}"
            tdir = ws / ".handoff" / tid
            tdir.mkdir(parents=True, exist_ok=True)
            base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
            branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
            (tdir / "state.json").write_text(json.dumps({
                "task_id": tid, "title": "fb", "requirement": "fb test", "tier": "M", "profile": prof,
                "status": "READY_FOR_IMPL",
                "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": ["pre_dirty.txt"]},
                "plan_contract": {"ac_ids": ["AC-1"], "planned_files": ["app.py"], "fast_verify_commands": [], "full_verify_commands": ["python3 -c 'print(1)'"], "parallel_groups": []},
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }), encoding="utf-8")
            (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: ok\n", encoding="utf-8")
            (ws / ".handoff" / ".active-workflow.json").write_text(json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}), encoding="utf-8")
            saw_committer = [False]

            class FallbackAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    if "Committer" in role:
                        saw_committer[0] = True
                def __await__(self):
                    async def _run():
                        return {"commit_type": "chore", "scope": "llm", "subject": "来自强制 LLM", "body": ""}
                    return _run().__await__()
                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text(f"def greet() -> str:\n    return '{mode}'\n", encoding="utf-8")
                            sc = {"commit_type": "bad", "subject": ""} if not expect_llm else {"commit_type": "feat", "subject": "会被 llm 忽略"}
                            return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok", "suggested_commit": sc}
                        axis = "standards" if "Standards 轴" in prompt else "spec"
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                    return _turn()

            _exec_workflow({"task_id": tid, "skip_plan": True, "commit_mode": mode, "profile": prof, "cross_session_prefix_cache_ttl_seconds": 0, "auto_cleanup": False}, ws, FallbackAgent)
            assert saw_committer[0] is expect_llm, (mode, prof, saw_committer[0])
            st_fb = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            if not expect_llm:
                assert st_fb["closeout"]["commit_model"] == "0-token-template"
            else:
                assert st_fb["closeout"]["commit_model"] == "Gemini Helium (Low)"

    # 13i. AC-1 fallback: ManagedSession model fallback attributes implementer metrics to fallback model
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws, rem = Path(tmpdir), Path(rem_tmp)
        _init_temp_git_repo(ws)
        subprocess.run(["git", "init", "--bare", "-q", str(rem)], check=True)
        subprocess.run(["git", "remote", "add", "origin", str(rem)], cwd=str(ws), check=True)
        tid = "20261223-v213-ms-fb"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        (tdir / "state.json").write_text(json.dumps({
            "task_id": tid, "title": "ms fb", "requirement": "ms fb", "tier": "M", "profile": "balanced",
            "status": "READY_FOR_IMPL",
            "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": ["pre_dirty.txt"]},
            "plan_contract": {"ac_ids": ["AC-1"], "planned_files": ["app.py"], "fast_verify_commands": [], "full_verify_commands": ["python3 -c 'print(1)'"], "parallel_groups": []},
            "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
        }), encoding="utf-8")
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: ok\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}), encoding="utf-8")
        fb_usage: dict[int, dict[str, int]] = {}
        fb_ctr = [0]

        class MsFallbackAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                fb_ctr[0] += 1
                self.iid = fb_ctr[0]
                self.role = role
                self.model = model
                self.conversation_id = f"msfb-{self.iid}"
                fb_usage[self.iid] = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}
            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role and self.model == "Gemini Helium (High)":
                        raise RuntimeError("unsupported model quota exceeded")
                    u = fb_usage[self.iid]
                    u["input_tokens"] += 1500
                    u["output_tokens"] += 100
                    u["total_tokens"] = 1600
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'msfb'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                return _turn()

        def fb_tok(handle=None):
            if handle is None:
                return {k: sum(u[k] for u in fb_usage.values()) for k in ("input_tokens", "cache_read_tokens", "output_tokens", "total_tokens")}
            return dict(fb_usage.get(getattr(handle, "iid", -1), {}))

        _exec_workflow({"task_id": tid, "skip_plan": True, "commit_mode": "template", "auto_cleanup": False}, ws, MsFallbackAgent, fake_tokens_used=fb_tok)
        st_msfb = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_msfb["metrics"]["phases"]["implementer"]["model"] == "Gemini Helium (Medium)"
        assert st_msfb["metrics"]["by_model"]["Gemini Helium (Medium)"]["total_tokens"] == 1600
        assert "Gemini Helium (High)" not in st_msfb["metrics"]["by_model"]
        assert "flash" not in st_msfb["metrics"]["by_model"]


def run_workflow_perf_and_cost_opt_tests() -> None:
    """Scenario 14: 5 perf & cost-convergence improvements (P0-1 ~ P1-3) + legacy state compat."""
    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_perf14", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    # Extract workflow helpers & constants for direct unit assertions
    helper_ns: dict = {
        "re": re,
        "Path": Path,
        "STANDARDS_CANDIDATES": (
            "AGENTS.md", "CLAUDE.md", "CODING_STANDARDS.md", "CONTRIBUTING.md",
            "STYLE_GUIDE.md", ".github/CONTRIBUTING.md", "docs/CODING_STANDARDS.md",
        ),
    }
    wf_tree = ast.parse(wf_src, filename="agy_pdd_workflow.py", type_comments=False)
    wanted = {
        "TIER_MODEL_MATRIX", "ROUTED_STANDARDS_SOURCES", "_CORE_STD_NAMES",
        "_ROUTED_MD_LINK_RE", "_ROUTED_MD_TICK_RE",
        "_HIGH_PRIORITY_STD_NAMES", "_HIGH_PRIORITY_STD_PREFIXES", "_HIGH_PRIORITY_STD_TOKENS",
        "_HIGH_PRIORITY_STD_SUBSTRS", "_LOW_PRIORITY_STD_PREFIXES", "_LOW_PRIORITY_STD_NAMES",
        "_NON_CODING_KNOWLEDGE_PREFIXES",
        "_extract_model_overrides", "_resolve_tier_models",
        "_classify_standards_priority",
        "_extract_routed_markdown_paths", "_extract_markdown_toc_after",
        "_collect_standards_excerpt",
    }
    for node in wf_tree.body:
        name = None
        if isinstance(node, ast.FunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        if name in wanted:
            seg = ast.get_source_segment(wf_src, node)
            assert seg, f"Unable to extract {name}"
            exec(compile(seg, "agy_pdd_workflow.py", "exec"), helper_ns)

    def _setup_perf_repo(ws: Path, tid: str, profile: str = "balanced", plan_text: str | None = None, omit_p2_rev: bool = False) -> Path:
        _init_temp_git_repo(ws)
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        prof_models = dict(helper_ns["TIER_MODEL_MATRIX"][profile]["M"])
        if omit_p2_rev:
            prof_models.pop("p2_reviewer", None)
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "perf14 test",
                "requirement": "验证 5 项性能优化与成本收敛",
                "tier": "M",
                "profile": profile,
                "status": "READY_FOR_IMPL",
                "model_display_names": prof_models,
                "models": prof_models,
                "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": ["pre_dirty.txt"]},
                "plan_contract": {
                    "ac_ids": ["AC-1", "AC-2"],
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": ["python3 -c 'print(1)'"],
                    "parallel_groups": [],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        default_plan = "# Plan\n- AC-1: update greet.\n- AC-2: preserve compatibility.\n"
        (tdir / "01-plan-handoff.md").write_text(plan_text or default_plan, encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}),
            encoding="utf-8",
        )
        return tdir

    # 14a & 14b (P0-1): recheck_cold_prefix, Turn 2 spec_warm dedup, spec_cold self-contained, Axis Skip self-contained, empty inc_diff fallback
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261223-perf14-recheck"
        long_plan = "# Plan\n" + ("background detail line\n" * 160) + "- AC-1: first requirement.\n- AC-2: second requirement.\n"
        _setup_perf_repo(ws, tid, plan_text=long_plan)
        huge_marker = "HUGE_BASELINE_DIFF_MARKER_DO_NOT_INLINE_IN_RECHECK"
        rev_prompts: list[tuple[str, str]] = []
        usage_map: dict[int, dict[str, int]] = {}
        ctr = [0]
        round_seen = {"rev_calls": 0, "work_calls": 0}

        class RecheckDedupAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                ctr[0] += 1
                self.iid = ctr[0]
                self.role = role
                self.model = model
                self.conversation_id = f"p14-rd-{self.iid}"
                usage_map[self.iid] = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        round_seen["work_calls"] += 1
                        if round_seen["work_calls"] == 1:
                            (ws / "app.py").write_text(
                                f"def greet() -> str:\n    return 'v1'\n# {huge_marker}\n" + ("# pad\n" * 200),
                                encoding="utf-8",
                            )
                            return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1"}
                        (ws / "app.py").write_text(
                            f"def greet() -> str:\n    return 'v2_fixed'\n# {huge_marker}\n" + ("# pad\n" * 200),
                            encoding="utf-8",
                        )
                        return {"round": 2, "tests_passed": True, "impl_markdown": "r2", "summary": "r2"}
                    round_seen["rev_calls"] += 1
                    idx = round_seen["rev_calls"]
                    rev_prompts.append((self.role, prompt))
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    if idx <= 2:
                        # R1: both axes report P1 so R2 runs BOTH axes and exercises Turn 2 dedup
                        if axis == "standards":
                            return {
                                "axis": "standards",
                                "passed": False,
                                "p0_issues": [],
                                "p1_issues": [{"location": "app.py:1", "title": "std fix", "evidence": "e1", "fix_criteria": "f1"}],
                                "p2_issues": [],
                                "markdown_report": "std r1",
                                "summary": "std r1",
                            }
                        return {
                            "axis": "spec",
                            "passed": False,
                            "p0_issues": [],
                            "p1_issues": [{"location": "app.py:2", "title": "AC-1 fix", "evidence": "e2", "fix_criteria": "f2"}],
                            "p2_issues": [],
                            "markdown_report": "spec r1",
                            "summary": "spec r1",
                        }
                    if idx == 3:
                        # Right after R2 Turn 1 (warm reuse), keep tokens low so R2 Turn 2 uses spec_warm dedup
                        usage_map[self.iid] = {"input_tokens": 10_000, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 10_000}
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        def _tok_fn(handle):
            return dict(usage_map.get(getattr(handle, "iid", -1), {}))

        _exec_workflow(
            {"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0, "r2_warm_single_turn_max_prod_bytes": 0, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            RecheckDedupAgent,
            fake_tokens_used=_tok_fn,
        )
        assert len(rev_prompts) == 4, f"Expected 4 review turns (R1x2 + R2x2), got {len(rev_prompts)}"
        r2_spec_warm = rev_prompts[3][1]
        assert "Scope Lock" in r2_spec_warm
        assert "本轮增量 Diff 与待核验清单已在 Turn 1 上文完整提供" in r2_spec_warm
        assert "上一轮未清零阻断项" not in r2_spec_warm
        assert "本轮增量 Diff（r1 -> r2）" not in r2_spec_warm
        assert "严禁对大文件（>800 行）逐段整文件通读" in r2_spec_warm
        assert "严禁重复执行已通过的全量测试/校验命令" in r2_spec_warm

    # 14a-cold: R2 Turn 2 watermark reboot -> spec_cold uses recheck_cold_prefix AND stays self-contained!
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261223-perf14-cold"
        long_plan = "# Plan\n" + ("context line\n" * 160) + "- AC-1: first.\n- AC-2: second.\n"
        _setup_perf_repo(ws, tid, plan_text=long_plan)
        huge_marker = "BASELINE_ONLY_SENTINEL_XYZ"
        rev_prompts_cold: list[str] = []
        usage_cold: dict[int, dict[str, int]] = {}
        ctr_c = [0]
        turn_c = [0]
        work_c = [0]

        class ColdRebootAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                ctr_c[0] += 1
                self.iid = ctr_c[0]
                self.role = role
                self.model = model
                self.conversation_id = f"p14-cr-{self.iid}"
                usage_cold[self.iid] = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        work_c[0] += 1
                        val = "v1" if work_c[0] == 1 else "v2"
                        (ws / "app.py").write_text(f"def greet() -> str:\n    return '{val}'\n" + ("# unchanged\n" * 20) + f"# {huge_marker}\n", encoding="utf-8")
                        return {"round": (1 if val == "v1" else 2), "tests_passed": True, "impl_markdown": val, "summary": val}
                    turn_c[0] += 1
                    rev_prompts_cold.append(prompt)
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    if turn_c[0] == 3:
                        # Force Turn 2 (idx=4) to exceed same_round_turn2_watermark_tokens (180k) and trigger spec_cold
                        usage_cold[self.iid] = {"input_tokens": 190_000, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 190_000}
                    if turn_c[0] <= 2:
                        return {
                            "axis": axis,
                            "passed": False,
                            "p0_issues": [],
                            "p1_issues": [{"location": "app.py:1", "title": f"{axis} issue", "evidence": "e", "fix_criteria": "f"}],
                            "p2_issues": [],
                            "markdown_report": "fail",
                            "summary": "fail",
                        }
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _exec_workflow(
            {"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0, "r2_warm_single_turn_max_prod_bytes": 0, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            ColdRebootAgent,
            fake_tokens_used=lambda h: dict(usage_cold.get(getattr(h, "iid", -1), {})),
        )
        assert len(rev_prompts_cold) == 4
        r2_spec_cold = rev_prompts_cold[3]
        assert "Recheck Lightweight" in r2_spec_cold
        assert "AC-1: first." in r2_spec_cold
        assert "完整基线补丁路径" in r2_spec_cold
        assert huge_marker not in r2_spec_cold
        assert "上一轮未清零阻断项" in r2_spec_cold
        assert "本轮增量 Diff（r1 -> r2）" in r2_spec_cold
        assert "已在 Turn 1 上文完整提供" not in r2_spec_cold

    # 14b-skip: Axis Skip (run_standards=False) keeps Turn 2 self-contained
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261223-perf14-axisskip"
        _setup_perf_repo(ws, tid)
        rev_prompts_skip: list[str] = []
        turn_s = [0]
        work_s = [0]

        class AxisSkipAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.conversation_id = "p14-skip"

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        work_s[0] += 1
                        val = "v1" if work_s[0] == 1 else "v2"
                        (ws / "app.py").write_text(f"def greet() -> str:\n    return '{val}'\n", encoding="utf-8")
                        return {"round": (1 if val == "v1" else 2), "tests_passed": True, "impl_markdown": val, "summary": val}
                    turn_s[0] += 1
                    rev_prompts_skip.append(prompt)
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    if turn_s[0] == 2:
                        return {
                            "axis": "spec",
                            "passed": False,
                            "p0_issues": [],
                            "p1_issues": [{"location": "app.py:1", "title": "AC-1", "evidence": "e", "fix_criteria": "f"}],
                            "p2_issues": [],
                            "markdown_report": "spec fail",
                            "summary": "spec fail",
                        }
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _exec_workflow(
            {"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            AxisSkipAgent,
        )
        assert len(rev_prompts_skip) == 3, len(rev_prompts_skip)
        assert "已在 Turn 1 上文完整提供" not in rev_prompts_skip[2]
        assert "上一轮未清零阻断项" in rev_prompts_skip[2]
        assert "本轮增量 Diff（r1 -> r2）" in rev_prompts_skip[2]

    # 14a-empty: Empty inc_diff in P2 recheck falls back to full shared_static_prefix
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261223-perf14-empty-inc"
        _setup_perf_repo(ws, tid)
        p2_prompts_emp: list[str] = []

        class P2SeedEmp:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'same'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": (["minor note"] if axis == "standards" else []), "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _exec_workflow({"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0}, ws, P2SeedEmp)

        class P2EmptyIncAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        # No change to app.py -> inc_diff is empty
                        return {"round": 2, "tests_passed": True, "impl_markdown": "noop", "summary": "noop"}
                    p2_prompts_emp.append(prompt)
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _exec_workflow({"task_id": tid, "p2_fix_all": True, "commit_mode": "template", "auto_cleanup": False}, ws, P2EmptyIncAgent)
        assert len(p2_prompts_emp) == 2
        assert "Recheck Lightweight" not in p2_prompts_emp[0]
        assert "任务净变更 Diff" in p2_prompts_emp[0]

    # 14c (P0-2): Default 18000 budget + TOC extraction with exact 1-based line numbers & fence skipping
    import inspect
    sig = inspect.signature(helper_ns["_collect_standards_excerpt"])
    assert sig.parameters["max_total_chars"].default == 18000, sig
    toc_sample = (
        "\n\n# Top Heading\n"
        "intro\n"
        "```python\n"
        "# not a heading\n"
        "## also not a heading\n"
        "```\n"
        "~~~\n"
        "### tilde comment\n"
        "~~~\n"
        "## Second Heading\n"
        "body line\n"
        "### Third Heading\n"
    )
    offset_after_top = toc_sample.index("intro")
    toc = helper_ns["_extract_markdown_toc_after"](toc_sample, offset_after_top)
    assert toc == ["## Second Heading (L12)", "### Third Heading (L14)"], toc
    # Verify max_headings overflow suffix
    many_md = "\n".join(f"## Sec {i}" for i in range(1, 35))
    toc_many = helper_ns["_extract_markdown_toc_after"](many_md, 0, max_headings=30)
    assert len(toc_many) == 31 and toc_many[-1] == "... (+4 more headings)", toc_many
    # Verify partial truncation & complete omission attach TOC (high budget > 6000)
    # and omit verbose TOC in low-budget mode (<= 6000)
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        (ws / "AGENTS.md").write_text(
            "\n# Core\n" + ("rule detail line\n" * 400) + "## Tail Section\nmore\nSee `extra.md`.\n",
            encoding="utf-8",
        )
        (ws / "extra.md").write_text("# Extra Title\nbody\n## Extra Sub\nend\n", encoding="utf-8")
        _, excerpt = helper_ns["_collect_standards_excerpt"](ws, max_total_chars=6500)
        assert "剩余章节索引:" in excerpt
        assert "## Tail Section (L403)" in excerpt, excerpt
        assert "# Extra Title (L1)" in excerpt and "## Extra Sub (L3)" in excerpt, excerpt
        _, low_excerpt = helper_ns["_collect_standards_excerpt"](ws, max_total_chars=300)
        assert "剩余章节索引:" not in low_excerpt, low_excerpt
        assert "extra.md" in low_excerpt, low_excerpt

    # 14d (P1-1 / L5): Workflow default TTL=600 & dual_session_patch_bytes=75000; explicit override 45000 routes 58KB to dual
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        init_res = mcp_mod.tool_init_workflow({"workspace_path": str(ws), "requirement": "check defaults"})
        st = json.loads(Path(init_res["state_path"]).read_text(encoding="utf-8"))
        assert st["context_policy"]["cache_ttl_seconds"] == 600
        assert st["context_policy"]["dual_session_patch_bytes"] == 75000
    assert "cache_ttl_seconds\", 600" in wf_src
    assert "dual_session_patch_bytes\", 75_000" in wf_src
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261223-perf14-55k"
        _setup_perf_repo(ws, tid)
        # Generate ~58KB patch (>45KB override, <75KB new default)
        (ws / "app.py").write_text(
            "def greet() -> str:\n    return '58k'\nDATA = [\n"
            + ("    'line_between_50kb_and_80kb_threshold_check',\n" * 1150)
            + "]\n",
            encoding="utf-8",
        )

        class Patch55kAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    axis = "standards" if "Standards Reviewer" in self.role else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_55k = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "dual_session_patch_bytes": 45_000, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            Patch55kAgent,
        )
        assert any("mode=dual-session-parallel" in l and "threshold=45000" in l for l in logs_55k), logs_55k

    # 14e (P1-2): TIER_MODEL_MATRIX parity (9 cells p2_reviewer), override, legacy fallback, single & dual P2 attribution
    assert helper_ns["TIER_MODEL_MATRIX"] == mcp_mod.TIER_MODEL_MATRIX
    for prof_k, tiers_d in helper_ns["TIER_MODEL_MATRIX"].items():
        for tier_k, slot_d in tiers_d.items():
            assert slot_d.get("p2_reviewer"), f"Missing p2_reviewer in {prof_k}/{tier_k}"
    assert helper_ns["_resolve_tier_models"]("M", "balanced", {})["p2_reviewer"] == "Gemini Neon (Medium)"
    assert helper_ns["_resolve_tier_models"]("M", "balanced", {"p2_reviewer_model": "Gemini Helium (High)"})["p2_reviewer"] == "Gemini Helium (High)"

    for mode_case in ("single", "dual-override", "legacy-fallback"):
        with tempfile.TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            tid = f"20261223-perf14-p2m-{mode_case}"
            tdir = _setup_perf_repo(ws, tid, omit_p2_rev=(mode_case == "legacy-fallback"))
            seed_usage: dict[int, dict[str, int]] = {}
            s_ctr = [0]

            class SeedP2Agent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    s_ctr[0] += 1
                    self.iid = s_ctr[0]
                    self.role = role
                    self.model = model
                    self.conversation_id = f"p14-seed-{self.iid}"
                    seed_usage[self.iid] = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'p2seed'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        axis = "standards" if "Standards 轴" in prompt else "spec"
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": (["refine helper"] if axis == "standards" else []), "markdown_report": "ok", "summary": "ok"}

                    return _turn()

            _exec_workflow({"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0}, ws, SeedP2Agent)
            if mode_case == "legacy-fallback":
                st_leg = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
                st_leg.get("model_display_names", {}).pop("p2_reviewer", None)
                st_leg.get("models", {}).pop("p2_reviewer", None)
                (tdir / "state.json").write_text(json.dumps(st_leg), encoding="utf-8")

            p2_models_seen: list[tuple[str, str]] = []
            p2_prompts_seen: list[str] = []
            p2_usage: dict[int, dict[str, int]] = {}
            p_ctr = [0]

            class RunP2ModelAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    p_ctr[0] += 1
                    self.iid = p_ctr[0]
                    self.role = role
                    self.model = model
                    self.conversation_id = f"p14-p2m-{self.iid}"
                    p2_usage[self.iid] = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0}

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Doc.\"\"\"\n    return 'p2seed'\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        p2_models_seen.append((self.role, self.model))
                        p2_prompts_seen.append(prompt)
                        p2_usage[self.iid] = {"input_tokens": 500, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 500}
                        if isinstance(schema, dict) and "standards" in (schema.get("properties") or {}):
                            return {
                                "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                                "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            }
                        axis = "standards" if "Standards 轴" in prompt else "spec"
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                    return _turn()

            extra_args: dict = {"task_id": tid, "p2_fix_all": True, "commit_mode": "template", "cross_session_prefix_cache_ttl_seconds": 0, "auto_cleanup": False}
            if mode_case == "single":
                # Keep explicit Turn-2 dedup coverage on single-session-two-turn
                extra_args["p2_single_turn_max_bytes"] = 0
            elif mode_case == "dual-override":
                extra_args["force_dual_session_review"] = True
                extra_args["p2_reviewer_model"] = "Gemini Helium (High)"
            _exec_workflow(extra_args, ws, RunP2ModelAgent, fake_tokens_used=lambda h: dict(p2_usage.get(getattr(h, "iid", -1), {})))
            st_after = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            if mode_case == "single":
                assert all(m == "Gemini Neon (Medium)" for _, m in p2_models_seen), p2_models_seen
                assert st_after["metrics"]["phases"]["reviewer"]["model"] == "Gemini Neon (Medium)"
                assert st_after["metrics"]["by_model"]["Gemini Neon (Medium)"]["total_tokens"] == 500
                # Turn 2 dedup inside P2 fix single-session!
                assert "本轮增量 Diff 与待核验清单已在 Turn 1 上文完整提供" in p2_prompts_seen[1]
            elif mode_case == "dual-override":
                assert len(p2_models_seen) == 2 and all(m == "Gemini Helium (High)" for _, m in p2_models_seen), p2_models_seen
                assert st_after["metrics"]["phases"]["standards_reviewer"]["model"] == "Gemini Helium (High)"
                assert st_after["metrics"]["phases"]["spec_reviewer"]["model"] == "Gemini Helium (High)"
                assert st_after["metrics"]["by_model"]["Gemini Helium (High)"]["total_tokens"] == 1000
            else:
                assert len(p2_models_seen) == 1 and all(m == "Gemini Neon (Medium)" for _, m in p2_models_seen), p2_models_seen
                assert st_after["round"] == 2, st_after
                assert st_after["last_review"]["verdict"] == "APPROVED", st_after
            assert all("可行动改进建议" in p for p in p2_prompts_seen)

    # 14g: recheck-light routes single-turn-combined / two-turn / dual-session by inc_diff bytes (not cumulative baseline patch_bytes)
    for inc_case in ("small-inc", "medium-inc", "large-inc"):
        with tempfile.TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            tid = f"20261223-perf14-recheck-bytes-{inc_case}"
            _setup_perf_repo(ws, tid)
            big_base = (
                "def greet() -> str:\n    return 'big-r1'\nDATA = [\n"
                + ("    'baseline_row_over_fifty_kilobytes_payload_data',\n" * 1150)
                + "]\n"
            )

            class SeedBigP2Agent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text(big_base, encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        axis = "standards" if "Standards Reviewer" in self.role else "spec"
                        return {
                            "axis": axis,
                            "passed": True,
                            "p0_issues": [],
                            "p1_issues": [],
                            "p2_issues": (["minor polish"] if axis == "standards" else []),
                            "markdown_report": "ok",
                            "summary": "ok",
                        }

                    return _turn()

            _, seed_logs = _exec_workflow({"task_id": tid, "skip_plan": True, "dual_session_patch_bytes": 45_000}, ws, SeedBigP2Agent)
            assert any("mode=dual-session-parallel" in l for l in seed_logs), seed_logs

            class RecheckBytesAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            if inc_case == "small-inc":
                                (ws / "app.py").write_text(big_base + "# tiny p2 tweak\n", encoding="utf-8")
                            elif inc_case == "medium-inc":
                                extra = "".join(f"    'medium_inc_diff_row_{i:04d}_padding_for_two_turn',\n" for i in range(580))
                                (ws / "app.py").write_text(big_base + "MID = [\n" + extra + "]\n", encoding="utf-8")
                            else:
                                extra = "".join(f"    'large_inc_diff_row_{i:04d}_padding_for_threshold',\n" for i in range(1200))
                                (ws / "app.py").write_text(big_base + "EXTRA = [\n" + extra + "]\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        if isinstance(schema, dict) and "standards" in (schema.get("properties") or {}):
                            return {
                                "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                                "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            }
                        axis = "standards" if "Standards 轴" in prompt else "spec"
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                    return _turn()

            _, r2_logs = _exec_workflow(
                {"task_id": tid, "p2_fix_all": True, "dual_session_patch_bytes": 45_000, "commit_mode": "template", "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws,
                RecheckBytesAgent,
            )
            routing_line = next((l for l in r2_logs if "[Review Routing]" in l), "")
            assert "prefix=recheck-light" in routing_line and "total_patch_bytes=" in routing_line, routing_line
            if inc_case == "small-inc":
                assert "mode=single-session-single-turn-combined" in routing_line, routing_line
            elif inc_case == "medium-inc":
                assert "mode=single-session-two-turn" in routing_line, routing_line
            else:
                assert "mode=dual-session-parallel" in routing_line, routing_line

    # 14f (P1-3): Anchor & bounded read contracts present across all target docs & prompts
    plan_skill = (PLUGIN_ROOT / "skills" / "plan-handoff" / "SKILL.md").read_text(encoding="utf-8")
    impl_skill = (PLUGIN_ROOT / "skills" / "impl-handoff" / "SKILL.md").read_text(encoding="utf-8")
    rev_skill = (PLUGIN_ROOT / "skills" / "review-handoff" / "SKILL.md").read_text(encoding="utf-8")
    proto_md = (PLUGIN_ROOT / "rules" / "handoff-protocol.md").read_text(encoding="utf-8")
    agy_skill = _read_main_skill_bundle_text()
    readme_text = (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8")
    docs_text = _read_user_docs_text()

    assert "file:start-end" in plan_skill and "符号签名" in plan_skill
    assert "file:start-end" in impl_skill and "严禁对 >800 行既有大文件无界逐段通读" in impl_skill and "TTL < 270s" in impl_skill
    assert "TTL" in rev_skill and "270s" in rev_skill and "可行动改进建议" in rev_skill
    assert "cache_ttl_seconds=600" in proto_md and "75k" in proto_md and "140k" in proto_md and "135k" in proto_md and "18000" in proto_md
    assert "p2_reviewer_model" in agy_skill and "75000" in agy_skill and "140000" in agy_skill and "135000" in agy_skill and "600s" in agy_skill
    assert "p2_reviewer_model" in docs_text and "75000" in docs_text and "140000" in docs_text and "135000" in docs_text and "600s" in docs_text
    cur_ver = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"]
    assert f"badge/Release-v{cur_ver}" in readme_text and f"### v{cur_ver}" in readme_text


def run_workflow_p0_p1_cache_governance_tests() -> None:
    """Scenario 15: P0-1 transcript active context & 140k/135k thresholds, P0-2 updated_full_verify_commands guard,
    P1-1 standards priority routing & compact recheck/P2 prefixes, P1-2 dual-session 35k/6-files & Turn 2 reuse."""
    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_s15", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    import os

    helper_ns: dict = {
        "os": os,
        "re": re,
        "json": json,
        "Path": Path,
        "STANDARDS_CANDIDATES": (
            "AGENTS.md", "CLAUDE.md", "CODING_STANDARDS.md", "CONTRIBUTING.md",
            "STYLE_GUIDE.md", ".github/CONTRIBUTING.md", "docs/CODING_STANDARDS.md",
        ),
    }
    wf_tree = ast.parse(wf_src, filename="agy_pdd_workflow.py", type_comments=False)
    wanted = {
        "TIER_MODEL_MATRIX", "ROUTED_STANDARDS_SOURCES", "_CORE_STD_NAMES",
        "_HIGH_PRIORITY_STD_NAMES", "_HIGH_PRIORITY_STD_PREFIXES", "_HIGH_PRIORITY_STD_TOKENS",
        "_HIGH_PRIORITY_STD_SUBSTRS", "_LOW_PRIORITY_STD_PREFIXES", "_LOW_PRIORITY_STD_NAMES",
        "_NON_CODING_KNOWLEDGE_PREFIXES",
        "_ROUTED_MD_LINK_RE", "_ROUTED_MD_TICK_RE",
        "_resolve_antigravity_app_data_dir", "_read_transcript_planner_stats", "_read_transcript_active_context_tokens",
        "_classify_standards_priority", "_extract_routed_markdown_paths",
        "_extract_markdown_toc_after", "_collect_standards_excerpt",
    }
    for node in wf_tree.body:
        name = None
        if isinstance(node, ast.FunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        if name in wanted:
            seg = ast.get_source_segment(wf_src, node)
            assert seg, f"Unable to extract {name}"
            exec(compile(seg, "agy_pdd_workflow.py", "exec"), helper_ns)

    def _write_transcript(app_data_dir: Path, cid: str, rows: list[str]) -> None:
        log_dir = app_data_dir / "brain" / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "transcript.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")

    def _setup_s15_repo(ws: Path, tid: str, full_cmds: list[str] | None = None, status: str = "READY_FOR_IMPL") -> Path:
        _init_temp_git_repo(ws)
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "s15 test",
                "requirement": "验证 P0/P1 缓存治理与性能优化",
                "tier": "M",
                "profile": "balanced",
                "status": status,
                "model_display_names": dict(helper_ns["TIER_MODEL_MATRIX"]["balanced"]["M"]),
                "models": dict(helper_ns["TIER_MODEL_MATRIX"]["balanced"]["M"]),
                "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": []},
                "plan_contract": {
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": full_cmds if full_cmds is not None else ["python3 -c 'print(1)'"],
                    "ac_ids": ["AC-1"],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
                "last_review": (
                    {"verdict": "APPROVED", "p0_count": 0, "p1_count": 0, "p2_count": 1, "p2_issues": ["app.py:1 — 可选注释优化"]}
                    if status == "APPROVED"
                    else None
                ),
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: ok.\n", encoding="utf-8")
        return tdir

    # 15a (P0-1): transcript.jsonl unit tests + ManagedSession active context & safe fallback
    with tempfile.TemporaryDirectory() as app_tmp:
        app_dir = Path(app_tmp)
        old_env = os.environ.get("AGY_APP_DATA_DIR")
        os.environ["AGY_APP_DATA_DIR"] = str(app_dir)
        try:
            read_tx = helper_ns["_read_transcript_active_context_tokens"]
            assert read_tx("") is None
            assert read_tx("../escape") is None
            assert read_tx("a/b") is None
            assert read_tx("a\\b") is None
            assert read_tx("missing-cid") is None
            _write_transcript(app_dir, "cid-valid", [
                "",
                "{not valid json",
                json.dumps({"type": "USER_INPUT", "input_tokens": 999999}),
                json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 40000, "cache_read_tokens": 10000}),
                json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 35000, "cache_read_tokens": 85000}),
                json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 0, "cache_read_tokens": 0}),
            ])
            assert read_tx("cid-valid") == 120_000
        finally:
            if old_env is None:
                os.environ.pop("AGY_APP_DATA_DIR", None)
            else:
                os.environ["AGY_APP_DATA_DIR"] = old_env

    # 15a+15b E2E: default context_watermark_tokens=140000, local_gate_fix_watermark_tokens=160000,
    # transcript=148k warm-reuses in LocalGateFix (<160k) but reboots in Phase 5 Fix (>=140k);
    # transcript=120k with inflated cumulative tokens_used=260k stays warm in Phase 5 Fix (<140k).
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        _init_temp_git_repo(ws)
        init_res = mcp_mod.tool_init_workflow({"workspace_path": str(ws), "requirement": "s15 defaults"})
        mcp_cp = json.loads(Path(init_res["state_path"]).read_text(encoding="utf-8"))["context_policy"]
        assert mcp_cp["context_watermark_tokens"] == 140000, mcp_cp
        assert mcp_cp["local_gate_fix_watermark_tokens"] == 135000, mcp_cp
        assert mcp_cp["dual_session_patch_bytes"] == 75000, mcp_cp
        assert mcp_cp["dual_session_min_files"] == 10, mcp_cp
        assert mcp_cp["dual_session_min_files_prod_patch_bytes"] == 35000, mcp_cp
        assert mcp_cp["p2_single_turn_max_bytes"] == 30000, mcp_cp
        assert mcp_cp["p2_single_turn_prod_max_bytes"] == 18000, mcp_cp
        assert mcp_cp["recheck_standards_max_chars"] == 4000, mcp_cp

    with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as app_tmp:
        ws, app_dir = Path(ws_tmp), Path(app_tmp)
        tid = "20261224-s15-tx-gate"
        tdir = _setup_s15_repo(ws, tid, full_cmds=["python3 -c 'import pathlib, sys; sys.exit(0 if pathlib.Path(\"ok.flag\").exists() else 1)'"])
        old_env = os.environ.get("AGY_APP_DATA_DIR")
        os.environ["AGY_APP_DATA_DIR"] = str(app_dir)
        try:
            work_cids: list[str] = []
            work_turn = [0]
            rev_turn = [0]
            w_ctr = [0]

            class TxGateAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    if "Work Agent" in role:
                        w_ctr[0] += 1
                        self.conversation_id = f"tx-work-{w_ctr[0]}"
                    else:
                        self.conversation_id = "tx-rev-1"

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            work_turn[0] += 1
                            work_cids.append(self.conversation_id)
                            if work_turn[0] == 1:
                                # Transcript=120k (<135k): LocalGateFix MUST warm-reuse!
                                _write_transcript(app_dir, self.conversation_id, [
                                    json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 20_000, "cache_read_tokens": 100_000}),
                                ])
                                return {"round": 1, "tests_passed": True, "impl_markdown": "missing ok.flag", "summary": "r1"}
                            if work_turn[0] == 2:
                                (ws / "ok.flag").write_text("ok", encoding="utf-8")
                                _write_transcript(app_dir, self.conversation_id, [
                                    json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 28_000, "cache_read_tokens": 120_000}),
                                ])
                                return {"round": 1, "tests_passed": True, "impl_markdown": "fixed gate", "summary": "gate-fixed"}
                            return {"round": 2, "tests_passed": True, "impl_markdown": "fixed p1", "summary": "r2"}
                        rev_turn[0] += 1
                        axis = "standards" if rev_turn[0] % 2 == 1 else "spec"
                        if rev_turn[0] <= 2:
                            return {
                                "axis": axis,
                                "passed": False if axis == "standards" else True,
                                "p0_issues": [],
                                "p1_issues": ([{"location": "app.py:1", "title": "fix me", "evidence": "ev", "fix_criteria": "fc"}] if axis == "standards" else []),
                                "p2_issues": [],
                                "markdown_report": "r1",
                                "summary": "r1",
                            }
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                    return _turn()

            _, logs_tx = _exec_workflow(
                {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws,
                TxGateAgent,
                fake_tokens_used=lambda h: {"input_tokens": 20_000, "cache_read_tokens": 5_000, "output_tokens": 200, "total_tokens": 25_200},
            )
            assert work_cids[0] == work_cids[1], f"LocalGateFix at 120k must warm reuse (<135k): {work_cids}"
            assert work_cids[2] != work_cids[0], f"Phase 5 Fix at 148k must reboot (>=140k): {work_cids}"
            assert any("measured_transcript" in l for l in logs_tx), logs_tx
            st_tx = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert st_tx["context_policy"]["context_watermark_tokens"] == 140000
            assert st_tx["context_policy"]["local_gate_fix_watermark_tokens"] == 135000
        finally:
            if old_env is None:
                os.environ.pop("AGY_APP_DATA_DIR", None)
            else:
                os.environ["AGY_APP_DATA_DIR"] = old_env

    # Transcript=120k overrides inflated cumulative tokens_used=260k -> stays warm in Phase 5 Fix
    with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as app_tmp:
        ws, app_dir = Path(ws_tmp), Path(app_tmp)
        tid = "20261224-s15-tx-inflate"
        _setup_s15_repo(ws, tid)
        old_env = os.environ.get("AGY_APP_DATA_DIR")
        os.environ["AGY_APP_DATA_DIR"] = str(app_dir)
        try:
            w_cids: list[str] = []
            w_ctr = [0]
            r_turn = [0]

            class InflateAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    if "Work Agent" in role:
                        w_ctr[0] += 1
                        self.conversation_id = f"inf-work-{w_ctr[0]}"
                    else:
                        self.conversation_id = "inf-rev-1"

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            w_cids.append(self.conversation_id)
                            _write_transcript(app_dir, self.conversation_id, [
                                json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 20_000, "cache_read_tokens": 100_000}),
                            ])
                            return {"round": len(w_cids), "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        r_turn[0] += 1
                        axis = "standards" if r_turn[0] % 2 == 1 else "spec"
                        if r_turn[0] == 1:
                            return {
                                "axis": axis, "passed": False, "p0_issues": [],
                                "p1_issues": [{"location": "app.py:1", "title": "issue", "evidence": "ev", "fix_criteria": "fc"}],
                                "p2_issues": [], "markdown_report": "r1", "summary": "r1",
                            }
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                    return _turn()

            _exec_workflow(
                {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws,
                InflateAgent,
                fake_tokens_used=lambda h: {"input_tokens": 260_000, "cache_read_tokens": 0, "output_tokens": 200, "total_tokens": 260_200},
            )
            assert w_cids[0] == w_cids[1], f"Transcript 120k must keep session warm despite inflated tokens_used 260k: {w_cids}"
        finally:
            if old_env is None:
                os.environ.pop("AGY_APP_DATA_DIR", None)
            else:
                os.environ["AGY_APP_DATA_DIR"] = old_env

    # 15c (P0-2): R1 self-healing adopted when valid; R2+ non-gate-fix updated_full_verify_commands ignored; injected into Fix & P2 prompts
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s15-cmd-guard"
        active_cmd = "python3 -c 'print(\"ACTIVE_CMD\")'"
        r1_healed_cmd = "python3 -c 'print(\"R1_HEALED_CMD\")'"
        tdir = _setup_s15_repo(ws, tid, full_cmds=[active_cmd])
        fix_prompts: list[str] = []
        r_turn = [0]

        class CmdGuardAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        fix_prompts.append(prompt)
                        if len(fix_prompts) == 1:
                            # R1 initial impl self-healed verify command -> adopted
                            return {
                                "round": 1,
                                "tests_passed": True,
                                "impl_markdown": "ok",
                                "summary": "ok",
                                "updated_full_verify_commands": [r1_healed_cmd],
                            }
                        # R2+ non-gate-fix turn attempt to overwrite -> ignored
                        return {
                            "round": len(fix_prompts),
                            "tests_passed": True,
                            "impl_markdown": "ok",
                            "summary": "ok",
                            "updated_full_verify_commands": ["python3 -c 'print(\"STALE_CMD\")'"],
                        }
                    r_turn[0] += 1
                    axis = "standards" if r_turn[0] % 2 == 1 else "spec"
                    if r_turn[0] == 1:
                        return {
                            "axis": axis, "passed": False, "p0_issues": [],
                            "p1_issues": [{"location": "app.py:1", "title": "p1", "evidence": "ev", "fix_criteria": "fc"}],
                            "p2_issues": [], "markdown_report": "r1", "summary": "r1",
                        }
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_cg = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            CmdGuardAgent,
        )
        assert any("adopted 1 updated full_verify_commands" in l for l in logs_cg), logs_cg
        assert any("ignored updated_full_verify_commands on non-gate-fix turn" in l for l in logs_cg), logs_cg
        st_cg = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_cg["plan_contract"]["full_verify_commands"] == [r1_healed_cmd], st_cg["plan_contract"]
        assert len(fix_prompts) == 2
        assert "R1_HEALED_CMD" in fix_prompts[1] and "禁止将其改回初始规划中的旧命令" in fix_prompts[1]

    # Empty initial full_verify_commands (and no fast fallback) allows adoption on R1
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s15-cmd-empty"
        tdir = _setup_s15_repo(ws, tid, full_cmds=[])
        st_init_ce = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        st_init_ce["plan_contract"]["fast_verify_commands"] = []
        (tdir / "state.json").write_text(json.dumps(st_init_ce, ensure_ascii=False), encoding="utf-8")
        new_cmd = "python3 -c 'print(\"ADOPTED\")'"

        class CmdEmptyAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        return {
                            "round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok",
                            "updated_full_verify_commands": [new_cmd],
                        }
                    axis = "standards" if "Standards" in self.role or "standards" in prompt.lower() else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            CmdEmptyAgent,
        )
        st_ce = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_ce["plan_contract"]["full_verify_commands"] == [new_cmd]

    # Planner prompt mentions quick executability & environment dependency separation
    assert "快速可执行性核验" in wf_src and "环境依赖" in wf_src

    # 15d (P1-1): _classify_standards_priority, priority ordering & P2 business doc folding + compact recheck/P2 prefix
    prio_fn = helper_ns["_classify_standards_priority"]
    assert prio_fn("AGENTS.md") == 0
    assert prio_fn(".claude/rules/security.md") == 0
    assert prio_fn("docs/CODING_STANDARDS.md") == 0
    assert prio_fn("agent-rules/extra.md") == 0
    assert prio_fn("misc/notes.md") == 1
    assert prio_fn("knowledge/business/order.md") == 2
    assert prio_fn("knowledge/business/order_rules.md") == 2
    assert prio_fn("knowledge/business/rules.md") == 2
    assert prio_fn("knowledge/business/security_rules.md") == 0
    assert prio_fn("knowledge/identity/persona.md") == 2
    assert prio_fn("knowledge/templates/reply.md") == 2
    assert prio_fn("docs/overview.md") == 2
    assert prio_fn("GLOSSARY.md") == 2

    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        (ws / ".claude" / "rules").mkdir(parents=True)
        (ws / "knowledge" / "business").mkdir(parents=True)
        (ws / "misc").mkdir(parents=True)
        (ws / "AGENTS.md").write_text(
            "# Entry\nSee `knowledge/business/order.md`, `misc/notes.md`, `.claude/rules/security.md`.\n",
            encoding="utf-8",
        )
        (ws / "knowledge" / "business" / "order.md").write_text(
            "# Order Domain\n" + ("biz detail line\n" * 60) + "## Pricing\nmore\n",
            encoding="utf-8",
        )
        (ws / "misc" / "notes.md").write_text("# Misc Notes\nshort neutral note.\n", encoding="utf-8")
        (ws / ".claude" / "rules" / "security.md").write_text("# Security Rules\nNever leak tokens.\n", encoding="utf-8")

        wf_files, full_ex = helper_ns["_collect_standards_excerpt"](ws, max_total_chars=4000)
        mcp_files = mcp_mod.discover_standards_files(ws)
        assert wf_files == [
            "AGENTS.md", ".claude/rules/security.md", "misc/notes.md", "knowledge/business/order.md"
        ], wf_files
        assert mcp_files == wf_files, mcp_files
        assert "Never leak tokens." in full_ex
        assert "业务/领域知识文档，按需定向 `read_file`" in full_ex
        assert "章节索引:" not in full_ex and "# Order Domain (L1)" not in full_ex
        assert "biz detail line" not in full_ex

    # E2E: p2_fix_mode uses compact_standards_excerpt (recheck_standards_max_chars) + injects active_full_verify_note
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s15-p2-compact"
        active_cmd = "python3 -c 'print(\"P2_ACTIVE\")'"
        _setup_s15_repo(ws, tid, full_cmds=[active_cmd], status="APPROVED")
        tail_marker = "UNIQUE_P2_COMPACT_TAIL_MARKER_999"
        (ws / "AGENTS.md").write_text("# Rules\n" + ("R" * 4500) + "\n" + tail_marker + "\n", encoding="utf-8")
        p2_prompts: list[str] = []

        class P2CompactAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        p2_prompts.append(prompt)
                        return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    axis = "standards" if "Standards" in prompt or "standards" in self.role.lower() else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _exec_workflow(
            {"task_id": tid, "p2_fix_all": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            P2CompactAgent,
        )
        assert len(p2_prompts) == 1
        assert tail_marker not in p2_prompts[0], "p2_fix_mode must use compact_standards_excerpt (4000 chars)"
        assert "P2_ACTIVE" in p2_prompts[0] and "禁止将其改回初始规划中的旧命令" in p2_prompts[0]

    # 15e (P1-2): 10 files + ~36KB patch triggers dual-session-parallel on R1 (not p2_fix_mode), and Turn 2 reuse constraint
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s15-10files"
        _setup_s15_repo(ws, tid)
        for i in range(10):
            p = ws / f"mod_{i}.py"
            p.write_text("# init\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add 10 mods"], cwd=str(ws), check=True)
        tdir = ws / ".handoff" / tid
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        st_6 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        st_6["git_baseline"]["base_head"] = base_head
        (tdir / "state.json").write_text(json.dumps(st_6, ensure_ascii=False), encoding="utf-8")
        for i in range(10):
            (ws / f"mod_{i}.py").write_text(
                f"DATA_{i} = [\n" + ("    'ten_file_dual_routing_line_padding',\n" * 92) + "]\n",
                encoding="utf-8",
            )

        class SixFilesAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    axis = "standards" if "Standards Reviewer" in self.role else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_6f = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            SixFilesAgent,
        )
        assert any("mode=dual-session-parallel" in l and "files=10 (min_files=10)" in l for l in logs_6f), logs_6f

    # single-session-two-turn Turn 2 reuse constraint
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s15-turn2-reuse"
        _setup_s15_repo(ws, tid)
        rev_prompts: list[str] = []

        class Turn2ReuseAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.conversation_id = "t2-rev"

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    rev_prompts.append(prompt)
                    axis = "standards" if len(rev_prompts) == 1 else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_t2 = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            Turn2ReuseAgent,
        )
        assert any("mode=single-session-two-turn" in l for l in logs_t2), logs_t2
        assert len(rev_prompts) == 2
        assert "直接复用 Turn 1 已核验的源码上下文与 Phase 3.5 门禁/git 状态" in rev_prompts[1]
        assert "严禁重复执行 `git status` / `git branch`" in rev_prompts[1]

    # 15f (AC-6): plugin.json remains 2.1.4
    assert re.match(r"^\d+\.\d+\.\d+", json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"])


def run_workflow_p2_delivery_opt_tests() -> None:
    """Scenario 16: 3 P2 cache & delivery optimizations —
    (1) p2_fix_mode forward context + whole-task merged suggested_commit & preservation,
    (2) p2_single_turn_max_bytes=30000 single-session-single-turn-combined + 0-token unpack + R+1 smooth transition,
    (3) agy-fast quick_outline/read_slices (>300 lines) guidance & doc sync (version stays 2.1.4)."""

    def _setup_s16_repo(ws: Path, rem: Path | None, tid: str, tier: str = "M") -> Path:
        _init_temp_git_repo(ws)
        if rem is not None:
            subprocess.run(["git", "init", "--bare", "-b", "main", str(rem)], check=True, capture_output=True)
            subprocess.run(["git", "remote", "add", "origin", str(rem)], cwd=str(ws), check=True, capture_output=True)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'init'\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "initial commit"], cwd=str(ws), check=True)
        subprocess.run(["git", "branch", "-M", "main"], cwd=str(ws), check=True)
        if rem is not None:
            subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=str(ws), check=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "01-plan-handoff.md").write_text("# Plan\n## 验收标准\n- AC-1: 实现登录鉴权\n", encoding="utf-8")
        state = {
            "task_id": tid,
            "title": "实现登录鉴权主流程",
            "requirement": "实现登录鉴权主流程与令牌校验",
            "workspace_path": str(ws),
            "status": "PLAN_READY",
            "round": 1,
            "max_rounds": 3,
            "tier": tier,
            "profile": "balanced",
            "blocking_policy": "P0+P1",
            "git_baseline": {"branch": "main", "base_head": base_head, "initial_dirty_files": []},
            "standards_files": [],
            "plan_contract": {
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -c \"print('fast ok')\""],
                "full_verify_commands": ["python3 -c \"print('full ok')\""],
            },
            "sessions": {"planner_session_id": None, "implementer_session_id": None, "reviewer_session_ids": []},
            "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            "last_review": None,
            "created_at": "2026-12-24T00:00:00Z",
            "updated_at": "2026-12-24T00:00:00Z",
        }
        (tdir / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return tdir

    def _seed_r1_with_p2(ws: Path, tid: str, tdir: Path, seed_sc: dict | None, seed_summary: str = "实现登录鉴权主流程") -> None:
        class SeedR1Agent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'auth-v1'\n", encoding="utf-8")
                        res = {"round": 1, "tests_passed": True, "impl_markdown": "impl r1", "summary": seed_summary}
                        if seed_sc is not None:
                            res["suggested_commit"] = seed_sc
                        return res
                    if "Standards Reviewer" in self.role or "Standards 轴" in prompt:
                        return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["Add docstring"], "markdown_report": "std ok", "summary": "std ok"}
                    return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "spec ok", "summary": "spec ok"}

                return _turn()

        _exec_workflow({"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0}, ws, SeedR1Agent)
        st = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st["last_impl"].get("summary") == seed_summary, st["last_impl"]
        if seed_sc is not None:
            assert st["last_impl"].get("suggested_commit", {}).get("subject") == seed_sc["subject"], st["last_impl"]

    # 16a-1 (AC-1, AC-2, AC-3): valid merged suggested_commit adopted 0-Token + single-turn combined review
    with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as rem_tmp:
        ws, rem = Path(ws_tmp), Path(rem_tmp)
        tid = "20261224-s16-merged-sc"
        tdir = _setup_s16_repo(ws, rem, tid)
        seed_sc = {"commit_type": "feat", "scope": "auth", "subject": "实现登录鉴权主流程", "body": "含令牌签发与校验"}
        _seed_r1_with_p2(ws, tid, tdir, seed_sc)
        captured: dict = {"work_prompts": [], "rev_prompts": [], "rev_schemas": [], "commit_calls": 0}

        class P2MergeAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        captured["work_prompts"].append(prompt)
                        (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Auth greeting.\"\"\"\n    return 'auth-v1'\n", encoding="utf-8")
                        return {
                            "round": 2,
                            "tests_passed": True,
                            "impl_markdown": "fixed p2",
                            "summary": "补充文档注释",
                            "suggested_commit": {
                                "commit_type": "feat",
                                "scope": "auth",
                                "subject": "实现登录鉴权主流程并补全函数文档注释",
                                "body": "包含登录令牌校验与 P2 文档注释修复",
                            },
                        }
                    if "Dual-Axis Reviewer" in self.role:
                        captured["rev_prompts"].append(prompt)
                        captured["rev_schemas"].append(schema)
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "std combined ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "spec combined ok", "summary": "ok"},
                        }
                    if "Committer" in self.role:
                        captured["commit_calls"] += 1
                        return {"commit_type": "chore", "subject": "不应被调用"}
                    raise AssertionError(f"Unexpected role: {self.role}")

                return _turn()

        _, logs = _exec_workflow({"task_id": tid, "p2_fix_all": True, "commit_mode": "auto", "auto_cleanup": False}, ws, P2MergeAgent)
        wp = captured["work_prompts"][0]
        assert "前序主干任务摘要与已持久化 suggested_commit" in wp
        assert "实现登录鉴权主流程" in wp and "含令牌签发与校验" in wp
        assert "必须合并概括整个任务：前序核心改动 + 本轮 P2 修复" in wp
        assert "禁止仅描述本轮 P2 局部补丁" in wp
        assert len(captured["rev_prompts"]) == 1, f"Expected 1 combined turn, got {len(captured['rev_prompts'])}"
        assert captured["rev_schemas"][0]["required"] == ["standards", "spec"]
        rp = captured["rev_prompts"][0]
        assert "严禁两轴互相掩盖" in rp and "P2 严格范围锁定" in rp and "可行动改进建议" in rp
        assert "quick_outline" in rp and "read_slices" in rp and ">300 行" in rp
        assert any("mode=single-session-single-turn-combined" in l and "p2_single_turn_max_bytes=30000" in l for l in logs), logs
        st_after = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_after["context_policy"]["p2_single_turn_max_bytes"] == 30000
        assert st_after["context_policy"]["p2_single_turn_prod_max_bytes"] == 18000
        review_r2 = (tdir / "03-review-r2.md").read_text(encoding="utf-8")
        assert "## 2. Standards 轴评审" in review_r2 and "## 3. Spec 轴评审" in review_r2
        assert captured["commit_calls"] == 0
        assert st_after["metrics"]["phases"]["committer"]["model"] == "0-token-work-agent", st_after["metrics"]["phases"]
        assert any("0-token-work-agent" in l for l in logs), logs
        head_msg = subprocess.run(["git", "log", "-1", "--pretty=%B"], cwd=str(ws), capture_output=True, text=True, check=True).stdout
        assert "实现登录鉴权主流程并补全函数文档注释" in head_msg, head_msg

    # 16a-2 & 16c (AC-2 & AC-4): preserve prev suggested_commit on missing/invalid + R+1 transition to two-turn warm session + Axis Skip
    with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as rem_tmp:
        ws, rem = Path(ws_tmp), Path(rem_tmp)
        tid = "20261224-s16-preserve-and-transition"
        tdir = _setup_s16_repo(ws, rem, tid)
        seed_sc = {"commit_type": "feat", "scope": "auth", "subject": "实现登录鉴权主流程", "body": "前序核心实现"}
        _seed_r1_with_p2(ws, tid, tdir, seed_sc)
        seen_rev_ids: list[str] = []
        seen_work_prompts: list[str] = []
        commit_calls = [0]
        rev_seq = [0]

        class PreserveBounceAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.conversation_id = f"s16-rev-{id(self)}"

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        seen_work_prompts.append(prompt)
                        if len(seen_work_prompts) == 1:
                            (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"tmp\"\"\"\n    return 'auth-v1'\n", encoding="utf-8")
                            # Missing suggested_commit
                            return {"round": 2, "tests_passed": True, "impl_markdown": "tmp", "summary": "r2 tmp"}
                        (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Return auth greeting.\"\"\"\n    return 'auth-v1'\n", encoding="utf-8")
                        # Invalid suggested_commit
                        return {
                            "round": 3,
                            "tests_passed": True,
                            "impl_markdown": "fixed",
                            "summary": "r3 fixed",
                            "suggested_commit": {"commit_type": "bogus", "subject": ""},
                        }
                    if "Dual-Axis Reviewer" in self.role:
                        seen_rev_ids.append(self.conversation_id)
                        rev_seq[0] += 1
                        if rev_seq[0] == 1:
                            return {
                                "standards": {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["Doc too short"], "p2_issues": [], "markdown_report": "p1", "summary": "1 p1"},
                                "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            }
                        return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                    if "Committer" in self.role:
                        commit_calls[0] += 1
                        return {"commit_type": "chore", "subject": "不应被调用"}
                    raise AssertionError(f"Unexpected role: {self.role}")

                return _turn()

        _, logs_pb = _exec_workflow({"task_id": tid, "p2_fix_all": True, "commit_mode": "auto", "auto_cleanup": False}, ws, PreserveBounceAgent)
        assert len(seen_work_prompts) == 2
        assert "必须合并概括整个任务：前序核心改动 + 本轮 P2 修复" in seen_work_prompts[1]
        assert len(seen_rev_ids) == 2 and seen_rev_ids[0] == seen_rev_ids[1], seen_rev_ids
        assert any("single-session-single-turn-combined -> single-session-two-turn" in l for l in logs_pb), logs_pb
        assert any("[Axis Skip R3] Spec axis inherited PASS" in l for l in logs_pb), logs_pb
        assert commit_calls[0] == 0
        st_pb = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_pb["last_impl"]["suggested_commit"]["subject"] == "实现登录鉴权主流程", st_pb["last_impl"]
        assert st_pb["metrics"]["phases"]["committer"]["model"] == "0-token-work-agent", st_pb["metrics"]["phases"]
        assert any("0-token-work-agent" in l for l in logs_pb), logs_pb
        head_msg = subprocess.run(["git", "log", "-1", "--pretty=%B"], cwd=str(ws), capture_output=True, text=True, check=True).stdout
        assert "实现登录鉴权主流程" in head_msg, head_msg

    # 16a-3: legacy state without last_impl.summary falls back gracefully to requirement/title
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s16-legacy-no-summary"
        tdir = _setup_s16_repo(ws, None, tid)
        _seed_r1_with_p2(ws, tid, tdir, None, seed_summary="将被清除")
        st_leg = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        st_leg["last_impl"].pop("summary", None)
        (tdir / "state.json").write_text(json.dumps(st_leg, ensure_ascii=False), encoding="utf-8")
        leg_wp: list[str] = []

        class LegacyAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        leg_wp.append(prompt)
                        (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"ok\"\"\"\n    return 'auth-v1'\n", encoding="utf-8")
                        return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }

                return _turn()

        _exec_workflow({"task_id": tid, "p2_fix_all": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, LegacyAgent)
        assert "实现登录鉴权主流程与令牌校验" in leg_wp[0]

    # 16b-failclosed: malformed combined payload (missing spec object) fails closed with P1
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s16-malformed-combined"
        tdir = _setup_s16_repo(ws, None, tid)
        _seed_r1_with_p2(ws, tid, tdir, None)

        class MalformedCombinedAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"ok\"\"\"\n    return 'auth-v1'\n", encoding="utf-8")
                        return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        # spec intentionally missing
                    }

                return _turn()

        _, logs_mf = _exec_workflow(
            {"task_id": tid, "p2_fix_all": True, "max_rounds": 1, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            MalformedCombinedAgent,
        )
        st_mf = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_mf["last_review"]["verdict"] == "CHANGES_REQUESTED", st_mf["last_review"]
        assert any("Combined review missing spec object" in x for x in st_mf["last_review"]["p1_issues"]), st_mf["last_review"]
        assert any("verdict=CHANGES_REQUESTED" in l for l in logs_mf), logs_mf

    # 16c-bounds (AC-4): p2_single_turn_max_bytes=0 / exceeded / force_dual / tier=L fallback routing
    for case_name, extra_args, tier_val, expected_mode in (
        ("disabled-zero", {"p2_single_turn_max_bytes": 0}, "M", "single-session-two-turn"),
        ("exceeded-threshold", {"p2_single_turn_max_bytes": 20}, "M", "single-session-two-turn"),
        ("force-dual", {"force_dual_session_review": True}, "M", "dual-session-parallel"),
        ("tier-l-balanced", {}, "L", "single-session-two-turn"),
        ("tier-l-quality", {"profile": "quality"}, "L", "dual-session-parallel"),
    ):
        with tempfile.TemporaryDirectory() as ws_tmp:
            ws = Path(ws_tmp)
            tid = f"20261224-s16-bound-{case_name}"
            tdir = _setup_s16_repo(ws, None, tid, tier=tier_val)
            _seed_r1_with_p2(ws, tid, tdir, None)

            class BoundAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"boundary docstring padding text.\"\"\"\n    return 'auth-v1'\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        axis = "standards" if ("Standards Reviewer" in self.role or "Standards 轴" in prompt) else "spec"
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                    return _turn()

            wf_args = {"task_id": tid, "p2_fix_all": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False}
            wf_args.update(extra_args)
            _, logs_b = _exec_workflow(wf_args, ws, BoundAgent)
            assert any(f"mode={expected_mode}" in l for l in logs_b), f"{case_name}: {logs_b}"

    # 16d (AC-5 & AC-6): agy-fast quick_outline/read_slices (>300 lines) guidance & doc sync & version unchanged
    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    code_impl_md = (PLUGIN_ROOT / "agents" / "code-implementer.md").read_text(encoding="utf-8")
    plan_rev_md = (PLUGIN_ROOT / "agents" / "planner-reviewer.md").read_text(encoding="utf-8")
    proto_md = (PLUGIN_ROOT / "rules" / "handoff-protocol.md").read_text(encoding="utf-8")
    agy_skill = _read_main_skill_bundle_text()
    docs_text = _read_user_docs_text()

    for label, txt in (
        ("agy_pdd_workflow.py", wf_src),
        ("code-implementer.md", code_impl_md),
        ("planner-reviewer.md", plan_rev_md),
        ("handoff-protocol.md", proto_md),
    ):
        assert "quick_outline" in txt and "read_slices" in txt and ">300 行" in txt, label
        assert "严禁对 >800 行" in txt or "严禁对大文件（>800 行）" in txt or "全量读 >800 行" in txt, label
    assert "严禁重复执行已通过的全量测试/校验命令" in wf_src and "严禁重复执行已通过的全量测试/校验命令" in plan_rev_md
    for label, txt in (
        ("SKILL bundle", agy_skill),
        ("rules/handoff-protocol.md", proto_md),
        ("README+docs", docs_text),
    ):
        assert "p2_single_turn_max_bytes" in txt and "single-session-single-turn-combined" in txt, label
    assert re.match(r"^\d+\.\d+\.\d+", json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"])


def run_workflow_v215_p0_p1_optimizations_tests() -> None:
    """Scenario 17: Verify all 5 P0/P1 optimizations (unittest -k guard, 135k LocalGateFix & R1 self-heal/blacklist,
    Standards Reviewer speed guard, cross-axis same-location merge, cold-fix ±40 line excerpts,
    30KB/18KB prod P2 routing, and low-budget standards per-file quota & compact index)."""
    import os
    import shlex
    import difflib
    import datetime as _dt

    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_s17", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    wf_tree = ast.parse(wf_src, filename="agy_pdd_workflow.py", type_comments=False)
    ns: dict = {
        "os": os,
        "re": re,
        "shlex": shlex,
        "difflib": difflib,
        "json": json,
        "dt": _dt,
        "Path": Path,
        "STANDARDS_CANDIDATES": (
            "AGENTS.md", "CLAUDE.md", "CODING_STANDARDS.md", "CONTRIBUTING.md",
            "STYLE_GUIDE.md", ".github/CONTRIBUTING.md", "docs/CODING_STANDARDS.md",
        ),
        "SAFE_ENV_EXAMPLES": frozenset({".env.example", ".env.sample", ".env.template", ".env.dist", ".env.test.example"}),
        "SECRET_FILE_SUFFIXES": frozenset({".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".txt"}),
        "TEST_PATH_RE": re.compile(r"(?:^|/)(?:__tests__|tests?|spec|specs)/|\.(?:test|spec)\.[^/]+$|_test\.[^/]+$|^test_[^/]+\.py$", re.IGNORECASE),
    }
    wanted = {
        "TIER_MODEL_MATRIX", "ROUTED_STANDARDS_SOURCES", "_CORE_STD_NAMES",
        "_HIGH_PRIORITY_STD_NAMES", "_HIGH_PRIORITY_STD_PREFIXES", "_HIGH_PRIORITY_STD_TOKENS",
        "_HIGH_PRIORITY_STD_SUBSTRS", "_LOW_PRIORITY_STD_PREFIXES", "_LOW_PRIORITY_STD_NAMES",
        "_NON_CODING_KNOWLEDGE_PREFIXES",
        "_ROUTED_MD_LINK_RE", "_ROUTED_MD_TICK_RE",
        "_ISSUE_LOC_RE", "_ISSUE_AXIS_PREFIX_RE", "_ISSUE_ID_STOPWORDS", "_ISSUE_CJK_STOPWORDS",
        "_utc_now", "_persist_state", "_is_secret_file_path", "_is_test_path",
        "_classify_standards_priority", "_extract_routed_markdown_paths",
        "_extract_markdown_toc_after", "_collect_standards_excerpt",
        "_extract_prod_patch_text", "_compute_prod_incremental_bytes",
        "_normalize_verify_cmd_sig", "_check_invalid_unittest_k_expr",
        "PLAN_MAX_RECOMMENDED_CHARS", "_validate_plan_contract",
        "_strip_issue_axis_prefix", "_extract_issue_axes", "_normalize_issue_path",
        "_parse_issue_location", "_extract_issue_tokens", "_can_cross_axis_merge",
        "_merge_cross_axis_items", "_normalize_issue_desc_no_loc",
        "_can_same_axis_or_shifted_p2_merge", "_dedup_p2_line_shifted",
        "_format_structured_issues", "_deterministic_gatekeeper_merge",
        "_render_source_excerpts",
        "_extract_issue_source_excerpts",
    }
    for node in wf_tree.body:
        name = None
        if isinstance(node, ast.FunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        if name in wanted:
            seg = ast.get_source_segment(wf_src, node)
            assert seg, f"Unable to extract {name}"
            exec(compile(seg, "agy_pdd_workflow.py", "exec"), ns)

    def _setup_s17_repo(ws: Path, tid: str, full_cmds: list[str], status: str = "READY_FOR_IMPL", p2_items: list[str] | None = None) -> Path:
        _init_temp_git_repo(ws)
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "s17 test",
                "requirement": "验证 5 项 P0/P1 工作流优化",
                "tier": "M",
                "profile": "balanced",
                "status": status,
                "model_display_names": dict(ns["TIER_MODEL_MATRIX"]["balanced"]["M"]),
                "models": dict(ns["TIER_MODEL_MATRIX"]["balanced"]["M"]),
                "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": []},
                "plan_contract": {
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": full_cmds,
                    "ac_ids": ["AC-1"],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
                "last_review": (
                    {"verdict": "APPROVED", "p0_count": 0, "p1_count": 0, "p2_count": len(p2_items or []), "p2_issues": list(p2_items or [])}
                    if status == "APPROVED"
                    else None
                ),
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: ok.\n", encoding="utf-8")
        return tdir

    def _write_transcript(app_data_dir: Path, cid: str, total_in: int, cache_read: int) -> None:
        log_dir = app_data_dir / "brain" / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "transcript.jsonl").write_text(
            json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": total_in, "cache_read_tokens": cache_read}) + "\n",
            encoding="utf-8",
        )

    # 17a: unittest -k boolean expression validation (both workflow & MCP server)
    bad_cmds = [
        'python3 -m unittest -k "not slow"',
        "python3 -m unittest -k 'not integration'",
        'python3 -m unittest -k "foo and bar"',
        'python3 -m unittest -k "foo or bar"',
        'python3 -m unittest -k="a and b"',
        'python3 -m unittest -k"not slow"',
        "python3 -m unittest -k'a or b'",
    ]
    good_cmds = [
        "python3 -m unittest -k test_notification",
        'python3 -m unittest -k "*order*"',
        'python3 -m pytest -k "not slow"',
        'python3 -m unittest -k test_ok && python3 -m pytest -k "not slow"',
        'python3 -m unittest -k test_ok; pytest -k "not slow"',
        'python3 -m unittest -k"test_ok";pytest -k "not slow"',
    ]
    for bc in bad_cmds:
        assert ns["_check_invalid_unittest_k_expr"](bc), f"Should block: {bc}"
        assert mcp_mod._check_invalid_unittest_k_expr(bc), f"MCP should block: {bc}"
    for gc in good_cmds:
        assert ns["_check_invalid_unittest_k_expr"](gc) is None, f"Should allow: {gc}"
        assert mcp_mod._check_invalid_unittest_k_expr(gc) is None, f"MCP should allow: {gc}"
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        wc = ns["_validate_plan_contract"](ws, "- AC-1: ok", ["app.py"], bad_cmds[:2] + good_cmds[:1], bad_cmds[2:] + good_cmds[2:3], [])
        assert not wc["contract_ok"] and wc["fast_verify_commands"] == good_cmds[:1] and wc["full_verify_commands"] == good_cmds[2:3], wc
        mc = mcp_mod.validate_plan_contract(ws, "- AC-1: ok", ["app.py"], verify_commands=bad_cmds[:1] + good_cmds[:1], fast_verify_commands=bad_cmds[1:2] + good_cmds[1:2], full_verify_commands=bad_cmds[2:3] + good_cmds[2:3])
        assert not mc["contract_ok"] and mc["verify_commands"] == good_cmds[:1] and mc["fast_verify_commands"] == good_cmds[1:2] and mc["full_verify_commands"] == good_cmds[2:3], mc

    # 17b: LocalGateFix 135k watermark directly enforced (138k triggers reboot, NOT masked by 140k)
    with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as app_tmp:
        ws, app_dir = Path(ws_tmp), Path(app_tmp)
        tid = "20261224-s17-135k"
        _setup_s17_repo(ws, tid, full_cmds=["python3 -c 'import pathlib, sys; sys.exit(0 if pathlib.Path(\"ok135.flag\").exists() else 1)'"])
        old_env = os.environ.get("AGY_APP_DATA_DIR")
        os.environ["AGY_APP_DATA_DIR"] = str(app_dir)
        try:
            w_cids: list[str] = []
            w_ctr = [0]

            class Gate135Agent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    if "Work Agent" in role:
                        w_ctr[0] += 1
                        self.conversation_id = f"g135-w-{w_ctr[0]}"
                    else:
                        self.conversation_id = "g135-r-1"

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            w_cids.append(self.conversation_id)
                            if len(w_cids) == 1:
                                _write_transcript(app_dir, self.conversation_id, 38_000, 100_000)  # 138k >= 135k, < 140k
                                return {"round": 1, "tests_passed": True, "impl_markdown": "missing", "summary": "r1"}
                            (ws / "ok135.flag").write_text("ok", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "fixed", "summary": "r1-fix"}
                        axis = "standards" if "Standards" in self.role or "Standards 轴" in prompt else "spec"
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                    return _turn()

            _exec_workflow(
                {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws,
                Gate135Agent,
                fake_tokens_used=lambda h: {"input_tokens": 10_000, "cache_read_tokens": 5_000, "output_tokens": 100, "total_tokens": 15_100},
            )
            assert len(w_cids) >= 2 and w_cids[1] != w_cids[0], f"LocalGateFix at 138k MUST reboot (>=135k): {w_cids}"
        finally:
            if old_env is None:
                os.environ.pop("AGY_APP_DATA_DIR", None)
            else:
                os.environ["AGY_APP_DATA_DIR"] = old_env

    # 17c: failed_verify_cmd_sigs blacklist blocks writing back failed command in both gate-fix & R2+
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s17-blacklist"
        bad_cmd = "python3 -c 'import sys; sys.exit(1)'"
        good_cmd = "python3 -c 'print(\"GOOD_CMD\")'"
        tdir = _setup_s17_repo(ws, tid, full_cmds=[bad_cmd])
        w_calls = [0]
        r_calls = [0]

        class BlacklistAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        w_calls[0] += 1
                        if w_calls[0] == 1:
                            return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1"}
                        if w_calls[0] == 2:
                            # Gate-fix replaces failing command with good_cmd
                            return {"round": 1, "tests_passed": True, "impl_markdown": "healed", "summary": "healed", "updated_full_verify_commands": [good_cmd]}
                        # R2 Fix attempts to write back blacklisted bad_cmd -> MUST be rejected!
                        return {"round": 2, "tests_passed": True, "impl_markdown": "r2", "summary": "r2", "updated_full_verify_commands": [bad_cmd]}
                    r_calls[0] += 1
                    axis = "standards" if r_calls[0] % 2 == 1 else "spec"
                    if r_calls[0] == 1:
                        return {
                            "axis": axis, "passed": False, "p0_issues": [],
                            "p1_issues": [{"location": "app.py:1", "title": "p1", "evidence": "ev", "fix_criteria": "fc"}],
                            "p2_issues": [], "markdown_report": "r1", "summary": "r1",
                        }
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_bl = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            BlacklistAgent,
        )
        st_bl = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert bad_cmd in st_bl["failed_verify_cmd_sigs"], st_bl["failed_verify_cmd_sigs"]
        assert st_bl["plan_contract"]["full_verify_commands"] == [good_cmd], st_bl["plan_contract"]
        assert any("blacklisted failed command" in l for l in logs_bl), logs_bl

    # 17c-2: Multi-command partial fix & unblock-on-pass for failed_verify_cmd_sigs
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s17-blacklist-partial"
        cmd_a = "python3 -c 'import pathlib, sys; sys.exit(0 if pathlib.Path(\"a_ok.flag\").exists() else 1)'"
        cmd_b_bad = "python3 -c 'import sys; sys.exit(1)'"
        cmd_b_fixed = "python3 -c 'print(\"B_FIXED\")'"
        tdir = _setup_s17_repo(ws, tid, full_cmds=[cmd_a, cmd_b_bad])
        w_calls = [0]
        r_calls = [0]

        class PartialHealAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        w_calls[0] += 1
                        if w_calls[0] == 1:
                            return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1"}
                        if w_calls[0] == 2:
                            # Fix code bug so cmd_a passes AND replace retired cmd_b_bad with cmd_b_fixed
                            (ws / "a_ok.flag").write_text("ok", encoding="utf-8")
                            return {
                                "round": 1, "tests_passed": True, "impl_markdown": "partial-heal",
                                "summary": "partial-heal",
                                "updated_full_verify_commands": [cmd_a, cmd_b_fixed],
                            }
                        # R2 Fix attempts to reinstate retired cmd_b_bad -> MUST be rejected while cmd_a stays unblocked
                        return {
                            "round": 2, "tests_passed": True, "impl_markdown": "r2",
                            "summary": "r2",
                            "updated_full_verify_commands": [cmd_a, cmd_b_bad],
                        }
                    r_calls[0] += 1
                    axis = "standards" if r_calls[0] % 2 == 1 else "spec"
                    if r_calls[0] == 1:
                        return {
                            "axis": axis, "passed": False, "p0_issues": [],
                            "p1_issues": [{"location": "app.py:1", "title": "p1", "evidence": "ev", "fix_criteria": "fc"}],
                            "p2_issues": [], "markdown_report": "r1", "summary": "r1",
                        }
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_ph = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            PartialHealAgent,
        )
        st_ph = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        # cmd_a passed on Try 2 -> removed from blacklist; retired cmd_b_bad stays blacklisted
        assert cmd_a not in st_ph["failed_verify_cmd_sigs"], st_ph["failed_verify_cmd_sigs"]
        assert cmd_b_bad in st_ph["failed_verify_cmd_sigs"], st_ph["failed_verify_cmd_sigs"]
        assert st_ph["plan_contract"]["full_verify_commands"] == [cmd_a, cmd_b_fixed], st_ph["plan_contract"]
        assert any("blacklisted failed command" in l for l in logs_ph), logs_ph

    # 17d: Standards Reviewer speed guard (<200s, single-turn parallel, no redundant git/ls)
    plan_rev_md = (PLUGIN_ROOT / "agents" / "planner-reviewer.md").read_text(encoding="utf-8")
    for txt in (wf_src, plan_rev_md):
        assert "git status" in txt and "git branch" in txt and "git log" in txt and "<200s" in txt and "270s" in txt
        assert "单轮内并行批量发出" in txt

    # 17e: Cross-axis same-location merge & severity promotion (workflow + MCP server)
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s17-merge"
        tdir = _setup_s17_repo(ws, tid, full_cmds=["python3 -c 'print(1)'"])
        st_m = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        merged_res = ns["_deterministic_gatekeeper_merge"](
            ws=ws,
            tid=tid,
            round_num=1,
            max_rounds_val=3,
            state=st_m,
            standards_res={
                "p0_issues": [],
                "p1_issues": [
                    {"location": "./src/order.py:42", "title": "timeout_ms 未校验上限", "evidence": "缺少 max_timeout 判断", "fix_criteria": "限制 timeout_ms <= 60"},
                    {"location": "src/order.py:45", "title": "日志格式缺少 traceId", "evidence": "审计日志缺字段", "fix_criteria": "补齐日志"},
                    {"location": "src/order.py:10", "title": "远距 retry_count 缺失", "evidence": "未设置", "fix_criteria": "补上"},
                ],
                "p2_issues": [],
                "summary": "std",
                "markdown_report": "std",
            },
            spec_res={
                "p0_issues": [
                    {"location": "src/order.py:44", "title": "违反 AC-1 timeout_ms 上限校验", "evidence": "实测传入 999 仍通过", "fix_criteria": "超限抛 ValueError"},
                ],
                "p1_issues": [
                    {"location": "src/order.py:45", "title": "空指针崩溃风险 user_token", "evidence": "user 为 None", "fix_criteria": "判空"},
                    {"location": "src/order.py:22", "title": "远距 retry_count 缺失", "evidence": "未按 AC-2 限制", "fix_criteria": "补上"},
                ],
                "p2_issues": [],
                "summary": "spec",
                "markdown_report": "spec",
            },
            reviewer_label="test",
            review_mode="dual-session-parallel",
        )
        # P1 timeout_ms (L42) merges INTO P0 timeout_ms (L44) -> [Standards+Spec] P0 at L42-44
        assert merged_res["p0_count"] == 1, merged_res
        assert merged_res["p0_issues"][0].startswith("[Standards+Spec]")
        assert "src/order.py:42-44" in merged_res["p0_issues"][0]
        assert "缺少 max_timeout 判断" in merged_res["p0_issues"][0] and "实测传入 999 仍通过" in merged_res["p0_issues"][0]
        # Unrelated issues at L45 must NOT merge; dist > 5 (L10 vs L22) must NOT merge
        assert merged_res["p1_count"] == 4, merged_res["p1_issues"]
        # Per-axis raw counts stay independent
        assert merged_res["standards_p0_count"] == 0 and merged_res["spec_p0_count"] == 1
        assert merged_res["standards_p1_count"] == 3 and merged_res["spec_p1_count"] == 2

        # MCP server merge_dual_axis_all_severities parity check
        (mp0, ms0, mp0_sp), (mp1, _, _), (mp2, _, _) = mcp_mod.merge_dual_axis_all_severities(
            (None, [], ["src/order.py:44 — timeout_ms 未限制 | 证据: spec-ev"]),
            (None, ["./src/order.py:42 — timeout_ms 缺上限 | 证据: std-ev"], ["src/order.py:45 — logging_format trace_id missing"]),
            (None, ["src/order.py:45 — null_check user_token risk"], []),
        )
        assert len(mp0) == 1 and mp0[0].startswith("[Standards+Spec]") and "src/order.py:42-44" in mp0[0], mp0
        assert len(mp1) == 1 and len(mp2) == 1 and ms0 == [] and len(mp0_sp) == 1

        # Em-dash title separator followed by numbers must NOT be parsed as a line range or corrupt title text
        for em_item in (
            "[Standards] src/order.py:42 — 200ms 超时未处理",
            "[Standards] src/order.py:42 — 3 个参数未校验",
        ):
            assert ns["_parse_issue_location"](em_item) == ("src/order.py", 42, 42), em_item
            assert mcp_mod._parse_issue_location(em_item) == ("src/order.py", 42, 42), em_item
        assert ns["_parse_issue_location"]("[Standards] src/order.py:42-200ms") == ("src/order.py", 42, 42)
        em_std = "[Standards] src/order.py:42 — 200ms 超时未处理 | 证据: timeout_ms 无上限"
        em_spec_far = "[Spec] src/order.py:195 — 200ms 超时未处理 | 证据: timeout_ms 无上限"
        em_spec_same = "[Spec] src/order.py:44 — timeout_ms 边界超限 | 证据: spec-ev"
        assert not ns["_can_cross_axis_merge"](
            em_std, em_spec_far, ns["_parse_issue_location"](em_std), ns["_parse_issue_location"](em_spec_far)
        )
        em_merged = ns["_merge_cross_axis_items"](
            em_std, em_spec_same, ns["_parse_issue_location"](em_std), ns["_parse_issue_location"](em_spec_same)
        )
        assert "`src/order.py:42-44` — 200ms 超时未处理" in em_merged and "42-200" not in em_merged, em_merged
        assert mcp_mod._merge_cross_axis_items(
            em_std, em_spec_same, mcp_mod._parse_issue_location(em_std), mcp_mod._parse_issue_location(em_spec_same)
        ) == em_merged

    # 17f: Cold-fix ±40 line source excerpts (security + merge + E2E injection)
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        (ws / "mod.py").write_text("\n".join(f"line_{i} = {i}" for i in range(1, 201)) + "\n", encoding="utf-8")
        (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (ws / "bin.dat").write_bytes(b"\x00\x01\x02\x03")
        outside = ws.parent / "outside_secret_s17.py"
        outside.write_text("TOP_SECRET = 1\n", encoding="utf-8")
        try:
            (ws / "link.py").symlink_to(outside)
        except Exception:
            pass
        ex = ns["_extract_issue_source_excerpts"](
            ws,
            [
                "[Standards] `mod.py:50` — first",
                "[Spec] `mod.py:70` — overlap merge",
                "[Standards] `mod.py:180` — second",
                "[Standards] `../outside_secret_s17.py:1` — traversal",
                "[Standards] `.env:1` — secret",
                "[Standards] `bin.dat:1` — binary",
                "[Standards] `link.py:1` — symlink escape",
            ],
            context_lines=40,
            max_file_chars=6000,
            max_total_chars=16000,
        )
        assert "### `mod.py` (L10-L110)" in ex and "### `mod.py` (L140-L200)" in ex, ex
        assert "  50 | line_50 = 50" in ex and "TOP_SECRET" not in ex and "SECRET=1" not in ex
        outside.unlink(missing_ok=True)

    # E2E: p2_fix_prompt & cold_fix_prompt contain ±40 line excerpts + unbounded read ban
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s17-cold-excerpts"
        (ws / "target.py").write_text("\n".join(f"val_{i} = {i}" for i in range(1, 101)) + "\n", encoding="utf-8")
        tdir = _setup_s17_repo(ws, tid, full_cmds=["python3 -c 'print(1)'"], status="APPROVED", p2_items=["target.py:50 — 改进命名"])
        prompts_seen: list[str] = []

        class P2ExcerptAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        prompts_seen.append(prompt)
                        (ws / "target.py").write_text((ws / "target.py").read_text(encoding="utf-8") + "# p2\n", encoding="utf-8")
                        return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }

                return _turn()

        _exec_workflow({"task_id": tid, "p2_fix_all": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, P2ExcerptAgent)
        assert "待修复 P2 问题源码摘录（0-Token 预注入 ±40 行" in prompts_seen[0]
        assert "  50 | val_50 = 50" in prompts_seen[0] and "严禁对已预注入文件执行无界整文件 `read_file`" in prompts_seen[0]
        assert "待修复阻断问题源码摘录（0-Token 预注入 ±40 行" in wf_src

    # 17g: p2_single_turn_max_bytes=30000 + prod incremental <= 18000 routing (big test patch stays combined!)
    prev_p = "### Unstaged Diff (-U6)\ndiff --git a/app.py b/app.py\n+a = 1\n"
    big_test_body = "\n".join(f"+assert {i} == {i}" for i in range(2500))  # > 38KB
    curr_p = prev_p + "diff --git a/tests/test_big.py b/tests/test_big.py\n" + big_test_body + "\n"
    assert ns["_compute_prod_incremental_bytes"](prev_p, curr_p) == 0
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s17-p2-bigtest"
        tdir = _setup_s17_repo(ws, tid, full_cmds=["python3 -c 'print(1)'"], status="APPROVED", p2_items=["app.py:1 — 补单测"])
        (tdir / "diffs").mkdir(parents=True, exist_ok=True)
        (tdir / "diffs" / "r1.patch").write_text("### Unstaged Diff (-U6)\ndiff --git a/app.py b/app.py\n+x = 1\n", encoding="utf-8")
        (ws / "tests").mkdir(exist_ok=True)
        (ws / "tests" / "test_big.py").write_text("assert True\n", encoding="utf-8")
        subprocess.run(["git", "add", "tests/test_big.py"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-m", "add baseline test"], cwd=str(ws), check=True, capture_output=True)
        # Re-read baseline HEAD after committing baseline test file
        st_bt_init = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        st_bt_init["git_baseline"]["base_head"] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        (tdir / "state.json").write_text(json.dumps(st_bt_init, ensure_ascii=False), encoding="utf-8")

        class BigTestP2Agent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("x = 2\n", encoding="utf-8")
                        (ws / "tests" / "test_big.py").write_text("\n".join(f"assert {i} == {i}" for i in range(2600)) + "\n", encoding="utf-8")
                        return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }

                return _turn()

        _, logs_bt = _exec_workflow({"task_id": tid, "p2_fix_all": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, BigTestP2Agent)
        routing_lines = [l for l in logs_bt if "[Review Routing]" in l]
        assert any("mode=single-session-single-turn-combined" in l and "p2_single_turn_prod_max_bytes=18000" in l for l in routing_lines), routing_lines

    # 17h: _collect_standards_excerpt low-budget per-file quota preserves security.md & folds biz doc without TOC
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        (ws / ".claude" / "rules").mkdir(parents=True)
        (ws / "knowledge" / "business").mkdir(parents=True)
        (ws / "AGENTS.md").write_text(
            "# Big Entry\nSee `.claude/rules/security.md` and `knowledge/business/domain.md`.\n" + ("A" * 5200) + "\n## Tail\nend\n",
            encoding="utf-8",
        )
        (ws / ".claude" / "rules" / "security.md").write_text("# Security\nCRITICAL_SEC_RULE_123\n", encoding="utf-8")
        (ws / "knowledge" / "business" / "domain.md").write_text("# Domain\n## Sub1\nbody\n## Sub2\nbody\n", encoding="utf-8")
        _, low_ex = ns["_collect_standards_excerpt"](ws, max_total_chars=4000)
        assert "CRITICAL_SEC_RULE_123" in low_ex, "Giant AGENTS.md must NOT crowd out security.md under low budget"
        assert "业务/领域知识文档，按需定向 `read_file`" in low_ex
        assert "章节索引:" not in low_ex and "剩余章节索引:" not in low_ex, low_ex
        _, hi_ex = ns["_collect_standards_excerpt"](ws, max_total_chars=18000)
        assert "CRITICAL_SEC_RULE_123" in hi_ex

    # 17i: Docs sync & plugin.json version untouched (2.1.4)
    proto_md = (PLUGIN_ROOT / "rules" / "handoff-protocol.md").read_text(encoding="utf-8")
    agy_skill = _read_main_skill_bundle_text()
    docs_text = _read_user_docs_text()
    for label, txt in (
        ("rules/handoff-protocol.md", proto_md),
        ("SKILL bundle", agy_skill),
        ("README+docs", docs_text),
    ):
        assert "135000" in txt and "30000" in txt and "18000" in txt, label
    assert "failed_verify_cmd_sigs" in proto_md and "failed_verify_cmd_sigs" in agy_skill
    assert re.match(r"^\d+\.\d+\.\d+", json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"])


def run_workflow_v216_routing_obs_p2_opt_tests() -> None:
    """Scenario 18: 4 P0/P1 cost & observability opts (R1 prod routing, Tier S R1 combined, B2/Phase 6 docs, obs metrics & P2 Work downgrade)."""
    import os

    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_v216_s18", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    wf_tree = ast.parse(wf_src, filename="agy_pdd_workflow.py", type_comments=False)
    ns: dict = {
        "re": re,
        "os": os,
        "json": json,
        "Path": Path,
    }
    wanted = {
        "TIER_MODEL_MATRIX",
        "TEST_PATH_RE",
        "DOC_PATH_EXTENSIONS",
        "_is_test_path",
        "_is_doc_path",
        "_is_prod_code_path",
        "_extract_prod_patch_text",
        "_build_commit_message_fallback",
        "_summarize_diff_stat",
        "_format_change_overview",
        "_resolve_antigravity_app_data_dir",
        "_calc_eff_in",
        "_read_transcript_planner_stats",
        "_read_transcript_call_stats",
        "_collect_session_ids",
        "_format_usage_metrics",
        "_format_by_model_summary",
        "_extract_model_overrides",
    }
    for node in wf_tree.body:
        name = None
        if isinstance(node, ast.FunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        if name in wanted:
            seg = ast.get_source_segment(wf_src, node)
            assert seg, f"Unable to extract {name}"
            exec(compile(seg, "agy_pdd_workflow.py", "exec"), ns)

    def _setup_s18_repo(
        ws: Path,
        tid: str,
        tier: str = "M",
        profile: str = "balanced",
        status: str = "READY_FOR_IMPL",
        p2_items: list[str] | None = None,
        extra_files: dict[str, str] | None = None,
    ) -> Path:
        _init_temp_git_repo(ws)
        for rel, content in (extra_files or {}).items():
            fp = ws / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        if extra_files:
            subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "add s18 baseline files"], cwd=str(ws), check=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        models = dict(ns["TIER_MODEL_MATRIX"][profile][tier])
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "s18 test",
                "requirement": "验证 4 项 P0/P1 成本与观测优化",
                "tier": tier,
                "profile": profile,
                "status": status,
                "model_display_names": models,
                "models": models,
                "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": ["pre_dirty.txt"]},
                "plan_contract": {
                    "planned_files": ["app.py", *(extra_files or {}).keys()],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": ["python3 -c 'print(1)'"],
                    "ac_ids": ["AC-1"],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
                "last_review": (
                    {"round": 1, "verdict": "APPROVED", "p0_count": 0, "p1_count": 0, "p2_count": len(p2_items or []), "p2_issues": list(p2_items or [])}
                    if status == "APPROVED"
                    else None
                ),
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: ok.\n", encoding="utf-8")
        return tdir

    # 18a (AC-1): _is_doc_path / _is_prod_code_path / _extract_prod_patch_text(exclude_docs) / commit fallback
    for doc_p in ("README.md", "docs/a.markdown", "guide.mdx", "notes.txt", "spec.rst", "doc.adoc", "doc.asciidoc"):
        assert ns["_is_doc_path"](doc_p), doc_p
        assert not ns["_is_prod_code_path"](doc_p), doc_p
        assert mcp_mod._is_doc_path(doc_p), doc_p
    assert ns["_is_prod_code_path"]("src/service.py")
    assert not ns["_is_prod_code_path"]("tests/test_service.py")
    assert ns["_build_commit_message_fallback"]("更新说明", ["docs/a.mdx", "notes.adoc"], "t1")["commit_type"] == "docs"
    assert mcp_mod._build_commit_message_fallback("更新说明", ["docs/a.mdx", "notes.adoc"], "t1")["commit_type"] == "docs"

    sample_patch = "\n".join([
        "### Unstaged Diff (-U6)",
        "diff --git a/src/app.py b/src/app.py",
        "+print('prod')",
        "diff --git a/docs/readme.md b/docs/readme.md",
        "+doc line",
        "diff --git a/tests/test_app.py b/tests/test_app.py",
        "+test line",
    ])
    kept_default = ns["_extract_prod_patch_text"](sample_patch)
    kept_no_docs = ns["_extract_prod_patch_text"](sample_patch, exclude_docs=True)
    assert "docs/readme.md" in kept_default and "tests/test_app.py" not in kept_default
    assert "src/app.py" in kept_no_docs and "docs/readme.md" not in kept_no_docs and "tests/test_app.py" not in kept_no_docs

    # 18a E2E Case 1: 3 prod + 2 test + 2 doc (7 files >= 6, total patch ~26KB >= 20KB, prod patch < 20KB) -> stays single-session-two-turn
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s18-prod-filter"
        extras = {
            "p0.py": "# p0\n",
            "p1.py": "# p1\n",
            "p2.py": "# p2\n",
            "tests/test_a.py": "# ta\n",
            "tests/test_b.py": "# tb\n",
            "docs/guide.md": "# doc\n",
            "docs/notes.txt": "# notes\n",
        }
        tdir = _setup_s18_repo(ws, tid, tier="M", extra_files=extras)
        for p in ("p0.py", "p1.py", "p2.py"):
            (ws / p).write_text(f"VAL = '{'x' * 1800}'\n", encoding="utf-8")
        for t in ("tests/test_a.py", "tests/test_b.py"):
            (ws / t).write_text(f"TEST_PAD = '{'t' * 5200}'\n", encoding="utf-8")
        for d in ("docs/guide.md", "docs/notes.txt"):
            (ws / d).write_text(f"# {'d' * 5200}\n", encoding="utf-8")

        class SevenMixedAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    axis = "standards" if "Standards" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_7 = _exec_workflow({"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, SevenMixedAgent)
        st_7 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert any("mode=single-session-two-turn" in l and "files=7 (min_files=10)" in l and "prod_files=3" in l for l in logs_7), logs_7
        assert st_7["metrics"]["review_routing"]["mode"] == "single-session-two-turn"
        assert st_7["metrics"]["review_routing"]["total_files"] == 7
        assert st_7["metrics"]["review_routing"]["prod_files"] == 3
        assert st_7["metrics"]["review_routing"]["prod_patch_bytes"] < 35_000

    # 18a E2E Case 2: 10 prod files + prod_patch_bytes >= 35KB -> dual-session-parallel
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s18-prod-dual"
        extras = {f"m{i}.py": "# init\n" for i in range(10)}
        tdir = _setup_s18_repo(ws, tid, tier="M", extra_files=extras)
        for i in range(10):
            (ws / f"m{i}.py").write_text(f"DATA_{i} = [\n" + ("    'prod_dual_routing_pad',\n" * 130) + "]\n", encoding="utf-8")

        class SixProdAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    axis = "standards" if "Standards Reviewer" in self.role else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_6 = _exec_workflow({"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, SixProdAgent)
        st_6 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert any("mode=dual-session-parallel" in l and "prod_files=10" in l for l in logs_6), logs_6
        assert st_6["metrics"]["review_routing"]["prod_files"] == 10
        assert st_6["metrics"]["review_routing"]["prod_patch_bytes"] >= 35_000

    # 18b (AC-2): Tier S R1 single-turn combined + R2 transition + boundaries
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s18-tier-s-comb"
        tdir = _setup_s18_repo(ws, tid, tier="S")
        (ws / "app.py").write_text("x = 123\n", encoding="utf-8")
        rev_calls = [0]

        class TierSCombAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.conversation_id = f"s18-comb-{'w' if 'Work' in role else 'r'}"

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        if "Fix" in prompt or "打回" in prompt or "P1" in prompt:
                            (ws / "app.py").write_text("x = 456\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "fixed", "summary": "fixed"}
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    rev_calls[0] += 1
                    if rev_calls[0] == 1:
                        assert isinstance(schema, dict) and "standards" in (schema.get("required") or [])
                        return {
                            "standards": {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": [{"location": "app.py:1", "title": "need fix", "evidence": "ev", "fix_criteria": "fc"}], "p2_issues": [], "markdown_report": "r1", "summary": "r1"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    axis = "standards" if "Standards" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_sc = _exec_workflow({"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, TierSCombAgent)
        st_sc = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert any("mode=single-session-single-turn-combined" in l for l in logs_sc), logs_sc
        assert any("transition single-session-single-turn-combined -> single-session-two-turn" in l for l in logs_sc), logs_sc
        assert st_sc["status"] == "APPROVED" and st_sc["metrics"]["review_reboots"] == 0

    for case_name, tier_val, n_prod, extra_args, expect_mode in (
        ("disabled", "S", 1, {"r1_single_turn_max_bytes": 0}, "single-session-two-turn"),
        ("gt_3_prod", "S", 4, {}, "single-session-two-turn"),
        ("force_dual", "S", 1, {"force_dual_session_review": True}, "dual-session-parallel"),
        ("tier_m_disabled", "M", 1, {"r1_tier_m_single_turn_max_prod_bytes": 0}, "single-session-two-turn"),
    ):
        with tempfile.TemporaryDirectory() as ws_tmp:
            ws = Path(ws_tmp)
            tid = f"20261224-s18-b-{case_name}"
            extras = {f"u{i}.py": "# u\n" for i in range(n_prod)}
            _setup_s18_repo(ws, tid, tier=tier_val, extra_files=extras)
            for i in range(n_prod):
                (ws / f"u{i}.py").write_text(f"V_{i} = {i + 1}\n", encoding="utf-8")

            class BoundaryAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        axis = "standards" if "Standards" in self.role or "Standards" in prompt else "spec"
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                    return _turn()

            _, logs_b = _exec_workflow({"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False, **extra_args}, ws, BoundaryAgent)
            assert any(f"mode={expect_mode}" in l for l in logs_b), (case_name, logs_b)

    # 18c & 18g (AC-3, AC-7): Docs sync & version untouched
    skill_md = (PLUGIN_ROOT / "skills" / "agy-pdd" / "SKILL.md").read_text(encoding="utf-8")
    skill_bundle = _read_main_skill_bundle_text()
    proto_md = (PLUGIN_ROOT / "rules" / "handoff-protocol.md").read_text(encoding="utf-8")
    docs_text = _read_user_docs_text()
    assert "B2 复用硬判定清单" in skill_md and "预计改动文件 `≤ 10` 个" in skill_md and "无需大规模全仓未知探索" in skill_md
    assert "> 150k" in skill_md and "/compact" in skill_md
    assert "AWAITING_P2_DECISION" in skill_md and "禁止再重复执行 `git status` / `git diff` / `git log`" in skill_md
    assert "PUSH_FAILED" in skill_md and "COMMIT_FAILED" in skill_md and "BLOCKED_SECRET_FILE" in skill_md
    for label, txt in (("SKILL bundle", skill_bundle), ("handoff-protocol.md", proto_md), ("README+docs", docs_text)):
        for tok in ("dual_session_min_files_prod_patch_bytes", "r1_single_turn_max_bytes", "r1_single_turn_max_prod_files", "p2_light_work_max_items"):
            assert tok in txt, (label, tok)
    assert re.match(r"^\d+\.\d+\.\d+", json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"])

    # 18d & 18e (AC-4, AC-5): change_summary, transcript calls/cold_start_in/eff_in, fallback calls & closeout_only
    assert ns["_calc_eff_in"](1000, 2500) == 1250
    assert ns["_collect_session_ids"]({"a": "c1", "b": ["c1", "c2", None], "c": ""}) == ["c1", "c2"]
    assert ns["_format_change_overview"]([]) == "0"
    assert ns["_format_change_overview"](["a.py", "b.py"]) == "2[a.py, b.py]"
    assert ns["_format_change_overview"]([f"f{i}.py" for i in range(7)]) == "7[f0.py, f1.py, f2.py, f3.py, f4.py, +2 more]"

    with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as app_tmp:
        ws, app_dir = Path(ws_tmp), Path(app_tmp)
        tid = "20261224-s18-obs-tx"
        tdir = _setup_s18_repo(ws, tid, tier="M")
        (ws / "app.py").write_text("x = 99\n", encoding="utf-8")
        old_env = os.environ.get("AGY_APP_DATA_DIR")
        os.environ["AGY_APP_DATA_DIR"] = str(app_dir)
        try:
            def _write_tx(cid: str, rows: list[tuple[int, int]]) -> None:
                p = app_dir / "brain" / cid / ".system_generated" / "logs"
                p.mkdir(parents=True, exist_ok=True)
                p_file = p / "transcript.jsonl"
                p_file.write_text(
                    "\n".join(json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": i, "cache_read_tokens": c}) for i, c in rows) + "\n",
                    encoding="utf-8",
                )

            _write_tx("tx-w1", [(3000, 0), (1000, 4000)])
            _write_tx("tx-r1", [(2500, 0), (500, 3000)])
            usage_map = {"tx-w1": (4000, 4000, 200), "tx-r1": (3000, 3000, 150)}

            class ObsTxAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.conversation_id = "tx-w1" if "Work" in role else "tx-r1"

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "done"}
                        axis = "standards" if "Standards" in prompt else "spec"
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                    return _turn()

            def _fake_tok(handle=None):
                if handle is None:
                    return {"input_tokens": 7000, "cache_read_tokens": 7000, "output_tokens": 350, "total_tokens": 14350}
                i, c, o = usage_map.get(getattr(handle, "conversation_id", ""), (0, 0, 0))
                return {"input_tokens": i, "cache_read_tokens": c, "output_tokens": o, "total_tokens": i + c + o}

            _, logs_tx = _exec_workflow({"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, ObsTxAgent, fake_tokens_used=_fake_tok)
            st_tx = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            fin_tx = [l for l in logs_tx if l.startswith("FINAL_SUMMARY:")][0]
            assert st_tx["metrics"]["calls"] == 4 and st_tx["metrics"]["calls_source"] == "transcript"
            assert st_tx["metrics"]["cold_start_in"] == 5500
            assert st_tx["metrics"]["eff_in"] == 7700
            assert all("eff_in" in b for b in st_tx["metrics"]["by_model"].values())
            assert st_tx["last_impl"]["branch"] and st_tx["last_impl"]["diff_stat_summary"]
            assert st_tx["metrics"]["change_summary"]["changed_files"] == ["app.py"]
            assert "branch=" in fin_tx and "changed_files=1[app.py]" in fin_tx
            assert "tokens(new_in=7000, cache=7000 [50.0%], out=350), by_model(" in fin_tx
            assert ", obs(calls=4, cold_start_in=5500, eff_in=7700)" in fin_tx

            # Closeout-only reuses persisted branch & changed_files from last_impl
            st_tx["status"] = "APPROVED"
            st_tx["last_review"] = {"round": 1, "verdict": "APPROVED", "p0_count": 0, "p1_count": 0, "p2_count": 0, "p2_issues": [], "review_path": ""}
            (tdir / "state.json").write_text(json.dumps(st_tx, ensure_ascii=False), encoding="utf-8")
            _, logs_co = _exec_workflow({"task_id": tid, "closeout_only": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, ObsTxAgent, fake_tokens_used=_fake_tok)
            fin_co = [l for l in logs_co if l.startswith("FINAL_SUMMARY:")][0]
            assert f"branch={st_tx['last_impl']['branch']}" in fin_co and "changed_files=1[app.py]" in fin_co

            # Closeout-only without last_impl falls back to closeout_result metadata from diff_bundle_c
            expected_branch = st_tx["last_impl"]["branch"]
            st_no_impl = dict(st_tx)
            st_no_impl.pop("last_impl", None)
            (tdir / "state.json").write_text(json.dumps(st_no_impl, ensure_ascii=False), encoding="utf-8")
            _, logs_co2 = _exec_workflow({"task_id": tid, "closeout_only": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, ObsTxAgent, fake_tokens_used=_fake_tok)
            st_co2 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            fin_co2 = [l for l in logs_co2 if l.startswith("FINAL_SUMMARY:")][0]
            assert st_co2["closeout"]["branch"] == expected_branch and st_co2["closeout"]["changed_files"] == ["app.py"] and st_co2["closeout"]["diff_stat_summary"]
            assert f"branch={expected_branch}" in fin_co2 and "changed_files=1[app.py]" in fin_co2
            assert st_co2["metrics"]["change_summary"]["changed_files"] == ["app.py"] and st_co2["metrics"]["change_summary"]["diff_stat_summary"]
        finally:
            if old_env is None:
                os.environ.pop("AGY_APP_DATA_DIR", None)
            else:
                os.environ["AGY_APP_DATA_DIR"] = old_env

    # 18e fallback (no transcript.jsonl -> calls_source="fallback")
    with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as app_tmp:
        ws, app_dir = Path(ws_tmp), Path(app_tmp)
        tid = "20261224-s18-obs-fb"
        tdir = _setup_s18_repo(ws, tid, tier="M")
        old_env = os.environ.get("AGY_APP_DATA_DIR")
        os.environ["AGY_APP_DATA_DIR"] = str(app_dir)
        try:
            class ObsFbAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.conversation_id = "missing-w" if "Work" in role else "missing-r"

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "done"}
                        axis = "standards" if "Standards" in prompt else "spec"
                        return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                    return _turn()

            _exec_workflow({"task_id": tid, "skip_plan": True, "r1_tier_m_single_turn_max_prod_bytes": 0, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, ObsFbAgent)
            st_fb = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert st_fb["metrics"]["calls_source"] == "fallback" and st_fb["metrics"]["calls"] == 3 and st_fb["metrics"]["cold_start_in"] == 0
        finally:
            if old_env is None:
                os.environ.pop("AGY_APP_DATA_DIR", None)
            else:
                os.environ["AGY_APP_DATA_DIR"] = old_env

    # 18f (AC-6): Lightweight P2 Work Agent auto-downgrade & guards
    for cname, p2_list, prof, extra_args, expect_down, expect_model in (
        ("downgrade_2", ["app.py:1 — a", "app.py:2 — b"], "balanced", {}, True, "Gemini Helium (Medium)"),
        ("skip_3", ["app.py:1 — a", "app.py:2 — b", "app.py:3 — c"], "balanced", {"p2_light_work_localized_max_items": 0}, False, "Gemini Helium (High)"),
        ("skip_disabled", ["app.py:1 — a"], "balanced", {"p2_light_work_max_items": 0}, False, "Gemini Helium (High)"),
        ("skip_quality", ["app.py:1 — a"], "quality", {}, False, "Gemini Helium (High)"),
        ("skip_override", ["app.py:1 — a"], "balanced", {"implementer_model": "Gemini Helium (High)"}, False, "Gemini Helium (High)"),
    ):
        with tempfile.TemporaryDirectory() as ws_tmp:
            ws = Path(ws_tmp)
            tid = f"20261224-s18-p2d-{cname}"
            tdir = _setup_s18_repo(ws, tid, tier="M", profile=prof, status="APPROVED", p2_items=p2_list)
            seen_work_models: list[str] = []

            class P2DownAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    if "Work Agent" in role:
                        seen_work_models.append(str(model))

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text(f"# {cname}\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }

                    return _turn()

            _exec_workflow({"task_id": tid, "p2_fix_all": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False, **extra_args}, ws, P2DownAgent)
            st_p2 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert st_p2["p2_work_downgraded"] is expect_down, (cname, st_p2.get("p2_work_downgraded"))
            assert seen_work_models == [expect_model], (cname, seen_work_models)


def run_workflow_v217_prod_patch_tier_m_and_contract_tests() -> None:
    """Scenario 19: P0 prod-patch dual routing + raw safety cap, P1 Tier M light-prod R1 single-turn combined & MCP save_plan_handoff contract hints."""
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_v217_s19", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    def _setup_s19_repo(
        ws: Path,
        tid: str,
        tier: str = "M",
        profile: str = "balanced",
        extra_files: dict[str, str] | None = None,
    ) -> Path:
        _init_temp_git_repo(ws)
        for rel, content in (extra_files or {}).items():
            fp = ws / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        if extra_files:
            subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "add s19 baseline files"], cwd=str(ws), check=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        models = dict(mcp_mod.TIER_MODEL_MATRIX[profile][tier])
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "s19 test",
                "requirement": "验证 P0 生产补丁双会话分流、Tier M R1 单 Turn 合并与契约提示",
                "tier": tier,
                "profile": profile,
                "status": "READY_FOR_IMPL",
                "model_display_names": models,
                "models": models,
                "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": ["pre_dirty.txt"]},
                "plan_contract": {
                    "planned_files": ["app.py", *(extra_files or {}).keys()],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": ["python3 -c 'print(1)'"],
                    "ac_ids": ["AC-1"],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
                "last_review": None,
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: ok.\n", encoding="utf-8")
        return tdir

    class AdaptiveMockAgent:
        """Handles both single-axis and combined schemas while recording spawned reviewer roles."""
        spawned: list[str] = []

        def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
            self.role = role
            self.__class__.spawned.append(role)

        def __call__(self, prompt, schema=None):
            async def _turn():
                if "Work Agent" in self.role:
                    return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                if isinstance(schema, dict) and "standards" in (schema.get("properties") or {}):
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }
                axis = "standards" if ("Standards Reviewer" in self.role or "Standards" in prompt) else "spec"
                return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

            return _turn()

    # 19a-1 & 19a-2 (P0 + P1): 2 prod (~19KB) + 3 test + 4 doc -> total ~53KB (>35KB, <=80KB)
    # Must NEVER mis-split to dual-session-parallel; with default Tier M light-prod it routes to single-session-single-turn-combined,
    # and with Tier M combined disabled it stays single-session-two-turn.
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s19-53kb-mixed"
        extras = {
            "prod_a.py": "# a\n",
            "prod_b.py": "# b\n",
            "tests/test_a.py": "# ta\n",
            "tests/test_b.py": "# tb\n",
            "tests/test_c.py": "# tc\n",
            "docs/d1.md": "# d1\n",
            "docs/d2.md": "# d2\n",
            "docs/d3.md": "# d3\n",
            "docs/d4.md": "# d4\n",
        }
        tdir = _setup_s19_repo(ws, tid, tier="M", extra_files=extras)
        (ws / "prod_a.py").write_text("A = [\n" + ("    'prod_a_line_padding_19kb',\n" * 290) + "]\n", encoding="utf-8")
        (ws / "prod_b.py").write_text("B = [\n" + ("    'prod_b_line_padding_19kb',\n" * 290) + "]\n", encoding="utf-8")
        for t in ("tests/test_a.py", "tests/test_b.py", "tests/test_c.py"):
            (ws / t).write_text("T = [\n" + ("    'test_case_padding_line_extra',\n" * 240) + "]\n", encoding="utf-8")
        for d in ("docs/d1.md", "docs/d2.md", "docs/d3.md", "docs/d4.md"):
            (ws / d).write_text("# Doc\n" + ("documentation line content\n" * 100), encoding="utf-8")

        AdaptiveMockAgent.spawned = []
        _, logs_comb = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            AdaptiveMockAgent,
        )
        st_comb = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        rr = st_comb["metrics"]["review_routing"]
        assert rr["total_files"] == 9 and rr["prod_files"] == 2, rr
        assert rr["routing_patch_bytes"] > 35_000 and rr["routing_patch_bytes"] < 120_000, rr
        assert rr["prod_patch_bytes"] <= 20_000, rr
        assert rr["mode"] == "single-session-single-turn-combined", (rr, logs_comb)
        assert any("mode=single-session-single-turn-combined" in l and "raw_threshold=120000" in l for l in logs_comb), logs_comb
        assert len([r for r in AdaptiveMockAgent.spawned if "Reviewer" in r]) == 1, AdaptiveMockAgent.spawned

        # Re-run with Tier M combined disabled -> must stay single-session-two-turn (NOT dual-session-parallel!)
        st_comb["status"] = "READY_FOR_IMPL"
        (tdir / "state.json").write_text(json.dumps(st_comb, ensure_ascii=False), encoding="utf-8")
        AdaptiveMockAgent.spawned = []
        _, logs_2t = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "r1_tier_m_single_turn_max_prod_bytes": 0,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            AdaptiveMockAgent,
        )
        assert any("mode=single-session-two-turn" in l for l in logs_2t), logs_2t
        assert len([r for r in AdaptiveMockAgent.spawned if "Reviewer" in r]) == 1, AdaptiveMockAgent.spawned

    # 19a-3 (P0 / L5): prod_patch_bytes > 75KB -> dual-session-parallel; raw_patch > 120KB with prod >= 15KB -> dual-session-parallel
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s19-prod-50kb"
        _setup_s19_repo(ws, tid, tier="M")
        (ws / "app.py").write_text("DATA = [\n" + ("    'prod_over_75kb_line_for_dual_split',\n" * 2000) + "]\n", encoding="utf-8")
        AdaptiveMockAgent.spawned = []
        _, logs_p40 = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            AdaptiveMockAgent,
        )
        assert any("mode=dual-session-parallel" in l and "threshold=75000" in l for l in logs_p40), logs_p40

    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s19-raw-127kb"
        _setup_s19_repo(ws, tid, tier="M", extra_files={"tests/test_huge.py": "# h\n"})
        (ws / "app.py").write_text("P = [\n" + ("    'prod_min_15kb_line_for_raw_cap',\n" * 420) + "]\n", encoding="utf-8")
        (ws / "tests/test_huge.py").write_text("T = [\n" + ("    'huge_test_line_exceeding_120kb_raw_safety_cap_padding',\n" * 2200) + "]\n", encoding="utf-8")
        AdaptiveMockAgent.spawned = []
        _, logs_r85 = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            AdaptiveMockAgent,
        )
        assert any("mode=dual-session-parallel" in l and "raw_threshold=120000" in l for l in logs_r85), logs_r85

    # 19b (P1): Tier M R1 single-turn combined R2 bounce transition + boundary guards
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s19-tierm-r2-trans"
        tdir = _setup_s19_repo(ws, tid, tier="M")
        (ws / "app.py").write_text("val = 1\n", encoding="utf-8")
        rc = [0]

        class TierMBounceAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.conversation_id = f"s19-m-{'w' if 'Work' in role else 'r'}"

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        if "P1" in prompt or "打回" in prompt or "Fix" in prompt:
                            (ws / "app.py").write_text("val = 2\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "fixed", "summary": "fixed"}
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    rc[0] += 1
                    if rc[0] == 1:
                        assert isinstance(schema, dict) and "standards" in (schema.get("properties") or {})
                        return {
                            "standards": {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": [{"location": "app.py:1", "title": "fix val", "evidence": "ev", "fix_criteria": "fc"}], "p2_issues": [], "markdown_report": "r1", "summary": "r1"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    axis = "standards" if "Standards" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs_mb = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            TierMBounceAgent,
        )
        st_mb = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert any("mode=single-session-single-turn-combined" in l for l in logs_mb), logs_mb
        assert any("transition single-session-single-turn-combined -> single-session-two-turn" in l for l in logs_mb), logs_mb
        assert st_mb["status"] == "APPROVED" and st_mb["metrics"]["review_reboots"] == 0

    for cname, prof, n_prod, prod_lines, extra_args, expect_mode in (
        ("quality_guard", "quality", 1, 5, {}, "single-session-two-turn"),
        ("gt_8_prod", "balanced", 9, 5, {}, "single-session-two-turn"),
        ("prod_gt_30kb", "balanced", 1, 960, {}, "single-session-two-turn"),
        ("payload_cap", "balanced", 1, 5, {"r1_tier_m_single_turn_max_payload_tokens": 50}, "single-session-two-turn"),
        ("disabled", "balanced", 1, 5, {"r1_tier_m_single_turn_max_prod_bytes": 0}, "single-session-two-turn"),
    ):
        with tempfile.TemporaryDirectory() as ws_tmp:
            ws = Path(ws_tmp)
            tid = f"20261224-s19-g-{cname}"
            extras = {f"pm{i}.py": "# init\n" for i in range(n_prod)}
            _setup_s19_repo(ws, tid, tier="M", profile=prof, extra_files=extras)
            for i in range(n_prod):
                (ws / f"pm{i}.py").write_text("X = [\n" + ("    'tier_m_boundary_check_line_pad',\n" * prod_lines) + "]\n", encoding="utf-8")
            AdaptiveMockAgent.spawned = []
            _, logs_g = _exec_workflow(
                {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False, **extra_args},
                ws,
                AdaptiveMockAgent,
            )
            assert any(f"mode={expect_mode}" in l for l in logs_g), (cname, logs_g)

    # 19c (P1): MCP save_plan_handoff schema contract hints, init_workflow context_policy & docs sync
    save_plan_tool = next(t for t in mcp_mod.TOOLS if t["name"] == "save_plan_handoff")
    assert "AC-1, AC-2" in save_plan_tool["description"], save_plan_tool["description"]
    assert "new:" in save_plan_tool["description"], save_plan_tool["description"]
    assert "AC-1, AC-2" in save_plan_tool["inputSchema"]["properties"]["content"]["description"]
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        _init_temp_git_repo(ws)
        init_res = mcp_mod.tool_init_workflow({"workspace_path": str(ws), "requirement": "check s19 context_policy"})
        cp = json.loads(Path(init_res["state_path"]).read_text(encoding="utf-8"))["context_policy"]
        assert cp["dual_session_raw_patch_bytes"] == 120000, cp
        assert cp["dual_session_raw_min_prod_patch_bytes"] == 15000, cp
        assert cp["cache_ttl_tiered"] is True, cp
        assert cp["r1_tier_m_single_turn_max_prod_files"] == 8, cp
        assert cp["r1_tier_m_single_turn_max_prod_bytes"] == 30000, cp
        assert cp["r1_tier_m_single_turn_max_payload_tokens"] == 28000, cp
        assert cp["r2_warm_single_turn_max_prod_bytes"] == 15000, cp

    skill_md = (PLUGIN_ROOT / "skills" / "agy-pdd" / "SKILL.md").read_text(encoding="utf-8")
    skill_bundle = _read_main_skill_bundle_text()
    proto_md = (PLUGIN_ROOT / "rules" / "handoff-protocol.md").read_text(encoding="utf-8")
    docs_text = _read_user_docs_text()
    assert "命中 B2 复用时" in skill_md and "≤ 1 轮" in skill_md and "AC-1, AC-2" in skill_md
    for label, txt in (("SKILL bundle", skill_bundle), ("handoff-protocol.md", proto_md), ("README+docs", docs_text)):
        for tok in ("dual_session_raw_patch_bytes", "r1_tier_m_single_turn_max_prod_bytes", "r1_tier_m_single_turn_max_payload_tokens", "p2_light_work_localized_max_items"):
            assert tok in txt, (label, tok)
    assert cp["p2_light_work_localized_max_items"] == 4, cp

    # 19d (P2): Localized <=4 P2 Work downgrade + guards & Reviewer concise output guard
    wf_src_s19 = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    rev_md_s19 = (PLUGIN_ROOT / "agents" / "planner-reviewer.md").read_text(encoding="utf-8")
    assert "高信噪比输出收敛" in wf_src_s19 and "严禁逐文件/逐行复述已通过代码" in wf_src_s19
    assert "高信噪比输出收敛" in rev_md_s19 and "严禁逐文件复述已通过代码" in rev_md_s19
    assert "Tier {tier} 轻载荷首轮单 Turn 双轴合并评审" in wf_src_s19

    for cname, p2_list, prof, extra_args, expect_down, expect_reason, expect_model in (
        (
            "localized_4_mixed",
            [
                "[Standards] skills/example-logs/SKILL.md:87 — 改用双反引号包裹内联代码",
                "[Standards] skills/ops-mcp/scripts/ops_mcp.py:884-888 — 清理未使用集合赋值",
                "[Standards] skills/ops-mcp/scripts/ops_mcp.py:817 — 先经 redact_string 脱敏后再分类",
                "[Standards] skills/release-agent/references/platform-layout.md:62-67 — 补充 else 兜底输出",
            ],
            "balanced",
            {},
            True,
            "localized",
            "Gemini Helium (Medium)",
        ),
        (
            "skip_heavy_keyword",
            [
                "app.py:10 — 命名优化",
                "app.py:20 — 注释补充",
                "app.py:30 — 建议重构并发锁状态机",
            ],
            "balanced",
            {},
            False,
            "",
            "Gemini Helium (High)",
        ),
        (
            "skip_wide_span",
            [
                "app.py:10 — 命名优化",
                "app.py:20 — 注释补充",
                "app.py:100-160 — 整段大范围调整",
            ],
            "balanced",
            {},
            False,
            "",
            "Gemini Helium (High)",
        ),
        (
            "skip_missing_loc",
            [
                "app.py:10 — 命名优化",
                "app.py:20 — 注释补充",
                "全局日志格式建议统一调整",
            ],
            "balanced",
            {},
            False,
            "",
            "Gemini Helium (High)",
        ),
        (
            "skip_4_prod_files",
            [
                "a.py:1 — a",
                "b.py:2 — b",
                "c.py:3 — c",
                "d.py:4 — d",
            ],
            "balanced",
            {},
            False,
            "",
            "Gemini Helium (High)",
        ),
        (
            "skip_5_items",
            [
                "app.py:1 — a",
                "app.py:2 — b",
                "app.py:3 — c",
                "app.py:4 — d",
                "app.py:5 — e",
            ],
            "balanced",
            {},
            False,
            "",
            "Gemini Helium (High)",
        ),
        (
            "skip_master_disable",
            [
                "app.py:1 — a",
                "app.py:2 — b",
                "app.py:3 — c",
            ],
            "balanced",
            {"p2_light_work_max_items": 0},
            False,
            "",
            "Gemini Helium (High)",
        ),
    ):
        with tempfile.TemporaryDirectory() as ws_tmp:
            ws = Path(ws_tmp)
            tid = f"20261224-s19-p2loc-{cname}"
            tdir = _setup_s19_repo(ws, tid, tier="M", profile=prof)
            st0 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            st0["status"] = "APPROVED"
            st0["last_review"] = {
                "round": 1,
                "verdict": "APPROVED",
                "p0_count": 0,
                "p1_count": 0,
                "p2_count": len(p2_list),
                "p2_issues": list(p2_list),
            }
            (tdir / "state.json").write_text(json.dumps(st0, ensure_ascii=False), encoding="utf-8")
            seen_models: list[str] = []
            seen_rev_prompts: list[str] = []

            class P2LocAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    if "Work Agent" in role:
                        seen_models.append(str(model))

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text(f"# {cname}\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        seen_rev_prompts.append(prompt)
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }

                    return _turn()

            _exec_workflow(
                {"task_id": tid, "p2_fix_all": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False, **extra_args},
                ws,
                P2LocAgent,
            )
            st_after = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert st_after["p2_work_downgraded"] is expect_down, (cname, st_after.get("p2_work_downgraded"))
            assert st_after.get("p2_work_downgrade_reason") == expect_reason, (cname, st_after.get("p2_work_downgrade_reason"))
            assert seen_models == [expect_model], (cname, seen_models)
            assert any("高信噪比输出收敛" in p for p in seen_rev_prompts), cname


def run_workflow_v218_cache_routing_dedup_secret_tests() -> None:
    """Scenario 20: AC-1~AC-7 covering turn_t0 tiered TTL, Tier M 45KB/120KB/15KB routing + reviewer read guard,
    cross-round P2 line-shift dedup, and per-file secret scanning with test fixture downgrade."""
    workflow_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = workflow_path.read_text(encoding="utf-8")
    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    ns: dict = {
        "log": lambda *a: None,
        "agent": None,
        "tokens_used": lambda _h: {},
    }
    exec(compile(prefix_src, str(workflow_path), "exec"), ns)

    ManagedSession = ns["ManagedSession"]
    _scan_diff_for_secrets = ns["_scan_diff_for_secrets"]
    _run_local_quality_gate = ns["_run_local_quality_gate"]
    _deterministic_gatekeeper_merge = ns["_deterministic_gatekeeper_merge"]
    _dedup_p2_line_shifted = ns["_dedup_p2_line_shifted"]

    # 20a (AC-1 & AC-2 / L5): ManagedSession idle TTL + tiered TTL (600/540/480 @ 100K/150K) + overrides + fallback refresh
    sess = ManagedSession("Work Agent", "self", "Gemini Helium (High)", ttl_seconds=600, watermark_tokens=140_000)
    sess.handle = object()
    assert sess.effective_ttl_seconds(99_999) == 600
    assert sess.effective_ttl_seconds(100_000) == 540
    assert sess.effective_ttl_seconds(149_999) == 540
    assert sess.effective_ttl_seconds(150_000) == 480
    sess_low = ManagedSession("W", "self", "Gemini Helium (High)", ttl_seconds=40, watermark_tokens=140_000)
    assert sess_low.effective_ttl_seconds(10_000) == 40
    assert sess_low.effective_ttl_seconds(150_000) == 40
    sess_flat = ManagedSession("W", "self", "Gemini Helium (High)", ttl_seconds=600, watermark_tokens=140_000, ttl_tiered=False)
    assert sess_flat.effective_ttl_seconds(150_000) == 600
    sess_custom = ManagedSession(
        "W", "self", "Gemini Helium (High)", ttl_seconds=600, watermark_tokens=140_000,
        ttl_context_tiers=((50_000, 180), (None, 75)),
    )
    assert sess_custom.effective_ttl_seconds(49_999) == 180
    assert sess_custom.effective_ttl_seconds(50_000) == 75

    # Previous turn took 500s, idle only 62s -> prefix_age=562s >= 540s, BUT idle=62s < eff_ttl=540s -> warm_reuse!
    sess.est_tokens = 120_000
    sess.last_turn_start_ts = 100.0
    sess.last_active_ts = 600.0
    ok_long_turn, reason_long = sess.can_warm_reuse(662.0, 1_000)
    assert ok_long_turn is True and reason_long.startswith("warm_reuse("), reason_long
    assert "idle=62s" in reason_long and "prefix_age=562s" in reason_long and "eff_ttl=540s" in reason_long, reason_long

    # Idle reaches eff_ttl=540s -> triggers ttl_expired
    sess.last_turn_start_ts = 100.0
    sess.last_active_ts = 122.0
    ok_exp, reason_exp = sess.can_warm_reuse(662.0, 1_000)
    assert ok_exp is False and reason_exp.startswith("ttl_expired("), reason_exp
    assert "idle=540s>=540s" in reason_exp and "prefix_age=562s" in reason_exp and "eff_ttl=540s" in reason_exp, reason_exp

    # Smooth fallback to idle when last_turn_start_ts == 0.0
    sess.last_turn_start_ts = 0.0
    sess.last_active_ts = 195.0
    sess.est_tokens = 120_000
    ok_fb, reason_fb = sess.can_warm_reuse(200.0, 1_000)
    assert ok_fb is True and "idle=5s" in reason_fb and "prefix_age=5s" in reason_fb and "eff_ttl=540s" in reason_fb, reason_fb

    # Verify run_turn records turn_t0 before handle() and refreshes turn_t0 on fallback retry
    fake_clock = [10.0]
    orig_mono = ns["time"].monotonic
    ns["time"].monotonic = lambda: fake_clock[0]
    try:
        class _ClockAgent:
            def __init__(self, role="", type_name="self", workspace="inherit", model=None):
                self.model = model
                self.conversation_id = f"c-{model}"

            def __call__(self, prompt, schema=None):
                async def _go():
                    if self.model == "Gemini Neon (High)":
                        fake_clock[0] = 25.0
                        raise RuntimeError("unsupported model entitlement")
                    fake_clock[0] = 60.0
                    return {"ok": True}
                return _go()

        ns["agent"] = _ClockAgent
        ns["_resolve_model_fallback"] = lambda m: "Gemini Neon (Medium)" if m == "Gemini Neon (High)" else None
        s_fb = ManagedSession("R", "self", "Gemini Neon (High)", ttl_seconds=270, watermark_tokens=140_000)
        asyncio.run(s_fb.run_turn("w", "c", {"type": "object"}, "T1"))
        assert s_fb.last_turn_start_ts == 25.0 and s_fb.last_active_ts == 60.0, (s_fb.last_turn_start_ts, s_fb.last_active_ts)
    finally:
        ns["time"].monotonic = orig_mono

    # 20b (AC-3 & AC-4): Tier M Batch 3 (~41KB prod / ~82KB total) -> single-session-two-turn;
    # test-heavy >120KB with <15KB prod -> single-session-two-turn; raw_min_prod=0 forces dual split;
    # reviewer prompt includes strict no-unbounded-read-file guard for inlined diff.
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_v218_s20", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    def _setup_s20_repo(ws: Path, tid: str, extra_files: dict[str, str] | None = None) -> Path:
        _init_temp_git_repo(ws)
        for rel, content in (extra_files or {}).items():
            fp = ws / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        if extra_files:
            subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "add s20 baseline"], cwd=str(ws), check=True)
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        models = dict(mcp_mod.TIER_MODEL_MATRIX["balanced"]["M"])
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "s20 test",
                "requirement": "verify v218 cache, routing, dedup, secret exemptions",
                "tier": "M",
                "profile": "balanced",
                "status": "READY_FOR_IMPL",
                "model_display_names": models,
                "models": models,
                "git_baseline": {"is_git_repo": True, "base_head": base_head, "branch": branch, "initial_dirty_files": ["pre_dirty.txt"]},
                "plan_contract": {
                    "planned_files": ["app.py", *(extra_files or {}).keys()],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": ["python3 -c 'print(1)'"],
                    "ac_ids": ["AC-1"],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
                "last_review": None,
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: ok.\n", encoding="utf-8")
        return tdir

    rev_prompts_s20: list[str] = []

    class _S20MockAgent:
        def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
            self.role = role

        def __call__(self, prompt, schema=None):
            async def _turn():
                if "Work Agent" in self.role:
                    return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                rev_prompts_s20.append(prompt)
                if isinstance(schema, dict) and "standards" in (schema.get("properties") or {}):
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }
                axis = "standards" if ("Standards Reviewer" in self.role or "Standards" in prompt) else "spec"
                return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
            return _turn()

    # Batch 3 style: ~41KB prod + ~41KB test = ~82KB total -> single-session-two-turn
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s20-batch3"
        tdir = _setup_s20_repo(ws, tid, extra_files={"tests/test_b3.py": "# b3\n"})
        (ws / "app.py").write_text("P = [\n" + ("    'batch3_prod_line_41kb_padding_val',\n" * 1020) + "]\n", encoding="utf-8")
        (ws / "tests/test_b3.py").write_text("T = [\n" + ("    'batch3_test_line_41kb_padding_val',\n" * 1020) + "]\n", encoding="utf-8")
        rev_prompts_s20.clear()
        _, logs_b3 = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            _S20MockAgent,
        )
        rr_b3 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))["metrics"]["review_routing"]
        assert 35_000 < rr_b3["prod_patch_bytes"] <= 45_000, rr_b3
        assert 75_000 < rr_b3["routing_patch_bytes"] <= 120_000, rr_b3
        assert rr_b3["mode"] == "single-session-two-turn", (rr_b3, logs_b3)
        assert any("raw_min_prod=15000" in l for l in logs_b3), logs_b3
        assert any("严禁执行无界整文件" in p for p in rev_prompts_s20), rev_prompts_s20

    # Pure test-heavy >120KB with <15KB prod -> stays NOT dual-session-parallel!
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s20-test-heavy"
        tdir = _setup_s20_repo(ws, tid, extra_files={"tests/test_big.py": "# big\n"})
        (ws / "app.py").write_text("val = 42\n", encoding="utf-8")
        (ws / "tests/test_big.py").write_text("T = [\n" + ("    'test_only_over_120kb_no_dual_split_padding_check',\n" * 2300) + "]\n", encoding="utf-8")
        _, logs_th = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            _S20MockAgent,
        )
        rr_th = json.loads((tdir / "state.json").read_text(encoding="utf-8"))["metrics"]["review_routing"]
        assert rr_th["routing_patch_bytes"] > 120_000 and rr_th["prod_patch_bytes"] < 15_000, rr_th
        assert rr_th["mode"] != "dual-session-parallel", (rr_th, logs_th)

        # Explicitly setting raw_min_prod=0 restores unconditional raw cap
        st_th = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        st_th["status"] = "READY_FOR_IMPL"
        (tdir / "state.json").write_text(json.dumps(st_th, ensure_ascii=False), encoding="utf-8")
        _, logs_th0 = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "dual_session_raw_min_prod_patch_bytes": 0,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            _S20MockAgent,
        )
        assert any("mode=dual-session-parallel" in l and "raw_min_prod=0" in l for l in logs_th0), logs_th0

    # 20c (AC-5): Cross-round P2 line-shift dedup in _deterministic_gatekeeper_merge
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261224-s20-p2-dedup"
        (ws / ".handoff" / tid).mkdir(parents=True, exist_ok=True)
        st_dd = {
            "blocking_policy": "P0+P1",
            "artifacts": {"reviews": []},
            "last_review": {
                "p2_issues": [
                    "[Standards] `src/auth.py:306-309` — 建议提取常量避免重复魔法值",
                    "[Standards] `src/auth.py:320` — 建议为 `parse_token` 补充空字符串边界校验说明",
                    "[Standards+Spec] `src/auth.py:400` — 建议统一错误日志前缀",
                    "[Standards] `src/auth.py:500` — 建议缩短临时变量命名",
                ],
            },
        }
        std_res = {
            "p0_issues": [],
            "p1_issues": [],
            "p2_issues": [
                "src/auth.py:310-313 — 建议提取常量避免重复魔法值",
                "src/auth.py:325 — 建议给 `parse_token` 增加空字符串边界校验注释说明",
                "src/auth.py:406 — 建议统一错误日志前缀",
                "src/auth.py:502 — 建议改用异步客户端批量拉取用户配置",
            ],
        }
        spec_res = {
            "p0_issues": [],
            "p1_issues": [],
            "p2_issues": [
                "src/auth.py:600 — 建议补充超时重试指标",
                "src/auth.py:602 — 建议记录缓存命中率直方图",
            ],
        }
        out_dd = _deterministic_gatekeeper_merge(
            ws, tid, 2, 3, st_dd, std_res, spec_res, "Dual-Axis", "single-session-two-turn", inherit_prev_p2=True
        )
        assert out_dd["p2_count"] == 7, out_dd
        rev_md = (ws / out_dd["review_path"]).read_text(encoding="utf-8")
        assert "310-313" in rev_md and "306-309" not in rev_md, rev_md
        assert "325" in rev_md and "320" not in rev_md, rev_md
        assert "[Standards+Spec] src/auth.py:406" in rev_md and "400" not in rev_md, rev_md
        assert "500" in rev_md and "502" in rev_md, rev_md
        assert "600" in rev_md and "602" in rev_md, rev_md

        # Strictly disjoint axes within <=5 lines still cross-axis merge via _merge_within_bucket
        merged_same_round = _deterministic_gatekeeper_merge(
            ws, tid, 1, 3, {"blocking_policy": "P0+P1", "artifacts": {"reviews": []}},
            {"p0_issues": [], "p1_issues": [], "p2_issues": ["src/x.py:10 — 提取 `calc_fee` 重复逻辑"]},
            {"p0_issues": [], "p1_issues": [], "p2_issues": ["src/x.py:12 — `calc_fee` 计算需收敛"]},
            "Dual-Axis", "single-session-two-turn", inherit_prev_p2=False,
        )
        assert merged_same_round["p2_count"] == 1, merged_same_round
        assert "[Standards+Spec]" in (ws / merged_same_round["review_path"]).read_text(encoding="utf-8")

        # Unit check on _dedup_p2_line_shifted preserving disjoint <=5 lines for _merge_within_bucket
        pair = _dedup_p2_line_shifted([
            "[Standards] src/x.py:10 — 命名建议 A",
            "[Spec] src/x.py:12 — 命名建议 A",
        ])
        assert len(pair) == 2, pair

    # 20d (AC-6): Per-file secret scanning with test fixture downgrade (use concatenation so source stays clean!)
    fake_gen = "api" + "_key = '" + "TestFixtureSecretValue123456'"
    fake_aws = "AKIA" + "0123456789ABCDEF"
    fake_pem = "-----BEGIN RSA " + "PRIVATE KEY-----"

    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        _init_temp_git_repo(ws)
        tdir = ws / ".handoff" / "20261224-s20-sec"
        tdir.mkdir(parents=True, exist_ok=True)

        # Case 1: Generic Secret Assignment in test file -> warning only, passed=True
        diff_test_gen = {
            "changed_files": ["tests/test_auth.py"],
            "full_patch": f"diff --git a/tests/test_auth.py b/tests/test_auth.py\n+++ b/tests/test_auth.py\n+{fake_gen}\n+{fake_gen}\n",
        }
        g1 = _run_local_quality_gate(ws, tdir, 1, 1, True, [], diff_test_gen, ["tests/test_auth.py"], execute_commands=False)
        assert g1["passed"] is True, g1
        assert len(g1["warnings"]) == 1 and "tests/test_auth.py" in g1["warnings"][0], g1

        # Case 2: Generic Secret Assignment in prod file -> hard failure
        diff_prod_gen = {
            "changed_files": ["src/config.py"],
            "full_patch": f"diff --git a/src/config.py b/src/config.py\n+++ b/src/config.py\n+{fake_gen}\n",
        }
        g2 = _run_local_quality_gate(ws, tdir, 1, 1, True, [], diff_prod_gen, ["src/config.py"], execute_commands=False)
        assert g2["passed"] is False and any("Generic Secret Assignment" in f and "src/config.py" in f for f in g2["failures"]), g2

        # Case 3: AWS Access Key in test file AND prod file -> hard failure in both
        for fp in ("tests/test_auth.py", "src/config.py"):
            diff_aws = {
                "changed_files": [fp],
                "full_patch": f"diff --git a/{fp} b/{fp}\n+++ b/{fp}\n+{fake_aws}\n",
            }
            g_aws = _run_local_quality_gate(ws, tdir, 1, 1, True, [], diff_aws, [fp], execute_commands=False)
            assert g_aws["passed"] is False and any("AWS Access Key" in f and fp in f for f in g_aws["failures"]), (fp, g_aws)

        # Case 4: Private Key Block in test file -> hard failure
        diff_pem = {
            "changed_files": ["tests/test_auth.py"],
            "full_patch": f"diff --git a/tests/test_auth.py b/tests/test_auth.py\n+++ b/tests/test_auth.py\n+{fake_pem}\n",
        }
        g_pem = _run_local_quality_gate(ws, tdir, 1, 1, True, [], diff_pem, ["tests/test_auth.py"], execute_commands=False)
        assert g_pem["passed"] is False and any("Private Key Block" in f for f in g_pem["failures"]), g_pem

        # Case 5: Headerless fragment conservatively treated as non-test hard failure
        f_hl, w_hl = _scan_diff_for_secrets({"full_patch": f"+{fake_gen}\n"})
        assert len(f_hl) == 1 and len(w_hl) == 0, (f_hl, w_hl)

        # Case 6: `+++ ...` inside hunk must NOT rewrite cur_path (prod spoofing test path / test losing exemption)
        spoof_prod_patch = (
            "diff --git a/src/config.py b/src/config.py\n"
            "+++ b/src/config.py\n"
            "@@ -1,1 +1,3 @@\n"
            "+++ b/tests/test_x.py\n"
            f"+{fake_gen}\n"
        )
        g_spoof = _run_local_quality_gate(
            ws, tdir, 1, 1, True, [], {"changed_files": ["src/config.py"], "full_patch": spoof_prod_patch},
            ["src/config.py"], execute_commands=False,
        )
        assert g_spoof["passed"] is False and any("src/config.py" in f for f in g_spoof["failures"]), g_spoof

        note_test_patch = (
            "diff --git a/tests/test_auth.py b/tests/test_auth.py\n"
            "+++ b/tests/test_auth.py\n"
            "@@ -1,1 +1,3 @@\n"
            "+++ note\n"
            f"+{fake_gen}\n"
        )
        g_note = _run_local_quality_gate(
            ws, tdir, 1, 1, True, [], {"changed_files": ["tests/test_auth.py"], "full_patch": note_test_patch},
            ["tests/test_auth.py"], execute_commands=False,
        )
        assert g_note["passed"] is True and len(g_note["warnings"]) == 1 and "tests/test_auth.py" in g_note["warnings"][0], g_note

        # Case 7: Section headers (`### New Untracked File:`, `### Staged Diff`, `### Unstaged Diff`, `### New Binary File:`)
        # must flush and update/reset cur_path so prior test path never leaks into subsequent prod sections
        untracked_after_test_patch = (
            "### Staged Diff (-U6)\n"
            "diff --git a/tests/test_auth.py b/tests/test_auth.py\n"
            "+++ b/tests/test_auth.py\n"
            "@@ -1,1 +1,2 @@\n"
            f"+{fake_gen}\n\n"
            "### New Untracked File: src/new_cfg.py\n"
            "+++ b/tests/test_fake.py\n"
            f"+{fake_gen}\n"
        )
        f_ut, w_ut = _scan_diff_for_secrets({"full_patch": untracked_after_test_patch})
        assert any("src/new_cfg.py" in f for f in f_ut), (f_ut, w_ut)
        assert any("tests/test_auth.py" in w for w in w_ut), (f_ut, w_ut)

        for hdr in ("### Unstaged Diff (-U6)", "### New Binary File: assets/a.bin (16 bytes)"):
            reset_patch = (
                "diff --git a/tests/test_auth.py b/tests/test_auth.py\n"
                "+++ b/tests/test_auth.py\n"
                "@@ -1,1 +1,2 @@\n"
                "+# ok\n\n"
                f"{hdr}\n"
                f"+{fake_gen}\n"
            )
            f_rs, w_rs = _scan_diff_for_secrets({"full_patch": reset_patch})
            assert len(f_rs) == 1 and len(w_rs) == 0, (hdr, f_rs, w_rs)

    # 20e (AC-7): Docs & MCP parity check
    skill_bundle = _read_main_skill_bundle_text()
    proto_md = (PLUGIN_ROOT / "rules" / "handoff-protocol.md").read_text(encoding="utf-8")
    docs_text = _read_user_docs_text()
    for label, txt in (("SKILL bundle", skill_bundle), ("handoff-protocol.md", proto_md), ("README+docs", docs_text)):
        for tok in ("cache_ttl_tiered", "dual_session_raw_min_prod_patch_bytes", "turn_t0"):
            assert tok in txt, (label, tok)
    for label, txt in (("SKILL bundle", skill_bundle), ("README+docs", docs_text)):
        for tok in ("75000", "120000", "15000"):
            assert tok in txt, (label, tok)
    for tok in ("75k", "120k", "15k"):
        assert tok in proto_md, ("handoff-protocol.md", tok)


def run_workflow_v219_idle_ttl_r2_converge_and_bugs_tests() -> None:
    """Scenario 21: AC-1~AC-5 covering idle TTL sliding window, R2+ dual-session expired small-inc convergence,
    primary_implementer_model AI-Model trailer preservation across P2 downgrade, and run_session_ids obs isolation."""
    import os
    import time as _time

    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_v219_s21", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    def _setup_s21_repo(ws: Path, tid: str, tier: str = "M", extra_files: dict[str, str] | None = None) -> Path:
        _init_temp_git_repo(ws)
        for rel, content in (extra_files or {}).items():
            fp = ws / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        if extra_files:
            subprocess.run(["git", "add", "."], cwd=ws, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "seed"], cwd=ws, check=True, capture_output=True)
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "S21 test",
                "requirement": "S21 task",
                "tier": tier,
                "profile": "balanced",
                "status": "READY_FOR_IMPL",
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: ok\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}),
            encoding="utf-8",
        )
        return tdir

    def _write_tx(app_dir: Path, cid: str, rows: list[tuple[int, int]]) -> None:
        p = app_dir / "brain" / cid / ".system_generated" / "logs"
        p.mkdir(parents=True, exist_ok=True)
        (p / "transcript.jsonl").write_text(
            "\n".join(json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": i, "cache_read_tokens": c}) for i, c in rows) + "\n",
            encoding="utf-8",
        )

    big_prod_lines = ["BIG = [\n" + ("    's21_big_prod_row_padding_value_over_75kb',\n" * 1750) + "]\n"]

    # 21a (AC-2): R2 dual-session-parallel both axes expired + small prod incremental diff -> converge to 1 combined session;
    # R3 bounce-back smoothly transitions to single-session-two-turn reusing warm single_reviewer.
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261224-s21-r2-converge"
        tdir = _setup_s21_repo(ws, tid, tier="M", extra_files={"big_prod.py": "SEED = 0\n"})

        fake_now = [1000.0]
        orig_mono = _time.monotonic
        _time.monotonic = lambda: fake_now[0]
        rev_spawns: list[tuple[str, str]] = []
        combined_prompts: list[str] = []
        seq = [0]
        work_turns = [0]

        class ConvergeAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                seq[0] += 1
                self.role = role
                self.model = model
                self.conversation_id = f"s21c-{seq[0]}"
                if "Reviewer" in role:
                    rev_spawns.append((role, str(model)))

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        work_turns[0] += 1
                        if work_turns[0] == 2:
                            # Small incremental prod fix (~40B) + jump clock > 600s so BOTH R1 dual reviewers expire
                            (ws / "big_prod.py").write_text(big_prod_lines[0] + "PATCH_R2 = 1\n", encoding="utf-8")
                            fake_now[0] += 650.0
                            return {"round": 2, "tests_passed": True, "impl_markdown": "r2", "summary": "r2 small fix"}
                        if work_turns[0] == 3:
                            (ws / "big_prod.py").write_text(big_prod_lines[0] + "PATCH_R2 = 1\nPATCH_R3 = 2\n", encoding="utf-8")
                            return {"round": 3, "tests_passed": True, "impl_markdown": "r3", "summary": "r3 fix"}
                        (ws / "big_prod.py").write_text(big_prod_lines[0], encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1 impl"}
                    if "单 Turn 独立双轴合并复审" in prompt:
                        combined_prompts.append(prompt)
                        assert "Scope Lock" in prompt and "上一轮待核验阻断项清单" in prompt
                        return {
                            "standards": {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": [{"location": "big_prod.py:1103", "title": "s21 r2 std", "evidence": "e", "fix_criteria": "f"}], "p2_issues": [], "markdown_report": "r2 std", "summary": "p1"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r2 spec", "summary": "ok"},
                        }
                    if "Standards" in self.role or ("Standards" in prompt and "Spec" not in self.role):
                        if "第 1 轮" in prompt:
                            return {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": [{"location": "big_prod.py:1", "title": "r1 std", "evidence": "e", "fix_criteria": "f"}], "p2_issues": [], "markdown_report": "r1 std", "summary": "p1"}
                        return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r3 std", "summary": "ok"}
                    if "第 1 轮" in prompt:
                        return {"axis": "spec", "passed": False, "p0_issues": [], "p1_issues": [{"location": "big_prod.py:2", "title": "r1 spec", "evidence": "e", "fix_criteria": "f"}], "p2_issues": [], "markdown_report": "r1 spec", "summary": "p1"}
                    return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r3 spec", "summary": "ok"}

                return _turn()

        try:
            _, logs_conv = _exec_workflow(
                {"task_id": tid, "skip_plan": True, "max_rounds": 3, "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws, ConvergeAgent,
            )
        finally:
            _time.monotonic = orig_mono
        st_conv = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert any("R2 converge dual-session-parallel -> single-session-single-turn-combined" in l for l in logs_conv), logs_conv
        assert any("R3 transition single-session-single-turn-combined -> single-session-two-turn" in l for l in logs_conv), logs_conv
        assert len(combined_prompts) == 1
        assert len(rev_spawns) == 3, rev_spawns  # R1 std + R1 spec + R2 single combined (reused in R3!)
        assert rev_spawns[2][1] == "Gemini Neon (High)"
        assert st_conv["metrics"]["review_routing"]["r2_converged_from"] == "dual-session-parallel"
        for pk in ("standards_reviewer", "spec_reviewer", "reviewer"):
            assert pk in st_conv["metrics"]["phases"], st_conv["metrics"]["phases"]
        assert len(st_conv["sessions"]["reviewer_session_ids"]) == 3

    # 21b (AC-2 negative): no convergence when (i) one axis warm, (ii) single axis skip, (iii) large inc_prod_bytes, (iv) Tier L, (v) force_dual
    for neg_case in ("one_warm", "one_axis_pass", "large_inc", "tier_l", "force_dual"):
        with tempfile.TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            tid = f"20261224-s21-neg-{neg_case}"
            tdir = _setup_s21_repo(ws, tid, tier=("L" if neg_case == "tier_l" else "M"), extra_files={"big_prod.py": "SEED = 0\n"})
            fake_now = [1000.0]
            orig_mono = _time.monotonic
            _time.monotonic = lambda: fake_now[0]
            neg_work_turns = [0]

            class NegAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            neg_work_turns[0] += 1
                            if neg_work_turns[0] == 2:
                                extra = ("BIG_INC = [\n" + ("    'x' * 40,\n" * 1200) + "]\n") if neg_case == "large_inc" else "SMALL = 1\n"
                                (ws / "big_prod.py").write_text(big_prod_lines[0] + extra, encoding="utf-8")
                                if neg_case != "one_warm":
                                    fake_now[0] += 650.0
                                return {"round": 2, "tests_passed": True, "impl_markdown": "r2", "summary": "r2"}
                            (ws / "big_prod.py").write_text(big_prod_lines[0], encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1"}
                        if "Standards" in self.role:
                            if "第 1 轮" in prompt:
                                return {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": [{"location": "big_prod.py:1", "title": "std p1", "evidence": "e", "fix_criteria": "f"}], "p2_issues": [], "markdown_report": "r1", "summary": "p1"}
                            return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r2", "summary": "ok"}
                        if "第 1 轮" in prompt:
                            if neg_case == "one_axis_pass":
                                return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r1", "summary": "ok"}
                            if neg_case == "one_warm":
                                # Stagger completion so Standards (finished earlier at 1000.0) expires while Spec stays warm
                                fake_now[0] += 610.0
                            return {"axis": "spec", "passed": False, "p0_issues": [], "p1_issues": [{"location": "big_prod.py:2", "title": "spec p1", "evidence": "e", "fix_criteria": "f"}], "p2_issues": [], "markdown_report": "r1", "summary": "p1"}
                        return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "r2", "summary": "ok"}

                    return _turn()

            try:
                _, logs_neg = _exec_workflow(
                    {
                        "task_id": tid,
                        "skip_plan": True,
                        "max_rounds": 2,
                        "run_local_gate": False,
                        "force_dual_session_review": (neg_case == "force_dual"),
                        "auto_commit": False,
                        "auto_push": False,
                        "auto_cleanup": False,
                    },
                    ws, NegAgent,
                )
            finally:
                _time.monotonic = orig_mono
            assert not any("R2 converge dual-session-parallel ->" in l for l in logs_neg), (neg_case, logs_neg)
            if neg_case == "one_warm":
                assert any("Standards Reviewer" in l and "ttl_expired(" in l for l in logs_neg), logs_neg
                assert any("Spec Reviewer" in l and "warm_reuse(" in l for l in logs_neg), logs_neg

    # 21c & 21d (AC-3 & AC-4): AI-Model preserves primary_implementer_model across P2 downgrade + run_session_ids obs isolation
    with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as app_tmp:
        ws, app_dir = Path(ws_tmp), Path(app_tmp)
        tid = "20261224-s21-p2-bugs"
        tdir = _setup_s21_repo(ws, tid, tier="M", extra_files={"app.py": "x = 0\n"})
        old_env = os.environ.get("AGY_APP_DATA_DIR")
        os.environ["AGY_APP_DATA_DIR"] = str(app_dir)
        try:
            # Seed R1 history transcripts with huge counts to prove obs isolation
            _write_tx(app_dir, "hist-plan", [(90000, 0)] * 20)
            _write_tx(app_dir, "hist-w1", [(40000, 0)] * 10)
            _write_tx(app_dir, "hist-r1", [(30000, 0)] * 10)
            _write_tx(app_dir, "p2-w1", [(4000, 0), (1000, 4000)])
            _write_tx(app_dir, "p2-r1", [(3000, 0)])

            class R1PauseAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = model
                    self.conversation_id = "hist-w1" if "Work" in role else "hist-r1"

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            assert self.model == "Gemini Helium (High)"
                            (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1", "suggested_commit": {"commit_type": "feat", "scope": "核心", "subject": "完成主功能"}}
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["app.py:1 — 补充注释"], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    return _turn()

            _exec_workflow({"task_id": tid, "skip_plan": True, "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, R1PauseAgent)
            st_r1 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert st_r1["primary_implementer_model"] == "Gemini Helium (High)"
            # Inject historical planner_session_id as if Phase 1 had run in an earlier execution
            st_r1["sessions"]["planner_session_id"] = "hist-plan"
            (tdir / "state.json").write_text(json.dumps(st_r1, ensure_ascii=False), encoding="utf-8")

            p2_work_models: list[str] = []

            class P2FixBugsAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = model
                    self.conversation_id = "p2-w1" if "Work" in role else "p2-r1"

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            p2_work_models.append(str(self.model))
                            (ws / "app.py").write_text("# comment\nx = 1\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "p2", "summary": "p2"}
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    return _turn()

            _, logs_p2 = _exec_workflow(
                {"task_id": tid, "p2_fix_all": True, "run_local_gate": False, "cross_session_prefix_cache_ttl_seconds": 0, "auto_commit": True, "auto_push": False, "auto_cleanup": False},
                ws, P2FixBugsAgent,
            )
            st_p2 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert p2_work_models == ["Gemini Helium (Medium)"], p2_work_models
            assert st_p2["p2_work_downgraded"] is True
            assert st_p2["primary_implementer_model"] == "Gemini Helium (High)"
            # Commit message AI-Model must preserve primary_implementer_model (High), NOT Medium!
            commit_msg = subprocess.run(["git", "log", "-1", "--format=%B"], cwd=ws, check=True, capture_output=True, text=True).stdout
            assert "AI-Model: Gemini Helium (High)" in commit_msg, commit_msg
            assert "AI-Model: Gemini Helium (Medium)" not in commit_msg, commit_msg
            # obs must ONLY count p2-w1 (2 calls, cold=4000) + p2-r1 (1 call, cold=3000) = 3 calls, 7000 cold_start_in!
            assert st_p2["metrics"]["calls"] == 3 and st_p2["metrics"]["calls_source"] == "transcript", st_p2["metrics"]
            assert st_p2["metrics"]["cold_start_in"] == 7000, st_p2["metrics"]
            fin_p2 = [l for l in logs_p2 if l.startswith("FINAL_SUMMARY:")][0]
            assert "obs(calls=3, cold_start_in=7000," in fin_p2, fin_p2

            # Direct MCP tool_finalize_workflow also prioritizes primary_implementer_model
            (ws / "app.py").write_text("# comment 2\nx = 2\n", encoding="utf-8")
            st_p2["status"] = "APPROVED"
            st_p2["model_display_names"]["implementer"] = "Gemini Helium (Medium)"
            st_p2["primary_implementer_model"] = "Gemini Helium (High)"
            # Drop prior Work-window ownership hashes since this synthetic check edits app.py directly outside Work Agent
            st_p2.pop("owned_files", None)
            st_p2.pop("owned_file_hashes", None)
            (tdir / "state.json").write_text(json.dumps(st_p2, ensure_ascii=False), encoding="utf-8")
            fin_res = mcp_mod.tool_finalize_workflow({"workspace_path": str(ws), "task_id": tid, "auto_commit": True, "auto_push": False, "auto_cleanup": False})
            assert fin_res["committed"] is True
            assert "AI-Model: Gemini Helium (High)" in fin_res["commit_message"], fin_res["commit_message"]
        finally:
            if old_env is None:
                os.environ.pop("AGY_APP_DATA_DIR", None)
            else:
                os.environ["AGY_APP_DATA_DIR"] = old_env

    # 21e (AC-5): Doc parity check for new TTL tiers, R2 convergence, primary_implementer_model & run_session_ids
    skill_bundle = _read_main_skill_bundle_text()
    proto_md = (PLUGIN_ROOT / "rules" / "handoff-protocol.md").read_text(encoding="utf-8")
    for label, txt in (("SKILL bundle", skill_bundle), ("handoff-protocol.md", proto_md)):
        for tok in ("600s", "540s", "480s", "r2_reboot_single_turn_max_prod_bytes", "primary_implementer_model", "run_session_ids"):
            assert tok in txt, (label, tok)


def run_workflow_v220_planner_r1_preinject_and_standards_budget_tests() -> None:
    """Validate Planner slimming, target_ranges pre-injection, non-coding doc folding & role-tiered standards budgets."""
    wf_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = wf_path.read_text(encoding="utf-8")
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_v220_s22", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    ns: dict[str, Any] = {"WORKSPACES": [], "ARGS": {}, "phase": lambda *_a, **_kw: None, "log": lambda *_a, **_kw: None}
    exec(compile(prefix_src, str(wf_path), "exec"), ns)

    # 22a (AC-1): PLAN_SCHEMA, _validate_plan_contract & MCP schema/init_workflow defaults
    plan_schema_str = wf_src.split("PLAN_SCHEMA = {", 1)[1].split("PLAN_CRITIQUE_SCHEMA", 1)[0]
    assert '"target_ranges"' in plan_schema_str and '"target_ranges"' not in plan_schema_str.split('"required":', 1)[1].split("]", 1)[0]
    save_tool = next(t for t in mcp_mod.TOOLS if t["name"] == "save_plan_handoff")
    assert "target_ranges" in save_tool["inputSchema"]["properties"]
    assert "target_ranges" not in save_tool["inputSchema"].get("required", [])

    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        c_with = ns["_validate_plan_contract"](ws, "# Plan\nAC-1 ok\n", ["app.py"], ["python3 -m py_compile app.py"], ["python3 -m py_compile app.py"], [], ["app.py:1-1", "  ", 123, "app.py:L1"])
        assert c_with["contract_ok"] is True and c_with["target_ranges"] == ["app.py:1-1", "app.py:L1"], c_with
        c_none = ns["_validate_plan_contract"](ws, "# Plan\nAC-1 ok\n", ["app.py"], ["python3 -m py_compile app.py"], ["python3 -m py_compile app.py"], [])
        assert c_none["contract_ok"] is True and c_none["target_ranges"] == [], c_none
        mc_with = mcp_mod.validate_plan_contract(ws, "# Plan\nAC-1 ok\n", planned_files=["app.py"], target_ranges=["app.py:1-1", "", None])
        assert mc_with["target_ranges"] == ["app.py:1-1"], mc_with
        mc_none = mcp_mod.validate_plan_contract(ws, "# Plan\nAC-1 ok\n", planned_files=["app.py"])
        assert mc_none["target_ranges"] == [], mc_none

        init_res = mcp_mod.tool_init_workflow({"workspace_path": str(ws), "requirement": "check std budgets"})
        cp = json.loads(Path(init_res["state_path"]).read_text(encoding="utf-8"))["context_policy"]
        assert cp["standards_max_chars"] == 18000 and cp["work_standards_max_chars"] == 8000 and cp["recheck_standards_max_chars"] == 4000, cp
        save_res = mcp_mod.tool_save_plan_handoff({
            "workspace_path": str(ws),
            "task_id": init_res["task_id"],
            "content": "# Plan\n- AC-1: ok\n",
            "planned_files": ["app.py"],
            "fast_verify_commands": ["python3 -m py_compile app.py"],
            "full_verify_commands": ["python3 -m py_compile app.py"],
            "target_ranges": ["app.py:1-1", "  "],
        })
        assert save_res["plan_contract"]["target_ranges"] == ["app.py:1-1"], save_res

    # 22b (AC-2): _extract_target_range_excerpts parsing, merging, security & budgets
    extract_fn = ns["_extract_target_range_excerpts"]
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as out_dir:
        ws = Path(tmpdir)
        outside = Path(out_dir) / "outside.py"
        outside.write_text("SECRET_OUTSIDE = 1\n", encoding="utf-8")
        (ws / "src").mkdir()
        (ws / "src" / "a.py").write_text("\n".join(f"line_{i} = {i}" for i in range(1, 61)) + "\n", encoding="utf-8")
        (ws / "src" / "big.py").write_text("\n".join(f"BIG_{i:03d} = {'X' * 50}" for i in range(1, 201)) + "\n", encoding="utf-8")
        (ws / "src" / "bin.dat").write_bytes(b"\x00\x01\x02binary\n")
        (ws / ".env").write_text("API_KEY=supersecret\n", encoding="utf-8")
        (ws / "credentials.json").write_text('{"token":"secret"}\n', encoding="utf-8")
        (ws / "sub").mkdir()
        esc_link = ws / "src" / "escape.py"
        try:
            esc_link.symlink_to(outside)
        except OSError:
            pass

        ex = extract_fn(ws, [
            "`./src\\a.py:L15-L12`",  # swapped + backticks + ./ + backslash + L-prefix
            "src/a.py:25",            # overlapping/adjacent after ±10 expand -> merges with L2-L25
            "src/a.py:55-58",         # disjoint block
            "src/a.py:999-1005",      # beyond EOF -> ignored
            "src/a.py:0-0",           # invalid line -> ignored
            "/etc/passwd:1-3",
            "C:/secret/a.py:1-3",
            "../outside.py:1-3",
            "src/escape.py:1-3",
            ".env:1-1",
            "credentials.json:1-1",
            "src/missing_new.py:1-5",
            "sub:1-1",
            "src/bin.dat:1-1",
        ], context_lines=10)
        assert "### `src/a.py` (L2-L35)" in ex, ex
        assert "### `src/a.py` (L45-L60)" in ex, ex
        assert "  12 | line_12 = 12" in ex and "  25 | line_25 = 25" in ex
        for bad in ("SECRET_OUTSIDE", "API_KEY", "supersecret", "credentials", "passwd", "binary", "missing_new"):
            assert bad not in ex, (bad, ex)

        assert extract_fn(ws, []) == ""
        assert extract_fn(ws, ["/etc/passwd:1-2", "../x.py:1-2", "src/missing.py:1-2"]) == ""

        # File & total budget trimming
        ex_file_cap = extract_fn(ws, ["src/big.py:1-180"], context_lines=0, max_file_chars=600, max_total_chars=5000)
        assert "truncated; `src/big.py`" in ex_file_cap, ex_file_cap
        assert len(ex_file_cap) <= 750, len(ex_file_cap)

        ex_total_cap = extract_fn(ws, ["src/big.py:1-80", "src/a.py:1-60"], context_lines=0, max_file_chars=6000, max_total_chars=500)
        assert "truncated at total budget 500 chars" in ex_total_cap or "truncated;" in ex_total_cap, ex_total_cap

    # 22c (AC-4): Non-coding knowledge docs always folded + priority parity + high-budget quota protection
    wf_prio = ns["_classify_standards_priority"]
    mcp_prio = mcp_mod._classify_standards_priority
    cases = {
        "AGENTS.md": 0,
        "docs/CODING_STANDARDS.md": 0,
        "CONTRIBUTING.md": 0,
        ".claude/rules/security.md": 0,
        "knowledge/business/security_rules.md": 0,
        "prompts/coding_guardrail.md": 0,
        "prompts/cs_rules.md": 2,
        "docs/business/order_standard.md": 2,
        "docs/product/prd.md": 2,
        "docs/ops/runbook.md": 2,
        "docs/support/faq.md": 2,
        "scripts/prompts/reply.md": 2,
        "personas/agent_role.md": 2,
        "playbooks/escalation_rules.md": 2,
        "misc/prompt.md": 2,
        "misc/system_prompt.md": 2,
        "misc/role.md": 2,
        "misc/sop.md": 2,
        "misc/playbook.md": 2,
        "misc/script.md": 2,
        "misc/scripts.md": 2,
        "misc/handbook.md": 2,
    }
    for rel_p, expected in cases.items():
        assert wf_prio(rel_p) == expected, (rel_p, wf_prio(rel_p), expected)
        assert mcp_prio(rel_p) == expected, (rel_p, mcp_prio(rel_p), expected)

    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        (ws / ".claude" / "rules").mkdir(parents=True)
        (ws / "prompts").mkdir(parents=True)
        (ws / "docs" / "business").mkdir(parents=True)
        (ws / "AGENTS.md").write_text(
            "# Root\nSee `.claude/rules/security.md`, `prompts/cs_rules.md`, `docs/business/order.md`.\n"
            + ("R" * 19500) + "\n",
            encoding="utf-8",
        )
        (ws / ".claude" / "rules" / "security.md").write_text("# Security\nHIGH_PRIO_SEC_GUARD_99\n", encoding="utf-8")
        (ws / "prompts" / "cs_rules.md").write_text("# CS Prompt\n## Tone\nNEVER_INLINE_PROMPT_BODY\n", encoding="utf-8")
        (ws / "docs" / "business" / "order.md").write_text("# Order Biz\n## Refund\nNEVER_INLINE_BIZ_BODY\n", encoding="utf-8")

        _, hi_ex = ns["_collect_standards_excerpt"](ws, max_total_chars=18000)
        assert "HIGH_PRIO_SEC_GUARD_99" in hi_ex, "Giant AGENTS.md must not crowd out security.md even at 18k"
        assert "NEVER_INLINE_PROMPT_BODY" not in hi_ex and "NEVER_INLINE_BIZ_BODY" not in hi_ex
        assert "章节索引:" not in hi_ex and "## Tone" not in hi_ex and "## Refund" not in hi_ex
        assert "### `prompts/cs_rules.md` (业务/领域知识文档，按需定向 `read_file`)" in hi_ex
        assert "### `docs/business/order.md` (业务/领域知识文档，按需定向 `read_file`)" in hi_ex

    # 22d (AC-3 & AC-5): E2E role-tiered budgets + Planner slimming + Work R1 pre-injection + Spec compact prefix
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "prompts").mkdir()
        (ws / "prompts" / "cs_rules.md").write_text("# CS\nNO_INLINE_CS_SECRET\n", encoding="utf-8")
        std_body = (
            "# Standards\nSee `prompts/cs_rules.md`.\n"
            + ("A" * 4500) + "\nWORK_MARKER_6K\n"
            + ("B" * 4000) + "\nHIGH_MARKER_10K\n"
            + ("C" * 1000) + "\n"
        )
        (ws / "AGENTS.md").write_text(std_body, encoding="utf-8")
        (ws / "app.py").write_text("\n".join(f"v{i} = {i}" for i in range(1, 31)) + "\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=ws, check=True)

        captured: list[tuple[str, str]] = []

        class V220Agent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt or ""
                self.role = role
                self.model = model
                self.conversation_id = f"v220-{len(captured) + 1}"
                if prompt is not None:
                    captured.append((role, self.prompt))

            def _respond(self):
                if "Planner" in self.role:
                    return {
                        "plan_markdown": "# Plan\n- AC-1: update app.py\n",
                        "planned_files": ["app.py"],
                        "fast_verify_commands": ["python3 -m py_compile app.py"],
                        "full_verify_commands": ["python3 -m py_compile app.py"],
                        "parallel_groups": [],
                        "target_ranges": ["app.py:10-15"],
                        "summary": "ok",
                    }
                if "Work Agent" in self.role:
                    (ws / "app.py").write_text("v1 = 100\n", encoding="utf-8")
                    return {"round": 1, "tests_passed": True, "impl_markdown": "done", "summary": "done"}
                axis = "standards" if "Standards" in self.role else "spec"
                return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

            def __call__(self, prompt, schema=None):
                captured.append((self.role, prompt))
                async def _turn():
                    return self._respond()
                return _turn()

            def __await__(self):
                async def _go():
                    return self._respond()
                return _go().__await__()

        _exec_workflow(
            {
                "requirement": "更新 app.py 逻辑",
                "tier": "M",
                "force_dual_session_review": True,
                "run_local_gate": False,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
                "standards_max_chars": 18000,
                "work_standards_max_chars": 8000,
                "recheck_standards_max_chars": 4000,
                "same_session_plan_mode": "off",
            },
            ws, V220Agent,
        )
        planner_p = next(p for r, p in captured if "Planner" in r)
        work_p = next(p for r, p in captured if "Work Agent" in r)
        std_p = next(p for r, p in captured if "Standards" in r)
        spec_p = next(p for r, p in captured if "Spec" in r)

        # Planner slimming, no full baseline, migration check, target_ranges & full 18k standards
        for tok in ("禁止预写大段完整实现代码", "禁止在规划阶段执行耗时全量基线测试套件", "--collect-only", "迁移/重命名/替换", "target_ranges", "HIGH_MARKER_10K"):
            assert tok in planner_p, tok
        # Work R1 gets 8k standards + 0-token pre-injected target range excerpt + guard
        assert "WORK_MARKER_6K" in work_p and "HIGH_MARKER_10K" not in work_p
        assert "## 目标代码锚点源码摘录（0-Token 预注入" in work_p
        assert "已预注入范围禁止无界整文件重读" in work_p
        assert "  10 | v10 = 10" in work_p and "  15 | v15 = 15" in work_p
        # Dual-session parallel: Standards gets 18k, Spec gets 4k with identical Layer 1 heading
        assert "HIGH_MARKER_10K" in std_p
        assert "WORK_MARKER_6K" not in spec_p and "HIGH_MARKER_10K" not in spec_p
        assert "## [Layer 1 · Static] 仓库编码规范与工程基线" in spec_p
        # Non-coding knowledge doc body never appears in any role
        for r, p in captured:
            assert "NO_INLINE_CS_SECRET" not in p, r

        # Backward compat: skip_plan=True with legacy plan (no target_ranges) does NOT inject header
        legacy_tid = "20261224-v220-legacy"
        legacy_init = mcp_mod.tool_init_workflow({"workspace_path": str(ws), "task_id": legacy_tid, "requirement": "legacy"})
        mcp_mod.tool_save_plan_handoff({
            "workspace_path": str(ws),
            "task_id": legacy_tid,
            "content": "# Legacy Plan\n- AC-1: ok\n",
            "planned_files": ["app.py"],
            "fast_verify_commands": ["python3 -m py_compile app.py"],
            "full_verify_commands": ["python3 -m py_compile app.py"],
        })
        st_leg = json.loads(Path(legacy_init["state_path"]).read_text(encoding="utf-8"))
        st_leg["plan_contract"].pop("target_ranges", None)
        Path(legacy_init["state_path"]).write_text(json.dumps(st_leg, ensure_ascii=False), encoding="utf-8")
        captured.clear()
        _exec_workflow(
            {"task_id": legacy_tid, "skip_plan": True, "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws, V220Agent,
        )
        legacy_work_p = next(p for r, p in captured if "Work Agent" in r)
        assert "目标代码锚点源码摘录（0-Token 预注入" not in legacy_work_p

    # 22e (AC-6): Documentation parity check
    for rel_doc, tokens in (
        ("rules/handoff-protocol.md", ("standards_max_chars", "work_standards_max_chars", "recheck_standards_max_chars", "target_ranges", "_extract_target_range_excerpts")),
        ("skills/agy-pdd/SKILL.md", ("target_ranges", "references/workflow-reference.md")),
        ("skills/agy-pdd/references/workflow-reference.md", ("standards_max_chars", "work_standards_max_chars", "recheck_standards_max_chars", "target_ranges")),
        ("skills/plan-handoff/SKILL.md", ("target_ranges", "禁止预写大段完整实现代码", "禁止规划阶段执行耗时全量基线测试套件")),
        ("skills/impl-handoff/SKILL.md", ("work_standards_max_chars", "target_ranges", "已预注入范围禁止无界整文件重读")),
        ("agents/planner-reviewer.md", ("target_ranges", "禁止预写大段完整实现代码", "禁止规划阶段执行耗时全量基线测试套件")),
        ("agents/code-implementer.md", ("target_ranges", "已预注入范围禁止无界整文件重读")),
    ):
        txt = (PLUGIN_ROOT / rel_doc).read_text(encoding="utf-8")
        for tok in tokens:
            assert tok in txt, (rel_doc, tok)


def run_workflow_v221_parallel_gate_excerpts_func_ctx_and_planner_tests() -> None:
    """Scenario 23: Verify #1 tiered/parallel local gate (TTL overlap, async PASS, async VETO self-heal & code re-review,
    cancel on CHANGES_REQUESTED, serial mode), #3 target_ranges 14k/32k/±15L + prod-first + omitted manifest,
    #2 new-file anti-double-read (COMPLETE vs INDEX ONLY) + prod enclosing function context, and
    #4 Planner exploration/length contract & compact cold/P2 plan summary."""
    import os
    import time

    wf_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = wf_path.read_text(encoding="utf-8")
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_v221_s23", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    ns: dict[str, Any] = {"WORKSPACES": [], "ARGS": {}, "phase": lambda *_a, **_kw: None, "log": lambda *_a, **_kw: None}
    exec(compile(prefix_src, str(wf_path), "exec"), ns)

    # 23a (#3): target_ranges defaults (15/14k/32k), prod-first ordering, omitted-ranges manifest & context_policy parity
    extract_fn = ns["_extract_target_range_excerpts"]
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "tests").mkdir()
        # 260-line production file with 5 distinct regions totaling ~11.5KB (> old 6k limit, < new 14k limit)
        prod_lines = [f"prod_var_{i:03d} = {'P' * 24}  # line {i}" for i in range(1, 261)]
        (ws / "core.py").write_text("\n".join(prod_lines) + "\n", encoding="utf-8")
        test_lines = [f"test_var_{i:03d} = {'T' * 36}  # line {i}" for i in range(1, 101)]
        (ws / "tests" / "test_core.py").write_text("\n".join(test_lines) + "\n", encoding="utf-8")

        # Default 14k/32k/±15L captures ALL 5 prod regions + test region without dropping bottom anchors
        ex_default = extract_fn(ws, [
            "tests/test_core.py:20-30",
            "core.py:10-20",
            "core.py:70-85",
            "core.py:130-145",
            "core.py:190-205",
            "core.py:240-250",
        ])
        assert "### `core.py` (L1-L35)" in ex_default, ex_default
        assert "### `core.py` (L225-L260)" in ex_default, "Bottom core.py anchor must NOT be silently dropped under 14k/32k"
        assert ex_default.index("### `core.py`") < ex_default.index("### `tests/test_core.py`"), "Prod files must render before test files"
        assert "未注入的目标锚点清单" not in ex_default

        # Tight cap triggers omitted-ranges manifest listing exact skipped prod & test ranges
        ex_tight = extract_fn(
            ws,
            ["tests/test_core.py:10-30", "core.py:10-30", "core.py:100-130", "core.py:200-230"],
            context_lines=0,
            max_file_chars=1200,
            max_total_chars=1200,
        )
        assert "### 未注入的目标锚点清单" in ex_tight, ex_tight
        assert "`core.py:L100-L130`" in ex_tight and "`core.py:L200-L230`" in ex_tight, ex_tight
        assert "`tests/test_core.py:L10-L30`" in ex_tight, ex_tight

        # Single-range partial truncation MUST also record the omitted tail in the manifest (P1-4 fix)
        ex_single_part = extract_fn(ws, ["core.py:1-100"], context_lines=0, max_file_chars=600, max_total_chars=5000)
        assert "truncated; `core.py`" in ex_single_part, ex_single_part
        assert "### 未注入的目标锚点清单" in ex_single_part, ex_single_part
        assert re.search(r"`core\.py:L\d+-L100`", ex_single_part), ex_single_part

        # MCP context_policy defaults parity
        init_res = mcp_mod.tool_init_workflow({"workspace_path": str(ws), "requirement": "check s23 context_policy"})
        cp = json.loads(Path(init_res["state_path"]).read_text(encoding="utf-8"))["context_policy"]
        assert cp["target_range_context_lines"] == 15 and cp["target_range_max_file_chars"] == 14000 and cp["target_range_max_total_chars"] == 38000, cp
        assert cp["target_range_coalesce_max_lines"] == 260, cp
        assert cp["new_file_inline_max_chars"] == 24000 and cp["prod_func_context_max_chars"] == 16000, cp
        assert cp["local_gate_mode"] == "auto" and cp["local_gate_parallel_grace_seconds"] == 10.0, cp

    # 23b (#2): New untracked file COMPLETE vs INDEX ONLY + production enclosing function context (skip tiny already-visible funcs)
    capture_fn = ns["_capture_task_diff_bundle"]
    func_ctx_fn = ns["_extract_modified_function_context"]
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "tests").mkdir()
        # Production module: one tiny 4-line helper (fully visible in -U6) + one 45-line method inside a class
        orig_prod = (
            "def tiny_helper(x: int) -> int:\n"
            "    return x + 1\n\n\n"
            "class Worker:\n"
            "    def untouched_header(self) -> int:\n"
            "        return 0\n\n"
            "    def process_order(self, order_id: str) -> str:\n"
            "        marker_top = 'PROC_TOP_ANCHOR'\n"
            + "".join(f"        step_{i:02d} = {i}\n" for i in range(1, 36))
            + "        result = f'{order_id}:{marker_top}'\n"
            + "        return result\n"
        )
        (ws / "service.py").write_text(orig_prod, encoding="utf-8")
        (ws / "tests" / "test_service.py").write_text("def test_old():\n    assert True\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init s23"], cwd=ws, check=True)

        # Modify tiny_helper AND the bottom of process_order (far from marker_top beyond -U6), plus test file
        mod_prod = orig_prod.replace("return x + 1", "return x + 2").replace(
            "return result", "return result.upper()"
        )
        (ws / "service.py").write_text(mod_prod, encoding="utf-8")
        (ws / "tests" / "test_service.py").write_text(
            "def test_old():\n" + "".join(f"    v{i} = {i}\n" for i in range(30)) + "    assert 1 == 1\n",
            encoding="utf-8",
        )
        # New 16KB test file (> old 12KB limit, <= new 24KB limit -> COMPLETE, zero truncation!)
        med_new = "def test_medium_suite():\n" + "".join(f"    assert {i} == {i}  # padding_med_line\n" for i in range(420))
        assert 13000 < len(med_new) < 23000
        (ws / "tests" / "test_medium_new.py").write_text(med_new, encoding="utf-8")
        # New 28KB file (> 24KB limit -> INDEX ONLY with AST outline, no 12KB half-truncated body)
        big_new = (
            "class HugeFixture:\n"
            "    def build_case(self):\n"
            + "".join(f"        val_{i} = '{'Z' * 40}'\n" for i in range(520))
            + "        return 'END_HUGE'\n"
        )
        assert len(big_new) > 25000
        (ws / "tests" / "test_huge_new.py").write_text(big_new, encoding="utf-8")

        bundle = capture_fn(ws, [], new_file_inline_max_chars=24000)
        med_entry = next(e for e in bundle["file_patches"] if e["path"] == "tests/test_medium_new.py")
        big_entry = next(e for e in bundle["file_patches"] if e["path"] == "tests/test_huge_new.py")
        assert med_entry["complete_inlined"] is True and "COMPLETE —" in med_entry["prompt_text"]
        assert "truncated" not in med_entry["prompt_text"] and "assert 419 == 419" in med_entry["prompt_text"]
        assert big_entry["complete_inlined"] is False and "INDEX ONLY —" in big_entry["prompt_text"]
        assert "class `HugeFixture`" in big_entry["prompt_text"] and "def `HugeFixture.build_case`" in big_entry["prompt_text"]
        assert "val_200" not in big_entry["prompt_text"], "Large new file prompt_text must not inline half-truncated body"
        assert "END_HUGE" in bundle["full_patch"], "Disk full_patch should preserve large untracked file for secret scan"

        func_ctx = func_ctx_fn(ws, bundle)
        assert "### `service.py`" in func_ctx
        assert "PROC_TOP_ANCHOR" in func_ctx and "return result.upper()" in func_ctx, "Enclosing method top+bottom must be present"
        assert "def untouched_header" not in func_ctx, "Must extract enclosing method, not whole class"
        assert "def tiny_helper" not in func_ctx, "Tiny function already visible inside -U6 must be skipped"
        assert "test_service.py" not in func_ctx, "Test files must not be injected into prod function context"

    # 23c (#4): Plan length contract warning (>7500 chars) + compact cold/P2 plan summary + Planner prompt rules
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
        long_plan = "# Plan\n- AC-1: keep concise\n- AC-2: update greet\n" + ("详细背景说明" * 1300)
        assert len(long_plan) > 7500
        wc = ns["_validate_plan_contract"](ws, long_plan, ["app.py"], ["python3 -m py_compile app.py"], ["python3 -m py_compile app.py"], [])
        mc = mcp_mod.validate_plan_contract(ws, long_plan, planned_files=["app.py"], fast_verify_commands=["python3 -m py_compile app.py"], full_verify_commands=["python3 -m py_compile app.py"])
        assert wc["plan_chars"] == len(long_plan) and mc["plan_chars"] == len(long_plan)
        assert not wc["contract_ok"] and any("exceeds recommended budget (7500 chars)" in w for w in wc["warnings"]), wc
        assert not mc["contract_ok"] and any("exceeds recommended budget (7500 chars)" in w for w in mc["warnings"]), mc

        short_plan = "# Plan\n- AC-1: ok\n"
        wc_ok = ns["_validate_plan_contract"](ws, short_plan, ["app.py"], ["python3 -m py_compile app.py"], ["python3 -m py_compile app.py"], [])
        assert wc_ok["contract_ok"] is True and wc_ok["plan_chars"] == len(short_plan)

        compacted = ns["_build_compact_plan_summary"](long_plan, ".handoff/t/01-plan-handoff.md", max_chars=3500)
        assert "AC-1" in compacted and "AC-2" in compacted and len(compacted) <= 3600

    # 23d (#1): Tiered / Parallel Local Gate E2E (all 4 paths + serial fallback)
    def _setup_s23_gate_repo(ws: Path, tid: str, fast_cmd: str, full_cmd: str, plan_body: str = "# Plan\n- AC-1: ok\n") -> Path:
        _init_temp_git_repo(ws)
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "s23 gate test",
                "requirement": "test parallel local gate",
                "tier": "M",
                "profile": "balanced",
                "status": "READY_FOR_IMPL",
                "plan_contract": {
                    "ac_ids": ["AC-1"],
                    "planned_files": ["app.py"],
                    "fast_verify_commands": [fast_cmd],
                    "full_verify_commands": [full_cmd],
                    "parallel_groups": [],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        (tdir / "01-plan-handoff.md").write_text(plan_body, encoding="utf-8")
        return tdir

    # Path 1: Parallel overlap + async PASS (Review starts BEFORE full_verify finishes, state stays APPROVED & P2 closeout_only works!)
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261225-s23-parallel-pass"
        marker = ws / "full_done.flag"
        full_cmd = f"python3 -c 'import pathlib, time; time.sleep(0.8); pathlib.Path({json.dumps(str(marker))}).write_text(\"ok\")'"
        tdir = _setup_s23_gate_repo(ws, tid, "python3 -c 'print(\"fast ok\")'", full_cmd)
        rev_saw_before_full = []
        rev_prompts = []

        class OverlapPassAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'overlap'\n", encoding="utf-8")
                        return {
                            "round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1",
                            "suggested_commit": {"commit_type": "feat", "scope": "greet", "subject": "更新问候语", "body": "- 调整返回文本"},
                        }
                    rev_prompts.append(prompt)
                    rev_saw_before_full.append(not marker.exists())
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["app.py:2 — 可选润色"], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }
                return _turn()

        _, logs_p1 = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "local_gate_mode": "auto",
                "local_gate_parallel_grace_seconds": 0.1,
                "auto_fix_p2_max_items": 0,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            OverlapPassAgent,
        )
        assert rev_saw_before_full == [True], "Reviewer must start BEFORE slow full_verify completes!"
        assert marker.exists(), "Workflow must await parallel full_verify before declaring APPROVED!"
        assert any("FAST_PASS ->" in l and "overlapping 1 full_verify cmd(s) with Phase 4 Review" in l for l in logs_p1), logs_p1
        assert any("[Local Gate R1 Async] PASS" in l for l in logs_p1), logs_p1
        assert any("并行运行中的全量门禁命令" in p for p in rev_prompts)
        assert any("verdict=APPROVED" in l for l in logs_p1), logs_p1
        st_p1 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_p1["status"] == "APPROVED", f"P0 guard: parallel full-gate PASS must preserve APPROVED status, got {st_p1['status']!r}"
        # Verify downstream closeout_only=True succeeds on APPROVED state (not blocked by READY_FOR_REVIEW!)
        _, logs_co = _exec_workflow(
            {"task_id": tid, "closeout_only": True, "auto_commit": True, "auto_push": False, "auto_cleanup": False},
            ws,
            OverlapPassAgent,
        )
        assert any("CLOSEOUT_RESULT: status=COMPLETED, committed=True" in l for l in logs_co), logs_co

    # Path 1b (P1-1): _ParallelFullGateTask kills orphan grandchild holding pipe on timeout & handles non-UTF-8 stdout
    gate_cls = ns["_ParallelFullGateTask"]
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tdir = ws / ".handoff" / "t-proc"
        tdir.mkdir(parents=True)
        # Non-UTF-8 bytes must not raise UnicodeDecodeError
        non_utf8_task = gate_cls(
            ws, tdir, 1, 1,
            ["python3 -c 'import sys; sys.stdout.buffer.write(b\"\\xff\\xfeRAW_BYTES_OK\\n\")'"],
            cmd_timeout=5,
        )
        non_utf8_task.start()
        res_nu = non_utf8_task.wait_sync(5.0)
        assert res_nu and res_nu["passed"] is True, res_nu

        # Grandchild holding stdout pipe after parent shell exits -> must be killed via pgid on timeout
        if os.name == "posix":
            pid_file = ws / "grandchild.pid"
            orphan_cmd = (
                f"python3 -c 'import os, pathlib, time; "
                f"pathlib.Path({json.dumps(str(pid_file))}).write_text(str(os.getpid())); "
                f"time.sleep(30)' &"
            )
            orphan_task = gate_cls(ws, tdir, 1, 2, [orphan_cmd], cmd_timeout=1)
            orphan_task.start()
            t_orph = time.monotonic()
            res_orph = orphan_task.wait_sync(6.0)
            assert res_orph is not None and not res_orph["passed"] and len(res_orph["timed_out_commands"]) == 1, res_orph
            assert time.monotonic() - t_orph < 5.0
            if pid_file.exists():
                gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
                alive = True
                for _ in range(10):
                    try:
                        os.kill(gc_pid, 0)
                        time.sleep(0.05)
                    except ProcessLookupError:
                        alive = False
                        break
                assert not alive, f"Grandchild pid {gc_pid} leaked after _ParallelFullGateTask timeout!"

    # Path 2: Async full_verify VETO APPROVED -> Work Agent self-heals command (no code diff) -> 0 extra Review & preserves suggested_commit!
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261225-s23-veto-selfheal"
        bad_full = "python3 -c 'import sys, time; time.sleep(0.5); print(\"FULL_FAIL_EVIDENCE\"); sys.exit(1)'"
        good_full = "python3 -c 'print(\"FULL_HEALED_OK\")'"
        tdir = _setup_s23_gate_repo(ws, tid, "python3 -c 'print(\"fast ok\")'", bad_full)
        w_cnt = [0]
        r_cnt = [0]

        class VetoHealAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        w_cnt[0] += 1
                        if w_cnt[0] == 1:
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'v2'\n", encoding="utf-8")
                            return {
                                "round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1",
                                "suggested_commit": {"commit_type": "fix", "scope": "greet", "subject": "修复问候语返回", "body": ""},
                            }
                        assert "FULL_FAIL_EVIDENCE" in prompt
                        return {
                            "round": 1,
                            "tests_passed": True,
                            "impl_markdown": "healed full cmd",
                            "summary": "healed",
                            "updated_full_verify_commands": [good_full],
                        }
                    r_cnt[0] += 1
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }
                return _turn()

        _, logs_p2 = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "local_gate_mode": "auto",
                "local_gate_parallel_grace_seconds": 0.1,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            VetoHealAgent,
        )
        assert any("[Local Gate R1 Async] VETO APPROVED" in l for l in logs_p2), logs_p2
        assert any("VETO RESOLVED (no code diff change; full_verify PASS) -> APPROVED" in l for l in logs_p2), logs_p2
        assert w_cnt[0] == 2 and r_cnt[0] == 1, f"Expected 0 extra Review when code diff unchanged: w={w_cnt[0]}, r={r_cnt[0]}"
        st_p2 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_p2["status"] == "APPROVED" and st_p2["last_impl"]["suggested_commit"]["subject"] == "修复问候语返回", st_p2["last_impl"]

    # Path 3: Async full_verify VETO APPROVED -> Work Agent modifies code -> writes r2 handoff (keeps r1!) & triggers R2 re-review with VETO note!
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261225-s23-veto-codefix"
        full_chk = "python3 -c 'import app, sys, time; time.sleep(0.4); sys.exit(0 if app.greet() == \"fixed_for_full\" else 1)'"
        tdir = _setup_s23_gate_repo(ws, tid, "python3 -c 'print(\"fast ok\")'", full_chk)
        w_cnt = [0]
        r_prompts_p3: list[str] = []

        class VetoCodeFixAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        w_cnt[0] += 1
                        if w_cnt[0] == 1:
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'not_yet'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "ORIGINAL_R1_HANDOFF_BODY", "summary": "r1"}
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'fixed_for_full'\n", encoding="utf-8")
                        return {"round": 2, "tests_passed": True, "impl_markdown": "POST_VETO_R2_HANDOFF_BODY", "summary": "fixed code"}
                    r_prompts_p3.append(prompt)
                    if isinstance(schema, dict) and "standards" in (schema.get("properties") or {}):
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                return _turn()

        _, logs_p3 = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "local_gate_mode": "auto",
                "local_gate_parallel_grace_seconds": 0.1,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            VetoCodeFixAgent,
        )
        assert any("[Local Gate R1 Async] VETO APPROVED" in l for l in logs_p3), logs_p3
        assert any("VETO fixed with code diff -> continuing to Round 2 incremental re-review" in l for l in logs_p3), logs_p3
        assert len(r_prompts_p3) >= 2, f"Code fix after veto must trigger R2 re-review, got {len(r_prompts_p3)}"
        assert any("APPROVED with 0 blocking issues at Round 2" in l for l in logs_p3), logs_p3
        assert "ORIGINAL_R1_HANDOFF_BODY" in (tdir / "02-impl-handoff-r1.md").read_text(encoding="utf-8")
        assert (tdir / "02-impl-handoff-r2.md").exists() and "POST_VETO_R2_HANDOFF_BODY" in (tdir / "02-impl-handoff-r2.md").read_text(encoding="utf-8")
        assert any("并行全量门禁 VETO 失败后" in p for p in r_prompts_p3[1:]), "R2 Reviewer should receive VETO recheck context"

    # Path 3b (P1-3): CHANGES_REQUESTED folds already-failed parallel full_verify -> Phase 5 allows adopting updated_full_verify_commands!
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261225-s23-folded-selfheal"
        bad_full_f = "python3 -c 'import sys, time; time.sleep(0.25); print(\"FOLDED_FULL_ERR\"); sys.exit(1)'"
        good_full_f = "python3 -c 'print(\"FOLDED_HEALED_OK\")'"
        tdir = _setup_s23_gate_repo(ws, tid, "python3 -c 'print(\"fast ok\")'", bad_full_f)
        w_prompts_f: list[str] = []
        r_cnt_f = [0]

        class FoldedSelfHealAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        w_prompts_f.append(prompt)
                        if len(w_prompts_f) == 1:
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'r1'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1"}
                        assert "FOLDED_FULL_ERR" in prompt
                        assert "常规修复回合无需返回" not in prompt
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'r2_fixed'\n", encoding="utf-8")
                        return {
                            "round": 2, "tests_passed": True, "impl_markdown": "r2", "summary": "r2",
                            "updated_full_verify_commands": [good_full_f],
                        }
                    r_cnt_f[0] += 1
                    if r_cnt_f[0] == 1:
                        # Sleep slightly longer than bad_full_f (0.25s) so full_verify finishes before Review returns!
                        await asyncio.sleep(0.45)
                        return {
                            "standards": {
                                "axis": "standards", "passed": False, "p0_issues": [],
                                "p1_issues": [{"location": "app.py:1", "title": "p1", "evidence": "ev", "fix_criteria": "fc"}],
                                "p2_issues": [], "markdown_report": "r1", "summary": "r1",
                            },
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                return _turn()

        _, logs_fold = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "local_gate_mode": "auto",
                "local_gate_parallel_grace_seconds": 0.05,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            FoldedSelfHealAgent,
        )
        assert any("FAIL detected during Review -> folding into Phase 5 Fix" in l for l in logs_fold), logs_fold
        assert any("[Local Gate R2] adopted 1 updated full_verify_commands from Work Agent" in l for l in logs_fold), logs_fold
        assert any("APPROVED with 0 blocking issues at Round 2" in l for l in logs_fold), logs_fold

    # Path 3c: Final-round VETO code fix cannot silently approve -> ESCALATED
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261225-s23-veto-escalate"
        full_e = "python3 -c 'import app, sys, time; time.sleep(0.35); sys.exit(0 if app.greet() == \"changed_late\" else 1)'"
        tdir = _setup_s23_gate_repo(ws, tid, "python3 -c 'print(\"fast ok\")'", full_e)
        w_e = [0]

        class EscalateVetoAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        w_e[0] += 1
                        (ws / "app.py").write_text(f"def greet() -> str:\n    return {'not_ok' if w_e[0] == 1 else 'changed_late'!r}\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }
                return _turn()

        _, logs_esc = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "max_rounds": 1,
                "local_gate_mode": "auto",
                "local_gate_parallel_grace_seconds": 0.05,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            EscalateVetoAgent,
        )
        st_esc = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_esc["status"] == "ESCALATED" and any("vetoed by parallel full_verify" in l for l in logs_esc), (st_esc["status"], logs_esc)

    # Path 4: Cancel slow in-flight full_verify on CHANGES_REQUESTED (fast bounce!) + compact cold reboot plan + serial mode
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261225-s23-cancel-and-compact"
        long_plan = "# Plan\n- AC-1: update greet\n" + ("补充说明" * 1200)
        # Round 1: slow 15s full_verify while R1 returns CHANGES_REQUESTED -> MUST cancel quickly (<3s)!
        # Round 2: Work Agent updates flag file so full_verify finishes fast!
        flag_fast = ws / "r2_fast.flag"
        slow_then_fast = (
            f"python3 -c 'import pathlib, time; "
            f"time.sleep(0.05 if pathlib.Path({json.dumps(str(flag_fast))}).exists() else 15.0)'"
        )
        tdir = _setup_s23_gate_repo(ws, tid, "python3 -c 'print(\"fast ok\")'", slow_then_fast, plan_body=long_plan)
        w_prompts: list[str] = []
        r_turns = [0]

        class CancelAndCompactAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        w_prompts.append(prompt)
                        if len(w_prompts) == 1:
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'r1'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1"}
                        flag_fast.write_text("1", encoding="utf-8")
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'r2'\n", encoding="utf-8")
                        return {"round": 2, "tests_passed": True, "impl_markdown": "r2", "summary": "r2"}
                    r_turns[0] += 1
                    if r_turns[0] == 1:
                        return {
                            "standards": {
                                "axis": "standards", "passed": False, "p0_issues": [],
                                "p1_issues": [{"location": "app.py:1", "title": "fix", "evidence": "ev", "fix_criteria": "fc"}],
                                "p2_issues": [], "markdown_report": "r1", "summary": "r1",
                            },
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    if isinstance(schema, dict) and "standards" in (schema.get("properties") or {}):
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}
                return _turn()

        t0 = time.monotonic()
        _, logs_p4 = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "cache_ttl_seconds": 0,  # Force cold reboot on R2 to verify compact plan summary!
                "local_gate_mode": "auto",
                "local_gate_parallel_grace_seconds": 0.1,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            CancelAndCompactAgent,
        )
        elapsed_p4 = time.monotonic() - t0
        assert elapsed_p4 < 6.0, f"In-flight 15s full_verify should have been cancelled quickly, took {elapsed_p4:.2f}s"
        assert any("cancelling in-flight full_verify" in l for l in logs_p4), logs_p4
        assert len(w_prompts) == 2 and "技术规划摘要" in w_prompts[1] and "完整规划较长，已精简为 AC 摘要" in w_prompts[1]

    # Path 4b: local_gate_mode="serial" waits for full_verify BEFORE Reviewer starts
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        tid = "20261225-s23-serial"
        marker_s = ws / "serial_done.flag"
        full_s = f"python3 -c 'import pathlib, time; time.sleep(0.35); pathlib.Path({json.dumps(str(marker_s))}).write_text(\"ok\")'"
        _setup_s23_gate_repo(ws, tid, "python3 -c 'print(\"fast ok\")'", full_s)
        saw_done_in_rev = []

        class SerialAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'serial'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1"}
                    saw_done_in_rev.append(marker_s.exists())
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }
                return _turn()

        _, logs_ser = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "local_gate_mode": "serial",
                "local_gate_parallel_grace_seconds": 0.05,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            SerialAgent,
        )
        assert saw_done_in_rev == [True], "Serial mode must finish full_verify BEFORE Reviewer starts"
        assert not any("FAST_PASS ->" in l for l in logs_ser), logs_ser

    # 23e: Planner prompt + Docs parity
    for tok in ("只读探索预算纪律", "> 400", "<= 300", "head -n 40", "7,500"):
        assert tok in wf_src, tok
    for rel_doc, tokens in (
        ("rules/handoff-protocol.md", ("local_gate_mode", "local_gate_parallel_grace_seconds", "new_file_inline_max_chars", "prod_func_context_max_chars", "target_range_max_file_chars", "未注入的目标锚点清单")),
        ("skills/agy-pdd/references/workflow-reference.md", ("local_gate_mode", "local_gate_parallel_grace_seconds", "new_file_inline_max_chars", "prod_func_context_max_chars", "target_range_context_lines", "target_range_max_total_chars")),
        ("skills/plan-handoff/SKILL.md", ("只读探索预算纪律", "> 400", "head -n 40", "7.5k")),
        ("skills/impl-handoff/SKILL.md", ("14k", "32k", "未注入的目标锚点清单")),
        ("skills/review-handoff/SKILL.md", ("COMPLETE", "24k", "生产变更函数完整上下文")),
        ("agents/planner-reviewer.md", ("只读探索预算纪律", "COMPLETE", "生产变更函数完整上下文")),
        ("agents/code-implementer.md", ("未注入的目标锚点清单",)),
    ):
        txt = (PLUGIN_ROOT / rel_doc).read_text(encoding="utf-8")
        for tok in tokens:
            assert tok in txt, (rel_doc, tok)


def run_workflow_v222_cross_session_prefix_cache_tests() -> None:
    """Scenario 24: #5 Cross-session system prefix cache tracking, warm same-family reuse,
    P2 work downgrade guard, Plan Critic/p2_reviewer/Committer warm reuse & cold_start_cache telemetry."""
    import ast
    import datetime as dt_mod
    import importlib.util
    import math as math_mod
    import os
    import time as time_mod

    spec = importlib.util.spec_from_file_location("mcp_srv_s24", str(PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"))
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    tree = ast.parse(wf_src)
    helper_ns: dict = {"dt": dt_mod, "math": math_mod, "re": re, "time": time_mod}
    target_assigns = {"_MODEL_EFFORT_RANKS", "_MODEL_DISPLAY_RE"}
    target_funcs = {
        "_parse_epoch_ts",
        "_record_model_activity",
        "_get_model_warm_age_seconds",
        "_is_model_prefix_warm",
        "_parse_model_family_effort",
        "_select_warm_same_family_model",
    }
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            if names & target_assigns:
                exec(compile(ast.Module(body=[node], type_ignores=[]), "agy_pdd_workflow.py", "exec"), helper_ns)
        elif isinstance(node, ast.FunctionDef) and node.name in target_funcs:
            exec(compile(ast.Module(body=[node], type_ignores=[]), "agy_pdd_workflow.py", "exec"), helper_ns)

    # 24a. Pure helper unit tests (parsing, monotonic timestamps, warm checks, same-family selection guards)
    assert helper_ns["_parse_epoch_ts"](1000) == 1000.0
    assert helper_ns["_parse_epoch_ts"]("1000.5") == 1000.5
    assert helper_ns["_parse_epoch_ts"]("2026-12-24T15:27:14Z") is not None
    assert helper_ns["_parse_epoch_ts"](True) is None
    assert helper_ns["_parse_epoch_ts"](float("nan")) is None
    assert helper_ns["_parse_epoch_ts"](-1.0) is None
    assert helper_ns["_parse_epoch_ts"]("not-a-ts") is None

    act: dict[str, float] = {}
    helper_ns["_record_model_activity"](act, "Gemini Helium (High)", now_epoch=1000.0)
    helper_ns["_record_model_activity"](act, "Gemini Helium (High)", now_epoch=950.0)  # monotonic guard
    helper_ns["_record_model_activity"](act, "0-token-work-agent", now_epoch=1010.0)
    helper_ns["_record_model_activity"](act, "inherit", now_epoch=1010.0)
    helper_ns["_record_model_activity"](act, "unknown", now_epoch=1010.0)
    assert act == {"Gemini Helium (High)": 1000.0}, act

    assert helper_ns["_get_model_warm_age_seconds"](act, "Gemini Helium (High)", now_epoch=1120.5) == 120.5
    assert helper_ns["_get_model_warm_age_seconds"](act, "Gemini Helium (High)", now_epoch=995.0) == 0.0  # clock skew clamp
    assert helper_ns["_is_model_prefix_warm"](act, "Gemini Helium (High)", 180, now_epoch=1179.9)[0] is True
    assert helper_ns["_is_model_prefix_warm"](act, "Gemini Helium (High)", 180, now_epoch=1180.0)[0] is False
    assert helper_ns["_is_model_prefix_warm"](act, "Gemini Helium (High)", 0, now_epoch=1001.0)[0] is False

    assert helper_ns["_parse_model_family_effort"]("Gemini Helium (High)") == ("Gemini Helium", 3)
    assert helper_ns["_parse_model_family_effort"]("Gemini Neon (XHigh)") == ("Gemini Neon", 4)
    assert helper_ns["_parse_model_family_effort"]("flash") == ("", 0)
    assert helper_ns["_parse_model_family_effort"]("0-token-template") == ("", 0)

    # Same-family selection: disabled, default_already_warm, lowest-effort preference, never cross family/downgrade/XHigh
    m_sel, info_sel = helper_ns["_select_warm_same_family_model"](act, "Gemini Helium (Low)", 0, now_epoch=1010.0)
    assert m_sel == "Gemini Helium (Low)" and info_sel["reason"] == "disabled"

    act_multi = {
        "Gemini Helium (High)": 1050.0,
        "Gemini Helium (Medium)": 1020.0,
        "Gemini Neon (XHigh)": 1090.0,
    }
    m_pref, info_pref = helper_ns["_select_warm_same_family_model"](act_multi, "Gemini Helium (Low)", 180, now_epoch=1100.0)
    assert m_pref == "Gemini Helium (Medium)" and info_pref["reused"] is True and info_pref["same_as_default"] is False, (m_pref, info_pref)

    # Default already warm stays on default
    m_stay, info_stay = helper_ns["_select_warm_same_family_model"](act_multi, "Gemini Helium (Medium)", 180, now_epoch=1100.0)
    assert m_stay == "Gemini Helium (Medium)" and info_stay["reason"] == "default_already_warm"

    # Never upgrade to XHigh (max_effort_rank=3)
    m_nox, info_nox = helper_ns["_select_warm_same_family_model"](act_multi, "Gemini Neon (Medium)", 180, now_epoch=1100.0)
    assert m_nox == "Gemini Neon (Medium)" and info_nox["reused"] is False, (m_nox, info_nox)

    # Never cross family (Neon warm cannot pull Helium) & never downgrade effort (Medium warm cannot downgrade High)
    act_neon_only = {"Gemini Neon (High)": 1090.0, "Gemini Helium (Medium)": 1095.0}
    m_nc, _ = helper_ns["_select_warm_same_family_model"]({"Gemini Neon (High)": 1090.0}, "Gemini Helium (Low)", 180, now_epoch=1100.0)
    assert m_nc == "Gemini Helium (Low)"
    m_nd, _ = helper_ns["_select_warm_same_family_model"](act_neon_only, "Gemini Helium (High)", 180, now_epoch=1100.0)
    assert m_nd == "Gemini Helium (High)"

    def _setup_s24_repo(ws: Path, tid: str, tier: str = "M", profile: str = "balanced", rem: Path | None = None) -> Path:
        _init_temp_git_repo(ws)
        if rem is not None:
            subprocess.run(["git", "init", "--bare", "-q", str(rem)], check=True)
            subprocess.run(["git", "remote", "add", "origin", str(rem)], cwd=str(ws), check=True)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), check=True, capture_output=True, text=True).stdout.strip()
        br = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), check=True, capture_output=True, text=True).stdout.strip()
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: update greet\n", encoding="utf-8")
        (tdir / "state.json").write_text(json.dumps({
            "task_id": tid,
            "title": "s24",
            "requirement": "update greet helper",
            "tier": tier,
            "profile": profile,
            "status": "READY_FOR_IMPL",
            "git_baseline": {"is_git_repo": True, "base_head": head, "branch": br, "initial_dirty_files": ["pre_dirty.txt"]},
            "plan_contract": {
                "ac_ids": ["AC-1"],
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -c 'print(1)'"],
                "full_verify_commands": ["python3 -c 'print(1)'"],
                "parallel_groups": [],
            },
            "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
        }, ensure_ascii=False), encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(json.dumps({"task_id": tid, "state_path": str(tdir / "state.json")}), encoding="utf-8")
        return tdir

    def _write_tx(app_dir: Path, cid: str, rows: list[tuple[int, int]]) -> None:
        p = app_dir / "brain" / cid / ".system_generated" / "logs"
        p.mkdir(parents=True, exist_ok=True)
        (p / "transcript.jsonl").write_text(
            "\n".join(json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": i, "cache_read_tokens": c}) for i, c in rows) + "\n",
            encoding="utf-8",
        )

    # 24b. E2E warm P2 continuation: skips P2 work downgrade, reuses warm Neon (High) p2_reviewer, records cold_start_cache
    with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as app_tmp:
        ws, app_dir = Path(ws_tmp), Path(app_tmp)
        tid = "20261225-s24-warm-p2"
        tdir = _setup_s24_repo(ws, tid, tier="M", profile="balanced")
        old_env = os.environ.get("AGY_APP_DATA_DIR")
        os.environ["AGY_APP_DATA_DIR"] = str(app_dir)
        try:
            _write_tx(app_dir, "s24-r1-w", [(44000, 0), (5000, 44000)])
            _write_tx(app_dir, "s24-r1-r", [(50000, 0)])
            _write_tx(app_dir, "s24-p2-w", [(15186, 29492), (3000, 44678)])
            _write_tx(app_dir, "s24-p2-r", [(12000, 28000)])

            class R1WarmSeedAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = model
                    self.conversation_id = "s24-r1-w" if "Work" in role else "s24-r1-r"

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'hello'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "r1", "summary": "r1"}
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["app.py:1 — add docstring", "app.py:2 — tidy literal"], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    return _turn()

            _exec_workflow({"task_id": tid, "skip_plan": True, "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False}, ws, R1WarmSeedAgent)
            st_r1 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert "Gemini Helium (High)" in st_r1.get("model_last_active_at", {}), st_r1
            assert "Gemini Neon (High)" in st_r1.get("model_last_active_at", {}), st_r1

            seen_p2_models: dict[str, str] = {}

            class P2WarmReuseAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = str(model)
                    self.conversation_id = "s24-p2-w" if "Work" in role else "s24-p2-r"
                    if "Work Agent" in role:
                        seen_p2_models["work"] = self.model
                    elif "Reviewer" in role:
                        seen_p2_models["reviewer"] = self.model

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Greet.\"\"\"\n    return 'hello'\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "p2", "summary": "p2"}
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    return _turn()

            _, logs_warm = _exec_workflow(
                {"task_id": tid, "p2_fix_all": True, "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws, P2WarmReuseAgent,
            )
            st_warm = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert seen_p2_models == {"work": "Gemini Helium (High)", "reviewer": "Gemini Neon (High)"}, seen_p2_models
            assert st_warm["p2_work_downgraded"] is False
            assert st_warm["p2_work_downgrade_reason"] == "skipped_warm_prefix_cache"
            assert st_warm["primary_implementer_model"] == "Gemini Helium (High)"
            decisions = st_warm["metrics"]["prefix_cache_decisions"]
            assert {d["stage"] for d in decisions} == {"p2_work_downgrade", "p2_reviewer"}, decisions
            assert st_warm["metrics"]["cold_start_cache"] == 57492, st_warm["metrics"]
            assert any("prefix_cache=29492" in l for l in logs_warm), logs_warm
            assert any("[Prefix Cache Guard]" in l for l in logs_warm), logs_warm
            assert any("[Prefix Cache Reuse] Phase 4 p2_reviewer" in l for l in logs_warm), logs_warm
            fin_warm = [l for l in logs_warm if l.startswith("FINAL_SUMMARY:")][0]
            assert "cold_start_cache=57492" in fin_warm, fin_warm

            # Cold expiry (>180s) -> normal P2 work downgrade + default Neon (Medium) p2_reviewer
            st_cold_seed = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            old_ts = round(time_mod.time() - 360.0, 3)
            st_cold_seed["status"] = "APPROVED"
            st_cold_seed["last_review"] = {"round": 1, "verdict": "APPROVED", "p0_count": 0, "p1_count": 0, "p2_count": 1, "p2_issues": ["app.py:1 — nit"], "review_path": ""}
            st_cold_seed["model_last_active_at"] = {"Gemini Helium (High)": old_ts, "Gemini Neon (High)": old_ts}
            (tdir / "state.json").write_text(json.dumps(st_cold_seed, ensure_ascii=False), encoding="utf-8")
            seen_p2_models.clear()
            _exec_workflow(
                {"task_id": tid, "p2_fix_all": True, "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws, P2WarmReuseAgent,
            )
            st_cold = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert seen_p2_models == {"work": "Gemini Helium (Medium)", "reviewer": "Gemini Neon (Medium)"}, seen_p2_models
            assert st_cold["p2_work_downgraded"] is True and st_cold["p2_work_downgrade_reason"] == "count"

            # Explicit p2_reviewer_model override & target-already-warm Medium both respected
            now_ts = round(time_mod.time() - 15.0, 3)
            st_ov_seed = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            st_ov_seed["status"] = "APPROVED"
            st_ov_seed["last_review"] = {"round": 1, "verdict": "APPROVED", "p0_count": 0, "p1_count": 0, "p2_count": 1, "p2_issues": ["app.py:1 — nit"], "review_path": ""}
            st_ov_seed["model_last_active_at"] = {
                "Gemini Helium (High)": now_ts,
                "Gemini Helium (Medium)": now_ts,
                "Gemini Neon (High)": now_ts,
            }
            (tdir / "state.json").write_text(json.dumps(st_ov_seed, ensure_ascii=False), encoding="utf-8")
            seen_p2_models.clear()
            _exec_workflow(
                {"task_id": tid, "p2_fix_all": True, "p2_reviewer_model": "Gemini Neon (Medium)", "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws, P2WarmReuseAgent,
            )
            st_ov = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            assert seen_p2_models == {"work": "Gemini Helium (Medium)", "reviewer": "Gemini Neon (Medium)"}, seen_p2_models
            assert st_ov["p2_work_downgraded"] is True
        finally:
            if old_env is None:
                os.environ.pop("AGY_APP_DATA_DIR", None)
            else:
                os.environ["AGY_APP_DATA_DIR"] = old_env

    # 24c. E2E Phase 6 1-shot Committer warm same-family reuse (prefers Medium over High, respects explicit override & auto_commit=False)
    for case_name, seed_warm_medium, extra_cm_args, expect_cm_model in (
        ("warm_high", False, {}, "Gemini Helium (High)"),
        ("prefer_warm_medium", True, {}, "Gemini Helium (Medium)"),
        ("explicit_override", False, {"commit_model": "Gemini Helium (Low)"}, "Gemini Helium (Low)"),
        ("auto_commit_disabled", False, {"auto_commit": False, "auto_push": False}, None),
    ):
        with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as rem_tmp:
            ws, rem = Path(ws_tmp), Path(rem_tmp)
            tid = f"20261225-s24-cm-{case_name}"
            tdir = _setup_s24_repo(ws, tid, tier="M", profile="balanced", rem=rem)
            if seed_warm_medium:
                st0 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
                st0["model_last_active_at"] = {"Gemini Helium (Medium)": round(time_mod.time() - 10.0, 3)}
                (tdir / "state.json").write_text(json.dumps(st0, ensure_ascii=False), encoding="utf-8")
            cm_models_seen: list[str] = []

            class CmWarmAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = str(model)
                    if "Committer" in role:
                        cm_models_seen.append(self.model)

                def __await__(self):
                    async def _run():
                        return {"commit_type": "feat", "scope": "缓存", "subject": f"复用温模型提交 {case_name}", "body": ""}
                    return _run().__await__()

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text(f"def greet() -> str:\n    return '{case_name}'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        }
                    return _turn()

            _, logs_cm = _exec_workflow(
                {"task_id": tid, "skip_plan": True, "run_local_gate": False, "commit_mode": "llm", "auto_cleanup": False, **extra_cm_args},
                ws, CmWarmAgent,
            )
            st_cm = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
            if expect_cm_model is None:
                assert cm_models_seen == [], (case_name, cm_models_seen)
                assert not any(d["stage"] == "committer" for d in st_cm["metrics"]["prefix_cache_decisions"])
            else:
                assert cm_models_seen == [expect_cm_model], (case_name, cm_models_seen)
                assert st_cm["closeout"]["commit_model"] == expect_cm_model, st_cm["closeout"]
                assert st_cm["metrics"]["phases"]["committer"]["model"] == expect_cm_model
                if case_name != "explicit_override":
                    assert any(d["stage"] == "committer" and d["to_model"] == expect_cm_model for d in st_cm["metrics"]["prefix_cache_decisions"])
                    assert any("[Prefix Cache Reuse] Phase 6 Committer" in l for l in logs_cm)
                else:
                    assert not any(d["stage"] == "committer" for d in st_cm["metrics"]["prefix_cache_decisions"])

    # 24d. E2E Tier L Plan Critic warm same-family reuse (balanced reuses warm Neon High; economy & override keep default)
    for lc_name, prof, extra_lc, expect_critic in (
        ("balanced_warm", "balanced", {}, "Gemini Neon (High)"),
        ("economy_skip", "economy", {}, "Gemini Neon (Low)"),
        ("explicit_override", "balanced", {"plan_critic_model": "Gemini Neon (Medium)"}, "Gemini Neon (Medium)"),
    ):
        with tempfile.TemporaryDirectory() as ws_tmp:
            ws = Path(ws_tmp)
            _init_temp_git_repo(ws)
            critic_models: list[str] = []

            class LCriticWarmAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = str(model)
                    if "Plan Critic" in role:
                        critic_models.append(self.model)

                def _exec(self, prompt_text: str) -> dict:
                    if "Scout" in self.role:
                        return {"focus": self.role, "relevant_files": ["app.py"], "key_symbols": ["greet"], "test_commands": ["python3 -c 'print(1)'"], "brief_markdown": "ok"}
                    if "Planner" in self.role:
                        return {
                            "plan_markdown": "# Plan\n- [ ] AC-1: secure refactor\n",
                            "recommended_tier": "L",
                            "planned_files": ["app.py"],
                            "fast_verify_commands": ["python3 -c 'print(1)'"],
                            "full_verify_commands": ["python3 -c 'print(1)'"],
                            "parallel_groups": [],
                            "summary": "plan",
                        }
                    if "Plan Critic" in self.role:
                        return {"approved": True, "critical_gaps": [], "addendum_markdown": ""}
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'l-tier'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    axis = "standards" if "Standards" in self.role else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                def __await__(self):
                    async def _run():
                        return self._exec("")
                    return _run().__await__()

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        return self._exec(prompt)
                    return _turn()

            _exec_workflow(
                {"requirement": "核心安全鉴权架构重构", "tier": "L", "profile": prof, "enable_plan_critique": True, "run_local_gate": False, "auto_commit": False, "auto_push": False, "auto_cleanup": False, **extra_lc},
                ws, LCriticWarmAgent,
            )
            assert critic_models == [expect_critic], (lc_name, critic_models)

    # 24e. MCP init_workflow default parity + Doc parity + SKILL.md < 24KB strict limit
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        _init_temp_git_repo(ws)
        init_res = mcp_mod.tool_init_workflow({"workspace_path": str(ws), "requirement": "s24 parity"})
        assert init_res["state"]["context_policy"]["cross_session_prefix_cache_ttl_seconds"] == 180

    for rel_doc, tokens in (
        ("rules/handoff-protocol.md", ("cross_session_prefix_cache_ttl_seconds", "model_last_active_at", "skipped_warm_prefix_cache", "cold_start_cache", "prefix_cache_decisions")),
        ("skills/agy-pdd/references/workflow-reference.md", ("cross_session_prefix_cache_ttl_seconds", "model_last_active_at", "cold_start_cache")),
    ):
        txt = (PLUGIN_ROOT / rel_doc).read_text(encoding="utf-8")
        for tok in tokens:
            assert tok in txt, (rel_doc, tok)
    assert (PLUGIN_ROOT / "skills" / "agy-pdd" / "SKILL.md").stat().st_size < 16 * 1024, "SKILL.md must stay lean under 16KB!"
    assert (PLUGIN_ROOT / "rules" / "handoff-protocol.md").stat().st_size < 24_000, "handoff-protocol.md must stay under 24,000 bytes!"


def run_workflow_git_baseline_overlap_tests() -> None:
    """Scenario 25: Verify git_baseline initial_dirty_hashes & HEAD-drift overlap inclusion across
    workflow diff capture, MCP capture_git_summary, save_impl_handoff, and finalize_workflow."""
    import os

    wf_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = wf_path.read_text(encoding="utf-8")
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_overlap_s25", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    ns: dict[str, Any] = {"WORKSPACES": [], "ARGS": {}, "phase": lambda *_a, **_kw: None, "log": lambda *_a, **_kw: None}
    exec(compile(prefix_src, str(wf_path), "exec"), ns)

    wf_hash = ns["_hash_workspace_file"]
    wf_baseline = ns["_capture_git_baseline"]
    wf_capture = ns["_capture_task_diff_bundle"]
    wf_known = ns["_collect_known_task_files"]

    # 25a (AC-1): _hash_workspace_file edge cases + baseline hash parity
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "tracked_mod.py").write_text("v = 1\n", encoding="utf-8")
        (ws / "tracked_del.py").write_text("bye = 1\n", encoding="utf-8")
        (ws / "sub_dir").mkdir()
        (ws / "sub_dir" / "nested.txt").write_text("nested\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "base s25"], cwd=ws, check=True)

        (ws / "tracked_mod.py").write_text("v = 2\n", encoding="utf-8")
        (ws / "tracked_del.py").unlink()
        (ws / "untracked.txt").write_text("draft-1\n", encoding="utf-8")
        (ws / "link_ok").symlink_to("tracked_mod.py")
        (ws / "link_broken").symlink_to("missing_target.py")
        unreadable_path = ws / "secret_unreadable.txt"
        unreadable_path.write_text("cant-read\n", encoding="utf-8")
        check_unreadable = hasattr(os, "geteuid") and os.geteuid() != 0
        if check_unreadable:
            os.chmod(unreadable_path, 0)
        try:
            assert wf_hash(ws, "tracked_del.py") == "deleted"
            assert mcp_mod._hash_workspace_file(ws, "tracked_del.py") == "deleted"
            assert wf_hash(ws, "sub_dir") == "dir"
            assert mcp_mod._hash_workspace_file(ws, "sub_dir") == "dir"
            assert wf_hash(ws, "link_ok").startswith("symlink:")
            assert wf_hash(ws, "link_broken").startswith("symlink:")
            assert wf_hash(ws, "link_ok") == mcp_mod._hash_workspace_file(ws, "link_ok")
            assert wf_hash(ws, "link_broken") == mcp_mod._hash_workspace_file(ws, "link_broken")
            assert wf_hash(ws, "../escape.py") == "unreadable"
            assert len(wf_hash(ws, "tracked_mod.py")) == 64
            assert wf_hash(ws, "tracked_mod.py") == mcp_mod._hash_workspace_file(ws, "tracked_mod.py")
            if check_unreadable:
                assert wf_hash(ws, "secret_unreadable.txt") == "unreadable"
                assert mcp_mod._hash_workspace_file(ws, "secret_unreadable.txt") == "unreadable"

            b_wf = wf_baseline(ws)
            b_mcp = mcp_mod.capture_git_baseline(ws)
            assert b_wf["base_head"] == b_mcp["base_head"] and b_wf["base_head"]
            assert b_wf["initial_dirty_files"] == b_mcp["initial_dirty_files"]
            assert b_wf["initial_dirty_hashes"] == b_mcp["initial_dirty_hashes"]
            assert b_wf["initial_dirty_hashes"]["tracked_del.py"] == "deleted"
            assert b_wf["initial_dirty_hashes"]["link_broken"].startswith("symlink:")
            assert b_wf["initial_dirty_hashes"]["link_ok"].startswith("symlink:")
            assert "untracked.txt" in b_wf["initial_dirty_hashes"]
            if check_unreadable:
                assert b_wf["initial_dirty_hashes"]["secret_unreadable.txt"] == "unreadable"
        finally:
            if check_unreadable and unreadable_path.exists():
                os.chmod(unreadable_path, 0o600)

    # 25b (AC-2 & AC-3): Unrelated dirty isolation + secondary edit/delete/recreate/untracked + MCP save_impl/finalize
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "overlap.py").write_text("x = 1\n", encoding="utf-8")
        (ws / "del_then_recreate.py").write_text("orig = 1\n", encoding="utf-8")
        (ws / "mod_then_del.py").write_text("keep = 1\n", encoding="utf-8")
        (ws / "unrelated.py").write_text("u = 1\n", encoding="utf-8")
        (ws / "other.py").write_text("o = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init 25b"], cwd=ws, check=True)

        # Initial dirty state
        (ws / "overlap.py").write_text("x = 2\n", encoding="utf-8")
        (ws / "del_then_recreate.py").unlink()
        (ws / "mod_then_del.py").write_text("keep = 2\n", encoding="utf-8")
        (ws / "unrelated.py").write_text("u = 2\n", encoding="utf-8")
        (ws / "draft.txt").write_text("d1\n", encoding="utf-8")
        (ws / "unrelated_ut.txt").write_text("uu1\n", encoding="utf-8")

        tid = "20261225-overlap-25b"
        init_res = mcp_mod.tool_init_workflow({"workspace_path": str(ws), "task_id": tid, "requirement": "overlap test"})
        state_path = Path(init_res["state_path"])
        st = json.loads(state_path.read_text(encoding="utf-8"))
        bl = st["git_baseline"]
        assert "initial_dirty_hashes" in bl and bl["initial_dirty_hashes"]["del_then_recreate.py"] == "deleted"

        # Before any task edit -> all dirty files excluded
        d0 = wf_capture(ws, bl["initial_dirty_files"], git_baseline=bl)
        m0 = mcp_mod.capture_git_summary(ws, bl["initial_dirty_files"], git_baseline=bl)
        assert d0["changed_files"] == [] and d0["untracked_files"] == [] and d0["overlap_included_files"] == []
        assert m0["changed_files"] == [] and m0["untracked_files"] == [] and m0["overlap_included_files"] == []

        # Task edits: modify overlap.py, recreate del_then_recreate.py, delete mod_then_del.py, modify draft.txt
        (ws / "overlap.py").write_text("x = 3\n", encoding="utf-8")
        (ws / "del_then_recreate.py").write_text("recreated = True\n", encoding="utf-8")
        (ws / "mod_then_del.py").unlink()
        (ws / "draft.txt").write_text("d2\n", encoding="utf-8")

        d1 = wf_capture(ws, bl["initial_dirty_files"], git_baseline=bl)
        m1 = mcp_mod.capture_git_summary(ws, bl["initial_dirty_files"], git_baseline=bl)
        expected_ov = ["del_then_recreate.py", "draft.txt", "mod_then_del.py", "overlap.py"]
        assert d1["overlap_included_files"] == expected_ov, d1
        assert m1["overlap_included_files"] == expected_ov, m1
        assert d1["head_drifted"] is False and m1["head_drifted"] is False
        for f in expected_ov:
            assert d1["overlap_reasons"][f] == "hash_changed", d1
            assert f in d1["changed_files"] and f in m1["changed_files"]
        assert "draft.txt" in d1["untracked_files"] and "draft.txt" in m1["untracked_files"]
        assert "unrelated.py" not in d1["changed_files"] and "unrelated_ut.txt" not in d1["untracked_files"]
        assert "unrelated.py" not in m1["changed_files"] and "unrelated_ut.txt" not in m1["untracked_files"]
        assert "overlap.py" in d1["full_patch"] and "unrelated.py" not in d1["full_patch"]

        # Save impl handoff -> appendix lists overlap files
        impl_res = mcp_mod.tool_save_impl_handoff({
            "workspace_path": str(ws),
            "task_id": tid,
            "content": "implemented overlap fixes",
            "tests_passed": True,
        })
        impl_txt = Path(impl_res["impl_handoff_path"]).read_text(encoding="utf-8")
        assert "重叠脏文件已纳入本任务范围" in impl_txt, impl_txt
        for f in expected_ov:
            assert f"`{f}` (`hash_changed`)" in impl_txt, impl_txt

        # Commit unrelated file other.py (HEAD drifts) -> unrelated dirty files MUST remain isolated
        # even if listed in known_task_files (P2-1: base_hash present & diff_ok=True & hash unchanged)
        (ws / "other.py").write_text("o = 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "other.py"], cwd=ws, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "concurrent other"], cwd=ws, check=True)
        d2 = wf_capture(ws, bl["initial_dirty_files"], git_baseline=bl, known_task_files=["./unrelated.py"])
        m2 = mcp_mod.capture_git_summary(ws, bl["initial_dirty_files"], git_baseline=bl, known_task_files=["./unrelated.py"])
        assert d2["head_drifted"] is True and m2["head_drifted"] is True
        assert "unrelated.py" not in d2["changed_files"] and "unrelated_ut.txt" not in d2["untracked_files"]
        assert "unrelated.py" not in m2["changed_files"] and "unrelated_ut.txt" not in m2["untracked_files"]
        assert d2["overlap_reasons"]["overlap.py"] == "head_drifted+hash_changed"

        # P2-2: finalize_workflow COMMIT_FAILED branches preserve overlap_meta diagnostics
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["status"] = "APPROVED"
        state_path.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        orig_run_git_raw = mcp_mod._run_git_raw
        for fail_cmd in ("add", "commit"):
            def _fail_git_raw(ws_arg, args, timeout=60, _fc=fail_cmd):
                if args and args[0] == _fc:
                    return 1, "", f"simulated {_fc} failure"
                return orig_run_git_raw(ws_arg, args, timeout=timeout)
            mcp_mod._run_git_raw = _fail_git_raw
            try:
                fin_fail = mcp_mod.tool_finalize_workflow({
                    "workspace_path": str(ws),
                    "task_id": tid,
                    "auto_commit": True,
                    "auto_push": False,
                    "auto_cleanup": True,
                    "commit_message": "fix(测试): 验证 COMMIT_FAILED 保留 overlap_meta",
                })
            finally:
                mcp_mod._run_git_raw = orig_run_git_raw
            assert fin_fail["ok"] is False and fin_fail["status"] == "COMMIT_FAILED", fin_fail
            assert fin_fail["overlap_included_files"] == expected_ov, fin_fail
            assert fin_fail["head_drifted"] is True, fin_fail
            assert fin_fail["overlap_reasons"]["overlap.py"] == "head_drifted+hash_changed", fin_fail

        # Finalize commits overlap files and leaves unrelated.py / unrelated_ut.txt untouched
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["status"] = "APPROVED"
        state_path.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        fin = mcp_mod.tool_finalize_workflow({
            "workspace_path": str(ws),
            "task_id": tid,
            "auto_commit": True,
            "auto_push": False,
            "auto_cleanup": True,
            "commit_message": "fix(测试): 验证重叠脏文件自动纳入提交",
        })
        assert fin["ok"] is True and fin["committed"] is True, fin
        assert fin["overlap_included_files"] == expected_ov, fin
        assert fin["head_drifted"] is True
        show_files = subprocess.run(
            ["git", "show", "--name-only", "--pretty=format:", "HEAD"],
            cwd=ws, capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        assert sorted(show_files) == expected_ov, show_files
        rem_status = subprocess.run(
            ["git", "status", "--porcelain", "-uall"],
            cwd=ws, capture_output=True, text=True, check=True,
        ).stdout
        assert "unrelated.py" in rem_status and "unrelated_ut.txt" in rem_status, rem_status

    # 25c (AC-4): Concurrent commit of overlap file -> HEAD drift -> re-edit (both changed bytes AND same bytes)
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "overlap.py").write_text("val = 1\n", encoding="utf-8")
        (ws / "unrelated.py").write_text("u = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init 25c"], cwd=ws, check=True)

        # Initial dirty state: overlap v1, unrelated u1
        (ws / "overlap.py").write_text("val = 'dirty_v1'\n", encoding="utf-8")
        (ws / "unrelated.py").write_text("u = 'unrelated_dirty'\n", encoding="utf-8")
        bl = wf_baseline(ws)

        # Concurrent task commits overlap.py (v2) while unrelated.py stays dirty
        (ws / "overlap.py").write_text("val = 'committed_v2'\n", encoding="utf-8")
        subprocess.run(["git", "add", "overlap.py"], cwd=ws, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "concurrent overlap commit"], cwd=ws, check=True)

        # Case 1: our task edits overlap.py back to exact bytes of dirty_v1
        (ws / "overlap.py").write_text("val = 'dirty_v1'\n", encoding="utf-8")
        d_same = wf_capture(ws, bl["initial_dirty_files"], git_baseline=bl)
        assert d_same["head_drifted"] is True
        assert d_same["overlap_included_files"] == ["overlap.py"], d_same
        assert d_same["overlap_reasons"]["overlap.py"] == "head_drifted+committed_and_modified", d_same
        assert "unrelated.py" not in d_same["changed_files"]

        # Case 2: our task edits overlap.py to new bytes v3
        (ws / "overlap.py").write_text("val = 'task_v3'\n", encoding="utf-8")
        d_new = wf_capture(ws, bl["initial_dirty_files"], git_baseline=bl)
        assert d_new["overlap_included_files"] == ["overlap.py"], d_new
        assert d_new["overlap_reasons"]["overlap.py"] == "head_drifted+hash_changed", d_new
        assert "unrelated.py" not in d_new["changed_files"]

    # 25d (AC-5): Legacy state.json missing initial_dirty_hashes + unreachable base_head degradation
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "overlap.py").write_text("a = 1\n", encoding="utf-8")
        (ws / "planned_dirty.py").write_text("p = 1\n", encoding="utf-8")
        (ws / "unrelated.py").write_text("u = 1\n", encoding="utf-8")
        (ws / "other.py").write_text("o = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init 25d"], cwd=ws, check=True)

        (ws / "overlap.py").write_text("a = 2\n", encoding="utf-8")
        (ws / "planned_dirty.py").write_text("p = 2\n", encoding="utf-8")
        (ws / "unrelated.py").write_text("u = 2\n", encoding="utf-8")
        bl_full = wf_baseline(ws)
        bl_legacy = {k: v for k, v in bl_full.items() if k != "initial_dirty_hashes"}
        assert "initial_dirty_hashes" not in bl_legacy

        # No drift -> all initial dirty stay isolated
        d_leg0 = wf_capture(ws, bl_legacy["initial_dirty_files"], git_baseline=bl_legacy, known_task_files=["new:planned_dirty.py"])
        assert d_leg0["changed_files"] == [] and d_leg0["head_drifted"] is False

        # HEAD drifts via committing other.py + overlap.py
        (ws / "other.py").write_text("o = 2\n", encoding="utf-8")
        (ws / "overlap.py").write_text("a = 3\n", encoding="utf-8")
        subprocess.run(["git", "add", "other.py", "overlap.py"], cwd=ws, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "concurrent legacy drift"], cwd=ws, check=True)
        (ws / "overlap.py").write_text("a = 4\n", encoding="utf-8")

        fake_state = {"plan_contract": {"planned_files": ["new:planned_dirty.py"]}, "last_impl": {"changed_files": []}}
        known = wf_known(fake_state)
        assert known == ["planned_dirty.py"], known
        d_leg1 = wf_capture(ws, bl_legacy["initial_dirty_files"], git_baseline=bl_legacy, known_task_files=known)
        m_leg1 = mcp_mod.capture_git_summary(ws, bl_legacy["initial_dirty_files"], git_baseline=bl_legacy, known_task_files=known)
        assert d_leg1["overlap_included_files"] == ["overlap.py", "planned_dirty.py"], d_leg1
        assert m_leg1["overlap_included_files"] == ["overlap.py", "planned_dirty.py"], m_leg1
        assert d_leg1["overlap_reasons"]["overlap.py"] == "head_drifted+committed_and_modified"
        assert d_leg1["overlap_reasons"]["planned_dirty.py"] == "head_drifted+known_task_file"
        assert "unrelated.py" not in d_leg1["changed_files"] and "unrelated.py" not in m_leg1["changed_files"]

        # Unreachable base_head gracefully degrades (no crash, hash_changed still works,
        # and diff_ok=False falls back to known_task_file inclusion with ./ normalization)
        bl_bad = dict(bl_full)
        bl_bad["base_head"] = "0" * 40
        d_bad = wf_capture(ws, bl_bad["initial_dirty_files"], git_baseline=bl_bad)
        assert d_bad["head_drifted"] is True
        assert "overlap.py" in d_bad["overlap_included_files"]
        assert d_bad["overlap_reasons"]["overlap.py"] == "head_drifted+hash_changed"
        assert "unrelated.py" not in d_bad["changed_files"]

        d_bad_known = wf_capture(ws, bl_bad["initial_dirty_files"], git_baseline=bl_bad, known_task_files=["./planned_dirty.py"])
        m_bad_known = mcp_mod.capture_git_summary(ws, bl_bad["initial_dirty_files"], git_baseline=bl_bad, known_task_files=["./planned_dirty.py"])
        assert d_bad_known["overlap_reasons"]["planned_dirty.py"] == "head_drifted+known_task_file", d_bad_known
        assert m_bad_known["overlap_reasons"]["planned_dirty.py"] == "head_drifted+known_task_file", m_bad_known

        # P2-3: _normalize_rel_path strips leading ./ and .\ consistently
        for norm_fn in (ns["_normalize_rel_path"], mcp_mod._normalize_rel_path):
            assert norm_fn("./scripts/foo.py") == "scripts/foo.py"
            assert norm_fn("././scripts/foo.py") == "scripts/foo.py"
            assert norm_fn(r".\scripts\foo.py") == "scripts/foo.py"
            assert norm_fn("/./scripts/foo.py/") == "scripts/foo.py"
            assert norm_fn("./") == ""
            assert norm_fn(".gitignore") == ".gitignore"


def run_benchmark_integrity_tests() -> None:
    """0-Token, offline benchmark integrity checks (T-11)."""
    import io
    import unittest

    plugin_root_str = str(PLUGIN_ROOT)
    if plugin_root_str not in sys.path:
        sys.path.insert(0, plugin_root_str)

    from benchmarks.engine import (
        DEFAULT_CASES_DIR,
        DEFAULT_FIXTURE_REPO_DIR,
        DEFAULT_PRICING_PATH,
        cleanup_workspace,
        load_pricing_config,
        prepare_fixture_repo,
        run_hidden_tests,
        validate_case_spec,
    )

    # Check 1: pricing.json and all 6 case.json contracts
    pricing = load_pricing_config(DEFAULT_PRICING_PATH)
    assert pricing.get("model_families"), "pricing.json missing non-empty model_families"
    assert pricing.get("sensitivity_profiles"), "pricing.json missing non-empty sensitivity_profiles"

    forward_cases = (
        "S-01-tier-s-bugfix",
        "M-01-tier-m-light",
        "M-02-tier-m-heavy",
        "L-01-tier-l-arch",
    )
    special_cases = (
        "X-01-review-r2-defect",
        "X-02-skip-plan-p2-fix",
    )
    discriminative_cases = (
        "D-01-semantic-defect-blind-review",
        "D-02-ambiguous-rootcause-disguised-risk",
        "D-03-large-repo-contract-migration",
    )
    expected_cases = set(forward_cases) | set(special_cases) | set(discriminative_cases)
    discovered_dirs = {
        p.name: p
        for p in sorted(DEFAULT_CASES_DIR.iterdir())
        if p.is_dir() and (p / "case.json").is_file()
    }
    assert set(discovered_dirs.keys()) == expected_cases, (
        f"benchmark cases mismatch: expected={sorted(expected_cases)}, "
        f"actual={sorted(discovered_dirs.keys())}"
    )

    specs = {}
    for case_id, cdir in discovered_dirs.items():
        raw = json.loads((cdir / "case.json").read_text(encoding="utf-8"))
        spec = validate_case_spec(raw)
        assert spec.case_id == case_id, f"{case_id}: spec.case_id={spec.case_id!r} mismatch"
        assert (cdir / spec.prompt_file).is_file(), f"{case_id}: missing prompt_file {spec.prompt_file!r}"
        assert (cdir / spec.hidden_tests_dir / "test_hidden.py").is_file(), (
            f"{case_id}: missing {spec.hidden_tests_dir}/test_hidden.py"
        )
        assert spec.standards_check_script and (cdir / spec.standards_check_script).is_file(), (
            f"{case_id}: missing standards_check_script {spec.standards_check_script!r}"
        )
        if spec.preset_patch:
            assert (cdir / spec.preset_patch).is_file(), (
                f"{case_id}: missing preset_patch {spec.preset_patch!r}"
            )
        if spec.preset_handoff_dir:
            assert (cdir / spec.preset_handoff_dir).is_dir(), (
                f"{case_id}: missing preset_handoff_dir {spec.preset_handoff_dir!r}"
            )
        if spec.defect_manifest:
            assert (cdir / spec.defect_manifest).is_file(), (
                f"{case_id}: missing defect_manifest {spec.defect_manifest!r}"
            )
        specs[case_id] = spec

    with tempfile.TemporaryDirectory(prefix="agy_pdd_bench_check_") as tmp_dir:
        tmp_parent = Path(tmp_dir)
        base_prepared = prepare_fixture_repo(
            fixture_src=DEFAULT_FIXTURE_REPO_DIR,
            temp_parent=tmp_parent,
        )
        try:
            # Check 2: fixture_repo verify.py --mode fast passes
            verify_proc = subprocess.run(
                [sys.executable, "-B", "scripts/verify.py", "--mode", "fast"],
                cwd=str(base_prepared.workspace_dir),
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert verify_proc.returncode == 0, (
                f"fixture_repo verify.py --mode fast failed (rc={verify_proc.returncode}):\n"
                f"STDOUT:\n{verify_proc.stdout}\nSTDERR:\n{verify_proc.stderr}"
            )

            # Check 3: X-01 / X-02 preset.patch applies cleanly with git apply --check
            for special_id in special_cases:
                spec = specs[special_id]
                assert spec.preset_patch, f"{special_id}: expected non-empty preset_patch"
                patch_path = discovered_dirs[special_id] / spec.preset_patch
                patch_proc = subprocess.run(
                    ["git", "apply", "--check", str(patch_path)],
                    cwd=str(base_prepared.workspace_dir),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                assert patch_proc.returncode == 0, (
                    f"{special_id}: git apply --check failed for {patch_path} "
                    f"(rc={patch_proc.returncode}):\n"
                    f"STDOUT:\n{patch_proc.stdout}\nSTDERR:\n{patch_proc.stderr}"
                )

            # Check 4a: 4 forward cases fail deterministically on clean baseline fixture
            for case_id in forward_cases:
                spec = specs[case_id]
                hidden_dir = discovered_dirs[case_id] / spec.hidden_tests_dir
                summary = run_hidden_tests(
                    base_prepared.workspace_dir,
                    hidden_dir,
                    timeout_seconds=60,
                )
                assert not summary.timed_out, f"{case_id}: hidden tests timed out on baseline fixture"
                assert summary.total > 0, f"{case_id}: hidden tests discovered 0 tests"
                assert not summary.passed, (
                    f"{case_id}: hidden tests unexpectedly passed on unmodified fixture"
                )
        finally:
            cleanup_workspace(base_prepared)

        # Check 4b: special & discriminative cases fail deterministically on preset fixture copies
        for preset_id in (*special_cases, *discriminative_cases):
            spec = specs[preset_id]
            cdir = discovered_dirs[preset_id]
            special_prepared = prepare_fixture_repo(
                fixture_src=DEFAULT_FIXTURE_REPO_DIR,
                case_spec=spec,
                case_dir=cdir,
                temp_parent=tmp_parent,
            )
            try:
                hidden_dir = cdir / spec.hidden_tests_dir
                summary = run_hidden_tests(
                    special_prepared.workspace_dir,
                    hidden_dir,
                    timeout_seconds=60,
                )
                assert not summary.timed_out, f"{preset_id}: hidden tests timed out on preset fixture"
                assert summary.total > 0, f"{preset_id}: hidden tests discovered 0 tests"
                assert not summary.passed, (
                    f"{preset_id}: hidden tests unexpectedly passed on preset fixture"
                )
            finally:
                cleanup_workspace(special_prepared)

    # Check 5: offline benchmark engine & CLI unit tests
    test_modules = (
        "benchmarks.tests.test_transcript_analyzer",
        "benchmarks.tests.test_grader",
        "benchmarks.tests.test_runner",
        "benchmarks.tests.test_reporter",
        "benchmarks.tests.test_benchmark_cli",
        "benchmarks.tests.test_wave1_extensions",
        "benchmarks.tests.test_cases_suite",
    )
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for mod_name in test_modules:
        suite.addTests(loader.loadTestsFromName(mod_name))
    buf = io.StringIO()
    runner = unittest.TextTestRunner(stream=buf, verbosity=1)
    result = runner.run(suite)
    assert result.testsRun > 0, (
        f"benchmark offline unit tests discovered 0 tests:\n{buf.getvalue()}"
    )
    assert result.wasSuccessful(), (
        f"benchmark offline unit tests failed:\n{buf.getvalue()}"
    )


def run_workflow_lean_mode_and_static_ast_tests() -> None:
    """Scenario 27: Stage 1 + Stage 2 lean profile, 0-Token preflight/inline plan,
    Phase 3.5 Static AST Gate (bounce & audit_collect), gate-only-skip-review & high-risk breakers."""
    import ast as ast_mod
    import os

    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    tree = ast_mod.parse(wf_src)
    helper_ns: dict = {"ast": ast_mod, "json": json, "os": os, "re": re, "Path": Path}
    needed_assigns = {
        "TEST_PATH_RE",
        "DOC_PATH_EXTENSIONS",
        "SAFE_ENV_EXAMPLES",
        "SECRET_FILE_SUFFIXES",
        "_DIFF_GIT_HEADER_RE",
        "_SAFE_VERIFY_CMD_PREFIXES",
        "_UNSAFE_VERIFY_SHELL_TOKENS",
        "_REQ_FILE_TOKEN_RE",
        "_LEAN_WALK_SKIP_DIRS",
        "_HUNK_NEW_START_RE",
        "_SENSITIVE_IDENT_RE",
        "_SAFE_SECRET_SUFFIX_RE",
        "_REDACT_CALL_RE",
        "_DEBUG_OUTPUT_FUNC_RE",
        "_LOG_CALL_ATTRS",
        "_CROSS_LANG_EMPTY_CATCH_RE",
        "_MODEL_EFFORT_RANKS",
        "_MODEL_FAMILY_RANKS",
        "_MODEL_DISPLAY_RE",
        "_HIGH_RISK_DIFF_RE",
        "_HIGH_RISK_REQ_RE",
    }
    needed_funcs = {
        "_is_test_path",
        "_is_fast_unit_test_path",
        "_is_doc_path",
        "_is_prod_code_path",
        "_is_secret_file_path",
        "_parse_model_family_effort",
        "_is_stronger_model",
        "_check_invalid_unittest_k_expr",
        "_is_safe_discovered_verify_cmd",
        "_discover_verify_commands",
        "_index_workspace_rel_files",
        "_extract_requirement_target_files",
        "_summarize_py_ast_skeleton",
        "_collect_lean_code_context",
        "_should_use_inline_plan",
        "_extract_added_lines_by_file",
        "_is_sensitive_ident",
        "_expr_unredacted_secret_hits",
        "_is_silent_swallow_body",
        "_catches_broad_exception",
        "_scan_diff_static_rules",
        "_extract_prod_patch_text",
        "_has_high_risk_signals",
        "_decide_lean_review_mode",
    }
    for node in tree.body:
        if isinstance(node, ast_mod.Assign):
            names = {t.id for t in node.targets if isinstance(t, ast_mod.Name)}
            if names & needed_assigns:
                exec(compile(ast_mod.Module(body=[node], type_ignores=[]), "agy_pdd_workflow.py", "exec"), helper_ns)
        elif isinstance(node, ast_mod.FunctionDef) and node.name in needed_funcs:
            exec(compile(ast_mod.Module(body=[node], type_ignores=[]), "agy_pdd_workflow.py", "exec"), helper_ns)

    # 27a. 0-Token discovery, target extraction, code context & Static AST rules unit checks
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        (ws / "src" / "pkg").mkdir(parents=True)
        (ws / "tests").mkdir()
        (ws / "AGENTS.md").write_text(
            "## Verification Commands\n- Fast loop: `python3 -c 'print(1)'`\n- Full gate: `python3 -c 'print(2)'`\n"
            "- Unsafe: `python3 -c 'x'; rm -rf /`\n",
            encoding="utf-8",
        )
        (ws / "src" / "pkg" / "quota.py").write_text("def check_quota(x: int) -> bool:\n    return x > 0\n", encoding="utf-8")
        (ws / "src" / "pkg" / "audit.py").write_text(
            "def legacy_bad():\n    try:\n        return 1\n    except:\n        return 0\n\n"
            "def export_debug_line(event: dict) -> str:\n    try:\n        return f\"key={event.get('api_key')}\"\n    except:\n        return ''\n\n"
            "def safe_redacted_export(event: dict) -> str:\n    return f\"key={redact_value(event.get('api_key'))}\"\n",
            encoding="utf-8",
        )
        (ws / "src" / "pkg" / "idemp.py").write_text(
            "def safe_lookup(store, k):\n    try:\n        return store[k]\n    except Exception:\n        return None\n",
            encoding="utf-8",
        )
        (ws / "tests" / "test_demo.py").write_text(
            "def test_ok():\n    try:\n        api_key = 'sk-1234567890123456789012345'\n        print(api_key)\n    except:\n        pass\n",
            encoding="utf-8",
        )

        f_cmds, full_cmds = helper_ns["_discover_verify_commands"](ws, "")
        assert f_cmds == ["python3 -c 'print(1)'"] and full_cmds == ["python3 -c 'print(2)'"], (f_cmds, full_cmds)

        req_files = helper_ns["_extract_requirement_target_files"](ws, "修复 `quota.py` 和 `src/pkg/audit.py` 的边界问题")
        assert req_files == ["src/pkg/quota.py", "src/pkg/audit.py"], req_files

        ctx = helper_ns["_collect_lean_code_context"](ws, req_files)
        assert "COMPLETE" in ctx and "check_quota" in ctx, ctx

        # Static AST rules MUST ONLY check newly added lines (lines 7-14 of audit.py, lines 1-5 of idemp.py)
        # and MUST ignore untouched legacy_bad (lines 1-5 of audit.py), safe_redacted_export, and tests/test_demo.py
        synth_patch = (
            "diff --git a/src/pkg/audit.py b/src/pkg/audit.py\n"
            "+++ b/src/pkg/audit.py\n"
            "@@ -6,0 +7,8 @@\n"
            "+def export_debug_line(event: dict) -> str:\n"
            "+    try:\n"
            "+        return f\"key={event.get('api_key')}\"\n"
            "+    except:\n"
            "+        return ''\n"
            "+\n"
            "+def safe_redacted_export(event: dict) -> str:\n"
            "+    return f\"key={redact_value(event.get('api_key'))}\"\n"
            "diff --git a/src/pkg/idemp.py b/src/pkg/idemp.py\n"
            "+++ b/src/pkg/idemp.py\n"
            "@@ -0,0 +1,5 @@\n"
            "+def safe_lookup(store, k):\n"
            "+    try:\n"
            "+        return store[k]\n"
            "+    except Exception:\n"
            "+        return None\n"
            "### New Untracked File: tests/test_demo.py\n"
            "+def test_ok():\n"
            "+    except:\n"
            "+        pass\n"
        )
        static_hits = helper_ns["_scan_diff_static_rules"](ws, {"full_patch": synth_patch})
        hit_rules = {(h["rule"], h["location"]) for h in static_hits}
        assert ("bare_except", "src/pkg/audit.py:10") in hit_rules, hit_rules
        assert ("unredacted_secret_output", "src/pkg/audit.py:9") in hit_rules, hit_rules
        assert ("silent_exception_swallow", "src/pkg/idemp.py:4") in hit_rules, hit_rules
        assert not any(loc.startswith("tests/") for _, loc in hit_rules), hit_rules
        assert not any(loc == "src/pkg/audit.py:4" for _, loc in hit_rules), hit_rules  # legacy untouched line ignored
        assert not any(loc == "src/pkg/audit.py:14" for _, loc in hit_rules), hit_rules  # redacted export ignored

    # 27b. E2E pdd:lean Tier S -> 0 Planner calls, 0 Reviewer calls (gate-only-skip-review), 1 Helium Medium session
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        _init_temp_git_repo(ws)
        (ws / "tests").mkdir()
        (ws / "tests" / "test_app.py").write_text(
            "import unittest, app\nclass T(unittest.TestCase):\n    def test_greet(self):\n        self.assertEqual(app.greet(), 'hi!')\n",
            encoding="utf-8",
        )
        (ws / "AGENTS.md").write_text(
            "# Standards\n## Verification Commands\n- Fast: `python3 -m unittest discover -s tests`\n"
            "- Full: `python3 -m unittest discover -s tests`\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "AGENTS.md", "tests"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add verify doc"], cwd=str(ws), check=True)

        spawned: list[tuple[str, str]] = []

        class LeanSAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.model = str(model)
                self.conversation_id = f"lean-s-{len(spawned)}"
                spawned.append((role, self.model))

            def __call__(self, prompt, schema=None):
                async def _turn():
                    assert "Work Agent" in self.role, f"Unexpected non-Work agent in Tier S lean: {self.role}"
                    assert "impl_markdown" not in (schema or {}).get("required", []), schema
                    (ws / "app.py").write_text("def greet() -> str:\n    return 'hi!'\n", encoding="utf-8")
                    return {"round": 1, "tests_passed": True, "summary": "更新 app.py 返回 hi!", "planned_files": ["app.py"]}
                return _turn()

        _, logs_s = _exec_workflow(
            {
                "requirement": "bugfix: 修复 `app.py` 的 greet 返回值加上感叹号",
                "profile": "lean",
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            LeanSAgent,
        )
        assert len(spawned) == 1 and spawned[0][1] == "Gemini Helium (Medium)", spawned
        tdir_s = next((ws / ".handoff").glob("20*"))
        st_s = json.loads((tdir_s / "state.json").read_text(encoding="utf-8"))
        assert st_s["tier"] == "S" and st_s["profile"] == "lean" and st_s["status"] == "APPROVED", st_s
        assert st_s["plan_contract"]["inline_plan"] is True
        assert st_s["metrics"]["review_routing"]["mode"] == "gate-only-skip-review"
        assert (tdir_s / "01-plan-handoff.md").is_file()
        assert (tdir_s / "02-impl-handoff-r1.md").is_file()
        assert (tdir_s / "03-review-r1.md").is_file()
        assert any("[Lean Gate Skip Review R1]" in l for l in logs_s), logs_s

    # 27c. E2E safety circuit breaker: missing verify commands MUST NOT skip review, & collect_p2=False drops P2
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        _init_temp_git_repo(ws)
        seen_roles: list[tuple[str, str]] = []

        class LeanNoCmdBreakerAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.model = str(model)
                self.conversation_id = f"lean-br-{len(seen_roles)}"
                seen_roles.append((role, self.model))

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'safe'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "summary": "update greet"}
                    return {"passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["ignored p2"], "summary": "ok"}
                return _turn()

        _exec_workflow(
            {
                "requirement": "bugfix: 修改 `app.py` 的 greet 文案",
                "profile": "lean",
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            LeanNoCmdBreakerAgent,
        )
        assert len(seen_roles) == 2 and "Lean Defect Reviewer" in seen_roles[1][0], seen_roles
        tdir_br = next((ws / ".handoff").glob("20*"))
        st_br = json.loads((tdir_br / "state.json").read_text(encoding="utf-8"))
        assert st_br["metrics"]["review_routing"]["mode"] == "single-session-lean-defect"
        assert st_br["last_review"]["p2_count"] == 0, st_br["last_review"]

    # 27d. E2E pdd:lean Tier L -> NO Scouts, NO Plan Critic, Helium High light Planner + Work + Neon High 1-Turn Review
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        _init_temp_git_repo(ws)
        (ws / "AGENTS.md").write_text("## Verification Commands\n- Full: `python3 -c 'print(1)'`\n", encoding="utf-8")
        subprocess.run(["git", "add", "AGENTS.md"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "verify"], cwd=str(ws), check=True)

        l_roles: list[tuple[str, str]] = []

        class LeanLAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.model = str(model)
                self.prompt = prompt
                self.conversation_id = f"lean-l-{len(l_roles)}"
                l_roles.append((role, self.model))

            def __await__(self):
                async def _oneshot():
                    assert "Planner" in self.role, f"Unexpected one-shot agent in Tier L lean: {self.role}"
                    return {
                        "plan_markdown": "# Plan\n- AC-1: refactor state machine\n",
                        "planned_files": ["app.py"],
                        "fast_verify_commands": ["python3 -c 'print(1)'"],
                        "full_verify_commands": ["python3 -c 'print(1)'"],
                        "parallel_groups": [],
                        "summary": "compact plan",
                    }
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("import threading\nLOCK = threading.RLock()\ndef greet() -> str:\n    return 'l'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "summary": "refactored app"}
                    return {"passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["drop me"], "summary": "PASS"}
                return _turn()

        _exec_workflow(
            {
                "requirement": "执行核心并发竞态与架构重构，消除锁序死锁问题",
                "profile": "lean",
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            LeanLAgent,
        )
        assert len(l_roles) == 3, l_roles
        assert l_roles[0][1] == "Gemini Helium (High)" and "Planner" in l_roles[0][0], l_roles
        assert l_roles[1][1] == "Gemini Helium (High)" and "Work Agent" in l_roles[1][0], l_roles
        assert l_roles[2][1] == "Gemini Neon (High)" and "Lean Defect Reviewer" in l_roles[2][0], l_roles
        tdir_l = next((ws / ".handoff").glob("20*"))
        st_l = json.loads((tdir_l / "state.json").read_text(encoding="utf-8"))
        assert st_l["tier"] == "L" and st_l["status"] == "APPROVED"
        assert st_l["model_display_names"]["surgeon"] == "Gemini Neon (High)"
        assert st_l["metrics"]["review_routing"]["mode"] == "single-session-lean-defect"
        assert st_l["last_review"]["p2_count"] == 0

    # 27e. E2E pdd:lean skip_impl=True (X-01 style) -> Static AST audit_collect merges P1s into 03-review-r1.md,
    # R1 escalates to Neon Medium for concurrency lock risk, R2 fixes all -> APPROVED
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        _init_temp_git_repo(ws)
        (ws / "audit.py").write_text("def ok() -> str:\n    return 'ok'\n", encoding="utf-8")
        (ws / "idemp.py").write_text("def get(d, k):\n    return d.get(k)\n", encoding="utf-8")
        (ws / "ledger.py").write_text("def xfer():\n    return True\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "base modules"], cwd=str(ws), check=True)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), check=True, capture_output=True, text=True).stdout.strip()
        br = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ws), check=True, capture_output=True, text=True).stdout.strip()

        (ws / "audit.py").write_text(
            "def ok() -> str:\n    return 'ok'\n\n"
            "def export_debug_line(payload: dict) -> str:\n    try:\n        return f\"k={payload.get('api_key')}\"\n    except:\n        return ''\n",
            encoding="utf-8",
        )
        (ws / "idemp.py").write_text(
            "def get(d, k):\n    return d.get(k)\n\n"
            "def safe_lookup(d, k):\n    try:\n        return d[k]\n    except Exception:\n        return None\n",
            encoding="utf-8",
        )
        (ws / "ledger.py").write_text(
            "import threading\nLOCK = threading.RLock()\ndef xfer():\n    with LOCK:\n        return True\n",
            encoding="utf-8",
        )
        tid = "x01-lean-sim"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True)
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: audit/idemp/ledger safe\n", encoding="utf-8")
        (tdir / "state.json").write_text(json.dumps({
            "task_id": tid,
            "title": "x01 lean sim",
            "requirement": "评审并发转账与审计模块改动",
            "tier": "M",
            "profile": "lean",
            "status": "READY_FOR_REVIEW",
            "git_baseline": {"is_git_repo": True, "base_head": head, "branch": br, "initial_dirty_files": ["pre_dirty.txt"]},
            "plan_contract": {
                "ac_ids": ["AC-1"],
                "planned_files": ["audit.py", "idemp.py", "ledger.py"],
                "fast_verify_commands": ["python3 -c 'print(1)'"],
                "full_verify_commands": ["python3 -c 'print(1)'"],
                "parallel_groups": [],
            },
            "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
        }, ensure_ascii=False), encoding="utf-8")

        x_models: dict[str, str] = {}
        rev_turns = 0

        class LeanX01Agent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.model = str(model)
                self.conversation_id = f"lean-x01-{role[:4]}"
                if "Reviewer" in role:
                    x_models["reviewer"] = self.model
                elif "Work" in role:
                    x_models["work"] = self.model

            def __call__(self, prompt, schema=None):
                nonlocal rev_turns
                async def _turn():
                    nonlocal rev_turns
                    if "Reviewer" in self.role:
                        rev_turns += 1
                        if rev_turns == 1:
                            assert "Static AST" in prompt or "静态 AST" in prompt, prompt[:500]
                            return {
                                "passed": False,
                                "p0_issues": [{"location": "ledger.py:3", "title": "TOCTOU lock issue", "evidence": "check outside lock", "fix_criteria": "move check inside lock"}],
                                "p1_issues": [],
                                "p2_issues": [],
                                "summary": "found P0 concurrency issue",
                            }
                        return {"passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "all fixed"}
                    (ws / "audit.py").write_text("def ok() -> str:\n    return 'ok'\n", encoding="utf-8")
                    (ws / "idemp.py").write_text("def get(d, k):\n    return d.get(k)\n", encoding="utf-8")
                    (ws / "ledger.py").write_text("def xfer():\n    return True\n", encoding="utf-8")
                    return {"round": 2, "tests_passed": True, "summary": "fixed all P0 and P1"}
                return _turn()

        _exec_workflow(
            {
                "task_id": tid,
                "profile": "lean",
                "skip_impl": True,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            LeanX01Agent,
        )
        assert x_models["reviewer"] == "Gemini Neon (Medium)", x_models
        assert x_models["work"] == "Gemini Helium (High)", x_models
        r1_md = (tdir / "03-review-r1.md").read_text(encoding="utf-8")
        assert "TOCTOU lock issue" in r1_md, r1_md
        assert "audit.py:7" in r1_md and "bare_except" in r1_md, r1_md
        assert "audit.py:6" in r1_md and "api_key" in r1_md, r1_md
        assert "idemp.py:7" in r1_md and "silent_exception_swallow" in r1_md, r1_md
        st_x = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st_x["status"] == "APPROVED" and rev_turns == 2, (st_x["status"], rev_turns)

    # 27f. Hardened lean high-risk circuit breaker: S/M high-risk -> Neon Medium (and blocks inline plan),
    # gate_guard / policy_always preserve Neon escalation, Tier L -> Neon High (localized P2 -> Neon Medium),
    # and explicit reviewer_model override is never clobbered
    assert helper_ns["_is_stronger_model"]("Gemini Neon (Medium)", "Gemini Helium (High)") is True
    assert helper_ns["_is_stronger_model"]("Gemini Neon (High)", "Gemini Neon (Medium)") is True
    assert helper_ns["_is_stronger_model"]("Gemini Neon (Medium)", "Gemini Neon (High)") is False
    assert helper_ns["_should_use_inline_plan"]("lean", "S", "bugfix: 修复 `app.py` 并发竞态问题", ["app.py"], "auto") == (False, "lean_high_risk_require_plan")
    assert helper_ns["_should_use_inline_plan"]("lean", "S", "bugfix: 修复 `app.py` 幂等 key 空格裁剪", ["app.py"], "auto") == (True, "lean_tier_s_inline")
    assert helper_ns["_should_use_inline_plan"]("lean", "M", "优化 `app.py` 鉴权中间件防越权", ["app.py"], "force") == (True, "inline_plan_forced")

    hr_diff = {"full_patch": "diff --git a/src/ledger.py b/src/ledger.py\n+++ b/src/ledger.py\n@@ -1,0 +1,2 @@\n+def batch():\n+    with threading.Lock(): pass\n"}
    sql_lock_diff = {"full_patch": "diff --git a/src/repo.py b/src/repo.py\n+++ b/src/repo.py\n@@ -1,0 +1,2 @@\n+q = 'SELECT * FROM acc WHERE id=%s FOR UPDATE'\n"}
    clean_diff = {"full_patch": "diff --git a/src/util.py b/src/util.py\n+++ b/src/util.py\n@@ -1,0 +1,2 @@\n+def norm(s): return s.strip().lower()\n"}
    pass_gate = {"passed": True, "cmd_results": [{"command": "pytest", "passed": True}], "pending_full_commands": []}

    # Tier M with high-risk diff signal -> escalates to Neon Medium
    m_mode, m_reason, m_esc = helper_ns["_decide_lean_review_mode"](
        tier="M", lean_review_policy="auto", skip_impl=False, p2_fix_mode=False, force_dual_session_review=False,
        gate_res=pass_gate, oop_files=[], prod_changed_file_count=1, prod_patch_bytes=500, inc_prod_bytes=0,
        selected_p2_count=0, requirement="新增批量转账能力", diff_bundle=hr_diff,
        max_prod_files=3, max_prod_bytes=12000, lean_dual_patch_bytes=60000,
    )
    assert m_mode == "single-session-lean-defect" and "high_risk_circuit_breaker" in m_reason and m_esc == "Gemini Neon (Medium)", (m_mode, m_reason, m_esc)

    # Tier M high-risk + oop_files (gate_guard branch) MUST preserve Neon Medium escalation
    gg_mode, gg_reason, gg_esc = helper_ns["_decide_lean_review_mode"](
        tier="M", lean_review_policy="auto", skip_impl=False, p2_fix_mode=False, force_dual_session_review=False,
        gate_res=pass_gate, oop_files=["extra.py"], prod_changed_file_count=1, prod_patch_bytes=500, inc_prod_bytes=0,
        selected_p2_count=0, requirement="更新查询", diff_bundle=sql_lock_diff,
        max_prod_files=3, max_prod_bytes=12000, lean_dual_patch_bytes=60000,
    )
    assert gg_mode == "single-session-lean-defect" and "gate_guard" in gg_reason and gg_esc == "Gemini Neon (Medium)", (gg_mode, gg_reason, gg_esc)

    # Tier M high-risk + lean_review_policy="always" MUST preserve Neon Medium escalation
    pa_mode, pa_reason, pa_esc = helper_ns["_decide_lean_review_mode"](
        tier="M", lean_review_policy="always", skip_impl=False, p2_fix_mode=False, force_dual_session_review=False,
        gate_res=pass_gate, oop_files=[], prod_changed_file_count=1, prod_patch_bytes=500, inc_prod_bytes=0,
        selected_p2_count=0, requirement="新增批量转账能力", diff_bundle=hr_diff,
        max_prod_files=3, max_prod_bytes=12000, lean_dual_patch_bytes=60000,
    )
    assert pa_mode == "single-session-lean-defect" and pa_esc == "Gemini Neon (Medium)", (pa_mode, pa_reason, pa_esc)

    # Tier L localized P2 without direct high-risk signal -> Neon Medium; with direct high-risk -> Neon High
    lp2_mode, _, lp2_esc = helper_ns["_decide_lean_review_mode"](
        tier="L", lean_review_policy="auto", skip_impl=False, p2_fix_mode=True, force_dual_session_review=False,
        gate_res=pass_gate, oop_files=[], prod_changed_file_count=1, prod_patch_bytes=300, inc_prod_bytes=300,
        selected_p2_count=1, requirement="优化注释与命名", diff_bundle=clean_diff,
        max_prod_files=3, max_prod_bytes=12000, lean_dual_patch_bytes=60000,
    )
    assert lp2_mode == "single-session-lean-defect" and lp2_esc == "Gemini Neon (Medium)", (lp2_mode, lp2_esc)
    lp2h_mode, _, lp2h_esc = helper_ns["_decide_lean_review_mode"](
        tier="L", lean_review_policy="auto", skip_impl=False, p2_fix_mode=True, force_dual_session_review=False,
        gate_res=pass_gate, oop_files=[], prod_changed_file_count=1, prod_patch_bytes=300, inc_prod_bytes=300,
        selected_p2_count=1, requirement="优化锁逻辑", diff_bundle=hr_diff,
        max_prod_files=3, max_prod_bytes=12000, lean_dual_patch_bytes=60000,
    )
    assert lp2h_mode == "single-session-lean-defect" and lp2h_esc == "Gemini Neon (High)", (lp2h_mode, lp2h_esc)

    # E2E Tier M high-risk diff on lean: escalates Reviewer from Helium High -> Neon Medium & respects explicit override
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        _init_temp_git_repo(ws)
        (ws / "AGENTS.md").write_text("## Verification Commands\n- Fast: `python3 -c 'print(1)'`\n- Full: `python3 -c 'print(1)'`\n", encoding="utf-8")
        subprocess.run(["git", "add", "AGENTS.md"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "verify"], cwd=str(ws), check=True)

        m_hr_roles: list[tuple[str, str]] = []

        class LeanMHighRiskAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.model = str(model)
                self.conversation_id = f"lean-m-hr-{len(m_hr_roles)}"
                m_hr_roles.append((role, self.model))

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text(
                            "import threading\nLOCK = threading.RLock()\ndef greet() -> str:\n    with LOCK:\n        return 'ok'\n",
                            encoding="utf-8",
                        )
                        return {"round": 1, "tests_passed": True, "summary": "add lock guard", "planned_files": ["app.py"]}
                    return {"passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "PASS"}
                return _turn()

        _exec_workflow(
            {
                "requirement": "更新 `app.py` 的 greet 方法并加上本地线程安全保护",
                "tier": "M",
                "profile": "lean",
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            LeanMHighRiskAgent,
        )
        assert len(m_hr_roles) == 2, m_hr_roles
        assert m_hr_roles[0][1] == "Gemini Helium (High)" and "Work Agent" in m_hr_roles[0][0], m_hr_roles
        assert m_hr_roles[1][1] == "Gemini Neon (Medium)" and "Lean Defect Reviewer" in m_hr_roles[1][0], m_hr_roles
        tdir_mhr = next((ws / ".handoff").glob("20*"))
        st_mhr = json.loads((tdir_mhr / "state.json").read_text(encoding="utf-8"))
        assert st_mhr["metrics"]["review_routing"]["lean_escalated_model"] == "Gemini Neon (Medium)", st_mhr["metrics"]["review_routing"]

        # Explicit reviewer_model override MUST be respected even when high-risk triggers
    with tempfile.TemporaryDirectory() as tmp_ov:
        ws_ov = Path(tmp_ov)
        _init_temp_git_repo(ws_ov)
        (ws_ov / "AGENTS.md").write_text("## Verification Commands\n- Fast: `python3 -c 'print(1)'`\n- Full: `python3 -c 'print(1)'`\n", encoding="utf-8")
        subprocess.run(["git", "add", "AGENTS.md"], cwd=str(ws_ov), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "verify"], cwd=str(ws_ov), check=True)

        m_ov_roles: list[tuple[str, str]] = []

        class LeanMOverrideAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.model = str(model)
                self.conversation_id = f"lean-m-ov-{len(m_ov_roles)}"
                m_ov_roles.append((role, self.model))

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws_ov / "app.py").write_text(
                            "import threading\nLOCK = threading.RLock()\ndef greet() -> str:\n    with LOCK:\n        return 'ok'\n",
                            encoding="utf-8",
                        )
                        return {"round": 1, "tests_passed": True, "summary": "add lock guard", "planned_files": ["app.py"]}
                    return {"passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "PASS"}
                return _turn()

        _exec_workflow(
            {
                "requirement": "更新 `app.py` 的 greet 方法并加上本地线程安全保护",
                "tier": "M",
                "profile": "lean",
                "reviewer_model": "Gemini Helium (High)",
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws_ov,
            LeanMOverrideAgent,
        )
        assert len(m_ov_roles) == 2 and m_ov_roles[1][1] == "Gemini Helium (High)", m_ov_roles


def run_workflow_stage3_slim_agents_tests() -> None:
    """Validate Stage 3 slim agents routing, extra_constraints, state persistence/inheritance, and 0-Token fallback."""
    # 28a. Explicit use_slim_agents=True on balanced + extra_constraints + Workspace root injection
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        _init_temp_git_repo(ws)
        seen: list[tuple[str, str, str, str]] = []  # (role, type_name, model, prompt)

        class SlimExplicitAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.type_name = type_name
                self.model = str(model)
                self.prompt = prompt
                self.conversation_id = f"s3-a-{len(seen)}"

            def __await__(self):
                async def _oneshot():
                    seen.append((self.role, self.type_name, self.model, str(self.prompt or "")))
                    return {
                        "plan_markdown": "# Plan\n- AC-1: greet updated\n",
                        "planned_files": ["app.py"],
                        "fast_verify_commands": ["python3 -c 'print(1)'"],
                        "full_verify_commands": ["python3 -c 'print(1)'"],
                        "parallel_groups": [],
                        "summary": "slim plan",
                    }
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    seen.append((self.role, self.type_name, self.model, str(prompt or "")))
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'slim'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "done"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["app.py:1 — 可选注释优化"], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }
                return _turn()

        constraint_msg = "本次修改了对外 API 模块，完成后需提醒执行 mvn deploy"
        _exec_workflow(
            {
                "requirement": "更新 app.py 返回值",
                "profile": "balanced",
                "use_slim_agents": True,
                "same_session_plan_mode": "off",
                "auto_fix_p2_max_items": 0,
                "extra_constraints": [constraint_msg],
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            SlimExplicitAgent,
        )
        assert len(seen) == 3, seen
        # Planner & Reviewer -> pdd-lean-reviewer; Work Agent -> pdd-lean-worker
        assert seen[0][1] == "pdd-lean-reviewer" and "Planner" in seen[0][0], seen[0][:3]
        assert seen[1][1] == "pdd-lean-worker" and "Work Agent" in seen[1][0], seen[1][:3]
        assert seen[2][1] == "pdd-lean-reviewer" and "Reviewer" in seen[2][0], seen[2][:3]
        ws_real = str(ws.resolve())
        for role, _tn, _m, pr in seen:
            assert f"Workspace root: {ws_real}" in pr, f"Missing Workspace root in {role}"
            assert constraint_msg in pr, f"Missing extra_constraints in {role}"

        tdir = next((ws / ".handoff").glob("20*"))
        tid = tdir.name
        st = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st["context_policy"]["use_slim_agents"] is True
        assert st["context_policy"]["slim_agents_source"] == "explicit_arg"
        assert st["workflow_agent_type"] == "slim(pdd-lean-worker,pdd-lean-reviewer)"
        assert constraint_msg in st.get("extra_constraints", "")
        assert st["closeout"]["status"] == "AWAITING_P2_DECISION"

        # 28b. Continuation (p2_fix_all=True) WITHOUT use_slim_agents inherits True (state_inherited) & extra_constraints
        seen_cont: list[tuple[str, str, str]] = []

        class SlimInheritAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.type_name = type_name
                self.conversation_id = f"s3-b-{len(seen_cont)}"

            def __call__(self, prompt, schema=None):
                async def _turn():
                    seen_cont.append((self.role, self.type_name, str(prompt or "")))
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text('def greet() -> str:\n    """Greet."""\n    return "slim"\n', encoding="utf-8")
                        return {"round": 2, "tests_passed": True, "impl_markdown": "p2 done", "summary": "p2 done"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }
                return _turn()

        _exec_workflow(
            {
                "task_id": tid,
                "p2_fix_all": True,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            SlimInheritAgent,
        )
        assert len(seen_cont) == 2, [(r, t) for r, t, _ in seen_cont]
        assert seen_cont[0][1] == "pdd-lean-worker" and seen_cont[1][1] == "pdd-lean-reviewer"
        assert all(constraint_msg in pr for _, _, pr in seen_cont)
        st2 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st2["context_policy"]["use_slim_agents"] is True
        assert st2["context_policy"]["slim_agents_source"] == "state_inherited"

        # 28b-2. Explicit use_slim_agents=False overrides inherited True on continuation
        seen_ov: list[tuple[str, str]] = []

        class SlimOverrideFalseAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.type_name = type_name
                self.conversation_id = f"s3-ov-{len(seen_ov)}"

            def __call__(self, prompt, schema=None):
                async def _turn():
                    seen_ov.append((self.role, self.type_name))
                    if "Work Agent" in self.role:
                        return {"round": 3, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }
                return _turn()

        # Re-add a P2 to allow another p2_fix_all override check
        st2["last_review"]["p2_issues"] = ["app.py:2 — another minor polish"]
        st2["last_review"]["p2_count"] = 1
        (tdir / "state.json").write_text(json.dumps(st2, ensure_ascii=False), encoding="utf-8")
        _exec_workflow(
            {
                "task_id": tid,
                "p2_fix_all": True,
                "use_slim_agents": False,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            SlimOverrideFalseAgent,
        )
        assert all(tn == "self" for _, tn in seen_ov), seen_ov
        st3 = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert st3["context_policy"]["use_slim_agents"] is False
        assert st3["context_policy"]["slim_agents_source"] == "explicit_arg"
        assert st3["workflow_agent_type"] == "self"

    # 28c. 0-Token runtime safe fallback (fallback_self) across both one-shot Planner & ManagedSession
    for scenario_name, start_profile, req_text in (
        ("oneshot_planner_fallback", "lean", "执行核心并发竞态与架构重构，消除锁序死锁问题"),
        ("managed_session_fallback", "lean", "bugfix: 修复 `app.py` 返回值"),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            _init_temp_git_repo(ws)
            (ws / "AGENTS.md").write_text("## Verification Commands\n- Full: `python3 -c 'print(1)'`\n", encoding="utf-8")
            subprocess.run(["git", "add", "AGENTS.md"], cwd=str(ws), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "cmds"], cwd=str(ws), check=True)
            attempts: list[tuple[str, str]] = []

            class FallbackSimAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.type_name = type_name
                    self.model = str(model)
                    self.conversation_id = f"fb-{len(attempts)}"

                def __await__(self):
                    async def _oneshot():
                        attempts.append((self.role, self.type_name))
                        if self.type_name != "self":
                            raise RuntimeError(
                                f'failed to resolve agent "{self.type_name}": subagent "{self.type_name}" not found or not allowed to be invoked'
                            )
                        return {
                            "plan_markdown": "# Plan\n- AC-1: ok\n",
                            "planned_files": ["app.py"],
                            "fast_verify_commands": ["python3 -c 'print(1)'"],
                            "full_verify_commands": ["python3 -c 'print(1)'"],
                            "parallel_groups": [],
                            "summary": "plan ok",
                        }
                    return _oneshot().__await__()

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        attempts.append((self.role, self.type_name))
                        if self.type_name != "self":
                            raise RuntimeError(
                                f'failed to resolve agent "{self.type_name}": subagent "{self.type_name}" not found or not allowed to be invoked'
                            )
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'fb'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "summary": "fixed"}
                        return {"passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "PASS"}
                    return _turn()

            _, fb_logs = _exec_workflow(
                {
                    "requirement": req_text,
                    "profile": start_profile,
                    "auto_commit": False,
                    "auto_push": False,
                    "auto_cleanup": False,
                },
                ws,
                FallbackSimAgent,
            )
            # Only the FIRST attempt tried a slim agent; all subsequent attempts went directly to "self"!
            slim_tries = [a for a in attempts if a[1] != "self"]
            assert len(slim_tries) == 1, f"{scenario_name}: expected exactly 1 slim try before fallback, got {attempts}"
            assert any("[Slim Agent Fallback]" in l for l in fb_logs), fb_logs
            tdir_fb = next((ws / ".handoff").glob("20*"))
            st_fb = json.loads((tdir_fb / "state.json").read_text(encoding="utf-8"))
            assert st_fb["status"] == "APPROVED", st_fb["status"]
            assert st_fb["context_policy"]["use_slim_agents"] is False
            assert st_fb["context_policy"]["slim_agents_source"] == "fallback_self"
            assert st_fb["workflow_agent_type"] == "self"


def run_workflow_balanced_high_leverage_opts_tests() -> None:
    """Scenario 29: P0-1 (0-Token markdown_report + inlined manifest + balanced static_audit_collect),
    P0-2 (approved_oop_files skip + 10-file/35KB dual threshold),
    P0-3 (balanced Tier M Helium High planner + high-risk Neon Medium escalation + compact plan prompt),
    P1-4 (fast_unit time.sleep AST gate + test-only R2+ re-review downgrade with prod-fix guard).
    """
    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    tree = ast.parse(wf_src, filename="agy_pdd_workflow.py")
    ns: dict = {
        "__builtins__": __builtins__,
        "re": re,
        "ast": ast,
        "json": json,
        "Path": Path,
        "dt": __import__("datetime"),
        "datetime": __import__("datetime").datetime,
        "timezone": __import__("datetime").timezone,
    }
    needed_assigns = {
        "TEST_PATH_RE",
        "DOC_PATH_EXTENSIONS",
        "_DIFF_GIT_HEADER_RE",
        "_HUNK_NEW_START_RE",
        "_SENSITIVE_IDENT_RE",
        "_SAFE_SECRET_SUFFIX_RE",
        "_REDACT_CALL_RE",
        "_DEBUG_OUTPUT_FUNC_RE",
        "_LOG_CALL_ATTRS",
        "_CROSS_LANG_EMPTY_CATCH_RE",
        "_ISSUE_AXIS_PREFIX_RE",
    }
    needed_funcs = {
        "_utc_now",
        "_is_test_path",
        "_is_fast_unit_test_path",
        "_is_doc_path",
        "_is_prod_code_path",
        "_extract_added_lines_by_file",
        "_is_sensitive_ident",
        "_expr_unredacted_secret_hits",
        "_is_silent_swallow_body",
        "_catches_broad_exception",
        "_scan_diff_static_rules",
        "_format_structured_issues",
        "_strip_issue_axis_prefix",
        "_extract_issue_axes",
        "_normalize_issue_path",
        "_parse_issue_location",
        "_extract_issue_tokens",
        "_can_cross_axis_merge",
        "_merge_cross_axis_items",
        "_normalize_issue_desc_no_loc",
        "_can_same_axis_or_shifted_p2_merge",
        "_dedup_p2_line_shifted",
        "_persist_state",
        "_deterministic_gatekeeper_merge",
    }
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            if names & needed_assigns:
                exec(compile(ast.Module(body=[node], type_ignores=[]), "agy_pdd_workflow.py", "exec"), ns)
        elif isinstance(node, ast.FunctionDef) and node.name in needed_funcs:
            exec(compile(ast.Module(body=[node], type_ignores=[]), "agy_pdd_workflow.py", "exec"), ns)

    # 29a: P0-1 0-Token Gatekeeper renders axis markdown when markdown_report is omitted/empty
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        _init_temp_git_repo(ws)
        tid = "20261225-s29-zero-md"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        st = {"title": "s29", "tier": "M", "profile": "balanced", "blocking_policy": "P0+P1", "artifacts": {}}
        res = ns["_deterministic_gatekeeper_merge"](
            ws=ws,
            tid=tid,
            round_num=1,
            max_rounds_val=3,
            state=st,
            standards_res={"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "无规范缺陷"},
            spec_res={"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "全部 AC 达成"},
            reviewer_label="Gemini Neon (High)",
            review_mode="single-session-two-turn",
        )
        assert res["verdict"] == "APPROVED"
        rev_md = (tdir / "03-review-r1.md").read_text(encoding="utf-8")
        assert "无规范缺陷" in rev_md and "全部 AC 达成" in rev_md and "- **结论**: `PASS`" in rev_md, rev_md

    # 29b: P1-4 AST static gate flags time.sleep in fast unit tests but ignores integration tests
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        _init_temp_git_repo(ws)
        (ws / "tests").mkdir(exist_ok=True)
        (ws / "tests" / "test_fast_unit.py").write_text("import time\ndef test_ok():\n    time.sleep(0.01)\n", encoding="utf-8")
        (ws / "tests" / "test_full_integration.py").write_text("import time\ndef test_ok():\n    time.sleep(0.01)\n", encoding="utf-8")
        fake_bundle = {
            "full_patch": (
                "diff --git a/tests/test_fast_unit.py b/tests/test_fast_unit.py\n"
                "--- /dev/null\n+++ b/tests/test_fast_unit.py\n@@ -0,0 +1,3 @@\n"
                "+import time\n+def test_ok():\n+    time.sleep(0.01)\n"
                "diff --git a/tests/test_full_integration.py b/tests/test_full_integration.py\n"
                "--- /dev/null\n+++ b/tests/test_full_integration.py\n@@ -0,0 +1,3 @@\n"
                "+import time\n+def test_ok():\n+    time.sleep(0.01)\n"
            )
        }
        static_hits = ns["_scan_diff_static_rules"](ws, fake_bundle)
        rules = [(it["rule"], it["location"]) for it in static_hits]
        assert rules == [("fast_unit_wall_clock_sleep", "tests/test_fast_unit.py:3")], rules

    # 29c: P0-3 balanced Tier M planner uses Helium High on normal req, escalates to Neon Medium on high-risk req
    for req_txt, expected_planner in [
        ("新增批量转账与 CLI 导出子命令", "Gemini Helium (High)"),
        ("重构分布式锁与并发状态机校验逻辑", "Gemini Neon (Medium)"),
    ]:
        with tempfile.TemporaryDirectory() as ws_tmp:
            ws = Path(ws_tmp)
            _init_temp_git_repo(ws)
            seen_planner: list[tuple[str, str, str]] = []

            class PlannerModelAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = model
                    self._init_prompt = prompt

                def _exec(self, prompt):
                    if "Planner" in self.role:
                        seen_planner.append((self.role, self.model, prompt))
                        return {
                            "plan_markdown": "# Plan\n- AC-1: ok",
                            "planned_files": ["app.py"],
                            "fast_verify_commands": ["python3 -c 'print(1)'"],
                            "full_verify_commands": ["python3 -c 'print(1)'"],
                            "summary": "ok",
                        }
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                    }

                def __await__(self):
                    async def _r():
                        return self._exec(self._init_prompt)
                    return _r().__await__()

                def __call__(self, prompt, schema=None):
                    async def _t():
                        return self._exec(prompt)
                    return _t()

            _exec_workflow(
                {"requirement": req_txt, "tier": "M", "profile": "balanced", "same_session_plan_mode": "off", "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws,
                PlannerModelAgent,
            )
            assert len(seen_planner) == 1 and seen_planner[0][1] == expected_planner, (req_txt, seen_planner)
            assert "规划阶段严禁通读完整测试文件正文" in seen_planner[0][2]

    # 29d: P0-2 (7 prod files ~23KB stays single-session-two-turn; approved_oop_files skips Spec on R3)
    #      + P1-4 (R3 test-only fix of test-only P1 downgrades to Gemini Helium (High))
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        _init_temp_git_repo(ws)
        for i in range(7):
            (ws / f"mod_{i}.py").write_text(f"def f_{i}():\n    return {i}\n", encoding="utf-8")
        (ws / "extra_oop.py").write_text("EXTRA = 0\n", encoding="utf-8")
        (ws / "tests").mkdir(exist_ok=True)
        (ws / "tests" / "test_unit.py").write_text("def test_base():\n    assert True\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "seed 7 mods"], cwd=str(ws), check=True)
        tid = "20261225-s29-oop-and-testonly"
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: update 7 mods\n", encoding="utf-8")
        base_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ws), capture_output=True, text=True, check=True).stdout.strip()
        (tdir / "state.json").write_text(json.dumps({
            "task_id": tid,
            "title": "s29",
            "requirement": "update 7 mods",
            "status": "READY_FOR_IMPL",
            "round": 1,
            "max_rounds": 3,
            "tier": "M",
            "profile": "balanced",
            "blocking_policy": "P0+P1",
            "git_baseline": {"base_head": base_head, "initial_dirty_files": [], "initial_dirty_hashes": {}},
            "plan_contract": {
                "planned_files": [f"mod_{i}.py" for i in range(7)] + ["tests/test_unit.py"],
                "fast_verify_commands": ["python3 -c 'print(1)'"],
                "full_verify_commands": ["python3 -c 'print(1)'"],
                "ac_ids": ["AC-1"],
            },
            "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            "sessions": {"planner_session_id": None, "implementer_session_id": None, "reviewer_session_ids": []},
            "last_review": None,
        }), encoding="utf-8")

        work_round = [0]
        rev_events: list[tuple[str, str]] = []
        r1_std_prompts: list[str] = []

        class S29LoopAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.model = model
                self._init_prompt = prompt

            def _exec(self, prompt):
                if "Work Agent" in self.role:
                    work_round[0] += 1
                    r = work_round[0]
                    if r == 1:
                        for i in range(7):
                            (ws / f"mod_{i}.py").write_text(
                                f"def f_{i}():\n    return {i + 1}\n" + (f"# pad_{i}_{'x'*30}\n" * 80),
                                encoding="utf-8",
                            )
                    elif r == 2:
                        # Introduce an out-of-plan file + test change
                        (ws / "extra_oop.py").write_text("EXTRA = 1\n", encoding="utf-8")
                        (ws / "tests" / "test_unit.py").write_text("def test_base():\n    assert 1 == 1\n", encoding="utf-8")
                    elif r == 3:
                        # Pure test-only fix (extra_oop.py untouched!)
                        (ws / "tests" / "test_unit.py").write_text("def test_base():\n    assert 2 == 2\n", encoding="utf-8")
                    return {"round": r, "tests_passed": True, "impl_markdown": f"r{r}", "summary": f"r{r}"}

                rev_events.append((self.role, self.model))
                if "Test-Only" in self.role:
                    return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "test fix ok"}
                if "Spec 轴" in prompt:
                    return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "spec ok"}
                if "Standards 轴" in prompt and "Scope Lock" not in prompt:
                    r1_std_prompts.append(prompt)
                    return {
                        "axis": "standards",
                        "passed": False,
                        "p0_issues": [],
                        "p1_issues": [{"location": "mod_0.py:1", "title": "fix mod_0", "evidence": "ev", "fix_criteria": "fc"}],
                        "p2_issues": [],
                        "summary": "r1 std p1",
                    }
                if "Standards 轴" in prompt and "Round 2" in prompt:
                    # Report a test-only P1 in R2
                    return {
                        "axis": "standards",
                        "passed": False,
                        "p0_issues": [],
                        "p1_issues": [{"location": "tests/test_unit.py:2", "title": "improve test assert", "evidence": "ev", "fix_criteria": "fc"}],
                        "p2_issues": [],
                        "summary": "r2 test-only p1",
                    }
                return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"}

            def __await__(self):
                async def _r():
                    return self._exec(self._init_prompt)
                return _r().__await__()

            def __call__(self, prompt, schema=None):
                async def _t():
                    return self._exec(prompt)
                return _t()

        _, logs_29 = _exec_workflow(
            {
                "task_id": tid,
                "skip_plan": True,
                "r1_tier_m_single_turn_max_prod_bytes": 0,
                "r2_warm_single_turn_max_prod_bytes": 0,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            S29LoopAgent,
        )
        assert any("mode=single-session-two-turn" in l and "prod_files=7" in l for l in logs_29), logs_29
        assert any("已内联文件与函数覆盖清单" in p for p in r1_std_prompts), r1_std_prompts
        assert any("R3 test-only incremental re-review -> Gemini Helium (High)" in l for l in logs_29), logs_29
        assert any("[Axis Skip R3] Spec axis inherited PASS" in l for l in logs_29), logs_29
        assert any("Test-Only Standards Recheck" in r and m == "Gemini Helium (High)" for r, m in rev_events), rev_events


def run_workflow_tier_l_balanced_opts_tests() -> None:
    """Scenario 30: Tier L balanced high-leverage optimizations:
    L-1: balanced Tier L defaults enable_plan_critique=False + embeds 3-point self-check in Planner prompt.
    L-2: balanced Tier L moderate patch routes to single-session-two-turn (Neon High) instead of unconditional dual-session-parallel.
    L-3: balanced Tier L <=60-file repo with 0-Token target/cmd hits skips LLM Scouts and injects 0-Token skeleton + plan_max_chars=4500.
    L-4: use_slim_agents=True disables cross-session upward effort escalation (Plan Critic stays Neon Medium instead of upgrading to Neon High).
    """
    # 30a: L-1 + L-2 + L-3 E2E on balanced Tier L small repo with verify command
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        _init_temp_git_repo(ws)
        (ws / "AGENTS.md").write_text(
            "# Guide\n- Fast verify: `python3 -c 'print(\"fast\")'`\n- Full verify: `python3 -c 'print(\"full\")'`\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add verify cmds"], cwd=str(ws), check=True)

        seen_roles: list[tuple[str, str]] = []
        planner_prompts: list[str] = []

        class TierLBalancedOptAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.model = str(model)
                self._init_prompt = prompt or ""

            def _exec(self, prompt_text: str) -> dict:
                seen_roles.append((self.role, self.model))
                if "Planner" in self.role:
                    planner_prompts.append(prompt_text)
                    return {
                        "plan_markdown": "# Plan\n- AC-1: atomic state machine\n",
                        "recommended_tier": "L",
                        "planned_files": ["app.py"],
                        "fast_verify_commands": ["python3 -c 'print(\"fast\")'"],
                        "full_verify_commands": ["python3 -c 'print(\"full\")'"],
                        "parallel_groups": [],
                        "summary": "L plan",
                    }
                if "Work Agent" in self.role:
                    (ws / "app.py").write_text("def greet() -> str:\n    return 'tier-l-ok'\n", encoding="utf-8")
                    return {"round": 1, "tests_passed": True, "impl_markdown": "done", "summary": "done"}
                if "Spec 轴" in prompt_text:
                    return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "spec ok"}
                return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "std ok"}

            def __await__(self):
                async def _r():
                    return self._exec(self._init_prompt)
                return _r().__await__()

            def __call__(self, prompt, schema=None):
                async def _t():
                    return self._exec(prompt)
                return _t()

        _, logs_l = _exec_workflow(
            {
                "requirement": "重构 app.py 核心状态机并发安全",
                "tier": "L",
                "profile": "balanced",
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            TierLBalancedOptAgent,
        )
        role_names = [r for r, _ in seen_roles]
        assert not any("Scout" in r for r in role_names), f"Expected 0-Token preflight to skip Scouts: {seen_roles}"
        assert not any("Plan Critic" in r for r in role_names), f"Expected balanced Tier L to skip Plan Critic: {seen_roles}"
        assert any("Planner" in r and m == "Gemini Neon (High)" for r, m in seen_roles), seen_roles
        assert any("Dual-Axis Reviewer" in r and m == "Gemini Neon (High)" for r, m in seen_roles), seen_roles
        assert any("[Preflight 0-Token] Tier L skipped LLM Scouts" in l for l in logs_l), logs_l
        assert any("mode=single-session-two-turn" in l for l in logs_l), logs_l
        assert len(planner_prompts) == 1
        assert "Tier L 架构自检红线" in planner_prompts[0]
        assert "0-Token 静态预检" in planner_prompts[0]
        tdir_l = next((ws / ".handoff").glob("20*"))
        st_l = json.loads((tdir_l / "state.json").read_text(encoding="utf-8"))
        assert st_l["context_policy"]["plan_max_chars"] == 4500, st_l["context_policy"]
        assert st_l["context_policy"]["enable_plan_critique"] is False
        assert st_l["context_policy"]["enable_scouts"] is False

    # 30b: L-4 slim agents MUST NOT upgrade Plan Critic (Neon Medium -> Neon High) on warm prefix cache
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        _init_temp_git_repo(ws)
        critic_seen: list[tuple[str, str, str]] = []

        class SlimCriticNoUpgradeAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.model = str(model)
                self._init_prompt = prompt or ""

            def _exec(self, prompt_text: str) -> dict:
                if "Scout" in self.role:
                    return {"focus": self.role, "relevant_files": ["app.py"], "key_symbols": ["greet"], "test_commands": ["python3 -c 'print(1)'"], "brief_markdown": "ok"}
                if "Planner" in self.role:
                    return {
                        "plan_markdown": "# Plan\n- AC-1: ok\n",
                        "recommended_tier": "L",
                        "planned_files": ["app.py"],
                        "fast_verify_commands": ["python3 -c 'print(1)'"],
                        "full_verify_commands": ["python3 -c 'print(1)'"],
                        "parallel_groups": [],
                        "summary": "plan",
                    }
                if "Plan Critic" in self.role:
                    critic_seen.append((self.role, self.model, prompt_text))
                    return {"approved": True, "critical_gaps": [], "addendum_markdown": ""}
                if "Work Agent" in self.role:
                    (ws / "app.py").write_text("def greet() -> str:\n    return 'slim-l'\n", encoding="utf-8")
                    return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                if "Spec 轴" in prompt_text:
                    return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"}
                return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"}

            def __await__(self):
                async def _r():
                    return self._exec(self._init_prompt)
                return _r().__await__()

            def __call__(self, prompt, schema=None):
                async def _t():
                    return self._exec(prompt)
                return _t()

        _, logs_sc = _exec_workflow(
            {
                "requirement": "核心安全鉴权架构重构",
                "tier": "L",
                "profile": "balanced",
                "use_slim_agents": True,
                "enable_plan_critique": True,
                "run_local_gate": False,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            SlimCriticNoUpgradeAgent,
        )
        assert len(critic_seen) == 1 and critic_seen[0][1] == "Gemini Neon (Medium)", critic_seen
        assert "<= 1,500" in critic_seen[0][2], critic_seen[0][2]
        assert not any("[Prefix Cache Reuse] Phase 1b Plan Critic" in l for l in logs_sc), logs_sc


def run_workflow_m02_schemes_1_4_5_tests() -> None:
    """Scenario 31: Verify Schemes 1 + 4 + 5 deterministic engine & prompt optimizations:
    - 31a (Scheme 1): Tier M R1 7-file/26KB single-turn combined routing, warm R2 single-turn combined
      recheck (append-only, no static prefix resend), R2 single-axis Axis Skip, and R2 cold reboot fallback.
    - 31b (Scheme 4): Per-file real incremental unified diff via round snapshots (exact line numbers, no
      prev-round.patch meta-diff, prod-first budget truncation, secret/binary filtering, legacy fallback).
    - 31c (Scheme 5a): Two-pass slack-funded whole-file coalescing in _extract_target_range_excerpts
      (COMPLETE tagging for small prod files, tests skipped, never evicting other files' base anchors).
    - 31d (Scheme 5b+5c): edit_file unique Target guard + compact_impl_handoff 0-Token rendering on
      balanced/economy (impl_markdown optional) vs quality strict IMPL_SCHEMA.
    """
    wf_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = wf_path.read_text(encoding="utf-8")
    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    ns: dict[str, Any] = {"WORKSPACES": [], "ARGS": {}, "phase": lambda *_a, **_kw: None, "log": lambda *_a, **_kw: None}
    exec(compile(prefix_src, str(wf_path), "exec"), ns)

    def _setup_s31_repo(ws: Path, tid: str, *, tier: str = "M", profile: str = "balanced", n_prod: int = 7) -> Path:
        _init_temp_git_repo(ws)
        (ws / "AGENTS.md").write_text("# Guide\n- Fast verify: `python3 -c 'print(1)'`\n", encoding="utf-8")
        (ws / "tests").mkdir(exist_ok=True)
        (ws / "tests" / "test_unit.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        for i in range(n_prod):
            (ws / f"mod_{i}.py").write_text(f"def f_{i}() -> int:\n    return {i}\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init s31"], cwd=str(ws), check=True)
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        planned = [f"mod_{i}.py" for i in range(n_prod)] + ["tests/test_unit.py"]
        (tdir / "01-plan-handoff.md").write_text(
            "# Plan\n## 验收标准\n- AC-1: update modules\n- AC-2: pass tests\n",
            encoding="utf-8",
        )
        (tdir / "state.json").write_text(
            json.dumps(
                {
                    "task_id": tid,
                    "title": "s31 test",
                    "status": "READY_FOR_IMPL",
                    "tier": tier,
                    "profile": profile,
                    "blocking_policy": "P0+P1",
                    "round": 0,
                    "max_rounds": 3,
                    "plan_contract": {
                        "planned_files": planned,
                        "fast_verify_commands": ["python3 -c 'print(1)'"],
                        "full_verify_commands": ["python3 -c 'print(1)'"],
                    },
                    "git_baseline": {"base_head": "HEAD", "initial_dirty_files": []},
                    "sessions": {"planner_session_id": None, "implementer_session_id": None, "reviewer_session_ids": []},
                    "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return tdir

    # 31a-1: Tier M balanced 7 prod files (~26KB) -> R1 combined -> both axes FAIL -> R2 warm single-turn combined + real per-file diff
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261226-s31-warm-r2"
        tdir = _setup_s31_repo(ws, tid, tier="M", profile="balanced", n_prod=7)
        rev_prompts: list[str] = []
        work_schemas: list[dict] = []
        work_round = [0]

        class WarmR2CombinedAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.model = model
                self.conversation_id = f"s31-{'w' if 'Work' in role else 'r'}"

            def __call__(self, prompt, schema=None):
                async def _t():
                    if "Work Agent" in self.role:
                        work_schemas.append(dict(schema or {}))
                        work_round[0] += 1
                        if work_round[0] == 1:
                            for i in range(7):
                                (ws / f"mod_{i}.py").write_text(
                                    f"def f_{i}() -> int:\n    return {i + 1}\n" + (f"# pad_{i}_{'a'*32}\n" * 80),
                                    encoding="utf-8",
                                )
                            # Omit impl_markdown on balanced to also verify 5c compact_impl_handoff
                            return {"round": 1, "tests_passed": True, "summary": "r1 compact summary"}
                        (ws / "mod_0.py").write_text(
                            "def f_0() -> int:\n    return 999\n" + (f"# pad_0_{'a'*32}\n" * 80),
                            encoding="utf-8",
                        )
                        return {"round": 2, "tests_passed": True, "summary": "r2 fixed both axes"}
                    rev_prompts.append(prompt)
                    assert isinstance(schema, dict) and "standards" in (schema.get("properties") or {}) and "spec" in (schema.get("properties") or {}), schema
                    if len(rev_prompts) == 1:
                        return {
                            "standards": {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": [{"location": "mod_0.py:2", "title": "std bug", "evidence": "ev", "fix_criteria": "fc"}], "p2_issues": [], "summary": "std p1"},
                            "spec": {"axis": "spec", "passed": False, "p0_issues": [], "p1_issues": [{"location": "mod_0.py:2", "title": "spec bug", "evidence": "ev", "fix_criteria": "fc"}], "p2_issues": [], "summary": "spec p1"},
                        }
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                    }

                return _t()

        _, logs_31a = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            WarmR2CombinedAgent,
        )
        st_31a = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert any("mode=single-session-single-turn-combined" in l and "prod_files=7" in l for l in logs_31a), logs_31a
        assert any("R2 warm single-turn combined recheck" in l for l in logs_31a), logs_31a
        assert len(rev_prompts) == 2, f"Expected 2 total combined review calls (R1+R2), got {len(rev_prompts)}"
        assert st_31a["metrics"]["review_reboots"] == 0, st_31a["metrics"]
        assert st_31a["status"] == "APPROVED"
        # R2 warm prompt MUST be append-only (no static prefix re-injection) & carry real per-file diff!
        r2_p = rev_prompts[1]
        assert "## [Layer 1 · Static]" not in r2_p, r2_p[:400]
        assert "单会话单 Turn 独立双轴合并复审" in r2_p, r2_p[:400]
        assert "--- a/mod_0.py (R1)" in r2_p and "+++ b/mod_0.py (R2)" in r2_p, r2_p
        assert "prev-round.patch" not in r2_p, r2_p
        assert (tdir / "diffs" / "r1.snapshot.json").is_file() and (tdir / "diffs" / "r2.snapshot.json").is_file()
        # 5c: balanced omits impl_markdown from required & renders 0-Token impl handoff with changed files
        assert "impl_markdown" not in (work_schemas[0].get("required") or []), work_schemas[0]
        r1_handoff_txt = (tdir / "02-impl-handoff-r1.md").read_text(encoding="utf-8")
        assert "r1 compact summary" in r1_handoff_txt and "变更文件 (7)" in r1_handoff_txt, r1_handoff_txt

    # 31a-2: R2 warm combined triggers clean cold-reboot fallback when TTL expires (cache_ttl_seconds=0)
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261226-s31-cold-r2"
        tdir = _setup_s31_repo(ws, tid, tier="M", profile="balanced", n_prod=2)
        cold_rev_prompts: list[str] = []
        work_r = [0]

        class ColdR2CombinedAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.conversation_id = f"s31c-{id(self)}"

            def __call__(self, prompt, schema=None):
                async def _t():
                    if "Work Agent" in self.role:
                        work_r[0] += 1
                        (ws / "mod_0.py").write_text(f"def f_0() -> int:\n    return {work_r[0] + 10}\n", encoding="utf-8")
                        return {"round": work_r[0], "tests_passed": True, "summary": f"r{work_r[0]}"}
                    cold_rev_prompts.append(prompt)
                    if len(cold_rev_prompts) == 1:
                        return {
                            "standards": {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": [{"location": "mod_0.py:2", "title": "s", "evidence": "e", "fix_criteria": "f"}], "p2_issues": [], "summary": "p1"},
                            "spec": {"axis": "spec", "passed": False, "p0_issues": [], "p1_issues": [{"location": "mod_0.py:2", "title": "p", "evidence": "e", "fix_criteria": "f"}], "p2_issues": [], "summary": "p1"},
                        }
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                    }

                return _t()

        _exec_workflow(
            {"task_id": tid, "skip_plan": True, "cache_ttl_seconds": 0, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            ColdR2CombinedAgent,
        )
        st_cold = json.loads((tdir / "state.json").read_text(encoding="utf-8"))
        assert len(cold_rev_prompts) == 2 and st_cold["metrics"]["review_reboots"] == 1
        assert "Recheck Lightweight" in cold_rev_prompts[1], cold_rev_prompts[1][:500]
        assert "--- a/mod_0.py (R1)" in cold_rev_prompts[1], cold_rev_prompts[1]

    # 31b (Scheme 4): Snapshot capture security, per-file diff, HEAD baseline for new R2 file, prod-first truncation & legacy fallback
    cap_snap_fn = ns["_capture_round_file_snapshot"]
    inc_patch_fn = ns["_compute_incremental_patch_with_bytes"]
    inc_prod_fn = ns["_compute_prod_incremental_bytes"]
    inc_files_fn = ns["_compute_incremental_changed_files"]
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "src").mkdir()
        (ws / "tests").mkdir()
        (ws / "src" / "core.py").write_text("def calc(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
        (ws / "src" / "extra.py").write_text("VAL = 1\n", encoding="utf-8")
        (ws / "tests" / "test_big.py").write_text("def test_a():\n    assert 1 == 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=str(ws), check=True)

        # R1 edits src/core.py + has secret/binary paths that MUST be filtered out
        (ws / "src" / "core.py").write_text("def calc(x: int) -> int:\n    return x + 2\n", encoding="utf-8")
        (ws / ".env").write_text("SECRET=should_never_snapshot\n", encoding="utf-8")
        (ws / "src" / "bin.dat").write_bytes(b"\x00\x01binary")
        snap_r1 = cap_snap_fn(ws, ["src/core.py", ".env", "src/bin.dat", "../escape.py"])
        assert set(snap_r1.keys()) == {"src/core.py"}, snap_r1

        # R2 edits src/core.py, newly touches src/extra.py (present in HEAD), and adds huge test diff
        (ws / "src" / "core.py").write_text("def calc(x: int) -> int:\n    return x + 3\n", encoding="utf-8")
        (ws / "src" / "extra.py").write_text("VAL = 2\n", encoding="utf-8")
        (ws / "tests" / "test_big.py").write_text(
            "def test_a():\n" + "".join(f"    assert {i} == {i}  # {'z'*40}\n" for i in range(80)),
            encoding="utf-8",
        )
        snap_r2 = cap_snap_fn(ws, ["src/core.py", "src/extra.py", "tests/test_big.py"])
        diff_txt, diff_bytes = inc_patch_fn(
            "", "", max_chars=900, prev_snapshot=snap_r1, curr_snapshot=snap_r2, prev_round=1, curr_round=2, ws=ws
        )
        assert diff_bytes > 0
        assert "--- a/src/core.py (R1)" in diff_txt and "+++ b/src/core.py (R2)" in diff_txt, diff_txt
        assert "--- a/src/extra.py (R1)" in diff_txt and "+VAL = 2" in diff_txt, diff_txt
        assert "omitted from incremental diff due to budget: tests/test_big.py" in diff_txt, diff_txt
        assert "prev-round.patch" not in diff_txt
        prod_inc_b = inc_prod_fn("", "", prev_snapshot=snap_r1, curr_snapshot=snap_r2, prev_round=1, curr_round=2, ws=ws)
        assert 0 < prod_inc_b < diff_bytes, (prod_inc_b, diff_bytes)
        chg = inc_files_fn("", "", prev_snapshot=snap_r1, curr_snapshot=snap_r2, ws=ws)
        assert chg == ["src/core.py", "src/extra.py", "tests/test_big.py"], chg

        # Legacy fallback (no snapshots -> falls back cleanly to prev_patch vs curr_patch)
        leg_txt, leg_b = inc_patch_fn("a\nb\n", "a\nc\n")
        assert leg_b > 0 and "prev-round.patch" in leg_txt, leg_txt

    # 31c (Scheme 5a): Two-pass slack-funded coalescing in _extract_target_range_excerpts
    extract_fn = ns["_extract_target_range_excerpts"]
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        (ws / "src").mkdir()
        (ws / "tests").mkdir()
        (ws / "src" / "small_a.py").write_text("\n".join(f"a_{i} = {i}" for i in range(1, 81)) + "\n", encoding="utf-8")
        (ws / "src" / "small_b.py").write_text("\n".join(f"b_{i} = {i}" for i in range(1, 91)) + "\n", encoding="utf-8")
        (ws / "src" / "big_c.py").write_text("\n".join(f"c_{i} = {i}" for i in range(1, 401)) + "\n", encoding="utf-8")
        (ws / "tests" / "test_small.py").write_text("\n".join(f"t_{i} = {i}" for i in range(1, 61)) + "\n", encoding="utf-8")

        ranges = ["src/small_a.py:10-20", "src/small_b.py:5-15", "src/big_c.py:200-210", "tests/test_small.py:10-20"]
        ex_coal = extract_fn(
            ws, ranges, context_lines=5, max_file_chars=14000, max_total_chars=38000, coalesce_small_file_max_lines=260
        )
        assert "### `src/small_a.py` (L1-L80 · COMPLETE)" in ex_coal, ex_coal
        assert "### `src/small_b.py` (L1-L90 · COMPLETE)" in ex_coal, ex_coal
        assert "### `src/big_c.py` (L195-L215)" in ex_coal and "src/big_c.py` (L1-L400" not in ex_coal, ex_coal
        assert "### `tests/test_small.py` (L5-L25)" in ex_coal and "test_small.py` (L1-L60 · COMPLETE)" not in ex_coal, ex_coal

        # Tight budget: base anchors fit, slack~0 -> Pass 2 MUST NOT evict big_c base anchor!
        ex_no_coal = extract_fn(ws, ranges, context_lines=5, max_file_chars=14000, max_total_chars=38000, coalesce_small_file_max_lines=0)
        tight_cap = len(ex_no_coal) + 20
        ex_tight = extract_fn(
            ws, ranges, context_lines=5, max_file_chars=14000, max_total_chars=tight_cap, coalesce_small_file_max_lines=260
        )
        assert "### `src/big_c.py` (L195-L215)" in ex_tight, ex_tight
        assert "### `tests/test_small.py` (L5-L25)" in ex_tight, ex_tight

    # 31d (Scheme 5b + 5c): edit_file unique anchor guard + quality profile keeps strict IMPL_SCHEMA
    lean_worker_md = (PLUGIN_ROOT / "agents" / "pdd-lean-worker.md").read_text(encoding="utf-8")
    impl_md = (PLUGIN_ROOT / "agents" / "code-implementer.md").read_text(encoding="utf-8")
    assert "matches exactly once" in lean_worker_md and "COMPLETE" in lean_worker_md
    assert "确保仅命中 1 处" in impl_md and "确保仅命中 1 处" in wf_src

    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        tid = "20261226-s31-quality-schema"
        _setup_s31_repo(ws, tid, tier="M", profile="quality", n_prod=1)
        q_work_schemas: list[dict] = []

        class QualitySchemaAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.conversation_id = f"s31q-{id(self)}"

            def __call__(self, prompt, schema=None):
                async def _t():
                    if "Work Agent" in self.role:
                        q_work_schemas.append(dict(schema or {}))
                        (ws / "mod_0.py").write_text("def f_0() -> int:\n    return 42\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "# Full quality handoff", "summary": "done"}
                    axis = "standards" if "Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"}

                return _t()

        _exec_workflow(
            {"task_id": tid, "skip_plan": True, "profile": "quality", "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            QualitySchemaAgent,
        )
        assert q_work_schemas and "impl_markdown" in (q_work_schemas[0].get("required") or []), q_work_schemas


def run_workflow_m02_schemes_2_3_tests() -> None:
    """Scenario 32: Verify Schemes 2 + 3 deterministic optimizations & shift-left contracts:
    - 32a (Scheme 2A): _extract_callee_contract_context AST resolution (self._attr.method cross-file,
      ABC -> concrete subclass penetration, direct imported helper, same-class helper, dedup against
      already-visible spans, secret exclusion, non-Python/syntax-error graceful fallback).
    - 32b (Scheme 2B+2C): _summarize_test_diff_entry coverage digest (raises/calls/asserts) +
      anti-weakening circuit breakers (skip/time.sleep/net deleted assertions -> fallback verbatim)
      + E2E balanced vs skip_impl/quality behavior & <= 1-round parallel read Reviewer guard.
    - 32c (Scheme 3A+3B+3C): _needs_cross_layer_contract_check, PLAN_SCHEMA optional callee_ranges,
      _extract_work_callee_excerpts (explicit callee_ranges + AST import backfill + COMPLETE/secret
      exclusion), and full Phase 1 -> Phase 2 -> Phase 4 E2E shift-left self-check injection.
    """
    wf_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = wf_path.read_text(encoding="utf-8")
    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    ns: dict[str, Any] = {"WORKSPACES": [], "ARGS": {}, "phase": lambda *_a, **_kw: None, "log": lambda *_a, **_kw: None}
    exec(compile(prefix_src, str(wf_path), "exec"), ns)

    extract_callee_fn = ns["_extract_callee_contract_context"]
    summarize_test_fn = ns["_summarize_test_diff_entry"]
    capture_bundle_fn = ns["_capture_task_diff_bundle"]
    needs_contract_fn = ns["_needs_cross_layer_contract_check"]
    validate_plan_fn = ns["_validate_plan_contract"]
    extract_work_callee_fn = ns["_extract_work_callee_excerpts"]

    # 32a (Scheme 2A): AST intra-repo callee contract extraction & ABC penetration
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        pkg = ws / "src" / "demo"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "models.py").write_text(
            "def require_non_empty_str(val: str, field: str) -> str:\n"
            "    if not isinstance(val, str) or not val.strip():\n"
            "        raise ValueError(f'{field} required')\n"
            "    return val.strip()\n",
            encoding="utf-8",
        )
        (pkg / "audit.py").write_text(
            "from demo.models import require_non_empty_str\n\n"
            "class AuditLogger:\n"
            "    def record(self, action: str, *, actor: str) -> dict:\n"
            "        clean = require_non_empty_str(actor, 'actor')\n"
            "        return {'action': action, 'actor': clean}\n",
            encoding="utf-8",
        )
        (pkg / "storage.py").write_text(
            "from abc import ABC, abstractmethod\n\n"
            "class StorageBackend(ABC):\n"
            "    @abstractmethod\n"
            "    def commit_transfer(self, src: str, dst: str, amount: int) -> None:\n"
            "        raise NotImplementedError\n\n"
            "class InMemoryStorage(StorageBackend):\n"
            "    def commit_transfer(self, src: str, dst: str, amount: int) -> None:\n"
            "        # atomic under _meta_lock\n"
            "        self._last = (src, dst, amount)\n",
            encoding="utf-8",
        )
        (pkg / "ledger.py").write_text(
            "from demo.audit import AuditLogger\n"
            "from demo.models import require_non_empty_str\n"
            "from demo.storage import StorageBackend\n\n"
            "class Ledger:\n"
            "    def __init__(self, storage: StorageBackend, audit: AuditLogger) -> None:\n"
            "        self._storage = storage\n"
            "        self._audit = audit\n\n"
            "    def _check_currency(self, cur: str) -> str:\n"
            "        return cur.upper()\n"
            + ("\n    # spacer line\n" * 10)
            + "    def transfer(self, src: str, dst: str, amount: int) -> None:\n"
            "        pass\n",
            encoding="utf-8",
        )
        (ws / "src" / "broken.py").write_text("def oops(:\n", encoding="utf-8")
        (ws / "src" / "helper.ts").write_text("export const x = 1;\n", encoding="utf-8")
        (ws / ".env").write_text("API_KEY=secret_value\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "base s32a"], cwd=str(ws), check=True)

        # Modify ledger.py to call cross-file self._audit.record, ABC self._storage.commit_transfer,
        # direct import require_non_empty_str, and same-class self._check_currency
        old_ledger = (pkg / "ledger.py").read_text(encoding="utf-8")
        (pkg / "ledger.py").write_text(
            old_ledger
            + "\n    def transfer_batch(self, src: str, dst: str, amount: int, actor: str = 'sys') -> None:\n"
            "        require_non_empty_str(src, 'src')\n"
            "        self._check_currency('usd')\n"
            "        self._storage.commit_transfer(src, dst, amount)\n"
            "        self._audit.record('BATCH', actor=actor)\n",
            encoding="utf-8",
        )
        (ws / "src" / "helper.ts").write_text("export const x = 2;\n", encoding="utf-8")
        bundle = capture_bundle_fn(ws, [])
        callee_md, callee_hdrs = extract_callee_fn(ws, bundle, max_total_chars=8000)
        assert "src/demo/audit.py" in callee_md and "require_non_empty_str(actor, 'actor')" in callee_md, callee_md
        assert "src/demo/storage.py" in callee_md and "atomic under _meta_lock" in callee_md, callee_md
        assert "src/demo/models.py" in callee_md and "def require_non_empty_str" in callee_md, callee_md
        assert "def _check_currency" in callee_md, callee_md
        assert ".env" not in callee_md and callee_hdrs, (callee_md, callee_hdrs)

        # Deduplication against already_visible_by_file + disable with max_total_chars=0
        callee_dedup, _ = extract_callee_fn(
            ws,
            bundle,
            already_visible_by_file={"src/demo/audit.py": [(1, 20)]},
            max_total_chars=8000,
        )
        assert "src/demo/audit.py" not in callee_dedup and "src/demo/storage.py" in callee_dedup, callee_dedup
        assert extract_callee_fn(ws, bundle, max_total_chars=0) == ("", [])

    # 32b (Scheme 2B): _summarize_test_diff_entry + anti-weakening circuit breakers
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "tests").mkdir()
        (ws / "tests" / "test_big.py").write_text(
            "import unittest\n\nclass TestDemo(unittest.TestCase):\n"
            "    def test_existing(self):\n"
            "        self.assertEqual(1, 1)\n"
            "        self.assertEqual(2, 2)\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "base s32b"], cwd=str(ws), check=True)

        # Add >6KB clean passing unit tests
        big_tests = (
            "import unittest\n\nclass TestDemo(unittest.TestCase):\n"
            "    def test_existing(self):\n"
            "        self.assertEqual(1, 1)\n"
            "        self.assertEqual(2, 2)\n\n"
            "    def test_batch_atomic_and_errors(self):\n"
            "        with self.assertRaises(BatchTransferError):\n"
            "            self.svc.transfer_batch([])\n"
            + "".join(f"        self.assertEqual({i}, {i})  # {'pad_' * 18}\n" for i in range(95))
            + "\n    def test_freeze_reason(self):\n"
            "        with self.assertRaises(InvalidFreezeReasonError):\n"
            "            self.svc.freeze_account('a1', reason='  ')\n"
            "        self.assertTrue(True)\n"
        )
        (ws / "tests" / "test_big.py").write_text(big_tests, encoding="utf-8")
        b_clean = capture_bundle_fn(ws, [])
        t_entry = next(e for e in b_clean["file_patches"] if e["path"] == "tests/test_big.py")
        assert t_entry["bytes"] > 6000
        digest = summarize_test_fn(ws, t_entry, ".handoff/t/diffs/r1.patch", threshold_bytes=6000)
        assert digest is not None and len(digest) < t_entry["bytes"] // 3, digest
        assert "TestDemo.test_batch_atomic_and_errors" in digest and "BatchTransferError" in digest, digest
        assert "transfer_batch" in digest and "InvalidFreezeReasonError" in digest, digest

        # Circuit breaker 1: @unittest.skip / time.sleep -> MUST return None (fallback verbatim)
        (ws / "tests" / "test_big.py").write_text(
            big_tests + "\n    @unittest.skip('flaky')\n    def test_skipped(self):\n        pass\n",
            encoding="utf-8",
        )
        b_skip = capture_bundle_fn(ws, [])
        t_skip = next(e for e in b_skip["file_patches"] if e["path"] == "tests/test_big.py")
        assert summarize_test_fn(ws, t_skip, ".handoff/t/diffs/r1.patch") is None

        # Circuit breaker 2: net deleted assertions -> MUST return None
        (ws / "tests" / "test_big.py").write_text(
            "import unittest\n\nclass TestDemo(unittest.TestCase):\n"
            "    def test_existing(self):\n"
            "        pass\n",
            encoding="utf-8",
        )
        b_del = capture_bundle_fn(ws, [])
        t_del = next(e for e in b_del["file_patches"] if e["path"] == "tests/test_big.py")
        assert summarize_test_fn(ws, t_del, ".handoff/t/diffs/r1.patch") is None

    # 32c (Scheme 3A+3B): _needs_cross_layer_contract_check, _validate_plan_contract(callee_ranges), _extract_work_callee_excerpts
    assert needs_contract_fn("S", "批量原子转账幂等", ["a.py", "b.py", "c.py"]) is False
    assert needs_contract_fn("M", "修改文案", ["a.py"]) is False
    assert needs_contract_fn("M", "修改文案", ["a.py", "b.py", "c.py"]) is True
    assert needs_contract_fn("M", "新增批量原子转账与幂等校验", ["a.py"]) is True
    assert needs_contract_fn("L", "简单任务", ["a.py"]) is True

    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        pkg = ws / "src" / "app"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "service.py").write_text(
            "from app.idempotency import IdempotencyStore\n"
            "from app.storage import StorageBackend\n\n"
            "class Svc:\n    pass\n",
            encoding="utf-8",
        )
        (pkg / "idempotency.py").write_text(
            "class IdempotencyStore:\n"
            "    def reserve(self, key: str) -> None:\n"
            "        pass\n",
            encoding="utf-8",
        )
        (pkg / "storage.py").write_text(
            "class StorageBackend:\n"
            "    def lock_accounts(self, ids):\n"
            "        pass\n"
            "    def commit_transfer(self, src, dst):\n"
            "        pass\n"
            + ("\n# filler\n" * 180),
            encoding="utf-8",
        )
        (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")

        # _validate_plan_contract backward compat + callee_ranges normalization
        c_legacy = validate_plan_fn(ws, "# Plan\n- AC-1: ok\n", ["src/app/service.py"], ["python3 -c 'print(1)'"], ["python3 -c 'print(1)'"], [])
        assert c_legacy["callee_ranges"] == [], c_legacy
        c_with_callee = validate_plan_fn(
            ws, "# Plan\n- AC-1: ok\n", ["src/app/service.py"], ["python3 -c 'print(1)'"], ["python3 -c 'print(1)'"], [],
            ["src/app/service.py:1-5"], ["src/app/idempotency.py:1-3", "  ", 42],
        )
        assert c_with_callee["callee_ranges"] == ["src/app/idempotency.py:1-3"], c_with_callee

        # _extract_work_callee_excerpts merges explicit callee_ranges + AST import backfill & blocks secrets/COMPLETE
        w_callees = extract_work_callee_fn(
            ws,
            ["src/app/service.py"],
            ["src/app/idempotency.py:1-3", ".env:1-1", "../escape.py:1-2"],
            already_injected_text="### `src/app/service.py` (L1-L5 · COMPLETE)\n```text\n1 | x\n```",
            max_total_chars=10000,
        )
        assert "src/app/idempotency.py" in w_callees and "COMPLETE" in w_callees, w_callees
        assert "src/app/storage.py" in w_callees and "def lock_accounts" in w_callees and "def commit_transfer" in w_callees, w_callees
        assert "src/app/service.py" not in w_callees and ".env" not in w_callees, w_callees

    # 32d (Full E2E: Phase 1 -> Phase 2 -> Phase 4 for Schemes 2+3 + skip_impl/quality test-diff bypass)
    with tempfile.TemporaryDirectory() as ws_tmp:
        ws = Path(ws_tmp)
        _init_temp_git_repo(ws)
        (ws / "AGENTS.md").write_text("# Guide\n- Fast: `python3 -c 'print(1)'`\n", encoding="utf-8")
        pkg = ws / "src" / "lf"
        pkg.mkdir(parents=True)
        (ws / "tests").mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "audit.py").write_text(
            "class AuditLogger:\n"
            "    def record(self, action: str, *, actor: str) -> None:\n"
            "        if not actor.strip():\n"
            "            raise ValueError('actor required')\n",
            encoding="utf-8",
        )
        (pkg / "idempotency.py").write_text(
            "def compute_request_hash(payload: dict) -> str:\n"
            "    return str(sorted(payload.items()))\n",
            encoding="utf-8",
        )
        (pkg / "ledger.py").write_text(
            "from lf.audit import AuditLogger\n"
            "from lf.idempotency import compute_request_hash\n\n"
            "class Ledger:\n"
            "    def __init__(self, audit: AuditLogger) -> None:\n"
            "        self._audit = audit\n\n"
            "    def ping(self) -> str:\n"
            "        return 'ok'\n",
            encoding="utf-8",
        )
        (ws / "tests" / "test_fast.py").write_text(
            "import unittest\n\nclass T(unittest.TestCase):\n    def test_base(self):\n        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init s32d"], cwd=str(ws), check=True)

        seen_prompts: dict[str, list[str]] = {"planner": [], "work": [], "reviewer": []}

        class S32E2EAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.prompt = prompt
                self.schema = schema
                self.conversation_id = f"s32d-{id(self)}"

            def _run(self, prompt, schema):
                if "Planner" in self.role:
                    seen_prompts["planner"].append(prompt)
                    assert "callee_ranges" in (schema or {}).get("properties", {}), schema
                    return {
                        "plan_markdown": "# Plan\n## 关键契约与防漏\n- 写前校验 actor\n## 验收标准\n- AC-1: transfer_batch\n",
                        "planned_files": ["src/lf/ledger.py", "tests/test_fast.py"],
                        "fast_verify_commands": ["python3 -c 'print(1)'"],
                        "full_verify_commands": ["python3 -c 'print(1)'"],
                        "target_ranges": ["src/lf/ledger.py:1-10"],
                        "callee_ranges": ["src/lf/audit.py:1-4"],
                        "summary": "plan ok",
                    }
                if "Work Agent" in self.role:
                    seen_prompts["work"].append(prompt)
                    old_l = (pkg / "ledger.py").read_text(encoding="utf-8")
                    (pkg / "ledger.py").write_text(
                        old_l
                        + "\n    def transfer_batch(self, actor: str) -> str:\n"
                        "        h = compute_request_hash({'actor': actor})\n"
                        "        self._audit.record('BATCH', actor=actor)\n"
                        "        return h\n",
                        encoding="utf-8",
                    )
                    (ws / "tests" / "test_fast.py").write_text(
                        "import unittest\n\nclass T(unittest.TestCase):\n    def test_base(self):\n        self.assertTrue(True)\n\n"
                        "    def test_batch_contract(self):\n"
                        "        with self.assertRaises(ValueError):\n"
                        "            self.ledger.transfer_batch('')\n"
                        + "".join(f"        self.assertEqual({i}, {i})  # {'z' * 55}\n" for i in range(95)),
                        encoding="utf-8",
                    )
                    return {"round": 1, "tests_passed": True, "summary": "implemented batch"}
                seen_prompts["reviewer"].append(prompt)
                return {
                    "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                    "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                }

            def __await__(self):
                async def _oneshot():
                    return self._run(self.prompt, self.schema)
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    return self._run(prompt, schema)
                return _turn()

        _, logs_32d = _exec_workflow(
            {
                "requirement": "为 src/lf/ledger.py 新增批量原子转账与幂等校验，调用 audit.record 与 compute_request_hash",
                "tier": "M",
                "profile": "balanced",
                "same_session_plan_mode": "off",
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            S32E2EAgent,
        )
        # Verify Plan 3 in Planner & Work Agent prompts
        assert seen_prompts["planner"] and "跨层与原子性契约自检红线" in seen_prompts["planner"][0]
        assert "Fail-Before-Write" in seen_prompts["planner"][0] and "callee_ranges" in seen_prompts["planner"][0]
        assert seen_prompts["work"] and "关键被调依赖只读契约摘录" in seen_prompts["work"][0]
        assert "src/lf/audit.py" in seen_prompts["work"][0] and "src/lf/idempotency.py" in seen_prompts["work"][0]
        assert "提交前跨层契约自检" in seen_prompts["work"][0]
        assert any("[Work Callee 0-Token]" in l for l in logs_32d), logs_32d
        # Verify Plan 2 in Reviewer prompt (callee contract + summarized large test diff + <=1 round read guard)
        rev_p = seen_prompts["reviewer"][0]
        assert "生产变更调用的同仓关键依赖契约" in rev_p and "actor required" in rev_p and "compute_request_hash" in rev_p, rev_p
        assert "### Test Diff Summary: tests/test_fast.py" in rev_p and "T.test_batch_contract" in rev_p, rev_p
        assert "硬限 <= 1 轮并行补读" in rev_p, rev_p
        assert any("[Callee Contract 0-Token]" in l for l in logs_32d), logs_32d
        assert any("[Test Diff Budget]" in l for l in logs_32d), logs_32d

        # Verify skip_impl=True bypasses test diff summarization (X-01 quality invariant)
        task_dirs = [p for p in (ws / ".handoff").iterdir() if p.is_dir()]
        assert len(task_dirs) == 1
        tid_32 = task_dirs[0].name
        st_32 = json.loads((task_dirs[0] / "state.json").read_text(encoding="utf-8"))
        cp_32 = st_32["context_policy"]
        assert cp_32["callee_contract_max_chars"] == 8000
        assert cp_32["test_diff_inline_max_bytes"] == 6000
        assert cp_32["work_callee_max_total_chars"] == 10000
        assert st_32["plan_contract"]["callee_ranges"] == ["src/lf/audit.py:1-4"]

        skip_rev_prompts: list[str] = []

        class SkipImplCheckAgent(S32E2EAgent):
            def _run(self, prompt, schema):
                skip_rev_prompts.append(prompt)
                if isinstance(schema, dict) and "standards" in (schema.get("properties") or {}):
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                    }
                axis = "standards" if "Standards 轴" in prompt else "spec"
                return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"}

        _exec_workflow(
            {"task_id": tid_32, "skip_impl": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            SkipImplCheckAgent,
        )
        assert skip_rev_prompts and "### Test Diff Summary:" not in skip_rev_prompts[0], skip_rev_prompts[0][:800]
        assert "def test_batch_contract" in skip_rev_prompts[0], skip_rev_prompts[0][:800]

    # Verify agent & protocol doc invariants for Schemes 2+3
    lean_rev_md = (PLUGIN_ROOT / "agents" / "pdd-lean-reviewer.md").read_text(encoding="utf-8")
    plan_rev_md = (PLUGIN_ROOT / "agents" / "planner-reviewer.md").read_text(encoding="utf-8")
    lean_work_md = (PLUGIN_ROOT / "agents" / "pdd-lean-worker.md").read_text(encoding="utf-8")
    code_impl_md = (PLUGIN_ROOT / "agents" / "code-implementer.md").read_text(encoding="utf-8")
    assert "<= 1 parallel read round" in lean_rev_md and "callee contracts" in lean_rev_md
    assert "callee_ranges" in plan_rev_md and "<= 1 轮并行补读" in plan_rev_md
    assert "read-only callee" in lean_work_md and "严禁修改未列入 `planned_files` 的只读依赖文件" in code_impl_md


def run_workflow_p0_workspace_cwd_and_env_blocker_tests() -> None:
    """Scenario 33: P0-1 workspace_root resolution (explicit arg > Cwd > WORKSPACES[0]) + cross-workspace
    subagent guardrails, and P0-2 Phase 3.5 non-timeout no-progress breaker + Surgeon-verified env blocker
    memory across rounds/p2_fix with strict anti-gaming, regression, hard-gate & lean-mode safeguards."""
    wf_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = wf_path.read_text(encoding="utf-8")
    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    ns: dict = {"WORKSPACES": [], "ARGS": {}, "phase": lambda *_a, **_kw: None, "log": lambda *_a, **_kw: None}
    exec(compile(prefix_src, str(wf_path), "exec"), ns)

    resolve_ws = ns["_resolve_workspace_root"]
    norm_sig = ns["_normalize_cmd_failure_signature"]
    eval_env = ns["_evaluate_known_env_gate_failures"]
    rec_env = ns["_record_surgeon_env_blockers"]

    # 33a: Unit tests for _resolve_workspace_root priority & invalid host CWD fallback
    with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
        ra, rb = Path(tmp_a).resolve(), Path(tmp_b).resolve()
        # Same cwd and WORKSPACES[0] -> default
        got, src, prim = resolve_ws({}, (str(ra),), cwd=ra)
        assert got == ra and src == "default" and prim == ra, (got, src, prim)
        # Explicit Cwd override (Cwd=rb while WORKSPACES=(ra,)) -> cwd_override
        got, src, prim = resolve_ws({}, (str(ra),), cwd=rb)
        assert got == rb and src == "cwd_override" and prim == ra, (got, src, prim)
        # Multi-root workspace match -> cwd_workspace
        got, src, prim = resolve_ws({}, (str(ra), str(rb)), cwd=rb)
        assert got == rb and src == "cwd_workspace" and prim == ra, (got, src, prim)
        # Explicit arg overrides both Cwd and WORKSPACES
        got, src, prim = resolve_ws({"workspace_root": str(rb)}, (str(ra),), cwd=ra)
        assert got == rb and src == "explicit_arg" and prim == ra, (got, src, prim)
        got, src, prim = resolve_ws({"workspace_path": str(rb)}, (str(ra),), cwd=ra)
        assert got == rb and src == "explicit_arg" and prim == ra, (got, src, prim)
        # Missing explicit workspace_root must Fail-Fast
        missing_failed = False
        try:
            resolve_ws({"workspace_root": str(rb / "nonexistent-dir")}, (str(ra),), cwd=ra)
        except FileNotFoundError:
            missing_failed = True
        assert missing_failed, "Expected FileNotFoundError for missing explicit workspace_root"
        # Broken host CWD (/ or $HOME) must safely fall back to WORKSPACES[0]
        got_root, src_root, _ = resolve_ws({}, (str(ra),), cwd=Path("/"))
        assert got_root == ra and src_root == "workspaces_fallback", (got_root, src_root)
        got_home, src_home, _ = resolve_ws({}, (str(ra),), cwd=Path.home())
        assert got_home == ra and src_home == "workspaces_fallback", (got_home, src_home)

    # 33b: Unit tests for fine-grained failure fingerprinting & Fail-Closed guards
    sig_env_1 = norm_sig(
        "python3 -m unittest tests/test_guardrails.py",
        1,
        "FAIL: test_mount (GuardrailTests)\nAssertionError: 源码未挂载：bike-svc\nRan 47 tests in 15.721s\n",
    )
    sig_env_2 = norm_sig(
        "python3 -m unittest tests/test_guardrails.py",
        1,
        "FAIL: test_mount (GuardrailTests)\nAssertionError: 源码未挂载：bike-svc\nRan 47 tests in 17.904s\n",
    )
    sig_new_reg = norm_sig(
        "python3 -m unittest tests/test_guardrails.py",
        1,
        "FAIL: test_mount (GuardrailTests)\nFAIL: test_new_feature (GuardrailTests)\nAssertionError: 源码未挂载：bike-svc\nRan 47 tests in 16.100s\n",
    )
    assert sig_env_1 == sig_env_2, "Volatile duration differences must produce identical fingerprint"
    assert sig_env_1 != sig_new_reg, "Additional failing test in same command must produce a new fingerprint"

    # Hard non-cmd failures (secret / AST) or timeout can NEVER be recorded or suppressed as env blocker
    hard_gate = {
        "hard_non_cmd_failures": ["Hardcoded secret detected"],
        "timed_out_commands": [],
        "cmd_failure_sigs": {sig_env_1: {"command": "python3 -m unittest tests/test_guardrails.py", "cmd_sig": "python3 -m unittest tests/test_guardrails.py", "exit_code": 1}},
    }
    known_map: dict = {}
    assert rec_env(known_map, hard_gate, {"failure_category": "env_blocker", "root_cause": "env"}, verified_by="Neon", round_num=1) == []
    assert eval_env(hard_gate, {sig_env_1: {"root_cause": "env"}})["env_only"] is False

    # 33c: E2E P0-1 cross-workspace execution (WORKSPACES=(repo_a,), Cwd=repo_b)
    with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
        repo_a, repo_b = Path(tmp_a).resolve(), Path(tmp_b).resolve()
        _init_temp_git_repo(repo_a)
        _init_temp_git_repo(repo_b)
        (repo_a / "repo_a_only.py").write_text("VALUE = 'A'\n", encoding="utf-8")
        (repo_b / "target_b.py").write_text("def hello() -> str:\n    return 'old'\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo_a), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init a"], cwd=str(repo_a), check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=str(repo_b), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init b"], cwd=str(repo_b), check=True, capture_output=True)

        tid_b = "20261227-s33-cross-ws"
        tdir_b = repo_b / ".handoff" / tid_b
        tdir_b.mkdir(parents=True, exist_ok=True)
        (tdir_b / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: Update target_b.hello\n", encoding="utf-8")
        (tdir_b / "state.json").write_text(
            json.dumps({
                "task_id": tid_b,
                "title": "Cross-repo test",
                "requirement": "Update target_b.hello in repo_b",
                "tier": "S",
                "profile": "balanced",
                "status": "READY_FOR_IMPL",
                "plan_contract": {
                    "ac_ids": ["AC-1"],
                    "planned_files": ["target_b.py"],
                    "fast_verify_commands": ["python3 -c 'import target_b; assert target_b.hello() == \"new\"'"],
                    "full_verify_commands": ["python3 -c 'import target_b; assert target_b.hello() == \"new\"'"],
                    "parallel_groups": [],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid_b}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        seen_prompts: list[str] = []

        class CrossWsAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self._init = prompt or ""

            def __call__(self, prompt, schema=None):
                seen_prompts.append(prompt)

                async def _turn():
                    if "Work Agent" in self.role:
                        (repo_b / "target_b.py").write_text("def hello() -> str:\n    return 'new'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "summary": "updated repo_b"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                    }

                return _turn()

        _, logs_cw = _exec_workflow(
            {
                "task_id": tid_b,
                "skip_plan": True,
                "use_slim_agents": False,
                "run_local_gate": True,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            repo_a,
            CrossWsAgent,
            cwd_override=repo_b,
        )
        assert any(f"workspace_root={repo_b}(cwd_override)" in l for l in logs_cw), logs_cw
        assert any(f"workspace_root={repo_b}" in l and "FINAL_SUMMARY:" in l for l in logs_cw), logs_cw
        assert any("changed_files=1[target_b.py]" in l for l in logs_cw), logs_cw
        assert not (repo_a / ".handoff").exists(), "Must NOT create .handoff in WORKSPACES[0] when Cwd points to repo_b"
        assert any("[Cross-Workspace Mode]" in p and str(repo_b) in p and str(repo_a) in p for p in seen_prompts), seen_prompts

    # 33d: E2E P0-2 Env-blocker fast-audit -> skip R1 LocalGateFix -> R2 & P2 R3 zero-waste + new regression catch
    def _setup_env_gate_repo(ws: Path, tid: str, *, profile: str = "balanced") -> Path:
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def calc(x: int) -> int:\n    return x\n", encoding="utf-8")
        (ws / "env_check.py").write_text(
            "import sys\nprint('ERROR: 源码未挂载或文件系统并非只读：bike-svc')\nsys.exit(1)\n",
            encoding="utf-8",
        )
        (ws / "unit_check.py").write_text(
            "import sys, app\n"
            "ok = (app.calc(2) == 4)\n"
            "if not ok:\n    print('FAIL: test_calc_double (AppTests)\\nAssertionError: expected 4')\n"
            "print('FAIL: test_ro_mount (EnvTests)\\nAssertionError: 源码未挂载：bike-svc')\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init env repo"], cwd=str(ws), check=True, capture_output=True)
        tdir = ws / ".handoff" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "01-plan-handoff.md").write_text("# Plan\n- [ ] AC-1: calc returns x*2\n", encoding="utf-8")
        (tdir / "state.json").write_text(
            json.dumps({
                "task_id": tid,
                "title": "Env blocker resilience",
                "requirement": "Update calc to return x*2",
                "tier": "M",
                "profile": profile,
                "status": "READY_FOR_IMPL",
                "plan_contract": {
                    "ac_ids": ["AC-1"],
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 env_check.py", "python3 unit_check.py"],
                    "full_verify_commands": ["python3 env_check.py", "python3 unit_check.py"],
                    "parallel_groups": [],
                },
                "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
            }),
            encoding="utf-8",
        )
        return tdir

    with tempfile.TemporaryDirectory() as tmp_env:
        ws = Path(tmp_env).resolve()
        tid = "20261227-s33-env-memory"
        _setup_env_gate_repo(ws, tid)
        counts = {"work_turns": 0, "lgf_turns": 0, "surgeons": 0, "reviews": 0}

        class EnvBlockerAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self._init_prompt = prompt or ""

            def __await__(self):
                async def _oneshot():
                    if "Surgeon" in self.role:
                        counts["surgeons"] += 1
                        return {
                            "root_cause": "宿主机未挂载只读源码基线目录 bike-svc，与 app.py 改动无关",
                            "target_files": ["env_check.py"],
                            "fix_steps": ["勿弱化校验，在宿主挂载基线后复跑"],
                            "failure_category": "env_blocker",
                            "env_blocker_commands": ["python3 env_check.py", "python3 unit_check.py"],
                        }
                    raise AssertionError(f"Unexpected oneshot role: {self.role}")

                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        counts["work_turns"] += 1
                        if "Phase 3.5 本地确定性质量门禁未通过" in prompt:
                            counts["lgf_turns"] += 1
                            # R2 intentional regression fix!
                            (ws / "app.py").write_text("def calc(x: int) -> int:\n    return x * 2  # fixed\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": False, "summary": "fixed regression"}
                        if "P2 顺手修复续跑" in prompt:
                            (ws / "app.py").write_text("def calc(x: int) -> int:\n    '''Double x.'''\n    return x * 2\n", encoding="utf-8")
                            return {"round": 3, "tests_passed": False, "summary": "fixed P2-1 docstring"}
                        if "独立双轴 Code Review（Round 1）发现" in prompt:
                            # First introduce a genuine regression on R2 to prove fingerprint mismatch catches it!
                            (ws / "app.py").write_text("def calc(x: int) -> int:\n    return x * 3  # broken\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": False, "summary": "r2 attempt"}
                        # R1 initial implementation: correct code, reports env_blockers
                        (ws / "app.py").write_text("def calc(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
                        return {
                            "round": 1,
                            "tests_passed": False,
                            "summary": "implemented calc*2; only host ro mount fails",
                            "env_blockers": ["env_check.py & unit_check.py: 宿主机未挂载只读源码基线"],
                        }
                    counts["reviews"] += 1
                    if counts["reviews"] == 1:
                        return {
                            "standards": {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["app.py:1 — add comment"], "p2_issues": ["app.py:1 — add docstring"], "summary": "1 P1"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                        }
                    if counts["reviews"] == 2:
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["app.py:1 — add docstring"], "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                        }
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "p2 ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "p2 ok"},
                    }

                return _turn()

        _, logs_r12 = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "run_local_gate": True, "auto_fix_p2_max_items": 0, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            EnvBlockerAgent,
        )
        assert counts["surgeons"] == 1, f"Must invoke Surgeon ONCE in R1 and NEVER in R2: {counts}, logs={logs_r12}"
        assert counts["lgf_turns"] == 1, f"R1 must skip LGF; R2 regression must trigger exactly 1 LGF: {counts}, logs={logs_r12}"
        assert any("ENV_BLOCKER_VERIFIED" in l for l in logs_r12), logs_r12
        assert any("KNOWN_ENV_BLOCKER" in l for l in logs_r12), logs_r12
        st_after_r2 = json.loads((ws / ".handoff" / tid / "state.json").read_text(encoding="utf-8"))
        assert len(st_after_r2.get("known_env_gate_failures") or {}) == 2, st_after_r2

        # Now run P2 Fix R3 continuation: MUST have 0 LocalGateFix and 0 Surgeon!
        _, logs_r3 = _exec_workflow(
            {"task_id": tid, "p2_fix_all": True, "run_local_gate": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            EnvBlockerAgent,
        )
        assert counts["surgeons"] == 1, f"P2 Fix R3 must reuse known env blockers with 0 new Surgeon: {counts}"
        assert counts["lgf_turns"] == 1, f"P2 Fix R3 must have 0 LocalGateFix: {counts}"
        assert any("[Local Gate R3] KNOWN_ENV_BLOCKER" in l for l in logs_r3), logs_r3

    # 33e: Adversarial test — Work Agent falsely claims env_blockers on real code bug -> Surgeon rejects -> forced fix + NO-PROGRESS STOP
    with tempfile.TemporaryDirectory() as tmp_adv:
        ws = Path(tmp_adv).resolve()
        tid = "20261227-s33-adv-env"
        _setup_env_gate_repo(ws, tid)
        adv_counts = {"surgeons": 0, "lgf": 0}

        class AdversarialAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __await__(self):
                async def _oneshot():
                    adv_counts["surgeons"] += 1
                    return {
                        "root_cause": "app.calc 逻辑错误，并非环境问题",
                        "target_files": ["app.py"],
                        "fix_steps": ["修复 app.py 返回 x * 2"],
                        "failure_category": "code_defect",
                    }

                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        if "Phase 3.5 本地确定性质量门禁未通过" in prompt:
                            adv_counts["lgf"] += 1
                            # Intentionally make NO edits to verify NO-PROGRESS STOP kicks in without another Surgeon/LGF!
                            return {"round": 1, "tests_passed": False, "summary": "still stuck"}
                        return {
                            "round": 1,
                            "tests_passed": False,
                            "summary": "claiming env issue falsely",
                            "env_blockers": ["pretending this is an env blocker"],
                        }
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                    }

                return _turn()

        _, logs_adv = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "run_local_gate": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            AdversarialAgent,
        )
        assert adv_counts["surgeons"] == 1, adv_counts
        assert adv_counts["lgf"] == 1, f"Must bounce to LGF after Surgeon rejects claim, then NO-PROGRESS STOP: {adv_counts}, {logs_adv}"
        assert any("Surgeon rejected Work Agent env_blocker claim" in l for l in logs_adv), logs_adv
        assert any("NO-PROGRESS STOP" in l for l in logs_adv), logs_adv
        st_adv = json.loads((ws / ".handoff" / tid / "state.json").read_text(encoding="utf-8"))
        assert not (st_adv.get("known_env_gate_failures") or {}), "Rejected env_blocker claim must NEVER be persisted"

    # 33f: Lean mode safeguard — env_blocker_only=True MUST forbid gate-only-skip-review (force LLM review)
    with tempfile.TemporaryDirectory() as tmp_lean:
        ws = Path(tmp_lean).resolve()
        tid = "20261227-s33-lean-guard"
        _setup_env_gate_repo(ws, tid, profile="lean")
        lean_reviews = [0]

        class LeanEnvAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __await__(self):
                async def _oneshot():
                    return {
                        "root_cause": "宿主机未挂载基线",
                        "target_files": ["env_check.py"],
                        "fix_steps": ["挂基线"],
                        "failure_category": "env_blocker",
                        "env_blocker_commands": ["python3 env_check.py", "python3 unit_check.py"],
                    }

                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def calc(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": False, "summary": "done", "env_blockers": ["ro mount missing"]}
                    lean_reviews[0] += 1
                    return {"passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "lean reviewed"}

                return _turn()

        _, logs_lean = _exec_workflow(
            {"task_id": tid, "skip_plan": True, "profile": "lean", "run_local_gate": True, "auto_commit": False, "auto_push": False, "auto_cleanup": False},
            ws,
            LeanEnvAgent,
        )
        assert lean_reviews[0] == 1, f"Lean mode must NOT skip review when env_blocker_only=True: {logs_lean}"
        assert any("review_mode=single-session-lean-defect" in l for l in logs_lean), logs_lean


def run_workflow_batch_triage_dirty_filter_and_b2_oneshot_tests() -> None:
    """Scenario 34: High-Leverage #1 (pdd-lean-worker/Work Agent batch probes & full-trace triage)
    + High-Leverage #2A (compact init_workflow MCP response), #2B (dirty-file filtering in status/diff_stat),
    and #2C (B2 one-shot run_workflow plan_content materialization + zero-side-effect Fail-Fast)."""
    wf_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = wf_path.read_text(encoding="utf-8")
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    mcp_spec = importlib.util.spec_from_file_location("handoff_mcp_server_s34", mcp_script)
    assert mcp_spec and mcp_spec.loader
    mcp_mod = importlib.util.module_from_spec(mcp_spec)
    mcp_spec.loader.exec_module(mcp_mod)
    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    ns: dict = {"WORKSPACES": [], "ARGS": {}, "phase": lambda *_a, **_kw: None, "log": lambda *_a, **_kw: None}
    exec(compile(prefix_src, str(wf_path), "exec"), ns)
    wf_capture = ns["_capture_task_diff_bundle"]

    # 34a (AC-1): Agent prompts & workflow R1 instructions carry batching + full-trace triage discipline
    lean_worker_path = PLUGIN_ROOT / "agents" / "pdd-lean-worker.md"
    lean_worker_md = lean_worker_path.read_text(encoding="utf-8")
    code_impl_md = (PLUGIN_ROOT / "agents" / "code-implementer.md").read_text(encoding="utf-8")
    assert lean_worker_path.stat().st_size < 2048, f"pdd-lean-worker.md should stay <2KB, got {lean_worker_path.stat().st_size}B"
    assert "compound `run_command`" in lean_worker_md and "untrimmed trace" in lean_worker_md
    assert "COMPLETE" in lean_worker_md and "read-only callee" in lean_worker_md and "matches exactly once" in lean_worker_md
    assert "批量探测与排障收敛" in code_impl_md and "-DtrimStackTrace=false" in code_impl_md
    assert "排障收敛" in wf_src and "-DtrimStackTrace=false" in wf_src

    # 34b (AC-2): init_workflow compact MCP response on large & small dirty repos while state.json keeps full hashes
    with tempfile.TemporaryDirectory() as tmp_large:
        ws = Path(tmp_large).resolve()
        _init_temp_git_repo(ws)
        for i in range(25):
            (ws / f"dirty_{i:02d}.txt").write_text(f"preexisting {i}\n", encoding="utf-8")
        init_res = mcp_mod.tool_init_workflow({"workspace_path": str(ws), "requirement": "large dirty baseline test"})
        gb = init_res["git_baseline"]
        assert "initial_dirty_hashes" not in gb, "MCP init_workflow response must strip initial_dirty_hashes"
        assert gb["initial_dirty_count"] == 26, gb
        assert gb["initial_dirty_hashes_count"] == 26, gb
        assert len(gb["initial_dirty_files"]) == 20, len(gb["initial_dirty_files"])
        assert gb.get("initial_dirty_truncated") is True and gb.get("initial_dirty_omitted_count") == 6, gb
        assert "git_baseline" not in init_res["state"], "MCP init_workflow must not duplicate git_baseline inside state"
        assert "models" in init_res["state"] and "context_policy" in init_res["state"]
        # Disk state.json preserves full baseline & hashes
        disk_st = json.loads(Path(init_res["state_path"]).read_text(encoding="utf-8"))
        assert len(disk_st["git_baseline"]["initial_dirty_files"]) == 26
        assert len(disk_st["git_baseline"]["initial_dirty_hashes"]) == 26

    with tempfile.TemporaryDirectory() as tmp_small:
        ws = Path(tmp_small).resolve()
        _init_temp_git_repo(ws)
        for nm in ("small_a.txt", "small_b.txt", "small_c.txt"):
            (ws / nm).write_text("dirty\n", encoding="utf-8")
        init_small = mcp_mod.tool_init_workflow({"workspace_path": str(ws), "requirement": "small dirty baseline test"})
        gb_s = init_small["git_baseline"]
        assert gb_s["initial_dirty_count"] == 4
        assert sorted(gb_s["initial_dirty_files"]) == ["pre_dirty.txt", "small_a.txt", "small_b.txt", "small_c.txt"]
        assert "initial_dirty_truncated" not in gb_s and "initial_dirty_hashes" not in gb_s

    # 34c (AC-3): _capture_task_diff_bundle & capture_git_summary filter untouched dirty files from status & diff_stat
    with tempfile.TemporaryDirectory() as tmp_dirty:
        ws = Path(tmp_dirty).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def calc(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
        (ws / "staged_task.py").write_text("VAL = 1\n", encoding="utf-8")
        (ws / "dirty_mod.py").write_text("D = 1\n", encoding="utf-8")
        (ws / "dirty_staged.py").write_text("S = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "seed"], cwd=str(ws), check=True, capture_output=True)

        # Create 3 pre-existing dirty files across modified / staged / untracked
        (ws / "dirty_mod.py").write_text("D = 2\n", encoding="utf-8")
        (ws / "dirty_staged.py").write_text("S = 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "dirty_staged.py"], cwd=str(ws), check=True, capture_output=True)
        (ws / "dirty_untracked.txt").write_text("noise\n", encoding="utf-8")

        bl = mcp_mod.capture_git_baseline(ws)
        # Before any task edit -> status, diff_stat, staged_diff_stat must all be empty!
        b0 = wf_capture(ws, bl["initial_dirty_files"], git_baseline=bl)
        m0 = mcp_mod.capture_git_summary(ws, bl["initial_dirty_files"], git_baseline=bl)
        for tag, res in (("wf", b0), ("mcp", m0)):
            assert res["status"] == "", (tag, res["status"])
            assert res["diff_stat"] == "", (tag, res["diff_stat"])
            assert res["staged_diff_stat"] == "", (tag, res["staged_diff_stat"])
            assert res["isolated_dirty_count"] == 3, (tag, res["isolated_dirty_count"])

        # Task modifies app.py (unstaged), stages staged_task.py, and adds untracked new_task.py
        (ws / "app.py").write_text("def calc(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
        (ws / "staged_task.py").write_text("VAL = 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "staged_task.py"], cwd=str(ws), check=True, capture_output=True)
        (ws / "new_task.py").write_text("OK = True\n", encoding="utf-8")

        b1 = wf_capture(ws, bl["initial_dirty_files"], git_baseline=bl)
        m1 = mcp_mod.capture_git_summary(ws, bl["initial_dirty_files"], git_baseline=bl)
        for tag, res in (("wf", b1), ("mcp", m1)):
            assert "app.py" in res["status"] and "staged_task.py" in res["status"] and "new_task.py" in res["status"], (tag, res["status"])
            assert "# (+3 pre-existing dirty file(s) isolated by git_baseline)" in res["status"], (tag, res["status"])
            assert res["isolated_dirty_count"] == 3, (tag, res["isolated_dirty_count"])
            for noise in ("dirty_mod.py", "dirty_staged.py", "dirty_untracked.txt"):
                assert noise not in res["status"], (tag, noise, res["status"])
                assert noise not in res["diff_stat"], (tag, noise, res["diff_stat"])
                assert noise not in res["staged_diff_stat"], (tag, noise, res["staged_diff_stat"])
            assert "app.py" in res["diff_stat"] and "staged_task.py" in res["staged_diff_stat"], (tag, res)

        # Touch dirty_mod.py again -> overlap detection includes it and isolated count drops 3 -> 2
        (ws / "dirty_mod.py").write_text("D = 3\n", encoding="utf-8")
        b2 = wf_capture(ws, bl["initial_dirty_files"], git_baseline=bl)
        m2 = mcp_mod.capture_git_summary(ws, bl["initial_dirty_files"], git_baseline=bl)
        for tag, res in (("wf", b2), ("mcp", m2)):
            assert "dirty_mod.py" in res["overlap_included_files"], (tag, res)
            assert "dirty_mod.py" in res["status"] and "dirty_mod.py" in res["diff_stat"], (tag, res)
            assert res["isolated_dirty_count"] == 2, (tag, res["isolated_dirty_count"])
            assert "dirty_staged.py" not in res["status"] and "dirty_untracked.txt" not in res["status"]

    # 34d (AC-4): B2 one-shot run_workflow(plan_content=...) with pre-existing .active-workflow.json & dirty files
    with tempfile.TemporaryDirectory() as tmp_b2:
        ws = Path(tmp_b2).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def calc(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
        (ws / "unrelated_mod.py").write_text("U = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init b2"], cwd=str(ws), check=True, capture_output=True)

        # Pre-existing dirty files (3) + pre-existing unfinished active workflow sentinel
        (ws / "unrelated_mod.py").write_text("U = 2\n", encoding="utf-8")
        (ws / "unrelated_untracked_1.txt").write_text("n1\n", encoding="utf-8")
        (ws / "unrelated_untracked_2.txt").write_text("n2\n", encoding="utf-8")
        old_tid = "old-active-sentinel"
        old_dir = ws / ".handoff" / old_tid
        old_dir.mkdir(parents=True, exist_ok=True)
        (old_dir / "state.json").write_text(json.dumps({"task_id": old_tid, "status": "READY_FOR_IMPL"}), encoding="utf-8")
        (old_dir / "01-plan-handoff.md").write_text("# Old Plan\n- AC-1: old\n", encoding="utf-8")
        (ws / ".handoff" / ".active-workflow.json").write_text(
            json.dumps({"task_id": old_tid, "state_path": str(old_dir / "state.json")}), encoding="utf-8"
        )

        seen_roles: list[str] = []
        work_prompts: list[str] = []
        rev_prompts: list[str] = []

        class B2OneShotAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                self.type_name = type_name
                self.conversation_id = f"s34-b2-{len(seen_roles)}"

            def __call__(self, prompt, schema=None):
                async def _turn():
                    seen_roles.append(f"{self.role}@{self.type_name}")
                    if "Work Agent" in self.role:
                        work_prompts.append(prompt)
                        (ws / "app.py").write_text("def calc(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
                        (ws / "test_app.py").write_text("from app import calc\nassert calc(3) == 6\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "implemented calc * 2"}
                    rev_prompts.append(prompt)
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "summary": "AC-1 ok"},
                    }

                return _turn()

        _, logs_b2 = _exec_workflow(
            {
                "requirement": "Fix calc to double input",
                "plan_content": "# Fix Calc Double\n\n## 验收标准\n- AC-1: calc(x) returns x * 2 and passes test_app.py\n",
                "planned_files": ["app.py", "new:test_app.py"],
                "fast_verify_commands": ["python3 test_app.py"],
                "full_verify_commands": ["python3 test_app.py"],
                "target_ranges": ["app.py:1-2"],
                "tier": "M",
                "profile": "balanced",
                "use_slim_agents": True,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            B2OneShotAgent,
        )
        assert any("[Plan Materialized 0-Token]" in l for l in logs_b2), logs_b2
        assert not any("Planner" in r for r in seen_roles), f"Planner must be skipped in B2 one-shot: {seen_roles}"
        assert len(work_prompts) == 1 and "def calc(x: int)" in work_prompts[0], work_prompts[:1]
        assert len(rev_prompts) == 1
        assert "app.py" in rev_prompts[0] and "test_app.py" in rev_prompts[0]
        assert "# (+3 pre-existing dirty file(s) isolated by git_baseline)" in rev_prompts[0], rev_prompts[0][:1200]
        for noise in ("unrelated_mod.py", "unrelated_untracked_1.txt", "unrelated_untracked_2.txt"):
            assert noise not in rev_prompts[0], f"Pre-existing dirty file leaked into Reviewer prompt: {noise}"

        ptr_after = json.loads((ws / ".handoff" / ".active-workflow.json").read_text(encoding="utf-8"))
        new_tid = ptr_after["task_id"]
        assert new_tid and new_tid != old_tid, f"B2 one-shot must create a new task_id instead of hijacking {old_tid}"
        assert (ws / ".handoff" / new_tid / "01-plan-handoff.md").exists()
        st_new = json.loads((ws / ".handoff" / new_tid / "state.json").read_text(encoding="utf-8"))
        assert st_new["status"] == "APPROVED" and st_new["title"] == "Fix Calc Double", st_new

    # 34e (AC-5): B2 one-shot Fail-Fast contract & mutual-exclusion validation with ZERO disk side effects
    with tempfile.TemporaryDirectory() as tmp_ff:
        ws = Path(tmp_ff).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init ff"], cwd=str(ws), check=True, capture_output=True)

        sentinel_tid = "sentinel-keep-me"
        sentinel_dir = ws / ".handoff" / sentinel_tid
        sentinel_dir.mkdir(parents=True, exist_ok=True)
        sentinel_ptr_text = json.dumps({"task_id": sentinel_tid, "state_path": str(sentinel_dir / "state.json")})
        (ws / ".handoff" / ".active-workflow.json").write_text(sentinel_ptr_text, encoding="utf-8")

        class NeverCalledAgent:
            def __init__(self, *a, **kw):
                raise AssertionError("Agent must NEVER be spawned when Phase 0 B2 Fail-Fast fails")

        bad_cases = [
            ("missing_ac", {"plan_content": "# Plan without AC\n- do work\n", "planned_files": ["app.py"]}),
            ("missing_file", {"plan_content": "# Plan\n- AC-1: ok\n", "planned_files": ["does_not_exist.py"]}),
            ("invalid_unittest_k", {"plan_content": "# Plan\n- AC-1: ok\n", "planned_files": ["app.py"], "fast_verify_commands": ["python3 -m unittest -k 'not slow'"]}),
            ("mutex_p2", {"plan_content": "# Plan\n- AC-1: ok\n", "p2_fix_all": True}),
            ("mutex_plan_path", {"plan_content": "# Plan\n- AC-1: ok\n", "plan_path": "some_plan.md"}),
        ]
        for label, bad_args in bad_cases:
            raised = False
            try:
                _exec_workflow(bad_args, ws, NeverCalledAgent)
            except ValueError:
                raised = True
            assert raised, f"Expected ValueError for bad B2 case {label}"
        handoff_entries = sorted(p.name for p in (ws / ".handoff").iterdir())
        assert handoff_entries == [".active-workflow.json", sentinel_tid], f"Fail-Fast left orphan artifacts: {handoff_entries}"
        assert (ws / ".handoff" / ".active-workflow.json").read_text(encoding="utf-8") == sentinel_ptr_text

    # 34f (AC-6): Entry skills & protocol docs parity + lean SKILL.md (<16KB) & rule (<24,000B) strict budgets
    main_skill = PLUGIN_ROOT / "skills" / "agy-pdd" / "SKILL.md"
    assert main_skill.stat().st_size < 16 * 1024, f"SKILL.md exceeded 16KB: {main_skill.stat().st_size}B"
    proto_path = PLUGIN_ROOT / "rules" / "handoff-protocol.md"
    assert proto_path.stat().st_size < 24_000, f"handoff-protocol.md exceeded 24,000B: {proto_path.stat().st_size}B"
    for rel_skill in (
        "skills/agy-pdd/SKILL.md",
        "skills/agy-pdd-lean/SKILL.md",
        "skills/agy-pdd-economy/SKILL.md",
        "skills/agy-pdd-quality/SKILL.md",
    ):
        stxt = (PLUGIN_ROOT / rel_skill).read_text(encoding="utf-8")
        assert "plan_content" in stxt, rel_skill
    proto_txt = proto_path.read_text(encoding="utf-8")
    cfg_txt = (PLUGIN_ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    assert "plan_content" in proto_txt and "isolated_dirty_count" in proto_txt
    assert "plan_content" in cfg_txt
    assert "600s" in cfg_txt and "540s" in cfg_txt and "480s" in cfg_txt and "<80k:150s" not in cfg_txt, "docs/configuration.md cache_ttl_tiered drift detected"


def run_workflow_p0_gate_sync_and_p1_maven_jdk_probe_tests() -> None:
    """Scenario 35: Verify P0 fast_verify_commands sync on updated_full_verify_commands adoption
    (including lean R1 self-heal -> gate-only-skip-review, disjoint stale fast heal, and disjoint
    code-defect anti-regression) and P1 Maven parent POM Java version + JAVA_HOME probe."""
    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    tree = ast.parse(wf_src, filename="agy_pdd_workflow.py")
    import shlex as _shlex
    import shutil as _shutil
    import xml.etree.ElementTree as _ET

    helper_ns: dict = {
        "Path": Path,
        "re": re,
        "shlex": _shlex,
        "shutil": _shutil,
        "subprocess": subprocess,
        "json": json,
        "ET": _ET,
    }
    wanted_funcs = {
        "_normalize_verify_cmd_sig",
        "_sync_fast_verify_commands_on_adopt",
        "_split_gate_commands",
        "_check_invalid_unittest_k_expr",
        "_is_safe_discovered_verify_cmd",
        "_xml_local_tag",
        "_parse_java_major",
        "_resolve_maven_local_repo",
        "_parse_single_pom_java_info",
        "_find_maven_parent_pom",
        "_resolve_maven_java_version",
        "_run_quick_cmd",
        "_collect_build_env_hint",
    }
    wanted_consts = {
        "_SAFE_VERIFY_CMD_PREFIXES",
        "_UNSAFE_VERIFY_SHELL_TOKENS",
    }
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if any(t in wanted_consts for t in targets):
                exec(compile(ast.get_source_segment(wf_src, node), "agy_pdd_workflow.py", "exec"), helper_ns)
        elif isinstance(node, ast.FunctionDef) and node.name in wanted_funcs:
            exec(compile(ast.get_source_segment(wf_src, node), "agy_pdd_workflow.py", "exec"), helper_ns)

    sync_fast = helper_ns["_sync_fast_verify_commands_on_adopt"]
    norm_sig = helper_ns["_normalize_verify_cmd_sig"]
    resolve_mvn_java = helper_ns["_resolve_maven_java_version"]
    parse_major = helper_ns["_parse_java_major"]
    is_safe_cmd = helper_ns["_is_safe_discovered_verify_cmd"]

    # 35a (P0 unit): _sync_fast_verify_commands_on_adopt covers all 5 core boundary cases
    healed = "JAVA_HOME=/jdk8 mvn -o test -Dtest=RidingOrderControllerTest"
    old_mvn = "mvn test -Dtest=RidingOrderControllerTest"
    s_cmds, s_chg = sync_fast([old_mvn], [old_mvn], [healed])
    assert s_chg and s_cmds == [healed], (s_cmds, s_chg)

    s_cmds, s_chg = sync_fast(["pytest unit"], ["pytest unit", "pytest integ"], ["pytest unit", "pytest integ -q"])
    assert (not s_chg) and s_cmds == ["pytest unit"], (s_cmds, s_chg)

    s_cmds, s_chg = sync_fast(["pytest unit"], ["pytest unit", "pytest integ"], ["pytest unit -q", "pytest integ"])
    assert s_chg and s_cmds == ["pytest unit -q", "pytest integ"], (s_cmds, s_chg)

    s_cmds, s_chg = sync_fast(["ruff check ."], ["pytest old"], ["pytest new"])
    assert (not s_chg) and s_cmds == ["ruff check ."], (s_cmds, s_chg)

    s_cmds, s_chg = sync_fast(
        ["mvn test -Dtest=Foo"],
        ["mvn test"],
        [healed],
        prev_failed_cmd_sigs={norm_sig("mvn test -Dtest=Foo")},
    )
    assert s_chg and s_cmds == [healed], (s_cmds, s_chg)

    # 35b (P0 E2E): Exact reproduction of lean R1 self-heal when fast == old_full -> Try 1 PASS + gate-only-skip-review
    with tempfile.TemporaryDirectory() as tmp_lean:
        ws = Path(tmp_lean).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def handle(region):\n    return region or ''\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init lean sync"], cwd=str(ws), check=True, capture_output=True)

        broken_cmd = "python3 -c 'import sys; print(\"JDK27_FAIL\"); sys.exit(1)'"
        healed_cmd = "python3 -c 'import app; assert app.handle(\" 315000 \") == \"315000\"; print(\"JDK8_OK\")'"
        seen_roles: list[str] = []
        work_turns = [0]

        class LeanSelfHealAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role
                seen_roles.append(role)

            def __call__(self, prompt, schema=None):
                async def _turn():
                    work_turns[0] += 1
                    (ws / "app.py").write_text(
                        "def handle(region):\n    return region.strip() if region and region.strip() else ''\n",
                        encoding="utf-8",
                    )
                    return {
                        "round": 1,
                        "tests_passed": True,
                        "impl_markdown": "",
                        "summary": "healed command and implemented strip",
                        "updated_full_verify_commands": [healed_cmd],
                        "suggested_commit": {"commit_type": "fix", "scope": "region", "subject": "处理空白 Region 请求头", "body": ""},
                    }

                return _turn()

        _, logs_35b = _exec_workflow(
            {
                "requirement": "Trim Region header and return empty on blank",
                "plan_content": "# Lean Region Trim\n\n## 验收标准\n- AC-1: strip non-blank region and return empty on blank\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": [broken_cmd],
                "full_verify_commands": [broken_cmd],
                "tier": "S",
                "profile": "lean",
                "local_gate_mode": "auto",
                "use_slim_agents": True,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            LeanSelfHealAgent,
        )
        assert work_turns[0] == 1, f"Expected single Work turn with 0 gate retries, got {work_turns[0]}: {logs_35b}"
        assert not any("Surgeon" in r for r in seen_roles), f"Surgeon must not fire: {seen_roles}"
        assert not any("Reviewer" in r for r in seen_roles), f"Lean gate-only-skip-review should skip LLM Reviewer: {seen_roles}"
        assert any("adopted 1 updated full_verify_commands" in l for l in logs_35b), logs_35b
        assert any("synced 1 fast_verify_commands" in l for l in logs_35b), logs_35b
        assert any("review_mode=gate-only-skip-review" in l for l in logs_35b), logs_35b
        ptr_35b = json.loads((ws / ".handoff" / ".active-workflow.json").read_text(encoding="utf-8"))
        st_35b = json.loads(Path(ptr_35b["state_path"]).read_text(encoding="utf-8"))
        assert st_35b["status"] == "APPROVED"
        assert st_35b["plan_contract"]["fast_verify_commands"] == [healed_cmd]
        assert st_35b["plan_contract"]["full_verify_commands"] == [healed_cmd]

    # 35c (P0 E2E): Disjoint fast fails on Try 1 after R1 healed full -> R1.1 repeats healed_cmd -> fast synced & Try 2 PASS
    with tempfile.TemporaryDirectory() as tmp_disj:
        ws = Path(tmp_disj).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init disjoint"], cwd=str(ws), check=True, capture_output=True)

        bad_fast = "python3 -c 'import sys; print(\"DISJ_FAST_FAIL\"); sys.exit(1)'"
        bad_full = "python3 -c 'import sys; print(\"DISJ_FULL_FAIL\"); sys.exit(1)'"
        healed_both = "python3 -c 'import app; assert app.x == 2; print(\"DISJ_HEALED_OK\")'"
        w_turns_c = [0]

        class DisjointHealAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    w_turns_c[0] += 1
                    (ws / "app.py").write_text("x = 2\n", encoding="utf-8")
                    return {
                        "round": 1,
                        "tests_passed": True,
                        "impl_markdown": "",
                        "summary": "healed",
                        "updated_full_verify_commands": [healed_both],
                    }

                return _turn()

        _, logs_35c = _exec_workflow(
            {
                "requirement": "Update x to 2",
                "plan_content": "# Update X\n- AC-1: x == 2\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": [bad_fast],
                "full_verify_commands": [bad_full],
                "tier": "S",
                "profile": "lean",
                "local_gate_mode": "auto",
                "use_slim_agents": True,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            DisjointHealAgent,
        )
        assert w_turns_c[0] == 2, f"Expected R1 + 1 GateFix turn, got {w_turns_c[0]}: {logs_35c}"
        assert any("synced 1 fast_verify_commands" in l for l in logs_35c), logs_35c
        assert any("Local Gate R1] PASS" in l for l in logs_35c), logs_35c

    # 35d (P0 E2E anti-regression): Disjoint fast=[lint] fails due to real code defect; Work Agent fixes code WITHOUT updated_full -> Try 2 MUST still run lint!
    with tempfile.TemporaryDirectory() as tmp_lint:
        ws = Path(tmp_lint).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("VALUE = 0\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init lint"], cwd=str(ws), check=True, capture_output=True)

        lint_cmd = "python3 -c 'import app, sys; sys.exit(0 if app.VALUE == 42 else 1)'"
        test_cmd = "python3 -c 'print(\"TEST_ALWAYS_PASS\")'"
        w_turns_d = [0]

        class CodeFixOnlyAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    w_turns_d[0] += 1
                    if w_turns_d[0] == 1:
                        (ws / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "buggy"}
                    # Keep code buggy on turn 2? Fix on turn 2 and verify lint_cmd runs again!
                    (ws / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
                    return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "fixed"}

                return _turn()

        _, logs_35d = _exec_workflow(
            {
                "requirement": "Set VALUE to 42",
                "plan_content": "# Set Value\n- AC-1: VALUE == 42\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": [lint_cmd],
                "full_verify_commands": [test_cmd],
                "tier": "S",
                "profile": "lean",
                "local_gate_mode": "auto",
                "use_slim_agents": True,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            CodeFixOnlyAgent,
        )
        assert w_turns_d[0] == 2, f"Expected Try 1 lint fail -> Try 2 pass: {logs_35d}"
        assert any("Local Gate R1 Try 1] cmd 1/1 -> FAIL" in l for l in logs_35d), logs_35d
        assert any("Local Gate R1 Try 2] cmd 1/1 -> PASS" in l for l in logs_35d), logs_35d
        assert not any("synced " in l and "fast_verify_commands" in l for l in logs_35d), logs_35d
        ptr_35d = json.loads((ws / ".handoff" / ".active-workflow.json").read_text(encoding="utf-8"))
        st_35d = json.loads(Path(ptr_35d["state_path"]).read_text(encoding="utf-8"))
        assert st_35d["plan_contract"]["fast_verify_commands"] == [lint_cmd]

    # 35e (P1 unit): Maven parent POM JDK version resolution (direct, comments, parent in m2, grandparent, SNAPSHOT fallback, relativePath, cycle safety, JAVA_HOME safe prefix)
    assert parse_major("1.8") == 8 and parse_major("1.8.0_362") == 8 and parse_major("27.0.1.0.3") == 27
    assert parse_major("${java.version}") is None
    assert is_safe_cmd("JAVA_HOME=/Library/Java/JavaVirtualMachines/zulu-8.jdk/Contents/Home mvn -o test -Dtest=Foo")
    assert is_safe_cmd("./mvnw test -Dtest=Foo")
    assert is_safe_cmd("JAVA_HOME='/Library/Java/My JDK 17/Contents/Home' ./mvnw test -Dtest=Foo")
    assert is_safe_cmd('JAVA_HOME="/Library/Java/My JDK 17/Contents/Home" mvn test')
    assert not is_safe_cmd("JAVA_HOME='/unterminated mvn test")
    assert not is_safe_cmd("JAVA_HOME=$(/usr/libexec/java_home -v 1.8) mvn test")

    with tempfile.TemporaryDirectory() as tmp_mvn:
        root = Path(tmp_mvn)
        m2 = root / "m2"

        # Case 1: Child uses <source>${java.version}</source> + XML comment trap, parent in m2 defines 1.8
        ws1 = root / "order-service"
        ws1.mkdir()
        (ws1 / "pom.xml").write_text(
            """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>com.example</groupId>
    <artifactId>example-service-starter</artifactId>
    <version>1.4.FW-SNAPSHOT</version>
  </parent>
  <artifactId>order-service</artifactId>
  <!-- <java.version>21</java.version> -->
  <build><plugins><plugin>
    <groupId>org.apache.maven.plugins</groupId>
    <artifactId>maven-compiler-plugin</artifactId>
    <configuration>
      <source>${java.version}</source>
      <target>${java.version}</target>
    </configuration>
  </plugin></plugins></build>
</project>
""",
            encoding="utf-8",
        )
        parent1_dir = m2 / "com" / "example" / "example-service-starter" / "1.4.FW-SNAPSHOT"
        parent1_dir.mkdir(parents=True)
        (parent1_dir / "example-service-starter-1.4.FW-SNAPSHOT.pom").write_text(
            """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <groupId>com.example</groupId>
  <artifactId>example-service-starter</artifactId>
  <version>1.4.FW-SNAPSHOT</version>
  <properties><java.version>1.8</java.version></properties>
</project>
""",
            encoding="utf-8",
        )
        ver1, src1 = resolve_mvn_java(ws1, m2_repo=m2)
        assert ver1 == "1.8" and "example-service-starter:1.4.FW-SNAPSHOT" in src1, (ver1, src1)

        # Case 2: 2-level grandparent inheritance + SNAPSHOT timestamped pom fallback
        ws2 = root / "svc-child"
        ws2.mkdir()
        (ws2 / "pom.xml").write_text(
            """<project>
  <parent><groupId>com.acme</groupId><artifactId>mid-parent</artifactId><version>2.0-SNAPSHOT</version><relativePath/></parent>
  <artifactId>svc-child</artifactId>
</project>""",
            encoding="utf-8",
        )
        mid_dir = m2 / "com" / "acme" / "mid-parent" / "2.0-SNAPSHOT"
        mid_dir.mkdir(parents=True)
        (mid_dir / "mid-parent-2.0-20261228.010101-1.pom").write_text(
            """<project>
  <parent><groupId>com.acme</groupId><artifactId>root-parent</artifactId><version>1.0.0</version></parent>
  <artifactId>mid-parent</artifactId>
</project>""",
            encoding="utf-8",
        )
        gp_dir = m2 / "com" / "acme" / "root-parent" / "1.0.0"
        gp_dir.mkdir(parents=True)
        (gp_dir / "root-parent-1.0.0.pom").write_text(
            "<project><groupId>com.acme</groupId><artifactId>root-parent</artifactId><properties><maven.compiler.release>11</maven.compiler.release></properties></project>",
            encoding="utf-8",
        )
        ver2, src2 = resolve_mvn_java(ws2, m2_repo=m2)
        assert ver2 == "11" and "root-parent:1.0.0" in src2, (ver2, src2)

        # Case 3: Multi-module local <relativePath> + child property override
        multi_root = root / "multi-repo"
        sub_mod = multi_root / "sub-mod"
        sub_mod.mkdir(parents=True)
        (multi_root / "pom.xml").write_text(
            "<project><groupId>com.acme</groupId><artifactId>multi-root</artifactId><version>1.0</version><properties><java.version>11</java.version></properties></project>",
            encoding="utf-8",
        )
        (sub_mod / "pom.xml").write_text(
            "<project><parent><groupId>com.acme</groupId><artifactId>multi-root</artifactId><version>1.0</version></parent><artifactId>sub-mod</artifactId></project>",
            encoding="utf-8",
        )
        ver3, src3 = resolve_mvn_java(sub_mod, m2_repo=m2)
        assert ver3 == "11" and "multi-root:1.0" in src3, (ver3, src3)

        (sub_mod / "pom.xml").write_text(
            "<project><parent><groupId>com.acme</groupId><artifactId>multi-root</artifactId><version>1.0</version></parent><artifactId>sub-mod</artifactId><properties><java.version>17</java.version></properties></project>",
            encoding="utf-8",
        )
        ver3b, src3b = resolve_mvn_java(sub_mod, m2_repo=m2)
        assert ver3b == "17" and src3b == "pom.xml", (ver3b, src3b)

        # Case 4: Cyclic parent safety (must terminate cleanly without infinite recursion)
        cyc_dir = m2 / "com" / "cyc" / "loop" / "1.0"
        cyc_dir.mkdir(parents=True)
        (cyc_dir / "loop-1.0.pom").write_text(
            "<project><parent><groupId>com.cyc</groupId><artifactId>loop</artifactId><version>1.0</version></parent><groupId>com.cyc</groupId><artifactId>loop</artifactId></project>",
            encoding="utf-8",
        )
        ws_cyc = root / "cyc-app"
        ws_cyc.mkdir()
        (ws_cyc / "pom.xml").write_text(
            "<project><parent><groupId>com.cyc</groupId><artifactId>loop</artifactId><version>1.0</version><relativePath/></parent><artifactId>cyc-app</artifactId></project>",
            encoding="utf-8",
        )
        ver4, src4 = resolve_mvn_java(ws_cyc, m2_repo=m2)
        assert ver4 == "" and src4 == "", (ver4, src4)

        # Case 5: Child <maven.compiler.release>17 overrides parent hardcoded compiler <source>/<target> 1.8
        rel_parent_dir = m2 / "com" / "acme" / "legacy-parent" / "1.0"
        rel_parent_dir.mkdir(parents=True)
        (rel_parent_dir / "legacy-parent-1.0.pom").write_text(
            """<project>
  <groupId>com.acme</groupId><artifactId>legacy-parent</artifactId><version>1.0</version>
  <build><plugins><plugin>
    <artifactId>maven-compiler-plugin</artifactId>
    <configuration><source>1.8</source><target>1.8</target></configuration>
  </plugin></plugins></build>
</project>""",
            encoding="utf-8",
        )
        ws_rel = root / "modern-child"
        ws_rel.mkdir()
        (ws_rel / "pom.xml").write_text(
            """<project>
  <parent><groupId>com.acme</groupId><artifactId>legacy-parent</artifactId><version>1.0</version><relativePath/></parent>
  <artifactId>modern-child</artifactId>
  <properties><maven.compiler.release>17</maven.compiler.release></properties>
</project>""",
            encoding="utf-8",
        )
        ver5, src5 = resolve_mvn_java(ws_rel, m2_repo=m2)
        assert ver5 == "17" and src5 == "pom.xml", (ver5, src5)

        # Case 6: Large parent POM (>128 KB) must not be truncated into invalid XML
        big_dir = m2 / "com" / "acme" / "huge-parent" / "3.0.0"
        big_dir.mkdir(parents=True)
        pad = "<!-- " + ("x" * 150000) + " -->"
        (big_dir / "huge-parent-3.0.0.pom").write_text(
            f"<project><groupId>com.acme</groupId><artifactId>huge-parent</artifactId><version>3.0.0</version>"
            f"{pad}<properties><java.version>21</java.version></properties></project>",
            encoding="utf-8",
        )
        ws_big = root / "big-parent-app"
        ws_big.mkdir()
        (ws_big / "pom.xml").write_text(
            "<project><parent><groupId>com.acme</groupId><artifactId>huge-parent</artifactId><version>3.0.0</version><relativePath/></parent></project>",
            encoding="utf-8",
        )
        ver6, src6 = resolve_mvn_java(ws_big, m2_repo=m2)
        assert ver6 == "21" and "huge-parent:3.0.0" in src6, (ver6, src6)

        # Case 7: _collect_build_env_hint uses -F failfast on java_home (no bogus JAVA_HOME on missing JDK)
        # and does not trigger Maven probe for non-Java projects
        ws_py = root / "py-only"
        ws_py.mkdir()
        (ws_py / "pyproject.toml").write_text("[project]\nname='py-only'\n", encoding="utf-8")
        ws_j25 = root / "java25-app"
        ws_j25.mkdir()
        (ws_j25 / "pom.xml").write_text(
            "<project><properties><maven.compiler.release>25</maven.compiler.release></properties></project>",
            encoding="utf-8",
        )
        fake_jdk17 = root / "fake-jdk-17"
        fake_jdk17.mkdir()
        ws_j17 = root / "java17-app"
        ws_j17.mkdir()
        (ws_j17 / "pom.xml").write_text(
            "<project><properties><java.version>17</java.version></properties></project>",
            encoding="utf-8",
        )
        seen_jh_cmds: list[list[str]] = []
        orig_run_quick = helper_ns["_run_quick_cmd"]

        def _fake_run_quick(ws_arg, cmd_arg, timeout=2):
            if cmd_arg and cmd_arg[0] == "java":
                return 0, 'openjdk version "27.0.1.0.3" 2026-09-15'
            if cmd_arg and cmd_arg[0] == "/usr/libexec/java_home":
                seen_jh_cmds.append(list(cmd_arg))
                assert "-F" in cmd_arg, f"java_home must pass -F failfast flag: {cmd_arg}"
                if "17" in cmd_arg:
                    return 0, str(fake_jdk17)
                return 1, "Unable to locate a Java Runtime"
            return 1, ""

        helper_ns["_run_quick_cmd"] = _fake_run_quick
        try:
            collect_hint = helper_ns["_collect_build_env_hint"]
            py_hint = collect_hint(ws_py)
            assert "Java / Maven" not in py_hint and "Python" in py_hint, py_hint
            assert not seen_jh_cmds, f"Non-Java project must not invoke java_home: {seen_jh_cmds}"

            j25_hint = collect_hint(ws_j25)
            assert "JAVA_HOME=" not in j25_hint, f"Missing target JDK must not emit JAVA_HOME: {j25_hint}"
            assert "版本不一致（目标 Java 25" in j25_hint, j25_hint

            j17_hint = collect_hint(ws_j17)
            if Path("/usr/libexec/java_home").is_file():
                assert f"JAVA_HOME={fake_jdk17}" in j17_hint, j17_hint
                assert any("-F" in c and "25" in c for c in seen_jh_cmds), seen_jh_cmds
                assert any("-F" in c and "17" in c for c in seen_jh_cmds), seen_jh_cmds
        finally:
            helper_ns["_run_quick_cmd"] = orig_run_quick


def run_workflow_full_verify_timeout_decoupling_tests() -> None:
    """Scenario 36: Verify `full_verify_timeout_seconds` decoupling from `local_gate_timeout_seconds`
    (defaults, legacy single-timeout compatibility, resume inheritance, parallel & serial full gate
    execution, dual-branch hang-vs-slow-suite timeout hint, and doc sync)."""
    wf_src = (PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py").read_text(encoding="utf-8")
    tree = ast.parse(wf_src, filename="agy_pdd_workflow.py")
    import math as _math
    helper_ns: dict = {"math": _math}
    wanted_names = {
        "DEFAULT_LOCAL_GATE_TIMEOUT_SECONDS",
        "DEFAULT_FULL_VERIFY_TIMEOUT_SECONDS",
    }
    wanted_funcs = {
        "_coerce_explicit_timeout_seconds",
        "_coerce_persisted_timeout_seconds",
        "_resolve_gate_timeouts",
        "_format_timeout_failure",
    }
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id in wanted_names:
                    exec(compile(ast.Module(body=[node], type_ignores=[]), "agy_pdd_workflow.py", "exec"), helper_ns)
        elif isinstance(node, ast.FunctionDef) and node.name in wanted_funcs:
            exec(compile(ast.Module(body=[node], type_ignores=[]), "agy_pdd_workflow.py", "exec"), helper_ns)

    resolve_timeouts = helper_ns["_resolve_gate_timeouts"]
    format_timeout = helper_ns["_format_timeout_failure"]

    # 36a: Unit tests for `_resolve_gate_timeouts` precedence, legacy compatibility, bool/non-finite guards & resume inheritance
    assert resolve_timeouts(None, None) == (90, 240)
    assert resolve_timeouts(1, None) == (1, 1), "Legacy explicit local_gate_timeout_seconds-only must control both"
    assert resolve_timeouts(180, None) == (180, 180)
    assert resolve_timeouts(None, 360) == (90, 360)
    assert resolve_timeouts(45, 300) == (45, 300)
    assert resolve_timeouts(0, -5) == (1, 1)
    assert resolve_timeouts(None, None, {"local_gate_timeout_seconds": 60, "full_verify_timeout_seconds": 360}) == (60, 360)
    assert resolve_timeouts(None, None, {"local_gate_timeout_seconds": 90}) == (90, 240), "Legacy state without full_verify_timeout_seconds should upgrade full to 240"
    assert resolve_timeouts(None, None, {"local_gate_timeout_seconds": 300}) == (300, 300)
    assert resolve_timeouts(None, 420, {"local_gate_timeout_seconds": 60, "full_verify_timeout_seconds": 360}) == (60, 420)
    assert resolve_timeouts(30, None, {"local_gate_timeout_seconds": 60, "full_verify_timeout_seconds": 360}) == (30, 30)

    # Reject explicit bool and non-finite floats (fail-fast ValueError)
    for bad_pair in ((True, None), (False, None), (None, False), (None, True), (float("nan"), None), (None, float("inf"))):
        try:
            resolve_timeouts(*bad_pair)
            raise AssertionError(f"Expected ValueError for {bad_pair!r}")
        except ValueError:
            pass
    # Corrupted persisted state values safely fall back to defaults instead of crashing or coercing bool->1
    assert resolve_timeouts(None, None, {"local_gate_timeout_seconds": float("nan"), "full_verify_timeout_seconds": float("inf")}) == (90, 240)
    assert resolve_timeouts(None, None, {"local_gate_timeout_seconds": True, "full_verify_timeout_seconds": False}) == (90, 240)

    hint_full = format_timeout("sh scripts/verify.sh", 240, ".handoff/t/logs/cmd.log", "(no output)")
    assert "process.exit(0)" in hint_full and "updated_full_verify_commands" in hint_full and "full_verify_timeout_seconds" in hint_full and "summary" in hint_full, hint_full
    hint_fast = format_timeout("npm run smoke", 90, ".handoff/t/logs/fast.log", "(no output)", timeout_arg_name="local_gate_timeout_seconds")
    assert "快门禁命令" in hint_fast and "完整 `full_verify_commands` 列表" in hint_fast and "切勿仅回传修正后的快门禁子命令" in hint_fast and "local_gate_timeout_seconds" in hint_fast, hint_fast

    # 36b: E2E auto-parallel gate: fast timeout=1s, full timeout=5s -> 1.5s full suite PASSES without spurious timeout,
    # persists both timeouts in context_policy, and inherits them on P2 resume!
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'v1'\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(ws), check=True, capture_output=True)

        fast_cmd = "python3 -c 'print(\"FAST_OK\")'"
        slow_full_cmd = "python3 -c 'import time; time.sleep(1.5); print(\"FULL_SLOW_OK\")'"
        w_cnt = [0]

        class DecoupledTimeoutAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        w_cnt[0] += 1
                        val = "v2" if w_cnt[0] == 1 else "v3"
                        (ws / "app.py").write_text(f"def greet() -> str:\n    return '{val}'\n", encoding="utf-8")
                        return {"round": w_cnt[0], "tests_passed": True, "impl_markdown": "", "summary": f"done {val}"}
                    p2 = ["app.py:1 — minor style tweak"] if w_cnt[0] == 1 else []
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": p2, "markdown_report": "", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                    }
                return _turn()

        _, logs_b = _exec_workflow(
            {
                "requirement": "Update greet to v2",
                "plan_content": "# Plan\n- AC-1: greet returns v2\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": [fast_cmd],
                "full_verify_commands": [slow_full_cmd],
                "tier": "M",
                "profile": "balanced",
                "local_gate_mode": "auto",
                "local_gate_parallel_grace_seconds": 0.1,
                "local_gate_timeout_seconds": 1,
                "full_verify_timeout_seconds": 5,
                "auto_fix_p2_max_items": 0,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            DecoupledTimeoutAgent,
        )
        assert any("[Local Gate R1 Try 1] running cmd 1/1 (timeout=1s):" in l for l in logs_b), logs_b
        assert any("[Local Gate R1 Try 1 Full] running cmd 1/1 (timeout=5s):" in l for l in logs_b), logs_b
        assert any("[Local Gate R1 Async] PASS" in l for l in logs_b), logs_b
        assert not any("TIMEOUT" in l for l in logs_b), logs_b

        active_ptr = json.loads((ws / ".handoff" / ".active-workflow.json").read_text(encoding="utf-8"))
        tid_b = active_ptr["task_id"]
        st_b = json.loads((ws / ".handoff" / tid_b / "state.json").read_text(encoding="utf-8"))
        assert st_b["context_policy"]["local_gate_timeout_seconds"] == 1, st_b["context_policy"]
        assert st_b["context_policy"]["full_verify_timeout_seconds"] == 5, st_b["context_policy"]

        # P2 resume WITHOUT passing timeout args must inherit (1, 5)
        _, logs_p2 = _exec_workflow(
            {
                "task_id": tid_b,
                "p2_fix_all": True,
                "local_gate_mode": "auto",
                "local_gate_parallel_grace_seconds": 0.1,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            DecoupledTimeoutAgent,
        )
        assert any("[Local Gate R2 Try 1] running cmd 1/1 (timeout=1s):" in l for l in logs_p2), logs_p2
        assert any("[Local Gate R2 Try 1 Full] running cmd 1/1 (timeout=5s):" in l for l in logs_p2), logs_p2
        assert any("[Local Gate R2 Async] PASS" in l for l in logs_p2), logs_p2
        assert not any("TIMEOUT" in l for l in logs_p2), logs_p2

    # 36c: E2E serial mode uses full_verify_timeout_seconds (5s) for synchronous full suite
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'v1'\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(ws), check=True, capture_output=True)

        class SerialPassAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'v2'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "done"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                    }
                return _turn()

        _, logs_c = _exec_workflow(
            {
                "requirement": "Update greet serial",
                "plan_content": "# Plan\n- AC-1: greet returns v2\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -c 'print(\"FAST_OK\")'"],
                "full_verify_commands": ["python3 -c 'import time; time.sleep(1.5); print(\"SERIAL_FULL_OK\")'"],
                "tier": "M",
                "profile": "balanced",
                "local_gate_mode": "serial",
                "local_gate_timeout_seconds": 1,
                "full_verify_timeout_seconds": 5,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            SerialPassAgent,
        )
        assert any("[Local Gate R1 Try 1] running cmd 1/1 (timeout=5s):" in l for l in logs_c), logs_c
        assert any("[Local Gate R1] PASS" in l for l in logs_c), logs_c
        assert not any("TIMEOUT" in l for l in logs_c), logs_c

    # 36c2 (P2-1): E2E auto mode with fast == full (pre_runs_full_suite=True) also uses full_verify_timeout_seconds (5s)
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'v1'\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(ws), check=True, capture_output=True)

        same_full_cmd = "python3 -c 'import time; time.sleep(1.5); print(\"AUTO_SAME_FULL_OK\")'"
        _, logs_c2 = _exec_workflow(
            {
                "requirement": "Update greet auto fast==full",
                "plan_content": "# Plan\n- AC-1: greet returns v2\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": [same_full_cmd],
                "full_verify_commands": [same_full_cmd],
                "tier": "M",
                "profile": "balanced",
                "local_gate_mode": "auto",
                "local_gate_timeout_seconds": 1,
                "full_verify_timeout_seconds": 5,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            SerialPassAgent,
        )
        assert any("[Local Gate R1 Try 1] running cmd 1/1 (timeout=5s):" in l for l in logs_c2), logs_c2
        assert any("[Local Gate R1] PASS" in l for l in logs_c2), logs_c2
        assert not any("TIMEOUT" in l for l in logs_c2), logs_c2

    # 36f (P1-1 + P1-2): Fast gate times out (1s), Work Agent keeps code & returns full_verify_commands unchanged
    # -> _sync_fast_verify_commands_on_adopt replaces stale fast_verify_cmds; 3-tuple curr_sig must NOT trigger ANTI-DEADLOCK STOP!
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'v1'\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(ws), check=True, capture_output=True)

        slow_fast_cmd = "python3 -c 'import time; time.sleep(2.5)'"
        valid_full_cmd = "python3 -c 'import time; time.sleep(1.5); print(\"FULL_SURVIVED_FAST_SYNC\")'"
        fast_prompts: list[str] = []

        class FastTimeoutSyncAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        if not fast_prompts:
                            fast_prompts.append("r1")
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'v2'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "r1"}
                        fast_prompts.append(prompt)
                        return {
                            "round": 1,
                            "tests_passed": True,
                            "impl_markdown": "",
                            "summary": "keep full suite and drop stale fast cmd",
                            "updated_full_verify_commands": [valid_full_cmd],
                        }
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                    }
                return _turn()

        _, logs_f = _exec_workflow(
            {
                "requirement": "Fast gate timeout self-heal sync",
                "plan_content": "# Plan\n- AC-1: greet returns v2\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": [slow_fast_cmd],
                "full_verify_commands": [valid_full_cmd],
                "tier": "M",
                "profile": "balanced",
                "local_gate_mode": "auto",
                "local_gate_timeout_seconds": 1,
                "full_verify_timeout_seconds": 5,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            FastTimeoutSyncAgent,
        )
        assert len(fast_prompts) == 2, fast_prompts
        assert "快门禁命令" in fast_prompts[1] and "完整 `full_verify_commands` 列表" in fast_prompts[1], fast_prompts[1]
        assert any("synced 1 fast_verify_commands" in l for l in logs_f), logs_f
        assert not any("ANTI-DEADLOCK STOP" in l for l in logs_f), logs_f
        assert any("[Local Gate R1 Try 2] running cmd 1/1 (timeout=5s):" in l for l in logs_f), logs_f
        assert any("[Local Gate R1] PASS" in l for l in logs_f), logs_f

    # 36d: E2E async full timeout hint surfaces both hang & slow-suite split guidance to Work Agent
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir).resolve()
        _init_temp_git_repo(ws)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'v1'\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(ws), check=True, capture_output=True)

        veto_prompts: list[str] = []

        class VetoTimeoutHintAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.role = role

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        if not veto_prompts:
                            veto_prompts.append("r1")
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'v2'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "r1"}
                        veto_prompts.append(prompt)
                        return {
                            "round": 1,
                            "tests_passed": True,
                            "impl_markdown": "",
                            "summary": "split full suite",
                            "updated_full_verify_commands": ["python3 -c 'print(\"SPLIT_OK\")'"],
                        }
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                    }
                return _turn()

        _, logs_d = _exec_workflow(
            {
                "requirement": "Test timeout hint",
                "plan_content": "# Plan\n- AC-1: ok\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -c 'print(\"FAST_OK\")'"],
                "full_verify_commands": ["python3 -c 'import time; time.sleep(3)'"],
                "tier": "M",
                "profile": "balanced",
                "local_gate_mode": "auto",
                "local_gate_parallel_grace_seconds": 0.1,
                "local_gate_timeout_seconds": 1,
                "full_verify_timeout_seconds": 1,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            VetoTimeoutHintAgent,
        )
        assert len(veto_prompts) == 2, veto_prompts
        assert "full_verify_timeout_seconds" in veto_prompts[1] and "切勿仅在 `summary` 中口头说明" in veto_prompts[1], veto_prompts[1]
        assert any("VETO RESOLVED (no code diff change; full_verify PASS) -> APPROVED" in l for l in logs_d), logs_d

    # 36e: Doc sync check
    for rel in ("docs/configuration.md", "skills/agy-pdd/references/workflow-reference.md"):
        txt = (PLUGIN_ROOT / rel).read_text(encoding="utf-8")
        assert "full_verify_timeout_seconds" in txt, f"Missing full_verify_timeout_seconds in {rel}"


def run_workflow_explicit_model_routing_hardening_tests() -> None:
    """Scenario 37: Explicit model routing hardening — never emit 'pro'/'flash'/'flash_lite' on
    fallback, overrides, or CLI bridge; all subagent markdown definitions omit frontmatter 'model:'."""
    workflow_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = workflow_path.read_text(encoding="utf-8")
    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    ns: dict = {
        "log": lambda *a: None,
        "agent": None,
        "tokens_used": lambda _h: {},
    }
    exec(compile(prefix_src, str(workflow_path), "exec"), ns)

    DISPLAY_TO_CLI_MODEL = ns["DISPLAY_TO_CLI_MODEL"]
    _resolve_model_fallback = ns["_resolve_model_fallback"]
    _normalize_explicit_model = ns["_normalize_explicit_model"]
    _extract_model_overrides = ns["_extract_model_overrides"]
    forbidden_aliases = {"pro", "flash", "flash_lite", "flash-lite", "inherit"}

    # 37a: Every explicit model, CLI ID & legacy alias falls back strictly to explicit models and terminates cleanly
    for display_name, cli_id in DISPLAY_TO_CLI_MODEL.items():
        cur = display_name
        visited: set[str] = set()
        for _ in range(10):
            nxt = _resolve_model_fallback(cur)
            if nxt is None:
                break
            assert nxt.lower() not in forbidden_aliases, (cur, nxt)
            assert nxt in DISPLAY_TO_CLI_MODEL, (cur, nxt)
            assert nxt not in visited, f"Cycle detected in fallback chain starting at {display_name}: {visited}"
            visited.add(nxt)
            cur = nxt
        else:
            raise AssertionError(f"Fallback chain did not terminate for {display_name}")
        assert _resolve_model_fallback(cli_id) == _resolve_model_fallback(display_name), (cli_id, display_name)

    assert _resolve_model_fallback("Gemini Neon (XHigh)") == "Gemini Neon (High)"
    assert _resolve_model_fallback("Gemini Neon (High)") == "Gemini Neon (Medium)"
    assert _resolve_model_fallback("Gemini Neon (Medium)") == "Gemini Helium (High)"
    assert _resolve_model_fallback("Gemini Helium (High)") == "Gemini Helium (Medium)"
    assert _resolve_model_fallback("Gemini Helium (Medium)") == "Gemini Helium (Low)"
    assert _resolve_model_fallback("Gemini Helium (Low)") is None
    assert _resolve_model_fallback("gemini-4-neon-high") == "Gemini Neon (Medium)"
    assert _resolve_model_fallback("pro") == "Gemini Helium (High)"
    assert _resolve_model_fallback("flash") == "Gemini Helium (Low)"
    assert _resolve_model_fallback("flash_lite") is None
    assert _resolve_model_fallback("inherit") is None
    assert _resolve_model_fallback("") is None

    # 37b: _normalize_explicit_model & _extract_model_overrides rewrite tier aliases while preserving explicit/inherit
    assert _normalize_explicit_model("pro") == "Gemini Neon (High)"
    assert _normalize_explicit_model(" PRO ") == "Gemini Neon (High)"
    assert _normalize_explicit_model("flash") == "Gemini Helium (High)"
    assert _normalize_explicit_model("flash_lite") == "Gemini Helium (Low)"
    assert _normalize_explicit_model("flash-lite") == "Gemini Helium (Low)"
    assert _normalize_explicit_model("inherit") == "inherit"
    assert _normalize_explicit_model("Gemini Neon (Medium)") == "Gemini Neon (Medium)"

    ovr = _extract_model_overrides({
        "reviewer_model": "pro",
        "implementer_model": " flash ",
        "commit_model": "flash_lite",
        "planner_model": "Gemini Neon (Medium)",
        "scout_model": "inherit",
    })
    assert ovr["reviewer"] == "Gemini Neon (High)", ovr
    assert ovr["standards_reviewer"] == "Gemini Neon (High)", ovr
    assert ovr["spec_reviewer"] == "Gemini Neon (High)", ovr
    assert ovr["implementer"] == "Gemini Helium (High)", ovr
    assert ovr["committer"] == "Gemini Helium (Low)", ovr
    assert ovr["planner"] == "Gemini Neon (Medium)", ovr
    assert ovr["scout"] == "inherit", ovr

    # 37c: handoff_mcp_server.build_cli_stage_command guards against 'pro'/'flash'/'flash_lite'
    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_s37", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)
    for alias, expect_cli in (
        ("pro", "gemini-4-neon-high"),
        ("flash", "gemini-helium-high"),
        ("flash_lite", "gemini-helium-low"),
        ("flash-lite", "gemini-helium-low"),
    ):
        cmd = mcp_mod.build_cli_stage_command("/usr/bin/agy", "review", "p", {"models": {}}, model_override=alias)
        idx = cmd.index("--model")
        assert cmd[idx + 1] == expect_cli, (alias, cmd)

    # 37d: E2E workflow — alias overrides + Neon Reviewer quota error fallback never emit 'pro'/'flash'/'flash_lite'
    with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as rem_tmp:
        ws, rem = Path(tmpdir), Path(rem_tmp)
        _init_temp_git_repo(ws)
        subprocess.run(["git", "init", "--bare", "-q", str(rem)], check=True)
        subprocess.run(["git", "remote", "add", "origin", str(rem)], cwd=str(ws), check=True)
        seen_agent_models: list[tuple[str, str]] = []
        usage_map: dict[int, dict[str, int]] = {}
        ctr = [0]

        class ExplicitRoutingAgent:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                ctr[0] += 1
                self.iid = ctr[0]
                self.prompt = prompt
                self.role = role
                self.model = model
                self.conversation_id = f"s37-{self.iid}"
                seen_agent_models.append((role, str(model)))
                usage_map[self.iid] = {"input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 100, "total_tokens": 1100}

            def __await__(self):
                async def _oneshot():
                    return {
                        "commit_type": "fix",
                        "scope": "routing",
                        "subject": "加固子代理显式模型路由与回退链",
                        "body": "",
                    }
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Reviewer" in self.role and self.model == "Gemini Neon (High)":
                        raise RuntimeError("unsupported model quota exceeded")
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'explicit'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "ok", "summary": "ok"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"},
                    }
                return _turn()

        def _s37_tok(handle=None):
            if handle is None:
                return {k: sum(u[k] for u in usage_map.values()) for k in ("input_tokens", "cache_read_tokens", "output_tokens", "total_tokens")}
            return dict(usage_map.get(getattr(handle, "iid", -1), {}))

        _, logs_37 = _exec_workflow(
            {
                "requirement": "Verify explicit routing hardening",
                "plan_content": "# Plan\n- AC-1: explicit routing only\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -c 'print(1)'"],
                "full_verify_commands": ["python3 -c 'print(1)'"],
                "tier": "M",
                "profile": "balanced",
                "reviewer_model": "pro",
                "implementer_model": "flash",
                "commit_model": "flash_lite",
                "commit_mode": "llm",
                "cross_session_prefix_cache_ttl_seconds": 0,
                "auto_commit": True,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            ExplicitRoutingAgent,
            fake_tokens_used=_s37_tok,
        )
        assert seen_agent_models, "Expected subagent invocations"
        for role_lbl, mdl in seen_agent_models:
            assert mdl.lower() not in forbidden_aliases, f"Disallowed generic alias {mdl!r} for {role_lbl}"
            assert mdl in DISPLAY_TO_CLI_MODEL, f"Expected explicit model for {role_lbl}, got {mdl!r}"
        assert any("Gemini Neon (High)" in m for r, m in seen_agent_models if "Reviewer" in r), seen_agent_models
        assert any("Gemini Neon (Medium)" in m for r, m in seen_agent_models if "Reviewer" in r), seen_agent_models
        assert any("Gemini Helium (High)" in m for r, m in seen_agent_models if "Work Agent" in r), seen_agent_models
        assert any("Gemini Helium (Low)" in m for r, m in seen_agent_models if "Committer" in r), seen_agent_models
        assert any("[Model Fallback]" in l and "Gemini Neon (High) -> Gemini Neon (Medium)" in l for l in logs_37), logs_37

    # 37e: Every subagent definition omits frontmatter 'model:'
    for sub_name in ("code-implementer.md", "planner-reviewer.md", "pdd-lean-worker.md", "pdd-lean-reviewer.md"):
        sfm = parse_frontmatter(PLUGIN_ROOT / "agents" / sub_name)
        assert "model" not in sfm, f"agents/{sub_name} must omit frontmatter 'model:', got {sfm.get('model')!r}"


def run_workflow_concurrent_session_isolation_tests() -> None:
    """Test 38: Concurrent same-repo session isolation, owned_files/hashes tracking, & BLOCKED_CONCURRENT_CONFLICT."""
    import hashlib
    import importlib.util

    workflow_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = workflow_path.read_text(encoding="utf-8")
    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    wf_ns: dict = {
        "log": lambda *a: None,
        "agent": None,
        "tokens_used": lambda _h: {},
    }
    exec(compile(prefix_src, str(workflow_path), "exec"), wf_ns)
    _collect_sibling_task_claims = wf_ns["_collect_sibling_task_claims"]
    _capture_task_diff_bundle = wf_ns["_capture_task_diff_bundle"]
    _hash_workspace_file = wf_ns["_hash_workspace_file"]
    _snapshot_workspace_dirty_hashes = wf_ns["_snapshot_workspace_dirty_hashes"]

    def _read_state(ws: Path, tid: str) -> dict:
        return json.loads((ws / ".handoff" / tid / "state.json").read_text(encoding="utf-8"))

    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_s38", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    def _write_sibling_state(ws: Path, tid: str, planned: list[str], owned: list[str] | None = None, committed: bool = False) -> None:
        sdir = ws / ".handoff" / tid
        sdir.mkdir(parents=True, exist_ok=True)
        st = {
            "task_id": tid,
            "status": "APPROVED" if committed else "IMPLEMENTING",
            "plan_contract": {"planned_files": list(planned)},
        }
        if owned is not None:
            st["owned_files"] = list(owned)
        if committed:
            st["closeout"] = {"status": "COMPLETED", "committed": True}
        (sdir / "state.json").write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")

    # 38a: Work window ownership tracking + sibling isolation + external concurrent isolation + unplanned helper kept
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "go.mod").write_text("module example.com/demo\n\ngo 1.22\n", encoding="utf-8")
        subprocess.run(["git", "add", "go.mod"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "chore: add go.mod"], cwd=str(ws), check=True)

        # Pre-existing dirty file untouched by task
        (ws / "pre_dirty.txt").write_text("pre-existing dirty\n", encoding="utf-8")

        # Active sibling + completed sibling (completed must be ignored)
        _write_sibling_state(ws, "sibling-data-03", planned=["sibling_new.py"], owned=["sibling_owned.py"], committed=False)
        _write_sibling_state(ws, "done-sibling", planned=["done_sib.py"], owned=["done_sib_owned.py"], committed=True)
        claims = _collect_sibling_task_claims(ws, "task-a")
        assert claims == {
            "sibling_new.py": ["sibling-data-03"],
            "sibling_owned.py": ["sibling-data-03"],
        }, claims

        rev_prompts_38a: list[str] = []

        class IsoAgent38a:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model
                self.conversation_id = f"s38a-{id(self)}"

            def __await__(self):
                async def _oneshot():
                    return {"commit_type": "feat", "scope": "iso", "subject": "隔离并发会话文件改动", "body": ""}
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        # Task's own planned + unplanned helper file
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'task-a'\n", encoding="utf-8")
                        (ws / "helper.py").write_text("def helper() -> int:\n    return 42\n", encoding="utf-8")
                        # Sibling writes its files DURING our Work window (including staging one in shared index)
                        (ws / "sibling_new.py").write_text("SIB = 1\n", encoding="utf-8")
                        (ws / "sibling_owned.py").write_text("SIB = 2\n", encoding="utf-8")
                        subprocess.run(["git", "add", "sibling_new.py"], cwd=str(ws), check=True)
                        return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "implemented task-a"}
                    rev_prompts_38a.append(prompt)
                    # Non-PDD external concurrent session writes file OUTSIDE Work window
                    (ws / "ext_outside.py").write_text("EXT = 99\n", encoding="utf-8")
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                    }
                return _turn()

        _, logs_38a = _exec_workflow(
            {
                "task_id": "task-a-iso",
                "requirement": "Implement task A with concurrent sibling isolation",
                "plan_content": "# Plan\n- AC-1: isolate sibling and external files\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -c 'print(1)'"],
                "full_verify_commands": ["python3 -c 'print(1)'"],
                "tier": "M",
                "profile": "balanced",
                "auto_commit": True,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            IsoAgent38a,
        )
        state_38a = _read_state(ws, "task-a-iso")
        assert state_38a["owned_files"] == ["app.py", "helper.py"], state_38a.get("owned_files")
        assert sorted(state_38a["owned_file_hashes"].keys()) == ["app.py", "helper.py"], state_38a.get("owned_file_hashes")
        assert state_38a["owned_file_hashes"]["app.py"] == hashlib.sha256((ws / "app.py").read_bytes()).hexdigest()
        assert state_38a["last_impl"]["changed_files"] == ["app.py", "helper.py"], state_38a["last_impl"]["changed_files"]
        co_38a = state_38a["closeout"]
        assert co_38a["status"] == "COMPLETED", co_38a
        assert co_38a["committed"] is True, co_38a
        assert sorted(co_38a["sibling_excluded_files"]) == ["sibling_new.py", "sibling_owned.py"], co_38a
        assert co_38a["external_excluded_files"] == ["ext_outside.py"], co_38a
        committed_38a = subprocess.run(
            ["git", "show", "--name-only", "--pretty=format:", "HEAD"],
            cwd=str(ws),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        committed_38a = sorted(f.strip() for f in committed_38a if f.strip())
        assert committed_38a == ["app.py", "helper.py"], committed_38a
        # Sibling, external, and pre-dirty files remain untouched on disk; sibling_new.py stays staged
        assert (ws / "sibling_new.py").read_text(encoding="utf-8") == "SIB = 1\n"
        assert (ws / "sibling_owned.py").read_text(encoding="utf-8") == "SIB = 2\n"
        assert (ws / "ext_outside.py").read_text(encoding="utf-8") == "EXT = 99\n"
        assert (ws / "pre_dirty.txt").read_text(encoding="utf-8") == "pre-existing dirty\n"
        cached_after_38a = subprocess.run(
            ["git", "diff", "--cached", "--name-only"],
            cwd=str(ws),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        assert "sibling_new.py" in cached_after_38a, cached_after_38a
        assert rev_prompts_38a and "sibling_new.py" not in rev_prompts_38a[0], rev_prompts_38a[0][:600]
        assert any("isolated sibling task file(s)" in l for l in logs_38a), logs_38a
        assert any("isolated external concurrent file(s)" in l for l in logs_38a), logs_38a

    # 38b: LocalGateFix window updates owned_files & owned_file_hashes without false tampering block
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        work_calls_38b = [0]

        class GateFixAgent38b:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model
                self.conversation_id = f"s38b-{id(self)}"

            def __await__(self):
                async def _oneshot():
                    return {"commit_type": "fix", "scope": "gate", "subject": "修复本地门禁并更新归属哈希", "body": ""}
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        work_calls_38b[0] += 1
                        if work_calls_38b[0] == 1:
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'broken'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "r1"}
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'fixed'\n", encoding="utf-8")
                        (ws / "gate_fix_note.txt").write_text("fixed\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "gate fixed"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                    }
                return _turn()

        _exec_workflow(
            {
                "task_id": "task-b-gatefix",
                "requirement": "Verify LocalGateFix window ownership update",
                "plan_content": "# Plan\n- AC-1: pass gate after bounce-back\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -c \"import app; assert app.greet() == 'fixed'\""],
                "full_verify_commands": ["python3 -c \"import app; assert app.greet() == 'fixed'\""],
                "tier": "M",
                "profile": "balanced",
                "auto_commit": True,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            GateFixAgent38b,
        )
        state_38b = _read_state(ws, "task-b-gatefix")
        assert work_calls_38b[0] == 2, work_calls_38b
        assert state_38b["owned_files"] == ["app.py", "gate_fix_note.txt"], state_38b["owned_files"]
        assert state_38b["owned_file_hashes"]["app.py"] == _hash_workspace_file(ws, "app.py")
        assert state_38b["closeout"]["status"] == "COMPLETED", state_38b["closeout"]

    # 38c: AWAITING_P2_DECISION -> P2 Fix updates hashes; closeout_only isolates external file & blocks tampering
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)

        class P2PauseAgent38c:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model
                self.conversation_id = f"s38c-{id(self)}"

            def __await__(self):
                async def _oneshot():
                    return {"commit_type": "feat", "scope": "p2", "subject": "完成P2续跑隔离校验", "body": ""}
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        content = "def greet() -> str:\n    return 'p2-fixed'\n" if "P2 顺手修复" in prompt else "def greet() -> str:\n    return 'v1'\n"
                        (ws / "app.py").write_text(content, encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "ok"}
                    is_p2_rev = "P2 修复复审" in prompt or "p2_fix" in prompt.lower() or "选定" in prompt
                    return {
                        "standards": {
                            "axis": "standards",
                            "passed": True,
                            "p0_issues": [],
                            "p1_issues": [],
                            "p2_issues": [] if is_p2_rev else ["app.py:1 optional docstring"],
                            "markdown_report": "",
                            "summary": "ok",
                        },
                        "spec": {
                            "axis": "spec",
                            "passed": True,
                            "p0_issues": [],
                            "p1_issues": [],
                            "p2_issues": [],
                            "markdown_report": "",
                            "summary": "ok",
                        },
                    }
                return _turn()

        _exec_workflow(
            {
                "task_id": "task-c-p2",
                "requirement": "Verify P2 pause inheritance and tampering block",
                "plan_content": "# Plan\n- AC-1: greet\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -c 'print(1)'"],
                "full_verify_commands": ["python3 -c 'print(1)'"],
                "tier": "M",
                "profile": "balanced",
                "auto_fix_p2_max_items": 0,
                "auto_commit": True,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            P2PauseAgent38c,
        )
        st_paused = _read_state(ws, "task-c-p2")
        assert st_paused["closeout"]["status"] == "AWAITING_P2_DECISION", st_paused["closeout"]
        assert st_paused["owned_files"] == ["app.py"]
        pre_p2_hash = st_paused["owned_file_hashes"]["app.py"]

        # P2 Fix continuation (p2_fix_all=True) must update owned_file_hashes
        _exec_workflow(
            {
                "task_id": "task-c-p2",
                "p2_fix_all": True,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            P2PauseAgent38c,
        )
        st_after_p2 = _read_state(ws, "task-c-p2")
        assert st_after_p2["owned_files"] == ["app.py"], st_after_p2["owned_files"]
        post_p2_hash = st_after_p2["owned_file_hashes"]["app.py"]
        assert post_p2_hash != pre_p2_hash, (pre_p2_hash, post_p2_hash)
        assert post_p2_hash == _hash_workspace_file(ws, "app.py")
        assert "p2-fixed" in (ws / "app.py").read_text(encoding="utf-8")

        # External file appears during P2 pause -> closeout_only isolates it
        (ws / "p2_pause_ext.py").write_text("OTHER = True\n", encoding="utf-8")
        # Tamper owned file -> closeout_only MUST hard-block with BLOCKED_CONCURRENT_CONFLICT
        orig_app = (ws / "app.py").read_text(encoding="utf-8")
        (ws / "app.py").write_text("def greet() -> str:\n    return 'tampered'\n", encoding="utf-8")
        _, logs_blocked = _exec_workflow(
            {
                "task_id": "task-c-p2",
                "closeout_only": True,
                "auto_commit": True,
                "auto_push": False,
                "auto_cleanup": True,
            },
            ws,
            P2PauseAgent38c,
        )
        st_blocked = _read_state(ws, "task-c-p2")
        assert st_blocked["closeout"]["status"] == "BLOCKED_CONCURRENT_CONFLICT", st_blocked["closeout"]
        assert st_blocked["closeout"]["committed"] is False
        assert st_blocked["closeout"]["push_status"] == "SKIPPED_BLOCKED"
        assert st_blocked["closeout"]["cleaned"] is False
        assert st_blocked["closeout"]["externally_modified_files"] == ["app.py"], st_blocked["closeout"]
        assert st_blocked["closeout"]["external_excluded_files"] == ["p2_pause_ext.py"], st_blocked["closeout"]
        assert (ws / ".handoff" / "task-c-p2" / "state.json").is_file()
        assert any("BLOCKED_CONCURRENT_CONFLICT" in l and "externally_modified_files=['app.py']" in l for l in logs_blocked), logs_blocked

        # Restore original content -> closeout_only succeeds and excludes p2_pause_ext.py
        (ws / "app.py").write_text(orig_app, encoding="utf-8")
        _exec_workflow(
            {
                "task_id": "task-c-p2",
                "closeout_only": True,
                "auto_commit": True,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            P2PauseAgent38c,
        )
        st_p2_done = _read_state(ws, "task-c-p2")
        assert st_p2_done["closeout"]["status"] == "COMPLETED", st_p2_done["closeout"]
        assert st_p2_done["closeout"]["external_excluded_files"] == ["p2_pause_ext.py"]
        committed_38c = subprocess.run(
            ["git", "show", "--name-only", "--pretty=format:", "HEAD"],
            cwd=str(ws),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        assert [f.strip() for f in committed_38c if f.strip()] == ["app.py"], committed_38c
        assert (ws / "p2_pause_ext.py").exists()

    # 38d: Shared file conflict (go.mod) -> BLOCKED_CONCURRENT_CONFLICT in BOTH Workflow & MCP finalize_workflow
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "go.mod").write_text("module example.com/demo\n\ngo 1.22\n", encoding="utf-8")
        subprocess.run(["git", "add", "go.mod"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "chore: add go.mod"], cwd=str(ws), check=True)
        _write_sibling_state(ws, "sibling-gomod", planned=["go.mod", "sib_only.py"], committed=False)

        class SharedConflictAgent38d:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model
                self.conversation_id = f"s38d-{id(self)}"

            def __await__(self):
                async def _oneshot():
                    return {"commit_type": "feat", "scope": "mod", "subject": "更新依赖", "body": ""}
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'conflict'\n", encoding="utf-8")
                        (ws / "go.mod").write_text("module example.com/demo\n\ngo 1.23\n", encoding="utf-8")
                        (ws / "sib_only.py").write_text("SIB_ONLY = 1\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "edited go.mod"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                    }
                return _turn()

        _, logs_conf = _exec_workflow(
            {
                "task_id": "task-d-conflict",
                "requirement": "Update app and go.mod",
                "plan_content": "# Plan\n- AC-1: update go.mod\n",
                "planned_files": ["app.py", "go.mod"],
                "fast_verify_commands": ["python3 -c 'print(1)'"],
                "full_verify_commands": ["python3 -c 'print(1)'"],
                "tier": "M",
                "profile": "balanced",
                "auto_commit": True,
                "auto_push": False,
                "auto_cleanup": True,
            },
            ws,
            SharedConflictAgent38d,
        )
        st_conf = _read_state(ws, "task-d-conflict")
        co_conf = st_conf["closeout"]
        assert co_conf["status"] == "BLOCKED_CONCURRENT_CONFLICT", co_conf
        assert co_conf["committed"] is False
        assert co_conf["push_status"] == "SKIPPED_BLOCKED"
        assert co_conf["cleaned"] is False
        assert co_conf["conflict_files"] == ["go.mod"], co_conf
        assert co_conf["sibling_tasks"] == ["sibling-gomod"], co_conf
        assert co_conf["sibling_excluded_files"] == ["sib_only.py"], co_conf
        assert (ws / ".handoff" / "task-d-conflict" / "state.json").is_file()
        assert any("conflict_files=['go.mod']" in l and "sibling_tasks=['sibling-gomod']" in l for l in logs_conf), logs_conf

        # Verify MCP tool_finalize_workflow blocks identically
        mcp_res_conf = mcp_mod.tool_finalize_workflow({
            "workspace_path": str(ws),
            "task_id": "task-d-conflict",
            "auto_commit": True,
            "auto_push": False,
            "auto_cleanup": True,
        })
        assert mcp_res_conf["ok"] is False, mcp_res_conf
        assert mcp_res_conf["status"] == "BLOCKED_CONCURRENT_CONFLICT", mcp_res_conf
        assert mcp_res_conf["committed"] is False
        assert mcp_res_conf["push_status"] == "SKIPPED_BLOCKED"
        assert mcp_res_conf["cleaned"] is False
        assert mcp_res_conf["conflict_files"] == ["go.mod"], mcp_res_conf
        assert mcp_res_conf["sibling_tasks"] == ["sibling-gomod"], mcp_res_conf
        assert mcp_res_conf["sibling_excluded_files"] == ["sib_only.py"], mcp_res_conf
        assert (ws / ".handoff" / "task-d-conflict" / "state.json").is_file()

    # 38e: MCP capture_git_summary & tool_finalize_workflow: sibling/external isolation, legacy mode, revert tampering
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        base = mcp_mod.capture_git_baseline(ws)
        _write_sibling_state(ws, "sib-mcp", planned=["sib.py"], committed=False)
        (ws / "app.py").write_text("def greet() -> str:\n    return 'mcp-ok'\n", encoding="utf-8")
        (ws / "sib.py").write_text("SIB = 1\n", encoding="utf-8")
        (ws / "ext.py").write_text("EXT = 1\n", encoding="utf-8")
        h_app = _hash_workspace_file(ws, "app.py")

        # Legacy mode (owned_files=None): sibling excluded, non-sibling normal file KEPT
        gs_legacy = mcp_mod.capture_git_summary(
            ws,
            initial_dirty_files=base["initial_dirty_files"],
            git_baseline=base,
            current_task_id="mcp-t1",
            planned_files=["app.py"],
            owned_files=None,
        )
        assert gs_legacy["sibling_excluded_files"] == ["sib.py"], gs_legacy
        assert gs_legacy["external_excluded_files"] == [], gs_legacy
        assert sorted(gs_legacy["changed_files"]) == ["app.py", "ext.py"], gs_legacy

        # Tracked mode (owned_files=["app.py"]): sibling & external both isolated
        gs_tracked = mcp_mod.capture_git_summary(
            ws,
            initial_dirty_files=base["initial_dirty_files"],
            git_baseline=base,
            current_task_id="mcp-t1",
            planned_files=["app.py"],
            owned_files=["app.py"],
            owned_file_hashes={"app.py": h_app},
        )
        assert gs_tracked["sibling_excluded_files"] == ["sib.py"], gs_tracked
        assert gs_tracked["external_excluded_files"] == ["ext.py"], gs_tracked
        assert gs_tracked["changed_files"] == ["app.py"], gs_tracked
        assert gs_tracked["externally_modified_task_files"] == [], gs_tracked

        # External revert of owned file makes task_files empty -> STILL BLOCKED_CONCURRENT_CONFLICT
        orig_head_app = subprocess.run(
            ["git", "show", "HEAD:app.py"], cwd=str(ws), capture_output=True, text=True, check=True
        ).stdout
        (ws / "app.py").write_text(orig_head_app, encoding="utf-8")
        t1_dir = ws / ".handoff" / "mcp-t1"
        t1_dir.mkdir(parents=True, exist_ok=True)
        (t1_dir / "state.json").write_text(
            json.dumps({
                "task_id": "mcp-t1",
                "status": "APPROVED",
                "git_baseline": base,
                "plan_contract": {"planned_files": ["app.py"]},
                "owned_files": ["app.py"],
                "owned_file_hashes": {"app.py": h_app},
            }),
            encoding="utf-8",
        )
        res_revert_blk = mcp_mod.tool_finalize_workflow({
            "workspace_path": str(ws),
            "task_id": "mcp-t1",
            "auto_commit": True,
            "auto_push": False,
            "auto_cleanup": True,
        })
        assert res_revert_blk["ok"] is False, res_revert_blk
        assert res_revert_blk["status"] == "BLOCKED_CONCURRENT_CONFLICT", res_revert_blk
        assert res_revert_blk["externally_modified_files"] == ["app.py"], res_revert_blk
        assert res_revert_blk["cleaned"] is False
        assert (t1_dir / "state.json").is_file()

        # Restore owned content -> MCP finalize commits ONLY app.py and leaves sib.py & ext.py untouched
        (ws / "app.py").write_text("def greet() -> str:\n    return 'mcp-ok'\n", encoding="utf-8")
        res_mcp_ok = mcp_mod.tool_finalize_workflow({
            "workspace_path": str(ws),
            "task_id": "mcp-t1",
            "auto_commit": True,
            "auto_push": False,
            "auto_cleanup": True,
        })
        assert res_mcp_ok["ok"] is True, res_mcp_ok
        assert res_mcp_ok["status"] == "COMPLETED", res_mcp_ok
        assert res_mcp_ok["committed"] is True
        assert res_mcp_ok["committed_files"] == ["app.py"], res_mcp_ok
        assert res_mcp_ok["sibling_excluded_files"] == ["sib.py"]
        assert res_mcp_ok["external_excluded_files"] == ["ext.py"]
        assert (ws / "sib.py").exists() and (ws / "ext.py").exists()

    # 38f: Direct diff bundle check matches MCP for _snapshot_workspace_dirty_hashes
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "new_a.py").write_text("A = 1\n", encoding="utf-8")
        snap = _snapshot_workspace_dirty_hashes(ws)
        assert snap == {
            "new_a.py": _hash_workspace_file(ws, "new_a.py"),
            "pre_dirty.txt": _hash_workspace_file(ws, "pre_dirty.txt"),
        }, snap
        db = _capture_task_diff_bundle(
            ws,
            ["pre_dirty.txt"],
            current_task_id="db-t1",
            planned_files=[],
            owned_files=[],
            owned_file_hashes={},
        )
        assert db["external_excluded_files"] == ["new_a.py"], db
        assert db["changed_files"] == [], db

    # 38g: Concurrent sibling commit + cleanup during Work window must NOT claim pre-dirty/sibling files
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        # Pre-dirty external file (no sibling .handoff) committed cleanly mid-Work with identical content
        (ws / "ext_pre_dirty.py").write_text("EXT = 1\n", encoding="utf-8")
        # Active sibling whose pre-dirty file gets edited, committed cleanly, and .handoff deleted mid-Work
        (ws / "sib_mid_clean.py").write_text("SIB_MID = 1\n", encoding="utf-8")
        _write_sibling_state(ws, "sib-mid-commit", planned=["sib_mid_clean.py"], owned=["sib_mid_clean.py"], committed=False)
        # Active sibling whose new file stays dirty while .handoff is deleted mid-Work
        _write_sibling_state(ws, "sib-mid-dirty", planned=["sib_mid_dirty.py"], owned=[], committed=False)

        class MidCommitAgent38g:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model
                self.conversation_id = f"s38g-{id(self)}"

            def __await__(self):
                async def _oneshot():
                    return {"commit_type": "feat", "scope": "iso", "subject": "防止并发提交误认领文件", "body": ""}
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        # 1) External session commits pre-dirty file cleanly with unchanged content
                        subprocess.run(["git", "add", "ext_pre_dirty.py"], cwd=str(ws), check=True)
                        subprocess.run(["git", "commit", "-q", "-m", "chore: external clean commit"], cwd=str(ws), check=True)
                        # 2) Sibling edits its pre-dirty file, commits it cleanly, and deletes .handoff/<sibling>/
                        (ws / "sib_mid_clean.py").write_text("SIB_MID = 2\n", encoding="utf-8")
                        subprocess.run(["git", "add", "sib_mid_clean.py"], cwd=str(ws), check=True)
                        subprocess.run(["git", "commit", "-q", "-m", "feat: sibling mid commit"], cwd=str(ws), check=True)
                        shutil.rmtree(ws / ".handoff" / "sib-mid-commit")
                        # 3) Second sibling writes a dirty file and removes .handoff/<sibling>/ before our turn ends
                        (ws / "sib_mid_dirty.py").write_text("SIB_DIRTY = 1\n", encoding="utf-8")
                        shutil.rmtree(ws / ".handoff" / "sib-mid-dirty")
                        # 4) Our task modifies its own planned file
                        (ws / "app.py").write_text("def greet() -> str:\n    return 'task-38g'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "implemented 38g"}
                    # Touch ext_pre_dirty.py and sib_mid_clean.py again post-Work; must NOT trigger false tampering block
                    (ws / "ext_pre_dirty.py").write_text("EXT = 99\n", encoding="utf-8")
                    (ws / "sib_mid_clean.py").write_text("SIB_MID = 99\n", encoding="utf-8")
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                    }
                return _turn()

        _, logs_38g = _exec_workflow(
            {
                "task_id": "task-38g-mid-commit",
                "requirement": "Do not falsely claim files committed and cleaned up by sibling mid-Work",
                "plan_content": "# Plan\n- AC-1: ignore mid-window clean commits and cleaned siblings\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -c 'print(1)'"],
                "full_verify_commands": ["python3 -c 'print(1)'"],
                "tier": "M",
                "profile": "balanced",
                "auto_commit": True,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            MidCommitAgent38g,
        )
        state_38g = _read_state(ws, "task-38g-mid-commit")
        assert state_38g["owned_files"] == ["app.py"], state_38g.get("owned_files")
        assert list(state_38g["owned_file_hashes"].keys()) == ["app.py"], state_38g.get("owned_file_hashes")
        co_38g = state_38g["closeout"]
        assert co_38g["status"] == "COMPLETED", co_38g
        assert co_38g["committed"] is True, co_38g
        committed_38g = subprocess.run(
            ["git", "show", "--name-only", "--pretty=format:", "HEAD"],
            cwd=str(ws),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        committed_38g = sorted(f.strip() for f in committed_38g if f.strip())
        assert committed_38g == ["app.py"], committed_38g
        assert sorted(co_38g["external_excluded_files"]) == [
            "ext_pre_dirty.py",
            "sib_mid_clean.py",
            "sib_mid_dirty.py",
        ], co_38g
        assert any("skipped_committed_clean=" in l and "ext_pre_dirty.py" in l for l in logs_38g), logs_38g
        assert any("skipped_sibling=" in l and "sib_mid_clean.py" in l and "sib_mid_dirty.py" in l for l in logs_38g), logs_38g


def run_workflow_audit_12sessions_5opts_tests() -> None:
    """Test 39: 12-session audit 5 high-leverage plugin optimizations (AC-1 ~ AC-6)."""
    import importlib.util
    import time

    workflow_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = workflow_path.read_text(encoding="utf-8")
    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    wf_logs: list[str] = []
    wf_ns: dict = {
        "log": lambda *a: wf_logs.append(" ".join(str(x) for x in a)),
        "agent": None,
        "tokens_used": lambda _h: {},
    }
    exec(compile(prefix_src, str(workflow_path), "exec"), wf_ns)
    _run_local_quality_gate = wf_ns["_run_local_quality_gate"]
    _write_impl_handoff = wf_ns["_write_impl_handoff"]
    _format_sibling_surgeon_guard = wf_ns["_format_sibling_surgeon_guard"]
    _detect_transient_sibling_gate_interference = wf_ns["_detect_transient_sibling_gate_interference"]
    _resolve_concurrent_isolation_wf = wf_ns["_resolve_concurrent_isolation"]
    _is_path_in_git_head_wf = wf_ns["_is_path_in_git_head"]
    _hash_workspace_file = wf_ns["_hash_workspace_file"]
    _parse_non_negative_int = wf_ns["_parse_non_negative_int"]

    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec = importlib.util.spec_from_file_location("handoff_mcp_server_s39", mcp_script)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)
    _resolve_concurrent_isolation_mcp = mcp_mod._resolve_concurrent_isolation
    _is_path_in_git_head_mcp = mcp_mod._is_path_in_git_head

    def _read_state(ws: Path, tid: str) -> dict:
        return json.loads((ws / ".handoff" / tid / "state.json").read_text(encoding="utf-8"))

    def _write_sib(
        ws: Path,
        tid: str,
        *,
        planned: list[str],
        owned: list[str] | None = None,
        owned_hashes: dict[str, str] | None = None,
        status: str = "IMPLEMENTING",
        closeout_status: str = "",
        committed: bool = False,
        engine_active: bool = False,
    ) -> None:
        sdir = ws / ".handoff" / tid
        sdir.mkdir(parents=True, exist_ok=True)
        st: dict = {
            "task_id": tid,
            "status": status,
            "engine_active": bool(engine_active),
            "plan_contract": {"planned_files": list(planned)},
        }
        if owned is not None:
            st["owned_files"] = list(owned)
        if owned_hashes is not None:
            st["owned_file_hashes"] = dict(owned_hashes)
        if closeout_status or committed:
            st["closeout"] = {"status": closeout_status or ("COMPLETED" if committed else ""), "committed": committed}
        (sdir / "state.json").write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")

    # 39a (AC-1): skills/agy-pdd/SKILL.md must specify two-levels-up script path and warn against skills/agy-pdd/
    skill_text = (PLUGIN_ROOT / "skills" / "agy-pdd" / "SKILL.md").read_text(encoding="utf-8")
    assert "../../scripts/agy_pdd_workflow.py" in skill_text, "SKILL.md missing ../../scripts/agy_pdd_workflow.py"
    assert "向上两级目录" in skill_text, "SKILL.md missing 向上两级目录 hint"
    assert "skills/agy-pdd/" in skill_text and "切勿" in skill_text, "SKILL.md missing negative lookup hint"

    # 39b (AC-2): Deterministic local gate precedence over stale impl tests_passed=False
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        tdir = ws / ".handoff" / "t39b"
        tdir.mkdir(parents=True, exist_ok=True)
        clean_bundle = {"changed_files": ["app.py"], "full_patch": "", "branch": "main", "status": ""}

        # Positive: execute_commands=True, cmd passes, no hard non-cmd failures -> override to PASS
        g_ok = _run_local_quality_gate(
            ws=ws,
            tdir=tdir,
            round_num=1,
            attempt=1,
            impl_tests_passed=False,
            verify_commands=["python3 -c 'print(\"ok\")'"],
            diff_bundle=clean_bundle,
            planned_files=["app.py"],
            execute_commands=True,
        )
        assert g_ok["passed"] is True, g_ok
        assert g_ok["impl_reported_failed"] is True, g_ok
        assert any("tests_passed=False" in w and "overridden" in w for w in g_ok["warnings"]), g_ok["warnings"]

        st_b = {"task_id": "t39b", "status": "IMPLEMENTING", "artifacts": {}}
        _write_impl_handoff(
            ws,
            "t39b",
            1,
            st_b,
            {"tests_passed": False, "summary": "stale self report", "impl_markdown": ""},
            clean_bundle,
            g_ok,
        )
        assert st_b["last_impl"]["tests_passed"] is True, st_b["last_impl"]

        # Negative 1: execute_commands=False -> must stay FAIL
        g_no_exec = _run_local_quality_gate(
            ws=ws,
            tdir=tdir,
            round_num=1,
            attempt=2,
            impl_tests_passed=False,
            verify_commands=["python3 -c 'print(\"ok\")'"],
            diff_bundle=clean_bundle,
            planned_files=["app.py"],
            execute_commands=False,
        )
        assert g_no_exec["passed"] is False, g_no_exec
        assert g_no_exec["impl_reported_failed"] is True, g_no_exec

        # Negative 2: empty verify_commands -> no cmd_results -> must stay FAIL
        g_empty_cmds = _run_local_quality_gate(
            ws=ws,
            tdir=tdir,
            round_num=1,
            attempt=3,
            impl_tests_passed=False,
            verify_commands=[],
            diff_bundle=clean_bundle,
            planned_files=["app.py"],
            execute_commands=True,
        )
        assert g_empty_cmds["passed"] is False, g_empty_cmds

        # Negative 3: cmd fails -> must stay FAIL
        g_cmd_fail = _run_local_quality_gate(
            ws=ws,
            tdir=tdir,
            round_num=1,
            attempt=4,
            impl_tests_passed=False,
            verify_commands=["python3 -c 'import sys; sys.exit(1)'"],
            diff_bundle=clean_bundle,
            planned_files=["app.py"],
            execute_commands=True,
        )
        assert g_cmd_fail["passed"] is False, g_cmd_fail

        # Negative 4: hard_non_cmd_failures (git diff --check trailing whitespace) -> must stay FAIL
        (ws / "app.py").write_text("def greet() -> str:\n    return 'hi'   \n", encoding="utf-8")
        g_ws_fail = _run_local_quality_gate(
            ws=ws,
            tdir=tdir,
            round_num=1,
            attempt=5,
            impl_tests_passed=False,
            verify_commands=["python3 -c 'print(\"ok\")'"],
            diff_bundle=clean_bundle,
            planned_files=["app.py"],
            execute_commands=True,
        )
        assert g_ws_fail["passed"] is False and g_ws_fail["hard_non_cmd_failures"], g_ws_fail

    # 39c (AC-3): Surgeon sibling guard & transient sibling gate interference backoff retry
    guard_empty = _format_sibling_surgeon_guard({"sibling_excluded_files": []})
    assert guard_empty == ""
    guard_text = _format_sibling_surgeon_guard({
        "sibling_excluded_files": ["pkg/sib.go"],
        "sibling_excluded_map": {"pkg/sib.go": ["task-sib-1"]},
    })
    assert "pkg/sib.go" in guard_text and "task-sib-1" in guard_text and "严禁建议" in guard_text, guard_text

    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        log_rel = ".handoff/t39c/logs/fail.log"
        log_p = ws / log_rel
        log_p.parent.mkdir(parents=True, exist_ok=True)
        log_p.write_text("./pkg/sib.go:12:5: undefined: HelperInProgress\n", encoding="utf-8")
        bundle_sib = {"sibling_excluded_files": ["pkg/sib.go"]}
        gate_sib_fail = {
            "hard_non_cmd_failures": [],
            "failures": ["go test failed"],
            "cmd_results": [{"exit_code": 1, "summary": "build failed", "log_path": log_rel}],
        }
        assert _detect_transient_sibling_gate_interference(gate_sib_fail, bundle_sib, {"pkg/mine.go"}, ws=ws) == ["pkg/sib.go"]
        assert _detect_transient_sibling_gate_interference(
            {**gate_sib_fail, "hard_non_cmd_failures": ["secret"]}, bundle_sib, {"pkg/mine.go"}, ws=ws
        ) == []
        log_p.write_text("./pkg/sib.go:12:5: err\n./pkg/mine.go:9:1: err\n", encoding="utf-8")
        assert _detect_transient_sibling_gate_interference(gate_sib_fail, bundle_sib, {"pkg/mine.go"}, ws=ws) == []

    # 39c E2E: transient sibling failure auto-retries once and passes with 0 bounce-back / 0 Surgeon
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        _write_sib(ws, "sib-transient", planned=["pkg/sib.go"], owned=["pkg/sib.go"], status="IMPLEMENTING")
        marker = ws / ".handoff" / "retry_marker"
        flaky_cmd = (
            f"python3 -c \"import pathlib, sys; m=pathlib.Path('{marker}'); "
            "sys.exit(0) if m.exists() else (m.write_text('1'), print('pkg/sib.go:12:5: syntax error', file=sys.stderr), sys.exit(1))\""
        )
        work_calls_39c = {"n": 0}
        surgeon_calls_39c = {"n": 0}

        class TransientAgent39c:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model
                self.conversation_id = f"s39c-{id(self)}"

            def __await__(self):
                async def _oneshot():
                    if "Surgeon" in self.role:
                        surgeon_calls_39c["n"] += 1
                    return {"commit_type": "feat", "scope": "pkg", "subject": "完成改动", "body": ""}
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role:
                        work_calls_39c["n"] += 1
                        # Sibling writes half-baked file DURING our Work window (after Phase 0 git_baseline)
                        (ws / "pkg").mkdir(parents=True, exist_ok=True)
                        (ws / "pkg" / "sib.go").write_text("package pkg\n// partial write\n", encoding="utf-8")
                        (ws / "app.py").write_text("def greet() -> str:\n    return '39c'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "done 39c"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                    }
                return _turn()

        _, logs_39c = _exec_workflow(
            {
                "task_id": "t39c-retry",
                "requirement": "Transient sibling compile error retry",
                "plan_content": "# Plan\n- AC-1: retry once on sibling error\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": [flaky_cmd],
                "full_verify_commands": [flaky_cmd],
                "sibling_gate_retry_delay_seconds": 0.05,
                "tier": "M",
                "profile": "balanced",
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            TransientAgent39c,
        )
        assert work_calls_39c["n"] == 1, work_calls_39c
        assert surgeon_calls_39c["n"] == 0, surgeon_calls_39c
        assert any("TRANSIENT_SIBLING_RETRY" in l and "pkg/sib.go" in l for l in logs_39c), logs_39c

    # 39c E2E #2: Surgeon prompt MUST inject active sibling_excluded_files prohibition
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        _write_sib(ws, "sib-guard", planned=["pkg/sib.go"], owned=["pkg/sib.go"], status="IMPLEMENTING")
        surgeon_prompts_39c: list[str] = []

        class SurgeonGuardAgent39c:
            def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                self.prompt = prompt
                self.role = role
                self.model = model
                self.conversation_id = f"sg39c-{id(self)}"

            def __await__(self):
                async def _oneshot():
                    if "Surgeon" in self.role:
                        surgeon_prompts_39c.append(self.prompt or "")
                        return {
                            "root_cause": "app.py syntax error",
                            "target_files": ["app.py"],
                            "fix_steps": ["fix app.py"],
                            "failure_category": "code_defect",
                            "env_blocker_commands": [],
                        }
                    return {"commit_type": "fix", "scope": "app", "subject": "修复报错", "body": ""}
                return _oneshot().__await__()

            def __call__(self, prompt, schema=None):
                async def _turn():
                    if "Work Agent" in self.role or "LocalGateFix" in self.role:
                        (ws / "pkg").mkdir(parents=True, exist_ok=True)
                        (ws / "pkg" / "sib.go").write_text("package pkg\n", encoding="utf-8")
                        if len(surgeon_prompts_39c) == 0:
                            (ws / "app.py").write_text("def greet( -> str:\n", encoding="utf-8")
                        else:
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'fixed'\n", encoding="utf-8")
                        return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "try"}
                    return {
                        "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                    }
                return _turn()

        _exec_workflow(
            {
                "task_id": "t39c-surgeon-guard",
                "requirement": "Surgeon must see sibling exclusion guard",
                "plan_content": "# Plan\n- AC-1: guard surgeon prompt\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -m py_compile app.py"],
                "full_verify_commands": ["python3 -m py_compile app.py"],
                "sibling_gate_retry_delay_seconds": 0,
                "tier": "M",
                "profile": "balanced",
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            },
            ws,
            SurgeonGuardAgent39c,
        )
        assert surgeon_prompts_39c, "expected Surgeon escalation"
        assert "pkg/sib.go" in surgeon_prompts_39c[0] and "sib-guard" in surgeon_prompts_39c[0] and "严禁建议" in surgeon_prompts_39c[0], surgeon_prompts_39c[0]

    # 39d (AC-4): Workflow & MCP dual-end parity for cleaned untracked artifacts and equivalent shared files
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)
        (ws / "go.mod").write_text("module example.com/demo\n\ngo 1.22\n", encoding="utf-8")
        subprocess.run(["git", "add", "go.mod"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "chore: add go.mod"], cwd=str(ws), check=True)

        # Modify go.mod identically across current task and two stable siblings
        (ws / "go.mod").write_text("module example.com/demo\n\ngo 1.23\n", encoding="utf-8")
        gomod_h = _hash_workspace_file(ws, "go.mod")
        (ws / "app.py").write_text("def greet() -> str:\n    return '39d'\n", encoding="utf-8")
        app_h = _hash_workspace_file(ws, "app.py")
        # Create and delete an untracked build artifact `server`
        (ws / "server").write_bytes(b"\x7fELFbuild")
        srv_h = _hash_workspace_file(ws, "server")
        (ws / "server").unlink()

        _write_sib(ws, "sib-approved", planned=["go.mod", "b.py"], owned=["go.mod"], owned_hashes={"go.mod": gomod_h}, status="APPROVED")
        _write_sib(ws, "sib-blocked", planned=["go.mod", "c.py"], owned=["go.mod"], owned_hashes={"go.mod": gomod_h}, status="APPROVED", closeout_status="BLOCKED_CONCURRENT_CONFLICT")

        iso_wf = _resolve_concurrent_isolation_wf(
            ws,
            ["app.py", "go.mod"],
            current_task_id="t39d",
            planned_files=["app.py", "go.mod"],
            owned_files=["app.py", "go.mod", "server"],
            owned_file_hashes={"app.py": app_h, "go.mod": gomod_h, "server": srv_h},
        )
        iso_mcp = _resolve_concurrent_isolation_mcp(
            ws,
            ["app.py", "go.mod"],
            current_task_id="t39d",
            planned_files=["app.py", "go.mod"],
            owned_files=["app.py", "go.mod", "server"],
            owned_file_hashes={"app.py": app_h, "go.mod": gomod_h, "server": srv_h},
        )
        for tag, iso in (("wf", iso_wf), ("mcp", iso_mcp)):
            assert iso["sibling_conflict_files"] == [], f"{tag}: {iso}"
            assert iso["externally_modified_task_files"] == [], f"{tag}: {iso}"
            assert iso["equivalent_shared_files"] == ["go.mod"], f"{tag}: {iso}"
            assert iso["cleaned_untracked_owned_files"] == ["server"], f"{tag}: {iso}"

        # Reverse 1: HEAD-tracked file deleted externally -> MUST hard block
        (ws / "tracked_tmp.py").write_text("X = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "tracked_tmp.py"], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "chore: tracked_tmp"], cwd=str(ws), check=True)
        tracked_h = _hash_workspace_file(ws, "tracked_tmp.py")
        (ws / "tracked_tmp.py").unlink()
        for tag, fn in (("wf", _resolve_concurrent_isolation_wf), ("mcp", _resolve_concurrent_isolation_mcp)):
            iso_r1 = fn(
                ws, ["app.py"], current_task_id="t39d",
                planned_files=["app.py"], owned_files=["app.py", "tracked_tmp.py"],
                owned_file_hashes={"app.py": app_h, "tracked_tmp.py": tracked_h},
            )
            assert iso_r1["externally_modified_task_files"] == ["tracked_tmp.py"], f"{tag}: {iso_r1}"
            assert iso_r1["cleaned_untracked_owned_files"] == [], f"{tag}: {iso_r1}"

        # Reverse 2: planned_files entry deleted externally -> MUST hard block even if untracked
        (ws / "planned_new.py").write_text("P = 1\n", encoding="utf-8")
        pn_h = _hash_workspace_file(ws, "planned_new.py")
        (ws / "planned_new.py").unlink()
        for tag, fn in (("wf", _resolve_concurrent_isolation_wf), ("mcp", _resolve_concurrent_isolation_mcp)):
            iso_r2 = fn(
                ws, ["app.py"], current_task_id="t39d",
                planned_files=["app.py", "planned_new.py"], owned_files=["app.py", "planned_new.py"],
                owned_file_hashes={"app.py": app_h, "planned_new.py": pn_h},
            )
            assert iso_r2["externally_modified_task_files"] == ["planned_new.py"], f"{tag}: {iso_r2}"

        # Reverse 3: sibling hash mismatch -> MUST hard block
        _write_sib(ws, "sib-approved", planned=["go.mod"], owned=["go.mod"], owned_hashes={"go.mod": "deadbeef"}, status="APPROVED")
        for tag, fn in (("wf", _resolve_concurrent_isolation_wf), ("mcp", _resolve_concurrent_isolation_mcp)):
            iso_r3 = fn(
                ws, ["app.py", "go.mod"], current_task_id="t39d",
                planned_files=["app.py", "go.mod"], owned_files=["app.py", "go.mod"],
                owned_file_hashes={"app.py": app_h, "go.mod": gomod_h},
            )
            assert iso_r3["sibling_conflict_files"] == ["go.mod"], f"{tag}: {iso_r3}"

        # Reverse 4: sibling still editing (IMPLEMENTING) even with matching hash -> MUST hard block
        _write_sib(ws, "sib-approved", planned=["go.mod"], owned=["go.mod"], owned_hashes={"go.mod": gomod_h}, status="IMPLEMENTING")
        for tag, fn in (("wf", _resolve_concurrent_isolation_wf), ("mcp", _resolve_concurrent_isolation_mcp)):
            iso_r4 = fn(
                ws, ["app.py", "go.mod"], current_task_id="t39d",
                planned_files=["app.py", "go.mod"], owned_files=["app.py", "go.mod"],
                owned_file_hashes={"app.py": app_h, "go.mod": gomod_h},
            )
            assert iso_r4["sibling_conflict_files"] == ["go.mod"], f"{tag}: {iso_r4}"

        # Reverse 5: sibling missing hash -> MUST hard block
        _write_sib(ws, "sib-approved", planned=["go.mod"], owned=["go.mod"], owned_hashes={}, status="APPROVED")
        for tag, fn in (("wf", _resolve_concurrent_isolation_wf), ("mcp", _resolve_concurrent_isolation_mcp)):
            iso_r5 = fn(
                ws, ["app.py", "go.mod"], current_task_id="t39d",
                planned_files=["app.py", "go.mod"], owned_files=["app.py", "go.mod"],
                owned_file_hashes={"app.py": app_h, "go.mod": gomod_h},
            )
            assert iso_r5["sibling_conflict_files"] == ["go.mod"], f"{tag}: {iso_r5}"

        # Reverse 6: active editing status + stale closeout.status (even with matching hash & engine_active=False) -> MUST hard block
        _write_sib(ws, "sib-approved", planned=["go.mod", "b.py"], owned=["go.mod"], owned_hashes={"go.mod": gomod_h}, status="APPROVED")
        for active_st, stale_co in (
            ("PLANNING", "BLOCKED_CONCURRENT_CONFLICT"),
            ("READY_FOR_IMPL", "AWAITING_P2_DECISION"),
            ("IMPLEMENTING", "BLOCKED_CONCURRENT_CONFLICT"),
            ("FIXING", "AWAITING_P2_DECISION"),
            ("REVIEWING", "AWAITING_P2_DECISION"),
            ("READY_FOR_REVIEW", "BLOCKED_CONCURRENT_CONFLICT"),
            ("CHANGES_REQUESTED", "AWAITING_P2_DECISION"),
        ):
            _write_sib(
                ws, "sib-blocked", planned=["go.mod", "c.py"], owned=["go.mod"],
                owned_hashes={"go.mod": gomod_h}, status=active_st, closeout_status=stale_co, engine_active=False,
            )
            for tag, fn in (("wf", _resolve_concurrent_isolation_wf), ("mcp", _resolve_concurrent_isolation_mcp)):
                iso_r6 = fn(
                    ws, ["app.py", "go.mod"], current_task_id="t39d",
                    planned_files=["app.py", "go.mod"], owned_files=["app.py", "go.mod"],
                    owned_file_hashes={"app.py": app_h, "go.mod": gomod_h},
                )
                assert iso_r6["sibling_conflict_files"] == ["go.mod"], f"{tag} ({active_st}/{stale_co}): {iso_r6}"
                assert iso_r6["equivalent_shared_files"] == [], f"{tag} ({active_st}/{stale_co}): {iso_r6}"

        # Reverse 7: engine_active=True even with stable APPROVED status & matching hash -> MUST hard block
        _write_sib(
            ws, "sib-blocked", planned=["go.mod", "c.py"], owned=["go.mod"],
            owned_hashes={"go.mod": gomod_h}, status="APPROVED", closeout_status="BLOCKED_CONCURRENT_CONFLICT", engine_active=False,
        )
        for st_val, co_val in (("APPROVED", ""), ("AWAITING_P2_DECISION", "AWAITING_P2_DECISION"), ("APPROVED", "BLOCKED_CONCURRENT_CONFLICT")):
            _write_sib(
                ws, "sib-approved", planned=["go.mod", "b.py"], owned=["go.mod"],
                owned_hashes={"go.mod": gomod_h}, status=st_val, closeout_status=co_val, engine_active=True,
            )
            for tag, fn in (("wf", _resolve_concurrent_isolation_wf), ("mcp", _resolve_concurrent_isolation_mcp)):
                iso_r7 = fn(
                    ws, ["app.py", "go.mod"], current_task_id="t39d",
                    planned_files=["app.py", "go.mod"], owned_files=["app.py", "go.mod"],
                    owned_file_hashes={"app.py": app_h, "go.mod": gomod_h},
                )
                assert iso_r7["sibling_conflict_files"] == ["go.mod"], f"{tag} (engine_active=True, {st_val}/{co_val}): {iso_r7}"
                assert iso_r7["equivalent_shared_files"] == [], f"{tag} (engine_active=True, {st_val}/{co_val}): {iso_r7}"

        # Restore matching stable siblings & test MCP finalize_workflow succeeds cleanly
        _write_sib(ws, "sib-approved", planned=["go.mod", "b.py"], owned=["go.mod"], owned_hashes={"go.mod": gomod_h}, status="APPROVED")
        (ws / ".handoff" / "t39d").mkdir(parents=True, exist_ok=True)
        (ws / ".handoff" / "t39d" / "state.json").write_text(json.dumps({
            "task_id": "t39d",
            "status": "APPROVED",
            "plan_contract": {"planned_files": ["app.py", "go.mod"]},
            "owned_files": ["app.py", "go.mod", "server"],
            "owned_file_hashes": {"app.py": app_h, "go.mod": gomod_h, "server": srv_h},
            "git_baseline": {"is_git_repo": True, "initial_dirty_files": ["pre_dirty.txt"]},
            "last_impl": {"summary": "ok"},
        }), encoding="utf-8")
        res_fin = mcp_mod.tool_finalize_workflow({
            "workspace_path": str(ws),
            "task_id": "t39d",
            "commit_message": "feat(mod): 等价共享文件放行",
            "auto_commit": True,
            "auto_push": False,
            "auto_cleanup": False,
        })
        assert res_fin["ok"] is True and res_fin["status"] == "COMPLETED", res_fin
        assert res_fin["equivalent_shared_files"] == ["go.mod"], res_fin
        assert res_fin["cleaned_untracked_owned_files"] == ["server"], res_fin

    # 39d-githead (P2-1): _is_path_in_git_head fail-closed parity (Workflow & MCP)
    with tempfile.TemporaryDirectory() as tmpdir:
        ws_committed = Path(tmpdir) / "committed"
        ws_committed.mkdir()
        _init_temp_git_repo(ws_committed)
        (ws_committed / "tracked.py").write_text("X = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "tracked.py"], cwd=str(ws_committed), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "chore: tracked"], cwd=str(ws_committed), check=True)
        (ws_committed / "untracked.py").write_text("U = 1\n", encoding="utf-8")

        ws_unborn = Path(tmpdir) / "unborn"
        ws_unborn.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(ws_unborn), check=True)

        ws_nongit = Path(tmpdir) / "nongit"
        ws_nongit.mkdir()

        for tag, fn in (("wf", _is_path_in_git_head_wf), ("mcp", _is_path_in_git_head_mcp)):
            # Positive: committed repo tracked vs untracked
            assert fn(ws_committed, "tracked.py") is True, f"{tag}: tracked file must return True"
            assert fn(ws_committed, "untracked.py") is False, f"{tag}: untracked file must return False"
            # Positive: real unborn Git repo (no commits yet) -> False
            assert fn(ws_unborn, "anything.py") is False, f"{tag}: unborn repo must return False"
            # Negative (fail-closed): non-git directory -> True
            assert fn(ws_nongit, "anything.py") is True, f"{tag}: non-git dir must fail closed (True)"

        # Negative (fail-closed): mocked git failures/timeouts -> True
        orig_wf_raw = wf_ns["_run_git_raw"]
        orig_mcp_raw = mcp_mod._run_git_raw
        fail_closed_cases = [
            ("timeout_head", lambda _ws, args, timeout=30: (1, "", "Command timed out after 10 seconds")),
            ("missing_git_127", lambda _ws, args, timeout=30: (127, "", "git binary not found")),
            ("other_error_2", lambda _ws, args, timeout=30: (2, "", "unexpected git error")),
            (
                "rc128_not_inside_wt",
                lambda _ws, args, timeout=30: (
                    (128, "", "fatal: corrupt") if args[0] == "rev-parse" and "--verify" in args
                    else (128, "", "fatal: not a git repository")
                ),
            ),
            (
                "rc128_detached_head",
                lambda _ws, args, timeout=30: (
                    (128, "", "fatal: Needed a single revision") if "--verify" in args
                    else (0, "true\n", "") if "--is-inside-work-tree" in args
                    else (1, "", "")
                ),
            ),
            (
                "rc128_show_ref_timeout",
                lambda _ws, args, timeout=30: (
                    (128, "", "fatal: Needed a single revision") if "--verify" in args and "HEAD" in args
                    else (0, "true\n", "") if "--is-inside-work-tree" in args
                    else (0, "refs/heads/main\n", "") if args[0] == "symbolic-ref"
                    else (1, "", "Command timed out")
                ),
            ),
            (
                "rc128_show_ref_exists",
                lambda _ws, args, timeout=30: (
                    (128, "", "fatal: Needed a single revision") if "--verify" in args and "HEAD" in args
                    else (0, "true\n", "") if "--is-inside-work-tree" in args
                    else (0, "refs/heads/main\n", "") if args[0] == "symbolic-ref"
                    else (0, "", "")
                ),
            ),
            (
                "ls_tree_error",
                lambda _ws, args, timeout=30: (
                    (0, "abc123\n", "") if args[0] == "rev-parse"
                    else (1, "", "Command timed out")
                ),
            ),
        ]
        try:
            for case_name, fake_raw in fail_closed_cases:
                wf_ns["_run_git_raw"] = fake_raw
                mcp_mod._run_git_raw = fake_raw
                assert _is_path_in_git_head_wf(ws_committed, "tracked.py") is True, f"wf {case_name} must fail closed"
                assert _is_path_in_git_head_mcp(ws_committed, "tracked.py") is True, f"mcp {case_name} must fail closed"
        finally:
            wf_ns["_run_git_raw"] = orig_wf_raw
            mcp_mod._run_git_raw = orig_mcp_raw

    # 39e (AC-5): use_slim_agents=True bypasses Prefix Cache Guard on P2 Work downgrade; False preserves it
    for slim_flag, expect_downgrade, expect_action in (
        (True, True, "bypass_guard_slim"),
        (False, False, "skip_downgrade"),
    ):
        with tempfile.TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            _init_temp_git_repo(ws)
            tid_e = f"t39e-slim-{int(slim_flag)}"
            tdir_e = ws / ".handoff" / tid_e
            tdir_e.mkdir(parents=True, exist_ok=True)
            (tdir_e / "01-plan-handoff.md").write_text("# Plan\n- AC-1: p2 downgrade guard\n", encoding="utf-8")
            (ws / "app.py").write_text("def greet() -> str:\n    return 'v1'\n", encoding="utf-8")
            now_ep = time.time()
            (tdir_e / "state.json").write_text(json.dumps({
                "task_id": tid_e,
                "status": "APPROVED",
                "tier": "M",
                "profile": "balanced",
                "round": 1,
                "model_display_names": {
                    "planner": "Gemini Helium (High)",
                    "implementer": "Gemini Helium (High)",
                    "reviewer": "Gemini Neon (High)",
                    "p2_reviewer": "Gemini Neon (Medium)",
                },
                "model_last_active_at": {"Gemini Helium (High)": now_ep},
                "plan_contract": {
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -c 'print(1)'"],
                    "full_verify_commands": ["python3 -c 'print(1)'"],
                },
                "last_review": {
                    "round": 1,
                    "verdict": "APPROVED",
                    "p0_count": 0,
                    "p1_count": 0,
                    "p2_count": 1,
                    "p2_issues": ["[Standards] `app.py:1` 补 docstring"],
                },
                "artifacts": {"impl_handoffs": [], "reviews": [], "diffs": []},
            }), encoding="utf-8")

            class SlimGuardAgent39e:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = model
                    self.conversation_id = f"s39e-{id(self)}"

                def __await__(self):
                    async def _os():
                        return {"commit_type": "style", "scope": "app", "subject": "补 docstring", "body": ""}
                    return _os().__await__()

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Hi.\"\"\"\n    return 'v1'\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "", "summary": "p2 done"}
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        }
                    return _turn()

            _, logs_39e = _exec_workflow(
                {
                    "task_id": tid_e,
                    "p2_fix_all": True,
                    "use_slim_agents": slim_flag,
                    "tier": "M",
                    "profile": "balanced",
                    "auto_commit": False,
                    "auto_push": False,
                    "auto_cleanup": False,
                },
                ws,
                SlimGuardAgent39e,
            )
            st_e = _read_state(ws, tid_e)
            assert st_e["p2_work_downgraded"] is expect_downgrade, st_e
            decisions = st_e["metrics"]["prefix_cache_decisions"]
            assert any(d.get("stage") == "p2_work_downgrade" and d.get("action") == expect_action for d in decisions), decisions
            if slim_flag:
                assert any("bypassed Prefix Cache Guard under use_slim_agents=True" in l for l in logs_39e), logs_39e
            else:
                assert st_e["p2_work_downgrade_reason"] == "skipped_warm_prefix_cache", st_e

    # 39f (AC-6): auto_fix_p2_max_items default=0, invalid clamp, <=N inline warm 1-pass closeout, >N pause
    assert _parse_non_negative_int(-3) == 0
    assert _parse_non_negative_int("bad") == 0
    assert _parse_non_negative_int(True) == 0
    assert _parse_non_negative_int(None) == 0
    assert _parse_non_negative_int(2) == 2

    def _run_auto_p2_case(max_items_arg, p2_list: list[str], *, break_gate_on_p2: bool = False):
        with tempfile.TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            _init_temp_git_repo(ws)
            counts = {"work": 0, "rev": 0, "rev_cids": []}

            class AutoP2Agent39f:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = model
                    self.conversation_id = f"s39f-{id(self)}"

                def __await__(self):
                    async def _os():
                        if "Surgeon" in self.role:
                            return {
                                "root_cause": "broken syntax in app.py",
                                "target_files": ["app.py"],
                                "fix_steps": ["fix syntax"],
                                "failure_category": "code_defect",
                                "env_blocker_commands": [],
                            }
                        return {"commit_type": "feat", "scope": "app", "subject": "完成功能与 P2 优化", "body": ""}
                    return _os().__await__()

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            counts["work"] += 1
                            if counts["work"] == 1:
                                (ws / "app.py").write_text("def greet() -> str:\n    return 'r1'\n", encoding="utf-8")
                                return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "r1"}
                            if break_gate_on_p2:
                                (ws / "app.py").write_text("def greet( -> str:\n", encoding="utf-8")
                            else:
                                (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Greet.\"\"\"\n    return 'p2'\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "", "summary": "auto p2"}
                        counts["rev"] += 1
                        counts["rev_cids"].append(self.conversation_id)
                        # Always emit 1 minor P2 on auto re-review too, verifying loop terminates after 1 pass!
                        p2_out = [{"location": "app.py:1", "title": "minor note", "evidence": "style", "fix_criteria": "optional"}]
                        if counts["rev"] == 1:
                            p2_out = [
                                {
                                    "location": f"app.py:{1 + i * 80}",
                                    "title": t,
                                    "evidence": f"distinct evidence {t}",
                                    "fix_criteria": f"apply polish {t}",
                                }
                                for i, t in enumerate(p2_list)
                            ]
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": p2_out, "markdown_report": "", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        }
                    return _turn()

            wf_args = {
                "task_id": "t39f",
                "requirement": "Test auto_fix_p2_max_items",
                "plan_content": "# Plan\n- AC-1: greet\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -m py_compile app.py"],
                "full_verify_commands": ["python3 -m py_compile app.py"],
                "tier": "M",
                "profile": "balanced",
                "auto_commit": True,
                "auto_push": False,
                "auto_cleanup": False,
            }
            if max_items_arg is not None:
                wf_args["auto_fix_p2_max_items"] = max_items_arg
            _, logs_f = _exec_workflow(wf_args, ws, AutoP2Agent39f)
            return _read_state(ws, "t39f"), counts, logs_f

    # Balanced default (None) enables localized P2 auto-fix (max_items=4, localized_only=True)
    st_def, cnt_def, _ = _run_auto_p2_case(None, ["doc1"])
    assert st_def["context_policy"]["auto_fix_p2_max_items"] == 4
    assert st_def["context_policy"]["auto_fix_p2_localized_only"] is True
    assert st_def.get("auto_p2_fix_executed") is True, st_def
    assert st_def["closeout"]["status"] == "COMPLETED" and st_def["closeout"]["committed"] is True, st_def["closeout"]
    assert cnt_def["work"] == 2 and cnt_def["rev"] == 2, cnt_def

    # Explicit 0 pauses
    st_zero, cnt_zero, _ = _run_auto_p2_case(0, ["doc1"])
    assert st_zero["context_policy"]["auto_fix_p2_max_items"] == 0
    assert st_zero["context_policy"]["auto_fix_p2_localized_only"] is False
    assert st_zero["closeout"]["status"] == "AWAITING_P2_DECISION", st_zero["closeout"]
    assert cnt_zero["work"] == 1 and cnt_zero["rev"] == 1, cnt_zero

    # Negative clamps to 0 and pauses
    st_neg, cnt_neg, _ = _run_auto_p2_case(-2, ["doc1"])
    assert st_neg["context_policy"]["auto_fix_p2_max_items"] == 0
    assert st_neg["closeout"]["status"] == "AWAITING_P2_DECISION", st_neg["closeout"]
    assert cnt_neg["work"] == 1, cnt_neg

    # > max_items pauses
    st_over, cnt_over, _ = _run_auto_p2_case(1, ["doc1", "doc2"])
    assert st_over["closeout"]["status"] == "AWAITING_P2_DECISION", st_over["closeout"]
    assert cnt_over["work"] == 1 and not st_over.get("auto_p2_fix_executed"), cnt_over

    # <= max_items executes 1 warm pass, reuses reviewer session, auto-closes out (no infinite loop!)
    st_auto, cnt_auto, logs_auto = _run_auto_p2_case(2, ["doc1"])
    assert st_auto.get("auto_p2_fix_executed") is True, st_auto
    assert st_auto["closeout"]["status"] == "COMPLETED" and st_auto["closeout"]["committed"] is True, st_auto["closeout"]
    assert cnt_auto["work"] == 2 and cnt_auto["rev"] == 2, cnt_auto
    assert len(set(cnt_auto["rev_cids"])) == 1, cnt_auto["rev_cids"]
    assert any("Auto P2 Fix" in l for l in logs_auto), logs_auto

    # Gate failure during auto P2 fix must NOT auto-commit
    st_brk, cnt_brk, _ = _run_auto_p2_case(2, ["doc1"], break_gate_on_p2=True)
    assert st_brk["closeout"]["status"] == "SKIPPED_NOT_APPROVED" and st_brk["closeout"]["committed"] is False, st_brk["closeout"]
    assert cnt_brk["work"] >= 2, cnt_brk


def run_workflow_audit_12sessions_2b_3b_l3_l4_l5_tests() -> None:
    """Scenario 40: 12-session cache audit 5 high-leverage opts (2B + 3B + L3 + L4 + L5)."""
    wf_path = PLUGIN_ROOT / "scripts" / "agy_pdd_workflow.py"
    wf_src = wf_path.read_text(encoding="utf-8")
    prefix_src = wf_src.split("# 1. Input Parsing & Pre-Flight Initialization (Phase 0)", 1)[0]
    ns: dict = {
        "log": lambda *a: None,
        "agent": None,
        "tokens_used": lambda _h: {},
    }
    exec(compile(prefix_src, str(workflow_path := wf_path), "exec"), ns)

    def _read_state(ws: Path, tid: str) -> dict:
        return json.loads((ws / ".handoff" / tid / "state.json").read_text(encoding="utf-8"))

    # 40a (2B): balanced default 4+localized_only, non-localized pause, other profiles default 0,
    #           explicit max_items defaults localized_only=False, parallel dual-session warm reuse of standards_reviewer
    def _run_2b_case(profile: str, p2_list: list[str], *, max_arg=None, loc_arg=None, force_dual: bool = False):
        with tempfile.TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            _init_temp_git_repo(ws)
            counts = {"work": 0, "std_cids": [], "auto_rev_spawned": 0}

            class Agent2B:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = model
                    self.conversation_id = f"s40-2b-{id(self)}"
                    if "Auto P2 Reviewer" in role:
                        counts["auto_rev_spawned"] += 1

                def __await__(self):
                    async def _os():
                        return {"commit_type": "feat", "scope": "app", "subject": "完成改动与P2优化", "body": ""}
                    return _os().__await__()

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            counts["work"] += 1
                            if counts["work"] == 1:
                                (ws / "app.py").write_text("def greet() -> str:\n    return 'r1'\n", encoding="utf-8")
                                return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "r1"}
                            (ws / "app.py").write_text("def greet() -> str:\n    \"\"\"Hi.\"\"\"\n    return 'p2'\n", encoding="utf-8")
                            return {"round": 2, "tests_passed": True, "impl_markdown": "", "summary": "p2"}
                        if "Standards Reviewer" in self.role:
                            counts["std_cids"].append(self.conversation_id)
                            counts.setdefault("std_schemas", []).append(schema)
                            if len(counts["std_cids"]) == 1:
                                return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": p2_list, "markdown_report": "", "summary": "ok"}
                            # Schema-locked auto P2 re-review on reused standards_reviewer MUST keep AXIS_REVIEW_SCHEMA
                            assert isinstance(schema, dict) and "axis" in (schema.get("properties") or {}), schema
                            return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"}
                        if "Spec Reviewer" in self.role:
                            return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"}
                        if isinstance(schema, dict) and "axis" in (schema.get("properties") or {}):
                            axis = "standards" if "Standards" in prompt else "spec"
                            return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": (p2_list if axis == "standards" else []), "markdown_report": "", "summary": "ok"}
                        if isinstance(schema, dict) and "p2_issues" in (schema.get("properties") or {}) and "standards" not in (schema.get("properties") or {}):
                            return {"passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": p2_list, "summary": "ok"}
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": p2_list, "markdown_report": "", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        }
                    return _turn()

            wf_args = {
                "task_id": "t40-2b",
                "requirement": "Test 2B localized auto P2 fix",
                "plan_content": "# Plan\n- AC-1: greet\n",
                "planned_files": ["app.py"],
                "fast_verify_commands": ["python3 -m py_compile app.py"],
                "full_verify_commands": ["python3 -m py_compile app.py"],
                "tier": "M",
                "profile": profile,
                "force_dual_session_review": force_dual,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            }
            if profile == "lean":
                wf_args["lean_review_policy"] = "full"
                wf_args["collect_p2"] = True
            if max_arg is not None:
                wf_args["auto_fix_p2_max_items"] = max_arg
            if loc_arg is not None:
                wf_args["auto_fix_p2_localized_only"] = loc_arg
            _, logs = _exec_workflow(wf_args, ws, Agent2B)
            return _read_state(ws, "t40-2b"), counts, logs

    # Non-localized P2 (heavy keyword) pauses under balanced default
    st_nonloc, cnt_nonloc, logs_nonloc = _run_2b_case("balanced", ["app.py:1 — 建议重构状态机"])
    assert st_nonloc["context_policy"]["auto_fix_p2_max_items"] == 4
    assert st_nonloc["context_policy"]["auto_fix_p2_localized_only"] is True
    assert st_nonloc["closeout"]["status"] == "AWAITING_P2_DECISION", st_nonloc["closeout"]
    assert cnt_nonloc["work"] == 1
    assert any("non-localized P2 batch under auto_fix_p2_localized_only=True" in l for l in logs_nonloc), logs_nonloc

    # Other profiles default to 0 / False and pause even for localized P2
    for prof in ("quality", "economy", "lean"):
        st_p, cnt_p, _ = _run_2b_case(prof, ["app.py:1 — 补 docstring"])
        assert st_p["context_policy"]["auto_fix_p2_max_items"] == 0, (prof, st_p["context_policy"])
        assert st_p["context_policy"]["auto_fix_p2_localized_only"] is False, (prof, st_p["context_policy"])
        assert st_p["closeout"]["status"] == "AWAITING_P2_DECISION", (prof, st_p["closeout"])
        assert cnt_p["work"] == 1, (prof, cnt_p)

    # Resuming quality/economy/lean (incl. mixed case/whitespace) from state.json without explicit
    # profile/auto_fix_p2_max_items must inherit state['profile'] before defaulting auto_fix_p2_* to 0/False.
    for state_prof, expected_prof in (("quality", "quality"), (" ECONOMY ", "economy"), ("lean", "lean")):
        with tempfile.TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            _init_temp_git_repo(ws)
            tid = f"t40-2b-resume-{expected_prof}"
            tdir = ws / ".handoff" / tid
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "01-plan-handoff.md").write_text("# Plan\n- AC-1: greet\n", encoding="utf-8")
            (tdir / "state.json").write_text(
                json.dumps(
                    {
                        "task_id": tid,
                        "title": "Resume profile inheritance check",
                        "requirement": "Resume non-balanced profile and verify P2 pause",
                        "workspace_path": str(ws),
                        "status": "READY_FOR_IMPL",
                        "round": 1,
                        "max_rounds": 3,
                        "tier": "M",
                        "profile": state_prof,
                        "blocking_policy": "P0+P1",
                        "git_baseline": ns["_capture_git_baseline"](ws),
                        "standards_files": [],
                        "plan_contract": {
                            "contract_ok": True,
                            "warnings": [],
                            "ac_ids": ["AC-1"],
                            "planned_files": ["app.py"],
                            "missing_existing_files": [],
                            "fast_verify_commands": ["python3 -m py_compile app.py"],
                            "full_verify_commands": ["python3 -m py_compile app.py"],
                            "parallel_groups": [],
                        },
                        "failed_verify_cmd_sigs": [],
                        "sessions": {"planner_session_id": None, "implementer_session_id": None, "reviewer_session_ids": []},
                        "artifacts": {"plan_handoff": f".handoff/{tid}/01-plan-handoff.md", "impl_handoffs": [], "reviews": [], "diffs": []},
                        "last_review": None,
                    }
                ),
                encoding="utf-8",
            )
            res_cnt = {"work": 0}

            class ResumeNonBalancedAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = model
                    self.conversation_id = f"s40-2b-res-{id(self)}"

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            res_cnt["work"] += 1
                            (ws / "app.py").write_text("def greet() -> str:\n    return 'res'\n", encoding="utf-8")
                            return {"round": res_cnt["work"], "tests_passed": True, "impl_markdown": "", "summary": "r1"}
                        if isinstance(schema, dict) and "axis" in (schema.get("properties") or {}):
                            axis = "standards" if "Standards" in prompt else "spec"
                            return {
                                "axis": axis,
                                "passed": True,
                                "p0_issues": [],
                                "p1_issues": [],
                                "p2_issues": (["app.py:1 — 补 docstring"] if axis == "standards" else []),
                                "markdown_report": "",
                                "summary": "ok",
                            }
                        if isinstance(schema, dict) and "p2_issues" in (schema.get("properties") or {}) and "standards" not in (schema.get("properties") or {}):
                            return {"passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["app.py:1 — 补 docstring"], "summary": "ok"}
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": ["app.py:1 — 补 docstring"], "markdown_report": "", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        }
                    return _turn()

            resume_args = {
                "task_id": tid,
                "skip_plan": True,
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            }
            if expected_prof == "lean":
                resume_args["lean_review_policy"] = "full"
                resume_args["collect_p2"] = True
            _exec_workflow(resume_args, ws, ResumeNonBalancedAgent)
            st_res = _read_state(ws, tid)
            assert st_res["profile"] == expected_prof, (state_prof, st_res["profile"])
            assert st_res["context_policy"]["auto_fix_p2_max_items"] == 0, (state_prof, st_res["context_policy"])
            assert st_res["context_policy"]["auto_fix_p2_localized_only"] is False, (state_prof, st_res["context_policy"])
            assert st_res["closeout"]["status"] == "AWAITING_P2_DECISION", (state_prof, st_res["closeout"])
            assert res_cnt["work"] == 1, (state_prof, res_cnt)

    # Explicit max_arg without loc_arg keeps localized_only=False (backward compat)
    st_exp, cnt_exp, _ = _run_2b_case("balanced", ["app.py:1 — 建议重构模块"], max_arg=2)
    assert st_exp["context_policy"]["auto_fix_p2_max_items"] == 2
    assert st_exp["context_policy"]["auto_fix_p2_localized_only"] is False
    assert st_exp.get("auto_p2_fix_executed") is True and cnt_exp["work"] == 2, (st_exp, cnt_exp)

    # Parallel dual-session review warm-reuses standards_reviewer (no cold Auto P2 Reviewer!)
    st_dual, cnt_dual, logs_dual = _run_2b_case("balanced", ["app.py:1 — 补充注释"], force_dual=True)
    assert st_dual.get("auto_p2_fix_executed") is True, st_dual
    assert cnt_dual["auto_rev_spawned"] == 0, cnt_dual
    assert len(cnt_dual["std_cids"]) == 2 and len(set(cnt_dual["std_cids"])) == 1, cnt_dual["std_cids"]
    assert cnt_dual["std_schemas"][0] == cnt_dual["std_schemas"][1], "Schema must stay byte-identical on warm standards_reviewer reuse"
    assert any("warm-reusing active standards_reviewer session" in l for l in logs_dual), logs_dual
    assert any("schema-locked warm reuse (AXIS_REVIEW_SCHEMA)" in l for l in logs_dual), logs_dual

    # 40b (3B): Tier M same-model Plan-Then-Act, invalid fail-fast, high-risk split, off switch,
    #           read-only Fail-Closed violation, recommended_tier model-change session split
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        _init_temp_git_repo(ws)

        class DummyAgent:
            def __init__(self, *a, **kw):
                raise AssertionError("Should fail-fast on invalid same_session_plan_mode before spawning agent")

        try:
            _exec_workflow(
                {"requirement": "test", "same_session_plan_mode": "invalid_val", "auto_commit": False, "auto_push": False, "auto_cleanup": False},
                ws,
                DummyAgent,
            )
            raise AssertionError("Expected ValueError for invalid same_session_plan_mode")
        except ValueError as exc:
            assert "same_session_plan_mode" in str(exc)

    def _run_3b_case(req: str, *, mode=None, tier: str = "M", mutate_in_plan: bool = False, rec_tier: str = ""):
        with tempfile.TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            _init_temp_git_repo(ws)
            prompts: dict[str, list[str]] = {"plan": [], "work": [], "rev": []}
            cids: dict[str, list[str]] = {"plan": [], "work": [], "rev": []}
            schemas: dict[str, list[Any]] = {"plan": [], "work": [], "rev": []}

            class Agent3B:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = model
                    self.conversation_id = f"s40-3b-{id(self)}"

                def _plan_resp(self, prompt: str, schema: Any = None):
                    prompts["plan"].append(prompt)
                    cids["plan"].append(self.conversation_id)
                    schemas["plan"].append(schema)
                    if mutate_in_plan:
                        (ws / "app.py").write_text("MUTATED_IN_PLAN = 1\n", encoding="utf-8")
                    out = {
                        "plan_markdown": "# Plan\n- AC-1: greet works\n",
                        "planned_files": ["app.py"],
                        "fast_verify_commands": ["python3 -m py_compile app.py"],
                        "full_verify_commands": ["python3 -m py_compile app.py"],
                        "parallel_groups": [],
                        "summary": "plan ok",
                    }
                    if rec_tier:
                        out["recommended_tier"] = rec_tier
                    return out

                def __await__(self):
                    async def _os():
                        return self._plan_resp("")
                    return _os().__await__()

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "同会话只读规划门禁" in prompt or (isinstance(schema, dict) and "plan_markdown" in (schema.get("properties") or {}) and "round" not in (schema.get("properties") or {})):
                            return self._plan_resp(prompt, schema)
                        if "Work Agent" in self.role:
                            prompts["work"].append(prompt)
                            cids["work"].append(self.conversation_id)
                            schemas["work"].append(schema)
                            (ws / "app.py").write_text("def greet() -> str:\n    return '3b'\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "impl ok"}
                        prompts["rev"].append(prompt)
                        cids["rev"].append(self.conversation_id)
                        schemas["rev"].append(schema)
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        }
                    return _turn()

            wf_args = {
                "task_id": "t40-3b",
                "requirement": req,
                "tier": tier,
                "profile": "balanced",
                "auto_commit": False,
                "auto_push": False,
                "auto_cleanup": False,
            }
            if mode is not None:
                wf_args["same_session_plan_mode"] = mode
            _, logs = _exec_workflow(wf_args, ws, Agent3B)
            return _read_state(ws, "t40-3b"), prompts, cids, logs, schemas

    # Happy path: Tier M balanced, same model -> single shared session + identical schema + warm impl prompt + isolated Reviewer
    st_3b, pr_3b, cid_3b, logs_3b, sch_3b = _run_3b_case("新增常规列表导出接口")
    assert st_3b.get("same_session_plan_used") is True, st_3b
    assert st_3b["context_policy"]["same_session_plan_mode"] == "same_model"
    assert st_3b["sessions"]["planner_session_id"] == st_3b["sessions"]["implementer_session_id"], st_3b["sessions"]
    assert cid_3b["plan"][0] == cid_3b["work"][0] and cid_3b["rev"][0] != cid_3b["work"][0], cid_3b
    assert sch_3b["plan"][0] == sch_3b["work"][0], "3B Plan R0 and Implement R1 MUST lock identical finish schema to preserve prefix cache"
    assert "Phase 1（`Plan R0`）已通过 0-Token 只读门禁" in pr_3b["work"][0], pr_3b["work"][0][:200]
    assert "## 仓库既有编码与工程规范" not in pr_3b["work"][0], pr_3b["work"][0][:200]
    assert "## 关键被调依赖只读契约摘录" not in pr_3b["work"][0], pr_3b["work"][0][:300]
    assert any("[Same-Session Plan] Tier M same-model Plan-Then-Act active" in l for l in logs_3b), logs_3b

    # High-risk escalation to Gemini Neon (Medium) -> separate Planner session
    st_hr, _, cid_hr, _, _ = _run_3b_case("重构分布式锁与并发状态机校验逻辑")
    assert not st_hr.get("same_session_plan_used"), st_hr
    assert cid_hr["plan"][0] != cid_hr["work"][0], cid_hr

    # Explicit off -> separate Planner session
    st_off, _, cid_off, _, _ = _run_3b_case("新增常规列表导出接口", mode="off")
    assert not st_off.get("same_session_plan_used"), st_off
    assert cid_off["plan"][0] != cid_off["work"][0], cid_off

    # Phase 1 read-only mutation -> Fail-Closed RuntimeError
    try:
        _run_3b_case("新增常规列表导出接口", mutate_in_plan=True)
        raise AssertionError("Expected RuntimeError on Plan R0 mutation")
    except RuntimeError as exc:
        assert "Same-Session Plan Read-Only Violation" in str(exc), str(exc)

    # recommended_tier changing implementer model -> fresh work_session (model lock preserved)
    st_ref, _, cid_ref, logs_ref, _ = _run_3b_case("新增常规列表导出接口", tier="auto", rec_tier="S")
    assert st_ref.get("same_session_plan_used") is False, st_ref
    assert cid_ref["plan"][0] != cid_ref["work"][0], cid_ref
    assert any("Planner refined implementer model" in l for l in logs_ref), logs_ref

    # 40c (L3): worker batching / no-reread rules + _extract_failure_source_excerpts ±30L
    lean_worker_path = PLUGIN_ROOT / "agents" / "pdd-lean-worker.md"
    lw_txt = lean_worker_path.read_text(encoding="utf-8")
    assert lean_worker_path.stat().st_size < 2048
    for tok in ("<2048", "edit_file(Edits=[...])", "compound `run_command`", "unchanged files already read"):
        assert tok in lw_txt, tok
    for tok in ("<2048", "edit_file(Edits=[...])", "单条复合 `run_command`", "_extract_failure_source_excerpts"):
        assert tok in wf_src, tok

    extract_fail = ns["_extract_failure_source_excerpts"]
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir)
        (ws / "pkg").mkdir()
        (ws / "pkg" / "svc.go").write_text("\n".join(f"// line {i}" for i in range(1, 101)), encoding="utf-8")
        (ws / "app.py").write_text("\n".join(f"# pyline {i}" for i in range(1, 101)), encoding="utf-8")
        (ws / ".env").write_text("SECRET=should_never_leak\n", encoding="utf-8")
        outside = ws.parent / f"outside_{os.getpid()}.py"
        outside.write_text("OUTSIDE_SECRET=1\n", encoding="utf-8")
        try:
            fail_log = (
                f'pkg/svc.go:45: undefined: foo\n'
                f'File "app.py", line 60, in run\n'
                f'.env:1: bad secret\n'
                f'{outside}:1: outside path\n'
            )
            ex = extract_fail(ws, fail_log, context_lines=30, max_file_chars=4000, max_total_chars=8000)
            assert "pkg/svc.go" in ex and "// line 15" in ex and "// line 75" in ex, ex
            assert "app.py" in ex and "# pyline 30" in ex and "# pyline 90" in ex, ex
            assert "should_never_leak" not in ex and "OUTSIDE_SECRET" not in ex, ex
            assert len(ex) <= 8200, len(ex)
        finally:
            outside.unlink(missing_ok=True)

    # 40d (L4): SKILL.md Pre-Flight discipline
    skill_md = (PLUGIN_ROOT / "skills" / "agy-pdd" / "SKILL.md").read_text(encoding="utf-8")
    for tok in ("spec-*.md", "严禁", "有界行范围", "串行发出多条单命令巡检"):
        assert tok in skill_md, tok

    # 40e (L5): TTL 600/540/480, localized_fix_watermark_tokens=200_000, dual_session_patch_bytes=75_000
    ManagedSession = ns["ManagedSession"]
    s_l5 = ManagedSession("W", "self", "Gemini Helium (High)", ttl_seconds=600, watermark_tokens=140_000)
    assert s_l5.effective_ttl_seconds(99_999) == 600
    assert s_l5.effective_ttl_seconds(100_000) == 540
    assert s_l5.effective_ttl_seconds(150_000) == 480

    # 170K active context stays warm during localized Fix R2 (watermark_override=200K)
    with tempfile.TemporaryDirectory() as ws_tmp, tempfile.TemporaryDirectory() as app_tmp:
        ws, app_dir = Path(ws_tmp), Path(app_tmp)
        _init_temp_git_repo(ws)
        old_env = os.environ.get("AGY_APP_DATA_DIR")
        os.environ["AGY_APP_DATA_DIR"] = str(app_dir)
        try:
            rev_cnt = [0]

            class WarmWmAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role
                    self.model = model
                    self.conversation_id = f"s40-wm-{id(self)}"
                    if "Work Agent" in role:
                        tx_dir = app_dir / "brain" / self.conversation_id
                        tx_dir.mkdir(parents=True, exist_ok=True)
                        (tx_dir / "transcript.jsonl").write_text(
                            json.dumps({"input_tokens": 170_000, "cache_read_tokens": 0}) + "\n",
                            encoding="utf-8",
                        )

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text(f"VAL = {rev_cnt[0]}\n", encoding="utf-8")
                            return {"round": 1 + rev_cnt[0], "tests_passed": True, "impl_markdown": "", "summary": "ok"}
                        rev_cnt[0] += 1
                        if rev_cnt[0] == 1:
                            return {
                                "standards": {"axis": "standards", "passed": False, "p0_issues": [], "p1_issues": ["app.py:1 — 修复常量"], "p2_issues": [], "markdown_report": "", "summary": "p1"},
                                "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                            }
                        return {
                            "standards": {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                            "spec": {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"},
                        }
                    return _turn()

            _exec_workflow(
                {
                    "task_id": "t40-wm",
                    "requirement": "Test localized fix 200K watermark",
                    "plan_content": "# Plan\n- AC-1: ok\n",
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -m py_compile app.py"],
                    "full_verify_commands": ["python3 -m py_compile app.py"],
                    "tier": "M",
                    "profile": "balanced",
                    "auto_commit": False,
                    "auto_push": False,
                    "auto_cleanup": False,
                },
                ws,
                WarmWmAgent,
            )
            st_wm = _read_state(ws, "t40-wm")
            assert st_wm["context_policy"]["localized_fix_watermark_tokens"] == 200_000
            assert st_wm["metrics"]["work_reboots"] == 0, st_wm["metrics"]
        finally:
            if old_env is None:
                os.environ.pop("AGY_APP_DATA_DIR", None)
            else:
                os.environ["AGY_APP_DATA_DIR"] = old_env

    # 50KB prod patch -> single-session-two-turn; 80KB prod patch -> dual-session-parallel (threshold=75000)
    for line_cnt, expect_mode in ((1250, "single-session-two-turn"), (2050, "dual-session-parallel")):
        with tempfile.TemporaryDirectory() as ws_tmp:
            ws = Path(ws_tmp)
            _init_temp_git_repo(ws)

            class DualThreshAgent:
                def __init__(self, prompt=None, schema=None, role="", type_name="self", workspace="inherit", model=None):
                    self.role = role

                def __call__(self, prompt, schema=None):
                    async def _turn():
                        if "Work Agent" in self.role:
                            (ws / "app.py").write_text("DATA = [\n" + ("    's40_prod_patch_threshold_check_row',\n" * line_cnt) + "]\n", encoding="utf-8")
                            return {"round": 1, "tests_passed": True, "impl_markdown": "", "summary": "ok"}
                        if "Standards Reviewer" in self.role:
                            return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"}
                        if "Spec Reviewer" in self.role:
                            return {"axis": "spec", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"}
                        return {"axis": "standards", "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "", "summary": "ok"}
                    return _turn()

            _, logs_dt = _exec_workflow(
                {
                    "task_id": f"t40-dt-{line_cnt}",
                    "requirement": "Test dual threshold 75KB",
                    "plan_content": "# Plan\n- AC-1: ok\n",
                    "planned_files": ["app.py"],
                    "fast_verify_commands": ["python3 -m py_compile app.py"],
                    "full_verify_commands": ["python3 -m py_compile app.py"],
                    "tier": "M",
                    "profile": "balanced",
                    "auto_commit": False,
                    "auto_push": False,
                    "auto_cleanup": False,
                },
                ws,
                DualThreshAgent,
            )
            assert any(f"mode={expect_mode}" in l and "threshold=75000" in l for l in logs_dt), (line_cnt, expect_mode, logs_dt)


def _run_structure_check() -> None:
    errors = validate_structure()
    if errors:
        print("VALIDATION FAILED:", flush=True)
        for e in errors:
            print(f"  - {e}", flush=True)
        sys.exit(1)


def _parse_range_arg(raw: str, total: int) -> tuple[int, int]:
    m = re.fullmatch(r"(\d+)-(\d+)", raw.strip())
    if not m:
        raise argparse.ArgumentTypeError(f"Invalid --range {raw!r}; expected START-END (e.g. 1-14)")
    start, end = int(m.group(1)), int(m.group(2))
    if not (1 <= start <= end <= total):
        raise argparse.ArgumentTypeError(
            f"Invalid --range {raw!r}; must satisfy 1 <= START <= END <= {total}"
        )
    return start, end


def main(argv: list[str] | None = None) -> None:
    checks: list[tuple[object, str]] = [
        (_run_structure_check, "1. Plugin structure, manifest & v2 invariants: PASS"),
        (run_mcp_and_hook_tests, "2. MCP state-machine, real-git baseline, union-merge, docs_filter, cleanup/finalize & Stop hook E2E: PASS"),
        (run_workflow_m_tier_cache_tests, "3. Workflow E2E (M-tier local gate intercept + single-session warm cache + axis skip + P2 pause): PASS"),
        (run_workflow_ttl_and_watermark_tests, "4. Workflow E2E (TTL expiry -> Checkpoint Clean Reboot): PASS"),
        (run_workflow_l_tier_full_tests, "5. Workflow E2E (L-tier Scouts -> Critic -> Parallel Groups -> Identical-Prefix Dual Review -> Surgeon): PASS"),
        (run_workflow_bare_auto_skip_plan_tests, "6. Workflow E2E (Bare Args={} auto-skip unfinished plan & reject reusing APPROVED): PASS"),
        (run_workflow_measured_watermark_tests, "7. Workflow E2E (tokens_used() real watermark -> Checkpoint Clean Reboot >=100k & warm reuse <100k): PASS"),
        (run_workflow_p1_p2_regression_tests, "8. Workflow E2E (P1/P2: prod-first diff inlining, long-PRD Tier M, env probe, gate dedup, sessions/metrics): PASS"),
        (run_workflow_v203_resilience_tests, "9. Workflow E2E (v2.0.3: true self model routing, gate timeout self-heal, anti-deadlock & skip_impl resume): PASS"),
        (run_workflow_v210_closeout_and_p2_tests, "10. Workflow E2E (v2.1.0: Phase 6 auto closeout, P2 pause/fix loop, closeout_only, secret/hook/push faults): PASS"),
        (run_workflow_v211_p0_p1_fixes_tests, "11. Workflow E2E (v2.1.1: Stop Hook guard, P2 inheritance, Turn-2 watermark/large-patch routing, Committer metrics & 0-token template): PASS"),
        (run_workflow_v212_prompt_and_metrics_tests, "12. Workflow E2E (v2.1.2: local gate summary, Reviewer prompt guard, by_model cache_hit_rate & FINAL_SUMMARY): PASS"),
        (run_workflow_v213_fixes_and_savings_tests, "13. Workflow E2E (v2.1.3: frozen model attribution, p2_issues schema/prompt, Tier-L tighten, suggested_commit 0-token reuse, routed standards & Scout->Planner dedup): PASS"),
        (run_workflow_perf_and_cost_opt_tests, "14. Workflow E2E (P0-1~P1-3: recheck lightweight prefix, Turn-2 dedup, 18k standards TOC, TTL=600/75KB, p2_reviewer routing & anchor discipline): PASS"),
        (run_workflow_p0_p1_cache_governance_tests, "15. Workflow E2E (P0-1 transcript active context 140k/135k, P0-2 verify cmd guard, P1-1 standards priority & compact prefix, P1-2 45KB/6-files & Turn-2 reuse): PASS"),
        (run_workflow_p2_delivery_opt_tests, "16. Workflow E2E (P2 delivery opt: suggested_commit merge/preserve, p2_single_turn_max_bytes combined review & R+1 transition, agy-fast guidance): PASS"),
        (run_workflow_v215_p0_p1_optimizations_tests, "17. Workflow E2E (5 P0/P1 opts: unittest -k guard, 135k LocalGateFix & R1 self-heal/blacklist, Standards Reviewer speed, cross-axis merge, ±40L cold-fix excerpts, 30KB/18KB prod P2 routing & low-budget standards quota): PASS"),
        (run_workflow_v216_routing_obs_p2_opt_tests, "18. Workflow E2E (4 P0/P1 opts: R1 prod-file dual routing, Tier S single-turn combined & R2 transition, B2/Phase 6 docs, obs calls/cold_start_in/eff_in & change_summary, lightweight P2 Work downgrade): PASS"),
        (run_workflow_v217_prod_patch_tier_m_and_contract_tests, "19. Workflow E2E (P0 prod-patch dual routing & 120KB raw cap, P1 Tier M light-prod R1 single-turn combined & guards, B2 >150k discipline & save_plan_handoff AC contract hints): PASS"),
        (run_workflow_v218_cache_routing_dedup_secret_tests, "20. Workflow E2E (turn_t0 tiered TTL, Tier M 45KB/120KB/15KB routing & inline read guard, cross-round P2 line-shift dedup, per-file secret test fixture downgrade): PASS"),
        (run_workflow_v219_idle_ttl_r2_converge_and_bugs_tests, "21. Workflow E2E (idle TTL 240/210/150, R2+ dual-session expired small-inc convergence, primary_implementer_model AI-Model preservation, run_session_ids obs isolation): PASS"),
        (run_workflow_v220_planner_r1_preinject_and_standards_budget_tests, "22. Workflow E2E (Planner slimming, target_ranges R1 0-token pre-injection, non-coding doc folding & role-tiered standards budgets): PASS"),
        (run_workflow_v221_parallel_gate_excerpts_func_ctx_and_planner_tests, "23. Workflow E2E (#1 tiered/parallel local gate TTL protection, #3 target_ranges 14k/32k & omitted manifest, #2 new-file anti-double-read & prod function context, #4 Planner exploration/length & compact plan summary): PASS"),
        (run_workflow_v222_cross_session_prefix_cache_tests, "24. Workflow E2E (#5 cross-session system prefix cache: model_last_active_at, P2 work downgrade guard, warm same-family p2_reviewer/Plan Critic/Committer reuse & cold_start_cache telemetry): PASS"),
        (run_workflow_git_baseline_overlap_tests, "25. Workflow E2E (git_baseline initial_dirty_hashes, HEAD-drift overlap inclusion, legacy fallback & MCP finalize): PASS"),
        (run_benchmark_integrity_tests, "26. Benchmark integrity (pricing & 9 cases contracts incl. D-01/D-02/D-03, fixture fast verify, preset patch checks, hidden tests & offline unit suite): PASS"),
        (run_workflow_lean_mode_and_static_ast_tests, "27. Workflow E2E (lean profile: 0-Token preflight/inline plan, Static AST Gate bounce & audit_collect, gate-only-skip-review & high-risk breakers): PASS"),
        (run_workflow_stage3_slim_agents_tests, "28. Workflow E2E (Stage 3 slim agents: explicit/profile_default/state_inherited routing, Workspace root + extra_constraints injection & 0-Token fallback_self): PASS"),
        (run_workflow_balanced_high_leverage_opts_tests, "29. Workflow E2E (P0-1 0-Token review report & manifest, P0-2 approved_oop_files & 10-file/35KB dual threshold, P0-3 Tier M Helium planner + high-risk Neon escalation, P1-4 fast_unit time.sleep AST gate & test-only R2+ re-review): PASS"),
        (run_workflow_tier_l_balanced_opts_tests, "30. Workflow E2E (Tier L balanced opts: 0-Token preflight skip Scouts, Plan Critic off+self-check, single-session-two-turn moderate review & slim no-upgrade prefix guard): PASS"),
        (run_workflow_m02_schemes_1_4_5_tests, "31. Workflow E2E (Schemes 1+4+5: Tier M 8-file/30KB combined + warm R2 combined recheck, per-file snapshot real inc diff, two-pass COMPLETE target coalescing & compact_impl_handoff): PASS"),
        (run_workflow_m02_schemes_2_3_tests, "32. Workflow E2E (Schemes 2+3: 0-Token callee contract & ABC penetration, test diff budget & anti-weakening breakers, <=1-round review guard, cross-layer self-check & Work R1 callee pre-injection): PASS"),
        (run_workflow_p0_workspace_cwd_and_env_blocker_tests, "33. Workflow E2E (P0-1 workspace_root Cwd/explicit priority & cross-workspace guard; P0-2 env_blocker Surgeon audit, cross-round fingerprint memory, anti-gaming, regression catch & lean review guard): PASS"),
        (run_workflow_batch_triage_dirty_filter_and_b2_oneshot_tests, "34. Workflow E2E (#1 worker batch/full-trace triage; #2A compact init_workflow; #2B dirty-file status/diff_stat filter; #2C B2 one-shot plan_content & zero-side-effect Fail-Fast): PASS"),
        (run_workflow_p0_gate_sync_and_p1_maven_jdk_probe_tests, "35. Workflow E2E (P0 fast_verify_commands sync on updated_full adoption + anti-regression; P1 Maven parent POM JDK probe & literal JAVA_HOME prefix): PASS"),
        (run_workflow_full_verify_timeout_decoupling_tests, "36. Workflow E2E (full_verify_timeout_seconds decoupling, legacy compatibility, resume inheritance, parallel/serial gates & dual-branch timeout hint): PASS"),
        (run_workflow_explicit_model_routing_hardening_tests, "37. Workflow E2E (explicit model routing hardening: zero 'pro'/'flash'/'flash_lite' on fallback/overrides/CLI bridge & subagent frontmatter guard): PASS"),
        (run_workflow_concurrent_session_isolation_tests, "38. Workflow E2E (concurrent session isolation: owned_files/hashes, sibling & external exclusion, P2/LocalGateFix inheritance, BLOCKED_CONCURRENT_CONFLICT & MCP finalize): PASS"),
        (run_workflow_audit_12sessions_5opts_tests, "39. Workflow E2E (12-session audit 5 opts: SKILL path, local gate override, Surgeon sibling guard & transient retry, cleaned untracked & equivalent shared parity, slim Prefix Cache Guard bypass & auto_fix_p2_max_items): PASS"),
        (run_workflow_audit_12sessions_2b_3b_l3_l4_l5_tests, "40. Workflow E2E (12-session audit 2B+3B+L3+L4+L5: localized P2 auto-fix & parallel reviewer reuse, Tier M same-session Plan-Then-Act & RO guard, batch/no-reread & gate failure ±30L excerpts, L4 Pre-Flight, TTL 600/540/480 & 200K wm & 75KB dual): PASS"),
        (run_observability_3layer_tests, "41. Observability 3-Layer E2E (events.jsonl + live-status.json + runs.jsonl ledger, Webhook/cmd NotificationDispatcher, MCP observability & HTML dashboard): PASS"),
    ]
    total = len(checks)
    parser = argparse.ArgumentParser(description="Validate agy-pdd plugin structure and run E2E regression suite.")
    parser.add_argument(
        "--range",
        dest="check_range",
        type=lambda s: _parse_range_arg(s, total),
        default=None,
        help=f"Run inclusive 1-based check range START-END (1 <= START <= END <= {total}).",
    )
    args = parser.parse_args(argv)
    start, end = args.check_range if args.check_range is not None else (1, total)

    for idx in range(start, end + 1):
        fn, label = checks[idx - 1]
        fn()
        print(label, flush=True)


def run_observability_3layer_tests() -> None:
    """Scenario 36: 3-Layer Observability (events.jsonl + live-status.json + runs.jsonl ledger,
    decoupled NotificationDispatcher webhook/cmd/redaction, MCP get_workflow_observability &
    render_observability_dashboard HTML + conversation:// links + CLI)."""
    import shlex
    import shutil

    obs_script = PLUGIN_ROOT / "scripts" / "observability.py"
    assert obs_script.is_file(), "Missing scripts/observability.py"
    spec_obs = importlib.util.spec_from_file_location("agy_pdd_obs_test", obs_script)
    assert spec_obs is not None and spec_obs.loader is not None
    obs_mod = importlib.util.module_from_spec(spec_obs)
    spec_obs.loader.exec_module(obs_mod)

    mcp_script = PLUGIN_ROOT / "scripts" / "handoff_mcp_server.py"
    spec_mcp = importlib.util.spec_from_file_location("handoff_mcp_obs_test", mcp_script)
    assert spec_mcp is not None and spec_mcp.loader is not None
    mcp_mod = importlib.util.module_from_spec(spec_mcp)
    spec_mcp.loader.exec_module(mcp_mod)

    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir) / "repo"
        ws.mkdir(parents=True, exist_ok=True)
        tel_dir = Path(tmpdir) / "telemetry"
        tid = "20261229-obs-test"
        tdir = ws / ".handoff" / tid

        # 1) Layer 2: NotificationDispatcher off-by-default, vendor payload formats & safe notify_cmd env delivery
        disp_off = obs_mod.NotificationDispatcher()
        assert not disp_off.enabled
        assert disp_off.dispatch("workflow_end", "t", "m")["sent"] is False

        dt_payload = obs_mod.build_webhook_payload("https://oapi.dingtalk.com/robot/send?access_token=x", "T", "M", "workflow_end", {"api_key": "secret123"})
        assert dt_payload["msgtype"] == "markdown" and "markdown" in dt_payload
        wc_payload = obs_mod.build_webhook_payload("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x", "T", "M", "workflow_end", {})
        assert wc_payload["msgtype"] == "markdown" and "content" in wc_payload["markdown"]
        fs_payload = obs_mod.build_webhook_payload("https://open.feishu.cn/open-apis/bot/v2/hook/x", "T", "M", "workflow_end", {})
        assert fs_payload["msgtype"] == "text"
        gen_payload = obs_mod.build_webhook_payload("https://example.invalid/hook", "T", "M", "workflow_end", {"api_key": "topsecret", "ok": 1})
        assert gen_payload["payload"]["api_key"] == "***REDACTED***"
        assert gen_payload["payload"]["ok"] == 1

        out_marker = Path(tmpdir) / "notify_env.json"
        cmd_str = (
            f"{shlex.quote(sys.executable)} -c "
            + shlex.quote(
                f"import json, os, pathlib; pathlib.Path({str(out_marker)!r}).write_text("
                "json.dumps({'ev': os.environ.get('AGY_PDD_EVENT'), 'tid': os.environ.get('AGY_PDD_TASK_ID'), "
                "'st': os.environ.get('AGY_PDD_STATUS')}))"
            )
        )
        disp_cmd = obs_mod.NotificationDispatcher(notify_cmd=cmd_str, notify_events=["workflow_end"])
        assert disp_cmd.enabled
        skipped = disp_cmd.dispatch("plan_done", "Plan", "Done", task_id=tid, status="PLAN")
        assert not skipped["sent"]
        sent = disp_cmd.dispatch("workflow_end", "Done", "All green", task_id=tid, status="COMPLETED")
        assert sent["sent"] is True
        marker_data = json.loads(out_marker.read_text(encoding="utf-8"))
        assert marker_data == {"ev": "workflow_end", "tid": tid, "st": "COMPLETED"}

        # 2) Layer 1: ObservabilityRecorder writes events.jsonl, live-status.json, and survives .handoff/ cleanup via runs.jsonl
        rec = obs_mod.ObservabilityRecorder(
            task_id=tid,
            task_dir=tdir,
            workspace_root=ws,
            tier="M",
            profile="balanced",
            telemetry_dir=tel_dir,
            dispatcher=disp_cmd,
        )
        rec.record_phase("0. Pre-Flight")
        rec.emit("gate_result", round_num=1, data={"passed": False, "failures": 1, "token": "should-redact"})
        rec.emit("surgeon_escalated", round_num=1, data={"model": "Gemini Neon (High)"})
        rec.emit("review_verdict", round_num=1, data={"verdict": "APPROVED", "p0": 0, "p1": 0, "p2": 0})
        assert rec.events_path.is_file()
        assert rec.live_status_path.is_file()
        live = json.loads(rec.live_status_path.read_text(encoding="utf-8"))
        assert live["gate_fails"] == 1 and live["surgeon_calls"] == 1 and live["last_event"] == "review_verdict"
        evs_on_disk = obs_mod.read_events_jsonl(rec.events_path)
        assert evs_on_disk[1]["data"]["token"] == "***REDACTED***"

        # Verify global live registry discovers active run WITHOUT workspace_path/task_id (sidebar global entrypoint)
        global_panel = mcp_mod.tool_open_observability_panel({"telemetry_dir": str(tel_dir)})
        assert global_panel["ok"] is True
        assert global_panel["task_id"] == tid
        assert len(global_panel["active_runs"]) == 1
        assert global_panel["events_count"] == 4

        fake_state = {
            "task_id": tid,
            "title": "Observability Test Task",
            "tier": "M",
            "profile": "balanced",
            "status": "APPROVED",
            "round": 1,
            "sessions": {
                "planner_session_id": "11111111-aaaa-bbbb-cccc-000000000001",
                "implementer_session_ids": ["22222222-aaaa-bbbb-cccc-000000000002"],
                "reviewer_session_ids": ["33333333-aaaa-bbbb-cccc-000000000003"],
            },
            "metrics": {
                "total_duration_seconds": 42.5,
                "work_reboots": 1,
                "review_reboots": 0,
                "calls": 18,
                "eff_in": 120000,
                "cold_start_in": 15000,
                "workflow_total": {"new_input_tokens": 30000, "cache_read_tokens": 900000, "output_tokens": 4500},
                "change_summary": {"branch": "feat/observability", "changed_file_count": 3},
                "by_model": {
                    "Gemini Helium (High)": {"new_input_tokens": 20000, "cache_read_tokens": 850000, "output_tokens": 3000, "eff_in": 105000},
                    "Gemini Neon (High)": {"new_input_tokens": 10000, "cache_read_tokens": 50000, "output_tokens": 1500, "eff_in": 15000},
                },
            },
        }
        archived = rec.archive_run(
            state=fake_state,
            closeout_result={"status": "COMPLETED", "commit_sha": "abc1234", "push_status": "PUSHED", "cleaned": True},
            final_review={"verdict": "APPROVED", "p0_count": 0, "p1_count": 0, "p2_count": 0},
            review_mode="single-session-two-turn",
        )
        assert archived is not None and archived["cache_hit_rate"] == 96.8

        # Simulate Phase 6 cleanup deleting .handoff/<task-id>/
        shutil.rmtree(tdir)
        assert not tdir.exists()

        # 3) Layer 3: MCP read-only observability tools, MCP App resources/entrypoints & settings.json persistence
        tool_names = {t["name"] for t in mcp_mod.TOOLS}
        assert "open_observability_panel" in tool_names
        assert "save_observability_settings" in tool_names
        assert "test_observability_notification" in tool_names
        assert "get_workflow_observability" in tool_names
        assert "render_observability_dashboard" in tool_names

        panel_tool = next(t for t in mcp_mod.TOOLS if t["name"] == "open_observability_panel")
        assert panel_tool["_meta"]["ui"]["resourceUri"] == "ui://agy-pdd/observability.html"
        ep_types = {ep["type"] for ep in panel_tool["_meta"]["com.google.antigravity/ui"]["entrypoints"]}
        assert ep_types == {"aux_pane", "global"}
        app_asset = PLUGIN_ROOT / "assets" / "observability-app.html"
        assert app_asset.is_file() and app_asset.stat().st_size > 10000
        app_html = mcp_mod._load_observability_app_html()
        assert "AGY PDD 观测与设置" in app_html

        save_res = mcp_mod.tool_save_observability_settings({
            "telemetry_dir": str(tel_dir),
            "notify_macos": True,
            "notify_webhook_url": "https://example.invalid/hook",
            "notify_events": ["workflow_end", "gate_fail"],
        })
        assert save_res["ok"] is True
        reloaded_cfg = obs_mod.load_settings(tel_dir)
        assert reloaded_cfg["notify_macos"] is True
        assert reloaded_cfg["notify_webhook_url"] == "https://example.invalid/hook"
        assert set(reloaded_cfg["notify_events"]) == {"workflow_end", "gate_fail"}

        panel_res = mcp_mod.tool_open_observability_panel({
            "workspace_path": str(ws),
            "task_id": tid,
            "telemetry_dir": str(tel_dir),
        })
        assert panel_res["ok"] is True
        assert panel_res["settings"]["notify_macos"] is True

        obs_res = mcp_mod.tool_get_workflow_observability({
            "workspace_path": str(ws),
            "task_id": tid,
            "telemetry_dir": str(tel_dir),
        })
        assert obs_res["ok"] is True
        assert obs_res["events_count"] == 4
        assert obs_res["ledger_summary"]["total_runs"] == 1
        assert obs_res["ledger_summary"]["overall_cache_hit_rate"] == 96.8
        uris = {s["uri"] for s in obs_res["session_links"]}
        assert "conversation://11111111-aaaa-bbbb-cccc-000000000001" in uris
        assert "conversation://22222222-aaaa-bbbb-cccc-000000000002" in uris
        assert "conversation://33333333-aaaa-bbbb-cccc-000000000003" in uris

        dash_path = Path(tmpdir) / "custom-dashboard.html"
        dash_res = mcp_mod.tool_render_observability_dashboard({
            "workspace_path": str(ws),
            "task_id": tid,
            "telemetry_dir": str(tel_dir),
            "output_path": str(dash_path),
        })
        assert dash_res["ok"] is True
        assert dash_path.is_file()
        html_text = dash_path.read_text(encoding="utf-8")
        assert "AGY PDD Observability" in html_text
        assert "conversation://22222222-aaaa-bbbb-cccc-000000000002" in html_text
        assert "Gemini Helium (High)" in html_text
        assert "abc1234" in html_text


if __name__ == "__main__":
    main()
