# AGY PDD（反重力拼多多）— 快、好、省的 Antigravity 研发闭环插件（v2.1.3）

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
  ├── APPROVED 且 P2 > 0        ──► 暂停收尾保留现场（AWAITING_P2_DECISION），供用户三选一：
  │                                  • 修复全部/指定 P2 (p2_fix_all / p2_fix_items) -> 顺延轮次 -> Phase 3.5 -> 范围锁定双轴复审 -> Phase 6
  │                                  • 跳过 P2 直接收尾 (closeout_only=True) -> Phase 6
  └── APPROVED 且 P0=P1=P2=0    ──► [Phase 6: 极省模型自动收尾]
                                     优先 0-Token 复用 Work Agent `suggested_commit` (`0-token-work-agent`)；缺失时 `economy` 走 `0-token-template`，其余回退 1-shot `Helium (Low)` + 0-Token 拼装 AI Tags
                                     -> 敏感文件守卫 & 基线隔离安全提交 (--only 防误交无关暂存)
                                     -> 自动 git push (-u) -> 仅 commit 成功后清理 .handoff/<task-id>/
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
| **Committer 极省收尾** | `Gemini Helium (Low)`（1-shot 无工具） | `Gemini Helium (Low)`（1-shot 无工具） | `Gemini Helium (Low)`（1-shot 无工具） | `flash_lite` |
| **Gatekeeper 汇总** | **0 Token Python** | **0 Token Python** | **0 Token Python** | 0 Token |

> 同时支持 `profile="economy"`（更激进省额度）与 `profile="quality"`（极致质量），以及 `blocking_policy="P0+P1"`（默认）或 `"P0"`。
> - **通道 A（`run_workflow`）**：使用 `type_name="self"` 直接传入精确模型与思考强度（避开自定义 Agent `model: inherit` 覆盖陷阱，失败自动降级至 `flash_lite`/`flash`/`pro`），并基于 `tokens_used()` 实测上下文水位触发 Checkpoint Clean Reboot。
> - **通道 B（原生 `invoke_subagent` / `agy` CLI）**：直接使用精确模型与思考强度名称（`code-implementer` 默认锁定 `flash`）。

---

## 插件组件一览

| 组件 | 路径 | 职责 |
|---|---|---|
| 插件清单 | `plugin.json` | Antigravity v1 规范清单（`v2.1.3`） |
| 主编排技能 | `skills/agy-pdd/SKILL.md` | `/agy-pdd` 全自动闭环入口与防重复调研路由指引 |
| 分阶段技能 | `skills/{plan,impl,review}-handoff/SKILL.md` | `/plan-handoff`、`/impl-handoff`、`/review-handoff` 独立阶段入口 |
| 自定义 Agent | `agents/code-implementer.md`、`agents/planner-reviewer.md` | 锁模 Work Agent 与只读 Scout/Planner/Critic/Surgeon/Dual-Axis Reviewer |
| 本地 MCP 服务 | `mcp_config.json` + `scripts/handoff_mcp_server.py` | 零依赖 Python 3 状态机：分级路由、Git 基线、Plan 契约校验、并集合并、按需文档过滤、`cleanup_workflow`/`finalize_workflow` 安全收尾、`agy` CLI 桥接 |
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
  - `auto_commit` / `auto_push` / `auto_cleanup`: `True`（Phase 6 自动提交/推送/清理开关）
  - `closeout_only`: `False`（跳过 P2 一键直达 Phase 6 极省收尾，要求状态已 `APPROVED`）
  - `p2_fix_all`: `False` / `p2_fix_items`: `[]`（P2 顺手修复续跑闭环，支持 1-based 序号、`P2-N` 与文本匹配）
  - `commit_mode`: `"auto"`（默认：优先 0-Token 复用 Work Agent `suggested_commit`；缺失时 `economy` 档自动 0-Token 模板，其余 `Helium Low` 1-shot）/ `"llm"` / `"template"`
  - `commit_model`: `""`（可选覆盖 Phase 6 `committer` 模型，默认 `Gemini Helium (Low)`）
  - `same_round_turn2_watermark_tokens`: `180000`（`single-session-two-turn` 同轮 Turn 2 水位豁免阈值；跨轮仍按 `100000` 约束）
  - `dual_session_patch_bytes`: `80000`（原始 `patch_bytes` 超阈值时 R1 自动路由至 `dual-session-parallel`）

