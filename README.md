<div align="center">
  <img src="assets/logo.png" width="84" height="84" alt="AGY PDD Logo" />
  <h1>AGY PDD</h1>
  <p><strong>Fast, Rigorous, Token-Efficient Autonomous Delivery Loop for Google Antigravity</strong></p>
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
    <strong>English</strong> ·
    <a href="README.zh-CN.md">简体中文</a> ·
    <a href="#why-agy-pdd">Why AGY PDD</a> ·
    <a href="#benchmarks">Benchmarks</a> ·
    <a href="#quick-start">Quick Start</a> ·
    <a href="#workflow-overview">Workflow</a> ·
    <a href="#documentation">Docs</a> ·
    <a href="#whats-new">What's New</a>
  </p>
</div>

> **In one sentence**: A zero-dependency engineering automation plugin for **Google Antigravity Desktop App / CLI**. Hand it a task and it runs the full **Tiered Planning → Cache-Locked Implementation → 0-Token Local Quality Gate → Independent Dual-Axis Code Review → Blocking Fix Loop → Safe Auto-Closeout** pipeline—**shipping with independent code review while using fewer tokens and less wall-clock time than running a raw top-tier model.**

<p align="center">
  <img src="assets/demo-workflow.gif" alt="AGY PDD Autonomous Delivery Loop vs. Raw Top-Tier Model: up to -59.3% billable tokens, -37.3% latency, and 100% independent P0/P1 recall" width="100%" />
</p>

---

## Why AGY PDD?

| Common AI Coding Pain Point | Running a Raw Top-Tier Agent | Using **AGY PDD** |
|---|---|---|
| **Quota burns too fast** | Top-tier models on 1-line fixes; long contexts break prefix caches | **Cheaper**: Automatic `S/M/L` model routing + prefix-cache preservation + real `tokens_used()` watermarks + slim subagents (`-86%` to `-96.6%` cold start) |
| **Self-review blind spots** | Agents rubber-stamp their own diffs, skip repo standards, and miss edge cases | **Higher quality**: Upfront repo standards + 0-Token build/test/secret/AST gate + independent **Standards + Spec** review with P0/P1 blocking |
| **Slow iteration loops** | Repeated full test suites, bloated diffs, and cold-start overhead | **Faster**: 0-Token Python Gatekeeper merge + prod-first tiered diffs + dynamic single/dual-session review + axis skip on R2+ |
| **Messy git closeout** | Accidental staging of unrelated dirty files, leftover scratch artifacts | **Safer**: Git baseline isolation + sensitive-file guard + 0-Token commit message reuse + optional P2 polish loop |

---

## Benchmarks

All benchmarks enforce **hidden tests + hard standards veto gates** with **100% real `transcript.jsonl` token attribution** across 2 public suites (9 tasks total, **0 context-limit reboots**):

### 1. High-Discrimination Suite (`discriminative` · includes 73-file multi-tenant migration & zero-AST blind review)

Covers zero-StaticAST pure semantic review (`D-01`), disguised cross-module root-cause debugging (`D-02`), and a 73-file / ~93 KB production-patch architecture migration (`D-03`) — **13/13 PASS** ([full snapshot](benchmarks/baselines/v2.2.2-discriminative.md)):

| Profile / Baseline | Quality Gate | Positive 2 Tasks (`D-02+D-03`) | vs `neon-high` | vs `neon-medium` | All 3 Tasks (`D-01..D-03`) | All 3 Wall Time |
|---|---:|---:|---:|---:|---:|---:|
| `baseline:neon-high` | 2/2 PASS | `3,035.3k` (`732s`) | baseline | +22.8% | — | — |
| `baseline:neon-medium` | 2/2 PASS | `2,471.2k` (`594s`) | `-18.6%` | baseline | — | — |
| **`balanced`** *(default)* | **3/3 PASS** | **`2,522.2k`** (`693s`) | **`-16.9%`** | `+2.1%` *(high-out `-4.6%`)* | **`3,090.2k`** | `898s` |
| **`economy`** | **3/3 PASS** | **`2,073.0k`** (`583s`) | **`-31.7%`** | **`-16.1%`** | **`2,514.6k`** (`-18.6%`) | `783s` (`-12.8%`) |
| **`lean`** | **3/3 PASS** | **`1,776.2k`** (`585s`) | **`-41.5%`** | **`-28.1%`** | **`2,014.7k`** (`-34.8%`) | `746s` (`-16.9%`) |

