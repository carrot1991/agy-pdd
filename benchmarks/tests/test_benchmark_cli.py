"""0-Token integration tests for scripts/benchmark.py CLI (T-10)."""

from __future__ import annotations

import io
import json
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from benchmarks.engine.grader import GraderError
import scripts.benchmark as benchmark_cli

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CLI_SCRIPT = REPO_ROOT / "scripts" / "benchmark.py"


def _run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CLI_SCRIPT), *args],
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )


class TestBenchmarkCLI(unittest.TestCase):
    def test_help_and_all_seven_subcommand_helps(self) -> None:
        root_help = _run_cli("--help")
        self.assertEqual(root_help.returncode, 0, root_help.stderr)
        for sub in (
            "list",
            "run",
            "prepare",
            "grade",
            "analyze",
            "compare",
            "snapshot",
            "extract-local-case",
            "validate-cases",
        ):
            res = _run_cli(sub, "--help")
            self.assertEqual(res.returncode, 0, f"{sub} --help failed: {res.stderr}")

    def test_invalid_arguments_return_nonzero(self) -> None:
        cases = [
            ("unknown-cmd",),
            ("run", "--repeats", "0"),
            ("run", "--workers", "0"),
            ("run", "--suite", "invalid"),
            ("run", "--repo-path", "/tmp/only-path"),
            ("analyze",),
            ("grade",),
            ("prepare",),
            ("compare", "--before", "only-one"),
        ]
        for argv in cases:
            res = _run_cli(*argv)
            self.assertNotEqual(res.returncode, 0, f"expected nonzero for {argv}")

    def test_main_catches_grader_error(self) -> None:
        # P2-6: GraderError exits with code 2 and formatted Error message
        stderr_buf = io.StringIO()
        with mock.patch.object(benchmark_cli, "_cmd_list", side_effect=GraderError("bad grade")), redirect_stderr(stderr_buf):
            rc = benchmark_cli.main(["list"])
        self.assertEqual(rc, 2)
        self.assertIn("Error: bad grade", stderr_buf.getvalue())

    def test_list_returns_all_six_cases_and_json(self) -> None:
        res_table = _run_cli("list")
        self.assertEqual(res_table.returncode, 0, res_table.stderr)
        for cid in (
            "S-01-tier-s-bugfix",
            "M-01-tier-m-light",
            "M-02-tier-m-heavy",
            "L-01-tier-l-arch",
            "X-01-review-r2-defect",
            "X-02-skip-plan-p2-fix",
            "D-01-semantic-defect-blind-review",
            "D-02-ambiguous-rootcause-disguised-risk",
            "D-03-large-repo-contract-migration",
        ):
            self.assertIn(cid, res_table.stdout)

        res_disc = _run_cli("list", "--suite", "discriminative", "--format", "json")
        self.assertEqual(res_disc.returncode, 0, res_disc.stderr)
        self.assertEqual(len(json.loads(res_disc.stdout)), 3)

        res_json = _run_cli("list", "--tier", "X", "--format", "json")
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        data = json.loads(res_json.stdout)
        self.assertEqual(len(data), 2)

    def test_end_to_end_subcommands_with_mock_env(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-pdd-cli-") as tmp:
            tdir = Path(tmp)
            runs_dir = tdir / "runs"
            baselines_dir = tdir / "baselines"
            brain_dir = tdir / "brain"
            sid = "22222222-3333-4444-5555-666666666666"
            tx_path = brain_dir / sid / ".system_generated" / "logs" / "transcript.jsonl"
            tx_path.parent.mkdir(parents=True, exist_ok=True)
            tx_path.write_text(
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 1,
                    "created_at": "2026-12-25T10:00:00Z",
                    "model": "Gemini Helium (Medium)",
                    "input_tokens": 500,
                    "cache_read_tokens": 2000,
                    "output_tokens": 100,
                }) + "\n",
                encoding="utf-8",
            )

            mock_agy = tdir / "mock_agy.py"
            mock_agy.write_text(
                f"#!{sys.executable}\n"
                + textwrap.dedent(
                    f"""
                    import json
                    print(json.dumps({{"conversation_id": {sid!r}}}))
                    """
                ),
                encoding="utf-8",
            )
            mock_agy.chmod(mock_agy.stat().st_mode | stat.S_IXUSR)

            # run
            res_run = _run_cli(
                "run",
                "--case", "S-01-tier-s-bugfix",
                "--arms", "baseline:neon-high,pdd:balanced",
                "--runs-dir", str(runs_dir),
                "--run-id", "cli-smoke",
                "--agy-bin", str(mock_agy),
                "--timeout", "10",
            )
            self.assertEqual(res_run.returncode, 0, res_run.stderr)
            run_path = runs_dir / "cli-smoke"
            self.assertTrue((run_path / "summary.json").is_file())

            # snapshot
            res_snap = _run_cli(
                "snapshot",
                "--run", str(run_path),
                "--name", "cli-base",
                "--baselines-dir", str(baselines_dir),
            )
            self.assertEqual(res_snap.returncode, 0, res_snap.stderr)
            snap_json = baselines_dir / "cli-base.json"
            self.assertTrue(snap_json.is_file())
            self.assertTrue((baselines_dir / "cli-base.md").is_file())

            # compare (snapshot vs run, dual arm, JSON format)
            res_cmp = _run_cli(
                "compare",
                "--before", str(snap_json),
                "--before-arm", "baseline:neon-high",
                "--after", str(run_path),
                "--after-arm", "pdd:balanced",
                "--format", "json",
            )
            self.assertEqual(res_cmp.returncode, 0, res_cmp.stderr)
            cmp_data = json.loads(res_cmp.stdout)
            self.assertEqual(cmp_data["paired_count"], 1)

            # analyze (local on synthetic brain dir)
            res_an = _run_cli(
                "analyze",
                "--local",
                "--recent", "5",
                "--exclude-benchmarks",
                "--no-group-children",
                "--brain-dir", str(brain_dir),
                "--split-by", "usage",
                "--format", "markdown",
            )
            self.assertEqual(res_an.returncode, 0, res_an.stderr)
            self.assertIn("本地轨迹离线分析报告", res_an.stdout)

            # prepare + grade
            prep_dir = tdir / "manual"
            res_prep = _run_cli(
                "prepare",
                "--case", "S-01-tier-s-bugfix",
                "--arm", "baseline:neon-high",
                "--run-dir", str(prep_dir),
                "--format", "json",
            )
            self.assertEqual(res_prep.returncode, 0, res_prep.stderr)
            prep_payload = json.loads(res_prep.stdout)
            manifest_path = Path(prep_payload["manifest_path"])
            self.assertTrue(manifest_path.is_file())
            try:
                res_grade = _run_cli(
                    "grade",
                    "--manifest", str(manifest_path),
                    "--conversation-id", sid,
                    "--brain-dir", str(brain_dir),
                    "--format", "json",
                )
                self.assertEqual(res_grade.returncode, 0, res_grade.stderr)
                grade_payload = json.loads(res_grade.stdout)
                self.assertEqual(grade_payload["case_id"], "S-01-tier-s-bugfix")
                self.assertEqual(grade_payload["metrics_source"], "transcript")
            finally:
                for key in ("temp_root", "bare_remote_dir", "script_temp_dir"):
                    val = prep_payload.get(key)
                    if val and Path(val).exists():
                        shutil.rmtree(val, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
