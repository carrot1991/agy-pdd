<div align="center">
  <img src="assets/logo.png" width="76" height="76" alt="AGY PDD Logo" />
  <h1>AGY PDD（反重力拼多多）</h1>
  <p><strong>快、好、省的 Antigravity 自动化研发闭环插件</strong></p>
  <p>缓存优先、分级路由（S/M/L）、0-Token 本地门禁、独立双轴 Code Review、极省自动收尾与 P2 顺手修复闭环</p>
  <!-- plugin-badges:start -->
  <p>
    <a href="https://github.com/carrot1991/agy-pdd/-/releases"><img src="https://img.shields.io/badge/Release-v2.2.2-2563eb" height="20" alt="Release v2.2.2" /></a>
    <a href="https://github.com/carrot1991/agy-pdd/-/tags"><img src="https://img.shields.io/badge/Tags-SemVer-0ea5e9" height="20" alt="Tags SemVer" /></a>
    <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/Changelog-Keep%20a%20Changelog-16a34a" height="20" alt="Changelog" /></a>
    <a href="plugin.json"><img src="https://img.shields.io/badge/Antigravity-Plugin%20v1-0f172a" height="20" alt="Antigravity Plugin v1" /></a>
    <a href="scripts/agy_pdd_workflow.py"><img src="https://img.shields.io/badge/Python-3.10%2B%20Zero%20Deps-3776ab" height="20" alt="Python 3.10+ Zero Deps" /></a>
    <a href="#协议与链接"><img src="https://img.shields.io/badge/License-MIT-475569" height="20" alt="MIT License" /></a>
  </p>
  <!-- plugin-badges:end -->
  <p>
    <a href="#核心理念">核心理念</a> |
    <a href="#核心工作流">核心工作流</a> |
    <a href="#分级模型路由">分级模型路由</a> |
    <a href="#插件组件一览">插件组件</a> |
    <a href="#安装与验证">安装与验证</a> |
    <a href="#快速使用">快速使用</a> |
    <a href="#基准测试与效果量化">基准测试</a> |
    <a href="#版本管理与发布">版本管理</a> |
    <a href="#更新日志">更新日志</a>
  </p>
</div>

> 面向 **Antigravity Desktop App / CLI** 的零外部依赖研发闭环插件：通过单一状态机、确定性本地门禁与缓存优先的多代理编排，把「规划 → 实施 → 本地验证 → 独立双轴评审 → 修复 → 极省提交推送」压缩进一条可观测、可控成本的自动化流水线。

---

## 核心理念

| 维度 | 解决的问题 | 关键机制 |
|---|---|---|
| **省（额度经济性）** | 全程顶配模型、缓存失效重跑、重复调研与重复全量测试 | 分级模型路由（`S` / `M` / `L`）+ 前缀缓存最大化 + `tokens_used()` 实测水位熔断 + 路由式规范按需内联 + Work Agent `suggested_commit` 0-Token 复用 |
| **好（方案与代码质量）** | 实施偏离规范、测试未过就送审、自审盲区、遗漏验收项 | 仓库规范前置 + 0-Token 确定性本地门禁 + 独立上下文证据驱动双轴评审（Standards + Spec）+ P0/P1 阻断门禁 + P2 顺手修复闭环 |
| **快（端到端耗时）** | 多轮冷启动、大 Diff 淹没上下文、LLM 汇总耗时 | 0-Token Python Gatekeeper + 生产代码优先分层 Diff 内联 + 单/双会话动态分流 + R2+ 已通过轴跳过与 Scope Lock 增量复审 |

---

## 核心工作流