### 2. Core Regression Suite (`core` · 6 S/M/L & review-recall tasks)

All three profiles achieve **18/18 PASS** and **100%** seeded P0/P1 defect recall on `X-01`:

| Profile / Baseline | Best For | Quality Gate | Positive 4 Tasks (vs `neon-high`) | Positive 4 Wall Time | All 6 Tasks Tokens |
|---|---|---:|---:|---:|---:|
| `baseline:neon-high` | Raw top-tier model without review | 4/4 PASS | `3,242.6k` | `794s` | — |
| **`balanced`** *(default)* | Daily feature work (quality + cost balance) | **6/6 PASS** | **`2,202.2k` (`-32.1%`)** | **`785s` (`-1.1%`)** | **`2,648.4k`** (`954s`) |
| **`economy`** | Quota-conscious regular iteration | **6/6 PASS** | **`2,041.2k` (`-37.1%`)** | **`703s` (`-11.4%`)** | **`2,477.1k`** (`866s`) |
| **`lean`** | Bugfixes & high-frequency small changes | **6/6 PASS** | **`1,320.8k` (`-59.3%`)** | **`498s` (`-37.3%`)** | **`1,644.9k`** (`626s`) |

> Even on the 73-file migration triggering parallel Scouts, dual parallel reviewers, and an R2 rework loop, `balanced` saves **`-16.9%`** vs unreviewed `neon-high`, while `economy` and `lean` beat unreviewed `neon-medium` by **`-16.1%`** and **`-28.1%`** with lower end-to-end latency.
>
> 👉 Detailed per-task metrics, 3-weight sensitivity analysis, and local replay commands: **[Benchmarks Report](docs/benchmarks.md)** ｜ **[Benchmark Harness Guide](benchmarks/README.md)**

---

## Quick Start

### 1. Requirements & One-Command Install

- **Requirements**: Google Antigravity Desktop App / CLI, **Python 3.10+** (**zero external packages**), Git

**macOS / Linux (one-command install):**
```bash
curl -fsSL https://raw.githubusercontent.com/carrot1991/agy-pdd/main/install.sh | sh
```

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/carrot1991/agy-pdd/main/install.ps1 | iex
```

**From a local clone (developer symlink mode):**
```bash
git clone https://github.com/carrot1991/agy-pdd.git
cd agy-pdd
./install.sh
```

**Update or Uninstall anytime:**
```bash
python3 ~/.gemini/config/plugins/agy-pdd/scripts/install.py update
python3 ~/.gemini/config/plugins/agy-pdd/scripts/install.py uninstall
```

> After installation, restart Antigravity and verify **AGY PDD** is enabled under **Customizations → Installed**.

### 2. Run in One Prompt

```text
# 1. Full autonomous loop (auto-detects Tier S / M / L)
/agy-pdd Add idempotency keys to the order service with unit tests

# 2. Resume directly from an existing /plan artifact
/agy-pdd

