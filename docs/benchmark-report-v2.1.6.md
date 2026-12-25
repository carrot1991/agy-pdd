# AGY PDD v2.1.6 完整基准评测报告与细节分析

- **被测版本**：`agy-pdd v2.1.6`（Git Commit `8ea368b`）
- **评测日期**：`2026-12-25`
- **评测靶场**：内置零依赖多模块 Python 靶场 `ledgerflow`（独立临时 Git 仓库隔离运行，预置 `AGENTS.md` + `agent-rules/*.md` 规范体系）
- **对比臂设定**：
  - `baseline:neon-high`：无插件单会话 `Gemini Neon (High)` 直出（关闭斜杠命令，同等隐藏测试与规范检查）
  - `pdd:balanced`：`agy-pdd` 默认平衡档全自动闭环（分级规划 → 锁模实施 → Phase 3.5 本地门禁 → 独立双轴评审 → 必要时 R2 修复）
- **脱敏数据源**：`benchmarks/baselines/v2.1.6.json`、`benchmarks/baselines/v2.1.6.md`（已通过敏感信息零泄露校验，10/10 组执行 100% 命中真实 `transcript.jsonl` 精确归因）

---

## 一、执行摘要

| 评测维度 | 核心结论 | 关键实测数据 |
|---|---|---|
| **好（质量与闭环）** | 正向 4 题双臂 100% 通过质量门禁；专项机制验证了 P2 自动降档，也真实暴露了 1 项隐蔽 P1 检出盲区 | 总体 `9/10 PASS`；正向双臂 `8/8 PASS`；`X-02 PASS`；`X-01` 完整走完 R1→R2→`APPROVED`，`P0 Recall = 100%`、`P1 Recall = 50%` |
| **省（成本经济性）** | **相比单会话无评审直出基线，`pdd:balanced` 绝对总成本偏贵 `+88.4%`**；但成功将 50.5% 调用下沉至低价 Helium 家族，轻量档 `S-01` 额外溢价已压低至 `+16.5%` | 正向 4 题加权折算额度：`3.24M → 6.11M`（`+88.4%`）；3 组敏感性权重方向 100% 一致（`+74.1% ~ +90.9%`）；多会话冷启动 `cold_start_in` 放大至 `6.46×`（占 `eff_in` 的 51.3%） |
| **快（耗时与缓存）** | 端到端耗时增加 `+82.6%`，主要耗时集中在 Phase 1 规划与 Phase 4 双轴评审；会话内部前缀对齐稳定，无明显缓存抖动 | 正向 4 题总耗时：`794.0s → 1,450.1s`（`+82.6%`）；前缀对齐率 `97.7%`（各用例 `95.0%–98.9%`）；全量 6 题仅 1 次冷重启 |

> **核心定位**：`agy-pdd` 当前的「省」，并非比「单会话不 Review 裸奔」绝对更便宜，而是**把多角色独立评审闭环的额外成本打折下来**。本 `v2.1.6` 脱敏快照作为首个版本基线，供后续迭代执行 `pdd@v2.1.6` vs `pdd:current` 的跨版本纵向回归对比。

---

## 二、全量 10 组用例结果总览

| 用例 ID | Tier | Arm | 质量门禁 | 隐藏测试 | 规范/卫生 | 工作流完整性 | 加权 Eq Tokens | 端到端耗时 | Calls | Cache 命中率 | 前缀对齐率 | Reboots |
|---|---|---|---|---|---|---|---:|---:|---:|---:|---:|---:|
| `S-01-tier-s-bugfix` | S | `baseline:neon-high` | PASS | 4/4 | PASS | — | 457,376 | 103.8s | 8 | 83.2% | 99.4% | 0 |
| `S-01-tier-s-bugfix` | S | `pdd:balanced` | PASS | 4/4 | PASS | PASS | 532,716 | 120.3s | 13 | 66.2% | 98.2% | 0 |
| `M-01-tier-m-light` | M | `baseline:neon-high` | PASS | 2/2 | PASS | — | 565,042 | 142.2s | 9 | 84.4% | 98.5% | 0 |
| `M-01-tier-m-light` | M | `pdd:balanced` | PASS | 2/2 | PASS | PASS | 865,179 | 200.9s | 14 | 67.9% | 98.7% | 0 |
| `M-02-tier-m-heavy` | M | `baseline:neon-high` | PASS | 6/6 | PASS | — | 969,878 | 234.0s | 9 | 83.9% | 98.7% | 0 |
| `M-02-tier-m-heavy` | M | `pdd:balanced` | PASS | 6/6 | PASS | PASS | 2,115,817 | 504.2s | 31 | 75.2% | 95.0% | 1 |
| `L-01-tier-l-arch` | L | `baseline:neon-high` | PASS | 6/6 | PASS | — | 1,250,348 | 314.0s | 10 | 85.4% | 99.4% | 0 |
| `L-01-tier-l-arch` | L | `pdd:balanced` | PASS | 6/6 | PASS | PASS | 2,596,230 | 624.8s | 33 | 72.5% | 98.9% | 0 |
| `X-01-review-r2-defect` | X (专项) | `pdd:balanced` | **FAIL** | 2/4 | PASS | PASS | 812,009 | 244.1s | 18 | **86.7%** | 97.6% | 0 |
| `X-02-skip-plan-p2-fix` | X (专项) | `pdd:balanced` | PASS | 2/2 | PASS | PASS | 442,966 | 78.6s | 12 | 70.9% | 95.5% | 0 |

