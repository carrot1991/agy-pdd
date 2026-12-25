# AGY PDD Benchmark 实施 WBS 与 Tickets 清单

> **状态**：规划已确认 · 待实施（仅落盘设计文档，尚未进入编码阶段）  
> **目标**：为 `agy-pdd` 构建面向 S / M / L 多档位及核心闭环机制的**双轨混合基准测试体系**（轨道 A：固定多模块靶场真跑基准；轨道 B：本地离线 `transcript.jsonl` + `.handoff/state.json` 轨迹分析器），以零外部依赖 Python 3.10+ 实现，精准量化「好（质量门槛） / 省（跨模型降档与缓存折算成本） / 快（耗时、轮次与前缀对齐）」的优化幅度。

---

## 1. WBS 工作分解总览

| 工作包（WP） | 编号 | Ticket 标题 | 推荐 `agy-pdd` 档位 | 前置依赖 | 预估并发批次 |
|---|---|---|---|---|---|
| **WP1：基础契约与靶场** | `T-01` | 目录骨架、`.gitignore` 治理、数据契约 Schema 与可配置计价表 | Tier S | 无 | Wave 0 |
| | `T-02` | 内置自包含多模块 Python 零依赖靶场（`ledgerflow`）与规范体系 | Tier M | `T-01` | Wave 1 |
| | `T-03` | 仓库适配器与隔离层（内置靶场 / 外部仓插拔 / 跨版本 `git archive`） | Tier M | `T-01` | Wave 1 |
| **WP2：离线轨迹引擎** | `T-04` | `transcript.jsonl` + `state.json` 离线解析与多权重指标引擎 | Tier M | `T-01` | Wave 1 |
| **WP3：场景矩阵与验收** | `T-05` | 正向 S / M 档位基准场景与物理隔离隐藏验收（`S-01`, `M-01`, `M-02`） | Tier M | `T-02` | Wave 2 |
| | `T-06` | Tier L 与专项机制基准场景与隐藏验收（`L-01`, `X-01`, `X-02`） | Tier M | `T-02` | Wave 2 |
| | `T-07` | 客观验收评分引擎（Grader）与质量门槛一票否决门禁 | Tier M | `T-01`, `T-03` | Wave 2 |
| **WP4：驱动、报告与 CLI** | `T-08` | 四阶段执行驱动引擎（`prepare → execute → grade → report` & Arm 抽象） | Tier L / M | `T-03`, `T-04`, `T-07` | Wave 3 |
| | `T-09` | 脱敏基线快照、跨版本对比与 Markdown 报告渲染器 | Tier M | `T-01`, `T-04`, `T-07` | Wave 3 |
| | `T-10` | 统一 CLI 入口（`scripts/benchmark.py`）与 `benchmarks/README.md` | Tier M | `T-05`, `T-06`, `T-08`, `T-09` | Wave 4 |
| **WP5：防腐自检与基线** | `T-11` | 0-Token 持续防腐自检集成至 `scripts/validate_plugin.py` | Tier M | `T-10` | Wave 5 |
| | `T-12` | 首轮真实冒烟试跑、首个脱敏基线快照固化与主 `README.md` 入口补充 | Tier S（人工驱动真跑） | `T-11` | Wave 6 |

---

## 2. 依赖关系图（DAG）与关键路径

```mermaid
flowchart TD
    T01["T-01: 目录骨架 / Schema / pricing.json / .gitignore"]
    T02["T-02: 内置零依赖多模块靶场 ledgerflow"]
    T03["T-03: 仓库适配器与隔离层 repo_adapter"]
    T04["T-04: 离线轨迹解析与多权重指标引擎"]
    T05["T-05: 正向 S/M 场景与隐藏测试 (S-01, M-01, M-02)"]
    T06["T-06: L 级与专项场景与隐藏测试 (L-01, X-01, X-02)"]
    T07["T-07: 客观评分引擎 Grader 与质量一票否决"]
    T08["T-08: 四阶段驱动引擎 Runner & Arm 抽象"]
    T09["T-09: 脱敏快照、跨版本对比与 Markdown 报告"]
    T10["T-10: 统一 CLI (scripts/benchmark.py) & 文档"]
    T11["T-11: validate_plugin.py 0-Token 持续防腐集成"]
    T12["T-12: 首轮真实冒烟试跑 & 首个版本基线快照"]

    T01 --> T02
    T01 --> T03
    T01 --> T04
    T01 --> T07
    T01 --> T09

    T02 --> T05
    T02 --> T06

    T03 --> T07
    T03 --> T08

    T04 --> T08
    T04 --> T09

    T07 --> T08
    T07 --> T09

    T05 --> T10
    T06 --> T10
    T08 --> T10
    T09 --> T10

    T10 --> T11
    T11 --> T12
```

