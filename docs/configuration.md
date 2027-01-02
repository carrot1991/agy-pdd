# 参数配置与进阶用法

> 返回 [README](../README.md) · 查看 [架构与模型路由](architecture.md) · 查看 [基准测试与效果量化](benchmarks.md)

---

## 常用入口

- **从需求全自动闭环（自动分级，默认 `balanced` 档）**：
  ```text
  /agy-pdd <你的开发需求>
  ```
- **档位快捷入口（显式锁定对应 `profile`，支持带需求或裸输入续跑）**：
  - `/agy-pdd-lean <需求>`：显式锁定 `profile="lean"`（极省主力档，默认 `max_rounds=2`）
  - `/agy-pdd-economy <需求>`：显式锁定 `profile="economy"`（省额平衡档）
  - `/agy-pdd-quality <需求>`：显式锁定 `profile="quality"`（极致质量档）
- **已有执行计划，裸输入 `/agy-pdd` 自动跳过规划**：
  当前对话刚通过内置 `/plan` 生成计划（或主会话已完成深度调研与方案澄清），或仓库 `.handoff/.active-workflow.json` 存在未完结且已有 `01-plan-handoff.md` 的任务时，直接输入 `/agy-pdd`（或 `Args = {"task_id": "<id>", "skip_plan": True}`）即可跳过 Phase 1，直达实施 + 本地门禁 + 双轴评审闭环。
- **已有代码改动，直接送审**：
  传入 `Args = {"skip_impl": True}` 跳过 Phase 1 与首轮 Work Agent，直接执行 Phase 3.5 本地门禁 + 独立双轴评审与后续修复闭环。
- **按阶段独立调用**：
  - `/plan-handoff`：只读分级规划并落盘 `01-plan-handoff.md`
  - `/impl-handoff`：按 Plan Handoff 锁模实施并本地验证
  - `/review-handoff`：独立上下文双轴（Standards + Spec）代码评审与 P0/P1 门禁

---

## 工作流参数全量参考（`Args`）

