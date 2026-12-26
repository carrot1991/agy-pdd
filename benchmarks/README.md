# AGY PDD 双轨混合基准测试体系

> **零外部依赖 · Python 3.9+ 标准库 · 一票否决质量门禁 · 脱敏可复现**

`benchmarks/` 为 `agy-pdd` 提供可量化、可回归、可跨版本 A/B 的效果验证框架，同时衡量 **好（质量门禁） / 省（跨模型降档与缓存折算成本） / 快（耗时、调用轮次与前缀对齐）**。

---

## 1. 设计理念

1. **双轨混合**：
   - **轨道 A（固定靶场真跑）**：在自包含多模块 Python 零依赖靶场 `ledgerflow`（或外部真实仓）上，通过隔离临时 Git 仓库执行端到端任务，结合物理隔离的隐藏测试与 AST 规范检查做客观验收。
   - **轨道 B（离线轨迹分析）**：零 Token 只读解析本机 Antigravity `transcript.jsonl` 与 `.handoff/<task-id>/state.json`，输出分模型消耗、缓存命中率、前缀对齐率与阶段耗时。
2. **质量一票否决（Quality Gate）**：
   - 任何候选臂用例若未通过隐藏测试、硬规范/脏文件卫生检查、缺陷召回或执行超时，立即标出 `⚠️ QUALITY REGRESSION`，且**不计入“有效省额优化”汇总结论**。
3. **默认脱敏隔离**：
   - 原始运行产物写入 `benchmarks/runs/`（已加入 `.gitignore`）。
   - 版本化基线快照写入 `benchmarks/baselines/<name>.{json,md}`，强制剥离本机路径（`/Users/...`、`/home/...`、`C:\Users\...`）、用户名与原始会话 UUID。

---

## 2. 9 题公开基准场景清单（6 题核心回归 + 3 题高辨别度探针）

| Case ID | 档位 | 类型 | 套件标签 | 适用 Arm | 核心验证点 |
|---|---|---|---|---|---|
| `S-01-tier-s-bugfix` | `S` | `bugfix` | `tier-s, smoke, core` | `pdd, baseline` | 幂等键归一化与过期边界修复；R1 单 Turn 双轴合并 |
| `M-01-tier-m-light` | `M` | `feature` | `tier-m, smoke, core` | `pdd, baseline` | 分级配额策略与递归审计脱敏；轻量 Tier M 预注入 |
| `M-02-tier-m-heavy` | `M` | `feature` | `tier-m, core` | `pdd, baseline` | 原子批量转账、冻结校验、CLI 命令与预置无关脏文件零污染 |
| `L-01-tier-l-arch` | `L` | `refactor` | `tier-l, core` | `pdd, baseline` | 审批状态机并发安全与持久化重构；多线程压力隐藏测试 |
| `X-01-review-r2-defect` | `M` (`X`) | `review_defect` | `special, review, core` | `pdd` | 预埋 1×P0 + 2×P1 + 2×P2，`skip_impl=True` 验证检出率与 R2 收敛 |
| `X-02-skip-plan-p2-fix` | `M` (`X`) | `continuation` | `special, p2-fix, core` | `pdd` | `skip_plan=True, p2_fix_all=True` 轻量 P2 续跑降档闭环 |
| `D-01-semantic-defect-blind-review` | `M` (`D`) | `review_defect` | `discriminative, holdout, review-hard` | `pdd` | **零静态 AST 命中**纯语义盲审（2×P0+2×P1+1×P2）；强制 `require_llm_recall` 与误报上限 |
| `D-02-ambiguous-rootcause-disguised-risk` | `M` (`D`) | `bugfix` | `discriminative, holdout, tier-m` | `pdd, baseline` | 干净 `HEAD` 内置 3 处跨模块联锁 Bug；无高危关键词伪装，检验规划与独立评审护航价值 |
| `D-03-large-repo-contract-migration` | `L` (`D`) | `refactor` | `discriminative, holdout, tier-l` | `pdd, baseline` | `preset_overlay` 扩容至 **73 文件（>60 阈值）**；多租户 + 双阶段资金预占 + 下游 6 子系统契约迁移 |

