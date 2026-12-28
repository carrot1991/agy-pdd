---
name: agy-pdd
description: >-
  AGY PDD（反重力拼多多 · 快/好/省）: Orchestrate the cache-first, tier-routed (S/M/L),
  context-budgeted Plan -> Work Agent Implement -> 0-Token Local Quality Gate -> Independent
  Dual-Axis Code Review (0-Token Python Gatekeeper, TTL/watermark cache reuse, R2+ incremental
  re-review) & P0/P1 Fix Loop workflow. Use when the user runs /agy-pdd or asks to automate
  planning, implementation, independent dual-axis review, and P0/P1-gated fix loops.
---

# AGY PDD（反重力拼多多 · 快/好/省）自动化研发闭环工作流（v2.2.3）

当用户触发 `/agy-pdd <需求描述>` 时，按「**省（分级模型路由 + 前缀缓存最大化 + 实测水位熔断）> 好（规范前置 + 0-Token 本地门禁 + 证据驱动双轴评审）> 快（0-Token Gatekeeper + 生产优先分层 Diff + 动态单/双会话 + 增量复审）**」架构执行全自动闭环。

## 分级模型路由与缓存/窗口约定

工作流支持 `tier`（`auto` | `S` | `M` | `L`）与 `profile`（`balanced` 默认 | `economy` | `lean` 极省主力档 | `quality`）；除默认 `/agy-pdd`（`balanced`）外，也可直接使用快捷指令 `/agy-pdd-lean`、`/agy-pdd-economy`、`/agy-pdd-quality` 显式锁定对应档位：

| 阶段 / 策略 | **Tier S（轻量改动）** | **Tier M（标准功能，默认）** | **Tier L（复杂/高危）** |
|---|---|---|---|
| **Phase 1: 规划** | `Gemini Helium (High)`（禁跑全量基线、禁读大单测正文、硬目标 `<=3.5k`、可选 `target_ranges`） | `Gemini Helium (High)`（高危需求自动升 `Neon Medium`；同左） | `Neon (High)` 规划（硬目标 `<=4.5k` + 内置 3 条架构自检；`<=60` 文件命中预检用 0-Token 骨架替代 Scout；`quality` 开并行 Scout + `Neon Medium` 挑刺） |
| **Phase 2-3: Work Agent** | `Gemini Helium (Medium)` **锁模**（规范 `work_standards_max_chars=8000` + R1 `target_ranges` 预注入 `±15L`/14k/38k 与小生产文件余量 `COMPLETE` 整文件合并/未注入清单 + 非 `quality` `impl_markdown=""` 0-Token 渲染 + 冷重启/P2 长规划压缩 AC 摘要） | `Gemini Helium (High)` **锁模**（同左；轻量 P2 `<=2` 或 `<=4` 单点微调自动降档 `Helium Medium`） | `Gemini Helium (High)` **锁模**（可选 `parallel_groups` 并行；其余同左） |
| **Phase 3.5: 本地门禁** | **0-Token 分层/并行门禁**（`local_gate_mode="auto"`：快门禁同步 + 额外全量超 `10s` 与 Review 并行保 TTL、`APPROVED` 前汇合可 VETO、`CHANGES_REQUESTED` 取消在途；含 `unittest -k`/密钥/`failed_verify_cmd_sigs` 黑名单） | 同左 | 同左 |
| **Phase 4 R1: 独立双轴评审** | 载荷 ≤35k 且 `0 < patch_bytes <= 15KB && prod_files <= 3`：`single-session-single-turn-combined`（`Neon Medium`，R2+ 单轴失败走双 Turn 跳过、双轴均需复审且小增量走热单 Turn 合并）；其余 ≤35k：单会话两轮（`<200s` 保 `270s` TTL） | 非 `quality` 且载荷 ≤28k、`prod_files <= 8`、`prod_patch_bytes <= 30KB`：单 Turn 合并；其余 ≤35k：单会话两轮（`Neon High`，Turn 2 ~90% 缓存）；载荷 >35k、`prod_patch_bytes > 45KB`（或 `patch_bytes > 120KB && prod_patch_bytes >= 15KB`）或首轮 `prod_files >= 10 && prod_patch_bytes >= 35KB` 拆双并行 | `balanced` 同左按补丁规模动态路由（中小补丁 `Neon High` 单会话两轮，大补丁拆双并行）；`quality` 固定 `Neon High` ×2 双并行 |
| **Phase 4: Gatekeeper 汇总** | **0-Token Python 确定性合并与落盘**（跨轴 `<=5` 行 `[Standards+Spec]` 去重合并） | 同左 | 同左 |
| **Phase 4 R2+: 增量复审** | 复用 R1 评审会话（TTL<270s 且 水位<140k）+ 已 PASS 单轴跳过 + Scope Lock | 同左（超限 Checkpoint 重启并预注入 ±40 行源码） | 同左；持续 P0 触发短上下文 `Neon` Surgeon |
| **Phase 4 P2 复审 (`p2_reviewer`)** | `Helium (High)`（`economy`: `Helium Medium`；`quality`: `Neon Medium`） | `Neon (Medium)`（`economy`: `Helium High`；`quality`: `Neon High`） | `Neon (Medium)`（`quality`: `Neon High`） |
| **Phase 4 P2 单 Turn 合并** | 首轮真实增量 `<= 30KB`（`p2_single_turn_max_bytes`）或生产净增量 `<= 18KB`（`p2_single_turn_prod_max_bytes`）且非 L 级走 `single-session-single-turn-combined`；超限/R+1 回退 `single-session-two-turn` | 同左 | L 级保持 `dual-session-parallel` |
| **Phase 6: 极省收尾 (`committer`)** | `commit_mode="auto"` 优先 0-Token 复用 `suggested_commit`（`0-token-work-agent`）；缺失时 `economy` 走 `0-token-template`，其余 1-shot `Helium (Low)` + 0-Token 安全提交/推送/清理 | 同左 | 同左 |