```text
[Phase 0: 0-Token 确定性预检]
  自动判定 Tier (S/M/L) & Profile (economy/balanced/quality)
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
  ├── Tier S 轻载荷首轮（0<patch<=15KB 且 prod_files<=3）：单 Turn 独立双轴合并（R2+ 平滑回退双 Turn 暖复用）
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

## 分级模型路由

下表为 `balanced`（默认档）的模型路由矩阵：

| 阶段 / 角色 | **Tier S（轻量）** | **Tier M（标准，默认）** | **Tier L（复杂/高危）** | **`run_workflow` 降级映射** |
|---|---|---|---|---|
| **Scout 只读摸底** | — | — | `<=60` 文件命中预检用 0-Token 骨架替代；大仓/`quality` 开 `Gemini Helium (Low)` ×2 并行 | `flash_lite` |
| **Planner 架构规划** | `Gemini Helium (High)` | `Gemini Helium (High)`（高危需求自动升 `Neon Medium`） | `Gemini Neon (High)`（内置 3 条架构自检；`quality` 加 `Neon Medium` 挑刺） | S,M: `flash` / L: `pro` |
| **Work Agent 实施** | `Gemini Helium (Medium)`（全程锁模） | `Gemini Helium (High)`（轻量 P2 ≤2 项自动降档 `Helium Medium` 锁模） | `Gemini Helium (High)`（轻量 P2 ≤2 项同左） | `flash` |
| **Surgeon 卡壳诊断** | `Gemini Neon (Medium)` | `Gemini Neon (High)` | `Gemini Neon (High)` | `pro` |
| **Dual-Axis Reviewer** | `Gemini Neon (Medium)`（轻载荷单 Turn 合并 / 单会话两轮） | `Gemini Neon (High)`（≤35k 单会话两轮 / >35k 或 `>=10` 生产文件双并行） | `Gemini Neon (High)`（按补丁规模动态单会话两轮或双并行；`quality` 固定双并行） | `pro` |
| **P2 复审 (`p2_reviewer`)** | `Gemini Helium (High)` | `Gemini Neon (Medium)` | `Gemini Neon (Medium)` | S: `flash` / M,L: `pro` |
| **Committer 极省收尾** | 优先 `0-token-work-agent`，回退 `Gemini Helium (Low)` | 优先 `0-token-work-agent`，回退 `Gemini Helium (Low)` | 优先 `0-token-work-agent`，回退 `Gemini Helium (Low)` | `flash_lite` |
| **Gatekeeper 汇总** | **0 Token Python** | **0 Token Python** | **0 Token Python** | 0 Token |

> - 同时支持 `profile="economy"`（更激进省额度）与 `profile="quality"`（极致质量），以及 `blocking_policy="P0+P1"`（默认）或 `"P0"`。
> - **通道 A（`run_workflow`）**：使用 `type_name="self"` 直接传入精确模型与思考强度（避开自定义 Agent `model: inherit` 覆盖陷阱，失败自动降级至 `flash_lite`/`flash`/`pro`），并基于 `tokens_used()` 实测上下文水位触发 Checkpoint Clean Reboot。
> - **通道 B（原生 `invoke_subagent` / `agy` CLI）**：直接使用精确模型与思考强度名称（`code-implementer` 默认锁定 `flash`）。

---

## 插件组件一览

| 组件 | 路径 | 职责 |
|---|---|---|
| 插件清单 | `plugin.json` | Antigravity v1 规范清单与版本号单一真相源（SSOT） |
| 主编排技能 | `skills/agy-pdd/SKILL.md` | `/agy-pdd` 全自动闭环入口与防重复调研路由指引 |
| 分阶段技能 | `skills/{plan,impl,review}-handoff/SKILL.md` | `/plan-handoff`、`/impl-handoff`、`/review-handoff` 独立阶段入口 |
| 自定义 Agent | `agents/code-implementer.md`、`agents/planner-reviewer.md`、`agents/pdd-lean-{worker,reviewer,launcher}.md` | 常规锁模 Work/Reviewer 与极简子 Agent / CLI 外壳（剥离默认组件/自定义/MCP，冷启动降 `-86% ~ -96.6%`） |
| 基准测试与基线 | `benchmarks/`、`scripts/benchmark.py` | 零外部依赖双轨基准套件（6 题隔离靶场、3–4 并发加速、隐藏验收、离线轨迹分析与 `v2.2.2-balanced` / `v2.2.1-{balanced,economy,lean}` / `v2.1.6` 脱敏快照） |
| 本地 MCP 服务 | `mcp_config.json` + `scripts/handoff_mcp_server.py` | 零依赖 Python 3 状态机：分级路由、Git 基线、Plan 契约校验、并集合并、按需文档过滤、`cleanup_workflow`/`finalize_workflow` 安全收尾、`agy` CLI 桥接 |
| 生命周期钩子 | `hooks.json` + `scripts/handoff_stop_guard.py` | `Stop` 钩子：动态读取 `tier`/`models`/`blocking_policy` 及托管引擎 PID，阻断未清零的必修复项提前结束（P2 不阻断） |
| 动态工作流引擎 | `scripts/agy_pdd_workflow.py` | 供 `/run-workflow` 运行：全套分级路由 + Phase 0 环境探测 + Phase 3.5 本地门禁 + 分层 Diff 内联 + `tokens_used()` 水位熔断 + 分模型指标落盘 |
| 协议规则 | `rules/handoff-protocol.md` | 命中 `.handoff/**/*.md` 时注入 v2 协议、缓存纪律、证据门槛与 Scope Lock |
| 校验与发布工具 | `scripts/validate_plugin.py`、`scripts/release.py` | 全量结构/E2E 回归校验套件与 SemVer / GitLab Release 自动化发布脚本 |
| 变更日志 | `CHANGELOG.md` | 遵循 Keep a Changelog 规范的完整版本发布历史 |

---

## 安装与验证

### 安装

```bash
git clone https://github.com/carrot1991/agy-pdd.git
cd agy-pdd
./install.sh
```

或手动软链至 `~/.gemini/config/plugins/agy-pdd`。

### 本地验证

```bash
# 运行完整插件结构校验与 E2E 回归测试
python3 scripts/validate_plugin.py

