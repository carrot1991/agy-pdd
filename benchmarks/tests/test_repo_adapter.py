"""Unit tests for T-03 benchmarks.engine.repo_adapter."""

from __future__ import annotations

import ast
import subprocess
import tempfile
import unittest
from pathlib import Path

from benchmarks.engine import (
    CaseSpec,
    DEFAULT_FIXTURE_REPO_DIR,
    RepoAdapterError,
    cleanup_workspace,
    export_workflow_script,
    prepare_external_repo,
    prepare_fixture_repo,
    prepare_workspace,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


class TestRepoAdapter(unittest.TestCase):
    def _create_sample_external_repo(self, root: Path) -> tuple[Path, str, str]:
        repo = root / "ext_repo"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "Test User")
        _git(repo, "config", "user.email", "test@example.invalid")

        (repo / "app.py").write_text("VERSION = 1\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", "v1")
        c1 = _git(repo, "rev-parse", "HEAD")

        (repo / "app.py").write_text("VERSION = 2\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", "v2")
        c2 = _git(repo, "rev-parse", "HEAD")

        # Leave external repo dirty on main to verify non-interference
        (repo / "uncommitted.txt").write_text("keep me untouched\n", encoding="utf-8")
        return repo, c1, c2

    def test_prepare_fixture_repo_clean_and_isolated_remote(self) -> None:
        main_status_before = _git(REPO_ROOT, "status", "--porcelain")
        ws = prepare_fixture_repo(fixture_src=DEFAULT_FIXTURE_REPO_DIR)
        try:
            self.assertEqual(ws.source_mode, "fixture")
            self.assertTrue((ws.workspace_dir / ".git").is_dir())
            self.assertIsNotNone(ws.bare_remote_dir)
            self.assertTrue(ws.bare_remote_dir.is_dir())
            self.assertEqual(_git(ws.workspace_dir, "status", "--porcelain"), "")
            self.assertEqual(_git(ws.workspace_dir, "branch", "--show-current"), "main")
            origin_url = _git(ws.workspace_dir, "remote", "get-url", "origin")
            self.assertEqual(Path(origin_url).resolve(), ws.bare_remote_dir.resolve())
            self.assertFalse((ws.workspace_dir / "src" / "ledgerflow" / "__pycache__").exists())
            self.assertEqual(_git(REPO_ROOT, "status", "--porcelain"), main_status_before)
        finally:
            ws.cleanup()
        self.assertFalse(ws.temp_root.exists())
        self.assertFalse(ws.bare_remote_dir.exists())

    def test_prepare_fixture_repo_with_preset_injections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp) / "case"
            case_dir.mkdir()
            patch_file = case_dir / "preset.patch"
            patch_file.write_text(
                "\n".join(
                    [
                        "diff --git a/AGENTS.md b/AGENTS.md",
                        "--- a/AGENTS.md",
                        "+++ b/AGENTS.md",
                        "@@ -1,3 +1,4 @@",
                        " # LedgerFlow Engineering Guide",
                        "+<!-- preset-marker -->",
                        " ",
                        " `ledgerflow` is a zero-dependency Python 3.9+ reference ledger and approval workflow library used as an engineering benchmark fixture.",
                        "",
                    ]
                ),
                encoding="utf-8",
                newline="\n",
            )
            handoff_dir = case_dir / "handoff"
            task_dir = handoff_dir / "task-001"
            task_dir.mkdir(parents=True)
            (task_dir / "01-plan-handoff.md").write_text("# Preset Plan\n", encoding="utf-8")

            spec = CaseSpec(
                case_id="X-01",
                title="Review preset test",
                expected_tier="M",
                kind="review_defect",
                suite_tags=["review"],
                prompt_file="prompt.md",
                hidden_tests_dir="hidden_tests",
                preset_patch="preset.patch",
                preset_dirty_files={"notes/scratch.txt": "dirty content\n"},
                preset_handoff_dir="handoff",
            )
            with prepare_workspace(mode="fixture", case_spec=spec, case_dir=case_dir) as ws:
                agents_text = (ws.workspace_dir / "AGENTS.md").read_text(encoding="utf-8")
                self.assertIn("<!-- preset-marker -->", agents_text)
                self.assertEqual(
                    (ws.workspace_dir / "notes" / "scratch.txt").read_text(encoding="utf-8"),
                    "dirty content\n",
                )
                self.assertTrue(
                    (ws.workspace_dir / ".handoff" / "task-001" / "01-plan-handoff.md").is_file()
                )
                status_text = _git(ws.workspace_dir, "status", "--porcelain", "-uall")
                self.assertIn("M AGENTS.md", status_text)
                self.assertIn("notes/scratch.txt", status_text)
                self.assertEqual(ws.injected_patch, "preset.patch")
                self.assertEqual(ws.injected_dirty_files, ["notes/scratch.txt"])
                self.assertEqual(ws.injected_handoff_dir, "handoff")
            self.assertFalse(ws.temp_root.exists())

    def test_prepare_fixture_repo_rejects_path_traversal_and_git_target(self) -> None:
        bad_spec = CaseSpec(
            case_id="BAD-1",
            title="Traversal test",
            expected_tier="S",
            kind="bugfix",
            suite_tags=["s"],
            prompt_file="prompt.md",
            hidden_tests_dir="hidden",
            preset_dirty_files={"../escape.txt": "nope"},
        )
        with self.assertRaises(RepoAdapterError):
            prepare_fixture_repo(case_spec=bad_spec)

        git_spec = CaseSpec(
            case_id="BAD-2",
            title="Git dir target test",
            expected_tier="S",
            kind="bugfix",
            suite_tags=["s"],
            prompt_file="prompt.md",
            hidden_tests_dir="hidden",
            preset_dirty_files={".git/config": "corrupt"},
        )
        with self.assertRaises(RepoAdapterError):
            prepare_fixture_repo(case_spec=git_spec)

    def test_prepare_external_repo_checkout_and_error_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ext_repo, c1, _c2 = self._create_sample_external_repo(root)
            ext_status_before = _git(ext_repo, "status", "--porcelain")
            ext_head_before = _git(ext_repo, "rev-parse", "HEAD")

            with prepare_external_repo(ext_repo, c1) as ws:
                self.assertEqual(ws.source_mode, "external")
                self.assertEqual(ws.base_commit, c1)
                self.assertEqual(
                    (ws.workspace_dir / "app.py").read_text(encoding="utf-8"),
                    "VERSION = 1\n",
                )
                self.assertFalse((ws.workspace_dir / "uncommitted.txt").exists())
                self.assertEqual(_git(ws.workspace_dir, "status", "--porcelain"), "")
                self.assertIsNotNone(ws.bare_remote_dir)
                self.assertTrue(ws.bare_remote_dir.is_dir())
            self.assertFalse(ws.temp_root.exists())

            self.assertEqual(_git(ext_repo, "status", "--porcelain"), ext_status_before)
            self.assertEqual(_git(ext_repo, "rev-parse", "HEAD"), ext_head_before)

            with self.assertRaises(RepoAdapterError):
                prepare_external_repo(root / "missing_repo", c1)
            with self.assertRaises(RepoAdapterError):
                not_git = root / "plain_dir"
                not_git.mkdir()
                prepare_external_repo(not_git, c1)
            with self.assertRaises(RepoAdapterError):
                prepare_external_repo(ext_repo, "deadbeefdeadbeefdeadbeef")
            with self.assertRaises(RepoAdapterError):
                prepare_workspace(mode="unknown")
            with self.assertRaises(RepoAdapterError):
                prepare_workspace(mode="external")

    def test_export_workflow_script_across_refs(self) -> None:
        branch_before = _git(REPO_ROOT, "branch", "--show-current")
        status_before = _git(REPO_ROOT, "status", "--porcelain")

        # Always verify HEAD export on the real repository; also verify historical
        # tag v2.1.6 when present (may be absent in shallow clones).
        repo_refs = ["HEAD"]
        has_v216 = (
            subprocess.run(
                ["git", "rev-parse", "--verify", "v2.1.6^{commit}"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            ).returncode
            == 0
        )
        if has_v216:
            repo_refs.extend(["v2.1.6", "pdd@v2.1.6:economy"])

        for ref in repo_refs:
            with export_workflow_script(ref, repo_root=REPO_ROOT) as exported:
                self.assertTrue(exported.script_path.is_file())
                source = exported.script_path.read_text(encoding="utf-8")
                ast.parse(source, filename=str(exported.script_path))
                self.assertEqual(len(exported.resolved_commit), 40)
            self.assertFalse(exported.temp_dir.exists())

        # Deterministic self-contained multi-ref & tag export check (works in shallow clones).
        with tempfile.TemporaryDirectory() as tmp:
            sample_repo = Path(tmp) / "workflow_repo"
            sample_repo.mkdir()
            _git(sample_repo, "init", "-b", "main")
            _git(sample_repo, "config", "user.name", "Test User")
            _git(sample_repo, "config", "user.email", "test@example.invalid")
            scripts_dir = sample_repo / "scripts"
            scripts_dir.mkdir()
            wf_file = scripts_dir / "agy_pdd_workflow.py"
            wf_file.write_text('WORKFLOW_VERSION = "2.1.6"\n', encoding="utf-8")
            _git(sample_repo, "add", "-A")
            _git(sample_repo, "commit", "-m", "v2.1.6")
            v216_sha = _git(sample_repo, "rev-parse", "HEAD")
            _git(sample_repo, "tag", "v2.1.6")

            wf_file.write_text('WORKFLOW_VERSION = "2.2.0"\n', encoding="utf-8")
            _git(sample_repo, "add", "-A")
            _git(sample_repo, "commit", "-m", "v2.2.0")
            head_sha = _git(sample_repo, "rev-parse", "HEAD")

            for ref, expected_sha, expected_ver in (
                ("HEAD", head_sha, "2.2.0"),
                ("v2.1.6", v216_sha, "2.1.6"),
                ("pdd@v2.1.6:economy", v216_sha, "2.1.6"),
            ):
                with export_workflow_script(ref, repo_root=sample_repo) as exported:
                    self.assertTrue(exported.script_path.is_file())
                    source = exported.script_path.read_text(encoding="utf-8")
                    ast.parse(source, filename=str(exported.script_path))
                    self.assertEqual(exported.resolved_commit, expected_sha)
                    self.assertIn(f'WORKFLOW_VERSION = "{expected_ver}"', source)
                self.assertFalse(exported.temp_dir.exists())

        with self.assertRaises(RepoAdapterError):
            export_workflow_script("nonexistent-tag-xyz", repo_root=REPO_ROOT)
        with self.assertRaises(RepoAdapterError):
            export_workflow_script("HEAD", repo_root=REPO_ROOT, script_rel_path="../escape.py")
        with self.assertRaises(RepoAdapterError):
            export_workflow_script("HEAD", repo_root=REPO_ROOT, script_rel_path="scripts/no_such_file.py")

        self.assertEqual(_git(REPO_ROOT, "branch", "--show-current"), branch_before)
        self.assertEqual(_git(REPO_ROOT, "status", "--porcelain"), status_before)

    def test_cleanup_workspace_safety_guards(self) -> None:
        with self.assertRaises(RepoAdapterError):
            cleanup_workspace(REPO_ROOT)
        with self.assertRaises(RepoAdapterError):
            cleanup_workspace(REPO_ROOT / "benchmarks")
        with self.assertRaises(RepoAdapterError):
            cleanup_workspace(Path("/"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_dir = root / "real_target"
            real_dir.mkdir()
            (real_dir / "keep.txt").write_text("keep", encoding="utf-8")
            link_dir = root / "symlink_dir"
            link_dir.symlink_to(real_dir, target_is_directory=True)
            with self.assertRaises(RepoAdapterError):
                cleanup_workspace(link_dir)
            self.assertTrue((real_dir / "keep.txt").is_file())


if __name__ == "__main__":
    unittest.main()