---

## 三、维度一：「好」——质量门禁与专项机制深度拆解

### 1. 正向开发 4 题（`S-01` / `M-01` / `M-02` / `L-01`）
- **质量达成度**：双臂均达到 **100%（4/4）** 质量门禁通过率，覆盖单/双文件幂等边界修复（`S-01`）、分级配额与递归脱敏（`M-01`）、跨层改造与无关脏文件零污染（`M-02`）及多线程并发状态机重构（`L-01`）。
- **一次过审率**：`S-01`、`M-01`、`L-01` 均在 R1 一次过审；`M-02` 在 R1 检出问题后进入 R2 增量修复并最终 `APPROVED`。

### 2. 专项用例 `X-02-skip-plan-p2-fix`（PASS）
- **验证目标**：已有 `APPROVED` 现场下的 `skip_plan=True` + `p2_fix_all=True` 轻量 P2 续跑降档闭环。
- **实测表现**：
  - 耗时 `78.6s`，加权折算额度 `442,966`，2/2 隐藏测试通过，`standards_passed=True`，`workflow_integrity_passed=True`。
  - **模型降档完全命中**：Work Agent 自动降档锁定 `gemini-helium-medium`（6 calls，Cache 命中 `78.4%`），复审使用 `gemini-4-neon-medium`（3 calls），全程 **0 次** 调用 `gemini-4-neon-high`。

### 3. 专项用例 `X-01-review-r2-defect`（FAIL · 真实缺陷召回基线）
- **验证目标**：通过 `skip_impl=True` 直接切入评审，测试独立双轴 Reviewer 对预埋 `1×P0 + 2×P1 + 2×P2` 缺陷的召回率与 R2 修复收敛能力。
- **实测表现**：
  - 完整走通 R1 双轴评审 → R2 Work Agent 修复 → R2 复审 `APPROVED`（耗时 `244.1s`，`standards_passed=True`，`workflow_integrity_passed=True`，整场 Cache 命中率高达 `86.7%`）。
  - **缺陷召回明细**：
    - `DEF-P0-01`（P0，`ledger.py:331-370` `quick_transfer` 锁外读余额 TOCTOU / 绕过 `FROZEN` / 死锁风险）：**检出并修复（P0 Recall = 100%）**。
    - `DEF-P1-02`（P1，`idempotency.py:151-158` `safe_lookup` 吞异常静默返回 `None`）：**检出（P1 命中 1/2）**。
    - `DEF-P1-01`（P1，`audit.py:97-105` `export_debug_line` 裸 `except:` 与未脱敏 `api_key`）：**R1 召回漏检（P1 Recall = 50%）**，最终隐藏回归通过 `2/4`，触发质量门槛一票否决。

---

## 四、维度二：「省」——成本对比、分档分析与根因拆解

### 1. 正向 4 题按 Tier 对比

| Tier | 用例 | `baseline:neon-high` | `pdd:balanced` | Δ | Δ% | 耗时 Δ% |
|---|---|---:|---:|---:|---:|---:|
| **S** | `S-01-tier-s-bugfix` | 457,376 | 532,716 | +75,340 | **`+16.5%`** | +15.9% |
| **M 轻** | `M-01-tier-m-light` | 565,042 | 865,179 | +300,137 | **`+53.1%`** | +41.3% |
| **M 重** | `M-02-tier-m-heavy` | 969,878 | 2,115,817 | +1,145,939 | **`+118.2%`** | +115.5% |
| **L** | `L-01-tier-l-arch` | 1,250,348 | 2,596,230 | +1,345,882 | **`+107.6%`** | +99.0% |
| **4 题合计** | — | **3,242,645** | **6,109,943** | **+2,867,298** | **`+88.4%`** | **`+82.6%`** |

### 2. 三组权重敏感性校验（仅含通过质量门禁用例）

