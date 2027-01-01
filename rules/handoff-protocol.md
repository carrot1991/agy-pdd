---
trigger: glob
globs: ".handoff/**/*.md"
description: Standardized Handoff, Tiered Routing, Cache-First Context Budget, and Evidence-Backed P0/P1/P2 Review protocol
---

# Handoff & Review 文档规范（v2.3.1）

所有位于 `.handoff/<task-id>/` 目录下的交接、补丁、日志与评审文档必须严格遵循以下约定：

1. **文件命名与目录约定**：
   - `01-plan-handoff.md`（规划）、`02-impl-handoff-r<round>.md`（实施，`r1`/`r2`...）、`03-review-r<round>.md`（动态工作流由 0-Token Gatekeeper 确定性渲染）。
   - `diffs/r<round>.patch`、`diffs/r<round>.snapshot.json`（用于 R2+ 真实按文件增量 Diff）、`logs/gate-r<round>-*.log`。
   - `state.json`（记录 `tier`、`profile`、`blocking_policy`、`models`、`git_baseline`、`owned_files`/`owned_file_hashes`、`plan_contract`、`last_review`，禁止手工破坏 JSON 结构）。

2. **任务分级（Tier）与缓存/窗口策略**：
   - **分级与档位**：按复杂度分 `S` / `M`（默认）/ `L`，支持 `economy` / `balanced`（默认）/ `lean`（单桶锁模、0-Token 预注单会话 `Plan-Then-Act`、单 Turn 快审/条件门禁直通、高危并发/安全信号自动熔断升级、`collect_p2=False`、`max_rounds=2`、Phase 6 `0-token-template`）/ `quality`。
   - **锁模与 TTL/水位双因子熔断**：持久 Work Agent 与独立 Reviewer 严禁中途切模。TTL 以空闲间隔 `idle = now_ts - last_active_ts` 为主判据（日志附基于 `turn_t0` 的 `prefix_age`）；默认 `cache_ttl_tiered=True` 按活跃上下文分段收紧（`<80k` → `240s`、`80k–120k` → `210s`、`>=120k` → `150s`，受上限 `cache_ttl_seconds=270` 约束）。`idle < eff_ttl` 且实测活跃上下文（优先读本地 `transcript.jsonl`）`< 140k` 时走 Append-Only 热复用；`LocalGateFix` 水位下调至 `135k`（`local_gate_fix_watermark_tokens=135000`，避开 `>150k` 驱逐悬崖）；同轮 Turn 2 豁免至 `180k`（`same_round_turn2_watermark_tokens`）。超限触发 Checkpoint Clean Reboot（冷重启 Fix 预注入 `±40` 行源码摘录，禁对预注入文件无界整文件重读）。
   - **评审会话分流与单 Turn 合并**：生产补丁 `> 45k`（`dual_session_patch_bytes`）、总原始补丁 `> 120k`（`dual_session_raw_patch_bytes`）且生产补丁 `>= 15k`（`dual_session_raw_min_prod_patch_bytes`），或非 P2 首轮生产文件 `>= 10` 且生产补丁 `>= 35k`（`dual_session_min_files_prod_patch_bytes`）拆 `dual-session-parallel`。Tier S 首轮 `0 < patch <= 15k`（`r1_single_turn_max_bytes`）且 `prod_files <= 3`（`r1_single_turn_max_prod_files`），以及 Tier M 非 `quality` 首轮 `prod_patch <= 30000`（`r1_tier_m_single_turn_max_prod_bytes`）、`prod_files <= 8` 且载荷 `<= 28k`（`r1_tier_m_single_turn_max_payload_tokens`）走 `single-session-single-turn-combined`。R2+ 单轴失败切双 Turn 执行 `Axis Skip`；双轴复审且生产增量 `<= 15k` 走热单 Turn 合并；双会话均过期且 `0 < inc_prod <= r2_reboot_single_turn_max_prod_bytes`（`15k`）自动收敛单 Turn 复审。P2 首轮真实增量 `<= 30000`（`p2_single_turn_max_bytes`）或生产增量 `<= 18000`（`p2_single_turn_prod_max_bytes`）且非 L 级走单 Turn 合并，超限/R+1 回退双 Turn。轻量 P2（`<= p2_light_work_max_items=2`，或 `<= p2_light_work_localized_max_items=4` 单点微调）自动降档 `Helium Medium`（保留 `state["primary_implementer_model"]` 供 Phase 6 `AI-Model` 使用）。观测指标 `calls`/`cold_start_in`/`eff_in` 仅统计本次 `run_session_ids` 并写入 `FINAL_SUMMARY` `obs(...)`。
   - **极简子 Agent、B2 一键直达与跨会话前缀缓存**：提供 `pdd-lean-worker`、`pdd-lean-reviewer` 及 CLI 外壳 `pdd-lean-launcher`（禁用默认组件/自定义/MCP 且省略 `model:`，自动注入 `Workspace root` 与 `extra_constraints`），决策优先级为显式 `Args["use_slim_agents"]` > `state` 继承 > `profile` 默认，未注册时 0-Token 回退 `self`。通道 A 支持直传 `plan_content` 于 Phase 0 Fail-Fast 校验并 0-Token 物化跳过规划；Diff 过滤无关脏文件并记 `isolated_dirty_count`。跨会话经 `state["model_last_active_at"]` 在 `cross_session_prefix_cache_ttl_seconds=180` 内保活/复用同族温热前缀缓存（跳过轻量 P2 冷降档 `skipped_warm_prefix_cache`、非 `use_slim_agents=True` 下温复用同族 `p2_reviewer`/`Plan Critic`/Committer；不跨族不降质不覆盖显式模型），首轮缓存记入 `cold_start_cache` 与 `prefix_cache_decisions`。
   - **定向读取、函数/契约上下文与规范分级预算**：探索未知长度或 `>300 行` 较大文件优先 `quick_outline` / `read_slices` 定位后再有界 `read_file(StartLine, EndLine)`，**严禁对 >800 行既有大文件无界逐段通读**。Phase 4 新增文件 `<= new_file_inline_max_chars=24000` 标 `COMPLETE` 完整内联禁重读，`>24000` 仅给符号索引；0-Token 预注入生产变更函数体（`prod_func_context_max_chars=16000`）与同仓被调契约（`callee_contract_max_chars=8000`，含 ABC 穿透）；门禁全绿时超 `6000B` 单测 Diff 自动摘要（命中反弱化熔断回退原文）。Reviewer 硬限 `<= 1` 轮并行补读、禁重复 `git status`/`git log`/`ls` 或已通过/并行门禁命令，`markdown_report` 留空由 0-Token Gatekeeper 渲染。Phase 0 单层安全展开 `AGENTS.md`/`CLAUDE.md` 引用规范（低优业务/提示词文档恒禁内联正文，仅单行索引），按角色预算裁剪：`standards_max_chars=18000`（Planner/Scout/Standards/Single-Session R1）、`work_standards_max_chars=8000`（Work R1）、`recheck_standards_max_chars=4000`（Spec/复审/P2）。
   - **Planner 预算与 Work R1 0-Token 锚点预注入**：Planner 禁跑全量基线测试，对 `>400` 行大文件先 skeleton 再有界读（单文件 `<=300` 行），`01-plan-handoff.md` 硬目标 `<=6k`（超 `7500` 告警；冷重启/P2 超 `4k` 自动压为 AC 摘要）；Tier L 及多文件/状态变更 Tier M 任务自动开启 4 项跨层与原子性契约自检红线（写前全量前置校验 Fail-Before-Write、跨层单一归一化与异常链、复用既有原子提交/锁原语、调用方与验证闭环）并同步附带 Work R1 提交前自检；迁移重命名全仓检出调用方并填 `target_ranges` 与可选 `callee_ranges`。Work R1 经 0-Token `_extract_target_range_excerpts` 生产优先预注入 `±15` 行摘录（单文件 `target_range_max_file_chars=14000` / 总 `38000`，小生产文件余量 `COMPLETE` 合并，超限输出「未注入的目标锚点清单」）及独立只读被调契约（`10000` 字符，严禁修改 `planned_files` 外依赖）；非 `quality` 档默认 `impl_markdown=""` 0-Token 渲染。
   - **Phase 3.5 本地门禁、AST 静态检查与环境阻塞核验**：门禁执行 `git diff --check`、密钥分段扫描（测试路径通用赋值降级 warning）、0-Token AST 静态门禁（`enable_static_ast_gate=True`，查裸 `except:`/静默吞异常/未脱敏密钥；`skip_impl=True` 走 `audit_collect` 并入 `03-review-r1.md`）及测试命令（拦截 `unittest -k` 混用 pytest 布尔表达式，支持 `failed_verify_cmd_sigs` 黑名单防回退）。默认 `local_gate_mode="auto"` 先同步跑快门禁，额外全量超 `local_gate_parallel_grace_seconds=10.0` 则与 Review 并行保 TTL（`APPROVED` 前强制汇合可 VETO，`CHANGES_REQUESTED` 取消在途；`"serial"` 退回严格串行）。目标仓库按 `workspace_root > Cwd > WORKSPACES[0]` 解析；`enable_local_gate_env_blocker_memory=True` 下 Work 声明的 `env_blockers` 须经独立 Surgeon 核验后按指纹记忆放行（阻断 `lean` 免审，新增回归立即打回，零进展触发 `NO-PROGRESS STOP`）。
   - **托管态与 Gatekeeper 去重**：动态工作流置 `engine_active=True` 与 `engine_pid`，Stop Hook 仅在进程死亡或非托管态拦截未决阻断项；常规 R2+ 继承去重前轮 `p2_issues`。Gatekeeper 对跨轴同行距 `<=5` 行重叠项合并为 `[Standards+Spec]`（取高严重度），对跨轮行号偏移（`<=40` 行高重叠或去行号同描述）P2 自动去重。

