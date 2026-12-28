<div align="center">
  <img src="assets/logo.png" width="84" height="84" alt="AGY PDD Logo" />
  <h1>AGY PDD（反重力拼多多）</h1>
  <p><strong>快、好、省的 Antigravity 全自动研发闭环插件</strong></p>
  <p><em>Cache-First · Tier-Routed (S/M/L) · 0-Token Quality Gate · Independent Dual-Axis Code Review</em></p>
  <!-- plugin-badges:start -->
  <p>
    <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/Release-v2.2.3-2563eb" height="20" alt="Release v2.2.3" /></a>
    <a href="plugin.json"><img src="https://img.shields.io/badge/Antigravity-Plugin%20v1-0f172a" height="20" alt="Antigravity Plugin v1" /></a>
    <a href="scripts/agy_pdd_workflow.py"><img src="https://img.shields.io/badge/Python-3.10%2B%20Zero%20Deps-3776ab" height="20" alt="Python 3.10+ Zero Deps" /></a>
    <a href="docs/benchmarks.md"><img src="https://img.shields.io/badge/Benchmark-Up%20to%20--59.3%25%20Tokens-16a34a" height="20" alt="Benchmark Up to -59.3% Tokens" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-475569" height="20" alt="MIT License" /></a>
  </p>
  <!-- plugin-badges:end -->
  <p>
    <a href="README.md">English</a> ·
    <strong>简体中文</strong> ·
    <a href="#为什么选择-agy-pdd">为什么选它</a> ·
    <a href="#实测效果">实测效果</a> ·
    <a href="#30-秒快速上手">快速上手</a> ·
    <a href="#工作流一览">工作流一览</a> ·
    <a href="#文档目录">文档目录</a> ·
    <a href="#最新动态">最新动态</a>
  </p>
</div>

> **一句话介绍**：专为 **Antigravity Desktop App / CLI** 打造的零外部依赖研发自动化插件。一句话丢给它，自动走完 **分级规划 → 锁模实施 → 0-Token 本地门禁 → 独立双轴 Code Review → 阻断修复 → 自动提交** 全链路——**带着完整独立代码评审，反而比裸跑顶配模型更省、更快、更稳。**

<p align="center">
  <img src="assets/demo-workflow.gif" alt="AGY PDD 全自动研发闭环对比演示：最高降耗 -59.3% Token、提速 -37.3%，并保持 100% 独立 P0/P1 缺陷召回" width="100%" />
</p>

---

## 为什么选择 AGY PDD？

用 AI 写代码时，大多数人都会遇到这四个痛点：

| 日常痛点 | 直接裸用 AI 编程 | 使用 **AGY PDD** 研发闭环 |
|---|---|---|
| **额度烧得飞快** | 改一行 Bug 也在烧顶配模型；上下文一长缓存失效重跑 | **省**：S/M/L 自动分级路由 + 前缀缓存最大化 + 实测水位熔断 + 极简子 Agent 冷启动降 `-86%~-96.6%` |
| **自审盲区 & 漏项** | 写完代码自己夸自己，规范不守、边界漏测、需求缺验收 | **好**：规范前置 + 0-Token 本地编译/单测/密钥/AST 门禁 + 独立上下文 **Standards + Spec 双轴评审** + P0/P1 阻断 |
| **等得太久** | 反复跑全量测试、大 Diff 撑爆上下文、多轮冷启动耗时 | **快**：0-Token Python Gatekeeper 汇总 + 生产优先分层 Diff + 单/双会话动态分流 + R2+ 已通过轴跳过 |
| **收尾繁琐易出错** | 误提交无关脏文件、临时文件残留、手写 Commit 费神 | **稳**：Git 基线隔离无关脏文件 + 敏感文件守卫 + 0-Token 复用提交信息 + P2 顺手修复与自动收尾 |

---

## 实测效果

所有基准均采用**隐藏测试 + 硬规范一票否决门禁**与 **100% 真实 `transcript.jsonl` 精确归因**，覆盖两套公开测试集（共 9 题，全部 **0 次上下文熔断**）：

### 1. 高辨别度质量探针集（`discriminative` · 含 73 文件大仓架构迁移与零静检盲审）

覆盖零 StaticAST 命中纯语义盲审（`D-01`）、无高危关键词模糊根因排查（`D-02`）及 73 文件 / ~93KB 生产补丁多租户+预占架构迁移（`D-03`），实测 **13/13 PASS**（[快照明细](benchmarks/baselines/v2.2.2-discriminative.md)）：

