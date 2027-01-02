# 基准测试与效果量化

> 返回 [README](../README.md) · 查看 [基准测试框架手册](../benchmarks/README.md) · 查看 [架构与模型路由](architecture.md)

`AGY PDD` 内置零外部依赖的双轨基准测试体系（详见 [benchmarks/README.md](../benchmarks/README.md)）：
- **轨道 A（固定多模块靶场 + 高辨别度探针 + 外仓重放）**：基于隔离的 Python 零依赖靶场 `ledgerflow`，覆盖 `S-01` / `M-01` / `M-02` / `L-01` 正向开发、`X-01` / `X-02` 专项机制，以及新增的 **3 题高辨别度质量探针**（`D-01` 零静态 AST 命中纯语义盲审、`D-02` 干净 `HEAD` 模糊根因排查、`D-03` 73 文件大仓多租户+预占架构迁移）共 **9 题公开场景**；并支持在 `.gitignore` 隔离的 `benchmarks/local_cases/` 下以多语言 `patch_and_command` 方式重放本地 Java(JDK 8/17)/Go/Python 真实仓库历史提交。
- **轨道 B（离线轨迹分析）**：直接解析本机 Antigravity Desktop / CLI 的 `transcript.jsonl` 与 `.handoff/state.json`，量化分模型消耗、Prompt Cache 命中率、前缀对齐率及多权重敏感性折算额度。

---

## 高辨别度质量探针集（`discriminative` · 权威对比基线）

为避免小仓天花板效应并真实检验各档位在**零静态命中纯语义盲审（`D-01`）**、**模糊根因排查（`D-02`）**与**73 文件 / ~93KB 生产补丁跨包架构迁移（`D-03`）**上的质量与消耗表现，官方以无评审双基线及 `economy` 快照（[v2.2.2-discriminative.md](../benchmarks/baselines/v2.2.2-discriminative.md) / [JSON](../benchmarks/baselines/v2.2.2-discriminative.json)）为对照，并于 `v2.3.2` 刷新了 `balanced` 与 `lean` 最新实测快照（[v2.3.2-discriminative.md](../benchmarks/baselines/v2.3.2-discriminative.md) / [JSON](../benchmarks/baselines/v2.3.2-discriminative.json)），全部 **13/13 PASS**、`0 reboots`、`0` 次缓存击穿、`100%` 命中真实 `transcript.jsonl` 精确归因：

| 场景 | Tier | `baseline:neon-high` | `baseline:neon-medium` | **`balanced`**（默认均衡 · `v2.3.2`） | **`economy`**（省额平衡 · 基线） | **`lean`**（极省主力 · `v2.3.2`） | 较 `neon-high` (`bal` / `eco` / `lean`) | 较 `neon-medium` (`bal` / `eco` / `lean`) |
|---|---|---:|---:|---:|---:|---:|---|---|
| `D-01-semantic-defect-blind-review` | M | — | — | **PASS · 621.2k** (`204.3s`) | **PASS · 441.7k** (`199.5s`) | **PASS · 294.8k** (`136.3s`) | `eco -28.9%` / `lean -52.5%` *(较 bal)* | LLM 召回均 `100%` · BP `83.3%–100%` |
| `D-02-ambiguous-rootcause-disguised-risk` | M | PASS · 650.9k (`154.0s`) | PASS · 488.5k (`99.6s`) | **PASS · 360.1k** (`143.5s`) | **PASS · 353.9k** (`111.0s`) | **PASS · 174.5k** (`62.6s`) | **`-44.7%`** / **`-45.6%`** / **`-73.2%`** | **`-26.3%`** / **`-27.6%`** / **`-64.3%`** |
| `D-03-large-repo-contract-migration` | L | PASS · 2,384.4k (`578.3s`) | PASS · 1,982.8k (`494.6s`) | **PASS · 2,148.9k** (`480.9s`) | **PASS · 1,719.1k** (`472.3s`) | **PASS · 1,524.5k** (`381.7s`) | **`-9.9%`** / **`-27.9%`** / **`-36.1%`** | `+8.4%` / **`-13.3%`** / **`-23.1%`** |
| **正向 2 题合计（`D-02 + D-03`）** | — | **2/2 · 3,035.3k** (`732s`) | **2/2 · 2,471.2k** (`594s`) | **2/2 · 2,509.0k** (`624s`) | **2/2 · 2,073.0k** (`583s`) | **2/2 · 1,699.1k** (`444s`) | **`-17.3%`** / **`-31.7%`** / **`-44.0%`** | `+1.5%` / **`-16.1%`** / **`-31.2%`** |
| **全量 3 题合计（`D-01..D-03`）** | — | — | — | **3/3 · 3,130.1k** (`829s` · `0 rbt`) | **3/3 · 2,514.6k** (`783s` · `0 rbt`) | **3/3 · 1,993.8k** (`581s` · `0 rbt`) | **`eco -19.7%`** / **`lean -36.3%`** *(较 bal)* | 耗时 `eco -5.5%` / `lean -29.9%` |

