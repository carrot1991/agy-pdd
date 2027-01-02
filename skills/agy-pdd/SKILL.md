---
name: agy-pdd
description: >-
  AGY PDD（反重力拼多多 · 快/好/省）: Orchestrate the cache-first, tier-routed (S/M/L),
  context-budgeted Plan -> Work Agent Implement -> 0-Token Local Quality Gate -> Independent
  Dual-Axis Code Review (0-Token Python Gatekeeper, TTL/watermark cache reuse, R2+ incremental
  re-review) & P0/P1 Fix Loop workflow. Use when the user runs /agy-pdd or asks to automate
  planning, implementation, independent dual-axis review, and P0/P1-gated fix loops.
---

# AGY PDD（反重力拼多多 · 快/好/省）自动化研发闭环工作流（v2.3.1）

当用户触发 `/agy-pdd <需求描述>` 时，按「**省（分级路由 + 前缀缓存 + 水位熔断）> 好（规范前置 + 0-Token 本地门禁 + 独立双轴评审）> 快（0-Token Gatekeeper + 分层 Diff + 增量复审）**」执行全自动研发闭环。

## 档位与分级速览

工作流支持 `tier`（`auto` | `S` 轻量 | `M` 标准默认 | `L` 复杂/高危）与 `profile`（默认 `balanced`），亦可通过快捷入口直接锁定档位：

| `profile` / 快捷入口 | 定位与核心策略 |
|---|---|
| `balanced`（`/agy-pdd` 默认） | 均衡主力：自动 Tier 路由、本地并行门禁、动态单/双会话独立双轴评审、默认 `max_rounds=3` |
| `economy`（`/agy-pdd-economy`） | 省额平衡：激进模型降档 + Phase 6 `0-token-template` 兜底，保留独立双轴评审 |
| `lean`（`/agy-pdd-lean`） | 极省主力：单桶锁模、S/M 单会话 `Plan-Then-Act`、AST+全量测试门禁直通、高危自动熔断升级、`max_rounds=2` |
| `quality`（`/agy-pdd-quality`） | 极致质量：完整单测原文审阅与更充裕规划预算；Tier L 开启并行 Scout + `Neon High` Plan Critic 挑刺与固定 `Neon High` 双独立并行评审 |

> **按需参考（常规通道 A 启动无需提前读取）**：仅当需要查阅完整 Tier×Phase 模型路由表、缓存/TTL/水位与跨会话前缀缓存细节、35+ 底层调优参数、并发脏仓重叠守卫内部机制、或走通道 B（`invoke_subagent`/`run_cli_stage`）/ 通道 C（人工分标签页）时，再读取 [references/workflow-reference.md](./references/workflow-reference.md)（文档模板见 [references/handoff-templates.md](./references/handoff-templates.md)）。

---

## 执行步骤

> **铁律（严禁绕过编排闭环）**：用户通过 `/agy-pdd`（或 `/agy-pdd-*`）发起任务即要求走完整闭环（锁模实施 + 本地门禁 + 独立双轴评审 + 自动收尾），**严禁**主会话直接用 `write_file`/`edit_file`/`apply_edits` 替代 `run_workflow` 实施。遇「先评审/评估，没问题就实施验证」类复合指令时：主会话仅做轻量评估（不合理则中止回复）；**判定可实施后立即停止在主会话改文件**——满足下方 B2 条件则按 B2 一步直传 `plan_content` 调 `run_workflow`，否则直接调 `run_workflow` 从头启动。

### 0. 判断起点（支持裸输入 `/agy-pdd` 自动跳过规划）