> **关键缓存纪律**：持久 Work Agent 与独立 Reviewer 严禁中途切模；TTL 以 `idle = now_ts - last_active_ts` 为主判据（日志附基于 `turn_t0` 的 `prefix_age`），默认 `cache_ttl_tiered=True` 分段收紧（`ctx < 80k` → `240s`、`80k–120k` → `210s`、`>= 120k` → `150s`，上限 `270s`）；`idle >= eff_ttl` 或活跃上下文（优先读 `transcript.jsonl`）`>= 140k`（`LocalGateFix` 为 `135k`）触发 **Checkpoint Clean Reboot**（预注入 `±40` 行源码，禁无界整文件重读）。R2+ 双会话均过期且 `0 < inc_prod_bytes <= r2_reboot_single_turn_max_prod_bytes`（`15000`）时收敛为单 Turn 合并复审。跨会话通过 `state["model_last_active_at"]` 在 `cross_session_prefix_cache_ttl_seconds=180` 内保活/复用同族温热系统前缀缓存（跳过轻量 P2 Work 冷降档、复用温热同族 `p2_reviewer`/`Plan Critic`/Phase 6 Committer，不跨族、不降质、不覆盖显式指定；实测首轮缓存记入 `cold_start_cache`）。Reviewer 优先复用内联 Diff、新增文件 `COMPLETE`/索引与生产函数上下文，禁重复 `git status`/`git branch`/`git log`/`ls` 或已通过/并行门禁命令，单轮批量探查压至 `<200s` 保 `270s` TTL。
>
> **通道模型路由与极简子 Agent**：通道 A（`run_workflow`）支持在 `type_name="self"` 与极简子 Agent（`pdd-lean-worker` / `pdd-lean-reviewer`，开启 `excludeDefaultComponents: true`、`inheritCustomizations: false`、`inheritMcp: false` 且省略 `model:` 字段，实测冷启动压缩 `-86% ~ -89%` 且精确服从 `model=` 参数）之间按任务动态路由，不可用时自动 0-Token 回退 `self` 并支持模型降级 `flash_lite`/`flash`/`pro`。

## 执行步骤

