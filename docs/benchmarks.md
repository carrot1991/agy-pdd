# 基准测试与效果量化

> 返回 [README](../README.md) · 查看 [基准测试框架手册](../benchmarks/README.md) · 查看 [架构与模型路由](architecture.md)

`AGY PDD` 内置零外部依赖的双轨基准测试体系（详见 [benchmarks/README.md](../benchmarks/README.md)）：
- **轨道 A（固定多模块靶场 + 高辨别度探针 + 外仓重放）**：基于隔离的 Python 零依赖靶场 `ledgerflow`，覆盖 `S-01` / `M-01` / `M-02` / `L-01` 正向开发、`X-01` / `X-02` 专项机制，以及新增的 **3 题高辨别度质量探针**（`D-01` 零静态 AST 命中纯语义盲审、`D-02` 干净 `HEAD` 模糊根因排查、`D-03` 73 文件大仓多租户+预占架构迁移）共 **9 题公开场景**；并支持在 `.gitignore` 隔离的 `benchmarks/local_cases/` 下以多语言 `patch_and_command` 方式重放本地 Java(JDK 8/17)/Go/Python 真实仓库历史提交。
- **轨道 B（离线轨迹分析）**：直接解析本机 Antigravity Desktop / CLI 的 `transcript.jsonl` 与 `.handoff/state.json`，量化分模型消耗、Prompt Cache 命中率、前缀对齐率及多权重敏感性折算额度。

---

## 高辨别度质量探针集（`discriminative` · 权威对比基线）

为避免小仓天花板效应并真实检验各档位在**零静态命中纯语义盲审（`D-01`）**、**模糊根因排查（`D-02`）**与**73 文件 / ~93KB 生产补丁跨包架构迁移（`D-03`）**上的质量与消耗表现，官方新增了含 `baseline:neon-medium` 在内的 5 臂基线快照（[v2.2.2-discriminative.md](../benchmarks/baselines/v2.2.2-discriminative.md) / [JSON](../benchmarks/baselines/v2.2.2-discriminative.json)），全部 **13/13 PASS**、`0 reboots`、`100%` 命中真实 `transcript.jsonl` 精确归因：

| 场景 | Tier | `baseline:neon-high` | `baseline:neon-medium` | **`balanced`**（默认均衡） | **`economy`**（省额平衡） | **`lean`**（极省主力） | 较 `neon-high` (`bal` / `eco` / `lean`) | 较 `neon-medium` (`bal` / `eco` / `lean`) |
|---|---|---:|---:|---:|---:|---:|---|---|
| `D-01-semantic-defect-blind-review` | M | — | — | **PASS · 568.0k** (`204.6s`) | **PASS · 441.7k** (`199.5s`) | **PASS · 238.5k** (`161.3s`) | `eco -22.2%` / `lean -58.0%` *(较 bal)* | LLM 召回均 `100%` · BP `80%–100%` |
| `D-02-ambiguous-rootcause-disguised-risk` | M | PASS · 650.9k (`154.0s`) | PASS · 488.5k (`99.6s`) | **PASS · 298.8k** (`123.8s`) | **PASS · 353.9k** (`111.0s`) | **PASS · 164.4k** (`72.1s`) | **`-54.1%`** / **`-45.6%`** / **`-74.7%`** | **`-38.8%`** / **`-27.6%`** / **`-66.3%`** |
| `D-03-large-repo-contract-migration` | L | PASS · 2,384.4k (`578.3s`) | PASS · 1,982.8k (`494.6s`) | **PASS · 2,223.4k** (`569.3s`) | **PASS · 1,719.1k** (`472.3s`) | **PASS · 1,611.7k** (`512.5s`) | **`-6.8%`** / **`-27.9%`** / **`-32.4%`** | `+12.1%` / **`-13.3%`** / **`-18.7%`** |
| **正向 2 题合计（`D-02 + D-03`）** | — | **2/2 · 3,035.3k** (`732s`) | **2/2 · 2,471.2k** (`594s`) | **2/2 · 2,522.2k** (`693s`) | **2/2 · 2,073.0k** (`583s`) | **2/2 · 1,776.2k** (`585s`) | **`-16.9%`** / **`-31.7%`** / **`-41.5%`** | `+2.1%` / **`-16.1%`** / **`-28.1%`** |
| **全量 3 题合计（`D-01..D-03`）** | — | — | — | **3/3 · 3,090.2k** (`898s` · `0 rbt`) | **3/3 · 2,514.6k** (`783s` · `0 rbt`) | **3/3 · 2,014.7k** (`746s` · `0 rbt`) | **`eco -18.6%`** / **`lean -34.8%`** *(较 bal)* | 耗时 `eco -12.8%` / `lean -16.9%` |

### 高辨别度探针集关键结论与 3 组权重敏感性校验

