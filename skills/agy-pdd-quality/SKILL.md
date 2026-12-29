---
name: agy-pdd-quality
description: >-
  AGY PDD 极致质量档（profile=quality）快捷入口：显式锁定 quality 档位执行全自动研发闭环
  （完整 Scout、Plan Critic 挑刺与固定双独立并行评审）。仅在用户运行 /agy-pdd-quality
  或明确要求走 quality 档全自动闭环时使用。
---

# AGY PDD 极致质量档快捷入口（`/agy-pdd-quality` → `profile="quality"`）

本指令等价于显式指定 `profile="quality"` 的 `/agy-pdd` 全自动研发闭环，适用于核心架构重构、并发/安全/资金链路等高危或高标准研发任务（开启更充裕规划预算、完整单测 Diff 原文审阅、高规格 P2 复审；Tier L 启用并行 Scout + `Neon High` Plan Critic 挑刺与固定 `Neon High` 双独立并行评审）。

## 档位锁定契约（必须遵守）

- **固定传参**：无论从头规划、B2 一键直传 `plan_content`，还是续跑已有活跃任务，调用 `run_workflow`（或兼容通道的 `init_workflow`）时**必须显式传入 `"profile": "quality"`**（不得回退为 `"balanced"`；除非用户在本次输入中又明确覆盖了其他 `profile=...`）。
- **严禁绕过闭环直改代码**：触发本指令即要求走完整闭环，**严禁**主会话直接用 `write_file`/`edit_file`/`apply_edits` 替代 `run_workflow` 实施；遇「先评审/评估，没问题就实施验证」类复合指令，评估通过后必须按下方 B2 直接传 `plan_content` 调 `run_workflow`，或直接调 `run_workflow` 从头启动。
- **零额外回合直达**：常规通道 A 启动直接按本指引调用 `run_workflow`，**无需提前读取** `../agy-pdd/SKILL.md`；仅在需要查阅全量高级参数或通道 B/C 时才按需读取 [workflow-reference.md](../agy-pdd/references/workflow-reference.md)（主入口见 [skills/agy-pdd/SKILL.md](../agy-pdd/SKILL.md)）。

## 快速执行步骤

### 1. 判断起点（禁止提前大范围读源码或通读 `agent-rules/`）

- **裸输入 `/agy-pdd-quality`（未附带新需求文本）**：
  1. 若当前对话刚生成或确认了执行计划，按下方「已有计划 B2」落盘并启动（自动跳过 Phase 1）；
  2. 否则调用 `get_workflow_state(include_docs=False)` 检查活跃未完结任务：若存在且已有 `01-plan-handoff.md`，直接传 `Args = {"profile": "quality", "use_slim_agents": <True|False>}`（引擎自动匹配并覆盖 `profile="quality"`、跳过 Phase 1）；
  3. 两者均无时，再询问用户具体需求。
- **带新需求文本**：
  - 外部文档/链接仅提取原始需求摘要，直接交给通道 A；
  - 若**同时满足** B2 三条硬判定（① 主会话已读核心目标文件并定位根因与方案；② 预计改动文件 `≤ 10` 个；③ 无需全仓未知探索），走 B2 **一步直达**：直接调通道 A `run_workflow`，传 `plan_content`（必含 `AC-1, AC-2...`）、`planned_files`、`fast_verify_commands`/`full_verify_commands`（可选 `target_ranges`）与 `"profile": "quality"`，无需先调 `init_workflow` / `save_plan_handoff`。
  - 否则直接从头启动通道 A。

### 2. 启动通道 A（`run_workflow`）

执行本插件脚本 `scripts/agy_pdd_workflow.py`（位于当前 `SKILL.md` 向上两级目录的 `scripts/agy_pdd_workflow.py`）：

- **从头规划**：
  `Args = {"requirement": "<用户需求>", "tier": "auto", "profile": "quality", "max_rounds": 3, "use_slim_agents": <True|False>}`
- **B2 一键直达（已有对话计划）**：
  `Args = {"requirement": "<摘要>", "plan_content": "<含 AC-1, AC-2...>", "planned_files": [...], "fast_verify_commands": [...], "profile": "quality", "max_rounds": 3, "use_slim_agents": <True|False>}`
- **已有计划 / 活跃任务续跑**：
  `Args = {"task_id": "<task-id>", "skip_plan": True, "profile": "quality", "max_rounds": 3, "use_slim_agents": <True|False>}`
- **已有代码直接送审**：
  `Args = {"task_id": "<task-id>", "skip_impl": True, "profile": "quality", "max_rounds": 3, "use_slim_agents": <True|False>}`
- **`use_slim_agents` 显式判定（必须传布尔值，勿省略）**：
  - **传 `True`**：纯本地代码读/写与命令行测试闭环，且外部上下文已整理至 `requirement` 或计划。命中某条个人全局规则时，将 1–2 句规则摘要传入 `Args["extra_constraints"]`。
  - **传 `False`**：子 Agent 执行途中仍需主动调用 MCP（如 Doris/Apollo/GitLab/知识图谱）、联网检索、浏览器、外部 Skill，或依赖完整个人规则生态。

### 3. 完成汇报纪律

- `Local Gate PASS` 且 `closeout_status` 为 `COMPLETED` 或 `AWAITING_P2_DECISION` 时，直接基于 `FINAL_SUMMARY` / `CLOSEOUT_RESULT` / 评审报告汇总（任务 ID、`Tier/Profile`、分支与变更概览、评审模式、最终状态与轮次、双轴结论、Phase 6 收尾结果），**禁止重复执行 `git status` / `git diff` / `git log` 或重跑已通过测试**（启动时存在 `initial_dirty_files` 或出现 `PUSH_FAILED` / `COMMIT_FAILED` / `BLOCKED_SECRET_FILE` 例外）。
- 若处于 `AWAITING_P2_DECISION`，编号列出待决 P2 并提供修复全部（`p2_fix_all=True`）、修复指定（`p2_fix_items=[...]`）或跳过直接收尾（`closeout_only=True`）三选一。
