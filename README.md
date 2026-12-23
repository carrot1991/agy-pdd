# AGY PDD（反重力拼多多）— 快、好、省的 Antigravity 研发闭环插件（v2.0.3）

**AGY PDD（反重力拼多多）** 是一款面向 **Antigravity Desktop App / CLI** 的零外部依赖自动化研发闭环插件，核心理念就是 **「快、好、省」**：

1. **省（额度经济性）**：分级模型路由（`S` / `M` / `L`）+ 前缀缓存最大化 + `tokens_used()` 实测水位熔断
2. **好（方案与代码质量）**：仓库规范前置 + 0-Token 确定性本地门禁 + 独立上下文证据驱动双轴评审（Standards + Spec）
3. **快（端到端耗时）**：0-Token Python Gatekeeper + 生产代码优先分层 Diff 内联 + 单/双会话动态分流 + 增量复审

---

## 核心工作流（v2 Cache-First 架构）

```text
[Phase 0: 0-Token 确定性预检]
  自动判定 Tier (S/M/L) & Profile (economy/balanced/quality)
  采集 git_baseline (base_head + initial_dirty_files 隔离历史脏文件)
  扫描仓库规范文档摘要 & 自动探测构建/运行时环境 (JDK/Maven/Node/Python/Go/Rust)
            │
            ▼
[Phase 1: 分级只读规划（已有计划或主会话已澄清方案时 skip_plan 自动跳过）]
  ├── Tier S: Helium (High) 轻量规划
  ├── Tier M: Neon (Medium) 标准规划（注入规范 + 目录概览 + 构建环境基线）
  └── Tier L: 并行 Helium (Low) Scout 摸底 -> Neon (High) 架构规划 -> Neon (Medium) 轻量挑刺
  └── 0-Token 契约校验（AC 编号 / 现有文件路径 / 真实 fast & full 验证命令）-> 01-plan-handoff.md
            │
            ▼
[Phase 2-3: 锁模 Work Agent 实施（全程不切档保缓存；L 级可选非重叠 parallel_groups 并行）]
  Tier S 锁定 Helium (Medium) | Tier M/L 锁定 Helium (High)
  前置注入规范 + Plan + 环境基线 -> 启用本地门禁时仅跑 fast_verify_commands 避免重复全量编译
            │
            ▼
[Phase 3.5: 0-Token 确定性本地质量门禁（先于任何 LLM Review）]
  检查 tests_passed + 统一执行一次 full_verify_commands + git diff --check + 密钥正则 + 越界文件预警
  ├── 失败 -> 0 Review Token 直接打回 Work Agent（连续失败2次触发短上下文 Neon Surgeon 破局）
  └── 通过 -> 落盘 diffs/r<N>.patch，超 45KB 时优先内联生产代码 Diff、大单测按路径索引
            │
            ▼
[Phase 4: 缓存优先 + 水位受控独立双轴评审 + 0-Token Python Gatekeeper]
  ├── 载荷 ≤35k 且非 L 级：单独立持久会话两轮（Turn 1 Standards -> Turn 2 Spec，~90%+ 前缀缓存复用）
  ├── 载荷 >35k 或 L 级：双独立持久会话并行（Layer 1+2 静态前缀字节对齐）
  ├── 0-Token Python Gatekeeper：确定性并集合并、证据保留、渲染 03-review-r<N>.md、落盘 sessions/metrics
  ├── 存在阻断项（默认 P0+P1）──► Phase 5 增量修复（TTL<240s 且 tokens_used() 水位<100k 热复用，否则 Checkpoint Clean Reboot）
  │                              ──► R2+ 复用同一独立评审会话（已 PASS 轴跳过 + Scope Lock + 增量 Diff）
  └── 阻断项清零 (APPROVED)     ──► 正式收尾，汇总可选 P2 建议由用户决定是否修复
```

---

## 分级模型路由矩阵（`balanced` 默认档）

