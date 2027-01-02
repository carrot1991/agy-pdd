<div align="center">
  <img src="assets/logo.png" width="88" height="88" alt="AGY PDD Logo" />
  <h1>AGY PDD</h1>
  <p><strong>Fast, Rigorous, Token-Efficient Autonomous AI Coding Workflow for Google Antigravity</strong></p>
  <p><em>Cache-First · Tier-Routed (S/M/L) · 0-Token Quality Gate · Independent Dual-Axis Code Review · Zero-Dependency MCP Plugin</em></p>
  <!-- plugin-badges:start -->
  <p>
    <a href="https://github.com/carrot1991/agy-pdd/actions/workflows/ci.yml"><img src="https://github.com/carrot1991/agy-pdd/actions/workflows/ci.yml/badge.svg" height="20" alt="CI Status" /></a>
    <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/Release-v2.3.2-2563eb" height="20" alt="Release v2.3.2" /></a>
    <a href="plugin.json"><img src="https://img.shields.io/badge/Antigravity-Plugin%20v1-0f172a" height="20" alt="Antigravity Plugin v1" /></a>
    <a href="scripts/agy_pdd_workflow.py"><img src="https://img.shields.io/badge/Python-3.10%2B%20Zero%20Deps-3776ab" height="20" alt="Python 3.10+ Zero Deps" /></a>
    <a href="#quick-start"><img src="https://img.shields.io/badge/Platform-macOS%20%7C%20Linux%20%7C%20Windows-0ea5e9" height="20" alt="Cross Platform" /></a>
    <a href="docs/benchmarks.md"><img src="https://img.shields.io/badge/Benchmark-Up%20to%20--68.1%25%20Tokens-16a34a" height="20" alt="Benchmark Up to -68.1% Tokens" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-475569" height="20" alt="MIT License" /></a>
  </p>
  <!-- plugin-badges:end -->
  <p>
    <a href="README.md">简体中文</a> ·
    <strong>English</strong> ·
    <a href="#why-agy-pdd">Why AGY PDD</a> ·
    <a href="#workflow-overview">Workflow</a> ·
    <a href="#benchmarks">Benchmarks</a> ·
    <a href="#quick-start">Quick Start</a> ·
    <a href="#faq">FAQ</a> ·
    <a href="#documentation">Docs</a>
  </p>
</div>

> **In one sentence**: A zero-dependency autonomous engineering loop plugin (MCP Server + Multi-Agent Orchestrator) for **Google Antigravity (Desktop App / CLI / IDE)**. Give it a single prompt and it drives **Tiered Planning → Cache-Locked Implementation → 0-Token Local Quality Gate → Independent Dual-Axis Code Review → P0/P1 Blocking Fix Loop → Safe Git Closeout**—**shipping with independent code review while spending up to 68.1% fewer tokens and 52.6% less wall-clock time than running a raw top-tier model.**

<div align="center">

| Up to `-68.1%` Tokens | Up to `-52.6%` Faster | `100%` Defect Recall · `31/31` PASS | `0` External Deps · Cross-Platform |
| :---: | :---: | :---: | :---: |
| Ships with independent review yet costs far less than raw top-tier runs | 0-Token local gate + prefix cache reuse + slim subagents | Verified up to a 73-file architecture migration with 0 context reboots | Pure Python 3.10+ stdlib · macOS / Linux / Windows |

</div>

---

## Why AGY PDD?

| Common AI Coding Pain Point | Running a Raw Top-Tier Agent | Using **AGY PDD** |
|---|---|---|
| **Quota burns too fast** | Top-tier models on 1-line fixes; long chats break prompt caches | **Cheaper**: Automatic `S/M/L` model routing + prefix-cache alignment & watermarks + slim subagents (`-86%` to `-96.6%` cold start) |
| **Self-review blind spots** | Agents rubber-stamp their own diffs, skip repo standards, and drift from specs | **Higher quality**: Upfront repo standards + requirement contract passthrough + 0-Token build/test/secret/AST gate + independent **Standards + Spec** review |
| **Slow iteration loops** | Repeated full test suites, bloated diffs, and cold-start overhead | **Faster**: 0-Token Python Gatekeeper merge + prod-first tiered diffs + dynamic single/dual-session review + axis skip on R2+ |
| **Messy git closeout** | Accidental staging of unrelated dirty files and leftover scratch artifacts | **Safer**: Git baseline isolation + concurrent dirty-file overlap guard + sensitive-file blocker + 0-Token commit message reuse |

