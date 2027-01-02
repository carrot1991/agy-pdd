# AGY PDD 进阶参考：完整路由矩阵、缓存治理、全量参数与兼容通道

> 本文件为主入口 [SKILL.md](../SKILL.md) 的按需渐进披露参考。常规 `/agy-pdd`（通道 A）启动**无需**提前读取本文件；仅当用户显式覆写底层阈值/缓存参数、需走通道 B/C、或排查引擎内部路由/指标/重叠守卫行为时按需查阅。文档模板见 [handoff-templates.md](./handoff-templates.md)。

---

## 1. 完整分级模型路由矩阵（Tier S / M / L）

| 阶段 / 策略 | **Tier S（轻量改动）** | **Tier M（标准功能，默认）** | **Tier L（复杂/高危）** |
|---|---|---|---|
| **Phase 1: 规划** | `Gemini Helium (High)`（禁跑全量基线、禁读大单测正文、硬目标 `<=3.5k`、可选 `target_ranges`） | `Gemini Helium (High)`（高危需求自动升 `Neon Medium`；同左） | `Neon (High)` 规划（`balanced`/`economy` 硬目标 `<=4.5k` + 内置架构自检，`<=60` 文件命中预检用 0-Token 骨架替代 Scout；`quality` 硬目标 `<=6k` 并开并行 Scout + `Neon High` 挑刺） |
| **Phase 2-3: Work Agent** | `Gemini Helium (Medium)` **锁模**（规范 `work_standards_max_chars=8000` + R1 `target_ranges` 预注入 `±15L`/14k/38k 与小生产文件余量 `COMPLETE` 整文件合并/未注入清单 + 非 `quality` `impl_markdown=""` 0-Token 渲染 + 冷重启/P2 长规划压缩 AC 摘要） | `Gemini Helium (High)` **锁模**（同左；轻量 P2 `<=2` 或 `<=4` 单点微调自动降档 `Helium Medium`） | `Gemini Helium (High)` **锁模**（可选 `parallel_groups` 并行；其余同左） |
| **Phase 3.5: 本地门禁** | **0-Token 分层/并行门禁**（`local_gate_mode="auto"`：快门禁同步 + 额外全量超 `10s` 与 Review 并行保 TTL、`APPROVED` 前汇合可 VETO、`CHANGES_REQUESTED` 取消在途；含 `unittest -k`/密钥/AST 静态检查/`failed_verify_cmd_sigs` 黑名单） | 同左 | 同左 |
| **Phase 4 R1: 独立双轴评审** | 载荷 `<=35k` 且 `0 < patch_bytes <= 15KB && prod_files <= 3`：`single-session-single-turn-combined`（`Neon Medium`，R2+ 单轴失败走双 Turn 跳过、双轴均需复审且小增量走热单 Turn 合并）；其余 `<=35k`：单会话两轮（`<200s` 保 `600s` TTL） | 非 `quality` 且载荷 `<=28k`、`prod_files <= 8`、`prod_patch_bytes <= 30KB`：单 Turn 合并；其余 `<=35k`：单会话两轮（`Neon High`，Turn 2 ~90% 缓存）；载荷 `>35k`、`prod_patch_bytes > 75KB`（或 `patch_bytes > 120KB && prod_patch_bytes >= 15KB`）或首轮 `prod_files >= 10 && prod_patch_bytes >= 35KB` 拆双并行 | `balanced` 同左按补丁规模动态路由（中小补丁 `Neon High` 单会话两轮，大补丁拆双并行）；`quality` 固定 `Neon High` ×2 双并行 |
| **Phase 4: Gatekeeper 汇总** | **0-Token Python 确定性合并与落盘**（跨轴 `<=5` 行 `[Standards+Spec]` 去重合并） | 同左 | 同左 |
| **Phase 4 R2+: 增量复审** | 复用 R1 评审会话（TTL `<600s` 且水位 `<140k`）+ 已 PASS 单轴跳过 + Scope Lock | 同左（超限 Checkpoint 重启并预注入 `±40` 行源码） | 同左；持续 P0 触发短上下文 `Neon` Surgeon |
| **Phase 4 P2 复审 (`p2_reviewer`)** | `Helium (High)`（`economy`: `Helium Medium`；`quality`: `Neon Medium`） | `Neon (Medium)`（`economy`: `Helium High`；`quality`: `Neon High`） | `Neon (Medium)`（`quality`: `Neon High`） |
| **Phase 4 P2 单 Turn 合并** | 首轮真实增量 `<= 30KB`（`p2_single_turn_max_bytes`）或生产净增量 `<= 18KB`（`p2_single_turn_prod_max_bytes`）且非 L 级走 `single-session-single-turn-combined`；超限/R+1 回退 `single-session-two-turn` | 同左 | `balanced`/`economy` 不启用单 Turn 合并（中小增量走 `single-session-two-turn`，超限拆 `dual-session-parallel`）；`quality` 保持 `dual-session-parallel`；`lean` 走单 Turn 缺陷审 |
| **Phase 6: 极省收尾 (`committer`)** | `commit_mode="auto"` 优先 0-Token 复用 `suggested_commit`（`0-token-work-agent`）；缺失时 `economy`/`lean` 走 `0-token-template`，其余 1-shot `Helium (Low)` + 0-Token 安全提交/推送/清理 | 同左 | 同左 |

