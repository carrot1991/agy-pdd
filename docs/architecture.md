# 架构设计与分级模型路由

> 返回 [README](../README.md) · 查看 [参数配置与进阶用法](configuration.md) · 查看 [基准测试与效果量化](benchmarks.md)

`AGY PDD` 通过单一状态机、确定性本地门禁与缓存优先的多代理编排，在 **省（额度经济性） / 好（方案与代码质量） / 快（端到端耗时）** 三个维度上协同优化。

---

## 核心理念

| 维度 | 解决的问题 | 关键机制 |
|---|---|---|
| **省（额度经济性）** | 全程顶配模型、缓存失效重跑、重复调研与重复全量测试 | 分级模型路由（`S` / `M` / `L`）+ 前缀缓存最大化 + `tokens_used()` 实测水位熔断 + 路由式规范按需内联 + Work Agent `suggested_commit` 0-Token 复用 |
| **好（方案与代码质量）** | 实施偏离规范、测试未过就送审、自审盲区、遗漏验收项 | 仓库规范前置 + 0-Token 确定性本地门禁 + 独立上下文证据驱动双轴评审（Standards + Spec）+ P0/P1 阻断门禁 + P2 顺手修复闭环 |
| **快（端到端耗时）** | 多轮冷启动、大 Diff 淹没上下文、LLM 汇总耗时 | 0-Token Python Gatekeeper + 生产代码优先分层 Diff 内联 + 单/双会话动态分流 + R2+ 已通过轴跳过与 Scope Lock 增量复审 |

---

## 完整工作流（6 阶段闭环）

```text
[Phase 0: 0-Token 确定性预检]
  自动判定 Tier (S/M/L) & Profile (balanced/economy/lean/quality)
  采集 git_baseline (base_head + initial_dirty_files 隔离历史脏文件)
  扫描仓库规范文档摘要（安全单层展开路由式文档）& 探测构建环境 (JDK/Maven/Node/Python/Go/Rust)
            │
            ▼
[Phase 1: 分级只读规划（已有计划或主会话已澄清方案时 skip_plan 自动跳过）]
  ├── Tier S: Helium (High) 轻量规划（<=3.5k，禁读大单测正文）
  ├── Tier M: Helium (High) 紧凑规划（高危需求自动升 Neon Medium，注入规范 + 目录概览 + 构建环境基线）
  └── Tier L: <=60 文件命中预检用 0-Token 骨架替代 Scout -> Neon (High) 架构规划（<=4.5k + 内置 3 条架构自检；quality 开并行 Scout + Neon Medium 挑刺）
  └── 0-Token 契约校验（AC 编号 / 现有文件路径 / 真实 fast & full 验证命令）-> 01-plan-handoff.md
            │
            ▼
[Phase 2-3: 锁模 Work Agent 实施（全程不切档保缓存；L 级可选非重叠 parallel_groups 并行）]
  Tier S 锁定 Helium (Medium) | Tier M/L 锁定 Helium (High)
  前置注入规范 + Plan + 环境基线 -> 启用本地门禁时仅跑 fast_verify_commands 避免重复全量编译
            │
            ▼
[Phase 3.5: 0-Token 确定性本地质量门禁（先于任何 LLM Review）]
  检查 tests_passed + 统一执行一次 full_verify_commands + git diff --check + 密钥分段扫描（测试 fixture 通用赋值降级 warning）+ 越界文件预警
  ├── 失败 -> 0 Review Token 直接打回 Work Agent（连续失败 2 次触发短上下文 Neon Surgeon 破局）
  └── 通过 -> 落盘 diffs/r<N>.patch，超 45KB 时优先内联生产代码 Diff、大单测按路径索引
            │
            ▼
[Phase 4: 缓存优先 + 水位受控独立双轴评审 + 0-Token Python Gatekeeper]
  ├── Tier S / 轻量 Tier M 首轮：单 Turn 独立双轴合并（R2+ 平滑回退双 Turn 暖复用）
  ├── 载荷 ≤35k 且非 quality-L：单独立持久会话两轮（Turn 1 Standards -> Turn 2 Spec，~90%+ 前缀缓存复用）
  ├── 载荷 >35k、quality-L、生产补丁 >45KB、（总补丁 >120KB 且生产补丁 >=15KB）或首轮 prod_files>=10 且 prod_patch_bytes>=35KB：双独立持久会话并行（Layer 1+2 静态前缀字节对齐）
  ├── 0-Token Python Gatekeeper：跨轴同位置 (<=5行) [Standards+Spec] 与跨轮 P2 行号偏移去重合并、渲染 03-review-r<N>.md、落盘 sessions/metrics（含 calls/cold_start_in/eff_in & branch/changed_files）
  ├── 存在阻断项（默认 P0+P1）──► Phase 5 增量修复（按 turn_t0 分段 TTL<270s 上限且活跃上下文<140k 热复用，LocalGateFix 水位 135k，否则 Checkpoint Clean Reboot 并预注入 ±40 行源码摘录）
  │                              ──► R2+ 复用同一独立评审会话（已 PASS 轴跳过 + Scope Lock + 增量 Diff）
  ├── APPROVED 且 P2 > 0        ──► 暂停收尾保留现场（AWAITING_P2_DECISION），供用户三选一：
  │                                  • 修复全部/指定 P2 (p2_fix_all / p2_fix_items，<=2 项默认降档 Helium Medium 锁模) -> 顺延轮次（透传/保底全任务 suggested_commit）-> Phase 3.5 -> 范围锁定双轴复审（<=30KB 或生产增量<=18KB 单 Turn 合并，超限或 R+1 回退双 Turn）-> Phase 6
  │                                  • 跳过 P2 直接收尾 (closeout_only=True) -> Phase 6
  └── APPROVED 且 P0=P1=P2=0    ──► [Phase 6: 极省模型自动收尾]
                                     优先 0-Token 复用 Work Agent `suggested_commit` (`0-token-work-agent`)
                                     缺失时 `economy` 走 `0-token-template`，其余回退 1-shot `Helium (Low)` + 0-Token 拼装 AI Tags
                                     -> 敏感文件守卫 & 基线隔离安全提交 (--only 防误交无关暂存)
                                     -> 自动 git push (-u) -> 仅 commit 成功后清理 .handoff/<task-id>/
```