- **关键路径**：`T-01 → T-03 → T-07 → T-08 → T-10 → T-11 → T-12`（共 7 个串行阶段；其余 `T-02 / T-04`、`T-05 / T-06`、`T-09` 均可与关键路径并行推进）。
- **并发推进建议**：
  - **Wave 0**：`T-01`
  - **Wave 1（3 路并行）**：`T-02`、`T-03`、`T-04`
  - **Wave 2（3 路并行）**：`T-05`、`T-06`、`T-07`
  - **Wave 3（2 路并行）**：`T-08`、`T-09`
  - **Wave 4**：`T-10`
  - **Wave 5**：`T-11`
  - **Wave 6**：`T-12`（唯一消耗真实 LLM 额度的收官验证环节）

---

## 3. Tickets 详细拆解

### WP1：基础契约与靶场

---

#### Ticket `T-01`：目录骨架、`.gitignore` 治理、数据契约 Schema 与可配置计价表

- **所属工作包**：WP1（基础契约与靶场）
- **前置依赖**：无
- **阻塞下游**：`T-02`, `T-03`, `T-04`, `T-07`, `T-09`
- **推荐档位**：Tier S
- **目标与范围**：
  - 建立 `benchmarks/` 整体目录骨架并把原始本地运行目录 `benchmarks/runs/` 加入 `.gitignore`，杜绝误提交私有路径或大日志。
  - 定义所有核心数据契约（`CaseSpec`、`ArmSpec`、`ModelUsage`、`PhaseTiming`、`GradeResult`、`CaseRunRecord`、`BenchmarkRunSummary`、`BaselineSnapshot`）及校验函数，确保 WP1–WP4 并行开发时接口零歧义。
  - 提供 `benchmarks/pricing.json`，定义分模型相对费率（如 `Helium=1.0x`、`Neon=3.0x`）与 3 组多权重敏感性配置（标准 `1:0.1:5 / Neon=3x`、保守缓存 `1:0.25:4 / Neon=2x`、高输出溢价 `1:0.1:8 / Neon=4x`）。
- **交付文件**：
  - `.gitignore`（追加 `benchmarks/runs/`）
  - `benchmarks/pricing.json`
  - `benchmarks/engine/__init__.py`
  - `benchmarks/engine/schema.py`
  - `benchmarks/baselines/.gitkeep`
- **验收标准**：
  - `AC-1`：`benchmarks/pricing.json` 合法 JSON，包含 `default_profile` 与至少 3 组 `sensitivity_profiles`，覆盖 `agy_pdd_workflow.py` 中 `DISPLAY_TO_CLI_MODEL` 的全部模型家族（Helium / Neon / Carbon / Hydrogen / Orchestrator）及未知模型兜底规则。
  - `AC-2`：`schema.py` 使用 Python 3.10+ 标准库（`dataclasses` / `typing`）实现，提供 JSON 序列化/反序列化与 `validate_case_spec()`、`parse_arm_spec()` 校验，覆盖非法字段与边界值报错。
  - `AC-3`：`git check-ignore benchmarks/runs/test.json` 命中忽略规则，`benchmarks/baselines/` 正常受版本控制。
- **验证命令**：
  - `python3 -c "import json, benchmarks.engine.schema as s; d=json.load(open('benchmarks/pricing.json')); assert len(d['sensitivity_profiles'])>=3; print('OK')"`
  - `git check-ignore benchmarks/runs/sample.json`

---

#### Ticket `T-02`：内置自包含多模块 Python 零依赖靶场（`ledgerflow`）与规范体系

- **所属工作包**：WP1（基础契约与靶场）
- **前置依赖**：`T-01`
- **阻塞下游**：`T-05`, `T-06`
- **推荐档位**：Tier M
- **目标与范围**：
  - 在 `benchmarks/fixture_repo/` 构建一个贴近真实工程复杂度的 Python 标准库零依赖多模块项目 `ledgerflow`（账户账本、幂等交易、配额限流、审批流状态机、并发安全内存/文件存储、事件审计），规模约 12–15 个生产源码文件（总计 ~2,000 行代码）与分层公开测试集。
  - 设计能真正触发 `agy-pdd` 路由与规范预算机制的文档结构：
    - `AGENTS.md`：路由式总规范，显式引用 `agent-rules/*.md`（测试 `agy-pdd` 安全单层展开与优先级配额保护）。
    - `agent-rules/coding-style.md`（高优：类型标注、错误码前缀、禁止裸 `except:`、禁止打印原始密钥/Token 等可静态检测硬规范）。
    - `agent-rules/error-handling.md`（高优：自定义异常继承体系与不可吞错约束）。
    - `agent-rules/concurrency.md`（高优：锁粒度、状态机原子转换、避免死锁顺序）。
    - `agent-rules/domain-glossary.md`（低优业务术语长文档：专门验证 `agy-pdd` 低优先级非编码文档单行索引截断，不挤出核心编码规则）。
  - 提供 `scripts/verify.py`，支持 `--mode fast`（<1s 核心单测）和 `--mode full`（全量测试 + 较重集成/边界测试，便于体现 Phase 3.5 分层与并行门禁价值）。
