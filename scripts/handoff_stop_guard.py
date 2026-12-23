#!/usr/bin/env python3
"""Antigravity Stop lifecycle hook enforcing the blocking review gate (v2.1.4).

Reads camelCase JSON event context on stdin and writes JSON to stdout (exit 0).
Prevents premature completion when the active workflow in `<cwd>/.handoff/.active-workflow.json`
is in `CHANGES_REQUESTED`, `FIXING`, `REVIEWING` (or legacy `P0_REJECTED`) status with unresolved blocking issues
(P0+P1 by default, or P0-only if configured). Dynamically reads tier & model routing from state.json.
Passes through (`{}`) while a live dynamic workflow engine (`engine_active=True` with alive `engine_pid`)
is actively orchestrating subagents. P2 issues never block completion. Fails open (`{}`) for all other sessions.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> None:
    try:
        raw = sys.stdin.read().strip()
        event = json.loads(raw) if raw else {}
    except Exception:
        sys.stdout.write("{}\n")
        return

    cwd_str = event.get("cwd") or ""
    if not cwd_str:
        sys.stdout.write("{}\n")
        return

    ptr_path = Path(cwd_str) / ".handoff" / ".active-workflow.json"
    if not ptr_path.exists():
        sys.stdout.write("{}\n")
        return

    try:
        ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
        raw_state_path = str(ptr.get("state_path") or "").strip()
        if raw_state_path:
            state_path = Path(raw_state_path)
            if not state_path.is_absolute():
                state_path = Path(cwd_str) / state_path
        else:
            tid = str(ptr.get("task_id") or "").strip()
            if not tid:
                sys.stdout.write("{}\n")
                return
            state_path = Path(cwd_str) / ".handoff" / tid / "state.json"
        if not state_path.exists():
            sys.stdout.write("{}\n")
            return
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        sys.stdout.write("{}\n")
        return

    if state.get("engine_active") is True:
        engine_pid = state.get("engine_pid")
        if isinstance(engine_pid, int) and not isinstance(engine_pid, bool) and engine_pid > 0:
            try:
                os.kill(engine_pid, 0)
                sys.stdout.write("{}\n")
                return
            except PermissionError:
                sys.stdout.write("{}\n")
                return
            except ProcessLookupError:
                # Stale flag left behind by a crashed engine process; fall through to gate check.
                pass
            except OSError:
                pass
        elif engine_pid is None or not isinstance(engine_pid, int) or isinstance(engine_pid, bool):
            # Tolerant pass-through when engine_pid is absent or non-integer.
            sys.stdout.write("{}\n")
            return

    status = state.get("status")
    round_num = int(state.get("round") or 1)
    max_rounds = int(state.get("max_rounds") or 3)
    tier = state.get("tier") or "M"
    blocking_policy = str(state.get("blocking_policy") or "P0+P1").upper()

    display_models = state.get("model_display_names") or {}
    raw_models = state.get("models") or {}
    impl_model = display_models.get("implementer") or raw_models.get("implementer") or "Gemini Helium (High)"
    rev_model = display_models.get("reviewer") or raw_models.get("reviewer") or "Gemini Neon (High)"

    last_review = state.get("last_review") or {}
    p0_issues = last_review.get("p0_issues") or []
    p1_issues = last_review.get("p1_issues") or []
    blocking_issues = list(p0_issues) if blocking_policy == "P0" else [*p0_issues, *p1_issues]

    if status in ("CHANGES_REQUESTED", "FIXING", "REVIEWING", "P0_P1_REJECTED", "P0_REJECTED") and round_num <= max_rounds and len(blocking_issues) > 0:
        task_id = state.get("task_id", "unknown")
        review_path = last_review.get("review_path", "")
        summary = "; ".join(str(item) for item in blocking_issues[:5])
        scope_text = f"P0: {len(p0_issues)}" if blocking_policy == "P0" else f"P0: {len(p0_issues)}，P1: {len(p1_issues)}"
        reason = (
            f"工作流 `{task_id}`（Tier {tier}，门禁 {blocking_policy}）存在未解决的必修复评审问题"
            f"（{scope_text}，见 `{review_path}`：{summary}）。"
            f"请将问题回退至 Work Agent（{impl_model}）实施会话进行第 {round_num} 轮修复，"
            f"通过本地确定性门禁后交由独立评审员（{rev_model}）复审，直至阻断项清零或达到最大轮次（{max_rounds}）。"
        )
        sys.stdout.write(json.dumps({"decision": "continue", "reason": reason}, ensure_ascii=False) + "\n")
        return

    sys.stdout.write("{}\n")


if __name__ == "__main__":
    main()