---

## 本地验证

```bash
python3 scripts/validate_plugin.py
```

---

## 版本记录

### v2.1.3
- **[P0 Bug] 冻结 Phase 实际执行模型，修正 `by_model` 归因**：`_format_usage_metrics` 支持持久化 `model` 字段并在调用前冻结 `scout`/`planner`/`plan_critic`/`parallel_impl`/`surgeon`/`implementer`/`reviewer`/`committer` 实际执行模型，`_resolve_phase_model_label` 优先读取冻结 `model`，彻底修复 `[Tier Refined]`（如 `L -> M`）与 model fallback 后分模型统计张冠李戴。
- **[P1 Bug] 对齐 `p2_issues` Schema 与评审 Prompt**：`AXIS_REVIEW_SCHEMA["properties"]["p2_issues"]` 收敛为纯字符串数组 `{"type": "array", "items": {"type": "string"}}`；Standards/Spec R1、R2 Scope Lock、P2 复审 Prompt 及 `agents/planner-reviewer.md` 同步明确约束 `p0/p1` 4 字段对象与 `p2` 纯字符串数组（保留 `_format_structured_issues` / Gatekeeper 对历史 `dict` 的兼容）。
- **[P0 降本] 收紧 `Tier L` 自动升级规则**：`agy_pdd_workflow.py` 与 `handoff_mcp_server.py` 同步引入双层 `_matches_tier_l`（高危短语 + 领域/动作组合共现正则），消除“双模块架构”“支付宝账号”“沿用现有鉴权”等常规业务描述误升 `Tier L`。
- **[P0 降本] Work Agent `suggested_commit` 0-Token 复用（`0-token-work-agent`）**：`IMPL_SCHEMA` 新增可选 `suggested_commit` 并经 `_validate_suggested_commit` 校验持久化至 `state["last_impl"]["suggested_commit"]`；Phase 6 在 `commit_mode="auto"` 下优先 0-Token 复用（含 `AWAITING_P2_DECISION` 后 `closeout_only=True`），`_format_by_model_summary` 支持渲染所有 `0-token-*` 桶。
- **[P1 降本] 安全展开路由式规范文档**：`_collect_standards_excerpt`（预算提升至 `9000`）与 `discover_standards_files` 同步支持单层安全展开 `AGENTS.md` / `CLAUDE.md` 引用的仓库内相对 `.md` 文件（核心规范置前、去重、越界/URL/符号链接拦截）并在各阶段 Prompt 中禁止重复通读已内联规范。
- **[P1 降本] Scout 与 Planner 去重读**：`SCOUT_SCHEMA` 新增可选 `verified_fast_commands` / `verified_full_commands` / `env_pitfalls`，Scout 输出精确 `file:start-end` 行号与实测命令，Planner 直接复用实测命令并按精确行号有界核验 2–3 个核心改动点。

### v2.1.2
- **[P2] 本地门禁详情注入与 Reviewer 双重降噪约束**：Phase 4 `shared_static_prefix` 注入 `_format_local_gate_summary` 输出（已执行命令、状态、耗时与 log 路径，双轴前缀保持字节一致）；`_build_standards_tail` / `_build_spec_tail`（R1、R2 Scope Lock、P2 复审全路径）与 `agents/planner-reviewer.md` 同步约束定向读取受影响函数上下文（严禁对 >800 行大文件逐段通读）及复用已通过的本地门禁结果。
- **[P2] 分模型 Token 指标与 `FINAL_SUMMARY` 可观测性增强**：`state["metrics"]["by_model"]` 各模型桶补齐 `cache_hit_rate`（与 `phases`/`workflow_total` 口径一致）；新增 `_format_by_model_summary` 并在 `FINAL_SUMMARY:` 日志末尾确定性追加 `by_model(...)`（支持多模型混合与 `0-token-template`，兼容既有 `tokens(...)` 断言）。

