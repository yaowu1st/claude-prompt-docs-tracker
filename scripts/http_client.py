"""
Modern Async HTTP/2 Transport, Pre-Connect DNS-Pinned SSRF Network Backend, URL Canonicalizer,
Log/Credential Redaction, Adaptive Per-Host Rate Limiting, Tiered Retries & Circuit Breaker.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import email.utils
import io
import ipaddress
import logging
import os
import random
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable

import httpcore
import httpx
import httpx._decoders as _httpx_decoders

from schemas import (
    DEFAULT_ALLOWED_HOSTS,
    DEFAULT_MAX_RESPONSE_BYTES,
    HostCircuitOpenError,
    ResponseTooLargeError,
    SecurityViolationError,
    SyncError,
    UnsupportedContentTypeError,
    validate_safe_header_token,
)

# ==============================================================================
# Register Python 3.14+ stdlib `compression.zstd` decoder in httpx when `zstandard` C-ext is absent
# ==============================================================================

try:
    import compression.zstd as _stdlib_zstd  # Python 3.14+ standard library
except ImportError:  # pragma: no cover
    _stdlib_zstd = None  # type: ignore[assignment]


if "zstd" not in _httpx_decoders.SUPPORTED_DECODERS and _stdlib_zstd is not None:

    class _StdlibZstdDecoder(_httpx_decoders.ContentDecoder):
        """RFC 8878 `zstd` decoder backed by Python 3.14+ stdlib `compression.zstd`."""

        def __init__(self) -> None:
            self._decompressor = _stdlib_zstd.ZstdDecompressor()
            self._seen_data = False

        def decode(self, data: bytes) -> bytes:
            if not data:
                return b""
            self._seen_data = True
            out = io.BytesIO()
            try:
                out.write(self._decompressor.decompress(data))
                while self._decompressor.eof and self._decompressor.unused_data:
                    leftover = self._decompressor.unused_data
                    self._decompressor = _stdlib_zstd.ZstdDecompressor()
                    out.write(self._decompressor.decompress(leftover))
            except Exception as exc:
                raise httpx.DecodingError(f"zstd decompression failed: {exc}") from exc
            return out.getvalue()

        def flush(self) -> bytes:
            if not self._seen_data:
                return b""
            if not self._decompressor.eof:
                raise httpx.DecodingError("Zstandard stream truncated before EOF")
            return b""

    _httpx_decoders.SUPPORTED_DECODERS["zstd"] = _StdlibZstdDecoder


def build_negotiated_accept_encoding() -> str:
    """Builds `Accept-Encoding: zstd, br, gzip, deflate` strictly from registered decoders."""
    preferred = ("zstd", "br", "gzip", "deflate")
    active = [enc for enc in preferred if enc in _httpx_decoders.SUPPORTED_DECODERS]
    return ", ".join(active) if active else "identity"


NEGOTIATED_ACCEPT_ENCODING: str = build_negotiated_accept_encoding()

# Document MIME allowlist: `application/json` is intentionally excluded so JSON API error envelopes fail closed
ALLOWED_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "text/markdown",
        "text/x-markdown",
        "text/plain",
        "text/html",
        "application/xhtml+xml",
    }
)
XML_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "application/xml",
        "text/xml",
    }
)

# Retryable HTTP status codes (transient congestion / upstream gateway errors)
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 429, 502, 503, 504})
REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})

STREAM_CHUNK_SIZE: int = 65_536
ROBOTS_MAX_BYTES: int = 524_288
DNS_CACHE_TTL_SECONDS: float = 60.0
TUN_FAKE_IPV4_NET: ipaddress.IPv4Network = ipaddress.IPv4Network("198.18.0.0/15")

# Pre-compiled Regexes for Redaction, Charset, and URL Canonicalization
CHARSET_PARAM_RE: re.Pattern[str] = re.compile(
    r"charset\s*=\s*['\"]?([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
MULTI_SLASH_RE: re.Pattern[str] = re.compile(r"/{2,}")

SENSITIVE_QUERY_KEYS: frozenset[str] = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "api_key",
        "apikey",
        "key",
        "secret",
        "client_secret",
        "password",
        "passwd",
        "sig",
        "signature",
        "x-amz-signature",
        "x-amz-credential",
        "x-amz-security-token",
        "code",
        "auth",
        "authorization",
        "session",
        "jwt",
    }
)

TRACKING_QUERY_KEYS: frozenset[str] = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "_hsenc",
        "_hsmi",
        "mkt_tok",
        "igshid",
        "spm",
    }
)

URL_USERINFO_SECRET_RE: re.Pattern[str] = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@\"']+)@"
)
SENSITIVE_QUERY_PARAM_RE: re.Pattern[str] = re.compile(
    r"([?&](?:token|access_token|refresh_token|id_token|api_key|apikey|key|secret|client_secret|"
    r"password|passwd|sig|signature|x-amz-signature|x-amz-credential|x-amz-security-token|"
    r"code|auth|authorization|session|jwt)=)([^&#\s\"']+)",
    re.IGNORECASE,
)
SENSITIVE_HEADER_INLINE_RE: re.Pattern[str] = re.compile(
    r"((?:authorization|proxy-authorization|x-api-key|cookie|set-cookie)\s*[:=]\s*"
    r"(?:(?:bearer|basic|token)\s+)?)([A-Za-z0-9._~+/=-]{6,})",
    re.IGNORECASE,
)
SENSITIVE_KNOWN_TOKEN_RE: re.Pattern[str] = re.compile(
    r"\b(?:ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|sk-ant-[A-Za-z0-9_-]{16,}|x-access-token:[^\s\"'@]+)"
)

HOST_CANONICAL_ALIASES: dict[str, str] = {
    "anthropic.com": "www.anthropic.com",
    "www.claude.com": "claude.com",
    "www.github.com": "github.com",
}

logger = logging.getLogger("sync_docs")


# ==============================================================================
# Structured Log & Telemetry Redaction
# ==============================================================================


def _redact_url_userinfo_match(match: re.Match[str]) -> str:
    scheme_prefix = match.group(1)
    userinfo = match.group(2)
    if ":" in userinfo:
        user_part, _ = userinfo.split(":", 1)
        safe_user = SENSITIVE_KNOWN_TOKEN_RE.sub("REDACTED_TOKEN", user_part)
        return f"{scheme_prefix}{safe_user}:REDACTED@"
    return f"{scheme_prefix}REDACTED@"


def redact_sensitive_text(text: str) -> str:
    """Scrubs URL basic-auth credentials, sensitive query params, auth headers, and API tokens."""
    if not text:
        return text
    scrubbed = URL_USERINFO_SECRET_RE.sub(_redact_url_userinfo_match, text)
    scrubbed = SENSITIVE_QUERY_PARAM_RE.sub(r"\1REDACTED", scrubbed)
    scrubbed = SENSITIVE_HEADER_INLINE_RE.sub(r"\1REDACTED", scrubbed)
    scrubbed = SENSITIVE_KNOWN_TOKEN_RE.sub("REDACTED_TOKEN", scrubbed)
    return scrubbed


class RedactingLogFilter(logging.Filter):
    """Logging filter that automatically scrubs secrets from formatted log messages and fallback raw args."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_sensitive_text(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            record.msg = redact_sensitive_text(str(record.msg))
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {k: redact_sensitive_text(str(v)) for k, v in record.args.items()}
                elif isinstance(record.args, tuple):
                    record.args = tuple(redact_sensitive_text(str(a)) for a in record.args)
                else:
                    record.args = ()
        return True


