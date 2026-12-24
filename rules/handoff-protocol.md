---
trigger: glob
globs: ".handoff/**/*.md"
description: Standardized Handoff, Tiered Routing, Cache-First Context Budget, and Evidence-Backed P0/P1/P2 Review protocol
---

# Handoff & Review 文档规范（v2.1.6）

所有位于 `.handoff/<task-id>/` 目录下的交接、补丁、日志与评审文档必须严格遵循以下约定：

1. **文件命名与目录约定**：
   - 规划交接文档：`01-plan-handoff.md`
   - 实施交接文档：`02-impl-handoff-r<round>.md`（第 1 轮为 `r1`，阻断打回修复后递增为 `r2`、`r3`）
   - 评审报告文档：`03-review-r<round>.md`（动态工作流由 0-Token Python Gatekeeper 确定性渲染）
   - 净变更快照与门禁日志：`diffs/r<round>.patch`、`logs/gate-r<round>-*.log`
   - 状态机元数据：`state.json`（记录 `tier`、`profile`、`blocking_policy`、`models`、`git_baseline`、`plan_contract`、`last_review`，禁止手工破坏 JSON 结构）

2. **任务分级（Tier）与缓存/窗口策略**：
   - 按复杂度分 `S` / `M`（默认） / `L` 三档，并支持 `economy` / `balanced`（默认） / `quality` 成本偏好。
   - **锁模保缓存**：持久 Work Agent 与持久独立 Reviewer 全程锁定 `(model, effort)`，绝不在会话中途切档导致前缀缓存失效。
   - **TTL + 水位双因子熔断**：以空闲间隔 `idle = now_ts - last_active_ts` 作为过期主判据（日志仍附带基于请求发起时刻 `turn_t0` 的 `prefix_age` 供观测；默认 `cache_ttl_tiered=True` 按活跃上下文分段收紧有效 TTL：`ctx < 80k` → `240s`、`80k <= ctx < 120k` → `210s`、`ctx >= 120k` → `150s`，受上限 `cache_ttl_seconds=270` 约束；`cache_ttl_tiered=False` 退化为固定 `cache_ttl_seconds`）；当 `idle < eff_ttl` 且实测/估算活跃上下文 `< 140k`（优先读取本地 `transcript.jsonl` 最后一条有效 `PLANNER_RESPONSE` 的 `input_tokens + cache_read_tokens`，不可用时回退至 `tokens_used()` 及启发式估算）时走热复用（Append-Only 增量追加）；R2+ 非 `L` 级/非 `p2_fix_mode`/非强制双会话下，若既有 `dual-session-parallel` 双轴均已不可温复用且均需执行、真实生产净增量 `0 < inc_prod_bytes <= r2_reboot_single_turn_max_prod_bytes`（默认 `15000`）且 `recheck-light` 合并载荷不超 `single_session_review_max_tokens`，自动收敛为 `single-session-single-turn-combined`（完整保留 R1 双轴与 R2 单会话指标及会话 ID；若仍未通过进入 R3 则平滑切换 `single-session-two-turn` 暖复用）；Phase 3.5 `LocalGateFix` 水位下调至 `135k`（`local_gate_fix_watermark_tokens=135000`，避开 `>150k` 长上下文缓存驱逐悬崖，且直接生效不被 `140k` 覆盖）；`single-session-two-turn` 同轮 Turn 2（Spec 轴）豁免阈值放宽至 `180k`（`same_round_turn2_watermark_tokens`），跨轮（R1 → R2）仍按 `140k` 约束；（原始补丁超兜底 `patch_bytes > 120k`（`dual_session_raw_patch_bytes`）且 `prod_patch_bytes >= 15k`（`dual_session_raw_min_prod_patch_bytes`））、**生产代码补丁** `prod_patch_bytes > 45k`（`dual_session_patch_bytes`，排除测试与纯文档）或非 `p2_fix_mode` 首轮**生产文件** `prod_files >= 6 && prod_patch_bytes >= 20k`（`dual_session_min_files` / `dual_session_min_files_prod_patch_bytes`，排除测试与纯文档文件）时自动分流 `dual-session-parallel`；Tier S 非 `p2_fix_mode` 首轮 `0 < routing_patch_bytes <= 15KB`（`r1_single_turn_max_bytes`）且 `prod_files <= 3`（`r1_single_turn_max_prod_files`），以及 Tier M 非 `quality` 首轮轻生产改动 `prod_patch_bytes <= 20KB`（`r1_tier_m_single_turn_max_prod_bytes`）、`prod_files <= 3`、总补丁未超兜底且载荷 `<= 25k`（`r1_tier_m_single_turn_max_payload_tokens`）时路由 `single-session-single-turn-combined`，R2+ 平滑回退 `single-session-two-turn` 暖复用；`p2_fix_mode` 首轮真实增量 diff `<= 30KB`（`p2_single_turn_max_bytes=30000`）或生产代码净增量 `<= 18KB`（`p2_single_turn_prod_max_bytes=18000`）且非 L 级/非强制双会话时路由 `single-session-single-turn-combined`（单 Turn 独立输出 `standards` 与 `spec` 双轴，不因大体积单测补丁误推入双会话），超阈值或 R+1 回退时平滑切换 `single-session-two-turn` 并复用暖会话与已 PASS 轴跳过；轻量 `p2_fix_mode` 续跑（选修 `<= p2_light_work_max_items=2`，或 `<= p2_light_work_localized_max_items=4` 项具备精确行号/单处 `<=30` 行/生产文件 `<=3`/无高危重构词的单点微调，且非 `quality`、无显式模型覆盖、原模型 `Gemini Helium (High)`）自动降档至 `Gemini Helium (Medium)` 全程锁模（同时保留 `state["primary_implementer_model"]` 供 Phase 6 与 `finalize_workflow` 的 `AI-Model` Trailer 使用，避免降档覆盖主实现模型）；观测指标 `calls`（优先本地 `transcript.jsonl`，不可用回退）、`cold_start_in`（仅统计本次运行 `run_session_ids` 各子会话首个 `PLANNER_RESPONSE` 输入之和，不混入跨次复用历史会话）与等价计费输入 `eff_in = round(new_in + 0.1 * cache_read)` 同步落盘至 `state["metrics"]`、`by_model[*].eff_in` 及 `FINAL_SUMMARY` 尾部 `obs(...)`；超时或超水位时执行 Checkpoint 干净接力重启（冷重启 Fix 预注入待修复问题 `±40` 行带行号源码摘录，严禁对预注入文件无界整文件 `read_file`）。
   - **定向读取纪律与评审提速**：各阶段探索未知长度或 >300 行较大文件时，优先使用 `quick_outline` / `read_slices`（可用时）定位符号与行号，再执行有界 `read_file(StartLine, EndLine)`，严禁对 >800 行既有大文件逐段整文件通读。**Reviewer 对已完整内联 Diff 的文件严禁执行无界整文件 `read_file`**，仅在上下文不足需核验调用方或外围函数逻辑时按局部行号范围读取；Standards Reviewer 严禁重复执行 `git status` / `git branch` / `git log` / `ls` 或已通过门禁命令，并强引导单轮并行批量发出只读探查（目标 `<200s` 保全 Work Agent `270s` TTL），同时遵循高信噪比输出收敛纪律（`markdown_report` 紧凑结论导向，严禁复述已通过代码、抄录大段 Diff 或重复展开结构化问题数组）。
   - **托管态保护与多轮 P2 继承**：动态工作流运行时置 `engine_active=True` 与 `engine_pid`，并在 Phase 4/5 切换 `REVIEWING`/`FIXING`，Stop Hook 仅在进程死亡或非托管态时拦截未决阻断项；常规 R2+ Scope Lock 复审默认继承并去重前轮遗留 `p2_issues`（`p2_fix_mode=True` 除外），避免遗漏 `AWAITING_P2_DECISION`。
   - **路由式规范分级展开与按角色预算**：Phase 0 会单层安全展开 `AGENTS.md` / `CLAUDE.md` 引用的仓库内相对 `.md` 规范文件（按编码/工程/安全规则高优先级、中性文档中优先级、业务/领域/岗位/提示词知识文档低优先级分级排序；严禁路径穿越/URL）。命中 `knowledge/`、`prompts/`、`docs/business/`、`docs/product/`、`personas/`、`playbooks/` 等非编码知识目录时，仅词元显式含 `security`/`coding`/`guardrail` 才升为高优先级，其余低优先级文档（含 `docs/ops/`、`docs/support/`、`scripts/prompts/` 及 `prompt.md`/`system_prompt.md`/`role.md`/`sop.md`/`playbook.md`/`script.md`/`scripts.md`/`handbook.md`）**在任何预算下均禁止内联正文与长 TOC**，仅输出紧凑单行路径索引；多高优先级文件共存时按动态配额保护防止超长根文档挤出核心编码/安全规范。按角色分级预算：`standards_max_chars`（默认 `18000`）用于 Planner / Scout / Plan Critic / Standards Reviewer / Single-Session Reviewer 首轮，`work_standards_max_chars`（默认 `8000`）用于 Work Agent R1 与 L 级 Parallel Worker，`recheck_standards_max_chars`（默认 `4000`）用于 `dual-session-parallel` 的 Spec Reviewer、`recheck-light` 与 `p2_fix_mode` Work Agent（`spec_static_prefix` 与 `shared_static_prefix` 保持同标题文案，无超限时字节对齐）。各阶段已内联核心规范摘要，禁止重复通读已内联文件。
   - **Planner 瘦身、迁移防漏与 Work R1 0-Token 锚点预注入**：Phase 1 Planner 禁止执行耗时全量基线测试套件（仅允许 `--collect-only`、单用例或语法检查如 `py_compile`），`01-plan-handoff.md` 保持紧凑（建议 `<= 6k` 字符，禁预写大段完整实现代码），涉及路径/环境变量/常量/配置迁移重命名时必须全仓检索调用方、测试与白名单配置并纳入文件清单与可选 `target_ranges`（形如 `["path/to/file.py:100-180"]`）。Work R1 自动通过 0-Token `_extract_target_range_excerpts` 预注入 `±10` 行带行号源码摘录（拦截绝对路径/`..`/symlink 逃逸/敏感文件/不存在或新建文件/二进制文件，同文件重叠或相邻区间合并，按单文件 `6k` / 总 `16k` 字符裁剪）；对已预注入范围禁止无界整文件重读（仅需追外部调用方/补充上下文时按精确行号区间补读），旧计划无 `target_ranges` 或 `skip_plan=True` 时自动降级为不注入。
   - **Phase 3.5 确定性本地门禁与命令自愈防呆**：Plan 契约静态校验拦截 `unittest -k` 中混用的 pytest 布尔表达式（`not`/`and`/`or`）；进入 LLM Review 前必须通过测试/Lint/`git diff --check`/密钥分段扫描检查（高置信度 `AWS Access Key`/`Private Key Block` 全路径硬拦截；`Generic Secret Assignment` 在测试文件路径 `_is_test_path` 中降级为非阻塞 warning，生产代码继续严格硬拦截），失败以 0 Review Token 直接回退 Work Agent；支持 R1 首次实施阶段采纳通过语法与黑名单校验的自愈 `updated_full_verify_commands`，同时维护任务级失败命令签名黑名单 `failed_verify_cmd_sigs`（R1 与 R2+ Fix 均严禁将失败命令写回覆盖）。
   - **0-Token Gatekeeper 跨轴同位置与跨轮 P2 行号偏移去重合并**：对不同轴指向同一规范化 `file_path` 且行距 `<= 5` 行、满足标识符/词元重合或强重叠判定的条目确定性合并为单条 `[Standards+Spec]`（严重度取高者 `P0 > P1 > P2` 并保留双方核心证据与建议）；跨轮继承的同轴/轴包含 P2 若因修复发生行号偏移（去行号描述完全一致，或偏移 `<= 40` 行且高词汇重叠）自动合并去重并保留本轮最新行号与描述。

