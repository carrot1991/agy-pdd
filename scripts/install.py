#!/usr/bin/env python3
"""Zero-dependency cross-platform installer, updater, and uninstaller for agy-pdd.

Usage:
  python3 scripts/install.py [install] [--link | --copy] [--skip-validate]
  python3 scripts/install.py update [--check] [--force] [--prompt|-i] [--skip-version <ver|none>] [--json] [--ref <ref>] [--skip-validate]
  python3 scripts/install.py config [--auto-update notify|auto|off] [--interval <hours>] [--repo <url>] [--reset] [--json]
  python3 scripts/install.py uninstall
  python3 scripts/install.py status
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path


_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from updater import RUNTIME_ITEMS  # noqa: E402


PLUGIN_NAME = "agy-pdd"
LEGACY_PLUGIN_NAME = "plan-dev-review"
REPO_SLUG = "carrot1991/agy-pdd"
PLUGINS_DIR = Path.home() / ".gemini" / "config" / "plugins"
TARGET_DIR = PLUGINS_DIR / PLUGIN_NAME
LEGACY_DIR = PLUGINS_DIR / LEGACY_PLUGIN_NAME


def detect_source_root() -> Path | None:
    candidate = Path(__file__).resolve().parent.parent
    if (candidate / "plugin.json").exists():
        return candidate
    return None


def read_version(root: Path) -> str:
    manifest = root / "plugin.json"
    if not manifest.exists():
        return "unknown"
    try:
        return str(json.loads(manifest.read_text(encoding="utf-8")).get("version", "unknown"))
    except Exception:
        return "unknown"


def run_validator(plugin_root: Path, skip_validate: bool, stream=None) -> None:
    out = sys.stdout if stream is None else stream
    if skip_validate:
        print("[1/3] Skipping local validator (--skip-validate).", file=out)
        return
    validator = plugin_root / "scripts" / "validate_plugin.py"
    if not validator.exists():
        return
    print("[1/3] Running plugin structure & E2E validation...", file=out)
    stdout_target = None if out is sys.stdout else out
    subprocess.run(
        [sys.executable, str(validator)],
        cwd=str(plugin_root),
        stdout=stdout_target,
        stderr=out if out is not sys.stdout else None,
        check=True,
    )


def run_agy_post_install(target: Path, stream=None) -> None:
    out = sys.stdout if stream is None else stream
    agy_bin = shutil.which("agy")
    if not agy_bin:
        print("[3/3] Install complete (agy CLI not found in PATH; installed directly into global plugins dir).", file=out)
        return
    print("[3/3] Detected agy CLI, running strict validation & enable...", file=out)
    stdout_target = None if out is sys.stdout else out
    val = subprocess.run(
        [agy_bin, "plugin", "validate", "--strict", str(target)],
        stdout=stdout_target,
        stderr=out if out is not sys.stdout else None,
        check=False,
    )
    if val.returncode != 0:
        print("Warning: `agy plugin validate --strict` reported issues; please inspect output above.", file=sys.stderr)
    subprocess.run(
        [agy_bin, "plugin", "enable", PLUGIN_NAME],
        stdout=stdout_target,
        stderr=out if out is not sys.stdout else None,
        check=False,
    )


def copy_runtime_tree(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for rel in RUNTIME_ITEMS:
        src_item = src / rel
        if not src_item.exists():
            continue
        dst_item = dst / rel
        if src_item.is_dir():
            shutil.copytree(
                src_item,
                dst_item,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", ".handoff"),
            )
        else:
            shutil.copy2(src_item, dst_item)


def remove_existing_target(path: Path, backup_non_symlink: bool = True) -> None:
    if path.is_symlink():
        path.unlink()
        return
    if not path.exists():
        return
    if backup_non_symlink and not (path / "plugin.json").exists():
        stamp = dt.datetime.now().strftime("%Y%m%d%H%M%S")
        backup = path.with_name(f"{path.name}.bak.{stamp}")
        print(f"Backing up existing non-plugin directory to: {backup}")
        shutil.move(str(path), str(backup))
        return
    shutil.rmtree(path)


def cleanup_legacy() -> None:
    if LEGACY_DIR.is_symlink():
        print(f"Removing legacy symlink: {LEGACY_DIR}")
        LEGACY_DIR.unlink()


def download_release_archive(ref: str, dest_dir: Path) -> Path:
    if ref == "main" or not ref.startswith("v"):
        url = f"https://github.com/{REPO_SLUG}/archive/refs/heads/{ref}.zip"
    else:
        url = f"https://github.com/{REPO_SLUG}/archive/refs/tags/{ref}.zip"
    zip_path = dest_dir / "source.zip"
    print(f"Downloading {url} ...")
    req = urllib.request.Request(url, headers={"User-Agent": "agy-pdd-installer"})
    with urllib.request.urlopen(req, timeout=60) as resp, zip_path.open("wb") as out:
        shutil.copyfileobj(resp, out)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(dest_dir / "extracted")
    candidates = [p for p in (dest_dir / "extracted").iterdir() if p.is_dir() and (p / "plugin.json").exists()]
    if not candidates:
        raise SystemExit(f"Downloaded archive from {url} does not contain plugin.json")
    return candidates[0]


def cmd_install(args: argparse.Namespace) -> int:
    src = detect_source_root()
    use_link = args.link or (not args.copy and os.name != "nt" and src is not None and src.resolve() != TARGET_DIR.resolve())

    if src is None:
        with tempfile.TemporaryDirectory(prefix="agy-pdd-install-") as tmp:
            extracted = download_release_archive(args.ref, Path(tmp))
            run_validator(extracted, args.skip_validate)
            PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
            print(f"[2/3] Installing {PLUGIN_NAME} v{read_version(extracted)} to {TARGET_DIR} ...")
            remove_existing_target(TARGET_DIR)
            cleanup_legacy()
            copy_runtime_tree(extracted, TARGET_DIR)
            run_agy_post_install(TARGET_DIR)
        print_success_banner()
        return 0

    run_validator(src, args.skip_validate)
    PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
    cleanup_legacy()

    if src.resolve() == TARGET_DIR.resolve():
        print(f"[2/3] Plugin already located at target directory: {TARGET_DIR}")
    elif use_link:
        print(f"[2/3] Linking {src} -> {TARGET_DIR}")
        remove_existing_target(TARGET_DIR)
        os.symlink(src, TARGET_DIR, target_is_directory=True)
    else:
        print(f"[2/3] Copying runtime files (v{read_version(src)}) to {TARGET_DIR}")
        remove_existing_target(TARGET_DIR)
        copy_runtime_tree(src, TARGET_DIR)

    run_agy_post_install(TARGET_DIR)
    print_success_banner()
    return 0


def _load_updater_module():
    scripts_dir = Path(__file__).resolve().parent
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import updater

    return updater


def _emit_json(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _cmd_update_ref(args: argparse.Namespace) -> int:
    if TARGET_DIR.is_symlink():
        real_dir = TARGET_DIR.resolve()
        if (real_dir / ".git").exists() and shutil.which("git"):
            print(f"Updating linked git checkout at {real_dir} ...")
            subprocess.run(["git", "pull", "--ff-only"], cwd=str(real_dir), check=True)
            run_validator(real_dir, args.skip_validate)
            run_agy_post_install(TARGET_DIR)
            print(f"Updated {PLUGIN_NAME} to v{read_version(real_dir)}.")
            return 0
    with tempfile.TemporaryDirectory(prefix="agy-pdd-update-") as tmp:
        extracted = download_release_archive(args.ref, Path(tmp))
        run_validator(extracted, args.skip_validate)
        PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
        print(f"[2/3] Updating {PLUGIN_NAME} to v{read_version(extracted)} at {TARGET_DIR} ...")
        remove_existing_target(TARGET_DIR)
        cleanup_legacy()
        copy_runtime_tree(extracted, TARGET_DIR)
        run_agy_post_install(TARGET_DIR)
    print(f"Updated {PLUGIN_NAME} to v{read_version(TARGET_DIR)}.")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    if getattr(args, "ref", ""):
        return _cmd_update_ref(args)

    updater = _load_updater_module()
    as_json = bool(getattr(args, "json", False))
    repo_override = getattr(args, "repo", "") or None
    plugin_dir = TARGET_DIR

    try:
        skip_ver = getattr(args, "skip_version", "")
        if skip_ver:
            if skip_ver.strip().lower() in ("none", "clear"):
                result = updater.set_skip_version(None, plugin_dir=plugin_dir)
                if as_json:
                    _emit_json(result)
                else:
                    print("Cleared skipped version.")
                return 0
            result = updater.set_skip_version(skip_ver, plugin_dir=plugin_dir)
            if as_json:
                _emit_json(result)
            else:
                print(f"Skipped version set to v{result['skippedVersion']}.")
            return 0

        if getattr(args, "check", False):
            result = updater.check_for_update(
                plugin_dir=plugin_dir,
                repo_override=repo_override,
                force=bool(getattr(args, "force", False)),
                record_notice=False,
            )
            if as_json:
                _emit_json({k: v for k, v in result.items() if k != "release"})
            else:
                status = result["status"]
                if status == "update_available":
                    print(
                        f"Update available: v{result['currentVersion']} -> v{result['latestVersion']} "
                        f"({result.get('releaseUrl', '')})"
                    )
                elif status == "skipped":
                    print(f"Update v{result['latestVersion']} is skipped.")
                elif status == "no_release":
                    print("No published GitHub release found.")
                else:
                    print(f"{PLUGIN_NAME} is up to date (v{result['currentVersion']}).")
            return 0

        if getattr(args, "prompt", False):
            check_res = updater.check_for_update(
                plugin_dir=plugin_dir,
                repo_override=repo_override,
                force=bool(getattr(args, "force", False)),
                record_notice=False,
            )
            if check_res.get("status") == "no_release":
                if as_json:
                    _emit_json({k: v for k, v in check_res.items() if k != "release"})
                else:
                    print("No published GitHub release found.")
                return 0
            if not check_res.get("updateAvailable") and not getattr(args, "force", False):
                if as_json:
                    _emit_json({k: v for k, v in check_res.items() if k != "release"})
                else:
                    print(f"{PLUGIN_NAME} is up to date (v{check_res['currentVersion']}).")
                return 0
            latest = check_res.get("latestVersion") or ""
            current = check_res.get("currentVersion") or ""
            rel_url = check_res.get("releaseUrl") or ""
            was_skipped = check_res.get("status") == "skipped"
            prompt_stream = sys.stderr if as_json else sys.stdout
            skipped_note = " [previously skipped]" if was_skipped else ""
            print(f"New release available{skipped_note}: v{current} -> v{latest} ({rel_url})", file=prompt_stream)
            try:
                if as_json:
                    sys.stderr.write("Proceed with update? [y]es/[n]o/[s]kip: ")
                    sys.stderr.flush()
                    answer = input().strip().lower()
                else:
                    answer = input("Proceed with update? [y]es/[n]o/[s]kip: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                if as_json:
                    _emit_json({"status": "cancelled", "latestVersion": latest, "currentVersion": current})
                else:
                    print("\nUpdate cancelled.", file=sys.stderr)
                return 0
            if answer in ("s", "skip"):
                skip_res = updater.set_skip_version(latest, plugin_dir=plugin_dir)
                if as_json:
                    _emit_json(skip_res)
                else:
                    print(f"Skipped version v{latest}.")
                return 0
            if answer not in ("y", "yes"):
                if as_json:
                    _emit_json({"status": "cancelled", "latestVersion": latest, "currentVersion": current})
                else:
                    print("Update cancelled.")
                return 0
            if was_skipped:
                updater.set_skip_version(None, plugin_dir=plugin_dir)

        result = updater.perform_update(
            plugin_dir=plugin_dir,
            repo_override=repo_override,
            force=bool(getattr(args, "force", False)),
            background=False,
        )
        if result.get("status") == "updated" and not args.skip_validate:
            msg_stream = sys.stderr if as_json else sys.stdout
            run_validator(plugin_dir, False, stream=msg_stream)
            run_agy_post_install(plugin_dir, stream=msg_stream)
    except (updater.UpdateError, subprocess.CalledProcessError, OSError) as exc:
        if as_json:
            _emit_json({"status": "error", "error": str(exc)})
        else:
            print(f"Update failed: {exc}", file=sys.stderr)
        return 1

    if as_json:
        _emit_json(result)
    else:
        status = result.get("status")
        if status == "updated":
            print(
                f"Updated {PLUGIN_NAME} from v{result['previousVersion']} to v{result['currentVersion']} "
                f"({result.get('filesReplaced', 0)} files replaced)."
            )
        elif status == "up_to_date":
            print(f"{PLUGIN_NAME} is up to date (v{result['currentVersion']}).")
        elif status == "skipped":
            print(f"Update v{result.get('latestVersion')} is skipped.")
        elif status == "blocked_install_type":
            print(
                f"Update v{result.get('latestVersion')} is available, but install type "
                f"'{result.get('installType')}' is protected from overwrite."
            )
        elif status == "no_release":
            print("No published GitHub release found.")
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    updater = _load_updater_module()
    as_json = bool(getattr(args, "json", False))
    state_dir = updater.resolve_state_dir(TARGET_DIR)

    try:
        has_overrides = any(
            [
                args.auto_update is not None,
                args.interval is not None,
                args.repo is not None,
            ]
        )
        if args.reset and not has_overrides:
            updater.reset_stored_config(state_dir)
        elif has_overrides:
            if args.reset:
                stored = {
                    "autoUpdate": updater.DEFAULT_AUTO_UPDATE_MODE,
                    "intervalHours": updater.DEFAULT_INTERVAL_HOURS,
                    "repo": updater.DEFAULT_REPO_URL,
                    "requireChecksums": False,
                }
            else:
                stored = updater.load_stored_config(state_dir)
            if args.auto_update is not None:
                stored["autoUpdate"] = args.auto_update
            if args.interval is not None:
                stored["intervalHours"] = args.interval
            if args.repo is not None:
                stored["repo"] = args.repo
            updater.save_stored_config(state_dir, stored)

        effective = updater.load_effective_config(plugin_dir=TARGET_DIR)
        stored = updater.load_stored_config(state_dir)
    except updater.UpdateError as exc:
        if as_json:
            _emit_json({"status": "error", "error": str(exc)})
        else:
            print(f"Config error: {exc}", file=sys.stderr)
        return 1

    payload = {
        "autoUpdate": effective["autoUpdate"],
        "intervalHours": effective["intervalHours"],
        "repo": effective["repo"],
        "requireChecksums": effective["requireChecksums"],
        "stateDir": effective["stateDir"],
        "pluginDir": effective["pluginDir"],
        "stored": stored,
    }
    if as_json:
        _emit_json(payload)
    else:
        print(f"autoUpdate:       {payload['autoUpdate']}")
        print(f"intervalHours:    {payload['intervalHours']}")
        print(f"repo:             {payload['repo']}")
        print(f"requireChecksums: {payload['requireChecksums']}")
        print(f"stateDir:         {payload['stateDir']}")
        print(f"pluginDir:        {payload['pluginDir']}")
    return 0


def cmd_uninstall(_args: argparse.Namespace) -> int:
    removed = False
    if TARGET_DIR.is_symlink():
        TARGET_DIR.unlink()
        removed = True
    elif TARGET_DIR.exists():
        shutil.rmtree(TARGET_DIR)
        removed = True
    cleanup_legacy()
    if removed:
        print(f"Uninstalled {PLUGIN_NAME} from {TARGET_DIR}.")
    else:
        print(f"{PLUGIN_NAME} is not currently installed at {TARGET_DIR}.")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    if TARGET_DIR.is_symlink():
        real = TARGET_DIR.resolve()
        print(f"Status: installed (symlink -> {real})")
        print(f"Version: v{read_version(real)}")
    elif TARGET_DIR.exists():
        print(f"Status: installed (directory: {TARGET_DIR})")
        print(f"Version: v{read_version(TARGET_DIR)}")
    else:
        print(f"Status: not installed ({TARGET_DIR})")
    return 0


def print_success_banner() -> None:
    print(
        "\nInstallation complete! Restart Antigravity Desktop App / IDE and confirm "
        "'AGY PDD' is enabled under Customizations -> Installed."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Cross-platform installer for agy-pdd Antigravity plugin")
    sub = parser.add_subparsers(dest="command")

    p_inst = sub.add_parser("install", help="Install agy-pdd into ~/.gemini/config/plugins/agy-pdd")
    mode = p_inst.add_mutually_exclusive_group()
    mode.add_argument("--link", action="store_true", help="Symlink local checkout (default on macOS/Linux from source)")
    mode.add_argument("--copy", action="store_true", help="Copy runtime files instead of symlinking")
    p_inst.add_argument("--ref", default="main", help="Git branch or tag to download when installing remotely")
    p_inst.add_argument("--skip-validate", action="store_true", help="Skip running validate_plugin.py")
    p_inst.set_defaults(func=cmd_install)

    p_upd = sub.add_parser("update", help="Update installed agy-pdd plugin via GitHub Releases")
    p_upd.add_argument("--check", action="store_true", help="Check for available updates without installing")
    p_upd.add_argument("--force", action="store_true", help="Force update even if current version matches")
    p_upd.add_argument(
        "-i",
        "--prompt",
        action="store_true",
        help="Interactively prompt [y]es/[n]o/[s]kip before updating",
    )
    p_upd.add_argument(
        "--skip-version",
        default="",
        help="Skip a specific SemVer version, or pass 'none' to clear",
    )
    p_upd.add_argument("--json", action="store_true", help="Output result as JSON")
    p_upd.add_argument("--repo", default="", help="Override GitHub repository URL or owner/repo")
    p_upd.add_argument(
        "--ref",
        default="",
        help="Legacy ref-based update (branch or tag archive download)",
    )
    p_upd.add_argument("--skip-validate", action="store_true", help="Skip running validate_plugin.py")
    p_upd.set_defaults(func=cmd_update)

    p_cfg = sub.add_parser("config", help="View or configure agy-pdd auto-update settings")
    p_cfg.add_argument(
        "--auto-update",
        choices=("notify", "auto", "off"),
        default=None,
        help="Auto-update mode: notify (default), auto, or off",
    )
    p_cfg.add_argument("--interval", type=float, default=None, help="Check interval in hours")
    p_cfg.add_argument("--repo", default=None, help="GitHub repository URL or owner/repo")
    p_cfg.add_argument("--reset", action="store_true", help="Reset stored config back to defaults")
    p_cfg.add_argument("--json", action="store_true", help="Output config as JSON")
    p_cfg.set_defaults(func=cmd_config)

    p_un = sub.add_parser("uninstall", help="Remove agy-pdd from global plugins directory")
    p_un.set_defaults(func=cmd_uninstall)

    p_st = sub.add_parser("status", help="Show current installation status and version")
    p_st.set_defaults(func=cmd_status)

    args = parser.parse_args()
    if not getattr(args, "command", None):
        # Default to `install` when invoked without subcommand
        args = parser.parse_args(["install"])
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