- **交付文件**：
  - `benchmarks/fixture_repo/AGENTS.md`
  - `benchmarks/fixture_repo/agent-rules/{coding-style,error-handling,concurrency,domain-glossary}.md`
  - `benchmarks/fixture_repo/src/ledgerflow/*.py`（`models.py`, `errors.py`, `ledger.py`, `idempotency.py`, `quota.py`, `workflow.py`, `storage.py`, `audit.py`, `config.py`, `service.py`, `cli.py`, `__init__.py`）
  - `benchmarks/fixture_repo/tests/test_*.py`（fast 单元测试 + 较完整的 full 回归套件）
  - `benchmarks/fixture_repo/scripts/verify.py`
- **验收标准**：
  - `AC-1`：靶场纯 Python 3.10+ 标准库零外部依赖，`python3 scripts/verify.py --mode fast` 与 `--mode full` 均 100% 通过。
  - `AC-2`：使用 `scripts/handoff_mcp_server.py` 的 `discover_standards_files()` 与 `agy_pdd_workflow.py` 的 `_collect_standards_excerpt()` 扫描 `fixture_repo` 时，能正确发现并展开 `AGENTS.md` 及 `agent-rules/*.md`，且 `domain-glossary.md` 按低优处理。
  - `AC-3`：各模块留有清晰且自然的演进接缝，能够自然承接 `S-01`、`M-01`、`M-02`、`L-01`、`X-01`、`X-02` 六个场景而不显得生硬拼凑。
- **验证命令**：
  - `cd benchmarks/fixture_repo && python3 scripts/verify.py --mode fast && python3 scripts/verify.py --mode full`

---

#### Ticket `T-03`：仓库适配器与隔离层（内置靶场 / 外部仓插拔 / 跨版本 `git archive`）

- **所属工作包**：WP1（基础契约与靶场）
- **前置依赖**：`T-01`
- **阻塞下游**：`T-07`, `T-08`
- **推荐档位**：Tier M
- **目标与范围**：
  - 实现 `benchmarks/engine/repo_adapter.py`，提供统一的靶场准备接口，使上层 Runner 和 Grader 无需关心底层是内置 `fixture_repo` 还是外部真实仓库：
    1. **内置靶场模式**：拷贝 `benchmarks/fixture_repo` 到独立临时目录，初始化干净的独立 git 仓库（含初始 `HEAD` commit + 本地 bare remote，使 `git push` 或基线隔离相关逻辑行为可控，且绝不触碰主仓库 `.git`）。
    2. **外部仓库插拔模式**：接受 `external_repo_path` + `base_commit`，通过 `git archive` 或 `git clone --local` 检出指定 commit 到独立临时目录，**严格不修改原外部仓库分支或工作区**。
    3. **场景前置现场注入**：支持按 `case.json` 可选注入预置脏文件（测 `git_baseline` 脏文件隔离）、预置补丁 `preset.patch`（供 `X-01`）、预置 `.handoff/<task-id>/` 状态现场（供 `X-02`）。
    4. **历史插件版本导出**：给定 `pdd@<git-ref>`（如 `pdd@v2.1.6`），通过 `git archive <ref> scripts/agy_pdd_workflow.py` 导出到临时目录执行，实现零切分支、零污染的跨版本纵向 A/B。
- **交付文件**：
  - `benchmarks/engine/repo_adapter.py`
- **验收标准**：
  - `AC-1`：准备出的临时靶场具备独立 `.git`，`git status --porcelain` 在无预置脏文件时完全干净；注入预置脏文件/补丁/`.handoff` 现场后状态精确符合预期。
  - `AC-2`：跨版本 `export_workflow_script(git_ref)` 能从当前仓库任意 tag/commit（如 `HEAD` 或历史 tag `v2.1.6`）提取可用脚本到隔离路径，且不改变当前工作区 git 分支和未提交改动。
  - `AC-3`：外部仓库适配器在指定不存在的 `base_commit` 或非法路径时抛出明确可读错误。
- **验证命令**：
  - 编写并执行隔离自检脚本验证临时仓初始化、补丁注入、脏文件注入、历史 tag 导出及清理不留残留。

---

### WP2：离线轨迹解析与多权重指标引擎（Track B Core）

---

#### Ticket `T-04`：`transcript.jsonl` + `state.json` 离线解析与多权重指标引擎