3. **证据驱动的严重级别定义（默认 `P0+P1` 必修复门禁，可选 `P0`）**：
   - **P0（阻断性严重缺陷，必须回退修复）**：核心 AC 缺失或严重偏离、编译/构建/单测失败、安全漏洞（注入/越权/密钥泄露）、数据损坏或并发竞态、破坏性接口变更未兼容、上一轮 P0 未彻底修复。
   - **P1（重要问题，默认必须回退修复）**：必须具备**可验证证据**（触发输入/失效场景/违反的具体规范或 AC 条款），如边界条件漏洞、性能/健壮性隐患、关键错误处理缺失、高风险坏味道或非预期范围蔓延。
   - **P2（建议优化，不阻断收尾）**：命名、注释、局部可读性、缺乏明确故障触发场景的主观优化建议。阻断项清零后即可 `APPROVED` 收尾，并在最终汇总中向用户汇报全部 P2 供选修。
   - **复审范围锁定（Scope Lock on Round ≥ 2）**：第 2 轮起禁止对未改动的老代码新开主观 P1，仅核验上一轮阻断项修复情况与本轮修复引入的新回归。
   - **P2 顺手修复续跑范围锁定**：用户选定 `p2_fix_all` / `p2_fix_items` 后，轮次顺延并保留原 `git_baseline` 与历史产物；双轴复审仅核验选修 P2 是否彻底修复（未修复记为 P1）及是否引入新 P0/P1 回归或破坏既有 AC，禁止对未改动老代码或未选修 P2 开新 P1 或发散新主观 P2。

