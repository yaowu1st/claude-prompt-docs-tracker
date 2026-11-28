#!/usr/bin/env python3
"""
Synchronize Anthropic (Claude) official Prompt Engineering, Adaptive/Extended Thinking,
Context Engineering, and Agent/Tool-Use documentation into local Markdown files.

Security, Reliability & Observability Architecture (v2.0):
1. Network AppSec Hardening (`PoliteHttpClient`):
   - Hop-by-hop manual redirect validation (`allow_redirects=False`, `max_redirects=5`).
   - Enforces HTTPS-only, standard port 443, trusted domain allowlist, DNS/socket public-IP SSRF
     validation (blocking loopback, RFC1918 private, link-local, metadata, multicast, reserved IPs),
     and per-hop `robots.txt` verification.
   - Bounded streaming downloads (`stream=True`) with `Content-Type` allowlist, `Content-Length`
     pre-check, hard byte cap (`max_response_bytes`), NUL-byte rejection, and strict UTF-8 decoding
     (eliminating `requests` RFC-2616 `ISO-8859-1` fallback Mojibake).
2. Concurrency & Filesystem Safety:
   - Per-origin double-checked locks on `_robots_cache` (preventing thread stampedes) and lock-free-sleep
     slot-reservation rate limiting per host.
   - Strict path containment (`Path.resolve().is_relative_to(docs_root)`) and symlink rejection on every
     path component for both writes and manifest-driven deletions.
   - Crash-safe atomic file writes (`NamedTemporaryFile` + `os.fsync` + `os.replace`).
3. Lifecycle Accuracy, Conditional Caching & Zero-Churn Idempotency:
   - Header-aware Markdown table parser for `model-deprecations.md` and `models/overview.md` with
     parser-drift circuit breaking and multi-model migration guide protection.
   - Supports HTTP conditional caching (`ETag` / `Last-Modified` -> `304 Not Modified`) and SHA-256
     on-disk integrity verification, guaranteeing zero dirty files when upstream content is unchanged.
   - Emits structured telemetry and Markdown reports to `$GITHUB_STEP_SUMMARY`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime as dt
import hashlib
import ipaddress
import json
import logging
import os
import random
import re
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.robotparser
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import requests
import yaml
from bs4 import BeautifulSoup, NavigableString, Tag

REPO_ROOT: Path = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH: Path = REPO_ROOT / "config" / "seed_sources.json"
DEFAULT_MANIFEST_PATH: Path = REPO_ROOT / "manifest.json"
DEFAULT_CHANGELOG_PATH: Path = REPO_ROOT / "CHANGELOG.md"
DEFAULT_README_PATH: Path = REPO_ROOT / "README.md"
DOCS_DIR: Path = REPO_ROOT / "docs"

DEFAULT_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "docs.anthropic.com",
        "platform.claude.com",
        "anthropic.com",
        "www.anthropic.com",
        "claude.com",
        "www.claude.com",
        "github.com",
        "raw.githubusercontent.com",
    }
)

ALLOWED_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "text/markdown",
        "text/x-markdown",
        "text/plain",
        "text/html",
        "application/xhtml+xml",
        "application/json",
        "application/xml",
        "text/xml",
    }
)

PROTECTED_CROSS_MODEL_SUFFIXES: tuple[str, ...] = (
    "/about-claude/models/migration-guide",
    "/about-claude/model-deprecations",
    "/models/overview",
    "/release-notes/system-prompts/overview",
    "/build-with-claude/extended-thinking",
    "/build-with-claude/prompt-engineering/overview",
    "/build-with-claude/prompt-engineering/claude-prompting-best-practices",
)

CATEGORY_LABELS: dict[str, str] = {
    "01-prompt-engineering": "Category 1: Prompt Engineering Core Methodology & System Prompts",
    "02-models-and-thinking": "Category 2: Model-Specific Prompting, Adaptive/Extended Thinking & Guardrails",
    "03-context-and-agents": "Category 3: Context Engineering, Prompt Caching, Agents & Tool Use",
    "04-tools-and-tutorials": "Category 4: Prompt Evaluation, Optimization Tools & Interactive Tutorials",
}

SAFE_FILENAME_RE: re.Pattern[str] = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,190}\.md$")
STREAM_CHUNK_SIZE: int = 65_536
ROBOTS_MAX_BYTES: int = 524_288
DEFAULT_MAX_RESPONSE_BYTES: int = 5 * 1024 * 1024  # 5 MiB

EXIT_SUCCESS: int = 0
EXIT_FATAL_ERROR: int = 1
EXIT_CIRCUIT_BREAKER: int = 2
EXIT_SECURITY_ERROR: int = 3

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("sync_docs")


class SyncError(RuntimeError):
    """Base exception for structured synchronization failures."""


class SecurityViolationError(SyncError):
    """Raised on SSRF, disallowed redirect/scheme/host, path traversal, or symlink escape."""


class ResponseTooLargeError(SyncError):
    """Raised when an HTTP response exceeds the configured maximum byte threshold."""


class UnsupportedContentTypeError(SyncError):
    """Raised when an HTTP response returns a disallowed binary or non-document MIME type."""


class CircuitBreakerError(SyncError):
    """Raised when upstream anomalies or low valid document counts trigger deletion protection."""


@dataclass(frozen=True)
class HttpFetchResult:
    status_code: int
    final_url: str
    text: str
    etag: str = ""
    last_modified: str = ""


@dataclass(frozen=True)
class TargetDoc:
    url: str
    category: str
    sync_mode: str
    seed_title: str = ""
    discovered_from: str = "seed"


@dataclass(frozen=True)
class FetchedDoc:
    rel_path: str
    title: str
    source_url: str
    fetch_url: str
    category: str
    sync_mode: str
    body_markdown: str
    content_sha256: str
    etag: str = ""
    last_modified: str = ""
    not_modified: bool = False


TUN_FAKE_IPV4_NET: ipaddress.IPv4Network = ipaddress.IPv4Network("198.18.0.0/15")


def is_globally_routable_ip(raw_ip: str, allow_tun_fake_ip: bool = False) -> bool:
    """
    Returns True strictly for globally routable unicast public IPv4/IPv6 addresses.
    Always blocks loopback, RFC1918 LAN, link-local / cloud IMDS (169.254.0.0/16),
    CGNAT (100.64.0.0/10), multicast, unspecified, and IPv6 ULA (fc00::/7).
    Optionally permits RFC 2544 `198.18.0.0/15` solely for allowlisted hostnames on local
    developer machines running TUN Fake-IP proxies (disabled automatically in GitHub Actions).
    """
    cleaned = raw_ip.split("%", 1)[0].strip()
    ip_obj = ipaddress.ip_address(cleaned)
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped

    if (
        allow_tun_fake_ip
        and isinstance(ip_obj, ipaddress.IPv4Address)
        and ip_obj in TUN_FAKE_IPV4_NET
    ):
        return True

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False
    return ip_obj.is_global


def _allow_local_tun_fake_ip() -> bool:
    """Disables TUN Fake-IP allowance automatically inside CI (`GITHUB_ACTIONS=true`)."""
    return os.environ.get("GITHUB_ACTIONS", "").lower() != "true"


def validate_url_target(
    url: str,
    allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS,
    block_private_ips: bool = True,
) -> urllib.parse.SplitResult:
    """
    Validates URL scheme (`https`), port (`443`), absence of credentials, domain allowlist,
    and DNS-resolved public IP addresses to prevent SSRF and cross-origin redirect abuse.
    """
    if not url or any(ch in url for ch in ("\x00", "\r", "\n", " ")):
        raise SecurityViolationError(f"Malformed or control-character URL rejected: {url!r}")

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise SecurityViolationError(f"Non-HTTPS scheme '{parsed.scheme}' is forbidden: {url}")

    if parsed.username is not None or parsed.password is not None:
        raise SecurityViolationError(f"Embedded URL credentials are forbidden: {url}")

    try:
        port = parsed.port
    except ValueError as exc:
        raise SecurityViolationError(f"Invalid URL port in {url}: {exc}") from exc

    if port not in (None, 443):
        raise SecurityViolationError(f"Non-standard HTTPS port '{port}' is forbidden: {url}")

    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        raise SecurityViolationError(f"Missing hostname in URL: {url}")

    # Reject raw IP literals directly unless explicitly in allowlist (none are)
    try:
        ipaddress.ip_address(hostname)
        raise SecurityViolationError(f"Direct IP literal URLs are forbidden: {url}")
    except ValueError:
        pass

    if hostname not in allowed_hosts:
        raise SecurityViolationError(f"Host '{hostname}' is not in trusted allowlist: {url}")

    if block_private_ips:
        try:
            addr_infos = socket.getaddrinfo(hostname, port or 443, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise requests.ConnectionError(f"DNS resolution failed for {hostname}: {exc}") from exc

        if not addr_infos:
            raise requests.ConnectionError(f"DNS resolution returned no addresses for {hostname}")

        allow_tun = _allow_local_tun_fake_ip()
        for _, _, _, _, sockaddr in addr_infos:
            ip_str = str(sockaddr[0])
            if not is_globally_routable_ip(ip_str, allow_tun_fake_ip=allow_tun):
                raise SecurityViolationError(
                    f"SSRF protection blocked non-public IP {ip_str} resolved for host '{hostname}'"
                )

    return parsed


def _verify_connected_peer_ip(resp: requests.Response, block_private_ips: bool) -> None:
    """Secondary post-connect check against DNS rebinding when underlying socket peername is available."""
    if not block_private_ips:
        return
    try:
        raw = getattr(resp, "raw", None)
        conn = getattr(raw, "_connection", None)
        if conn is not None and getattr(conn, "proxy", None) is not None:
            return
        sock = getattr(conn, "sock", None)
        if sock is not None and hasattr(sock, "getpeername"):
            peer = sock.getpeername()
            if isinstance(peer, tuple) and peer:
                peer_ip = str(peer[0])
                if not is_globally_routable_ip(peer_ip, allow_tun_fake_ip=_allow_local_tun_fake_ip()):
                    raise SecurityViolationError(
                        f"Post-connect SSRF protection blocked non-public peer IP {peer_ip}"
                    )
    except SecurityViolationError:
        raise
    except Exception:
        # Mocked adapters or pooled wrappers without direct socket exposure
        return


def decode_http_bytes(raw_bytes: bytes, content_type_header: str = "") -> str:
    """
    Decodes HTTP response bytes strictly preferring UTF-8, completely avoiding `requests`
    RFC-2616 fallback to `ISO-8859-1` when `Content-Type` omits `charset`.
    """
    if b"\x00" in raw_bytes:
        raise UnsupportedContentTypeError("Binary NUL byte detected in response payload")

    # Fast-path & standard-path: valid UTF-8 (with optional BOM stripped) covers ASCII + UTF-8
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass

    # If strict UTF-8 failed, inspect explicit charset parameter in Content-Type if provided
    m_charset = re.search(r"charset\s*=\s*['\"]?([A-Za-z0-9._-]+)", content_type_header or "", re.IGNORECASE)
    if m_charset:
        declared = m_charset.group(1).strip().lower()
        if declared not in ("utf-8", "utf8", "utf-8-sig"):
            try:
                return raw_bytes.decode(declared)
            except (LookupError, UnicodeDecodeError):
                pass

    logger.warning("Malformed byte sequence encountered; falling back to UTF-8 with replacement characters.")
    return raw_bytes.decode("utf-8", errors="replace")


def classify_exception(exc: BaseException) -> str:
    """Maps exceptions into structured observability categories."""
    if isinstance(exc, SecurityViolationError):
        return "security_blocked"
    if isinstance(exc, ResponseTooLargeError):
        return "payload_too_large"
    if isinstance(exc, UnsupportedContentTypeError):
        return "unsupported_content_type"
    if isinstance(exc, requests.ConnectTimeout):
        return "connect_timeout"
    if isinstance(exc, requests.ReadTimeout):
        return "read_timeout"
    if isinstance(exc, requests.Timeout):
        return "timeout"
    if isinstance(exc, requests.exceptions.SSLError):
        return "ssl_error"
    if isinstance(exc, requests.ConnectionError):
        return "connection_error"
    if isinstance(exc, PermissionError):
        return "robots_disallowed"
    return "fetch_or_parse_error"


def _assert_no_symlinks_in_chain(target_path: Path, stop_root: Path) -> None:
    """Ensures neither `stop_root` nor any path component down to `target_path` is a symlink."""
    if stop_root.is_symlink():
        raise SecurityViolationError(f"Root directory itself is a symlink: {stop_root}")

    stop_resolved = stop_root.resolve()
    # Walk relative parts from stop_root without resolving prematurely so symlinks are caught
    try:
        rel_parts = target_path.relative_to(stop_root).parts
    except ValueError:
        try:
            rel_parts = target_path.relative_to(stop_resolved).parts
            stop_root = stop_resolved
        except ValueError as exc:
            raise SecurityViolationError(f"Path {target_path} escapes root {stop_root}") from exc

    cur = stop_root
    for part in rel_parts:
        if part in ("", ".", ".."):
            raise SecurityViolationError(f"Traversal segment '{part}' rejected in {target_path}")
        cur = cur / part
        if cur.is_symlink():
            raise SecurityViolationError(f"Symlink escape blocked at path component: {cur}")


def resolve_safe_doc_path(
    rel_path: str,
    docs_root: Path = DOCS_DIR,
    repo_root: Path = REPO_ROOT,
) -> Path:
    """
    Validates a repository-relative document path (`docs/<category>/<slug>.md`), blocking
    path traversal (`..`), absolute/drive paths, unknown categories, and symlink escapes.
    """
    if not rel_path or "\x00" in rel_path or "\\" in rel_path or ":" in rel_path:
        raise SecurityViolationError(f"Unsafe characters or drive prefix in doc path: {rel_path!r}")

    posix_p = PurePosixPath(rel_path)
    if posix_p.is_absolute():
        raise SecurityViolationError(f"Absolute path rejected: {rel_path!r}")

    parts = posix_p.parts
    if len(parts) != 3 or parts[0] != "docs":
        raise SecurityViolationError(
            f"Doc path must strictly match 'docs/<category>/<file>.md', got: {rel_path!r}"
        )

    _, category, filename = parts
    if category not in CATEGORY_LABELS:
        raise SecurityViolationError(f"Disallowed doc category '{category}' in path: {rel_path!r}")

    if ".." in filename or not SAFE_FILENAME_RE.match(filename):
        raise SecurityViolationError(f"Unsafe Markdown filename '{filename}' in path: {rel_path!r}")

    docs_root_resolved = docs_root.resolve()
    repo_root_resolved = repo_root.resolve()
    if not docs_root_resolved.is_relative_to(repo_root_resolved):
        raise SecurityViolationError(f"docs_root {docs_root_resolved} is outside repo_root {repo_root_resolved}")

    candidate = docs_root / category / filename
    _assert_no_symlinks_in_chain(candidate, repo_root)

    resolved = candidate.resolve()
    if not resolved.is_relative_to(docs_root_resolved):
        raise SecurityViolationError(f"Resolved path {resolved} escapes docs_root {docs_root_resolved}")

    return resolved


def atomic_write_text(target_path: Path, content: str, allowed_root: Path = REPO_ROOT) -> None:
    """
    Crash-safe atomic UTF-8 file write (`NamedTemporaryFile` in same directory + `fsync` + `os.replace`)
    with strict path-containment and symlink rejection.
    """
    allowed_resolved = allowed_root.resolve()
    _assert_no_symlinks_in_chain(target_path, allowed_root)
    resolved_target = target_path.resolve()
    if not resolved_target.is_relative_to(allowed_resolved):
        raise SecurityViolationError(f"Atomic write target {resolved_target} escapes {allowed_resolved}")

    parent = resolved_target.parent
    parent.mkdir(parents=True, exist_ok=True)
    _assert_no_symlinks_in_chain(resolved_target, allowed_root)

    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=str(parent),
            prefix=f".{resolved_target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_name = tmp_file.name
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_name, resolved_target)
    except BaseException:
        if tmp_name and os.path.exists(tmp_name):
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
        raise


class PoliteHttpClient:
    """Hardened HTTP client with SSRF/redirect checks, bounded streaming, conditional GET, and robots.txt."""

    def __init__(
        self,
        user_agent: str,
        request_interval: float = 0.15,
        connect_timeout: float = 10.0,
        read_timeout: float = 25.0,
        max_retries: int = 4,
        backoff_base: float = 1.5,
        respect_robots: bool = True,
        allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS,
        max_redirects: int = 5,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        block_private_ips: bool = True,
    ) -> None:
        self.user_agent = user_agent
        self.request_interval = max(0.0, float(request_interval))
        self.connect_timeout = max(1.0, float(connect_timeout))
        self.read_timeout = max(1.0, float(read_timeout))
        self.max_retries = max(0, int(max_retries))
        self.backoff_base = max(1.0, float(backoff_base))
        self.respect_robots = respect_robots
        self.allowed_hosts = frozenset(h.lower().rstrip(".") for h in allowed_hosts)
        self.max_redirects = max(0, int(max_redirects))
        self.max_response_bytes = max(1024, int(max_response_bytes))
        self.block_private_ips = block_private_ips

        self._local = threading.local()
        self._global_lock = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._host_next_allowed_ts: dict[str, float] = {}
        self._robots_locks: dict[str, threading.Lock] = {}
        self._robots_cache: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def _session(self) -> requests.Session:
        sess: requests.Session | None = getattr(self._local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(
                {
                    "User-Agent": self.user_agent,
                    "Accept": "text/markdown,text/plain,text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                }
            )
            self._local.session = sess
        return sess

    def _throttle_host(self, host: str) -> None:
        """Reserves the next polite request slot under per-host lock, sleeping outside the lock."""
        if self.request_interval <= 0:
            return
        norm_host = host.lower().rstrip(".")
        with self._global_lock:
            lock = self._host_locks.setdefault(norm_host, threading.Lock())
        with lock:
            now = time.monotonic()
            earliest = self._host_next_allowed_ts.get(norm_host, now)
            scheduled = max(now, earliest)
            self._host_next_allowed_ts[norm_host] = scheduled + self.request_interval
            wait = scheduled - now
        if wait > 0:
            time.sleep(wait)

    def _stream_bounded_bytes(
        self,
        resp: requests.Response,
        url: str,
        max_bytes: int,
        check_content_type: bool = True,
    ) -> bytes:
        ctype_header = resp.headers.get("Content-Type") or ""
        base_ctype = ctype_header.split(";", 1)[0].strip().lower()
        if check_content_type and base_ctype and base_ctype not in ALLOWED_CONTENT_TYPES:
            raise UnsupportedContentTypeError(
                f"Disallowed Content-Type '{base_ctype}' from {url}"
            )

        cl_header = resp.headers.get("Content-Length")
        if cl_header:
            try:
                declared_len = int(cl_header.strip())
            except ValueError:
                declared_len = -1
            if declared_len > max_bytes:
                raise ResponseTooLargeError(
                    f"Declared Content-Length ({declared_len} bytes) exceeds cap ({max_bytes} bytes) for {url}"
                )

        buf = bytearray()
        for chunk in resp.iter_content(chunk_size=STREAM_CHUNK_SIZE):
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ResponseTooLargeError(
                    f"Streamed response exceeded cap ({max_bytes} bytes) for {url}"
                )
        return bytes(buf)

    def _fetch_robots_parser(self, origin: str) -> urllib.robotparser.RobotFileParser | None:
        """Safely fetches and parses `<origin>/robots.txt` with hop validation and bounded size."""
        current_url = f"{origin}/robots.txt"
        for hop in range(min(3, self.max_redirects) + 1):
            parsed = validate_url_target(
                current_url,
                allowed_hosts=self.allowed_hosts,
                block_private_ips=self.block_private_ips,
            )
            host = (parsed.hostname or "").lower()
            self._throttle_host(host)
            try:
                with contextlib.closing(
                    self._session().get(
                        current_url,
                        timeout=(self.connect_timeout, min(15.0, self.read_timeout)),
                        allow_redirects=False,
                        stream=True,
                    )
                ) as resp:
                    _verify_connected_peer_ip(resp, self.block_private_ips)
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("Location")
                        if not loc or hop >= min(3, self.max_redirects):
                            return None
                        current_url = urllib.parse.urljoin(current_url, loc).split("#", 1)[0]
                        continue
                    if resp.status_code == 200:
                        raw = self._stream_bounded_bytes(
                            resp,
                            url=current_url,
                            max_bytes=ROBOTS_MAX_BYTES,
                            check_content_type=False,
                        )
                        txt = decode_http_bytes(raw, resp.headers.get("Content-Type", ""))
                        rp = urllib.robotparser.RobotFileParser()
                        rp.parse(txt.splitlines())
                        return rp
                    return None
            except SecurityViolationError:
                raise
            except (requests.RequestException, ResponseTooLargeError, UnsupportedContentTypeError):
                return None
        return None

    def is_allowed_by_robots(self, url: str) -> bool:
        """Checks `robots.txt` for `url` using per-origin double-checked locking to prevent stampedes."""
        parsed = validate_url_target(
            url,
            allowed_hosts=self.allowed_hosts,
            block_private_ips=self.block_private_ips,
        )
        if not self.respect_robots:
            return True

        host = (parsed.hostname or "").lower().rstrip(".")
        origin = f"https://{host}"

        with self._global_lock:
            if origin in self._robots_cache:
                cached = self._robots_cache[origin]
                return True if cached is None else cached.can_fetch(self.user_agent, url)
            origin_lock = self._robots_locks.setdefault(origin, threading.Lock())

        with origin_lock:
            with self._global_lock:
                if origin in self._robots_cache:
                    cached = self._robots_cache[origin]
                    return True if cached is None else cached.can_fetch(self.user_agent, url)

            rp = self._fetch_robots_parser(origin)
            with self._global_lock:
                self._robots_cache[origin] = rp
            return True if rp is None else rp.can_fetch(self.user_agent, url)

    def get_document(
        self,
        url: str,
        etag: str = "",
        last_modified: str = "",
        max_bytes: int | None = None,
    ) -> HttpFetchResult:
        """
        Fetches a text/markdown/HTML document over HTTPS with:
        - Every-hop allowlist, SSRF public-IP, and `robots.txt` enforcement
        - Conditional `If-None-Match` / `If-Modified-Since` (`304 Not Modified`) support
        - Bounded streaming read and strict UTF-8 decoding
        - Exponential backoff retries on transient 429/5xx and network timeouts
        """
        effective_max_bytes = self.max_response_bytes if max_bytes is None else max_bytes
        current_url = url.split("#", 1)[0]
        cond_etag = etag.strip()
        cond_lm = last_modified.strip()

        for hop in range(self.max_redirects + 1):
            parsed = validate_url_target(
                current_url,
                allowed_hosts=self.allowed_hosts,
                block_private_ips=self.block_private_ips,
            )
            if not self.is_allowed_by_robots(current_url):
                raise PermissionError(f"Blocked by robots.txt policy: {current_url}")

            host = (parsed.hostname or "").lower().rstrip(".")
            req_headers: dict[str, str] = {}
            if cond_etag:
                req_headers["If-None-Match"] = cond_etag
            if cond_lm:
                req_headers["If-Modified-Since"] = cond_lm

            redirect_next: str | None = None
            last_exc: Exception | None = None

            for attempt in range(self.max_retries + 1):
                self._throttle_host(host)
                try:
                    with contextlib.closing(
                        self._session().get(
                            current_url,
                            headers=req_headers,
                            timeout=(self.connect_timeout, self.read_timeout),
                            allow_redirects=False,
                            stream=True,
                        )
                    ) as resp:
                        _verify_connected_peer_ip(resp, self.block_private_ips)

                        if resp.status_code in (301, 302, 303, 307, 308):
                            location = resp.headers.get("Location")
                            if not location:
                                raise SyncError(
                                    f"Redirect HTTP {resp.status_code} missing Location header on {current_url}"
                                )
                            if hop >= self.max_redirects:
                                raise SecurityViolationError(
                                    f"Exceeded max redirects ({self.max_redirects}) starting from {url}"
                                )
                            resolved_next = urllib.parse.urljoin(current_url, location).split("#", 1)[0]
                            next_host = (urllib.parse.urlsplit(resolved_next).hostname or "").lower().rstrip(".")
                            if next_host != host:
                                cond_etag = ""
                                cond_lm = ""
                            redirect_next = resolved_next
                            break

                        if resp.status_code == 304:
                            return HttpFetchResult(
                                status_code=304,
                                final_url=current_url,
                                text="",
                                etag=(resp.headers.get("ETag") or cond_etag).strip(),
                                last_modified=(resp.headers.get("Last-Modified") or cond_lm).strip(),
                            )

                        if resp.status_code in (429, 500, 502, 503, 504):
                            if attempt < self.max_retries:
                                retry_after = resp.headers.get("Retry-After")
                                if retry_after and retry_after.strip().isdigit():
                                    delay = min(30.0, float(retry_after.strip()))
                                else:
                                    delay = (self.backoff_base**attempt) + random.uniform(0.1, 0.5)
                                logger.warning(
                                    "Transient HTTP %s for %s (attempt %d/%d), backing off %.2fs",
                                    resp.status_code,
                                    current_url,
                                    attempt + 1,
                                    self.max_retries + 1,
                                    delay,
                                )
                                time.sleep(delay)
                                continue

                        if resp.status_code != 200:
                            return HttpFetchResult(
                                status_code=resp.status_code,
                                final_url=current_url,
                                text="",
                            )

                        raw_bytes = self._stream_bounded_bytes(
                            resp,
                            url=current_url,
                            max_bytes=effective_max_bytes,
                            check_content_type=True,
                        )
                        decoded_text = decode_http_bytes(
                            raw_bytes, resp.headers.get("Content-Type", "")
                        )
                        return HttpFetchResult(
                            status_code=200,
                            final_url=current_url,
                            text=decoded_text,
                            etag=(resp.headers.get("ETag") or "").strip(),
                            last_modified=(resp.headers.get("Last-Modified") or "").strip(),
                        )

                except (SecurityViolationError, ResponseTooLargeError, UnsupportedContentTypeError, PermissionError):
                    raise
                except requests.RequestException as exc:
                    last_exc = exc
                    if attempt < self.max_retries:
                        delay = (self.backoff_base**attempt) + random.uniform(0.1, 0.5)
                        logger.warning(
                            "Network error (%s) on %s (attempt %d/%d), backing off %.2fs",
                            classify_exception(exc),
                            current_url,
                            attempt + 1,
                            self.max_retries + 1,
                            delay,
                        )
                        time.sleep(delay)
                        continue
                    raise

            if redirect_next is not None:
                current_url = redirect_next
                continue

            if last_exc is not None:
                raise last_exc

        raise SecurityViolationError(f"Exceeded max redirects ({self.max_redirects}) for {url}")

    def get_text(self, url: str) -> tuple[int, str, str]:
        """Backwards-compatible wrapper returning `(status_code, final_url, text)`."""
        res = self.get_document(url)
        return res.status_code, res.final_url, res.text


def normalize_model_id_to_slugs(raw_model_id: str) -> set[str]:
    """
    Normalizes an API model ID (e.g., `claude-3-7-sonnet-20250219`, `claude-opus-4-5-20251101`,
    `claude-instant-1.2`, `claude-2.1`) into canonical URL slug variants across all Claude eras.
    """
    m = raw_model_id.strip().strip("`").lower()
    if not m.startswith("claude-"):
        return set()

    # Strip trailing -YYYYMMDD snapshot date if present
    m = re.sub(r"-20\d{6}$", "", m)
    m_hyphen = m.replace(".", "-")
    slugs: set[str] = {m_hyphen}

    if m_hyphen == "claude-2-0":
        slugs.add("claude-2")

    # Era 3 naming: claude-3-7-sonnet <-> claude-sonnet-3-7, claude-3-haiku <-> claude-haiku-3
    m_era3 = re.match(r"^claude-(\d+(?:-\d+)*)-(opus|sonnet|haiku|instant)$", m_hyphen)
    if m_era3:
        ver, fam = m_era3.group(1), m_era3.group(2)
        slugs.add(f"claude-{fam}-{ver}")
        slugs.add(f"{fam}-{ver}")

    # Era 1/4/5 naming: claude-opus-4-5 -> opus-4-5, claude-instant-1-2 -> instant-1-2
    m_era4 = re.match(r"^claude-(opus|sonnet|haiku|fable|mythos|instant)-(\d+(?:-\d+)*|preview)$", m_hyphen)
    if m_era4:
        fam, ver = m_era4.group(1), m_era4.group(2)
        slugs.add(f"claude-{fam}-{ver}")
        slugs.add(f"{fam}-{ver}")
        if ver != "preview":
            slugs.add(f"claude-{ver}-{fam}")

    return slugs


def _iter_markdown_tables(md_text: str) -> list[tuple[list[str], list[list[str]]]]:
    """Extracts `(headers_lower, data_rows)` from all GitHub-Flavored Markdown tables in `md_text`."""
    tables: list[tuple[list[str], list[list[str]]]] = []
    lines = md_text.splitlines()
    i = 0
    n = len(lines)
    sep_re = re.compile(r"^[\s|:-]+$")

    while i + 1 < n:
        line = lines[i].strip()
        next_line = lines[i + 1].strip()
        if line.startswith("|") and next_line.startswith("|") and "-" in next_line and sep_re.match(next_line):
            headers = [c.strip().lower() for c in re.split(r"(?<!\\)\|", line.strip("|"))]
            rows: list[list[str]] = []
            i += 2
            while i < n and lines[i].strip().startswith("|"):
                row_line = lines[i].strip()
                if not sep_re.match(row_line):
                    cells = [c.strip() for c in re.split(r"(?<!\\)\|", row_line.strip("|"))]
                    rows.append(cells)
                i += 1
            tables.append((headers, rows))
        else:
            i += 1
    return tables


def parse_model_lifecycle(
    deprecations_md: str,
    models_overview_md: str,
    exclude_retired: bool = True,
    exclude_deprecated: bool = True,
) -> tuple[set[str], dict[str, str], list[dict[str, str]]]:
    """
    Header-aware parser for `model-deprecations.md` and `models/overview.md` extracting:
    - `active_slugs`: normalized slugs of Active / Legacy models
    - `inactive_slugs`: mapping of normalized slug -> status (`Retired` or `Deprecated`)
    - `raw_records`: structured list of model lifecycle states
    """
    active_slugs: set[str] = set()
    inactive_slugs: dict[str, str] = {}
    raw_records: list[dict[str, str]] = []
    state_by_model_id: dict[str, str] = {}

    def record_model(raw_id: str, state: str, source: str) -> None:
        m_match = re.search(r"(claude-[a-z0-9.-]+)", raw_id.lower())
        if not m_match:
            return
        model_id = m_match.group(1).rstrip(".")
        norm_state = state.strip().capitalize()
        if model_id not in state_by_model_id:
            state_by_model_id[model_id] = norm_state
            raw_records.append({"model_id": model_id, "status": norm_state, "source": source})
        slugs = normalize_model_id_to_slugs(model_id)
        if norm_state in ("Active", "Legacy"):
            active_slugs.update(slugs)
        elif (norm_state == "Retired" and exclude_retired) or (
            norm_state == "Deprecated" and exclude_deprecated
        ):
            for s in slugs:
                inactive_slugs.setdefault(s, norm_state)

    # 1. Header-aware parsing of all Markdown tables in `model-deprecations.md`
    for headers, rows in _iter_markdown_tables(deprecations_md):
        model_col = next(
            (idx for idx, h in enumerate(headers) if "api model" in h or h == "model"),
            None,
        )
        state_col = next(
            (idx for idx, h in enumerate(headers) if "state" in h or "status" in h),
            None,
        )
        dep_model_col = next(
            (idx for idx, h in enumerate(headers) if "deprecated model" in h or "retired model" in h),
            None,
        )
        repl_col = next(
            (idx for idx, h in enumerate(headers) if "replacement" in h),
            None,
        )

        if model_col is not None and state_col is not None:
            for row in rows:
                if max(model_col, state_col) < len(row):
                    st_cell = row[state_col].strip()
                    if st_cell.lower() in ("active", "legacy", "deprecated", "retired"):
                        record_model(row[model_col], st_cell, "model-deprecations#status")

        elif dep_model_col is not None:
            for row in rows:
                if dep_model_col < len(row):
                    dep_cell = row[dep_model_col]
                    m_id = re.search(r"(claude-[a-z0-9.-]+)", dep_cell.lower())
                    if m_id:
                        known = state_by_model_id.get(m_id.group(1).rstrip("."), "Retired")
                        record_model(dep_cell, known, "model-deprecations#history")
                if repl_col is not None and repl_col < len(row):
                    record_model(row[repl_col], "Active", "model-deprecations#replacement")

    # 2. Parse prose alias notes inside Deprecation history (e.g., "This retirement includes `claude-opus-4-5`")
    alias_note_re = re.compile(
        r"retirement\s+includes\s+`(claude-[a-z0-9.-]+)`",
        re.IGNORECASE,
    )
    for m_alias in alias_note_re.finditer(deprecations_md):
        alias_id = m_alias.group(1).lower()
        # Inherit Deprecated if dated counterpart is Deprecated, else Retired
        matched_status = "Retired"
        for existing_id, st in state_by_model_id.items():
            if existing_id.startswith(alias_id + "-") and st in ("Deprecated", "Retired"):
                matched_status = st
                break
        record_model(alias_id, matched_status, "model-deprecations#alias")

    # 3. Cross-check `models/overview.md` for explicit active model IDs and `([retired` rows
    for m_api_row in re.finditer(r"`(claude-(?:fable|mythos|opus|sonnet|haiku)-[0-9-]+)`", models_overview_md):
        cand = m_api_row.group(1).lower()
        if cand not in state_by_model_id:
            # Verify not already marked inactive
            cand_slugs = normalize_model_id_to_slugs(cand)
            if not (cand_slugs & set(inactive_slugs.keys())):
                active_slugs.update(cand_slugs)

    retired_overview_re = re.compile(
        r"^\|\s*Claude\s+(Opus|Sonnet|Haiku|Fable|Mythos|Instant)\s+([0-9.]+)\s*\(\[retired",
        re.IGNORECASE | re.MULTILINE,
    )
    for match in retired_overview_re.finditer(models_overview_md):
        fam = match.group(1).lower()
        ver = match.group(2).replace(".", "-")
        record_model(f"claude-{fam}-{ver}", "Retired", "models-overview")

    # Active slugs strictly override any overlapping alias
    for s in list(inactive_slugs.keys()):
        if s in active_slugs:
            inactive_slugs.pop(s, None)

    return active_slugs, inactive_slugs, raw_records


def match_inactive_model_target(
    url: str,
    active_slugs: set[str],
    inactive_slugs: dict[str, str],
) -> tuple[str, str] | None:
    """
    Returns `(matched_slug, status)` ONLY if `url` is a model-exclusive page targeting a
    Retired/Deprecated model and NO Active model.
    Protects cross-version overview pages and new-model migration guides that mention old models.
    """
    path = urllib.parse.urlsplit(url).path.lower().rstrip("/")
    if path.endswith(".md"):
        path = path[:-3]

    if any(path.endswith(sfx) for sfx in PROTECTED_CROSS_MODEL_SUFFIXES):
        return None

    is_model_scoped_url = any(
        marker in path
        for marker in (
            "/prompting-claude-",
            "/system-prompts/claude-",
            "/models/",
            "-prompting",
            "-migration",
        )
    )
    if not is_model_scoped_url:
        return None

    # If the URL references ANY Active model slug (with strict non-digit continuation boundary),
    # always keep it (e.g., `/models/migrate-from-opus-4-5-to-opus-5-5` or `prompting-claude-opus-4-8`).
    for slug in sorted(active_slugs, key=len, reverse=True):
        pattern = rf"(?<![a-z0-9])({re.escape(slug)})(?=$|/|-(?!\d))"
        if re.search(pattern, path):
            return None

    # Match against Retired / Deprecated slugs with strict non-digit continuation boundary
    for slug in sorted(inactive_slugs.keys(), key=len, reverse=True):
        pattern = rf"(?<![a-z0-9])({re.escape(slug)})(?=$|/|-(?!\d))"
        if re.search(pattern, path):
            return slug, inactive_slugs[slug]

    return None


def discover_targets_from_llms_txt(
    llms_txt: str,
    discovery_rules: list[dict[str, str]],
) -> list[TargetDoc]:
    """Extracts English `.md` doc links from `llms.txt` matching configured prompt/context/tool rules."""
    compiled_rules = [(r["category"], re.compile(r["pattern"])) for r in discovery_rules]
    discovered: list[TargetDoc] = []
    seen_urls: set[str] = set()

    link_re = re.compile(
        r"-\s*\[([^\]]+)\]\((https://platform\.claude\.com/docs/en/[^\)\s]+?\.md)\)(?:\s*-\s*(.+))?"
    )
    for line in llms_txt.splitlines():
        m = link_re.search(line)
        if not m:
            continue
        link_title, md_url, suffix_title = m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()
        canonical_url = md_url[:-3] if md_url.endswith(".md") else md_url
        if canonical_url in seen_urls:
            continue

        for category, regex in compiled_rules:
            if regex.search(canonical_url):
                display_title = suffix_title if (link_title.lower() == "overview" and suffix_title) else link_title
                discovered.append(
                    TargetDoc(
                        url=canonical_url,
                        category=category,
                        sync_mode="platform_md",
                        seed_title=display_title,
                        discovered_from="llms.txt",
                    )
                )
                seen_urls.add(canonical_url)
                break

    return discovered


def parse_markdown_frontmatter(raw_md: str) -> tuple[dict[str, Any], str]:
    """Splits optional YAML frontmatter (`--- ... ---`) from Markdown body."""
    text = raw_md.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}, text.strip()
    end_idx = text.find("\n---\n", 4)
    if end_idx == -1:
        return {}, text.strip()
    fm_raw = text[4:end_idx]
    body = text[end_idx + 5 :].strip()
    try:
        meta = yaml.safe_load(fm_raw) or {}
        if not isinstance(meta, dict):
            meta = {}
    except yaml.YAMLError:
        meta = {}
    return meta, body


def compute_doc_sha256(title: str, source_url: str, category: str, normalized_body: str) -> str:
    """Computes deterministic SHA-256 over canonical document content (excluding sync timestamps)."""
    body_clean = normalized_body.replace("\r\n", "\n").strip() + "\n"
    payload = f"{title}\n{source_url}\n{category}\n{body_clean}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def verify_local_doc_integrity(
    abs_path: Path,
    expected_sha256: str,
    docs_root: Path = DOCS_DIR,
    repo_root: Path = REPO_ROOT,
) -> bool:
    """
    Verifies that a cached local `.md` file exists, is free of symlinks, resides inside `docs_root`,
    and its on-disk content matches `expected_sha256`.
    """
    if not expected_sha256:
        return False
    try:
        _assert_no_symlinks_in_chain(abs_path, repo_root)
        if not abs_path.is_file() or not abs_path.resolve().is_relative_to(docs_root.resolve()):
            return False
        raw = abs_path.read_text(encoding="utf-8")
        fm, body = parse_markdown_frontmatter(raw)
        if fm.get("content_sha256") != expected_sha256:
            return False
        recomputed = compute_doc_sha256(
            title=str(fm.get("title", "")),
            source_url=str(fm.get("source_url", "")),
            category=str(fm.get("category", "")),
            normalized_body=body,
        )
        return recomputed == expected_sha256
    except (OSError, UnicodeDecodeError, SecurityViolationError):
        return False


def html_node_to_markdown(root: Tag) -> str:
    """Converts a cleaned `<article>` or `<main>` BeautifulSoup DOM subtree into readable Markdown."""
    for unwanted in root.select("script, style, nav, footer, noscript, svg, button, form, iframe"):
        unwanted.decompose()

    lines: list[str] = []

    def render_inline(node: Tag | NavigableString) -> str:
        if isinstance(node, NavigableString):
            return str(node)
        if not isinstance(node, Tag):
            return ""
        if node.name == "br":
            return "\n"
        if node.name == "code" and (not node.parent or node.parent.name != "pre"):
            inner = "".join(render_inline(c) for c in node.children).strip()
            return f"`{inner}`" if inner else ""
        if node.name in ("strong", "b"):
            inner = "".join(render_inline(c) for c in node.children).strip()
            return f"**{inner}**" if inner else ""
        if node.name in ("em", "i"):
            inner = "".join(render_inline(c) for c in node.children).strip()
            return f"*{inner}*" if inner else ""
        if node.name == "a":
            inner = "".join(render_inline(c) for c in node.children).strip()
            href = str(node.get("href") or "").strip()
            if href and inner and not href.lower().startswith(("javascript:", "data:", "vbscript:")):
                return f"[{inner}]({href})"
            return inner
        return "".join(render_inline(c) for c in node.children)

    def walk_block(node: Tag) -> None:
        for child in node.children:
            if isinstance(child, NavigableString):
                txt = str(child).strip()
                if txt:
                    lines.append(txt)
                continue
            if not isinstance(child, Tag):
                continue

            tag = child.name.lower()
            if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                level = int(tag[1])
                heading_txt = re.sub(r"\s+", " ", "".join(render_inline(c) for c in child.children)).strip()
                if heading_txt:
                    lines.append(f"\n{'#' * level} {heading_txt}\n")
            elif tag == "p":
                p_txt = re.sub(r"[ \t]+", " ", "".join(render_inline(c) for c in child.children)).strip()
                if p_txt:
                    lines.append(f"{p_txt}\n")
            elif tag == "pre":
                code_el = child.find("code")
                lang = ""
                if code_el and code_el.get("class"):
                    classes = code_el.get("class")
                    if isinstance(classes, list):
                        for cls in classes:
                            if isinstance(cls, str) and cls.startswith("language-"):
                                lang = cls.replace("language-", "", 1)
                                break
                raw_code = (code_el or child).get_text().strip("\n")
                lines.append(f"\n```{lang}\n{raw_code}\n```\n")
            elif tag in ("ul", "ol"):
                ordered = tag == "ol"
                idx = 1
                for li in child.find_all("li", recursive=False):
                    li_txt = re.sub(r"\s+", " ", "".join(render_inline(c) for c in li.children)).strip()
                    if li_txt:
                        prefix = f"{idx}." if ordered else "-"
                        lines.append(f"{prefix} {li_txt}")
                        idx += 1
                lines.append("")
            elif tag == "blockquote":
                bq_txt = re.sub(r"\s+", " ", child.get_text(" ", strip=True)).strip()
                if bq_txt:
                    lines.append(f"> {bq_txt}\n")
            elif tag == "table":
                rows: list[list[str]] = []
                for tr in child.find_all("tr"):
                    cells = [
                        re.sub(r"\s+", " ", "".join(render_inline(c) for c in cell.children))
                        .strip()
                        .replace("|", "\\|")
                        for cell in tr.find_all(["th", "td"])
                    ]
                    if any(cells):
                        rows.append(cells)
                if rows:
                    col_cnt = max(len(r) for r in rows)
                    norm_rows = [r + [""] * (col_cnt - len(r)) for r in rows]
                    lines.append("\n| " + " | ".join(norm_rows[0]) + " |")
                    lines.append("| " + " | ".join(["---"] * col_cnt) + " |")
                    for r in norm_rows[1:]:
                        lines.append("| " + " | ".join(r) + " |")
                    lines.append("")
            else:
                walk_block(child)

    walk_block(root)
    cleaned = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def url_to_rel_path(
    url: str,
    category: str,
    docs_root: Path = DOCS_DIR,
    repo_root: Path = REPO_ROOT,
) -> str:
    """
    Maps a canonical source URL to a deterministic, traversal-safe relative `.md` file path
    under `docs/<category>/`, validated via `resolve_safe_doc_path`.
    """
    if category not in CATEGORY_LABELS:
        raise SecurityViolationError(f"Invalid documentation category: {category!r}")

    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]

    raw_segments = [seg for seg in parsed.path.split("/") if seg]
    if any(seg in (".", "..") for seg in raw_segments):
        raise SecurityViolationError(f"Path traversal segment in URL rejected: {url}")

    clean_path = "/".join(raw_segments)
    if clean_path.endswith(".md"):
        clean_path = clean_path[:-3]

    if host == "platform.claude.com" and clean_path.startswith("docs/en/"):
        slug = clean_path[len("docs/en/") :].replace("/", "__")
    elif host == "platform.claude.com" and clean_path.startswith("cookbook/"):
        slug = "cookbook__" + clean_path[len("cookbook/") :].replace("/", "__")
    elif host == "github.com":
        slug = "github__" + clean_path.replace("/", "__")
    elif host == "anthropic.com":
        slug = "anthropic__" + clean_path.replace("/", "__")
    elif host == "claude.com":
        slug = "claude__" + clean_path.replace("/", "__")
    else:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "__", f"{host}_{clean_path}")

    # Strip dots and unsafe characters from slug so filename cannot form `.` or `..`
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", slug).strip("-_")
    if not slug:
        raise SecurityViolationError(f"URL produced empty sanitized slug: {url}")

    if len(slug) > 180:
        short_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()[:10]
        slug = f"{slug[:168]}-{short_hash}"

    rel_path = f"docs/{category}/{slug}.md"
    resolve_safe_doc_path(rel_path, docs_root=docs_root, repo_root=repo_root)
    return rel_path


def fetch_single_target(
    client: PoliteHttpClient,
    target: TargetDoc,
    cached_meta: dict[str, Any] | None = None,
    docs_root: Path = DOCS_DIR,
    repo_root: Path = REPO_ROOT,
) -> FetchedDoc:
    """
    Fetches a single target document (supporting conditional HTTP 304 reuse when `cached_meta`
    is verified intact on disk) and normalizes its Markdown body + SHA-256 digest.
    """
    rel_path = url_to_rel_path(target.url, target.category, docs_root=docs_root, repo_root=repo_root)
    cond_etag = str(cached_meta.get("etag") or "") if cached_meta else ""
    cond_lm = str(cached_meta.get("last_modified") or "") if cached_meta else ""

    if target.sync_mode == "platform_md":
        fetch_url = target.url if target.url.endswith(".md") else f"{target.url}.md"
        res = client.get_document(fetch_url, etag=cond_etag, last_modified=cond_lm)
        if res.status_code == 304 and cached_meta is not None:
            return FetchedDoc(
                rel_path=rel_path,
                title=str(cached_meta["title"]),
                source_url=target.url,
                fetch_url=fetch_url,
                category=target.category,
                sync_mode=target.sync_mode,
                body_markdown="",
                content_sha256=str(cached_meta["content_sha256"]),
                etag=res.etag,
                last_modified=res.last_modified,
                not_modified=True,
            )
        if res.status_code != 200:
            raise SyncError(f"HTTP {res.status_code} fetching {fetch_url}")

        fm, body = parse_markdown_frontmatter(res.text)
        title = str(fm.get("title") or target.seed_title or Path(target.url).name).strip()
        desc = str(fm.get("description") or "").strip()
        if desc and not body.startswith(f"# {title}"):
            body_md = f"# {title}\n\n> {desc}\n\n{body}"
        elif not body.startswith("# "):
            body_md = f"# {title}\n\n{body}"
        else:
            body_md = body

    elif target.sync_mode == "github_readme":
        parts = [p for p in urllib.parse.urlsplit(target.url).path.strip("/").split("/") if p]
        if len(parts) < 2 or any(p in (".", "..") for p in parts[:2]):
            raise SecurityViolationError(f"Invalid GitHub repo URL: {target.url}")
        owner, repo = parts[0], parts[1]
        if not re.match(r"^[A-Za-z0-9_.-]+$", owner) or not re.match(r"^[A-Za-z0-9_.-]+$", repo):
            raise SecurityViolationError(f"Unsafe GitHub owner/repo segment in {target.url}")
        fetch_url = f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD/README.md"
        res = client.get_document(fetch_url, etag=cond_etag, last_modified=cond_lm)
        if res.status_code == 304 and cached_meta is not None:
            return FetchedDoc(
                rel_path=rel_path,
                title=str(cached_meta["title"]),
                source_url=target.url,
                fetch_url=fetch_url,
                category=target.category,
                sync_mode=target.sync_mode,
                body_markdown="",
                content_sha256=str(cached_meta["content_sha256"]),
                etag=res.etag,
                last_modified=res.last_modified,
                not_modified=True,
            )
        if res.status_code != 200:
            raise SyncError(f"HTTP {res.status_code} fetching {fetch_url}")
        title = f"{owner}/{repo}"
        body_md = res.text.replace("\r\n", "\n").strip()

    elif target.sync_mode == "html_article":
        fetch_url = target.url
        res = client.get_document(fetch_url, etag=cond_etag, last_modified=cond_lm)
        if res.status_code == 304 and cached_meta is not None:
            return FetchedDoc(
                rel_path=rel_path,
                title=str(cached_meta["title"]),
                source_url=target.url,
                fetch_url=fetch_url,
                category=target.category,
                sync_mode=target.sync_mode,
                body_markdown="",
                content_sha256=str(cached_meta["content_sha256"]),
                etag=res.etag,
                last_modified=res.last_modified,
                not_modified=True,
            )
        if res.status_code != 200:
            raise SyncError(f"HTTP {res.status_code} fetching {fetch_url}")

        soup = BeautifulSoup(res.text, "html.parser")
        title_el = soup.find("h1") or soup.find("title")
        title = (
            re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip()
            if title_el
            else (target.seed_title or target.url)
        )
        container = soup.find("article") or soup.find("main") or soup.body
        if container is None or not isinstance(container, Tag):
            raise SyncError(f"Empty HTML container on {fetch_url}")
        extracted = html_node_to_markdown(container)
        if len(extracted) < 80:
            raise SyncError(
                f"Extracted article content suspiciously short ({len(extracted)} chars) on {fetch_url}"
            )
        body_md = extracted if extracted.startswith("# ") else f"# {title}\n\n{extracted}"

    else:
        raise ValueError(f"Unsupported sync_mode: {target.sync_mode}")

    normalized_body = body_md.replace("\r\n", "\n").strip() + "\n"
    content_sha256 = compute_doc_sha256(title, target.url, target.category, normalized_body)

    return FetchedDoc(
        rel_path=rel_path,
        title=title,
        source_url=target.url,
        fetch_url=fetch_url,
        category=target.category,
        sync_mode=target.sync_mode,
        body_markdown=normalized_body,
        content_sha256=content_sha256,
        etag=res.etag,
        last_modified=res.last_modified,
        not_modified=False,
    )


def build_local_markdown_file(doc: FetchedDoc, synced_at_utc: str) -> str:
    """Wraps normalized Markdown content with standardized YAML provenance & sync timestamp frontmatter."""
    safe_title = doc.title.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    header = (
        "---\n"
        f'title: "{safe_title}"\n'
        f'source_url: "{doc.source_url}"\n'
        f'fetched_from: "{doc.fetch_url}"\n'
        f'category: "{doc.category}"\n'
        f'sync_mode: "{doc.sync_mode}"\n'
        f'last_synced_utc: "{synced_at_utc}"\n'
        f'content_sha256: "{doc.content_sha256}"\n'
        "---\n\n"
    )
    return header + doc.body_markdown


def update_readme_index(
    readme_path: Path,
    docs_by_path: dict[str, dict[str, Any]],
    skipped_inactive: list[dict[str, str]],
    reference_portals: list[dict[str, Any]],
    synced_at_utc: str,
    allowed_root: Path = REPO_ROOT,
) -> None:
    """Atomically updates bounded summary and index blocks in `README.md`."""
    if not readme_path.exists():
        return
    content = readme_path.read_text(encoding="utf-8")

    stats_lines = [
        "<!-- SYNC_STATS_START -->",
        f"- **Last Synced (UTC)**: `{synced_at_utc}`",
        f"- **Active Local Markdown Docs**: **{len(docs_by_path)}** (across 4 categories)",
        f"- **Interactive Reference Portals (Direct Links)**: **{len(reference_portals)}**",
        f"- **Skipped Retired / Deprecated Model Pages**: **{len(skipped_inactive)}**",
        "<!-- SYNC_STATS_END -->",
    ]
    stats_block = "\n".join(stats_lines)
    content = re.sub(
        r"<!-- SYNC_STATS_START -->.*?<!-- SYNC_STATS_END -->",
        lambda _: stats_block,
        content,
        flags=re.DOTALL,
    )

    idx_lines = ["<!-- SYNC_INDEX_START -->"]
    for cat_key, cat_title in CATEGORY_LABELS.items():
        cat_docs = sorted(
            [d for d in docs_by_path.values() if d["category"] == cat_key],
            key=lambda x: x["rel_path"],
        )
        idx_lines.append(f"\n### {cat_title} ({len(cat_docs)} docs)\n")
        idx_lines.append("| Local Archive | Official Source URL |")
        idx_lines.append("| :--- | :--- |")
        for d in cat_docs:
            disp_title = str(d["title"]).replace("|", "\\|")
            rel_p = d["rel_path"]
            src_u = d["source_url"]
            idx_lines.append(f"| [{disp_title}]({rel_p}) | [{src_u}]({src_u}) |")
    idx_lines.append("\n<!-- SYNC_INDEX_END -->")
    idx_block = "\n".join(idx_lines)

    content = re.sub(
        r"<!-- SYNC_INDEX_START -->.*?<!-- SYNC_INDEX_END -->",
        lambda _: idx_block,
        content,
        flags=re.DOTALL,
    )
    atomic_write_text(readme_path, content, allowed_root=allowed_root)


def append_changelog(
    changelog_path: Path,
    synced_at_utc: str,
    added: list[str],
    updated: list[str],
    removed: list[dict[str, str]],
    skipped_inactive: list[dict[str, str]],
    allowed_root: Path = REPO_ROOT,
) -> None:
    """Atomically prepends a structured audit entry to `CHANGELOG.md` when repository state changes."""
    if not changelog_path.exists():
        header = (
            "# 文档同步与退役模型清理日志 (`CHANGELOG.md`)\n\n"
            "本文件由 `scripts/sync_docs.py` 自动维护，记录每次增量新增、内容更新及已下线/已弃用模型文档的自动清除明细。\n\n"
        )
    else:
        header = changelog_path.read_text(encoding="utf-8")

    section = [
        f"## [{synced_at_utc}] 自动同步审计记录",
        f"- **新增文档**：{len(added)} 篇",
        f"- **内容更新**：{len(updated)} 篇",
        f"- **清理下线/过期本地残留文档**：{len(removed)} 篇",
        f"- **抓取阶段拦截已退役/已弃用模型专属页**：{len(skipped_inactive)} 篇",
    ]
    if removed:
        section.append("\n### 已清理本地残留文档明细")
        for item in removed:
            section.append(
                f"- `{item['rel_path']}` — 清理原因：`{item['reason']}`（原 URL：{item['source_url']}）"
            )
    if added and len(added) <= 25:
        section.append("\n### 新增文档明细")
        for p in added:
            section.append(f"- `{p}`")
    elif added:
        section.append(f"\n### 新增文档明细（初始化或批量同步共 {len(added)} 篇，详见 `manifest.json`）")
    if updated:
        section.append("\n### 更新文档明细")
        for p in updated:
            section.append(f"- `{p}`")
    if skipped_inactive:
        section.append("\n### 动态拦截的已退役/已弃用模型专属页")
        for s in skipped_inactive:
            section.append(f"- `{s['url']}` -> 命中模型 `{s['model_slug']}`（官方状态：`{s['status']}`）")

    section_text = "\n".join(section) + "\n\n"
    marker = "自动清除明细。\n\n"
    if marker in header:
        idx = header.index(marker) + len(marker)
        new_text = header[:idx] + section_text + header[idx:]
    else:
        new_text = header + "\n" + section_text

    atomic_write_text(changelog_path, new_text, allowed_root=allowed_root)


def write_github_step_summary(
    *,
    dry_run: bool,
    elapsed_sec: float,
    valid_count: int,
    added_count: int,
    updated_count: int,
    unchanged_count: int,
    not_modified_304_count: int,
    purged_count: int,
    skipped_inactive_count: int,
    error_counts: Counter[str],
    fetch_errors: list[tuple[str, str, str]],
) -> None:
    """Writes a structured Markdown run summary to `$GITHUB_STEP_SUMMARY` when running in GitHub Actions."""
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_file:
        return

    lines = [
        "## Claude Prompt Docs Sync Summary",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| Mode | `{'dry-run' if dry_run else 'sync'}` |",
        f"| Duration | `{elapsed_sec:.2f}s` |",
        f"| Valid Active Docs | **{valid_count}** |",
        f"| Added | `{added_count}` |",
        f"| Updated | `{updated_count}` |",
        f"| Unchanged (SHA-256 / 304) | `{unchanged_count}` (`{not_modified_304_count}` HTTP 304 hits) |",
        f"| Purged Local Stale Docs | `{purged_count}` |",
        f"| Skipped Retired/Deprecated Pages | `{skipped_inactive_count}` |",
        f"| Fetch Errors | `{sum(error_counts.values())}` |",
        "",
    ]

    if fetch_errors:
        lines.extend(
            [
                "### Error Breakdown",
                "",
                "| Category | URL | Detail |",
                "| :--- | :--- | :--- |",
            ]
        )
        for cat, u, detail in fetch_errors[:25]:
            safe_detail = detail.replace("|", "\\|").replace("\n", " ")[:160]
            lines.append(f"| `{cat}` | `{u}` | {safe_detail} |")
        lines.append("")

    with contextlib.suppress(OSError):
        with open(summary_file, "a", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")


def run_sync(
    config_path: Path,
    manifest_path: Path,
    changelog_path: Path,
    readme_path: Path,
    docs_root: Path = DOCS_DIR,
    repo_root: Path = REPO_ROOT,
    dry_run: bool = False,
    min_threshold_override: int | None = None,
    block_private_ips: bool = True,
) -> int:
    start_ts = time.monotonic()
    config: dict[str, Any] = json.loads(config_path.read_text(encoding="utf-8"))
    policy: dict[str, Any] = config["sync_policy"]
    idx_cfg: dict[str, str] = config["index_sources"]

    min_threshold = max(
        3,
        int(
            min_threshold_override
            if min_threshold_override is not None
            else policy.get("min_valid_docs_threshold", 30)
        ),
    )
    max_error_ratio = float(policy.get("max_error_ratio", 0.20))
    allowed_hosts = frozenset(policy.get("allowed_hosts") or DEFAULT_ALLOWED_HOSTS)

    client = PoliteHttpClient(
        user_agent=str(policy["user_agent"]),
        request_interval=float(policy.get("request_interval_seconds", 0.15)),
        connect_timeout=float(policy.get("connect_timeout_seconds", 10.0)),
        read_timeout=float(policy.get("timeout_seconds", 25.0)),
        max_retries=int(policy.get("max_retries", 4)),
        backoff_base=float(policy.get("backoff_base_seconds", 1.5)),
        respect_robots=bool(policy.get("respect_robots_txt", True)),
        allowed_hosts=allowed_hosts,
        max_redirects=int(policy.get("max_redirects", 5)),
        max_response_bytes=int(policy.get("max_response_bytes", DEFAULT_MAX_RESPONSE_BYTES)),
        block_private_ips=block_private_ips,
    )

    logger.info("Step 1/5: Fetching official llms.txt & model deprecation lifecycle tables...")
    try:
        res_llms = client.get_document(idx_cfg["llms_txt_url"])
        res_dep = client.get_document(idx_cfg["model_deprecations_url"])
        res_ov = client.get_document(idx_cfg["models_overview_url"])
    except SecurityViolationError:
        raise
    except Exception as exc:
        raise CircuitBreakerError(
            f"Upstream index fetch failed ({classify_exception(exc)}), aborting sync & cleanup: {exc}"
        ) from exc

    if res_llms.status_code != 200 or res_dep.status_code != 200 or res_ov.status_code != 200:
        raise CircuitBreakerError(
            f"Upstream index returned non-200 status "
            f"(llms={res_llms.status_code}, deprecations={res_dep.status_code}, overview={res_ov.status_code}); aborting."
        )

    llms_txt = res_llms.text
    final_llms_url = res_llms.final_url
    logger.info("Resolved llms.txt canonical index: %s (%d lines)", final_llms_url, len(llms_txt.splitlines()))

    active_slugs, inactive_slugs, lifecycle_records = parse_model_lifecycle(
        deprecations_md=res_dep.text,
        models_overview_md=res_ov.text,
        exclude_retired=bool(policy.get("exclude_retired_models", True)),
        exclude_deprecated=bool(policy.get("exclude_deprecated_models", True)),
    )
    if not active_slugs:
        raise CircuitBreakerError(
            "[CIRCUIT BREAKER] Model lifecycle parser found 0 active models in upstream tables. "
            "Aborting sync to prevent schema-drift false-positive deletions."
        )
    logger.info(
        "Parsed model lifecycle: %d active model slugs, %d retired/deprecated model slugs",
        len(active_slugs),
        len(inactive_slugs),
    )

    # Load previous manifest before fetching so verified local files can send ETag / If-Modified-Since
    prev_manifest: dict[str, Any] = {}
    if manifest_path.exists():
        _assert_no_symlinks_in_chain(manifest_path, repo_root)
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prev_manifest = loaded
        except json.JSONDecodeError as exc:
            logger.warning("Ignoring malformed manifest.json (%s); rebuilding cleanly.", exc)
    raw_prev_docs = prev_manifest.get("documents", {})
    prev_docs: dict[str, dict[str, Any]] = raw_prev_docs if isinstance(raw_prev_docs, dict) else {}

    # Validate all paths stored in prev_docs upfront against path traversal / symlink injection
    validated_prev_docs: dict[str, dict[str, Any]] = {}
    for prev_rp, prev_meta in prev_docs.items():
        if not isinstance(prev_rp, str) or not isinstance(prev_meta, dict):
            continue
        resolve_safe_doc_path(prev_rp, docs_root=docs_root, repo_root=repo_root)
        validated_prev_docs[prev_rp] = prev_meta

    logger.info("Step 2/5: Merging seed configuration with incremental llms.txt discovery...")
    targets_by_url: dict[str, TargetDoc] = {}
    reference_portals: list[dict[str, Any]] = []

    for entry in config.get("seed_entries", []):
        if entry["sync_mode"] == "reference_portal":
            reference_portals.append(entry)
            continue
        targets_by_url[entry["url"]] = TargetDoc(
            url=entry["url"],
            category=entry["category"],
            sync_mode=entry["sync_mode"],
            seed_title=entry.get("title", ""),
            discovered_from="seed_sources.json",
        )

    discovered_docs = discover_targets_from_llms_txt(llms_txt, config.get("discovery_rules", []))
    newly_discovered_count = 0
    for ddoc in discovered_docs:
        if ddoc.url not in targets_by_url:
            targets_by_url[ddoc.url] = ddoc
            newly_discovered_count += 1

    logger.info(
        "Candidate sync targets before retired-model filter: %d (%d dynamically discovered from llms.txt beyond seeds)",
        len(targets_by_url),
        newly_discovered_count,
    )

    active_targets: list[TargetDoc] = []
    skipped_inactive: list[dict[str, str]] = []
    for target in sorted(targets_by_url.values(), key=lambda t: (t.category, t.url)):
        hit = match_inactive_model_target(target.url, active_slugs, inactive_slugs)
        if hit is not None:
            matched_slug, state = hit
            skipped_inactive.append(
                {
                    "url": target.url,
                    "model_slug": matched_slug,
                    "status": state,
                    "discovered_from": target.discovered_from,
                }
            )
            logger.info("Skipping %s model page: %s (matched %s)", state, target.url, matched_slug)
        else:
            active_targets.append(target)

    logger.info(
        "Step 3/5: Fetching %d active documentation pages (skipped %d retired/deprecated model pages)...",
        len(active_targets),
        len(skipped_inactive),
    )

    fetched_docs: dict[str, FetchedDoc] = {}
    fetch_errors: list[tuple[str, str, str]] = []
    error_counts: Counter[str] = Counter()

    def _worker(target: TargetDoc) -> FetchedDoc:
        rp = url_to_rel_path(target.url, target.category, docs_root=docs_root, repo_root=repo_root)
        prev_entry = validated_prev_docs.get(rp)
        cached_for_304: dict[str, Any] | None = None
        if prev_entry is not None:
            abs_p = resolve_safe_doc_path(rp, docs_root=docs_root, repo_root=repo_root)
            if verify_local_doc_integrity(
                abs_p, str(prev_entry.get("content_sha256", "")), docs_root=docs_root, repo_root=repo_root
            ):
                cached_for_304 = prev_entry
        return fetch_single_target(
            client,
            target,
            cached_meta=cached_for_304,
            docs_root=docs_root,
            repo_root=repo_root,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        future_map = {executor.submit(_worker, t): t for t in active_targets}
        for future in concurrent.futures.as_completed(future_map):
            target = future_map[future]
            try:
                fdoc = future.result()
                fetched_docs[fdoc.rel_path] = fdoc
            except Exception as exc:
                err_cat = classify_exception(exc)
                error_counts[err_cat] += 1
                logger.error("Failed to fetch %s [%s]: %s", target.url, err_cat, exc)
                fetch_errors.append((err_cat, target.url, str(exc)))

    total_attempted = len(active_targets)
    valid_count = len(fetched_docs)
    error_ratio = (len(fetch_errors) / total_attempted) if total_attempted else 1.0

    logger.info(
        "Step 4/5: Validating circuit-breaker safety thresholds "
        "(valid=%d, min_required=%d, errors=%d, error_ratio=%.2f%%)...",
        valid_count,
        min_threshold,
        len(fetch_errors),
        error_ratio * 100.0,
    )

    if valid_count < min_threshold:
        raise CircuitBreakerError(
            f"[CIRCUIT BREAKER] Valid fetched documents ({valid_count}) < minimum threshold ({min_threshold}). "
            "Aborting all file deletions and state mutations to protect existing repository docs."
        )
    if error_ratio > max_error_ratio:
        raise CircuitBreakerError(
            f"[CIRCUIT BREAKER] Upstream fetch error ratio ({error_ratio:.1%}) exceeded max allowed "
            f"({max_error_ratio:.1%}). Aborting cleanup to prevent accidental deletion during partial outage."
        )

    synced_at_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    added_paths: list[str] = []
    updated_paths: list[str] = []
    unchanged_paths: list[str] = []
    not_modified_304_count = 0
    removed_entries: list[dict[str, str]] = []
    next_manifest_docs: dict[str, dict[str, Any]] = {}

    for rel_path in sorted(fetched_docs.keys()):
        doc = fetched_docs[rel_path]
        abs_path = resolve_safe_doc_path(rel_path, docs_root=docs_root, repo_root=repo_root)
        prev_entry = validated_prev_docs.get(rel_path)

        if doc.not_modified and prev_entry is not None:
            not_modified_304_count += 1
            unchanged_paths.append(rel_path)
            next_manifest_docs[rel_path] = prev_entry
            continue

        is_intact_same = (
            prev_entry is not None
            and prev_entry.get("content_sha256") == doc.content_sha256
            and verify_local_doc_integrity(
                abs_path, doc.content_sha256, docs_root=docs_root, repo_root=repo_root
            )
        )

        if is_intact_same and prev_entry is not None:
            unchanged_paths.append(rel_path)
            # Backfill ETag/Last-Modified in memory if manifest ends up being saved due to other changes,
            # while never triggering a dirty manifest write on its own.
            merged_entry = dict(prev_entry)
            if doc.etag and not merged_entry.get("etag"):
                merged_entry["etag"] = doc.etag
            if doc.last_modified and not merged_entry.get("last_modified"):
                merged_entry["last_modified"] = doc.last_modified
            next_manifest_docs[rel_path] = merged_entry
        else:
            if prev_entry is None:
                added_paths.append(rel_path)
            else:
                updated_paths.append(rel_path)

            if not dry_run:
                atomic_write_text(
                    abs_path,
                    build_local_markdown_file(doc, synced_at_utc),
                    allowed_root=docs_root,
                )

            entry_payload: dict[str, Any] = {
                "rel_path": rel_path,
                "title": doc.title,
                "source_url": doc.source_url,
                "fetch_url": doc.fetch_url,
                "category": doc.category,
                "sync_mode": doc.sync_mode,
                "content_sha256": doc.content_sha256,
                "last_synced_utc": synced_at_utc,
            }
            if doc.etag:
                entry_payload["etag"] = doc.etag
            if doc.last_modified:
                entry_payload["last_modified"] = doc.last_modified
            next_manifest_docs[rel_path] = entry_payload

    # Identify stale docs from validated previous manifest OR untracked orphan .md files inside docs_root
    candidate_stale_paths: dict[str, str] = {
        rp: str(meta.get("source_url", ""))
        for rp, meta in validated_prev_docs.items()
        if rp not in fetched_docs
    }
    if docs_root.exists():
        _assert_no_symlinks_in_chain(docs_root, repo_root)
        for dirpath, dirnames, filenames in os.walk(docs_root, followlinks=False):
            cur_dir = Path(dirpath)
            for dname in list(dirnames):
                sub_d = cur_dir / dname
                if sub_d.is_symlink():
                    raise SecurityViolationError(f"Symlink directory detected inside docs/: {sub_d}")
            for fname in filenames:
                existing_item = cur_dir / fname
                if existing_item.is_symlink():
                    raise SecurityViolationError(f"Symlink file detected inside docs/: {existing_item}")
                if not fname.endswith(".md"):
                    continue
                rp = existing_item.relative_to(repo_root).as_posix()
                resolve_safe_doc_path(rp, docs_root=docs_root, repo_root=repo_root)
                if rp not in fetched_docs and rp not in candidate_stale_paths:
                    fm, _ = parse_markdown_frontmatter(
                        existing_item.read_text(encoding="utf-8", errors="replace")
                    )
                    candidate_stale_paths[rp] = str(fm.get("source_url", "local_orphan"))

    for stale_rp, stale_url in sorted(candidate_stale_paths.items()):
        stale_abs = resolve_safe_doc_path(stale_rp, docs_root=docs_root, repo_root=repo_root)
        hit = match_inactive_model_target(stale_url or stale_rp, active_slugs, inactive_slugs)
        if hit is not None:
            reason = f"retired_or_deprecated_model:{hit[0]}({hit[1]})"
        else:
            reason = "removed_upstream_or_delisted"

        removed_entries.append({"rel_path": stale_rp, "source_url": stale_url, "reason": reason})
        logger.info("Purging stale/retired local doc: %s (reason=%s, dry_run=%s)", stale_rp, reason, dry_run)
        if not dry_run and stale_abs.exists():
            stale_abs.unlink()

    has_content_changes = bool(added_paths or updated_paths or removed_entries or not manifest_path.exists())
    elapsed_sec = time.monotonic() - start_ts

    logger.info(
        "Step 5/5: Sync summary -> added=%d, updated=%d, unchanged=%d (304_hits=%d), purged=%d, "
        "errors=%d, elapsed=%.2fs, dry_run=%s",
        len(added_paths),
        len(updated_paths),
        len(unchanged_paths),
        not_modified_304_count,
        len(removed_entries),
        len(fetch_errors),
        elapsed_sec,
        dry_run,
    )

    write_github_step_summary(
        dry_run=dry_run,
        elapsed_sec=elapsed_sec,
        valid_count=valid_count,
        added_count=len(added_paths),
        updated_count=len(updated_paths),
        unchanged_count=len(unchanged_paths),
        not_modified_304_count=not_modified_304_count,
        purged_count=len(removed_entries),
        skipped_inactive_count=len(skipped_inactive),
        error_counts=error_counts,
        fetch_errors=fetch_errors,
    )

    if dry_run:
        logger.info("Dry-run complete. No files were written or deleted.")
        return EXIT_SUCCESS

    if not has_content_changes:
        logger.info(
            "Repository documentation content is 100%% unchanged. Preserving clean working tree (zero churn)."
        )
        return EXIT_SUCCESS

    manifest_payload: dict[str, Any] = {
        "schema_version": "1.1",
        "last_updated_utc": synced_at_utc,
        "canonical_llms_txt": final_llms_url,
        "summary": {
            "total_synced_docs": len(next_manifest_docs),
            "reference_portals_count": len(reference_portals),
            "added_in_last_sync": len(added_paths),
            "updated_in_last_sync": len(updated_paths),
            "not_modified_304_in_last_sync": not_modified_304_count,
            "purged_in_last_sync": len(removed_entries),
            "skipped_inactive_model_pages_count": len(skipped_inactive),
        },
        "inactive_models_detected": sorted(
            [r for r in lifecycle_records if r["status"] in ("Retired", "Deprecated")],
            key=lambda x: (x["status"], x["model_id"]),
        ),
        "skipped_inactive_model_pages": skipped_inactive,
        "documents": next_manifest_docs,
    }
    atomic_write_text(
        manifest_path,
        json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n",
        allowed_root=repo_root,
    )

    if added_paths or updated_paths or removed_entries:
        append_changelog(
            changelog_path=changelog_path,
            synced_at_utc=synced_at_utc,
            added=added_paths,
            updated=updated_paths,
            removed=removed_entries,
            skipped_inactive=skipped_inactive,
            allowed_root=repo_root,
        )

    update_readme_index(
        readme_path=readme_path,
        docs_by_path=next_manifest_docs,
        skipped_inactive=skipped_inactive,
        reference_portals=reference_portals,
        synced_at_utc=synced_at_utc,
        allowed_root=repo_root,
    )
    logger.info("Atomically updated manifest.json, CHANGELOG.md, and README.md.")
    return EXIT_SUCCESS


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sync official Anthropic Claude prompt engineering docs and prune retired model archives."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to seed_sources.json")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH, help="Path to manifest.json")
    parser.add_argument("--changelog", type=Path, default=DEFAULT_CHANGELOG_PATH, help="Path to CHANGELOG.md")
    parser.add_argument("--readme", type=Path, default=DEFAULT_README_PATH, help="Path to README.md")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify discovery, fetching, and pruning without modifying disk",
    )
    parser.add_argument(
        "--min-valid-docs",
        type=int,
        default=None,
        help="Override minimum valid document count circuit-breaker threshold (minimum floor: 3)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        return run_sync(
            config_path=args.config,
            manifest_path=args.manifest,
            changelog_path=args.changelog,
            readme_path=args.readme,
            dry_run=args.dry_run,
            min_threshold_override=args.min_valid_docs,
        )
    except CircuitBreakerError as cb_err:
        logger.critical("%s", cb_err)
        return EXIT_CIRCUIT_BREAKER
    except SecurityViolationError as sec_err:
        logger.critical("[SECURITY VIOLATION] %s", sec_err)
        return EXIT_SECURITY_ERROR
    except Exception as exc:
        logger.exception("Unhandled fatal error during documentation sync: %s", exc)
        return EXIT_FATAL_ERROR


if __name__ == "__main__":
    sys.exit(main())