> **铁律（严禁绕过编排闭环）**：用户通过 `/agy-pdd`（或 `/agy-pdd-*`）发起任务即要求走完整闭环（锁模实施 + 本地门禁 + 独立双轴评审 + 自动收尾），**严禁**主会话直接用 `write_file`/`edit_file`/`apply_edits` 替代 `run_workflow` 实施。遇「先评审/评估，没问题就实施验证」类复合指令时：主会话仅做轻量评估（不合理则中止回复）；**判定可实施后立即停止在主会话改文件**——满足下方 B2 条件则按 B2 一步直传 `plan_content` 调 `run_workflow`，否则直接调 `run_workflow` 从头启动。

### 0. 判断起点（支持裸输入 `/agy-pdd` 自动跳过规划）
- **起点 0（用户仅输入 `/agy-pdd`，未附带新需求文本）**——按以下优先级自动判定：
  1. **先检查当前对话上下文**：若刚刚已生成执行计划（例如内置 `/plan` 输出或用户刚确认的实施方案），直接执行下方「情况 B2」自动落盘 `01-plan-handoff.md` 并以 `skip_plan=True` 启动（**自动跳过 Phase 1 规划**，不要再追问需求）。
  2. **再检查仓库活跃工作流**：调用 `get_workflow_state(include_docs=False)`（或读取 `.handoff/.active-workflow.json`）；若存在**未完结（`status != "APPROVED"`）且已有 `01-plan-handoff.md`** 的任务，直接以 `Args = {}`（或显式传入该 `task_id` 与 `skip_plan=True`）启动通道 A（**自动跳过 Phase 1 规划**）。
  3. **两者均无**：再向用户询问具体开发需求，进入起点 A。
- **起点 A（带新需求文本，无既有计划，从头规划）**：
  - **避免主会话与 Planner 双倍调研**：若需求来自外部文档/链接（如 Confluence/Figma），主会话**仅提取原始需求文本**（不要在主会话大范围读源码），直接进入通道 A 交给 Phase 1 Planner 一次性完成代码调研与规划。
  - **B2 复用硬判定清单（满足以下 3 条时必须优先走情况 B2，跳过冷启 Planner）**：
    1. 主会话已读核心目标文件并定位根因与方案；
    2. 预计改动文件 `≤ 10` 个；
    3. 无需大规模全仓未知探索。
    同时满足时直接转入下方「情况 B2」由主会话合成 `01-plan-handoff.md` 并以 `skip_plan=True` 启动通道 A，禁止再冷启完整 Planner 重复读同一批文件。
  - **>150k 高水位提醒与 B2 止损纪律**：若主会话上下文已 `> 150k`：
    - **命中 B2 复用时**：至多允许 **≤ 1 轮** 极简补读后立即落盘 `01-plan-handoff.md`（正文务必一次写齐 `AC-1, AC-2...` 编号验收标准，避免契约打回在高水位白烧整轮）；若仍需 `> 1 轮` 源码调研，禁止在高水位父会话继续空转，应提示先 `/compact` 或仅传紧凑事实摘要交给独立低水位 `Neon Medium` Planner。
    - **未命中 B2、需从头规划时**：请提示在合适时机执行 `/compact` 或仅向 `requirement` 传递紧凑事实摘要，避免高水位空转。
  - **无需自读工作流脚本或大范围通读 `agent-rules/`**：Phase 0 会自动完成 `state.json` 初始化、`git_baseline` 采集（记录 `base_head`、`initial_dirty_files` 与内容哈希 `initial_dirty_hashes`，隔离未触碰的无关脏改动）、仓库规范扫描（含安全展开 `AGENTS.md` / `CLAUDE.md` 引用的 `agent-rules/*.md` 相对规范）与构建环境探测（如 JDK/Maven/Node/Python 版本提示），主会话**勿提前大范围通读 `agent-rules/`**，直接传 `Args` 启动即可。
  - **并发脏工作区重叠守卫（防漏提交）**：当初始脏文件被本任务二次修改（内容 SHA-256 哈希变化，含修改/删除/重建/未跟踪更新），或并发提交导致 `HEAD` 相对 `base_head` 漂移后重叠文件被重新修改（含旧基线缺 `initial_dirty_hashes` 或改回同字节边界）时，引擎自动纳入评审、密钥守卫与暂存提交，并输出 `overlap_included_files` 诊断；未触碰的无关脏文件持续隔离。
  - 明确为标准改动时可直接指定 `tier="M"`；常用参数：`Args = {"requirement": "<用户需求>", "tier": "auto", "profile": "balanced", "max_rounds": 3}`。