4. **Phase 6 极省收尾与清理规范**：
   - **自动触发条件**：常规评审 `APPROVED` 且 `P0=0 && P1=0 && P2=0` 时自动触发 Phase 6；存在 `P2 > 0` 时暂停并保留 `.handoff/<task-id>/`（状态 `AWAITING_P2_DECISION`），待用户选择修复全部 / 修复指定 / 跳过 P2 直接 `closeout_only` 收尾；P2 顺手修复复审通过（`P0=0 && P1=0`）后直通 Phase 6 收尾。
   - **`suggested_commit` 0-Token 复用与 P2 合并保留**：Work Agent 可在 `IMPL_SCHEMA.suggested_commit` 中顺手产出合法中文 Conventional Commit 建议并连同精简 `summary` 持久化至 `state["last_impl"]`；`p2_fix_mode` 会向前序透传核心任务摘要与已持久化 `suggested_commit`，要求返回合并概括**整个任务（前序核心改动 + 本轮 P2 修复）**的完整提交信息，缺失或非法时引擎保底保留前序合法 `suggested_commit`；Phase 6 在 `commit_mode="auto"` 下优先 0-Token 复用（`0-token-work-agent`，含 `closeout_only=True` 场景），缺失或非法时再按 `profile` 回退 `0-token-template` 或 1-shot Committer LLM。
   - **Git 安全与清理时机**：严格按 `git_baseline.initial_dirty_files` 仅暂存本次任务净改动（无关已暂存文件存在时使用 `git commit --only`）；命中 `.env`、`credentials.json`、`*.pem`/`*.key`、`id_rsa`/`id_ed25519` 或敏感配置后缀 `*secret*` 文件时立即阻断提交并保留 `.handoff/`；严禁 `--force`、`--no-verify`、`--amend` 或修改 `git config`。仅在 `git commit` 成功后（或无改动/非 Git 仓库且 `auto_cleanup=True`）删除 `.handoff/<task-id>/`、清理指向该任务的 `.active-workflow.json`，若 `.handoff/` 为空一并删除。pre-commit hook 失败保留现场；commit 成功但 push 失败不回滚 commit 并照常清理 `.handoff/`。

5. **文档完整性要求**：
   - **规划 Handoff**：目标与背景、改动文件清单（新建标 `new:`）、接口/数据契约、分步实施清单、编号验收标准（`AC-1`, `AC-2`...）、真实可执行的 `fast_verify_commands` 与 `full_verify_commands`、非目标与风险（L 级可选非重叠 `parallel_groups`）。
   - **实施 Handoff**：本轮改动摘要、完整 Git 变更统计（含 staged/unstaged/untracked 与越界改动预警）、AC 完成度、本地门禁结果、偏差说明、P0/P1 逐条修复证据（R2+）。
   - **评审报告**：分级与模式标注、双轴结论摘要、独立分栏 `## Standards 轴评审` 与 `## Spec 轴评审`（互不掩盖）、带 `[Standards]`/`[Spec]` 来源与证据字段的 P0/P1/P2 清单、AC 核对表。