| 阶段 / 角色 | **Tier S（轻量）** | **Tier M（标准，默认）** | **Tier L（复杂/高危）** | **`run_workflow` 通道映射** |
|---|---|---|---|---|
| **Scout 只读摸底** | — | — | `Gemini Helium (Low)` ×2 并行 | `flash_lite` |
| **Planner 架构规划** | `Gemini Helium (High)` | `Gemini Neon (Medium)` | `Gemini Neon (High)` + `Neon (Medium)` 挑刺 | S: `flash` / M,L: `pro` |
| **Work Agent 实施** | `Gemini Helium (Medium)`（全程锁模） | `Gemini Helium (High)`（全程锁模） | `Gemini Helium (High)`（全程锁模） | `flash` |
| **Surgeon 卡壳诊断** | `Gemini Neon (Medium)` | `Gemini Neon (High)` | `Gemini Neon (High)` | `pro` |
| **Dual-Axis Reviewer** | `Gemini Neon (Medium)`（单会话两轮） | `Gemini Neon (High)`（≤35k 单会话两轮 / >35k 双并行） | `Gemini Neon (High)` ×2 并行 | `pro` |
| **Gatekeeper 汇总** | **0 Token Python** | **0 Token Python** | **0 Token Python** | 0 Token |

> 同时支持 `profile="economy"`（更激进省额度）与 `profile="quality"`（极致质量），以及 `blocking_policy="P0+P1"`（默认）或 `"P0"`。
> - **通道 A（`run_workflow`）**：使用 `type_name="self"` 直接传入精确模型与思考强度（避开自定义 Agent `model: inherit` 覆盖陷阱，失败自动降级至 `flash_lite`/`flash`/`pro`），并基于 `tokens_used()` 实测上下文水位触发 Checkpoint Clean Reboot。
> - **通道 B（原生 `invoke_subagent` / `agy` CLI）**：直接使用精确模型与思考强度名称（`code-implementer` 默认锁定 `flash`）。

---

## 插件组件一览

| 组件 | 路径 | 职责 |
|---|---|---|
| 插件清单 | `plugin.json` | Antigravity v1 规范清单（`v2.0.3`） |
| 主编排技能 | `skills/agy-pdd/SKILL.md` | `/agy-pdd` 全自动闭环入口与防重复调研路由指引 |
| 分阶段技能 | `skills/{plan,impl,review}-handoff/SKILL.md` | `/plan-handoff`、`/impl-handoff`、`/review-handoff` 独立阶段入口 |
| 自定义 Agent | `agents/code-implementer.md`、`agents/planner-reviewer.md` | 锁模 Work Agent 与只读 Scout/Planner/Critic/Surgeon/Dual-Axis Reviewer |
| 本地 MCP 服务 | `mcp_config.json` + `scripts/handoff_mcp_server.py` | 零依赖 Python 3 状态机：分级路由、Git 基线、Plan 契约校验、并集合并、按需文档过滤、`agy` CLI 桥接 |
| 生命周期钩子 | `hooks.json` + `scripts/handoff_stop_guard.py` | `Stop` 钩子：动态读取 `tier`/`models`/`blocking_policy`，阻断未清零的必修复项提前结束（P2 不阻断） |
| 动态工作流引擎 | `scripts/agy_pdd_workflow.py` | 供 `/run-workflow` 运行：全套分级路由 + Phase 0 环境探测 + Phase 3.5 本地门禁 + 分层 Diff 内联 + `tokens_used()` 水位熔断 + 指标落盘 |
| 协议规则 | `rules/handoff-protocol.md` | 命中 `.handoff/**/*.md` 时注入 v2 协议、缓存纪律、证据门槛与 Scope Lock |

---

## 安装方式

```bash
git clone https://github.com/carrot1991/agy-pdd.git
cd agy-pdd
./install.sh
```

或手动软链至 `~/.gemini/config/plugins/agy-pdd`。

---

## 快速使用

- **从需求全自动闭环（自动分级）**：
  ```text
  /agy-pdd <你的开发需求>
  ```
- **已有执行计划，裸输入 `/agy-pdd` 自动跳过规划**：
  当前对话刚通过内置 `/plan` 生成计划（或主会话已完成深度调研与方案澄清），或仓库 `.handoff/.active-workflow.json` 存在未完结且已有 `01-plan-handoff.md` 的任务时，直接输入 `/agy-pdd`（或 `Args = {"task_id": "<id>", "skip_plan": True}`）即可跳过 Phase 1，直达实施 + 本地门禁 + 双轴评审闭环。
