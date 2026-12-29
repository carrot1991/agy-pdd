#!/usr/bin/env python3
"""Zero-dependency SemVer & Release manager for agy-pdd (GitHub & optional GitLab mirror).

Single source of truth: `plugin.json` ("version").

Subcommands:
  check                 Verify version consistency across plugin files, CHANGELOG.md, READMEs,
                        and optionally run `scripts/validate_plugin.py`.
  bump <target>         Bump version (major|minor|patch|X.Y.Z) across synced files & CHANGELOG.md.
  notes [tag]           Print extracted Markdown release notes for a tag (default: v<plugin.json version>).
  package [tag]         Build standardized release tarball (`agy-pdd-vX.Y.Z.tar.gz`) and `SHA256SUMS.txt`.
  publish               Validate, create/push annotated tag `vX.Y.Z`, build assets, and create/update Release
                        on GitHub (default), GitLab, or both (`--target github|gitlab|all`).
  sync-gitlab-releases  Ensure all local `v*` git tags have matching GitLab Releases from CHANGELOG.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from updater import RUNTIME_ITEMS, _sha256_file  # noqa: E402


PLUGIN_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = PLUGIN_ROOT / "plugin.json"
CHANGELOG_PATH = PLUGIN_ROOT / "CHANGELOG.md"
LOCAL_RELEASE_ENV_PATH = Path.home() / ".config" / "agy-pdd" / "release.env"
SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
DEFAULT_DIST_DIR = PLUGIN_ROOT / "dist"
PACKAGE_IGNORE_NAMES = frozenset({"__pycache__", ".DS_Store", ".handoff"})

# Files whose version markers are kept in lockstep with plugin.json
SYNC_RULES: list[tuple[str, str, str]] = [
    ("scripts/agy_pdd_workflow.py", r"\(v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?\)", "(v{ver})"),
    ("scripts/handoff_stop_guard.py", r"\(v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?\)", "(v{ver})"),
    ("scripts/validate_plugin.py", r"\(v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?\)", "(v{ver})"),
    ("skills/agy-pdd/SKILL.md", r"（v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?）", "（v{ver}）"),
    ("rules/handoff-protocol.md", r"（v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?）", "（v{ver}）"),
    ("README.md", r"badge/Release-v\d+\.\d+\.\d+(?:--[0-9A-Za-z.-]+)?-", "badge/Release-v{badge_ver}-"),
    ("README.en.md", r"badge/Release-v\d+\.\d+\.\d+(?:--[0-9A-Za-z.-]+)?-", "badge/Release-v{badge_ver}-"),
]


def load_local_env_file() -> dict[str, str]:
    """Optionally load KEY=VALUE pairs from ~/.config/agy-pdd/release.env (kept outside git)."""
    if not LOCAL_RELEASE_ENV_PATH.exists():
        return {}
    result: dict[str, str] = {}
    for raw_line in LOCAL_RELEASE_ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        result[key.strip()] = val.strip().strip('"').strip("'")
    return result


def get_config_value(key: str, default: str = "") -> str:
    env_val = os.environ.get(key, "").strip()
    if env_val:
        return env_val
    return load_local_env_file().get(key, default).strip()


def read_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def read_manifest_version() -> str:
    ver = str(read_manifest().get("version", "")).strip()
    if not SEMVER_RE.match(ver):
        raise SystemExit(f"Invalid SemVer in plugin.json: {ver!r}")
    return ver


def parse_changelog_sections(text: str) -> dict[str, str]:
    """Extract release notes keyed by tag name (e.g. 'v2.2.3')."""
    sections: dict[str, str] = {}
    matches = list(re.finditer(r"^##\s+\[(v[^\]]+)\](?:\s+-\s+[^\n]+)?\s*$", text, flags=re.MULTILINE))
    for idx, match in enumerate(matches):
        tag = match.group(1).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        body = re.sub(r"\n+\[[^\]]+\]:\s+https?://\S+(?:\n\[[^\]]+\]:\s+https?://\S+)*\s*$", "", body).strip()
        sections[tag] = body
    return sections


def check_sync(version: str) -> list[str]:
    errors: list[str] = []
    badge_ver = version.replace("-", "--")

    for rel, pattern, template in SYNC_RULES:
        path = PLUGIN_ROOT / rel
        if not path.exists():
            errors.append(f"Missing synced file: {rel}")
            continue
        content = path.read_text(encoding="utf-8")
        expected = template.format(ver=version, badge_ver=badge_ver)
        if expected not in content:
            errors.append(f"{rel} does not contain expected version marker {expected!r}")

    if not CHANGELOG_PATH.exists():
        errors.append("Missing CHANGELOG.md")
    else:
        sections = parse_changelog_sections(CHANGELOG_PATH.read_text(encoding="utf-8"))
        tag = f"v{version}"
        if tag not in sections or not sections[tag]:
            errors.append(f"CHANGELOG.md missing non-empty section `## [{tag}]`")

    return errors


def compute_next_version(current: str, target: str) -> str:
    if SEMVER_RE.match(target):
        return target
    base = current.split("-", 1)[0].split("+", 1)[0]
    major, minor, patch = (int(x) for x in base.split("."))
    if target == "major":
        return f"{major + 1}.0.0"
    if target == "minor":
        return f"{major}.{minor + 1}.0"
    if target == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise SystemExit(f"Unsupported bump target {target!r}: expected major|minor|patch|X.Y.Z")


def parse_remote_url(raw: str) -> tuple[str, str]:
    """Return (base_url, owner/repo) from an HTTPS or SSH git remote URL."""
    raw = raw.strip()
    if raw.startswith("git@"):
        host_part, path_part = raw[4:].split(":", 1)
        base = f"https://{host_part}"
    else:
        parsed = urllib.parse.urlparse(raw)
        base = f"{parsed.scheme}://{parsed.netloc}"
        path_part = parsed.path.lstrip("/")
    project_path = re.sub(r"\.git$", "", path_part).strip("/")
    return base.rstrip("/"), project_path


def get_remote_url(remote: str) -> str:
    res = subprocess.run(
        ["git", "remote", "get-url", remote],
        cwd=str(PLUGIN_ROOT),
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return ""
    return res.stdout.strip()


def infer_public_repo_url() -> str:
    """Resolve the public repository HTTPS URL for CHANGELOG links (never leaks private remotes)."""
    configured = get_config_value("PUBLIC_REPO_URL")
    if configured:
        return configured.rstrip("/")

    manifest_repo = str(read_manifest().get("repository", "")).strip()
    if manifest_repo.startswith("https://"):
        return re.sub(r"\.git$", "", manifest_repo).rstrip("/")

    for candidate in ("origin", "github"):
        raw = get_remote_url(candidate)
        if raw and "github.com" in raw:
            base, project_path = parse_remote_url(raw)
            return f"{base}/{project_path}"

    raise SystemExit("Unable to infer public repository URL. Set `repository` in plugin.json or PUBLIC_REPO_URL.")


def infer_github_repo_slug(remote: str = "origin") -> str:
    for candidate in (remote, "origin", "github"):
        raw = get_remote_url(candidate)
        if raw and "github.com" in raw:
            _, project_path = parse_remote_url(raw)
            return project_path
    public_url = infer_public_repo_url()
    _, project_path = parse_remote_url(public_url)
    return project_path


def infer_gitlab_project_url(remote: str = "gitlab") -> tuple[str, str]:
    """Return (gitlab_base_url, project_path_with_namespace) from configured remote or GITLAB_PROJECT_PATH."""
    env_url = get_config_value("GITLAB_URL")
    env_proj = get_config_value("GITLAB_PROJECT_PATH")
    if env_url and env_proj:
        return env_url.rstrip("/"), env_proj.strip("/")

    for candidate in (remote, "gitlab", "origin"):
        raw = get_remote_url(candidate)
        if raw and "github.com" not in raw:
            return parse_remote_url(raw)

    raise SystemExit("Unable to resolve GitLab remote URL. Pass --gitlab-remote or set GITLAB_URL and GITLAB_PROJECT_PATH.")


def load_gitlab_credentials(remote: str = "gitlab") -> tuple[str, str]:
    url = get_config_value("GITLAB_URL")
    token = get_config_value("GITLAB_TOKEN")
    if not url:
        try:
            url, _ = infer_gitlab_project_url(remote)
        except SystemExit:
            url = ""
    if url and token:
        return url.rstrip("/"), token
    raise SystemExit(
        "GITLAB_URL and GITLAB_TOKEN are required for GitLab Release operations "
        f"(set env vars or configure {LOCAL_RELEASE_ENV_PATH})."
    )


def github_api(
    token: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "agy-pdd-release",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"https://api.github.com{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = body
        return exc.code, parsed


def collect_runtime_files(root: Path | None = None) -> list[Path]:
    """Return sorted relative POSIX paths for all runtime files packaged into a release."""
    base = root if root is not None else PLUGIN_ROOT
    files: list[Path] = []
    for rel in RUNTIME_ITEMS:
        item = base / rel
        if not item.exists() or item.is_symlink():
            continue
        if item.is_file():
            files.append(Path(rel))
            continue
        if item.is_dir():
            for dirpath, dirnames, filenames in os.walk(item):
                dirnames[:] = sorted(d for d in dirnames if d not in PACKAGE_IGNORE_NAMES)
                for fname in sorted(filenames):
                    if fname in PACKAGE_IGNORE_NAMES or fname.endswith(".pyc"):
                        continue
                    full = Path(dirpath) / fname
                    if full.is_symlink() or not full.is_file():
                        continue
                    files.append(full.relative_to(base))
    return sorted(files, key=lambda p: p.as_posix())


def get_commit_sha(ref: str = "HEAD", root: Path | None = None) -> str:
    base = root if root is not None else PLUGIN_ROOT
    res = subprocess.run(
        ["git", "rev-parse", f"{ref}^{{commit}}"],
        cwd=str(base),
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return ""
    sha = res.stdout.strip().lower()
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else ""


def build_release_archive(tag: str, output_dir: Path | None = None, root: Path | None = None) -> Path:
    """Create a deterministic `agy-pdd-<tag>.tar.gz` release archive containing runtime files."""
    base = root if root is not None else PLUGIN_ROOT
    out_dir = Path(output_dir) if output_dir is not None else DEFAULT_DIST_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    archive_name = f"agy-pdd-{tag}.tar.gz"
    archive_path = out_dir / archive_name
    prefix = f"agy-pdd-{tag}"
    runtime_files = collect_runtime_files(base)

    with archive_path.open("wb") as raw_fh:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh, mtime=0) as gz_fh:
            with tarfile.open(fileobj=gz_fh, mode="w", format=tarfile.GNU_FORMAT) as tf:
                for rel in runtime_files:
                    src = base / rel
                    data = src.read_bytes()
                    info = tarfile.TarInfo(name=f"{prefix}/{rel.as_posix()}")
                    info.size = len(data)
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    src_mode = stat.S_IMODE(src.stat().st_mode)
                    info.mode = 0o755 if (src_mode & 0o111) else 0o644
                    tf.addfile(info, fileobj=_BytesReader(data))

    return archive_path


class _BytesReader:
    """Minimal seekable-less readable stream wrapper for tarfile.addfile."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk = self._data[self._pos :]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk


