#!/usr/bin/env python3
"""Zero-dependency GitHub Release auto-updater engine and CLI for agy-pdd.

Pure Python 3.9+ standard library implementation providing:
  - GitHub Release discovery (`/repos/<owner>/<repo>/releases/latest`)
  - Trusted HTTPS domain & redirect whitelist (strips Authorization cross-host)
  - Tag-hijack protection via persisted `knownTagCommits` (capped at 24 entries)
  - `SHA256SUMS.txt` metadata (`# tag:`, `# commit:`) & constant-time verification
  - Python 3.9-safe TarSlip/ZipSlip, symlink, device, and size-limited extraction
  - Isolated staging validation + live MCP stdio `initialize` / `tools/list` smoke test
  - Install-type safety guard (`copied`, `symlink`, `git-clone`, `git-dirty`, `dev-source`)
  - Exclusive `update.lock` (PID + token + dead/10m-stale recovery)
  - Atomic per-file replacement committing `plugin.json` last
  - Per-install state isolation under `~/.gemini/cache/agy-pdd`
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import errno
import hashlib
import hmac
import json
import math
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any


PLUGIN_NAME = "agy-pdd"
DEFAULT_REPO_SLUG = "carrot1991/agy-pdd"
DEFAULT_REPO_URL = f"https://github.com/{DEFAULT_REPO_SLUG}"
DEFAULT_AUTO_UPDATE_MODE = "notify"
VALID_MODES = ("notify", "auto", "off")
DEFAULT_INTERVAL_HOURS = 4.0
ATTEMPT_DEBOUNCE_MAX_SECONDS = 300.0
LOCK_TIMEOUT_SECONDS = 600.0
MAX_KNOWN_TAG_COMMITS = 24
MAX_CHECKSUM_BYTES = 256 * 1024
MAX_API_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_EXTRACTED_BYTES = 100 * 1024 * 1024
MAX_EXTRACTED_FILES = 2000
MAX_REDIRECTS = 5

TRUSTED_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "codeload.github.com",
    }
)
AUTH_ALLOWED_HOSTS = frozenset({"api.github.com", "github.com"})

RUNTIME_ITEMS = (
    "plugin.json",
    "hooks.json",
    "mcp_config.json",
    "LICENSE",
    "README.md",
    "README.en.md",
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
REQUIRED_RUNTIME_FILES = (
    "plugin.json",
    "hooks.json",
    "mcp_config.json",
    "scripts/handoff_mcp_server.py",
    "scripts/handoff_stop_guard.py",
    "scripts/install.py",
)
IGNORE_NAMES = frozenset({"__pycache__", ".DS_Store", ".handoff"})
PROTECTED_INSTALL_TYPES = frozenset({"symlink", "git-dirty", "dev-source"})

SEMVER_RE = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$"
)
SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")
COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
ARCHIVE_ASSET_RE = re.compile(r"^agy-pdd-[A-Za-z0-9._-]+(?:\.tar\.gz|\.tgz|\.zip)$")
SAFE_ARCHIVE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
STRIP_REDIRECT_HEADERS = frozenset({"host", "content-length", "content-type", "transfer-encoding"})


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class UpdateError(RuntimeError):
    """Base error for updater operations."""


class SecurityError(UpdateError):
    """Raised when a security or integrity check fails."""


class TagHijackError(SecurityError):
    """Raised when a previously seen SemVer tag points to a different commit."""


class ChecksumError(SecurityError):
    """Raised when SHA256SUMS.txt is missing (when required), malformed, or mismatched."""


class LockError(UpdateError):
    """Raised when the exclusive update lock cannot be acquired."""


class SmokeTestError(UpdateError):
    """Raised when the staged MCP stdio smoke test fails."""


# ---------------------------------------------------------------------------
# Time & SemVer helpers
# ---------------------------------------------------------------------------


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_timestamp(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()


def parse_semver(raw: str) -> tuple[int, int, int, tuple[str, ...]] | None:
    """Parse a SemVer string (with optional leading 'v') into a comparable tuple."""
    if not isinstance(raw, str):
        return None
    match = SEMVER_RE.match(raw.strip())
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    pre_raw = match.group(4)
    if pre_raw:
        parts = tuple(pre_raw.split("."))
        if any(p == "" for p in parts):
            return None
        return (major, minor, patch, parts)
    return (major, minor, patch, ())


def is_valid_semver(raw: str) -> bool:
    return parse_semver(raw) is not None


def normalize_semver(raw: str) -> str:
    """Normalize a valid SemVer string by stripping any leading 'v' and build metadata."""
    parsed = parse_semver(raw)
    if parsed is None:
        raise UpdateError(f"Invalid SemVer version: {raw!r}")
    major, minor, patch, pre = parsed
    base = f"{major}.{minor}.{patch}"
    return f"{base}-{'.'.join(pre)}" if pre else base


def _compare_prerelease(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    if not a and not b:
        return 0
    if not a:
        return 1
    if not b:
        return -1
    for part_a, part_b in zip(a, b):
        if part_a == part_b:
            continue
        a_num = part_a.isdigit()
        b_num = part_b.isdigit()
        if a_num and b_num:
            return -1 if int(part_a) < int(part_b) else 1
        if a_num != b_num:
            return -1 if a_num else 1
        return -1 if part_a < part_b else 1
    if len(a) == len(b):
        return 0
    return -1 if len(a) < len(b) else 1


def compare_semver(left: str, right: str) -> int:
    """Compare two SemVer strings; returns -1, 0, or 1."""
    parsed_l = parse_semver(left)
    parsed_r = parse_semver(right)
    if parsed_l is None or parsed_r is None:
        raise UpdateError(f"Cannot compare invalid SemVer versions: {left!r}, {right!r}")
    core_l = parsed_l[:3]
    core_r = parsed_r[:3]
    if core_l != core_r:
        return -1 if core_l < core_r else 1
    return _compare_prerelease(parsed_l[3], parsed_r[3])


def is_newer_version(latest: str, current: str) -> bool:
    return compare_semver(latest, current) > 0


# ---------------------------------------------------------------------------
# Repository & path normalization
# ---------------------------------------------------------------------------


def parse_github_repo(raw: str) -> tuple[str, str]:
    """Parse owner/repo, HTTPS GitHub URL, or SSH GitHub URL into (owner, repo)."""
    text = (raw or "").strip()
    if not text:
        raise UpdateError("Repository URL must not be empty.")

    if text.startswith("git@"):
        if ":" not in text:
            raise UpdateError(f"Invalid SSH GitHub URL: {raw!r}")
        host_part, path_part = text[4:].split(":", 1)
        if host_part.lower() != "github.com":
            raise SecurityError(f"Untrusted repository host: {host_part!r}")
    elif "://" in text:
        parsed = urllib.parse.urlparse(text)
        if parsed.scheme.lower() != "https":
            raise SecurityError(f"Repository URL must use HTTPS: {raw!r}")
        if (parsed.hostname or "").lower() != "github.com":
            raise SecurityError(f"Untrusted repository host: {parsed.hostname!r}")
        if parsed.username is not None or parsed.password is not None:
            raise SecurityError("Repository URL must not contain embedded credentials.")
        path_part = parsed.path.lstrip("/")
    else:
        path_part = text.strip("/")

    path_part = re.sub(r"\.git$", "", path_part).strip("/")
    parts = [p for p in path_part.split("/") if p]
    if len(parts) != 2:
        raise UpdateError(f"Invalid GitHub repository identifier: {raw!r} (expected owner/repo)")
    owner, repo = parts
    if (
        owner in (".", "..")
        or repo in (".", "..")
        or not REPO_SEGMENT_RE.match(owner)
        or not REPO_SEGMENT_RE.match(repo)
    ):
        raise UpdateError(f"Invalid GitHub owner/repo segment: {raw!r}")
    return owner, repo


def canonical_repo_url(raw: str) -> str:
    owner, repo = parse_github_repo(raw)
    return f"https://github.com/{owner}/{repo}"


def get_default_plugin_dir() -> Path:
    return Path.home() / ".gemini" / "config" / "plugins" / PLUGIN_NAME


def get_cache_dir(cache_dir: Path | str | None = None) -> Path:
    if cache_dir is not None and str(cache_dir).strip():
        return Path(cache_dir).expanduser()
    env_cache = os.environ.get("AGY_PDD_CACHE_DIR", "").strip()
    if env_cache:
        return Path(env_cache).expanduser()
    return Path.home() / ".gemini" / "cache" / PLUGIN_NAME


def _canonical_path_str(path: Path) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


def compute_install_key(plugin_dir: Path) -> str:
    digest = hashlib.sha256(_canonical_path_str(plugin_dir).encode("utf-8")).hexdigest()
    return digest[:16]


def resolve_state_dir(plugin_dir: Path | None = None, cache_dir: Path | str | None = None) -> Path:
    base_cache = get_cache_dir(cache_dir)
    if plugin_dir is None:
        return base_cache
    target = Path(plugin_dir).expanduser()
    default_dir = get_default_plugin_dir()
    if _canonical_path_str(target) == _canonical_path_str(default_dir):
        return base_cache
    return base_cache / "installs" / compute_install_key(target)


def read_plugin_version(plugin_dir: Path) -> str:
    manifest = plugin_dir / "plugin.json"
    if not manifest.exists():
        return "0.0.0"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        ver = str(data.get("version", "")).strip()
        return normalize_semver(ver) if is_valid_semver(ver) else "0.0.0"
    except Exception:
        return "0.0.0"


# ---------------------------------------------------------------------------
# Atomic JSON persistence, config & state
# ---------------------------------------------------------------------------


def _atomic_write_bytes(path: Path, data: bytes, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.tmp.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if mode is not None:
            try:
                os.chmod(tmp_name, mode)
            except OSError:
                pass
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(path, encoded)


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _parse_bool_env(raw: str) -> bool | None:
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return None


def _default_stored_config() -> dict[str, Any]:
    return {
        "autoUpdate": DEFAULT_AUTO_UPDATE_MODE,
        "intervalHours": DEFAULT_INTERVAL_HOURS,
        "repo": DEFAULT_REPO_URL,
        "requireChecksums": False,
    }


def _default_state() -> dict[str, Any]:
    return {
        "lastCheckAt": None,
        "lastCheckAttemptAt": None,
        "lastError": None,
        "latestVersion": None,
        "latestTag": None,
        "latestReleaseUrl": None,
        "latestPublishedAt": None,
        "latestCommit": None,
        "skippedVersion": None,
        "lastNotifiedVersion": None,
        "pendingNotification": None,
        "knownTagCommits": {},
        "lastUpdatedAt": None,
        "lastUpdatedFrom": None,
        "lastUpdatedTo": None,
        "lastInstallType": None,
    }


def load_stored_config(state_dir: Path) -> dict[str, Any]:
    cfg = _default_stored_config()
    raw = _read_json_dict(state_dir / "config.json")
    mode = str(raw.get("autoUpdate", "")).strip().lower()
    if mode in VALID_MODES:
        cfg["autoUpdate"] = mode
    interval = raw.get("intervalHours")
    if isinstance(interval, (int, float)) and not isinstance(interval, bool):
        try:
            interval_f = float(interval)
            if math.isfinite(interval_f) and interval_f > 0:
                cfg["intervalHours"] = interval_f
        except (TypeError, ValueError, OverflowError):
            pass
    repo = raw.get("repo")
    if isinstance(repo, str) and repo.strip():
        try:
            cfg["repo"] = canonical_repo_url(repo)
        except UpdateError:
            pass
    req_cs = raw.get("requireChecksums")
    if isinstance(req_cs, bool):
        cfg["requireChecksums"] = req_cs
    return cfg


def save_stored_config(state_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
    normalized = _default_stored_config()
    mode = str(config.get("autoUpdate", normalized["autoUpdate"])).strip().lower()
    if mode not in VALID_MODES:
        raise UpdateError(f"Invalid autoUpdate mode {mode!r}; expected one of {', '.join(VALID_MODES)}")
    normalized["autoUpdate"] = mode

    interval = config.get("intervalHours", normalized["intervalHours"])
    try:
        interval_f = float(interval)
    except (TypeError, ValueError, OverflowError) as exc:
        raise UpdateError(f"Invalid intervalHours value: {interval!r}") from exc
    if not math.isfinite(interval_f) or interval_f <= 0:
        raise UpdateError("intervalHours must be a finite number greater than 0")
    normalized["intervalHours"] = interval_f

    repo = str(config.get("repo", normalized["repo"])).strip()
    normalized["repo"] = canonical_repo_url(repo)

    normalized["requireChecksums"] = bool(config.get("requireChecksums", False))
    _atomic_write_json(state_dir / "config.json", normalized)
    return normalized


def reset_stored_config(state_dir: Path) -> dict[str, Any]:
    cfg_path = state_dir / "config.json"
    if cfg_path.exists():
        cfg_path.unlink()
    return _default_stored_config()


def load_effective_config(
    plugin_dir: Path | str | None = None,
    repo_override: str | None = None,
    cache_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Single source of truth normalizing defaults, stored config, env vars, and CLI overrides."""
    resolved_plugin = Path(plugin_dir).expanduser() if plugin_dir is not None else get_default_plugin_dir()
    resolved_cache = get_cache_dir(cache_dir)
    state_dir = resolve_state_dir(resolved_plugin, resolved_cache)

    cfg = load_stored_config(state_dir)

    env_mode = os.environ.get("AGY_PDD_AUTO_UPDATE", "").strip().lower()
    if env_mode in VALID_MODES:
        cfg["autoUpdate"] = env_mode

    env_interval = os.environ.get("AGY_PDD_UPDATE_INTERVAL_HOURS", "").strip()
    if env_interval:
        try:
            parsed_interval = float(env_interval)
            if math.isfinite(parsed_interval) and parsed_interval > 0:
                cfg["intervalHours"] = parsed_interval
        except (ValueError, OverflowError):
            pass

    env_repo = os.environ.get("AGY_PDD_REPO", "").strip()
    if env_repo:
        cfg["repo"] = canonical_repo_url(env_repo)

    if repo_override and repo_override.strip():
        cfg["repo"] = canonical_repo_url(repo_override)

    env_require = os.environ.get("AGY_PDD_REQUIRE_CHECKSUMS", "").strip()
    if env_require:
        parsed_bool = _parse_bool_env(env_require)
        if parsed_bool is not None:
            cfg["requireChecksums"] = parsed_bool

    owner, repo_name = parse_github_repo(cfg["repo"])
    interval_seconds = max(1.0, float(cfg["intervalHours"]) * 3600.0)
    debounce_seconds = min(interval_seconds, ATTEMPT_DEBOUNCE_MAX_SECONDS)

    return {
        "autoUpdate": cfg["autoUpdate"],
        "intervalHours": cfg["intervalHours"],
        "intervalSeconds": interval_seconds,
        "debounceSeconds": debounce_seconds,
        "repo": f"https://github.com/{owner}/{repo_name}",
        "owner": owner,
        "repoName": repo_name,
        "repoSlug": f"{owner}/{repo_name}",
        "requireChecksums": bool(cfg["requireChecksums"]),
        "githubToken": os.environ.get("GITHUB_TOKEN", "").strip(),
        "cacheDir": str(resolved_cache),
        "stateDir": str(state_dir),
        "pluginDir": str(resolved_plugin),
    }