| 分类 | 参数 | 默认值 | 说明 |
|---|---|---|---|
| **分级与策略** | `workspace_root` | `""` | 可选跨仓目标路径（兼容 `workspace_path`），优先于 `Cwd` 与 `WORKSPACES[0]`；跨仓时自动注入 `[Cross-Workspace Mode]` 子代理护栏 |
| | `tier` | `"auto"` | `"auto"` / `"S"` / `"M"` / `"L"` |
| | `profile` | `"balanced"` | `"balanced"` / `"economy"` / `"lean"`（极省主力档）/ `"quality"` |
| | `use_slim_agents` | `"auto"` | 主 Agent 显式控制极简子 Agent（`True`/`False`/`"auto"`）；未传时续跑继承 `state.json`，新任务 `lean`/`economy` 默认 `True`、`balanced`/`quality` 默认 `False`，不可用自动 0-Token 回退 `self` |
| | `extra_constraints` | `""` | 走极简子 Agent 时透传 1–2 句个人全局规则摘要（支持字符串或数组，持久化供续跑继承） |
| | `blocking_policy` | `"P0+P1"` | `"P0+P1"`（默认）或 `"P0"` |
| | `max_rounds` | `3` | 最大评审返工轮次（`lean` 档默认 `2`） |
| | `inline_plan_mode` / `lean_review_policy` / `collect_p2` / `plan_max_chars` | 按 `profile` 默认 | `lean` 档默认 `"auto"` / `"auto"` / `False` / `2500`；非 `lean` 档默认 `"off"` / `"full"` / `True` / 按 Tier |
| | `enable_scouts` / `enable_plan_critique` | 按 Tier/`profile` 默认 | `enable_scouts` 非 `lean` 且 Tier L 默认开启（命中 `<=60` 文件 0-Token 预检自动跳过）；`enable_plan_critique` 仅 `quality` + Tier L 默认开启 |
| | `lean_skip_review_max_prod_files` / `lean_skip_review_max_prod_bytes` / `lean_dual_session_patch_bytes` | `3` / `15000` / `80000` | `lean` 档门禁直通免审最大生产文件数/字节数及双会话分流阈值 |
| **断点与跳过** | `plan_content` | `""` | B2 一键直达（别名 `plan_markdown`）：在 `run_workflow` 中直传完整计划正文（必含 `AC-1, AC-2...`），配合可选 `planned_files`、`fast_verify_commands`/`full_verify_commands`/`verify_commands`、`target_ranges`、`callee_ranges`、`parallel_groups`、`title`，Phase 0 落盘前 Fail-Fast 校验并 0-Token 物化 `01-plan-handoff.md` 跳过规划（无需先调 `init_workflow` + `save_plan_handoff`） |
| | `skip_plan` | `False` | 已有计划文件时跳过 Phase 1 |
| | `skip_impl` | `False` | 已有代码改动时跳过 Phase 1 与首轮 Work Agent，直达本地门禁 + 双轴评审 |
| **本地门禁与评审** | `run_local_gate` | `True` | 开启 Phase 3.5 确定性本地门禁 |
| | `local_gate_mode` | `"auto"` | `"auto"`（快门禁同步 + 额外全量超宽限与 Review 并行保 TTL，APPROVED 前汇合/VETO，CHANGES_REQUESTED 取消在途）/ `"serial"`（严格串行） |
| | `local_gate_parallel_grace_seconds` | `10.0` | `local_gate_mode="auto"` 下额外全量命令的同步等待宽限秒数 |
| | `local_gate_timeout_seconds` / `full_verify_timeout_seconds` / `max_gate_retries` | `90` / `240` / `2` | 快门禁单命令超时（`90s`）、全量门禁单命令超时（`240s`，解耦慢测试避免 `go test -race`/`mvn test` 等健康全量套件误超时；仅显式传 `local_gate_timeout_seconds` 时向后兼容同值生效，续跑自动继承）及连续门禁失败触发 Surgeon / 终止上限 |
| | `enable_static_ast_gate` | `True` | Phase 3.5 0-Token 静态 AST 规范门禁（检查裸 `except:`、静默吞异常、未脱敏密钥输出；`skip_impl=True` 自动并入评审报告） |
| | `enable_local_gate_env_blocker_memory` | `True` | 宿主机只读/外部环境阻塞经独立 Surgeon 核验后按指纹跨轮记忆，新增回归立即打回（`lean` 不免审）；确定性本地门禁全绿时自动覆盖过时的 `tests_passed=False` 自报值并保留 `impl_reported_failed=True` 遥测 |
| | `sibling_gate_retry_delay_seconds` | `10.0` | 活跃兄弟文件引发同包瞬态编译失败（日志命中 `sibling_excluded_files` 且不命中本任务范围、且无非命令硬失败）时，打回/升级 Surgeon 前至多 1 次短退避自动重试秒数（`<= 0` 关闭） |
| | `inline_diff_max_bytes` | `45000` | 内联 Diff 上限（超限时优先内联生产代码） |
| | `new_file_inline_max_chars` | `24000` | 新增未跟踪文件防双重读阈值（`<=24k` 标 `COMPLETE` 完整内联禁重读，`>24k` 仅输出符号大纲索引） |
| | `prod_func_context_max_chars` | `16000` | Phase 4 0-Token 生产变更函数完整体预注入预算（`<= 0` 关闭） |
| | `callee_contract_max_chars` | `8000` | Phase 4 0-Token 同仓被调依赖契约预注入预算（AST 解析含 ABC 子类穿透，严格去重，`<= 0` 关闭） |
| | `test_diff_inline_max_bytes` | `6000` | Phase 3.5 全量门禁通过时超大单测 Diff 摘要阈值（含 `skip`/`time.sleep`/删断言反弱化熔断回退原文，`<= 0` 关闭） |
| | `cache_ttl_seconds` | `600` | 持久会话 TTL 上限秒数（`0` 强制立即过期） |
| | `cache_ttl_tiered` | `True` | 默认开启以空闲间隔 `idle = now_ts - last_active_ts` 为主判据（日志附基于 `turn_t0` 的 `prefix_age`），按活跃上下文水位分段收紧有效 TTL（`<100k: 600s` / `100k–150k: 540s` / `>=150k: 480s`，受 `cache_ttl_seconds=600` 约束） |
| | `cross_session_prefix_cache_ttl_seconds` | `180` | 跨会话同族系统前缀缓存保活/复用窗口秒数（不跨族、不降质、不覆盖显式指定；`<= 0` 关闭） |
| | `context_watermark_tokens` | `140000` | 持久会话常规活跃上下文水位阈值（优先读取本地 `transcript.jsonl`） |
| | `local_gate_fix_watermark_tokens` | `135000` | Phase 3.5 `LocalGateFix` 水位阈值（避开 `>150k` 缓存驱逐悬崖，不被 `140k` 覆盖） |
| | `localized_fix_watermark_tokens` | `200000` | 局部小批量修复（`Fix R2+` / `AutoP2Fix` 且 `<=4` 条局部项）动态水位覆写，避免 150K–185K 热 Worker 被误驱逐冷启 |
| | `same_round_turn2_watermark_tokens` | `180000` | 单会话同轮 Turn 2 水位豁免阈值（跨轮仍按 `140000` 约束） |
| | `same_session_plan_mode` | `"same_model"` | Tier M `balanced` 同模型两阶段 Plan-Then-Act（`"same_model"` / `"off"`，非法值抛 `ValueError`；含 0-Token 只读 Fail-Closed 门禁） |
| | `single_session_review_max_tokens` | `35000` | 单会话双轴评审载荷估算 token 上限（超限自动拆双独立并行会话） |
| | `force_dual_session_review` | `False` | 强制启用双独立会话并行评审（默认按补丁规模与文件数动态路由） |
| | `dual_session_patch_bytes` | `75000` | **生产代码补丁** `prod_patch_bytes` 超阈值时自动分流双会话并行评审（排除测试与纯文档） |
| | `dual_session_raw_patch_bytes` | `120000` | 总原始补丁 `patch_bytes`（含测试与文档）的高水位兜底分流阈值（需同时满足 `prod_patch_bytes >= dual_session_raw_min_prod_patch_bytes`；`<= 0` 关闭） |
| | `dual_session_raw_min_prod_patch_bytes` | `15000` | 触发总补丁兜底分流所需的最小生产补丁字节数（设为 `0` 退化为无条件兜底） |
| | `dual_session_min_files` | `10` | 非 `p2_fix_mode` 首轮**生产文件**数达阈值且生产补丁 `>= dual_session_min_files_prod_patch_bytes` 时自动分流双会话（排除测试与纯文档） |
| | `dual_session_min_files_prod_patch_bytes` | `35000` | 非 `p2_fix_mode` 首轮多生产文件分流的生产补丁字节阈值 |
| | `r1_single_turn_max_bytes` | `15000` | Tier S 首轮 `0 < patch <= 15KB` 且 `prod_files <= r1_single_turn_max_prod_files` 时走单 Turn 独立双轴合并（`<= 0` 关闭） |
| | `r1_single_turn_max_prod_files` | `3` | Tier S R1 单 Turn 合并的最大生产文件数阈值 |
| | `r1_tier_m_single_turn_max_prod_files` | `8` | Tier M（非 `quality`）R1 单 Turn 合并的最大生产文件数阈值 |
| | `r1_tier_m_single_turn_max_prod_bytes` | `30000` | Tier M（非 `quality`）首轮 `prod_patch_bytes <= 30KB`、`prod_files <= 8` 且载荷 `<= 28k` 时走单 Turn 独立双轴合并（`<= 0` 关闭） |
| | `r1_tier_m_single_turn_max_payload_tokens` | `28000` | Tier M R1 单 Turn 合并的最大载荷估算 token 阈值 |
| | `r2_reboot_single_turn_max_prod_bytes` | `15000` | R2+ 双会话均过期且生产净增量 `<= 15KB` 时收敛为单 Turn 合并复审阈值（`<= 0` 关闭） |
| | `r2_warm_single_turn_max_prod_bytes` | `15000` | R2+ 单会话双轴均需复审且生产增量 `<= 15KB` 时走热会话单 Turn 合并复审（仅单轴需复审时仍走 `Axis Skip`，`<= 0` 关闭） |
| | `target_range_context_lines` / `target_range_max_file_chars` | `15` / `14000` | Work R1 `target_ranges` 0-Token 锚点预注入上下文行数与单文件字符上限 |
| | `target_range_max_total_chars` | `38000` | Work R1 `target_ranges` 0-Token 预注入总字符预算（支持两阶段余量小文件 `COMPLETE` 合并） |
| | `target_range_coalesce_max_lines` | `260` | 小型生产文件在预算余量内整文件合并并标注 `COMPLETE` 的行数上限（`<= 0` 关闭） |
| | `work_callee_max_total_chars` | `10000` | Work R1 独立预算预注入只读依赖契约（合并 Planner `callee_ranges` 与 AST 同仓导入兜底，`<= 0` 关闭） |
| | `p2_light_work_max_items` | `2` | 轻量 `p2_fix_mode` 续跑（选修 `<= 2` 项、非 `quality`、无显式覆盖）自动降档 `Helium Medium` 锁模（`<= 0` 关闭全部 P2 降档；`use_slim_agents=True` 时解除 Prefix Cache Guard 拦截直接降档） |
| | `p2_light_work_localized_max_items` | `4` | `3–4` 项单点微调 P2（精确行号、`<=30` 行跨度、生产文件 `<=3`、无重构/并发高危词）自动降档 `Helium Medium` 上限 |
| | `auto_fix_p2_max_items` | `4`（`balanced`），其余 `0` | 热缓存直通 P2 闭环阈值（`balanced` 未显式传参时默认 `4` 且 `auto_fix_p2_localized_only=True`；其余档默认 `0`；显式传参非法/负值安全钳位为 `0`，且 `localized_only` 默认 `False`；并行双评后支持热复用 `standards_reviewer`） |
| | `auto_fix_p2_localized_only` | `True`（`balanced` 默认），其余 `False` | 当为 `True` 时仅对局部单点 P2 批（`_is_localized_p2_batch` 为真：精确行号、跨度 `<=30` 行、文件 `<=4`、生产文件 `<=3` 且无重构/并发关键词）执行自动热修，否则回退暂停 `AWAITING_P2_DECISION` |
| | `standards_max_chars` / `work_standards_max_chars` / `recheck_standards_max_chars` | `18000` / `8000` / `4000` | 按角色分级的仓库规范摘要字符预算（Planner/Standards `18k`、Work R1 `8k`、Spec/复审/`p2_fix_mode` `4k`；低优文档恒为单行索引） |
| | `requirement_passthrough_max_chars` | `6000` | 向 Plan Critic、Work Agent 与双轴评审前缀静态透传原始用户需求的字符预算（超长时自动保留后文显式签名/常量/契约行，防 Planner 缩写导致签名衰减，`<= 0` 关闭） |
| **P2 与收尾** | `p2_fix_all` / `p2_fix_items` | `False` / `[]` | P2 顺手修复续跑闭环（支持 1-based 序号、`P2-N` 与文本匹配） |
| | `p2_reviewer_model` | `""` | 可选覆盖 P2 复审 `p2_reviewer` 独立降档模型（默认按矩阵路由） |
| | `p2_single_turn_max_bytes` | `30000` | `p2_fix_mode` 首轮真实增量 diff ≤30KB 或生产增量 ≤`p2_single_turn_prod_max_bytes` 时走 `single-session-single-turn-combined` 单 Turn 合并双轴复审，超限或 R+1 回退平滑切换 `single-session-two-turn` |
| | `p2_single_turn_prod_max_bytes` | `18000` | `p2_fix_mode` 首轮生产代码净增量字节阈值（避免大体积单测补丁误推入双会话） |
| | `closeout_only` | `False` | 跳过 P2 一键直达 Phase 6 极省收尾（要求状态已 `APPROVED`） |
| | `commit_mode` | `"auto"` | `"auto"`（优先 `0-token-work-agent`）/ `"llm"` / `"template"` |
| | `commit_model` | `""` | 可选覆盖 Phase 6 `committer` 模型（默认 `Gemini Helium (Low)`） |
| | `auto_commit` / `auto_push` / `auto_cleanup` | `True` | Phase 6 自动提交 / 推送 / 清理 `.handoff` 开关 |
| **可观测性与通知** | `observability_enabled` | `True` | 开启结构化事件流（`events.jsonl`）、实时状态快照（`live-status.json`）与跨任务持久化账本（`runs.jsonl`）；也可在 Antigravity 左侧导航栏/侧边栏打开 **AGY PDD 观测** MCP App 的「⚙️ 通知设置」界面可视化配置 |
| | `telemetry_dir` | `""` | 自定义跨任务归档目录（默认读取 `AGY_PDD_TELEMETRY_DIR` → `~/.gemini/config/plugin-data/agy-pdd/telemetry`） |
| | `notify_webhook_url` | `""` | 可选零依赖 Webhook URL（支持自动适配钉钉 / 企微 / 飞书 / 通用 JSON；也可通过 `AGY_PDD_NOTIFY_WEBHOOK_URL` 配置） |
| | `notify_macos` | `False` | 可选 macOS 原生系统通知中心弹窗（也可通过 `AGY_PDD_NOTIFY_MACOS=1` 开启） |
| | `notify_cmd` | `""` | 可选自定义通知命令（通过安全环境变量 `AGY_PDD_EVENT` / `AGY_PDD_TITLE` / `AGY_PDD_MESSAGE` / `AGY_PDD_TASK_ID` / `AGY_PDD_STATUS` 传参；也可通过 `AGY_PDD_NOTIFY_CMD` 配置） |
| | `notify_events` | `["plan_done", "gate_fail", "review_verdict", "awaiting_p2", "workflow_end"]` | 触发外部通知的里程碑事件白名单（传 `["all"]` 接收全部事件） |