def install_log_redaction(target_logger: logging.Logger) -> None:
    if not any(isinstance(f, RedactingLogFilter) for f in target_logger.filters):
        target_logger.addFilter(RedactingLogFilter())


install_log_redaction(logger)
for _noisy_logger_name in ("httpx", "httpcore"):
    _lib_logger = logging.getLogger(_noisy_logger_name)
    _lib_logger.setLevel(logging.WARNING)
    install_log_redaction(_lib_logger)


# ==============================================================================
# Strict URL Canonicalization
# ==============================================================================


def canonicalize_url(raw_url: str, *, strip_md_suffix: bool = False) -> str:
    """
    Normalizes an HTTPS URL prior to queue insertion and deduplication:
    - Rejects control chars, whitespace, non-HTTPS schemes, credentials, non-443 ports, IP literals & `..`
    - Lowercases hostname and canonicalizes known `www.` / apex aliases consistently
    - Strips `#` fragments and tracking query parameters (`utm_*`, `fbclid`, `gclid`, etc.)
    - Sorts remaining query parameters lexicographically
    - Collapses redundant `/` and strips trailing slashes (preserving root `/`)
    """
    safe_display = redact_sensitive_text(repr(raw_url))
    if not raw_url or any(ch in raw_url for ch in ("\x00", "\r", "\n", "\t", " ")):
        raise SecurityViolationError(f"Malformed or control-character URL rejected: {safe_display}")

    parsed = urllib.parse.urlsplit(raw_url)
    safe_url = redact_sensitive_text(raw_url)
    if parsed.scheme.lower() != "https":
        raise SecurityViolationError(f"Non-HTTPS scheme '{parsed.scheme}' is forbidden: {safe_url}")
    if parsed.username is not None or parsed.password is not None:
        raise SecurityViolationError(f"Embedded URL credentials are forbidden: {safe_url}")

    try:
        port = parsed.port
    except ValueError as exc:
        raise SecurityViolationError(f"Invalid URL port in {safe_url}: {exc}") from exc
    if port not in (None, 443):
        raise SecurityViolationError(f"Non-standard HTTPS port '{port}' is forbidden: {safe_url}")

    raw_host = (parsed.hostname or "").lower().rstrip(".")
    if not raw_host:
        raise SecurityViolationError(f"Missing hostname in URL: {safe_url}")

    try:
        ipaddress.ip_address(raw_host)
        raise SecurityViolationError(f"Direct IP literal URLs are forbidden: {safe_url}")
    except ValueError:
        pass

    host = HOST_CANONICAL_ALIASES.get(raw_host, raw_host)

    # Check raw path segments BEFORE collapsing so `.` or `..` traversal attempts are caught
    raw_segments = [seg for seg in parsed.path.split("/") if seg]
    for seg in raw_segments:
        decoded_seg = urllib.parse.unquote(seg)
        if seg in (".", "..") or decoded_seg in (".", "..") or "/" in decoded_seg or "\\" in decoded_seg:
            raise SecurityViolationError(f"Path traversal segment in URL rejected: {safe_url}")

    norm_path = "/" + "/".join(raw_segments) if raw_segments else ""
    norm_path = MULTI_SLASH_RE.sub("/", norm_path)
    if len(norm_path) > 1 and norm_path.endswith("/"):
        norm_path = norm_path.rstrip("/")
    if strip_md_suffix and norm_path.endswith(".md") and len(norm_path) > 3:
        norm_path = norm_path[:-3]

    # Strip `utm_*` and known tracking params; sort remaining query params lexicographically
    clean_query = ""
    if parsed.query:
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        filtered_pairs = [
            (k, v)
            for k, v in pairs
            if not k.lower().startswith("utm_") and k.lower() not in TRACKING_QUERY_KEYS
        ]
        filtered_pairs.sort(key=lambda kv: (kv[0], kv[1]))
        if filtered_pairs:
            clean_query = urllib.parse.urlencode(filtered_pairs, doseq=True)

    return urllib.parse.urlunsplit(("https", host, norm_path, clean_query, ""))


# ==============================================================================
# SSRF Public-IP Validation, Pre-Connect DNS-Pinned Backend & UTF-8 Decoder
# ==============================================================================


