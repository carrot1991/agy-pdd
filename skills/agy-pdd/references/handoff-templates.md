# Handoff & Dual-Axis Review 标准模板（v2）

## 1. 规划交接文档（`01-plan-handoff.md`）

```markdown
# Plan Handoff — <Task Title>

- **Task ID**: `<task-id>`
- **Tier / Profile**: `<S | M | L>` / `<economy | balanced | quality>`
- **Planner Model**: `<e.g. Gemini Neon (Medium)>`
- **Target Work Agent Model**: `<e.g. Gemini Helium (High) (Cache-Locked)>`
- **Target Reviewer Model**: `<e.g. Gemini Neon (High)>` (Independent Context · Dual-Axis)
- **Repository**: `<repo-path>`

## 1. 目标与背景
<明确要解决的问题、业务/技术目标>

## 2. 改动范围与文件清单
- `path/to/existing_file.py`: <修改意图>
- `new: path/to/new_file.py`: <新增意图>

## 3. 技术方案与关键决策
<数据结构、接口签名、状态流转、边界处理、并发/安全考量与选型理由>

## 4. 分步实施清单（L 级可选声明非重叠 Parallel Groups）
1. [ ] <步骤 1>
2. [ ] <步骤 2>
3. [ ] <步骤 3>

## 5. 验收标准与分层验证命令
- [ ] AC-1: <可观测、可验证的验收条件>
- [ ] AC-2: <可观测、可验证的验收条件>
- **快速定向验证命令（`fast_verify_commands`，开发循环高频运行）**:
  - `<targeted unit test / fast lint command>`
- **全量门禁验证命令（`full_verify_commands`，Phase 3.5 本地门禁必跑）**:
  - `<full build / typecheck / test command>`

## 6. 非目标与已知风险
- **Out of Scope**: <明确不做的内容，防止范围蔓延>
- **Risks**: <潜在兼容性、并发或回归风险>
```

---

## 2. 实施交接文档（`02-impl-handoff-r<round>.md`）

```markdown
# Implementation Handoff (Round <round>) — <Task Title>

- **Task ID**: `<task-id>`
- **Round**: `<round>`
- **Work Agent Model**: `<Locked Model>`

## 1. 本轮改动摘要
<简明概括本轮完成的核心改动>

## 2. 对照规划的完成度核对
- [x] AC-1: <实现说明与对应文件>
- [x] AC-2: <实现说明与对应文件>

## 3. 双轴 P0 / P1 评审问题逐条修复说明（第 2 轮及以上必填）
- **[Standards / Spec][P0-1 / P1-1]**: <根因 -> 修复方式 -> 验证证据>

## 4. 本地验证与测试结果（通过只留尾 20 行摘要，失败保留完整报错栈）
- Fast Verify: `<command>` -> `PASS / FAIL`（附关键摘要）
- Full Verify: `<command>` -> `PASS / FAIL`（附关键摘要）

## 5. 规划偏差与残余风险
<若无偏差明确写“无”；若有偏差或越界改动必须说明原因与影响>
```

---

## 3. 双轴评审报告文档（`03-review-r<round>.md`，动态工作流由 0-Token Python Gatekeeper 自动渲染）

```markdown
# Dual-Axis Code Review Report (Round <round>) — <Task Title>

- **Task ID**: `<task-id>`
- **Tier / Profile**: `<S | M | L>` / `<balanced>`
- **Round**: `<round>`
- **Reviewer Model**: `<Model>`
- **Review Mode**: `single-session-two-turn` | `dual-session-parallel` (0-Token Deterministic Gatekeeper)
- **Blocking Policy**: `P0+P1` | `P0`
- **Verdict**: `APPROVED` | `CHANGES_REQUESTED`
- **Blocking Count**: `P0: <p0_total>` (Standards: `<n0>`, Spec: `<m0>`) | `P1: <p1_total>` (Standards: `<n1>`, Spec: `<m1>`)
- **Optional P2 Count**: `<p2_total>`
- **Reviewed At**: `<ISO-8601>`

## 1. 双轴评审结论摘要
- **Standards 轴结论**: `PASS` | `FAIL` — <一句话总结发现数量与最高严重度>
- **Spec 轴结论**: `PASS` | `FAIL` — <一句话总结发现数量与最高严重度>
- **门禁决策**: <阻断项清零则 `APPROVED` 收尾（P2 汇报供选修）；存在任意阻断项则 `CHANGES_REQUESTED` 回退 Work Agent>

## 2. Standards 轴评审（代码规范与工程质量）
> 对照仓库规范文档、工程正确性/安全/并发底线与 Fowler Code Smells 基线；复杂逻辑已结合完整函数上下文核验。

## 3. Spec 轴评审（规划与需求对齐）
> 对照 `01-plan-handoff.md` 与 AC，检查缺失/部分实现、越界范围蔓延、行为偏差及复审验证（R2+ 遵守 Scope Lock）。

## 4. P0 阻断性问题汇总（每条须含 location / 证据 / 修复标准）
- **[Standards]** `<file:line>` — <问题描述> | 证据: <可复现触发场景/违反条款> | 修复标准: <可验收标准>

## 5. P1 重要问题汇总（每条须含 location / 证据 / 修复标准）
- **[Spec]** `<file:line>` — <问题描述> | 证据: <引用 AC-* 与实际偏差> | 修复标准: <可验收标准>

## 6. P2 建议优化（不阻断收尾，任务结束后汇报供用户可选修复）
- **[Standards]** `<file:line>` — <可读性/命名优化建议>
```
