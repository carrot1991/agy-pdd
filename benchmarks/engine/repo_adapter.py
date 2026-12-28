"""Isolated repository workspace adapter for agy-pdd benchmarks.

Zero external dependencies: Python 3.9+ standard library only.
"""

from __future__ import annotations

import io
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Sequence

from benchmarks.engine.schema import (
    CaseSpec,
    SchemaValidationError,
    _is_valid_git_ref,
    parse_arm_spec,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_FIXTURE_REPO_DIR = REPO_ROOT / "benchmarks" / "fixture_repo"

_IGNORE_COPY_NAMES = ("__pycache__", ".git", ".handoff", ".pytest_cache")
_GIT_IDENTITY_ARGS = (
    "-c",
    "user.name=Benchmark Runner",
    "-c",
    "user.email=benchmark@example.invalid",
)


class RepoAdapterError(RuntimeError):
    """Raised when workspace preparation, injection, export, or cleanup fails."""


@dataclass
class PreparedWorkspace:
    """Isolated temporary git repository workspace with optional local bare remote."""

    workspace_dir: Path
    temp_root: Path
    bare_remote_dir: Path | None
    source_mode: str
    base_commit: str
    injected_dirty_files: list[str] = field(default_factory=list)
    injected_patch: str | None = None
    injected_handoff_dir: str | None = None
    symlink_paths: list[str] = field(default_factory=list)

    def cleanup(self) -> None:
        cleanup_workspace(self)

    def __enter__(self) -> PreparedWorkspace:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.cleanup()


@dataclass
class ExportedWorkflowScript:
    """Workflow script extracted from a specific git ref into an isolated temp dir."""

    script_path: Path
    temp_dir: Path
    git_ref: str
    resolved_commit: str

    def cleanup(self) -> None:
        cleanup_workspace(self)

    def __enter__(self) -> ExportedWorkflowScript:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.cleanup()


def _run_git(
    cwd: Path,
    args: list[str],
    *,
    binary: bool = False,
    timeout: int = 60,
    with_identity: bool = False,
) -> subprocess.CompletedProcess:
    git_bin = shutil.which("git")
    if not git_bin:
        raise RepoAdapterError("git binary not found in PATH")
    cmd = [git_bin, "-c", "core.quotepath=false"]
    if with_identity:
        cmd.extend(_GIT_IDENTITY_ARGS)
    cmd.extend(args)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=not binary,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RepoAdapterError(f"git command failed to execute ({' '.join(args)}): {exc}") from exc
    if proc.returncode != 0:
        stderr_raw = proc.stderr
        stderr_text = (
            stderr_raw.decode("utf-8", errors="replace")
            if isinstance(stderr_raw, bytes)
            else str(stderr_raw)
        ).strip()
        raise RepoAdapterError(
            f"git {' '.join(args)} failed (rc={proc.returncode}): {stderr_text}"
        )
    return proc


def _validate_safe_rel_posix(raw_path: str, *, label: str, forbid_git: bool = False) -> PurePosixPath:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise RepoAdapterError(f"{label} must be a non-empty relative path")
    cleaned = raw_path.strip()
    if cleaned.startswith("/") or cleaned.startswith("\\") or "\x00" in cleaned:
        raise RepoAdapterError(f"{label} must be a relative path: {raw_path!r}")
    if len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha():
        raise RepoAdapterError(f"{label} must be a relative path: {raw_path!r}")
    normalized = cleaned.replace("\\", "/")
    posix = PurePosixPath(normalized)
    if ".." in posix.parts:
        raise RepoAdapterError(f"{label} must not contain '..' traversal: {raw_path!r}")
    if str(posix) in ("", "."):
        raise RepoAdapterError(f"{label} must reference a specific path: {raw_path!r}")
    if forbid_git and posix.parts[0] == ".git":
        raise RepoAdapterError(f"{label} must not modify .git/: {raw_path!r}")
    return posix


def _resolve_case_asset(
    rel_path: str,
    *,
    case_dir: Path | None,
    label: str,
) -> Path:
    posix = _validate_safe_rel_posix(rel_path, label=label)
    if case_dir is None:
        raise RepoAdapterError(
            f"{label} '{rel_path}' requires case_dir to be specified"
        )
    base_dir = Path(case_dir).resolve()
    target = (base_dir / Path(*posix.parts)).resolve()
    try:
        target.relative_to(base_dir)
    except ValueError as exc:
        raise RepoAdapterError(
            f"{label} escapes case_dir: {rel_path!r}"
        ) from exc
    return target


def _safe_extract_tar_bytes(tar_bytes: bytes, dest_dir: Path) -> None:
    """Safely extract a git archive tar stream in Python 3.9+ without filter='data'."""
    dest_resolved = dest_dir.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
            for member in tf.getmembers():
                # Skip pax global headers created by git archive
                if member.name == "pax_global_header":
                    continue
                rel = _validate_safe_rel_posix(member.name, label="tar member")
                target = (dest_resolved / Path(*rel.parts)).resolve()
                try:
                    target.relative_to(dest_resolved)
                except ValueError as exc:
                    raise RepoAdapterError(
                        f"tar member escapes destination directory: {member.name!r}"
                    ) from exc

                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src_file = tf.extractfile(member)
                    if src_file is None:
                        raise RepoAdapterError(f"failed to read tar member: {member.name!r}")
                    with src_file, open(target, "wb") as out_handle:
                        shutil.copyfileobj(src_file, out_handle)
                    if member.mode & stat.S_IXUSR:
                        current_mode = os.stat(target).st_mode
                        os.chmod(target, current_mode | stat.S_IXUSR)
                elif member.issym():
                    link_target = member.linkname
                    if not link_target or link_target.startswith("/"):
                        raise RepoAdapterError(
                            f"refusing absolute symlink in archive: {member.name!r} -> {link_target!r}"
                        )
                    resolved_link = (target.parent / link_target).resolve()
                    try:
                        resolved_link.relative_to(dest_resolved)
                    except ValueError as exc:
                        raise RepoAdapterError(
                            f"refusing escaping symlink in archive: {member.name!r} -> {link_target!r}"
                        ) from exc
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists() or target.is_symlink():
                        target.unlink()
                    os.symlink(link_target, target, target_is_directory=resolved_link.is_dir())
                else:
                    raise RepoAdapterError(
                        f"unsupported tar member type in archive: {member.name!r}"
                    )
    except (tarfile.TarError, OSError) as exc:
        raise RepoAdapterError(f"failed to extract git archive: {exc}") from exc


def _copy_fixture_tree(src: Path, dst: Path) -> None:
    def _ignore(_dir: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        for name in names:
            if name in _IGNORE_COPY_NAMES or name.endswith(".pyc"):
                ignored.add(name)
        return ignored

    try:
        shutil.copytree(src, dst, ignore=_ignore)
    except OSError as exc:
        raise RepoAdapterError(f"failed to copy fixture repo from {src} to {dst}: {exc}") from exc


def resolve_repo_source_path(raw_path: str | Path) -> Path:
    """Resolve an external repo path string with environment variable and ``~`` expansion."""
    expanded = os.path.expanduser(os.path.expandvars(str(raw_path).strip()))
    if not expanded:
        raise RepoAdapterError("external repo path resolved to empty string")
    return Path(expanded).resolve()


def _copy_tree_overlay(src: Path, dst: Path) -> None:
    """Recursively copy ``src`` into ``dst``, merging directories and overwriting files."""
    dst_resolved = dst.resolve()
    src_resolved = src.resolve()
    for root, dirs, files in os.walk(src_resolved):
        dirs[:] = [d for d in dirs if d not in _IGNORE_COPY_NAMES]
        rel_root = Path(root).relative_to(src_resolved)
        target_dir = (dst_resolved / rel_root).resolve()
        try:
            target_dir.relative_to(dst_resolved)
        except ValueError as exc:
            raise RepoAdapterError(f"overlay directory escapes workspace: {rel_root}") from exc
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname in files:
            if fname in _IGNORE_COPY_NAMES or fname.endswith(".pyc"):
                continue
            src_file = Path(root) / fname
            dst_file = target_dir / fname
            shutil.copy2(src_file, dst_file)


def _apply_pre_commit_presets(
    workspace_dir: Path,
    case_spec: CaseSpec | None,
    case_dir: Path | None,
) -> None:
    """Apply ``preset_overlay_dir`` and ``base_patch`` before the initial HEAD commit."""
    if case_spec is None:
        return
    if case_spec.preset_overlay_dir:
        overlay_src = _resolve_case_asset(
            case_spec.preset_overlay_dir,
            case_dir=case_dir,
            label="preset_overlay_dir",
        )
        if not overlay_src.is_dir():
            raise RepoAdapterError(
                f"preset_overlay_dir directory not found: {overlay_src}"
            )
        _copy_tree_overlay(overlay_src, workspace_dir)
    if case_spec.base_patch:
        patch_path = _resolve_case_asset(
            case_spec.base_patch,
            case_dir=case_dir,
            label="base_patch",
        )
        if not patch_path.is_file():
            raise RepoAdapterError(f"base_patch file not found: {patch_path}")
        _run_git(workspace_dir, ["apply", "--whitespace=nowarn", str(patch_path)])


def _setup_external_symlinks(
    src_repo: Path,
    workspace_dir: Path,
    symlink_paths: Sequence[str] | None,
) -> list[str]:
    """Create read-only symlinks into ``src_repo`` and exclude them via ``.git/info/exclude``."""
    if not symlink_paths:
        return []
    src_resolved = src_repo.resolve()
    ws_resolved = workspace_dir.resolve()
    exclude_path = ws_resolved / ".git" / "info" / "exclude"
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    existing_excludes = (
        exclude_path.read_text(encoding="utf-8") if exclude_path.is_file() else ""
    )
    exclude_lines = [ln for ln in existing_excludes.splitlines()]
    created: list[str] = []

    for raw_rel in symlink_paths:
        posix = _validate_safe_rel_posix(
            raw_rel,
            label="symlink_paths entry",
            forbid_git=True,
        )
        src_target = (src_resolved / Path(*posix.parts)).resolve()
        try:
            src_target.relative_to(src_resolved)
        except ValueError as exc:
            raise RepoAdapterError(
                f"symlink_paths source escapes external repo: {raw_rel!r}"
            ) from exc
        if not src_target.exists():
            raise RepoAdapterError(
                f"symlink_paths source does not exist in external repo: {src_target}"
            )
        dst_link = (ws_resolved / Path(*posix.parts))
        dst_link.parent.mkdir(parents=True, exist_ok=True)
        if dst_link.is_symlink() or dst_link.is_file():
            dst_link.unlink()
        elif dst_link.is_dir():
            _rmtree_readonly(dst_link)
        os.symlink(str(src_target), str(dst_link), target_is_directory=src_target.is_dir())
        rel_str = posix.as_posix()
        created.append(rel_str)
        pattern = f"/{rel_str}"
        if pattern not in exclude_lines:
            exclude_lines.append(pattern)

    exclude_path.write_text("\n".join(exclude_lines) + "\n", encoding="utf-8")
    return created


def _init_git_repo_with_bare_remote(
    workspace_dir: Path,
    bare_remote_dir: Path,
    *,
    pre_commit_fn: Callable[[Path], None] | None = None,
) -> str:
    bare_remote_dir.parent.mkdir(parents=True, exist_ok=True)
    _run_git(bare_remote_dir.parent, ["init", "--bare", str(bare_remote_dir)])

    try:
        _run_git(workspace_dir, ["init", "-b", "main"])
    except RepoAdapterError:
        _run_git(workspace_dir, ["init"])
        _run_git(workspace_dir, ["symbolic-ref", "HEAD", "refs/heads/main"])

    if pre_commit_fn is not None:
        pre_commit_fn(workspace_dir)

    _run_git(workspace_dir, ["add", "-A"])
    _run_git(
        workspace_dir,
        [
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--no-verify",
            "--allow-empty",
            "-m",
            "chore: initialize isolated benchmark workspace",
        ],
        with_identity=True,
    )
    _run_git(workspace_dir, ["remote", "add", "origin", str(bare_remote_dir)])
    _run_git(workspace_dir, ["push", "-u", "origin", "main"])
    commit_proc = _run_git(workspace_dir, ["rev-parse", "HEAD"])
    return str(commit_proc.stdout).strip()


def _apply_case_presets(
    workspace_dir: Path,
    case_spec: CaseSpec | None,
    case_dir: Path | None,
) -> tuple[list[str], str | None, str | None]:
    if case_spec is None:
        return [], None, None

    applied_patch: str | None = None
    injected_dirty: list[str] = []
    injected_handoff: str | None = None

    # 1. Apply preset_patch as unstaged working tree diff
    if case_spec.preset_patch:
        patch_path = _resolve_case_asset(
            case_spec.preset_patch,
            case_dir=case_dir,
            label="preset_patch",
        )
        if not patch_path.is_file():
            raise RepoAdapterError(f"preset_patch file not found: {patch_path}")
        _run_git(workspace_dir, ["apply", "--whitespace=nowarn", str(patch_path)])
        applied_patch = case_spec.preset_patch

    # 2. Write preset_dirty_files
    ws_resolved = workspace_dir.resolve()
    for rel_file, content in case_spec.preset_dirty_files.items():
        posix = _validate_safe_rel_posix(
            rel_file,
            label="preset_dirty_files key",
            forbid_git=True,
        )
        target = (ws_resolved / Path(*posix.parts)).resolve()
        try:
            target.relative_to(ws_resolved)
        except ValueError as exc:
            raise RepoAdapterError(
                f"preset_dirty_files path escapes workspace: {rel_file!r}"
            ) from exc
        if not isinstance(content, str):
            raise RepoAdapterError(
                f"preset_dirty_files[{rel_file!r}] content must be a string"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        injected_dirty.append(posix.as_posix())

    # 3. Copy preset_handoff_dir into workspace/.handoff/
    if case_spec.preset_handoff_dir:
        handoff_src = _resolve_case_asset(
            case_spec.preset_handoff_dir,
            case_dir=case_dir,
            label="preset_handoff_dir",
        )
        if not handoff_src.is_dir():
            raise RepoAdapterError(
                f"preset_handoff_dir directory not found: {handoff_src}"
            )
        handoff_dst = ws_resolved / ".handoff"
        handoff_dst.mkdir(parents=True, exist_ok=True)
        try:
            for item in handoff_src.iterdir():
                target = handoff_dst / item.name
                if item.is_dir():
                    shutil.copytree(item, target, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, target)
        except OSError as exc:
            raise RepoAdapterError(
                f"failed to copy preset_handoff_dir from {handoff_src}: {exc}"
            ) from exc
        injected_handoff = case_spec.preset_handoff_dir

    return injected_dirty, applied_patch, injected_handoff


def _is_git_repository(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        proc = _run_git(path, ["rev-parse", "--is-inside-work-tree"])
    except RepoAdapterError:
        return False
    return str(proc.stdout).strip().lower() == "true"


def _resolve_commit(repo_path: Path, git_ref: str) -> str:
    if not _is_valid_git_ref(git_ref):
        raise RepoAdapterError(f"invalid git ref: {git_ref!r}")
    proc = _run_git(repo_path, ["rev-parse", "--verify", f"{git_ref}^{{commit}}"])
    commit = str(proc.stdout).strip()
    if not commit:
        raise RepoAdapterError(f"could not resolve commit for ref: {git_ref!r}")
    return commit


def _parse_export_git_ref(raw_ref: str) -> str:
    if not isinstance(raw_ref, str) or not raw_ref.strip():
        raise RepoAdapterError("git_ref must be a non-empty string")
    cleaned = raw_ref.strip()
    if cleaned.startswith("pdd@"):
        try:
            arm = parse_arm_spec(cleaned)
        except SchemaValidationError as exc:
            raise RepoAdapterError(f"invalid arm ref {raw_ref!r}: {exc}") from exc
        if not arm.git_ref:
            raise RepoAdapterError(f"arm spec missing @git_ref: {raw_ref!r}")
        return arm.git_ref
    if not _is_valid_git_ref(cleaned):
        raise RepoAdapterError(f"invalid git ref: {raw_ref!r}")
    return cleaned


def _make_temp_root(prefix: str, temp_parent: Path | None) -> Path:
    parent_str: str | None = None
    if temp_parent is not None:
        parent_path = Path(temp_parent)
        parent_path.mkdir(parents=True, exist_ok=True)
        parent_str = str(parent_path)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=parent_str)).resolve()


def _rmtree_readonly(target: Path) -> None:
    """Remove a directory tree, clearing read-only attributes (e.g. .git/objects on Windows)."""
    def _handle_exc(func: Callable[..., Any], path_str: str, _exc: Any) -> None:
        try:
            mode = os.stat(path_str).st_mode
            if stat.S_ISDIR(mode):
                os.chmod(path_str, mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
            else:
                os.chmod(path_str, mode | stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        func(path_str)

    if sys.version_info >= (3, 12):
        shutil.rmtree(target, onexc=_handle_exc)
    else:
        shutil.rmtree(target, onerror=_handle_exc)


def _safe_remove_dir(target: Path) -> None:
    if target.is_symlink():
        raise RepoAdapterError(f"refusing to delete symlink path: {target}")
    if not target.exists():
        return
    resolved = target.resolve()
    repo_resolved = REPO_ROOT.resolve()
    home_resolved = Path.home().resolve()

    if resolved == resolved.parent:
        raise RepoAdapterError(f"refusing to delete filesystem root: {resolved}")
    if resolved == home_resolved:
        raise RepoAdapterError(f"refusing to delete home directory: {resolved}")
    if resolved == repo_resolved:
        raise RepoAdapterError(f"refusing to delete main repository: {resolved}")
    try:
        repo_resolved.relative_to(resolved)
    except ValueError:
        pass
    else:
        raise RepoAdapterError(
            f"refusing to delete directory containing main repository: {resolved}"
        )
    try:
        resolved.relative_to(repo_resolved)
    except ValueError:
        pass
    else:
        raise RepoAdapterError(
            f"refusing to delete directory inside main repository: {resolved}"
        )

    try:
        _rmtree_readonly(resolved)
    except OSError as exc:
        raise RepoAdapterError(f"failed to remove directory {resolved}: {exc}") from exc


def prepare_fixture_repo(
    *,
    fixture_src: Path = DEFAULT_FIXTURE_REPO_DIR,
    case_spec: CaseSpec | None = None,
    case_dir: Path | None = None,
    temp_parent: Path | None = None,
) -> PreparedWorkspace:
    """Copy the built-in fixture repo into an isolated temp git workspace."""
    src_path = Path(fixture_src)
    if not src_path.is_dir():
        raise RepoAdapterError(f"fixture repository directory not found: {src_path}")

    temp_root = _make_temp_root("agy-pdd-fixture-", temp_parent)
    workspace_dir = temp_root / "repo"
    bare_remote_dir = temp_root / "remote.git"
    try:
        _copy_fixture_tree(src_path, workspace_dir)
        base_commit = _init_git_repo_with_bare_remote(
            workspace_dir,
            bare_remote_dir,
            pre_commit_fn=lambda ws: _apply_pre_commit_presets(ws, case_spec, case_dir),
        )
        dirty, patch, handoff = _apply_case_presets(workspace_dir, case_spec, case_dir)
        return PreparedWorkspace(
            workspace_dir=workspace_dir,
            temp_root=temp_root,
            bare_remote_dir=bare_remote_dir,
            source_mode="fixture",
            base_commit=base_commit,
            injected_dirty_files=dirty,
            injected_patch=patch,
            injected_handoff_dir=handoff,
        )
    except Exception:
        _safe_remove_dir(temp_root)
        raise


def prepare_external_repo(
    external_repo_path: Path | str,
    base_commit: str,
    *,
    case_spec: CaseSpec | None = None,
    case_dir: Path | None = None,
    temp_parent: Path | None = None,
    symlink_paths: Sequence[str] | None = None,
) -> PreparedWorkspace:
    """Extract a historical commit of an external git repo into an isolated workspace.

    The returned ``PreparedWorkspace.base_commit`` records the resolved commit SHA
    from the source external repository (not the newly initialized HEAD SHA in the
    isolated temp workspace).
    """
    src_repo = resolve_repo_source_path(external_repo_path)
    if not src_repo.exists() or not src_repo.is_dir():
        raise RepoAdapterError(f"external repository path not found: {src_repo}")
    if not _is_git_repository(src_repo):
        raise RepoAdapterError(f"external path is not a git repository: {src_repo}")

    resolved_commit = _resolve_commit(src_repo, base_commit)
    eff_symlinks: Sequence[str] | None = symlink_paths
    if eff_symlinks is None and case_spec is not None and isinstance(case_spec.repo_source, dict):
        raw_links = case_spec.repo_source.get("symlink_paths")
        if isinstance(raw_links, list):
            eff_symlinks = [str(x) for x in raw_links]

    temp_root = _make_temp_root("agy-pdd-external-", temp_parent)
    workspace_dir = temp_root / "repo"
    bare_remote_dir = temp_root / "remote.git"
    try:
        archive_proc = _run_git(
            src_repo,
            ["archive", "--format=tar", resolved_commit],
            binary=True,
        )
        _safe_extract_tar_bytes(bytes(archive_proc.stdout), workspace_dir)
        _init_git_repo_with_bare_remote(
            workspace_dir,
            bare_remote_dir,
            pre_commit_fn=lambda ws: _apply_pre_commit_presets(ws, case_spec, case_dir),
        )
        created_links = _setup_external_symlinks(src_repo, workspace_dir, eff_symlinks)
        dirty, patch, handoff = _apply_case_presets(workspace_dir, case_spec, case_dir)
        return PreparedWorkspace(
            workspace_dir=workspace_dir,
            temp_root=temp_root,
            bare_remote_dir=bare_remote_dir,
            source_mode="external",
            base_commit=resolved_commit,
            injected_dirty_files=dirty,
            injected_patch=patch,
            injected_handoff_dir=handoff,
            symlink_paths=created_links,
        )
    except Exception:
        _safe_remove_dir(temp_root)
        raise


def prepare_workspace(
    *,
    mode: str = "fixture",
    external_repo_path: Path | str | None = None,
    base_commit: str | None = None,
    fixture_src: Path = DEFAULT_FIXTURE_REPO_DIR,
    case_spec: CaseSpec | None = None,
    case_dir: Path | None = None,
    temp_parent: Path | None = None,
    symlink_paths: Sequence[str] | None = None,
) -> PreparedWorkspace:
    """Unified entry point to prepare either a fixture or external repository workspace."""
    if mode == "fixture":
        return prepare_fixture_repo(
            fixture_src=fixture_src,
            case_spec=case_spec,
            case_dir=case_dir,
            temp_parent=temp_parent,
        )
    if mode == "external":
        if external_repo_path is None:
            raise RepoAdapterError("external mode requires external_repo_path")
        if not base_commit:
            raise RepoAdapterError("external mode requires base_commit")
        return prepare_external_repo(
            external_repo_path,
            base_commit,
            case_spec=case_spec,
            case_dir=case_dir,
            temp_parent=temp_parent,
            symlink_paths=symlink_paths,
        )
    raise RepoAdapterError(f"unsupported workspace mode: {mode!r} (expected 'fixture' or 'external')")


def export_workflow_script(
    git_ref: str,
    *,
    repo_root: Path = REPO_ROOT,
    script_rel_path: str = "scripts/agy_pdd_workflow.py",
    temp_parent: Path | None = None,
) -> ExportedWorkflowScript:
    """Export a workflow script from a git ref without touching branches or working tree."""
    parsed_ref = _parse_export_git_ref(git_ref)
    posix_script = _validate_safe_rel_posix(script_rel_path, label="script_rel_path")
    src_repo = Path(repo_root)
    if not _is_git_repository(src_repo):
        raise RepoAdapterError(f"repo_root is not a git repository: {src_repo}")

    resolved_commit = _resolve_commit(src_repo, parsed_ref)
    rel_str = posix_script.as_posix()
    _run_git(src_repo, ["cat-file", "-e", f"{resolved_commit}:{rel_str}"])

    temp_dir = _make_temp_root("agy-pdd-script-", temp_parent)
    try:
        archive_proc = _run_git(
            src_repo,
            ["archive", "--format=tar", resolved_commit, "--", rel_str],
            binary=True,
        )
        _safe_extract_tar_bytes(bytes(archive_proc.stdout), temp_dir)
        script_path = (temp_dir / Path(*posix_script.parts)).resolve()
        if not script_path.is_file():
            raise RepoAdapterError(
                f"exported script missing after archive extraction: {rel_str}"
            )
        return ExportedWorkflowScript(
            script_path=script_path,
            temp_dir=temp_dir,
            git_ref=parsed_ref,
            resolved_commit=resolved_commit,
        )
    except Exception:
        _safe_remove_dir(temp_dir)
        raise


def cleanup_workspace(target: PreparedWorkspace | ExportedWorkflowScript | Path) -> None:
    """Safely delete an isolated benchmark workspace, bare remote, or exported script dir."""
    if isinstance(target, PreparedWorkspace):
        _safe_remove_dir(target.temp_root)
        if target.bare_remote_dir is not None:
            _safe_remove_dir(target.bare_remote_dir)
        return
    if isinstance(target, ExportedWorkflowScript):
        _safe_remove_dir(target.temp_dir)
        return
    if isinstance(target, Path):
        _safe_remove_dir(target)
        return
    raise RepoAdapterError(f"unsupported cleanup target type: {type(target).__name__}")