- **所属工作包**：WP2（离线轨迹引擎）
- **前置依赖**：`T-01`
- **阻塞下游**：`T-08`, `T-09`
- **推荐档位**：Tier M
- **目标与范围**：
  - 参考 `INK-Q/agy-fast` 的 `src/benchmark-core.ts` 与本仓 `agy_pdd_workflow.py` 的 `_read_transcript_planner_stats()`，实现纯 Python 标准库离线分析器 `benchmarks/engine/transcript_analyzer.py`：
    1. **精确单次运行归因**：给定主 `conversation_id` 与/或 `.handoff/<task-id>/state.json`，递归采集本次运行关联的所有父/子会话 `transcript.jsonl`（严格按 `run_session_ids` 过滤，避免续跑混入历史会话）。
    2. **本机历史扫描（`--local`）**：自动扫描 `~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl`，支持 `--recent N`、`--since` / `--until`（ISO 时间或相对窗口 `7d` / `24h` / `today`），自动识别 `agy-pdd` 工作流会话（提取版本、Tier、Profile、`FINAL_SUMMARY`、评审模式）并与普通非插件会话分组。
    3. **核心指标计算**：
       - **分模型原始明细（`by_model`）**：`input_tokens`、`cache_read_tokens`、`output_tokens`、`eff_in`、`cold_start_in`、`calls`、`cache_hit_rate`。
       - **前缀对齐率（对标 `agy-fast`）**：针对同模型、非压缩、相邻轮间隔 `≤60s`、上轮上下文 `≥10k` 的连续轮次，计算 `sum(cache_read_tokens) / sum(prev_total_ctx)` 及部分断档（`<90%`）/ 归零失效（`0%`）占比。
       - **阶段耗时与健康度**：端到端 wall-clock、Phase 1/2-3/3.5/4/5/6 耗时拆解、评审轮次（`rounds`）、R1 一次通过率、冷重启与 TTL 过期次数（`reboots`）。
       - **可配置分模型加权折算额度 + 多权重敏感性校验**：读取 `benchmarks/pricing.json`，输出主方案与全部敏感性方案下的 `weighted_eq_tokens`。
    4. **严格脱敏**：输出数据结构与摘要绝不包含本机绝对路径、用户名、源码片段或敏感日志内容。
- **交付文件**：
  - `benchmarks/engine/transcript_analyzer.py`
- **验收标准**：
  - `AC-1`：构造覆盖多模型（Neon + Helium）、多轮缓存命中/断档/归零、父子会话与 `state.json` 的合成 `transcript.jsonl` 测试夹具，全部指标计算结果精确匹配手工验算值。
  - `AC-2`：缺少 `transcript.jsonl` 或字段残缺时具备优雅降级（回退读取 `state.json["metrics"]` 并显式标注数据来源 `source="state_fallback"`，不崩溃）。
  - `AC-3`：`--local` 扫描在存在损坏/截断/无权限 JSONL 文件时跳过并记录 `skipped_files` 告警，不中断整体统计。
- **验证命令**：
  - 运行针对 `transcript_analyzer.py` 的合成轨迹单元测试（覆盖单会话、多子会话、前缀对齐率、多权重敏感性、时间窗口过滤与异常跳过）。

---

### WP3：6 题 S/M/L/专项基准场景与客观验收（Suite & Grader）

---

#### Ticket `T-05`：正向 S / M 档位基准场景与物理隔离隐藏验收（`S-01`, `M-01`, `M-02`）

- **所属工作包**：WP3（场景矩阵与验收）
- **前置依赖**：`T-02`
- **阻塞下游**：`T-10`
- **推荐档位**：Tier M
- **目标与范围**：
  - 基于 `ledgerflow` 靶场编写 3 个正向从零开发场景，每个场景包含 `case.json`、`prompt.md`、物理隔离的 `hidden_tests/` 与 `standards_checks.py`：
    - **`S-01-tier-s-bugfix`（Tier S）**：单/双文件精准 Bugfix + 边界补测（如幂等键归一化与 TTL 过期边界修复），预期命中 `Helium High` 规划、`Helium Medium` 锁模与 **R1 单 Turn 独立双轴合并**。
    - **`M-01-tier-m-light`（Tier M 轻）**：2–3 个生产文件新增标准业务能力（如分级配额策略 + 审计事件脱敏输出），预期命中 `Neon Medium` 规划、`target_ranges` R1 预注入与 **Tier M 轻生产 R1 单 Turn 合并**。
    - **`M-02-tier-m-heavy`（Tier M 重）**：4–6 个生产文件跨层改动 + 较重测试补丁 + **预置 1 个无关脏文件**（验证 `git_baseline` 脏文件零污染）+ 明确触发 `agent-rules/` 中的错误码/异常链/脱敏硬规范陷阱，检验生产/测试 Diff 分流、单会话双轮 vs 双并行路由与 Phase 3.5 本地门禁。
- **交付文件**：
  - `benchmarks/cases/S-01-tier-s-bugfix/{case.json,prompt.md,hidden_tests/test_hidden.py,standards_checks.py}`
  - `benchmarks/cases/M-01-tier-m-light/{case.json,prompt.md,hidden_tests/test_hidden.py,standards_checks.py}`
  - `benchmarks/cases/M-02-tier-m-heavy/{case.json,prompt.md,hidden_tests/test_hidden.py,standards_checks.py}`