- **起点 0（用户仅输入 `/agy-pdd`，未附带新需求文本）**——按优先级自动判定：
  1. **当前对话已有执行计划**（如刚生成的 `/plan` 输出或用户确认方案）：直接按下方「情况 B2」一步直传 `plan_content` 启动（**自动跳过 Phase 1**，勿再追问需求）。
  2. **仓库存在活跃未完结任务**：调用 `get_workflow_state(include_docs=False)`（或读 `.handoff/.active-workflow.json`）；若存在 `status != "APPROVED"` 且已有 `01-plan-handoff.md` 的任务，直接以 `Args = {}`（或显式传 `task_id` 与 `skip_plan=True`）启动通道 A。
  3. **两者均无**：向用户询问具体开发需求，进入起点 A。
- **起点 A（带新需求文本，无既有计划）**：
  - **避免双倍调研与主控 Pre-Flight 禁预读纪律（L4）**：若需求来自外部文档/链接（如 Confluence/Figma），主会话**仅提取原始需求文本**，不要大范围读源码；当用户指定 WBS/需求文档路径启动新任务时，主会话**仅按有界行范围读取该任务条目本身**，**严禁**在主会话预读关联 `spec-*.md` 全文或原参考业务源码（如 Java/Go 源文件），直接将相关文档绝对路径与条目摘要传入 `requirement`，把代码探索完全留给低底噪子 Agent。Phase 0 自动完成 `state.json` 初始化、`git_baseline` 与并发脏仓重叠保护、规范安全展开与构建环境探测，主会话**勿自读工作流脚本，勿提前大范围通读 `agent-rules/`**。明确为标准改动时可直接指定 `tier="M"`。
  - **B2 复用硬判定清单（同时满足以下 3 条时必须优先走情况 B2，跳过冷启 Planner）**：
    1. 主会话已读核心目标文件并定位根因与方案；
    2. 预计改动文件 `≤ 10` 个；
    3. 无需大规模全仓未知探索。
  - **`> 150k` 高水位提醒与 B2 止损纪律**：若主会话上下文已 `> 150k`：
    - **命中 B2 复用时**：至多允许 **≤ 1 轮** 极简补读后立即按 B2 落盘 `01-plan-handoff.md`（正文务必一次写齐 `AC-1, AC-2...` 编号验收标准，避免契约打回白烧整轮）；若仍需 `> 1 轮` 源码调研，禁止在高水位父会话空转，应提示先 `/compact` 或仅传紧凑事实摘要交给独立 Planner。
    - **未命中 B2、需从头规划时**：提示在合适时机执行 `/compact` 或仅向 `requirement` 传紧凑事实摘要。
- **起点 B（已有执行计划，跳过规划直达实施 + 门禁 + 评审闭环）**：
  - **情况 B1（已有 `.handoff/<task-id>/01-plan-handoff.md`）**：直接传 `Args = {}`（自动匹配活跃未完结任务）或 `Args = {"task_id": "<task-id>", "skip_plan": True, "max_rounds": 3, "use_slim_agents": <True|False>}` 启动通道 A。
  - **情况 B2（对话已有计划、满足 B2 三条硬判定或外部 Markdown 计划）**：直接 **1 步调用 `run_workflow`** 传 `plan_content`（免主会话调 `init_workflow` + `save_plan_handoff`；Phase 0 0-Token 完成基线采集、契约校验与 `01-plan-handoff.md` 落盘）：
    `Args = {"requirement": "<摘要>", "plan_content": "<必含 AC-1, AC-2...>", "planned_files": [...], "fast_verify_commands": [...], "full_verify_commands": [...], "target_ranges": [...], "tier": "auto", "profile": "balanced", "max_rounds": 3, "use_slim_agents": <True|False>}`（新建文件标 `new:`，校验命令可执行无占位符）。

### 1. 启动执行通道

#### 通道 A（推荐，全自动闭环）：通过 `run_workflow` 执行 `scripts/agy_pdd_workflow.py`（位于当前 `SKILL.md` 向上两级目录的 `../../scripts/agy_pdd_workflow.py`，切勿在 `skills/agy-pdd/` 下查找）