---

## 2. 缓存治理、极简子 Agent、`lean` 档与观测机制

- **关键缓存纪律与分段 TTL**：持久 Work Agent 与独立 Reviewer 严禁中途切模；TTL 以 `idle = now_ts - last_active_ts` 为主判据（日志附基于 `turn_t0` 的 `prefix_age`），默认 `cache_ttl_tiered=True` 分段收紧（`ctx < 100k` → `600s`、`100k–150k` → `540s`、`>= 150k` → `480s`，上限 `600s`）；`idle >= eff_ttl` 或活跃上下文（优先读 `transcript.jsonl`）`>= 140k`（`LocalGateFix` 为 `135k`；局部小批量 `Fix R2+` / `AutoP2Fix` 为 `localized_fix_watermark_tokens=200k`）触发 **Checkpoint Clean Reboot**（冷重启 Fix 预注入 `±40` 行源码，`LocalGateFix` 预注入 `±30` 行报错点源码，禁无界整文件重读）。R2+ 双会话均过期且 `0 < inc_prod_bytes <= r2_reboot_single_turn_max_prod_bytes`（`15000`）时收敛为单 Turn 合并复审。Reviewer 优先复用内联 Diff、新增文件 `COMPLETE`/索引与生产函数上下文，禁重复 `git status`/`git branch`/`git log`/`ls` 或已通过/并行门禁命令。
- **Tier M 同模型同会话 Plan-Then-Act（3B）**：`same_session_plan_mode="same_model"`（默认）且 `tier=="M"`、`profile=="balanced"`、未启用 Scout/Plan Critic 且 `planner_exec_model == models["implementer"]`（未触发高危 `Neon Medium` 升级）时，Phase 1 `Plan R0` 与 Phase 2 `Implement R1` 复用同一 `work_session`（`state["same_session_plan_used"]=True`），经 0-Token 只读门禁 Fail-Closed 断言与 Plan 契约校验后，Phase 2 发送精简热复用指令；若 `recommended_tier` 改变实现模型则自动重建新模型会话守住单会话锁模铁律。
- **跨会话系统前缀缓存治理**：通过 `state["model_last_active_at"]` 在 `cross_session_prefix_cache_ttl_seconds=180` 内保活/复用同族温热系统前缀缓存（跳过轻量 P2 Work 冷降档、复用温热同族 `p2_reviewer`/`Plan Critic`/Phase 6 Committer；不跨族、不降质、不覆盖显式指定；实测首轮缓存记入 `cold_start_cache`）。`use_slim_agents=True` 下跳过 Prefix Cache Guard 对轻量 P2 Work 降档（`Helium High -> Helium Medium`）的拦截，允许直接降档。
- **极简子 Agent 与自动回退**：通道 A（`run_workflow`）支持在 `type_name="self"` 与极简子 Agent（`pdd-lean-worker` / `pdd-lean-reviewer`，开启 `excludeDefaultComponents: true`、`inheritCustomizations: false`、`inheritMcp: false` 且省略 `model:` 字段，实测冷启动压缩 `-86% ~ -89%`）之间动态路由，不可用时 0-Token 自动回退 `self`（`slim_agents_source="fallback_self"`）并支持显式模型逐级降档（不回退 `pro`/`flash`/`flash_lite` 模糊档位别名）。仅 CLI 自动化/评测挂载 `--agent pdd-lean-launcher` 极简外壳时内部无法回退 `self`，故该外壳仅在 `use_slim_agents=True` 场景挂载。
- **`lean` 极省主力档（目标降耗 ~75%）**：单桶锁模（S 全员 `Helium Medium`、M 全员 `Helium High`、L `Helium High` 轻规划/实施 + `Neon High` 单 Turn 审与 Surgeon），默认 `enable_scouts=False`、`enable_plan_critique=False`、`plan_max_chars=2500`、`inline_plan_mode="auto"`（S 级与明确需求 M 级 0-Token 预注测试命令与目标文件骨架直通单会话 `Plan-Then-Act`；命中高危并发/安全需求词自动回退 Phase 1 轻规划）、`lean_review_policy="auto"`（S/M轻/局部 P2 满足全量测试 + 0-Token AST 静态门禁全绿且无高危信号时走 `gate-only-skip-review`，命中高危信号时 S/M 熔断升级 `Neon Medium`、L 级升级 `Neon High` 单 Turn `LEAN_DEFECT_REVIEW_SCHEMA`）、`collect_p2=False`、`max_rounds=2`、Phase 6 兜底 `0-token-template`；全档位默认开启 `enable_static_ast_gate=True`（Phase 3.5 0-Token AST 静态检查新增生产代码裸 `except:`、静默吞异常、未脱敏密钥输出，`skip_impl=True` 自动进入 `audit_collect` 合并入 `03-review-r1.md`）。
- **并发脏工作区重叠守卫与同仓多会话隔离（防漏提交/误提交）**：Phase 0 采集 `git_baseline`（`base_head`、`initial_dirty_files` 与内容 SHA-256 哈希 `initial_dirty_hashes`），隔离未触碰的无关脏改动；Work Agent 每次执行窗口前后采集哈希快照并持久化 `state["owned_files"]` 与 `state["owned_file_hashes"]`（跨轮及 `AWAITING_P2_DECISION`/`closeout_only` 续跑继承）。Workflow 与 MCP `finalize_workflow` 同步扫描同仓活跃兄弟 `.handoff/*/state.json`（跳过自身与 `closeout.committed == True`），自动隔离兄弟独占文件（`sibling_excluded_files`）以及在启用 `owned_files` 追踪时隔离窗口外新增/修改的外部并发文件（`external_excluded_files`）；仅对当前任务 `task_files` 执行 `git add -A -- <stageable_files>`（存在无关暂存时用 `git commit --only`）。当出现共享文件冲突（`sibling_conflict_files`）或本任务 `owned_files` 在窗口外被外部改写（`externally_modified_task_files`）时，立即返回 `BLOCKED_CONCURRENT_CONFLICT`（`committed=False`、`push_status="SKIPPED_BLOCKED"`、`cleaned=False`）并保留 `.handoff/` 现场与冲突诊断；其中，已清理且不在 `planned_files` 与 `git HEAD` 中的未跟踪临时构建产物记入 `cleaned_untracked_owned_files` 安全忽略，当共享文件磁盘哈希有效且与本任务及**全部**声明兄弟的 `owned_file_hashes` 逐字节一致且所有兄弟均处于稳定非编辑态（`APPROVED`/`AWAITING_P2_DECISION`/`BLOCKED_CONCURRENT_CONFLICT`）时记入 `equivalent_shared_files` 放行先提交者入库。Surgeon 诊断亦强制注入 `sibling_excluded_files` 禁碰红线。当初始脏文件被本任务二次修改（哈希变化），或并发提交导致 `HEAD` 相对 `base_head` 漂移后重叠文件被重新修改时，引擎自动纳入评审、密钥守卫与暂存提交，并输出 `overlap_included_files` 诊断。
- **`FINAL_SUMMARY` 观测字段与 `AI-Model` 保底**：`FINAL_SUMMARY` 包含 `branch=...`、`changed_files=...`，在 `tokens(...)` 后确定性追加 `by_model(...)`（`state["metrics"]["by_model"]` 同步写 `cache_hit_rate` 与 `eff_in`），末尾追加 `obs(calls=..., cold_start_in=..., [cold_start_cache=..., ]eff_in=...)`（仅统计本次运行专属 `run_session_ids`，优先读本地 `transcript.jsonl`，不可用时回退会话 turns + 1-shot LLM 调用数）。Phase 6 `AI-Model` Trailer 优先读取 `state["primary_implementer_model"]`（防轻量 P2 自动降档覆盖主实现模型）。