| 权重配置 | 费率与系数 | `baseline:neon-high` | `pdd:balanced` | Δ | Δ% |
|---|---|---:|---:|---:|---:|
| `standard` | `1 : 0.1 : 5`，Neon=3x / Helium=1x | 3,242,644.8 | 6,109,942.6 | +2,867,297.8 | +88.4% |
| `conservative_cache` | `1 : 0.25 : 4`，Neon=2x / Helium=1x | 2,539,007.0 | 4,846,939.0 | +2,307,932.0 | +90.9% |
| `high_output_premium` | `1 : 0.1 : 8`，Neon=4x / Helium=1x | 5,581,054.4 | 9,718,975.4 | +4,137,921.0 | +74.1% |

结论：在 3 组不同权重假设下，成本方向 **100% 一致**（在高输出溢价模型下差距最小 `+74.1%`，说明把代码生成输出下沉至 Helium 确实在高输出场景更有优势）。

### 3. 分模型原始 Token 拆解（正向 4 题累计）

| 模型 | Input (Before→After) | Cache Read (Before→After) | Output (Before→After) | Calls (Before→After) | 主要承担角色 |
|---|---:|---:|---:|---:|---|
| `gemini-4-neon-high` | 361,301 → 421,420 | 1,956,106 → 787,319 | 104,794 → 102,162 | 36 → 20 (-44.4%) | L 规划 + M/L 独立评审 |
| `gemini-4-neon-medium` | 0 → 195,822 | 0 → 432,076 | 0 → 30,369 | 0 → 13 | M 规划 + S 评审 |
| `gemini-4-neon-low` | 0 → 155,489 | 0 → 266,723 | 0 → 9,145 | 0 → 12 | CLI 顶层编排外壳（每题 3 calls） |
| `gemini-helium-high` | 0 → 409,520 | 0 → 1,686,054 | 0 → 83,837 | 0 → 36 | M/L 锁模实施 + S 规划 |
| `gemini-helium-medium` | 0 → 46,709 | 0 → 77,924 | 0 → 3,912 | 0 → 3 | S 锁模实施 |
| `gemini-helium-low` | 0 → 101,014 | 0 → 218,034 | 0 → 5,317 | 0 → 7 | L 并行 Scout |

### 4. 为什么降了模型档位，总成本反而更贵？（三大实测根因）

1. **对比基线是“无评审单会话裸奔”**：
   - `baseline:neon-high` 仅 1 个会话一次性直出（4 题合计 `36 calls`），且在 `ledgerflow` 中等规模靶场上一次即全过；
   - `pdd:balanced` 刚性执行「独立规划 → 锁模实施 → 本地门禁 → 独立双轴评审 → 必要时返工」，总调用次数膨胀至 `91 calls`（`+152.8%`）。
2. **多会话冷启动税（`cold_start_in`）吃掉了降档红利**：
   - 虽然 `pdd` 成功将 **50.5%** 的调用（46/91 calls）下沉到低价 Helium 家族、将 `neon-high` 调用量压减 `-44.4%`，但每拆出一个独立角色会话就要重交一次系统前缀冷启动费：
   - 4 题累计 `eff_in`：`556,912 → 1,676,787`（**3.01×**）；
   - 4 题累计 `cold_start_in`：`133,299 → 861,047`（**6.46×**），占 `pdd` 总 `eff_in` 的 **51.3%**！
   - 其中仅 CLI 顶层外壳（`gemini-4-neon-low` 唤起 `run_workflow`）在 4 题中就产生了 `155.5k` 新输入（冷启动约 `134k`）。
3. **重任务（`M-02` / `L-01`）的 `neon-high` 消耗未压住**：
   - `L-01` 单题中，`pdd` 的 `neon-high` 消耗（新输入 `273.6k`、输出 `66.6k`、冷启动 `180.7k`）已超过基线整题（新输入 `116.0k`、输出 `46.5k`、冷启动 `33.6k`）；
   - `M-02` 因进入 R2 修复并触发 1 次冷重启（31 calls），把整体成本推高至基线的 `2.18×`。

---

## 五、维度三：「快」——阶段耗时与缓存健康度

### 1. 正向 4 题阶段耗时拆解（`pdd:balanced`）