常用启动模式（按场景择一；详细参数见 [references/workflow-reference.md](./references/workflow-reference.md)）：
- **从头规划**：`Args = {"requirement": "<用户需求>", "tier": "auto", "profile": "balanced", "max_rounds": 3, "use_slim_agents": <True|False>}`
- **B2 一键直达**：按上方情况 B2 直接传 `plan_content` 等字段
- **已有计划续跑**：`Args = {"task_id": "<task-id>", "skip_plan": True, "max_rounds": 3, "use_slim_agents": <True|False>}`
- **已有代码直接送审**（跳过规划与首轮实施）：`Args = {"task_id": "<task-id>", "skip_impl": True, "max_rounds": 3, "use_slim_agents": <True|False>}`
- **P2 顺手修复续跑**（针对 `AWAITING_P2_DECISION` 活跃任务）：`{"task_id": "<task-id>", "p2_fix_all": True}` 或 `{"task_id": "<task-id>", "p2_fix_items": [1, "P2-3"]}`（支持 1-based 序号、`P2-N`、精确/子串文本）
- **跳过 P2 一键极省收尾**（要求状态已 `APPROVED`）：`{"task_id": "<task-id>", "closeout_only": True}`

核心开关与 **`use_slim_agents` 显式判定清单**：
- **常用顶层参数**：`workspace_root`（可选跨仓路径，优先于 `Cwd` 与 `WORKSPACES[0]`）；`tier` / `profile` / `blocking_policy`（`"P0+P1"` 默认或 `"P0"`）/ `max_rounds`（`lean` 档建议省略以保留默认 `2`）；`auto_fix_p2_max_items`（`balanced` 默认 `4` 且 `auto_fix_p2_localized_only=True`，仅对局部小批量 P2 自动执行 1 轮热缓存修复与增量复审后直通收尾，非局部/含高危词或超阈值暂停；`quality`/`economy`/`lean` 默认 `0` 关闭；显式传 `0` 强制关闭）；`same_session_plan_mode`（默认 `"same_model"`，Tier M `balanced` 未触发高危升级且无 Scout/Critic 时复用同会话执行 Plan-Then-Act，经 0-Token 只读门禁 Fail-Closed 校验；传 `"off"` 强制独立 Planner 会话）；`auto_commit` / `auto_push` / `auto_cleanup`（默认 `True`）；`commit_mode`（`"auto"` / `"llm"` / `"template"`）。
- **`use_slim_agents` 主 Agent 零调研判定清单（最高优先级；新任务启动 `run_workflow` 必须显式传布尔值 `True`/`False`，勿省略或依赖 `"auto"`）**：
  - **传 `True`（纯本地代码闭环，含 `balanced` 下大多数纯代码任务）**：需求只在当前仓库读/写代码与跑命令测试；若涉及外部文档（Confluence/Figma/日志等），已由主会话先提取完摘要写入 `requirement` 或 `plan_content`。
  - **传 `False`（需完整工具/规则生态）**：子 Agent 执行途中仍需主动调用 MCP（如 Doris/Apollo/GitLab/知识图谱）、联网检索（`search_web`）、浏览器或外部 Skill，或强依赖未写入仓库 `AGENTS.md` 的个人全局规则。
  - **全局规则补齐（`extra_constraints`）**：判定走 `use_slim_agents=True` 但当前任务命中某条个人全局规则（如「本次改了对外 API 模块，最后需执行 Maven deploy」）时，将该 1–2 句规则摘要传入 `Args["extra_constraints"]`（或并入 `requirement`），自动透传全部极简子 Agent 并持久化供续跑继承。
  - **兜底与外壳边界**：未传/`"auto"` 时续跑优先继承 `state["context_policy"]["use_slim_agents"]`，新任务按 `profile` 兜底（`lean`/`economy` → `True`，`balanced`/`quality` → `False`）；环境未注册极简 Agent 时自动 0-Token 回退 `self`（`fallback_self`）。仅 CLI 自动化/评测挂载 `--agent pdd-lean-launcher` 极简外壳时内部无法回退 `self`，故该外壳仅用于 `use_slim_agents=True` 场景。