---

## 典型场景配置示例

### 1. 日常开发（默认 `balanced`，纯本地代码自动启用极简子 Agent）

```text
/agy-pdd 为订单服务新增幂等性校验并补充单元测试
```

### 2. 高频轻量改动（极省 `lean` 档，省额近 60%）

```text
/agy-pdd-lean 修复日期解析边界条件导致的空指针异常
# 或等价写法：/agy-pdd profile=lean 修复日期解析边界条件导致的空指针异常
```

### 3. 核心架构重构（`quality` 档 + Tier L）

```text
/agy-pdd-quality tier=L 重构审批状态机并保证多线程并发安全
# 或等价写法：/agy-pdd tier=L profile=quality 重构审批状态机并保证多线程并发安全
```

### 4. P2 顺手修复与一键收尾

当主流程评审 `APPROVED` 但存在 `P2` 改进建议时，工作流会自动暂停并保留现场（`AWAITING_P2_DECISION`）：
- **修复全部 P2**：传入 `p2_fix_all=True`（≤2 项默认自动降档 `Helium Medium` 锁模修复，增量复审后自动收尾）
- **修复指定 P2**：传入 `p2_fix_items=["P2-1", "P2-3"]`
- **跳过 P2 直接收尾**：传入 `closeout_only=True` 直达 Phase 6 自动提交、推送与清理