# 3. Explicit profile shortcuts (no need to type profile=...)
/agy-pdd-lean Fix null pointer on empty date boundary in parser
/agy-pdd-economy Add CSV field escaping and unit tests for billing export
/agy-pdd-quality Refactor approval state machine for multi-thread concurrency safety
```

Individual stages can also be invoked standalone: `/plan-handoff` · `/impl-handoff` · `/review-handoff`.

### 3. Choosing a Profile

| Profile | Shortcut | Highlights | Recommended Use |
|---|---|---|---|
| `balanced` *(default)* | `/agy-pdd` | Full independent dual-axis review + smart single/dual-session routing | Daily feature delivery & medium/large tasks |
| `economy` | `/agy-pdd-economy` | Aggressive model tier-down + 0-Token commit template, keeps independent review | Quota-sensitive iterations & parallel work |
| `lean` | `/agy-pdd-lean` | Single-bucket model lock + `Plan-Then-Act` + static AST fast-path (high-risk circuit breaker) | Bugfixes & frequent small changes |
| `quality` | `/agy-pdd-quality` | Parallel Scouts + Plan Critic + fixed dual independent parallel reviewers | Core architecture, auth, concurrency, and payment changes |

👉 Full `Args` manual, checkpoint resume (`skip_plan` / `skip_impl`), and P2 polish loop: **[Configuration & Advanced Usage](docs/configuration.md)**

---

## Workflow Overview

```text
Phase 0 (0-Token Preflight) ──▶ Phase 1 (Tiered Read-Only Plan) ──▶ Phase 2-3 (Cache-Locked Impl)
           │                                                                   │
    Auto Tier S/M/L                                                     Upfront repo standards
    Git baseline isolation                                              Fast targeted tests first
                                                                               ▼
Phase 6 (Ultra-Cheap Closeout) ◀── Phase 4-5 (Dual-Axis Review & Fix) ◀── Phase 3.5 (0-Token Gate)
           │                                     │                                  │
    0-Token commit reuse               Standards + Spec axes              Full tests + diff/secret/AST
    Safe stage / push / clean          P0/P1 block · Optional P2 fix      0 review tokens on gate fail
```

👉 Deep dive into state machine, S/M/L routing matrix, cache watermarks, and plugin components: **[Architecture & Model Routing](docs/architecture.md)**

---

## Documentation

| Document | Overview |
|---|---|
| **[Architecture & Model Routing](docs/architecture.md)** | Design principles, 6-phase state machine, S/M/L routing matrix, and component inventory *(ZH)* |
| **[Configuration & Advanced Usage](docs/configuration.md)** | Full `Args` reference, recipes, resume flags, slim subagents, and P2 polish loop *(ZH)* |
| **[Benchmarks Report](docs/benchmarks.md)** | Per-task tables, 3-weight sensitivity analysis, snapshots, and replay commands *(ZH)* |
| **[Benchmark Harness Guide](benchmarks/README.md)** | 9 public cases (`core` + `discriminative`), multi-language external repo replay, and CLI *(ZH)* |
| **[Validation, Release & Contributing](docs/development.md)** | 32 E2E regression suites, SemVer release automation, and contribution guide *(ZH)* |
| **[Changelog](CHANGELOG.md)** | Complete version history following Keep a Changelog |
| **[Security Policy](SECURITY.md)** | Local-only execution boundary, zero-telemetry guarantee, and vulnerability reporting |

---

## What's New

### v2.2.3

- **Eliminated Planning→Impl→Review "Telephone-Game Contract Decay"**: Added bounded original requirement passthrough (`requirement_passthrough_max_chars=6000`, preserving signatures/constants/contracts on long PRDs) injected uniformly into Plan Critic, Work Agent, and both review axes (preserving byte-identical static prefixes), plus planner prohibition on eliding explicit public signatures with `(...)`. Lifted the 73-file `D-03` migration from `0/3` to **`3/3 PASS`**.
- **Profile Shortcut Skills & Anti-Bypass Guardrails**: Added lightweight `/agy-pdd-lean`, `/agy-pdd-economy`, and `/agy-pdd-quality` shortcuts, enforced orchestration-loop compliance, and modularized documentation under `docs/`.
- **High-Discrimination Suite (`D-01/D-02/D-03`), Multi-Language External Replay & New Official Baselines**: Added 3 hard probe cases and `extract-local-case` / `validate-cases` (Java/Go/Python), upgraded multi-dimensional grading (blocking precision, independent LLM recall, anti-weakening checks), and published the **`v2.2.2-discriminative`** 5-arm 13/13 PASS baseline snapshot.

See **[CHANGELOG.md](CHANGELOG.md)** for full release history.

---

## License

Released under the **[MIT License](LICENSE)**. Stars, Issues, and PRs are welcome!