#### 通道 B / 通道 C（低频兼容分支）
仅当 `run_workflow` 不可用（需走原生 `invoke_subagent` / `run_cli_stage`）或用户明确要求人工分标签页（`/plan-handoff` → `/impl-handoff` → `/review-handoff` + MCP `finalize_workflow`/`cleanup_workflow`）时，再按需读取 [references/workflow-reference.md](./references/workflow-reference.md)。

---

## Phase 6 自动收尾规则与最终汇报纪律

- **常规评审 `P0=0 && P1=0 && P2=0`**：自动触发 Phase 6（优先 0-Token 复用 `suggested_commit`，缺失按档位回退 `0-token-template` 或 1-shot `Helium Low` → 密钥守卫 & `git_baseline` 隔离提交 → 自动 `git push [-u]` → 仅 commit 成功后清理 `.handoff/<task-id>/`）。
- **常规评审 `P0=0 && P1=0 && P2>0`**：`balanced` 档默认启用 `auto_fix_p2_max_items=4` + `auto_fix_p2_localized_only=True`——若全部 P2 均属局部单点修改（精确行号、跨度 `<=30` 行、文件 `<=4`、生产文件 `<=3` 且无重构/并发高危关键词），则在当前运行内自动执行 1 轮热缓存 P2 修复与增量复审（并行双评后支持热复用 `standards_reviewer`），通过后直通 Phase 6 收尾；非局部 P2、超阈值、`quality`/`economy`/`lean` 档默认或显式传 `auto_fix_p2_max_items=0` 时**暂停收尾**，保留 `.handoff/<task-id>/` 与 `.active-workflow.json`（状态 `AWAITING_P2_DECISION`），向用户展示编号 P2 清单（`P2-1`、`P2-2`...）并提供三选一：① 修复全部（`p2_fix_all=True`）、② 修复指定（`p2_fix_items=[...]`）、③ 跳过直接收尾（`closeout_only=True`）。
- **最终汇总汇报（严禁重复执行冗余 shell 校验或串行单命令巡检）**：
  - 当 `Local Gate PASS` 且 `closeout_status` 为 `AWAITING_P2_DECISION` 或 `COMPLETED` 时，主会话应直接基于 `FINAL_SUMMARY` / `CLOSEOUT_RESULT` / 评审报告汇总汇报，**禁止再重复执行 `git status` / `git diff` / `git log` 或重跑已通过测试命令，亦禁止无故串行发出多条单命令巡检**（仅在以下情形例外：① `PUSH_FAILED` / `COMMIT_FAILED` / `BLOCKED_SECRET_FILE` / `BLOCKED_CONCURRENT_CONFLICT`；② 本次启动时工作区非干净 / 存在 `initial_dirty_files`，须先执行轻量 `git status --short` 核对重叠与遗留改动；③ 用户明确要求演示）。
  - 汇报必含：
    - 任务 ID、Tier/Profile、分支与变更文件概览（`branch` / `changed_files`）、评审模式、最终状态（`APPROVED` / `ESCALATED`）、总轮次与重启次数；
    - 双轴最终结论（Standards 轴 / Spec 轴 P0 与 P1 数量）；
    - Phase 6 收尾结果（`closeout_status`、`commit_sha`、`push_status`、`cleaned`；若 `PUSH_FAILED` 明确标注「已提交未推送」及错误详情；若 `COMMIT_FAILED`/`BLOCKED_SECRET_FILE` 提示现场已保留；若 `BLOCKED_CONCURRENT_CONFLICT` 明确列出 `conflict_files`、`sibling_tasks`、`externally_modified_files` 并提示已保留 `.handoff/` 现场等待人工消解；若存在 `sibling_excluded_files`/`external_excluded_files` 简述已隔离文件）；
    - 若尚存待决 P2 建议，逐条编号列出等待用户决策。