def load_state(state_dir: Path) -> dict[str, Any]:
    state = _default_state()
    raw = _read_json_dict(state_dir / "update-state.json")
    for key in state:
        if key in raw:
            state[key] = raw[key]
    if not isinstance(state.get("knownTagCommits"), dict):
        state["knownTagCommits"] = {}
    else:
        # Preserve only valid string mappings and cap length
        cleaned: dict[str, str] = {}
        for k, v in state["knownTagCommits"].items():
            if isinstance(k, str) and isinstance(v, str) and COMMIT_SHA_RE.match(v.strip()):
                cleaned[k] = v.strip().lower()
        while len(cleaned) > MAX_KNOWN_TAG_COMMITS:
            oldest_key = next(iter(cleaned))
            cleaned.pop(oldest_key, None)
        state["knownTagCommits"] = cleaned
    return state


def save_state(state_dir: Path, state: dict[str, Any]) -> None:
    _atomic_write_json(state_dir / "update-state.json", state)


# ---------------------------------------------------------------------------
# Trusted HTTPS & redirect-safe HTTP client
# ---------------------------------------------------------------------------


def validate_trusted_url(url: str) -> urllib.parse.ParseResult:
    """Ensure URL uses HTTPS and targets a trusted GitHub host without embedded credentials."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https":
        raise SecurityError(f"Blocked non-HTTPS URL: {url!r}")
    host = (parsed.hostname or "").lower()
    if host not in TRUSTED_HOSTS:
        raise SecurityError(f"Blocked untrusted host {host!r} in URL: {url!r}")
    if parsed.username is not None or parsed.password is not None:
        raise SecurityError(f"Blocked URL containing credentials: {url!r}")
    return parsed


class _TrustedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler enforcing trusted HTTPS hosts, hop cap, and Authorization stripping."""

    def __init__(self, max_redirects: int = MAX_REDIRECTS) -> None:
        super().__init__()
        self.max_redirects = max_redirects
        self._redirects = 0

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request:
        self._redirects += 1
        if self._redirects > self.max_redirects:
            raise SecurityError(f"Too many redirects (>{self.max_redirects})")

        src_parsed = urllib.parse.urlparse(req.full_url)
        dst_parsed = validate_trusted_url(newurl)
        src_host = (src_parsed.hostname or "").lower()
        dst_host = (dst_parsed.hostname or "").lower()

        new_headers: dict[str, str] = {}
        for k, v in req.header_items():
            kl = k.lower()
            if kl in STRIP_REDIRECT_HEADERS:
                continue
            if kl == "authorization" and (dst_host != src_host or dst_host not in AUTH_ALLOWED_HOSTS):
                continue
            new_headers[k] = v

        # Strip unredirected Authorization cross-host and never copy stale Host/body headers
        for k, v in list(req.unredirected_hdrs.items()):
            kl = k.lower()
            if kl in STRIP_REDIRECT_HEADERS:
                continue
            if kl == "authorization" and (dst_host != src_host or dst_host not in AUTH_ALLOWED_HOSTS):
                continue
            if k not in new_headers:
                new_headers[k] = v

        return urllib.request.Request(
            newurl,
            headers=new_headers,
            origin_req_host=req.origin_req_host,
            unverifiable=True,
            method="GET" if code in (301, 302, 303) else req.get_method(),
        )