---

## GitHub Release 自动更新配置

`agy-pdd` 内置零外部依赖（纯 Python 标准库）的 GitHub Release 自动更新机制：

- **零延迟 `SessionStart` 钩子**：`hooks.json` 注册 `./scripts/session_start_update_hook.py`（全链路 fail-open，跳过子代理会话），仅消费一次性通知（通过 `injectSteps[0].systemMessage`），按检查间隔（默认 `4` 小时）与 `lastCheckAttemptAt` 防抖（`min(interval, 5 分钟)`）拉起完全分离的 `--background` 子进程并立即退出。
- **三种更新模式**（默认 `notify`）：
  - `notify`：后台仅检查 GitHub Release 新版本并记录状态，下次会话开头一次性提醒，绝不静默覆盖本地文件。
  - `auto`：经安全校验 + 隔离暂存 + 实时 MCP stdio `initialize`/`tools/list` 冒烟测试后原子替换本地文件（`plugin.json` 最后提交）。对 `symlink`、`git-dirty`、`dev-source` 安装类型绝不静默覆盖。
  - `off`：关闭全部后台更新检查。
- **安全与完整性校验**：严格限制 HTTPS 可信 GitHub 域名（含重定向并剥离跨域 `Authorization`）、防御 TarSlip/ZipSlip 与软链接/设备文件、持久化 `knownTagCommits`（最多 24 条）防 Tag 劫持（`--force` 不可绕过），并支持 `SHA256SUMS.txt` 元数据（`# tag:`/`# commit:`）与 `hmac.compare_digest` 摘要校验。
- **状态隔离**：默认目录 `~/.gemini/cache/agy-pdd`；非默认安装目录按规范化路径 SHA-256 前 16 位隔离到 `installs/<key>/`。

