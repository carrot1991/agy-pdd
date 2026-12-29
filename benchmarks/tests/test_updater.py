"""Offline unit tests for the agy-pdd GitHub Release auto-updater subsystem."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.request
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import install as install_mod
import release as release_mod
import session_start_update_hook as hook_mod
import updater


COMMIT_A = "a" * 40
COMMIT_B = "b" * 40


def _make_fake_response(data: bytes, url: str, status: int = 200, headers: dict[str, str] | None = None):
    resp = mock.MagicMock()
    buf = io.BytesIO(data)
    resp.read.side_effect = buf.read
    resp.geturl.return_value = url
    resp.status = status
    hdrs = {"Content-Length": str(len(data))}
    if headers:
        hdrs.update(headers)
    resp.headers = hdrs
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


def _build_minimal_plugin_tree(root: Path, version: str = "2.2.3", include_real_mcp: bool = False) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": "agy-pdd",
        "version": version,
        "description": "test plugin",
    }
    (root / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "hooks.json").write_text("{}", encoding="utf-8")
    (root / "mcp_config.json").write_text('{"mcpServers": {}}', encoding="utf-8")
    (root / "scripts" / "handoff_stop_guard.py").write_text("print('{}')\n", encoding="utf-8")
    (root / "scripts" / "install.py").write_text("# stub\n", encoding="utf-8")
    if include_real_mcp:
        shutil.copy2(REPO_ROOT / "scripts" / "handoff_mcp_server.py", root / "scripts" / "handoff_mcp_server.py")
    else:
        (root / "scripts" / "handoff_mcp_server.py").write_text("# stub\n", encoding="utf-8")


def _make_tar_gz(src_root: Path, archive_path: Path, prefix: str = "agy-pdd-v2.3.0") -> None:
    with tarfile.open(archive_path, "w:gz") as tf:
        for dirpath, _, filenames in os.walk(src_root):
            for fname in sorted(filenames):
                full = Path(dirpath) / fname
                rel = full.relative_to(src_root).as_posix()
                tf.add(full, arcname=f"{prefix}/{rel}")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TestSemVer(unittest.TestCase):
    def test_parse_and_normalize(self) -> None:
        self.assertEqual(updater.normalize_semver("v2.2.3"), "2.2.3")
        self.assertEqual(updater.normalize_semver("2.2.3+build.1"), "2.2.3")
        self.assertEqual(updater.normalize_semver("v1.0.0-alpha.1"), "1.0.0-alpha.1")
        for bad in ("", "v2.2", "02.2.3", "abc", "1.2.3-"):
            self.assertFalse(updater.is_valid_semver(bad), f"Expected invalid: {bad!r}")

    def test_compare_semver_precedence(self) -> None:
        self.assertEqual(updater.compare_semver("1.0.0", "1.0.0"), 0)
        self.assertEqual(updater.compare_semver("v1.0.0+exp.1", "1.0.0+exp.2"), 0)
        self.assertTrue(updater.is_newer_version("v2.2.4", "2.2.3"))
        self.assertFalse(updater.is_newer_version("2.2.3", "2.2.3"))
        self.assertTrue(updater.is_newer_version("1.0.0", "1.0.0-rc.1"))
        self.assertTrue(updater.is_newer_version("1.0.0-alpha.10", "1.0.0-alpha.2"))
        self.assertTrue(updater.is_newer_version("1.0.0-alpha.beta", "1.0.0-alpha.1"))


class TestRepoConfigAndIsolation(unittest.TestCase):
    def test_parse_github_repo(self) -> None:
        self.assertEqual(updater.parse_github_repo("carrot1991/agy-pdd"), ("carrot1991", "agy-pdd"))
        self.assertEqual(
            updater.parse_github_repo("https://github.com/carrot1991/agy-pdd.git"),
            ("carrot1991", "agy-pdd"),
        )
        self.assertEqual(
            updater.parse_github_repo("git@github.com:carrot1991/agy-pdd.git"),
            ("carrot1991", "agy-pdd"),
        )
        with self.assertRaises(updater.SecurityError):
            updater.parse_github_repo("http://github.com/carrot1991/agy-pdd")
        with self.assertRaises(updater.SecurityError):
            updater.parse_github_repo("https://evil.example/carrot1991/agy-pdd")
        with self.assertRaises(updater.UpdateError):
            updater.parse_github_repo("../bad")

    def test_multi_instance_isolation_and_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            default_dir = updater.get_default_plugin_dir()
            custom_dir = Path(tmp) / "custom-plugin"

            self.assertEqual(updater.resolve_state_dir(default_dir, cache_dir), cache_dir)
            custom_state = updater.resolve_state_dir(custom_dir, cache_dir)
            expected_key = updater.compute_install_key(custom_dir)
            self.assertEqual(len(expected_key), 16)
            self.assertEqual(custom_state, cache_dir / "installs" / expected_key)

            env = {
                "AGY_PDD_AUTO_UPDATE": "auto",
                "AGY_PDD_UPDATE_INTERVAL_HOURS": "2.5",
                "AGY_PDD_REPO": "octocat/demo-plugin",
                "AGY_PDD_CACHE_DIR": str(cache_dir),
                "AGY_PDD_REQUIRE_CHECKSUMS": "1",
                "GITHUB_TOKEN": "ghp_test_token_123",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                cfg = updater.load_effective_config(plugin_dir=custom_dir)

            self.assertEqual(cfg["autoUpdate"], "auto")
            self.assertEqual(cfg["intervalHours"], 2.5)
            self.assertEqual(cfg["debounceSeconds"], 300.0)
            self.assertEqual(cfg["repo"], "https://github.com/octocat/demo-plugin")
            self.assertTrue(cfg["requireChecksums"])
            self.assertEqual(cfg["githubToken"], "ghp_test_token_123")
            self.assertEqual(Path(cfg["cacheDir"]), cache_dir)

    def test_non_finite_interval_rejected_and_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            plugin_dir = Path(tmp) / "plugin"
            state_dir = updater.resolve_state_dir(plugin_dir, cache_dir)
            for bad_value in (float("nan"), float("inf"), float("-inf")):
                with self.assertRaises(updater.UpdateError):
                    updater.save_stored_config(state_dir, {"intervalHours": bad_value})

            state_dir.mkdir(parents=True, exist_ok=True)
            (state_dir / "config.json").write_text('{"intervalHours": NaN}', encoding="utf-8")
            self.assertEqual(updater.load_stored_config(state_dir)["intervalHours"], updater.DEFAULT_INTERVAL_HOURS)

            (state_dir / "config.json").write_text('{"intervalHours": Infinity}', encoding="utf-8")
            with mock.patch.dict(os.environ, {"AGY_PDD_UPDATE_INTERVAL_HOURS": "inf"}, clear=False):
                cfg = updater.load_effective_config(plugin_dir=plugin_dir, cache_dir=cache_dir)
            self.assertEqual(cfg["intervalHours"], updater.DEFAULT_INTERVAL_HOURS)

    def test_shared_constants_and_helpers_centralized(self) -> None:
        self.assertIs(install_mod.RUNTIME_ITEMS, updater.RUNTIME_ITEMS)
        self.assertIs(release_mod.RUNTIME_ITEMS, updater.RUNTIME_ITEMS)
        self.assertIs(release_mod._sha256_file, updater._sha256_file)


class TestTrustedHttpAndRedirects(unittest.TestCase):
    def test_validate_trusted_url(self) -> None:
        for ok in (
            "https://github.com/a/b",
            "https://api.github.com/repos/a/b/releases/latest",
            "https://objects.githubusercontent.com/pkg.tar.gz",
            "https://release-assets.githubusercontent.com/pkg.tar.gz",
            "https://codeload.github.com/a/b/tar.gz/refs/tags/v1.0.0",
        ):
            updater.validate_trusted_url(ok)

        for bad in (
            "http://github.com/a/b",
            "https://evil.com/a/b",
            "https://user:pass@github.com/a/b",
            "file:///etc/passwd",
        ):
            with self.assertRaises(updater.SecurityError, msg=f"Should reject {bad}"):
                updater.validate_trusted_url(bad)

    def test_redirect_handler_strips_authorization_and_stale_headers(self) -> None:
        handler = updater._TrustedRedirectHandler()
        req = urllib.request.Request(
            "https://api.github.com/repos/carrot1991/agy-pdd/tarball/v2.3.0",
            headers={
                "Authorization": "Bearer secret-token",
                "Accept": "application/octet-stream",
                "Content-Length": "42",
                "Content-Type": "application/json",
                "Transfer-Encoding": "chunked",
            },
        )
        req.add_unredirected_header("Host", "api.github.com")
        redirected = handler.redirect_request(
            req,
            None,
            302,
            "Found",
            {},
            "https://objects.githubusercontent.com/archive.tar.gz",
        )
        self.assertFalse(redirected.has_header("Host"))
        self.assertFalse(redirected.has_header("Content-length"))
        self.assertFalse(redirected.has_header("Content-type"))
        self.assertFalse(redirected.has_header("Transfer-encoding"))
        header_keys = {k.lower() for k, _ in redirected.header_items()}
        unredir_keys = {k.lower() for k in redirected.unredirected_hdrs}
        self.assertNotIn("authorization", header_keys)
        self.assertNotIn("authorization", unredir_keys)
        self.assertNotIn("host", header_keys)

        with self.assertRaises(updater.SecurityError):
            handler.redirect_request(req, None, 302, "Found", {}, "https://attacker.example/evil.tar.gz")

    def test_redirect_hop_limit(self) -> None:
        handler = updater._TrustedRedirectHandler(max_redirects=2)
        req = urllib.request.Request("https://api.github.com/a")
        handler.redirect_request(req, None, 302, "Found", {}, "https://api.github.com/b")
        handler.redirect_request(req, None, 302, "Found", {}, "https://api.github.com/c")
        with self.assertRaises(updater.SecurityError):
            handler.redirect_request(req, None, 302, "Found", {}, "https://api.github.com/d")

    def test_http_get_bytes_enforces_size_limit(self) -> None:
        fake_opener = mock.MagicMock()
        fake_opener.open.return_value = _make_fake_response(
            b"x" * 1024,
            "https://api.github.com/repos/a/b/releases/latest",
        )
        with mock.patch.object(updater, "_build_http_opener", return_value=fake_opener):
            with self.assertRaises(updater.SecurityError):
                updater.http_get_bytes("https://api.github.com/repos/a/b/releases/latest", max_bytes=100)


class TestReleaseApiAndTagHijack(unittest.TestCase):
    def test_parse_release_ignores_draft_and_prerelease(self) -> None:
        self.assertIsNone(updater.parse_release_payload({"draft": True, "tag_name": "v2.3.0"}))
        self.assertIsNone(updater.parse_release_payload({"prerelease": True, "tag_name": "v2.3.0-beta.1"}))

        parsed = updater.parse_release_payload(
            {
                "draft": False,
                "prerelease": False,
                "tag_name": "v2.3.0",
                "html_url": "https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.0",
                "published_at": "2026-12-29T00:00:00Z",
                "target_commitish": "main",
                "assets": [
                    {
                        "name": "agy-pdd-v2.3.0.tar.gz",
                        "browser_download_url": "https://github.com/carrot1991/agy-pdd/releases/download/v2.3.0/agy-pdd-v2.3.0.tar.gz",
                        "size": 1234,
                    },
                    {
                        "name": "SHA256SUMS.txt",
                        "browser_download_url": "https://github.com/carrot1991/agy-pdd/releases/download/v2.3.0/SHA256SUMS.txt",
                        "size": 256,
                    },
                ],
            }
        )
        assert parsed is not None
        self.assertEqual(parsed["version"], "2.3.0")
        selected = updater.select_release_assets(parsed, "carrot1991", "agy-pdd")
        self.assertTrue(selected["isAsset"])
        self.assertEqual(selected["archiveName"], "agy-pdd-v2.3.0.tar.gz")
        self.assertIsNotNone(selected["checksumAsset"])

    def test_select_release_assets_fallback_tarball(self) -> None:
        rel = {"tag_name": "v2.1.0", "version": "2.1.0", "assets": []}
        selected = updater.select_release_assets(rel, "carrot1991", "agy-pdd")
        self.assertFalse(selected["isAsset"])
        self.assertEqual(selected["archiveUrl"], "https://api.github.com/repos/carrot1991/agy-pdd/tarball/v2.1.0")
        self.assertIsNone(selected["checksumAsset"])

    def test_select_release_assets_rejects_path_traversal_names(self) -> None:
        rel = {
            "tag_name": "v2.3.0",
            "version": "2.3.0",
            "assets": [
                {
                    "name": "agy-pdd-../../evil.tar.gz",
                    "browser_download_url": "https://github.com/carrot1991/agy-pdd/releases/download/v2.3.0/evil.tar.gz",
                },
                {
                    "name": "agy-pdd-sub/evil.zip",
                    "browser_download_url": "https://github.com/carrot1991/agy-pdd/releases/download/v2.3.0/sub.zip",
                },
            ],
        }
        selected = updater.select_release_assets(rel, "carrot1991", "agy-pdd")
        self.assertFalse(selected["isAsset"])
        self.assertEqual(selected["archiveName"], "agy-pdd-v2.3.0.tar.gz")
        for bad in ("agy-pdd-../../evil.tar.gz", "agy-pdd-sub/evil.tar.gz", "a\\b.tar.gz", ".."):
            with self.assertRaises(updater.SecurityError):
                updater._validate_archive_filename(bad)

    def test_resolve_annotated_tag_commit_propagates_security_error(self) -> None:
        tag_obj_sha = "1" * 40
        def fake_get(url: str, **_kwargs):
            if url.endswith("/git/ref/tags/v2.3.0"):
                return {
                    "object": {
                        "type": "tag",
                        "sha": tag_obj_sha,
                        "url": "https://evil.example/git/tags/fake",
                    }
                }
            raise updater.SecurityError(f"Blocked untrusted host: {url}")

        with mock.patch.object(updater, "http_get_json", side_effect=fake_get):
            with self.assertRaises(updater.SecurityError):
                updater.resolve_tag_commit("carrot1991", "agy-pdd", "v2.3.0")

    def test_perform_update_fails_closed_when_pinned_tag_unresolvable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = Path(tmp) / "plugin"
            cache_dir = Path(tmp) / "cache"
            _build_minimal_plugin_tree(plugin_dir, version="2.2.3")
            state_dir = updater.resolve_state_dir(plugin_dir, cache_dir)
            state = updater.load_state(state_dir)
            state["knownTagCommits"]["v2.3.0"] = COMMIT_A
            updater.save_state(state_dir, state)

            rel = {
                "tag_name": "v2.3.0",
                "version": "2.3.0",
                "html_url": "https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.0",
                "published_at": "2026-12-29T00:00:00Z",
                "target_commitish": "main",
                "assets": [],
            }
            with (
                mock.patch.object(updater, "fetch_latest_release", return_value=rel),
                mock.patch.object(updater, "resolve_tag_commit", return_value=""),
            ):
                with self.assertRaises(updater.TagHijackError):
                    updater.perform_update(plugin_dir=plugin_dir, cache_dir=cache_dir, run_smoke_test=False)

    def test_resolve_annotated_tag_commit(self) -> None:
        tag_obj_sha = "1" * 40
        responses = {
            "https://api.github.com/repos/carrot1991/agy-pdd/git/ref/tags/v2.3.0": {
                "object": {
                    "type": "tag",
                    "sha": tag_obj_sha,
                    "url": f"https://api.github.com/repos/carrot1991/agy-pdd/git/tags/{tag_obj_sha}",
                }
            },
            f"https://api.github.com/repos/carrot1991/agy-pdd/git/tags/{tag_obj_sha}": {
                "object": {"type": "commit", "sha": COMMIT_A}
            },
        }
        with mock.patch.object(updater, "http_get_json", side_effect=lambda url, **_: responses[url]):
            self.assertEqual(updater.resolve_tag_commit("carrot1991", "agy-pdd", "v2.3.0"), COMMIT_A)

    def test_fetch_latest_release_rate_limit_falls_back_to_web_redirect(self) -> None:
        with (
            mock.patch.object(
                updater,
                "http_get_json",
                side_effect=updater.UpdateError("GitHub HTTP 403 for https://api.github.com/repos/carrot1991/agy-pdd/releases/latest: rate limit exceeded"),
            ),
            mock.patch.object(
                updater,
                "_resolve_trusted_redirect_url",
                return_value="https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.1",
            ),
        ):
            rel = updater.fetch_latest_release("carrot1991", "agy-pdd")
        self.assertIsNotNone(rel)
        assert rel is not None
        self.assertEqual(rel["tag_name"], "v2.3.1")
        self.assertEqual(rel["version"], "2.3.1")
        self.assertEqual(rel["fallbackSource"], "web-redirect")
        asset_names = [a["name"] for a in rel["assets"]]
        self.assertIn("agy-pdd-v2.3.1.tar.gz", asset_names)
        self.assertIn("SHA256SUMS.txt", asset_names)

    def test_resolve_tag_commit_falls_back_to_git_ls_remote_peeled_sha(self) -> None:
        fake_res = subprocess.CompletedProcess(
            args=["git", "ls-remote"],
            returncode=0,
            stdout=f"{'1' * 40}\trefs/tags/v2.3.1\n{COMMIT_A}\trefs/tags/v2.3.1^{{}}\n",
            stderr="",
        )
        with (
            mock.patch.object(
                updater,
                "http_get_json",
                side_effect=updater.UpdateError("GitHub HTTP 403 for api: rate limit exceeded"),
            ),
            mock.patch("shutil.which", return_value="/usr/bin/git"),
            mock.patch("subprocess.run", return_value=fake_res),
        ):
            self.assertEqual(updater.resolve_tag_commit("carrot1991", "agy-pdd", "v2.3.1"), COMMIT_A)

    def test_speculative_web_fallback_handles_missing_assets_and_enforces_require_checksums(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            plugin_dir = tmp_path / "plugin"
            cache_dir = tmp_path / "cache"
            _build_minimal_plugin_tree(plugin_dir, version="2.3.0")

            src_v231 = tmp_path / "src_v231"
            _build_minimal_plugin_tree(src_v231, version="2.3.1")
            tar_path = tmp_path / "agy-pdd-v2.3.1.tar.gz"
            _make_tar_gz(src_v231, tar_path, prefix="agy-pdd-v2.3.1")
            tar_bytes = tar_path.read_bytes()

            rel = {
                "tag_name": "v2.3.1",
                "version": "2.3.1",
                "html_url": "https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.1",
                "published_at": "",
                "target_commitish": "",
                "fallbackSource": "web-redirect",
                "assets": [
                    {
                        "name": "agy-pdd-v2.3.1.tar.gz",
                        "browser_download_url": "https://github.com/carrot1991/agy-pdd/releases/download/v2.3.1/agy-pdd-v2.3.1.tar.gz",
                        "size": 0,
                        "speculative": True,
                    },
                    {
                        "name": "SHA256SUMS.txt",
                        "browser_download_url": "https://github.com/carrot1991/agy-pdd/releases/download/v2.3.1/SHA256SUMS.txt",
                        "size": 0,
                        "speculative": True,
                    },
                ],
            }

            def fake_get(url: str, **_kwargs: object) -> tuple[bytes, str]:
                if url.endswith("/releases/download/v2.3.1/SHA256SUMS.txt"):
                    raise updater.UpdateError(f"GitHub HTTP 404 for {url}: Not Found")
                if url.endswith("/releases/download/v2.3.1/agy-pdd-v2.3.1.tar.gz"):
                    raise updater.UpdateError(f"GitHub HTTP 404 for {url}: Not Found")
                if url.endswith("/archive/refs/tags/v2.3.1.tar.gz"):
                    return tar_bytes, url
                raise AssertionError(f"Unexpected URL: {url}")

            # When AGY_PDD_REQUIRE_CHECKSUMS=1, missing speculative SHA256SUMS.txt fails closed
            with (
                mock.patch.dict(os.environ, {"AGY_PDD_REQUIRE_CHECKSUMS": "1"}, clear=False),
                mock.patch.object(updater, "fetch_latest_release", return_value=rel),
                mock.patch.object(updater, "resolve_tag_commit", return_value=COMMIT_A),
                mock.patch.object(updater, "http_get_bytes", side_effect=fake_get),
            ):
                with self.assertRaises(updater.ChecksumError):
                    updater.perform_update(plugin_dir=plugin_dir, cache_dir=cache_dir, run_smoke_test=False)

            # Without AGY_PDD_REQUIRE_CHECKSUMS, missing speculative assets fall back to official source tarball
            with (
                mock.patch.dict(os.environ, {"AGY_PDD_REQUIRE_CHECKSUMS": "0"}, clear=False),
                mock.patch.object(updater, "fetch_latest_release", return_value=rel),
                mock.patch.object(updater, "resolve_tag_commit", return_value=COMMIT_A),
                mock.patch.object(updater, "http_get_bytes", side_effect=fake_get),
            ):
                res = updater.perform_update(plugin_dir=plugin_dir, cache_dir=cache_dir, run_smoke_test=False)
                self.assertEqual(res["status"], "updated")
                self.assertEqual(updater.read_plugin_version(plugin_dir), "2.3.1")

    def test_tag_hijack_blocked_and_cap_at_24(self) -> None:
        state: dict = {"knownTagCommits": {}}
        for i in range(30):
            sha = f"{i:040x}"
            updater.verify_and_record_tag_commit(state, f"v1.0.{i}", sha)
        self.assertEqual(len(state["knownTagCommits"]), 24)
        self.assertNotIn("v1.0.0", state["knownTagCommits"])
        self.assertIn("v1.0.29", state["knownTagCommits"])

        target_tag = "v1.0.29"
        with self.assertRaises(updater.TagHijackError):
            updater.verify_and_record_tag_commit(state, target_tag, COMMIT_B)

    def test_tag_hijack_cannot_be_bypassed_by_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = Path(tmp) / "plugin"
            cache_dir = Path(tmp) / "cache"
            _build_minimal_plugin_tree(plugin_dir, version="2.2.3")
            state_dir = updater.resolve_state_dir(plugin_dir, cache_dir)
            state = updater.load_state(state_dir)
            state["knownTagCommits"]["v2.3.0"] = COMMIT_A
            updater.save_state(state_dir, state)

            rel = {
                "tag_name": "v2.3.0",
                "version": "2.3.0",
                "html_url": "https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.0",
                "published_at": "2026-12-29T00:00:00Z",
                "target_commitish": "main",
                "assets": [],
            }
            with (
                mock.patch.object(updater, "fetch_latest_release", return_value=rel),
                mock.patch.object(updater, "resolve_tag_commit", return_value=COMMIT_B),
            ):
                with self.assertRaises(updater.TagHijackError):
                    updater.perform_update(
                        plugin_dir=plugin_dir,
                        cache_dir=cache_dir,
                        force=True,
                        run_smoke_test=False,
                    )


class TestChecksums(unittest.TestCase):
    def test_parse_and_verify_metadata_and_digests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_plugin_tree(root, version="2.3.0")
            lines = [f"# tag: v2.3.0", f"# commit: {COMMIT_A}"]
            for rel in updater.REQUIRED_RUNTIME_FILES:
                f = root.joinpath(*rel.split("/"))
                lines.append(f"{_sha256_bytes(f.read_bytes())}  {rel}")
            text = "\n".join(lines) + "\n"
            parsed = updater.parse_sha256sums(text)
            updater.verify_checksum_metadata(parsed, "v2.3.0", COMMIT_A)
            self.assertEqual(
                updater.verify_extracted_checksums(root, parsed),
                len(updater.REQUIRED_RUNTIME_FILES),
            )

            with self.assertRaises(updater.ChecksumError):
                updater.verify_checksum_metadata(parsed, "v2.3.1", COMMIT_A)
            with self.assertRaises(updater.ChecksumError):
                updater.verify_checksum_metadata(parsed, "v2.3.0", COMMIT_B)

            (root / "plugin.json").write_text('{"name":"agy-pdd","version":"9.9.9"}', encoding="utf-8")
            with self.assertRaises(updater.ChecksumError):
                updater.verify_extracted_checksums(root, parsed)

    def test_partial_sha256sums_missing_required_files_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_plugin_tree(root, version="2.3.0")
            lic = root / "LICENSE"
            lic.write_text("MIT\n", encoding="utf-8")
            partial = f"# tag: v2.3.0\n# commit: {COMMIT_A}\n{_sha256_bytes(lic.read_bytes())}  LICENSE\n"
            parsed = updater.parse_sha256sums(partial)
            with self.assertRaises(updater.ChecksumError) as ctx:
                updater.verify_extracted_checksums(root, parsed)
            self.assertIn("plugin.json", str(ctx.exception))
            self.assertIn("scripts/handoff_mcp_server.py", str(ctx.exception))

    def test_reject_unsafe_paths_and_duplicates(self) -> None:
        d = "a" * 64
        for bad in (
            f"{d}  ../escape.txt\n",
            f"{d}  /etc/passwd\n",
            f"{d}  C:\\Windows\\win.ini\n",
            f"{d}  foo\\bar.py\n",
            f"{d}  plugin.json\n{'b' * 64}  plugin.json\n",
        ):
            with self.assertRaises(updater.ChecksumError, msg=f"Should reject: {bad!r}"):
                updater.parse_sha256sums(bad)

    def test_require_checksums_env_fails_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = Path(tmp) / "plugin"
            cache_dir = Path(tmp) / "cache"
            _build_minimal_plugin_tree(plugin_dir, version="2.2.3")
            rel = {
                "tag_name": "v2.3.0",
                "version": "2.3.0",
                "html_url": "https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.0",
                "published_at": "2026-12-29T00:00:00Z",
                "target_commitish": "main",
                "assets": [],
            }
            with (
                mock.patch.dict(os.environ, {"AGY_PDD_REQUIRE_CHECKSUMS": "1"}, clear=False),
                mock.patch.object(updater, "fetch_latest_release", return_value=rel),
                mock.patch.object(updater, "resolve_tag_commit", return_value=COMMIT_A),
            ):
                with self.assertRaises(updater.ChecksumError):
                    updater.perform_update(plugin_dir=plugin_dir, cache_dir=cache_dir, run_smoke_test=False)


class TestSafeExtraction(unittest.TestCase):
    def test_tar_slip_and_forbidden_types_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cases = [
                ("traversal", "../evil.txt", tarfile.REGTYPE, ""),
                ("absolute", "/etc/evil.txt", tarfile.REGTYPE, ""),
                ("symlink", "link", tarfile.SYMTYPE, "/etc/passwd"),
                ("hardlink", "hlink", tarfile.LNKTYPE, "target"),
                ("fifo", "pipe", tarfile.FIFOTYPE, ""),
                ("chrdev", "dev", tarfile.CHRTYPE, ""),
            ]
            for label, name, kind, linkname in cases:
                arc = tmp_path / f"{label}.tar"
                with tarfile.open(arc, "w") as tf:
                    info = tarfile.TarInfo(name=name)
                    info.type = kind
                    info.linkname = linkname
                    if kind == tarfile.REGTYPE:
                        data = b"evil"
                        info.size = len(data)
                        tf.addfile(info, io.BytesIO(data))
                    else:
                        tf.addfile(info)
                with self.assertRaises(updater.SecurityError, msg=f"Tar case {label} not blocked"):
                    updater.safe_extract_tar(arc, tmp_path / f"out-{label}")

    def test_zip_slip_and_symlink_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for label, name, mode in (
                ("traversal", "../evil.txt", 0o100644),
                ("absolute", "/abs.txt", 0o100644),
                ("symlink", "sym.txt", stat.S_IFLNK | 0o777),
            ):
                arc = tmp_path / f"{label}.zip"
                with zipfile.ZipFile(arc, "w") as zf:
                    info = zipfile.ZipInfo(name)
                    info.external_attr = mode << 16
                    zf.writestr(info, "payload")
                with self.assertRaises(updater.SecurityError, msg=f"Zip case {label} not blocked"):
                    updater.safe_extract_zip(arc, tmp_path / f"zout-{label}")


class TestStagingSmokeLockAndAtomicity(unittest.TestCase):
    def test_live_mcp_smoke_test_and_staging_cleanup_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp) / "staging"
            _build_minimal_plugin_tree(staging, version="2.3.0", include_real_mcp=True)
            manifest = updater.validate_staged_plugin(staging, expected_version="2.3.0")
            self.assertEqual(manifest["name"], "agy-pdd")
            smoke = updater.run_mcp_smoke_test(staging)
            self.assertGreater(smoke["toolCount"], 0)
            self.assertEqual(smoke["serverInfo"]["name"], "agy-pdd-handoff-orchestrator")

            bad_staging = Path(tmp) / "bad-staging"
            _build_minimal_plugin_tree(bad_staging, version="2.3.0", include_real_mcp=False)
            (bad_staging / "scripts" / "handoff_mcp_server.py").write_text("import sys; sys.exit(2)\n", encoding="utf-8")
            with self.assertRaises(updater.SmokeTestError):
                updater.run_mcp_smoke_test(bad_staging)

    def test_install_type_detection_and_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            copied = root / "copied"
            _build_minimal_plugin_tree(copied)
            self.assertEqual(updater.detect_install_type(copied), "copied")

            sym = root / "sym"
            os.symlink(copied, sym)
            self.assertEqual(updater.detect_install_type(sym), "symlink")

            dev = root / "dev"
            _build_minimal_plugin_tree(dev)
            (dev / ".github").mkdir()
            (dev / "benchmarks").mkdir()
            self.assertEqual(updater.detect_install_type(dev), "dev-source")

            repo = root / "repo"
            _build_minimal_plugin_tree(repo)
            subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
            self.assertEqual(updater.detect_install_type(repo), "git-clone")

            (repo / "dirty.txt").write_text("dirty", encoding="utf-8")
            self.assertEqual(updater.detect_install_type(repo), "git-dirty")

            # Clean default symlink pointing to repo must classify BOTH symlink and resolved path as 'symlink'
            (repo / "dirty.txt").unlink()
            default_sym = root / "default-plugin-symlink"
            os.symlink(repo, default_sym)
            with mock.patch.object(updater, "get_default_plugin_dir", return_value=default_sym):
                self.assertEqual(updater.detect_install_type(default_sym), "symlink")
                self.assertEqual(updater.detect_install_type(repo), "symlink")
            (repo / "dirty.txt").write_text("dirty", encoding="utf-8")

            cache_dir = root / "cache"
            rel = {
                "tag_name": "v2.3.0",
                "version": "2.3.0",
                "html_url": "https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.0",
                "published_at": "2026-12-29T00:00:00Z",
                "target_commitish": "main",
                "assets": [],
            }
            for protected_dir in (sym, dev, repo):
                with (
                    mock.patch.object(updater, "fetch_latest_release", return_value=rel),
                    mock.patch.object(updater, "resolve_tag_commit", return_value=COMMIT_A),
                ):
                    res = updater.perform_update(
                        plugin_dir=protected_dir,
                        cache_dir=cache_dir,
                        background=True,
                        run_smoke_test=False,
                    )
                    self.assertEqual(res["status"], "blocked_install_type")
                    self.assertEqual(updater.read_plugin_version(protected_dir), "2.2.3")

    def test_atomic_replace_commits_plugin_json_last(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            dst = Path(tmp) / "dst"
            _build_minimal_plugin_tree(src, version="2.3.0")
            _build_minimal_plugin_tree(dst, version="2.2.3")

            order: list[str] = []
            real_replace = updater.atomic_replace_file

            def spy(s: Path, d: Path) -> None:
                order.append(d.relative_to(dst).as_posix())
                real_replace(s, d)

            with mock.patch.object(updater, "atomic_replace_file", side_effect=spy):
                count = updater.apply_staged_update(src, dst)

            self.assertEqual(count, len(order))
            self.assertEqual(order[-1], "plugin.json")
            self.assertEqual(updater.read_plugin_version(dst), "2.3.0")

    def test_lock_contention_dead_pid_and_timeout_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            lock1 = updater.UpdateLock(state_dir)
            lock2 = updater.UpdateLock(state_dir)

            lock1.acquire()
            try:
                with self.assertRaises(updater.LockError):
                    lock2.acquire()
                # Ensure foreign token cannot unlink lock1
                lock2._acquired = True
                lock2.release()
                self.assertTrue(lock1.lock_path.exists())
            finally:
                lock1.release()
            self.assertFalse(lock1.lock_path.exists())

            # Dead PID recovery
            state_dir.mkdir(parents=True, exist_ok=True)
            lock_path = state_dir / "update.lock"
            lock_path.write_text(
                json.dumps({"pid": 99999999, "token": "dead", "timestamp": time.time()}),
                encoding="utf-8",
            )
            with mock.patch.object(updater, "_is_pid_alive", return_value=False):
                with updater.UpdateLock(state_dir) as recovered:
                    self.assertTrue(recovered.lock_path.exists())

            # Stale timeout recovery (>10 min)
            lock_path.write_text(
                json.dumps({"pid": os.getpid(), "token": "stale", "timestamp": time.time() - 700}),
                encoding="utf-8",
            )
            with updater.UpdateLock(state_dir) as recovered:
                self.assertTrue(recovered.lock_path.exists())

            # TOCTOU guard: reclaim must not unlink a newer lock that replaced the stale one
            lock_path.write_text(
                json.dumps({"pid": os.getpid(), "token": "stale", "timestamp": time.time() - 700}),
                encoding="utf-8",
            )
            contender = updater.UpdateLock(state_dir)
            is_stale, stale_identity = contender._inspect_stale_lock()
            self.assertTrue(is_stale)
            self.assertIsNotNone(stale_identity)
            fresh_payload = json.dumps({"pid": os.getpid(), "token": "fresh", "timestamp": time.time()})
            lock_path.write_text(fresh_payload, encoding="utf-8")
            self.assertFalse(contender._reclaim_stale_lock(stale_identity))
            self.assertEqual(json.loads(lock_path.read_text(encoding="utf-8"))["token"], "fresh")
            self.assertFalse((state_dir / "update.lock.reclaim").exists())

    def test_record_notification_dedupes_auto_blocked(self) -> None:
        state: dict[str, object] = {}
        updater._record_notification(state, "auto_blocked", "2.4.0", "https://github.com/x/y/releases/tag/v2.4.0", "msg1")
        self.assertEqual(state["lastNotifiedVersion"], "2.4.0")
        self.assertIsNotNone(state["pendingNotification"])
        state["pendingNotification"] = None
        # Second auto_blocked for the same version is suppressed
        updater._record_notification(state, "auto_blocked", "2.4.0", "https://github.com/x/y/releases/tag/v2.4.0", "msg2")
        self.assertIsNone(state["pendingNotification"])
        # Newer version notifies again
        updater._record_notification(state, "auto_blocked", "2.5.0", "https://github.com/x/y/releases/tag/v2.5.0", "msg3")
        self.assertEqual(state["lastNotifiedVersion"], "2.5.0")
        self.assertEqual(state["pendingNotification"]["message"], "msg3")


class TestFullClosedLoopWithRelease(unittest.TestCase):
    def test_release_package_and_updater_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installed = root / "installed"
            cache_dir = root / "cache"
            build_src = root / "build_src"
            dist_dir = root / "dist"

            _build_minimal_plugin_tree(installed, version="2.2.3", include_real_mcp=True)
            _build_minimal_plugin_tree(build_src, version="2.3.0", include_real_mcp=True)

            archive_path, checksums_path = release_mod.build_release_artifacts(
                "v2.3.0",
                output_dir=dist_dir,
                commit_sha=COMMIT_A,
                root=build_src,
            )
            self.assertTrue(archive_path.is_file())
            self.assertTrue(checksums_path.is_file())
            cs_text = checksums_path.read_text(encoding="utf-8")
            self.assertIn("# tag: v2.3.0", cs_text)
            self.assertIn(f"# commit: {COMMIT_A}", cs_text)
            self.assertIn(archive_path.name, cs_text)

            archive_bytes = archive_path.read_bytes()
            checksums_bytes = checksums_path.read_bytes()

            archive_url = f"https://github.com/carrot1991/agy-pdd/releases/download/v2.3.0/{archive_path.name}"
            checksums_url = "https://github.com/carrot1991/agy-pdd/releases/download/v2.3.0/SHA256SUMS.txt"
            release_payload = {
                "tag_name": "v2.3.0",
                "version": "2.3.0",
                "html_url": "https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.0",
                "published_at": "2026-12-29T00:00:00Z",
                "target_commitish": "main",
                "assets": [
                    {"name": archive_path.name, "browser_download_url": archive_url, "size": len(archive_bytes)},
                    {"name": "SHA256SUMS.txt", "browser_download_url": checksums_url, "size": len(checksums_bytes)},
                ],
            }

            def fake_get_bytes(url: str, max_bytes: int, **_kwargs):
                if url == checksums_url:
                    return checksums_bytes, url
                if url == archive_url:
                    return archive_bytes, url
                raise AssertionError(f"Unexpected URL: {url}")

            with (
                mock.patch.object(updater, "fetch_latest_release", return_value=release_payload),
                mock.patch.object(updater, "resolve_tag_commit", return_value=COMMIT_A),
                mock.patch.object(updater, "http_get_bytes", side_effect=fake_get_bytes),
            ):
                result = updater.perform_update(
                    plugin_dir=installed,
                    cache_dir=cache_dir,
                    background=True,
                    run_smoke_test=True,
                )

            self.assertEqual(result["status"], "updated")
            self.assertTrue(result["archiveVerified"])
            self.assertGreater(result["checksumFilesVerified"], 0)
            self.assertGreater(result["smokeTest"]["toolCount"], 0)
            self.assertEqual(updater.read_plugin_version(installed), "2.3.0")

            # Verify no leftover staging directories
            state_dir = updater.resolve_state_dir(installed, cache_dir)
            leftover = list(state_dir.glob("staging-*"))
            self.assertEqual(leftover, [])

            # Verify one-time background update notification was recorded
            state = updater.load_state(state_dir)
            self.assertEqual(state["pendingNotification"]["type"], "updated")
            self.assertEqual(state["pendingNotification"]["version"], "2.3.0")


class TestSessionStartHook(unittest.TestCase):
    def test_skips_subagent_and_fails_open(self) -> None:
        spawned: list[Path] = []
        self.assertEqual(
            hook_mod.handle_session_start({"isSubagent": True}, spawner=spawned.append),
            {},
        )
        self.assertEqual(
            hook_mod.handle_session_start({"parentSessionId": "p1"}, spawner=spawned.append),
            {},
        )
        self.assertEqual(
            hook_mod.handle_session_start({"agentRole": "subagent"}, spawner=spawned.append),
            {},
        )
        with mock.patch.dict(os.environ, {"AGY_SUBAGENT": "1"}, clear=False):
            self.assertEqual(hook_mod.handle_session_start({}, spawner=spawned.append), {})
        self.assertEqual(spawned, [])

        buf = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("{not valid json")), redirect_stdout(buf):
            hook_mod.main()
        self.assertEqual(buf.getvalue().strip(), "{}")

    def test_consumes_notification_once_and_debounces_spawn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = Path(tmp) / "plugin"
            cache_dir = Path(tmp) / "cache"
            _build_minimal_plugin_tree(plugin_dir, version="2.2.3")
            state_dir = updater.resolve_state_dir(plugin_dir, cache_dir)
            state = updater.load_state(state_dir)
            state["pendingNotification"] = {
                "type": "update_available",
                "version": "2.3.0",
                "previousVersion": "2.2.3",
                "releaseUrl": "https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.0",
                "message": "New version",
            }
            updater.save_state(state_dir, state)

            spawned: list[Path] = []
            out1 = hook_mod.handle_session_start(
                {},
                plugin_dir=plugin_dir,
                cache_dir=cache_dir,
                spawner=spawned.append,
            )
            self.assertIn("injectSteps", out1)
            msg_obj = out1["injectSteps"][0]["systemMessage"]
            self.assertIsInstance(msg_obj, dict)
            msg = msg_obj["systemMessage"]
            self.assertIn("2.3.0", msg)
            self.assertIn("https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.0", msg)
            self.assertEqual(len(spawned), 1)

            # Second call immediately: notification consumed and debounce blocks respawn
            out2 = hook_mod.handle_session_start(
                {},
                plugin_dir=plugin_dir,
                cache_dir=cache_dir,
                spawner=spawned.append,
            )
            self.assertEqual(out2, {})
            self.assertEqual(len(spawned), 1)

            # Off mode skips spawn
            updater.save_stored_config(state_dir, {"autoUpdate": "off"})
            out3 = hook_mod.handle_session_start(
                {},
                plugin_dir=plugin_dir,
                cache_dir=cache_dir,
                spawner=spawned.append,
            )
            self.assertEqual(out3, {})
            self.assertEqual(len(spawned), 1)


class TestCliCommands(unittest.TestCase):
    def test_updater_cli_check_and_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = Path(tmp) / "plugin"
            cache_dir = Path(tmp) / "cache"
            _build_minimal_plugin_tree(plugin_dir, version="2.2.3")
            rel = {
                "tag_name": "v2.3.0",
                "version": "2.3.0",
                "html_url": "https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.0",
                "published_at": "2026-12-29T00:00:00Z",
                "target_commitish": "main",
                "assets": [],
            }
            with (
                mock.patch.dict(os.environ, {"AGY_PDD_CACHE_DIR": str(cache_dir)}, clear=False),
                mock.patch.object(updater, "fetch_latest_release", return_value=rel),
                mock.patch.object(updater, "resolve_tag_commit", return_value=COMMIT_A),
            ):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = updater.main(["--check", "--json", "--plugin-dir", str(plugin_dir)])
                self.assertEqual(rc, 0)
                data = json.loads(out.getvalue())
                self.assertEqual(data["status"], "update_available")
                self.assertEqual(data["latestVersion"], "2.3.0")

                out_skip = io.StringIO()
                with redirect_stdout(out_skip):
                    rc = updater.main(["--skip-version", "2.3.0", "--json", "--plugin-dir", str(plugin_dir)])
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(out_skip.getvalue())["skippedVersion"], "2.3.0")

                out_chk2 = io.StringIO()
                with redirect_stdout(out_chk2):
                    updater.main(["--check", "--json", "--plugin-dir", str(plugin_dir)])
                self.assertEqual(json.loads(out_chk2.getvalue())["status"], "skipped")

                out_clr = io.StringIO()
                with redirect_stdout(out_clr):
                    updater.main(["--clear-skip", "--json", "--plugin-dir", str(plugin_dir)])
                self.assertIsNone(json.loads(out_clr.getvalue())["skippedVersion"])

    def test_install_config_and_update_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = Path(tmp) / "plugin"
            cache_dir = Path(tmp) / "cache"
            _build_minimal_plugin_tree(plugin_dir, version="2.2.3")
            rel = {
                "tag_name": "v2.3.0",
                "version": "2.3.0",
                "html_url": "https://github.com/carrot1991/agy-pdd/releases/tag/v2.3.0",
                "published_at": "2026-12-29T00:00:00Z",
                "target_commitish": "main",
                "assets": [],
            }
            with (
                mock.patch.dict(os.environ, {"AGY_PDD_CACHE_DIR": str(cache_dir)}, clear=False),
                mock.patch.object(install_mod, "TARGET_DIR", plugin_dir),
                mock.patch.object(updater, "fetch_latest_release", return_value=rel),
                mock.patch.object(updater, "resolve_tag_commit", return_value=COMMIT_A),
            ):
                # config set & view & reset
                out = io.StringIO()
                with mock.patch("sys.argv", ["install.py", "config", "--auto-update", "auto", "--interval", "6", "--json"]):
                    with redirect_stdout(out):
                        self.assertEqual(install_mod.main(), 0)
                cfg = json.loads(out.getvalue())
                self.assertEqual(cfg["autoUpdate"], "auto")
                self.assertEqual(cfg["intervalHours"], 6.0)

                out_r = io.StringIO()
                with mock.patch("sys.argv", ["install.py", "config", "--reset", "--json"]):
                    with redirect_stdout(out_r):
                        self.assertEqual(install_mod.main(), 0)
                self.assertEqual(json.loads(out_r.getvalue())["autoUpdate"], "notify")

                # config --reset combined with override resets other fields and applies override
                out_ro = io.StringIO()
                with mock.patch("sys.argv", ["install.py", "config", "--auto-update", "auto", "--interval", "9", "--json"]):
                    with redirect_stdout(out_ro):
                        self.assertEqual(install_mod.main(), 0)
                out_ro2 = io.StringIO()
                with mock.patch("sys.argv", ["install.py", "config", "--reset", "--auto-update", "off", "--json"]):
                    with redirect_stdout(out_ro2):
                        self.assertEqual(install_mod.main(), 0)
                cfg_ro2 = json.loads(out_ro2.getvalue())
                self.assertEqual(cfg_ro2["autoUpdate"], "off")
                self.assertEqual(cfg_ro2["intervalHours"], updater.DEFAULT_INTERVAL_HOURS)

                # Invalid override with --reset must not wipe existing config.json
                out_bad = io.StringIO()
                with mock.patch("sys.argv", ["install.py", "config", "--reset", "--interval", "-1", "--json"]):
                    with redirect_stdout(out_bad):
                        self.assertEqual(install_mod.main(), 1)
                self.assertEqual(json.loads(out_bad.getvalue())["status"], "error")
                out_after_bad = io.StringIO()
                with mock.patch("sys.argv", ["install.py", "config", "--json"]):
                    with redirect_stdout(out_after_bad):
                        self.assertEqual(install_mod.main(), 0)
                self.assertEqual(json.loads(out_after_bad.getvalue())["autoUpdate"], "off")

                # update --prompt skip (records skippedVersion)
                out_p = io.StringIO()
                err_p = io.StringIO()
                with (
                    mock.patch("sys.argv", ["install.py", "update", "-i", "--json"]),
                    mock.patch("builtins.input", return_value="s"),
                    redirect_stdout(out_p),
                    redirect_stderr(err_p),
                ):
                    self.assertEqual(install_mod.main(), 0)
                self.assertEqual(json.loads(out_p.getvalue())["skippedVersion"], "2.3.0")

                # update --prompt yes on previously skipped version clears skip and executes update
                out_sy = io.StringIO()
                err_sy = io.StringIO()
                with (
                    mock.patch("sys.argv", ["install.py", "update", "--prompt", "--skip-validate", "--json"]),
                    mock.patch("builtins.input", return_value="y"),
                    mock.patch.object(
                        updater,
                        "perform_update",
                        return_value={"status": "updated", "previousVersion": "2.2.3", "currentVersion": "2.3.0"},
                    ) as mock_upd_sy,
                    redirect_stdout(out_sy),
                    redirect_stderr(err_sy),
                ):
                    self.assertEqual(install_mod.main(), 0)
                mock_upd_sy.assert_called_once()
                self.assertEqual(json.loads(out_sy.getvalue())["status"], "updated")
                self.assertIsNone(
                    updater.load_state(updater.resolve_state_dir(plugin_dir, cache_dir))["skippedVersion"]
                )

                # update --prompt no (pure JSON stdout)
                out_n = io.StringIO()
                err_n = io.StringIO()
                with (
                    mock.patch("sys.argv", ["install.py", "update", "--prompt", "--json"]),
                    mock.patch("builtins.input", return_value="n"),
                    redirect_stdout(out_n),
                    redirect_stderr(err_n),
                ):
                    self.assertEqual(install_mod.main(), 0)
                self.assertEqual(json.loads(out_n.getvalue())["status"], "cancelled")

                # update --prompt EOFError exits cleanly with JSON cancelled
                out_eof = io.StringIO()
                err_eof = io.StringIO()
                with (
                    mock.patch("sys.argv", ["install.py", "update", "--prompt", "--json"]),
                    mock.patch("builtins.input", side_effect=EOFError),
                    redirect_stdout(out_eof),
                    redirect_stderr(err_eof),
                ):
                    self.assertEqual(install_mod.main(), 0)
                self.assertEqual(json.loads(out_eof.getvalue())["status"], "cancelled")

                # update --json with validation enabled keeps stdout pure JSON (validator output routed to stderr)
                out_val = io.StringIO()
                err_val = io.StringIO()
                def fake_validator(_root, _skip, stream=None):
                    print("validator stdout noise", file=stream or sys.stdout)
                def fake_post(_root, stream=None):
                    print("post-install noise", file=stream or sys.stdout)
                with (
                    mock.patch("sys.argv", ["install.py", "update", "--json"]),
                    mock.patch.object(
                        updater,
                        "perform_update",
                        return_value={"status": "updated", "previousVersion": "2.2.3", "currentVersion": "2.3.0"},
                    ),
                    mock.patch.object(install_mod, "run_validator", side_effect=fake_validator),
                    mock.patch.object(install_mod, "run_agy_post_install", side_effect=fake_post),
                    redirect_stdout(out_val),
                    redirect_stderr(err_val),
                ):
                    self.assertEqual(install_mod.main(), 0)
                self.assertEqual(json.loads(out_val.getvalue())["status"], "updated")
                self.assertIn("validator stdout noise", err_val.getvalue())

                # update --json catches validator CalledProcessError as structured JSON error
                out_verr = io.StringIO()
                err_verr = io.StringIO()
                with (
                    mock.patch("sys.argv", ["install.py", "update", "--json"]),
                    mock.patch.object(
                        updater,
                        "perform_update",
                        return_value={"status": "updated", "previousVersion": "2.2.3", "currentVersion": "2.3.0"},
                    ),
                    mock.patch.object(
                        install_mod,
                        "run_validator",
                        side_effect=subprocess.CalledProcessError(1, ["validate_plugin.py"]),
                    ),
                    redirect_stdout(out_verr),
                    redirect_stderr(err_verr),
                ):
                    self.assertEqual(install_mod.main(), 1)
                self.assertEqual(json.loads(out_verr.getvalue())["status"], "error")

                # update --skip-version none clears skip
                out_c = io.StringIO()
                with mock.patch("sys.argv", ["install.py", "update", "--skip-version", "none", "--json"]):
                    with redirect_stdout(out_c):
                        self.assertEqual(install_mod.main(), 0)
                self.assertIsNone(json.loads(out_c.getvalue())["skippedVersion"])

    def test_session_start_hook_preserves_symlink_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_plugin = root / "real-repo"
            _build_minimal_plugin_tree(real_plugin, version="2.2.3")
            shutil.copy2(
                REPO_ROOT / "scripts" / "session_start_update_hook.py",
                real_plugin / "scripts" / "session_start_update_hook.py",
            )
            shutil.copy2(
                REPO_ROOT / "scripts" / "updater.py",
                real_plugin / "scripts" / "updater.py",
            )
            link_plugin = root / "symlink-plugin"
            os.symlink(real_plugin, link_plugin)
            res = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import importlib.util, json; "
                        f"spec = importlib.util.spec_from_file_location('h', {str(link_plugin / 'scripts' / 'session_start_update_hook.py')!r}); "
                        "m = importlib.util.module_from_spec(spec); "
                        "spec.loader.exec_module(m); "
                        "print(str(m.PLUGIN_ROOT))"
                    ),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(res.stdout.strip(), os.path.abspath(str(link_plugin)))
            self.assertTrue(Path(res.stdout.strip()).is_symlink())


class TestReleasePackaging(unittest.TestCase):
    def test_release_package_generates_deterministic_archive_and_sums(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / "dist"
            ver = release_mod.read_manifest_version()
            tag = f"v{ver}"
            archive, sums = release_mod.build_release_artifacts(tag, output_dir=dist, commit_sha=COMMIT_A)
            self.assertEqual(archive.name, f"agy-pdd-{tag}.tar.gz")
            self.assertEqual(sums.name, "SHA256SUMS.txt")
            parsed = updater.parse_sha256sums(sums.read_text(encoding="utf-8"))
            self.assertEqual(parsed["tag"], tag)
            self.assertEqual(parsed["commit"], COMMIT_A)
            self.assertTrue(updater.verify_archive_checksum(archive, archive.name, parsed))
            self.assertIn("plugin.json", parsed["entries"])
            self.assertIn("scripts/updater.py", parsed["entries"])

    def test_build_sha256sums_prefers_tag_commit_over_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / "dist"
            with mock.patch.object(
                release_mod,
                "get_commit_sha",
                side_effect=lambda ref, root=None: COMMIT_A if ref == "v2.2.3" else COMMIT_B,
            ) as mock_sha:
                sums = release_mod.build_sha256sums("v2.2.3", output_dir=dist)
                parsed = updater.parse_sha256sums(sums.read_text(encoding="utf-8"))
                self.assertEqual(parsed["commit"], COMMIT_A)
                mock_sha.assert_called_once_with("v2.2.3", root=release_mod.PLUGIN_ROOT)

            with mock.patch.object(
                release_mod,
                "get_commit_sha",
                side_effect=lambda ref, root=None: "" if ref == "v9.9.9" else COMMIT_B,
            ) as mock_sha:
                sums = release_mod.build_sha256sums("v9.9.9", output_dir=dist)
                parsed = updater.parse_sha256sums(sums.read_text(encoding="utf-8"))
                self.assertEqual(parsed["commit"], COMMIT_B)
                self.assertEqual(mock_sha.call_count, 2)


if __name__ == "__main__":
    unittest.main()
