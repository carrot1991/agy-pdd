---
name: agy-pdd
description: >-
  AGY PDD（反重力拼多多 · 快/好/省）: Orchestrate the cache-first, tier-routed (S/M/L),
  context-budgeted Plan -> Work Agent Implement -> 0-Token Local Quality Gate -> Independent
  Dual-Axis Code Review (0-Token Python Gatekeeper, TTL/watermark cache reuse, R2+ incremental
  re-review) & P0/P1 Fix Loop workflow. Use when the user runs /agy-pdd or asks to automate
  planning, implementation, independent dual-axis review, and P0/P1-gated fix loops.
---

# AGY PDD（反重力拼多多 · 快/好/省）自动化研发闭环工作流（v2.1.6）

当用户触发 `/agy-pdd <需求描述>` 时，按「**省（分级模型路由 + 前缀缓存最大化 + 实测水位熔断）> 好（规范前置 + 0-Token 本地门禁 + 证据驱动双轴评审）> 快（0-Token Gatekeeper + 生产优先分层 Diff + 动态单/双会话 + 增量复审）**」架构执行全自动闭环。

## 分级模型路由与缓存/窗口约定

工作流支持 `tier`（`auto` | `S` | `M` | `L`）与 `profile`（`balanced` 默认 | `economy` | `quality`）：

| 阶段 / 策略 | **Tier S（轻量改动）** | **Tier M（标准功能，默认）** | **Tier L（复杂/高危）** |
|---|---|---|---|
| **Phase 1: 规划** | `Gemini Helium (High)`（禁跑全量基线、禁 skeleton 后整文件通读 >400 行文件、`<= 6k` 精炼规划超 `7.5k` 告警、输出可选 `target_ranges`） | `Gemini Neon (Medium)`（同左） | 并行 `Helium (Low)` Scout → `Neon (High)` 规划 + `Neon (Medium)` 轻量挑刺（同左） |
| **Phase 2-3: Work Agent** | `Gemini Helium (Medium)` **全程锁模**（规范预算 `work_standards_max_chars=8000` + R1 `target_ranges` 0-Token 预注入 `±15L`/单文件 14k/总 32k/未注入清单 + 冷重启/P2 长规划自动压缩 AC 摘要） | `Gemini Helium (High)` **全程锁模**（同左；轻量 P2 续跑 `<= 2` 项或 `<= 4` 项单点微调、非 `quality` 且无显式覆盖时自动降档至 `Helium Medium` 锁模） | `Gemini Helium (High)` **全程锁模**（可选非重叠 `parallel_groups` 并行；规范预算与 R1 预注入/轻量 P2 续跑同左） |
| **Phase 3.5: 本地门禁** | **0-Token Python 分层/并行门禁**（`local_gate_mode="auto"`：快门禁同步 + 额外全量命令超 `10s` 宽限窗后与 Review 并行保活 TTL、`APPROVED` 前强制汇合可 VETO、`CHANGES_REQUESTED` 自动取消在途全量；含 `unittest -k` 拦截、密钥扫描与 `failed_verify_cmd_sigs` 自愈黑名单） | **0-Token Python 分层/并行门禁** | **0-Token Python 分层/并行门禁** |
| **Phase 4 R1: 独立双轴评审** | 载荷 ≤35k 且 `0 < patch_bytes <= 15KB && prod_files <= 3`：单 Turn 独立双轴合并（`single-session-single-turn-combined`，`Neon Medium`，R2+ 平滑回退双 Turn 暖复用）；其余 ≤35k：单会话两轮（`Neon Medium`；禁重复 git/ls/已通过门禁，单轮并行批量读取 `<200s` 保 `270s` TTL） | 非 `quality` 且载荷 ≤25k、`prod_files <= 3`、`prod_patch_bytes <= 20KB`、总补丁未超兜底：首轮单 Turn 独立双轴合并（`single-session-single-turn-combined`，R2+ 平滑回退双 Turn 暖复用）；其余载荷 ≤35k：单会话两轮（`Neon High`，Turn 2 ~90% 缓存复用）；载荷 >35k、**生产补丁** `prod_patch_bytes > 45KB`、（总补丁 `patch_bytes > 120KB` 且 `prod_patch_bytes >= 15KB`）或首轮 `prod_files >= 6 && prod_patch_bytes >= 20KB`（排除测试与纯文档）时自动拆双并行 | 双会话并行（`Neon High` ×2，静态前缀字节对齐） |
| **Phase 4: Gatekeeper 汇总** | **0-Token Python 确定性合并与落盘**（跨轴同位置 `<=5` 行 `[Standards+Spec]` 去重合并，严重度取高者） | **0-Token Python** | **0-Token Python** |
| **Phase 4 R2+: 增量复审** | 复用 R1 评审会话（TTL<270s 且 水位<140k）+ 已 PASS 单轴跳过 + Scope Lock | 同左（超时或超水位自动 Checkpoint 干净重启并预注入 ±40 行源码摘录） | 同左；持续 P0 卡壳触发短上下文 `Neon` Surgeon 破局 |
| **Phase 4 P2 复审 (`p2_reviewer`)** | `Gemini Helium (High)`（`economy`：`Helium Medium`；`quality`：`Neon Medium`） | `Gemini Neon (Medium)`（`economy`：`Helium High`；`quality`：`Neon High`） | `Gemini Neon (Medium)`（`quality`：`Neon High`） |
| **Phase 4 P2 单 Turn 合并** | 首轮真实增量 `<= 30KB`（`p2_single_turn_max_bytes`）或生产代码净增量 `<= 18KB`（`p2_single_turn_prod_max_bytes`）且非 L 级/非强制双会话时走 `single-session-single-turn-combined`（单一 `p2_reviewer` 1 Turn 独立双轴输出）；超阈值或 R+1 回退平滑切换 `single-session-two-turn`（复用暖会话与已 PASS 轴跳过） | 同左 | L 级保持 `dual-session-parallel` |
| **Phase 6: 极省收尾 (`committer`)** | `commit_mode="auto"` 优先 0-Token 复用 Work Agent `suggested_commit`（`0-token-work-agent`）；缺失时 `economy` 档走 `0-token-template`，其余回退 1-shot `Gemini Helium (Low)`（亦支持 `commit_mode="llm"` / `"template"`）+ 0-Token 安全提交/推送/清理 | 同左 | 同左 |