---

## 分级模型路由矩阵

下表为 `balanced`（默认档）的模型路由矩阵：

| 阶段 / 角色 | **Tier S（轻量）** | **Tier M（标准，默认）** | **Tier L（复杂/高危）** | **`run_workflow` 降级映射** |
|---|---|---|---|---|
| **Scout 只读摸底** | — | — | `<=60` 文件命中预检用 0-Token 骨架替代；大仓/`quality` 开 `Gemini Helium (Low)` ×2 并行 | `flash_lite` |
| **Planner 架构规划** | `Gemini Helium (High)` | `Gemini Helium (High)`（高危需求自动升 `Neon Medium`） | `Gemini Neon (High)`（内置 3 条架构自检；`quality` 加 `Neon Medium` 挑刺） | S,M: `flash` / L: `pro` |
| **Work Agent 实施** | `Gemini Helium (Medium)`（全程锁模） | `Gemini Helium (High)`（轻量 P2 ≤2 项自动降档 `Helium Medium` 锁模） | `Gemini Helium (High)`（轻量 P2 ≤2 项同左） | `flash` |
| **Surgeon 卡壳诊断** | `Gemini Neon (Medium)` | `Gemini Neon (High)` | `Gemini Neon (High)` | `pro` |
| **Dual-Axis Reviewer** | `Gemini Neon (Medium)`（轻载荷单 Turn 合并 / 单会话两轮） | `Gemini Neon (High)`（轻载荷单 Turn 合并 / ≤35k 单会话两轮 / >35k 或 `>=10` 生产文件双并行） | `Gemini Neon (High)`（按补丁规模动态单会话两轮或双并行；`quality` 固定双并行） | `pro` |
| **P2 复审 (`p2_reviewer`)** | `Gemini Helium (High)` | `Gemini Neon (Medium)` | `Gemini Neon (Medium)` | S: `flash` / M,L: `pro` |
| **Committer 极省收尾** | 优先 `0-token-work-agent`，回退 `Gemini Helium (Low)` | 优先 `0-token-work-agent`，回退 `Gemini Helium (Low)` | 优先 `0-token-work-agent`，回退 `Gemini Helium (Low)` | `flash_lite` |
| **Gatekeeper 汇总** | **0 Token Python** | **0 Token Python** | **0 Token Python** | 0 Token |

### 策略档位（Profile）与双通道说明

- **4 档策略**：
  - `balanced`（默认均衡档）：完整保留独立双轴评审与高标准验收，适合日常主力开发。
  - `economy`（省额平衡档）：更激进地降低模型档位与提交开销，兼顾独立评审与省额。
  - `lean`（极省主力档）：单桶锁模、S/M 单会话 `Plan-Then-Act`、门禁直通与高危熔断加固，极致降本提速。
  - `quality`（极致质量档）：开启完整 Scout + Plan Critic 与双独立并行评审，适合高危核心架构改造。