### 高辨别度探针集关键结论与 3 组权重敏感性校验

- **真实触发全链路高阶机制与显著提速**：`D-03` 73 文件大仓（>60 文件阈值，改动 25+ 文件 / ~93KB 生产补丁）完整触发并行 `Helium Low` Scout、`dual-session-parallel` 双独立并行评审、`lean` 高危大补丁 `Neon High` 熔断升级以及 `balanced` 局部 P2 热缓存自动修复清零闭环；`v2.3.2` 下 `D-03` 端到端耗时大幅缩短（`balanced` `569.3s → 480.9s` **`-15.5%`**、`lean` `512.5s → 381.7s` **`-25.5%`**）；`D-02` 在 Tier M 同模型同会话两阶段 Plan-Then-Act 与 Schema 锁模保护下，`balanced` 缓存命中率由 `51.9%` 跃升至 **`80.7%`**（`+28.8pp`）；`D-01` 在 0 条 StaticAST 命中条件下，三档 LLM 均实现 **100% 独立 P0/P1 阻断召回**（阻断 Precision `83.3%–100%`）。
- **三档单调成本梯度且 3 组权重方向 100% 一致**：
  - 全量 3 题：`balanced` (`3,130.1k`, `829s`) → `economy` (`2,514.6k`, **`-19.7%`**；三组权重 `-19.7% / -21.0% / -20.4%`) → `lean` (`1,993.8k`, **`-36.3%`**；三组权重 `-36.3% / -32.8% / -40.2%`，总耗时 **`-29.9%`**)；
  - 对比无评审顶配基线 `baseline:neon-high`（`D-02 + D-03`）：`balanced` **`-17.3%`**（`-17.3% / -16.0% / -24.9%`，提速 **`-14.7%`**）、`economy` **`-31.7%`**（`-31.7% / -32.7% / -38.1%`，提速 **`-20.4%`**）、`lean` **`-44.0%`**（`-44.0% / -41.8% / -51.1%`，提速 **`-39.3%`**），三档方向 **100% 一致**；
  - 对比无评审中配基线 `baseline:neon-medium`（`D-02 + D-03`）：`economy` **`-16.1%`**（`-16.1% / -21.7% / -22.3%`）且总耗时更快、`lean` **`-31.2%`**（`-31.2% / -32.2% / -38.5%`，提速 **`-25.2%`**）；`balanced` 在携带并行 Scout + 双并行评审 + 热缓存 P2 清零下仅 `+1.5%`（在 `conservative_cache` **`-2.2%`** 与 `high_output_premium` **`-5.7%`** 下反而更省）。

---

## 核心回归集（`core` · 6 题基线实测对比）

核心 6 题脱敏基线快照存放于 [benchmarks/baselines/](../benchmarks/baselines/)（[无评审基线 v2.1.6](../benchmarks/baselines/v2.1.6.md) / [balanced v2.3.2](../benchmarks/baselines/v2.3.2-balanced.md) / [economy v2.2.1](../benchmarks/baselines/v2.2.1-economy.md) / [lean v2.3.2](../benchmarks/baselines/v2.3.2-lean.md)），全部 100% 命中真实 `transcript.jsonl` 精确归因：

| 场景 | Tier | `baseline:neon-high`（无评审基线） | **`balanced`**（默认均衡 · `v2.3.2`） | **`economy`**（省额平衡 · 基线） | **`lean`**（极省主力 · `v2.3.2`） | `balanced` 较基线 | `economy` 较基线 | `lean` 较基线 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `S-01-tier-s-bugfix` | S | PASS · 457.4k (`103.8s`) | **PASS · 195.2k** (`67.2s`) | **PASS · 137.9k** (`76.4s`) | **PASS · 57.5k** (`24.0s`) | **`-57.3%`** | **`-69.9%`** | **`-87.4%`** |
| `M-01-tier-m-light` | M | PASS · 565.0k (`142.2s`) | **PASS · 365.8k** (`130.2s`*) | **PASS · 287.1k** (`106.2s`) | **PASS · 113.6k** (`48.9s`) | **`-35.3%`** | **`-49.2%`** | **`-79.9%`** |
| `M-02-tier-m-heavy` | M | PASS · 969.9k (`234.0s`) | **PASS · 744.6k** (`235.1s`*) | **PASS · 629.6k** (`200.3s`) | **PASS · 311.7k** (`124.5s`) | **`-23.2%`** | **`-35.1%`** | **`-67.9%`** |
| `L-01-tier-l-arch` | L | PASS · 1,250.3k (`314.0s`) | **PASS · 1,223.3k** (`339.8s`*) | **PASS · 986.5k** (`320.5s`) | **PASS · 552.3k** (`178.9s`) | **`-2.2%`** | **`-21.1%`** | **`-55.8%`** |
| **正向 4 题合计** | — | **4/4 · 3,242.6k** (`794s`) | **4/4 · 2,528.9k** (`772s`*) | **4/4 · 2,041.2k** (`703s`) | **4/4 · 1,035.1k** (`376s`) | **`-22.0%`** | **`-37.1%`** | **`-68.1%`** |
| `X-01-review-r2-defect` | X（专项） | — | **PASS · 511.7k** (`191.2s`*) | **PASS · 358.4k** (`124.3s`) | **PASS · 279.1k** (`90.6s`) | — | **`-30.0%`** *(较 bal)* | **`-45.5%`** *(较 bal)* |
| `X-02-skip-plan-p2-fix` | X（专项） | — | **PASS · 102.6k** (`37.2s`) | **PASS · 77.5k** (`38.4s`) | **PASS · 41.3k** (`19.4s`) | — | **`-24.4%`** *(较 bal)* | **`-59.7%`** *(较 bal)* |
| **全量 6 题合计** | — | — | **6/6 · 3,143.2k** (`1,001s` · `0 rbt`) | **6/6 · 2,477.1k** (`866s` · `0 rbt`) | **6/6 · 1,355.5k** (`486s` · `0 rbt`) | — | **`-21.2%`** *(较 bal)* | **`-56.9%`** *(较 bal)* |

