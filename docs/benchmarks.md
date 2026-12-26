# 基准测试与效果量化

> 返回 [README](../README.md) · 查看 [基准测试框架手册](../benchmarks/README.md) · 查看 [架构与模型路由](architecture.md)

`AGY PDD` 内置零外部依赖的双轨基准测试体系（详见 [benchmarks/README.md](../benchmarks/README.md)）：
- **轨道 A（固定多模块靶场 + 高辨别度探针 + 外仓重放）**：基于隔离的 Python 零依赖靶场 `ledgerflow`，覆盖 `S-01` / `M-01` / `M-02` / `L-01` 正向开发、`X-01` / `X-02` 专项机制，以及新增的 **3 题高辨别度质量探针**（`D-01` 零静态 AST 命中纯语义盲审、`D-02` 干净 `HEAD` 模糊根因排查、`D-03` 73 文件大仓多租户+预占架构迁移）共 **9 题公开场景**；并支持在 `.gitignore` 隔离的 `benchmarks/local_cases/` 下以多语言 `patch_and_command` 方式重放本地 Java(JDK 8/17)/Go/Python 真实仓库历史提交。
- **轨道 B（离线轨迹分析）**：直接解析本机 Antigravity Desktop / CLI 的 `transcript.jsonl` 与 `.handoff/state.json`，量化分模型消耗、Prompt Cache 命中率、前缀对齐率及多权重敏感性折算额度。

---

## 各档位最新基线实测对比

各档位最新脱敏基线快照存放于 [benchmarks/baselines/](../benchmarks/baselines/)（[无评审基线](../benchmarks/baselines/v2.1.6.md) / [balanced](../benchmarks/baselines/v2.2.2-balanced.md) / [economy](../benchmarks/baselines/v2.2.1-economy.md) / [lean](../benchmarks/baselines/v2.2.1-lean.md)），全部 100% 命中真实 `transcript.jsonl` 精确归因：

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

# 跑高辨别度质量探针集（D-01/D-02/D-03）与本地真实外仓集（local-real）
python3 scripts/benchmark.py run --suite discriminative --arms pdd:lean,pdd:balanced,pdd:quality --workers 3
python3 scripts/benchmark.py validate-cases --cases-dir benchmarks/local_cases --suite local-real --verify-target
python3 scripts/benchmark.py run --cases-dir benchmarks/local_cases --suite local-real --arms pdd:lean,pdd:balanced,pdd:quality --workers 3

# 离线分析本机近期 Antigravity 历史会话（0 Token，只读脱敏）
python3 scripts/benchmark.py analyze --local --recent 10
```