---

## 3. 通道 A 全量高级调优参数（`Args`）

| 分类 | 参数 | 默认值 | 说明 |
|---|---|---|---|
| **工作区与门禁** | `workspace_root` | `""` | 可选跨仓目标路径（兼容 `workspace_path`），优先于 `Cwd` 与 `WORKSPACES[0]`；跨仓时自动注入 `[Cross-Workspace Mode]` 护栏 |
| | `run_local_gate` | `True` | 开启 Phase 3.5 确定性本地门禁 |
| | `local_gate_mode` | `"auto"` | `"auto"`（快门禁同步 + 额外全量超宽限与 Review 并行保 TTL，APPROVED 前汇合/VETO，CHANGES_REQUESTED 取消在途）/ `"serial"` |
| | `local_gate_parallel_grace_seconds` | `10.0` | `local_gate_mode="auto"` 下额外全量命令同步等待宽限秒数 |
| | `local_gate_timeout_seconds` / `full_verify_timeout_seconds` | `90` / `240` | 快门禁（`90s`）与全量门禁（`240s`）单命令超时秒数解耦（含 `failed_verify_cmd_sigs` 黑名单防回退与挂死/慢跑双分支自愈提示；仅显式传前者时向后兼容同值生效，续跑自动继承） |
| | `enable_static_ast_gate` | `True` | Phase 3.5 0-Token AST 静态规范门禁 |
| | `enable_local_gate_env_blocker_memory` | `True` | 环境阻塞 Surgeon 独立核验 + 指纹跨轮记忆 + 零进展熔断（`lean` 不免审）；确定性本地门禁全绿时覆盖过时的 `tests_passed=False` 自报值（留 `impl_reported_failed=True` 遥测） |
| | `sibling_gate_retry_delay_seconds` | `10.0` | 活跃兄弟文件引发同包瞬态编译失败（命中 `sibling_excluded_files` 且不命中本任务范围）时至多 1 次短退避自动重试秒数（`<= 0` 关闭） |
| **Diff 与上下文预注** | `inline_diff_max_bytes` | `45000` | 内联 Diff 上限（超限生产优先内联） |
| | `new_file_inline_max_chars` | `24000` | 新增未跟踪文件 `<=24k` 标 `COMPLETE` 完整内联禁重读，`>24k` 仅符号索引 |
| | `prod_func_context_max_chars` | `16000` | 生产变更函数完整体 0-Token 预注入预算（`<=0` 关闭） |
| | `callee_contract_max_chars` | `8000` | Phase 4 同仓被调依赖契约 0-Token 预注入（支持 ABC 穿透，`<=0` 关闭） |
| | `test_diff_inline_max_bytes` | `6000` | 门禁全绿时超大单测 Diff 摘要阈值（含反弱化熔断回退原文，`<=0` 关闭） |
| | `requirement_passthrough_max_chars` | `6000` | 静态透传原始用户需求字符预算（防 Planner 缩写导致签名衰减，`<=0` 关闭） |
| **评审分流与合并** | `force_dual_session_review` | `False` | 强制双并行评审；默认按载荷 `>35k`、`prod_patch_bytes > 75KB`、`patch_bytes > 120KB && prod_patch_bytes >= 15KB` 或首轮 `prod_files >= 10 && prod_patch_bytes >= 35KB` 拆双并行（`markdown_report` 由 0-Token Gatekeeper 渲染，跨轮记忆 `oop_files`，纯测试 R2+ 增量自动降档） |
| | `dual_session_patch_bytes` / `dual_session_raw_patch_bytes` / `dual_session_raw_min_prod_patch_bytes` | `75000` / `120000` / `15000` | 双会话分流生产补丁阈值与总补丁高水位兜底阈值 |
| | `dual_session_min_files` / `dual_session_min_files_prod_patch_bytes` | `10` / `35000` | 非 P2 首轮多生产文件分流阈值 |
| | `r1_single_turn_max_bytes` / `r1_single_turn_max_prod_files` | `15000` / `3` | Tier S 首轮单 Turn 双轴合并阈值 |
| | `r1_tier_m_single_turn_max_prod_files` / `r1_tier_m_single_turn_max_prod_bytes` / `r1_tier_m_single_turn_max_payload_tokens` | `8` / `30000` / `28000` | Tier M（非 `quality`）首轮单 Turn 双轴合并阈值 |
| | `r2_reboot_single_turn_max_prod_bytes` / `r2_warm_single_turn_max_prod_bytes` | `15000` / `15000` | R2+ 双会话均过期收敛单 Turn 与热会话双轴合并复审生产增量阈值 |
| **P2 复审与降档** | `p2_reviewer_model` | `""` | 可选覆盖 P2 复审独立降档模型 |
| | `p2_single_turn_max_bytes` / `p2_single_turn_prod_max_bytes` | `30000` / `18000` | P2 首轮单 Turn 双轴合并总增量 / 生产净增量阈值 |
| | `p2_light_work_max_items` / `p2_light_work_localized_max_items` | `2` / `4` | 轻量 P2 Work 自动降档 `Helium Medium` 项数阈值（`use_slim_agents=True` 时放行跳过 Prefix Cache Guard 拦截） |
| | `auto_fix_p2_max_items` / `auto_fix_p2_localized_only` | `4` / `True`（`balanced`），其余 `0` / `False` | 热缓存直通 P2 闭环阈值与局部性约束（`balanced` 未显式传参时默认 `4` + `True`；显式传 `auto_fix_p2_max_items` 时 `localized_only` 默认 `False`；并行双评后支持热复用 `standards_reviewer`） |
| | `same_session_plan_mode` | `"same_model"` | Tier M `balanced` 同模型两阶段 Plan-Then-Act（`"same_model"` / `"off"`，非法值抛 `ValueError`；Phase 1 含 0-Token 只读 Fail-Closed 校验） |
| **缓存与水位** | `cache_ttl_seconds` / `cache_ttl_tiered` | `600` / `True` | 会话 TTL 上限与按活跃上下文分段收紧开关（`600s`/`540s`/`480s`，阈值 `100K`/`150K`，日志附 `turn_t0` `prefix_age`） |
| | `cross_session_prefix_cache_ttl_seconds` | `180` | 跨会话同族系统前缀缓存保活/复用窗（`<=0` 关闭） |
| | `context_watermark_tokens` / `local_gate_fix_watermark_tokens` / `localized_fix_watermark_tokens` / `same_round_turn2_watermark_tokens` | `140000` / `135000` / `200000` / `180000` | 常规水位 / `LocalGateFix` 水位 / 局部修复动态水位（`<=4` 条局部问题） / 同轮 Turn 2 豁免水位 |
| **规范与锚点预算** | `standards_max_chars` / `work_standards_max_chars` / `recheck_standards_max_chars` | `18000` / `8000` / `4000` | 按角色分级的仓库规范摘要预算 |
| | `target_range_context_lines` / `target_range_max_file_chars` / `target_range_max_total_chars` / `target_range_coalesce_max_lines` | `15` / `14000` / `38000` / `260` | Work R1 `target_ranges` 生产优先预注入、小文件余量 `COMPLETE` 合并与未注入清单预算 |
| | `work_callee_max_total_chars` | `10000` | Work R1 独立只读 `callee_ranges`/AST 依赖契约预注入预算 |
| **收尾与 Lean** | `auto_commit` / `auto_push` / `auto_cleanup` | `True` / `True` / `True` | Phase 6 自动提交 / 推送 / 清理 `.handoff` 开关 |
| | `commit_mode` / `commit_model` | `"auto"` / `""` | `"auto"`（优先 `0-token-work-agent`，回退 `0-token-template` 或 `Helium Low`）/ `"llm"` / `"template"`；可覆盖 Committer 模型 |
| | `inline_plan_mode` / `lean_review_policy` / `collect_p2` / `plan_max_chars` | 按 `profile` 默认 | `lean` 默认 `"auto"` / `"auto"` / `False` / `2500`；非 `lean` 默认 `"off"` / `"full"` / `True` / 按 Tier |

