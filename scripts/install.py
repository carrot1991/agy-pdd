#!/usr/bin/env python3
"""Zero-dependency cross-platform installer, updater, and uninstaller for agy-pdd.

Usage:
  python3 scripts/install.py [install] [--link | --copy] [--skip-validate]
  python3 scripts/install.py update [--ref main] [--skip-validate]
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


PLUGIN_NAME = "agy-pdd"
LEGACY_PLUGIN_NAME = "plan-dev-review"
REPO_SLUG = "carrot1991/agy-pdd"
PLUGINS_DIR = Path.home() / ".gemini" / "config" / "plugins"
TARGET_DIR = PLUGINS_DIR / PLUGIN_NAME
LEGACY_DIR = PLUGINS_DIR / LEGACY_PLUGIN_NAME
RUNTIME_ITEMS = (
    "plugin.json",
    "hooks.json",
    "mcp_config.json",
    "LICENSE",
    "README.md",
    "README.zh-CN.md",
    "CHANGELOG.md",
    "SECURITY.md",
    "install.sh",
    "install.ps1",
    "agents",
    "assets",
    "docs",
    "rules",
    "scripts",
    "skills",
)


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


def run_validator(plugin_root: Path, skip_validate: bool) -> None:
    if skip_validate:
        print("[1/3] Skipping local validator (--skip-validate).")
        return
    validator = plugin_root / "scripts" / "validate_plugin.py"
    if not validator.exists():
        return
    print("[1/3] Running plugin structure & E2E validation...")
    subprocess.run([sys.executable, str(validator)], cwd=str(plugin_root), check=True)


def run_agy_post_install(target: Path) -> None:
    agy_bin = shutil.which("agy")
    if not agy_bin:
        print("[3/3] Install complete (agy CLI not found in PATH; installed directly into global plugins dir).")
        return
    print("[3/3] Detected agy CLI, running strict validation & enable...")
    val = subprocess.run([agy_bin, "plugin", "validate", "--strict", str(target)], check=False)
    if val.returncode != 0:
        print("Warning: `agy plugin validate --strict` reported issues; please inspect output above.", file=sys.stderr)
    subprocess.run([agy_bin, "plugin", "enable", PLUGIN_NAME], check=False)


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


def cmd_update(args: argparse.Namespace) -> int:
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

    p_upd = sub.add_parser("update", help="Update installed agy-pdd plugin")
    p_upd.add_argument("--ref", default="main", help="Git branch or tag to update to (default: main)")
    p_upd.add_argument("--skip-validate", action="store_true", help="Skip running validate_plugin.py")
    p_upd.set_defaults(func=cmd_update)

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
