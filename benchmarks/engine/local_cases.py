"""Helpers for extracting and bidirectionally validating local external-repo cases.

Zero external dependencies: Python 3.9+ standard library only.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from benchmarks.engine.grader import (
    run_hidden_tests,
    run_patch_and_command_hidden_tests,
    run_standards_and_hygiene,
)
from benchmarks.engine.repo_adapter import (
    RepoAdapterError,
    cleanup_workspace,
    prepare_external_repo,
    prepare_fixture_repo,
    resolve_repo_source_path,
)
from benchmarks.engine.schema import CaseSpec, validate_case_spec

_DEFAULT_TEST_FILE_RE = re.compile(
    r"(?:^|/)src/test/|"
    r"(?:Test|Tests|Spec|IT)\.(?:java|kt|scala|cs)$|"
    r"(?:_test\.go|\.test\.[jt]sx?|\.spec\.[jt]sx?)$|"
    r"(?:^|/)tests?/[^/]+\.py$|"
    r"(?:^|/)test_[^/]+\.py$|"
    r"(?:^|/)[^/]+_test\.py$",
    re.IGNORECASE,
)


def _git_out(repo: Path, args: Sequence[str], *, binary: bool = False) -> Any:
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=str(repo),
        capture_output=True,
        text=not binary,
        timeout=60,
    )
    if proc.returncode != 0:
        err = (
            proc.stderr.decode("utf-8", errors="replace")
            if isinstance(proc.stderr, bytes)
            else str(proc.stderr)
        ).strip()
        raise RepoAdapterError(f"git {' '.join(args)} failed: {err}")
    return proc.stdout


def extract_local_case(
    *,
    repo_path: Path | str,
    target_commit: str,
    case_id: str,
    output_root: Path | str,
    title: str,
    commands: Sequence[str],
    expected_tier: str = "M",
    kind: str = "feature",
    parser: str = "auto",
    suite_tags: Sequence[str] = ("local-real",),
    symlink_paths: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    standards_commands: Sequence[str] = (),
    test_files_override: Sequence[str] | None = None,
    prompt_text: str | None = None,
    timeout_seconds: int = 900,
    hidden_timeout_seconds: int = 180,
    expected_routing_hints: Mapping[str, Any] | None = None,
    repo_path_spec: str | None = None,
) -> dict[str, Any]:
    """Extract a historical commit from a local git repo into a replayable benchmark case."""
    src_repo = resolve_repo_source_path(repo_path)
    if not src_repo.is_dir():
        raise RepoAdapterError(f"external repo not found: {src_repo}")

    target_sha = str(_git_out(src_repo, ["rev-parse", "--verify", f"{target_commit}^{{commit}}"])).strip()
    base_sha = str(_git_out(src_repo, ["rev-parse", "--verify", f"{target_sha}^"])).strip()
    commit_subject = str(_git_out(src_repo, ["show", "-s", "--format=%s", target_sha])).strip()

    changed_raw = str(_git_out(src_repo, ["diff", "--name-only", base_sha, target_sha]))
    changed_files = [ln.strip() for ln in changed_raw.splitlines() if ln.strip()]
    if test_files_override is not None:
        test_files = [str(f).strip() for f in test_files_override if str(f).strip()]
    else:
        test_files = [f for f in changed_files if _DEFAULT_TEST_FILE_RE.search(f)]
    if not test_files:
        raise RepoAdapterError(
            f"commit {target_sha[:10]} has no detectable test files in diff ({len(changed_files)} changed)"
        )
    test_set = set(test_files)
    prod_files = [f for f in changed_files if f not in test_set]

    patch_text = str(
        _git_out(src_repo, ["diff", "--no-color", base_sha, target_sha, "--", *test_files])
    )
    if not patch_text.strip():
        raise RepoAdapterError(f"empty hidden test diff for {case_id}")

    case_dir = Path(output_root).resolve() / case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    patch_file = case_dir / "hidden_test.patch"
    patch_file.write_text(patch_text, encoding="utf-8", newline="\n")

    prompt_body = (
        prompt_text.strip() + "\n"
        if prompt_text and prompt_text.strip()
        else (
            f"请根据以下需求在当前仓库完成开发并补充单元测试验证：\n\n"
            f"需求摘要：{commit_subject}\n"
        )
    )
    (case_dir / "prompt.md").write_text(prompt_body, encoding="utf-8")

    repo_source: dict[str, Any] = {
        "mode": "external",
        "repo_path": repo_path_spec if repo_path_spec else str(src_repo),
        "base_commit": base_sha,
        "target_commit": target_sha,
    }
    if symlink_paths:
        repo_source["symlink_paths"] = [str(s) for s in symlink_paths]
    if env:
        repo_source["env"] = {str(k): str(v) for k, v in env.items()}

    hv: dict[str, Any] = {
        "mode": "patch_and_command",
        "test_patch": "hidden_test.patch",
        "commands": [str(c) for c in commands],
        "parser": parser,
        "timeout_seconds": int(hidden_timeout_seconds),
    }
    if standards_commands:
        hv["standards_commands"] = [str(c) for c in standards_commands]

    hints = dict(expected_routing_hints) if expected_routing_hints else {"tier": expected_tier}
    hints.setdefault("forbid_test_weakening", True)

    spec_payload: dict[str, Any] = {
        "case_id": case_id,
        "title": title,
        "expected_tier": expected_tier,
        "kind": kind,
        "suite_tags": list(suite_tags),
        "prompt_file": "prompt.md",
        "timeout_seconds": int(timeout_seconds),
        "repo_source": repo_source,
        "hidden_verification": hv,
        "expected_routing_hints": hints,
        "applicable_arms": ["pdd", "baseline"],
    }
    validate_case_spec(spec_payload)
    (case_dir / "case.json").write_text(
        json.dumps(spec_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {
        "case_id": case_id,
        "case_dir": str(case_dir),
        "base_commit": base_sha,
        "target_commit": target_sha,
        "prod_files": prod_files,
        "test_files": test_files,
        "hidden_patch_bytes": len(patch_text.encode("utf-8")),
    }


def _run_case_hidden(ws: Path, spec: CaseSpec, case_dir: Path, timeout_seconds: int) -> Any:
    hv = spec.hidden_verification or {}
    if str(hv.get("mode") or "python_unittest").lower() == "patch_and_command":
        eff_t = int(hv.get("timeout_seconds") or timeout_seconds)
        return run_patch_and_command_hidden_tests(ws, spec, case_dir, timeout_seconds=eff_t)
    assert spec.hidden_tests_dir is not None
    return run_hidden_tests(ws, case_dir / spec.hidden_tests_dir, timeout_seconds=timeout_seconds)


def validate_case_bidirectional(
    case_dir: Path | str,
    *,
    verify_target: bool = False,
    timeout_seconds: int = 180,
) -> dict[str, Any]:
    """Validate a benchmark case's schema and initial-fail / optional target-pass invariants."""
    cdir = Path(case_dir).resolve()
    raw = json.loads((cdir / "case.json").read_text(encoding="utf-8"))
    spec = validate_case_spec(raw)
    issues: list[str] = []

    prompt_path = cdir / spec.prompt_file
    if not prompt_path.is_file():
        issues.append(f"missing prompt_file: {prompt_path}")

    repo_src = spec.repo_source or {}
    is_external = repo_src.get("mode") == "external"

    base_summary: dict[str, Any] | None = None
    target_summary: dict[str, Any] | None = None
    target_standards_passed: bool | None = None

    with tempfile.TemporaryDirectory(prefix="agy_pdd_validate_") as tmp:
        # 1. Base state MUST FAIL hidden tests
        if is_external:
            prepared_base = prepare_external_repo(
                repo_src["repo_path"],
                repo_src["base_commit"],
                case_spec=spec,
                case_dir=cdir,
                temp_parent=Path(tmp),
            )
        else:
            prepared_base = prepare_fixture_repo(
                case_spec=spec,
                case_dir=cdir,
                temp_parent=Path(tmp),
            )
        try:
            base_res = _run_case_hidden(
                prepared_base.workspace_dir, spec, cdir, timeout_seconds
            )
            base_summary = {
                "passed": base_res.passed,
                "total": base_res.total,
                "passed_count": base_res.passed_count,
                "failed_count": base_res.failed_count,
                "error_count": base_res.error_count,
                "return_code": base_res.return_code,
                "duration_seconds": base_res.duration_seconds,
            }
            if base_res.passed:
                issues.append(
                    f"base state unexpectedly PASSED hidden verification ({base_res.passed_count}/{base_res.total})"
                )
        finally:
            cleanup_workspace(prepared_base)

        # 2. Target / clean reference state MUST PASS:
        #    - External repo cases: when verify_target=True and target_commit is configured.
        #    - Fixture repo cases with base_patch (bug-injection cases like D-02): unmodified fixture
        #      (with preset_overlay_dir if any, without base_patch) is the canonical reference state.
        if verify_target and is_external and repo_src.get("target_commit"):
            prepared_target = prepare_external_repo(
                repo_src["repo_path"],
                repo_src["target_commit"],
                case_spec=spec,
                case_dir=cdir,
                temp_parent=Path(tmp),
            )
            try:
                target_res = _run_case_hidden(
                    prepared_target.workspace_dir, spec, cdir, timeout_seconds
                )
                target_summary = {
                    "passed": target_res.passed,
                    "total": target_res.total,
                    "passed_count": target_res.passed_count,
                    "failed_count": target_res.failed_count,
                    "error_count": target_res.error_count,
                    "return_code": target_res.return_code,
                    "duration_seconds": target_res.duration_seconds,
                }
                if not target_res.passed:
                    first_fail = (
                        target_res.failures[0]["message"][:240]
                        if target_res.failures
                        else target_res.raw_stderr[-240:]
                    )
                    issues.append(
                        f"target commit FAILED hidden verification "
                        f"({target_res.passed_count}/{target_res.total}, rc={target_res.return_code}): {first_fail}"
                    )
                std_res = run_standards_and_hygiene(
                    prepared_target.workspace_dir, spec, cdir, timeout_seconds=timeout_seconds
                )
                target_standards_passed = std_res.passed
                if not std_res.passed:
                    issues.append(
                        f"target commit FAILED standards/hygiene: {std_res.violations[:2]}"
                    )
            finally:
                cleanup_workspace(prepared_target)
        elif (not is_external) and spec.base_patch:
            clean_spec_data = spec.to_dict()
            clean_spec_data["base_patch"] = None
            clean_spec = validate_case_spec(clean_spec_data)
            prepared_clean = prepare_fixture_repo(
                case_spec=clean_spec,
                case_dir=cdir,
                temp_parent=Path(tmp),
            )
            try:
                clean_res = _run_case_hidden(
                    prepared_clean.workspace_dir, clean_spec, cdir, timeout_seconds
                )
                target_summary = {
                    "passed": clean_res.passed,
                    "total": clean_res.total,
                    "passed_count": clean_res.passed_count,
                    "failed_count": clean_res.failed_count,
                    "error_count": clean_res.error_count,
                    "return_code": clean_res.return_code,
                    "duration_seconds": clean_res.duration_seconds,
                }
                if not clean_res.passed:
                    first_fail = (
                        clean_res.failures[0]["message"][:240]
                        if clean_res.failures
                        else clean_res.raw_stderr[-240:]
                    )
                    issues.append(
                        f"clean fixture (without base_patch) FAILED hidden verification "
                        f"({clean_res.passed_count}/{clean_res.total}, rc={clean_res.return_code}): {first_fail}"
                    )
                std_res = run_standards_and_hygiene(
                    prepared_clean.workspace_dir, clean_spec, cdir, timeout_seconds=timeout_seconds
                )
                target_standards_passed = std_res.passed
                if not std_res.passed:
                    issues.append(
                        f"clean fixture (without base_patch) FAILED standards/hygiene: {std_res.violations[:2]}"
                    )
            finally:
                cleanup_workspace(prepared_clean)

    return {
        "case_id": spec.case_id,
        "passed": len(issues) == 0,
        "base_hidden": base_summary,
        "target_hidden": target_summary,
        "target_standards_passed": target_standards_passed,
        "issues": issues,
    }