> **关键缓存纪律**：持久 Work Agent 与持久独立 Reviewer **严禁中途切模型/思考强度**；TTL 以空闲间隔 `idle = now_ts - last_active_ts` 作为过期主判据（日志仍同时保留 `turn_t0` 计算的 `prefix_age` 供观测），默认开启按活跃上下文水位分段收紧（`cache_ttl_tiered=True`：`ctx < 80k` → `240s`、`80k <= ctx < 120k` → `210s`、`ctx >= 120k` → `150s`，受上限 `cache_ttl_seconds=270` 约束）；当 `idle >= eff_ttl` 或活跃上下文水位（优先读取本地 `transcript.jsonl` 最后一条有效 `PLANNER_RESPONSE` 的 `input_tokens + cache_read_tokens`，不可用时回退至 `tokens_used()` 与启发式估算）`>= 140k`（Phase 3.5 `LocalGateFix` 水位下调至 `135k` 以避开 `>150k` 缓存驱逐悬崖，且直接生效不被 `140k` 覆盖）时自动执行 **Checkpoint Clean Reboot**（冷重启 Fix 自动预注入 `±40` 行带行号源码摘录，严禁对预注入文件无界整文件 `read_file`）。R2+ 若既有 `dual-session-parallel` 双轴均过期且需双轴复审、真实生产净增量 `0 < inc_prod_bytes <= r2_reboot_single_turn_max_prod_bytes`（默认 `15000`）且合并载荷不超阈值，自动收敛为单会话单 Turn 双轴合并复审（避免双份冷启动底座税）。Phase 4 静态前缀会注入 Phase 3.5 本地门禁已执行命令、耗时与日志路径，Reviewer 须优先复用门禁结果，**对已完整内联 Diff 的文件严禁无界整文件 `read_file`**，严禁重复执行 `git status`/`git branch`/`git log`/`ls` 或已通过门禁命令，并单轮并行批量读取变更函数上下文（目标 `<200s` 保全 `270s` TTL）；单会话 Turn 2（Spec 轴）直接复用 Turn 1 已核验上下文与门禁/git 状态。
>
> **通道模型路由生效机制**：通道 A（`run_workflow`）使用 `type_name="self"` 直接传入精确模型与思考强度（如 `Gemini Helium (Low/Medium/High)`、`Gemini Neon (Medium/High)`），避免自定义 Agent frontmatter 中的 `model: inherit` 覆盖降档配置；若模型不可用则自动降级至 `flash_lite` / `flash` / `pro`。通道 B（原生 `invoke_subagent` / `agy` CLI）同样按上表精确路由。

