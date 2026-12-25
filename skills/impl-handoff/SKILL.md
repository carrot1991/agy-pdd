---
name: impl-handoff
description: >-
  Stages 2 & 3 of AGY PDD (v2): run in a cache-locked Work Agent session (Helium Medium/High),
  consume Plan Handoff or append-only P0/P1 review deltas, run fast/full verification with compact logs,
  and persist 02-impl-handoff-r<round>.md with staged+unstaged+untracked diff stats.
---

# Stages 2 & 3: Work Agent 代码实施与输出 Implementation Handoff（v2）

> **说明**：本技能为分阶段人工控模入口。如果用户已有执行计划并希望**一键完成「锁模 Work Agent 实施 → Phase 3.5 确定性本地门禁 → 缓存优先双轴独立 Code Review（0-Token Gatekeeper）→ P0/P1 回退修复直至收尾」全自动闭环**，请直接改走 `/agy-pdd`（`skip_plan=True` 模式）。

1. **按需加载文档（防上下文膨胀）**：
   - 首轮实施：调用 `get_workflow_state(task_id=..., docs_filter=["plan"])` 读取 `01-plan-handoff.md`、`standards_files` 与 `plan_contract`；
   - 温热会话 R2+ 修复：仅调用 `get_workflow_state(task_id=..., docs_filter=["review"])` 读取最新阻断清单，**不要重复拉取全量 Plan 与上一轮 Impl Handoff**。
2. **全程锁定模型与思考强度**（Tier S：`Gemini Helium (Medium)`；Tier M/L：`Gemini Helium (High)`），不在同一会话中途切档导致前缀缓存失效。
3. **规范前置 + 分层验证**：
   - 严格遵守仓库规范与规划文件清单（动态工作流 R1 使用 `work_standards_max_chars=8000` 规范预算，并按规划可选 `target_ranges` 0-Token 生产优先预注入 `±15` 行带行号源码摘录，单文件 `14k` / 总 `32k` 字符预算，超出预算自动附「未注入的目标锚点清单」；**对已预注入范围禁止无界整文件重读**，禁止重复 `read_file` 已注入行段，仅针对未注入清单或外部调用方单轮并行按精确行号补读），优先按 Plan `file:start-end` 行号锚点使用有界 `read_file(StartLine, EndLine)` 核验，严禁对 >800 行既有大文件无界逐段通读，避免越界改动；
   - 开发与修复迭代内优先跑 `fast_verify_commands`，准备提交前必须跑通 `full_verify_commands`；
   - 通过测试仅保留最后 20 行摘要，失败保留完整报错栈。
4. 调用 MCP 工具 `save_impl_handoff`（自动采集 staged + unstaged + newly untracked 变更与越界改动预警）生成 `.handoff/<task-id>/02-impl-handoff-r<round>.md`。
5. 提示用户当前实施交接文档已就绪，交由**独立评审会话**（首轮新建隔离会话；R2+ 优先在 TTL < 270s 且活跃上下文 < 140k 内复用同一独立评审会话以命中前缀缓存）运行 `/review-handoff <task-id>`。