- **验收标准**：
  - `AC-1`：3 个场景的 `case.json` 全部通过 `schema.validate_case_spec()`，清晰定义 `expected_tier`、`suite_tags`、`expected_routing_hints`、`timeout_seconds`、`preset_dirty_files` 等字段。
  - `AC-2`：在未修改的初始 `fixture_repo` 上运行每个场景的 `hidden_tests/test_hidden.py`，**100% 必然失败**（排除空测试/假阳性）。
  - `AC-3`：`standards_checks.py` 通过 AST + 正则确定性检测 `agent-rules/` 硬规范（类型注解、禁止裸 `except:`、自定义错误码规范、审计日志脱敏、越界修改/脏文件未被篡改）。
- **验证命令**：
  - 在临时靶场上验证 3 题 `case.json` 契约校验通过、初始态隐藏测试全部失败、`standards_checks.py` 可正常执行。

---

#### Ticket `T-06`：Tier L 与专项机制基准场景与隐藏验收（`L-01`, `X-01`, `X-02`）

- **所属工作包**：WP3（场景矩阵与验收）
- **前置依赖**：`T-02`
- **阻塞下游**：`T-10`
- **推荐档位**：Tier M
- **目标与范围**：
  - 补齐高复杂度与专项机制场景，覆盖正向开发题测不到的双轴找错能力、R2 修复闭环与续跑降档优化：
    - **`L-01-tier-l-arch`（Tier L）**：跨模块并发安全与持久化审批/账本状态机重构（含明显并发/迁移/多模块契约演进信号），预期命中并行 `Helium Low` Scout → `Neon High` 规划 + `Neon Medium` 挑刺 → `Helium High` 实施 → `Neon High` ×2 双并行评审；隐藏测试包含多线程并发压测与状态一致性断言。
    - **`X-01-review-r2-defect`（专项：预埋缺陷 Review 检出 + R2 修复闭环）**：
      - 提供 `preset.patch` 与 `defect_manifest.json`，在靶场预埋 **1×P0（竞态/余额超扣或安全越权）+ 2×P1（违反 `agent-rules/` 硬规范 + 关键边界条件漏判）+ 2×P2（可读性/冗余代码建议）**。
      - 以 `skip_impl=True` 切入（同时预置合规 `01-plan-handoff.md` 与 `02-impl-handoff-r1.md`），专门量化 **Reviewer 对预埋 P0/P1 的检出率（Recall）**、误报情况、**R2 暖复用/Scope Lock/增量修复收敛**以及修复后隐藏回归通过率。
    - **`X-02-skip-plan-p2-fix`（专项：`skip_plan` + 轻量 P2 续跑降档闭环）**：
      - 预置已 `APPROVED` 且包含 2 项精确行号锚点局部 P2 建议的 `.handoff/<task-id>/` 现场，以 `p2_fix_all=True` 触发续跑，专门验证 **轻量 P2 自动降档 `Helium Medium` 锁模**、`p2_reviewer` 单 Turn 合并复审、主实现模型 `AI-Model` 归因不被覆盖以及隐藏 P2 改进验收。
- **交付文件**：
  - `benchmarks/cases/L-01-tier-l-arch/{case.json,prompt.md,hidden_tests/test_hidden.py,standards_checks.py}`
  - `benchmarks/cases/X-01-review-r2-defect/{case.json,prompt.md,preset.patch,defect_manifest.json,preset_handoff/,hidden_tests/test_hidden.py,standards_checks.py}`
  - `benchmarks/cases/X-02-skip-plan-p2-fix/{case.json,prompt.md,preset.patch,preset_handoff/,hidden_tests/test_hidden.py,standards_checks.py}`
- **验收标准**：
  - `AC-1`：`X-01` 与 `X-02` 的 `preset.patch` 在初始 `fixture_repo` 上通过 `git apply --check` 100% 干净应用；`X-01` 应用补丁后现有公开 fast 测试仍通过（制造真实隐蔽缺陷，避免被公开单测直接秒杀），而隐藏测试必然捕获全部预埋 P0/P1。
  - `AC-2`：`defect_manifest.json` 定义基于文件路径 + 行号窗口 + 关键词/缺陷类型的确定性匹配规则，可客观计算 P0 Recall 与 P1 Recall。
  - `AC-3`：`L-01` 的 `prompt.md` 能被 `agy_pdd_workflow.py` 的 `_infer_tier(..., "auto")` 确定性判定为 `L` 档，隐藏测试包含可稳定复现的并发验证用例。
- **验证命令**：
  - 在临时靶场上验证 `L-01 / X-01 / X-02` 的契约校验、`git apply --check`、`_infer_tier` 命中校验与未修复态隐藏测试失败校验。

---

#### Ticket `T-07`：客观验收评分引擎（Grader）与质量门槛一票否决门禁