3. **证据驱动的严重级别定义（默认 `P0+P1` 阻断，可选 `P0`）**：
   - **P0（阻断性缺陷，必修）**：核心 AC 缺失/严重偏离、构建/单测失败、安全漏洞（注入/越权/密钥泄露）、数据损坏/并发竞态、破坏性未兼容变更、上轮 P0 未彻底修复。
   - **P1（重要问题，默认必修）**：须具**可验证证据**（触发输入/失效场景/违反具体规范或 AC 条款），如边界漏洞、性能/健壮性隐患、关键错误处理缺失或越界范围蔓延。
   - **P2（建议优化，不阻断收尾）**：命名、注释、局部可读性或无明确故障触发场景的主观优化；阻断项清零后汇报供用户选修。
   - **复审范围锁定（Scope Lock on Round ≥ 2）**：第 2 轮起禁止对未改动老代码新开主观 P1，仅核验上轮阻断项修复与本轮引入的新回归。
   - **P2 顺手修复范围锁定**：选定 `p2_fix_all` / `p2_fix_items` 后顺延轮次并保留原 `git_baseline`；复审仅核验选修 P2 是否彻底修复（未修复记 P1）及是否引入新 P0/P1 回归或破坏既有 AC，禁对未改老代码或未选修 P2 开新 P1 或发散新 P2。

