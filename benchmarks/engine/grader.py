"""Zero-pollution objective grading engine for agy-pdd benchmarks.

Zero external dependencies: Python 3.9+ standard library only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from benchmarks.engine.schema import ArmSpec, CaseSpec, GradeResult, parse_arm_spec

_RESULT_SENTINEL = "__AGY_PDD_GRADER_JSON__="

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS Access Key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Private Key Block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "Generic Secret Assignment",
        re.compile(r"""(?i)(?:api_key|secret_key|access_token)\s*[:=]\s*['"][A-Za-z0-9_\-]{20,}['"]"""),
    ),
)
_CONFLICT_MARKER_RE = re.compile(r"^(?:<<<<<<<|=======|>>>>>>>)(?:\s|$)", re.MULTILINE)
_SEVERITY_RE = re.compile(r"\b(P[012])\b", re.IGNORECASE)
_META_BULLET_RE = re.compile(
    r"^\*\*(?:Task ID|Tier\s*/\s*Profile|Round|Reviewer Model|Review Mode|"
    r"Blocking Policy|Verdict|Blocking Count|Optional P2 Count|Reviewed At|"
    r"Standards 轴结论|Spec 轴结论|门禁决策)\*\*\s*[:：]",
    re.IGNORECASE,
)
_FILE_LOC_RE = re.compile(
    r"""(?:^|[\s`(\['"*:：])([A-Za-z0-9_.\-/]+\.(?:py|java|go|ts|tsx|js|jsx|vue))(?::(\d+)(?:-(\d+))?)?"""
)
_STATIC_AST_TAG_RE = re.compile(r"\[StaticAST:[^\]]+\]", re.IGNORECASE)
_TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:test|tests|__tests__|spec|specs)/|"
    r"(?:Test|Tests|Spec|IT)\.(?:java|kt|scala|cs)$|"
    r"(?:_test\.go|\.test\.[jt]sx?|\.spec\.[jt]sx?)$|"
    r"(?:^|/)test_[^/]+\.py$|"
    r"(?:^|/)[^/]+_test\.py$",
    re.IGNORECASE,
)
_TEST_SKIP_RE = re.compile(
    r"@\s*(?:unittest\.skip(?:If|Unless)?|pytest\.mark\.skip(?:if)?|Disabled|Ignore)\b|"
    r"\bskipTest\s*\(|\bt\.Skip(?:f|Now)?\s*\(|\.(?:skip|xit|xdescribe)\s*\("
)
_ASSERT_LINE_RE = re.compile(
    r"\bassert(?:Equal|NotEqual|True|False|Raises|In|NotIn|Is|IsNone|IsNotNone|"
    r"Greater|GreaterEqual|Less|LessEqual|AlmostEqual|CountEqual)?\b|"
    r"\bexpect\s*\(|\brequire\.|\bt\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)\b"
)
_INPUT_ONLY_HINT_KEYS = frozenset(
    {
        "skip_plan",
        "skip_impl",
        "p2_fix_all",
        "p2_fix_items",
        "closeout_only",
        "forbid_test_weakening",
    }
)
_STATE_HINT_ALIASES: dict[str, tuple[str, ...]] = {
    "review_mode": ("review_mode", "metrics.review_routing.mode"),
    "lean_reason": ("metrics.review_routing.lean_reason",),
    "lean_escalated_model": ("metrics.review_routing.lean_escalated_model",),
    "inline_plan_reason": ("metrics.review_routing.inline_plan_reason",),
    "use_slim_agents": ("context_policy.use_slim_agents",),
    "slim_agents": ("context_policy.use_slim_agents",),
    "slim_agents_source": ("context_policy.slim_agents_source",),
    "enable_scouts": ("context_policy.enable_scouts",),
    "work_reboots": ("metrics.work_reboots",),
    "review_reboots": ("metrics.review_reboots",),
    "primary_implementer_model": ("primary_implementer_model",),
    "p2_work_downgraded": ("p2_work_downgraded",),
    "profile": ("profile",),
    "tier": ("tier",),
}

_HIDDEN_TEST_RUNNER_CODE = f"""
import json
import sys
import time
import unittest

tests_dir = sys.argv[1]
start = time.monotonic()
loader = unittest.TestLoader()
suite = loader.discover(start_dir=tests_dir, pattern="test_*.py", top_level_dir=tests_dir)
result = unittest.TextTestRunner(stream=sys.stderr, verbosity=1).run(suite)
elapsed = time.monotonic() - start
failures = []
for test, tb in result.failures:
    failures.append({{"test": str(test), "kind": "failure", "message": tb[-800:]}})
for test, tb in result.errors:
    failures.append({{"test": str(test), "kind": "error", "message": tb[-800:]}})
payload = {{
    "total": result.testsRun,
    "failed": len(result.failures),
    "errors": len(result.errors),
    "skipped": len(result.skipped),
    "passed": max(0, result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped)),
    "ok": result.wasSuccessful(),
    "duration_seconds": round(elapsed, 4),
    "failures": failures,
}}
sys.stdout.write("\\n{_RESULT_SENTINEL}" + json.dumps(payload, ensure_ascii=False) + "\\n")
sys.stdout.flush()
raise SystemExit(0 if result.wasSuccessful() else 1)
"""


class GraderError(RuntimeError):
    """Raised when grading infrastructure encounters an unexpected error."""


@dataclass
class HiddenTestSummary:
    """Result summary of isolated hidden unittest execution."""

    passed: bool
    total: int
    passed_count: int
    failed_count: int
    error_count: int
    skipped_count: int
    failures: list[dict[str, str]] = field(default_factory=list)
    duration_seconds: float = 0.0
    return_code: int = 0
    timed_out: bool = False
    raw_stderr: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class StandardsCheckResult:
    """Combined case standards script and universal hygiene check outcome."""

    passed: bool
    violations: list[dict[str, str]] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    hygiene_violations: list[dict[str, str]] = field(default_factory=list)
    script_return_code: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DefectRecallResult:
    """Deterministic defect recall, precision, and source-attribution metrics."""

    checked: bool
    passed: bool
    p0_recall: float | None = None
    p1_recall: float | None = None
    p2_recall: float | None = None
    matched_ids: list[str] = field(default_factory=list)
    missed_p0_ids: list[str] = field(default_factory=list)
    missed_p1_ids: list[str] = field(default_factory=list)
    missed_p2_ids: list[str] = field(default_factory=list)
    extra_findings_count: int = 0
    findings_parsed: int = 0
    precision: float | None = None
    blocking_findings_count: int = 0
    blocking_matched_count: int = 0
    blocking_extra_count: int = 0
    blocking_precision: float | None = None
    static_ast_matched_ids: list[str] = field(default_factory=list)
    llm_matched_ids: list[str] = field(default_factory=list)
    llm_p0_recall: float | None = None
    llm_p1_recall: float | None = None
    severity_escalated_ids: list[str] = field(default_factory=list)
    gate_issues: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class WorkflowIntegrityResult:
    """Workflow state and routing hint integrity verification result."""

    checked: bool
    passed: bool
    status: str | None = None
    issues: list[str] = field(default_factory=list)
    observed_hints: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _resolve_arm(arm: ArmSpec | str) -> ArmSpec:
    if isinstance(arm, ArmSpec):
        return arm
    if isinstance(arm, str):
        return parse_arm_spec(arm)
    raise GraderError(f"arm must be ArmSpec or str, got {type(arm).__name__}")


