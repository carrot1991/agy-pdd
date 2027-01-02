# Changelog

本项目的所有重要变更都将记录在此文件中。

格式基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号严格遵循 [语义化版本（Semantic Versioning）](https://semver.org/lang/zh-CN/)。

- **版本号单一真相源**：`plugin.json` 中的 `version` 字段。
- **发布自动化**：通过 `python3 scripts/release.py` 统一校验版本号同步、创建 Git Tag，并结合 GitHub Actions（或可选的 GitLab Release）自动发布。

## [Unreleased]

## [v2.3.2] - 2027-01-02

### 新增
- **同仓并发会话文件隔离与冲突硬阻断**：在 `scripts/agy_pdd_workflow.py` 与 `scripts/handoff_mcp_server.py` 双端实现 Work Agent 执行窗口 pre/post 哈希归属追踪（`owned_files`/`owned_file_hashes`，支持 `AWAITING_P2_DECISION`、`LocalGateFix` 与 `closeout_only` 继承），自动隔离兄弟 `.handoff` 活跃任务与外部无 `.handoff` 并发改动，并在共享文件冲突或窗口外篡改时触发 `BLOCKED_CONCURRENT_CONFLICT` 硬阻断；同步消除已删未跟踪产物、等价共享文件 `APPROVED` 死锁与活跃兄弟借残留 `closeout.status` 绕过阻断的边界漏洞。
- **局部 P2 默认热缓存自动闭环（2B）**：新增 `auto_fix_p2_max_items` 与 `auto_fix_p2_localized_only` 参数（`balanced` 未显式传参时默认 `4` + `True`，其余档位默认 `0` + `False`；显式传参严格向后兼容），对 `<= 4` 项局部 P2 直接在当前热会话执行 1 轮热修复、增量复审并直通自动收尾；支持并行双评（`single_reviewer is None`）后热复用 `standards_reviewer`，非局部/重重构/超阈值 P2 仍暂停询问用户。
- **Tier M 同模型同会话两阶段 Plan-Then-Act（3B）**：新增 `same_session_plan_mode`（默认 `"same_model"`，可选 `"off"`），当 `balanced` Tier M 未触发高危升级且 `planner_exec_model == models["implementer"]` 时，Phase 1 在同一 `work_session` 内执行只读规划（附 0-Token 工作区哈希变更 Fail-Closed 守卫与完整 Plan 契约校验），随后无缝热复用进入 Phase 2 实施；Phase 4 独立双轴评审继续保持 100% 独立会话隔离。

### 优化
- **热会话 `finish` Schema 锁模防前缀缓存击穿**：在 `ManagedSession` 新增 `locked_schema_sig` 与 `matches_schema()` 校验；3B 统一锁定 `SAME_SESSION_WORK_SCHEMA` 并精简 `warm_impl_r1_prompt` 去除重复被调依赖摘录；2B Auto P2 与 R2+ 单会话复审复用已锁定 `AXIS_REVIEW_SCHEMA` 的评审会话时保持原 Schema 字节一致，彻底消除热复用时服务端重写工具定义导致的 `cache_read = 0` 缓存击穿。
- **真实缓存 TTL 校准、局部修复动态水位与双评门槛优化（L5）**：基于 12 个真实迁移会话 730 轮日志实证，将默认 `cache_ttl_seconds` 由 `270` 校准至 `600`（分段 `600/540/480s`，阈值 `100K/150K`），同步对齐 MCP `tool_init_workflow` 默认值；新增 `localized_fix_watermark_tokens=200000` 保护 140K–185K 热 Worker 执行局部小修免于无谓冷重启；将 `dual_session_patch_bytes` 默认值由 `45000` 提升至 `75000`，让中等重改动优先走高命中率的 `single-session-two-turn`；并在 `use_slim_agents=True` 下解除无效跨会话 Prefix Cache Guard 拦截。
- **消除 2048 尾部回退税与主控 Pre-Flight 瘦身（L3 + L4）**：强化 `agents/pdd-lean-worker.md` 与工作流提示词的多处编辑/复合命令批处理及同会话禁重读纪律；`_build_local_gate_fix_prompts` 自动解析报错点并 0-Token 预注入 `±30` 行源码摘录；`skills/agy-pdd/SKILL.md` 明示主入口脚本路径 `../../scripts/agy_pdd_workflow.py` 并禁止主会话在启动工作流前预读 `spec-*.md` 全文或参考业务源码。

### 修复
- **加固子 Agent 显式模型路由**：移除 `fallback`、参数覆盖与 CLI 桥接链路中的模糊档位别名（`pro`/`flash`/`flash_lite`）回退，确保子 Agent 严格按显式模型名与强度执行。
- **本地门禁客观采信、Surgeon 兄弟隔离与 `git HEAD` fail-closed 校验**：本地确定性门禁全绿时优先采信客观结果避免自报 `tests_passed=False` 误打回或误唤 Surgeon；Surgeon 注入兄弟文件隔离禁令并支持同包瞬态编译干扰一次退避重试；统一双端 `_is_path_in_git_head` 的 fail-closed 语义；收紧 StaticAST `silent_exception_swallow` 修复建议以明确传播输入校验与存储/IO 异常。

### 基准与工程化
- **刷新 `v2.3.2` 官方脱敏基线快照（`balanced` + `lean` 全量 18/18 PASS、`0 reboots`、`0` 次缓存击穿）**：
  - 新增 [v2.3.2-balanced.md](benchmarks/baselines/v2.3.2-balanced.md)（[JSON](benchmarks/baselines/v2.3.2-balanced.json)）、[v2.3.2-lean.md](benchmarks/baselines/v2.3.2-lean.md)（[JSON](benchmarks/baselines/v2.3.2-lean.json)）与 [v2.3.2-discriminative.md](benchmarks/baselines/v2.3.2-discriminative.md)（[JSON](benchmarks/baselines/v2.3.2-discriminative.json)），保持既有无评审基线与 `economy` 基线不变；
  - `lean` 在 `core` 正向 4 题较无评审 `baseline:neon-high` 降耗跃升至 **`-68.1%`**（`3,242.6k → 1,035.1k`）、提速 **`-52.6%`**（`794s → 376s`），较 `v2.2.1-lean` 再降耗 `-21.6%`、提速 `-24.4%`；在 `discriminative` 正向 2 题较 `neon-high` 降耗 **`-44.0%`**、较 `neon-medium` 降耗 **`-31.2%`**，`D-03` 73 文件迁移提速 `-25.5%`；
  - `balanced` 在默认自带局部 P2 自动清零与自动提交下，`core` 正向 4 题仍较 `neon-high` 降耗 **`-22.0%`**、提速 **`-2.7%`**（`M-01` / `M-02` 缓存命中率跃升至 `80.2%` / `84.5%`）；`discriminative` 正向 2 题降耗 **`-17.3%`**、提速 **`-14.7%`**（`D-02` 命中率 `51.9% → 80.7%`，`D-03` 提速 `-15.5%`）。
- **回归测试扩展至 40 组 E2E + 136 项基准单测**：`scripts/validate_plugin.py` 新增 Scenarios 37–40 完整覆盖显式路由加固、同仓并发隔离、12 会话审计优化及 2B/3B/L3–L5 与 Schema 锁模正反向回归。

## [v2.3.1] - 2026-12-29

### 修复
- **修复 `SessionStart` 更新通知输出格式以严格符合 Antigravity protojson 契约**：`scripts/session_start_update_hook.py` 注入步骤由纯字符串 `{"systemMessage": "..."}` 修正为官方嵌套对象 `{"systemMessage": {"systemMessage": "..."}}`，确保新开会话能够正常反序列化并展示一次性升级/已自动更新提示。
- **新增匿名 GitHub API 限流（403/429）无缝回退通道**：当未配置 `GITHUB_TOKEN` 且出口 IP 触发 `api.github.com` 限流时，`scripts/updater.py` 自动回退至可信 HTTPS `github.com/<owner>/<repo>/releases/latest` 重定向探测最新版本，并通过非交互式 `git ls-remote --tags` 解析真实 peeled commit SHA（完整保留 `knownTagCommits` 防劫持保护与 `SHA256SUMS.txt` 强制校验语义；缺失自定义资产时安全回退官方 source tarball）。
- **补齐回归测试**：在 `benchmarks/tests/test_updater.py` 补齐 `SessionStart` 嵌套契约断言与匿名 403/429 Web 重定向、`git ls-remote` 及推测资产 404 回退单测（40/40 通过）。

## [v2.3.0] - 2026-12-29

### 新增
- **GitHub Release 通道零依赖自动更新机制**：参考 `agy-fast` 架构，采用纯 Python 3 标准库实现完整的“发布 → 探测 → 校验 → 原子更新”闭环：
  - **零延迟 `SessionStart` 后台检查与一次性提醒**：新增 `scripts/session_start_update_hook.py` 并注册至 `hooks.json`（保留现有 `Stop` 门禁钩子），fail-open 绝不阻断会话启动并自动跳过子代理会话；按默认 4 小时间隔与 `lastCheckAttemptAt` 防抖分离式拉起后台检查，在下一次新会话开头通过 `systemMessage` 展示一次性升级或已自动更新通知；
  - **安全优先三模式与 GitHub Release 通道**：新增 `scripts/updater.py`，默认 `notify`（仅提醒不覆盖），支持切换 `auto`（后台自动更新）或 `off`（彻底关闭，支持 `AGY_PDD_AUTO_UPDATE` 等环境变量覆盖）；通过 GitHub Releases API 探测最新正式 SemVer Release，优先下载标准化归档资产 `agy-pdd-v<ver>.tar.gz`（兼容回退官方 source tarball），严格校验 HTTPS 可信 GitHub 域名/重定向目标与 TarSlip/ZipSlip 防护；
  - **防 Tag 劫持、`SHA256SUMS.txt` 校验、隔离暂存冒烟测试与原子替换**：持久化 `knownTagCommits` 硬拦截同版本 force re-tag（含 `--force`），支持恒定时间 `SHA256SUMS.txt` 摘要校验（`AGY_PDD_REQUIRE_CHECKSUMS=1` 可强制要求）；在隔离暂存目录验证 `plugin.json`、必需运行时文件及 `scripts/handoff_mcp_server.py` 真实 stdio JSON-RPC `initialize` + `tools/list` 冒烟测试，全部通过后按文件原子 `os.replace` 替换（`plugin.json` 最后提交）；自动保护 `symlink` / `git-dirty` / `dev-source` 不被静默覆盖，并支持多实例缓存隔离与并发排他锁防 TOCTOU；
  - **CLI 维护子命令与发版资产流水线**：在 `scripts/install.py`（并透传至 `install.sh` / `install.ps1`）新增 `update`（`--check` / `--force` / `--prompt` / `--skip-version` / `--json`）与 `config`（`--auto-update` / `--interval` / `--repo` / `--reset`）子命令；增强 `scripts/release.py`（新增 `package` 子命令生成确定性 `agy-pdd-v<ver>.tar.gz` 与 `SHA256SUMS.txt`，`publish` 自动打包上传）与 `.github/workflows/release.yml` 自动发布 Release 资产。
- **B2 一键直达、跨仓工作区解析与全量门禁超时解耦**：支持 `run_workflow` 单步直传 `plan_content` 自动完成 Phase 0 契约校验与 `01-plan-handoff.md` 落盘；修复跨仓工作区解析并新增本地门禁环境阻塞核验与跨轮记忆；解耦全量门禁超时参数 `full_verify_timeout_seconds`（默认 240s）并增强同步/异步双分支超时自愈提示。

### 优化
- **主入口 Skill 渐进披露重构与开源双语体验升级**：将 `skills/agy-pdd/SKILL.md` 深度参考内容下沉至 `references/workflow-reference.md` 并同步修复协议超限与配置漂移；完成全仓脱敏与中英文双语 `README.md` / `README.en.md`、`SECURITY.md`、`LICENSE` 及 `install.sh` / `install.ps1` / `scripts/install.py` 跨平台一键安装体系；优化子代理排障收敛、脏工作区回传裁剪与插件检索关键词。

### 修复
- **工作流门禁与 Maven 构建探测修复**：修复门禁自愈命令未同步至 `fast` 队列的问题，补齐 `./mvnw` 校验实现并支持 Maven 父 POM JDK 版本自动探测。
- **跨平台 CI 与单测隔离修复**：修复 Windows CI 与浅克隆下的多处兼容问题（统一补丁 LF 换行、UTF-8 编码、cmd.exe 双引号剥离、顶层 `await` 语法编译参数、`fixture_repo` 字节码缓存污染、跨版本脚本导出与轨迹扫描权限分支）。

### 工程化
- **补齐自动更新离线单元测试套件**：新增 `benchmarks/tests/test_updater.py`，完整覆盖 GitHub Release API 探测、域名/重定向白名单、TarSlip/ZipSlip 防护、Tag 劫持拦截、`SHA256SUMS.txt` 校验、隔离暂存与 MCP 实时冒烟测试、原子替换、排他锁、`SessionStart` 钩子、`install.py` 及 `release.py` 全链路回归。

## [v2.2.3] - 2026-12-26

### 新增
- **档位快捷入口技能与防绕过闭环约束**：新增 `/agy-pdd-lean`、`/agy-pdd-economy`、`/agy-pdd-quality` 三个轻量自包含快捷 Skill（显式锁定对应 `profile` 并在新建/续跑时透传覆盖）；在主入口及快捷 Skill 中补充「严禁主会话绕过编排闭环直接改代码」硬约束；将主 README 的架构、配置、基准与发版手册拆分至 `docs/{architecture,configuration,benchmarks,development}.md`。
- **高辨别度质量探针集（`D-01` / `D-02` / `D-03`）与多语言真实外仓重放引擎**：
  - 扩展 `schema.py` / `repo_adapter.py` / `grader.py` / `runner.py`，支持提交前 `base_patch` 与 `preset_overlay_dir` 注入、单用例级外部仓 `repo_source`（含只读 `symlink_paths` 与 `env` 透传）及零污染多语言 `patch_and_command` 隐藏验收（JUnit / Go test / pytest / TAP 解析与冲突测试路径自动复位）；
  - 新增 `benchmarks/engine/local_cases.py` 与 CLI 子命令 `extract-local-case` / `validate-cases`（含带 `base_patch` 内置靶场的无补丁干净态必过反向校验），并将私有外仓目录 `benchmarks/local_cases/` 纳入 `.gitignore` 且提供脱敏模板 `benchmarks/local_cases.example/`；
  - 新增 `D-01`（0 StaticAST 命中纯语义盲审，强制 `require_llm_recall` 与阻断误报上限）、`D-02`（干净 `HEAD` 内置跨模块联锁 Bug 与无高危关键词伪装）与 `D-03`（73 文件扩容大仓多租户隔离与双阶段资金预占架构迁移）。
- **多维质量评分器升级**：`benchmarks/engine/grader.py` 新增缺陷评审全量/阻断级 Precision、StaticAST 与 LLM 独立召回拆分、改动侵入度与单测反弱化观测，并强化 `verify_workflow_integrity` 的别名/点号路径/`_in`/`by_profile` 路由契约校验。

### 修复
- **根治工作流“传话筒契约衰减”盲区（P0）**：在 `scripts/agy_pdd_workflow.py` 新增有界原始用户需求摘录 `_build_original_requirement_excerpt`（默认 `requirement_passthrough_max_chars=6000`，超长 PRD 自动保留后文签名/常量/契约行），静态注入 Plan Critic、Work Agent（含并行子工与冷重启前缀）及 Phase 4 双轴评审前缀（保持 Standards/Spec 字节对齐），并在 Planner 中禁止用 `(...)` 省略用户显式给出的公开签名、参数名与返回类型；修复后 73 文件大仓架构迁移 `D-03` 三档从 `0/3` 跃升至 `3/3 PASS`。
- **修复离线轨迹分析器桌面端会话丢失与父子归并问题**：修复 `benchmarks/engine/transcript_analyzer.py` 多根目录 `brain_root` 覆盖导致桌面端会话静默丢弃的 Bug，实现父子会话 DAG 归并、元数据枚举白名单去噪，并新增 `--exclude-benchmarks` / `--no-group-children` 支持。
- **清理工作流靶场硬编码并修复评分器与 `D-02` 校准问题**：移除 `agy_pdd_workflow.py` 中针对 `ledgerflow` 的专有硬编码；修复 `grader.py` 将预埋 `P1` 阻断缺陷升级标为 `P0` 时误判为「漏报 + 阻断误报」的双倍扣分（新增 `severity_escalated_ids` 透明观测，降级与 P2 误升仍严格拦截）；修正 `D-02` 隐藏测试 `quota_max_amount` 参数冲突。

### 基准与工程化
- **固化 `v2.2.2-discriminative` 官方 5 臂脱敏基线快照并刷新 README / `docs/benchmarks.md`**：
  - [v2.2.2-discriminative.md](benchmarks/baselines/v2.2.2-discriminative.md)（[JSON](benchmarks/baselines/v2.2.2-discriminative.json)）涵盖 `baseline:neon-high`、`baseline:neon-medium`、`pdd:balanced-slim`、`pdd:economy`、`pdd:lean`，全量 **13/13 PASS**、`0 reboots`、`D-01` LLM 独立阻断召回 `100%`（BP `80%–100%`）；
  - 正向 2 题（`D-02 + D-03`）较无评审 `baseline:neon-high` 降耗：`balanced` **`-16.9%`**、`economy` **`-31.7%`**、`lean` **`-41.5%`**（3 组权重方向 100% 一致）；较无评审 `baseline:neon-medium`：`economy` **`-16.1%`**、`lean` **`-28.1%`** 且端到端耗时更快；全量 3 题三档呈现清晰单调梯度（`balanced 3,090.2k` → `economy 2,514.6k (-18.6%)` → `lean 2,014.7k (-34.8%)`）。
- **回归测试扩展至 32 组 E2E + 96 项基准单测**：`scripts/validate_plugin.py` 与 `benchmarks/tests/` 全量覆盖上述全部修复与 9 题公开套件防腐自检。

## [v2.2.2] - 2026-12-26

### 优化
- **Tier M `balanced` 五项零降质高杠杆降本提速（方案 1–5）**：
  - **方案 1 · 放宽 Tier M R1 单 Turn 双轴合并与热会话 R2 单 Turn 合并复审**：将 Tier M（非 `quality`）与 Tier S 的 `prod_files` 阈值解耦（`r1_tier_m_single_turn_max_prod_files=8`、`r1_tier_m_single_turn_max_prod_bytes=30000`、`r1_tier_m_single_turn_max_payload_tokens=28000`）；R2+ 单会话双轴均需复审且生产净增量 `<= r2_warm_single_turn_max_prod_bytes=15000` 时，直接在热会话追加单回合独立双轴合并复审（仅单轴未通过时仍走 0-Token `Axis Skip`）。
  - **方案 2 · 0-Token 同仓被调契约预注入 + 反弱化测试 Diff 预算化 + Reviewer 单轮补读纪律**：新增 `_extract_callee_contract_context`（`callee_contract_max_chars=8000`）基于 AST 解析改动生产代码的 `self._attr.method`/导入函数/同类支撑方法调用并支持 ABC 抽象方法穿透至同文件具体子类实现；新增 `_summarize_test_diff_entry`（`test_diff_inline_max_bytes=6000`）在 Phase 3.5 全量门禁通过、非 `skip_impl`/非 `p2_fix_mode`/非 `quality` 且存在生产改动时将超大单测 Diff 压缩为 `raises`/`calls`/`asserts` 覆盖指纹（命中 `skip`/`xfail`/`time.sleep`/净删断言或上轮阻断项指向该测试文件时自动熔断回退原文）；收紧 Reviewer 信息收集与深度推理两段式纪律（硬限 `<= 1` 轮并行补读），根治 `Neon (High)` 二次深思考税。
  - **方案 3 · 跨层不变量契约左移与 Work Agent R1 只读依赖预注入**：新增 `_needs_cross_layer_contract_check`，将架构/跨层契约自检红线（写前全量前置校验 Fail-Before-Write、跨层单一归一化与异常链、原子提交与并发原语对齐、调用方闭环）扩展至多文件或状态变更 Tier M 任务，并在 Work Agent R1 附带零额外回合提交前自检；`PLAN_SCHEMA` 与 `_validate_plan_contract` 新增可选 `callee_ranges`，Work R1 通过独立预算 `_extract_work_callee_excerpts`（`work_callee_max_total_chars=10000`）合并 `callee_ranges` 与 AST 同仓导入预注入只读依赖契约块（严格隔离 `planned_files` 防误改）。
  - **方案 4 · R2+ 逐文件真实源码增量 Diff（消灭 Diff-of-Diff）**：每轮落盘改动文件轻量快照（`diffs/r<N>.snapshot.json`，过滤敏感与二进制文件），R2+ 直接逐文件生成带真实路径与行号的 `unified_diff`（生产文件优先预算裁剪，旧任务兼容回退）。
  - **方案 5 · Work Agent 预注入两阶段 `COMPLETE` 整文件合并、唯一 `edit_file` 锚点与 0-Token 实施交接渲染**：`_extract_target_range_excerpts` 总预算提至 `38000` 并以两阶段余量算法对 `<= target_range_coalesce_max_lines=260` 行小型生产文件整文件合并标注 `COMPLETE`（绝不挤占他文件保底锚点）；`pdd-lean-worker.md` / `code-implementer.md` 强化 `edit_file` 唯一上下文锚点防多处误替换回滚；非 `quality` 档默认启用 `impl_markdown=""` 由引擎 0-Token 渲染 `02-impl-handoff`。
- **基准执行引擎并发加速（`--workers` / `-j`）**：`scripts/benchmark.py run` 与 `benchmarks/engine/runner.py` 支持多线程隔离并发执行与原子 `summary.json` 断点落盘，大幅缩短全量 6 题回归耗时。

### 基准与工程化
- **固化 `v2.2.1-{balanced,economy,lean}` 与 `v2.2.2-balanced` 脱敏基线快照并刷新 README 实测数据**：
  - `v2.2.2-balanced`（[MD](benchmarks/baselines/v2.2.2-balanced.md) / [JSON](benchmarks/baselines/v2.2.2-balanced.json)）全量 `6/6 PASS`、`0 reboots`、`X-01` P0/P1 缺陷召回率 `100%`；较 `v2.2.1-balanced` 全量 6 题总降耗 **`-23.1%`**（`3,442.7k → 2,648.4k`）、提速 **`-21.2%`**（`1,210.3s → 953.7s`），其中 `M-02-tier-m-heavy` 首次在 `balanced` 档实现 R1 一次过审、直降 **`-52.0%`**（`1,207.0k → 579.8k`）并提速 **`-48.0%`**（`438.0s → 228.0s`），`X-01` 降耗 **`-30.8%`**、提速 **`-24.0%`**；
  - 正向 4 题（`S-01`、`M-01`、`M-02`、`L-01`）在保留完整 `Gemini Neon (High)` 独立双轴评审的前提下，**4 题单题成本全部低于无评审裸奔基线 `baseline:neon-high`**，合计降耗 **`-32.1%`**（`3,242.6k → 2,202.2k`，三组权重方向 100% 一致）且端到端总耗时反而更快 **`-1.1%`**（`794.0s → 785.4s`）。
- **回归测试扩展至 32 组 E2E + 80 项基准单测**：`scripts/validate_plugin.py` 新增 Scenarios 31–32 完整覆盖方案 1–5 全部契约与边界，`benchmarks/tests/` 增补并发执行单测至 80 项全绿。

## [v2.2.1] - 2026-12-26

### 优化
- **`balanced` 档位高杠杆降本与质量加固（P0-1 ~ P1-4）**：
  - **0-Token 评审报告渲染与内联覆盖清单**：`AXIS_REVIEW_SCHEMA` 将 `markdown_report` 调整为可选并引导留空，由 `_deterministic_gatekeeper_merge` 按 `summary` 与结构化 `p0/p1/p2` 确定性渲染；Phase 4 前置 0-Token「已内联文件与函数覆盖清单」防重读；`balanced` 首轮同步注入 Phase 3.5 `static_audit_collect` 发现（`X-01` 隐藏测试 `4/4 PASS` 且 P0/P1/P2 缺陷召回率跃升至 `100%`）。
  - **跨轮 `oop_files` 已审批记忆与双会话门槛调优**：新增 `approved_oop_files` 跨轮记忆，Spec 轴 PASS 后不再因已审批越界文件重复拉起复审；`dual_session_min_files` 默认由 `6` 提升至 `10`、`dual_session_min_files_prod_patch_bytes` 由 `20KB` 提升至 `35KB`，让中等重改动优先走 `single-session-two-turn` 复用前缀缓存。
  - **Tier M 规划轻量化与禁读大单测正文**：`balanced` Tier M 非高危规划默认采用 `Gemini Helium (High)`，命中高危关键词自动升级 `Gemini Neon (Medium)`；Tier S/M 默认 `plan_max_chars` 收紧至 `3500`，并禁止规划阶段通读完整测试文件正文。
  - **AST 门禁补齐 `fast_unit` 禁 `time.sleep` 与纯测试 R2+ 增量复审降档**：Phase 3.5 0-Token AST 门禁新增拦截 `test_fast*` / `*fast_unit*` 新增行中的 `time.sleep`（`fast_unit_wall_clock_sleep`）；R2+ 增量改动与未清零阻断项全部位于测试文件且门禁通过时，自动降档 `recheck-light` 单 Turn 复审（Tier S/M `Helium High`，Tier L/`quality` `Neon Medium`）。
- **Tier L `balanced` 四项架构级降耗（L-1 ~ L-4）**：
  - `balanced` Tier L 默认关闭独立 `Plan Critic`（改为在 `Neon High` Planner 内置 3 条架构自检红线；`quality` 档保留并约束 `<= 2` 轮有界读与 `addendum_markdown <= 1500` 字符）；
  - 取消 `balanced` Tier L 无条件拆双会话，按载荷与补丁规模动态走 `single-session-two-turn`（`Neon High` Turn 2 热复用缓存，`quality` 保持双并行）；
  - 中小仓库（`<= 60` 文件，`scout_auto_max_files=60`）命中 0-Token 预检时用静态骨架替代 Tier L 双并行 `Scout`，`balanced` Tier L `plan_max_chars` 收紧至 `4500`；
  - `use_slim_agents=True` 下 `_select_warm_same_family_model` 禁止跨会话前缀缓存反向升档 effort（`allow_upgrade=False`），杜绝 15× 输出膨胀。
- **`lean` 极省档高危熔断与 Tier L 质量加固**：`lean` Tier L Reviewer/Surgeon 升至 `Gemini Neon (High)`（Tier L 局部 P2 无直接高危信号保留 `Neon Medium`），扩展高危正则覆盖分布式锁/越权/注入/XSS/CSRF/SSRF/`SELECT ... FOR UPDATE`/`ALTER TABLE`/`DROP TABLE`/`pickle.loads`/`yaml.unsafe_load` 等信号；Tier S/M 命中高危信号时自动禁止跳过规划并熔断升级 Reviewer 至 `Gemini Neon (Medium)`。

### 基准与工程化
- **固化 `v2.2.0-balanced-slim` 脱敏基线快照并刷新 README 对比表**：新增 [benchmarks/baselines/v2.2.0-balanced-slim.md](benchmarks/baselines/v2.2.0-balanced-slim.md)（[JSON](benchmarks/baselines/v2.2.0-balanced-slim.json)）并移除 README 基准图表中旧版 `v2.1.6` 数据；`balanced+slim` 在完整保留 `Neon High` 规划/双轴评审 + P2 下实现 `0 reboots`，正向 4 题（`2,854.1k`）反超无评审裸奔 `baseline:neon-high`（`3,242.6k`）**`-12.0%`**（`L-01` `1,057.8k` 反超 `-15.4%`，`M-02` 降至 `1,066.9k`）。
- **回归测试扩展至 30 组 E2E + 79 项基准单测**：`scripts/validate_plugin.py` 新增 Scenarios 29–30，完整覆盖 P0-1~P1-4 与 Tier L L-1~L-4 全路径回归。

## [v2.2.0] - 2026-12-25

### 新增
- **`lean` 极省主力档与 0-Token 静态门禁（Stage 1 + Stage 2）**：新增 `profile="lean"`（单桶锁模：Tier S 全员 `Helium Medium`、Tier M 全员 `Helium High`、Tier L `Helium High` 轻规划/实施 + `Neon Medium` 单 Turn 审；默认关闭 L 级 Scout / Plan Critic 与 P2 收集、`plan_max_chars=2500`、`max_rounds=2`、精简 `LEAN_IMPL_SCHEMA` / `LEAN_DEFECT_REVIEW_SCHEMA`）；支持 S 级与明确需求 M 级 0-Token 预注测试命令与目标文件骨架直通单会话 `Plan-Then-Act`（`inline_plan_mode="auto"`）；S/M 轻/局部 P2 在全量测试与 0-Token AST 静态门禁全绿且无高危并发/安全信号时走 `gate-only-skip-review` 免审直通，高危/无测试信号自动熔断升级 LLM 缺陷评审。全档位默认开启 Phase 3.5 `enable_static_ast_gate=True`（0-Token Python AST 静态拦截新增生产代码裸 `except:`、静默吞异常、未脱敏密钥输出，`skip_impl=True` 自动进入 `audit_collect` 合并入 `03-review-r1.md`）。
- **极简子 Agent 冷启动压缩体系与 0-Token 安全回退（Stage 3）**：新增 `agents/pdd-lean-worker.md`（读写+命令 5 工具）、`agents/pdd-lean-reviewer.md`（只读+命令 3 工具）与 CLI 专用极简调度外壳 `agents/pdd-lean-launcher.md`（均开启 `excludeDefaultComponents: true`、`inheritCustomizations: false`、`inheritMcp: false` 且省略 `model:` 字段，实测子会话冷启动从 `31.2k` 压至 `3.4k–4.3k`、降幅 `-86% ~ -89%`，CLI 外壳冷启动从 `32.4k` 压至 `1.1k`、降幅 `-96.6%` 并精确服从调用方 `(model, effort)`）。
  - **三层决策与持久化继承**：主 Agent 显式传入 `Args["use_slim_agents"]`（`explicit_arg`） > 续跑任务继承 `state["context_policy"]["use_slim_agents"]`（`state_inherited`，防 `skip_impl`/`p2_fix_all` 模式漂移） > `profile` 兜底（`lean`/`economy` → `True`，`balanced`/`quality` → `False`，`profile_default`）；
  - **全局规则透传与去 `pwd` 优化**：新增 `Args["extra_constraints"]` 透传 1–2 句个人全局规则摘要（持久化于 `state["extra_constraints"]`），冷启动首行自动注入 `Workspace root: <abs>` 消除多余 `pwd` 探测；
  - **0-Token 静默安全回退**：运行期若未注册极简 Agent，自动降级至 `type_name="self"` 并落盘 `slim_agents_source="fallback_self"`。
- **双轨基准测试体系与 `v2.1.6` / `v2.2.0-lean` 脱敏基线快照**：新增零外部依赖 `benchmarks/` 套件与统一 CLI `scripts/benchmark.py`（`list` / `run` / `prepare` / `grade` / `analyze` / `compare` / `snapshot`），内置多模块靶场 `ledgerflow` 6 题场景与物理隔离隐藏测试，支持 `--pdd-wrapper-model` / `--pdd-wrapper-agent` 精细配置；固化 `benchmarks/baselines/v2.1.6.{json,md}` 与 `benchmarks/baselines/v2.2.0-lean.{json,md}`（`v2.2.0-lean` 实测 `6/6 PASS`，全量 6 题较 `v2.1.6` 降耗 `-78.6%`、正向 4 题降耗 `-80.0%`、较无评审基线降耗 `-62.2%` 且提速 `-31.7%`）。

### 优化
- **跨会话同族系统前缀缓存治理**：持久化 `state["model_last_active_at"]`，在 `cross_session_prefix_cache_ttl_seconds=180` 温热窗内自动保活/复用同族温热前缀缓存（跳过轻量 P2 冷降档、复用温热同族 `p2_reviewer` / `Plan Critic` / Committer），并同步观测 `cold_start_cache`。
- **分层并行本地门禁与 Work/Reviewer 0-Token 预注入**：默认 `local_gate_mode="auto"` 先跑快速门禁并在 10s 宽限后将额外耗时全量命令与 Phase 4 Review 并行重叠保 TTL（`APPROVED` 前强制汇合可 VETO）；Work R1 支持 `target_ranges` 0-Token 源码摘录预注入（`14k`/`32k` 预算 + 未注入清单）；Phase 4 预注入改动生产函数完整上下文（`prod_func_context_max_chars=16000`）并对 `<=24k` 新增文件标注 `COMPLETE` 禁双重读；按角色分级规范预算（`18k`/`8k`/`4k`）并折叠非编码知识文档；`skills/agy-pdd/SKILL.md` 严控 `< 24KB` 加载上限。

### 修复
- **并发脏工作区重叠文件防漏审漏提**：`git_baseline` 新增 `initial_dirty_hashes`（SHA-256），当初始脏文件被本任务二次修改或中途并发提交引起 `HEAD` 相对 `base_head` 漂移后重叠文件被重新修改时，自动纳入评审 Diff、密钥守卫与暂存提交，并输出 `overlap_included_files` 诊断。
- **TTL、R2 收敛与可观测性口径加固**：以 `idle` 作为分段 TTL 主判据（`240s`/`210s`/`150s`）；R2+ 双会话均过期且生产净增量 `<= 15KB` 自动收敛为单 Turn 合并复审；保留 `primary_implementer_model` 防止轻量 P2 降档覆盖 `AI-Model` Trailer；`obs(calls, cold_start_in, eff_in)` 仅统计本次运行 `run_session_ids`。

### 工程化
- **回归测试扩展至 28 组 E2E + 79 项基准单测**：`scripts/validate_plugin.py` 扩展至 28 组全链路校验（新增阶段 1/2/3 与基准完整性回归），`benchmarks/tests/` 补齐 79 项零 Token 单元测试。

## [v2.1.6] - 2026-12-24

### 优化
- **缓存前缀按 `turn_t0` 计龄与活跃水位分段收紧 TTL**：`ManagedSession` 新增记录上一轮请求发起/前缀预填充时刻 `last_turn_start_ts`（`turn_t0`），以 `prefix_age` 替代仅按 `now_done` 计算 `idle`，避免长输出生成耗时漏计导致的隐式缓存驱逐与大窗口全量重算；新增 `cache_ttl_tiered`（默认 `True`）按活跃上下文水位分段收紧有效 TTL（`<80k: 150s`、`80k–120k: 90s`、`>=120k: 60s`，且受 `cache_ttl_seconds=270` 上限约束），日志同步输出 `prefix_age`、`idle` 与 `eff_ttl`。
- **放宽 Tier M 单会话双轮复审路由并剔除测试 Diff 干扰**：`dual_session_patch_bytes` 默认从 `35000` 放宽至 `45000`，`dual_session_raw_patch_bytes` 兜底阈值上调至 `120000` 并新增 `dual_session_raw_min_prod_patch_bytes`（默认 `15000`），避免纯测试/文档大补丁将 Tier M 误推入异构双会话并行导致无法共享前缀缓存；评审提示词补充禁止对已完整内联 diff 的文件无界整文件重读约束。

### 修复
- **跨轮 P2 行号偏移去重**：修复 `_deterministic_gatekeeper_merge` 在 R2+ 继承 `prev_p2` 合并时的行号偏移漏判，支持同文件同轴/跨轮剥离行号与标点（含中文全角冒号 `：`）后的描述精确匹配及近距词汇重叠去重，优先保留本轮最新行号与描述，避免虚增 `p2_count` 及误破坏 `p2_work_downgrade` 判定。
- **本地门禁密钥扫描按文件分段并豁免测试 Fixture**：Phase 3.5 `_run_local_quality_gate` 改为按文件/hunk/untracked 分段扫描新增行，对高置信度密钥（AWS Access Key、Private Key Block）全路径严格硬拦截，对测试路径下的 `Generic Secret Assignment` 降级为非阻塞 warning，消除单测假凭据误触发 `LocalGateFix` 回环。

### 工程化
- **回归测试与文档同步**：`scripts/handoff_mcp_server.py`、`skills/agy-pdd/SKILL.md`、`rules/handoff-protocol.md` 与 `README.md` 同步对齐新参数与策略口径；`scripts/validate_plugin.py` 补齐分段 TTL、Tier M 单会话复审路由、跨轮 P2 行号偏移去重与密钥分段扫描回归用例。

## [v2.1.5] - 2026-12-24

### 新增
- **R1 首轮单 Turn 独立双轴合并（Tier S + Tier M 轻生产改动）**：新增 `r1_single_turn_max_bytes`（15KB）、`r1_single_turn_max_prod_files`（3）、`r1_tier_m_single_turn_max_prod_bytes`（20KB）与 `r1_tier_m_single_turn_max_payload_tokens`（25k），对轻载荷首轮评审直接合并为单会话单 Turn 独立双轴输出，遇阻断打回时在 R2+ 自动平滑回退至 `single-session-two-turn` 暖复用。
- **P2 顺手修复首轮单 Turn 合并与轻量降档**：新增 `p2_single_turn_max_bytes`（30KB）与 `p2_single_turn_prod_max_bytes`（18KB）支持低载荷 P2 复审单 Turn 独立双轴合并（缺失双轴载荷按 P0 策略 fail-closed，R+1 平滑回退双 Turn 暖复用与已 PASS 轴跳过）；新增 `p2_light_work_max_items`（2）与 `p2_light_work_localized_max_items`（4）及 `_is_localized_p2_batch()`，对 `<=2` 项或 `3–4` 项具备精确行号/单处 `<=30` 行/生产文件 `<=3`/无高危重构词的单点微调 P2（非 `quality` 无覆盖）自动降档 Work Agent 至 `Gemini Helium (Medium)` 全程锁模。
- **冷重启 `±40` 行源码摘录预注入与可观测性口径补齐**：为 P0/P1 与 P2 续跑冷启注入带行号安全源码摘录（过滤越界行号，禁止对预注入文件无界整文件读取）；`FINAL_SUMMARY` 与 `state["metrics"]` 补齐 `branch`、`changed_files` 概览及 `obs(calls, cold_start_in, eff_in)` 指标（`calls` 优先从本地 `transcript.jsonl` 精确统计，并在 `closeout_only` 缺 `last_impl` 时复用 `closeout_result` 元数据）。

### 优化
- **R1 双会话分流全面按生产代码判定**：`dual_session_patch_bytes`（35KB）改为判定生产代码补丁 `prod_patch_bytes`（排除测试与纯文档），新增总原始补丁高水位兜底 `dual_session_raw_patch_bytes`（80KB）；多文件分流同步仅统计生产文件与生产补丁（`prod_files >= 6 && prod_patch_bytes >= 20KB`），杜绝大体积单测/文档误拆双会话带来的多余冷启动成本。
- **实测 `transcript.jsonl` 活跃上下文水位与 140k/135k 熔断**：优先读取本地 `transcript.jsonl` 最后一条有效 `PLANNER_RESPONSE` 活跃上下文水位（`[measured_transcript]`），默认水位调整为 `140k`，Phase 3.5 `LocalGateFix` 下调至 `135k`（避开 `>150k` 缓存驱逐悬崖且不被 `140k` 覆盖）。
- **评审提速、定向读取与高信噪比输出收敛**：Standards Reviewer 禁止重复执行 `git`/`ls`/已通过门禁并强引导单轮并行批量读取（目标 `<200s` 保全 Work Agent `270s` TTL）；注入 Turn 2 复用约束与 `quick_outline`/`read_slices`（>300 行）定向读取引导；在 `_reviewer_noise_guard`、`AXIS_REVIEW_SCHEMA` 与 `agents/planner-reviewer.md` 注入高信噪比输出收敛约束，压降 `Neon High` 高价输出。
- **规范分级路由与低预算按文件配额裁剪**：分级路由编码/安全规范与业务知识文档，收紧 `knowledge/` 泛化词抬升；在低预算紧凑模式（`recheck_standards_max_chars=4000`）下按文件分配动态配额并对低优文档输出紧凑单行索引。
- **B2 高水位止损纪律、Phase 6 去冗余与 MCP 契约前置**：`SKILL.md` 补充 B2 复用三条硬判定清单、`>150k` 高水位止损约束（含 B2 路径 `<=1` 轮补读即落盘）及 Phase 6 禁止重复冗余 shell 校验规则；MCP `save_plan_handoff` schema 显式前置 `AC-1, AC-2...`、`new:` 与可执行命令契约要求。

### 修复
- **本地门禁命令防呆与自愈防护**：静态拦截 `unittest -k` 非法 pytest 布尔表达式（`not`/`and`/`or`，含紧贴 `-k<expr>`）；防护非门禁修复回合覆盖 `full_verify_commands`，支持 R1 自愈回传与任务级 `failed_verify_cmd_sigs` 黑名单/解封机制。
- **Gatekeeper 跨轴同位置去重合并与 P2 继承修复**：规范化解析 `location`，实现同文件邻近（`<=5` 行）及异轴同键条目的 `[Standards+Spec]` 合并与跨严重度提升，修复跨轮 P2 继承遗漏 `[Standards+Spec]` 统计问题。
- **`p2_fix_mode` 提交信息合并与保底保留**：修复 P2 续跑透传前序任务摘要与 `suggested_commit` 合并要求，缺失或非法时保底保留前序合法 `suggested_commit`。

### 工程化
- **回归测试扩展至 19 组 E2E**：`scripts/validate_plugin.py` 新增 Scenarios 15–19，完整覆盖缓存水位、规范分级、P2/R1 单 Turn 合并、门禁自愈、跨轴合并、源码摘录预注入、生产补丁分流、观测指标、轻量 P2 单点降档与 MCP 契约提示。

## [v2.1.4] - 2026-12-23

### 优化
- **R2+ 复审冷启动轻量化前缀与 Turn 2 增量去重（P0 降本）**：新增 `_build_recheck_cold_prefix` 与 `_NO_INCREMENTAL_DIFF_MARKER`，在 R2+ Scope Lock 与 P2 顺手修复复审冷启动且存在真实增量 Diff 时，仅内联核心规范、精简 AC 摘要、本地门禁与 `diff_stat`/补丁路径而不再重灌全量基线 Diff；`single-session-two-turn` 热复用 Turn 2（Spec 轴）自动去重 Turn 1 已提供的 `inc_diff` 与待核验清单（冷重启回退仍保持自包含）。
- **`recheck-light` 按原始 `inc_diff` 字节数路由双会话**：新增 `_compute_incremental_patch_with_bytes` 保留 16KB 截断展示同时测算截断前原始增量字节数，避免大基线仓库下的小范围 P2 顺手修复被误路由为双会话冷启动。
- **核心规范内联预算扩容与截断目录索引（P0 降本/提质）**：`_collect_standards_excerpt` 默认预算提升至 `18000` 字符优先保障 `AGENTS.md`/`CLAUDE.md`/`CODING_STANDARDS.md` 完整内联；超限时通过 `_extract_markdown_toc_after` 自动附带未内联章节的 Markdown 标题与 1-based 行号索引（支持跨截断点标题与代码块围栏识别），避免漏看测试纪律或反复整文件重读。
- **缓存 TTL 与双会话补丁阈值调优（P1 提速降本）**：默认 `cache_ttl_seconds` 上调至 `270s`、`dual_session_patch_bytes` 下调至 `50000`（50KB），使中等以上补丁在 R1 更早并行双轴评审并提高 Work R2 缓存热复用率。
- **P2 复审独立降档模型与 `p2_issues` 可行动约束（P1 降本）**：`TIER_MODEL_MATRIX` 全部 9 档新增 `p2_reviewer` 槽位（`balanced` M/L 默认 `Gemini Neon (Medium)`，支持 `p2_reviewer_model` 覆盖并兼容旧 `state.json` 回退），同步正确归因 `phase_metrics`/`by_model`；双轴评审 Prompt、`agents/planner-reviewer.md` 与 `skills/review-handoff/SKILL.md` 约束 `p2_issues` 仅收录需修改代码的可行动改进建议。
- **Tier M/S Planner 精确行号锚点下沉（P1 降本）**：要求 Planner 在规划中输出既有改动与测试文件的 `file:start-end` 行号锚点及核心符号签名，约束 Work Agent 优先有界读取、严禁对 >800 行既有大文件无界逐段通读。

### 工程化
- **回归测试补齐**：`scripts/validate_plugin.py` 新增第 14 组全套 E2E 回归用例（覆盖轻量化复审前缀、Turn 2 去重与冷重启回退、`recheck-light` 大小增量 Diff 双分支路由、18KB 规范与截断目录、TTL=270/50KB 默认值、`p2_reviewer` 路由归因及文档契约），并将 README 版本徽章断言改为基于 `plugin.json` 动态校验。

## [v2.1.3] - 2026-12-23

### 修复
- **模型归因精确化（P0）**：`_format_usage_metrics` 支持持久化 `model` 字段并在调用前冻结 `scout`/`planner`/`plan_critic`/`parallel_impl`/`surgeon`/`implementer`/`reviewer`/`committer` 实际执行模型，`_resolve_phase_model_label` 优先读取冻结 `model`，彻底修复 `[Tier Refined]`（如 `L -> M`）与 model fallback 后分模型统计张冠李戴。
- **评审 Schema 与 Prompt 对齐（P1）**：`AXIS_REVIEW_SCHEMA["properties"]["p2_issues"]` 收敛为纯字符串数组 `{"type": "array", "items": {"type": "string"}}`；Standards/Spec R1、R2 Scope Lock、P2 复审 Prompt 及 `agents/planner-reviewer.md` 同步明确约束 `p0/p1` 4 字段对象与 `p2` 纯字符串数组（保留 `_format_structured_issues` / Gatekeeper 对历史 `dict` 的兼容）。

### 优化
- **收紧 `Tier L` 自动升级规则（P0 降本）**：`agy_pdd_workflow.py` 与 `handoff_mcp_server.py` 同步引入双层 `_matches_tier_l`（高危短语 + 领域/动作组合共现正则），消除“双模块架构”“支付宝账号”“沿用现有鉴权”等常规业务描述误升 `Tier L`。
- **Work Agent `suggested_commit` 0-Token 复用（P0 降本）**：`IMPL_SCHEMA` 新增可选 `suggested_commit` 并经 `_validate_suggested_commit` 校验持久化至 `state["last_impl"]["suggested_commit"]`；Phase 6 在 `commit_mode="auto"` 下优先 0-Token 复用（`0-token-work-agent`，含 `AWAITING_P2_DECISION` 后 `closeout_only=True`），`_format_by_model_summary` 支持渲染所有 `0-token-*` 桶。
- **安全展开路由式规范文档（P1 降本）**：`_collect_standards_excerpt`（预算提升至 `9000`）与 `discover_standards_files` 同步支持单层安全展开 `AGENTS.md` / `CLAUDE.md` 引用的仓库内相对 `.md` 文件（核心规范置前、去重、越界/URL/符号链接拦截）并在各阶段 Prompt 中禁止重复通读已内联规范。
- **Scout 与 Planner 去重读（P1 降本）**：`SCOUT_SCHEMA` 新增可选 `verified_fast_commands` / `verified_full_commands` / `env_pitfalls`，Scout 输出精确 `file:start-end` 行号与实测命令，Planner 直接复用实测命令并按精确行号有界核验 2–3 个核心改动点。

### 工程化
- **规范化版本管理与发布机制**：新增 `CHANGELOG.md` 与零依赖 `scripts/release.py`（支持版本同步校验、一键升级 `bump`、创建 Tag 与 Release 同步），`handoff_mcp_server.py` 与 `validate_plugin.py` 改为以 `plugin.json` 为版本号单一真相源动态校验；使用项目 Logo 重新排版 `README.md`。

## [v2.1.2] - 2026-12-23

### 优化
- **本地门禁详情注入与 Reviewer 双重降噪约束**：Phase 4 `shared_static_prefix` 注入 `_format_local_gate_summary` 输出（已执行命令、状态、耗时与 log 路径，双轴前缀保持字节一致）；`_build_standards_tail` / `_build_spec_tail`（R1、R2 Scope Lock、P2 复审全路径）与 `agents/planner-reviewer.md` 同步约束定向读取受影响函数上下文（严禁对 >800 行大文件逐段通读）及复用已通过的本地门禁结果。
- **分模型 Token 指标与 `FINAL_SUMMARY` 可观测性增强**：`state["metrics"]["by_model"]` 各模型桶补齐 `cache_hit_rate`（与 `phases`/`workflow_total` 口径一致）；新增 `_format_by_model_summary` 并在 `FINAL_SUMMARY:` 日志末尾确定性追加 `by_model(...)`（支持多模型混合与 `0-token-template`，兼容既有 `tokens(...)` 断言）。

## [v2.1.1] - 2026-12-23

### 修复
- **Stop Hook 托管态保护（P0）**：动态工作流通过前置校验后写入 `engine_active=True` 与 `engine_pid=os.getpid()`（退出含异常通过 `try ... finally` 在 `state_path.exists()` 时复位），Phase 4/5 分别切换 `REVIEWING`/`FIXING`；`handoff_stop_guard.py` 通过 `os.kill(pid, 0)` 检测托管引擎存活，存活时放行子代理、异常崩溃残留仍严格拦截。
- **多轮 Scope Lock 复审继承前轮遗留 P2（P0）**：`_deterministic_gatekeeper_merge` 新增 `inherit_prev_p2`（Phase 4 常规 R2+ 默认开启，`p2_fix_mode=True` 关闭），避免前轮 P2 被清空后跳过 `AWAITING_P2_DECISION` 暂停门禁；MCP `save_review_report` 同步新增可选参数 `inherit_previous_p2`（`round >= 2` 默认 `True`）。
- **补齐 4 项 P2 细节与单测断言**：完善边界行为与自动化回归覆盖。

### 优化
- **同轮 Turn 2 水位豁免与大补丁双会话路由（P1）**：`ManagedSession` 支持 `watermark_override`，新增 `same_round_turn2_watermark_tokens=180_000`（同轮 Standards → Spec 避免 `idle=0s` 冷重启，跨轮仍守 `100_000`）；新增 `dual_session_patch_bytes=80_000`，大补丁自动分流 `dual-session-parallel`。
- **Phase 6 完整指标统计与 `economy` 0-Token 提交模式（P1）**：将 `tokens_used()` 采样与 `metrics`（含 `phases["committer"]` 与 `by_model`）汇总移至 Phase 6 之后，确保 `FINAL_SUMMARY` 包含 Committer 消耗；新增 `commit_mode`（`auto`/`llm`/`template`），`economy` 档默认走 0-Token 确定性中文提交模板。

## [v2.1.0] - 2026-12-23

### 新增
- **Phase 6 极省模型自动收尾**：常规评审 `APPROVED` 且 `P0=0 && P1=0 && P2=0` 时，自动调用 1 次无工具 `Gemini Helium (Low)`（降级 `flash_lite` / 0-Token 模板）生成中文 Conventional Commit，Python 0-Token 确定性拼装英文 `AI-Coding`/`AI-Agent`/`AI-Model` 标签；内置敏感文件守卫、`git_baseline` 净文件隔离与 `--only` 提交、自动 `git push [-u]` 及仅在 `commit` 成功后清理 `.handoff/<task-id>/`（hook 失败保留现场；push 失败不回滚并照常清理）。
- **P2 暂停决策与顺手修复续跑闭环**：常规评审 `APPROVED` 但 `P2 > 0` 时暂停收尾并保留 `.handoff`（`AWAITING_P2_DECISION`）；支持 `p2_fix_all=True` / `p2_fix_items=[...]` 复用原 `git_baseline` 与顺延轮次 → 锁模 Work Agent 实施 → Phase 3.5 本地门禁 → Phase 4 严格范围锁定双轴复审（选修 P2 必核验、未修复标 P1、禁止发散新主观 P2）→ 复审通过自动触发 Phase 6 收尾；另支持 `closeout_only=True` 跳过 P2 一键极省收尾。
- **MCP 确定性收尾工具**：`handoff_mcp_server.py` 新增 `cleanup_workflow` 与 `finalize_workflow`，供通道 B/C 与人工收尾复用同一套安全暂存、敏感文件拦截、推送与清理逻辑。

## [v2.0.3] - 2026-12-23

### 新增
- **`skip_impl=True` 断点续跑能力**：工作区代码已完成但中途在 Phase 3.5 被取消时，支持直接跳过 Phase 1 与首轮 Work Agent，直通本地门禁与双轴评审，避免重复冷启动实施。

### 修复
- **根治 `run_workflow` 模型降档被 `model: inherit` 覆盖问题**：统一在工作流引擎内使用 `type_name="self"` 直接传入精确模型名（实测精准命中 `gemini-helium-low`、`gemini-helium-high`、`gemini-4-neon-medium`、`gemini-4-neon-high`），并将 `agents/code-implementer.md` 默认模型调整为 `flash`。
- **Phase 3.5 本地门禁进度可见 + 防死锁 + 命令自愈**：新增逐条命令执行前/后实时进度日志、单条超时收紧至可配 90s 并保留超时前部分输出；支持 Work Agent 通过 `updated_full_verify_commands` 修正环境挂起命令并热重载 `state.json`；若同一挂起命令在代码与命令均未变更时触发二次重试，自动防死锁止损不再空等。

## [v2.0.2] - 2026-12-23

### 修复
- **防子代理残留后台任务阻塞工作流回收**：为只读 `planner-reviewer` 补齐 `manage_task` 工具权限；在 `planner-reviewer`、`code-implementer` 与工作流 Scout/Planner 提示词中增加命令自终止约束（临时 `node -e` 须显式 `process.exit(0)`）、禁止将超时转后台命令记为已通过校验，并要求结束回合前清理所有残留后台任务。

### 变更
- **品牌统一与图标升级**：将仓库、插件清单与入口技能统一重命名为 `agy-pdd`（反重力拼多多），更换透明圆角 `assets/logo.png` 图标，移除 `plugin.json` 非 https 的 `repository` 字段以通过严格校验。

## [v2.0.1] - 2026-12-23

### 修复
- **修复 `run_workflow` 分级模型路由静默失效**：自动将模型矩阵归一化为运行时原生 4 档（`flash_lite` / `flash` / `pro` / `inherit`），确保 Work Agent 与 Scout 真实降档。
- **修复 `_infer_tier` 长文本误升 L 级**：移除 `len(req) > 400` 自动升级 L 级陷阱，保持常规详细 PRD 为 Tier M。

### 优化
- **接入 `tokens_used()` 实测上下文水位监控**：替代纯文本估算，准确感知多轮工具调用的真实上下文膨胀并在 `>=100k` 时可靠触发 Checkpoint Clean Reboot。
- **生产代码优先的分层 Diff 内联**：默认内联上限提升至 45KB，超限时优先内联生产代码 Diff 并将大单测按路径索引，减少 Reviewer 无效重读轮次。
- **消除重复调研与重复全量校验**：完善 `SKILL.md` 防主会话/Planner 双倍调研指引；Phase 0 新增 0-Token 构建环境探测（JDK/Maven/Node/Python/Go/Rust）；`run_local_gate=True` 时避免 Work Agent 与 Phase 3.5 重复执行全量测试。
- **补齐可观测性与钩子容错**：`state.json` 落盘真实子会话 ID（`sessions`）与分阶段 Token/耗时账单（`metrics`）；`handoff_stop_guard.py` 支持相对/缺省 `state_path` 容错。

## [v2.0.0] - 2026-12-23

### 新增
- 重构为 Cache-First、Tier-Routed（S/M/L）、0-Token 本地门禁与 0-Token Python Gatekeeper 双轴评审闭环架构。

[Unreleased]: https://github.com/carrot1991/agy-pdd/compare/v2.3.2...main
[v2.3.2]: https://github.com/carrot1991/agy-pdd/compare/v2.3.1...v2.3.2
[v2.3.1]: https://github.com/carrot1991/agy-pdd/compare/v2.3.0...v2.3.1
[v2.3.0]: https://github.com/carrot1991/agy-pdd/compare/v2.2.3...v2.3.0
[v2.2.3]: https://github.com/carrot1991/agy-pdd/compare/v2.2.2...v2.2.3
[v2.2.2]: https://github.com/carrot1991/agy-pdd/compare/v2.2.1...v2.2.2
[v2.2.1]: https://github.com/carrot1991/agy-pdd/compare/v2.2.0...v2.2.1
[v2.2.0]: https://github.com/carrot1991/agy-pdd/compare/v2.1.6...v2.2.0
[v2.1.6]: https://github.com/carrot1991/agy-pdd/compare/v2.1.5...v2.1.6
[v2.1.5]: https://github.com/carrot1991/agy-pdd/compare/v2.1.4...v2.1.5
[v2.1.4]: https://github.com/carrot1991/agy-pdd/compare/v2.1.3...v2.1.4
[v2.1.3]: https://github.com/carrot1991/agy-pdd/compare/v2.1.2...v2.1.3
[v2.1.2]: https://github.com/carrot1991/agy-pdd/compare/v2.1.1...v2.1.2
[v2.1.1]: https://github.com/carrot1991/agy-pdd/compare/v2.1.0...v2.1.1
[v2.1.0]: https://github.com/carrot1991/agy-pdd/compare/v2.0.3...v2.1.0
[v2.0.3]: https://github.com/carrot1991/agy-pdd/compare/v2.0.2...v2.0.3
[v2.0.2]: https://github.com/carrot1991/agy-pdd/compare/v2.0.1...v2.0.2
[v2.0.1]: https://github.com/carrot1991/agy-pdd/releases/tag/v2.0.1
[v2.0.0]: https://github.com/carrot1991/agy-pdd/releases/tag/v2.0.1
