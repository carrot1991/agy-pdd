#!/usr/bin/env python3
"""AGY PDD Observability Engine (Stdlib-Only, Zero External Dependencies).

Provides 3-layer observability for AGY PDD workflows:
  Layer 1 — Structured event stream (`events.jsonl`), live status snapshot (`live-status.json`),
            and persistent cross-run archive ledger (`runs.jsonl`) that survives `.handoff/` cleanup.
  Layer 2 — Generic, decoupled notification dispatcher supporting HTTP(S) Webhooks
            (auto-formatting DingTalk / WeCom / Feishu / generic JSON), macOS Notification Center,
            and custom shell commands via safe environment variables (no Alma dependency).
  Layer 3 — Self-contained interactive HTML dashboard renderer & ledger aggregation helpers
            consumed by MCP tools (`get_workflow_observability`, `render_observability_dashboard`)
            and CLI (`python3 scripts/observability.py ...`).
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_NOTIFY_EVENTS = (
    "plan_done",
    "gate_fail",
    "review_verdict",
    "awaiting_p2",
    "workflow_end",
)

SENSITIVE_KEY_MARKERS = ("token", "secret", "password", "passwd", "apikey", "api_key", "cookie", "authorization")


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_telemetry_dir(explicit_dir: str | Path | None = None) -> Path:
    """Resolve canonical persistent telemetry directory shared by workflow & MCP server.

    Stored outside the plugin git directory so `git status` stays clean.
    """
    if explicit_dir:
        raw = str(explicit_dir).strip()
        if raw:
            return Path(raw).expanduser().resolve()
    env_dir = (os.environ.get("AGY_PDD_TELEMETRY_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".gemini" / "config" / "plugin-data" / "agy-pdd" / "telemetry").resolve()


def default_settings() -> dict[str, Any]:
    return {
        "observability_enabled": True,
        "notify_macos": False,
        "notify_webhook_url": "",
        "notify_cmd": "",
        "notify_events": list(DEFAULT_NOTIFY_EVENTS),
        "notify_timeout_seconds": 5.0,
    }


def load_settings(telemetry_dir: str | Path | None = None) -> dict[str, Any]:
    """Load persisted UI/observability settings from `<telemetry_dir>/settings.json`."""
    tdir = resolve_telemetry_dir(telemetry_dir)
    cfg = default_settings()
    spath = tdir / "settings.json"
    if spath.is_file():
        try:
            raw = json.loads(spath.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if "observability_enabled" in raw:
                    cfg["observability_enabled"] = bool(raw["observability_enabled"])
                if "notify_macos" in raw:
                    cfg["notify_macos"] = bool(raw["notify_macos"])
                if "notify_webhook_url" in raw:
                    cfg["notify_webhook_url"] = str(raw["notify_webhook_url"] or "").strip()
                if "notify_cmd" in raw:
                    cfg["notify_cmd"] = str(raw["notify_cmd"] or "").strip()
                if "notify_events" in raw:
                    cfg["notify_events"] = sorted(_parse_notify_events(raw["notify_events"]))
                if "notify_timeout_seconds" in raw:
                    try:
                        cfg["notify_timeout_seconds"] = max(1.0, min(float(raw["notify_timeout_seconds"]), 15.0))
                    except (TypeError, ValueError):
                        pass
        except Exception:
            pass
    return cfg


def save_settings(updates: dict[str, Any], telemetry_dir: str | Path | None = None) -> dict[str, Any]:
    """Persist UI/observability settings atomically to `<telemetry_dir>/settings.json`."""
    tdir = resolve_telemetry_dir(telemetry_dir)
    cfg = load_settings(tdir)
    if "observability_enabled" in updates and updates["observability_enabled"] is not None:
        cfg["observability_enabled"] = bool(updates["observability_enabled"])
    if "notify_macos" in updates and updates["notify_macos"] is not None:
        cfg["notify_macos"] = bool(updates["notify_macos"])
    if "notify_webhook_url" in updates and updates["notify_webhook_url"] is not None:
        cfg["notify_webhook_url"] = str(updates["notify_webhook_url"]).strip()
    if "notify_cmd" in updates and updates["notify_cmd"] is not None:
        cfg["notify_cmd"] = str(updates["notify_cmd"]).strip()
    if "notify_events" in updates and updates["notify_events"] is not None:
        cfg["notify_events"] = sorted(_parse_notify_events(updates["notify_events"]))
    if "notify_timeout_seconds" in updates and updates["notify_timeout_seconds"] is not None:
        try:
            cfg["notify_timeout_seconds"] = max(1.0, min(float(updates["notify_timeout_seconds"]), 15.0))
        except (TypeError, ValueError):
            pass
    tdir.mkdir(parents=True, exist_ok=True)
    spath = tdir / "settings.json"
    tmp = spath.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(spath)
    return cfg


def _is_sensitive_key(key: str) -> bool:
    kl = key.lower()
    if kl.endswith("_tokens") or kl == "tokens" or kl.startswith("tokens_"):
        return False
    return any(m in kl for m in SENSITIVE_KEY_MARKERS)


def _sanitize_value(val: Any, depth: int = 0) -> Any:
    if depth > 4:
        return str(val)[:200]
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k, v in val.items():
            ks = str(k)
            if _is_sensitive_key(ks) and isinstance(v, str):
                out[ks] = "***REDACTED***"
            else:
                out[ks] = _sanitize_value(v, depth + 1)
        return out
    if isinstance(val, (list, tuple)):
        return [_sanitize_value(x, depth + 1) for x in val[:50]]
    if isinstance(val, str):
        return val[:500]
    return val


def _parse_notify_events(raw: Any) -> set[str]:
    if raw is None:
        return set(DEFAULT_NOTIFY_EVENTS)
    if isinstance(raw, str):
        parts = [p.strip().lower() for p in raw.split(",") if p.strip()]
        return set(parts) if parts else set(DEFAULT_NOTIFY_EVENTS)
    if isinstance(raw, (list, tuple, set)):
        parts = [str(p).strip().lower() for p in raw if str(p).strip()]
        return set(parts) if parts else set(DEFAULT_NOTIFY_EVENTS)
    return set(DEFAULT_NOTIFY_EVENTS)


def build_webhook_payload(url: str, title: str, message: str, event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Build vendor-compatible JSON payload for DingTalk / WeCom / Feishu or generic webhooks."""
    lower = url.lower()
    full_text = f"{title}\n{message}" if title else message
    if "oapi.dingtalk.com" in lower:
        return {
            "msgtype": "markdown",
            "markdown": {"title": title or "AGY PDD", "text": f"### {title}\n\n{message}"},
        }
    if "qyapi.weixin.qq.com" in lower:
        return {
            "msgtype": "markdown",
            "markdown": {"content": f"**{title}**\n{message}"},
        }
    if "open.feishu.cn" in lower or "open.larksuite.com" in lower:
        return {
            "msgtype": "text",
            "content": {"text": full_text},
        }
    return {
        "source": "agy-pdd",
        "event": event,
        "title": title,
        "message": message,
        "timestamp": _utc_now(),
        "payload": _sanitize_value(payload),
    }