def is_globally_routable_ip(raw_ip: str, allow_tun_fake_ip: bool = False) -> bool:
    """
    Returns True strictly for globally routable unicast public IPv4/IPv6 addresses.
    Always blocks loopback, RFC1918 LAN, link-local / cloud IMDS (169.254.0.0/16),
    CGNAT (100.64.0.0/10), multicast, unspecified, and IPv6 ULA (fc00::/7).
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


def _extract_and_validate_public_ips(hostname: str, addr_infos: list[Any]) -> tuple[str, ...]:
    """Validates all resolved `getaddrinfo` records and returns deduplicated public IP literals."""
    if not addr_infos:
        raise httpx.ConnectError(f"DNS resolution returned no addresses for {hostname}")
    allow_tun = _allow_local_tun_fake_ip()
    validated_ips: list[str] = []
    seen: set[str] = set()
    for item in addr_infos:
        sockaddr = item[4]
        ip_str = str(sockaddr[0]).split("%", 1)[0].strip()
        if not is_globally_routable_ip(ip_str, allow_tun_fake_ip=allow_tun):
            raise SecurityViolationError(
                f"SSRF protection blocked non-public IP {ip_str} resolved for host '{hostname}'"
            )
        if ip_str not in seen:
            seen.add(ip_str)
            validated_ips.append(ip_str)
    return tuple(validated_ips)


def validate_url_target(
    url: str,
    allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS,
    block_private_ips: bool = True,
) -> urllib.parse.SplitResult:
    """Synchronous URL scheme/port/allowlist & DNS public-IP validator."""
    safe_repr = redact_sensitive_text(repr(url))
    if not url or any(ch in url for ch in ("\x00", "\r", "\n", "\t", " ")):
        raise SecurityViolationError(f"Malformed or control-character URL rejected: {safe_repr}")

    parsed = urllib.parse.urlsplit(url)
    safe_url = redact_sensitive_text(url)
    if parsed.scheme.lower() != "https":
        raise SecurityViolationError(f"Non-HTTPS scheme '{parsed.scheme}' is forbidden: {safe_url}")

    if parsed.username is not None or parsed.password is not None:
        raise SecurityViolationError(f"Embedded URL credentials are forbidden: {safe_url}")

    try:
        port = parsed.port
    except ValueError as exc:
        raise SecurityViolationError(f"Invalid URL port in {safe_url}: {exc}") from exc

    if port not in (None, 443):
        raise SecurityViolationError(f"Non-standard HTTPS port '{port}' is forbidden: {safe_url}")

    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        raise SecurityViolationError(f"Missing hostname in URL: {safe_url}")

    try:
        ipaddress.ip_address(hostname)
        raise SecurityViolationError(f"Direct IP literal URLs are forbidden: {safe_url}")
    except ValueError:
        pass

    if hostname not in allowed_hosts:
        raise SecurityViolationError(f"Host '{hostname}' is not in trusted allowlist: {safe_url}")

    if block_private_ips:
        try:
            addr_infos = socket.getaddrinfo(hostname, port or 443, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise httpx.ConnectError(f"DNS resolution failed for {hostname}: {exc}") from exc
        _extract_and_validate_public_ips(hostname, addr_infos)

    return parsed


@dataclass
class _ValidatedDnsCacheEntry:
    ips: tuple[str, ...]
    expires_at: float


class _ValidatedDnsResolver:
    """
    Async stampede-safe DNS resolver that validates EVERY returned IP address and caches
    the validated public IP tuple so TCP connections dial pinned IPs directly (zero DNS rebinding).
    """

    def __init__(self, ttl_seconds: float = DNS_CACHE_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._cache: dict[tuple[str, int], _ValidatedDnsCacheEntry] = {}
        self._locks: dict[tuple[str, int], asyncio.Lock] = {}

    async def resolve_public_ips(self, hostname: str, port: int = 443) -> tuple[str, ...]:
        norm_host = hostname.lower().rstrip(".")
        key = (norm_host, port)
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached is not None and cached.expires_at > now:
            return cached.ips

        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            cached = self._cache.get(key)
            if cached is not None and cached.expires_at > time.monotonic():
                return cached.ips
            try:
                # Invoke `socket.getaddrinfo` via lambda so runtime `unittest.mock.patch` hooks work
                addr_infos = await asyncio.to_thread(
                    lambda: socket.getaddrinfo(norm_host, port, 0, socket.SOCK_STREAM)
                )
            except socket.gaierror as exc:
                raise httpx.ConnectError(f"DNS resolution failed for {norm_host}: {exc}") from exc

            ips = _extract_and_validate_public_ips(norm_host, addr_infos)
            self._cache[key] = _ValidatedDnsCacheEntry(
                ips=ips,
                expires_at=time.monotonic() + self._ttl,
            )
            return ips


class SSRFPinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """
    Wraps `httpcore`'s `AsyncNetworkBackend` to eliminate TOCTOU DNS-rebinding attacks:
    - Enforces `allowed_hosts` and port `443` at socket dial time
    - Resolves and validates public IPs ONCE via `_ValidatedDnsResolver`
    - Dials `connect_tcp(host=validated_ip, ...)` directly while `httpcore` preserves
      `server_hostname=original_host` during `start_tls()` for SNI and X.509 cert verification!
    """

    def __init__(
        self,
        inner: httpcore.AsyncNetworkBackend,
        allowed_hosts: frozenset[str],
        resolver: _ValidatedDnsResolver,
    ) -> None:
        self._inner = inner
        self._allowed_hosts = allowed_hosts
        self._resolver = resolver

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        norm_host = host.lower().rstrip(".")
        try:
            ipaddress.ip_address(norm_host)
            raise SecurityViolationError(f"Direct IP literal socket dial blocked: {norm_host}")
        except ValueError:
            pass

        if norm_host not in self._allowed_hosts:
            raise SecurityViolationError(f"Socket dial blocked for untrusted host '{norm_host}'")
        if port != 443:
            raise SecurityViolationError(f"Socket dial blocked for non-443 port {port} on '{norm_host}'")

        public_ips = await self._resolver.resolve_public_ips(norm_host, port)
        last_err: Exception | None = None
        for target_ip in public_ips:
            try:
                return await self._inner.connect_tcp(
                    host=target_ip,
                    port=port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_err = exc
                continue
        if last_err is not None:
            raise last_err
        raise httpcore.ConnectError(f"Unable to connect to any validated public IP for {norm_host}")

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise SecurityViolationError(f"Unix domain socket connections are forbidden: {path!r}")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _verify_httpx_peer_ip(resp: httpx.Response, block_private_ips: bool, via_proxy: bool = False) -> None:
    """
    Defense-in-depth post-connect peer-IP verifier inspecting `peer_ip`, `httpcore` `AnyIOStream`
    `server_addr`, raw `socket.getpeername()`, and `peername`.
    """
    if not block_private_ips or via_proxy:
        return
    peer_ip: str | None = None
    ext = getattr(resp, "extensions", None) or {}
    if "peer_ip" in ext:
        peer_ip = str(ext["peer_ip"])
    else:
        net_stream = ext.get("network_stream")
        if net_stream is not None and hasattr(net_stream, "get_extra_info"):
            for key in ("server_addr", "peername"):
                addr = net_stream.get_extra_info(key)
                if isinstance(addr, tuple) and addr:
                    peer_ip = str(addr[0])
                    break
            if not peer_ip:
                sock = net_stream.get_extra_info("socket")
                if sock is not None and hasattr(sock, "getpeername"):
                    try:
                        peer = sock.getpeername()
                        if isinstance(peer, tuple) and peer:
                            peer_ip = str(peer[0])
                    except OSError:
                        peer_ip = None

    if peer_ip and not is_globally_routable_ip(peer_ip, allow_tun_fake_ip=_allow_local_tun_fake_ip()):
        raise SecurityViolationError(
            f"Post-connect SSRF protection blocked non-public peer IP {peer_ip}"
        )


def decode_http_bytes(raw_bytes: bytes, content_type_header: str = "") -> str:
    """
    Decodes HTTP response bytes strictly preferring UTF-8, completely eliminating RFC-2616
    `ISO-8859-1` fallback Mojibake when `Content-Type` omits `charset`.
    """
    if b"\x00" in raw_bytes:
        raise UnsupportedContentTypeError("Binary NUL byte detected in response payload")

    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass

    m_charset = CHARSET_PARAM_RE.search(content_type_header or "")
    if m_charset:
        declared = m_charset.group(1).strip().lower()
        if declared not in ("utf-8", "utf8", "utf-8-sig"):
            try:
                return raw_bytes.decode(declared)
            except (LookupError, UnicodeDecodeError):
                pass

    logger.warning("Malformed byte sequence encountered; falling back to UTF-8 with replacement characters.")
    return raw_bytes.decode("utf-8", errors="replace")


def parse_retry_after_seconds(header_value: str | None, max_wait: float = 30.0) -> float | None:
    """
    Parses RFC 9110 `Retry-After` header supporting BOTH delta-seconds (`Retry-After: 5`)
    and IMF-fixdate HTTP timestamps (`Retry-After: Sat, 28 Nov 2026 20:05:00 GMT`).
    """
    if not header_value:
        return None
    cleaned = header_value.strip()
    if not cleaned:
        return None

    # 1. Delta-seconds (integer or float)
    try:
        secs = float(cleaned)
        if secs >= 0:
            return min(max_wait, secs)
        return 0.0
    except ValueError:
        pass

    # 2. RFC 9110 HTTP-date
    try:
        parsed_dt = email.utils.parsedate_to_datetime(cleaned)
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=dt.timezone.utc)
        now_utc = dt.datetime.now(dt.timezone.utc)
        delta = (parsed_dt - now_utc).total_seconds()
        return max(0.0, min(max_wait, delta))
    except (TypeError, ValueError, OverflowError):
        return None


def classify_exception(exc: BaseException) -> str:
    """Maps exceptions into structured observability categories."""
    from schemas import SchemaValidationError, Soft200Error

    if isinstance(exc, SecurityViolationError):
        return "security_blocked"
    if isinstance(exc, SchemaValidationError):
        return "schema_validation_error"
    if isinstance(exc, Soft200Error):
        return "soft_200_rejected"
    if isinstance(exc, HostCircuitOpenError):
        return "host_circuit_open"
    if isinstance(exc, ResponseTooLargeError):
        return "payload_too_large"
    if isinstance(exc, UnsupportedContentTypeError):
        return "unsupported_content_type"
    if isinstance(exc, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(exc, httpx.ReadTimeout):
        return "read_timeout"
    if isinstance(exc, httpx.PoolTimeout):
        return "pool_timeout"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        msg_lower = str(exc).lower()
        if "ssl" in msg_lower or "certificate" in msg_lower or "tls" in msg_lower:
            return "ssl_error"
        return "connection_error"
    if isinstance(exc, httpx.DecodingError):
        return "decoding_error"
    if isinstance(exc, httpx.HTTPError):
        return "http_transport_error"
    if isinstance(exc, PermissionError):
        return "robots_disallowed"
    return "fetch_or_parse_error"


# ==============================================================================
# Adaptive Per-Host Controller (Concurrency Isolation + EWMA Pacing + Circuit Breaker)
# ==============================================================================


@dataclass
class _HostRuntimeState:
    semaphore: asyncio.Semaphore
    lock: asyncio.Lock
    next_allowed_ts: float = 0.0
    current_interval: float = 0.05
    ewma_rtt_sec: float | None = None
    consecutive_failures: int = 0
    circuit_open: bool = False


class AdaptiveHostController:
    """
    Isolates concurrency, adaptive request pacing, and consecutive-failure circuit breaking
    per upstream hostname so congestion on one host never starves or blocks other hosts.
    """

    def __init__(
        self,
        *,
        per_host_concurrency: int = 6,
        base_interval: float = 0.05,
        max_interval: float = 5.0,
        circuit_breaker_threshold: int = 8,
    ) -> None:
        self.per_host_concurrency = max(1, int(per_host_concurrency))
        self.base_interval = max(0.0, float(base_interval))
        self.max_interval = max(self.base_interval, float(max_interval))
        self.circuit_breaker_threshold = max(2, int(circuit_breaker_threshold))
        self._states: dict[str, _HostRuntimeState] = {}

    def _get_state(self, host: str) -> _HostRuntimeState:
        norm = host.lower().rstrip(".")
        st = self._states.get(norm)
        if st is None:
            st = _HostRuntimeState(
                semaphore=asyncio.Semaphore(self.per_host_concurrency),
                lock=asyncio.Lock(),
                current_interval=self.base_interval,
            )
            self._states[norm] = st
        return st

    def assert_circuit_closed(self, host: str) -> None:
        st = self._get_state(host)
        if st.circuit_open:
            raise HostCircuitOpenError(
                f"Per-host circuit breaker OPEN for '{host}' after "
                f"{st.consecutive_failures} consecutive failures"
            )

    def semaphore_for(self, host: str) -> asyncio.Semaphore:
        return self._get_state(host).semaphore

    async def wait_for_slot(self, host: str) -> None:
        self.assert_circuit_closed(host)
        st = self._get_state(host)
        async with st.lock:
            now = time.monotonic()
            if st.current_interval <= 0 and st.next_allowed_ts <= now:
                return
            scheduled = max(now, st.next_allowed_ts)
            st.next_allowed_ts = scheduled + st.current_interval
            wait = scheduled - now
        if wait > 0:
            await asyncio.sleep(wait)

    async def record_success(self, host: str, rtt_sec: float) -> None:
        st = self._get_state(host)
        async with st.lock:
            st.consecutive_failures = 0
            st.circuit_open = False
            prev_ewma = st.ewma_rtt_sec
            if prev_ewma is None:
                st.ewma_rtt_sec = rtt_sec
            else:
                # Detect RTT spike (> 2.5x baseline EWMA and > 1.2s) -> adaptive slowdown even if base_interval == 0
                if rtt_sec > max(1.2, prev_ewma * 2.5):
                    bumped = max(0.10, st.current_interval * 1.5)
                    st.current_interval = min(max(0.10, self.max_interval), bumped)
                else:
                    # Gradual AIMD recovery back toward base_interval (snapping near-zero back to 0.0)
                    decayed = st.current_interval * 0.85
                    if self.base_interval == 0.0 and decayed < 0.01:
                        st.current_interval = 0.0
                    else:
                        st.current_interval = max(self.base_interval, decayed)
                st.ewma_rtt_sec = (0.25 * rtt_sec) + (0.75 * prev_ewma)

    async def record_congestion(self, host: str, retry_after_sec: float | None = None) -> None:
        """Called on HTTP 429 or 503 to dynamically slow down all coroutines targeting `host`."""
        st = self._get_state(host)
        async with st.lock:
            bumped = max(0.20, st.current_interval * 2.0) if st.current_interval > 0 else 0.20
            st.current_interval = min(max(0.20, self.max_interval), bumped)
            if retry_after_sec is not None and retry_after_sec > 0:
                st.next_allowed_ts = max(st.next_allowed_ts, time.monotonic() + retry_after_sec)

    async def record_failure(self, host: str, counts_toward_circuit: bool = True) -> None:
        if not counts_toward_circuit:
            return
        st = self._get_state(host)
        async with st.lock:
            st.consecutive_failures += 1
            if st.consecutive_failures >= self.circuit_breaker_threshold:
                st.circuit_open = True
                logger.error(
                    "Per-host circuit breaker TRIPPED for '%s' (%d consecutive failures)",
                    host,
                    st.consecutive_failures,
                )


# ==============================================================================
# Modern Async HTTP/2 Client (`AsyncPoliteHttpClient`) + Sync Facade (`PoliteHttpClient`)
# ==============================================================================


@dataclass(frozen=True)
class HttpFetchResult:
    status_code: int
    final_url: str
    text: str
    etag: str = ""
    last_modified: str = ""
    content_type: str = ""
    http_version: str = "HTTP/2"
    elapsed_ms: float = 0.0


class AsyncPoliteHttpClient:
    """
    High-performance async HTTP/2 client (`httpx.AsyncClient(http2=True)`) featuring:
    - 4-tier granular timeouts (`connect`, `read`, `write`, `pool`) & connection pooling
    - `Accept-Encoding: zstd, br, gzip, deflate` high-ratio compression negotiation
    - Global + per-domain `asyncio.Semaphore` backpressure & adaptive RTT/429 rate limiting
    - Pre-connect DNS-pinned SSRF network backend + post-connect peer-IP + per-hop `robots.txt`
    - Bounded streaming (`aiter_bytes`) protecting against uncompressed & zip-bomb OOM DoS
    - Tiered retries (RFC 9110 `Retry-After` + jittered backoff on transient errors, fast-fail on 400/404)
    """

    def __init__(
        self,
        user_agent: str,
        *,
        request_interval: float = 0.05,
        max_request_interval: float = 5.0,
        connect_timeout: float = 10.0,
        read_timeout: float = 25.0,
        write_timeout: float = 10.0,
        pool_timeout: float = 15.0,
        max_concurrency: int = 16,
        per_host_concurrency: int = 6,
        max_retries: int = 4,
        backoff_base: float = 1.5,
        per_host_circuit_breaker_threshold: int = 8,
        respect_robots: bool = True,
        allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS,
        max_redirects: int = 5,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        block_private_ips: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.user_agent = user_agent
        self.request_interval = max(0.0, float(request_interval))
        self.max_request_interval = max(self.request_interval, float(max_request_interval))
        self.connect_timeout = max(0.5, float(connect_timeout))
        self.read_timeout = max(0.5, float(read_timeout))
        self.write_timeout = max(0.5, float(write_timeout))
        self.pool_timeout = max(0.5, float(pool_timeout))
        self.max_concurrency = max(1, int(max_concurrency))
        self.per_host_concurrency = max(1, int(per_host_concurrency))
        self.max_retries = max(0, int(max_retries))
        self.backoff_base = max(1.0, float(backoff_base))
        self.per_host_circuit_breaker_threshold = max(2, int(per_host_circuit_breaker_threshold))
        self.respect_robots = respect_robots
        self.allowed_hosts = frozenset(h.lower().rstrip(".") for h in allowed_hosts)
        self.max_redirects = max(0, int(max_redirects))
        self.max_response_bytes = max(1024, int(max_response_bytes))
        self.block_private_ips = block_private_ips
        self._custom_transport = transport

        self.timeout = httpx.Timeout(
            connect=self.connect_timeout,
            read=self.read_timeout,
            write=self.write_timeout,
            pool=self.pool_timeout,
        )
        self.limits = httpx.Limits(
            max_connections=max(20, self.max_concurrency * 2),
            max_keepalive_connections=max(10, self.max_concurrency),
            keepalive_expiry=30.0,
        )

        self._global_sem = asyncio.Semaphore(self.max_concurrency)
        self._host_controller = AdaptiveHostController(
            per_host_concurrency=self.per_host_concurrency,
            base_interval=self.request_interval,
            max_interval=self.max_request_interval,
            circuit_breaker_threshold=self.per_host_circuit_breaker_threshold,
        )
        self._client: httpx.AsyncClient | None = None
        sys_proxies = (
            urllib.request.getproxies()
            if (self._custom_transport is None and _allow_local_tun_fake_ip())
            else {}
        )
        self._via_env_proxy = self._custom_transport is None and bool(
            os.environ.get("HTTPS_PROXY")
            or os.environ.get("https_proxy")
            or os.environ.get("ALL_PROXY")
            or os.environ.get("all_proxy")
            or sys_proxies.get("https")
            or sys_proxies.get("all")
        )

        self._robots_locks: dict[str, asyncio.Lock] = {}
        self._robots_cache: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._dns_resolver = _ValidatedDnsResolver(ttl_seconds=DNS_CACHE_TTL_SECONDS)

        # Observability telemetry
        self.latencies_ms: list[float] = []
        self.protocol_counts: Counter[str] = Counter()

    async def __aenter__(self) -> AsyncPoliteHttpClient:
        await self._ensure_client()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            kwargs: dict[str, Any] = {
                "follow_redirects": False,
                "timeout": self.timeout,
                "limits": self.limits,
                "headers": {
                    "User-Agent": self.user_agent,
                    "Accept": "text/markdown,text/plain,text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                    "Accept-Encoding": NEGOTIATED_ACCEPT_ENCODING,
                },
            }
            if self._custom_transport is not None:
                kwargs["transport"] = self._custom_transport
            elif self.block_private_ips and not self._via_env_proxy:
                pinned_transport = httpx.AsyncHTTPTransport(
                    http1=True,
                    http2=True,
                    limits=self.limits,
                )
                pool = getattr(pinned_transport, "_pool", None)
                if isinstance(pool, httpcore.AsyncConnectionPool):
                    pool._network_backend = SSRFPinnedNetworkBackend(
                        inner=pool._network_backend,
                        allowed_hosts=self.allowed_hosts,
                        resolver=self._dns_resolver,
                    )
                kwargs["transport"] = pinned_transport
            else:
                kwargs["http2"] = True

            self._client = httpx.AsyncClient(**kwargs)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _async_validate_target(self, url: str) -> urllib.parse.SplitResult:
        """
        Validates URL scheme/port/allowlist immediately, and resolves/pins validated public IPs
        via `_ValidatedDnsResolver` (shared with `SSRFPinnedNetworkBackend`).
        """
        parsed = validate_url_target(
            url,
            allowed_hosts=self.allowed_hosts,
            block_private_ips=False,
        )
        if not self.block_private_ips:
            return parsed

        hostname = (parsed.hostname or "").lower().rstrip(".")
        await self._dns_resolver.resolve_public_ips(hostname, parsed.port or 443)
        return parsed

    async def _stream_bounded_bytes(
        self,
        resp: httpx.Response,
        url: str,
        max_bytes: int,
        check_content_type: bool = True,
        allow_xml: bool = False,
    ) -> bytes:
        ctype_header = resp.headers.get("Content-Type") or ""
        base_ctype = ctype_header.split(";", 1)[0].strip().lower()
        allowed_mimes = (ALLOWED_CONTENT_TYPES | XML_CONTENT_TYPES) if allow_xml else ALLOWED_CONTENT_TYPES
        if check_content_type and base_ctype and base_ctype not in allowed_mimes:
            raise UnsupportedContentTypeError(
                f"Disallowed Content-Type '{base_ctype}' from {redact_sensitive_text(url)}"
            )

        cl_header = resp.headers.get("Content-Length")
        if cl_header:
            try:
                declared_len = int(cl_header.strip())
            except ValueError:
                declared_len = -1
            if declared_len > max_bytes:
                raise ResponseTooLargeError(
                    f"Declared Content-Length ({declared_len} bytes) exceeds cap ({max_bytes} bytes) "
                    f"for {redact_sensitive_text(url)}"
                )

        buf = bytearray()
        async for chunk in resp.aiter_bytes(chunk_size=STREAM_CHUNK_SIZE):
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ResponseTooLargeError(
                    f"Streamed response exceeded cap ({max_bytes} bytes) for {redact_sensitive_text(url)}"
                )
        return bytes(buf)

    async def _fetch_robots_parser(self, origin: str) -> urllib.robotparser.RobotFileParser | None:
        client = await self._ensure_client()
        current_url = f"{origin}/robots.txt"
        robots_timeout = httpx.Timeout(
            connect=self.connect_timeout,
            read=min(15.0, self.read_timeout),
            write=self.write_timeout,
            pool=self.pool_timeout,
        )

        for hop in range(min(3, self.max_redirects) + 1):
            parsed = await self._async_validate_target(current_url)
            host = (parsed.hostname or "").lower().rstrip(".")
            await self._host_controller.wait_for_slot(host)
            try:
                async with self._global_sem, self._host_controller.semaphore_for(host):
                    async with client.stream("GET", current_url, timeout=robots_timeout) as resp:
                        _verify_httpx_peer_ip(resp, self.block_private_ips, via_proxy=self._via_env_proxy)
                        if resp.status_code in REDIRECT_STATUS_CODES:
                            loc = resp.headers.get("Location")
                            if not loc or hop >= min(3, self.max_redirects):
                                return None
                            current_url = urllib.parse.urljoin(current_url, loc).split("#", 1)[0]
                            continue
                        if resp.status_code == 200:
                            raw = await self._stream_bounded_bytes(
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
            except (httpx.HTTPError, ResponseTooLargeError, UnsupportedContentTypeError, HostCircuitOpenError):
                return None
        return None

    async def is_allowed_by_robots(self, url: str) -> bool:
        """Checks `robots.txt` per origin with async double-checked locking (zero stampede)."""
        parsed = await self._async_validate_target(url)
        if not self.respect_robots:
            return True

        host = (parsed.hostname or "").lower().rstrip(".")
        origin = f"https://{host}"

        if origin in self._robots_cache:
            cached = self._robots_cache[origin]
            return True if cached is None else cached.can_fetch(self.user_agent, url)

        origin_lock = self._robots_locks.setdefault(origin, asyncio.Lock())
        async with origin_lock:
            if origin in self._robots_cache:
                cached = self._robots_cache[origin]
                return True if cached is None else cached.can_fetch(self.user_agent, url)
            rp = await self._fetch_robots_parser(origin)
            self._robots_cache[origin] = rp
            return True if rp is None else rp.can_fetch(self.user_agent, url)

    async def get_document(
        self,
        url: str,
        etag: str = "",
        last_modified: str = "",
        max_bytes: int | None = None,
        allow_xml: bool = False,
    ) -> HttpFetchResult:
        """
        Fetches a document over async HTTP/2 with hop-by-hop SSRF + `robots.txt` verification,
        conditional `304 Not Modified`, adaptive congestion control, RFC 9110 `Retry-After`,
        and fast-fail on permanent `4xx` errors.
        """
        client = await self._ensure_client()
        effective_max_bytes = self.max_response_bytes if max_bytes is None else max_bytes
        current_url = url.split("#", 1)[0]

        # Strict CRLF / control-char validation before placing cached values into HTTP headers
        cond_etag = validate_safe_header_token(etag, "If-None-Match")
        cond_lm = validate_safe_header_token(last_modified, "If-Modified-Since")

        for hop in range(self.max_redirects + 1):
            parsed = await self._async_validate_target(current_url)
            if not await self.is_allowed_by_robots(current_url):
                raise PermissionError(f"Blocked by robots.txt policy: {redact_sensitive_text(current_url)}")

            host = (parsed.hostname or "").lower().rstrip(".")
            self._host_controller.assert_circuit_closed(host)

            req_headers: dict[str, str] = {}
            if cond_etag:
                req_headers["If-None-Match"] = cond_etag
            if cond_lm:
                req_headers["If-Modified-Since"] = cond_lm

            redirect_next: str | None = None
            last_exc: Exception | None = None

            for attempt in range(self.max_retries + 1):
                self._host_controller.assert_circuit_closed(host)
                await self._host_controller.wait_for_slot(host)
                req_start = time.monotonic()

                try:
                    async with self._global_sem, self._host_controller.semaphore_for(host):
                        async with client.stream("GET", current_url, headers=req_headers) as resp:
                            _verify_httpx_peer_ip(
                                resp,
                                self.block_private_ips,
                                via_proxy=self._via_env_proxy,
                            )
                            rtt_sec = max(0.0, time.monotonic() - req_start)
                            elapsed_ms = rtt_sec * 1000.0
                            http_ver = resp.http_version or "HTTP/1.1"
                            self.protocol_counts[http_ver] += 1
                            self.latencies_ms.append(elapsed_ms)

                            if resp.status_code in REDIRECT_STATUS_CODES:
                                location = resp.headers.get("Location")
                                if not location:
                                    raise SyncError(
                                        f"Redirect HTTP {resp.status_code} missing Location header on "
                                        f"{redact_sensitive_text(current_url)}"
                                    )
                                if hop >= self.max_redirects:
                                    raise SecurityViolationError(
                                        f"Exceeded max redirects ({self.max_redirects}) starting from "
                                        f"{redact_sensitive_text(url)}"
                                    )
                                resolved_next = urllib.parse.urljoin(current_url, location).split("#", 1)[0]
                                next_host = (
                                    (urllib.parse.urlsplit(resolved_next).hostname or "").lower().rstrip(".")
                                )
                                if next_host != host:
                                    cond_etag = ""
                                    cond_lm = ""
                                redirect_next = resolved_next
                                await self._host_controller.record_success(host, rtt_sec)
                                break

                            if resp.status_code == 304:
                                await self._host_controller.record_success(host, rtt_sec)
                                resp_etag = validate_safe_header_token(
                                    resp.headers.get("ETag") or cond_etag, "ETag"
                                )
                                resp_lm = validate_safe_header_token(
                                    resp.headers.get("Last-Modified") or cond_lm, "Last-Modified"
                                )
                                return HttpFetchResult(
                                    status_code=304,
                                    final_url=current_url,
                                    text="",
                                    etag=resp_etag,
                                    last_modified=resp_lm,
                                    content_type=resp.headers.get("Content-Type") or "",
                                    http_version=http_ver,
                                    elapsed_ms=elapsed_ms,
                                )

                            if resp.status_code in RETRYABLE_STATUS_CODES:
                                retry_after_sec = parse_retry_after_seconds(resp.headers.get("Retry-After"))
                                if resp.status_code in (429, 503):
                                    await self._host_controller.record_congestion(host, retry_after_sec)
                                await self._host_controller.record_failure(
                                    host, counts_toward_circuit=(resp.status_code >= 500)
                                )
                                self._host_controller.assert_circuit_closed(host)
                                if attempt < self.max_retries:
                                    delay = (
                                        retry_after_sec
                                        if retry_after_sec is not None
                                        else (self.backoff_base**attempt) + random.uniform(0.1, 0.5)
                                    )
                                    logger.warning(
                                        "Transient HTTP %d for %s (attempt %d/%d), backing off %.2fs",
                                        resp.status_code,
                                        redact_sensitive_text(current_url),
                                        attempt + 1,
                                        self.max_retries + 1,
                                        delay,
                                    )
                                    await asyncio.sleep(delay)
                                    continue

                            # Fast-fail on non-retryable status codes (400, 401, 403, 404, 410, 500, etc.)
                            if resp.status_code != 200:
                                if resp.status_code >= 500 and resp.status_code not in RETRYABLE_STATUS_CODES:
                                    await self._host_controller.record_failure(host, counts_toward_circuit=True)
                                    self._host_controller.assert_circuit_closed(host)
                                return HttpFetchResult(
                                    status_code=resp.status_code,
                                    final_url=current_url,
                                    text="",
                                    content_type=resp.headers.get("Content-Type") or "",
                                    http_version=http_ver,
                                    elapsed_ms=elapsed_ms,
                                )

                            raw_bytes = await self._stream_bounded_bytes(
                                resp,
                                url=current_url,
                                max_bytes=effective_max_bytes,
                                check_content_type=True,
                                allow_xml=allow_xml,
                            )
                            ctype_hdr = resp.headers.get("Content-Type") or ""
                            decoded_text = decode_http_bytes(raw_bytes, ctype_hdr)
                            await self._host_controller.record_success(host, rtt_sec)

                            resp_etag = validate_safe_header_token(resp.headers.get("ETag") or "", "ETag")
                            resp_lm = validate_safe_header_token(
                                resp.headers.get("Last-Modified") or "", "Last-Modified"
                            )
                            return HttpFetchResult(
                                status_code=200,
                                final_url=current_url,
                                text=decoded_text,
                                etag=resp_etag,
                                last_modified=resp_lm,
                                content_type=ctype_hdr,
                                http_version=http_ver,
                                elapsed_ms=elapsed_ms,
                            )

                except (
                    SecurityViolationError,
                    ResponseTooLargeError,
                    UnsupportedContentTypeError,
                    PermissionError,
                    HostCircuitOpenError,
                ):
                    raise
                except httpx.HTTPError as exc:
                    last_exc = exc
                    await self._host_controller.record_failure(host, counts_toward_circuit=True)
                    # Fail immediately if per-host circuit breaker just tripped (avoid futile backoff sleeps)
                    self._host_controller.assert_circuit_closed(host)
                    if attempt < self.max_retries:
                        delay = (self.backoff_base**attempt) + random.uniform(0.1, 0.5)
                        logger.warning(
                            "Transport error (%s) on %s (attempt %d/%d), backing off %.2fs",
                            classify_exception(exc),
                            redact_sensitive_text(current_url),
                            attempt + 1,
                            self.max_retries + 1,
                            delay,
                        )
                        await asyncio.sleep(delay)
                        continue
                    raise

            if redirect_next is not None:
                current_url = redirect_next
                continue

            if last_exc is not None:
                raise last_exc

        raise SecurityViolationError(
            f"Exceeded max redirects ({self.max_redirects}) for {redact_sensitive_text(url)}"
        )


class PoliteHttpClient:
    """
    Thread-safe synchronous facade backed by `AsyncPoliteHttpClient`, preserving backwards
    compatibility for synchronous callers while sharing identical security & protocol semantics.
    """

    def __init__(
        self,
        user_agent: str,
        request_interval: float = 0.05,
        connect_timeout: float = 10.0,
        read_timeout: float = 25.0,
        write_timeout: float = 10.0,
        pool_timeout: float = 15.0,
        max_retries: int = 4,
        backoff_base: float = 1.5,
        respect_robots: bool = True,
        allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS,
        max_redirects: int = 5,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        block_private_ips: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._kwargs: dict[str, Any] = {
            "user_agent": user_agent,
            "request_interval": request_interval,
            "connect_timeout": connect_timeout,
            "read_timeout": read_timeout,
            "write_timeout": write_timeout,
            "pool_timeout": pool_timeout,
            "max_retries": max_retries,
            "backoff_base": backoff_base,
            "respect_robots": respect_robots,
            "allowed_hosts": allowed_hosts,
            "max_redirects": max_redirects,
            "max_response_bytes": max_response_bytes,
            "block_private_ips": block_private_ips,
            "transport": transport,
        }
        self._loop = asyncio.new_event_loop()
        self._thread_lock = threading.Lock()
        self._async_client = self._loop.run_until_complete(self._init_async())

    async def _init_async(self) -> AsyncPoliteHttpClient:
        c = AsyncPoliteHttpClient(**self._kwargs)
        await c._ensure_client()
        return c

    def _run_sync_coro(self, coro: Any) -> Any:
        try:
            asyncio.get_running_loop()
            in_running_loop = True
        except RuntimeError:
            in_running_loop = False

        if in_running_loop:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(self._run_locked, coro).result()
        return self._run_locked(coro)

    def _run_locked(self, coro: Any) -> Any:
        with self._thread_lock:
            return self._loop.run_until_complete(coro)

    def is_allowed_by_robots(self, url: str) -> bool:
        return bool(self._run_sync_coro(self._async_client.is_allowed_by_robots(url)))

    def get_document(
        self,
        url: str,
        etag: str = "",
        last_modified: str = "",
        max_bytes: int | None = None,
        allow_xml: bool = False,
    ) -> HttpFetchResult:
        res: HttpFetchResult = self._run_sync_coro(
            self._async_client.get_document(
                url=url,
                etag=etag,
                last_modified=last_modified,
                max_bytes=max_bytes,
                allow_xml=allow_xml,
            )
        )
        return res

    def get_text(self, url: str) -> tuple[int, str, str]:
        res = self.get_document(url)
        return res.status_code, res.final_url, res.text

    def close(self) -> None:
        with self._thread_lock:
            if not self._loop.is_closed():
                self._loop.run_until_complete(self._async_client.aclose())
                self._loop.close()

    def __del__(self) -> None:  # pragma: no cover
        try:
            self.close()
        except Exception:
            pass