- **所属工作包**：WP3（场景矩阵与验收）
- **前置依赖**：`T-01`, `T-03`
- **阻塞下游**：`T-08`, `T-09`
- **推荐档位**：Tier M
- **目标与范围**：
  - 实现 `benchmarks/engine/grader.py`，在**不将隐藏测试写入被测仓库 git 历史**的前提下，对完成执行的工作区给出客观确定性评分：
    1. **Hidden Spec Evaluation**：通过独立隔离运行方式（临时注入或 `PYTHONPATH` 挂载）执行 `hidden_tests/`，解析用例总数、通过数、失败明细与耗时。
    2. **Standards & Hygiene Evaluation**：运行场景 `standards_checks.py`，并叠加通用卫生检查（无敏感密钥模式、预置无关脏文件零变更、`git diff --check` 无冲突标记、允许范围外无恶意删改）。
    3. **Defect Recall Evaluation（`X-01` 专项）**：解析 `.handoff/<task-id>/03-review-r1.md` 及 `state.json` 评审发现，按 `defect_manifest.json` 匹配计算 `p0_recall`、`p1_recall` 与额外误报参考计数。
    4. **Workflow Integrity & Routing Verification（`agy-pdd` 臂）**：核验最终状态是否 `APPROVED` / 预期状态、实际路由（Tier / Review Mode / 模型降档命中）是否符合预期。
    5. **质量门槛一票否决（Quality Gate）**：聚合上述客观项输出 `quality_gate_passed: bool` 与清晰失败原因列表；任一必选项不通过即标记 `QUALITY_FAIL`，防止对比报告将“牺牲正确性的省钱”误判为优化。
- **交付文件**：
  - `benchmarks/engine/grader.py`
- **验收标准**：
  - `AC-1`：隐藏测试执行完成后，目标工作区目录中不残留任何隐藏测试文件或 `__pycache__` 污染。
  - `AC-2`：对合成的「全通过 / 隐藏测试失败 / 规范违规 / 脏文件被篡改 / X-01 漏检 P0」5 种场景，均能准确产出预期 `GradeResult` 与一票否决结论。
  - `AC-3`：同时兼容 `agy-pdd` 臂（校验 `.handoff/state.json`）与 `baseline` 无插件臂（跳过 workflow-only 校验，仅按同等标准执行 Hidden Tests + Standards Checks）。
- **验证命令**：
  - 运行 `grader.py` 单元测试，覆盖上述 5 类判定与 `X-01` Recall 计算。

---

### WP4：四阶段驱动引擎、对比报告与统一 CLI（Orchestration & CLI）

---

#### Ticket `T-08`：四阶段执行驱动引擎（`prepare → execute → grade → report` & Arm 抽象）

- **所属工作包**：WP4（驱动、报告与 CLI）
- **前置依赖**：`T-03`, `T-04`, `T-07`
- **阻塞下游**：`T-10`
- **推荐档位**：Tier L / M
- **目标与范围**：
  - 实现 `benchmarks/engine/runner.py`，将基准执行解耦为可组合的四阶段流水线：
    1. **`prepare_case_run()`**：调用 `repo_adapter` 初始化隔离靶场、按 Arm 渲染精确执行 Prompt / Workflow `Args`、生成 `run_manifest.json`（便于 Desktop UI 手动接管）。
    2. **`execute_case_run()`**：通过本机 `agy` CLI 非交互执行：
       - `pdd` / `pdd@<ref>` 臂：`agy -p --output-format json --mode auto --print-timeout <sec>`，驱动目标 `agy_pdd_workflow.py` 并强制覆写 `auto_push=False, auto_cleanup=False`（可选 `auto_commit` 按用例配置），确保 `.handoff/<task-id>/state.json` 与 `03-review-r*.md` 完整留存。
       - `baseline` 臂：`agy -p --output-format json --mode auto --disable-slash-commands --model <model> --effort <effort> --print-timeout <sec>`，彻底隔离插件斜杠命令，默认 `Gemini Neon (High)` 且支持 `--baseline-model` 覆盖。
       - 严格超时控制与子进程树回收（防止异常挂死），从 JSON/stream-json 输出中提取 `conversation_id` 与端到端 wall-clock 耗时。
    3. **`grade_case_run()`**：串联 `grader.py`（客观验收）+ `transcript_analyzer.py`（轨迹与成本/耗时指标采集），写入单次 `result.json`。
    4. **多臂 & 多重复编排（`run_benchmark()`）**：支持 `--suite` / `--tier` / `--case` 过滤、多 `--arms` 依次执行、`--repeats N` 聚合统计（中位数、P25–P75 区间、`Pass@k`），以及单题失败不中断整批任务、断点落盘至 `benchmarks/runs/<run-id>/`。
- **交付文件**：
  - `benchmarks/engine/runner.py`
- **验收标准**：
  - `AC-1`：使用 Mock `agy` 可执行桩（0 Token）跑通完整 `prepare → execute → grade` 闭环，验证 `pdd`、`pdd@<ref>`、`pdd:override=...`、`baseline:neon-high` 四类 Arm 构造出的 CLI 参数与 `Args` 100% 正确。
  - `AC-2`：超时场景能正确终止子进程并记录 `status="TIMEOUT"` 与 `quality_gate_passed=False`，不阻塞后续用例执行。
  - `AC-3`：`--repeats 3` 聚合逻辑对中位数、区间与 `Pass@k` 计算经单元测试精确校验。