### v2.1.1
- **[P0] Stop Hook 托管态保护**：动态工作流通过前置校验后写入 `engine_active=True` 与 `engine_pid=os.getpid()`（退出含异常通过 `try ... finally` 在 `state_path.exists()` 时复位），Phase 4/5 分别切换 `REVIEWING`/`FIXING`；`handoff_stop_guard.py` 通过 `os.kill(pid, 0)` 检测托管引擎存活，存活时放行子代理、异常崩溃残留仍严格拦截。
- **[P0] 多轮 Scope Lock 复审继承前轮遗留 P2**：`_deterministic_gatekeeper_merge` 新增 `inherit_prev_p2`（Phase 4 常规 R2+ 默认开启，`p2_fix_mode=True` 关闭），避免前轮 P2 被清空后跳过 `AWAITING_P2_DECISION` 暂停门禁；MCP `save_review_report` 同步新增可选参数 `inherit_previous_p2`（`round >= 2` 默认 `True`）。
- **[P1] 同轮 Turn 2 水位豁免与大补丁双会话路由**：`ManagedSession` 支持 `watermark_override`，新增 `same_round_turn2_watermark_tokens=180_000`（同轮 Standards → Spec 避免 `idle=0s` 冷重启，跨轮仍守 `100_000`）；新增 `dual_session_patch_bytes=80_000`，大补丁自动分流 `dual-session-parallel`。
- **[P1] Phase 6 完整指标统计与 `economy` 0-Token 提交模式**：将 `tokens_used()` 采样与 `metrics`（含 `phases["committer"]` 与 `by_model`）汇总移至 Phase 6 之后，确保 `FINAL_SUMMARY` 包含 Committer 消耗；新增 `commit_mode`（`auto`/`llm`/`template`），`economy` 档默认走 0-Token 确定性中文提交模板。

### v2.1.0
- **Phase 6 极省模型自动收尾**：常规评审 `APPROVED` 且 `P0=0 && P1=0 && P2=0` 时，自动调用 **1 次无工具 `Gemini Helium (Low)`**（降级 `flash_lite` / 0-Token 模板）生成中文 Conventional Commit，Python 0-Token 确定性拼装英文 `AI-Coding`/`AI-Agent`/`AI-Model` 标签；内置敏感文件守卫、`git_baseline` 净文件隔离与 `--only` 提交、自动 `git push [-u]` 及仅在 `commit` 成功后清理 `.handoff/<task-id>/`（hook 失败保留现场；push 失败不回滚并照常清理）。
- **P2 暂停决策与顺手修复续跑闭环**：常规评审 `APPROVED` 但 `P2 > 0` 时暂停收尾并保留 `.handoff`（`AWAITING_P2_DECISION`）；支持 `p2_fix_all=True` / `p2_fix_items=[...]` 复用原 `git_baseline` 与顺延轮次 → 锁模 Work Agent 实施 → Phase 3.5 本地门禁 → Phase 4 严格范围锁定双轴复审（选修 P2 必核验、未修复标 P1、禁止发散新主观 P2）→ 复审通过自动触发 Phase 6 收尾；另支持 `closeout_only=True` 跳过 P2 一键极省收尾。
- **新增 MCP 确定性收尾工具**：`handoff_mcp_server.py` 新增 `cleanup_workflow` 与 `finalize_workflow`，供通道 B/C 与人工收尾复用同一套安全暂存、敏感文件拦截、推送与清理逻辑。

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
