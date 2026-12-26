---
name: plan-handoff
description: >-
  Stage 1 of AGY PDD (v2): run tiered read-only /plan discovery with repo standards
  upfront and deterministic plan contract validation, persisting 01-plan-handoff.md.
---

# Stage 1: 分级只读规划并输出 Plan Handoff（v2）

1. **严禁修改业务代码**：本阶段仅执行只读探索（搜索、读文件、检查 git 状态与现有测试）。
2. 调用 MCP 工具 `init_workflow` 初始化任务（支持传入 `tier="auto"|"S"|"M"|"L"`、`profile="balanced"|"economy"|"lean"|"quality"`；若用户指定了已有 `task_id` 则先调用 `get_workflow_state(docs_filter=["plan"])`）。
3. **优先阅读 `init_workflow` 返回的 `standards_files`**（如 `AGENTS.md`、`CLAUDE.md`、`CONTRIBUTING.md`），确保规划从源头对齐仓库规范。
4. 按照 `/plan` 的结构化方法深入分析代码库与需求（复杂任务可先由只读 Scout 摸底，再直读 2–3 个核心文件核验细节）：
   - **只读探索预算纪律**：探索 `> 400` 行较大文件时先用 `quick_outline(skeleton)` 或 `rg` 定位，再仅对目标函数做有界 `read_file`（单文件累计原则上 `<= 300` 行，**严禁先看 skeleton 又分段整文件通读**）；`rg`/`find`/`pytest --collect-only` 等探查命令必须限范围或截断输出（如 `| head -n 40`）；目标 `<= 4–5` 轮收口，需求已附带明确交接/审计定位时严禁漫游无关外围模块；
   - 明确改动文件清单（新建文件标注 `new:`；对每个既有目标文件与待改测试文件须提供精确 `file:start-end` 行号锚点及关键函数/符号签名摘录，供 Work Agent 有界核验）、接口/数据契约、边界条件、编号验收标准（`AC-1`, `AC-2`...）；保持 `01-plan-handoff.md` 紧凑精炼（**硬目标 `<= 6k` 字符，超 `7.5k` 触发契约告警，禁止预写大段完整实现代码或大段复抄交接原文**）；涉及路径/环境变量/常量/配置迁移重命名时必须全仓检索所有调用方、测试与白名单配置并纳入文件清单与 `target_ranges`；
   - 给出真实可执行的 `fast_verify_commands`（开发循环秒级单测/Lint）与 `full_verify_commands`（Phase 3.5 全量门禁），严禁写占位符；**禁止规划阶段执行耗时全量基线测试套件**（仅允许带输出截断的 `--collect-only`、单用例或语法检查如 `py_compile`）；
   - 若需求存在关键歧义，先向用户提出简短选择题确认；否则列出清晰假设后直接出方案。
5. 调用 MCP 工具 `save_plan_handoff`（传入 `content`、`planned_files`、`fast_verify_commands`、`full_verify_commands`，可选 `target_ranges`、`tier` 修正与 L 级非重叠 `parallel_groups`），自动完成 0-Token 契约校验并落盘至 `.handoff/<task-id>/01-plan-handoff.md`。
6. 输出清晰指引：告知用户 `task_id`、判定 `tier`、Plan Handoff 路径与契约校验结果，以及下一步推进方式：
   - **全自动闭环（推荐）**：直接运行 `/agy-pdd`（或 `/agy-pdd-lean`、`/agy-pdd-economy`、`/agy-pdd-quality` 显式指定档位，`skip_plan=True`），插件自动跳过规划，拉起锁模 Work Agent 实施 + Phase 3.5 确定性本地门禁 + 缓存优先双轴独立评审闭环直至阻断项清零。
   - **人工分阶段推进**：按 `state.json` 中的 `implementer` 模型新建 Work Agent 会话运行 `/impl-handoff <task-id>`。