4. **Phase 6 极省收尾与 Git 安全规范**：
   - **自动触发**：常规 `APPROVED` 且 `P0=P1=P2=0` 自动收尾；`P2>0` 暂停保留现场（`AWAITING_P2_DECISION`）供三选一；P2 修复复审通过直通 Phase 6。
   - **`suggested_commit` 0-Token 复用**：Work Agent 通过 `IMPL_SCHEMA.suggested_commit` 产出中文 Conventional Commit；`p2_fix_mode` 透传前序摘要与建议，要求返回合并概括全任务的完整提交信息（缺失/非法时保底保留前序）；Phase 6 在 `commit_mode="auto"` 下优先 `0-token-work-agent`（含 `closeout_only`），否则按档回退 `0-token-template` 或 1-shot Committer LLM。
   - **基线隔离、并发会话互防、重叠守卫与清理时机**：基于 `git_baseline`（`base_head`、`initial_dirty_files`、`initial_dirty_hashes`）持续隔离未触碰脏文件；Work Agent 各执行窗口（R1/并行/LocalGateFix/VetoFix/Fix/P2 Fix）前后采集内容哈希快照并持久化 `owned_files` 与 `owned_file_hashes`（支持跨轮及 `AWAITING_P2_DECISION`/`closeout_only` 续跑继承）。Workflow 与 MCP 同步扫描活跃兄弟任务 `.handoff/*/state.json`（过滤当前任务及 `closeout.committed == True`），自动排除仅归属兄弟任务的文件（`sibling_excluded_files`），并在已启用 `owned_files` 追踪时隔离窗口外写入的无 `.handoff` 外部并发文件（`external_excluded_files`）；若发现本任务与活跃兄弟任务共享修改冲突文件（`sibling_conflict_files`）或本任务 `owned_files` 在窗口外被外部改写导致哈希漂移（`externally_modified_task_files`），Phase 6 与 MCP `finalize_workflow` 立即返回 `BLOCKED_CONCURRENT_CONFLICT`（`committed=False`、`push_status="SKIPPED_BLOCKED"`、`cleaned=False`）并保留 `.handoff/<task-id>/` 现场与诊断信息。初始脏文件被二次修改（哈希变化）或 `HEAD` 漂移后重叠文件被重新修改时自动纳入评审/密钥守卫/暂存并记录 `overlap_included_files`（无关暂存存在时用 `git commit --only`）。命中 `.env`、`credentials.json`、`*.pem`/`*.key`、`id_rsa`/`id_ed25519`、`*secret*` 立即阻断并保留 `.handoff/`；严禁 `--force`、`--no-verify`、`--amend` 或改 `git config`。仅在 commit 成功后（或无改动/非 Git 仓且 `auto_cleanup=True`）清理 `.handoff/<task-id>/` 与 `.active-workflow.json`；pre-commit 失败保留现场，commit 成功但 push 失败不回滚并照常清理。

5. **文档完整性要求**：
   - **规划 Handoff**：目标背景、改动文件清单（新建标 `new:`）、接口/数据契约、分步清单、编号验收标准（`AC-1`, `AC-2`...）、可执行 `fast_verify_commands`/`full_verify_commands`、非目标与风险（L 级可选非重叠 `parallel_groups`）。
   - **实施 Handoff**：本轮改动摘要、完整 Git 变更统计（staged/unstaged/untracked 与越界预警）、AC 完成度、本地门禁结果、偏差说明、P0/P1 逐条修复证据（R2+）。
   - **评审报告**：分级与模式标注、双轴结论摘要、独立分栏 `## Standards 轴评审` 与 `## Spec 轴评审`、带 `[Standards]`/`[Spec]` 来源与证据字段的 P0/P1/P2 清单、AC 核对表。