| 档位 / 对照 | 质量门禁 | 正向 2 题消耗（`D-02+D-03`） | 较 `neon-high` | 较 `neon-medium` | 全量 3 题消耗（`D-01..D-03`） | 全量 3 题耗时 |
|---|---:|---:|---:|---:|---:|---:|
| `baseline:neon-high` | 2/2 PASS | `3,035.3k` (`732s`) | 基准 | +22.8% | — | — |
| `baseline:neon-medium` | 2/2 PASS | `2,471.2k` (`594s`) | `-18.6%` | 基准 | — | — |
| **`balanced`**（默认） | **3/3 PASS** | **`2,522.2k`** (`693s`) | **`-16.9%`** | `+2.1%` *(高输出 `-4.6%`)* | **`3,090.2k`** | `898s` |
| **`economy`**（省额） | **3/3 PASS** | **`2,073.0k`** (`583s`) | **`-31.7%`** | **`-16.1%`** | **`2,514.6k`** (`-18.6%`) | `783s` (`-12.8%`) |
| **`lean`**（极省） | **3/3 PASS** | **`1,776.2k`** (`585s`) | **`-41.5%`** | **`-28.1%`** | **`2,014.7k`** (`-34.8%`) | `746s` (`-16.9%`) |

### 2. 核心回归集（`core` · 6 题 S/M/L/专项闭环）

三档全量 **18/18 PASS**、`X-01` 预埋 P0/P1 缺陷召回率 **100%**：

| 档位 / 对照 | 定位与适用场景 | 质量门禁 | 正向 4 题总消耗（较 `neon-high`） | 正向 4 题总耗时 | 全量 6 题总消耗 |
|---|---|---:|---:|---:|---:|
| `baseline:neon-high` | 无评审裸跑顶配对照基线 | 4/4 PASS | `3,242.6k` | `794s` | — |
| **`balanced`**（默认） | 日常主力开发，质量与成本兼得 | **6/6 PASS** | **`2,202.2k` (`-32.1%`)** | **`785s` (`-1.1%`)** | **`2,648.4k`** (`954s`) |
| **`economy`** | 常规迭代，优先节省高档模型额度 | **6/6 PASS** | **`2,041.2k` (`-37.1%`)** | **`703s` (`-11.4%`)** | **`2,477.1k`** (`866s`) |
| **`lean`** | 轻量修复/高频开发，极致性价比 | **6/6 PASS** | **`1,320.8k` (`-59.3%`)** | **`498s` (`-37.3%`)** | **`1,644.9k`** (`626s`) |

> 即使在 73 文件大仓架构迁移触发并行 Scout + 双独立并行评审 + R2 拦截返工的情况下，`balanced` 仍比无评审 `neon-high` 省 **`-16.9%`**，`economy` / `lean` 甚至比无评审 `neon-medium` 分别省 **`-16.1%`** / **`-28.1%`** 且端到端耗时更快，3 组计价权重敏感性方向 100% 一致。
>
> 👉 查看完整分题实测数据、3 组权重敏感性分析与本地复现命令：**[基准测试与效果量化](docs/benchmarks.md)** ｜ **[基准框架手册](benchmarks/README.md)**

---

## 30 秒快速上手

### 1. 环境要求与一键安装

- **环境要求**：Antigravity Desktop App / CLI、Python `3.10+`（**零第三方依赖**）、Git

**macOS / Linux 一键安装（推荐）：**
```bash
curl -fsSL https://raw.githubusercontent.com/carrot1991/agy-pdd/main/install.sh | sh
```

**Windows（PowerShell）一键安装：**
```powershell
irm https://raw.githubusercontent.com/carrot1991/agy-pdd/main/install.ps1 | iex
```

**从源码安装（开发者软链模式）：**
```bash
git clone https://github.com/carrot1991/agy-pdd.git
cd agy-pdd
./install.sh
```

**随时更新或卸载：**
```bash
python3 ~/.gemini/config/plugins/agy-pdd/scripts/install.py update
python3 ~/.gemini/config/plugins/agy-pdd/scripts/install.py uninstall
```

> 安装脚本会自动运行本地校验并将插件安装至 `~/.gemini/config/plugins/agy-pdd`（若检测到 `agy` CLI 会自动校验并启用）。安装完成后重启 Antigravity，在 `Customizations > Installed` 中确认 **AGY PDD（反重力拼多多）** 已启用即可。

### 2. 一句话开跑

```text
# 1. 从需求全自动闭环（自动判定 S/M/L 难度并路由模型）
/agy-pdd 为订单服务新增幂等性校验并补充单元测试

# 2. 已有 /plan 计划，裸输入自动跳过规划，直达实施 + 门禁 + 双轴评审
/agy-pdd

# 3. 显式指定档位快捷开跑（无需手打 profile=...）
/agy-pdd-lean 修复日期解析边界条件导致的空指针异常
/agy-pdd-economy 为账单导出补充 CSV 字段转义与单测
/agy-pdd-quality 重构审批状态机并保证多线程并发安全
```

也支持按阶段独立调用：`/plan-handoff`（规划） · `/impl-handoff`（实施） · `/review-handoff`（独立双轴评审）。

### 3. 四档策略怎么选？