def _build_http_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_TrustedRedirectHandler())


def http_get_bytes(
    url: str,
    max_bytes: int,
    headers: dict[str, str] | None = None,
    github_token: str = "",
    timeout: int = 30,
) -> tuple[bytes, str]:
    parsed = validate_trusted_url(url)
    host = (parsed.hostname or "").lower()

    req_headers = {
        "User-Agent": f"{PLUGIN_NAME}-updater/1.0",
    }
    if headers:
        req_headers.update(headers)
    if github_token and host in AUTH_ALLOWED_HOSTS:
        req_headers["Authorization"] = f"Bearer {github_token}"

    req = urllib.request.Request(url, headers=req_headers, method="GET")
    opener = _build_http_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            final_url = resp.geturl() if hasattr(resp, "geturl") else url
            validate_trusted_url(final_url)
            content_length = None
            if hasattr(resp, "headers") and resp.headers is not None:
                raw_cl = resp.headers.get("Content-Length")
                if raw_cl and raw_cl.isdigit():
                    content_length = int(raw_cl)
            if content_length is not None and content_length > max_bytes:
                raise SecurityError(
                    f"Remote response exceeds limit ({content_length} > {max_bytes} bytes): {final_url}"
                )
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise SecurityError(f"Remote response exceeds limit ({max_bytes} bytes): {final_url}")
                chunks.append(chunk)
            return b"".join(chunks), final_url
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"GitHub HTTP {exc.code} for {url}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Network error for {url}: {exc.reason}") from exc


def http_get_json(
    url: str,
    github_token: str = "",
    timeout: int = 20,
) -> Any:
    raw, _ = http_get_bytes(
        url,
        max_bytes=MAX_API_BYTES,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        github_token=github_token,
        timeout=timeout,
    )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError(f"Invalid JSON returned from {url}: {exc}") from exc


# ---------------------------------------------------------------------------
# GitHub Release API, tag commit resolution & anti-hijack
# ---------------------------------------------------------------------------


def parse_release_payload(payload: Any) -> dict[str, Any] | None:
    """Validate and normalize a GitHub Releases API payload; returns None for draft/prerelease."""
    if not isinstance(payload, dict):
        raise UpdateError("GitHub release payload must be a JSON object.")
    if payload.get("draft") or payload.get("prerelease"):
        return None
    tag_name = str(payload.get("tag_name") or "").strip()
    if not tag_name or not is_valid_semver(tag_name):
        raise UpdateError(f"Release tag is not a valid SemVer: {tag_name!r}")
    version = normalize_semver(tag_name)
    html_url = str(payload.get("html_url") or "").strip()
    if html_url:
        validate_trusted_url(html_url)
    raw_assets = payload.get("assets") or []
    assets: list[dict[str, Any]] = []
    if isinstance(raw_assets, list):
        for item in raw_assets:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            dl_url = str(item.get("browser_download_url") or "").strip()
            size = item.get("size")
            if name and dl_url:
                assets.append(
                    {
                        "name": name,
                        "browser_download_url": dl_url,
                        "size": int(size) if isinstance(size, int) and not isinstance(size, bool) else 0,
                    }
                )
    return {
        "tag_name": tag_name,
        "version": version,
        "html_url": html_url,
        "published_at": str(payload.get("published_at") or "").strip(),
        "target_commitish": str(payload.get("target_commitish") or "").strip(),
        "tarball_url": str(payload.get("tarball_url") or "").strip(),
        "assets": assets,
    }


def _is_rate_limit_error(exc: UpdateError) -> bool:
    msg = str(exc)
    return "GitHub HTTP 403" in msg or "GitHub HTTP 429" in msg


def _is_not_found_error(exc: UpdateError) -> bool:
    return "GitHub HTTP 404" in str(exc)


def _resolve_trusted_redirect_url(url: str, timeout: int = 20) -> str:
    """Resolve an HTTPS redirect chain on trusted GitHub hosts without downloading large bodies."""
    validate_trusted_url(url)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"{PLUGIN_NAME}-updater/1.0"},
        method="HEAD",
    )
    opener = _build_http_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            final_url = resp.geturl() if hasattr(resp, "geturl") else url
            validate_trusted_url(final_url)
            return final_url
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"GitHub HTTP {exc.code} for {url}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Network error for {url}: {exc.reason}") from exc


def _fetch_latest_release_via_web_redirect(
    owner: str,
    repo: str,
    timeout: int = 20,
) -> dict[str, Any] | None:
    """Rate-limit-free fallback using https://github.com/<owner>/<repo>/releases/latest redirect."""
    latest_url = f"https://github.com/{owner}/{repo}/releases/latest"
    final_url = _resolve_trusted_redirect_url(latest_url, timeout=timeout)
    parsed = urllib.parse.urlparse(final_url)
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() != "github.com":
        raise SecurityError(f"Unexpected redirect host for release latest: {final_url!r}")

    path = parsed.path.rstrip("/")
    expected_prefix = f"/{owner}/{repo}/releases"
    if path.lower() == expected_prefix.lower():
        return None
    tag_prefix = f"{expected_prefix}/tag/"
    if not path.lower().startswith(tag_prefix.lower()):
        raise UpdateError(f"Unexpected release redirect URL: {final_url}")

    raw_tag = path[len(tag_prefix) :].split("/", 1)[0]
    tag_name = urllib.parse.unquote(raw_tag).strip()
    if not tag_name or not is_valid_semver(tag_name):
        raise UpdateError(f"Release tag from web redirect is not a valid SemVer: {tag_name!r}")

    version = normalize_semver(tag_name)
    encoded_tag = urllib.parse.quote(tag_name, safe="")
    html_url = f"https://github.com/{owner}/{repo}/releases/tag/{encoded_tag}"
    archive_name = _validate_archive_filename(f"{PLUGIN_NAME}-{tag_name}.tar.gz")
    return {
        "tag_name": tag_name,
        "version": version,
        "html_url": html_url,
        "published_at": "",
        "target_commitish": "",
        "tarball_url": f"https://github.com/{owner}/{repo}/archive/refs/tags/{encoded_tag}.tar.gz",
        "fallbackSource": "web-redirect",
        "assets": [
            {
                "name": archive_name,
                "browser_download_url": f"https://github.com/{owner}/{repo}/releases/download/{encoded_tag}/{archive_name}",
                "size": 0,
                "speculative": True,
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": f"https://github.com/{owner}/{repo}/releases/download/{encoded_tag}/SHA256SUMS.txt",
                "size": 0,
                "speculative": True,
            },
        ],
    }