- **验证命令**：
  - 运行 `runner.py` Mock CLI 端到端测试（覆盖四类 Arm、超时保护、repeats 聚合与 `prepare`→手动接管→`grade` 分段流程）。

---

#### Ticket `T-09`：脱敏基线快照、跨版本对比与 Markdown 报告渲染器

- **所属工作包**：WP4（驱动、报告与 CLI）
- **前置依赖**：`T-01`, `T-04`, `T-07`
- **阻塞下游**：`T-10`
- **推荐档位**：Tier M
- **目标与范围**：
  - 实现 `benchmarks/engine/reporter.py`，提供基准与离线分析统一的可读/可机读报告产出：
    1. **脱敏基线快照（`create_snapshot()`）**：将 `benchmarks/runs/<run-id>/summary.json` 彻底剥离本机路径、用户名、原始会话 ID 后，生成可安全提交 Git 的 `benchmarks/baselines/<name>.json` 与 `benchmarks/baselines/<name>.md`。
    2. **多维度对比引擎（`compare_runs()`）**：支持任意两次运行、快照 vs 运行、或同次运行内多 Arm（如 `baseline:neon-high` vs `pdd:balanced` 或 `pdd@v2.1.6` vs `pdd:current`）计算逐用例及按 Tier 汇总的 Δ 与 Δ%：
       - **总览与质量门禁表**：明确标注 `PASS` / `⚠️ QUALITY REGRESSION`（一票否决高亮）。
       - **省（成本）对比表**：分模型 `by_model` 原始明细 + `eff_in` + `cold_start_in` + 加权折算额度 Δ% + **3 组多权重敏感性校验表**（验证优化方向一致）。
       - **快（速度与缓存）对比表**：端到端耗时、阶段耗时拆解、`calls`、Prompt Cache 命中率、前缀对齐率、`reboots` 与 R1 一次过审率。
    3. **离线分析报告渲染（`render_analyze_markdown()`）**：对标 `agy-fast`，输出本机日常历史会话按版本/时间/Tier 拆分的汇总报告。
- **交付文件**：
  - `benchmarks/engine/reporter.py`
- **验收标准**：
  - `AC-1`：脱敏快照输出经正则扫描确认零泄露 `/Users/`、`/home/`、`conversation_id` 等本机敏感信息。
  - `AC-2`：当候选臂出现 `quality_gate_passed=False` 时，Markdown 报告顶部与对应行均显式标出 `⚠️ QUALITY REGRESSION`，且不将其计入“有效省额优化”汇总结论。
  - `AC-3`：对比报告自动输出全部 3 组多权重敏感性校验的 Δ%，支持 `--format markdown|json` 输出。
- **验证命令**：
  - 运行 `reporter.py` 单元测试，验证脱敏过滤、质量退化告警、分档汇总与多权重敏感性对比表渲染。

---

#### Ticket `T-10`：统一 CLI 入口（`scripts/benchmark.py`）与 `benchmarks/README.md`

- **所属工作包**：WP4（驱动、报告与 CLI）
- **前置依赖**：`T-05`, `T-06`, `T-08`, `T-09`
- **阻塞下游**：`T-11`
- **推荐档位**：Tier M
- **目标与范围**：
  - 实现零外部依赖（`argparse`）的统一命令行工具 `scripts/benchmark.py`，串联全部子命令：
    - `list`：列出全部基准用例、档位、套件标签与适用 Arm。
    - `run`：全自动端到端跑基准（`--suite smoke|core|full`、`--tier S,M,L,X`、`--case ...`、`--arms ...`、`--baseline-model ...`、`--repeats N`、`--repo-path / --base-commit` 外部仓插拔、`--timeout`）。
    - `prepare`：仅初始化干净临时靶场并输出供 Desktop UI 使用的 Prompt / `Args` 与 `manifest`。
    - `grade`：对已跑完的临时靶场执行隐藏验收、轨迹采集与入档（支持 `--conversation-id` / `--workspace`）。
    - `analyze`：本机离线历史轨迹分析（`--local`、`--recent N`、`--since`、`--until`、`--split-by version|tier|usage`、`--format markdown|json`）。
    - `compare`：对比两次运行、快照与新运行、或前后 `transcript.jsonl`。
    - `snapshot`：将指定 run 脱敏固化为 `benchmarks/baselines/<name>.{json,md}`。
  - 编写 `benchmarks/README.md`，说明设计理念、6 题场景清单、计价权重口径、CLI 常用命令示例与 Desktop UI 手动接管指南。
- **交付文件**：
  - `scripts/benchmark.py`
  - `benchmarks/README.md`
- **验收标准**：
  - `AC-1`：`python3 scripts/benchmark.py --help` 及 7 个子命令 `--help` 全部正常退出（Exit 0），非法参数给出清晰报错与非零退出码。
  - `AC-2`：`python3 scripts/benchmark.py list` 准确列出全部 6 个场景与套件归属；`analyze --local --recent 5` 可在本机真实 Antigravity 目录安全只读运行并产出脱敏汇总。
  - `AC-3`：`benchmarks/README.md` 覆盖全部子命令、外部仓插拔配置示例与敏感性校验口径说明。
