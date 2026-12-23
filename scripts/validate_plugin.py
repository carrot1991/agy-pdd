#!/usr/bin/env python3
"""Local validator and comprehensive E2E test suite for the agy-pdd (反重力拼多多) Antigravity plugin (v2.0.3).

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

import ast
import asyncio
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parent.parent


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
            fm = parse_frontmatter(rule_md)
            if fm.get("trigger") == "glob" and not fm.get("globs"):
                errors.append(f"Rule {rule_md.name} uses trigger: glob without globs string")

    agents_dir = PLUGIN_ROOT / "agents"
    if agents_dir.exists():
        for agent_md in agents_dir.glob("*.md"):
            fm = parse_frontmatter(agent_md)
            if not fm.get("name") or not fm.get("description"):
                errors.append(f"Agent {agent_md.name} missing name or description")
            if fm.get("model") and fm["model"] not in ("inherit", "flash_lite", "flash", "pro"):
                errors.append(f"Agent {agent_md.name} has invalid model tier: {fm['model']!r}")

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
            "_resolve_workflow_model_tier",
            "_read_agent_tokens",
            "_collect_build_env_hint",
            "_is_test_path",
            "skip_plan",
        ):
            if required_token not in wf_src:
                errors.append(f"agy_pdd_workflow.py missing required v2 component: {required_token}")
        if "Review Gatekeeper R" in wf_src:
            errors.append("agy_pdd_workflow.py must NOT spawn an LLM Review Gatekeeper")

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

        init_resp = rpc(1, "initialize", {})
        assert init_resp["result"]["serverInfo"]["version"] == "2.0.3"

        # 1. Init workflow with auto tier detection (M tier balanced) + git baseline + standards discovery
        wf = call_tool(2, "init_workflow", {"workspace_path": tmpdir, "requirement": "Add greeting formatting helper", "max_rounds": 3})
        assert wf["ok"] is True
        assert wf["tier"] == "M"
        assert wf["standards_files"] == ["AGENTS.md"]
        assert "pre_dirty.txt" in wf["git_baseline"]["initial_dirty_files"]
        assert wf["state"]["models"]["planner"] == "gemini-4-neon-medium"
        assert wf["state"]["models"]["implementer"] == "gemini-helium-high"
        assert wf["state"]["models"]["reviewer"] == "gemini-4-neon-high"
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
        assert "--model" in cli_cmd_plan and "gemini-4-neon-medium" in cli_cmd_plan and "--mode=plan" in cli_cmd_plan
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

        proc.terminate()
        proc.wait(timeout=5)


def _exec_workflow(wf_args: dict, ws: Path, fake_agent_cls, fake_tokens_used=None) -> tuple[list[str], list[str]]:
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
    asyncio.run(ns["_run_wf"]())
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

        _, logs = _exec_workflow({"skip_plan": True, "max_rounds": 3}, ws, FakeAgent)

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
        _, logs = _exec_workflow({"skip_plan": True, "cache_ttl_seconds": 0, "run_local_gate": False}, ws, FakeAgent)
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
            {"requirement": "核心安全鉴权架构重构", "tier": "L", "profile": "balanced", "max_rounds": 3},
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
        _, logs = _exec_workflow({"run_local_gate": False}, ws, FakeAgent)
        assert not any("Planner" in r for r in roles), f"Planner should be auto-skipped on bare invocation: {roles}"
        assert any("[Plan Reused]" in l for l in logs)
        assert any("verdict=APPROVED" in l for l in logs)

        # 2. Now that state.json is APPROVED, bare Args={} must NOT auto-reuse finished workflow!
        failed_as_expected = False
        try:
            _exec_workflow({"run_local_gate": False}, ws, FakeAgent)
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
                {"skip_plan": True, "cache_ttl_seconds": 240, "context_watermark_tokens": 100_000, "run_local_gate": False},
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
            {"requirement": long_req, "tier": "auto", "inline_diff_max_bytes": 1200, "run_local_gate": True},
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
            {"task_id": tid, "skip_plan": True, "local_gate_timeout_seconds": 1, "run_local_gate": True},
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
            {"task_id": tid, "skip_plan": True, "local_gate_timeout_seconds": 1, "run_local_gate": True},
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
                    axis = "standards" if "评审任务指令（Standards 轴" in prompt else "spec"
                    return {"axis": axis, "passed": True, "p0_issues": [], "p1_issues": [], "p2_issues": [], "markdown_report": "ok", "summary": "ok"}

                return _turn()

        _, logs = _exec_workflow({"task_id": tid, "skip_impl": True, "run_local_gate": True}, ws, ResumeAgent)
        assert not any("Work Agent" in r or "Planner" in r for r in spawned), f"skip_impl=True should not spawn Planner/Work Agent: {spawned}"
        assert any("[Impl Skipped]" in l for l in logs)
        assert any("[Local Gate R1] PASS" in l for l in logs)
        assert any("verdict=APPROVED" in l for l in logs)


def main() -> None:
    errors = validate_structure()
    if errors:
        print("VALIDATION FAILED:")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)
    print("1. Plugin structure, manifest & v2 invariants: PASS")

    run_mcp_and_hook_tests()
    print("2. MCP state-machine, real-git baseline, union-merge, docs_filter & Stop hook E2E: PASS")

    run_workflow_m_tier_cache_tests()
    print("3. Workflow E2E (M-tier local gate intercept + single-session warm cache + axis skip): PASS")

    run_workflow_ttl_and_watermark_tests()
    print("4. Workflow E2E (TTL expiry -> Checkpoint Clean Reboot): PASS")

    run_workflow_l_tier_full_tests()
    print("5. Workflow E2E (L-tier Scouts -> Critic -> Parallel Groups -> Identical-Prefix Dual Review -> Surgeon): PASS")

    run_workflow_bare_auto_skip_plan_tests()
    print("6. Workflow E2E (Bare Args={} auto-skip unfinished plan & reject reusing APPROVED): PASS")

    run_workflow_measured_watermark_tests()
    print("7. Workflow E2E (tokens_used() real watermark -> Checkpoint Clean Reboot >=100k & warm reuse <100k): PASS")

    run_workflow_p1_p2_regression_tests()
    print("8. Workflow E2E (P1/P2: prod-first diff inlining, long-PRD Tier M, env probe, gate dedup, sessions/metrics): PASS")

    run_workflow_v203_resilience_tests()
    print("9. Workflow E2E (v2.0.3: true self model routing, gate timeout self-heal, anti-deadlock & skip_impl resume): PASS")


if __name__ == "__main__":
    main()
