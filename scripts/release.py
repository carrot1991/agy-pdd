#!/usr/bin/env python3
"""Zero-dependency SemVer & GitLab Release manager for agy-pdd.

Single source of truth: `plugin.json` ("version").

Subcommands:
  check                 Verify version consistency across plugin files, CHANGELOG.md, README.md,
                        and optionally run `scripts/validate_plugin.py`.
  bump <target>         Bump version (major|minor|patch|X.Y.Z) across synced files & CHANGELOG.md.
  publish               Validate, create/push annotated tag `vX.Y.Z`, and create/update GitLab Release.
  sync-gitlab-releases  Ensure all local `v*` git tags have matching GitLab Releases from CHANGELOG.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


PLUGIN_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = PLUGIN_ROOT / "plugin.json"
CHANGELOG_PATH = PLUGIN_ROOT / "CHANGELOG.md"
README_PATH = PLUGIN_ROOT / "README.md"
SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")

# Files whose version markers are kept in lockstep with plugin.json
SYNC_RULES: list[tuple[str, str, str]] = [
    ("scripts/agy_pdd_workflow.py", r"\(v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?\)", "(v{ver})"),
    ("scripts/handoff_stop_guard.py", r"\(v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?\)", "(v{ver})"),
    ("scripts/validate_plugin.py", r"\(v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?\)", "(v{ver})"),
    ("skills/agy-pdd/SKILL.md", r"（v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?）", "（v{ver}）"),
    ("rules/handoff-protocol.md", r"（v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?）", "（v{ver}）"),
    ("README.md", r"badge/Release-v\d+\.\d+\.\d+(?:--[0-9A-Za-z.-]+)?-", "badge/Release-v{badge_ver}-"),
]


def read_manifest_version() -> str:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    ver = str(data.get("version", "")).strip()
    if not SEMVER_RE.match(ver):
        raise SystemExit(f"Invalid SemVer in plugin.json: {ver!r}")
    return ver


def parse_changelog_sections(text: str) -> dict[str, str]:
    """Extract release notes keyed by tag name (e.g. 'v2.1.3')."""
    sections: dict[str, str] = {}
    matches = list(re.finditer(r"^##\s+\[(v[^\]]+)\](?:\s+-\s+[^\n]+)?\s*$", text, flags=re.MULTILINE))
    for idx, match in enumerate(matches):
        tag = match.group(1).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        # Strip trailing reference-link footer block if present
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


def infer_gitlab_project_url() -> tuple[str, str]:
    """Return (gitlab_base_url, project_path_with_namespace) from git origin remote."""
    raw = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=str(PLUGIN_ROOT),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if raw.startswith("git@"):
        # git@host:group/repo.git
        host_part, path_part = raw[4:].split(":", 1)
        base = f"https://{host_part}"
    else:
        parsed = urllib.parse.urlparse(raw)
        base = f"{parsed.scheme}://{parsed.netloc}"
        path_part = parsed.path.lstrip("/")
    project_path = re.sub(r"\.git$", "", path_part)
    return base.rstrip("/"), project_path


def load_gitlab_credentials() -> tuple[str, str]:
    url = os.environ.get("GITLAB_URL", "").strip()
    token = os.environ.get("GITLAB_TOKEN", "").strip()
    if url and token:
        return url.rstrip("/"), token

    # Fallback: load shared local-env environment if available
    helper_dir = Path.home() / ".agents" / "skills" / "local-env" / "scripts"
    if helper_dir.exists():
        sys.path.insert(0, str(helper_dir))
        try:
            from runtime import load_environment, require  # type: ignore

            load_environment()
            vals = require("GITLAB_TOKEN")
            return vals["GITLAB_URL"].rstrip("/"), vals["GITLAB_TOKEN"]
        except Exception as exc:
            raise SystemExit(f"Failed to load GITLAB_URL/GITLAB_TOKEN from local-env: {exc}") from exc

    raise SystemExit("GITLAB_URL and GITLAB_TOKEN environment variables are required for GitLab Release operations.")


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
            raise SystemExit(f"Failed to update release {tag_name}: HTTP {u_status} {u_body}")
        return f"Updated GitLab release {tag_name}"

    c_status, c_body = gitlab_api(
        base_url,
        token,
        "POST",
        f"/projects/{encoded_proj}/releases",
        {"name": title, "tag_name": tag_name, "description": description},
    )
    if c_status not in (200, 201):
        raise SystemExit(f"Failed to create release {tag_name}: HTTP {c_status} {c_body}")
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


def cmd_bump(args: argparse.Namespace) -> int:
    old_ver = read_manifest_version()
    new_ver = compute_next_version(old_ver, args.target)
    if new_ver == old_ver:
        print(f"Version is already {old_ver}")
        return 0

    badge_ver = new_ver.replace("-", "--")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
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
            base_url, project_path = infer_gitlab_project_url()
            cl = re.sub(
                r"^\[Unreleased\]:.*$",
                f"[Unreleased]: {base_url}/{project_path}/-/compare/v{new_ver}...main\n"
                f"[v{new_ver}]: {base_url}/{project_path}/-/compare/v{old_ver}...v{new_ver}",
                cl,
                count=1,
                flags=re.MULTILINE,
            )
            CHANGELOG_PATH.write_text(cl, encoding="utf-8")

    print(f"Bumped version: v{old_ver} -> v{new_ver}")
    print("Next steps:")
    print(f"  1. Fill in release notes under `## [v{new_ver}]` in CHANGELOG.md (and README.md summary if needed)")
    print("  2. Run `python3 scripts/release.py check`")
    print("  3. Commit your changes and run `python3 scripts/release.py publish`")
    return 0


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

    if not args.skip_push:
        if args.dry_run:
            print(f"[dry-run] Would push current branch and tag {tag} to origin")
        else:
            subprocess.run(["git", "push", "origin", "HEAD"], cwd=str(PLUGIN_ROOT), check=True)
            subprocess.run(["git", "push", "origin", tag], cwd=str(PLUGIN_ROOT), check=True)
            print(f"Pushed branch and tag {tag} to origin")

    _, project_path = infer_gitlab_project_url()
    base_url, token = load_gitlab_credentials()
    msg = upsert_gitlab_release(base_url, token, project_path, tag, notes, dry_run=args.dry_run)
    print(msg)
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

    _, project_path = infer_gitlab_project_url()
    base_url, token = load_gitlab_credentials()

    for tag in tags:
        notes = sections.get(tag)
        if not notes:
            print(f"Skipping {tag}: no matching section in CHANGELOG.md")
            continue
        msg = upsert_gitlab_release(base_url, token, project_path, tag, notes, dry_run=args.dry_run)
        print(msg)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="SemVer & GitLab Release manager for agy-pdd")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Check version sync and run plugin validator")
    p_check.add_argument("--skip-validate", action="store_true", help="Skip running scripts/validate_plugin.py")
    p_check.set_defaults(func=cmd_check)

    p_bump = sub.add_parser("bump", help="Bump version across plugin.json, scripts, docs, and CHANGELOG.md")
    p_bump.add_argument("target", help="major | minor | patch | X.Y.Z")
    p_bump.set_defaults(func=cmd_bump)

    p_pub = sub.add_parser("publish", help="Validate, tag, push, and create/update GitLab Release")
    p_pub.add_argument("--version", default="", help="Override tag version (defaults to v<plugin.json version>)")
    p_pub.add_argument("--dry-run", action="store_true", help="Preview actions without mutating git or GitLab")
    p_pub.add_argument("--skip-validate", action="store_true", help="Skip running scripts/validate_plugin.py")
    p_pub.add_argument("--skip-push", action="store_true", help="Do not run git push before GitLab Release")
    p_pub.add_argument("--allow-dirty", action="store_true", help="Allow publishing with uncommitted changes")
    p_pub.set_defaults(func=cmd_publish)

    p_sync = sub.add_parser("sync-gitlab-releases", help="Sync all local v* tags to GitLab Releases using CHANGELOG.md")
    p_sync.add_argument("--dry-run", action="store_true", help="Preview actions without calling GitLab write APIs")
    p_sync.set_defaults(func=cmd_sync_gitlab_releases)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
