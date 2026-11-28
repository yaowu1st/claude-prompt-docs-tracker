"""
Strict schema contracts, custom exception hierarchy, and pre-compiled validation patterns
for `claude-prompt-docs-tracker` (Zero-Trust AppSec & Async HTTP/2 Architecture).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

CATEGORY_LABELS: dict[str, str] = {
    "01-prompt-engineering": "Category 1: Prompt Engineering Core Methodology & System Prompts",
    "02-models-and-thinking": "Category 2: Model-Specific Prompting, Adaptive/Extended Thinking & Guardrails",
    "03-context-and-agents": "Category 3: Context Engineering, Prompt Caching, Agents & Tool Use",
    "04-tools-and-tutorials": "Category 4: Prompt Evaluation, Optimization Tools & Interactive Tutorials",
}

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

DEFAULT_MAX_RESPONSE_BYTES: int = 5 * 1024 * 1024  # 5 MiB

# Canonical lowercase slug filenames prevent NTFS/APFS case-insensitive inode collisions
SAFE_FILENAME_RE: re.Pattern[str] = re.compile(r"^[a-z0-9][a-z0-9_-]{0,190}\.md$")
SAFE_REL_PATH_RE: re.Pattern[str] = re.compile(
    r"^docs/(01-prompt-engineering|02-models-and-thinking|03-context-and-agents|04-tools-and-tutorials)/"
    r"[a-z0-9][a-z0-9_-]{0,190}\.md$"
)
SHA256_HEX_RE: re.Pattern[str] = re.compile(r"^[0-9a-f]{64}$")
CONTROL_CHAR_RE: re.Pattern[str] = re.compile(r"[\x00-\x1f\x7f]")
URL_FORBIDDEN_CHAR_RE: re.Pattern[str] = re.compile(r"[\x00-\x20\x7f]")
HOSTNAME_RE: re.Pattern[str] = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)

SyncModeLiteral = Literal["platform_md", "github_readme", "html_article", "reference_portal"]
ActiveSyncModeLiteral = Literal["platform_md", "github_readme", "html_article"]


# ==============================================================================
# Structured Exception Hierarchy
# ==============================================================================


class SyncError(RuntimeError):
    """Base exception for structured synchronization failures."""


class SecurityViolationError(SyncError):
    """Raised on SSRF, disallowed redirect/scheme/host, CRLF header injection, path traversal, or symlink escape."""


class SchemaValidationError(SyncError):
    """Raised when `seed_sources.json` or `manifest.json` violates strict Pydantic schema contracts."""


class ResponseTooLargeError(SyncError):
    """Raised when an HTTP response (declared or decompressed stream) exceeds the configured byte cap."""


class UnsupportedContentTypeError(SyncError):
    """Raised when an HTTP response returns a disallowed binary/API MIME type or NUL bytes."""


class Soft200Error(SyncError):
    """Raised when HTTP 200 OK contains an SPA fallback shell, error JSON/page, WAF/login gate, or truncated stub."""


class HostCircuitOpenError(SyncError):
    """Raised when a specific upstream domain trips its consecutive-failure circuit breaker."""


class CircuitBreakerError(SyncError):
    """Raised when global upstream anomalies or low valid document counts trigger deletion protection."""


class GracefulShutdownError(SyncError):
    """Raised when SIGINT or SIGTERM interrupts execution cleanly prior to state commit."""


# ==============================================================================
# Seed Configuration Contracts (`config/seed_sources.json`)
# ==============================================================================


def _validate_https_url_str(val: str, field_name: str) -> str:
    cleaned = val.strip()
    if not cleaned or URL_FORBIDDEN_CHAR_RE.search(cleaned):
        raise ValueError(f"{field_name} contains whitespace or control characters")
    if not cleaned.lower().startswith("https://"):
        raise ValueError(f"{field_name} must use https:// scheme")
    return cleaned


def validate_safe_header_token(val: str, header_name: str) -> str:
    """Blocks CRLF / HTTP header injection (`\\r`, `\\n`, NUL, control bytes) in ETag / Last-Modified."""
    if not val:
        return ""
    if CONTROL_CHAR_RE.search(val):
        raise SecurityViolationError(
            f"Control character / CRLF header injection blocked in {header_name}: {val!r}"
        )
    cleaned = val.strip()
    if len(cleaned) > 512:
        raise SecurityViolationError(f"Oversized {header_name} value ({len(cleaned)} chars) rejected")
    return cleaned


class IndexSourcesSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    llms_txt_url: str
    sitemap_url: str | None = None
    canonical_docs_base: str = "https://platform.claude.com/docs/en"
    model_deprecations_url: str
    models_overview_url: str

    @field_validator("llms_txt_url", "canonical_docs_base", "model_deprecations_url", "models_overview_url")
    @classmethod
    def _check_required_urls(cls, v: str, info: Any) -> str:
        return _validate_https_url_str(v, str(info.field_name))

    @field_validator("sitemap_url")
    @classmethod
    def _check_optional_sitemap(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        return _validate_https_url_str(v, "sitemap_url")


class SyncPolicySchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_agent: str = Field(min_length=3, max_length=300)
    respect_robots_txt: bool = True
    allowed_hosts: list[str] = Field(default_factory=lambda: sorted(DEFAULT_ALLOWED_HOSTS))
    max_redirects: int = Field(default=5, ge=0, le=10)
    max_response_bytes: int = Field(default=DEFAULT_MAX_RESPONSE_BYTES, ge=4096, le=50 * 1024 * 1024)

    # 4-tier granular HTTP timeouts
    connect_timeout_seconds: float = Field(default=10.0, ge=1.0, le=120.0)
    read_timeout_seconds: float = Field(default=25.0, ge=1.0, le=300.0)
    write_timeout_seconds: float = Field(default=10.0, ge=1.0, le=120.0)
    pool_timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)

    # Bounded async HTTP/2 concurrency & adaptive rate limiting
    max_concurrency: int = Field(default=16, ge=1, le=64)
    per_host_concurrency: int = Field(default=6, ge=1, le=32)
    request_interval_seconds: float = Field(default=0.05, ge=0.0, le=10.0)
    max_request_interval_seconds: float = Field(default=5.0, ge=0.1, le=60.0)

    # Tiered retry & circuit-breaker thresholds
    max_retries: int = Field(default=4, ge=0, le=10)
    backoff_base_seconds: float = Field(default=1.5, ge=1.0, le=10.0)
    per_host_circuit_breaker_threshold: int = Field(default=8, ge=2, le=50)
    min_valid_docs_threshold: int = Field(default=30, ge=3, le=10000)
    max_error_ratio: float = Field(default=0.20, ge=0.0, le=1.0)
    min_doc_body_chars: int = Field(default=120, ge=20, le=5000)

    exclude_retired_models: bool = True
    exclude_deprecated_models: bool = True

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_timeout_key(cls, data: Any) -> Any:
        if isinstance(data, dict) and "timeout_seconds" in data:
            copied = dict(data)
            legacy_val = copied.pop("timeout_seconds")
            copied.setdefault("read_timeout_seconds", legacy_val)
            return copied
        return data

    @model_validator(mode="after")
    def _normalize_interval_bounds(self) -> SyncPolicySchema:
        if self.max_request_interval_seconds < self.request_interval_seconds:
            self.max_request_interval_seconds = max(0.1, self.request_interval_seconds)
        return self

    @field_validator("user_agent")
    @classmethod
    def _check_user_agent(cls, v: str) -> str:
        if CONTROL_CHAR_RE.search(v):
            raise ValueError("user_agent must not contain control characters")
        return v.strip()

    @field_validator("allowed_hosts")
    @classmethod
    def _check_allowed_hosts(cls, hosts: list[str]) -> list[str]:
        if not hosts:
            raise ValueError("allowed_hosts cannot be empty")
        normalized: list[str] = []
        for h in hosts:
            clean = h.strip().lower().rstrip(".")
            if not HOSTNAME_RE.match(clean):
                raise ValueError(f"Invalid hostname in allowed_hosts: {h!r}")
            normalized.append(clean)
        return normalized


class DiscoveryRuleSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str
    pattern: str = Field(min_length=2, max_length=1000)

    @field_validator("category")
    @classmethod
    def _check_cat(cls, v: str) -> str:
        if v not in CATEGORY_LABELS:
            raise ValueError(f"Unknown category {v!r}; must be one of {sorted(CATEGORY_LABELS)}")
        return v

    @field_validator("pattern")
    @classmethod
    def _check_regex(cls, v: str) -> str:
        try:
            re.compile(v)
        except re.error as exc:
            raise ValueError(f"Invalid discovery regex {v!r}: {exc}") from exc
        return v


class SeedEntrySchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str
    title: str = Field(default="", max_length=500)
    url: str
    sync_mode: SyncModeLiteral
    summary: str = Field(default="", max_length=2000)

    @field_validator("category")
    @classmethod
    def _check_cat(cls, v: str) -> str:
        if v not in CATEGORY_LABELS:
            raise ValueError(f"Unknown category {v!r}")
        return v

    @field_validator("url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        return _validate_https_url_str(v, "seed_entries.url")


class AnchorReferenceSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str
    title: str = Field(min_length=1, max_length=500)
    url: str
    summary: str = Field(default="", max_length=2000)

    @field_validator("category")
    @classmethod
    def _check_cat(cls, v: str) -> str:
        if v not in CATEGORY_LABELS:
            raise ValueError(f"Unknown category {v!r}")
        return v

    @field_validator("url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        return _validate_https_url_str(v, "anchor_references.url")


class SeedConfigSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default="1.0", pattern=r"^\d+\.\d+$")
    project: str = "claude-prompt-docs-tracker"
    index_sources: IndexSourcesSchema
    sync_policy: SyncPolicySchema
    discovery_rules: list[DiscoveryRuleSchema] = Field(default_factory=list)
    seed_entries: list[SeedEntrySchema] = Field(default_factory=list)
    anchor_references: list[AnchorReferenceSchema] = Field(default_factory=list)


# ==============================================================================
# Manifest State Contracts (`manifest.json`)
# ==============================================================================


class ManifestDocumentEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    rel_path: str
    title: str = Field(min_length=1, max_length=600)
    source_url: str
    fetch_url: str
    category: str
    sync_mode: ActiveSyncModeLiteral
    content_sha256: str
    body_sha256: str = ""
    last_synced_utc: str
    etag: str = ""
    last_modified: str = ""

    @field_validator("rel_path")
    @classmethod
    def _check_rel_path(cls, v: str) -> str:
        if ".." in v or "\\" in v or ":" in v or not SAFE_REL_PATH_RE.match(v):
            raise ValueError(f"Unsafe or non-canonical manifest rel_path: {v!r}")
        return v

    @field_validator("category")
    @classmethod
    def _check_category(cls, v: str) -> str:
        if v not in CATEGORY_LABELS:
            raise ValueError(f"Disallowed category in manifest: {v!r}")
        return v

    @field_validator("source_url", "fetch_url")
    @classmethod
    def _check_urls(cls, v: str, info: Any) -> str:
        return _validate_https_url_str(v, str(info.field_name))

    @field_validator("content_sha256")
    @classmethod
    def _check_sha256(cls, v: str) -> str:
        if not SHA256_HEX_RE.match(v):
            raise ValueError(f"Invalid SHA-256 hex digest in manifest: {v!r}")
        return v

    @field_validator("body_sha256")
    @classmethod
    def _check_body_sha256(cls, v: str) -> str:
        if v and not SHA256_HEX_RE.match(v):
            raise ValueError(f"Invalid body_sha256 hex digest in manifest: {v!r}")
        return v

    @field_validator("etag", "last_modified")
    @classmethod
    def _check_conditional_headers(cls, v: str, info: Any) -> str:
        try:
            return validate_safe_header_token(v, str(info.field_name))
        except SecurityViolationError as exc:
            raise ValueError(str(exc)) from exc


class ManifestFileSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: str = Field(default="1.2", pattern=r"^\d+\.\d+$")
    last_updated_utc: str = ""
    canonical_llms_txt: str = ""
    summary: dict[str, Any] = Field(default_factory=dict)
    inactive_models_detected: list[dict[str, str]] = Field(default_factory=list)
    skipped_inactive_model_pages: list[dict[str, str]] = Field(default_factory=list)
    documents: dict[str, ManifestDocumentEntry] = Field(default_factory=dict)


def load_validated_seed_config(config_path: Path) -> SeedConfigSchema:
    """Loads and validates `seed_sources.json` via Pydantic v2 strict contract."""
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SchemaValidationError(f"Failed to read/parse config JSON {config_path}: {exc}") from exc

    try:
        return SeedConfigSchema.model_validate(raw)
    except ValidationError as exc:
        raise SchemaValidationError(
            f"Configuration {config_path} failed strict schema validation:\n{exc}"
        ) from exc


def validate_manifest_dict(
    raw_manifest: dict[str, Any],
    resolve_doc_fn: Callable[[str], Path],
) -> dict[str, dict[str, Any]]:
    """
    Validates `manifest.json` structure and each document entry individually.
    - Path traversal, symlink escapes, or CRLF header injection inside `manifest.json` raise `SecurityViolationError`.
    - Case-colliding keys, duplicate `source_url` entries, or malformed fields raise `SchemaValidationError`.
    """
    if not isinstance(raw_manifest, dict):
        raise SchemaValidationError("Manifest root must be a JSON object")

    raw_docs = raw_manifest.get("documents", {})
    if not isinstance(raw_docs, dict):
        raise SchemaValidationError("Manifest 'documents' field must be a JSON object")

    validated_docs: dict[str, dict[str, Any]] = {}
    seen_lower_paths: dict[str, str] = {}
    seen_source_urls: dict[str, str] = {}

    for key_rp, raw_meta in raw_docs.items():
        if not isinstance(key_rp, str) or not isinstance(raw_meta, dict):
            raise SchemaValidationError(f"Malformed document entry key/value in manifest: {key_rp!r}")

        # 1. Security-first check: path traversal / symlink escape & CRLF injection raise SecurityViolationError
        resolve_doc_fn(key_rp)
        inner_rp = raw_meta.get("rel_path", key_rp)
        if not isinstance(inner_rp, str) or inner_rp != key_rp:
            resolve_doc_fn(str(inner_rp))
            raise SecurityViolationError(
                f"Manifest key/rel_path mismatch ({key_rp!r} != {inner_rp!r})"
            )

        validate_safe_header_token(str(raw_meta.get("etag") or ""), "manifest.etag")
        validate_safe_header_token(str(raw_meta.get("last_modified") or ""), "manifest.last_modified")

        lower_rp = key_rp.lower()
        if lower_rp in seen_lower_paths:
            raise SchemaValidationError(
                f"Case-colliding manifest paths detected: {seen_lower_paths[lower_rp]!r} vs {key_rp!r}"
            )
        seen_lower_paths[lower_rp] = key_rp

        # 2. Full Pydantic contract validation (SHA-256 hex format, HTTPS URLs, sync_mode, category)
        try:
            entry = ManifestDocumentEntry.model_validate({**raw_meta, "rel_path": key_rp})
        except ValidationError as exc:
            raise SchemaValidationError(
                f"Manifest entry '{key_rp}' failed schema validation: {exc}"
            ) from exc

        if entry.source_url in seen_source_urls:
            raise SchemaValidationError(
                f"Duplicate source_url '{entry.source_url}' across '{seen_source_urls[entry.source_url]}' and '{key_rp}'"
            )
        seen_source_urls[entry.source_url] = key_rp

        dumped = entry.model_dump()
        if not dumped["body_sha256"]:
            dumped.pop("body_sha256", None)
        if not dumped["etag"]:
            dumped.pop("etag", None)
        if not dumped["last_modified"]:
            dumped.pop("last_modified", None)
        validated_docs[key_rp] = dumped

    return validated_docs
