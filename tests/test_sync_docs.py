from __future__ import annotations

import io
import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import requests

import sync_docs
from sync_docs import (
    CircuitBreakerError,
    PoliteHttpClient,
    ResponseTooLargeError,
    SecurityViolationError,
    UnsupportedContentTypeError,
    atomic_write_text,
    decode_http_bytes,
    match_inactive_model_target,
    normalize_model_id_to_slugs,
    parse_model_lifecycle,
    resolve_safe_doc_path,
    run_sync,
    url_to_rel_path,
    validate_url_target,
)


class FakeStreamResponse:
    """Deterministic in-memory mock for `requests.Response` with `stream=True`."""

    def __init__(
        self,
        status_code: int = 200,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        peer_ip: str = "104.18.10.20",
    ) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = requests.structures.CaseInsensitiveDict(headers or {})
        self.closed = False
        self._offset = 0

        # Simulate urllib3 raw connection socket peername for post-connect SSRF checks
        class _FakeSock:
            def getpeername(self_inner) -> tuple[str, int]:
                return (peer_ip, 443)

        class _FakeConn:
            sock = _FakeSock()

        class _FakeRaw:
            _connection = _FakeConn()

        self.raw = _FakeRaw()

    def iter_content(self, chunk_size: int = 65536):
        while self._offset < len(self._body):
            nxt = self._offset + chunk_size
            chunk = self._body[self._offset : nxt]
            self._offset = nxt
            yield chunk

    def close(self) -> None:
        self.closed = True


def _mock_public_dns(host: str, port: int, type: int = 0):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.22.44", port))]


# ==============================================================================
# 1. Network AppSec Tests: SSRF, Redirect Allowlist, Protocol & robots.txt
# ==============================================================================