class NotificationDispatcher:
    """Zero-dependency, fail-safe notification dispatcher (off by default)."""

    def __init__(
        self,
        *,
        webhook_url: str = "",
        notify_macos: bool = False,
        notify_cmd: str = "",
        notify_events: Any = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.webhook_url = (webhook_url or os.environ.get("AGY_PDD_NOTIFY_WEBHOOK_URL") or "").strip()
        env_macos = (os.environ.get("AGY_PDD_NOTIFY_MACOS") or "").strip().lower() in ("1", "true", "yes", "on")
        self.notify_macos = bool(notify_macos or env_macos)
        self.notify_cmd = (notify_cmd or os.environ.get("AGY_PDD_NOTIFY_CMD") or "").strip()
        self.events = _parse_notify_events(notify_events)
        self.timeout_seconds = max(1.0, min(float(timeout_seconds), 15.0))

    @property
    def enabled(self) -> bool:
        return bool(self.webhook_url or self.notify_macos or self.notify_cmd)

    def dispatch(
        self,
        event: str,
        title: str,
        message: str,
        *,
        task_id: str = "",
        status: str = "",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send notification across configured channels; never raises."""
        ev = (event or "").strip().lower()
        if not self.enabled or (self.events and "all" not in self.events and ev not in self.events):
            return {"sent": False, "channels": []}

        results: list[dict[str, Any]] = []
        safe_payload = _sanitize_value(payload or {})

        if self.webhook_url:
            results.append(self._send_webhook(ev, title, message, safe_payload))
        if self.notify_macos:
            results.append(self._send_macos(title, message))
        if self.notify_cmd:
            results.append(self._send_cmd(ev, title, message, task_id=task_id, status=status))

        return {"sent": any(r.get("ok") for r in results), "channels": results}

    def _send_webhook(self, event: str, title: str, message: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.webhook_url.startswith(("http://", "https://")):
            return {"channel": "webhook", "ok": False, "error": "unsupported_scheme"}
        body = json.dumps(
            build_webhook_payload(self.webhook_url, title, message, event, payload),
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            self.webhook_url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                code = getattr(resp, "status", 200)
                return {"channel": "webhook", "ok": 200 <= int(code) < 300, "status": int(code)}
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return {"channel": "webhook", "ok": False, "error": str(exc)[:200]}

    @staticmethod
    def _find_terminal_notifier() -> str | None:
        found = shutil.which("terminal-notifier")
        if found:
            return found
        for cand in ("/opt/homebrew/bin/terminal-notifier", "/usr/local/bin/terminal-notifier"):
            if Path(cand).is_file() and os.access(cand, os.X_OK):
                return cand
        return None

    def _send_macos(self, title: str, message: str) -> dict[str, Any]:
        if platform.system() != "Darwin":
            return {"channel": "macos", "ok": False, "error": "not_macos"}
        clean_title = title.replace("\n", " ").strip()[:120] or "AGY PDD"
        clean_msg = message.replace("\n", " ").strip()[:240]
        tn = self._find_terminal_notifier()
        if tn:
            activate_id = (os.environ.get("AGY_PDD_MACOS_ACTIVATE_BUNDLE_ID") or "com.google.antigravity").strip()
            cmd = [tn, "-title", clean_title, "-message", clean_msg, "-group", "agy-pdd"]
            if activate_id:
                cmd.extend(["-activate", activate_id])
            try:
                proc = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_seconds,
                    check=False,
                )
                err_txt = (proc.stderr or proc.stdout or "").strip()[:200]
                res: dict[str, Any] = {
                    "channel": "macos",
                    "backend": "terminal-notifier",
                    "ok": proc.returncode == 0,
                    "returncode": proc.returncode,
                }
                if proc.returncode != 0 and err_txt:
                    res["error"] = err_txt
                    if "not allowed" in err_txt.lower() or "permission" in err_txt.lower():
                        res["hint"] = "请在 macOS「系统设置 → 通知 → terminal-notifier」中开启允许通知"
                return res
            except (OSError, subprocess.SubprocessError) as exc:
                return {"channel": "macos", "backend": "terminal-notifier", "ok": False, "error": str(exc)[:200]}

        esc_title = clean_title.replace("\\", "\\\\").replace('"', '\\"')
        esc_msg = clean_msg.replace("\\", "\\\\").replace('"', '\\"')
        script = f'display notification "{esc_msg}" with title "{esc_title}"'
        try:
            proc = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
            return {
                "channel": "macos",
                "backend": "osascript",
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "hint": "brew install terminal-notifier 可让点击通知直接激活 Antigravity 而不是脚本编辑器",
            }
        except (OSError, subprocess.SubprocessError) as exc:
            return {"channel": "macos", "backend": "osascript", "ok": False, "error": str(exc)[:200]}

    def _send_cmd(self, event: str, title: str, message: str, *, task_id: str, status: str) -> dict[str, Any]:
        env = os.environ.copy()
        env["AGY_PDD_EVENT"] = event
        env["AGY_PDD_TITLE"] = title[:200]
        env["AGY_PDD_MESSAGE"] = message[:1000]
        env["AGY_PDD_TASK_ID"] = task_id
        env["AGY_PDD_STATUS"] = status
        try:
            proc = subprocess.run(
                self.notify_cmd,
                shell=True,
                env=env,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
            return {"channel": "cmd", "ok": proc.returncode == 0, "returncode": proc.returncode}
        except (OSError, subprocess.SubprocessError) as exc:
            return {"channel": "cmd", "ok": False, "error": str(exc)[:200]}


class ObservabilityRecorder:
    """Thread-safe structured event stream + live-status + ledger archiver for one workflow run."""

    def __init__(
        self,
        *,
        task_id: str,
        task_dir: Path,
        workspace_root: Path,
        tier: str = "",
        profile: str = "",
        telemetry_dir: str | Path | None = None,
        dispatcher: NotificationDispatcher | None = None,
        enabled: bool = True,
    ) -> None:
        self.task_id = str(task_id)
        self.task_dir = Path(task_dir)
        self.workspace_root = Path(workspace_root)
        self.tier = str(tier)
        self.profile = str(profile)
        self.telemetry_dir = resolve_telemetry_dir(telemetry_dir)
        self.dispatcher = dispatcher or NotificationDispatcher()
        self.enabled = bool(enabled)
        self._start_mono = time.monotonic()
        self._started_at = _utc_now()
        self._run_id = f"{self.task_id}@{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        self._lock = threading.Lock()
        self._events: list[dict[str, Any]] = []
        self._current_phase: str = "init"
        self._current_round: int | None = None
        self._gate_fails: int = 0
        self._surgeon_calls: int = 0
        self._archived: bool = False
        self._task_dir_cleaned: bool = False

    def mark_cleaned(self) -> None:
        with self._lock:
            self._task_dir_cleaned = True

    @property
    def events_path(self) -> Path:
        return self.task_dir / "events.jsonl"

    @property
    def live_status_path(self) -> Path:
        return self.task_dir / "live-status.json"

    @property
    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._events)

    def emit(
        self,
        event: str,
        *,
        phase: str | None = None,
        round_num: int | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        elapsed = round(max(0.0, time.monotonic() - self._start_mono), 2)
        with self._lock:
            if phase is not None:
                self._current_phase = str(phase)
            if round_num is not None:
                self._current_round = int(round_num)
            if event == "gate_result" and data and not data.get("passed", True):
                self._gate_fails += 1
            if event == "surgeon_escalated":
                self._surgeon_calls += 1

            record = {
                "ts": _utc_now(),
                "elapsed_s": elapsed,
                "run_id": self._run_id,
                "task_id": self.task_id,
                "event": str(event),
                "phase": self._current_phase,
                "round": self._current_round,
                "data": _sanitize_value(data or {}),
            }
            self._events.append(record)
            if not self._task_dir_cleaned:
                self._append_event_locked(record)
                self._write_live_status_locked(record)
            return record

    def record_phase(self, phase_name: str, round_num: int | None = None) -> None:
        self.emit("phase_enter", phase=phase_name, round_num=round_num, data={"phase_name": phase_name})

    def notify(
        self,
        event: str,
        title: str,
        message: str,
        *,
        status: str = "",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.enabled or not self.dispatcher.enabled:
            return {"sent": False, "channels": []}
        res = self.dispatcher.dispatch(
            event,
            title,
            message,
            task_id=self.task_id,
            status=status,
            payload=payload,
        )
        return res

    def _safe_task_id(self) -> str:
        return "".join(c if (c.isalnum() or c in "-_.") else "_" for c in self.task_id) or "run"

    def _append_event_locked(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False) + "\n"
        try:
            self.task_dir.mkdir(parents=True, exist_ok=True)
            with self.events_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        except Exception:
            pass
        # Also mirror live events to shared telemetry_dir so global MCP App sees running workflows across any workspace.
        try:
            ev_dir = self.telemetry_dir / "events"
            ev_dir.mkdir(parents=True, exist_ok=True)
            with (ev_dir / f"{self._safe_task_id()}.jsonl").open("a", encoding="utf-8") as efh:
                efh.write(line)
        except Exception:
            pass

    def _write_live_status_locked(self, last_record: dict[str, Any]) -> None:
        snapshot = {
            "run_id": self._run_id,
            "task_id": self.task_id,
            "workspace_path": str(self.workspace_root),
            "tier": self.tier,
            "profile": self.profile,
            "phase": self._current_phase,
            "round": self._current_round,
            "elapsed_s": last_record["elapsed_s"],
            "event_count": len(self._events),
            "gate_fails": self._gate_fails,
            "surgeon_calls": self._surgeon_calls,
            "last_event": last_record["event"],
            "last_data": last_record["data"],
            "started_at": self._started_at,
            "updated_at": last_record["ts"],
            "active": True,
        }
        payload_txt = json.dumps(snapshot, ensure_ascii=False, indent=2)
        try:
            self.task_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.live_status_path.with_suffix(".json.tmp")
            tmp.write_text(payload_txt, encoding="utf-8")
            tmp.replace(self.live_status_path)
        except Exception:
            pass
        # Mirror to global live registry so MCP App opened from sidebar ({}) discovers active runs in any workspace.
        try:
            live_dir = self.telemetry_dir / "live"
            live_dir.mkdir(parents=True, exist_ok=True)
            global_live = live_dir / f"{self._safe_task_id()}.json"
            gtmp = global_live.with_suffix(".json.tmp")
            gtmp.write_text(payload_txt, encoding="utf-8")
            gtmp.replace(global_live)
        except Exception:
            pass

    def archive_run(
        self,
        *,
        state: dict[str, Any],
        closeout_result: dict[str, Any] | None = None,
        final_review: dict[str, Any] | None = None,
        review_mode: str = "",
    ) -> dict[str, Any] | None:
        """Persist compact run record to `<telemetry_dir>/runs.jsonl` and events snapshot."""
        if not self.enabled or self._archived:
            return None
        with self._lock:
            if self._archived:
                return None
            self._archived = True
            events_copy = list(self._events)
            gate_fails = self._gate_fails
            surgeon_calls = self._surgeon_calls

        record = build_run_ledger_record(
            run_id=self._run_id,
            task_id=self.task_id,
            workspace_root=self.workspace_root,
            state=state,
            closeout_result=closeout_result or {},
            final_review=final_review or {},
            review_mode=review_mode,
            gate_fails=gate_fails,
            surgeon_calls=surgeon_calls,
            events=events_copy,
        )
        # Avoid duplicating events if already streamed live to `<telemetry_dir>/events/<safe_id>.jsonl`
        ev_file = self.telemetry_dir / "events" / f"{self._safe_task_id()}.jsonl"
        append_run_ledger(self.telemetry_dir, record, events=None if ev_file.is_file() else events_copy)
        # Remove from active live registry now that the run is archived
        try:
            live_file = self.telemetry_dir / "live" / f"{self._safe_task_id()}.json"
            if live_file.is_file():
                live_file.unlink()
        except Exception:
            pass
        return record


def list_active_runs(telemetry_dir: Path | str | None = None, max_age_seconds: int = 7200) -> list[dict[str, Any]]:
    """List currently active workflow runs registered across all workspaces."""
    tdir = resolve_telemetry_dir(telemetry_dir)
    live_dir = tdir / "live"
    if not live_dir.is_dir():
        return []
    now = time.time()
    out: list[dict[str, Any]] = []
    for p in live_dir.glob("*.json"):
        try:
            st = p.stat()
            if max_age_seconds > 0 and (now - st.st_mtime) > max_age_seconds:
                continue
            obj = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:
            continue
    out.sort(key=lambda r: str(r.get("updated_at") or ""), reverse=True)
    return out


def build_run_ledger_record(
    *,
    run_id: str,
    task_id: str,
    workspace_root: Path | str,
    state: dict[str, Any],
    closeout_result: dict[str, Any] | None = None,
    final_review: dict[str, Any] | None = None,
    review_mode: str = "",
    gate_fails: int = 0,
    surgeon_calls: int = 0,
    events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    metrics = state.get("metrics") if isinstance(state.get("metrics"), dict) else {}
    wf_total = metrics.get("workflow_total") if isinstance(metrics.get("workflow_total"), dict) else {}
    change_summary = metrics.get("change_summary") if isinstance(metrics.get("change_summary"), dict) else {}
    by_model = metrics.get("by_model") if isinstance(metrics.get("by_model"), dict) else {}
    sessions = state.get("sessions") if isinstance(state.get("sessions"), dict) else {}
    closeout = closeout_result or {}
    rev = final_review or (state.get("last_review") if isinstance(state.get("last_review"), dict) else {})

    new_in = int(wf_total.get("new_input_tokens") or wf_total.get("input_tokens") or 0)
    cache_read = int(wf_total.get("cache_read_tokens") or 0)
    out_tokens = int(wf_total.get("output_tokens") or 0)
    total_in = new_in + cache_read
    cache_hit_rate = round((cache_read / total_in) * 100.0, 1) if total_in > 0 else 0.0
    eff_in = int(metrics.get("eff_in") or round(new_in + cache_read * 0.1))

    p0_cnt = len(rev.get("p0_issues") or []) if isinstance(rev.get("p0_issues"), list) else int(rev.get("p0_count") or 0)
    p1_cnt = len(rev.get("p1_issues") or []) if isinstance(rev.get("p1_issues"), list) else int(rev.get("p1_count") or 0)
    p2_cnt = len(rev.get("p2_issues") or []) if isinstance(rev.get("p2_issues"), list) else int(rev.get("p2_count") or 0)

    ev_list = events or []
    phase_timeline = [
        {"elapsed_s": e.get("elapsed_s", 0), "phase": e.get("phase", ""), "event": e.get("event", "")}
        for e in ev_list
        if e.get("event") in ("phase_enter", "gate_result", "review_verdict", "session_reboot", "surgeon_escalated", "closeout_result")
    ][:60]

    return {
        "schema_version": 1,
        "run_id": run_id,
        "task_id": task_id,
        "archived_at": _utc_now(),
        "workspace": str(workspace_root),
        "branch": str(change_summary.get("branch") or closeout.get("branch") or ""),
        "title": str(state.get("title") or task_id)[:120],
        "tier": str(state.get("tier") or ""),
        "profile": str(state.get("profile") or ""),
        "review_mode": str(review_mode or (metrics.get("review_routing") or {}).get("mode") or ""),
        "verdict": str(rev.get("verdict") or state.get("status") or ""),
        "round": int(state.get("round") or 1),
        "p0_count": p0_cnt,
        "p1_count": p1_cnt,
        "p2_count": p2_cnt,
        "changed_file_count": int(change_summary.get("changed_file_count") or len(change_summary.get("changed_files") or [])),
        "duration_seconds": float(metrics.get("total_duration_seconds") or 0.0),
        "work_reboots": int(metrics.get("work_reboots") or 0),
        "review_reboots": int(metrics.get("review_reboots") or 0),
        "gate_fails": int(gate_fails),
        "surgeon_calls": int(surgeon_calls),
        "calls": int(metrics.get("calls") or 0),
        "new_in": new_in,
        "cache_read": cache_read,
        "out_tokens": out_tokens,
        "eff_in": eff_in,
        "cache_hit_rate": cache_hit_rate,
        "cold_start_in": int(metrics.get("cold_start_in") or 0),
        "by_model": _sanitize_value(by_model),
        "sessions": _sanitize_value(sessions),
        "closeout_status": str(closeout.get("status") or ""),
        "commit_sha": str(closeout.get("commit_sha") or ""),
        "push_status": str(closeout.get("push_status") or ""),
        "cleaned": bool(closeout.get("cleaned", False)),
        "events_count": len(ev_list),
        "timeline": phase_timeline,
    }


def append_run_ledger(
    telemetry_dir: Path,
    record: dict[str, Any],
    *,
    events: list[dict[str, Any]] | None = None,
) -> Path | None:
    """Append a run summary to `<telemetry_dir>/runs.jsonl` and optionally archive full events."""
    try:
        tdir = Path(telemetry_dir)
        tdir.mkdir(parents=True, exist_ok=True)
        ledger_path = tdir / "runs.jsonl"
        with ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        if events:
            ev_dir = tdir / "events"
            ev_dir.mkdir(parents=True, exist_ok=True)
            safe_id = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(record.get("task_id") or "run"))
            ev_path = ev_dir / f"{safe_id}.jsonl"
            with ev_path.open("a", encoding="utf-8") as efh:
                for ev in events:
                    efh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        return ledger_path
    except Exception:
        return None


def read_events_jsonl(path: Path, limit: int = 500) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
            except json.JSONDecodeError:
                continue
    except OSError:
        return []
    if limit > 0 and len(out) > limit:
        return out[-limit:]
    return out


def query_runs_ledger(
    telemetry_dir: Path,
    *,
    workspace: str = "",
    profile: str = "",
    tier: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    """Read and aggregate historical runs from `<telemetry_dir>/runs.jsonl`."""
    ledger_path = Path(telemetry_dir) / "runs.jsonl"
    raw_runs = read_events_jsonl(ledger_path, limit=0)
    filtered: list[dict[str, Any]] = []
    ws_norm = str(Path(workspace).resolve()) if workspace else ""
    for r in raw_runs:
        if ws_norm and str(r.get("workspace") or "") != ws_norm:
            continue
        if profile and str(r.get("profile") or "").lower() != profile.lower():
            continue
        if tier and str(r.get("tier") or "").upper() != tier.upper():
            continue
        filtered.append(r)

    recent = list(reversed(filtered[-limit:])) if limit > 0 else list(reversed(filtered))

    total = len(filtered)
    approved = sum(1 for r in filtered if str(r.get("verdict") or "").upper() == "APPROVED")
    tot_dur = sum(float(r.get("duration_seconds") or 0.0) for r in filtered)
    tot_new = sum(int(r.get("new_in") or 0) for r in filtered)
    tot_cache = sum(int(r.get("cache_read") or 0) for r in filtered)
    tot_out = sum(int(r.get("out_tokens") or 0) for r in filtered)
    tot_eff = sum(int(r.get("eff_in") or 0) for r in filtered)
    tot_calls = sum(int(r.get("calls") or 0) for r in filtered)
    tot_wreb = sum(int(r.get("work_reboots") or 0) for r in filtered)
    tot_rreb = sum(int(r.get("review_reboots") or 0) for r in filtered)
    tot_gf = sum(int(r.get("gate_fails") or 0) for r in filtered)
    tot_sg = sum(int(r.get("surgeon_calls") or 0) for r in filtered)
    overall_cache_pct = round((tot_cache / (tot_new + tot_cache)) * 100.0, 1) if (tot_new + tot_cache) > 0 else 0.0

    by_model_agg: dict[str, dict[str, int | float]] = {}
    by_profile_agg: dict[str, dict[str, int | float]] = {}
    for r in filtered:
        prof = str(r.get("profile") or "unknown")
        pb = by_profile_agg.setdefault(prof, {"runs": 0, "approved": 0, "eff_in": 0, "duration_seconds": 0.0})
        pb["runs"] = int(pb["runs"]) + 1
        if str(r.get("verdict") or "").upper() == "APPROVED":
            pb["approved"] = int(pb["approved"]) + 1
        pb["eff_in"] = int(pb["eff_in"]) + int(r.get("eff_in") or 0)
        pb["duration_seconds"] = round(float(pb["duration_seconds"]) + float(r.get("duration_seconds") or 0.0), 2)

        bm = r.get("by_model")
        if isinstance(bm, dict):
            for mn, mv in bm.items():
                if not isinstance(mv, dict):
                    continue
                mb = by_model_agg.setdefault(mn, {"new_in": 0, "cache_read": 0, "out_tokens": 0, "eff_in": 0})
                ni = int(mv.get("new_input_tokens") or mv.get("input_tokens") or 0)
                cr = int(mv.get("cache_read_tokens") or 0)
                ot = int(mv.get("output_tokens") or 0)
                mb["new_in"] = int(mb["new_in"]) + ni
                mb["cache_read"] = int(mb["cache_read"]) + cr
                mb["out_tokens"] = int(mb["out_tokens"]) + ot
                mb["eff_in"] = int(mb["eff_in"]) + int(mv.get("eff_in") or round(ni + cr * 0.1))

    for mn, mb in by_model_agg.items():
        tot_m = int(mb["new_in"]) + int(mb["cache_read"])
        mb["cache_hit_rate"] = round((int(mb["cache_read"]) / tot_m) * 100.0, 1) if tot_m > 0 else 0.0

    return {
        "ledger_path": str(ledger_path),
        "total_runs": total,
        "approved_runs": approved,
        "approval_rate": round((approved / total) * 100.0, 1) if total > 0 else 0.0,
        "total_duration_seconds": round(tot_dur, 2),
        "avg_duration_seconds": round(tot_dur / total, 2) if total > 0 else 0.0,
        "total_new_in": tot_new,
        "total_cache_read": tot_cache,
        "total_out_tokens": tot_out,
        "total_eff_in": tot_eff,
        "avg_eff_in": round(tot_eff / total) if total > 0 else 0,
        "overall_cache_hit_rate": overall_cache_pct,
        "total_calls": tot_calls,
        "total_work_reboots": tot_wreb,
        "total_review_reboots": tot_rreb,
        "total_gate_fails": tot_gf,
        "total_surgeon_calls": tot_sg,
        "by_model": by_model_agg,
        "by_profile": by_profile_agg,
        "recent_runs": recent,
    }


def collect_session_links(sessions: dict[str, Any] | None) -> list[dict[str, str]]:
    """Extract clickable Antigravity `conversation://<id>` links from state['sessions']."""
    if not isinstance(sessions, dict):
        return []
    links: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(role: str, cid: Any) -> None:
        val = str(cid or "").strip()
        if not val or val in seen:
            return
        seen.add(val)
        links.append({"role": role, "conversation_id": val, "uri": f"conversation://{val}"})

    _add("Planner", sessions.get("planner_session_id"))
    for idx, cid in enumerate(sessions.get("scout_session_ids") or [], start=1):
        _add(f"Scout #{idx}", cid)
    _add("Plan Critic", sessions.get("critic_session_id"))
    impl_ids = sessions.get("implementer_session_ids") or []
    if impl_ids:
        for idx, cid in enumerate(impl_ids, start=1):
            _add(f"Work Agent #{idx}", cid)
    else:
        _add("Work Agent", sessions.get("implementer_session_id"))
    for idx, cid in enumerate(sessions.get("reviewer_session_ids") or [], start=1):
        _add(f"Reviewer #{idx}", cid)
    for idx, cid in enumerate(sessions.get("surgeon_session_ids") or [], start=1):
        _add(f"Surgeon #{idx}", cid)
    _add("Committer", sessions.get("committer_session_id"))
    return links


def _fmt_tokens(n: int | float) -> str:
    v = float(n or 0)
    if v >= 1_000_000:
        return f"{v / 1_000_000:.2f}M"
    if v >= 1_000:
        return f"{v / 1_000:.1f}k"
    return str(int(v))


def _fmt_dur(sec: float) -> str:
    s = int(round(float(sec or 0)))
    if s >= 3600:
        return f"{s // 3600}h{(s % 3600) // 60}m"
    if s >= 60:
        return f"{s // 60}m{s % 60}s"
    return f"{s}s"


def render_observability_dashboard_html(
    *,
    current_task: dict[str, Any] | None = None,
    events: list[dict[str, Any]] | None = None,
    ledger_summary: dict[str, Any] | None = None,
) -> str:
    """Render a self-contained, zero-CDN interactive HTML observability dashboard."""
    summary = ledger_summary or {}
    recent_runs = summary.get("recent_runs") or []
    by_model = summary.get("by_model") or {}
    ev_list = events or []
    task = current_task or (recent_runs[0] if recent_runs else {})

    task_id = html.escape(str(task.get("task_id") or "No Active Task"))
    task_title = html.escape(str(task.get("title") or task.get("requirement") or ""))
    sessions = task.get("sessions") if isinstance(task.get("sessions"), dict) else {}
    session_links = collect_session_links(sessions)

    # Build model bars
    max_eff = max([int(v.get("eff_in") or 0) for v in by_model.values()] or [1])
    model_rows_html = []
    for mn, mv in sorted(by_model.items(), key=lambda kv: -int(kv[1].get("eff_in") or 0)):
        eff = int(mv.get("eff_in") or 0)
        pct_bar = min(100.0, max(2.0, (eff / max_eff) * 100.0)) if max_eff > 0 else 0.0
        hit = float(mv.get("cache_hit_rate") or 0.0)
        model_rows_html.append(
            f"""<div class="bar-row">
              <div class="bar-label"><span>{html.escape(mn)}</span><span class="mono">{_fmt_tokens(eff)} eff · {hit:.1f}% cache</span></div>
              <div class="bar-track"><div class="bar-fill" style="width:{pct_bar:.1f}%"></div></div>
            </div>"""
        )
    if not model_rows_html:
        model_rows_html.append('<p class="muted">暂无模型消耗统计</p>')

    # Build timeline rows
    timeline_html = []
    for ev in ev_list[-80:]:
        ev_type = html.escape(str(ev.get("event") or ""))
        phase_str = html.escape(str(ev.get("phase") or ""))
        elapsed = _fmt_dur(float(ev.get("elapsed_s") or 0.0))
        data_str = html.escape(json.dumps(ev.get("data") or {}, ensure_ascii=False)[:180])
        badge_cls = "badge-info"
        if "fail" in ev_type or "veto" in data_str.lower() or "escalat" in ev_type:
            badge_cls = "badge-err"
        elif "reboot" in ev_type or "surgeon" in ev_type:
            badge_cls = "badge-warn"
        elif "approved" in data_str.lower() or ev_type in ("closeout_result", "workflow_end"):
            badge_cls = "badge-ok"
        timeline_html.append(
            f"""<tr>
              <td class="mono">{elapsed}</td>
              <td><span class="badge {badge_cls}">{ev_type}</span></td>
              <td>{phase_str}</td>
              <td class="mono small">{data_str}</td>
            </tr>"""
        )
    if not timeline_html:
        timeline_html.append('<tr><td colspan="4" class="muted">暂无事件流记录</td></tr>')

    # Build session links
    session_html = []
    for sl in session_links:
        session_html.append(
            f'<a class="pill" href="{html.escape(sl["uri"])}">{html.escape(sl["role"])}: <span class="mono">{html.escape(sl["conversation_id"][:8])}</span></a>'
        )
    if not session_html:
        session_html.append('<span class="muted">暂无关联子会话</span>')

    # Build history table
    history_rows = []
    for r in recent_runs[:50]:
        verdict = str(r.get("verdict") or "")
        v_cls = "badge-ok" if verdict == "APPROVED" else ("badge-err" if verdict else "badge-info")
        history_rows.append(
            f"""<tr data-profile="{html.escape(str(r.get('profile') or ''))}" data-tier="{html.escape(str(r.get('tier') or ''))}">
              <td class="mono small">{html.escape(str(r.get('task_id') or ''))}</td>
              <td>{html.escape(str(r.get('tier') or '-'))} / {html.escape(str(r.get('profile') or '-'))}</td>
              <td><span class="badge {v_cls}">{html.escape(verdict or '-')}</span></td>
              <td class="mono">{int(r.get('changed_file_count') or 0)}</td>
              <td class="mono">{_fmt_dur(float(r.get('duration_seconds') or 0))}</td>
              <td class="mono">{float(r.get('cache_hit_rate') or 0):.1f}%</td>
              <td class="mono">{_fmt_tokens(int(r.get('eff_in') or 0))}</td>
              <td class="mono">{int(r.get('work_reboots') or 0)}/{int(r.get('review_reboots') or 0)}</td>
              <td class="mono">{int(r.get('gate_fails') or 0)}/{int(r.get('surgeon_calls') or 0)}</td>
              <td class="mono small">{html.escape(str(r.get('commit_sha') or '-'))}</td>
            </tr>"""
        )
    if not history_rows:
        history_rows.append('<tr><td colspan="10" class="muted">暂无跨任务归档记录（完成一次工作流后自动写入 runs.jsonl）</td></tr>')

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>AGY PDD Observability Dashboard</title>
<style>
  :root {{
    --bg: #0f172a; --card: #1e293b; --border: #334155; --text: #f1f5f9;
    --muted: #94a3b8; --accent: #38bdf8; --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
  }}
  @media (prefers-color-scheme: light) {{
    :root {{
      --bg: #f8fafc; --card: #ffffff; --border: #e2e8f0; --text: #0f172a;
      --muted: #64748b; --accent: #0284c7; --ok: #16a34a; --warn: #d97706; --err: #dc2626;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; padding: 24px; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); }}
  h1, h2 {{ margin: 0 0 12px; }}
  .header {{ display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 12px; margin-bottom: 20px; }}
  .muted {{ color: var(--muted); }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, monospace; }}
  .small {{ font-size: 12px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 20px; }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px; margin-bottom: 16px; }}
  .kpi-val {{ font-size: 24px; font-weight: 700; margin-top: 6px; }}
  .kpi-lbl {{ font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; }}
  .two-col {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 16px; }}
  .bar-row {{ margin-bottom: 12px; }}
  .bar-label {{ display: flex; justify-content: space-between; font-size: 13px; margin-bottom: 4px; }}
  .bar-track {{ height: 8px; background: var(--border); border-radius: 999px; overflow: hidden; }}
  .bar-fill {{ height: 100%; background: var(--accent); border-radius: 999px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
  th {{ color: var(--muted); font-weight: 600; font-size: 12px; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
  .badge-ok {{ background: rgba(34,197,94,.16); color: var(--ok); }}
  .badge-warn {{ background: rgba(245,158,11,.16); color: var(--warn); }}
  .badge-err {{ background: rgba(239,68,68,.16); color: var(--err); }}
  .badge-info {{ background: rgba(56,189,248,.16); color: var(--accent); }}
  .pills {{ display: flex; flex-wrap: wrap; gap: 8px; }}
  .pill {{ display: inline-block; padding: 4px 10px; border-radius: 999px; border: 1px solid var(--border); color: var(--accent); text-decoration: none; font-size: 12px; }}
  .pill:hover {{ border-color: var(--accent); }}
  .filter-bar {{ display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }}
  select {{ background: var(--bg); color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 4px 8px; font-size: 12px; }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <h1>AGY PDD Observability</h1>
      <div class="muted small">Task: <span class="mono">{task_id}</span> {("· " + task_title) if task_title else ""}</div>
    </div>
    <div class="muted small mono">Generated at {_utc_now()}</div>
  </div>

  <div class="grid">
    <div class="card"><div class="kpi-lbl">Total Runs</div><div class="kpi-val">{int(summary.get('total_runs') or 0)}</div></div>
    <div class="card"><div class="kpi-lbl">Approval Rate</div><div class="kpi-val">{float(summary.get('approval_rate') or 0):.1f}%</div></div>
    <div class="card"><div class="kpi-lbl">Cache Hit Rate</div><div class="kpi-val">{float(summary.get('overall_cache_hit_rate') or 0):.1f}%</div></div>
    <div class="card"><div class="kpi-lbl">Total Eff Input</div><div class="kpi-val">{_fmt_tokens(int(summary.get('total_eff_in') or 0))}</div></div>
    <div class="card"><div class="kpi-lbl">Avg Duration</div><div class="kpi-val">{_fmt_dur(float(summary.get('avg_duration_seconds') or 0))}</div></div>
    <div class="card"><div class="kpi-lbl">Reboots (W/R)</div><div class="kpi-val">{int(summary.get('total_work_reboots') or 0)} / {int(summary.get('total_review_reboots') or 0)}</div></div>
    <div class="card"><div class="kpi-lbl">Gate Fails / Surgeons</div><div class="kpi-val">{int(summary.get('total_gate_fails') or 0)} / {int(summary.get('total_surgeon_calls') or 0)}</div></div>
  </div>

  <div class="two-col">
    <div class="card">
      <h2>Model Token &amp; Cache Breakdown</h2>
      {"".join(model_rows_html)}
    </div>
    <div class="card">
      <h2>Subagent Sessions (Click to Inspect)</h2>
      <div class="pills">{"".join(session_html)}</div>
    </div>
  </div>

  <div class="card">
    <h2>Execution Event Timeline</h2>
    <table>
      <thead><tr><th>Elapsed</th><th>Event</th><th>Phase</th><th>Details</th></tr></thead>
      <tbody>{"".join(timeline_html)}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Cross-Run History Ledger</h2>
    <div class="filter-bar">
      <select id="profileFilter" onchange="filterRuns()">
        <option value="">All Profiles</option>
        <option value="balanced">balanced</option>
        <option value="economy">economy</option>
        <option value="lean">lean</option>
        <option value="quality">quality</option>
      </select>
      <select id="tierFilter" onchange="filterRuns()">
        <option value="">All Tiers</option>
        <option value="S">Tier S</option>
        <option value="M">Tier M</option>
        <option value="L">Tier L</option>
      </select>
    </div>
    <table id="runsTable">
      <thead><tr><th>Task ID</th><th>Tier / Profile</th><th>Verdict</th><th>Files</th><th>Duration</th><th>Cache%</th><th>Eff In</th><th>Reb W/R</th><th>GF/Sg</th><th>Commit</th></tr></thead>
      <tbody>{"".join(history_rows)}</tbody>
    </table>
  </div>
<script>
function filterRuns() {{
  const pf = document.getElementById('profileFilter').value;
  const tf = document.getElementById('tierFilter').value;
  document.querySelectorAll('#runsTable tbody tr[data-profile]').forEach(tr => {{
    const okP = !pf || tr.dataset.profile === pf;
    const okT = !tf || tr.dataset.tier === tf;
    tr.style.display = (okP && okT) ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="AGY PDD Observability CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sum = sub.add_parser("summary", help="Print JSON summary of archived runs")
    p_sum.add_argument("--telemetry-dir", default="", help="Override telemetry directory")
    p_sum.add_argument("--workspace", default="", help="Filter by workspace path")
    p_sum.add_argument("--profile", default="", help="Filter by profile")
    p_sum.add_argument("--tier", default="", help="Filter by tier")
    p_sum.add_argument("--limit", type=int, default=20, help="Max recent runs")

    p_rep = sub.add_parser("report", help="Render self-contained HTML observability dashboard")
    p_rep.add_argument("--telemetry-dir", default="", help="Override telemetry directory")
    p_rep.add_argument("--workspace", default="", help="Filter by workspace path")
    p_rep.add_argument("--task-id", default="", help="Optional task_id to inspect events")
    p_rep.add_argument("--output", default="", help="Output HTML path")

    args = parser.parse_args()
    tdir = resolve_telemetry_dir(args.telemetry_dir)

    if args.cmd == "summary":
        res = query_runs_ledger(tdir, workspace=args.workspace, profile=args.profile, tier=args.tier, limit=args.limit)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "report":
        summary = query_runs_ledger(tdir, workspace=args.workspace, limit=50)
        events: list[dict[str, Any]] = []
        current_task: dict[str, Any] | None = None
        if args.task_id:
            safe_id = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in args.task_id)
            events = read_events_jsonl(tdir / "events" / f"{safe_id}.jsonl")
            for r in summary.get("recent_runs") or []:
                if r.get("task_id") == args.task_id:
                    current_task = r
                    break
        elif summary.get("recent_runs"):
            current_task = summary["recent_runs"][0]
            safe_id = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(current_task.get("task_id") or ""))
            events = read_events_jsonl(tdir / "events" / f"{safe_id}.jsonl")
        html_doc = render_observability_dashboard_html(
            current_task=current_task,
            events=events,
            ledger_summary=summary,
        )
        out_path = Path(args.output).expanduser().resolve() if args.output else (tdir / "dashboard.html")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html_doc, encoding="utf-8")
        print(str(out_path))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