- **真实触发全链路高阶机制**：`D-03` 73 文件大仓（>60 文件阈值，改动 25–33 文件 / ~87–98KB 生产补丁）完整触发并行 `Helium Low` Scout、`dual-session-parallel` 双独立并行评审、`lean` 高危大补丁 `Neon High` 熔断升级以及 `balanced` R1→R2 缺陷拦截修复闭环；`D-01` 在 0 条 StaticAST 命中条件下，三档 LLM 均实现 **100% 独立 P0/P1 阻断召回**（阻断 Precision `80%–100%`，误报 `0–1` 条）。
- **三档单调成本梯度且 3 组权重方向 100% 一致**：
  - 全量 3 题：`balanced` (`3,090.2k`) → `economy` (`2,514.6k`, **`-18.6%`**；三组权重 `-18.6% / -21.2% / -19.1%`) → `lean` (`2,014.7k`, **`-34.8%`**；三组权重 `-34.8% / -29.3% / -38.5%`)；
  - 对比无评审顶配基线 `baseline:neon-high`（`D-02 + D-03`）：`balanced` **`-16.9%`**（`-16.9% / -14.9% / -24.1%`）、`economy` **`-31.7%`**（`-31.7% / -32.7% / -38.1%`）、`lean` **`-41.5%`**（`-41.5% / -36.7% / -48.6%`），三档方向 **100% 一致**；
  - 对比无评审中配基线 `baseline:neon-medium`（`D-02 + D-03`）：`economy` **`-16.1%`**（`-16.1% / -21.7% / -22.3%`）且总耗时更快、`lean` **`-28.1%`**（`-28.1% / -26.3% / -35.5%`）且总耗时更快；`balanced` 在携带并行 Scout + 双并行评审 + R2 返工下仅 `+2.1%`（在 `conservative_cache` `-1.0%` 与 `high_output_premium` `-4.6%` 下反而更省）。

---

## 核心回归集（`core` · 6 题基线实测对比）

核心 6 题脱敏基线快照存放于 [benchmarks/baselines/](../benchmarks/baselines/)（[无评审基线](../benchmarks/baselines/v2.1.6.md) / [balanced](../benchmarks/baselines/v2.2.2-balanced.md) / [economy](../benchmarks/baselines/v2.2.1-economy.md) / [lean](../benchmarks/baselines/v2.2.1-lean.md)），全部 100% 命中真实 `transcript.jsonl` 精确归因：

| 场景 | Tier | `baseline:neon-high`（无评审基线） | **`balanced`**（默认均衡档） | **`economy`**（省额平衡档） | **`lean`**（极省主力档） | `balanced` 较基线 | `economy` 较基线 | `lean` 较基线 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `S-01-tier-s-bugfix` | S | PASS · 457.4k (`103.8s`) | **PASS · 186.5k** (`74.1s`) | **PASS · 137.9k** (`76.4s`) | **PASS · 65.9k** (`35.8s`) | **`-59.2%`** | **`-69.9%`** | **`-85.6%`** |
| `M-01-tier-m-light` | M | PASS · 565.0k (`142.2s`) | **PASS · 273.7k** (`117.0s`) | **PASS · 287.1k** (`106.2s`) | **PASS · 116.0k** (`61.5s`) | **`-51.6%`** | **`-49.2%`** | **`-79.5%`** |
| `M-02-tier-m-heavy` | M | PASS · 969.9k (`234.0s`) | **PASS · 579.8k** (`228.0s`) | **PASS · 629.6k** (`200.3s`) | **PASS · 412.4k** (`144.9s`) | **`-40.2%`** | **`-35.1%`** | **`-57.5%`** |
| `L-01-tier-l-arch` | L | PASS · 1,250.3k (`314.0s`) | **PASS · 1,162.1k** (`366.2s`) | **PASS · 986.5k** (`320.5s`) | **PASS · 726.6k** (`255.4s`) | **`-7.1%`** | **`-21.1%`** | **`-41.9%`** |
| **正向 4 题合计** | — | **4/4 · 3,242.6k** (`794s`) | **4/4 · 2,202.2k** (`785s`) | **4/4 · 2,041.2k** (`703s`) | **4/4 · 1,320.8k** (`498s`) | **`-32.1%`** | **`-37.1%`** | **`-59.3%`** |
| `X-01-review-r2-defect` | X（专项） | — | **PASS · 347.2k** (`131.7s`) | **PASS · 358.4k** (`124.3s`) | **PASS · 280.1k** (`99.7s`) | — | `+3.2%` *(较 bal)* | **`-19.3%`** *(较 bal)* |
| `X-02-skip-plan-p2-fix` | X（专项） | — | **PASS · 99.0k** (`36.7s`) | **PASS · 77.5k** (`38.4s`) | **PASS · 43.9k** (`28.8s`) | — | **`-21.7%`** *(较 bal)* | **`-55.6%`** *(较 bal)* |
| **全量 6 题合计** | — | — | **6/6 · 2,648.4k** (`954s` · `0 reboots`) | **6/6 · 2,477.1k** (`866s` · `0 reboots`) | **6/6 · 1,644.9k** (`626s` · `0 reboots`) | — | **`-6.5%`** *(较 bal)* | **`-37.9%`** *(较 bal)* |

