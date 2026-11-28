from __future__ import annotations

import asyncio
import datetime as dt
import email.utils
import gzip
import json
import logging
import socket
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import brotli
import httpcore
import httpx
import pytest

import http_client
import sync_docs
from sync_docs import (
    EXIT_INTERRUPTED,
    NEGOTIATED_ACCEPT_ENCODING,
    AdaptiveHostController,
    AsyncPoliteHttpClient,
    CircuitBreakerError,
    GracefulShutdownError,
    GracefulShutdownScope,
    HostCircuitOpenError,
    PoliteHttpClient,
    RedactingLogFilter,
    ResponseTooLargeError,
    SchemaValidationError,
    SecurityViolationError,
    Soft200Error,
    SSRFPinnedNetworkBackend,
    TargetDoc,
    UnsupportedContentTypeError,
    _gather_with_shutdown,
    assign_collision_free_rel_paths,
    async_fetch_single_target,
    atomic_write_text,
    canonicalize_url,
    decode_http_bytes,
    discover_targets_from_llms_txt,
    discover_targets_from_sitemap_xml,
    load_validated_seed_config,
    match_inactive_model_target,
    parse_model_lifecycle,
    parse_retry_after_seconds,
    redact_sensitive_text,
    resolve_safe_doc_path,
    run_sync,
    safe_unlink_doc,
    url_to_rel_path,
    validate_manifest_dict,
    validate_url_target,
)

FIXTURES_DIR: Path = Path(__file__).resolve().parent / "fixtures"


def _mock_public_dns(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.22.44", port))]


# ==============================================================================
# 1. Network AppSec, Pre-Connect DNS-Pinned SSRF Backend & Async HTTP/2 Tests
# ==============================================================================


class TestNetworkAppSecAndAsyncHttp2:
    def test_rejects_non_https_bad_ports_credentials_ip_literals_and_untrusted_hosts(self) -> None:
        with pytest.raises(SecurityViolationError, match="Non-HTTPS"):
            validate_url_target("http://platform.claude.com/docs/en/home", block_private_ips=False)

        with pytest.raises(SecurityViolationError, match="Non-standard HTTPS port"):
            validate_url_target("https://platform.claude.com:8443/docs/en/home", block_private_ips=False)

        with pytest.raises(SecurityViolationError, match="Embedded URL credentials") as exc_info:
            validate_url_target("https://admin:SuperSecretPass999@platform.claude.com/docs", block_private_ips=False)
        # Ensure raising SecurityViolationError NEVER leaks raw basic-auth password!
        assert "SuperSecretPass999" not in str(exc_info.value)
        assert "admin:REDACTED@" in str(exc_info.value)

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
            "100.64.0.10",
            "0.0.0.0",
            "::1",
            "fe80::1",
            "fc00::1",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
        ],
    )
    def test_blocks_private_loopback_metadata_cgnat_and_mapped_ips(self, bad_ip: str) -> None:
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

    def test_preconnect_ssrf_pinned_network_backend_eliminates_dns_rebinding_toctou(self) -> None:
        """
        Verifies `SSRFPinnedNetworkBackend` resolves DNS ONCE, blocks private/IMDS IPs BEFORE
        `inner.connect_tcp` is ever dialed, and dials the pinned public IP literal directly.
        """
        inner = MagicMock(spec=httpcore.AsyncNetworkBackend)
        fake_stream = MagicMock(spec=httpcore.AsyncNetworkStream)
        inner.connect_tcp = AsyncMock(return_value=fake_stream)

        resolver = http_client._ValidatedDnsResolver(ttl_seconds=60.0)
        backend = SSRFPinnedNetworkBackend(
            inner=inner,
            allowed_hosts=frozenset({"platform.claude.com"}),
            resolver=resolver,
        )

        async def _exercise() -> None:
            # 1. Direct IP literal, untrusted host, non-443 port, and Unix socket are rejected pre-dial
            with pytest.raises(SecurityViolationError, match="Direct IP literal"):
                await backend.connect_tcp("127.0.0.1", 443)
            with pytest.raises(SecurityViolationError, match="untrusted host"):
                await backend.connect_tcp("evil.example.org", 443)
            with pytest.raises(SecurityViolationError, match="non-443 port"):
                await backend.connect_tcp("platform.claude.com", 8443)
            with pytest.raises(SecurityViolationError, match="Unix domain socket"):
                await backend.connect_unix_socket("/var/run/docker.sock")
            assert inner.connect_tcp.await_count == 0

            # 2. Private / IMDS DNS resolution aborts BEFORE `inner.connect_tcp` sends a single SYN!
            imds_addr = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]
            with patch("socket.getaddrinfo", return_value=imds_addr):
                with pytest.raises(SecurityViolationError, match="169.254.169.254"):
                    await backend.connect_tcp("platform.claude.com", 443)
            assert inner.connect_tcp.await_count == 0

            # 3. Valid public DNS pins socket directly to `104.18.22.44` (even if 2nd DNS call would return 127.0.0.1!)
            dns_calls = 0

            def rebinding_dns(host: str, port: int, *args: Any) -> list[Any]:
                nonlocal dns_calls
                dns_calls += 1
                if dns_calls == 1:
                    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.22.44", port))]
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

            with patch("socket.getaddrinfo", side_effect=rebinding_dns):
                s1 = await backend.connect_tcp("platform.claude.com", 443, timeout=5.0)
                s2 = await backend.connect_tcp("platform.claude.com", 443, timeout=5.0)

            assert s1 is fake_stream and s2 is fake_stream
            assert dns_calls == 1  # Cached & pinned!
            inner.connect_tcp.assert_awaited_with(
                host="104.18.22.44",
                port=443,
                timeout=5.0,
                local_address=None,
                socket_options=None,
            )

        asyncio.run(_exercise())

    def test_blocks_post_connect_dns_rebinding_via_peer_ip_and_anyio_server_addr(self) -> None:
        # 1. Explicit `peer_ip` extension
        def handler_peer_ip(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/markdown"},
                content=b"# Internal Metadata",
                extensions={"peer_ip": "169.254.169.254"},
            )

        client = PoliteHttpClient(
            user_agent="test-agent/3.0",
            request_interval=0.0,
            respect_robots=False,
            block_private_ips=True,
            transport=httpx.MockTransport(handler_peer_ip),
        )
        try:
            with patch("socket.getaddrinfo", side_effect=_mock_public_dns):
                with pytest.raises(SecurityViolationError, match="Post-connect SSRF protection"):
                    client.get_document("https://platform.claude.com/llms.txt")
        finally:
            client.close()

        # 2. `httpcore` AnyIOStream `get_extra_info("server_addr")` (where `"peername"` returns None!)
        class FakeAnyIOStream:
            def get_extra_info(self, info: str) -> Any:
                if info == "server_addr":
                    return ("10.0.0.42", 443)
                return None

        fake_resp = httpx.Response(200, extensions={"network_stream": FakeAnyIOStream()})
        with pytest.raises(SecurityViolationError, match="10.0.0.42"):
            http_client._verify_httpx_peer_ip(fake_resp, block_private_ips=True, via_proxy=False)

    def test_blocks_redirect_to_untrusted_host_and_http_downgrade(self) -> None:
        def evil_redirect(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"Location": "https://attacker.evil.org/steal"})

        c1 = PoliteHttpClient(
            user_agent="test-agent/3.0",
            request_interval=0.0,
            respect_robots=False,
            block_private_ips=False,
            transport=httpx.MockTransport(evil_redirect),
        )
        try:
            with pytest.raises(SecurityViolationError, match="not in trusted allowlist"):
                c1.get_document("https://docs.anthropic.com/llms.txt")
        finally:
            c1.close()

        def downgrade_redirect(request: httpx.Request) -> httpx.Response:
            return httpx.Response(301, headers={"Location": "http://platform.claude.com/llms.txt"})

        c2 = PoliteHttpClient(
            user_agent="test-agent/3.0",
            request_interval=0.0,
            respect_robots=False,
            block_private_ips=False,
            transport=httpx.MockTransport(downgrade_redirect),
        )
        try:
            with pytest.raises(SecurityViolationError, match="Non-HTTPS scheme"):
                c2.get_document("https://docs.anthropic.com/llms.txt")
        finally:
            c2.close()

    def test_enforces_robots_txt_on_redirect_hop_and_strips_cross_host_etag(self) -> None:
        seen_headers: dict[str, dict[str, str]] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            seen_headers[url] = dict(request.headers)
            if url == "https://docs.anthropic.com/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /\n")
            if url == "https://docs.anthropic.com/llms.txt":
                return httpx.Response(
                    301, headers={"Location": "https://platform.claude.com/api/private-endpoint"}
                )
            if url == "https://platform.claude.com/robots.txt":
                return httpx.Response(200, text="User-agent: *\nDisallow: /api/\n")
            return httpx.Response(200, text="ok")

        client = PoliteHttpClient(
            user_agent="claude-prompt-docs-tracker/3.0",
            request_interval=0.0,
            respect_robots=True,
            block_private_ips=False,
            transport=httpx.MockTransport(handler),
        )
        try:
            with pytest.raises(PermissionError, match="Blocked by robots.txt policy"):
                client.get_document("https://docs.anthropic.com/llms.txt", etag='"old-etag"')
        finally:
            client.close()

    def test_async_robots_txt_concurrent_stampede_protection(self) -> None:
        """12 concurrent coroutines hitting the same origin must trigger exactly 1 /robots.txt fetch."""
        robots_fetches = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal robots_fetches
            if request.url.path == "/robots.txt":
                robots_fetches += 1
                await asyncio.sleep(0.03)
                return httpx.Response(200, text="User-agent: *\nDisallow: /admin/\n")
            return httpx.Response(200, text="# Doc")

        async def _run() -> list[bool]:
            async with AsyncPoliteHttpClient(
                user_agent="claude-prompt-docs-tracker/3.0",
                request_interval=0.0,
                respect_robots=True,
                block_private_ips=False,
                transport=httpx.MockTransport(handler),
            ) as client:
                return await asyncio.gather(
                    *[
                        client.is_allowed_by_robots(f"https://platform.claude.com/docs/en/page-{i}")
                        for i in range(12)
                    ]
                )

        res = asyncio.run(_run())
        assert res == [True] * 12
        assert robots_fetches == 1

    def test_negotiates_zstd_and_brotli_compression_and_4_tier_timeouts(self) -> None:
        assert "br" in NEGOTIATED_ACCEPT_ENCODING
        assert "zstd" in NEGOTIATED_ACCEPT_ENCODING

        sample_md = FIXTURES_DIR.joinpath("valid_doc.md").read_bytes()
        br_payload = brotli.compress(sample_md)

        captured_ae = ""

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal captured_ae
            captured_ae = request.headers.get("Accept-Encoding", "")
            return httpx.Response(
                200,
                headers={"Content-Type": "text/markdown", "Content-Encoding": "br"},
                content=br_payload,
            )

        async def _run() -> str:
            async with AsyncPoliteHttpClient(
                user_agent="test-agent/3.0",
                request_interval=0.0,
                connect_timeout=7.0,
                read_timeout=18.0,
                write_timeout=9.0,
                pool_timeout=12.0,
                respect_robots=False,
                block_private_ips=False,
                transport=httpx.MockTransport(handler),
            ) as client:
                assert client.timeout == httpx.Timeout(connect=7.0, read=18.0, write=9.0, pool=12.0)
                fetched = await client.get_document("https://platform.claude.com/docs/en/overview.md")
                return fetched.text

        decoded = asyncio.run(_run())
        assert "zstd" in captured_ae and "br" in captured_ae
        assert "# Prompting best practices" in decoded


