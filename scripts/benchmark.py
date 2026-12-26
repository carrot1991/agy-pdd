#!/usr/bin/env python3
"""Unified CLI for the agy-pdd benchmark suite (T-10).

Subcommands:
  list      List available benchmark cases, tiers, suite tags, and applicable arms.
  run       Execute end-to-end benchmarks across cases, arms, and repeats.
  prepare   Initialize an isolated workspace and emit run_manifest.json for Desktop UI.
  grade     Grade a finished workspace (automated or manual Desktop UI) and save result.json.
  analyze   Analyze local Antigravity transcripts offline or inspect a single run.
  compare   Compare two runs, snapshots, arms, or transcript.jsonl files.
  snapshot  Sanitize a run summary into version-controlled baselines/<name>.{json,md}.

Zero external dependencies: Python 3.9+ standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.engine.grader import GraderError  # noqa: E402
from benchmarks.engine.local_cases import (  # noqa: E402
    extract_local_case,
    validate_case_bidirectional,
)
from benchmarks.engine.reporter import (  # noqa: E402
    DEFAULT_BASELINES_DIR,
    ReporterError,
    compare_runs,
    create_snapshot,
    render_analyze_markdown,
)
from benchmarks.engine.repo_adapter import RepoAdapterError  # noqa: E402
from benchmarks.engine.runner import (  # noqa: E402
    DEFAULT_ARMS,
    DEFAULT_CASES_DIR,
    DEFAULT_RUNS_DIR,
    RunnerError,
    discover_cases,
    grade_case_run,
    load_manifest,
    prepare_case_run,
    run_benchmark,
)
from benchmarks.engine.schema import SchemaValidationError  # noqa: E402
from benchmarks.engine.transcript_analyzer import (  # noqa: E402
    analyze_run,
    scan_local_transcripts,
)


def _split_csv(values: Sequence[str] | None) -> list[str]:
    if not values:
        return []
    out: list[str] = []
    for raw in values:
        for part in str(raw).split(","):
            token = part.strip()
            if token:
                out.append(token)
    return out


def _positive_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected integer, got {raw!r}") from exc
    if value < 1:
        raise argparse.ArgumentTypeError(f"value must be >= 1, got {value}")
    return value


def _non_negative_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected integer, got {raw!r}") from exc
    if value < 0:
        raise argparse.ArgumentTypeError(f"value must be >= 0, got {value}")
    return value


def _positive_float(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected number, got {raw!r}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"value must be > 0, got {value}")
    return value


def _resolve_repo_mode(repo_path: str | None, base_commit: str | None) -> tuple[str, str | None, str | None]:
    if repo_path or base_commit:
        if not repo_path or not base_commit:
            raise RunnerError("external repo mode requires both --repo-path and --base-commit")
        return "external", repo_path, base_commit
    return "fixture", None, None


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def _cmd_list(args: argparse.Namespace) -> int:
    tiers = _split_csv(args.tier)
    case_ids = _split_csv(args.case)
    cases = discover_cases(
        args.cases_dir,
        suite=args.suite,
        tiers=tiers or None,
        case_ids=case_ids or None,
    )
    if args.format == "json":
        payload = [
            {
                "case_id": d.case_spec.case_id,
                "title": d.case_spec.title,
                "expected_tier": d.case_spec.expected_tier,
                "kind": d.case_spec.kind,
                "suite_tags": d.case_spec.suite_tags,
                "applicable_arms": d.case_spec.applicable_arms,
                "timeout_seconds": d.case_spec.timeout_seconds,
            }
            for d in cases
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not cases:
        print("（没有匹配的基准用例）")
        return 0

    print(f"{'CASE ID':<24} {'TIER':<6} {'KIND':<14} {'SUITE TAGS':<28} {'ARMS':<16}")
    print("-" * 92)
    for d in cases:
        s = d.case_spec
        tags = ",".join(s.suite_tags)
        arms = ",".join(s.applicable_arms) if s.applicable_arms else "all"
        print(f"{s.case_id:<24} {s.expected_tier:<6} {s.kind:<14} {tags:<28} {arms:<16}")
    print(f"\n共 {len(cases)} 个用例。")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    tiers = _split_csv(args.tier)
    case_ids = _split_csv(args.case)
    arms = _split_csv(args.arms) or list(DEFAULT_ARMS)
    repo_mode, ext_path, base_commit = _resolve_repo_mode(args.repo_path, args.base_commit)

    summary = run_benchmark(
        cases_dir=args.cases_dir,
        runs_dir=args.runs_dir,
        suite=args.suite,
        tiers=tiers or None,
        case_ids=case_ids or None,
        arms=arms,
        baseline_model=args.baseline_model,
        pdd_wrapper_model=args.pdd_wrapper_model,
        pdd_wrapper_agent=args.pdd_wrapper_agent,
        repeats=args.repeats,
        workers=args.workers,
        repo_mode=repo_mode,
        external_repo_path=ext_path,
        base_commit=base_commit,
        timeout_seconds=args.timeout,
        agy_bin=args.agy_bin,
        run_id=args.run_id,
        keep_workspaces=args.keep_workspaces,
    )
    run_dir = Path(args.runs_dir).resolve() / summary.run_id
    print(f"Benchmark run completed: {summary.run_id}")
    print(f"Summary: {run_dir / 'summary.json'}")
    total = len(summary.records)
    passed = sum(1 for r in summary.records if r.grade is not None and r.grade.quality_gate_passed)
    print(f"Records: {total} (quality gate passed: {passed}/{total})")
    return 0


def _cmd_prepare(args: argparse.Namespace) -> int:
    cases = discover_cases(args.cases_dir, case_ids=[args.case])
    if not cases:
        raise RunnerError(f"case not found: {args.case!r}")
    disc = cases[0]
    repo_mode, ext_path, base_commit = _resolve_repo_mode(args.repo_path, args.base_commit)

    if args.run_dir:
        run_dir = Path(args.run_dir).resolve()
    else:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        run_dir = Path(args.runs_dir).resolve() / f"manual-{ts}-{uuid.uuid4().hex[:6]}"

    prepared = prepare_case_run(
        disc.case_spec,
        disc.case_dir,
        args.arm,
        run_dir,
        repeat_index=args.repeat_index,
        repo_mode=repo_mode,
        external_repo_path=ext_path,
        base_commit=base_commit,
        baseline_model=args.baseline_model,
        pdd_wrapper_model=args.pdd_wrapper_model,
        pdd_wrapper_agent=args.pdd_wrapper_agent,
        timeout_seconds=int(args.timeout) if args.timeout is not None else None,
    )
    if args.format == "json":
        print(json.dumps(prepared.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"Prepared case: {prepared.case_spec.case_id} ({prepared.arm.raw})")
        print(f"Workspace:     {prepared.workspace_dir}")
        print(f"Manifest:      {prepared.manifest_path}")
        if prepared.script_path:
            print(f"ScriptPath:    {prepared.script_path}")
        print("\n--- Prompt ---")
        print(prepared.prompt)
        if prepared.workflow_args:
            print("\n--- Workflow Args ---")
            print(json.dumps(prepared.workflow_args, ensure_ascii=False, indent=2))
        print(
            f"\n完成后执行评分：\n  python3 scripts/benchmark.py grade "
            f"--manifest {prepared.manifest_path} --conversation-id <SESSION_ID>"
        )
    return 0


def _cmd_grade(args: argparse.Namespace) -> int:
    source = args.manifest or args.run_dir
    if not source:
        raise RunnerError("grade requires --manifest or --run-dir")
    prepared = load_manifest(source)
    record = grade_case_run(
        prepared,
        conversation_id=args.conversation_id,
        workspace_dir=args.workspace,
        brain_dir=args.brain_dir,
        timeout_seconds=int(args.timeout) if args.timeout is not None else None,
    )
    if args.format == "json":
        print(json.dumps(record.to_dict(), ensure_ascii=False, indent=2))
    else:
        gate = "PASS" if record.grade and record.grade.quality_gate_passed else "QUALITY_FAIL"
        print(f"Graded: {record.case_id} [{record.arm}] -> {gate}")
        print(
            f"Metrics: weighted_eq={record.weighted_eq_tokens:,.1f}, "
            f"duration={record.duration_seconds:.2f}s, "
            f"cache_hit={record.cache_hit_rate * 100:.1f}%, "
            f"source={record.metrics_source}"
        )
        if record.grade:
            dr = (record.grade.details or {}).get("defect_recall")
            if isinstance(dr, dict) and dr.get("checked"):
                bp = dr.get("blocking_precision")
                bp_str = f"{bp * 100:.1f}%" if isinstance(bp, (int, float)) else "—"
                print(
                    f"Defect recall: P0={dr.get('p0_recall')} P1={dr.get('p1_recall')} | "
                    f"LLM-only P0={dr.get('llm_p0_recall')} P1={dr.get('llm_p1_recall')} | "
                    f"blocking_precision={bp_str} (extra_blocking={dr.get('blocking_extra_count', 0)})"
                )
        if record.grade and record.grade.failure_reasons:
            print("Failure reasons:")
            for reason in record.grade.failure_reasons:
                print(f"  - {reason}")
        print(f"Saved: {prepared.run_dir / 'result.json'}")
    return 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    if not args.local and not args.conversation_id and not args.state:
        raise RunnerError("analyze requires --local, --conversation-id, or --state")

    if args.local:
        report = scan_local_transcripts(
            brain_dir=args.brain_dir,
            recent=args.recent,
            since=args.since,
            until=args.until,
            group_children=not args.no_group_children,
            exclude_benchmarks=args.exclude_benchmarks,
        )
        if args.format == "json":
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(render_analyze_markdown(report, split_by=args.split_by))
        return 0

    result = analyze_run(
        conversation_id=args.conversation_id,
        state_path=args.state,
        brain_dir=args.brain_dir,
    )
    if args.format == "json":
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        data = result.to_dict()
        print(f"# 单次运行轨迹分析（source={data['source']}）\n")
        print(f"- 会话数：{data['session_count']}")
        print(f"- Calls：{data['total_calls']}")
        print(f"- eff_in / cold_start_in：{data['total_eff_in']:,.1f} / {data['total_cold_start_in']:,}")
        print(f"- Output Tokens：{data['total_output_tokens']:,}")
        print(f"- 缓存命中率：{data['cache_hit_rate'] * 100:.1f}%")
        align = (data.get("prefix_alignment") or {}).get("alignment_rate")
        print(f"- 前缀对齐率：{f'{align * 100:.1f}%' if align is not None else '—'}")
        print(f"- 加权折算额度：{data['weighted_eq_tokens']:,.1f}")
        print(f"- 耗时：{data['duration_seconds']:.2f}s")
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    output = compare_runs(
        args.before,
        args.after,
        before_arm=args.before_arm,
        after_arm=args.after_arm,
        output_format=args.format,
    )
    print(output, end="" if output.endswith("\n") else "\n")
    return 0


def _cmd_snapshot(args: argparse.Namespace) -> int:
    snapshot, json_path, md_path = create_snapshot(
        args.run,
        args.name,
        baselines_dir=args.baselines_dir,
    )
    print(f"Snapshot created: {snapshot.name} (sanitized={snapshot.sanitized})")
    print(f"  JSON: {json_path}")
    print(f"  MD:   {md_path}")
    return 0


def _parse_kv_list(raw_items: Sequence[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in raw_items or ():
        if "=" not in item:
            raise ValueError(f"expected KEY=VALUE, got {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = v
    return out


def _cmd_extract_local_case(args: argparse.Namespace) -> int:
    tags = _split_csv(args.suite_tag) or ["local-real"]
    symlinks = _split_csv(args.symlink)
    env_map = _parse_kv_list(args.env)
    info = extract_local_case(
        repo_path=args.repo,
        target_commit=args.commit,
        case_id=args.case_id,
        output_root=args.output_dir,
        title=args.title or f"Local replay: {args.case_id}",
        commands=list(args.test_cmd),
        expected_tier=args.tier.upper(),
        kind=args.kind,
        parser=args.parser,
        suite_tags=tags,
        symlink_paths=symlinks,
        env=env_map or None,
        standards_commands=list(args.standards_cmd or ()),
        timeout_seconds=args.timeout,
        hidden_timeout_seconds=args.hidden_timeout,
        repo_path_spec=args.repo_path_spec,
    )
    if args.verify:
        val = validate_case_bidirectional(
            info["case_dir"],
            verify_target=True,
            timeout_seconds=args.hidden_timeout,
        )
        info["validation"] = val
        if args.format == "json":
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            print(f"Extracted: {info['case_id']} -> {info['case_dir']}")
            print(
                f"  base={info['base_commit'][:10]} target={info['target_commit'][:10]} "
                f"prod={len(info['prod_files'])} test={len(info['test_files'])}"
            )
            print(f"  bidirectional validation: {'PASS' if val['passed'] else 'FAIL'}")
            for issue in val["issues"]:
                print(f"  - {issue}")
        return 0 if val["passed"] else 1

    if args.format == "json":
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(f"Extracted: {info['case_id']} -> {info['case_dir']}")
        print(
            f"  base={info['base_commit'][:10]} target={info['target_commit'][:10]} "
            f"prod={len(info['prod_files'])} test={len(info['test_files'])}"
        )
    return 0


def _cmd_validate_cases(args: argparse.Namespace) -> int:
    tiers = _split_csv(args.tier)
    case_ids = _split_csv(args.case)
    cases = discover_cases(
        args.cases_dir,
        suite=args.suite,
        tiers=tiers or None,
        case_ids=case_ids or None,
    )
    if not cases:
        raise RunnerError("no benchmark cases matched the requested filters")

    results: list[dict[str, Any]] = []
    all_ok = True
    for disc in cases:
        res = validate_case_bidirectional(
            disc.case_dir,
            verify_target=args.verify_target,
            timeout_seconds=args.timeout,
        )
        results.append(res)
        if not res["passed"]:
            all_ok = False

    if args.format == "json":
        print(json.dumps({"passed": all_ok, "results": results}, ensure_ascii=False, indent=2))
    else:
        for res in results:
            b = res.get("base_hidden") or {}
            t = res.get("target_hidden") or {}
            status = "PASS" if res["passed"] else "FAIL"
            t_part = (
                f" | target={'PASS' if t.get('passed') else 'FAIL'}"
                f"({t.get('passed_count', 0)}/{t.get('total', 0)}, {t.get('duration_seconds', 0):.1f}s)"
                if t
                else ""
            )
            print(
                f"[{status}] {res['case_id']}: base={'FAIL' if not b.get('passed') else 'PASS'}"
                f"({b.get('passed_count', 0)}/{b.get('total', 0)}, {b.get('duration_seconds', 0):.1f}s){t_part}"
            )
            for issue in res["issues"]:
                print(f"    - {issue}")
        passed_cnt = sum(1 for r in results if r["passed"])
        print(f"\n校验完成：{passed_cnt}/{len(results)} 通过。")
    return 0 if all_ok else 1


# ---------------------------------------------------------------------------
# Argument parser construction
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="benchmark.py",
        description="AGY PDD 双轨基准测试与离线轨迹分析统一 CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # list
    p_list = sub.add_parser("list", help="列出全部基准用例、档位、标签与适用 Arm")
    p_list.add_argument("--suite", default=None, help="按套件标签过滤（如 smoke/core/discriminative/holdout/local-real/full）")
    p_list.add_argument("--tier", action="append", default=None, help="按档位过滤（支持 S,M,L,X 逗号分隔）")
    p_list.add_argument("--case", action="append", default=None, help="按用例 ID 过滤（支持逗号分隔）")
    p_list.add_argument("--cases-dir", default=str(DEFAULT_CASES_DIR), help="用例目录路径")
    p_list.add_argument("--format", choices=["table", "json"], default="table", help="输出格式")
    p_list.set_defaults(func=_cmd_list)

    # run
    p_run = sub.add_parser("run", help="端到端自动执行基准测试")
    p_run.add_argument("--suite", default=None, help="套件标签（如 smoke/core/discriminative/holdout/local-real/full）")
    p_run.add_argument("--tier", action="append", default=None, help="档位过滤（S,M,L,X）")
    p_run.add_argument("--case", action="append", default=None, help="指定用例 ID（可多次或逗号分隔）")
    p_run.add_argument("--arms", action="append", default=None, help="执行 Arm（如 baseline:neon-high,pdd:balanced）")
    p_run.add_argument("--baseline-model", default=None, help="覆盖基线模型/强度（如 neon-high 或 helium-high）")
    p_run.add_argument("--pdd-wrapper-model", default=None, help="覆盖 PDD CLI 外壳模型（如 helium-low；pdd:lean 默认 helium-low）")
    p_run.add_argument("--pdd-wrapper-agent", default=None, help="覆盖 PDD CLI 外壳 Agent（pdd:lean 且启用极简子 Agent 时默认 pdd-lean-launcher；传 none 关闭）")
    p_run.add_argument("--repeats", type=_positive_int, default=1, help="每组用例×Arm 重复次数")
    p_run.add_argument("--workers", "-j", type=_positive_int, default=1, help="并行执行工作线程数（建议 3–4 加速回归，默认 1 串行）")
    p_run.add_argument("--repo-path", default=None, help="外部仓库路径（插拔模式）")
    p_run.add_argument("--base-commit", default=None, help="外部仓库基准 Commit")
    p_run.add_argument("--timeout", type=_positive_float, default=None, help="单次执行超时秒数")
    p_run.add_argument("--agy-bin", default="agy", help="agy CLI 可执行文件路径")
    p_run.add_argument("--run-id", default=None, help="自定义运行批次 ID")
    p_run.add_argument("--runs-dir", default=str(DEFAULT_RUNS_DIR), help="运行产物目录")
    p_run.add_argument("--cases-dir", default=str(DEFAULT_CASES_DIR), help="用例目录路径")
    p_run.add_argument("--keep-workspaces", action="store_true", help="保留临时隔离工作区")
    p_run.set_defaults(func=_cmd_run)

    # prepare
    p_prep = sub.add_parser("prepare", help="仅初始化隔离靶场并输出 run_manifest.json（供 Desktop UI 接管）")
    p_prep.add_argument("--case", required=True, help="目标用例 ID")
    p_prep.add_argument("--arm", default="pdd:balanced", help="目标 Arm（如 pdd:balanced / baseline:neon-high）")
    p_prep.add_argument("--baseline-model", default=None, help="覆盖基线模型/强度")
    p_prep.add_argument("--pdd-wrapper-model", default=None, help="覆盖 PDD CLI 外壳模型（pdd:lean 默认 helium-low）")
    p_prep.add_argument("--pdd-wrapper-agent", default=None, help="覆盖 PDD CLI 外壳 Agent（pdd:lean 且启用极简子 Agent 时默认 pdd-lean-launcher；传 none 关闭）")
    p_prep.add_argument("--repo-path", default=None, help="外部仓库路径")
    p_prep.add_argument("--base-commit", default=None, help="外部仓库基准 Commit")
    p_prep.add_argument("--timeout", type=_positive_int, default=None, help="执行超时秒数")
    p_prep.add_argument("--repeat-index", type=_non_negative_int, default=0, help="重复序号")
    p_prep.add_argument("--run-dir", default=None, help="自定义输出目录")
    p_prep.add_argument("--runs-dir", default=str(DEFAULT_RUNS_DIR), help="运行产物根目录")
    p_prep.add_argument("--cases-dir", default=str(DEFAULT_CASES_DIR), help="用例目录路径")
    p_prep.add_argument("--format", choices=["text", "json"], default="text", help="输出格式")
    p_prep.set_defaults(func=_cmd_prepare)

    # grade
    p_grade = sub.add_parser("grade", help="对已执行完成的工作区进行客观验收与轨迹归因")
    p_grade.add_argument("--manifest", default=None, help="run_manifest.json 路径")
    p_grade.add_argument("--run-dir", default=None, help="包含 run_manifest.json 的目录")
    p_grade.add_argument("--workspace", default=None, help="覆盖待评分工作区路径")
    p_grade.add_argument("--conversation-id", default=None, help="显式指定主会话 ID")
    p_grade.add_argument("--brain-dir", default=None, help="自定义 Antigravity brain 目录")
    p_grade.add_argument("--timeout", type=_positive_int, default=None, help="隐藏测试超时秒数")
    p_grade.add_argument("--format", choices=["text", "json"], default="text", help="输出格式")
    p_grade.set_defaults(func=_cmd_grade)

    # analyze
    p_an = sub.add_parser("analyze", help="离线分析本机历史轨迹或单次运行")
    p_an.add_argument("--local", action="store_true", help="扫描本机 Antigravity 历史 transcript")
    p_an.add_argument("--recent", type=_non_negative_int, default=None, help="仅分析最近 N 个会话")
    p_an.add_argument("--since", default=None, help="起始时间（ISO 或 7d/24h/today）")
    p_an.add_argument("--until", default=None, help="结束时间（ISO 或相对窗口）")
    p_an.add_argument("--split-by", choices=["version", "tier", "usage"], default="version", help="分组维度")
    p_an.add_argument("--format", choices=["markdown", "json"], default="markdown", help="输出格式")
    p_an.add_argument("--exclude-benchmarks", action="store_true", help="过滤基准跑批会话（ledgerflow 基准任务）")
    p_an.add_argument("--no-group-children", action="store_true", help="关闭父子会话树归并，按单会话平铺统计")
    p_an.add_argument("--brain-dir", default=None, help="自定义 Antigravity brain 目录")
    p_an.add_argument("--conversation-id", default=None, help="单次分析指定会话 ID")
    p_an.add_argument("--state", default=None, help="单次分析指定 state.json 路径")
    p_an.set_defaults(func=_cmd_analyze)

    # compare
    p_cmp = sub.add_parser("compare", help="对比两次运行、快照与新运行、同次双 Arm 或前后 transcript.jsonl")
    p_cmp.add_argument("--before", required=True, help="基线源（summary.json / run 目录 / snapshot.json / transcript.jsonl）")
    p_cmp.add_argument("--after", required=True, help="候选源（summary.json / run 目录 / snapshot.json / transcript.jsonl）")
    p_cmp.add_argument("--before-arm", default=None, help="筛选基线 Arm")
    p_cmp.add_argument("--after-arm", default=None, help="筛选候选 Arm")
    p_cmp.add_argument("--format", choices=["markdown", "json"], default="markdown", help="输出格式")
    p_cmp.set_defaults(func=_cmd_compare)

    # snapshot
    p_snap = sub.add_parser("snapshot", help="将运行结果彻底脱敏固化为版本控制基线快照")
    p_snap.add_argument("--run", required=True, help="源 run 目录或 summary.json 路径")
    p_snap.add_argument("--name", required=True, help="快照名称（写入 benchmarks/baselines/<name>.{json,md}）")
    p_snap.add_argument("--baselines-dir", default=str(DEFAULT_BASELINES_DIR), help="快照输出目录")
    p_snap.set_defaults(func=_cmd_snapshot)

    # extract-local-case
    p_ext = sub.add_parser("extract-local-case", help="从本地真实 Git 仓库历史提交自动提取外仓重放用例")
    p_ext.add_argument("--repo", required=True, help="本地 Git 仓库路径")
    p_ext.add_argument("--commit", required=True, help="目标提交 SHA（自动取其父提交为 base_commit）")
    p_ext.add_argument("--case-id", required=True, help="生成的用例 ID")
    p_ext.add_argument("--title", default=None, help="用例标题")
    p_ext.add_argument("--tier", choices=["S", "M", "L"], default="M", help="预期档位")
    p_ext.add_argument("--kind", choices=["feature", "bugfix", "refactor"], default="feature", help="用例类型")
    p_ext.add_argument("--test-cmd", action="append", required=True, help="隐藏验证命令（可重复传入）")
    p_ext.add_argument("--standards-cmd", action="append", default=None, help="可选静态契约检查命令（可重复传入）")
    p_ext.add_argument("--parser", choices=["auto", "junit", "go_test", "pytest", "node_tap", "exit_code"], default="auto", help="测试输出解析器")
    p_ext.add_argument("--suite-tag", action="append", default=None, help="套件标签（默认 local-real）")
    p_ext.add_argument("--symlink", action="append", default=None, help="只读软链路径（如 node_modules,.venv）")
    p_ext.add_argument("--env", action="append", default=None, help="环境变量 KEY=VALUE（可重复传入）")
    p_ext.add_argument("--repo-path-spec", default=None, help="写入 case.json 的 repo_path 表达式（如 ${WORKSPACE_ROOT}/repo）")
    p_ext.add_argument("--output-dir", default=str(REPO_ROOT / "benchmarks" / "local_cases"), help="输出目录（默认 gitignored benchmarks/local_cases）")
    p_ext.add_argument("--timeout", type=_positive_int, default=900, help="用例执行超时秒数")
    p_ext.add_argument("--hidden-timeout", type=_positive_int, default=180, help="隐藏测试超时秒数")
    p_ext.add_argument("--verify", action="store_true", help="提取后立即执行双向 0-Token 验证（base 必失败、target 必通过）")
    p_ext.add_argument("--format", choices=["text", "json"], default="text", help="输出格式")
    p_ext.set_defaults(func=_cmd_extract_local_case)

    # validate-cases
    p_val = sub.add_parser("validate-cases", help="对基准用例执行 0-Token 初始失败/目标通过双向验证")
    p_val.add_argument("--cases-dir", default=str(DEFAULT_CASES_DIR), help="用例目录路径")
    p_val.add_argument("--suite", default=None, help="按套件标签过滤")
    p_val.add_argument("--tier", action="append", default=None, help="按档位过滤")
    p_val.add_argument("--case", action="append", default=None, help="按用例 ID 过滤")
    p_val.add_argument("--verify-target", action="store_true", help="对外仓用例额外验证 target_commit 必然通过")
    p_val.add_argument("--timeout", type=_positive_int, default=180, help="单用例隐藏验证超时秒数")
    p_val.add_argument("--format", choices=["text", "json"], default="text", help="输出格式")
    p_val.set_defaults(func=_cmd_validate_cases)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (
        RunnerError,
        GraderError,
        ReporterError,
        RepoAdapterError,
        SchemaValidationError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