- **起点 B（已有执行计划，跳过规划直达实施 + 本地门禁 + 双轴评审闭环）**：
  - **情况 B1：已有 `.handoff/<task-id>/01-plan-handoff.md`**（例如已通过 `/plan-handoff` 生成）：
    直接以 `Args = {}`（自动匹配活跃未完结任务）或 `Args = {"task_id": "<task-id>", "skip_plan": True, "max_rounds": 3}` 启动通道 A。
  - **情况 B2：已有对话中的执行计划（如内置 `/plan`）、满足上述 B2 三条硬判定或外部 Markdown 计划**：
    直接 **1 步调用 `run_workflow`** 传 `plan_content`（免主会话读 MCP schema 与 `init_workflow`+`save_plan_handoff` 往返；Phase 0 0-Token 完成基线采集、契约校验与 `01-plan-handoff.md` 落盘；通道 B/C 仍兼容旧版 MCP）：
    `Args = {"requirement": "<摘要>", "plan_content": "<必含 AC-1, AC-2...>", "planned_files": [...], "fast_verify_commands": [...], "full_verify_commands": [...], "target_ranges": [...], "tier": "auto", "profile": "balanced", "max_rounds": 3, "use_slim_agents": <True|False>}`（新建标 `new:`，命令可执行无占位符）。

### 1. 选择执行通道

#### 通道 A（推荐，全自动 + 0-Token Gatekeeper + 缓存/水位治理）：Dynamic Workflow 编排
通过 `run_workflow` 执行本插件脚本 `scripts/agy_pdd_workflow.py`：
- 从头规划：`Args = {"requirement": "<用户需求>", "tier": "auto", "profile": "balanced", "max_rounds": 3}`
- B2 一键直达（免 MCP 往返）：`Args = {"requirement": "<摘要>", "plan_content": "<含 AC-1, AC-2...>", "planned_files": [...], "fast_verify_commands": [...], "full_verify_commands": [...], "use_slim_agents": True}`
- 已有计划文件直达闭环：`Args = {"task_id": "<task-id>", "skip_plan": True, "max_rounds": 3}`
- 已有代码断点续跑（跳过规划与首轮实施，直达 Phase 3.5 本地门禁 + 双轴评审）：`Args = {"task_id": "<task-id>", "skip_impl": True, "max_rounds": 3}`
- **P2 顺手修复续跑闭环**（针对已 `APPROVED` 且存在 P2 的活跃任务，复用原 `git_baseline` 与顺延轮次 → 本地门禁 → 范围锁定双轴复审 → 自动 Phase 6 收尾）：
  - 修复全部 P2：`Args = {"task_id": "<task-id>", "p2_fix_all": True}`
  - 修复指定 P2：`Args = {"task_id": "<task-id>", "p2_fix_items": [1, "P2-3"]}`（支持 1-based 序号、`P2-N`、精确/子串文本）