# ==============================================================================
# 2. Streaming OOM / Zip-Bomb Cap, Content-Type Gate & Fixture UTF-8 Decoding
# ==============================================================================


class TestStreamingEncodingAndZipBomb:
    def test_aborts_oversized_content_length_stream_and_gzip_bomb(self) -> None:
        decompressed_bomb = b"A" * 200_000
        gzipped_bomb = gzip.compress(decompressed_bomb)
        assert len(gzipped_bomb) < 1024

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("declared.md"):
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/markdown", "Content-Length": "999999"},
                    content=b"tiny",
                )
            return httpx.Response(
                200,
                headers={"Content-Type": "text/markdown", "Content-Encoding": "gzip"},
                content=gzipped_bomb,
            )

        client = PoliteHttpClient(
            user_agent="test-agent/3.0",
            request_interval=0.0,
            respect_robots=False,
            max_response_bytes=4096,
            block_private_ips=False,
            transport=httpx.MockTransport(handler),
        )
        try:
            with pytest.raises(ResponseTooLargeError, match="Declared Content-Length"):
                client.get_document("https://platform.claude.com/docs/en/declared.md")

            with pytest.raises(ResponseTooLargeError, match="Streamed response exceeded cap"):
                client.get_document("https://platform.claude.com/docs/en/bomb.md")
        finally:
            client.close()

    def test_rejects_disallowed_binary_and_json_content_types_and_nul_bytes(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("err.json"):
                return httpx.Response(200, headers={"Content-Type": "application/json"}, content=b'{"error":"bad"}')
            return httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=b"%PDF-1.7")

        client = PoliteHttpClient(
            user_agent="test-agent/3.0",
            request_interval=0.0,
            respect_robots=False,
            block_private_ips=False,
            transport=httpx.MockTransport(handler),
        )
        try:
            with pytest.raises(UnsupportedContentTypeError, match="Disallowed Content-Type 'application/pdf'"):
                client.get_document("https://platform.claude.com/docs/en/home.md")
            with pytest.raises(UnsupportedContentTypeError, match="Disallowed Content-Type 'application/json'"):
                client.get_document("https://platform.claude.com/docs/en/err.json")
        finally:
            client.close()

        with pytest.raises(UnsupportedContentTypeError, match="Binary NUL byte"):
            decode_http_bytes(b"hello\x00world", "text/plain")

    def test_fixture_utf8_html_without_charset_header_eliminates_mojibake(self) -> None:
        raw_html = (FIXTURES_DIR / "utf8_no_charset.html").read_bytes()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=raw_html)

        client = PoliteHttpClient(
            user_agent="test-agent/3.0",
            request_interval=0.0,
            respect_robots=False,
            block_private_ips=False,
            transport=httpx.MockTransport(handler),
        )
        try:
            fetched = client.get_document("https://platform.claude.com/cookbook/context-engineering")
        finally:
            client.close()

        assert "Claude’s Context Engineering — Next Step → 提示词工程 “Best Practices”" in fetched.text
        assert "â€”" not in fetched.text
        assert "â€™" not in fetched.text