- **常用工作流参数（`Args`）**：
  - `tier`: `"auto"`（默认）/ `"S"` / `"M"` / `"L"`
  - `profile`: `"balanced"`（默认）/ `"economy"` / `"quality"`
  - `blocking_policy`: `"P0+P1"`（默认）/ `"P0"`
  - `skip_plan`: `False`（已有计划时跳过 Phase 1）
  - `skip_impl`: `False`（已有代码改动断点续跑时同时跳过 Phase 1 与首轮 Work Agent，直达 Phase 3.5 本地门禁 + 双轴评审）
  - `run_local_gate`: `True`（默认开启 Phase 3.5 本地确定性门禁）
  - `local_gate_timeout_seconds`: `90`（单条门禁命令超时秒数，含实时进度日志、超时防死锁与校验命令自愈）
  - `inline_diff_max_bytes`: `45000`（默认 45KB，超限时优先内联生产代码 Diff）
  - `max_rounds`: `3`（默认最大评审返工轮次）

---

## 本地验证

```bash
python3 scripts/validate_plugin.py
```

---

## 版本记录

### v2.0.3
- **根治 `run_workflow` 模型降档被 `model: inherit` 覆盖问题**：经实测定位，自定义 Agent frontmatter 中的 `model: inherit` 会强行覆盖 `run_workflow` 的 `agent(..., model=...)` 参数；现统一在工作流引擎内使用 `type_name="self"` 直接传入精确模型名（实测精准命中 `gemini-helium-low`、`gemini-helium-high`、`gemini-4-neon-medium`、`gemini-4-neon-high`），并将 `agents/code-implementer.md` 默认模型调整为 `flash`。
- **Phase 3.5 本地门禁进度可见 + 防死锁 + 命令自愈**：新增逐条命令执行前/后实时进度日志、单条超时收紧至可配 90s 并保留超时前部分输出；支持 Work Agent 通过 `updated_full_verify_commands` 修正环境挂起命令并热重载 `state.json`；若同一挂起命令在代码与命令均未变更时触发二次重试，自动防死锁止损不再空等。
- **新增 `skip_impl=True` 断点续跑能力**：工作区代码已完成但中途在 Phase 3.5 被取消时，支持直接跳过 Phase 1 与首轮 Work Agent，直通本地门禁与双轴评审，避免重复冷启动实施。

### v2.0.2
- **防子代理残留后台任务阻塞工作流回收**：为只读 `planner-reviewer` 补齐 `manage_task` 工具权限；在 `planner-reviewer`、`code-implementer` 与工作流 Scout/Planner 提示词中增加命令自终止约束（临时 `node -e` 须显式 `process.exit(0)`）、禁止将超时转后台命令记为已通过校验，并要求结束回合前清理所有残留后台任务。

### v2.0.1
- **修复 `run_workflow` 分级模型路由静默失效**：自动将模型矩阵归一化为运行时原生 4 档（`flash_lite` / `flash` / `pro` / `inherit`），确保 Work Agent 与 Scout 真实降档。
- **接入 `tokens_used()` 实测上下文水位监控**：替代纯文本拍脑袋估算，准确感知多轮工具调用的真实上下文膨胀并在 `>=100k` 时可靠触发 Checkpoint Clean Reboot。
- **生产代码优先的分层 Diff 内联**：默认内联上限提升至 45KB，超限时优先内联生产代码 Diff 并将大单测按路径索引，减少 Reviewer 无效重读轮次。
- **消除重复调研与重复全量校验**：完善 `SKILL.md` 防主会话/Planner 双倍调研指引；Phase 0 新增 0-Token 构建环境探测（JDK/Maven/Node/Python/Go/Rust）；`run_local_gate=True` 时避免 Work Agent 与 Phase 3.5 重复执行全量测试。
- **修复 `_infer_tier` 长文本误升 L 级**：移除 `len(req) > 400` 自动升级 L 级陷阱，保持常规详细 PRD 为 Tier M。
- **补齐可观测性与钩子容错**：`state.json` 落盘真实子会话 ID（`sessions`）与分阶段 Token/耗时账单（`metrics`）；`handoff_stop_guard.py` 支持相对/缺省 `state_path` 容错。

### v2.0.0
- 重构为 Cache-First、Tier-Routed (S/M/L)、0-Token 本地门禁与 0-Token Python Gatekeeper 双轴评审闭环架构。