## 执行步骤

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
  - **无需自读工作流脚本或大范围通读 `agent-rules/`**：Phase 0 会自动完成 `state.json` 初始化、`git_baseline` 采集（自动隔离工作区既有脏文件，不触碰无关改动）、仓库规范扫描（含安全展开 `AGENTS.md` / `CLAUDE.md` 引用的 `agent-rules/*.md` 相对规范）与构建环境探测（如 JDK/Maven/Node/Python 版本提示），主会话**勿提前大范围通读 `agent-rules/`**，直接传 `Args` 启动即可。
  - 明确为标准改动时可直接指定 `tier="M"`；常用参数：`Args = {"requirement": "<用户需求>", "tier": "auto", "profile": "balanced", "max_rounds": 3}`。
- **起点 B（已有执行计划，跳过规划直达实施 + 本地门禁 + 双轴评审闭环）**：
  - **情况 B1：已有 `.handoff/<task-id>/01-plan-handoff.md`**（例如已通过 `/plan-handoff` 生成）：
    直接以 `Args = {}`（自动匹配活跃未完结任务）或 `Args = {"task_id": "<task-id>", "skip_plan": True, "max_rounds": 3}` 启动通道 A。
  - **情况 B2：已有对话中的执行计划（如刚通过内置 `/plan` 生成）、满足上述 B2 三条硬判定清单（① 主会话已读核心目标文件并定位根因与方案；② 预计改动文件 `≤ 10` 个；③ 无需大规模全仓未知探索）或外部 Markdown 计划文件**：
    1. 调用 `init_workflow(workspace_path=<仓库根目录>, requirement=<一句话需求摘要>, tier="auto", profile="balanced", max_rounds=3)` 获取 `task_id`。
    2. 调用 `save_plan_handoff(workspace_path=<仓库根目录>, task_id=task_id, content=<完整既有执行计划，必须含 AC-1, AC-2... 编号验收标准>, planned_files=[...], fast_verify_commands=[...], full_verify_commands=[...])` 落盘为 `01-plan-handoff.md`（新建文件标 `new:`，验证命令必须可执行且无占位符，确保一次通过契约校验）。
    3. 以 `Args = {"task_id": task_id, "skip_plan": True, "max_rounds": 3}` 启动通道 A。

### 1. 选择执行通道

#### 通道 A（推荐，全自动 + 0-Token Gatekeeper + 缓存/水位治理）：Dynamic Workflow 编排
通过 `run_workflow` 执行本插件脚本 `scripts/agy_pdd_workflow.py`：
- 从头规划：`Args = {"requirement": "<用户需求>", "tier": "auto", "profile": "balanced", "max_rounds": 3}`
- 已有计划直达闭环：`Args = {"task_id": "<task-id>", "skip_plan": True, "max_rounds": 3}`
- 已有代码断点续跑（跳过规划与首轮实施，直达 Phase 3.5 本地门禁 + 双轴评审）：`Args = {"task_id": "<task-id>", "skip_impl": True, "max_rounds": 3}`
- **P2 顺手修复续跑闭环**（针对已 `APPROVED` 且存在 P2 的活跃任务，复用原 `git_baseline` 与顺延轮次 → 本地门禁 → 范围锁定双轴复审 → 自动 Phase 6 收尾）：
  - 修复全部 P2：`Args = {"task_id": "<task-id>", "p2_fix_all": True}`
  - 修复指定 P2：`Args = {"task_id": "<task-id>", "p2_fix_items": [1, "P2-3"]}`（支持 1-based 序号、`P2-N`、精确/子串文本）