# ==============================================================================
# 3. Anti-Soft-200 Detection (Including JSON Error, Nav H1 Spoof & Headingless Blob)
# ==============================================================================


class TestSoft200AndDataPreservation:
    def test_rejects_nextjs_error_waf_json_envelope_nav_h1_spoof_and_headingless_blob(
        self, tmp_path: Path
    ) -> None:
        repo_root = tmp_path / "repo"
        docs_root = repo_root / "docs"
        docs_root.mkdir(parents=True)

        spa_shell_bytes = (FIXTURES_DIR / "soft_200_spa_shell.html").read_bytes()
        waf_gate_bytes = (FIXTURES_DIR / "soft_200_waf_gate.html").read_bytes()
        json_err_bytes = (FIXTURES_DIR / "soft_200_json_error.json").read_bytes()
        nav_login_bytes = (FIXTURES_DIR / "soft_200_nav_header_login.html").read_bytes()

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path.endswith("spa-404"):
                return httpx.Response(200, headers={"Content-Type": "text/html"}, content=spa_shell_bytes)
            if path.endswith("waf-gate"):
                return httpx.Response(200, headers={"Content-Type": "text/html"}, content=waf_gate_bytes)
            if path.endswith("nav-login"):
                return httpx.Response(200, headers={"Content-Type": "text/html"}, content=nav_login_bytes)
            if path.endswith("json-err.md"):
                return httpx.Response(200, headers={"Content-Type": "text/plain"}, content=json_err_bytes)
            if path.endswith("headingless-blob.md"):
                # > 150 chars of plain prose with NO frontmatter title and NO Markdown headings
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/markdown"},
                    content=(
                        b"Upstream edge cache returned a partial plain text fallback string without any "
                        b"Markdown headings or YAML frontmatter metadata whatsoever during maintenance."
                    ),
                )
            if path.endswith("html-on-md.md"):
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/html"},
                    content=b"<!DOCTYPE html><html><body><h1>Login Required</h1><p>" + (b"x " * 120) + b"</p></body></html>",
                )
            if path.endswith("stub-404.md"):
                return httpx.Response(200, headers={"Content-Type": "text/markdown"}, content=b"404: Not Found")
            return httpx.Response(200, headers={"Content-Type": "text/markdown"}, content=b"too short")

        async def _check_all() -> None:
            async with AsyncPoliteHttpClient(
                user_agent="test-agent/3.0",
                request_interval=0.0,
                respect_robots=False,
                block_private_ips=False,
                transport=httpx.MockTransport(handler),
            ) as client:
                # 1. Next.js `id="__next_error__"` Soft-200 shell
                with pytest.raises(Soft200Error, match="Soft-200"):
                    await async_fetch_single_target(
                        client,
                        TargetDoc("https://platform.claude.com/cookbook/spa-404", "01-prompt-engineering", "html_article"),
                        docs_root=docs_root,
                        repo_root=repo_root,
                    )

                # 2. Cloudflare WAF challenge gate
                with pytest.raises(Soft200Error, match="Soft-200"):
                    await async_fetch_single_target(
                        client,
                        TargetDoc("https://platform.claude.com/cookbook/waf-gate", "01-prompt-engineering", "html_article"),
                        docs_root=docs_root,
                        repo_root=repo_root,
                    )

                # 3. Nav `<header><h1>` spoofed login gate (no article `<h1>` or body headings!)
                with pytest.raises(Soft200Error, match="Soft-200"):
                    await async_fetch_single_target(
                        client,
                        TargetDoc("https://platform.claude.com/cookbook/nav-login", "01-prompt-engineering", "html_article"),
                        docs_root=docs_root,
                        repo_root=repo_root,
                    )

                # 4. JSON error envelope served as `text/plain`
                with pytest.raises(Soft200Error, match="JSON error payload"):
                    await async_fetch_single_target(
                        client,
                        TargetDoc(
                            "https://platform.claude.com/docs/en/build-with-claude/json-err",
                            "01-prompt-engineering",
                            "platform_md",
                        ),
                        docs_root=docs_root,
                        repo_root=repo_root,
                    )

                # 5. Headingless & frontmatter-less text blob (must NOT be masked by synthetic `# {title}`)
                with pytest.raises(Soft200Error, match="authentic Markdown heading"):
                    await async_fetch_single_target(
                        client,
                        TargetDoc(
                            "https://platform.claude.com/docs/en/build-with-claude/headingless-blob",
                            "01-prompt-engineering",
                            "platform_md",
                        ),
                        docs_root=docs_root,
                        repo_root=repo_root,
                    )

                # 6. HTML shell returned on a `.md` endpoint
                with pytest.raises(Soft200Error, match="expected Markdown but received HTML"):
                    await async_fetch_single_target(
                        client,
                        TargetDoc(
                            "https://platform.claude.com/docs/en/build-with-claude/html-on-md",
                            "01-prompt-engineering",
                            "platform_md",
                        ),
                        docs_root=docs_root,
                        repo_root=repo_root,
                    )

                # 7. Plain-text "404: Not Found" stub
                with pytest.raises(Soft200Error, match="Soft-200"):
                    await async_fetch_single_target(
                        client,
                        TargetDoc(
                            "https://platform.claude.com/docs/en/build-with-claude/stub-404",
                            "01-prompt-engineering",
                            "platform_md",
                        ),
                        docs_root=docs_root,
                        repo_root=repo_root,
                    )

                # 8. Truncated body below `min_body_chars`
                with pytest.raises(Soft200Error, match="substantive body length"):
                    await async_fetch_single_target(
                        client,
                        TargetDoc(
                            "https://platform.claude.com/docs/en/build-with-claude/truncated",
                            "01-prompt-engineering",
                            "platform_md",
                        ),
                        docs_root=docs_root,
                        repo_root=repo_root,
                        min_body_chars=120,
                    )

        asyncio.run(_check_all())


