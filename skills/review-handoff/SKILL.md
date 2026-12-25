---
name: review-handoff
description: >-
  Stage 4 of AGY PDD (v2): run in an independent reviewer session (reused across R2+ within
  cache TTL/watermark), execute evidence-backed Dual-Axis (Standards + Spec) review with function-context
  diffs and R2+ Scope Lock, and enforce deterministic P0/P1 blocking gates.
---

# Stage 4: 独立上下文双轴 Code Review 与证据门禁（v2）

1. **独立隔离 & 严禁改代码**：
   - **Round 1**：必须在独立于 Planner 与 Work Agent 的全新评审会话中执行（按 Tier 使用 `Neon Medium/High`）；
   - **Round ≥ 2**：优先在**同一个独立评审会话**中续轮复审（闲置 < 270s 且活跃上下文 < 140k 时可获得 85%–95% 前缀缓存命中）；超时或上下文过重则新开干净 Checkpoint 会话，仅加载 Plan + 上轮阻断项 + 增量 Diff。
2. **按需读取状态**：
   - Round 1：调用 `get_workflow_state(task_id=..., docs_filter=["plan", "impl"])`；
   - Round ≥ 2（温热会话）：仅调用 `get_workflow_state(task_id=..., docs_filter=["impl"])` 并查看增量 Diff。
3. **执行证据驱动的双轴评审**（中等及以下载荷建议单会话两轮：先审 Standards 轴、再审 Spec 轴以最大化前缀缓存；大 Diff > 35k 或 L 级建议并行双子审查员，且共享静态前缀前置）：
   - **Axis 1 — Standards 轴**：优先基于内联 Diff、新增文件 `COMPLETE` 完整内联（超 `24k` 仅给符号索引防双重读）与 0-Token 预注入的生产变更函数完整上下文审查，**严禁重复 `read_file` 已完整内联的新文件或已预注入完整函数体**；仅在需核验外部调用方时单轮并行有界读取（目标 1–2 轮收敛），对照仓库规范文档、正确性/安全/并发底线与 Fowler Code Smells 基线。
   - **Axis 2 — Spec 轴**：对照 `01-plan-handoff.md`、`AC-*` 与越界改动预警，核查缺失/部分实现、范围蔓延、行为偏差及复审修复验证（绝不被 Standards 轴掩盖）。
   - **证据门槛（强制）**：每条 P0/P1 必须具备 `file:line` + 可复现触发场景/违反条款 + 可验收修复标准；无实证的主观风格建议归入 P2，且 `p2_issues` 仅收录需要修改代码的可行动改进建议（经核验属合理必要适配、无需修改的说明仅写入 `markdown_report`）。
   - **Scope Lock（Round ≥ 2）**：禁止对未改动的老代码新开主观 P1，仅核验上轮阻断项与本轮修复引入的新回归。
4. 调用 MCP 工具 `save_review_report`（服务端自动执行分轴并集去重校验与确定性门禁）保存 `.handoff/<task-id>/03-review-r<round>.md`：
   - 存在阻断项（默认 `P0+P1`）→ `CHANGES_REQUESTED`，回退至 Work Agent 增量修复；
   - 阻断项清零 → `APPROVED` 收尾，汇报全部可选 P2 建议供用户决定是否修复。