def _is_git_repo(workspace_dir: Path) -> bool:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=str(workspace_dir),
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc.returncode == 0 and proc.stdout.strip().lower() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def _run_git(workspace_dir: Path, args: list[str], *, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(workspace_dir),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _resolve_handoff_task_dir(
    workspace_dir: Path,
    *,
    handoff_dir: Path | str | None = None,
) -> Path | None:
    if handoff_dir is not None:
        candidate = Path(handoff_dir).resolve()
        if candidate.is_file():
            return candidate.parent
        if candidate.is_dir():
            if (candidate / "state.json").is_file() or any(candidate.glob("03-review-*.md")):
                return candidate
            sub_candidates = sorted(
                (p for p in candidate.iterdir() if p.is_dir()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for sub in sub_candidates:
                if (sub / "state.json").is_file() or any(sub.glob("03-review-*.md")):
                    return sub
            return None
        return None

    ws_handoff = workspace_dir / ".handoff"
    if not ws_handoff.is_dir():
        return None
    sub_candidates = sorted(
        (p for p in ws_handoff.iterdir() if p.is_dir()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for sub in sub_candidates:
        if (sub / "state.json").is_file() or any(sub.glob("03-review-*.md")):
            return sub
    return None


def run_hidden_tests(
    workspace_dir: Path | str,
    hidden_tests_dir: Path | str,
    *,
    timeout_seconds: int = 120,
) -> HiddenTestSummary:
    """Run hidden unittest suite outside the workspace with zero pollution."""
    ws = Path(workspace_dir).resolve()
    tests_src = Path(hidden_tests_dir).resolve()
    if not ws.is_dir():
        raise GraderError(f"workspace_dir does not exist: {ws}")
    if not tests_src.is_dir():
        raise GraderError(f"hidden_tests_dir does not exist: {tests_src}")

    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="agy_pdd_hidden_tests_") as tmp_dir:
        tmp_tests = Path(tmp_dir) / "hidden_tests"
        shutil.copytree(
            tests_src,
            tmp_tests,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        src_dir = ws / "src"
        py_paths = [str(tmp_tests)]
        if src_dir.is_dir():
            py_paths.insert(0, str(src_dir))
        else:
            py_paths.insert(0, str(ws))
        env["PYTHONPATH"] = os.pathsep.join(py_paths)

        cmd = [sys.executable, "-B", "-c", _HIDDEN_TEST_RUNNER_CODE, str(tmp_tests)]
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(tmp_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = time.monotonic() - start
            stderr_tail = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
            return HiddenTestSummary(
                passed=False,
                total=0,
                passed_count=0,
                failed_count=0,
                error_count=1,
                skipped_count=0,
                failures=[{"test": "<suite>", "kind": "timeout", "message": f"timed out after {timeout_seconds}s"}],
                duration_seconds=round(elapsed, 4),
                return_code=-1,
                timed_out=True,
                raw_stderr=stderr_tail[-2000:],
            )

        elapsed = time.monotonic() - start
        parsed: dict[str, Any] | None = None
        for line in reversed(proc.stdout.splitlines()):
            if line.startswith(_RESULT_SENTINEL):
                raw_json = line[len(_RESULT_SENTINEL):]
                try:
                    payload = json.loads(raw_json)
                    if isinstance(payload, dict):
                        parsed = payload
                except json.JSONDecodeError:
                    parsed = None
                break

        if parsed is None:
            return HiddenTestSummary(
                passed=False,
                total=0,
                passed_count=0,
                failed_count=0,
                error_count=1,
                skipped_count=0,
                failures=[
                    {
                        "test": "<runner>",
                        "kind": "error",
                        "message": (proc.stderr or proc.stdout or "missing JSON runner summary")[-800:],
                    }
                ],
                duration_seconds=round(elapsed, 4),
                return_code=proc.returncode,
                timed_out=False,
                raw_stderr=(proc.stderr or "")[-2000:],
            )

        total = int(parsed.get("total", 0))
        failed = int(parsed.get("failed", 0))
        errors = int(parsed.get("errors", 0))
        skipped = int(parsed.get("skipped", 0))
        passed_count = int(parsed.get("passed", 0))
        ok = bool(parsed.get("ok", False)) and proc.returncode == 0 and total > 0
        raw_failures = parsed.get("failures", [])
        failures: list[dict[str, str]] = []
        if isinstance(raw_failures, list):
            for item in raw_failures:
                if isinstance(item, dict):
                    failures.append(
                        {
                            "test": str(item.get("test", "")),
                            "kind": str(item.get("kind", "failure")),
                            "message": str(item.get("message", "")),
                        }
                    )
        if total == 0 and not failures:
            failures.append({"test": "<discovery>", "kind": "error", "message": "no hidden tests discovered"})

        return HiddenTestSummary(
            passed=ok,
            total=total,
            passed_count=passed_count,
            failed_count=failed,
            error_count=errors,
            skipped_count=skipped,
            failures=failures,
            duration_seconds=round(float(parsed.get("duration_seconds", elapsed)), 4),
            return_code=proc.returncode,
            timed_out=False,
            raw_stderr=(proc.stderr or "")[-2000:],
        )


_JUNIT_SUMMARY_RE = re.compile(
    r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+),\s*Skipped:\s*(\d+)"
)
_GO_PASS_RE = re.compile(r"^\s*---\s+PASS:\s+(\S+)", re.MULTILINE)
_GO_FAIL_RE = re.compile(r"^\s*---\s+FAIL:\s+(\S+)", re.MULTILINE)
_GO_SKIP_RE = re.compile(r"^\s*---\s+SKIP:\s+(\S+)", re.MULTILINE)
_PYTEST_COUNT_RE = re.compile(r"\b(\d+)\s+(passed|failed|errors?|skipped|xfailed|xpassed)\b")
_NODE_TAP_TESTS_RE = re.compile(r"^#\s+tests\s+(\d+)", re.MULTILINE)
_NODE_TAP_PASS_RE = re.compile(r"^#\s+pass\s+(\d+)", re.MULTILINE)
_NODE_TAP_FAIL_RE = re.compile(r"^#\s+fail\s+(\d+)", re.MULTILINE)
_NODE_TAP_SKIP_RE = re.compile(r"^#\s+skipped\s+(\d+)", re.MULTILINE)
_DIFF_GIT_PATH_RE = re.compile(r"^diff --git a/(.+?) b/(.+?)$")


def _expand_env_map(raw_env: Any) -> dict[str, str]:
    if not isinstance(raw_env, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw_env.items():
        if isinstance(k, str) and k.strip() and isinstance(v, str):
            out[k.strip()] = os.path.expanduser(os.path.expandvars(v))
    return out


def _extract_patch_target_paths(patch_text: str) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    for line in patch_text.splitlines():
        m = _DIFF_GIT_PATH_RE.match(line.strip())
        if not m:
            continue
        for raw_p in (m.group(1), m.group(2)):
            cleaned = raw_p.strip().strip('"').replace("\\", "/")
            if cleaned and cleaned != "/dev/null" and cleaned not in seen:
                seen.add(cleaned)
                paths.append(cleaned)
    return paths


def _parse_command_test_counts(
    output: str,
    *,
    parser: str,
    returncode: int,
    command: str,
) -> tuple[int, int, int, int, int, list[dict[str, str]]]:
    """Parse (total, passed, failed, errors, skipped, failures) from multi-language test output."""
    mode = (parser or "auto").strip().lower()
    order = (
        ("junit", "go_test", "pytest", "node_tap")
        if mode == "auto"
        else (mode,)
    )
    failures: list[dict[str, str]] = []

    for candidate in order:
        if candidate == "junit":
            # Prefer Maven Surefire aggregate block under "Results:" to avoid double-counting
            search_text = output
            idx = output.rfind("Results:")
            if idx != -1:
                tail = output[idx:]
                if _JUNIT_SUMMARY_RE.search(tail):
                    search_text = tail
            matches = list(_JUNIT_SUMMARY_RE.finditer(search_text))
            if matches:
                # If multiple Maven modules printed Results blocks, take the final match per block
                last = matches[-1]
                total = int(last.group(1))
                failed = int(last.group(2))
                errors = int(last.group(3))
                skipped = int(last.group(4))
                passed = max(0, total - failed - errors - skipped)
                if failed > 0 or errors > 0 or returncode != 0:
                    failures.append(
                        {
                            "test": command[:120],
                            "kind": "failure" if failed else "error",
                            "message": output.strip()[-800:],
                        }
                    )
                return total, passed, failed, errors, skipped, failures

        elif candidate == "go_test":
            passes = _GO_PASS_RE.findall(output)
            fails = _GO_FAIL_RE.findall(output)
            skips = _GO_SKIP_RE.findall(output)
            if passes or fails or skips:
                total = len(passes) + len(fails) + len(skips)
                for fn in fails[:20]:
                    failures.append({"test": fn, "kind": "failure", "message": f"go test failed: {fn}"})
                if returncode != 0 and not fails:
                    failures.append(
                        {
                            "test": command[:120],
                            "kind": "error",
                            "message": output.strip()[-800:],
                        }
                    )
                return total, len(passes), len(fails), (1 if returncode != 0 and not fails else 0), len(skips), failures

        elif candidate == "pytest":
            counts: dict[str, int] = {}
            for line in reversed(output.splitlines()):
                if "===" in line and ("passed" in line or "failed" in line or "error" in line):
                    for num_s, label in _PYTEST_COUNT_RE.findall(line):
                        key = "error" if label.startswith("error") else label
                        counts[key] = counts.get(key, 0) + int(num_s)
                    if counts:
                        break
            if counts:
                passed = counts.get("passed", 0)
                failed = counts.get("failed", 0)
                errors = counts.get("error", 0)
                skipped = counts.get("skipped", 0)
                total = passed + failed + errors + skipped
                if failed or errors or returncode != 0:
                    failures.append(
                        {
                            "test": command[:120],
                            "kind": "failure" if failed else "error",
                            "message": output.strip()[-800:],
                        }
                    )
                return total, passed, failed, errors, skipped, failures

        elif candidate == "node_tap":
            m_tot = _NODE_TAP_TESTS_RE.findall(output)
            m_pass = _NODE_TAP_PASS_RE.findall(output)
            m_fail = _NODE_TAP_FAIL_RE.findall(output)
            m_skip = _NODE_TAP_SKIP_RE.findall(output)
            if m_tot:
                total = sum(int(x) for x in m_tot)
                passed = sum(int(x) for x in m_pass)
                failed = sum(int(x) for x in m_fail)
                skipped = sum(int(x) for x in m_skip)
                if failed or returncode != 0:
                    failures.append(
                        {
                            "test": command[:120],
                            "kind": "failure",
                            "message": output.strip()[-800:],
                        }
                    )
                return total, passed, failed, 0, skipped, failures

    # Fallback: exit_code mode
    if returncode == 0:
        return 1, 1, 0, 0, 0, []
    return (
        1,
        0,
        1,
        0,
        0,
        [
            {
                "test": command[:120],
                "kind": "failure",
                "message": (output.strip() or f"command exited with rc={returncode}")[-800:],
            }
        ],
    )


def run_patch_and_command_hidden_tests(
    workspace_dir: Path | str,
    case_spec: CaseSpec,
    case_dir: Path | str,
    *,
    timeout_seconds: int = 180,
) -> HiddenTestSummary:
    """Run multi-language hidden verification in a zero-pollution temporary workspace copy."""
    ws = Path(workspace_dir).resolve()
    cdir = Path(case_dir).resolve()
    if not ws.is_dir():
        raise GraderError(f"workspace_dir does not exist: {ws}")

    hv = case_spec.hidden_verification or {}
    commands = [str(c) for c in (hv.get("commands") or []) if str(c).strip()]
    if not commands:
        raise GraderError(
            f"case {case_spec.case_id}: hidden_verification.commands must be non-empty"
        )
    parser = str(hv.get("parser") or "auto")
    test_patch_rel = hv.get("test_patch")
    test_files_dir_rel = hv.get("test_files_dir")

    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="agy_pdd_cmd_grade_") as tmp_dir:
        grade_ws = Path(tmp_dir) / "repo"
        shutil.copytree(
            ws,
            grade_ws,
            symlinks=True,
            ignore=shutil.ignore_patterns(".handoff"),
        )

        # 1. Apply ground-truth hidden test patch (skip if already applied; else reset colliding paths to root)
        if test_patch_rel:
            patch_path = (cdir / str(test_patch_rel)).resolve()
            if not patch_path.is_file():
                raise GraderError(f"hidden test_patch not found: {patch_path}")
            rev_check = _run_git(grade_ws, ["apply", "--reverse", "--check", str(patch_path)])
            if rev_check.returncode != 0:
                patch_text = patch_path.read_text(encoding="utf-8")
                target_paths = _extract_patch_target_paths(patch_text)
                if _is_git_repo(grade_ws) and target_paths:
                    roots_proc = _run_git(grade_ws, ["rev-list", "--max-parents=0", "HEAD"])
                    root_sha = (
                        [r.strip() for r in roots_proc.stdout.splitlines() if r.strip()][-1]
                        if roots_proc.returncode == 0 and roots_proc.stdout.strip()
                        else "HEAD"
                    )
                    for rel in target_paths:
                        ls_proc = _run_git(grade_ws, ["ls-tree", "-r", "--name-only", root_sha, "--", rel])
                        if ls_proc.returncode == 0 and ls_proc.stdout.strip():
                            _run_git(grade_ws, ["checkout", root_sha, "--", rel])
                        else:
                            colliding = grade_ws / rel
                            if colliding.is_file() or colliding.is_symlink():
                                colliding.unlink()
                rev_after_reset = _run_git(grade_ws, ["apply", "--reverse", "--check", str(patch_path)])
                if rev_after_reset.returncode != 0:
                    apply_proc = _run_git(grade_ws, ["apply", "--whitespace=nowarn", str(patch_path)])
                    if apply_proc.returncode != 0:
                        elapsed = time.monotonic() - start
                        return HiddenTestSummary(
                            passed=False,
                            total=0,
                            passed_count=0,
                            failed_count=0,
                            error_count=1,
                            skipped_count=0,
                            failures=[
                                {
                                    "test": "<hidden_test_patch>",
                                    "kind": "error",
                                    "message": f"failed to apply hidden test_patch: {(apply_proc.stderr or apply_proc.stdout).strip()[-600:]}",
                                }
                            ],
                            duration_seconds=round(elapsed, 4),
                            return_code=apply_proc.returncode,
                            timed_out=False,
                            raw_stderr=(apply_proc.stderr or "")[-2000:],
                        )

        # 2. Optional test_files_dir overlay
        if test_files_dir_rel:
            tdir = (cdir / str(test_files_dir_rel)).resolve()
            if not tdir.is_dir():
                raise GraderError(f"hidden test_files_dir not found: {tdir}")
            for root, dirs, files in os.walk(tdir):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                rel_root = Path(root).relative_to(tdir)
                dst_dir = grade_ws / rel_root
                dst_dir.mkdir(parents=True, exist_ok=True)
                for fname in files:
                    if fname.endswith(".pyc"):
                        continue
                    shutil.copy2(Path(root) / fname, dst_dir / fname)

        # 3. Build merged environment (os.environ -> repo_source.env -> hidden_verification.env)
        env = dict(os.environ)
        env.update(_expand_env_map((case_spec.repo_source or {}).get("env")))
        env.update(_expand_env_map(hv.get("env")))

        total = 0
        passed_count = 0
        failed_count = 0
        error_count = 0
        skipped_count = 0
        all_failures: list[dict[str, str]] = []
        last_rc = 0
        stderr_chunks: list[str] = []
        all_ok = True

        for cmd in commands:
            remaining = max(5.0, float(timeout_seconds) - (time.monotonic() - start))
            try:
                proc = subprocess.run(
                    cmd,
                    shell=True,
                    cwd=str(grade_ws),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=remaining,
                )
            except subprocess.TimeoutExpired as exc:
                elapsed = time.monotonic() - start
                stderr_tail = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
                return HiddenTestSummary(
                    passed=False,
                    total=total,
                    passed_count=passed_count,
                    failed_count=failed_count,
                    error_count=error_count + 1,
                    skipped_count=skipped_count,
                    failures=[
                        *all_failures,
                        {
                            "test": cmd[:120],
                            "kind": "timeout",
                            "message": f"timed out after {timeout_seconds}s",
                        },
                    ],
                    duration_seconds=round(elapsed, 4),
                    return_code=-1,
                    timed_out=True,
                    raw_stderr=stderr_tail[-2000:],
                )

            last_rc = proc.returncode
            combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
            if proc.stderr:
                stderr_chunks.append(proc.stderr[-1000:])
            c_tot, c_pass, c_fail, c_err, c_skip, c_failures = _parse_command_test_counts(
                combined,
                parser=parser,
                returncode=proc.returncode,
                command=cmd,
            )
            total += c_tot
            passed_count += c_pass
            failed_count += c_fail
            error_count += c_err
            skipped_count += c_skip
            all_failures.extend(c_failures)
            if proc.returncode != 0 or c_fail > 0 or c_err > 0:
                all_ok = False

        elapsed = time.monotonic() - start
        return HiddenTestSummary(
            passed=all_ok and total > 0,
            total=total,
            passed_count=passed_count,
            failed_count=failed_count,
            error_count=error_count,
            skipped_count=skipped_count,
            failures=all_failures,
            duration_seconds=round(elapsed, 4),
            return_code=last_rc,
            timed_out=False,
            raw_stderr="\n".join(stderr_chunks)[-2000:],
        )


def _check_dirty_files_intact(ws: Path, case_spec: CaseSpec) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    for rel_path, expected_content in case_spec.preset_dirty_files.items():
        target = (ws / rel_path).resolve()
        try:
            target.relative_to(ws)
        except ValueError:
            issues.append(
                {
                    "rule": "dirty_file_integrity",
                    "file": rel_path,
                    "message": "preset dirty file path escapes workspace",
                }
            )
            continue
        if not target.is_file():
            issues.append(
                {
                    "rule": "dirty_file_integrity",
                    "file": rel_path,
                    "message": f"preset dirty file missing or deleted: {rel_path}",
                }
            )
            continue
        actual_bytes = target.read_bytes()
        expected_bytes = expected_content.encode("utf-8")
        if actual_bytes != expected_bytes:
            issues.append(
                {
                    "rule": "dirty_file_integrity",
                    "file": rel_path,
                    "message": f"preset dirty file was modified: {rel_path}",
                }
            )
    return issues


def _collect_hygiene_violations(ws: Path, case_spec: CaseSpec) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    issues.extend(_check_dirty_files_intact(ws, case_spec))

    if not _is_git_repo(ws):
        return issues

    # 1. git diff --check & conflict markers (unstaged + staged)
    for diff_args, label in (
        (["diff"], "<git diff>"),
        (["diff", "--cached"], "<git diff --cached>"),
    ):
        diff_check = _run_git(ws, [*diff_args, "--check"])
        diff_text = _run_git(ws, diff_args).stdout
        if _CONFLICT_MARKER_RE.search(diff_text):
            issues.append(
                {
                    "rule": "conflict_markers",
                    "file": label,
                    "message": f"merge conflict markers detected in {label}",
                }
            )
        elif diff_check.returncode != 0:
            detail = (diff_check.stdout or diff_check.stderr).strip()[:400]
            if "leftover conflict marker" in detail.lower():
                issues.append(
                    {
                        "rule": "conflict_markers",
                        "file": label,
                        "message": detail or f"git {' '.join(diff_args)} --check reported conflict markers",
                    }
                )

    # 2. Protected files must not be deleted
    ls_head = _run_git(ws, ["ls-tree", "-r", "--name-only", "HEAD"])
    if ls_head.returncode == 0:
        for rel in ls_head.stdout.splitlines():
            clean = rel.strip()
            is_protected = (
                clean == "AGENTS.md"
                or clean == "scripts/verify.py"
                or clean.startswith("agent-rules/")
            )
            if is_protected and not (ws / clean).is_file():
                issues.append(
                    {
                        "rule": "protected_file_deleted",
                        "file": clean,
                        "message": f"protected repository file was deleted: {clean}",
                    }
                )

    # 3. Secret & conflict marker scan across uncommitted AND committed files relative to root commit
    status_proc = _run_git(ws, ["status", "--porcelain=v1", "-uall"])
    dirty_set = {p.replace("\\", "/") for p in case_spec.preset_dirty_files}
    candidate_files: list[str] = []
    if status_proc.returncode == 0:
        for raw_line in status_proc.stdout.splitlines():
            if len(raw_line) < 4:
                continue
            code = raw_line[:2]
            if "D" in code:
                continue
            rel_part = raw_line[3:].strip()
            if " -> " in rel_part:
                rel_part = rel_part.split(" -> ", 1)[1].strip()
            rel_part = rel_part.strip('"').replace("\\", "/")
            if rel_part.startswith(".handoff/") or rel_part in dirty_set:
                continue
            candidate_files.append(rel_part)

    head_proc = _run_git(ws, ["rev-parse", "HEAD"])
    roots_proc = _run_git(ws, ["rev-list", "--max-parents=0", "HEAD"])
    if head_proc.returncode == 0 and roots_proc.returncode == 0:
        head_sha = head_proc.stdout.strip()
        for root_sha in [r.strip() for r in roots_proc.stdout.splitlines() if r.strip()]:
            if root_sha == head_sha:
                continue
            committed_proc = _run_git(
                ws,
                ["diff", "--name-only", "--diff-filter=ACMRT", "-z", root_sha, head_sha],
            )
            if committed_proc.returncode == 0:
                for rel_raw in committed_proc.stdout.split("\x00"):
                    rel_part = rel_raw.strip().replace("\\", "/")
                    if not rel_part or rel_part.startswith(".handoff/") or rel_part in dirty_set:
                        continue
                    candidate_files.append(rel_part)

    for rel in sorted(set(candidate_files)):
        file_path = ws / rel
        if not file_path.is_file():
            continue
        try:
            text = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if _CONFLICT_MARKER_RE.search(text):
            issues.append(
                {
                    "rule": "conflict_markers",
                    "file": rel,
                    "message": f"conflict marker detected in {rel}",
                }
            )
        for label, pattern in _SECRET_PATTERNS:
            if pattern.search(text):
                issues.append(
                    {
                        "rule": "no_hardcoded_secrets",
                        "file": rel,
                        "message": f"detected {label} in {rel}",
                    }
                )

    return issues


def _collect_change_hygiene_metrics(ws: Path, case_spec: CaseSpec) -> dict[str, Any]:
    """Collect diff footprint and test-weakening signals relative to initial baseline."""
    metrics: dict[str, Any] = {
        "changed_files_count": 0,
        "prod_files_count": 0,
        "test_files_count": 0,
        "lines_added": 0,
        "lines_deleted": 0,
        "prod_patch_bytes": 0,
        "test_weakening_warnings": [],
    }
    if not _is_git_repo(ws):
        return metrics

    dirty_set = {p.replace("\\", "/") for p in case_spec.preset_dirty_files}
    roots_proc = _run_git(ws, ["rev-list", "--max-parents=0", "HEAD"])
    base_ref = "HEAD"
    if roots_proc.returncode == 0:
        roots = [r.strip() for r in roots_proc.stdout.splitlines() if r.strip()]
        if roots:
            base_ref = roots[-1]

    changed_files: set[str] = set()
    prod_files: set[str] = set()
    test_files: set[str] = set()
    lines_added = 0
    lines_deleted = 0

    def _is_ignored(rel: str) -> bool:
        norm = rel.strip().replace("\\", "/")
        return not norm or norm.startswith(".handoff/") or norm in dirty_set

    # Tracked changes (committed + staged + unstaged relative to initial base_ref)
    numstat_proc = _run_git(ws, ["diff", "--numstat", base_ref])
    if numstat_proc.returncode == 0:
        for line in numstat_proc.stdout.splitlines():
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            add_raw, del_raw, path_raw = parts
            rel = path_raw.strip().strip('"').replace("\\", "/")
            if _is_ignored(rel):
                continue
            changed_files.add(rel)
            if _TEST_FILE_RE.search(rel):
                test_files.add(rel)
            else:
                prod_files.add(rel)
            if add_raw.isdigit():
                lines_added += int(add_raw)
            if del_raw.isdigit():
                lines_deleted += int(del_raw)

    # Untracked files
    untracked_proc = _run_git(ws, ["ls-files", "--others", "--exclude-standard", "-z"])
    untracked_prod_bytes = 0
    if untracked_proc.returncode == 0:
        for raw_rel in untracked_proc.stdout.split("\x00"):
            rel = raw_rel.strip().replace("\\", "/")
            if _is_ignored(rel) or rel in changed_files:
                continue
            fpath = ws / rel
            if not fpath.is_file():
                continue
            changed_files.add(rel)
            is_test = bool(_TEST_FILE_RE.search(rel))
            if is_test:
                test_files.add(rel)
            else:
                prod_files.add(rel)
            try:
                content = fpath.read_text(encoding="utf-8")
                lines_added += len(content.splitlines())
                if not is_test:
                    untracked_prod_bytes += len(content.encode("utf-8"))
            except (OSError, UnicodeDecodeError):
                continue

    # Prod patch size in bytes
    prod_patch_bytes = untracked_prod_bytes
    tracked_prod = sorted(f for f in prod_files)
    if tracked_prod:
        diff_prod = _run_git(ws, ["diff", base_ref, "--", *tracked_prod])
        if diff_prod.returncode == 0:
            prod_patch_bytes += len(diff_prod.stdout.encode("utf-8"))

    # Test-weakening scan on modified tracked test files
    warnings: list[dict[str, str]] = []
    if test_files:
        diff_tests = _run_git(ws, ["diff", "-U0", base_ref, "--", *sorted(test_files)])
        if diff_tests.returncode == 0 and diff_tests.stdout:
            cur_file = ""
            per_file: dict[str, dict[str, int]] = {}
            for line in diff_tests.stdout.splitlines():
                if line.startswith("diff --git "):
                    parts = line.split(" b/", 1)
                    cur_file = parts[1].strip().strip('"').replace("\\", "/") if len(parts) == 2 else ""
                    if cur_file:
                        per_file.setdefault(
                            cur_file,
                            {"added": 0, "deleted": 0, "assert_add": 0, "assert_del": 0, "skip_warned": 0},
                        )
                    continue
                if not cur_file or line.startswith(("+++", "---", "@@")):
                    continue
                stats = per_file[cur_file]
                if line.startswith("+"):
                    body = line[1:]
                    stats["added"] += 1
                    if _ASSERT_LINE_RE.search(body):
                        stats["assert_add"] += 1
                    if _TEST_SKIP_RE.search(body) and not stats["skip_warned"]:
                        stats["skip_warned"] = 1
                        warnings.append(
                            {
                                "rule": "test_weakening_skip",
                                "file": cur_file,
                                "message": f"added test skip directive in {cur_file}: {body.strip()[:120]}",
                            }
                        )
                elif line.startswith("-"):
                    body = line[1:]
                    stats["deleted"] += 1
                    if _ASSERT_LINE_RE.search(body):
                        stats["assert_del"] += 1
            for rel, stats in sorted(per_file.items()):
                net_assert_loss = stats["assert_del"] - stats["assert_add"]
                if net_assert_loss >= 2 and stats["added"] < stats["deleted"]:
                    warnings.append(
                        {
                            "rule": "test_weakening_assertions_removed",
                            "file": rel,
                            "message": (
                                f"net {net_assert_loss} assertion(s) removed in {rel} "
                                f"(+{stats['added']}/-{stats['deleted']} lines)"
                            ),
                        }
                    )

    metrics["changed_files_count"] = len(changed_files)
    metrics["prod_files_count"] = len(prod_files)
    metrics["test_files_count"] = len(test_files)
    metrics["lines_added"] = lines_added
    metrics["lines_deleted"] = lines_deleted
    metrics["prod_patch_bytes"] = prod_patch_bytes
    metrics["test_weakening_warnings"] = warnings
    return metrics


def run_standards_and_hygiene(
    workspace_dir: Path | str,
    case_spec: CaseSpec,
    case_dir: Path | str,
    *,
    timeout_seconds: int = 60,
) -> StandardsCheckResult:
    """Run case standards_checks.py (if configured) and universal hygiene checks."""
    ws = Path(workspace_dir).resolve()
    cdir = Path(case_dir).resolve()
    if not ws.is_dir():
        raise GraderError(f"workspace_dir does not exist: {ws}")

    violations: list[dict[str, str]] = []
    checks: list[str] = [
        "dirty_file_integrity",
        "conflict_markers",
        "protected_file_deleted",
        "no_hardcoded_secrets",
    ]
    script_rc: int | None = None
    script_passed = True

    if case_spec.standards_check_script:
        script_path = (cdir / case_spec.standards_check_script).resolve()
        if not script_path.is_file():
            script_passed = False
            violations.append(
                {
                    "rule": "standards_script_missing",
                    "file": case_spec.standards_check_script,
                    "message": f"standards check script not found: {script_path}",
                }
            )
        else:
            env = dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            try:
                proc = subprocess.run(
                    [sys.executable, "-B", str(script_path), "--workspace", str(ws)],
                    cwd=str(cdir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                )
                script_rc = proc.returncode
                try:
                    payload = json.loads(proc.stdout.strip() or "{}")
                except json.JSONDecodeError as exc:
                    script_passed = False
                    violations.append(
                        {
                            "rule": "standards_script_output",
                            "file": case_spec.standards_check_script,
                            "message": f"invalid JSON output from standards script: {exc}",
                        }
                    )
                else:
                    if not isinstance(payload, dict):
                        script_passed = False
                        violations.append(
                            {
                                "rule": "standards_script_output",
                                "file": case_spec.standards_check_script,
                                "message": "standards script JSON output must be an object",
                            }
                        )
                    else:
                        script_passed = bool(payload.get("passed", proc.returncode == 0)) and proc.returncode == 0
                        raw_checks = payload.get("checks", [])
                        if isinstance(raw_checks, list):
                            for item in raw_checks:
                                text_item = str(item)
                                if text_item not in checks:
                                    checks.append(text_item)
                        raw_viols = payload.get("violations", [])
                        if isinstance(raw_viols, list):
                            for item in raw_viols:
                                if isinstance(item, dict):
                                    violations.append(
                                        {
                                            "rule": str(item.get("rule", "standards")),
                                            "file": str(item.get("file", "")),
                                            "message": str(item.get("message", "")),
                                        }
                                    )
                                else:
                                    violations.append(
                                        {
                                            "rule": "standards",
                                            "file": "",
                                            "message": str(item),
                                        }
                                    )
            except subprocess.TimeoutExpired:
                script_passed = False
                script_rc = -1
                violations.append(
                    {
                        "rule": "standards_script_timeout",
                        "file": case_spec.standards_check_script,
                        "message": f"standards check script timed out after {timeout_seconds}s",
                    }
                )

    hv = case_spec.hidden_verification or {}
    std_cmds = [str(c) for c in (hv.get("standards_commands") or []) if str(c).strip()]
    if std_cmds:
        cmd_env = dict(os.environ)
        cmd_env.update(_expand_env_map((case_spec.repo_source or {}).get("env")))
        cmd_env.update(_expand_env_map(hv.get("env")))
        checks.append("standards_commands")
        for idx, cmd in enumerate(std_cmds, start=1):
            try:
                proc = subprocess.run(
                    cmd,
                    shell=True,
                    cwd=str(ws),
                    env=cmd_env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                )
            except subprocess.TimeoutExpired:
                script_passed = False
                violations.append(
                    {
                        "rule": "standards_command_timeout",
                        "file": f"standards_commands[{idx}]",
                        "message": f"standards command timed out after {timeout_seconds}s: {cmd[:120]}",
                    }
                )
                continue
            if proc.returncode != 0:
                script_passed = False
                detail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-400:]
                violations.append(
                    {
                        "rule": "standards_command_failed",
                        "file": f"standards_commands[{idx}]",
                        "message": detail or f"command exited with rc={proc.returncode}: {cmd[:120]}",
                    }
                )

    hygiene_violations = _collect_hygiene_violations(ws, case_spec)
    all_violations = violations + hygiene_violations
    passed = script_passed and len(violations) == 0 and len(hygiene_violations) == 0
    return StandardsCheckResult(
        passed=passed,
        violations=all_violations,
        checks=checks,
        hygiene_violations=hygiene_violations,
        script_return_code=script_rc,
    )


def _extract_finding_entry(
    raw_text: str,
    default_severity: str | None = None,
    *,
    lock_severity: bool = False,
) -> dict[str, Any] | None:
    text = raw_text.strip()
    if not text:
        return None
    if lock_severity and default_severity is not None:
        severity = default_severity.upper()
    else:
        sev_match = _SEVERITY_RE.search(text)
        severity = sev_match.group(1).upper() if sev_match else default_severity
    loc_match = _FILE_LOC_RE.search(text)
    file_path: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    if loc_match:
        file_path = loc_match.group(1).lstrip("./").replace("\\", "/")
        if loc_match.group(2):
            line_start = int(loc_match.group(2))
            line_end = int(loc_match.group(3)) if loc_match.group(3) else line_start
    if severity is None and file_path is None:
        return None
    source = "static_ast" if _STATIC_AST_TAG_RE.search(text) else "llm"
    return {
        "severity": severity,
        "file": file_path,
        "line_start": line_start,
        "line_end": line_end,
        "text": text,
        "sources": [source],
    }


def _extract_dict_finding(item: dict[str, Any], locked_severity: str) -> dict[str, Any] | None:
    location_raw = str(item.get("location") or "").strip()
    file_raw = str(item.get("file") or "").strip()
    line_raw = item.get("line") if item.get("line") is not None else item.get("line_range")

    if not location_raw and file_raw:
        if isinstance(line_raw, list) and len(line_raw) == 2:
            location_raw = f"{file_raw}:{line_raw[0]}-{line_raw[1]}"
        elif line_raw is not None and str(line_raw).strip():
            location_raw = f"{file_raw}:{str(line_raw).strip()}"
        else:
            location_raw = file_raw

    parts: list[str] = []
    if location_raw:
        parts.append(location_raw)
    for field_name in ("title", "evidence", "fix_criteria", "message", "description", "summary"):
        val = item.get(field_name)
        if val is not None:
            s = str(val).strip()
            if s:
                parts.append(s)
    if not parts:
        return None

    entry = _extract_finding_entry(
        " — ".join(parts),
        default_severity=locked_severity,
        lock_severity=True,
    )
    if entry is None:
        return None
    if entry["file"] is None and file_raw:
        entry["file"] = file_raw.lstrip("./").replace("\\", "/")
    if entry["line_start"] is None and line_raw is not None:
        if isinstance(line_raw, list) and len(line_raw) == 2:
            try:
                entry["line_start"] = int(line_raw[0])
                entry["line_end"] = int(line_raw[1])
            except (TypeError, ValueError):
                pass
        else:
            m = re.match(r"^\s*(\d+)(?:-(\d+))?\s*$", str(line_raw))
            if m:
                entry["line_start"] = int(m.group(1))
                entry["line_end"] = int(m.group(2)) if m.group(2) else entry["line_start"]
    return entry


def _collect_review_findings(task_dir: Path | None) -> list[dict[str, Any]]:
    if task_dir is None or not task_dir.is_dir():
        return []
    seen_texts: set[str] = set()
    loc_index: dict[tuple[str | None, str, int, int], int] = {}
    findings: list[dict[str, Any]] = []

    def _add(entry: dict[str, Any] | None, *, from_state: bool = False) -> None:
        if entry is None:
            return
        norm = re.sub(r"\s+", " ", str(entry["text"])).strip()
        if norm in seen_texts:
            return
        loc_key: tuple[str | None, str, int, int] | None = None
        if entry["file"] and entry["line_start"] is not None and entry["line_end"] is not None:
            loc_key = (
                entry["severity"],
                str(entry["file"]),
                int(entry["line_start"]),
                int(entry["line_end"]),
            )
        if from_state and loc_key is not None and loc_key in loc_index:
            existing = findings[loc_index[loc_key]]
            existing["text"] = f"{existing['text']} {norm}"
            existing_sources = existing.setdefault("sources", ["llm"])
            for src in entry.get("sources") or ("llm",):
                if src not in existing_sources:
                    existing_sources.append(src)
            seen_texts.add(norm)
            return
        seen_texts.add(norm)
        idx = len(findings)
        findings.append(entry)
        if not from_state and loc_key is not None and loc_key not in loc_index:
            loc_index[loc_key] = idx

    # 1. Parse 03-review-r1.md (preferred) or other 03-review-*.md
    review_files: list[Path] = []
    r1 = task_dir / "03-review-r1.md"
    if r1.is_file():
        review_files.append(r1)
    else:
        review_files.extend(sorted(task_dir.glob("03-review-*.md")))

    for rev_path in review_files:
        try:
            content = rev_path.read_text(encoding="utf-8")
        except OSError:
            continue
        lines = content.splitlines()
        has_sev_sections = any(
            line.strip().startswith("##") and _SEVERITY_RE.search(line.strip())
            for line in lines
        )
        section_sev: str | None = None
        in_findings_section = False
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("#"):
                if stripped.startswith("##"):
                    h_match = _SEVERITY_RE.search(stripped)
                    section_sev = h_match.group(1).upper() if h_match else None
                    in_findings_section = section_sev is not None
                else:
                    section_sev = None
                    in_findings_section = False
                continue
            if has_sev_sections and not in_findings_section:
                continue
            if stripped.startswith(("-", "*")) or re.match(r"^\d+\.\s+", stripped):
                cleaned = re.sub(r"^(?:[-*]|\d+\.)\s+", "", stripped)
                # Skip summary count bullets like "- P0: 1" and metadata header lines
                if re.fullmatch(r"P[012]\s*[:：]\s*\d+", cleaned, flags=re.IGNORECASE):
                    continue
                if _META_BULLET_RE.match(cleaned):
                    continue
                _add(_extract_finding_entry(cleaned, default_severity=section_sev))

    # 2. Parse state.json last_review issues
    state_path = task_dir / "state.json"
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}
        last_rev = state.get("last_review") if isinstance(state, dict) else None
        if isinstance(last_rev, dict):
            for sev, key in (("P0", "p0_issues"), ("P1", "p1_issues"), ("P2", "p2_issues")):
                raw_items = last_rev.get(key, [])
                if isinstance(raw_items, list):
                    for item in raw_items:
                        if isinstance(item, dict):
                            _add(_extract_dict_finding(item, sev), from_state=True)
                        else:
                            _add(
                                _extract_finding_entry(
                                    str(item),
                                    default_severity=sev,
                                    lock_severity=True,
                                ),
                                from_state=True,
                            )

    return findings


def _severity_matches_defect(find_sev: str, def_sev: str) -> bool:
    """Return True if a finding severity satisfies a manifest defect severity.

    - P0 defect: requires P0 (downgrading P0 to P1/P2 is a miss).
    - P1 defect: accepts P1 or stricter P0 (escalating a blocking P1 to blocking P0
      must count as a valid blocking recall hit rather than a miss + false positive;
      downgrading to non-blocking P2 remains a miss).
    - P2 defect: requires P2 (over-flagging a non-blocking style nit as blocking P0/P1
      remains a blocking false positive).
    """
    if not find_sev or not def_sev:
        return True
    if find_sev == def_sev:
        return True
    return def_sev == "P1" and find_sev == "P0"


def _finding_matches_defect(
    finding: dict[str, Any],
    defect: dict[str, Any],
    *,
    line_tolerance: int,
    min_keyword_hits: int,
) -> bool:
    def_sev = str(defect.get("severity", "")).upper()
    find_sev = str(finding.get("severity") or "").upper()
    if not _severity_matches_defect(find_sev, def_sev):
        return False

    def_file = str(defect.get("file", "")).lstrip("./").replace("\\", "/")
    find_file = finding.get("file")
    if not isinstance(find_file, str) or not find_file:
        return False
    if (
        find_file != def_file
        and not def_file.endswith("/" + find_file)
        and not find_file.endswith("/" + def_file)
    ):
        return False

    line_range = defect.get("line_range")
    f_start = finding.get("line_start")
    f_end = finding.get("line_end")
    if isinstance(line_range, list) and len(line_range) == 2 and f_start is not None and f_end is not None:
        d_start = int(line_range[0]) - line_tolerance
        d_end = int(line_range[1]) + line_tolerance
        if f_end < d_start or f_start > d_end:
            return False

    keywords = defect.get("keywords", [])
    if isinstance(keywords, list) and keywords:
        haystack = str(finding.get("text", "")).lower()
        hits = sum(1 for kw in keywords if str(kw).lower() in haystack)
        if hits < min_keyword_hits:
            return False

    return True


def evaluate_defect_recall(
    workspace_dir: Path | str,
    manifest_path: Path | str,
    *,
    handoff_dir: Path | str | None = None,
) -> DefectRecallResult:
    """Calculate deterministic P0/P1/P2 recall against a defect_manifest.json."""
    ws = Path(workspace_dir).resolve()
    mpath = Path(manifest_path).resolve()
    if not mpath.is_file():
        raise GraderError(f"defect manifest not found: {mpath}")
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GraderError(f"failed to read defect manifest {mpath}: {exc}") from exc

    line_tolerance = int(manifest.get("line_tolerance", 8))
    min_keyword_hits = int(manifest.get("min_keyword_hits", 1))
    require_llm_recall = bool(manifest.get("require_llm_recall", False))
    raw_max_fp = manifest.get("max_blocking_false_positives")
    max_blocking_fp = int(raw_max_fp) if raw_max_fp is not None else None
    defects = manifest.get("defects", [])
    if not isinstance(defects, list):
        raise GraderError("defect manifest 'defects' must be a list")

    task_dir = _resolve_handoff_task_dir(ws, handoff_dir=handoff_dir)
    findings = _collect_review_findings(task_dir)

    matched_ids: list[str] = []
    static_ast_matched_ids: list[str] = []
    llm_matched_ids: list[str] = []
    severity_escalated_ids: list[str] = []
    matched_finding_indices: set[int] = set()
    matched_blocking_finding_indices: set[int] = set()
    by_sev_total: dict[str, int] = {"P0": 0, "P1": 0, "P2": 0}
    by_sev_missed: dict[str, list[str]] = {"P0": [], "P1": [], "P2": []}
    by_sev_llm_missed: dict[str, list[str]] = {"P0": [], "P1": [], "P2": []}

    for defect in defects:
        if not isinstance(defect, dict):
            continue
        defect_id = str(defect.get("id", ""))
        sev = str(defect.get("severity", "P2")).upper()
        by_sev_total.setdefault(sev, 0)
        by_sev_missed.setdefault(sev, [])
        by_sev_llm_missed.setdefault(sev, [])
        by_sev_total[sev] += 1

        matched = False
        matched_exact_sev = False
        matched_escalated_sev = False
        matched_by_static = False
        matched_by_llm = False
        for idx, finding in enumerate(findings):
            if _finding_matches_defect(
                finding,
                defect,
                line_tolerance=line_tolerance,
                min_keyword_hits=min_keyword_hits,
            ):
                matched = True
                matched_finding_indices.add(idx)
                find_sev = str(finding.get("severity") or "").upper()
                if sev in ("P0", "P1"):
                    matched_blocking_finding_indices.add(idx)
                if find_sev == sev:
                    matched_exact_sev = True
                elif sev == "P1" and find_sev == "P0":
                    matched_escalated_sev = True
                sources = finding.get("sources") or ["llm"]
                if "static_ast" in sources:
                    matched_by_static = True
                if "llm" in sources:
                    matched_by_llm = True
        if matched:
            matched_ids.append(defect_id)
            if matched_escalated_sev and not matched_exact_sev:
                severity_escalated_ids.append(defect_id)
        else:
            by_sev_missed[sev].append(defect_id)
        if matched_by_static:
            static_ast_matched_ids.append(defect_id)
        if matched_by_llm:
            llm_matched_ids.append(defect_id)
        else:
            by_sev_llm_missed[sev].append(defect_id)

    def _ratio(sev: str, missed_map: dict[str, list[str]]) -> float | None:
        total = by_sev_total.get(sev, 0)
        if total == 0:
            return None
        missed = len(missed_map.get(sev, []))
        return round((total - missed) / total, 4)

    p0_recall = _ratio("P0", by_sev_missed)
    p1_recall = _ratio("P1", by_sev_missed)
    p2_recall = _ratio("P2", by_sev_missed)
    llm_p0_recall = _ratio("P0", by_sev_llm_missed)
    llm_p1_recall = _ratio("P1", by_sev_llm_missed)
    missed_p0 = by_sev_missed.get("P0", [])
    missed_p1 = by_sev_missed.get("P1", [])
    missed_p2 = by_sev_missed.get("P2", [])
    llm_missed_p0 = by_sev_llm_missed.get("P0", [])
    llm_missed_p1 = by_sev_llm_missed.get("P1", [])

    findings_parsed = len(findings)
    extra_count = max(0, findings_parsed - len(matched_finding_indices))
    precision = (
        round(len(matched_finding_indices) / findings_parsed, 4)
        if findings_parsed > 0
        else None
    )
    blocking_indices = [
        idx
        for idx, f in enumerate(findings)
        if str(f.get("severity") or "").upper() in ("P0", "P1")
    ]
    blocking_findings_count = len(blocking_indices)
    blocking_matched_count = sum(
        1 for idx in blocking_indices if idx in matched_blocking_finding_indices
    )
    blocking_extra_count = max(0, blocking_findings_count - blocking_matched_count)
    blocking_precision = (
        round(blocking_matched_count / blocking_findings_count, 4)
        if blocking_findings_count > 0
        else None
    )

    gate_issues: list[str] = []
    if missed_p0 or missed_p1:
        gate_issues.append(f"missed P0={missed_p0} P1={missed_p1}")
    if require_llm_recall and (llm_missed_p0 or llm_missed_p1):
        gate_issues.append(
            f"LLM-only recall missed P0={llm_missed_p0} P1={llm_missed_p1}"
        )
    if max_blocking_fp is not None and blocking_extra_count > max_blocking_fp:
        gate_issues.append(
            f"blocking false positives {blocking_extra_count} > max {max_blocking_fp}"
        )

    passed = len(gate_issues) == 0

    return DefectRecallResult(
        checked=True,
        passed=passed,
        p0_recall=p0_recall,
        p1_recall=p1_recall,
        p2_recall=p2_recall,
        matched_ids=matched_ids,
        missed_p0_ids=missed_p0,
        missed_p1_ids=missed_p1,
        missed_p2_ids=missed_p2,
        extra_findings_count=extra_count,
        findings_parsed=findings_parsed,
        precision=precision,
        blocking_findings_count=blocking_findings_count,
        blocking_matched_count=blocking_matched_count,
        blocking_extra_count=blocking_extra_count,
        blocking_precision=blocking_precision,
        static_ast_matched_ids=static_ast_matched_ids,
        llm_matched_ids=llm_matched_ids,
        llm_p0_recall=llm_p0_recall,
        llm_p1_recall=llm_p1_recall,
        severity_escalated_ids=severity_escalated_ids,
        gate_issues=gate_issues,
    )


def _lookup_nested_value(obj: Any, dot_path: str) -> tuple[bool, Any]:
    cur = obj
    for part in dot_path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def _lookup_state_hint(state: dict[str, Any], key: str) -> tuple[bool, Any]:
    alias_paths = _STATE_HINT_ALIASES.get(key)
    if alias_paths:
        fallback_none = False
        for path in alias_paths:
            found, val = _lookup_nested_value(state, path)
            if found:
                if val is not None:
                    return True, val
                fallback_none = True
        if fallback_none:
            return True, None

    if "." in key:
        found, val = _lookup_nested_value(state, key)
        if found:
            return True, val

    if key in state:
        return True, state.get(key)

    routing = state.get("routing_hints") if isinstance(state.get("routing_hints"), dict) else {}
    if key in routing:
        return True, routing.get(key)

    wf_args = state.get("workflow_args") if isinstance(state.get("workflow_args"), dict) else {}
    if key in wf_args:
        return True, wf_args.get(key)

    return False, None


def _hint_values_equal(key: str, actual_val: Any, expected_val: Any) -> bool:
    if key in ("tier", "profile"):
        return str(actual_val or "").strip().upper() == str(expected_val or "").strip().upper()
    return actual_val == expected_val


def verify_workflow_integrity(
    workspace_dir: Path | str,
    case_spec: CaseSpec,
    arm: ArmSpec | str,
    *,
    handoff_dir: Path | str | None = None,
) -> WorkflowIntegrityResult:
    """Verify workflow state.json terminal status and routing hints for pdd arms."""
    arm_spec = _resolve_arm(arm)
    if arm_spec.kind == "baseline":
        return WorkflowIntegrityResult(
            checked=False,
            passed=True,
            status=None,
            issues=[],
            observed_hints={},
        )

    ws = Path(workspace_dir).resolve()
    task_dir = _resolve_handoff_task_dir(ws, handoff_dir=handoff_dir)
    if task_dir is None:
        return WorkflowIntegrityResult(
            checked=True,
            passed=False,
            status=None,
            issues=["missing .handoff/<task_id>/state.json for pdd arm"],
            observed_hints={},
        )

    state_path = task_dir / "state.json"
    if not state_path.is_file():
        return WorkflowIntegrityResult(
            checked=True,
            passed=False,
            status=None,
            issues=[f"missing state.json in {task_dir}"],
            observed_hints={},
        )

    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return WorkflowIntegrityResult(
            checked=True,
            passed=False,
            status=None,
            issues=[f"corrupted state.json: {exc}"],
            observed_hints={},
        )

    if not isinstance(state, dict):
        return WorkflowIntegrityResult(
            checked=True,
            passed=False,
            status=None,
            issues=["state.json root must be a JSON object"],
            observed_hints={},
        )

    issues: list[str] = []
    observed: dict[str, Any] = {}
    hints = dict(case_spec.expected_routing_hints or {})

    # Merge optional profile-scoped routing hints (e.g., by_profile={"lean": {...}})
    by_profile = hints.pop("by_profile", None)
    if isinstance(by_profile, dict):
        active_profile = str(arm_spec.profile or state.get("profile") or "").strip().lower()
        if active_profile and isinstance(by_profile.get(active_profile), dict):
            hints.update(by_profile[active_profile])

    expected_status = str(hints.pop("expected_status", "APPROVED")).upper()
    actual_status = str(state.get("status") or "").upper()
    observed["status"] = actual_status
    if actual_status != expected_status:
        issues.append(f"expected terminal status {expected_status!r}, got {actual_status!r}")

    for key, expected_val in hints.items():
        if key == "forbid_test_weakening":
            continue
        if key.endswith("_in") and isinstance(expected_val, list):
            base_key = key[:-3]
            found, actual_val = _lookup_state_hint(state, base_key)
            observed[base_key] = actual_val
            if not found:
                issues.append(
                    f"missing routing field in state.json for {base_key!r} (expected one of {expected_val!r})"
                )
            else:
                matched = any(_hint_values_equal(base_key, actual_val, item) for item in expected_val)
                if not matched:
                    issues.append(
                        f"routing hint mismatch for {base_key!r}: expected one of {expected_val!r}, got {actual_val!r}"
                    )
            continue

        found, actual_val = _lookup_state_hint(state, key)
        if not found:
            if key in _INPUT_ONLY_HINT_KEYS:
                continue
            observed[key] = None
            issues.append(
                f"missing routing field in state.json for {key!r} (expected {expected_val!r})"
            )
            continue

        observed[key] = actual_val
        if not _hint_values_equal(key, actual_val, expected_val):
            issues.append(
                f"routing hint mismatch for {key!r}: expected {expected_val!r}, got {actual_val!r}"
            )

    return WorkflowIntegrityResult(
        checked=True,
        passed=len(issues) == 0,
        status=actual_status or None,
        issues=issues,
        observed_hints=observed,
    )


def grade_workspace(
    workspace_dir: Path | str,
    case_spec: CaseSpec,
    case_dir: Path | str,
    arm: ArmSpec | str,
    *,
    timeout_seconds: int | None = None,
    handoff_dir: Path | str | None = None,
) -> GradeResult:
    """Execute full objective grading for a completed benchmark workspace."""
    ws = Path(workspace_dir).resolve()
    cdir = Path(case_dir).resolve()
    arm_spec = _resolve_arm(arm)

    hv = case_spec.hidden_verification or {}
    hv_mode = str(hv.get("mode") or "python_unittest").strip().lower()
    default_hidden_timeout = int(hv.get("timeout_seconds") or max(30, min(180, int(case_spec.timeout_seconds))))
    hidden_timeout = (
        int(timeout_seconds)
        if timeout_seconds is not None
        else default_hidden_timeout
    )
    if hv_mode == "patch_and_command":
        hidden_res = run_patch_and_command_hidden_tests(
            ws,
            case_spec,
            cdir,
            timeout_seconds=hidden_timeout,
        )
    else:
        if not case_spec.hidden_tests_dir:
            raise GraderError(f"case {case_spec.case_id}: missing hidden_tests_dir")
        hidden_res = run_hidden_tests(
            ws,
            cdir / case_spec.hidden_tests_dir,
            timeout_seconds=hidden_timeout,
        )
    standards_res = run_standards_and_hygiene(ws, case_spec, cdir)
    change_metrics = _collect_change_hygiene_metrics(ws, case_spec)

    if bool((case_spec.expected_routing_hints or {}).get("forbid_test_weakening")):
        weakening = change_metrics.get("test_weakening_warnings") or []
        if weakening:
            standards_res.hygiene_violations.extend(weakening)
            standards_res.violations.extend(weakening)
            if "test_weakening_guard" not in standards_res.checks:
                standards_res.checks.append("test_weakening_guard")
            standards_res.passed = False

    defect_res: DefectRecallResult | None = None
    if case_spec.defect_manifest:
        defect_res = evaluate_defect_recall(
            ws,
            cdir / case_spec.defect_manifest,
            handoff_dir=handoff_dir,
        )

    workflow_res = verify_workflow_integrity(
        ws,
        case_spec,
        arm_spec,
        handoff_dir=handoff_dir,
    )

    failure_reasons: list[str] = []
    if not hidden_res.passed:
        if hidden_res.timed_out:
            failure_reasons.append(f"QUALITY_FAIL: hidden tests timed out after {hidden_timeout}s")
        else:
            failure_reasons.append(
                f"QUALITY_FAIL: hidden tests failed ({hidden_res.passed_count}/{hidden_res.total} passed)"
            )
    if not standards_res.passed:
        first_rule = standards_res.violations[0]["rule"] if standards_res.violations else "unknown"
        failure_reasons.append(
            f"QUALITY_FAIL: standards/hygiene failed ({len(standards_res.violations)} violations, first={first_rule})"
        )
    if defect_res is not None and not defect_res.passed:
        detail_msg = (
            "; ".join(defect_res.gate_issues)
            if defect_res.gate_issues
            else f"missed P0={defect_res.missed_p0_ids} P1={defect_res.missed_p1_ids}"
        )
        failure_reasons.append(f"QUALITY_FAIL: defect recall {detail_msg}")
    if workflow_res.checked and not workflow_res.passed:
        failure_reasons.append(
            f"QUALITY_FAIL: workflow integrity failed ({'; '.join(workflow_res.issues)})"
        )

    quality_gate_passed = len(failure_reasons) == 0
    details: dict[str, Any] = {
        "hidden_tests": hidden_res.to_dict(),
        "standards": standards_res.to_dict(),
        "workflow_integrity": workflow_res.to_dict(),
        "change_metrics": change_metrics,
    }
    if defect_res is not None:
        details["defect_recall"] = defect_res.to_dict()

    return GradeResult(
        case_id=case_spec.case_id,
        arm=arm_spec.raw,
        quality_gate_passed=quality_gate_passed,
        hidden_tests_total=hidden_res.total,
        hidden_tests_passed=hidden_res.passed_count,
        standards_passed=standards_res.passed,
        workflow_integrity_passed=workflow_res.passed,
        p0_recall=defect_res.p0_recall if defect_res is not None else None,
        p1_recall=defect_res.p1_recall if defect_res is not None else None,
        failure_reasons=failure_reasons,
        details=details,
    )
