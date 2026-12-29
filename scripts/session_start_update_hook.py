#!/usr/bin/env python3
"""Lightweight fail-open SessionStart hook for agy-pdd background update checks.

Behavior:
  - Reads JSON event context from stdin (fails open with `{}` on any error).
  - Skips subagent/child sessions immediately with `{}`.
  - Consumes any one-time pending update notification (background auto-update success,
    new release available, or protected install-type warning) and injects it via
    `injectSteps[0].systemMessage.systemMessage`.
  - If an update check is due (respecting `intervalHours` and `lastCheckAttemptAt`
    debounce), records `lastCheckAttemptAt` first and spawns a fully detached
    `scripts/updater.py --background` subprocess without waiting (0ms wait).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


# Preserve symlink path (do NOT call .resolve()) so detect_install_type recognizes
# symlinked installs created by `./install.sh` and never overwrites them in auto mode.
PLUGIN_ROOT = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir)))
SCRIPTS_DIR = Path(os.path.abspath(os.path.dirname(__file__)))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _is_subagent_event(event: dict[str, Any]) -> bool:
    if event.get("isSubagent") is True or event.get("subagent") is True:
        return True
    role = str(event.get("agentRole") or event.get("role") or "").strip().lower()
    if role == "subagent":
        return True
    session_type = str(event.get("sessionType") or event.get("session_type") or "").strip().lower()
    if session_type in ("subagent", "child"):
        return True
    if event.get("parentSessionId") or event.get("parentConversationId"):
        return True
    if os.environ.get("AGY_SUBAGENT", "").strip() == "1" or os.environ.get("AGY_PDD_SUBAGENT", "").strip() == "1":
        return True
    return False


def _format_notification_message(notice: dict[str, Any], plugin_dir: Path) -> str:
    kind = str(notice.get("type") or "")
    version = str(notice.get("version") or "").strip()
    prev = str(notice.get("previousVersion") or "").strip()
    release_url = str(notice.get("releaseUrl") or "").strip()
    install_script = plugin_dir / "scripts" / "install.py"
    fallback = str(notice.get("message") or "").strip()

    if kind == "updated":
        parts = [f"[agy-pdd] 已在后台自动更新至 v{version}" + (f"（原版本 v{prev}）。" if prev else "。")]
        if release_url:
            parts.append(f"Release: {release_url}")
        parts.append("重启或新开会话后新版本工具与钩子将全部生效。")
        return " ".join(parts)

    if kind == "update_available":
        parts = [f"[agy-pdd] 检测到新版本 v{version}" + (f"（当前 v{prev}）。" if prev else "。")]
        if release_url:
            parts.append(f"Release: {release_url}")
        parts.append(f"更新命令: python3 {install_script} update")
        if version:
            parts.append(f"跳过此版本: python3 {install_script} update --skip-version {version}")
        return " ".join(parts)

    if kind == "auto_blocked":
        if fallback:
            return f"[agy-pdd] {fallback}"
        return f"[agy-pdd] 检测到新版本 v{version}，但当前安装类型受保护未自动覆盖。Release: {release_url}"

    return fallback


def _spawn_background_updater(plugin_dir: Path) -> None:
    updater_script = Path(__file__).resolve().parent / "updater.py"
    if not updater_script.is_file():
        return
    cmd = [sys.executable, str(updater_script), "--background", "--plugin-dir", str(plugin_dir)]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "cwd": str(plugin_dir),
    }
    if os.name == "nt":
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        kwargs["creationflags"] = detached | new_group | no_window
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def handle_session_start(
    event: dict[str, Any],
    plugin_dir: Path | None = None,
    cache_dir: Path | str | None = None,
    spawner: Any = None,
) -> dict[str, Any]:
    if not isinstance(event, dict) or _is_subagent_event(event):
        return {}

    import updater

    target_dir = plugin_dir if plugin_dir is not None else PLUGIN_ROOT
    config = updater.load_effective_config(plugin_dir=target_dir, cache_dir=cache_dir)
    if config["autoUpdate"] == "off":
        return {}

    state_dir = Path(config["stateDir"])
    state = updater.load_state(state_dir)
    state_changed = False

    output: dict[str, Any] = {}
    notice = state.get("pendingNotification")
    if isinstance(notice, dict) and notice:
        msg = _format_notification_message(notice, target_dir)
        state["pendingNotification"] = None
        state_changed = True
        if msg:
            output = {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}

    should_spawn = updater.is_check_due(state, config)
    if should_spawn:
        state["lastCheckAttemptAt"] = updater._utc_now_iso()
        state_changed = True

    if state_changed:
        updater.save_state(state_dir, state)

    if should_spawn:
        spawn_fn = spawner if spawner is not None else _spawn_background_updater
        try:
            spawn_fn(target_dir)
        except Exception:
            pass

    return output


def main() -> None:
    try:
        raw = sys.stdin.read().strip()
        event = json.loads(raw) if raw else {}
        if not isinstance(event, dict):
            sys.stdout.write("{}\n")
            return
        result = handle_session_start(event)
        sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    except Exception:
        sys.stdout.write("{}\n")


if __name__ == "__main__":
    main()