### 关键结论与 3 组权重敏感性校验

- **`balanced` slim 判定说明**：按 [`skills/agy-pdd/SKILL.md`](../skills/agy-pdd/SKILL.md) 默认主 Agent 判定清单，基准靶场 `ledgerflow` 全量 6 题均为纯本地代码闭环（零外部 MCP / 联网 / 浏览器依赖），主 Agent 默认显式启用 `use_slim_agents=true`（CLI 外壳 `pdd-lean-launcher` + `helium-low`）。
- **质量与敏感性一致性**：三档全量 **18/18（`6/6` + `6/6` + `6/6`）PASS**、`X-01` P0/P1 召回率 **`100%`** 且 **`0 reboots`**；正向 4 题较无评审基线在 3 组权重配置（[`benchmarks/pricing.json`](../benchmarks/pricing.json)）下方向 **100% 一致**：
  - **`balanced`**：较无评审基线降耗 **`-32.1%`**（`standard` `-32.1%` / `conservative_cache` `-26.3%` / `high_output_premium` `-37.9%`），**4 题单题成本全部低于无评审基线**（其中 `L-01` 在 R1 拦截并修复 1 项真实 P0 后仍降耗 `-7.1%`），端到端总耗时更快 **`-1.1%`**（`794s → 785s`）；
  - **`economy`**：较无评审基线降耗 **`-37.1%`**（`standard` `-37.1%` / `conservative_cache` `-35.7%` / `high_output_premium` `-41.1%`），端到端提速 **`-11.4%`**（`794s → 703s`），全量 6 题较 `balanced` 降耗 **`-6.5%`**、提速 **`-9.2%`**；
  - **`lean`**：较无评审基线降耗 **`-59.3%`**（`standard` `-59.3%` / `conservative_cache` `-48.7%` / `high_output_premium` `-66.6%`），端到端提速 **`-37.3%`**（`794s → 498s`），全量 6 题较 `balanced` 降耗 **`-37.9%`**、提速 **`-34.3%`**。

---

## 本地复现与离线分析

```bash
# 查看全部基准场景与套件
python3 scripts/benchmark.py list

# 按 4 并发加速执行全量回归测试（支持 --workers / -j，建议 3–4）
python3 scripts/benchmark.py run --suite core --arms pdd:lean --workers 4
python3 scripts/benchmark.py run --suite core --arms pdd:economy --workers 4
python3 scripts/benchmark.py run --suite core --arms pdd:balanced:override=use_slim_agents=true --pdd-wrapper-model helium-low --workers 4

# 跨档位对比最新脱敏基线快照
python3 scripts/benchmark.py compare --before benchmarks/baselines/v2.2.2-balanced.json --after benchmarks/baselines/v2.2.1-economy.json --before-arm pdd:balanced:override=use_slim_agents=true --after-arm pdd:economy
python3 scripts/benchmark.py compare --before benchmarks/baselines/v2.2.2-balanced.json --after benchmarks/baselines/v2.2.1-lean.json --before-arm pdd:balanced:override=use_slim_agents=true --after-arm pdd:lean

# 跑高辨别度质量探针集（D-01/D-02/D-03，5 臂 3 并发）与本地真实外仓集（local-real）
python3 scripts/benchmark.py run --suite discriminative \
  --arms "baseline:neon-high,baseline:neon-medium,pdd:lean,pdd:economy,pdd:balanced:override=use_slim_agents=true;wrapper_model=helium-low" \
  --repeats 1 --workers 3
python3 scripts/benchmark.py compare --before benchmarks/baselines/v2.2.2-discriminative.json --after benchmarks/baselines/v2.2.2-discriminative.json \
  --before-arm baseline:neon-medium --after-arm pdd:economy
python3 scripts/benchmark.py validate-cases --cases-dir benchmarks/local_cases --suite local-real --verify-target
python3 scripts/benchmark.py run --cases-dir benchmarks/local_cases --suite local-real --arms baseline:neon-high,baseline:neon-medium,pdd:lean,pdd:economy,pdd:balanced:override=use_slim_agents=true;wrapper_model=helium-low --workers 3

# 离线分析本机近期 Antigravity 历史会话（0 Token，只读脱敏，排除基准跑批）
python3 scripts/benchmark.py analyze --local --recent 20 --exclude-benchmarks
```