# 检查版本号同步与 CHANGELOG 一致性
python3 scripts/release.py check
```

---

## 快速使用

### 常用入口

- **从需求全自动闭环（自动分级）**：
  ```text
  /agy-pdd <你的开发需求>
  ```
- **已有执行计划，裸输入 `/agy-pdd` 自动跳过规划**：
  当前对话刚通过内置 `/plan` 生成计划（或主会话已完成深度调研与方案澄清），或仓库 `.handoff/.active-workflow.json` 存在未完结且已有 `01-plan-handoff.md` 的任务时，直接输入 `/agy-pdd`（或 `Args = {"task_id": "<id>", "skip_plan": True}`）即可跳过 Phase 1，直达实施 + 本地门禁 + 双轴评审闭环。
- **按阶段独立调用**：`/plan-handoff`（规划）、`/impl-handoff`（实施）、`/review-handoff`（双轴评审）。

### 常用工作流参数（`Args`）

| 分类 | 参数 | 默认值 | 说明 |
|---|---|---|---|
| **分级与策略** | `tier` | `"auto"` | `"auto"` / `"S"` / `"M"` / `"L"` |
| | `profile` | `"balanced"` | `"balanced"` / `"economy"` / `"lean"`（极省主力档）/ `"quality"` |
| | `use_slim_agents` | `"auto"` | 主 Agent 显式控制极简子 Agent（`True`/`False`/`"auto"`）；未传时续跑继承 `state.json`，新任务 `lean`/`economy` 默认 `True`、`balanced`/`quality` 默认 `False`，不可用自动 0-Token 回退 `self` |
| | `extra_constraints` | `""` | 走极简子 Agent 时透传 1–2 句个人全局规则摘要（支持字符串或数组，持久化供续跑继承） |
| | `blocking_policy` | `"P0+P1"` | `"P0+P1"`（默认）或 `"P0"` |
| | `max_rounds` | `3` | 最大评审返工轮次（`lean` 档默认 `2`） |
| **断点与跳过** | `skip_plan` | `False` | 已有计划时跳过 Phase 1 |
| | `skip_impl` | `False` | 已有代码改动时跳过 Phase 1 与首轮 Work Agent，直达本地门禁 + 双轴评审 |
| **本地门禁与评审** | `run_local_gate` | `True` | 开启 Phase 3.5 确定性本地门禁 |
| | `local_gate_timeout_seconds` | `90` | 单条门禁命令超时秒数（含实时进度日志、防死锁与命令自愈） |
| | `inline_diff_max_bytes` | `45000` | 内联 Diff 上限（超限时优先内联生产代码） |
| | `callee_contract_max_chars` | `8000` | Phase 4 0-Token 同仓被调依赖契约预注入预算（AST 解析含 ABC 子类穿透，严格去重，`<= 0` 关闭） |
| | `test_diff_inline_max_bytes` | `6000` | Phase 3.5 全量门禁通过时超大单测 Diff 摘要阈值（含 `skip`/`time.sleep`/删断言反弱化熔断回退原文，`<= 0` 关闭） |
| | `cache_ttl_seconds` | `270` | 持久会话 TTL 上限秒数（`0` 强制立即过期） |
| | `cache_ttl_tiered` | `True` | 默认开启按 `turn_t0` 计龄并按活跃上下文水位分段收紧 TTL（`<80k:150s` / `80k~120k:90s` / `>=120k:60s`） |
| | `context_watermark_tokens` | `140000` | 持久会话常规活跃上下文水位阈值（优先读取本地 `transcript.jsonl`） |
| | `local_gate_fix_watermark_tokens` | `135000` | Phase 3.5 `LocalGateFix` 水位阈值（避开 `>150k` 缓存驱逐悬崖，不被 `140k` 覆盖） |
| | `same_round_turn2_watermark_tokens` | `180000` | 单会话同轮 Turn 2 水位豁免阈值（跨轮仍按 `140000` 约束） |
| | `dual_session_patch_bytes` | `45000` | **生产代码补丁** `prod_patch_bytes` 超阈值时自动分流双会话并行评审（排除测试与纯文档） |
| | `dual_session_raw_patch_bytes` | `120000` | 总原始补丁 `patch_bytes`（含测试与文档）的高水位兜底分流阈值（需同时满足 `prod_patch_bytes >= dual_session_raw_min_prod_patch_bytes`；`<= 0` 关闭） |
| | `dual_session_raw_min_prod_patch_bytes` | `15000` | 触发总补丁兜底分流所需的最小生产补丁字节数（设为 `0` 退化为无条件兜底） |
| | `dual_session_min_files` | `10` | 非 `p2_fix_mode` 首轮**生产文件**数达阈值且生产补丁 `>= dual_session_min_files_prod_patch_bytes` 时自动分流双会话（排除测试与纯文档） |
| | `dual_session_min_files_prod_patch_bytes` | `35000` | 非 `p2_fix_mode` 首轮多生产文件分流的生产补丁字节阈值 |
| | `r1_single_turn_max_bytes` | `15000` | Tier S 首轮 `0 < patch <= 15KB` 且 `prod_files <= r1_single_turn_max_prod_files` 时走单 Turn 独立双轴合并（`<= 0` 关闭） |
| | `r1_single_turn_max_prod_files` | `3` | Tier S R1 单 Turn 合并的最大生产文件数阈值 |
| | `r1_tier_m_single_turn_max_prod_files` | `8` | Tier M（非 `quality`）R1 单 Turn 合并的最大生产文件数阈值 |
| | `r1_tier_m_single_turn_max_prod_bytes` | `30000` | Tier M（非 `quality`）首轮 `prod_patch_bytes <= 30KB`、`prod_files <= 8` 且载荷 `<= 28k` 时走单 Turn 独立双轴合并（`<= 0` 关闭） |
| | `r1_tier_m_single_turn_max_payload_tokens` | `28000` | Tier M R1 单 Turn 合并的最大载荷估算 token 阈值 |
| | `r2_warm_single_turn_max_prod_bytes` | `15000` | R2+ 单会话双轴均需复审且生产增量 `<= 15KB` 时走热会话单 Turn 合并复审（仅单轴需复审时仍走 `Axis Skip`，`<= 0` 关闭） |
| | `target_range_max_total_chars` | `38000` | Work R1 `target_ranges` 0-Token 预注入总字符预算（支持两阶段余量小文件 `COMPLETE` 合并） |
| | `target_range_coalesce_max_lines` | `260` | 小型生产文件在预算余量内整文件合并并标注 `COMPLETE` 的行数上限（`<= 0` 关闭） |
| | `work_callee_max_total_chars` | `10000` | Work R1 独立预算预注入只读依赖契约（合并 Planner `callee_ranges` 与 AST 同仓导入兜底，`<= 0` 关闭） |
| | `p2_light_work_max_items` | `2` | 轻量 `p2_fix_mode` 续跑（选修 `<= 2` 项、非 `quality`、无显式覆盖）自动降档 `Helium Medium` 锁模（`<= 0` 关闭全部 P2 降档） |
| | `p2_light_work_localized_max_items` | `4` | `3–4` 项单点微调 P2（精确行号、`<=30` 行跨度、生产文件 `<=3`、无重构/并发高危词）自动降档 `Helium Medium` 上限 |
| | `recheck_standards_max_chars` | `4000` | 复审轻量化与 `p2_fix_mode` 冷启动前缀的紧凑规范摘要字符预算（低预算按文件配额裁剪，低优文档单行索引） |
| **P2 与收尾** | `p2_fix_all` / `p2_fix_items` | `False` / `[]` | P2 顺手修复续跑闭环（支持 1-based 序号、`P2-N` 与文本匹配） |
| | `p2_reviewer_model` | `""` | 可选覆盖 P2 复审 `p2_reviewer` 独立降档模型（默认按矩阵路由） |
| | `p2_single_turn_max_bytes` | `30000` | `p2_fix_mode` 首轮真实增量 diff ≤30KB 或生产增量 ≤`p2_single_turn_prod_max_bytes` 时走 `single-session-single-turn-combined` 单 Turn 合并双轴复审，超限或 R+1 回退平滑切换 `single-session-two-turn` |
| | `p2_single_turn_prod_max_bytes` | `18000` | `p2_fix_mode` 首轮生产代码净增量字节阈值（避免大体积单测补丁误推入双会话） |
| | `closeout_only` | `False` | 跳过 P2 一键直达 Phase 6 极省收尾（要求状态已 `APPROVED`） |
| | `commit_mode` | `"auto"` | `"auto"`（优先 `0-token-work-agent`）/ `"llm"` / `"template"` |
| | `commit_model` | `""` | 可选覆盖 Phase 6 `committer` 模型（默认 `Gemini Helium (Low)`） |
| | `auto_commit` / `auto_push` / `auto_cleanup` | `True` | Phase 6 自动提交 / 推送 / 清理 `.handoff` 开关 |

---

## 基准测试与效果量化

`agy-pdd` 内置零外部依赖的双轨基准测试体系（详阅 [benchmarks/README.md](benchmarks/README.md)）：
- **轨道 A（固定多模块靶场真跑）**：基于隔离的 Python 零依赖靶场 `ledgerflow`，覆盖 `S-01` / `M-01` / `M-02` / `L-01` 正向开发及 `X-01`（预埋缺陷 Review 检出与 R2 修复）、`X-02`（`skip_plan` 轻量 P2 续跑降档）共 6 题场景，并执行物理隔离隐藏测试 + 规范检查 + 质量一票否决门禁。
- **轨道 B（离线轨迹分析）**：直接解析本机 Antigravity Desktop / CLI 的 `transcript.jsonl` 与 `.handoff/state.json`，量化分模型消耗、Prompt Cache 命中率、前缀对齐率及多权重敏感性折算额度。

### v2.2.2 最新脱敏基线实测对比（历史无评审基线 vs `v2.2.2-balanced` vs `v2.2.1-economy` vs `v2.2.1-lean`）

完整脱敏快照见 [v2.2.2-balanced](benchmarks/baselines/v2.2.2-balanced.md)（[JSON](benchmarks/baselines/v2.2.2-balanced.json)）、[v2.2.1-balanced](benchmarks/baselines/v2.2.1-balanced.md)（[JSON](benchmarks/baselines/v2.2.1-balanced.json)）、[v2.2.1-economy](benchmarks/baselines/v2.2.1-economy.md)（[JSON](benchmarks/baselines/v2.2.1-economy.json)）、[v2.2.1-lean](benchmarks/baselines/v2.2.1-lean.md)（[JSON](benchmarks/baselines/v2.2.1-lean.json)），历史无评审基线保留自 [v2.1.6](benchmarks/baselines/v2.1.6.md)（[JSON](benchmarks/baselines/v2.1.6.json)）；全部 100% 命中真实 `transcript.jsonl` 精确归因：

| 场景 | Tier | `baseline:neon-high`（历史无评审基线） | **`v2.2.2-balanced`**（最新默认主 Agent 行为启用 slim） | **`v2.2.1-economy`**（省额平衡档） | **`v2.2.1-lean`**（极省主力档） | `v2.2.2-bal` 较基线 | `v2.2.2-bal` 较 `v2.2.1-bal` | `lean` 较基线 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `S-01-tier-s-bugfix` | S | PASS · 457.4k (`103.8s`) | **PASS · 186.5k** (`74.1s`) | **PASS · 137.9k** (`76.4s`) | **PASS · 65.9k** (`35.8s`) | **`-59.2%`** | **`-12.1%`** | **`-85.6%`** |
| `M-01-tier-m-light` | M | PASS · 565.0k (`142.2s`) | **PASS · 273.7k** (`117.0s`) | **PASS · 287.1k** (`106.2s`) | **PASS · 116.0k** (`61.5s`) | **`-51.5%`** | **`-16.5%`** | **`-79.5%`** |
| `M-02-tier-m-heavy` | M | PASS · 969.9k (`234.0s`) | **PASS · 579.8k** (`228.0s`) | **PASS · 629.6k** (`200.3s`) | **PASS · 412.4k** (`144.9s`) | **`-40.2%`** | **`-52.0%`** | **`-57.5%`** |
| `L-01-tier-l-arch` | L | PASS · 1,250.3k (`314.0s`) | **PASS · 1,162.1k** (`366.2s`) | **PASS · 986.5k** (`320.5s`) | **PASS · 726.6k** (`255.4s`) | **`-7.0%`** | `+6.8%`* | **`-41.9%`** |
| **正向 4 题合计** | — | **4/4 · 3,242.6k** (`794s`) | **4/4 · 2,202.2k** (`785s`) | **4/4 · 2,041.2k** (`703s`) | **4/4 · 1,320.8k** (`498s`) | **`-32.1%`** | **`-22.3%`** | **`-59.3%`** |
| `X-01-review-r2-defect` | X（专项） | — | **PASS · 347.2k** (`131.7s`) | **PASS · 358.4k** (`124.3s`) | **PASS · 280.1k** (`99.7s`) | — | **`-30.8%`** | `-19.3%` *(较 bal)* |
| `X-02-skip-plan-p2-fix` | X（专项） | — | **PASS · 99.0k** (`36.7s`) | **PASS · 77.5k** (`38.4s`) | **PASS · 43.9k** (`28.8s`) | — | **`-6.7%`** | `-55.6%` *(较 bal)* |
| **全量 6 题合计** | — | — | **6/6 · 2,648.4k** (`954s` · `0 reboots`) | **6/6 · 2,477.1k** (`866s` · `0 reboots`) | **6/6 · 1,644.9k** (`626s` · `0 reboots`) | — | **`-23.1%`** | **`-37.9%`** *(较 bal)* |

> - **`balanced` slim 判定说明**：按 `skills/agy-pdd/SKILL.md` 默认主 Agent 判定清单，基准靶场 `ledgerflow` 全量 6 题均为纯本地代码闭环（零外部 MCP / 联网 / 浏览器依赖），主 Agent 默认显式启用 `use_slim_agents=true`（CLI 外壳 `pdd-lean-launcher` + `helium-low`）。
> - \*注：`v2.2.2-balanced` 的 `L-01` 在 R1 拦截并修复了 1 项真实 P0（2 轮闭环），但仍比无评审基线低 `-7.0%` 且 `Neon High` 消耗低于 `v2.2.1` 单轮运行。
> - **质量与敏感性一致性**：三档全量 **18/18（`6/6` + `6/6` + `6/6`）PASS**、`X-01` P0/P1 召回率 **`100%`** 且 **`0 reboots`**；正向 4 题较历史无评审基线（`v2.1.6` 保留未重跑）在 3 组权重配置下方向 **100% 一致**：
>   - **`v2.2.2-balanced`**：较无评审基线降耗 **`-32.1%`**（`standard` `-32.1%` / `conservative_cache` `-26.3%` / `high_output_premium` `-37.9%`），**4 题单题成本全部低于无评审基线**，端到端总耗时还更快 **`-1.1%`**（`794s → 785s`）；较 `v2.2.1-balanced` 全量 6 题再降 **`-23.1%`**（`standard` `-23.1%` / `conservative_cache` `-21.8%` / `high_output_premium` `-24.3%`）、提速 **`-21.2%`**（`1,210s → 954s`），并在 `M-01` / `M-02` / `X-01` 上反超 `v2.2.1-economy`；
>   - **`v2.2.1-economy`**：较无评审基线降耗 **`-37.1%`**（`standard` `-37.1%` / `conservative_cache` `-35.7%` / `high_output_premium` `-41.1%`），端到端提速 **`-11.4%`**（`794s → 703s`），全量 6 题较 `v2.2.2-balanced` 略省 **`-6.5%`**；
>   - **`v2.2.1-lean`**：较无评审基线降耗 **`-59.3%`**（`standard` `-59.3%` / `conservative_cache` `-48.7%` / `high_output_premium` `-66.6%`），端到端提速 **`-37.3%`**（`794s → 498s`），全量 6 题较 `v2.2.2-balanced` 再降 **`-37.9%`**、提速 **`-34.4%`**。

### 本地复现与离线分析

```bash
# 查看全部基准场景与套件
python3 scripts/benchmark.py list