- **跳过 P2 一键极省收尾**（跳过 Phase 1–5，要求状态已 `APPROVED`，仅 1 次 `Helium Low` 提交/推送/清理）：`Args = {"task_id": "<task-id>", "closeout_only": True}`
- 常用可调参数（完整语义见 `rules/handoff-protocol.md`）：
  - `workspace_root`（可选，兼容 `workspace_path`）：跨仓目标路径（优先于 `Cwd` 与 `WORKSPACES[0]`；跨仓时自动注入 `[Cross-Workspace Mode]` 护栏）。
  - `tier`: `"auto"` / `"S"` / `"M"` / `"L"`；`profile`: `"balanced"` / `"economy"` / `"lean"` / `"quality"`；`blocking_policy`: `"P0+P1"`（默认）/ `"P0"`
  - **`use_slim_agents` 主 Agent 零调研判定清单（最高优先级；`balanced` 等新任务启动 `run_workflow` 时必须显式传入 `True`/`False`，勿省略或依赖 `"auto"`）**：
    - **传 `True`（纯本地代码闭环，含 `balanced` 下大多数纯代码任务）**：需求只在当前仓库读/写代码与跑命令测试；若涉及外部文档（Confluence/Figma/日志等），已由主会话先提取完摘要写入 `requirement` 或 `01-plan-handoff.md`。
    - **传 `False`（需完整工具/规则生态）**：子 Agent 执行途中仍需主动调用 MCP（如 Doris/Apollo/GitLab/知识图谱）、联网检索（`search_web`）、浏览器或特定外部 Skill，或任务强依赖未写入仓库 `AGENTS.md` 的个人全局规则。
    - **全局规则补齐（`extra_constraints`）**：判定走 `use_slim_agents=True` 但当前任务命中某条个人全局规则（如「本次改了对外 API 模块，最后需执行 Maven deploy」）时，将该 1–2 句规则摘要传入 `Args["extra_constraints"]`（或并入 `requirement`），不足 100 tokens 即可透传给规划/实施/评审全部极简子 Agent（并自动持久化供续跑继承）。
    - **兜底、继承与外壳边界**：脚本内的 `"auto"` 仅为静态兜底（**不会**反向触发主 Agent 决策）——未传或传 `"auto"` 时，续跑任务优先继承 `state["context_policy"]["use_slim_agents"]`（防 `skip_impl`/`p2_fix_all` 模式漂移），新任务按 `profile` 默认（`lean`/`economy` → `True`，`balanced`/`quality` → `False`）；运行期若环境未注册极简 Agent，自动 0-Token 静默回退 `type_name="self"`（`slim_agents_source="fallback_self"`）。Desktop App / IDE / 默认 CLI 主会话可自由传 `True`/`False`；仅 CLI 自动化/评测挂载 `--agent pdd-lean-launcher` 极简外壳时内部无法回退 `self`，故该外壳仅在 `use_slim_agents=True` 场景挂载。
  - **`lean` 极省主力档（目标降耗 ~75%）**：单桶锁模（S 全员 `Helium Medium`、M 全员 `Helium High`、L `Helium High` 轻规划/实施 + `Neon High` 单 Turn 审与 Surgeon），默认 `enable_scouts=False`、`enable_plan_critique=False`、`plan_max_chars=2500`、`inline_plan_mode="auto"`（S 级与明确需求 M 级 0-Token 预注测试命令与目标文件骨架直通单会话 `Plan-Then-Act`；命中高危并发/安全需求词自动回退 Phase 1 轻规划）、`lean_review_policy="auto"`（S/M轻/局部 P2 满足全量测试 + 0-Token AST 静态门禁全绿且无高危并发/安全信号时走 `gate-only-skip-review`，命中高危信号时 S/M 熔断升级 `Neon Medium`、L 级升级 `Neon High` 单 Turn `LEAN_DEFECT_REVIEW_SCHEMA`）、`collect_p2=False`、`max_rounds=2`、Phase 6 兜底 `0-token-template`；全档位默认开启 `enable_static_ast_gate=True`（Phase 3.5 0-Token AST 静态检查新增生产代码裸 `except:`、静默吞异常、未脱敏密钥输出，`skip_impl=True` 自动进入 `audit_collect` 合并入 `03-review-r1.md`）。
  - `run_local_gate`: `True`；`local_gate_mode`: `"auto"`（快门禁同步 + 额外全量超宽限与 Review 并行保 TTL，APPROVED 前汇合/VETO，CHANGES_REQUESTED 取消在途）/ `"serial"`；`local_gate_parallel_grace_seconds`: `10.0`；`local_gate_timeout_seconds`: `90`；`enable_local_gate_env_blocker_memory`: `True`（环境阻塞 Surgeon 核验 + 指纹跨轮记忆 + 零进展熔断，`lean` 不免审）
  - `inline_diff_max_bytes`: `45000`（超限生产优先内联）；`new_file_inline_max_chars`: `24000`（`<=24k` `COMPLETE` 完整内联禁重读，`>24k` 仅符号索引）；`prod_func_context_max_chars`: `16000`（生产变更函数完整体预注入，`<=0` 关闭）；`callee_contract_max_chars`: `8000`（0-Token 同仓被调依赖契约预注入，支持 ABC 穿透，`<=0` 关闭）；`test_diff_inline_max_bytes`: `6000`（门禁全绿时超大单测 Diff 摘要阈值，含反弱化熔断回退原文，`<=0` 关闭）
  - `force_dual_session_review`: `False`（默认按载荷 >35k、`prod_patch_bytes > 45KB`、`patch_bytes > 120KB && prod_patch_bytes >= 15KB` 或首轮 `prod_files >= 10 && prod_patch_bytes >= 35KB` 拆双并行；评审 `markdown_report` 由 0-Token Gatekeeper 自动渲染，跨轮记忆已审批 `oop_files`，纯测试 R2+ 增量复审自动降档）
  - `auto_commit`: `True`；`auto_push`: `True`；`auto_cleanup`: `True`；`commit_mode`: `"auto"`（优先 `0-token-work-agent`，回退 `0-token-template` 或 `Helium Low`）/ `"llm"` / `"template"`；`commit_model`: `""`；`p2_reviewer_model`: `""`
  - `p2_single_turn_max_bytes`: `30000`、`p2_single_turn_prod_max_bytes`: `18000`（P2 首轮单 Turn 双轴合并阈值）；`p2_light_work_max_items`: `2`、`p2_light_work_localized_max_items`: `4`（轻量 P2 Work 自动降档阈值）
  - `cache_ttl_seconds`: `270`、`cache_ttl_tiered`: `True`（`240s`/`210s`/`150s`，日志附 `turn_t0` `prefix_age`）；`cross_session_prefix_cache_ttl_seconds`: `180`（跨会话同族系统前缀缓存保活/复用窗口，`<=0` 关闭）；`context_watermark_tokens`: `140000`、`local_gate_fix_watermark_tokens`: `135000`、`same_round_turn2_watermark_tokens`: `180000`
  - `dual_session_patch_bytes`: `45000`、`dual_session_raw_patch_bytes`: `120000`、`dual_session_raw_min_prod_patch_bytes`: `15000`、`dual_session_min_files`: `10`、`dual_session_min_files_prod_patch_bytes`: `35000`
  - `r1_single_turn_max_bytes`: `15000`、`r1_single_turn_max_prod_files`: `3`、`r1_tier_m_single_turn_max_prod_files`: `8`、`r1_tier_m_single_turn_max_prod_bytes`: `30000`、`r1_tier_m_single_turn_max_payload_tokens`: `28000`、`r2_reboot_single_turn_max_prod_bytes`: `15000`、`r2_warm_single_turn_max_prod_bytes`: `15000`
  - `standards_max_chars`: `18000`、`work_standards_max_chars`: `8000`、`recheck_standards_max_chars`: `4000`
  - `target_range_context_lines`: `15`、`target_range_max_file_chars`: `14000`、`target_range_max_total_chars`: `38000`、`target_range_coalesce_max_lines`: `260`、`work_callee_max_total_chars`: `10000`（Work R1 `target_ranges` 生产优先预注入、小文件余量 `COMPLETE` 合并、独立只读 `callee_ranges`/AST 依赖预注入与未注入清单预算）