### 维护命令

```bash
# 通过 install.py（或 ./install.sh / .\install.ps1 透传）
python3 scripts/install.py update --check [--json]
python3 scripts/install.py update --prompt          # 交互 [y]es/[n]o/[s]kip（PowerShell 请用 --prompt，避免 -i 与公共参数冲突）
python3 scripts/install.py update --force [--skip-validate]
python3 scripts/install.py update --skip-version 2.3.0
python3 scripts/install.py update --skip-version none
python3 scripts/install.py config
python3 scripts/install.py config --auto-update notify|auto|off --interval 4 --repo https://github.com/carrot1991/agy-pdd
python3 scripts/install.py config --reset

# 或直接调用独立更新器脚本
python3 scripts/updater.py --check --json
python3 scripts/updater.py --skip-version 2.3.0
python3 scripts/updater.py --clear-skip

# 发版打包标准化归档与 SHA256SUMS.txt
python3 scripts/release.py package v2.2.3 --output-dir dist
```

### 环境变量覆盖

| 环境变量 | 说明 | 默认值 |
|---|---|---|
| `AGY_PDD_AUTO_UPDATE` | 更新模式：`notify` / `auto` / `off` | `notify` |
| `AGY_PDD_UPDATE_INTERVAL_HOURS` | 后台检查间隔（小时） | `4` |
| `AGY_PDD_REPO` | GitHub 仓库 URL 或 `owner/repo` | `https://github.com/carrot1991/agy-pdd` |
| `AGY_PDD_CACHE_DIR` | 缓存与状态目录 | `~/.gemini/cache/agy-pdd` |
| `AGY_PDD_REQUIRE_CHECKSUMS` | 设为 `1` 时强制要求 Release 附带并通过 `SHA256SUMS.txt` | `0` |
| `GITHUB_TOKEN` | 可选，用于缓解 GitHub API 匿名限流（跨域重定向自动剥离） | 空 |