# 按 4 并发加速执行全量回归测试（支持 --workers / -j，建议 3–4）
python3 scripts/benchmark.py run --suite core --arms pdd:lean --workers 4
python3 scripts/benchmark.py run --suite core --arms pdd:economy --workers 4
python3 scripts/benchmark.py run --suite core --arms pdd:balanced:override=use_slim_agents=true --pdd-wrapper-model helium-low --workers 4

# 对比 v2.2.1-balanced 与 v2.2.2-balanced 及跨档位脱敏基线快照
python3 scripts/benchmark.py compare --before benchmarks/baselines/v2.2.1-balanced.json --after benchmarks/baselines/v2.2.2-balanced.json
python3 scripts/benchmark.py compare --before benchmarks/baselines/v2.2.2-balanced.json --after benchmarks/baselines/v2.2.1-economy.json --before-arm pdd:balanced:override=use_slim_agents=true --after-arm pdd:economy
python3 scripts/benchmark.py compare --before benchmarks/baselines/v2.2.2-balanced.json --after benchmarks/baselines/v2.2.1-lean.json --before-arm pdd:balanced:override=use_slim_agents=true --after-arm pdd:lean

# 离线分析本机近期 Antigravity 历史会话（0 Token，只读脱敏）
python3 scripts/benchmark.py analyze --local --recent 10
```

---

## 版本管理与发布

本项目遵循 **[语义化版本（SemVer 2.0.0）](https://semver.org/lang/zh-CN/)** 与 **[Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)** 规范：

- **单一真相源**：`plugin.json` 的 `version` 字段为唯一版本源；`handoff_mcp_server.py` 运行时自动读取，`validate_plugin.py` 与 `release.py` 自动校验所有入口文件、README 徽章与 `CHANGELOG.md` 同步一致。
- **GitLab 呈现约定**：GitLab 项目描述不硬编码版本号，版本演进统一通过 [CHANGELOG.md](CHANGELOG.md)、[GitLab Tags](https://github.com/carrot1991/agy-pdd/-/tags) 与 [GitLab Releases](https://github.com/carrot1991/agy-pdd/-/releases) 维护与展示。

### 标准发版流程

```bash
# 1. 一键升级版本号（支持 patch | minor | major | X.Y.Z），同步更新全部文件与 CHANGELOG 骨架
python3 scripts/release.py bump patch