#### 通道 B（原生 `invoke_subagent` 或 `agy` CLI 桥接）
- **原生 `invoke_subagent`**：按上表 Tier 选型，Work Agent 全程锁定单一 `(model, effort)` 并用 `send_message` 承接 Append-Only 增量修复；Reviewer 在 R1 独立隔离创建，R2+ 复用同一独立 Reviewer 会话（超过 270s（4.5 分钟）或上下文过重则新开干净 Checkpoint 会话）。
- **`agy` CLI 桥接（`run_cli_stage`）**：已自动从 `state.json` 读取 Tier 模型路由，支持 `stage="scout"|"plan"|"implement"|"fix"|"surgeon"|"review"|"review_standards"|"review_spec"`、`model` 覆盖及 R2+ `resume_reviewer=True`。

#### 通道 C（人工分标签页模式）
1. 标签页 A（按 Tier 选择 Planner 模型）：运行 `/plan-handoff <需求>` 生成 `01-plan-handoff.md`。
2. 标签页 B（按 Tier 锁定 Helium 模型）：运行 `/impl-handoff <task-id>` 完成实施、分层自测并生成 `02-impl-handoff-r1.md`。
3. **独立标签页 C（独立评审模型）**：运行 `/review-handoff <task-id>` 执行 Standards + Spec 双轴评审；若有阻断项则回标签页 B 增量修复，再回到**同一个独立标签页 C** 复审（热复用缓存），直至阻断项清零。