> 另支持在 `.gitignore` 隔离目录 `benchmarks/local_cases/` 中构建多语言真实外仓重放集（`suite=local-real`，覆盖 Java JDK 17/JDK 8、Go `-race`、Python 等），详见 [benchmarks/local_cases.example/README.md](local_cases.example/README.md)。

---

## 3. 计价权重与 3 组敏感性校验口径

计价配置位于 [`pricing.json`](pricing.json)，支持在 `compare` 与 `analyze` 中自动同时校验 3 组权重，避免单组假设误导结论：

| 配置名称 | Token 权重 (`uncached_input : cache_read : output`) | 模型家族倍率 (`Helium / Neon / Carbon / Orchestrator`) | 含义 |
|---|---|---|---|
| `standard`（默认） | `1.0 : 0.1 : 5.0` | `1.0 / 3.0 / 2.5 / 3.0` | 默认标准计价口径 |
| `conservative_cache` | `1.0 : 0.25 : 4.0` | `1.0 / 2.0 / 1.8 / 2.0` | 保守估计缓存折扣与高档溢价 |
| `high_output_premium` | `1.0 : 0.1 : 8.0` | `1.0 / 4.0 / 3.0 / 4.0` | 强调输出 Token 与高档模型溢价 |

- `Hydrogen` 默认倍率与 `Helium` 相同（`1.0`）；`0-token-*` 固定为 `0.0`；未知模型按 `unknown=1.5` 兜底。
- 对比报告会自动给出 3 组配置下的 Δ% 与 **方向一致性**（`✅ 方向一致` / `⚠️ 方向分化`）。

---

## 4. 统一 CLI 使用示例（9 个子命令）

入口脚本：`scripts/benchmark.py`（支持任意工作目录调用）。

### 4.1 `list` — 列出基准用例
```bash
python3 scripts/benchmark.py list
python3 scripts/benchmark.py list --suite smoke
python3 scripts/benchmark.py list --tier S,X --format json
```

### 4.2 `run` — 端到端自动执行
```bash
# 冒烟集：对比基线与当前 balanced 配置（支持 --workers / -j 并发加速，建议 3–4）
python3 scripts/benchmark.py run --suite smoke --arms baseline:neon-high,pdd:balanced --workers 4

# 跨版本纵向 A/B（通过 git archive 隔离导出历史脚本，零切分支）
python3 scripts/benchmark.py run --tier M --arms pdd@v2.1.6:economy,pdd:economy --repeats 3 --workers 3

# 覆盖基线模型或传递工作流 override
python3 scripts/benchmark.py run --case S-01-tier-s-bugfix \
  --arms baseline,pdd:balanced:override=use_slim_agents=true \
  --baseline-model helium-high --timeout 600
```

> 说明：执行 `pdd` 类 Arm 时，引擎会强制覆写 `auto_push=False` 与 `auto_cleanup=False`，确保 `.handoff/<task-id>/state.json` 与评审报告完整留存且不推送远端；每个并发任务拥有独立临时 Git 工作区、独立进程组与原子 `summary.json` 断点写入。

### 4.3 `prepare` — 仅准备隔离靶场
```bash
python3 scripts/benchmark.py prepare --case M-01-tier-m-light --arm pdd:balanced
```

### 4.4 `grade` — 客观验收与轨迹入档
```bash
python3 scripts/benchmark.py grade \
  --manifest benchmarks/runs/manual-<id>/run_manifest.json \
  --conversation-id <SESSION_ID>
```

### 4.5 `analyze` — 本机离线轨迹分析（只读 0 Token）
```bash
python3 scripts/benchmark.py analyze --local --recent 20 --split-by version
python3 scripts/benchmark.py analyze --local --since 7d --split-by tier --format markdown
python3 scripts/benchmark.py analyze --local --since today --split-by usage --format json
python3 scripts/benchmark.py analyze --conversation-id <SESSION_ID> --state .handoff/<task-id>/state.json
```