# 2. 补充 CHANGELOG.md 中新版本的变更条目（及 README.md 摘要）

# 3. 执行版本一致性检查与全量 E2E 校验
python3 scripts/release.py check

# 4. 提交改动后一键打 Tag、推送并在 GitLab 创建/更新对应 Release
python3 scripts/release.py publish

# 如需将本地历史 tags 批量补齐同步至 GitLab Releases：
python3 scripts/release.py sync-gitlab-releases
```

---

## 更新日志

完整变更记录请查看 [CHANGELOG.md](CHANGELOG.md) 或 [GitLab Releases](https://github.com/carrot1991/agy-pdd/-/releases)。

### v2.2.2（最新）

**核心发布亮点**
- **Tier M `balanced` 五项零降质高杠杆降本提速（方案 1–5）**：放宽 Tier M 单 Turn 双轴合并（`8` 生产文件 / `30KB` / `28k` 载荷）与热会话 R2 单 Turn 合并复审；新增 0-Token 同仓被调契约预注入（AST + ABC 子类穿透）、带反弱化熔断的超大单测 Diff 摘要与 Reviewer 两段式单轮补读纪律；将跨层原子性契约自检左移至多文件/状态变更 Tier M Planner 与 Work R1，并支持可选 `callee_ranges` + AST 兜底只读预注入；R2+ 改为逐文件真实源码增量 Diff 消灭 Diff-of-Diff；Work R1 启用两阶段余量小文件 `COMPLETE` 整文件合并、唯一 `edit_file` 锚点及非 `quality` `impl_markdown=""` 0-Token 渲染。
- **`v2.2.2-balanced` 实测全量降耗 `-23.1%`、提速 `-21.2%`，正向 4 题全面反超无评审基线**：`6/6 PASS`、`0 reboots`、`X-01` P0/P1 缺陷召回率 `100%`；`M-02-tier-m-heavy` 首次在 `balanced` 档实现 R1 一次过审（`-52.0%` Eq Tokens、`-48.0%` 耗时），`X-01` 降耗 `-30.8%`；正向 4 题在保留完整 `Neon High` 独立双轴评审的前提下全部单题低于无评审裸奔 `baseline:neon-high`，合计省 **`-32.1%`** 且总耗时更快 **`-1.1%`**。
- **基准引擎并发加速 + 32 组 E2E / 80 项基准单测全绿**：`scripts/benchmark.py run` 支持 `--workers` 多线程隔离并发回归，`scripts/validate_plugin.py` 扩展至 32 组全链路校验。

<details>
<summary>查看历史版本摘要（v2.0.0 - v2.2.1）</summary>

- **v2.2.1**：`balanced` 评审 `markdown_report` 0-Token 渲染与内联清单防重读、`oop_files` 跨轮记忆与 10 文件/35KB 双会话门槛、Tier M 非高危 `Helium High` 规划、`fast_unit` 禁 `time.sleep` AST 门禁与纯测试 R2+ 降档；Tier L 默认关闭独立 Plan Critic（内置 3 条架构自检）、中小仓 0-Token 骨架替代 Scout、按规模动态单会话两轮；`lean` 档高危熔断加固与 Tier L 升 `Neon High`。

- **v2.2.0**：推出 `lean` 极省主力档（单桶锁模、S/M 单会话 `Plan-Then-Act`、`gate-only-skip-review` 免审直通）、全档位 Phase 3.5 0-Token Python AST 静态门禁、Stage 3 极简子 Agent 冷启动压缩体系（`pdd-lean-worker`/`reviewer`/`launcher`，冷启压降 `-86% ~ -96.6%`）、双轨基准测试体系 `benchmarks/`、`initial_dirty_hashes` 并发脏工作区重叠守卫与跨会话前缀缓存治理。

- **v2.1.6**：按 `turn_t0` 计龄与活跃水位分段 TTL（`cache_ttl_tiered=True`）；放宽 Tier M 单会话双轮复审路由（`45KB` 生产补丁 / `120KB` 兜底）；跨轮 P2 行号偏移去重与测试 Fixture 密钥门禁分段豁免。

- **v2.1.5**：R1/P2 单 Turn 独立双轴合并（Tier S + Tier M 轻生产改动 + P2 轻增量）；生产补丁分流；`transcript.jsonl` 实测水位（140k/135k）；冷重启 `±40` 行源码摘录；轻量 P2 单点微调自动降档 `Helium Medium`；门禁命令自愈、跨轴 `[Standards+Spec]` 合并与 `obs(calls/cold_start_in/eff_in)` 观测口径补齐。

- **v2.1.4**：R2+/P2 复审轻量化冷启动前缀与 Turn 2 增量去重；核心规范 18KB 预算 + 截断目录索引；TTL=270s 调优与 `p2_reviewer` 独立降档；Tier M/S Planner 精确 `file:start-end` 行号锚点下沉。
- **v2.1.3**：冻结各 Phase 实际执行模型精确归因 `by_model`；对齐 `p2_issues` 纯字符串 Schema；收紧 Tier L 升级规则；Phase 6 优先 0-Token 复用 Work Agent `suggested_commit`；安全展开路由式规范文档；Scout→Planner 去重读；引入 `CHANGELOG.md` 与 `scripts/release.py`。

- **v2.1.2**：Phase 4 共享静态前缀注入本地门禁详情，约束 Reviewer 定向读取函数上下文与复用门禁结果；`by_model` 补齐 `cache_hit_rate` 并在 `FINAL_SUMMARY` 追加分模型明细。
- **v2.1.1**：新增 Stop Hook 托管引擎 PID 存活保护；R2+ Scope Lock 默认继承前轮遗留 P2；支持同轮 Turn 2 水位豁免（180k）与大补丁（>80KB）自动双会话分流；`economy` 档默认 0-Token 提交模板。
- **v2.1.0**：推出 Phase 6 极省模型自动收尾（安全提交 + 自动推送 + 清理 `.handoff`）、P2 暂停决策与顺手修复续跑闭环，以及 MCP `cleanup_workflow`/`finalize_workflow` 工具。
- **v2.0.3**：根治 `run_workflow` 模型降档被 `model: inherit` 覆盖问题；Phase 3.5 本地门禁支持实时进度、90s 超时、防死锁与命令自愈；新增 `skip_impl=True` 断点续跑。
- **v2.0.2**：防子代理残留后台任务阻塞工作流回收；统一品牌为 `agy-pdd` 并更换透明圆角 `assets/logo.png`。
- **v2.0.1**：修复 `run_workflow` 分级路由与长文本误升 L 级；接入 `tokens_used()` 实测水位；生产代码优先分层 Diff 内联；Phase 0 构建环境探测。
- **v2.0.0**：重构为 Cache-First、Tier-Routed（S/M/L）、0-Token 本地门禁与 0-Token Python Gatekeeper 双轴评审闭环架构。

</details>

---

## 协议与链接

- **开源协议**：MIT License
- **代码仓库**：[GitLab · carrot1991/agy-pdd](https://github.com/carrot1991/agy-pdd)
- **版本发布**：[GitLab Releases](https://github.com/carrot1991/agy-pdd/-/releases) · [GitLab Tags](https://github.com/carrot1991/agy-pdd/-/tags) · [CHANGELOG.md](CHANGELOG.md)