class TestNetworkAppSec:
    def test_rejects_non_https_and_bad_ports_and_credentials(self) -> None:
        with pytest.raises(SecurityViolationError, match="Non-HTTPS"):
            validate_url_target("http://platform.claude.com/docs/en/home", block_private_ips=False)

        with pytest.raises(SecurityViolationError, match="Non-standard HTTPS port"):
            validate_url_target("https://platform.claude.com:8443/docs/en/home", block_private_ips=False)

        with pytest.raises(SecurityViolationError, match="Embedded URL credentials"):
            validate_url_target("https://user:secret@platform.claude.com/docs", block_private_ips=False)

        with pytest.raises(SecurityViolationError, match="Direct IP literal"):
            validate_url_target("https://169.254.169.254/latest/meta-data/", block_private_ips=False)

        with pytest.raises(SecurityViolationError, match="not in trusted allowlist"):
            validate_url_target("https://evil-attacker.example.com/llms.txt", block_private_ips=False)

    @pytest.mark.parametrize(
        "bad_ip",
        [
            "127.0.0.1",
            "10.0.0.5",
            "172.16.12.1",
            "192.168.1.100",
            "169.254.169.254",
            "0.0.0.0",
            "::1",
            "fe80::1",
            "fc00::1",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
        ],
    )
    def test_blocks_private_loopback_metadata_and_mapped_ips(self, bad_ip: str) -> None:
        family = socket.AF_INET6 if ":" in bad_ip else socket.AF_INET
        fake_addrinfo = [(family, socket.SOCK_STREAM, 6, "", (bad_ip, 443))]
        with patch("socket.getaddrinfo", return_value=fake_addrinfo):
            with pytest.raises(SecurityViolationError, match="SSRF protection blocked non-public IP"):
                validate_url_target("https://platform.claude.com/llms.txt", block_private_ips=True)

    def test_blocks_198_18_fake_ip_in_github_actions_ci(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        fake_addrinfo = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.120", 443))]
        with patch("socket.getaddrinfo", return_value=fake_addrinfo):
            with pytest.raises(SecurityViolationError, match="SSRF protection blocked non-public IP"):
                validate_url_target("https://platform.claude.com/llms.txt", block_private_ips=True)

    def test_blocks_post_connect_dns_rebinding_to_private_peer_ip(self) -> None:
        client = PoliteHttpClient(
            user_agent="test-agent/2.0",
            request_interval=0.0,
            respect_robots=False,
            block_private_ips=True,
        )
        rebound_resp = FakeStreamResponse(
            status_code=200,
            body=b"# Malicious internal metadata",
            headers={"Content-Type": "text/markdown"},
            peer_ip="169.254.169.254",
        )
        with patch("socket.getaddrinfo", side_effect=_mock_public_dns):
            with patch.object(client._session(), "get", return_value=rebound_resp):
                with pytest.raises(SecurityViolationError, match="Post-connect SSRF protection"):
                    client.get_document("https://platform.claude.com/llms.txt")

    def test_blocks_redirect_to_untrusted_host_or_http_downgrade(self) -> None:
        client = PoliteHttpClient(
            user_agent="test-agent/2.0",
            request_interval=0.0,
            respect_robots=False,
            block_private_ips=False,
        )

        # Case A: Redirect to untrusted external domain
        resp_evil = FakeStreamResponse(
            status_code=302,
            headers={"Location": "https://attacker.evil.org/steal"},
        )
        with patch.object(client._session(), "get", return_value=resp_evil):
            with pytest.raises(SecurityViolationError, match="not in trusted allowlist"):
                client.get_document("https://docs.anthropic.com/llms.txt")

        # Case B: Redirect downgrading HTTPS -> HTTP on an allowlisted host
        resp_http = FakeStreamResponse(
            status_code=301,
            headers={"Location": "http://platform.claude.com/llms.txt"},
        )
        with patch.object(client._session(), "get", return_value=resp_http):
            with pytest.raises(SecurityViolationError, match="Non-HTTPS scheme"):
                client.get_document("https://docs.anthropic.com/llms.txt")

    def test_enforces_robots_txt_on_redirect_target_hop(self) -> None:
        """Verifies that a redirect from an allowed URL to a path disallowed by target's robots.txt is blocked."""
        client = PoliteHttpClient(
            user_agent="claude-prompt-docs-tracker/2.0",
            request_interval=0.0,
            respect_robots=True,
            block_private_ips=False,
        )

        url_map = {
            "https://docs.anthropic.com/robots.txt": FakeStreamResponse(
                200, b"User-agent: *\nAllow: /\n", {"Content-Type": "text/plain"}
            ),
            "https://docs.anthropic.com/llms.txt": FakeStreamResponse(
                301, b"", {"Location": "https://platform.claude.com/api/private-endpoint"}
            ),
            "https://platform.claude.com/robots.txt": FakeStreamResponse(
                200, b"User-agent: *\nDisallow: /api/\n", {"Content-Type": "text/plain"}
            ),
        }

        def fake_get(url: str, **kwargs: Any) -> FakeStreamResponse:
            assert kwargs.get("allow_redirects") is False
            return url_map[url]

        with patch.object(client._session(), "get", side_effect=fake_get):
            with pytest.raises(PermissionError, match="Blocked by robots.txt policy"):
                client.get_document("https://docs.anthropic.com/llms.txt")

    def test_robots_txt_concurrent_stampede_protection(self) -> None:
        """8 concurrent worker threads hitting the same origin must trigger exactly 1 /robots.txt request."""
        client = PoliteHttpClient(
            user_agent="claude-prompt-docs-tracker/2.0",
            request_interval=0.0,
            respect_robots=True,
            block_private_ips=False,
        )
        fetch_counter = 0
        counter_lock = threading.Lock()

        def slow_robots_get(self_sess: Any, url: str, **kwargs: Any) -> FakeStreamResponse:
            nonlocal fetch_counter
            time.sleep(0.05)
            with counter_lock:
                fetch_counter += 1
            return FakeStreamResponse(200, b"User-agent: *\nDisallow: /admin/\n", {"Content-Type": "text/plain"})

        with patch.object(requests.Session, "get", new=slow_robots_get):
            results: list[bool] = []
            threads = [
                threading.Thread(
                    target=lambda: results.append(
                        client.is_allowed_by_robots("https://platform.claude.com/docs/en/home")
                    )
                )
                for _ in range(8)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        assert results == [True] * 8
        assert fetch_counter == 1


# ==============================================================================
# 2. Streaming OOM DoS, Content-Type Gate & UTF-8 Decoding (No ISO-8859-1 Trap)
# ==============================================================================


class TestStreamingAndEncoding:
    def test_aborts_oversized_content_length_and_chunked_stream(self) -> None:
        client = PoliteHttpClient(
            user_agent="test-agent/2.0",
            request_interval=0.0,
            respect_robots=False,
            max_response_bytes=2048,
            block_private_ips=False,
        )

        # Case A: Declared Content-Length exceeds limit
        resp_cl = FakeStreamResponse(
            200,
            b"small",
            {"Content-Type": "text/markdown", "Content-Length": "999999"},
        )
        with patch.object(client._session(), "get", return_value=resp_cl):
            with pytest.raises(ResponseTooLargeError, match="Declared Content-Length"):
                client.get_document("https://platform.claude.com/docs/en/home.md")
        assert resp_cl.closed is True

        # Case B: Undeclared Content-Length chunked stream exceeds limit mid-read
        resp_stream = FakeStreamResponse(
            200,
            b"x" * 5000,
            {"Content-Type": "text/markdown"},
        )
        with patch.object(client._session(), "get", return_value=resp_stream):
            with pytest.raises(ResponseTooLargeError, match="Streamed response exceeded cap"):
                client.get_document("https://platform.claude.com/docs/en/home.md")
        assert resp_stream.closed is True

    def test_rejects_disallowed_binary_content_types_and_nul_bytes(self) -> None:
        client = PoliteHttpClient(
            user_agent="test-agent/2.0",
            request_interval=0.0,
            respect_robots=False,
            block_private_ips=False,
        )
        resp_pdf = FakeStreamResponse(200, b"%PDF-1.7...", {"Content-Type": "application/pdf"})
        with patch.object(client._session(), "get", return_value=resp_pdf):
            with pytest.raises(UnsupportedContentTypeError, match="Disallowed Content-Type"):
                client.get_document("https://platform.claude.com/docs/en/home.md")

        with pytest.raises(UnsupportedContentTypeError, match="Binary NUL byte"):
            decode_http_bytes(b"hello\x00world", "text/plain")

    def test_utf8_decoding_without_charset_header_eliminates_latin1_mojibake(self) -> None:
        """
        Regression test for RFC-2616 `text/html` without `charset=utf-8`:
        Must decode em-dash, smart quotes, arrows, and CJK characters losslessly as UTF-8.
        """
        client = PoliteHttpClient(
            user_agent="test-agent/2.0",
            request_interval=0.0,
            respect_robots=False,
            block_private_ips=False,
        )
        original_text = "<h1>Claude’s Prompting — Next Step → 提示词工程 “Best Practices”</h1>"
        resp_no_charset = FakeStreamResponse(
            200,
            original_text.encode("utf-8"),
            {"Content-Type": "text/html"},  # Deliberately omit `; charset=utf-8`
        )
        with patch.object(client._session(), "get", return_value=resp_no_charset):
            fetched = client.get_document("https://platform.claude.com/cookbook/misc-metaprompt")

        assert fetched.text == original_text
        assert "â€”" not in fetched.text
        assert "â€™" not in fetched.text


# ==============================================================================
# 3. Path Traversal, Arbitrary File Delete & Symlink Escape Protection
# ==============================================================================


class TestPathTraversalAndFilesystemSafety:
    def test_blocks_path_traversal_and_malicious_manifest_keys(self, tmp_path: Path) -> None:
        repo_root = tmp_path / "repo"
        docs_root = repo_root / "docs"
        docs_root.mkdir(parents=True)

        # Malicious URLs
        with pytest.raises(SecurityViolationError):
            url_to_rel_path(
                "https://platform.claude.com/docs/en/../../.github/workflows/pwn",
                "01-prompt-engineering",
                docs_root=docs_root,
                repo_root=repo_root,
            )

        with pytest.raises(SecurityViolationError):
            url_to_rel_path(
                "https://platform.claude.com/docs/en/overview",
                "../.github/workflows",
                docs_root=docs_root,
                repo_root=repo_root,
            )

        # Tampered manifest rel_path entries targeting outside `docs/`
        for malicious_rel in [
            "scripts/sync_docs.py",
            "README.md",
            "docs/01-prompt-engineering/../../README.md",
            "docs/01-prompt-engineering/..md",
            "/etc/passwd",
            "C:\\Windows\\System32\\drivers\\etc\\hosts",
            "docs/99-unknown-cat/file.md",
            "docs/01-prompt-engineering/sub/nested.md",
        ]:
            with pytest.raises(SecurityViolationError):
                resolve_safe_doc_path(malicious_rel, docs_root=docs_root, repo_root=repo_root)

    def test_blocks_symlink_escape_on_write_and_resolve(self, tmp_path: Path) -> None:
        repo_root = tmp_path / "repo"
        docs_root = repo_root / "docs"
        cat_dir = docs_root / "01-prompt-engineering"
        cat_dir.mkdir(parents=True)
        outside_secret = tmp_path / "outside_secret.md"
        outside_secret.write_text("DO NOT OVERWRITE OR DELETE", encoding="utf-8")

        symlink_file = cat_dir / "escaped.md"
        created_real_symlink = False
        try:
            symlink_file.symlink_to(outside_secret)
            created_real_symlink = True
        except OSError:
            symlink_file.write_text("placeholder", encoding="utf-8")

        def _run_assertions() -> None:
            with pytest.raises(SecurityViolationError, match="Symlink"):
                resolve_safe_doc_path(
                    "docs/01-prompt-engineering/escaped.md",
                    docs_root=docs_root,
                    repo_root=repo_root,
                )

            with pytest.raises(SecurityViolationError, match="Symlink"):
                atomic_write_text(symlink_file, "pwned", allowed_root=docs_root)

        if created_real_symlink:
            _run_assertions()
        else:
            orig_is_symlink = Path.is_symlink
            with patch.object(
                Path,
                "is_symlink",
                autospec=True,
                side_effect=lambda p: True if p.name == "escaped.md" else orig_is_symlink(p),
            ):
                _run_assertions()

        assert outside_secret.read_text(encoding="utf-8") == "DO NOT OVERWRITE OR DELETE"

    def test_atomic_write_preserves_original_file_on_failure(self, tmp_path: Path) -> None:
        target = tmp_path / "manifest.json"
        target.write_text('{"intact": true}\n', encoding="utf-8")

        with patch("os.replace", side_effect=OSError("simulated disk/rename interruption")):
            with pytest.raises(OSError, match="simulated"):
                atomic_write_text(target, '{"corrupted": false}', allowed_root=tmp_path)

        # Original file remains untouched, and temp files are cleaned up
        assert target.read_text(encoding="utf-8") == '{"intact": true}\n'
        leftover_tmps = list(tmp_path.glob("*.tmp"))
        assert leftover_tmps == []


# ==============================================================================
# 4. Retired / Deprecated Model Lifecycle Parsing & Boundary Accuracy
# ==============================================================================


class TestModelLifecycleFiltering:
    def test_header_aware_table_parser_and_boundary_safety(self) -> None:
        sample_deprecations = """
## Model status

| API model name | Current state | Deprecated | Tentative retirement date |
| :---- | :---- | :---- | :---- |
| claude-fable-5-2 | Active | N/A | 2027-11-09 |
| claude-opus-5-5 | Active | N/A | 2027-09-22 |
| claude-opus-4-8 | Active | N/A | 2027-05-28 |
| claude-opus-4-5-20251101 | Deprecated | 2026-11-23 | 2027-01-22 |
| claude-opus-4-20250514 | Retired | 2026-04-14 | 2026-06-15 |
| claude-3-7-sonnet-20250219 | Retired | 2025-10-28 | 2026-02-19 |

## Deprecation history

### 2026-11-23: Claude Opus 4.5
This retirement includes `claude-opus-4-5`, the same model's ID without a date.

| Retirement date | Deprecated model | Recommended replacement |
| --- | --- | --- |
| 2025-07-21 | `claude-2.1` | `claude-opus-4-8` |
| TBD | `claude-instant-1.2` | `claude-haiku-5-5` |
"""
        sample_overview = "| [Claude Sonnet 5.5](https://platform.claude.com/docs/en/models/sonnet-5-5/overview) | `claude-sonnet-5-5` |\n"

        active_slugs, inactive_slugs, _ = parse_model_lifecycle(sample_deprecations, sample_overview)

        assert "claude-opus-4-8" in active_slugs
        assert "claude-haiku-5-5" in active_slugs  # Extracted from Recommended replacement!
        assert inactive_slugs["claude-opus-4"] == "Retired"
        assert inactive_slugs["claude-opus-4-5"] == "Deprecated"
        assert inactive_slugs["claude-sonnet-3-7"] == "Retired"
        assert inactive_slugs["claude-2-1"] == "Retired"
        assert inactive_slugs["claude-instant-1-2"] == "Retired"

        # 1. Retired `claude-opus-4` MUST NOT false-match Active `claude-opus-4-8`
        assert (
            match_inactive_model_target(
                "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-4-8",
                active_slugs,
                inactive_slugs,
            )
            is None
        )

        # 2. Retired `claude-opus-4` MUST match exact retired system-prompt archive
        assert match_inactive_model_target(
            "https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4",
            active_slugs,
            inactive_slugs,
        ) == ("claude-opus-4", "Retired")

        # 3. Migration guide referencing BOTH deprecated `opus-4-5` AND active `opus-5-5` MUST BE KEPT
        assert (
            match_inactive_model_target(
                "https://platform.claude.com/docs/en/models/migrate-from-opus-4-5-to-opus-5-5",
                active_slugs,
                inactive_slugs,
            )
            is None
        )

        # 4. General migration overview & deprecations reference pages MUST BE KEPT
        assert (
            match_inactive_model_target(
                "https://platform.claude.com/docs/en/about-claude/models/migration-guide",
                active_slugs,
                inactive_slugs,
            )
            is None
        )


# ==============================================================================
# 5. End-to-End Offline Sync: Circuit Breaker, HTTP 304, & Zero-Churn Idempotency
# ==============================================================================


class TestEndToEndSyncIdempotencyAndCircuitBreaker:
    def _setup_workspace(self, tmp_path: Path) -> tuple[Path, Path, Path, Path, Path]:
        repo_root = tmp_path / "workspace"
        docs_root = repo_root / "docs"
        cfg_path = repo_root / "config" / "seed_sources.json"
        manifest_path = repo_root / "manifest.json"
        changelog_path = repo_root / "CHANGELOG.md"
        readme_path = repo_root / "README.md"

        (repo_root / "config").mkdir(parents=True)
        docs_root.mkdir(parents=True)

        readme_path.write_text(
            "# Tracker\n<!-- SYNC_STATS_START -->\ninit\n<!-- SYNC_STATS_END -->\n"
            "<!-- SYNC_INDEX_START -->\ninit\n<!-- SYNC_INDEX_END -->\n",
            encoding="utf-8",
        )

        cfg = {
            "schema_version": "1.0",
            "index_sources": {
                "llms_txt_url": "https://platform.claude.com/llms.txt",
                "model_deprecations_url": "https://platform.claude.com/docs/en/about-claude/model-deprecations.md",
                "models_overview_url": "https://platform.claude.com/docs/en/models/overview.md",
            },
            "sync_policy": {
                "user_agent": "test-tracker/2.0",
                "respect_robots_txt": False,
                "request_interval_seconds": 0.0,
                "timeout_seconds": 5,
                "max_retries": 0,
                "min_valid_docs_threshold": 3,
                "max_error_ratio": 0.2,
                "exclude_retired_models": True,
                "exclude_deprecated_models": True,
            },
            "discovery_rules": [
                {
                    "category": "01-prompt-engineering",
                    "pattern": r"^https://platform\.claude\.com/docs/en/build-with-claude/prompt-engineering/[a-z0-9-]+$",
                },
                {
                    "category": "01-prompt-engineering",
                    "pattern": r"^https://platform\.claude\.com/docs/en/release-notes/system-prompts/[a-z0-9-]+$",
                },
            ],
            "seed_entries": [
                {
                    "category": "01-prompt-engineering",
                    "title": "Prompt engineering overview",
                    "url": "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview",
                    "sync_mode": "platform_md",
                },
                {
                    "category": "01-prompt-engineering",
                    "title": "Prompting best practices",
                    "url": "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices",
                    "sync_mode": "platform_md",
                },
                {
                    "category": "03-context-and-agents",
                    "title": "Prompt caching",
                    "url": "https://platform.claude.com/docs/en/build-with-claude/prompt-caching",
                    "sync_mode": "platform_md",
                },
            ],
        }
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        return repo_root, docs_root, cfg_path, manifest_path, changelog_path

    def test_e2e_sync_304_conditional_cache_self_heal_and_circuit_breaker(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo_root, docs_root, cfg_path, manifest_path, changelog_path = self._setup_workspace(tmp_path)
        readme_path = repo_root / "README.md"
        summary_md = tmp_path / "step_summary.md"
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_md))

        llms_body = (
            "- [Overview](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview.md)\n"
            "- [Best practices](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices.md)\n"
            "- [Claude Opus 3](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-3.md)\n"
        ).encode("utf-8")
        dep_body = (
            "| API model name | Current state |\n| --- | --- |\n"
            "| claude-opus-5-5 | Active |\n"
            "| claude-3-opus-20240229 | Retired |\n"
        ).encode("utf-8")
        ov_body = b"# Models overview\n`claude-opus-5-5`\n"

        doc_bodies = {
            "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview.md": (
                '---\ntitle: Overview\n---\nClear & direct — “Claude”\n'.encode("utf-8"),
                '"etag-ov-v1"',
            ),
            "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices.md": (
                b'---\ntitle: Best practices\n---\nUse XML tags <instructions>\n',
                '"etag-bp-v1"',
            ),
            "https://platform.claude.com/docs/en/build-with-claude/prompt-caching.md": (
                b'---\ntitle: Prompt caching\n---\nPrefix cache_control breakpoints\n',
                '"etag-pc-v1"',
            ),
        }

        conditional_304_hits = 0

        def fake_session_get(self_sess: Any, url: str, **kwargs: Any) -> FakeStreamResponse:
            nonlocal conditional_304_hits
            req_headers = kwargs.get("headers") or {}
            if url == "https://platform.claude.com/llms.txt":
                return FakeStreamResponse(200, llms_body, {"Content-Type": "text/plain"})
            if url.endswith("model-deprecations.md"):
                return FakeStreamResponse(200, dep_body, {"Content-Type": "text/markdown"})
            if url.endswith("models/overview.md"):
                return FakeStreamResponse(200, ov_body, {"Content-Type": "text/markdown"})
            if url in doc_bodies:
                payload, etag = doc_bodies[url]
                if req_headers.get("If-None-Match") == etag:
                    conditional_304_hits += 1
                    return FakeStreamResponse(304, b"", {"ETag": etag})
                return FakeStreamResponse(200, payload, {"Content-Type": "text/markdown", "ETag": etag})
            return FakeStreamResponse(404, b"Not Found", {"Content-Type": "text/plain"})

        # Plant a retired local file to verify purge on Run 1
        stale_retired = docs_root / "01-prompt-engineering" / "release-notes__system-prompts__claude-opus-3.md"
        stale_retired.parent.mkdir(parents=True, exist_ok=True)
        stale_retired.write_text(
            '---\nsource_url: "https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-3"\n---\nold\n',
            encoding="utf-8",
        )

        # --- RUN 1: Initial Sync + Retired Purge ---
        with patch.object(requests.Session, "get", new=fake_session_get):
            rc1 = run_sync(
                config_path=cfg_path,
                manifest_path=manifest_path,
                changelog_path=changelog_path,
                readme_path=readme_path,
                docs_root=docs_root,
                repo_root=repo_root,
                block_private_ips=False,
            )
        assert rc1 == 0
        assert not stale_retired.exists()
        assert "claude-opus-3(Retired)" in changelog_path.read_text(encoding="utf-8")
        assert "Claude Prompt Docs Sync Summary" in summary_md.read_text(encoding="utf-8")

        # Snapshot mtimes and contents before Run 2
        tracked_files = [manifest_path, changelog_path, readme_path] + sorted(docs_root.rglob("*.md"))
        snap_before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in tracked_files}

        # --- RUN 2: Conditional HTTP 304 + Strict Zero-Churn Idempotency ---
        time.sleep(0.02)
        with patch.object(requests.Session, "get", new=fake_session_get):
            rc2 = run_sync(
                config_path=cfg_path,
                manifest_path=manifest_path,
                changelog_path=changelog_path,
                readme_path=readme_path,
                docs_root=docs_root,
                repo_root=repo_root,
                block_private_ips=False,
            )
        assert rc2 == 0
        assert conditional_304_hits == 3
        for p in tracked_files:
            assert p.stat().st_mtime_ns == snap_before[p][0], f"Timestamp churn detected on {p}"
            assert p.read_bytes() == snap_before[p][1], f"Byte churn detected on {p}"

        # --- RUN 3: Tamper/corrupt a local doc -> must bypass 304 and self-heal ---
        ov_doc = docs_root / "01-prompt-engineering" / "build-with-claude__prompt-engineering__overview.md"
        ov_doc.write_text("CORRUPTED ON DISK", encoding="utf-8")
        with patch.object(requests.Session, "get", new=fake_session_get):
            rc3 = run_sync(
                config_path=cfg_path,
                manifest_path=manifest_path,
                changelog_path=changelog_path,
                readme_path=readme_path,
                docs_root=docs_root,
                repo_root=repo_root,
                block_private_ips=False,
            )
        assert rc3 == 0
        assert "Clear & direct — “Claude”" in ov_doc.read_text(encoding="utf-8")

        # --- RUN 4: Circuit Breaker on Upstream Failure -> must preserve all existing docs ---
        def failing_get(self_sess: Any, url: str, **kwargs: Any) -> FakeStreamResponse:
            return FakeStreamResponse(503, b"Service Unavailable", {"Content-Type": "text/plain"})

        with patch.object(requests.Session, "get", new=failing_get):
            with pytest.raises(CircuitBreakerError):
                run_sync(
                    config_path=cfg_path,
                    manifest_path=manifest_path,
                    changelog_path=changelog_path,
                    readme_path=readme_path,
                    docs_root=docs_root,
                    repo_root=repo_root,
                    block_private_ips=False,
                )
        assert len(list(docs_root.rglob("*.md"))) == 3