- **跳过 P2 一键极省收尾**（跳过 Phase 1–5，要求状态已 `APPROVED`，仅 1 次 `Helium Low` 提交/推送/清理）：`Args = {"task_id": "<task-id>", "closeout_only": True}`
- 常用可调参数：
  - `tier`: `"auto"` / `"S"` / `"M"` / `"L"`
  - `profile`: `"balanced"` / `"economy"` / `"quality"`
  - `blocking_policy`: `"P0+P1"`（默认）/ `"P0"`
  - `run_local_gate`: `True`（默认开启 Phase 3.5 本地确定性门禁；开启时 Work Agent 仅跑 `fast_verify_commands`，由 Phase 3.5 统一执行全量校验避免重复编译测试）
  - `local_gate_mode`: `"auto"`（默认分层/并行保活 TTL：同步跑 `fast_verify_commands`，额外耗时 `full_verify_commands` 超过宽限窗后与 Phase 4 Review 并行重叠，并在 `APPROVED` 前强制汇合或 VETO、`CHANGES_REQUESTED` 时自动取消在途进程）/ `"serial"`（严格同步串行跑完全量门禁再进 Review）
  - `local_gate_parallel_grace_seconds`: `10.0`（`local_gate_mode="auto"` 下额外 `full_verify_commands` 同步等待宽限秒数，快失败/短超时仍在宽限窗内以 0 Review Token 直接打回，`0` 表示立即并行）
  - `local_gate_timeout_seconds`: `90`（单条本地门禁命令超时秒数，支持实时进度日志、超时防死锁以及 Work Agent 通过 `updated_full_verify_commands` 自愈修复挂起命令）
  - `inline_diff_max_bytes`: `45000`（默认 45KB，超限时优先内联生产代码 Diff，大体积单测按路径索引）
  - `new_file_inline_max_chars`: `24000`（新增未跟踪文件防双重读阈值：`<= 24k` 标注 `COMPLETE` 完整内联并禁重读，`> 24k` 仅输出 0-Token 符号大纲索引，杜绝半截截断诱导整文件重读）
  - `prod_func_context_max_chars`: `16000`（生产变更文件 0-Token 改动函数完整体预注入总预算，自动跳过已在 `-U6` 内完整展示的小函数，`<= 0` 关闭）
  - `force_dual_session_review`: `False`（默认按载荷 ≤35k / >35k、**生产补丁** `prod_patch_bytes > 45KB`、（总补丁 `patch_bytes > 120KB` 且 `prod_patch_bytes >= 15KB`）或非 `p2_fix_mode` 首轮 `prod_files >= 6 && prod_patch_bytes >= 20KB` 时自动拆双并行）
  - `auto_commit`: `True`（常规 `P0=P1=P2=0`、P2 续跑 `APPROVED` 或 `closeout_only=True` 时自动安全提交）
  - `auto_push`: `True`（`git commit` 成功后自动 `git push`，无 upstream 自动 `-u`）
  - `auto_cleanup`: `True`（`git commit` 成功后自动清理 `.handoff/<task-id>/` 及匹配的 `.active-workflow.json`，空 `.handoff/` 一并删除）
  - `commit_mode`: `"auto"`（默认：优先 0-Token 复用 Work Agent `suggested_commit`，记为 `0-token-work-agent`；缺失时 `economy` 档走 0-Token 确定性提交模板，其余档位调 1-shot `Gemini Helium (Low)`）/ `"llm"`（强制调 Committer LLM）/ `"template"`（强制 0-Token 模板）
  - `commit_model`: `""`（可选覆盖 Phase 6 `committer` 模型，默认 `Gemini Helium (Low)`）
  - `p2_reviewer_model`: `""`（可选覆盖 `p2_fix_mode` 复审 `p2_reviewer` 降档模型，默认按 `TIER_MODEL_MATRIX` 路由）
  - `p2_single_turn_max_bytes`: `30000`（`p2_fix_mode` 首轮真实增量 diff ≤30KB 或生产代码净增量 ≤`p2_single_turn_prod_max_bytes` 且非 L 级/非强制双会话时启用 `single-session-single-turn-combined` 单 Turn 独立双轴合并复审；超阈值或 R+1 回退平滑切换 `single-session-two-turn` 并复用暖会话；`p2_fix_mode` 会透传前序任务摘要与 `suggested_commit` 要求合并概括全任务，缺失或非法时保底保留前序合法 `suggested_commit`）
  - `p2_single_turn_prod_max_bytes`: `18000`（`p2_fix_mode` 首轮生产代码净增量字节阈值，避免大体积单测补丁误推入双会话）
  - `cache_ttl_seconds`: `270`（持久会话 TTL 上限秒数，`0` 强制立即过期）
  - `cache_ttl_tiered`: `True`（默认开启按活跃上下文水位分段收紧 `idle` TTL：`ctx < 80k` → `240s`、`80k <= ctx < 120k` → `210s`、`ctx >= 120k` → `150s`，日志同时附带基于 `turn_t0` 的 `prefix_age`；设为 `False` 时退化为固定 `cache_ttl_seconds`）
  - `r2_reboot_single_turn_max_prod_bytes`: `15000`（R2+ 非 `L` 级、非 `p2_fix_mode`、非强制双会话下，`dual-session-parallel` 双轴会话均已不可温复用且均需执行时，若真实生产净增量 `0 < inc_prod_bytes <= 15000` 且合并载荷 ≤ `single_session_review_max_tokens`，自动收敛为 `single-session-single-turn-combined` 单会话单 Turn 双轴合并复审；`<= 0` 关闭）
  - `context_watermark_tokens`: `140000`（持久会话常规活跃上下文水位阈值，优先取本地 `transcript.jsonl` 最后一条有效 `PLANNER_RESPONSE`）
  - `local_gate_fix_watermark_tokens`: `135000`（Phase 3.5 `LocalGateFix` 水位阈值，避开 `>150k` 长上下文缓存驱逐悬崖，且直接生效不被 `140k` 覆盖）
  - `same_round_turn2_watermark_tokens`: `180000`（`single-session-two-turn` 同轮 Turn 2 Spec 轴水位豁免阈值；跨轮 R2+ 仍受 `context_watermark_tokens=140000` 约束）
  - `dual_session_patch_bytes`: `45000`（**生产代码补丁** `prod_patch_bytes` 超阈值时自动分流至 `dual-session-parallel` 双会话并行，排除测试与纯文档文件；`<= 0` 关闭）
  - `dual_session_raw_patch_bytes`: `120000`（总原始补丁 `patch_bytes`（含测试与文档）的高水位兜底阈值，须同时满足 `prod_patch_bytes >= dual_session_raw_min_prod_patch_bytes` 才分流至 `dual-session-parallel`；`<= 0` 关闭）
  - `dual_session_raw_min_prod_patch_bytes`: `15000`（触发总补丁高水位兜底所需的最小生产补丁字节数，避免纯测试/文档大 diff 误拆双并行；设为 `0` 退化为无条件兜底）
  - `dual_session_min_files`: `6`（非 `p2_fix_mode` 首轮**生产文件**数达阈值且生产补丁 `>= dual_session_min_files_prod_patch_bytes` 时自动分流至 `dual-session-parallel`，排除测试与纯文档文件）
  - `dual_session_min_files_prod_patch_bytes`: `20000`（非 `p2_fix_mode` 首轮多生产文件分流的生产补丁字节阈值，避免文档/单测附件误拆双并行）
  - `r1_single_turn_max_bytes`: `15000`（Tier S 非 `p2_fix_mode` 首轮 `0 < routing_patch_bytes <= 15KB` 且 `prod_files <= r1_single_turn_max_prod_files` 时启用 `single-session-single-turn-combined`，R2+ 自动回退双 Turn 暖复用；`<= 0` 关闭）
  - `r1_single_turn_max_prod_files`: `3`（Tier S / Tier M 轻生产改动 R1 单 Turn 合并的最大生产文件数阈值）
  - `r1_tier_m_single_turn_max_prod_bytes`: `20000`（Tier M 非 `quality`、非 `p2_fix_mode` 首轮轻生产改动 `prod_patch_bytes <= 20KB`、`prod_files <= r1_single_turn_max_prod_files`、总补丁未触发 `dual_session_raw_patch_bytes` 兜底且载荷 `<= r1_tier_m_single_turn_max_payload_tokens` 时启用 `single-session-single-turn-combined`，R2+ 自动回退双 Turn 暖复用；`<= 0` 关闭）
  - `r1_tier_m_single_turn_max_payload_tokens`: `25000`（Tier M R1 单 Turn 合并的最大静态载荷估算 token 阈值）
  - `p2_light_work_max_items`: `2`（轻量 `p2_fix_mode` 续跑选修项 `<= 2`、非 `quality`、无显式 `implementer_model`/`work_model`/`impl_model` 覆盖且原模型为 `Gemini Helium (High)` 时自动降档至 `Gemini Helium (Medium)` 全程锁模；`<= 0` 关闭全部 P2 降档）
  - `p2_light_work_localized_max_items`: `4`（`p2_light_work_max_items > 0` 时，对 `3–4` 项具备精确 `file:line` 锚点、单处行跨度 `<= 30` 行、受影响生产文件 `<= 3` 且不含重构/架构/并发/迁移等高危关键词的单点微调 P2 同样自动降档至 `Gemini Helium (Medium)` 锁模；`<= p2_light_work_max_items` 关闭扩展）
  - `standards_max_chars`: `18000`（Planner / Scout / Plan Critic / Standards Reviewer / Single-Session Reviewer 首轮的规范摘要字符预算；低优先级非编码业务/领域/岗位/提示词文档在任何预算下均禁止内联正文与长 TOC，仅输出单行路径索引；多高优先级文件共存时按配额保护防挤出核心规则）
  - `work_standards_max_chars`: `8000`（Work Agent R1 与 L 级 Parallel Worker 的规范摘要字符预算）
  - `recheck_standards_max_chars`: `4000`（`dual-session-parallel` 的 Spec Reviewer、`recheck-light` 与 `p2_fix_mode` 冷启动前缀的紧凑规范摘要字符预算；`spec_static_prefix` 与 `shared_static_prefix` 保持同标题文案，无超限时字节对齐）
  - `target_range_context_lines`: `15`（Work R1 `target_ranges` 0-Token 锚点预注入上下扩展行数）
  - `target_range_max_file_chars`: `14000`（Work R1 `target_ranges` 单文件预注入字符预算；生产文件优先，超出预算的锚点确定性输出至「未注入的目标锚点清单」）
  - `target_range_max_total_chars`: `32000`（Work R1 `target_ranges` 总预注入字符预算）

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
  - 当 `Local Gate PASS` 且 `closeout_status` 为 `AWAITING_P2_DECISION` 或 `COMPLETED` 时，主会话应直接基于 `FINAL_SUMMARY` / `CLOSEOUT_RESULT` / 评审报告汇总汇报，**禁止再重复执行 `git status` / `git diff` / `git log` 或重跑已通过测试命令**（仅在 `PUSH_FAILED` / `COMMIT_FAILED` / `BLOCKED_SECRET_FILE` 或用户明确要求演示时例外）。
  - 任务 ID、Tier/Profile、分支与变更文件概览（`branch` / `changed_files`）、评审模式（单 Turn 合并 / 单会话两轮 / 双会话并行）、最终状态（`APPROVED` / `ESCALATED`）、总轮次与重启次数
  - 双轴最终结论（Standards 轴 / Spec 轴 P0 与 P1 数量）
  - Phase 6 收尾结果（`closeout_status`、`commit_sha`、`push_status`、`cleaned`；若 `PUSH_FAILED` 明确标注「已提交未推送」及错误详情；若 `COMMIT_FAILED`/`BLOCKED_SECRET_FILE` 提示现场已保留）
  - 若尚存待决 P2 建议，逐条编号列出等待用户决策。
  - `FINAL_SUMMARY` 日志包含 `branch=...`、`changed_files=...`，在原有 `tokens(...)` 后确定性追加 `by_model(...)` 分模型消耗与缓存命中率统计（`state["metrics"]["by_model"]` 各桶同步写入 `cache_hit_rate` 与 `eff_in`），并在末尾追加 `obs(calls=..., cold_start_in=..., eff_in=...)`（`calls` 与 `cold_start_in` 仅统计本次运行专属 `run_session_ids`，避免 `p2_fix_mode` / `skip_plan` 续跑混入历史会话；优先从本地 `transcript.jsonl` 统计，不可用时回退至会话 turns + 1-shot LLM 调用数）。Phase 6 `AI-Model` Trailer 优先读取 `state["primary_implementer_model"]`（防止轻量 P2 自动降档覆盖主实现模型）。