def build_sha256sums(
    tag: str,
    commit_sha: str = "",
    archive_path: Path | None = None,
    output_dir: Path | None = None,
    root: Path | None = None,
) -> Path:
    """Generate `SHA256SUMS.txt` with `# tag:` / `# commit:` metadata, archive, and runtime file digests."""
    base = root if root is not None else PLUGIN_ROOT
    out_dir = Path(output_dir) if output_dir is not None else DEFAULT_DIST_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"# tag: {tag}"]
    resolved_commit = (
        commit_sha.strip().lower()
        if commit_sha
        else (get_commit_sha(tag, root=base) or get_commit_sha("HEAD", root=base))
    )
    if resolved_commit:
        if not re.fullmatch(r"[0-9a-f]{40}", resolved_commit):
            raise SystemExit(f"Invalid commit SHA for SHA256SUMS.txt: {commit_sha!r}")
        lines.append(f"# commit: {resolved_commit}")
    if archive_path is not None and archive_path.is_file():
        lines.append(f"{_sha256_file(archive_path)}  {archive_path.name}")
    for rel in collect_runtime_files(base):
        lines.append(f"{_sha256_file(base / rel)}  {rel.as_posix()}")
    checksums_path = out_dir / "SHA256SUMS.txt"
    checksums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return checksums_path