---

## Workflow Overview

```mermaid
flowchart LR
    U(["One-Line Prompt /agy-pdd"]) --> P0["Phase 0 · 0-Token Preflight
Auto Tier S/M/L · Git Baseline"]
    P0 --> P1["Phase 1 · Tiered Read-Only Plan
Upfront Standards · Contract Passthrough"]
    P1 --> P2["Phase 2-3 · Cache-Locked Impl
Targeted Fast Tests First"]
    P2 --> P35{"Phase 3.5 · 0-Token Local Gate
Full Tests · Diff / Secret / AST"}
    P35 -- "Fail: 0 Review Tokens Bounce" --> P2
    P35 -- "Pass" --> P4["Phase 4-5 · Independent Dual-Axis Review
Standards + Spec · P0/P1 Blocking"]
    P4 -- "P0/P1 Found: R2+ Scoped Fix" --> P2
    P4 -- "Both Axes Pass" --> P6["Phase 6 · Ultra-Cheap Closeout
0-Token Commit · Safe Stage"]
```

> 👉 Deep dive into the state machine, S/M/L routing matrix, cache watermarks, and plugin components: **[Architecture & Model Routing](docs/architecture.md)** *(ZH)*

---

## Benchmarks

Every run is verified against **hidden tests + hard standards veto gates** with **100% real `transcript.jsonl` token attribution** across 2 public suites (9 tasks total, **31/31 PASS**, **0 context-limit reboots**, and 100% directional consistency across 3 pricing weight profiles):

- **Cost savings without quality compromises**: Across the 6-task `core` regression suite, all three profiles pass **18/18** with **100%** seeded P0/P1 defect recall (`X-01`) and **0 cache wipes**; vs unreviewed `neon-high`, `balanced` (now including default in-run localized P2 auto-polish & commit), `economy`, and `lean` cut token cost by **`-22.0%` / `-37.1%` / `-68.1%`** and wall-clock time by **`-2.7%` / `-11.4%` / `-52.6%`**.
- **Proven on real-world scale**: On the `discriminative` suite—including zero-AST pure semantic blind review (`D-01`), disguised cross-module root-cause debugging (`D-02`), and a **73-file / ~93 KB production-patch migration (`D-03`)**—all 5 arms pass **13/13**. Even when triggering parallel Scouts, dual parallel reviewers, and in-run P2 polish, `balanced` saves **`-17.3%`** tokens and **`-14.7%`** wall time vs unreviewed `neon-high`, while `economy` and `lean` beat unreviewed `neon-medium` by **`-16.1%`** and **`-31.2%`** (`lean` **`-25.2%`** faster).

### 1. Core Regression Suite (`core` · 6 S/M/L & defect-recall tasks)

| Profile / Baseline | Best For | Quality Gate | Positive 4 Tasks (vs `neon-high`) | Positive 4 Wall Time | All 6 Tasks Tokens |
|---|---|---:|---:|---:|---:|
| `baseline:neon-high` | Raw top-tier model without review | 4/4 PASS | `3,242.6k` | `794s` | — |
| **`balanced`** *(default · `v2.3.2`)* | Daily feature work (incl. warm localized P2 polish) | **6/6 PASS** | **`2,528.9k` (`-22.0%`)** | **`772s` (`-2.7%`)** | **`3,143.2k`** (`1,001s`) |
| **`economy`** *(baseline)* | Quota-conscious regular iteration | **6/6 PASS** | **`2,041.2k` (`-37.1%`)** | **`703s` (`-11.4%`)** | **`2,477.1k`** (`866s`) |
| **`lean`** *(`v2.3.2`)* | Bugfixes & high-frequency small changes | **6/6 PASS** | **`1,035.1k` (`-68.1%`)** | **`376s` (`-52.6%`)** | **`1,355.5k`** (`486s`) |

### 2. High-Discrimination Suite (`discriminative` · 73-file migration & zero-AST blind review)