def _resolve_tag_commit_via_git_ls_remote(
    owner: str,
    repo: str,
    tag_name: str,
    timeout: int = 10,
) -> str:
    """Resolve peeled tag commit SHA via non-interactive `git ls-remote` (no GitHub API rate limit)."""
    git_bin = shutil.which("git")
    if not git_bin:
        return ""
    repo_url = f"https://github.com/{owner}/{repo}.git"
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    try:
        res = subprocess.run(
            [
                git_bin,
                "ls-remote",
                "--tags",
                "--",
                repo_url,
                f"refs/tags/{tag_name}",
                f"refs/tags/{tag_name}^{{}}",
            ],
            capture_output=True,
            text=True,
            timeout=max(3, min(timeout, 15)),
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if res.returncode != 0 or not res.stdout.strip():
        return ""

    peeled_sha = ""
    direct_sha = ""
    expected_direct = f"refs/tags/{tag_name}"
    expected_peeled = f"refs/tags/{tag_name}^{{}}"
    for raw_line in res.stdout.splitlines():
        parts = raw_line.strip().split()
        if len(parts) < 2:
            continue
        sha, ref = parts[0].strip().lower(), parts[1].strip()
        if not COMMIT_SHA_RE.match(sha):
            continue
        if ref == expected_peeled:
            peeled_sha = sha
        elif ref == expected_direct:
            direct_sha = sha
    return peeled_sha or direct_sha


def fetch_latest_release(
    owner: str,
    repo: str,
    github_token: str = "",
    timeout: int = 20,
) -> dict[str, Any] | None:
    url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    try:
        payload = http_get_json(url, github_token=github_token, timeout=timeout)
        return parse_release_payload(payload)
    except SecurityError:
        raise
    except UpdateError as exc:
        if not _is_rate_limit_error(exc):
            raise
        try:
            return _fetch_latest_release_via_web_redirect(owner, repo, timeout=timeout)
        except SecurityError:
            raise
        except UpdateError:
            raise exc


def resolve_tag_commit(
    owner: str,
    repo: str,
    tag_name: str,
    fallback_commitish: str = "",
    github_token: str = "",
    timeout: int = 20,
) -> str:
    """Resolve a git tag (lightweight or annotated) to its target commit SHA."""
    encoded_tag = urllib.parse.quote(tag_name, safe="")
    ref_url = f"https://api.github.com/repos/{owner}/{repo}/git/ref/tags/{encoded_tag}"
    try:
        ref_data = http_get_json(ref_url, github_token=github_token, timeout=timeout)
        obj = ref_data.get("object") if isinstance(ref_data, dict) else None
        hops = 0
        while isinstance(obj, dict) and hops < 4:
            obj_type = str(obj.get("type") or "").strip()
            obj_sha = str(obj.get("sha") or "").strip()
            if obj_type == "commit" and COMMIT_SHA_RE.match(obj_sha):
                return obj_sha.lower()
            if obj_type == "tag":
                next_url = str(obj.get("url") or "").strip()
                if not next_url and COMMIT_SHA_RE.match(obj_sha):
                    next_url = f"https://api.github.com/repos/{owner}/{repo}/git/tags/{obj_sha}"
                if not next_url:
                    break
                tag_data = http_get_json(next_url, github_token=github_token, timeout=timeout)
                obj = tag_data.get("object") if isinstance(tag_data, dict) else None
                hops += 1
                continue
            break
    except SecurityError:
        raise
    except UpdateError:
        pass

    ls_remote_sha = _resolve_tag_commit_via_git_ls_remote(owner, repo, tag_name, timeout=timeout)
    if ls_remote_sha:
        return ls_remote_sha

    if fallback_commitish and COMMIT_SHA_RE.match(fallback_commitish.strip()):
        return fallback_commitish.strip().lower()
    return ""


def verify_and_record_tag_commit(state: dict[str, Any], tag_name: str, commit_sha: str) -> None:
    """Reject any commit SHA change for a previously observed SemVer tag (never bypassed)."""
    known = state.setdefault("knownTagCommits", {})
    normalized_sha = commit_sha.strip().lower() if commit_sha else ""
    if normalized_sha and not COMMIT_SHA_RE.match(normalized_sha):
        raise SecurityError(f"Invalid commit SHA resolved for {tag_name}: {commit_sha!r}")

    existing = known.get(tag_name)
    if existing and normalized_sha and existing.lower() != normalized_sha:
        raise TagHijackError(
            f"Tag hijack detected for {tag_name}: previously recorded commit {existing}, "
            f"remote now resolves to {normalized_sha}. Aborting update."
        )

    if normalized_sha:
        known.pop(tag_name, None)
        known[tag_name] = normalized_sha
        while len(known) > MAX_KNOWN_TAG_COMMITS:
            oldest = next(iter(known))
            known.pop(oldest, None)


def _validate_archive_filename(name: str) -> str:
    if (
        not name
        or "\x00" in name
        or "/" in name
        or "\\" in name
        or ":" in name
        or ".." in name
        or name in (".", "..")
        or not SAFE_ARCHIVE_NAME_RE.match(name)
        or os.path.basename(name) != name
    ):
        raise SecurityError(f"Unsafe release archive filename: {name!r}")
    return name


def select_release_assets(release: dict[str, Any], owner: str, repo: str) -> dict[str, Any]:
    """Choose preferred archive asset and optional SHA256SUMS.txt, with official tarball fallback."""
    tag = release["tag_name"]
    version = release["version"]
    assets = release.get("assets") or []

    checksum_asset = None
    for asset in assets:
        if asset.get("name") == "SHA256SUMS.txt":
            validate_trusted_url(asset["browser_download_url"])
            checksum_asset = asset
            break

    preferred_names = [
        f"{PLUGIN_NAME}-{tag}.tar.gz",
        f"{PLUGIN_NAME}-v{version}.tar.gz",
        f"{PLUGIN_NAME}-{tag}.zip",
        f"{PLUGIN_NAME}-v{version}.zip",
    ]
    archive_asset = None
    assets_by_name = {a["name"]: a for a in assets}
    for name in preferred_names:
        if name in assets_by_name:
            archive_asset = assets_by_name[name]
            break

    if archive_asset is None:
        for asset in assets:
            candidate_name = asset.get("name", "")
            if ARCHIVE_ASSET_RE.match(candidate_name) and ".." not in candidate_name:
                archive_asset = asset
                break

    if archive_asset is not None:
        dl_url = archive_asset["browser_download_url"]
        validate_trusted_url(dl_url)
        name = _validate_archive_filename(archive_asset["name"])
        kind = "zip" if name.endswith(".zip") else "tar"
        encoded_tag = urllib.parse.quote(tag, safe="")
        return {
            "archiveUrl": dl_url,
            "archiveName": name,
            "archiveKind": kind,
            "isAsset": True,
            "speculativeAsset": bool(archive_asset.get("speculative")),
            "fallbackArchiveUrl": f"https://github.com/{owner}/{repo}/archive/refs/tags/{encoded_tag}.tar.gz",
            "checksumAsset": checksum_asset,
        }

    encoded_tag = urllib.parse.quote(tag, safe="")
    if release.get("fallbackSource") == "web-redirect":
        fallback_url = f"https://github.com/{owner}/{repo}/archive/refs/tags/{encoded_tag}.tar.gz"
    else:
        fallback_url = f"https://api.github.com/repos/{owner}/{repo}/tarball/{encoded_tag}"
    validate_trusted_url(fallback_url)
    return {
        "archiveUrl": fallback_url,
        "archiveName": _validate_archive_filename(f"{PLUGIN_NAME}-{tag}.tar.gz"),
        "archiveKind": "tar",
        "isAsset": False,
        "speculativeAsset": False,
        "fallbackArchiveUrl": "",
        "checksumAsset": checksum_asset,
    }


# ---------------------------------------------------------------------------
# SHA256SUMS.txt parsing & constant-time verification
# ---------------------------------------------------------------------------


def _validate_relative_posix_path(raw_path: str) -> str:
    if not raw_path or "\x00" in raw_path:
        raise ChecksumError(f"Invalid checksum path: {raw_path!r}")
    if "\\" in raw_path or raw_path.startswith("/") or DRIVE_PREFIX_RE.match(raw_path):
        raise ChecksumError(f"Unsafe checksum path (must be relative POSIX): {raw_path!r}")
    cleaned = raw_path[2:] if raw_path.startswith("./") else raw_path
    parts = cleaned.split("/")
    if not parts or any(p in ("", ".", "..") for p in parts):
        raise ChecksumError(f"Unsafe checksum path segment: {raw_path!r}")
    normalized = posixpath.join(*parts)
    if normalized.startswith("/") or ".." in normalized.split("/"):
        raise ChecksumError(f"Unsafe normalized checksum path: {raw_path!r}")
    return normalized


def parse_sha256sums(text: str) -> dict[str, Any]:
    tag_meta: str | None = None
    commit_meta: str | None = None
    entries: dict[str, str] = {}

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            meta_body = line[1:].strip()
            if meta_body.lower().startswith("tag:"):
                tag_meta = meta_body.split(":", 1)[1].strip()
            elif meta_body.lower().startswith("commit:"):
                commit_val = meta_body.split(":", 1)[1].strip().lower()
                if not COMMIT_SHA_RE.match(commit_val):
                    raise ChecksumError(f"Invalid '# commit:' metadata on line {line_no}: {commit_val!r}")
                commit_meta = commit_val
            continue

        match = SHA256_LINE_RE.match(line)
        if not match:
            raise ChecksumError(f"Malformed SHA256SUMS.txt line {line_no}: {raw_line!r}")
        digest = match.group(1).lower()
        rel_path = _validate_relative_posix_path(match.group(2).strip())
        if rel_path in entries and not hmac.compare_digest(entries[rel_path], digest):
            raise ChecksumError(f"Conflicting duplicate checksum entry for {rel_path!r}")
        entries[rel_path] = digest

    if not entries:
        raise ChecksumError("SHA256SUMS.txt contains no file checksum entries.")

    return {"tag": tag_meta, "commit": commit_meta, "entries": entries}


def verify_checksum_metadata(parsed: dict[str, Any], expected_tag: str, expected_commit: str = "") -> None:
    meta_tag = parsed.get("tag")
    if meta_tag is not None and meta_tag != expected_tag:
        raise ChecksumError(f"SHA256SUMS.txt tag mismatch: expected {expected_tag!r}, got {meta_tag!r}")
    meta_commit = parsed.get("commit")
    if meta_commit is not None and expected_commit:
        if not hmac.compare_digest(meta_commit.lower(), expected_commit.lower()):
            raise ChecksumError(
                f"SHA256SUMS.txt commit mismatch: expected {expected_commit!r}, got {meta_commit!r}"
            )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_archive_checksum(archive_path: Path, asset_name: str, parsed: dict[str, Any]) -> bool:
    entries = parsed.get("entries") or {}
    expected = entries.get(asset_name)
    if expected is None:
        return False
    actual = _sha256_file(archive_path)
    if not hmac.compare_digest(actual, expected.lower()):
        raise ChecksumError(f"Archive checksum mismatch for {asset_name}: expected {expected}, got {actual}")
    return True


def verify_extracted_checksums(staging_root: Path, parsed: dict[str, Any], archive_name: str = "") -> int:
    entries = parsed.get("entries") or {}
    resolved_root = staging_root.resolve()
    verified_paths: set[str] = set()
    for rel_path, expected in entries.items():
        if archive_name and rel_path == archive_name:
            continue
        if rel_path == "SHA256SUMS.txt":
            continue
        candidate = staging_root.joinpath(*rel_path.split("/"))
        if candidate.is_symlink():
            raise SecurityError(f"Refusing to verify symlink inside staging directory: {rel_path}")
        if not candidate.is_file():
            raise ChecksumError(f"Checksum-listed file missing from extracted archive: {rel_path}")
        try:
            candidate.resolve().relative_to(resolved_root)
        except ValueError as exc:
            raise SecurityError(f"Checksum path escapes staging root: {rel_path}") from exc
        actual = _sha256_file(candidate)
        if not hmac.compare_digest(actual, expected.lower()):
            raise ChecksumError(f"Checksum mismatch for {rel_path}: expected {expected}, got {actual}")
        verified_paths.add(rel_path)

    if not verified_paths:
        raise ChecksumError("No runtime file checksums verified from SHA256SUMS.txt.")

    missing_required = [req for req in REQUIRED_RUNTIME_FILES if req not in verified_paths]
    if missing_required:
        raise ChecksumError(
            "SHA256SUMS.txt is missing required runtime file checksums: " + ", ".join(missing_required)
        )
    return len(verified_paths)


# ---------------------------------------------------------------------------
# Safe archive extraction (TarSlip / ZipSlip defense, Python 3.9 compatible)
# ---------------------------------------------------------------------------


def _validate_archive_member_path(name: str, dest_dir: Path) -> Path:
    if not name or "\x00" in name:
        raise SecurityError(f"Invalid archive member path: {name!r}")
    if "\\" in name or name.startswith("/") or DRIVE_PREFIX_RE.match(name):
        raise SecurityError(f"Unsafe archive member path (absolute or drive-prefixed): {name!r}")
    stripped = name.rstrip("/")
    if not stripped or stripped == ".":
        return dest_dir
    parts = [p for p in stripped.split("/") if p != "."]
    if any(p == ".." or p == "" for p in parts):
        raise SecurityError(f"Unsafe archive member path traversal: {name!r}")
    target = dest_dir.joinpath(*parts)
    try:
        target.resolve().relative_to(dest_dir.resolve())
    except ValueError as exc:
        raise SecurityError(f"Archive member escapes extraction directory: {name!r}") from exc
    return target


def safe_extract_tar(archive_path: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    file_count = 0
    total_bytes = 0
    try:
        with tarfile.open(archive_path, mode="r:*") as tf:
            for member in tf.getmembers():
                if (
                    member.issym()
                    or member.islnk()
                    or member.isdev()
                    or member.ischr()
                    or member.isblk()
                    or member.isfifo()
                ):
                    raise SecurityError(f"Blocked forbidden tar entry type: {member.name!r}")
                if not (member.isfile() or member.isdir()):
                    raise SecurityError(f"Blocked unsupported tar entry type: {member.name!r}")

                target = _validate_archive_member_path(member.name, dest_dir)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue

                file_count += 1
                if file_count > MAX_EXTRACTED_FILES:
                    raise SecurityError(f"Archive exceeds maximum file count ({MAX_EXTRACTED_FILES})")
                if member.size < 0 or total_bytes + member.size > MAX_EXTRACTED_BYTES:
                    raise SecurityError(f"Archive exceeds maximum extracted size ({MAX_EXTRACTED_BYTES} bytes)")

                src_fp = tf.extractfile(member)
                if src_fp is None:
                    raise SecurityError(f"Could not read tar member content: {member.name!r}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with src_fp, target.open("wb") as out_fp:
                    written = 0
                    while True:
                        chunk = src_fp.read(65536)
                        if not chunk:
                            break
                        written += len(chunk)
                        total_bytes += len(chunk)
                        if total_bytes > MAX_EXTRACTED_BYTES:
                            raise SecurityError(
                                f"Archive exceeds maximum extracted size ({MAX_EXTRACTED_BYTES} bytes)"
                            )
                        out_fp.write(chunk)
                mode = 0o755 if (member.mode & 0o111) else 0o644
                try:
                    os.chmod(target, mode)
                except OSError:
                    pass
    except tarfile.TarError as exc:
        raise UpdateError(f"Failed to read tar archive {archive_path}: {exc}") from exc


def safe_extract_zip(archive_path: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    file_count = 0
    total_bytes = 0
    try:
        with zipfile.ZipFile(archive_path, mode="r") as zf:
            for info in zf.infolist():
                unix_mode = info.external_attr >> 16
                file_type = stat.S_IFMT(unix_mode)
                if file_type in (
                    stat.S_IFLNK,
                    stat.S_IFIFO,
                    stat.S_IFBLK,
                    stat.S_IFCHR,
                    stat.S_IFSOCK,
                ):
                    raise SecurityError(f"Blocked forbidden zip entry type: {info.filename!r}")

                target = _validate_archive_member_path(info.filename, dest_dir)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue

                file_count += 1
                if file_count > MAX_EXTRACTED_FILES:
                    raise SecurityError(f"Archive exceeds maximum file count ({MAX_EXTRACTED_FILES})")
                if info.file_size < 0 or total_bytes + info.file_size > MAX_EXTRACTED_BYTES:
                    raise SecurityError(f"Archive exceeds maximum extracted size ({MAX_EXTRACTED_BYTES} bytes)")

                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_fp, target.open("wb") as out_fp:
                    while True:
                        chunk = src_fp.read(65536)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > MAX_EXTRACTED_BYTES:
                            raise SecurityError(
                                f"Archive exceeds maximum extracted size ({MAX_EXTRACTED_BYTES} bytes)"
                            )
                        out_fp.write(chunk)
                if unix_mode and (unix_mode & 0o111):
                    try:
                        os.chmod(target, 0o755)
                    except OSError:
                        pass
    except zipfile.BadZipFile as exc:
        raise UpdateError(f"Failed to read zip archive {archive_path}: {exc}") from exc


def safe_extract_archive(archive_path: Path, dest_dir: Path, kind: str = "tar") -> Path:
    if kind == "zip":
        safe_extract_zip(archive_path, dest_dir)
    else:
        safe_extract_tar(archive_path, dest_dir)
    return locate_extracted_root(dest_dir)


def locate_extracted_root(extract_dir: Path) -> Path:
    if (extract_dir / "plugin.json").is_file() and not (extract_dir / "plugin.json").is_symlink():
        return extract_dir
    candidates = [
        p
        for p in extract_dir.iterdir()
        if p.is_dir() and not p.is_symlink() and (p / "plugin.json").is_file() and not (p / "plugin.json").is_symlink()
    ]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise UpdateError("Extracted archive does not contain plugin.json.")
    raise UpdateError("Extracted archive contains multiple plugin.json roots.")


# ---------------------------------------------------------------------------
# Staging validation & live MCP stdio smoke test
# ---------------------------------------------------------------------------


def validate_staged_plugin(staging_root: Path, expected_version: str | None = None) -> dict[str, Any]:
    for rel in REQUIRED_RUNTIME_FILES:
        path = staging_root.joinpath(*rel.split("/"))
        if path.is_symlink() or not path.is_file():
            raise UpdateError(f"Staged archive missing required runtime file: {rel}")

    manifest_path = staging_root / "plugin.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise UpdateError(f"Staged plugin.json is invalid JSON: {exc}") from exc
    if not isinstance(manifest, dict):
        raise UpdateError("Staged plugin.json must be a JSON object.")
    if manifest.get("name") != PLUGIN_NAME:
        raise UpdateError(f"Staged plugin.json name mismatch: expected {PLUGIN_NAME!r}, got {manifest.get('name')!r}")
    ver = str(manifest.get("version") or "").strip()
    if not is_valid_semver(ver):
        raise UpdateError(f"Staged plugin.json has invalid SemVer version: {ver!r}")
    if expected_version and compare_semver(ver, expected_version) != 0:
        raise UpdateError(
            f"Staged plugin.json version ({ver}) does not match expected release version ({expected_version})."
        )

    for json_rel in ("hooks.json", "mcp_config.json"):
        jpath = staging_root / json_rel
        try:
            data = json.loads(jpath.read_text(encoding="utf-8"))
        except Exception as exc:
            raise UpdateError(f"Staged {json_rel} is invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise UpdateError(f"Staged {json_rel} must be a JSON object.")

    return manifest


def run_mcp_smoke_test(staging_root: Path, timeout: int = 15) -> dict[str, Any]:
    """Launch staged handoff_mcp_server.py and verify stdio JSON-RPC initialize + tools/list."""
    server_script = staging_root / "scripts" / "handoff_mcp_server.py"
    if not server_script.is_file():
        raise SmokeTestError(f"MCP server script missing in staging directory: {server_script}")

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "agy-pdd-updater-smoke", "version": "1.0.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    payload = "".join(json.dumps(r) + "\n" for r in requests)

    try:
        proc = subprocess.Popen(
            [sys.executable, str(server_script)],
            cwd=str(staging_root),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError as exc:
        raise SmokeTestError(f"Failed to start staged MCP server: {exc}") from exc

    try:
        stdout, stderr = proc.communicate(input=payload, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        raise SmokeTestError(f"Staged MCP server smoke test timed out after {timeout}s") from exc

    if proc.returncode != 0:
        detail = (stderr or "").strip()[:500]
        raise SmokeTestError(f"Staged MCP server exited with code {proc.returncode}: {detail}")

    responses: dict[Any, dict[str, Any]] = {}
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SmokeTestError(f"Staged MCP server emitted invalid JSON: {exc}") from exc
        if isinstance(msg, dict) and "id" in msg:
            responses[msg["id"]] = msg

    init_resp = responses.get(1)
    if not init_resp or "result" not in init_resp or not isinstance(init_resp["result"], dict):
        raise SmokeTestError("Staged MCP server did not return a valid initialize result.")
    server_info = init_resp["result"].get("serverInfo")
    if not isinstance(server_info, dict) or not server_info.get("name"):
        raise SmokeTestError("Staged MCP server initialize response missing serverInfo.")

    tools_resp = responses.get(2)
    if not tools_resp or "result" not in tools_resp or not isinstance(tools_resp["result"], dict):
        raise SmokeTestError("Staged MCP server did not return a valid tools/list result.")
    tools = tools_resp["result"].get("tools")
    if not isinstance(tools, list) or len(tools) == 0:
        raise SmokeTestError("Staged MCP server returned an empty tools list.")

    return {"serverInfo": server_info, "toolCount": len(tools)}


# ---------------------------------------------------------------------------
# Install type detection & atomic file replacement
# ---------------------------------------------------------------------------


def detect_install_type(plugin_dir: Path) -> str:
    """Classify installation as symlink, missing, git-dirty, dev-source, git-clone, or copied."""
    if plugin_dir.is_symlink():
        return "symlink"
    default_dir = get_default_plugin_dir()
    if default_dir.is_symlink() and _canonical_path_str(default_dir) == _canonical_path_str(plugin_dir):
        return "symlink"
    if not plugin_dir.exists():
        return "missing"

    has_git = (plugin_dir / ".git").exists()
    is_default = _canonical_path_str(plugin_dir) == _canonical_path_str(default_dir)
    has_dev_markers = (plugin_dir / ".agy-pdd-dev").exists() or (
        (plugin_dir / ".github").is_dir() and (plugin_dir / "benchmarks").is_dir()
    )

    if has_git:
        try:
            res = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(plugin_dir),
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode != 0 or res.stdout.strip():
                return "git-dirty"
        except (OSError, subprocess.SubprocessError):
            return "git-dirty"
        if has_dev_markers and not is_default:
            return "dev-source"
        return "git-clone"

    if has_dev_markers:
        return "dev-source"
    return "copied"


def _iter_runtime_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for rel in RUNTIME_ITEMS:
        item = root / rel
        if not item.exists() or item.is_symlink():
            continue
        if item.is_file():
            files.append(Path(rel))
            continue
        if item.is_dir():
            for dirpath, dirnames, filenames in os.walk(item):
                dirnames[:] = sorted(d for d in dirnames if d not in IGNORE_NAMES)
                for fname in sorted(filenames):
                    if fname in IGNORE_NAMES or fname.endswith(".pyc"):
                        continue
                    full = Path(dirpath) / fname
                    if full.is_symlink() or not full.is_file():
                        continue
                    files.append(full.relative_to(root))
    return files


def atomic_replace_file(src: Path, dst: Path) -> None:
    """Copy src into a temp file in dst.parent and atomically swap via os.replace."""
    data = src.read_bytes()
    mode = stat.S_IMODE(src.stat().st_mode)
    _atomic_write_bytes(dst, data, mode=mode)


def apply_staged_update(staging_root: Path, target_dir: Path) -> int:
    """Atomically replace runtime files in target_dir, always committing plugin.json last."""
    target_dir.mkdir(parents=True, exist_ok=True)
    rel_files = _iter_runtime_files(staging_root)
    ordered = [r for r in rel_files if r.as_posix() != "plugin.json"]
    manifest_rel = Path("plugin.json")
    if (staging_root / manifest_rel).is_file():
        ordered.append(manifest_rel)

    for rel in ordered:
        atomic_replace_file(staging_root / rel, target_dir / rel)
    return len(ordered)


# ---------------------------------------------------------------------------
# Exclusive update lock (PID + token + stale/dead process recovery)
# ---------------------------------------------------------------------------


def _is_pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        return True


class UpdateLock:
    """Cross-platform exclusive lock file using O_CREAT|O_EXCL with PID+token verification."""

    def __init__(self, state_dir: Path, timeout_seconds: float = LOCK_TIMEOUT_SECONDS) -> None:
        self.state_dir = state_dir
        self.lock_path = state_dir / "update.lock"
        self.timeout_seconds = timeout_seconds
        self.token = uuid.uuid4().hex
        self._acquired = False

    def _inspect_stale_lock(self) -> tuple[bool, tuple[int, int, bytes] | None]:
        now = time.time()
        try:
            fd = os.open(str(self.lock_path), os.O_RDONLY)
        except FileNotFoundError:
            return True, None
        except OSError:
            return False, None

        try:
            with os.fdopen(fd, "rb") as handle:
                st = os.fstat(handle.fileno())
                raw_bytes = handle.read()
        except OSError:
            return False, None

        identity = (st.st_dev, st.st_ino, raw_bytes)
        try:
            raw = raw_bytes.decode("utf-8")
            data = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return (now - st.st_mtime) >= 5.0, identity

        if not isinstance(data, dict):
            return (now - st.st_mtime) >= 5.0, identity

        ts = data.get("timestamp")
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            if (now - float(ts)) >= self.timeout_seconds:
                return True, identity
        elif (now - st.st_mtime) >= self.timeout_seconds:
            return True, identity

        pid = data.get("pid")
        if not _is_pid_alive(pid):
            return True, identity
        return False, identity

    def _is_lock_stale(self) -> bool:
        is_stale, _ = self._inspect_stale_lock()
        return is_stale

    def _reclaim_stale_lock(self, expected_identity: tuple[int, int, bytes] | None) -> bool:
        if expected_identity is None:
            return True
        reclaim_path = self.state_dir / "update.lock.reclaim"
        try:
            rfd = os.open(str(reclaim_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                if (time.time() - reclaim_path.stat().st_mtime) >= 5.0:
                    reclaim_path.unlink()
            except OSError:
                pass
            return False
        except OSError:
            return False

        try:
            try:
                os.close(rfd)
            except OSError:
                pass
            is_stale, current_identity = self._inspect_stale_lock()
            if not is_stale:
                return False
            if current_identity is None:
                return True
            if current_identity != expected_identity:
                return False
            try:
                self.lock_path.unlink()
            except FileNotFoundError:
                pass
            return True
        finally:
            try:
                reclaim_path.unlink()
            except OSError:
                pass

    def acquire(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        for _attempt in range(3):
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                is_stale, identity = self._inspect_stale_lock()
                if is_stale:
                    if identity is None or self._reclaim_stale_lock(identity):
                        continue
                raise LockError(f"Another update process holds the lock: {self.lock_path}")

            payload = json.dumps(
                {
                    "pid": os.getpid(),
                    "token": self.token,
                    "timestamp": time.time(),
                }
            ).encode("utf-8")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
            except Exception:
                try:
                    self.lock_path.unlink()
                except OSError:
                    pass
                raise
            self._acquired = True
            return

        raise LockError(f"Could not acquire update lock after stale recovery retries: {self.lock_path}")

    def release(self) -> None:
        if not self._acquired:
            return
        self._acquired = False
        try:
            data = json.loads(self.lock_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("token") == self.token:
                self.lock_path.unlink()
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            pass

    def __enter__(self) -> "UpdateLock":
        self.acquire()
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()


# ---------------------------------------------------------------------------
# High-level check & update workflows
# ---------------------------------------------------------------------------


def _record_notification(
    state: dict[str, Any],
    kind: str,
    version: str,
    release_url: str,
    message: str,
    previous_version: str = "",
) -> None:
    deduped = kind in ("update_available", "auto_blocked")
    if deduped and state.get("lastNotifiedVersion") == version:
        return
    state["pendingNotification"] = {
        "type": kind,
        "version": version,
        "previousVersion": previous_version,
        "releaseUrl": release_url,
        "message": message,
        "createdAt": _utc_now_iso(),
    }
    if deduped:
        state["lastNotifiedVersion"] = version


def is_check_due(state: dict[str, Any], config: dict[str, Any], now: float | None = None) -> bool:
    if config.get("autoUpdate") == "off":
        return False
    current_ts = time.time() if now is None else now
    interval_seconds = float(config.get("intervalSeconds", DEFAULT_INTERVAL_HOURS * 3600.0))
    debounce_seconds = float(config.get("debounceSeconds", min(interval_seconds, ATTEMPT_DEBOUNCE_MAX_SECONDS)))

    last_attempt = _parse_iso_timestamp(state.get("lastCheckAttemptAt"))
    if last_attempt is not None and (current_ts - last_attempt) < debounce_seconds:
        return False

    last_check = _parse_iso_timestamp(state.get("lastCheckAt"))
    if last_check is not None and (current_ts - last_check) < interval_seconds:
        return False

    return True


def check_for_update(
    plugin_dir: Path | None = None,
    repo_override: str | None = None,
    cache_dir: Path | str | None = None,
    force: bool = False,
    record_notice: bool = True,
) -> dict[str, Any]:
    config = load_effective_config(plugin_dir=plugin_dir, repo_override=repo_override, cache_dir=cache_dir)
    target_dir = Path(config["pluginDir"])
    state_dir = Path(config["stateDir"])
    state = load_state(state_dir)
    current_version = read_plugin_version(target_dir)
    install_type = detect_install_type(target_dir)
    now_iso = _utc_now_iso()

    state["lastCheckAttemptAt"] = now_iso
    state["lastInstallType"] = install_type

    try:
        release = fetch_latest_release(
            config["owner"],
            config["repoName"],
            github_token=config["githubToken"],
        )
    except UpdateError as exc:
        state["lastError"] = str(exc)
        save_state(state_dir, state)
        raise

    if release is None:
        state["lastCheckAt"] = now_iso
        state["lastError"] = None
        save_state(state_dir, state)
        return {
            "status": "no_release",
            "currentVersion": current_version,
            "latestVersion": None,
            "installType": install_type,
            "updateAvailable": False,
        }

    commit_sha = resolve_tag_commit(
        config["owner"],
        config["repoName"],
        release["tag_name"],
        fallback_commitish=release.get("target_commitish", ""),
        github_token=config["githubToken"],
    )

    try:
        # Tag hijack protection is unconditional — --force NEVER bypasses it.
        verify_and_record_tag_commit(state, release["tag_name"], commit_sha)
    except SecurityError as exc:
        state["lastError"] = str(exc)
        save_state(state_dir, state)
        raise

    latest_version = release["version"]
    release_url = release.get("html_url") or f"{config['repo']}/releases/tag/{release['tag_name']}"
    update_available = is_newer_version(latest_version, current_version)
    skipped = state.get("skippedVersion") == latest_version and not force

    state["lastCheckAt"] = now_iso
    state["lastError"] = None
    state["latestVersion"] = latest_version
    state["latestTag"] = release["tag_name"]
    state["latestReleaseUrl"] = release_url
    state["latestPublishedAt"] = release.get("published_at") or None
    state["latestCommit"] = commit_sha or state.get("knownTagCommits", {}).get(release["tag_name"])

    if update_available and not skipped and record_notice:
        _record_notification(
            state,
            kind="update_available",
            version=latest_version,
            previous_version=current_version,
            release_url=release_url,
            message=(
                f"AGY PDD new version v{latest_version} is available (current v{current_version}). "
                f"Release: {release_url}"
            ),
        )
    save_state(state_dir, state)

    status = "skipped" if (update_available and skipped) else ("update_available" if update_available else "up_to_date")
    return {
        "status": status,
        "currentVersion": current_version,
        "latestVersion": latest_version,
        "latestTag": release["tag_name"],
        "releaseUrl": release_url,
        "publishedAt": release.get("published_at", ""),
        "commit": state["latestCommit"],
        "installType": install_type,
        "updateAvailable": update_available,
        "skipped": skipped,
        "release": release,
    }


def perform_update(
    plugin_dir: Path | None = None,
    repo_override: str | None = None,
    cache_dir: Path | str | None = None,
    force: bool = False,
    background: bool = False,
    run_smoke_test: bool = True,
) -> dict[str, Any]:
    config = load_effective_config(plugin_dir=plugin_dir, repo_override=repo_override, cache_dir=cache_dir)
    target_dir = Path(config["pluginDir"])
    state_dir = Path(config["stateDir"])
    state_dir.mkdir(parents=True, exist_ok=True)

    with UpdateLock(state_dir):
        state = load_state(state_dir)
        current_version = read_plugin_version(target_dir)
        install_type = detect_install_type(target_dir)
        now_iso = _utc_now_iso()

        state["lastCheckAttemptAt"] = now_iso
        state["lastInstallType"] = install_type

        if background and config["autoUpdate"] == "off":
            return {"status": "disabled", "currentVersion": current_version, "installType": install_type}

        try:
            release = fetch_latest_release(
                config["owner"],
                config["repoName"],
                github_token=config["githubToken"],
            )
            if release is None:
                state["lastCheckAt"] = now_iso
                state["lastError"] = None
                save_state(state_dir, state)
                return {
                    "status": "no_release",
                    "currentVersion": current_version,
                    "latestVersion": None,
                    "installType": install_type,
                }

            commit_sha = resolve_tag_commit(
                config["owner"],
                config["repoName"],
                release["tag_name"],
                fallback_commitish=release.get("target_commitish", ""),
                github_token=config["githubToken"],
            )
            if not commit_sha and release["tag_name"] in (state.get("knownTagCommits") or {}):
                raise TagHijackError(
                    f"Cannot verify pinned tag {release['tag_name']}: failed to resolve remote commit SHA."
                )
            # Tag hijack protection is unconditional — --force NEVER bypasses it.
            verify_and_record_tag_commit(state, release["tag_name"], commit_sha)

            latest_version = release["version"]
            release_url = release.get("html_url") or f"{config['repo']}/releases/tag/{release['tag_name']}"
            state["lastCheckAt"] = now_iso
            state["latestVersion"] = latest_version
            state["latestTag"] = release["tag_name"]
            state["latestReleaseUrl"] = release_url
            state["latestPublishedAt"] = release.get("published_at") or None
            state["latestCommit"] = commit_sha or state.get("knownTagCommits", {}).get(release["tag_name"])
            state["lastError"] = None

            newer = is_newer_version(latest_version, current_version)
            if not newer and not force:
                save_state(state_dir, state)
                return {
                    "status": "up_to_date",
                    "currentVersion": current_version,
                    "latestVersion": latest_version,
                    "releaseUrl": release_url,
                    "installType": install_type,
                }

            if newer and state.get("skippedVersion") == latest_version and not force:
                save_state(state_dir, state)
                return {
                    "status": "skipped",
                    "currentVersion": current_version,
                    "latestVersion": latest_version,
                    "releaseUrl": release_url,
                    "installType": install_type,
                }

            if install_type in PROTECTED_INSTALL_TYPES:
                _record_notification(
                    state,
                    kind="auto_blocked" if background else "update_available",
                    version=latest_version,
                    previous_version=current_version,
                    release_url=release_url,
                    message=(
                        f"AGY PDD v{latest_version} is available (current v{current_version}), "
                        f"but automatic update skipped protected install type '{install_type}'. "
                        f"Release: {release_url}"
                    ),
                )
                save_state(state_dir, state)
                return {
                    "status": "blocked_install_type",
                    "currentVersion": current_version,
                    "latestVersion": latest_version,
                    "releaseUrl": release_url,
                    "installType": install_type,
                    "message": f"Refusing to overwrite protected install type '{install_type}'.",
                }

            assets = select_release_assets(release, config["owner"], config["repoName"])
            checksum_asset = assets["checksumAsset"]
            if config["requireChecksums"] and checksum_asset is None:
                raise ChecksumError(
                    f"Release {release['tag_name']} is missing SHA256SUMS.txt (required by AGY_PDD_REQUIRE_CHECKSUMS)."
                )

            staging_dir = Path(tempfile.mkdtemp(prefix="staging-", dir=str(state_dir)))
            try:
                parsed_checksums: dict[str, Any] | None = None
                if checksum_asset is not None:
                    try:
                        cs_bytes, _ = http_get_bytes(
                            checksum_asset["browser_download_url"],
                            max_bytes=MAX_CHECKSUM_BYTES,
                            github_token=config["githubToken"],
                        )
                    except UpdateError as exc:
                        if checksum_asset.get("speculative") and _is_not_found_error(exc):
                            if config["requireChecksums"]:
                                raise ChecksumError(
                                    f"Release {release['tag_name']} is missing SHA256SUMS.txt "
                                    "(required by AGY_PDD_REQUIRE_CHECKSUMS)."
                                ) from exc
                            cs_bytes = b""
                        else:
                            raise
                    if cs_bytes:
                        try:
                            cs_text = cs_bytes.decode("utf-8")
                        except UnicodeDecodeError as exc:
                            raise ChecksumError(f"SHA256SUMS.txt is not valid UTF-8: {exc}") from exc
                        parsed_checksums = parse_sha256sums(cs_text)
                        verify_checksum_metadata(
                            parsed_checksums,
                            expected_tag=release["tag_name"],
                            expected_commit=state.get("latestCommit") or "",
                        )

                try:
                    archive_bytes, _ = http_get_bytes(
                        assets["archiveUrl"],
                        max_bytes=MAX_ARCHIVE_BYTES,
                        headers={"Accept": "application/octet-stream"} if assets["isAsset"] else None,
                        github_token=config["githubToken"],
                        timeout=60,
                    )
                except UpdateError as exc:
                    fallback_archive_url = str(assets.get("fallbackArchiveUrl") or "").strip()
                    if assets.get("speculativeAsset") and fallback_archive_url and _is_not_found_error(exc):
                        validate_trusted_url(fallback_archive_url)
                        archive_bytes, _ = http_get_bytes(
                            fallback_archive_url,
                            max_bytes=MAX_ARCHIVE_BYTES,
                            github_token=config["githubToken"],
                            timeout=60,
                        )
                    else:
                        raise
                safe_archive_name = _validate_archive_filename(assets["archiveName"])
                archive_path = staging_dir / safe_archive_name
                try:
                    archive_path.resolve().relative_to(staging_dir.resolve())
                except ValueError as exc:
                    raise SecurityError(f"Archive path escapes staging directory: {safe_archive_name!r}") from exc
                archive_path.write_bytes(archive_bytes)

                archive_verified = False
                if parsed_checksums is not None:
                    archive_verified = verify_archive_checksum(archive_path, assets["archiveName"], parsed_checksums)

                extract_dir = staging_dir / "extracted"
                staging_root = safe_extract_archive(archive_path, extract_dir, kind=assets["archiveKind"])

                extracted_verified = 0
                if parsed_checksums is not None:
                    extracted_verified = verify_extracted_checksums(
                        staging_root,
                        parsed_checksums,
                        archive_name=assets["archiveName"] if archive_verified else "",
                    )

                validate_staged_plugin(staging_root, expected_version=latest_version)

                smoke_info: dict[str, Any] | None = None
                if run_smoke_test:
                    smoke_info = run_mcp_smoke_test(staging_root)

                current_install_type = detect_install_type(target_dir)
                if current_install_type in PROTECTED_INSTALL_TYPES:
                    raise UpdateError(f"Install type changed to protected '{current_install_type}' during staging.")

                replaced_count = apply_staged_update(staging_root, target_dir)
            finally:
                shutil.rmtree(staging_dir, ignore_errors=True)

            state["lastUpdatedAt"] = _utc_now_iso()
            state["lastUpdatedFrom"] = current_version
            state["lastUpdatedTo"] = latest_version
            state["skippedVersion"] = None
            state["lastNotifiedVersion"] = None
            state["lastError"] = None
            if background:
                _record_notification(
                    state,
                    kind="updated",
                    version=latest_version,
                    previous_version=current_version,
                    release_url=release_url,
                    message=(
                        f"AGY PDD was automatically updated from v{current_version} to v{latest_version}. "
                        f"Release: {release_url}"
                    ),
                )
            else:
                state["pendingNotification"] = None
            save_state(state_dir, state)

            return {
                "status": "updated",
                "previousVersion": current_version,
                "currentVersion": latest_version,
                "latestVersion": latest_version,
                "releaseUrl": release_url,
                "installType": install_type,
                "archiveName": assets["archiveName"],
                "archiveVerified": archive_verified,
                "checksumFilesVerified": extracted_verified,
                "filesReplaced": replaced_count,
                "smokeTest": smoke_info,
            }
        except Exception as exc:
            state["lastError"] = str(exc)
            save_state(state_dir, state)
            raise


def set_skip_version(
    version: str | None,
    plugin_dir: Path | None = None,
    cache_dir: Path | str | None = None,
) -> dict[str, Any]:
    state_dir = resolve_state_dir(plugin_dir, cache_dir)
    state = load_state(state_dir)
    if version is None or str(version).strip().lower() in ("", "none", "clear"):
        state["skippedVersion"] = None
    else:
        normalized = normalize_semver(version)
        state["skippedVersion"] = normalized
        pending = state.get("pendingNotification")
        if isinstance(pending, dict) and pending.get("version") == normalized:
            state["pendingNotification"] = None
    save_state(state_dir, state)
    return {"status": "ok", "skippedVersion": state["skippedVersion"]}


def run_background(
    plugin_dir: Path | None = None,
    repo_override: str | None = None,
    cache_dir: Path | str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    config = load_effective_config(plugin_dir=plugin_dir, repo_override=repo_override, cache_dir=cache_dir)
    mode = config["autoUpdate"]
    if mode == "off":
        return {"status": "disabled"}
    if mode == "notify":
        return check_for_update(
            plugin_dir=plugin_dir,
            repo_override=repo_override,
            cache_dir=cache_dir,
            force=force,
            record_notice=True,
        )
    return perform_update(
        plugin_dir=plugin_dir,
        repo_override=repo_override,
        cache_dir=cache_dir,
        force=force,
        background=True,
    )


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="GitHub Release auto-updater for agy-pdd")
    parser.add_argument("--check", action="store_true", help="Check for available updates without installing")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force check/reinstall (never bypasses tag-hijack or security checks)",
    )
    parser.add_argument(
        "--background",
        action="store_true",
        help="Run in detached background mode respecting autoUpdate setting",
    )
    parser.add_argument("--json", action="store_true", help="Output result as JSON")
    parser.add_argument("--plugin-dir", default="", help="Target plugin directory override")
    parser.add_argument("--repo", default="", help="GitHub repository URL or owner/repo override")
    parser.add_argument("--skip-version", default="", help="Skip notifications/auto-updates for a SemVer version")
    parser.add_argument("--clear-skip", action="store_true", help="Clear any skipped version")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    plugin_dir = Path(args.plugin_dir).expanduser() if args.plugin_dir else None
    repo_override = args.repo or None

    try:
        if args.clear_skip:
            result = set_skip_version(None, plugin_dir=plugin_dir)
        elif args.skip_version:
            result = set_skip_version(args.skip_version, plugin_dir=plugin_dir)
        elif args.background:
            result = run_background(plugin_dir=plugin_dir, repo_override=repo_override, force=args.force)
        elif args.check:
            result = check_for_update(
                plugin_dir=plugin_dir,
                repo_override=repo_override,
                force=args.force,
                record_notice=False,
            )
        else:
            result = perform_update(
                plugin_dir=plugin_dir,
                repo_override=repo_override,
                force=args.force,
                background=False,
            )
    except UpdateError as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"Update error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        # Strip full raw release payload unless useful, keep JSON concise and serializable
        out = {k: v for k, v in result.items() if k != "release"}
        print(json.dumps(out, ensure_ascii=False))
    else:
        status = result.get("status")
        if status == "updated":
            print(
                f"Updated {PLUGIN_NAME} from v{result.get('previousVersion')} "
                f"to v{result.get('currentVersion')} ({result.get('filesReplaced')} files replaced)."
            )
        elif status == "update_available":
            print(
                f"Update available: v{result.get('currentVersion')} -> v{result.get('latestVersion')} "
                f"({result.get('releaseUrl')})"
            )
        elif status == "up_to_date":
            print(f"{PLUGIN_NAME} is up to date (v{result.get('currentVersion')}).")
        elif status == "skipped":
            print(f"Update v{result.get('latestVersion')} is skipped.")
        elif status == "blocked_install_type":
            print(
                f"Update v{result.get('latestVersion')} available, but install type "
                f"'{result.get('installType')}' is protected from automatic overwrite."
            )
        elif status == "disabled":
            print("Auto-update is disabled (mode: off).")
        elif status == "no_release":
            print("No published GitHub release found.")
        elif status == "ok":
            skipped = result.get("skippedVersion")
            print(f"Skipped version set to: {skipped or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