def build_release_artifacts(
    tag: str,
    output_dir: Path | None = None,
    commit_sha: str = "",
    root: Path | None = None,
) -> tuple[Path, Path]:
    if not tag.startswith("v"):
        tag = f"v{tag}"
    archive_path = build_release_archive(tag, output_dir=output_dir, root=root)
    checksums_path = build_sha256sums(
        tag,
        commit_sha=commit_sha,
        archive_path=archive_path,
        output_dir=output_dir,
        root=root,
    )
    return archive_path, checksums_path


def _upload_github_release_assets(
    token: str,
    repo_slug: str,
    release_id: int,
    asset_paths: list[Path],
) -> None:
    if not asset_paths:
        return
    _, existing_assets = github_api(token, "GET", f"/repos/{repo_slug}/releases/{release_id}/assets")
    existing_by_name: dict[str, int] = {}
    if isinstance(existing_assets, list):
        for item in existing_assets:
            if isinstance(item, dict) and item.get("name") and item.get("id"):
                existing_by_name[str(item["name"])] = int(item["id"])

    for asset_path in asset_paths:
        name = asset_path.name
        if name in existing_by_name:
            old_id = existing_by_name[name]
            d_status, d_body = github_api(token, "DELETE", f"/repos/{repo_slug}/releases/assets/{old_id}")
            if d_status not in (200, 204):
                raise SystemExit(f"Failed to replace existing release asset {name}: HTTP {d_status} {d_body}")

        encoded_name = urllib.parse.quote(name, safe="")
        upload_url = f"https://uploads.github.com/repos/{repo_slug}/releases/{release_id}/assets?name={encoded_name}"
        content_type = "application/gzip" if name.endswith(".tar.gz") else "text/plain; charset=utf-8"
        data = asset_path.read_bytes()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": content_type,
            "Content-Length": str(len(data)),
            "User-Agent": "agy-pdd-release",
        }
        req = urllib.request.Request(upload_url, data=data, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                if resp.status not in (200, 201):
                    raise SystemExit(f"Failed to upload release asset {name}: HTTP {resp.status}")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise SystemExit(f"Failed to upload release asset {name}: HTTP {exc.code} {body}") from exc


def upsert_github_release(
    repo_slug: str,
    tag_name: str,
    description: str,
    asset_paths: list[Path] | None = None,
    dry_run: bool = False,
) -> str:
    title = f"AGY PDD {tag_name}"
    assets = [Path(p) for p in (asset_paths or []) if Path(p).is_file()]
    if dry_run:
        asset_note = f" with assets {[p.name for p in assets]}" if assets else ""
        return f"[dry-run] Would upsert GitHub release {tag_name} ({title}) on {repo_slug}{asset_note}"

    token = get_config_value("GITHUB_TOKEN") or get_config_value("GH_TOKEN")
    if token:
        encoded_tag = urllib.parse.quote(tag_name, safe="")
        status, existing = github_api(token, "GET", f"/repos/{repo_slug}/releases/tags/{encoded_tag}")
        if status == 200 and isinstance(existing, dict) and existing.get("id"):
            rel_id = int(existing["id"])
            u_status, u_body = github_api(
                token,
                "PATCH",
                f"/repos/{repo_slug}/releases/{rel_id}",
                {"name": title, "body": description},
            )
            if u_status not in (200, 201):
                raise SystemExit(f"Failed to update GitHub release {tag_name}: HTTP {u_status} {u_body}")
            _upload_github_release_assets(token, repo_slug, rel_id, assets)
            return f"Updated GitHub release {tag_name}" + (f" ({len(assets)} assets uploaded)" if assets else "")

        c_status, c_body = github_api(
            token,
            "POST",
            f"/repos/{repo_slug}/releases",
            {"tag_name": tag_name, "name": title, "body": description},
        )
        if c_status not in (200, 201) or not isinstance(c_body, dict) or not c_body.get("id"):
            raise SystemExit(f"Failed to create GitHub release {tag_name}: HTTP {c_status} {c_body}")
        rel_id = int(c_body["id"])
        _upload_github_release_assets(token, repo_slug, rel_id, assets)
        return f"Created GitHub release {tag_name}" + (f" ({len(assets)} assets uploaded)" if assets else "")

    gh_bin = shutil.which("gh")
    if not gh_bin:
        raise SystemExit("GITHUB_TOKEN/GH_TOKEN env var or `gh` CLI is required for GitHub Release operations.")

    check = subprocess.run(
        [gh_bin, "release", "view", tag_name, "-R", repo_slug],
        cwd=str(PLUGIN_ROOT),
        capture_output=True,
        text=True,
    )
    if check.returncode == 0:
        subprocess.run(
            [gh_bin, "release", "edit", tag_name, "-R", repo_slug, "--title", title, "--notes", description],
            cwd=str(PLUGIN_ROOT),
            check=True,
        )
        if assets:
            subprocess.run(
                [gh_bin, "release", "upload", tag_name, *[str(p) for p in assets], "-R", repo_slug, "--clobber"],
                cwd=str(PLUGIN_ROOT),
                check=True,
            )
        return f"Updated GitHub release {tag_name} via gh CLI"

    create_cmd = [
        gh_bin,
        "release",
        "create",
        tag_name,
        *[str(p) for p in assets],
        "-R",
        repo_slug,
        "--title",
        title,
        "--notes",
        description,
    ]
    subprocess.run(create_cmd, cwd=str(PLUGIN_ROOT), check=True)
    return f"Created GitHub release {tag_name} via gh CLI"


def gitlab_api(
    base_url: str,
    token: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"PRIVATE-TOKEN": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base_url}/api/v4{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = body
        return exc.code, parsed


def upsert_gitlab_release(
    base_url: str,
    token: str,
    project_path: str,
    tag_name: str,
    description: str,
    dry_run: bool = False,
) -> str:
    encoded_proj = urllib.parse.quote(project_path, safe="")
    encoded_tag = urllib.parse.quote(tag_name, safe="")
    title = f"AGY PDD {tag_name}"

    if dry_run:
        return f"[dry-run] Would upsert GitLab release {tag_name} ({title}) on {project_path}"

    status, _ = gitlab_api(base_url, token, "GET", f"/projects/{encoded_proj}/releases/{encoded_tag}")
    if status == 200:
        u_status, u_body = gitlab_api(
            base_url,
            token,
            "PUT",
            f"/projects/{encoded_proj}/releases/{encoded_tag}",
            {"name": title, "description": description},
        )
        if u_status not in (200, 201):
            raise SystemExit(f"Failed to update GitLab release {tag_name}: HTTP {u_status} {u_body}")
        return f"Updated GitLab release {tag_name}"

    c_status, c_body = gitlab_api(
        base_url,
        token,
        "POST",
        f"/projects/{encoded_proj}/releases",
        {"name": title, "tag_name": tag_name, "description": description},
    )
    if c_status not in (200, 201):
        raise SystemExit(f"Failed to create GitLab release {tag_name}: HTTP {c_status} {c_body}")
    return f"Created GitLab release {tag_name}"


def cmd_check(args: argparse.Namespace) -> int:
    ver = read_manifest_version()
    errors = check_sync(ver)
    if errors:
        print(f"Version check FAILED for v{ver}:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"Version sync check PASSED: v{ver}")
    if not args.skip_validate:
        res = subprocess.run([sys.executable, str(PLUGIN_ROOT / "scripts" / "validate_plugin.py")], cwd=str(PLUGIN_ROOT))
        if res.returncode != 0:
            return res.returncode
    return 0


def cmd_package(args: argparse.Namespace) -> int:
    ver = read_manifest_version()
    tag = args.tag or f"v{ver}"
    if not tag.startswith("v"):
        tag = f"v{tag}"
    out_dir = Path(args.output_dir) if args.output_dir else DEFAULT_DIST_DIR
    archive_path, checksums_path = build_release_artifacts(
        tag,
        output_dir=out_dir,
        commit_sha=args.commit or "",
    )
    if args.json:
        print(
            json.dumps(
                {
                    "tag": tag,
                    "archive": str(archive_path),
                    "checksums": str(checksums_path),
                    "archiveSha256": _sha256_file(archive_path),
                },
                ensure_ascii=False,
            )
        )
    else:
        print(f"Built release archive: {archive_path}")
        print(f"Generated checksums:   {checksums_path}")
    return 0


def cmd_notes(args: argparse.Namespace) -> int:
    ver = read_manifest_version()
    tag = args.tag or f"v{ver}"
    if not tag.startswith("v"):
        tag = f"v{tag}"
    sections = parse_changelog_sections(CHANGELOG_PATH.read_text(encoding="utf-8"))
    notes = sections.get(tag)
    if not notes:
        raise SystemExit(f"CHANGELOG.md has no release notes for {tag}")
    print(notes)
    return 0


def cmd_bump(args: argparse.Namespace) -> int:
    old_ver = read_manifest_version()
    new_ver = compute_next_version(old_ver, args.target)
    if new_ver == old_ver:
        print(f"Version is already {old_ver}")
        return 0

    badge_ver = new_ver.replace("-", "--")
    manifest = read_manifest()
    manifest["version"] = new_ver
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for rel, pattern, template in SYNC_RULES:
        path = PLUGIN_ROOT / rel
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        replacement = template.format(ver=new_ver, badge_ver=badge_ver)
        updated, count = re.subn(pattern, replacement, text, count=1)
        if count == 0:
            print(f"Warning: pattern {pattern!r} did not match in {rel}", file=sys.stderr)
        else:
            path.write_text(updated, encoding="utf-8")

    # Insert new release heading into CHANGELOG.md under [Unreleased]
    if CHANGELOG_PATH.exists():
        cl = CHANGELOG_PATH.read_text(encoding="utf-8")
        today = dt.date.today().isoformat()
        heading = f"## [v{new_ver}] - {today}"
        if f"## [v{new_ver}]" not in cl:
            cl = cl.replace(
                "## [Unreleased]\n",
                f"## [Unreleased]\n\n{heading}\n\n### 新增\n- 待补充\n",
                1,
            )
            public_url = infer_public_repo_url()
            cl = re.sub(
                r"^\[Unreleased\]:.*$",
                f"[Unreleased]: {public_url}/compare/v{new_ver}...main\n"
                f"[v{new_ver}]: {public_url}/compare/v{old_ver}...v{new_ver}",
                cl,
                count=1,
                flags=re.MULTILINE,
            )
            CHANGELOG_PATH.write_text(cl, encoding="utf-8")

    print(f"Bumped version: v{old_ver} -> v{new_ver}")
    print("Next steps:")
    print(f"  1. Fill in release notes under `## [v{new_ver}]` in CHANGELOG.md (and README.md / README.en.md summaries)")
    print("  2. Run `python3 scripts/release.py check`")
    print("  3. Commit your changes and run `python3 scripts/release.py publish`")
    return 0


def _push_ref(remote: str, tag: str, dry_run: bool) -> None:
    if dry_run:
        print(f"[dry-run] Would push current branch and tag {tag} to {remote}")
        return
    subprocess.run(["git", "push", remote, "HEAD"], cwd=str(PLUGIN_ROOT), check=True)
    subprocess.run(["git", "push", remote, tag], cwd=str(PLUGIN_ROOT), check=True)
    print(f"Pushed branch and tag {tag} to {remote}")


def cmd_publish(args: argparse.Namespace) -> int:
    ver = read_manifest_version()
    tag = args.version or f"v{ver}"
    if not tag.startswith("v"):
        tag = f"v{tag}"

    errors = check_sync(ver)
    if errors:
        print("Release preflight FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    if not args.skip_validate:
        res = subprocess.run([sys.executable, str(PLUGIN_ROOT / "scripts" / "validate_plugin.py")], cwd=str(PLUGIN_ROOT))
        if res.returncode != 0:
            return res.returncode

    dirty = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(PLUGIN_ROOT),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if dirty and not args.allow_dirty:
        raise SystemExit("Working tree is dirty. Commit changes first or pass --allow-dirty.")

    sections = parse_changelog_sections(CHANGELOG_PATH.read_text(encoding="utf-8"))
    notes = sections.get(tag)
    if not notes:
        raise SystemExit(f"CHANGELOG.md has no release notes for {tag}")

    existing_tags = set(
        subprocess.run(["git", "tag", "-l"], cwd=str(PLUGIN_ROOT), capture_output=True, text=True, check=True)
        .stdout.splitlines()
    )
    if tag not in existing_tags:
        if args.dry_run:
            print(f"[dry-run] Would create annotated tag {tag} at HEAD")
        else:
            subprocess.run(
                ["git", "tag", "-a", tag, "-m", f"发布 agy-pdd 插件 {tag}"],
                cwd=str(PLUGIN_ROOT),
                check=True,
            )
            print(f"Created annotated git tag {tag}")

    targets = ["github", "gitlab"] if args.target == "all" else [args.target]

    if not args.skip_push:
        if "github" in targets:
            _push_ref(args.remote, tag, args.dry_run)
        if "gitlab" in targets:
            _push_ref(args.gitlab_remote, tag, args.dry_run)

    if not args.skip_release_api:
        if "github" in targets:
            repo_slug = infer_github_repo_slug(args.remote)
            if args.skip_assets:
                print(upsert_github_release(repo_slug, tag, notes, dry_run=args.dry_run))
            elif args.output_dir:
                out_dir = Path(args.output_dir)
                archive_path, checksums_path = build_release_artifacts(tag, output_dir=out_dir)
                print(
                    upsert_github_release(
                        repo_slug,
                        tag,
                        notes,
                        asset_paths=[archive_path, checksums_path],
                        dry_run=args.dry_run,
                    )
                )
            else:
                with tempfile.TemporaryDirectory(prefix="agy-pdd-release-") as tmp_dir:
                    archive_path, checksums_path = build_release_artifacts(tag, output_dir=Path(tmp_dir))
                    print(
                        upsert_github_release(
                            repo_slug,
                            tag,
                            notes,
                            asset_paths=[archive_path, checksums_path],
                            dry_run=args.dry_run,
                        )
                    )
        if "gitlab" in targets:
            _, project_path = infer_gitlab_project_url(args.gitlab_remote)
            base_url, token = load_gitlab_credentials(args.gitlab_remote)
            print(upsert_gitlab_release(base_url, token, project_path, tag, notes, dry_run=args.dry_run))

    return 0


def cmd_sync_gitlab_releases(args: argparse.Namespace) -> int:
    sections = parse_changelog_sections(CHANGELOG_PATH.read_text(encoding="utf-8"))
    tags = subprocess.run(
        ["git", "tag", "-l", "v*", "--sort=v:refname"],
        cwd=str(PLUGIN_ROOT),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    if not tags:
        print("No local v* tags found.")
        return 0

    _, project_path = infer_gitlab_project_url(args.gitlab_remote)
    base_url, token = load_gitlab_credentials(args.gitlab_remote)

    for tag in tags:
        notes = sections.get(tag)
        if not notes:
            print(f"Skipping {tag}: no matching section in CHANGELOG.md")
            continue
        msg = upsert_gitlab_release(base_url, token, project_path, tag, notes, dry_run=args.dry_run)
        print(msg)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="SemVer & Release manager for agy-pdd")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Check version sync and run plugin validator")
    p_check.add_argument("--skip-validate", action="store_true", help="Skip running scripts/validate_plugin.py")
    p_check.set_defaults(func=cmd_check)

    p_bump = sub.add_parser("bump", help="Bump version across plugin.json, scripts, docs, and CHANGELOG.md")
    p_bump.add_argument("target", help="major | minor | patch | X.Y.Z")
    p_bump.set_defaults(func=cmd_bump)

    p_notes = sub.add_parser("notes", help="Extract release notes for a tag from CHANGELOG.md")
    p_notes.add_argument("tag", nargs="?", default="", help="Tag name (default: v<plugin.json version>)")
    p_notes.set_defaults(func=cmd_notes)

    p_pkg = sub.add_parser("package", help="Build standardized release archive and SHA256SUMS.txt")
    p_pkg.add_argument("tag", nargs="?", default="", help="Tag name (default: v<plugin.json version>)")
    p_pkg.add_argument("--output-dir", default="dist", help="Output directory for release artifacts (default: dist)")
    p_pkg.add_argument("--commit", default="", help="Explicit commit SHA metadata for SHA256SUMS.txt")
    p_pkg.add_argument("--json", action="store_true", help="Output artifact paths as JSON")
    p_pkg.set_defaults(func=cmd_package)

    p_pub = sub.add_parser("publish", help="Validate, tag, push, and create/update Release")
    p_pub.add_argument("--version", default="", help="Override tag version (defaults to v<plugin.json version>)")
    p_pub.add_argument("--target", choices=("github", "gitlab", "all"), default="github", help="Release target(s)")
    p_pub.add_argument("--remote", default="origin", help="GitHub remote name (default: origin)")
    p_pub.add_argument("--gitlab-remote", default="gitlab", help="GitLab mirror remote name (default: gitlab)")
    p_pub.add_argument("--output-dir", default="", help="Optional directory to keep built release assets")
    p_pub.add_argument("--skip-assets", action="store_true", help="Do not build/upload tarball and SHA256SUMS.txt")
    p_pub.add_argument("--dry-run", action="store_true", help="Preview actions without mutating git or remotes")
    p_pub.add_argument("--skip-validate", action="store_true", help="Skip running scripts/validate_plugin.py")
    p_pub.add_argument("--skip-push", action="store_true", help="Do not run git push before creating Release")
    p_pub.add_argument("--skip-release-api", action="store_true", help="Only tag & push (let GitHub Actions publish Release)")
    p_pub.add_argument("--allow-dirty", action="store_true", help="Allow publishing with uncommitted changes")
    p_pub.set_defaults(func=cmd_publish)

    p_sync = sub.add_parser("sync-gitlab-releases", help="Sync all local v* tags to GitLab Releases using CHANGELOG.md")
    p_sync.add_argument("--gitlab-remote", default="gitlab", help="GitLab mirror remote name (default: gitlab)")
    p_sync.add_argument("--dry-run", action="store_true", help="Preview actions without calling GitLab write APIs")
    p_sync.set_defaults(func=cmd_sync_gitlab_releases)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