| Profile / Baseline | Quality Gate | Positive 2 Tasks (`D-02+D-03`) | vs `neon-high` | vs `neon-medium` | All 3 Tasks (`D-01..D-03`) | All 3 Wall Time |
|---|---:|---:|---:|---:|---:|---:|
| `baseline:neon-high` | 2/2 PASS | `3,035.3k` (`732s`) | baseline | `+22.8%` | — | — |
| `baseline:neon-medium` | 2/2 PASS | `2,471.2k` (`594s`) | `-18.6%` | baseline | — | — |
| **`balanced`** *(default · `v2.3.2`)* | **3/3 PASS** | **`2,509.0k`** (`624s`) | **`-17.3%`** | `+1.5%` *(high-out `-5.7%`)* | **`3,130.1k`** | `829s` |
| **`economy`** *(baseline)* | **3/3 PASS** | **`2,073.0k`** (`583s`) | **`-31.7%`** | **`-16.1%`** | **`2,514.6k`** (`-19.7%`) | `783s` (`-5.5%`) |
| **`lean`** *(`v2.3.2`)* | **3/3 PASS** | **`1,699.1k`** (`444s`) | **`-44.0%`** | **`-31.2%`** | **`1,993.8k`** (`-36.3%`) | `581s` (`-29.9%`) |

> 👉 Full per-task metrics, 3-weight sensitivity analysis, snapshots ([`v2.3.2-balanced.md`](benchmarks/baselines/v2.3.2-balanced.md) / [`v2.3.2-lean.md`](benchmarks/baselines/v2.3.2-lean.md) / [`v2.3.2-discriminative.md`](benchmarks/baselines/v2.3.2-discriminative.md)), and local replay commands: **[Benchmarks Report](docs/benchmarks.md)** ｜ **[Benchmark Harness Guide](benchmarks/README.md)**

---

## Quick Start

### 1. Requirements & One-Command Install

- **Requirements**: Google Antigravity Desktop App / CLI, **Python 3.10+** (**zero external packages**), Git

**macOS / Linux (recommended):**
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

**Update, Configure, or Uninstall anytime:**
```bash
# Check and update via GitHub Releases (defaults to notify-only mode)
python3 ~/.gemini/config/plugins/agy-pdd/scripts/install.py update --check
python3 ~/.gemini/config/plugins/agy-pdd/scripts/install.py update --prompt
# Configure auto-update mode: notify (default) | auto | off
python3 ~/.gemini/config/plugins/agy-pdd/scripts/install.py config --auto-update notify
# Uninstall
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

<details>
<summary><strong>What does a run look like? (Click for an end-to-end execution preview)</strong></summary>

```text
[Phase 0] Tier=M (auto) | Profile=balanced | Git baseline locked (2 unrelated dirty files isolated)
[Phase 1] Read-only planning complete -> AC-1..AC-3 & 4 planned files verified (contract passthrough active)
[Phase 2] Work Agent (cache-locked) implemented changes & passed fast targeted tests (12/12)
[Phase 3.5] 0-Token Local Gate PASSED (full suite 48/48, secrets=0, static AST=0, diff within plan)
[Phase 4] Independent Dual-Axis Review (Standards + Spec):
          - R1 caught 1 P1 defect (missing idempotency-key collision guard on retry) -> bounced to Work Agent
          - R2 Scope-Locked incremental re-review (Standards axis skipped via warm cache) -> 0 P0 / 0 P1