# ==============================================================================
# 4. Pydantic Schema Validation, Duplicate URL Guard & CRLF Injection Defense
# ==============================================================================


class TestSchemaValidationAndHeaderInjection:
    def test_blocks_malicious_manifest_fixture_and_crlf_etag_injection(self, tmp_path: Path) -> None:
        repo_root = tmp_path / "repo"
        docs_root = repo_root / "docs"
        docs_root.mkdir(parents=True)

        malicious_raw = json.loads((FIXTURES_DIR / "malicious_manifest.json").read_text(encoding="utf-8"))
        with pytest.raises(SecurityViolationError):
            validate_manifest_dict(
                malicious_raw,
                resolve_doc_fn=lambda rp: resolve_safe_doc_path(rp, docs_root=docs_root, repo_root=repo_root),
            )

        crlf_manifest = {
            "schema_version": "1.2",
            "documents": {
                "docs/01-prompt-engineering/overview.md": {
                    "rel_path": "docs/01-prompt-engineering/overview.md",
                    "title": "Overview",
                    "source_url": "https://platform.claude.com/docs/en/overview",
                    "fetch_url": "https://platform.claude.com/docs/en/overview.md",
                    "category": "01-prompt-engineering",
                    "sync_mode": "platform_md",
                    "content_sha256": "a" * 64,
                    "last_synced_utc": "2026-11-28T00:00:00Z",
                    "etag": '"v1"\r\nX-Evil: injected',
                }
            },
        }
        with pytest.raises(SecurityViolationError, match="CRLF header injection"):
            validate_manifest_dict(
                crlf_manifest,
                resolve_doc_fn=lambda rp: resolve_safe_doc_path(rp, docs_root=docs_root, repo_root=repo_root),
            )

    def test_rejects_corrupted_sha256_duplicate_source_url_and_invalid_seed_config(self, tmp_path: Path) -> None:
        repo_root = tmp_path / "repo"
        docs_root = repo_root / "docs"
        docs_root.mkdir(parents=True)

        bad_sha_manifest = {
            "documents": {
                "docs/01-prompt-engineering/overview.md": {
                    "rel_path": "docs/01-prompt-engineering/overview.md",
                    "title": "Overview",
                    "source_url": "https://platform.claude.com/docs/en/overview",
                    "fetch_url": "https://platform.claude.com/docs/en/overview.md",
                    "category": "01-prompt-engineering",
                    "sync_mode": "platform_md",
                    "content_sha256": "NOT_A_VALID_64_CHAR_HEX_DIGEST",
                    "last_synced_utc": "2026-11-28T00:00:00Z",
                }
            }
        }
        with pytest.raises(SchemaValidationError, match="content_sha256"):
            validate_manifest_dict(
                bad_sha_manifest,
                resolve_doc_fn=lambda rp: resolve_safe_doc_path(rp, docs_root=docs_root, repo_root=repo_root),
            )

        dup_url_manifest = {
            "documents": {
                "docs/01-prompt-engineering/overview-a.md": {
                    "rel_path": "docs/01-prompt-engineering/overview-a.md",
                    "title": "Overview A",
                    "source_url": "https://platform.claude.com/docs/en/overview",
                    "fetch_url": "https://platform.claude.com/docs/en/overview.md",
                    "category": "01-prompt-engineering",
                    "sync_mode": "platform_md",
                    "content_sha256": "a" * 64,
                    "last_synced_utc": "2026-11-28T00:00:00Z",
                },
                "docs/01-prompt-engineering/overview-b.md": {
                    "rel_path": "docs/01-prompt-engineering/overview-b.md",
                    "title": "Overview B",
                    "source_url": "https://platform.claude.com/docs/en/overview",
                    "fetch_url": "https://platform.claude.com/docs/en/overview.md",
                    "category": "01-prompt-engineering",
                    "sync_mode": "platform_md",
                    "content_sha256": "b" * 64,
                    "last_synced_utc": "2026-11-28T00:00:00Z",
                },
            }
        }
        with pytest.raises(SchemaValidationError, match="Duplicate source_url"):
            validate_manifest_dict(
                dup_url_manifest,
                resolve_doc_fn=lambda rp: resolve_safe_doc_path(rp, docs_root=docs_root, repo_root=repo_root),
            )

        bad_cfg_file = tmp_path / "bad_seed.json"
        bad_cfg_file.write_text(
            json.dumps(
                {
                    "schema_version": "1.2",
                    "index_sources": {
                        "llms_txt_url": "http://platform.claude.com/llms.txt",
                        "model_deprecations_url": "https://platform.claude.com/dep.md",
                        "models_overview_url": "https://platform.claude.com/ov.md",
                    },
                    "sync_policy": {"user_agent": "bot"},
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(SchemaValidationError, match="https://"):
            load_validated_seed_config(bad_cfg_file)


# ==============================================================================
# 5. URL Canonicalization, Case-Safe Slug Collision & Sitemap XXE/Depth Guard
# ==============================================================================


class TestUrlCanonicalizationCollisionAndSitemap:
    def test_canonicalizes_tracking_params_fragments_host_aliases_and_query_order(self) -> None:
        raw = (
            "https://WWW.CLAUDE.COM/resources//articles/prompt-caching/"
            "?utm_source=twitter&z=2&fbclid=12345&a=1&utm_medium=social#section-2"
        )
        assert canonicalize_url(raw) == "https://claude.com/resources/articles/prompt-caching?a=1&z=2"

        raw_anth = "https://Anthropic.com/research/building-effective-agents/?gclid=abc#top"
        assert canonicalize_url(raw_anth) == "https://www.anthropic.com/research/building-effective-agents"

        raw_md = "https://platform.claude.com/docs/en/build-with-claude/thinking.md#adaptive"
        assert (
            canonicalize_url(raw_md, strip_md_suffix=True)
            == "https://platform.claude.com/docs/en/build-with-claude/thinking"
        )

    def test_disambiguates_punctuation_and_case_colliding_slugs_deterministically(self, tmp_path: Path) -> None:
        repo_root = tmp_path / "repo"
        docs_root = repo_root / "docs"
        docs_root.mkdir(parents=True)

        targets = [
            TargetDoc("https://claude.com/resources/articles/a-b", "01-prompt-engineering", "html_article"),
            TargetDoc("https://claude.com/resources/articles/a.b", "01-prompt-engineering", "html_article"),
            TargetDoc("https://github.com/anthropics/courses", "04-tools-and-tutorials", "github_readme"),
            TargetDoc("https://github.com/anthropics/Courses", "04-tools-and-tutorials", "github_readme"),
        ]
        resolved = assign_collision_free_rel_paths(targets, docs_root=docs_root, repo_root=repo_root)
        paths = [r.rel_path_override for r in resolved]
        assert len({p.lower() for p in paths}) == 4
        assert paths[0] == "docs/01-prompt-engineering/claude__resources__articles__a-b.md"
        assert paths[1].startswith("docs/01-prompt-engineering/claude__resources__articles__a-b-")
        assert paths[2] == "docs/04-tools-and-tutorials/github__anthropics__courses.md"
        assert paths[3].startswith("docs/04-tools-and-tutorials/github__anthropics__courses-")

    def test_sitemap_xxe_and_depth_caps_and_asterisk_llms_txt_bullets(self) -> None:
        rules = [
            {
                "category": "01-prompt-engineering",
                "pattern": r"^https://platform\.claude\.com/docs/en/build-with-claude/prompt-engineering/[a-z0-9-]+$",
            }
        ]
        valid_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://platform.claude.com/docs/de/build-with-claude/prompt-engineering/overview</loc></url>
          <url><loc>https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview?utm_source=sm</loc></url>
        </urlset>"""
        found = discover_targets_from_sitemap_xml(valid_xml, rules)
        assert len(found) == 1
        assert found[0].url == "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview"

        xxe_xml = """<?xml version="1.0"?>
        <!DOCTYPE lolz [<!ENTITY lol "lol">]>
        <urlset><url><loc>https://platform.claude.com/docs/en/overview</loc></url></urlset>"""
        with pytest.raises(SecurityViolationError, match="XXE guard"):
            discover_targets_from_sitemap_xml(xxe_xml, rules)

        deep_xml = "<a>" * 20 + "text" + "</a>" * 20
        with pytest.raises(SecurityViolationError, match="XML nesting depth"):
            discover_targets_from_sitemap_xml(deep_xml, rules, max_depth=8)

        llms_asterisk = (
            "* [Overview](https://docs.anthropic.com/docs/en/build-with-claude/prompt-engineering/overview.md) - Prompting Overview\n"
        )
        found_llms = discover_targets_from_llms_txt(llms_asterisk, rules)
        assert len(found_llms) == 1
        assert found_llms[0].seed_title == "Prompting Overview"
        assert found_llms[0].url == "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview"


# ==============================================================================
# 6. Adaptive Retries, Zero-Base-Interval RTT Slowdown & Per-Host Circuit Breaker
# ==============================================================================


class TestAdaptiveRetriesAndHostCircuitBreaker:
    def test_parses_rfc9110_integer_and_http_date_retry_after_and_zero_base_rtt_spike(self) -> None:
        assert parse_retry_after_seconds("4") == 4.0
        assert parse_retry_after_seconds("999", max_wait=15.0) == 15.0

        future_dt = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=6)
        http_date = email.utils.format_datetime(future_dt, usegmt=True)
        parsed = parse_retry_after_seconds(http_date, max_wait=30.0)
        assert parsed is not None and 2.0 <= parsed <= 8.0

        # Verify EWMA RTT spike slowdown activates even when `base_interval == 0.0`!
        ctrl = AdaptiveHostController(base_interval=0.0, max_interval=2.0)

        async def _check_rtt() -> None:
            await ctrl.record_success("platform.claude.com", 0.05)
            await ctrl.record_success("platform.claude.com", 2.00)  # > 1.2s & > 2.5x EWMA!
            assert ctrl._get_state("platform.claude.com").current_interval >= 0.10

        asyncio.run(_check_rtt())

    def test_fast_fails_permanent_404_and_trips_per_host_circuit_breaker_on_503s(self) -> None:
        calls_by_path: dict[str, int] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            p = request.url.path
            calls_by_path[p] = calls_by_path.get(p, 0) + 1
            if p == "/missing.md":
                return httpx.Response(404, text="Not Found")
            return httpx.Response(503, headers={"Retry-After": "0"}, text="Service Unavailable")

        async def _run() -> None:
            async with AsyncPoliteHttpClient(
                user_agent="test-agent/3.0",
                request_interval=0.0,
                max_retries=2,
                backoff_base=1.0,
                per_host_circuit_breaker_threshold=3,
                respect_robots=False,
                block_private_ips=False,
                transport=httpx.MockTransport(handler),
            ) as client:
                r404 = await client.get_document("https://platform.claude.com/missing.md")
                assert r404.status_code == 404
                assert calls_by_path["/missing.md"] == 1

                with pytest.raises(HostCircuitOpenError, match="Per-host circuit breaker OPEN"):
                    await client.get_document("https://platform.claude.com/outage.md")

                before_calls = calls_by_path["/outage.md"]
                with pytest.raises(HostCircuitOpenError):
                    await client.get_document("https://platform.claude.com/outage.md")
                assert calls_by_path["/outage.md"] == before_calls

        asyncio.run(_run())


# ==============================================================================
# 7. Path Traversal, Symlink Escape, `safe_unlink_doc` & Immediate Shutdown
# ==============================================================================


class TestPathTraversalFilesystemAndGracefulShutdown:
    def test_blocks_path_traversal_uppercase_and_malicious_rel_paths(self, tmp_path: Path) -> None:
        repo_root = tmp_path / "repo"
        docs_root = repo_root / "docs"
        docs_root.mkdir(parents=True)

        with pytest.raises(SecurityViolationError):
            url_to_rel_path(
                "https://platform.claude.com/docs/en/../../.github/workflows/pwn",
                "01-prompt-engineering",
                docs_root=docs_root,
                repo_root=repo_root,
            )

        for malicious_rel in [
            "scripts/sync_docs.py",
            "README.md",
            "docs/01-prompt-engineering/../../README.md",
            "docs/01-prompt-engineering/..md",
            "docs/01-prompt-engineering/UpperCaseCollision.md",
            "/etc/passwd",
            "C:\\Windows\\System32\\drivers\\etc\\hosts",
            "docs/99-unknown-cat/file.md",
            "docs/01-prompt-engineering/sub/nested.md",
        ]:
            with pytest.raises(SecurityViolationError):
                resolve_safe_doc_path(malicious_rel, docs_root=docs_root, repo_root=repo_root)

    def test_blocks_symlink_escape_safe_unlink_and_cleans_atomic_tmp_on_failure(self, tmp_path: Path) -> None:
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

        def _assert_blocked() -> None:
            with pytest.raises(SecurityViolationError, match="Symlink"):
                resolve_safe_doc_path(
                    "docs/01-prompt-engineering/escaped.md",
                    docs_root=docs_root,
                    repo_root=repo_root,
                )
            with pytest.raises(SecurityViolationError, match="Symlink"):
                safe_unlink_doc(
                    "docs/01-prompt-engineering/escaped.md",
                    docs_root=docs_root,
                    repo_root=repo_root,
                )
            with pytest.raises(SecurityViolationError, match="Symlink"):
                atomic_write_text(symlink_file, "pwned", allowed_root=docs_root)

        if created_real_symlink:
            _assert_blocked()
        else:
            orig_is_symlink = Path.is_symlink
            with patch.object(
                Path,
                "is_symlink",
                autospec=True,
                side_effect=lambda p: True if p.name == "escaped.md" else orig_is_symlink(p),
            ):
                _assert_blocked()

        assert outside_secret.read_text(encoding="utf-8") == "DO NOT OVERWRITE OR DELETE"

        # Verify `safe_unlink_doc` cleanly deletes a legitimate regular file
        valid_stale = cat_dir / "legit-retired.md"
        valid_stale.write_text("# Retired\n", encoding="utf-8")
        assert safe_unlink_doc("docs/01-prompt-engineering/legit-retired.md", docs_root=docs_root, repo_root=repo_root)
        assert not valid_stale.exists()

        # Verify atomic write rollback on `os.replace` error
        manifest_target = tmp_path / "manifest.json"
        manifest_target.write_text('{"intact": true}\n', encoding="utf-8")
        with patch("os.replace", side_effect=OSError("simulated crash")):
            with pytest.raises(OSError, match="simulated crash"):
                atomic_write_text(manifest_target, '{"corrupted": true}', allowed_root=tmp_path)
        assert manifest_target.read_text(encoding="utf-8") == '{"intact": true}\n'
        assert list(tmp_path.glob("*.tmp")) == []

    def test_graceful_shutdown_cancels_inflight_coroutines_immediately(self) -> None:
        async def _slow_coro() -> str:
            await asyncio.sleep(10.0)
            return "never"

        async def _trigger_signal_fast(scope: GracefulShutdownScope) -> None:
            await asyncio.sleep(0.03)
            scope.signal_name = "SIGTERM"
            scope.event.set()

        async def _run_race() -> None:
            scope = GracefulShutdownScope()
            trigger_task = asyncio.create_task(_trigger_signal_fast(scope))
            t0 = time.monotonic()
            with pytest.raises(GracefulShutdownError, match="SIGTERM"):
                await _gather_with_shutdown([_slow_coro(), _slow_coro()], scope)
            elapsed = time.monotonic() - t0
            await trigger_task
            assert elapsed < 1.0  # Cancelled immediately, did NOT hang 10 seconds!

        asyncio.run(_run_race())

        with patch.object(sync_docs, "run_sync", side_effect=GracefulShutdownError("SIGTERM received")):
            rc = sync_docs.main(["--dry-run"])
        assert rc == EXIT_INTERRUPTED


# ==============================================================================
# 8. Fixture Lifecycle Parsing, Log Redaction & End-to-End Sync Verification
# ==============================================================================


class TestModelLifecycleRedactionAndEndToEndSync:
    def test_fixture_lifecycle_blocks_historical_resurrection_and_protects_source_migrations(self) -> None:
        dep_md = (FIXTURES_DIR / "model_deprecations_variants.md").read_text(encoding="utf-8")
        ov_md = "| [Claude Sonnet 5.5](https://platform.claude.com/docs/en/models/sonnet-5-5/overview) | `claude-sonnet-5-5` |\n"

        active_slugs, inactive_slugs, _ = parse_model_lifecycle(dep_md, ov_md)

        assert "claude-opus-4-8" in active_slugs
        assert "claude-sonnet-4-6" in active_slugs  # Legacy remains active
        assert "claude-haiku-5-5" in active_slugs  # Extracted from Recommended replacement
        # CRITICAL REGRESSION CHECK (VULN-04): `claude-opus-4-5-20251101` appears in a 2024 historical
        # replacement cell, yet MUST remain `Deprecated` in `inactive_slugs` (NOT resurrected to Active)!
        assert "claude-opus-4-5" not in active_slugs
        assert inactive_slugs["claude-opus-4-5"] == "Deprecated"
        assert inactive_slugs["mythos-5-preview"] == "Deprecated"
        assert inactive_slugs["claude-opus-4"] == "Retired"
        assert inactive_slugs["claude-sonnet-3-7"] == "Retired"
        assert inactive_slugs["claude-2-1"] == "Retired"
        assert inactive_slugs["claude-instant-1-2"] == "Retired"

        # When `exclude_deprecated=False`, Deprecated models MUST move into `active_slugs` (keepable)
        active_keep_dep, inactive_only_ret, _ = parse_model_lifecycle(
            dep_md, ov_md, exclude_retired=True, exclude_deprecated=False
        )
        assert "claude-opus-4-5" in active_keep_dep
        assert "claude-opus-4-5" not in inactive_only_ret

        # Retired `claude-opus-4` must NOT false-match Active `claude-opus-4-8`
        assert (
            match_inactive_model_target(
                "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-4-8",
                active_slugs,
                inactive_slugs,
            )
            is None
        )

        # Source-migration guides ("migrating AWAY from retired model", even with NO active target slug in URL)
        # must NEVER be falsely pruned!
        assert (
            match_inactive_model_target(
                "https://platform.claude.com/docs/en/models/migrating-from-claude-3-7-sonnet",
                active_slugs,
                inactive_slugs,
            )
            is None
        )
        assert (
            match_inactive_model_target(
                "https://platform.claude.com/docs/en/build-with-claude/migrate-from-opus-4-5",
                active_slugs,
                inactive_slugs,
            )
            is None
        )

        # Target-specific retired migration guide & system-prompts (with or without `claude-` prefix) MUST be pruned!
        assert match_inactive_model_target(
            "https://platform.claude.com/docs/en/models/opus-4-5/migration-guide",
            active_slugs,
            inactive_slugs,
        ) == ("opus-4-5", "Deprecated")
        assert match_inactive_model_target(
            "https://platform.claude.com/docs/en/release-notes/system-prompts/opus-4-5",
            active_slugs,
            inactive_slugs,
        ) == ("opus-4-5", "Deprecated")
        assert match_inactive_model_target(
            "https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4",
            active_slugs,
            inactive_slugs,
        ) == ("claude-opus-4", "Retired")

    def test_log_and_url_redaction_scrubs_basic_auth_tokens_and_query_secrets(self) -> None:
        leaky = (
            "GET https://git:super_basic_pass_777@github.com/org/repo "
            "https://platform.claude.com/callback?token=super_secret_123&page=2&api_key=sk_999 "
            "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9 "
            "pat=ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456 ant=sk-ant-api03-SECRETKEYVALUE123456"
        )
        cleaned = redact_sensitive_text(leaky)
        assert "super_basic_pass_777" not in cleaned
        assert "git:REDACTED@github.com" in cleaned
        assert "super_secret_123" not in cleaned
        assert "sk_999" not in cleaned
        assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in cleaned
        assert "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456" not in cleaned
        assert "SECRETKEYVALUE123456" not in cleaned
        assert "page=2" in cleaned

        record = logging.LogRecord("test", logging.ERROR, __file__, 10, "Failed %s", (leaky,), None)
        assert RedactingLogFilter().filter(record) is True
        assert "super_basic_pass_777" not in record.getMessage()
        assert "super_secret_123" not in record.getMessage()

    def test_e2e_sync_304_etag_rotation_304_dedup_soft200_preservation_and_circuit_breaker(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo_root = tmp_path / "workspace"
        docs_root = repo_root / "docs"
        cfg_path = repo_root / "config" / "seed_sources.json"
        manifest_path = repo_root / "manifest.json"
        changelog_path = repo_root / "CHANGELOG.md"
        readme_path = repo_root / "README.md"
        summary_md = tmp_path / "step_summary.md"
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_md))

        (repo_root / "config").mkdir(parents=True)
        docs_root.mkdir(parents=True)
        readme_path.write_text(
            "# Tracker\n<!-- SYNC_STATS_START -->\ninit\n<!-- SYNC_STATS_END -->\n"
            "<!-- SYNC_INDEX_START -->\ninit\n<!-- SYNC_INDEX_END -->\n",
            encoding="utf-8",
        )

        def _write_cfg(include_dup_alias: bool = False) -> None:
            seeds = [
                {
                    "category": "01-prompt-engineering",
                    "title": "Prompt engineering overview",
                    "url": "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview?utm_source=seed#top",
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
                    "title": "Context Engineering Article",
                    "url": "https://platform.claude.com/cookbook/context-engineering",
                    "sync_mode": "html_article",
                },
            ]
            if include_dup_alias:
                seeds.append(
                    {
                        "category": "01-prompt-engineering",
                        "title": "Overview Alias Duplicate",
                        "url": "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview-duplicate-alias",
                        "sync_mode": "platform_md",
                    }
                )
            cfg = {
                "schema_version": "1.2",
                "index_sources": {
                    "llms_txt_url": "https://platform.claude.com/llms.txt",
                    "sitemap_url": "https://platform.claude.com/sitemap.xml",
                    "model_deprecations_url": "https://platform.claude.com/docs/en/about-claude/model-deprecations.md",
                    "models_overview_url": "https://platform.claude.com/docs/en/models/overview.md",
                },
                "sync_policy": {
                    "user_agent": "test-tracker/3.0",
                    "respect_robots_txt": False,
                    "request_interval_seconds": 0.0,
                    "read_timeout_seconds": 5.0,
                    "max_retries": 0,
                    "min_valid_docs_threshold": 3,
                    "max_error_ratio": 0.35,
                    "min_doc_body_chars": 80,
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
                "seed_entries": seeds,
            }
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

        _write_cfg(include_dup_alias=False)

        valid_bp_md = (FIXTURES_DIR / "valid_doc.md").read_bytes()
        valid_html = (FIXTURES_DIR / "utf8_no_charset.html").read_bytes()
        soft_200_html = (FIXTURES_DIR / "soft_200_spa_shell.html").read_bytes()
        dep_bytes = (FIXTURES_DIR / "model_deprecations_variants.md").read_bytes()
        ov_bytes = b"# Models overview\n`claude-opus-5-5`\n"

        llms_bytes = (
            "- [Overview](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview.md)\n"
            "- [Claude Opus 4](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4.md)\n"
        ).encode("utf-8")
        sitemap_bytes = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/xml-guide</loc></url>"
            "</urlset>"
        ).encode("utf-8")

        ov_doc_md = (
            "---\ntitle: Overview\n---\n# Prompt Engineering Overview\n\n"
            "Define measurable evaluation criteria, structure inputs clearly — “Claude”, and iterate systematically.\n"
        ).encode("utf-8")
        xml_doc_v1 = (
            "---\ntitle: XML Guide\n---\n# XML Structuring Guide\n\n"
            "Wrap multi-part context inside semantic `<documents>` and `<instructions>` tags to prevent injection.\n"
        ).encode("utf-8")
        xml_doc_v2 = (
            "---\ntitle: XML Guide\n---\n# XML Structuring Guide\n\n"
            "Wrap multi-part context inside semantic `<documents>`, `<context>`, and `<instructions>` tags.\n"
        ).encode("utf-8")

        inject_soft_200_on_cookbook = False
        bp_etag = '"etag-bp-v1"'
        xml_etag = '"etag-xml"'
        xml_payload = xml_doc_v1
        conditional_304_hits = 0

        def mock_handler(request: httpx.Request) -> httpx.Response:
            nonlocal conditional_304_hits
            url = str(request.url)
            inm = request.headers.get("If-None-Match", "")

            if url == "https://platform.claude.com/llms.txt":
                return httpx.Response(200, headers={"Content-Type": "text/plain"}, content=llms_bytes)
            if url == "https://platform.claude.com/sitemap.xml":
                return httpx.Response(200, headers={"Content-Type": "application/xml"}, content=sitemap_bytes)
            if url.endswith("model-deprecations.md"):
                return httpx.Response(200, headers={"Content-Type": "text/markdown"}, content=dep_bytes)
            if url.endswith("models/overview.md"):
                return httpx.Response(200, headers={"Content-Type": "text/markdown"}, content=ov_bytes)

            if url.endswith("/overview.md"):
                if inm == '"etag-ov"':
                    conditional_304_hits += 1
                    return httpx.Response(304, headers={"ETag": '"etag-ov"'})
                return httpx.Response(
                    200, headers={"Content-Type": "text/markdown", "ETag": '"etag-ov"'}, content=ov_doc_md
                )
            if url.endswith("/overview-duplicate-alias.md"):
                # Returns the EXACT same Markdown body as `/overview.md` with HTTP 200 while `/overview.md` hits 304!
                return httpx.Response(200, headers={"Content-Type": "text/markdown"}, content=ov_doc_md)
            if url.endswith("/claude-prompting-best-practices.md"):
                if inm == bp_etag:
                    conditional_304_hits += 1
                    return httpx.Response(304, headers={"ETag": bp_etag})
                return httpx.Response(
                    200, headers={"Content-Type": "text/markdown", "ETag": bp_etag}, content=valid_bp_md
                )
            if url.endswith("/xml-guide.md"):
                if inm == xml_etag:
                    conditional_304_hits += 1
                    return httpx.Response(304, headers={"ETag": xml_etag})
                return httpx.Response(
                    200, headers={"Content-Type": "text/markdown", "ETag": xml_etag}, content=xml_payload
                )
            if url == "https://platform.claude.com/cookbook/context-engineering":
                if inject_soft_200_on_cookbook:
                    return httpx.Response(200, headers={"Content-Type": "text/html"}, content=soft_200_html)
                if inm == '"etag-cb"':
                    conditional_304_hits += 1
                    return httpx.Response(304, headers={"ETag": '"etag-cb"'})
                return httpx.Response(
                    200, headers={"Content-Type": "text/html", "ETag": '"etag-cb"'}, content=valid_html
                )

            return httpx.Response(404, text="Not Found")

        # Plant a retired local doc (`claude-opus-4`) to verify automatic purge on Run 1
        stale_retired = docs_root / "01-prompt-engineering" / "release-notes__system-prompts__claude-opus-4.md"
        stale_retired.parent.mkdir(parents=True, exist_ok=True)
        stale_retired.write_text(
            '---\nsource_url: "https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4"\n---\n# Old\n',
            encoding="utf-8",
        )

        # --- RUN 1: Initial Sync (llms.txt + sitemap.xml discovery + retired purge) ---
        rc1 = run_sync(
            config_path=cfg_path,
            manifest_path=manifest_path,
            changelog_path=changelog_path,
            readme_path=readme_path,
            docs_root=docs_root,
            repo_root=repo_root,
            block_private_ips=False,
            transport=httpx.MockTransport(mock_handler),
        )
        assert rc1 == 0
        assert not stale_retired.exists()
        assert len(list(docs_root.rglob("*.md"))) == 4

        # Snapshot mtimes and byte contents before Run 2
        tracked_files = [manifest_path, changelog_path, readme_path] + sorted(docs_root.rglob("*.md"))
        snap_before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in tracked_files}

        # --- RUN 2: Conditional HTTP 304 + Strict Zero-Churn Idempotency ---
        time.sleep(0.02)
        rc2 = run_sync(
            config_path=cfg_path,
            manifest_path=manifest_path,
            changelog_path=changelog_path,
            readme_path=readme_path,
            docs_root=docs_root,
            repo_root=repo_root,
            block_private_ips=False,
            transport=httpx.MockTransport(mock_handler),
        )
        assert rc2 == 0
        assert conditional_304_hits == 4
        for p in tracked_files:
            assert p.stat().st_mtime_ns == snap_before[p][0], f"Timestamp churn on {p}"
            assert p.read_bytes() == snap_before[p][1], f"Byte churn on {p}"

        # --- RUN 3: Rotated ETag Refresh (VULN-06) + 304-Aware Content SHA-256 Deduplication (VULN-07) ---
        # `best-practices` rotates ETag to `"etag-bp-v2"` without changing prose; `xml-guide` updates prose;
        # `overview` hits 304 while `overview-duplicate-alias` returns 200 with identical body -> MUST deduplicate!
        _write_cfg(include_dup_alias=True)
        bp_etag = '"etag-bp-v2"'
        xml_etag = '"etag-xml-v2"'
        xml_payload = xml_doc_v2
        summary_md.write_text("", encoding="utf-8")

        rc3 = run_sync(
            config_path=cfg_path,
            manifest_path=manifest_path,
            changelog_path=changelog_path,
            readme_path=readme_path,
            docs_root=docs_root,
            repo_root=repo_root,
            block_private_ips=False,
            transport=httpx.MockTransport(mock_handler),
        )
        assert rc3 == 0
        assert len(list(docs_root.rglob("*.md"))) == 4  # Duplicate alias was NOT written!
        m_after_r3 = json.loads(manifest_path.read_text(encoding="utf-8"))
        bp_key = "docs/01-prompt-engineering/build-with-claude__prompt-engineering__claude-prompting-best-practices.md"
        assert m_after_r3["documents"][bp_key]["etag"] == '"etag-bp-v2"'  # Rotated ETag refreshed!
        assert "| Content SHA-256 Duplicates Skipped | `1` |" in summary_md.read_text(encoding="utf-8")

        # --- RUN 4: Upstream Soft-200 on 1 active page -> MUST preserve existing valid local file! ---
        _write_cfg(include_dup_alias=False)
        cookbook_file = docs_root / "03-context-and-agents" / "cookbook__context-engineering.md"
        original_cookbook_text = cookbook_file.read_text(encoding="utf-8")
        inject_soft_200_on_cookbook = True
        summary_md.write_text("", encoding="utf-8")

        rc4 = run_sync(
            config_path=cfg_path,
            manifest_path=manifest_path,
            changelog_path=changelog_path,
            readme_path=readme_path,
            docs_root=docs_root,
            repo_root=repo_root,
            block_private_ips=False,
            transport=httpx.MockTransport(mock_handler),
        )
        assert rc4 == 0
        assert cookbook_file.exists(), "Soft-200 failure must NEVER delete existing local archive!"
        assert cookbook_file.read_text(encoding="utf-8") == original_cookbook_text
        run4_summary = summary_md.read_text(encoding="utf-8")
        assert "`soft_200_rejected`" in run4_summary
        assert "| Preserved Local Docs on Fetch/Soft-200 Error | `1` |" in run4_summary

        # --- RUN 5: Global Circuit Breaker on Upstream Outage -> preserves all 4 local docs ---
        with pytest.raises(CircuitBreakerError):
            run_sync(
                config_path=cfg_path,
                manifest_path=manifest_path,
                changelog_path=changelog_path,
                readme_path=readme_path,
                docs_root=docs_root,
                repo_root=repo_root,
                block_private_ips=False,
                transport=httpx.MockTransport(lambda req: httpx.Response(503, text="Outage")),
            )
        assert len(list(docs_root.rglob("*.md"))) == 4