| 用例 | 端到端总耗时 | Phase 1（规划） | Phase 2-3（实施） | Phase 4（双轴评审） | 基线耗时 | 耗时变化 |
|---|---:|---:|---:|---:|---:|---:|
| `S-01-tier-s-bugfix` | 120.3s | 52.3s (43%) | 19.7s (16%) | 29.1s (24%) | 103.8s | +15.9% |
| `M-01-tier-m-light` | 200.9s | 80.5s (40%) | 42.0s (21%) | 55.7s (28%) | 142.2s | +41.3% |
| `M-02-tier-m-heavy` | 504.2s | 97.6s (19%) | 179.3s (36%) | 273.7s (54%) | 234.0s | +115.5% |
| `L-01-tier-l-arch` | 624.8s | 343.3s (55%) | 110.7s (18%) | 239.2s (38%) | 314.0s | +99.0% |
| **4 题累计** | **1,450.1s** | **573.6s** | **351.7s** | **597.7s** | **794.0s** | **+82.6%** |

> 注：`L-01` 与 `M-02` 中因并行 Scout / 并行门禁与评审重叠，各 Phase 累计值可能略大于墙钟端到端总耗时。

### 2. 缓存与稳定性健康指标
- **前缀对齐率（Prefix Alignment）**：`baseline` `99.0%`，`pdd:balanced` **`97.7%`**（全部 6 个用例均稳定在 `95.0%–98.9%`），表明会话内部静态前缀构造稳定，未出现异常缓存失效。
- **Prompt Cache 命中率**：`baseline` `84.2%`；`pdd:balanced` `70.5%`（受多子会话首轮冷启动拉低；长会话表现优异，如 `L-01` Work Agent 达 `85.0%`、`X-01` Work Agent 达 `91.3%`、`X-01` Reviewer 达 `88.0%`）。
- **冷重启控制（Reboots）**：6 个 `pdd` 用例中仅 `M-02` 触发 1 次重启，其余 5 题均为 `0` 次。

---

## 六、首轮真实试跑发现并修复的 3 处基础设施问题

本次真实试跑（`smoke` → `core`）成功验证并闭环修复了模拟单测无法覆盖的 3 类真实环境问题：
1. **无头 `agy 1.6.3` CLI 参数顺序与权限拦截**（`benchmarks/engine/runner.py`）：将 `-p <prompt>` 调整至参数末尾并添加 `--dangerously-skip-permissions`，解决 Go flag 解析报错及无头模式自动拒绝 `RunWorkflow`/`mcp` 权限问题。
2. **CLI 轨迹目录自动发现**（`benchmarks/engine/transcript_analyzer.py`）：桌面端环境会注入 `AGY_APP_DATA_DIR=~/.gemini/antigravity`，导致遗漏 `agy` CLI 落盘的 `~/.gemini/antigravity-cli/brain/`；修复 `resolve_brain_dirs()` 后实现 10/10 组 100% `transcript` 精确归因。
3. **`X-01` / `X-02` 预置续跑现场缺字段**（`benchmarks/cases/X-0{1,2}/case.json` 与 `preset_handoff/.../state.json`）：补齐 `workflow_args.task_id` 与标准 `artifacts` / `sessions` 字段，打通 `skip_impl=True` 与 `skip_plan=True + p2_fix_all=True` 真实续跑。

---

## 七、面向下一版本的优化优先级建议

| 优先级 | 优化方向 | 问题依据（v2.1.6 实测） | 建议验证指标 |
|---|---|---|---|
| **P0** | **压降多会话冷启动税（`cold_start_in`）** | `cold_start_in` 达 `861k`（占 `eff_in` 的 51.3%），直接抵消了 50.5% Helium 降档红利 | 同套件 `pdd:balanced` `cold_start_in` 下降 `>= 25%` |
| **P0** | **拉齐 `X-01` 评审 P1 召回率至 100%** | `X-01` `P0 Recall = 100%`，但 `P1 Recall = 50%`（漏检 `DEF-P1-01` 裸 `except:` + 密钥脱敏） | `X-01` 质量门禁 `PASS`（`P0=100%`, `P1=100%`, 隐藏测试 `4/4`） |
| **P1** | **收敛 `L-01` Phase 1 规划与 `neon-high` 双并行开销** | `L-01` Phase 1 独占 `343s`（55%），且 `neon-high` 消耗反超基线整题 | `L-01` 端到端耗时压至 `< 450s`，Eq Tokens 下降 `>= 25%` |
| **P1** | **补测 `pdd:economy` 档与 `skip_plan=True` 成本对比** | 当前仅跑了 `pdd:balanced`，尚未量化 `economy` 档在保持 100% 质量门禁下的真实省额幅度 | 在 `core` 套件运行 `pdd:economy` 并与 `v2.1.6.json` 对比 |
| **P2** | **在更复杂外部真实仓补跑外仓插拔基准** | `ledgerflow` 规模下基线直出即可 4/4 通过，难以体现 `pdd` 在高失败率大仓上的防返工总成本优势 | 使用 `--repo-path / --base-commit` 在真实业务仓做 A/B 对比 |