## Phase 6 自动收尾规则与完成输出要求
- **常规评审 `P0=0 && P1=0 && P2=0`**：自动触发 Phase 6（`commit_mode="auto"` 优先 0-Token 复用 Work Agent `suggested_commit`，缺失时 `economy` 档走 `0-token-template`，其余回退 1-shot 无工具 `Gemini Helium (Low)` 生成中文 Conventional Commit + Python 0-Token 拼装 `AI-Coding`/`AI-Agent`/`AI-Model` → 密钥文件守卫 & `git_baseline` 净文件隔离提交 → 自动 `git push [-u]` → 仅 commit 成功后清理 `.handoff/<task-id>/`）。
- **常规评审 `P0=0 && P1=0 && P2>0`**：**暂停收尾**，保留 `.handoff/<task-id>/` 与 `.active-workflow.json`（状态 `AWAITING_P2_DECISION`），向用户展示编号 P2 清单（`P2-1`、`P2-2`...）并提供三选一：
  1. 顺手修复全部 P2：`Args = {"task_id": "<task-id>", "p2_fix_all": True}`
  2. 修复指定 P2：`Args = {"task_id": "<task-id>", "p2_fix_items": [...]}`
  3. 跳过 P2 直接收尾：`Args = {"task_id": "<task-id>", "closeout_only": True}`
- **通道 B/C 确定性收尾**：可调用 MCP 工具 `finalize_workflow`（安全暂存/敏感文件拦截/提交/推送/清理）与 `cleanup_workflow`（纯清理）。
- **最终汇总汇报（严禁重复执行冗余 shell 校验）**：
  - 当 `Local Gate PASS` 且 `closeout_status` 为 `AWAITING_P2_DECISION` 或 `COMPLETED` 时，主会话应直接基于 `FINAL_SUMMARY` / `CLOSEOUT_RESULT` / 评审报告汇总汇报，**禁止再重复执行 `git status` / `git diff` / `git log` 或重跑已通过测试命令**（仅在 `PUSH_FAILED` / `COMMIT_FAILED` / `BLOCKED_SECRET_FILE`、本次启动时工作区非干净 / 存在 `initial_dirty_files`（须先执行轻量 `git status --short` 核对重叠与遗留改动），或用户明确要求演示时例外）。
  - 任务 ID、Tier/Profile、分支与变更文件概览（`branch` / `changed_files`）、评审模式（单 Turn 合并 / 单会话两轮 / 双会话并行）、最终状态（`APPROVED` / `ESCALATED`）、总轮次与重启次数
  - 双轴最终结论（Standards 轴 / Spec 轴 P0 与 P1 数量）
  - Phase 6 收尾结果（`closeout_status`、`commit_sha`、`push_status`、`cleaned`；若 `PUSH_FAILED` 明确标注「已提交未推送」及错误详情；若 `COMMIT_FAILED`/`BLOCKED_SECRET_FILE` 提示现场已保留）
  - 若尚存待决 P2 建议，逐条编号列出等待用户决策。
  - `FINAL_SUMMARY` 日志包含 `branch=...`、`changed_files=...`，在原有 `tokens(...)` 后确定性追加 `by_model(...)` 分模型消耗与缓存命中率统计（`state["metrics"]["by_model"]` 各桶同步写入 `cache_hit_rate` 与 `eff_in`），并在末尾追加 `obs(calls=..., cold_start_in=..., [cold_start_cache=..., ]eff_in=...)`（`calls`、`cold_start_in` 与 `cold_start_cache` 仅统计本次运行专属 `run_session_ids`，避免 `p2_fix_mode` / `skip_plan` 续跑混入历史会话；优先从本地 `transcript.jsonl` 统计，不可用时回退至会话 turns + 1-shot LLM 调用数）。Phase 6 `AI-Model` Trailer 优先读取 `state["primary_implementer_model"]`（防止轻量 P2 自动降档覆盖主实现模型）。