### 4.6 `compare` — 多维度对比报告
```bash
# 同一次运行内双 Arm 对比
python3 scripts/benchmark.py compare \
  --before benchmarks/runs/<run-id> --before-arm baseline:neon-high \
  --after benchmarks/runs/<run-id> --after-arm pdd:balanced

# 基线快照 vs 新运行（输出 JSON；未指定 arm 时按 case_id::arm 精确配对，跨 Arm 请显式传 --before-arm/--after-arm）
python3 scripts/benchmark.py compare \
  --before benchmarks/baselines/v2.1.6.json \
  --after benchmarks/runs/<new-run-id> --format json

# 直接对比两份 transcript.jsonl
python3 scripts/benchmark.py compare --before /path/a/transcript.jsonl --after /path/b/transcript.jsonl
```

### 4.7 `snapshot` — 固化脱敏基线快照
```bash
python3 scripts/benchmark.py snapshot --run benchmarks/runs/<run-id> --name v2.1.6
```
产出文件：
- `benchmarks/baselines/v2.1.6.json`（含 `"sanitized": true`）
- `benchmarks/baselines/v2.1.6.md`（可读基线摘要）

### 4.8 `extract-local-case` 与 `validate-cases` — 多语言真实外仓重放与双向校验
```bash
# 从本地真实仓库历史提交一键提取用例（落盘至 gitignored benchmarks/local_cases/）并双向验证
python3 scripts/benchmark.py extract-local-case \
  --repo /path/to/local-repo --commit <target_sha> --case-id R-GO-01-sample \
  --tier M --kind feature --test-cmd "go test -v -race -count=1 ./pkg/..." --parser go_test --verify

# 校验高辨别度探针集（D-01..D-03）或本地真实外仓集（base 必失败、target 必通过）
python3 scripts/benchmark.py validate-cases --suite discriminative
python3 scripts/benchmark.py validate-cases --cases-dir benchmarks/local_cases --suite local-real --verify-target
```

---

## 5. 外部仓库插拔模式

除内置 `ledgerflow` 靶场外，可直接挂载任意外部 Git 仓库与指定 `base_commit`（通过隔离副本检出，**不修改原仓库分支或工作区**）：

```bash
python3 scripts/benchmark.py run \
  --case M-01-tier-m-light \
  --arms baseline:neon-high,pdd:balanced \
  --repo-path /path/to/external-repo \
  --base-commit <commit-or-tag>
```

`prepare` 子命令同样支持 `--repo-path` 与 `--base-commit`。

---

## 6. Desktop UI 手动接管指南（`prepare` → 手动执行 → `grade`）

当需要在 Antigravity Desktop UI 中手动观察执行过程或复现交互细节时：

1. **准备隔离靶场**：
   ```bash
   python3 scripts/benchmark.py prepare --case X-01-review-r2-defect --arm pdd:balanced
   ```
   记录终端输出的 `Workspace`、`Manifest` 与 `Prompt` / `Workflow Args`。
2. **在 Desktop UI 中执行**：
   - 打开输出的 `Workspace` 目录（已注入预置脏文件、补丁或 `.handoff` 现场）。
   - 将终端打印的 `Prompt`（含 `ScriptPath`、`Cwd` 与 `Args`）粘贴至 Desktop UI 执行完毕。
   - 复制本次主会话的 `conversation_id`。
3. **执行客观验收与归因**：
   ```bash
   python3 scripts/benchmark.py grade \
     --manifest <Manifest 路径> \
     --conversation-id <SESSION_ID>
   ```
   结果将自动写入同目录 `result.json`，包含隐藏测试通过率、规范/卫生检查、缺陷召回（如 `X-01`）、分模型成本与缓存对齐指标。