*\*注：`v2.3.2` 起 `balanced` 默认启用局部小批量 P2 热缓存自动修复闭环（`auto_fix_p2_max_items=4` + `auto_fix_p2_localized_only=True`），上表标 `*` 的 `M-01`、`M-02`、`L-01`、`X-01` 均在当前运行内**额外完成了热缓存 P2 修复、Schema 锁定增量复审与 0-P2 自动提交**（旧版 `v2.2.2` 则暂停于 `AWAITING_P2_DECISION` 未修复 P2）；即便多交付一轮热修清零，正向 4 题总耗时仍快于旧版（`785s → 772s`）且 4 题单题成本依然全部低于无评审基线，`M-01` / `M-02` 缓存命中率由 `58.6%` / `67.2%` 跃升至 **`80.2%` / `84.5%`**。*

### 关键结论与 3 组权重敏感性校验

- **`balanced` slim 判定说明**：按 [`skills/agy-pdd/SKILL.md`](../skills/agy-pdd/SKILL.md) 默认主 Agent 判定清单，基准靶场 `ledgerflow` 全量 6 题均为纯本地代码闭环（零外部 MCP / 联网 / 浏览器依赖），主 Agent 默认显式启用 `use_slim_agents=true`（CLI 外壳 `pdd-lean-launcher` + `helium-low`）。
- **质量与敏感性一致性**：三档全量 **18/18（`6/6` + `6/6` + `6/6`）PASS**、`X-01` P0/P1 召回率 **`100%`** 且 **`0 reboots` / `0` 次缓存击穿**；正向 4 题较无评审基线在 3 组权重配置（[`benchmarks/pricing.json`](../benchmarks/pricing.json)）下方向 **100% 一致**：
  - **`balanced`（`v2.3.2`）**：含局部 P2 自动清零与自动提交在内，较无评审基线仍降耗 **`-22.0%`**（`standard` `-22.0%` / `conservative_cache` `-14.5%` / `high_output_premium` `-28.2%`），**4 题单题成本全部低于无评审基线**，端到端总耗时更快 **`-2.7%`**（`794s → 772s`）；
  - **`economy`（基线）**：较无评审基线降耗 **`-37.1%`**（`standard` `-37.1%` / `conservative_cache` `-35.7%` / `high_output_premium` `-41.1%`），端到端提速 **`-11.4%`**（`794s → 703s`），全量 6 题较 `balanced` 降耗 **`-21.2%`**、提速 **`-13.4%`**；
  - **`lean`（`v2.3.2`）**：6 题在 Token 与耗时上全面刷新旧基线，较无评审基线降耗跃升至 **`-68.1%`**（`standard` `-68.1%` / `conservative_cache` `-61.1%` / `high_output_premium` `-73.7%`），端到端提速 **`-52.6%`**（`794s → 376s`），较 `v2.2.1-lean` 正向 4 题再降耗 `-21.6%`、提速 `-24.4%`，全量 6 题较 `balanced` 降耗 **`-56.9%`**、提速 **`-51.4%`**。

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
python3 scripts/benchmark.py compare --before benchmarks/baselines/v2.3.2-balanced.json --after benchmarks/baselines/v2.2.1-economy.json --before-arm pdd:balanced:override=use_slim_agents=true --after-arm pdd:economy
python3 scripts/benchmark.py compare --before benchmarks/baselines/v2.3.2-balanced.json --after benchmarks/baselines/v2.3.2-lean.json --before-arm pdd:balanced:override=use_slim_agents=true --after-arm pdd:lean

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