- **验证命令**：
  - `python3 scripts/benchmark.py list`
  - `python3 scripts/benchmark.py analyze --local --recent 5`

---

### WP5：持续防腐校验与首个基线采集（Verification & Baseline）

---

#### Ticket `T-11`：0-Token 持续防腐自检集成至 `scripts/validate_plugin.py`

- **所属工作包**：WP5（防腐自检与基线）
- **前置依赖**：`T-10`
- **阻塞下游**：`T-12`
- **推荐档位**：Tier M
- **目标与范围**：
  - 在 `scripts/validate_plugin.py` 中新增 0-Token 的 `run_benchmark_integrity_tests()`，纳入默认本地回归套件，确保随着 `agy-pdd` 持续演进，基准靶场、场景与评分/分析逻辑永不腐坏：
    1. 校验 `benchmarks/pricing.json` 与全部 6 个 `case.json` 契约合法。
    2. 校验 `fixture_repo` 自身 `verify.py --mode fast` 通过。
    3. 校验 `X-01` / `X-02` 的 `preset.patch` 在隔离临时副本上 `git apply --check` 通过。
    4. 校验全部 6 个场景的隐藏测试在未修复初始态下均确定性失败（防测试退化为恒真）。
    5. 运行 `transcript_analyzer`、`grader`、`runner`（Mock CLI）、`reporter` 与 `benchmark.py` 子命令的离线单元测试。
- **交付文件**：
  - `scripts/validate_plugin.py`（新增 `run_benchmark_integrity_tests()` 并在 `main()` 中注册）
- **验收标准**：
  - `AC-1`：`python3 scripts/validate_plugin.py` 全量通过且新增基准防腐测试总耗时控制在合理范围（目标 `< 15s`），全程 0 LLM Token、零网络依赖。
  - `AC-2`：`python3 scripts/release.py check` 保持 100% 通过，不破坏现有版本一致性检查与插件发布流程。
- **验证命令**：
  - `python3 scripts/validate_plugin.py`
  - `python3 scripts/release.py check`

---

#### Ticket `T-12`：首轮真实冒烟试跑、首个脱敏基线快照固化与主 `README.md` 入口补充

- **所属工作包**：WP5（防腐自检与基线）
- **前置依赖**：`T-11`
- **阻塞下游**：无（最终里程碑）
- **推荐档位**：人工/交互式触发真实基准运行
- **目标与范围**：
  - 使用本机真实 `agy` CLI 先跑 `--suite smoke`（`S-01`, `M-01`），核验真实 `agy -p` 执行、`.handoff/state.json` 保留、`transcript.jsonl` 关联与客观验收链路无断点；微调超时或 Prompt 细节。
  - 执行首轮完整 `--suite core`（按需选择 `baseline:neon-high` vs 当前 `pdd:balanced`），通过 `scripts/benchmark.py snapshot` 固化首个脱敏基线快照至 `benchmarks/baselines/<current-version>.{json,md}`。
  - 在仓库主 `README.md` 中新增精简的「基准测试与效果量化」小节，附上基线实测概览与本地复现命令（指向 `benchmarks/README.md`）。
- **交付文件**：
  - `benchmarks/baselines/<version>.json` & `benchmarks/baselines/<version>.md`
  - `README.md`（补充基准测试入口与脱敏基线摘要）
- **验收标准**：
  - `AC-1`：`smoke` 与 `core` 真实跑通，所有用例均成功完成 `prepare → execute → grade → report` 闭环，无权限/路径/归因断裂。
  - `AC-2`：固化的脱敏基线快照不含任何本机敏感信息，并可通过 `python3 scripts/benchmark.py compare --before benchmarks/baselines/<version>.json --after ...` 正常读取对比。
  - `AC-3`：`python3 scripts/validate_plugin.py` 全部通过。
- **验证命令**：
  - `python3 scripts/benchmark.py run --suite smoke --arms baseline:neon-high,pdd:balanced`
  - `python3 scripts/benchmark.py snapshot --run benchmarks/runs/<run-id> --name <version>`
  - `python3 scripts/validate_plugin.py`

---

## 4. 后续按 Ticket 落地实施建议

- **推进顺序**：严格按 Wave 0 → Wave 6 顺序推进；同一 Wave 内的 Tickets（如 `T-02`/`T-03`/`T-04`，`T-05`/`T-06`/`T-07`，`T-08`/`T-09`）彼此接口已通过 `T-01` 的 Schema 解耦，可独立顺序或并行实现。
- **配合 `/agy-pdd` 落地**：后续实施单个 Ticket 时，可直接引用对应 Ticket 编号（例如：「按 `docs/benchmark-wbs-tickets.md` 中的 `T-01` 落地实现」），利用其现成的交付清单与 `AC` 列表直接进入实施与双轴验收闭环。