---

## 4. 兼容执行通道（通道 B / 通道 C）

### 通道 B：原生 `invoke_subagent` 或 `agy` CLI 桥接
- **原生 `invoke_subagent`**：按第 1 节 Tier 路由选型，Work Agent 全程锁定单一 `(model, effort)` 并用 `send_message` 承接 Append-Only 增量修复；Reviewer 在 R1 独立隔离创建，R2+ 复用同一独立 Reviewer 会话（闲置超过 `270s` 或上下文过重则新开干净 Checkpoint 会话）。
- **`agy` CLI 桥接（`run_cli_stage`）**：自动从 `state.json` 读取 Tier 模型路由，支持 `stage="scout"|"plan"|"implement"|"fix"|"surgeon"|"review"|"review_standards"|"review_spec"`、`model` 覆盖及 R2+ `resume_reviewer=True`。

### 通道 C：人工分标签页模式
1. **标签页 A（Planner）**：运行 `/plan-handoff <需求>` 生成 `01-plan-handoff.md`。
2. **标签页 B（锁定 Helium 的 Work Agent）**：运行 `/impl-handoff <task-id>` 完成实施、分层自测并生成 `02-impl-handoff-r1.md`。
3. **独立标签页 C（独立 Reviewer）**：运行 `/review-handoff <task-id>` 执行 Standards + Spec 双轴评审；若有阻断项则回标签页 B 增量修复，再回到**同一个独立标签页 C** 热复审，直至阻断项清零。
4. **通道 B/C 确定性收尾**：调用 MCP 工具 `finalize_workflow`（安全暂存/敏感文件拦截/提交/推送/清理）与 `cleanup_workflow`（纯清理）。