- **阻断策略**：支持 `blocking_policy="P0+P1"`（默认）或 `"P0"`。
- **通道 A（`run_workflow`）**：使用 `type_name="self"`（或极简子 Agent `pdd-lean-*`）直接传入精确模型与思考强度（避开自定义 Agent `model: inherit` 覆盖陷阱，失败自动降级至 `flash_lite`/`flash`/`pro`），并基于 `tokens_used()` 实测上下文水位触发 Checkpoint Clean Reboot。
- **通道 B（原生 `invoke_subagent` / `agy` CLI）**：直接使用精确模型与思考强度名称（`code-implementer` 默认锁定 `flash`）。

---

## 插件组件一览

| 组件 | 路径 | 职责 |
|---|---|---|
| 插件清单 | [`plugin.json`](../plugin.json) | Antigravity v1 规范清单与版本号单一真相源（SSOT） |
| 主编排技能 | [`skills/agy-pdd/SKILL.md`](../skills/agy-pdd/SKILL.md) | `/agy-pdd` 全自动闭环默认入口（`balanced`）与防重复调研路由指引 |
| 档位快捷技能 | `skills/agy-pdd-{lean,economy,quality}/SKILL.md` | `/agy-pdd-lean`、`/agy-pdd-economy`、`/agy-pdd-quality` 显式锁定档位的轻量快捷入口 |
| 分阶段技能 | `skills/{plan,impl,review}-handoff/SKILL.md` | `/plan-handoff`、`/impl-handoff`、`/review-handoff` 独立阶段入口 |
| 自定义 Agent | `agents/code-implementer.md`、`agents/planner-reviewer.md`、`agents/pdd-lean-{worker,reviewer,launcher}.md` | 常规锁模 Work/Reviewer 与极简子 Agent / CLI 外壳（剥离默认组件/自定义/MCP，冷启动降 `-86% ~ -96.6%`） |
| 基准测试与基线 | [`benchmarks/`](../benchmarks/README.md)、[`scripts/benchmark.py`](../scripts/benchmark.py) | 零外部依赖双轨基准套件（6 题隔离靶场、3–4 并发加速、隐藏验收、离线轨迹分析与脱敏基线快照） |
| 本地 MCP 服务 | [`mcp_config.json`](../mcp_config.json) + [`scripts/handoff_mcp_server.py`](../scripts/handoff_mcp_server.py) | 零依赖 Python 3 状态机：分级路由、Git 基线、Plan 契约校验、并集合并、按需文档过滤、`cleanup_workflow`/`finalize_workflow` 安全收尾、`agy` CLI 桥接 |
| 生命周期钩子 | [`hooks.json`](../hooks.json) + [`scripts/handoff_stop_guard.py`](../scripts/handoff_stop_guard.py) | `Stop` 钩子：动态读取 `tier`/`models`/`blocking_policy` 及托管引擎 PID，阻断未清零的必修复项提前结束（P2 不阻断） |
| 动态工作流引擎 | [`scripts/agy_pdd_workflow.py`](../scripts/agy_pdd_workflow.py) | 供 `/run-workflow` 运行：全套分级路由 + Phase 0 环境探测 + Phase 3.5 本地门禁 + 分层 Diff 内联 + `tokens_used()` 水位熔断 + 分模型指标落盘 |
| 3 层可观测性引擎 | [`scripts/observability.py`](../scripts/observability.py) | 零依赖结构化事件流（`events.jsonl`/`live-status.json`）、跨任务持久化账本（`runs.jsonl`，不受 `.handoff` 清理影响）、解耦通知通道（Webhook/macOS/自定义命令）与自包含交互式 HTML 看板；配合 MCP 只读工具 `get_workflow_observability` / `render_observability_dashboard` 提供 `conversation://` 子会话直达 |
| 协议规则 | [`rules/handoff-protocol.md`](../rules/handoff-protocol.md) | 命中 `.handoff/**/*.md` 时注入 v2 协议、缓存纪律、证据门槛与 Scope Lock |
| 校验与发布工具 | [`scripts/validate_plugin.py`](../scripts/validate_plugin.py)、[`scripts/release.py`](../scripts/release.py) | 全量结构/E2E 回归校验套件与 SemVer 自动化发布脚本 |
| 变更日志 | [`CHANGELOG.md`](../CHANGELOG.md) | 遵循 Keep a Changelog 规范的完整版本发布历史 |