[Phase 6] Closeout complete -> 0-Token commit message reused, only task-scoped files staged.
```

</details>

### 3. Choosing a Profile

| Profile | Shortcut | Highlights | Recommended Use |
|---|---|---|---|
| `balanced` *(default)* | `/agy-pdd` | Full independent dual-axis review + smart single/dual-session routing | Daily feature delivery & medium/large tasks |
| `economy` | `/agy-pdd-economy` | Aggressive model tier-down + 0-Token commit template, keeps independent review | Quota-sensitive iterations & parallel work |
| `lean` | `/agy-pdd-lean` | Single-bucket model lock + `Plan-Then-Act` + static AST fast-path (high-risk circuit breaker) | Bugfixes & frequent small changes |
| `quality` | `/agy-pdd-quality` | Parallel Scouts + Plan Critic + fixed dual independent parallel reviewers | Core architecture, auth, concurrency, and payment changes |

> 👉 Full `Args` manual, checkpoint resume (`skip_plan` / `skip_impl`), and P2 polish loop: **[Configuration & Advanced Usage](docs/configuration.md)** *(ZH)*

---

## Engineering Highlights

Instead of loose prompt templates, AGY PDD enforces cost and quality guarantees through a deterministic Python state machine and MCP server:

- **Prefix-Cache-First Governance**: Byte-identical static prefixes across dual-axis reviewers, schema-locked warm reuse, real-time `tokens_used()` watermarks, and 600s calibrated cache TTL guards—paired with ultra-slim subagents (`pdd-lean-worker` / `pdd-lean-reviewer`) that cut cold-start prompt overhead by `-86%` to `-96.6%`.
- **0-Token Local Quality Gate & Gatekeeper**: Builds, tests, secret scanning, Static AST checks, and dual-axis review merging all run deterministically in local Python—catching preventable errors with zero review LLM tokens.
- **No More Multi-Agent "Telephone-Game" Decay**: Bounded original requirement and contract signatures pass directly into Plan Critic, Work Agent, and both reviewers, preventing silent signature drift during large migrations.
- **Production-Safe Git Boundaries & Zero Telemetry**: Baseline dirty-file isolation, concurrent workspace overlap guards, and sensitive-file blockers—running 100% locally on Python stdlib with zero telemetry.

---

## FAQ

<details>
<summary><strong>How is AGY PDD different from Antigravity's built-in <code>/plan</code> or a raw agent?</strong></summary>

A raw session uses one top-tier model in one growing context from start to finish—burning quota on trivial fixes, rubber-stamping its own diffs, and invalidating prefix caches. AGY PDD orchestrates tiered models by task complexity, enforces a 0-Token local build/test/AST gate, and runs **independent-context Standards + Spec reviews** that block P0/P1 defects. If you already created a plan with `/plan`, simply run `/agy-pdd` to pick up seamlessly from implementation through review and closeout.

</details>

<details>
<summary><strong>Which programming languages, repo sizes, and OSes are supported?</strong></summary>

AGY PDD is **language-agnostic** and verified across Python, Java (JDK 8/17), Go, and TypeScript repositories—including 73-file / ~93 KB cross-package migrations. It runs natively on **macOS, Linux, and Windows** (continuously verified in GitHub Actions CI) with only Python 3.10+ and Git.

</details>

<details>
<summary><strong>Does it send my code to external servers or require extra API keys?</strong></summary>

**No.** AGY PDD is pure Python stdlib with zero third-party packages, zero telemetry, and never uploads your code. All workflow execution stays local through your Antigravity runtime; the background GitHub Release update check only reads public release metadata (default `notify` mode never overwrites files) and can be disabled anytime with `install.py config --auto-update off`. See **[Configuration & Auto-Update](docs/configuration.md#github-release-自动更新配置)** and [SECURITY.md](SECURITY.md).

</details>

<details>
<summary><strong>Is it safe to run when I already have uncommitted local changes?</strong></summary>

Yes. Phase 0 records a Git baseline and file-hash snapshot of pre-existing dirty files, isolates unrelated changes throughout the run, and verifies overlap and sensitive-file rules before staging only task-scoped changes.

</details>

---

## Documentation

| Document | Overview |
|---|---|
| **[Architecture & Model Routing](docs/architecture.md)** | Design principles, 6-phase state machine, S/M/L routing matrix, and component inventory *(ZH)* |
| **[Configuration & Advanced Usage](docs/configuration.md)** | Full `Args` reference, recipes, resume flags, slim subagents, and P2 polish loop *(ZH)* |
| **[Benchmarks Report](docs/benchmarks.md)** | Per-task tables, 3-weight sensitivity analysis, snapshots, and replay commands *(ZH)* |
| **[Benchmark Harness Guide](benchmarks/README.md)** | 9 public cases (`core` + `discriminative`), multi-language external repo replay, and CLI *(ZH)* |
| **[Validation, Release & Contributing](docs/development.md)** | 40 E2E regression suites, SemVer release automation, and contribution guide *(ZH)* |
| **[Changelog](CHANGELOG.md)** | Complete version history following Keep a Changelog |
| **[Security Policy](SECURITY.md)** | Local-only execution boundary, zero-telemetry guarantee, and vulnerability reporting |

---

## What's New

### v2.3.2

- **Full-Pipeline Cache Governance & Schema-Locked Warm Reuse**: Landed 5 lossless optimizations driven by a 12-session production audit—① default localized warm-cache P2 auto-polish for `balanced` (`auto_fix_p2_max_items=4`, `auto_fix_p2_localized_only=True`, plus `standards_reviewer` reuse after parallel dual-review); ② same-model Tier M same-session two-phase Plan-Then-Act (`same_session_plan_mode="same_model"`) with a 0-Token read-only mutation guard; ③ `ManagedSession` finish-schema locking (`SAME_SESSION_WORK_SCHEMA` & `AXIS_REVIEW_SCHEMA` lock) preventing 100% KV cache resets on warm reuse; ④ calibrated cache TTL (`600s` tiered `600/540/480s`), `200K` localized-fix watermark override, and `75KB` dual-session threshold; ⑤ batched worker execution, ±30-line local-gate failure excerpts, and parent Pre-Flight anti-preread discipline.
- **Concurrent Same-Repo Session Isolation & Explicit Model Routing Hardening**: Added pre/post file-hash ownership tracking (`owned_files`/`owned_file_hashes`), sibling/external dirty-file isolation, and `BLOCKED_CONCURRENT_CONFLICT` fail-closed protection across workflow & MCP; removed ambiguous tier-alias fallbacks, added objective local-gate override & transient sibling retry, and tightened fail-closed `git HEAD` checks.
- **Refreshed `v2.3.2` Benchmarks (18/18 PASS, 0 reboots, 0 cache wipes)**: `lean` now cuts `core` positive-4 token cost by **`-68.1%`** and wall time by **`-52.6%`** vs unreviewed `neon-high` (`D-03` 73-file migration `-25.5%` faster); `balanced` boosts cache hit rates up to **`+28.8pp`** (`M-01 80.2%`, `M-02 84.5%`, `D-02 80.7%`) while automatically polishing localized P2s to zero and speeding up `D-03` by `-15.5%`; regression suite expanded to **40 E2E groups + 136 unit tests**.

### v2.3.1

- **Fixed `SessionStart` Hook Protojson Schema & Added Anonymous Rate-Limit Fallback**: Updated `scripts/session_start_update_hook.py` to emit Antigravity's required nested `{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}` object; added automatic fallback on unauthenticated GitHub API 403/429 rate limits via trusted `github.com/.../releases/latest` redirects and non-interactive `git ls-remote --tags` (preserving full `knownTagCommits` anti-hijack protection and `SHA256SUMS.txt` verification without `GITHUB_TOKEN`).

### v2.3.0

- **Zero-Dependency GitHub Release Auto-Updater**: Added a non-blocking `SessionStart` background update hook and standalone `scripts/updater.py` (`notify` by default—never silently overwrites files—with opt-in `auto` and `off` modes); fetches official GitHub Release archives and `SHA256SUMS.txt` with HTTPS host/redirect allowlists, TarSlip/ZipSlip guards, `knownTagCommits` tag-hijack protection, isolated staging + live MCP stdio smoke tests, and atomic per-file swaps; added `update` / `config` subcommands to `scripts/install.py` (`install.sh` / `install.ps1`) and automated tarball + checksum publishing in `scripts/release.py` and GitHub Actions.
- **Workflow & Gate Resilience Upgrades**: Added one-step B2 `plan_content` passthrough, decoupled `full_verify_timeout_seconds` (240s) with sync/async timeout recovery hints, fixed cross-repo workspace resolution and self-healing verify command sync, and added Maven parent-POM JDK detection + `./mvnw` support.
- **Progressive-Disclosure Skill Refactor & Cross-Platform CI Hardening**: Streamlined `skills/agy-pdd/SKILL.md` with on-demand `references/workflow-reference.md`, finalized bilingual docs, `SECURITY.md`, and cross-platform installers, and resolved Windows CI and shallow-clone edge cases.

See **[CHANGELOG.md](CHANGELOG.md)** for full release history.

---

## License & Support

Released under the **[MIT License](LICENSE)**.

If **AGY PDD** saves your model quota or catches a sneaky bug before merge, consider giving it a **Star ⭐**! Bug reports, benchmark feedback, and PRs are always welcome via [Issues](https://github.com/carrot1991/agy-pdd/issues).