| Profile | 快捷指令 | 特点 | 推荐场景 |
|---|---|---|---|
| `balanced`（默认） | `/agy-pdd` | 完整独立双轴评审 + 智能单/双会话分流 | 日常需求与绝大多数中大型功能开发 |
| `economy` | `/agy-pdd-economy` | 更激进降档与 0-Token 模板收尾，保留独立评审 | 额度敏感的常规迭代与多任务并行 |
| `lean` | `/agy-pdd-lean` | 单桶锁模 + `Plan-Then-Act` + 静态 AST 门禁直通（高危自动熔断） | Bugfix、小需求、高频日常修改 |
| `quality` | `/agy-pdd-quality` | 并行 Scout + Plan Critic 挑刺 + 固定双独立并行评审 | 核心架构重构、并发/安全/资金等高危改动 |

👉 查看全部 `Args` 参数手册、断点续跑（`skip_plan` / `skip_impl`）与 P2 顺手修复闭环：**[参数配置与进阶用法](docs/configuration.md)**

---

## 工作流一览

```text
Phase 0 (0-Token 预检) ──▶ Phase 1 (分级只读规划) ──▶ Phase 2-3 (锁模实施)
        │                                                       │
   自动判级 S/M/L                                          前置规范 + 依赖契约
   Git 脏文件隔离                                          仅跑快速单测省耗时
                                                                ▼
Phase 6 (极省自动收尾) ◀── Phase 4-5 (独立双轴评审 & 修复) ◀── Phase 3.5 (0-Token 本地门禁)
        │                            │                                  │
   0-Token 提交信息             Standards + Spec 双轴             全量测试 + diff/密钥/AST 门禁
   安全提交/推送/清理            P0/P1 阻断 · P2 可选顺手修         不通过 0 Review Token 直接打回
```

👉 深入了解状态机设计、S/M/L 分级模型路由矩阵、缓存水位治理与插件组件清单：**[架构与模型路由](docs/architecture.md)**

---

## 文档目录

为避免单页过长，各专题已拆分至独立文档按需查阅：

| 文档 | 内容概览 |
|---|---|
| **[架构与模型路由](docs/architecture.md)** | 核心理念、6 阶段闭环全图、S/M/L 分级模型路由矩阵、双通道机制与插件组件一览 |
| **[参数配置与进阶用法](docs/configuration.md)** | 全量 `Args` 参数参考、典型配置示例、断点续跑、极简子 Agent 与 P2 顺手修复闭环 |
| **[基准测试与效果量化](docs/benchmarks.md)** | 各档位分题实测对比表、3 组权重敏感性分析、脱敏快照索引与本地复现命令 |
| **[基准测试框架手册](benchmarks/README.md)** | 9 题公开场景（`core` + `discriminative`）、多语言外仓重放、一票否决门禁与 9 个 `benchmark.py` 子命令 |
| **[本地校验与版本发布](docs/development.md)** | 结构与 32 组 E2E 回归校验、SemVer 发版流程与参与贡献指南 |
| **[变更日志](CHANGELOG.md)** | 遵循 Keep a Changelog 规范的完整版本发布历史 |
| **[安全策略](SECURITY.md)** | 纯本地零遥测执行边界、权限说明与安全漏洞私密反馈流程 |

---

## 最新动态

### v2.2.3

- **根治规划→实施→评审“传话筒契约衰减”**：新增有界原始用户需求静态透传（`requirement_passthrough_max_chars=6000`，超长自动保留签名/常量/契约行），同步注入 Plan Critic、Work Agent 与双轴评审前缀（保持 Standards/Spec 字节对齐），并在 Planner 中禁止用 `(...)` 省略显式公开签名。实测 73 文件大仓迁移 `D-03` 三档由修复前 `0/3` 跃升至 **`3/3 PASS`**。
- **档位快捷入口与防绕过闭环约束**：新增 `/agy-pdd-lean`、`/agy-pdd-economy`、`/agy-pdd-quality` 轻量快捷指令并强化主会话防绕过编排闭环硬约束，同时将架构、配置、基准与发版文档拆分至 `docs/`。
- **高辨别度探针集（`D-01/D-02/D-03`）、多语言外仓重放与权威新基线**：新增 3 题高辨别度探针与 `extract-local-case` / `validate-cases` 多语言外仓重放引擎（支持 Java/Go/Python）；修复离线分析器父子会话 DAG 归并并升级多维评分器（Precision、LLM 独立召回、反弱化观测与 `P1→P0` 升格友好匹配）；固化 **`v2.2.2-discriminative`** 5 臂 13/13 全绿正式基线（新增 `baseline:neon-medium` 对照，`economy` / `lean` 较 `neon-medium` 分别省 `-16.1%` / `-28.1%` 且更快）。

完整历史版本记录请查阅 **[CHANGELOG.md](CHANGELOG.md)**。

---

## 开源协议

本项目基于 **[MIT License](LICENSE)** 开源，欢迎 Star、Issue 与 PR！
