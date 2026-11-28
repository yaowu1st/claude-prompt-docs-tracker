#!/usr/bin/env python3
"""
Synchronize Anthropic (Claude) official Prompt Engineering, Adaptive/Extended Thinking,
Context Engineering, and Agent/Tool-Use documentation into local Markdown files.

Zero-Trust AppSec, Async HTTP/2 & Observability Architecture (v3.0):
1. Dual-Index Discovery & HTTP Conditional Caching (`llms.txt` + `sitemap.xml` + `ETag`/`Last-Modified` -> `304`):
   - Concurrent `asyncio.gather` discovery across `llms.txt` and `sitemap.xml` (with XXE entity guard).
   - Persists validated `ETag` & `Last-Modified` tokens in `manifest.json`; sends `If-None-Match` /
     `If-Modified-Since` and skips body transfer on `304 Not Modified`.
2. Modern Async HTTP/2 Transport (`AsyncPoliteHttpClient`):
   - `httpx.AsyncClient(http2=True)` with connection pooling, `Accept-Encoding: zstd, br, gzip, deflate`,
     and 4-tier granular timeouts (`connect`, `read`, `write`, `pool`).
   - Hop-by-hop HTTPS/443/allowlist/async-DNS-cached SSRF + post-connect peer-IP + per-hop `robots.txt`.
3. Adaptive Scheduling, Tiered Retries & Multi-Level Circuit Breakers:
   - Global & per-domain `asyncio.Semaphore` backpressure, EWMA RTT & `429`/`503` dynamic slowdown,
     RFC 9110 integer & HTTP-date `Retry-After`, fast-fail on permanent `400`/`404` errors, per-host
     consecutive-failure circuit breaker, and global min-doc / max-error-ratio deletion breaker.
4. Strict URL Canonicalization, Slug Collision Guard & Content-Level SHA-256 Deduplication.
5. Pre-Compiled Regexes & Strict Pydantic v2 Schema Contracts (`scripts/schemas.py`).
6. Anti-Soft-200 Detector (`validate_document_quality`):
   - Rejects Next.js `id="__next_error__"`, SPA fallback shells, WAF/login gates, HTML returned on `.md`
     endpoints, missing Markdown headings, and truncated fragments — preserving last-known-good local docs.
7. Bounded Streaming Memory (`aiter_bytes`), Crash-Safe Atomic Disk Writes & `SIGINT`/`SIGTERM` Graceful Shutdown.
8. Automatic Log/Summary Secret Redaction & P50/P95 Latency Observability in `$GITHUB_STEP_SUMMARY`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import signal
import sys
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

# Ensure sibling modules under `scripts/` resolve whether invoked via CLI or imported as a package
_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import httpx
import yaml
from bs4 import BeautifulSoup, NavigableString, Tag

from http_client import (
    ALLOWED_CONTENT_TYPES,
    NEGOTIATED_ACCEPT_ENCODING,
    ROBOTS_MAX_BYTES,
    STREAM_CHUNK_SIZE,
    AdaptiveHostController,
    AsyncPoliteHttpClient,
    HttpFetchResult,
    PoliteHttpClient,
    RedactingLogFilter,
    canonicalize_url,
    classify_exception,
    decode_http_bytes,
    install_log_redaction,
    is_globally_routable_ip,
    parse_retry_after_seconds,
    redact_sensitive_text,
    validate_url_target,
)
from schemas import (
    CATEGORY_LABELS,
    DEFAULT_ALLOWED_HOSTS,
    DEFAULT_MAX_RESPONSE_BYTES,
    SAFE_FILENAME_RE,
    CircuitBreakerError,
    DiscoveryRuleSchema,
    GracefulShutdownError,
    HostCircuitOpenError,
    ManifestDocumentEntry,
    ManifestFileSchema,
    ResponseTooLargeError,
    SchemaValidationError,
    SecurityViolationError,
    SeedConfigSchema,
    Soft200Error,
    SyncError,
    UnsupportedContentTypeError,
    load_validated_seed_config,
    validate_manifest_dict,
    validate_safe_header_token,
)

REPO_ROOT: Path = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH: Path = REPO_ROOT / "config" / "seed_sources.json"
DEFAULT_MANIFEST_PATH: Path = REPO_ROOT / "manifest.json"
DEFAULT_CHANGELOG_PATH: Path = REPO_ROOT / "CHANGELOG.md"
DEFAULT_README_PATH: Path = REPO_ROOT / "README.md"
DOCS_DIR: Path = REPO_ROOT / "docs"

PROTECTED_CROSS_MODEL_SUFFIXES: tuple[str, ...] = (
    "/about-claude/models/migration-guide",
    "/about-claude/model-deprecations",
    "/models/overview",
    "/release-notes/system-prompts/overview",
    "/build-with-claude/extended-thinking",
    "/build-with-claude/prompt-engineering/overview",
    "/build-with-claude/prompt-engineering/claude-prompting-best-practices",
)

SITEMAP_MAX_BYTES: int = 4 * 1024 * 1024  # 4 MiB

EXIT_SUCCESS: int = 0
EXIT_FATAL_ERROR: int = 1
EXIT_CIRCUIT_BREAKER: int = 2
EXIT_SECURITY_ERROR: int = 3
EXIT_SCHEMA_ERROR: int = 4
EXIT_INTERRUPTED: int = 130

# ==============================================================================
# Pre-Compiled Hot-Path Regular Expressions (Zero Per-Iteration Compilation)
# ==============================================================================

SNAPSHOT_DATE_SUFFIX_RE: re.Pattern[str] = re.compile(r"-20\d{6}$")
ERA3_MODEL_RE: re.Pattern[str] = re.compile(r"^claude-(\d+(?:-\d+)*)-(opus|sonnet|haiku|instant)$")
ERA4_MODEL_RE: re.Pattern[str] = re.compile(
    r"^claude-(opus|sonnet|haiku|fable|mythos|instant)-(\d+(?:-\d+)*|preview)$"
)
MODEL_ID_EXTRACT_RE: re.Pattern[str] = re.compile(r"(claude-[a-z0-9.-]+)")
TABLE_SEP_LINE_RE: re.Pattern[str] = re.compile(r"^[\s|:-]+$")
TABLE_PIPE_SPLIT_RE: re.Pattern[str] = re.compile(r"(?<!\\)\|")
PROSE_ALIAS_NOTE_RE: re.Pattern[str] = re.compile(
    r"retirement\s+includes\s+`(claude-[a-z0-9.-]+)`",
    re.IGNORECASE,
)
OVERVIEW_ACTIVE_MODEL_RE: re.Pattern[str] = re.compile(
    r"`(claude-(?:fable|mythos|opus|sonnet|haiku)-[0-9-]+)`"
)
OVERVIEW_RETIRED_ROW_RE: re.Pattern[str] = re.compile(
    r"^\|\s*Claude\s+(Opus|Sonnet|Haiku|Fable|Mythos|Instant)\s+([0-9.]+)\s*\(\[retired",
    re.IGNORECASE | re.MULTILINE,
)

LLMS_TXT_LINK_RE: re.Pattern[str] = re.compile(
    r"-\s*\[([^\]]+)\]\((https://platform\.claude\.com/docs/en/[^\)\s]+?\.md)\)(?:\s*-\s*(.+))?"
)
XML_FORBIDDEN_ENTITY_RE: re.Pattern[str] = re.compile(r"<!(?:ENTITY|DOCTYPE)\b", re.IGNORECASE)

WHITESPACE_COLLAPSE_RE: re.Pattern[str] = re.compile(r"\s+")
INLINE_SPACE_RE: re.Pattern[str] = re.compile(r"[ \t]+")
EXCESS_NEWLINES_RE: re.Pattern[str] = re.compile(r"\n{3,}")
SLUG_FALLBACK_RE: re.Pattern[str] = re.compile(r"[^a-zA-Z0-9_-]+")
GITHUB_REPO_SEG_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_.-]+$")

README_STATS_BLOCK_RE: re.Pattern[str] = re.compile(
    r"<!-- SYNC_STATS_START -->.*?<!-- SYNC_STATS_END -->",
    re.DOTALL,
)
README_INDEX_BLOCK_RE: re.Pattern[str] = re.compile(
    r"<!-- SYNC_INDEX_START -->.*?<!-- SYNC_INDEX_END -->",
    re.DOTALL,
)

# Anti-Soft-200 & Structural Quality Patterns
HTML_PREFIX_RE: re.Pattern[str] = re.compile(r"^\s*(?:<!doctype\s+html\b|<html\b)", re.IGNORECASE)
MARKDOWN_HEADING_RE: re.Pattern[str] = re.compile(
    r"^(?:#{1,6}\s+\S+|\S[^\n]*\n[=-]{3,}\s*$|<h[1-6]\b)",
    re.MULTILINE | re.IGNORECASE,
)
SOFT_200_RAW_HTML_RE: re.Pattern[str] = re.compile(
    r'(?:id=["\']__next_error__["\']|'
    r"cf-browser-verification|"
    r"/cdn-cgi/challenge-platform/|"
    r"<title>\s*(?:Just a moment\.\.\.|Attention Required!\s*\|\s*Cloudflare|"
    r"404\s*[:|-]?\s*(?:Page\s+)?Not\s+Found|Page\s+not\s+found|Access\s+Denied|"
    r"Sign\s+in\s*(?:\||to)\s*Claude|Log\s+in\s*(?:\||to)\s*Claude)\s*</title>)",
    re.IGNORECASE,
)
SOFT_200_TEXT_STUB_RE: re.Pattern[str] = re.compile(
    r"^\s*(?:404\s*:?\s*not\s+found|page\s+not\s+found|access\s+denied|forbidden|"
    r"internal\s+server\s+error|service\s+unavailable|enable\s+javascript\s+and\s+cookies\s+to\s+continue)\s*\.?\s*$",
    re.IGNORECASE,
)
GENERIC_SPA_SHELL_TITLES: frozenset[str] = frozenset(
    {
        "documentation | claude platform",
        "claude developer platform",
        "claude docs",
        "anthropic",
        "claude",
        "sign in",
        "log in",
        "404",
        "not found",
        "page not found",
    }
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("sync_docs")
install_log_redaction(logger)


@dataclass(frozen=True)
class TargetDoc:
    url: str
    category: str
    sync_mode: str
    seed_title: str = ""
    discovered_from: str = "seed"
    rel_path_override: str = ""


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
    body_sha256: str = ""
    etag: str = ""
    last_modified: str = ""
    not_modified: bool = False


# ==============================================================================
# Graceful Shutdown Coordinator (`SIGINT` / `SIGTERM`)
# ==============================================================================


class GracefulShutdownScope:
    """
    Traps `SIGINT` and `SIGTERM` cleanly so in-flight async requests are cancelled and
    the engine aborts BEFORE writing partial/inconsistent state to `docs/` or `manifest.json`.
    """

    def __init__(self) -> None:
        self.event = asyncio.Event()
        self.signal_name: str = ""
        self._installed: dict[int, Any] = {}

    def __enter__(self) -> GracefulShutdownScope:
        if threading.current_thread() is not threading.main_thread():
            return self
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                prev = signal.getsignal(sig)

                def _handler(signum: int, _frame: Any, _name: str = sig_name) -> None:
                    self.signal_name = _name
                    if loop is not None and not loop.is_closed():
                        loop.call_soon_threadsafe(self.event.set)
                    else:
                        self.event.set()

                signal.signal(sig, _handler)
                self._installed[sig] = prev
            except (OSError, ValueError):
                continue
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        for sig, prev in self._installed.items():
            with contextlib.suppress(OSError, ValueError):
                signal.signal(sig, prev)
        self._installed.clear()

    def check_or_raise(self) -> None:
        if self.event.is_set():
            raise GracefulShutdownError(
                f"Graceful shutdown triggered by {self.signal_name or 'signal'}; "
                "aborted cleanly before modifying repository state."
            )


# ==============================================================================
# Filesystem Path Containment, Symlink Guard & Crash-Safe Atomic Writes
# ==============================================================================


def _assert_no_symlinks_in_chain(target_path: Path, stop_root: Path) -> None:
    """Ensures neither `stop_root` nor any path component down to `target_path` is a symlink."""
    if stop_root.is_symlink():
        raise SecurityViolationError(f"Root directory itself is a symlink: {stop_root}")

    stop_resolved = stop_root.resolve()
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


# ==============================================================================
# Model Lifecycle Parsing & Pre-Compiled Slug Boundary Matcher
# ==============================================================================


def normalize_model_id_to_slugs(raw_model_id: str) -> set[str]:
    """
    Normalizes an API model ID (e.g., `claude-3-7-sonnet-20250219`, `claude-opus-4-5-20251101`,
    `claude-instant-1.2`, `claude-2.1`) into canonical URL slug variants across all Claude eras.
    """
    m = raw_model_id.strip().strip("`").lower()
    if not m.startswith("claude-"):
        return set()

    m = SNAPSHOT_DATE_SUFFIX_RE.sub("", m)
    m_hyphen = m.replace(".", "-")
    slugs: set[str] = {m_hyphen}

    if m_hyphen == "claude-2-0":
        slugs.add("claude-2")

    m_era3 = ERA3_MODEL_RE.match(m_hyphen)
    if m_era3:
        ver, fam = m_era3.group(1), m_era3.group(2)
        slugs.add(f"claude-{fam}-{ver}")
        slugs.add(f"{fam}-{ver}")

    m_era4 = ERA4_MODEL_RE.match(m_hyphen)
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

    while i + 1 < n:
        line = lines[i].strip()
        next_line = lines[i + 1].strip()
        if (
            line.startswith("|")
            and next_line.startswith("|")
            and "-" in next_line
            and TABLE_SEP_LINE_RE.match(next_line)
        ):
            headers = [c.strip().lower() for c in TABLE_PIPE_SPLIT_RE.split(line.strip("|"))]
            rows: list[list[str]] = []
            i += 2
            while i < n and lines[i].strip().startswith("|"):
                row_line = lines[i].strip()
                if not TABLE_SEP_LINE_RE.match(row_line):
                    cells = [c.strip() for c in TABLE_PIPE_SPLIT_RE.split(row_line.strip("|"))]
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
        m_match = MODEL_ID_EXTRACT_RE.search(raw_id.lower())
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
                    m_id = MODEL_ID_EXTRACT_RE.search(dep_cell.lower())
                    if m_id:
                        known = state_by_model_id.get(m_id.group(1).rstrip("."), "Retired")
                        record_model(dep_cell, known, "model-deprecations#history")
                if repl_col is not None and repl_col < len(row):
                    record_model(row[repl_col], "Active", "model-deprecations#replacement")

    for m_alias in PROSE_ALIAS_NOTE_RE.finditer(deprecations_md):
        alias_id = m_alias.group(1).lower()
        matched_status = "Retired"
        for existing_id, st in state_by_model_id.items():
            if existing_id.startswith(alias_id + "-") and st in ("Deprecated", "Retired"):
                matched_status = st
                break
        record_model(alias_id, matched_status, "model-deprecations#alias")

    for m_api_row in OVERVIEW_ACTIVE_MODEL_RE.finditer(models_overview_md):
        cand = m_api_row.group(1).lower()
        if cand not in state_by_model_id:
            cand_slugs = normalize_model_id_to_slugs(cand)
            if not (cand_slugs & set(inactive_slugs.keys())):
                active_slugs.update(cand_slugs)

    for match in OVERVIEW_RETIRED_ROW_RE.finditer(models_overview_md):
        fam = match.group(1).lower()
        ver = match.group(2).replace(".", "-")
        record_model(f"claude-{fam}-{ver}", "Retired", "models-overview")

    for s in list(inactive_slugs.keys()):
        if s in active_slugs:
            inactive_slugs.pop(s, None)

    return active_slugs, inactive_slugs, raw_records


class CompiledLifecycleMatcher:
    """Pre-compiles boundary regexes once per sync run to eliminate O(N*M) regex recompilation."""

    def __init__(self, active_slugs: set[str], inactive_slugs: dict[str, str]) -> None:
        self._active_patterns: list[re.Pattern[str]] = [
            re.compile(rf"(?<![a-z0-9])({re.escape(slug)})(?=$|/|-(?!\d))")
            for slug in sorted(active_slugs, key=len, reverse=True)
        ]
        self._inactive_patterns: list[tuple[str, str, re.Pattern[str]]] = [
            (
                slug,
                inactive_slugs[slug],
                re.compile(rf"(?<![a-z0-9])({re.escape(slug)})(?=$|/|-(?!\d))"),
            )
            for slug in sorted(inactive_slugs.keys(), key=len, reverse=True)
        ]

    def match(self, url_or_path: str) -> tuple[str, str] | None:
        path = urllib.parse.urlsplit(url_or_path).path.lower().rstrip("/")
        if path.endswith(".md"):
            path = path[:-3]

        if any(path.endswith(sfx) for sfx in PROTECTED_CROSS_MODEL_SUFFIXES):
            return None

        is_model_scoped = any(
            marker in path
            for marker in (
                "/prompting-claude-",
                "/system-prompts/claude-",
                "/models/",
                "-prompting",
                "-migration",
            )
        )
        if not is_model_scoped:
            return None

        for active_rx in self._active_patterns:
            if active_rx.search(path):
                return None

        for slug, status, inactive_rx in self._inactive_patterns:
            if inactive_rx.search(path):
                return slug, status

        return None


def match_inactive_model_target(
    url: str,
    active_slugs: set[str],
    inactive_slugs: dict[str, str],
) -> tuple[str, str] | None:
    """
    Returns `(matched_slug, status)` ONLY if `url` is a model-exclusive page targeting a
    Retired/Deprecated model and NO Active model.
    """
    return CompiledLifecycleMatcher(active_slugs, inactive_slugs).match(url)


# ==============================================================================
# Dual-Source Discovery (`llms.txt` + `sitemap.xml`)
# ==============================================================================


def _compile_discovery_rules(
    discovery_rules: list[dict[str, str]] | list[DiscoveryRuleSchema],
) -> list[tuple[str, re.Pattern[str]]]:
    compiled: list[tuple[str, re.Pattern[str]]] = []
    for r in discovery_rules:
        if isinstance(r, DiscoveryRuleSchema):
            compiled.append((r.category, re.compile(r.pattern)))
        else:
            compiled.append((r["category"], re.compile(r["pattern"])))
    return compiled


def discover_targets_from_llms_txt(
    llms_txt: str,
    discovery_rules: list[dict[str, str]] | list[DiscoveryRuleSchema],
) -> list[TargetDoc]:
    """Extracts English `.md` doc links from `llms.txt` matching configured prompt/context/tool rules."""
    compiled_rules = _compile_discovery_rules(discovery_rules)
    discovered: list[TargetDoc] = []
    seen_urls: set[str] = set()

    for line in llms_txt.splitlines():
        m = LLMS_TXT_LINK_RE.search(line)
        if not m:
            continue
        link_title, md_url, suffix_title = m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()
        canonical_url = canonicalize_url(md_url, strip_md_suffix=True)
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


def discover_targets_from_sitemap_xml(
    sitemap_xml: str,
    discovery_rules: list[dict[str, str]] | list[DiscoveryRuleSchema],
) -> list[TargetDoc]:
    """
    Safely parses `<loc>` entries from `sitemap.xml` (blocking DTD/ENTITY XXE declarations)
    and discovers English documentation pages matching `discovery_rules`.
    """
    if not sitemap_xml.strip():
        return []
    if XML_FORBIDDEN_ENTITY_RE.search(sitemap_xml):
        raise SecurityViolationError("XML DOCTYPE/ENTITY declaration rejected in sitemap.xml (XXE guard)")

    compiled_rules = _compile_discovery_rules(discovery_rules)
    discovered: list[TargetDoc] = []
    seen_urls: set[str] = set()

    try:
        root = ET.fromstring(sitemap_xml)
    except ET.ParseError as exc:
        logger.warning("Malformed sitemap.xml ignored (%s)", exc)
        return []

    for elem in root.iter():
        if elem.tag.endswith("loc") and elem.text:
            raw_loc = elem.text.strip()
            if "/docs/en/" not in raw_loc:
                continue
            try:
                canonical_url = canonicalize_url(raw_loc, strip_md_suffix=True)
            except SecurityViolationError:
                continue
            if canonical_url in seen_urls:
                continue
            for category, regex in compiled_rules:
                if regex.search(canonical_url):
                    discovered.append(
                        TargetDoc(
                            url=canonical_url,
                            category=category,
                            sync_mode="platform_md",
                            seed_title="",
                            discovered_from="sitemap.xml",
                        )
                    )
                    seen_urls.add(canonical_url)
                    break

    return discovered


# ==============================================================================
# Anti-Soft-200 Detector, Markdown Parsing & SHA-256 Integrity
# ==============================================================================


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


def validate_document_quality(
    *,
    raw_text: str,
    content_type: str,
    sync_mode: str,
    title: str,
    extracted_body: str,
    final_markdown: str,
    fetch_url: str,
    min_body_chars: int = 120,
    has_article_h1: bool = True,
) -> None:
    """
    Detects "Soft-200" silent corruption payloads (HTTP 200 OK containing SPA fallback shells,
    Next.js `id="__next_error__"`, Cloudflare/WAF challenges, login redirects, HTML served on
    `.md` endpoints, missing Markdown headings, or truncated stubs).
    """
    safe_url = redact_sensitive_text(fetch_url)
    base_ctype = (content_type or "").split(";", 1)[0].strip().lower()

    # 1. Markdown endpoints (`platform_md`, `github_readme`) must NEVER return HTML shells
    if sync_mode in ("platform_md", "github_readme"):
        if base_ctype in ("text/html", "application/xhtml+xml") or HTML_PREFIX_RE.match(raw_text):
            raise Soft200Error(
                f"Soft-200 rejected on {safe_url}: expected Markdown but received HTML shell "
                f"(Content-Type='{base_ctype or 'unknown'}')"
            )

    # 2. Check raw HTML / text for known Next.js 404 (`__next_error__`), WAF, challenge, or login gates
    if SOFT_200_RAW_HTML_RE.search(raw_text[:16_384]):
        raise Soft200Error(
            f"Soft-200 error/WAF/login shell signature detected in HTTP 200 payload from {safe_url}"
        )

    # 3. Check plain-text error stubs (e.g., "404: Not Found", "Access Denied")
    stripped_body = extracted_body.strip()
    if SOFT_200_TEXT_STUB_RE.match(stripped_body):
        raise Soft200Error(f"Soft-200 error stub text rejected on {safe_url}: {stripped_body[:80]!r}")

    # 4. Generic SPA fallback shell check on HTML pages (generic `<title>` + missing `<h1>` or tiny body)
    norm_title_lower = title.strip().lower()
    if sync_mode == "html_article":
        if norm_title_lower in GENERIC_SPA_SHELL_TITLES and (not has_article_h1 or len(stripped_body) < 400):
            raise Soft200Error(
                f"Soft-200 generic SPA shell rejected on {safe_url} (title={title!r}, len={len(stripped_body)})"
            )

    # 5. Substantive body length & Markdown heading structure enforcement
    non_ws_len = len(WHITESPACE_COLLAPSE_RE.sub(" ", stripped_body).strip())
    effective_min = max(20, int(min_body_chars))
    if non_ws_len < effective_min:
        raise Soft200Error(
            f"Soft-200 / truncated content rejected on {safe_url}: "
            f"substantive body length ({non_ws_len} chars) < minimum ({effective_min} chars)"
        )

    if not MARKDOWN_HEADING_RE.search(final_markdown):
        raise Soft200Error(
            f"Soft-200 rejected on {safe_url}: document lacks any valid Markdown heading structure"
        )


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
                heading_txt = WHITESPACE_COLLAPSE_RE.sub(
                    " ", "".join(render_inline(c) for c in child.children)
                ).strip()
                if heading_txt:
                    lines.append(f"\n{'#' * level} {heading_txt}\n")
            elif tag == "p":
                p_txt = INLINE_SPACE_RE.sub(
                    " ", "".join(render_inline(c) for c in child.children)
                ).strip()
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
                    li_txt = WHITESPACE_COLLAPSE_RE.sub(
                        " ", "".join(render_inline(c) for c in li.children)
                    ).strip()
                    if li_txt:
                        prefix = f"{idx}." if ordered else "-"
                        lines.append(f"{prefix} {li_txt}")
                        idx += 1
                lines.append("")
            elif tag == "blockquote":
                bq_txt = WHITESPACE_COLLAPSE_RE.sub(" ", child.get_text(" ", strip=True)).strip()
                if bq_txt:
                    lines.append(f"> {bq_txt}\n")
            elif tag == "table":
                rows: list[list[str]] = []
                for tr in child.find_all("tr"):
                    cells = [
                        WHITESPACE_COLLAPSE_RE.sub(
                            " ", "".join(render_inline(c) for c in cell.children)
                        )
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
    return EXCESS_NEWLINES_RE.sub("\n\n", cleaned).strip()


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
    if any(seg in (".", "..") or urllib.parse.unquote(seg) in (".", "..") for seg in raw_segments):
        raise SecurityViolationError(f"Path traversal segment in URL rejected: {redact_sensitive_text(url)}")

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
        slug = SLUG_FALLBACK_RE.sub("__", f"{host}_{clean_path}")

    slug = SLUG_FALLBACK_RE.sub("-", slug).strip("-_")
    if not slug:
        raise SecurityViolationError(f"URL produced empty sanitized slug: {redact_sensitive_text(url)}")

    if len(slug) > 180:
        short_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()[:10]
        slug = f"{slug[:168]}-{short_hash}"

    rel_path = f"docs/{category}/{slug}.md"
    resolve_safe_doc_path(rel_path, docs_root=docs_root, repo_root=repo_root)
    return rel_path


def assign_collision_free_rel_paths(
    targets: list[TargetDoc],
    docs_root: Path = DOCS_DIR,
    repo_root: Path = REPO_ROOT,
) -> list[TargetDoc]:
    """
    Detects when two distinct canonical URLs sanitize to the same `rel_path` slug (e.g., `a-b` vs `a.b`)
    and deterministically disambiguates the secondary slug with a short SHA-256 suffix instead of
    silently clobbering `fetched_docs[rel_path]`.
    """
    assigned_by_path: dict[str, str] = {}
    resolved_targets: list[TargetDoc] = []

    for t in targets:
        base_rp = url_to_rel_path(t.url, t.category, docs_root=docs_root, repo_root=repo_root)
        existing_url = assigned_by_path.get(base_rp)
        if existing_url is None or existing_url == t.url:
            assigned_by_path[base_rp] = t.url
            resolved_targets.append(
                TargetDoc(
                    url=t.url,
                    category=t.category,
                    sync_mode=t.sync_mode,
                    seed_title=t.seed_title,
                    discovered_from=t.discovered_from,
                    rel_path_override=base_rp,
                )
            )
            continue

        # Collision between two distinct URLs -> append deterministic 8-char hash suffix
        short_digest = hashlib.sha256(t.url.encode("utf-8")).hexdigest()[:8]
        stem = base_rp[:-3]
        disambiguated_rp = f"{stem[:180]}-{short_digest}.md"
        resolve_safe_doc_path(disambiguated_rp, docs_root=docs_root, repo_root=repo_root)
        logger.warning(
            "Slug collision detected between %s and %s on '%s'; disambiguated to '%s'",
            redact_sensitive_text(existing_url),
            redact_sensitive_text(t.url),
            base_rp,
            disambiguated_rp,
        )
        assigned_by_path[disambiguated_rp] = t.url
        resolved_targets.append(
            TargetDoc(
                url=t.url,
                category=t.category,
                sync_mode=t.sync_mode,
                seed_title=t.seed_title,
                discovered_from=t.discovered_from,
                rel_path_override=disambiguated_rp,
            )
        )

    return resolved_targets


async def async_fetch_single_target(
    client: AsyncPoliteHttpClient,
    target: TargetDoc,
    cached_meta: dict[str, Any] | None = None,
    docs_root: Path = DOCS_DIR,
    repo_root: Path = REPO_ROOT,
    min_body_chars: int = 120,
) -> FetchedDoc:
    """
    Asynchronously fetches a single target document (supporting HTTP 304 conditional reuse),
    enforces Anti-Soft-200 structural quality validation, and computes SHA-256 digests.
    """
    rel_path = target.rel_path_override or url_to_rel_path(
        target.url, target.category, docs_root=docs_root, repo_root=repo_root
    )
    resolve_safe_doc_path(rel_path, docs_root=docs_root, repo_root=repo_root)

    cond_etag = str(cached_meta.get("etag") or "") if cached_meta else ""
    cond_lm = str(cached_meta.get("last_modified") or "") if cached_meta else ""

    if target.sync_mode == "platform_md":
        fetch_url = target.url if target.url.endswith(".md") else f"{target.url}.md"
        res = await client.get_document(fetch_url, etag=cond_etag, last_modified=cond_lm)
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
            raise SyncError(f"HTTP {res.status_code} fetching {redact_sensitive_text(fetch_url)}")

        fm, body = parse_markdown_frontmatter(res.text)
        title = str(fm.get("title") or target.seed_title or Path(target.url).name).strip()
        desc = str(fm.get("description") or "").strip()
        if desc and not body.startswith(f"# {title}"):
            body_md = f"# {title}\n\n> {desc}\n\n{body}"
        elif not body.startswith("# "):
            body_md = f"# {title}\n\n{body}"
        else:
            body_md = body

        validate_document_quality(
            raw_text=res.text,
            content_type=res.content_type,
            sync_mode=target.sync_mode,
            title=title,
            extracted_body=body,
            final_markdown=body_md,
            fetch_url=fetch_url,
            min_body_chars=min_body_chars,
        )

    elif target.sync_mode == "github_readme":
        parts = [p for p in urllib.parse.urlsplit(target.url).path.strip("/").split("/") if p]
        if len(parts) < 2 or any(p in (".", "..") for p in parts[:2]):
            raise SecurityViolationError(f"Invalid GitHub repo URL: {redact_sensitive_text(target.url)}")
        owner, repo = parts[0], parts[1]
        if not GITHUB_REPO_SEG_RE.match(owner) or not GITHUB_REPO_SEG_RE.match(repo):
            raise SecurityViolationError(
                f"Unsafe GitHub owner/repo segment in {redact_sensitive_text(target.url)}"
            )
        fetch_url = f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD/README.md"
        res = await client.get_document(fetch_url, etag=cond_etag, last_modified=cond_lm)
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
            raise SyncError(f"HTTP {res.status_code} fetching {redact_sensitive_text(fetch_url)}")
        title = f"{owner}/{repo}"
        body_md = res.text.replace("\r\n", "\n").strip()

        validate_document_quality(
            raw_text=res.text,
            content_type=res.content_type,
            sync_mode=target.sync_mode,
            title=title,
            extracted_body=body_md,
            final_markdown=body_md,
            fetch_url=fetch_url,
            min_body_chars=min_body_chars,
        )

    elif target.sync_mode == "html_article":
        fetch_url = target.url
        res = await client.get_document(fetch_url, etag=cond_etag, last_modified=cond_lm)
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
            raise SyncError(f"HTTP {res.status_code} fetching {redact_sensitive_text(fetch_url)}")

        # Parse DOM inside worker thread for large HTML pages so event loop stays responsive
        def _extract_html_dom(html_str: str) -> tuple[str, str, bool]:
            soup = BeautifulSoup(html_str, "html.parser")
            h1_el = soup.find("h1")
            title_el = h1_el or soup.find("title")
            doc_title = (
                WHITESPACE_COLLAPSE_RE.sub(" ", title_el.get_text(" ", strip=True)).strip()
                if title_el
                else (target.seed_title or target.url)
            )
            container = soup.find("article") or soup.find("main") or soup.body
            if container is None or not isinstance(container, Tag):
                raise Soft200Error(f"Empty HTML container on {redact_sensitive_text(fetch_url)}")
            extracted_md = html_node_to_markdown(container)
            return doc_title, extracted_md, (h1_el is not None)

        title, extracted, has_h1 = await asyncio.to_thread(_extract_html_dom, res.text)
        body_md = extracted if extracted.startswith("# ") else f"# {title}\n\n{extracted}"

        validate_document_quality(
            raw_text=res.text,
            content_type=res.content_type,
            sync_mode=target.sync_mode,
            title=title,
            extracted_body=extracted,
            final_markdown=body_md,
            fetch_url=fetch_url,
            min_body_chars=min_body_chars,
            has_article_h1=has_h1,
        )

    else:
        raise ValueError(f"Unsupported sync_mode: {target.sync_mode}")

    normalized_body = body_md.replace("\r\n", "\n").strip() + "\n"
    body_sha256 = hashlib.sha256(normalized_body.encode("utf-8")).hexdigest()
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
        body_sha256=body_sha256,
        etag=res.etag,
        last_modified=res.last_modified,
        not_modified=False,
    )


def fetch_single_target(
    client: PoliteHttpClient | AsyncPoliteHttpClient,
    target: TargetDoc,
    cached_meta: dict[str, Any] | None = None,
    docs_root: Path = DOCS_DIR,
    repo_root: Path = REPO_ROOT,
    min_body_chars: int = 120,
) -> FetchedDoc:
    """Synchronous convenience wrapper around `async_fetch_single_target`."""
    if isinstance(client, PoliteHttpClient):
        return client._run_sync_coro(
            async_fetch_single_target(
                client._async_client,
                target=target,
                cached_meta=cached_meta,
                docs_root=docs_root,
                repo_root=repo_root,
                min_body_chars=min_body_chars,
            )
        )
    return asyncio.run(
        async_fetch_single_target(
            client,
            target=target,
            cached_meta=cached_meta,
            docs_root=docs_root,
            repo_root=repo_root,
            min_body_chars=min_body_chars,
        )
    )


# ==============================================================================
# Markdown Output Rendering, Index Updates & Rich `$GITHUB_STEP_SUMMARY`
# ==============================================================================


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
    reference_portals: list[Any],
    synced_at_utc: str,
    allowed_root: Path = REPO_ROOT,
) -> None:
    """Atomically updates bounded English summary and index blocks in `README.md`."""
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
    content = README_STATS_BLOCK_RE.sub(lambda _: stats_block, content)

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

    content = README_INDEX_BLOCK_RE.sub(lambda _: idx_block, content)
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
                f"- `{item['rel_path']}` — 清理原因：`{item['reason']}`（原 URL：{redact_sensitive_text(item['source_url'])}）"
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
            section.append(f"- `{redact_sensitive_text(s['url'])}` -> 命中模型 `{s['model_slug']}`（官方状态：`{s['status']}`）")

    section_text = "\n".join(section) + "\n\n"
    marker = "自动清除明细。\n\n"
    if marker in header:
        idx = header.index(marker) + len(marker)
        new_text = header[:idx] + section_text + header[idx:]
    else:
        new_text = header + "\n" + section_text

    atomic_write_text(changelog_path, new_text, allowed_root=allowed_root)


def compute_latency_percentiles_ms(samples_ms: list[float]) -> tuple[float, float, float]:
    """Returns `(p50_ms, p95_ms, max_ms)` using nearest-rank / linear interpolation."""
    if not samples_ms:
        return 0.0, 0.0, 0.0
    ordered = sorted(samples_ms)
    n = len(ordered)

    def _pct(p: float) -> float:
        if n == 1:
            return ordered[0]
        pos = p * (n - 1)
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        if lo == hi:
            return ordered[lo]
        weight = pos - lo
        return ordered[lo] * (1.0 - weight) + ordered[hi] * weight

    return _pct(0.50), _pct(0.95), ordered[-1]


def write_github_step_summary(
    *,
    dry_run: bool,
    elapsed_sec: float,
    valid_count: int,
    added_count: int,
    updated_count: int,
    unchanged_count: int,
    not_modified_304_count: int,
    preserved_on_error_count: int,
    dedup_skipped_count: int,
    purged_count: int,
    skipped_inactive_count: int,
    latencies_ms: list[float],
    protocol_counts: Counter[str],
    error_counts: Counter[str],
    fetch_errors: list[tuple[str, str, str]],
) -> None:
    """Writes a redacted, observability-rich Markdown telemetry report to `$GITHUB_STEP_SUMMARY`."""
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_file:
        return

    p50_ms, p95_ms, max_ms = compute_latency_percentiles_ms(latencies_ms)
    throughput = (valid_count / elapsed_sec) if elapsed_sec > 0 else 0.0
    hit_rate_304 = (not_modified_304_count / valid_count * 100.0) if valid_count > 0 else 0.0
    proto_str = ", ".join(f"{k}: {v}" for k, v in sorted(protocol_counts.items())) or "N/A"

    lines = [
        "## Claude Prompt Docs Sync Summary",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| Mode | `{'dry-run' if dry_run else 'sync'}` |",
        f"| Wall Duration & Throughput | `{elapsed_sec:.2f}s` (`{throughput:.1f} docs/s`) |",
        f"| HTTP Protocol Negotiation | `{proto_str}` (`Accept-Encoding: {NEGOTIATED_ACCEPT_ENCODING}`) |",
        f"| Request Latency (P50 / P95 / Max) | **`{p50_ms:.1f} ms` / `{p95_ms:.1f} ms` / `{max_ms:.1f} ms`** |",
        f"| Valid Active Docs | **{valid_count}** |",
        f"| Added / Updated | `{added_count}` added / `{updated_count}` updated |",
        f"| Unchanged & HTTP 304 Hit Rate | `{unchanged_count}` unchanged (`{not_modified_304_count}` HTTP 304 hits, `{hit_rate_304:.1f}%`) |",
        f"| Preserved Local Docs on Fetch/Soft-200 Error | `{preserved_on_error_count}` |",
        f"| Content SHA-256 Duplicates Skipped | `{dedup_skipped_count}` |",
        f"| Purged Local Stale Docs | `{purged_count}` |",
        f"| Skipped Retired/Deprecated Pages | `{skipped_inactive_count}` |",
        f"| Fetch / Soft-200 Errors | `{sum(error_counts.values())}` |",
        "",
    ]

    if fetch_errors:
        lines.extend(
            [
                "### Redacted Error Samples",
                "",
                "| Category | Sanitized URL | Sanitized Detail |",
                "| :--- | :--- | :--- |",
            ]
        )
        for cat, u, detail in fetch_errors[:25]:
            safe_u = redact_sensitive_text(u).replace("|", "\\|")
            safe_detail = redact_sensitive_text(detail).replace("|", "\\|").replace("\n", " ")[:180]
            lines.append(f"| `{cat}` | `{safe_u}` | {safe_detail} |")
        lines.append("")

    with contextlib.suppress(OSError):
        with open(summary_file, "a", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")


# ==============================================================================
# Core Async Synchronization Pipeline (`async_run_sync` & `run_sync`)
# ==============================================================================


async def async_run_sync(
    config_path: Path,
    manifest_path: Path,
    changelog_path: Path,
    readme_path: Path,
    docs_root: Path = DOCS_DIR,
    repo_root: Path = REPO_ROOT,
    dry_run: bool = False,
    min_threshold_override: int | None = None,
    block_private_ips: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    start_ts = time.monotonic()

    # Strict Pydantic v2 schema contract validation on `seed_sources.json`
    cfg: SeedConfigSchema = load_validated_seed_config(config_path)
    policy = cfg.sync_policy
    idx_cfg = cfg.index_sources

    min_threshold = max(
        3,
        int(
            min_threshold_override
            if min_threshold_override is not None
            else policy.min_valid_docs_threshold
        ),
    )
    max_error_ratio = policy.max_error_ratio
    allowed_hosts = frozenset(policy.allowed_hosts)

    with GracefulShutdownScope() as shutdown_scope:
        async with AsyncPoliteHttpClient(
            user_agent=policy.user_agent,
            request_interval=policy.request_interval_seconds,
            max_request_interval=policy.max_request_interval_seconds,
            connect_timeout=policy.connect_timeout_seconds,
            read_timeout=policy.read_timeout_seconds,
            write_timeout=policy.write_timeout_seconds,
            pool_timeout=policy.pool_timeout_seconds,
            max_concurrency=policy.max_concurrency,
            per_host_concurrency=policy.per_host_concurrency,
            max_retries=policy.max_retries,
            backoff_base=policy.backoff_base_seconds,
            per_host_circuit_breaker_threshold=policy.per_host_circuit_breaker_threshold,
            respect_robots=policy.respect_robots_txt,
            allowed_hosts=allowed_hosts,
            max_redirects=policy.max_redirects,
            max_response_bytes=policy.max_response_bytes,
            block_private_ips=block_private_ips,
            transport=transport,
        ) as client:
            logger.info("Step 1/5: Fetching official llms.txt, optional sitemap.xml & model deprecation tables concurrently...")
            try:
                index_coros: list[Any] = [
                    client.get_document(idx_cfg.llms_txt_url),
                    client.get_document(idx_cfg.model_deprecations_url),
                    client.get_document(idx_cfg.models_overview_url),
                ]
                if idx_cfg.sitemap_url:
                    index_coros.append(
                        client.get_document(idx_cfg.sitemap_url, max_bytes=SITEMAP_MAX_BYTES)
                    )
                index_results = await asyncio.gather(*index_coros)
            except (SecurityViolationError, GracefulShutdownError):
                raise
            except Exception as exc:
                raise CircuitBreakerError(
                    f"Upstream index fetch failed ({classify_exception(exc)}), aborting sync & cleanup: "
                    f"{redact_sensitive_text(str(exc))}"
                ) from exc

            shutdown_scope.check_or_raise()

            res_llms, res_dep, res_ov = index_results[0], index_results[1], index_results[2]
            res_sitemap: HttpFetchResult | None = index_results[3] if len(index_results) > 3 else None

            if res_llms.status_code != 200 or res_dep.status_code != 200 or res_ov.status_code != 200:
                raise CircuitBreakerError(
                    f"Upstream index returned non-200 status "
                    f"(llms={res_llms.status_code}, deprecations={res_dep.status_code}, overview={res_ov.status_code}); aborting."
                )

            llms_txt = res_llms.text
            final_llms_url = res_llms.final_url
            sitemap_xml = res_sitemap.text if (res_sitemap is not None and res_sitemap.status_code == 200) else ""
            logger.info(
                "Resolved canonical index: %s (%d lines%s)",
                redact_sensitive_text(final_llms_url),
                len(llms_txt.splitlines()),
                f", sitemap={len(sitemap_xml)} bytes" if sitemap_xml else "",
            )

            active_slugs, inactive_slugs, lifecycle_records = parse_model_lifecycle(
                deprecations_md=res_dep.text,
                models_overview_md=res_ov.text,
                exclude_retired=policy.exclude_retired_models,
                exclude_deprecated=policy.exclude_deprecated_models,
            )
            if not active_slugs:
                raise CircuitBreakerError(
                    "[CIRCUIT BREAKER] Model lifecycle parser found 0 active models in upstream tables. "
                    "Aborting sync to prevent schema-drift false-positive deletions."
                )
            lifecycle_matcher = CompiledLifecycleMatcher(active_slugs, inactive_slugs)
            logger.info(
                "Parsed model lifecycle: %d active model slugs, %d retired/deprecated model slugs",
                len(active_slugs),
                len(inactive_slugs),
            )

            # Strictly validate existing `manifest.json` (path containment + CRLF header injection + SHA-256 contract)
            validated_prev_docs: dict[str, dict[str, Any]] = {}
            if manifest_path.exists():
                _assert_no_symlinks_in_chain(manifest_path, repo_root)
                try:
                    loaded_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError as exc:
                    raise SchemaValidationError(f"Corrupted JSON in {manifest_path}: {exc}") from exc

                validated_prev_docs = validate_manifest_dict(
                    loaded_manifest,
                    resolve_doc_fn=lambda rp: resolve_safe_doc_path(
                        rp, docs_root=docs_root, repo_root=repo_root
                    ),
                )

            logger.info("Step 2/5: Canonicalizing URLs & merging seeds with llms.txt + sitemap.xml discovery...")
            targets_by_url: dict[str, TargetDoc] = {}
            reference_portals: list[dict[str, Any]] = []

            for entry in cfg.seed_entries:
                if entry.sync_mode == "reference_portal":
                    reference_portals.append(entry.model_dump())
                    continue
                canon_seed_url = canonicalize_url(
                    entry.url, strip_md_suffix=(entry.sync_mode == "platform_md")
                )
                targets_by_url[canon_seed_url] = TargetDoc(
                    url=canon_seed_url,
                    category=entry.category,
                    sync_mode=entry.sync_mode,
                    seed_title=entry.title,
                    discovered_from="seed_sources.json",
                )

            discovered_llms = discover_targets_from_llms_txt(llms_txt, cfg.discovery_rules)
            discovered_sitemap = (
                discover_targets_from_sitemap_xml(sitemap_xml, cfg.discovery_rules)
                if sitemap_xml
                else []
            )

            newly_discovered_count = 0
            for ddoc in (*discovered_llms, *discovered_sitemap):
                if ddoc.url not in targets_by_url:
                    targets_by_url[ddoc.url] = ddoc
                    newly_discovered_count += 1

            logger.info(
                "Candidate canonical sync targets before retired-model filter: %d "
                "(%d dynamically discovered beyond seeds)",
                len(targets_by_url),
                newly_discovered_count,
            )

            raw_active_targets: list[TargetDoc] = []
            skipped_inactive: list[dict[str, str]] = []
            for target in sorted(targets_by_url.values(), key=lambda t: (t.category, t.url)):
                hit = lifecycle_matcher.match(target.url)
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
                    raw_active_targets.append(target)

            active_targets = assign_collision_free_rel_paths(
                raw_active_targets, docs_root=docs_root, repo_root=repo_root
            )

            logger.info(
                "Step 3/5: Fetching %d active documentation pages over async HTTP/2 "
                "(skipped %d retired/deprecated model pages)...",
                len(active_targets),
                len(skipped_inactive),
            )

            fetched_by_path: dict[str, FetchedDoc] = {}
            failed_active_rel_paths: dict[str, str] = {}
            fetch_errors: list[tuple[str, str, str]] = []
            error_counts: Counter[str] = Counter()

            async def _fetch_task(target: TargetDoc) -> tuple[TargetDoc, FetchedDoc | None, BaseException | None]:
                if shutdown_scope.event.is_set():
                    return target, None, GracefulShutdownError("Interrupted")
                try:
                    rp = target.rel_path_override
                    prev_entry = validated_prev_docs.get(rp)
                    cached_for_304: dict[str, Any] | None = None
                    if prev_entry is not None:
                        abs_p = resolve_safe_doc_path(rp, docs_root=docs_root, repo_root=repo_root)
                        is_intact = await asyncio.to_thread(
                            verify_local_doc_integrity,
                            abs_p,
                            str(prev_entry.get("content_sha256", "")),
                            docs_root,
                            repo_root,
                        )
                        if is_intact:
                            cached_for_304 = prev_entry

                    fdoc = await async_fetch_single_target(
                        client,
                        target,
                        cached_meta=cached_for_304,
                        docs_root=docs_root,
                        repo_root=repo_root,
                        min_body_chars=policy.min_doc_body_chars,
                    )
                    return target, fdoc, None
                except BaseException as exc:
                    return target, None, exc

            tasks = [asyncio.create_task(_fetch_task(t)) for t in active_targets]
            try:
                results = await asyncio.gather(*tasks)
            except BaseException:
                for tsk in tasks:
                    if not tsk.done():
                        tsk.cancel()
                raise

            shutdown_scope.check_or_raise()

            for target, fdoc, exc in results:
                if exc is not None:
                    if isinstance(exc, GracefulShutdownError):
                        raise exc
                    err_cat = classify_exception(exc)
                    error_counts[err_cat] += 1
                    safe_err = redact_sensitive_text(str(exc))
                    logger.error(
                        "Failed to fetch %s [%s]: %s",
                        redact_sensitive_text(target.url),
                        err_cat,
                        safe_err,
                    )
                    fetch_errors.append((err_cat, target.url, safe_err))
                    failed_active_rel_paths[target.rel_path_override] = target.url
                elif fdoc is not None:
                    fetched_by_path[fdoc.rel_path] = fdoc

            # Content-level SHA-256 deduplication across distinct URLs
            seen_body_hashes: dict[str, str] = {}
            fetched_docs: dict[str, FetchedDoc] = {}
            dedup_skipped_paths: set[str] = set()
            for rp in sorted(fetched_by_path.keys()):
                doc = fetched_by_path[rp]
                if not doc.not_modified and doc.body_sha256:
                    primary_rp = seen_body_hashes.get(doc.body_sha256)
                    if primary_rp is not None and primary_rp != rp:
                        dedup_skipped_paths.add(rp)
                        logger.warning(
                            "Skipping duplicate body SHA-256 on '%s' (identical content to '%s')",
                            rp,
                            primary_rp,
                        )
                        continue
                    seen_body_hashes[doc.body_sha256] = rp
                fetched_docs[rp] = doc

            total_attempted = len(active_targets)
            valid_count = len(fetched_docs) + len(dedup_skipped_paths)
            error_ratio = (len(fetch_errors) / total_attempted) if total_attempted else 1.0

            p50_ms, p95_ms, max_ms = compute_latency_percentiles_ms(client.latencies_ms)
            logger.info(
                "Step 4/5: Validating circuit-breaker safety thresholds "
                "(valid=%d, min_required=%d, errors=%d, error_ratio=%.2f%%, P50=%.1fms, P95=%.1fms)...",
                valid_count,
                min_threshold,
                len(fetch_errors),
                error_ratio * 100.0,
                p50_ms,
                p95_ms,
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

            shutdown_scope.check_or_raise()
            synced_at_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            added_paths: list[str] = []
            updated_paths: list[str] = []
            unchanged_paths: list[str] = []
            preserved_on_error_paths: list[str] = []
            not_modified_304_count = 0
            removed_entries: list[dict[str, str]] = []
            next_manifest_docs: dict[str, dict[str, Any]] = {}

            for rel_path in sorted(fetched_docs.keys()):
                shutdown_scope.check_or_raise()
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
                    ManifestDocumentEntry.model_validate(entry_payload)
                    next_manifest_docs[rel_path] = entry_payload

            # CRITICAL DATA-PRESERVATION GUARD:
            # Never overwrite or delete a local doc whose active target failed transiently or returned Soft-200!
            for failed_rp in sorted(failed_active_rel_paths.keys()):
                prev_entry = validated_prev_docs.get(failed_rp)
                if prev_entry is not None:
                    abs_failed = resolve_safe_doc_path(failed_rp, docs_root=docs_root, repo_root=repo_root)
                    if abs_failed.is_file():
                        preserved_on_error_paths.append(failed_rp)
                        next_manifest_docs[failed_rp] = prev_entry
                        logger.warning(
                            "Preserved existing local archive '%s' after upstream fetch/Soft-200 failure.",
                            failed_rp,
                        )

            protected_active_paths = set(fetched_docs.keys()) | set(failed_active_rel_paths.keys())

            # Identify genuinely stale docs (retired models or delisted pages — NOT failed active targets!)
            candidate_stale_paths: dict[str, str] = {
                rp: str(meta.get("source_url", ""))
                for rp, meta in validated_prev_docs.items()
                if rp not in protected_active_paths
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
                        if rp not in protected_active_paths and rp not in candidate_stale_paths:
                            fm, _ = parse_markdown_frontmatter(
                                existing_item.read_text(encoding="utf-8", errors="replace")
                            )
                            candidate_stale_paths[rp] = str(fm.get("source_url", "local_orphan"))

            for stale_rp, stale_url in sorted(candidate_stale_paths.items()):
                shutdown_scope.check_or_raise()
                stale_abs = resolve_safe_doc_path(stale_rp, docs_root=docs_root, repo_root=repo_root)
                hit = lifecycle_matcher.match(stale_url or stale_rp)
                if hit is not None:
                    reason = f"retired_or_deprecated_model:{hit[0]}({hit[1]})"
                else:
                    reason = "removed_upstream_or_delisted"

                removed_entries.append({"rel_path": stale_rp, "source_url": stale_url, "reason": reason})
                logger.info(
                    "Purging stale/retired local doc: %s (reason=%s, dry_run=%s)",
                    stale_rp,
                    reason,
                    dry_run,
                )
                if not dry_run and stale_abs.exists():
                    stale_abs.unlink()

            has_content_changes = bool(
                added_paths or updated_paths or removed_entries or not manifest_path.exists()
            )
            elapsed_sec = time.monotonic() - start_ts

            logger.info(
                "Step 5/5: Sync summary -> added=%d, updated=%d, unchanged=%d (304_hits=%d), "
                "preserved_on_err=%d, dedup_skipped=%d, purged=%d, errors=%d, P50=%.1fms, P95=%.1fms, "
                "elapsed=%.2fs, dry_run=%s",
                len(added_paths),
                len(updated_paths),
                len(unchanged_paths),
                not_modified_304_count,
                len(preserved_on_error_paths),
                len(dedup_skipped_paths),
                len(removed_entries),
                len(fetch_errors),
                p50_ms,
                p95_ms,
                elapsed_sec,
                dry_run,
            )

            write_github_step_summary(
                dry_run=dry_run,
                elapsed_sec=elapsed_sec,
                valid_count=len(fetched_docs),
                added_count=len(added_paths),
                updated_count=len(updated_paths),
                unchanged_count=len(unchanged_paths),
                not_modified_304_count=not_modified_304_count,
                preserved_on_error_count=len(preserved_on_error_paths),
                dedup_skipped_count=len(dedup_skipped_paths),
                purged_count=len(removed_entries),
                skipped_inactive_count=len(skipped_inactive),
                latencies_ms=client.latencies_ms,
                protocol_counts=client.protocol_counts,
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

            shutdown_scope.check_or_raise()

            manifest_payload: dict[str, Any] = {
                "schema_version": "1.2",
                "last_updated_utc": synced_at_utc,
                "canonical_llms_txt": final_llms_url,
                "summary": {
                    "total_synced_docs": len(next_manifest_docs),
                    "reference_portals_count": len(reference_portals),
                    "added_in_last_sync": len(added_paths),
                    "updated_in_last_sync": len(updated_paths),
                    "not_modified_304_in_last_sync": not_modified_304_count,
                    "preserved_on_error_in_last_sync": len(preserved_on_error_paths),
                    "purged_in_last_sync": len(removed_entries),
                    "skipped_inactive_model_pages_count": len(skipped_inactive),
                },
                "inactive_models_detected": sorted(
                    [r for r in lifecycle_records if r["status"] in ("Retired", "Deprecated")],
                    key=lambda x: (x["status"], x["model_id"]),
                ),
                "skipped_inactive_model_pages": skipped_inactive,
                "documents": dict(sorted(next_manifest_docs.items())),
            }
            ManifestFileSchema.model_validate(manifest_payload)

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
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    """Synchronous entrypoint executing `async_run_sync` inside a dedicated event loop."""
    return asyncio.run(
        async_run_sync(
            config_path=config_path,
            manifest_path=manifest_path,
            changelog_path=changelog_path,
            readme_path=readme_path,
            docs_root=docs_root,
            repo_root=repo_root,
            dry_run=dry_run,
            min_threshold_override=min_threshold_override,
            block_private_ips=block_private_ips,
            transport=transport,
        )
    )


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
    except GracefulShutdownError as sig_err:
        logger.warning("%s", sig_err)
        return EXIT_INTERRUPTED
    except CircuitBreakerError as cb_err:
        logger.critical("%s", cb_err)
        return EXIT_CIRCUIT_BREAKER
    except SecurityViolationError as sec_err:
        logger.critical("[SECURITY VIOLATION] %s", sec_err)
        return EXIT_SECURITY_ERROR
    except SchemaValidationError as schema_err:
        logger.critical("[SCHEMA CONTRACT VIOLATION] %s", schema_err)
        return EXIT_SCHEMA_ERROR
    except Exception as exc:
        logger.exception("Unhandled fatal error during documentation sync: %s", redact_sensitive_text(str(exc)))
        return EXIT_FATAL_ERROR


if __name__ == "__main__":
    sys.exit(main())
