#!/usr/bin/env python3
"""
Synchronize Anthropic (Claude) official Prompt Engineering, Extended/Adaptive Thinking,
Context Engineering, and Agent/Tool-Use documentation into local Markdown files.

Key capabilities:
1. Incremental Discovery & Sync:
   - Reads `https://docs.anthropic.com/llms.txt` (follows canonical redirect to `platform.claude.com`)
     and `config/seed_sources.json` to discover new/updated official pages automatically.
   - Prefers lossless native `.md` endpoints on `platform.claude.com/docs/en/*`, raw READMEs for
     official `anthropics/*` GitHub tutorial repositories, and clean `<article>`/`<main>` extraction
     for official Cookbook & Anthropic Engineering/Research articles.
2. Compliance & Resilience:
   - Enforces `robots.txt` per origin via `urllib.robotparser`.
   - Uses an explicit `User-Agent`, polite per-host rate limiting, and exponential backoff on 429/5xx.
3. Dual Retired/Deprecated Model Cleanup + Circuit Breaker:
   - Dynamically parses `model-deprecations.md` and `models/overview.md` to extract Retired and
     Deprecated model identifiers (normalizing across Era 1/2/3/4/5 naming conventions).
   - Skips model-exclusive archive pages for retired/deprecated models during discovery, and purges
     any stale or retired-model local files tracked in `manifest.json` (recording details in `CHANGELOG.md`).
   - Circuit Breaker aborts all deletions and exits non-zero if upstream index fetch fails, error ratio
     exceeds threshold, or valid fetched document count falls below `min_valid_docs_threshold` (floor >= 3).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import logging
import random
import re
import sys
import threading
import time
import urllib.parse
import urllib.robotparser
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
import yaml
from bs4 import BeautifulSoup, NavigableString, Tag

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "seed_sources.json"
DEFAULT_MANIFEST_PATH = REPO_ROOT / "manifest.json"
DEFAULT_CHANGELOG_PATH = REPO_ROOT / "CHANGELOG.md"
DEFAULT_README_PATH = REPO_ROOT / "README.md"
DOCS_DIR = REPO_ROOT / "docs"

CATEGORY_LABELS = {
    "01-prompt-engineering": "Category 1: Prompt Engineering Core Methodology & System Prompts",
    "02-models-and-thinking": "Category 2: Model-Specific Prompting, Adaptive/Extended Thinking & Guardrails",
    "03-context-and-agents": "Category 3: Context Engineering, Prompt Caching, Agents & Tool Use",
    "04-tools-and-tutorials": "Category 4: Prompt Evaluation, Optimization Tools & Interactive Tutorials",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("sync_docs")


class CircuitBreakerError(RuntimeError):
    """Raised when upstream anomalies or low valid document counts trigger deletion protection."""


@dataclass
class TargetDoc:
    url: str
    category: str
    sync_mode: str
    seed_title: str = ""
    discovered_from: str = "seed"


@dataclass
class FetchedDoc:
    rel_path: str
    title: str
    source_url: str
    fetch_url: str
    category: str
    sync_mode: str
    body_markdown: str
    content_sha256: str


class PoliteHttpClient:
    """HTTP client with per-host rate limiting, robots.txt enforcement, and exponential backoff."""

    def __init__(
        self,
        user_agent: str,
        request_interval: float = 0.15,
        timeout: int = 25,
        max_retries: int = 4,
        backoff_base: float = 1.5,
        respect_robots: bool = True,
    ) -> None:
        self.user_agent = user_agent
        self.request_interval = max(0.05, float(request_interval))
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.respect_robots = respect_robots

        self._local = threading.local()
        self._host_locks: dict[str, threading.Lock] = {}
        self._host_last_ts: dict[str, float] = {}
        self._robots_cache: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._global_lock = threading.Lock()

    def _session(self) -> requests.Session:
        sess = getattr(self._local, "session", None)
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
        with self._global_lock:
            lock = self._host_locks.setdefault(host, threading.Lock())
        with lock:
            now = time.monotonic()
            last = self._host_last_ts.get(host, 0.0)
            wait = self.request_interval - (now - last)
            if wait > 0:
                time.sleep(wait)
            self._host_last_ts[host] = time.monotonic()

    def is_allowed_by_robots(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parsed = urllib.parse.urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        with self._global_lock:
            if origin in self._robots_cache:
                rp = self._robots_cache[origin]
                return True if rp is None else rp.can_fetch(self.user_agent, url)

        robots_url = f"{origin}/robots.txt"
        rp = urllib.robotparser.RobotFileParser()
        try:
            self._throttle_host(parsed.netloc)
            resp = self._session().get(robots_url, timeout=15)
            if resp.status_code == 200:
                rp.parse(resp.text.splitlines())
            else:
                rp = None
        except requests.RequestException:
            rp = None

        with self._global_lock:
            self._robots_cache[origin] = rp
        return True if rp is None else rp.can_fetch(self.user_agent, url)

    def get_text(self, url: str) -> tuple[int, str, str]:
        """Returns `(status_code, final_url, text)` with polite retries on 429/5xx."""
        if not self.is_allowed_by_robots(url):
            raise PermissionError(f"Blocked by robots.txt policy: {url}")

        parsed = urllib.parse.urlparse(url)
        last_exc: Exception | None = None

        for attempt in range(self.max_retries + 1):
            self._throttle_host(parsed.netloc)
            try:
                resp = self._session().get(url, timeout=self.timeout, allow_redirects=True)
                if resp.status_code in (429, 500, 502, 503, 504):
                    if attempt < self.max_retries:
                        retry_after = resp.headers.get("Retry-After")
                        if retry_after and retry_after.isdigit():
                            delay = min(30.0, float(retry_after))
                        else:
                            delay = (self.backoff_base ** attempt) + random.uniform(0.1, 0.5)
                        logger.warning(
                            "Transient HTTP %s for %s (attempt %d/%d), backing off %.2fs",
                            resp.status_code,
                            url,
                            attempt + 1,
                            self.max_retries + 1,
                            delay,
                        )
                        time.sleep(delay)
                        continue
                resp.encoding = resp.encoding or "utf-8"
                return resp.status_code, resp.url, resp.text
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    delay = (self.backoff_base ** attempt) + random.uniform(0.1, 0.5)
                    logger.warning(
                        "Network error on %s (%s, attempt %d/%d), backing off %.2fs",
                        url,
                        exc,
                        attempt + 1,
                        self.max_retries + 1,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise

        if last_exc:
            raise last_exc
        raise RuntimeError(f"Exhausted retries for {url}")


def normalize_model_id_to_slugs(raw_model_id: str) -> set[str]:
    """
    Normalizes an API model ID (e.g., `claude-3-7-sonnet-20250219`, `claude-opus-4-5-20251101`,
    `claude-2.1`) into canonical URL slug variants used across Anthropic docs.
    """
    m = raw_model_id.strip().strip("`").lower()
    if not m.startswith("claude-"):
        return set()

    # Strip trailing -YYYYMMDD snapshot date if present
    m = re.sub(r"-20\d{6}$", "", m)
    m_hyphen = m.replace(".", "-")
    slugs = {m_hyphen}

    # Handle Claude 2.0 -> claude-2-0 and claude-2
    if m_hyphen == "claude-2-0":
        slugs.add("claude-2")

    # Era 3 naming: claude-3-7-sonnet <-> claude-sonnet-3-7, claude-3-haiku <-> claude-haiku-3
    m_era3 = re.match(r"^claude-(\d(?:-\d)?)-(opus|sonnet|haiku)$", m_hyphen)
    if m_era3:
        ver, fam = m_era3.group(1), m_era3.group(2)
        slugs.add(f"claude-{fam}-{ver}")
        slugs.add(f"{fam}-{ver}")

    # Era 4/5 naming: claude-opus-4-5 -> opus-4-5
    m_era4 = re.match(r"^claude-(opus|sonnet|haiku|fable|mythos)-(\d(?:-\d)?|preview)$", m_hyphen)
    if m_era4:
        fam, ver = m_era4.group(1), m_era4.group(2)
        slugs.add(f"claude-{fam}-{ver}")
        slugs.add(f"{fam}-{ver}")
        slugs.add(f"claude-{ver}-{fam}")

    return slugs


def parse_model_lifecycle(
    deprecations_md: str,
    models_overview_md: str,
    exclude_retired: bool = True,
    exclude_deprecated: bool = True,
) -> tuple[set[str], dict[str, str], list[dict[str, str]]]:
    """
    Parses Anthropic's official `model-deprecations.md` and `models/overview.md` to extract:
    - `active_slugs`: normalized slugs of Active models
    - `inactive_slugs`: mapping of normalized slug -> status (`Retired` or `Deprecated`)
    - `raw_records`: structured list of model lifecycle states for audit reporting
    """
    active_slugs: set[str] = set()
    inactive_slugs: dict[str, str] = {}
    raw_records: list[dict[str, str]] = []
    seen_raw: set[str] = set()

    # 1. Parse `## Model status` table in model-deprecations.md
    status_row_re = re.compile(
        r"^\|\s*`?(claude-[a-z0-9.-]+)`?\s*\|\s*(Active|Legacy|Deprecated|Retired)\s*\|",
        re.IGNORECASE | re.MULTILINE,
    )
    for match in status_row_re.finditer(deprecations_md):
        model_id = match.group(1).lower()
        state = match.group(2).capitalize()
        if model_id not in seen_raw:
            raw_records.append({"model_id": model_id, "status": state, "source": "model-deprecations#status"})
            seen_raw.add(model_id)
        slugs = normalize_model_id_to_slugs(model_id)
        if state in ("Active", "Legacy"):
            active_slugs.update(slugs)
        elif (state == "Retired" and exclude_retired) or (state == "Deprecated" and exclude_deprecated):
            for s in slugs:
                inactive_slugs[s] = state

    # 2. Parse `## Deprecation history` tables in model-deprecations.md
    history_row_re = re.compile(
        r"^\|\s*[A-Za-z]+\s+\d{1,2},\s+\d{4}\s*\|\s*`?(claude-[a-z0-9.-]+)`?\s*\|",
        re.IGNORECASE | re.MULTILINE,
    )
    for match in history_row_re.finditer(deprecations_md):
        model_id = match.group(1).lower()
        # Determine if already recorded; history items without Active status are Retired or Deprecated
        existing_state = next((r["status"] for r in raw_records if r["model_id"] == model_id), "Retired")
        if model_id not in seen_raw:
            raw_records.append(
                {"model_id": model_id, "status": existing_state, "source": "model-deprecations#history"}
            )
            seen_raw.add(model_id)
        if (existing_state == "Retired" and exclude_retired) or (
            existing_state == "Deprecated" and exclude_deprecated
        ):
            for s in normalize_model_id_to_slugs(model_id):
                inactive_slugs.setdefault(s, existing_state)

    # 3. Cross-check `models/overview.md` for explicit `([retired` annotations
    retired_overview_re = re.compile(
        r"^\|\s*Claude\s+(Opus|Sonnet|Haiku|Fable|Mythos)\s+([0-9.]+)\s*\(\[retired",
        re.IGNORECASE | re.MULTILINE,
    )
    for match in retired_overview_re.finditer(models_overview_md):
        fam = match.group(1).lower()
        ver = match.group(2).replace(".", "-")
        synthetic_id = f"claude-{fam}-{ver}"
        if synthetic_id not in seen_raw:
            raw_records.append({"model_id": synthetic_id, "status": "Retired", "source": "models-overview"})
            seen_raw.add(synthetic_id)
        if exclude_retired:
            for s in normalize_model_id_to_slugs(synthetic_id):
                inactive_slugs.setdefault(s, "Retired")

    # Active slugs strictly take precedence over any overlapping alias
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
    Returns `(matched_slug, status)` ONLY if `url` is a model-specific documentation page
    dedicated to a Retired/Deprecated model (and NOT an Active model).
    Uses strict non-digit boundary matching so `claude-opus-4` never false-matches `claude-opus-4-8`.
    """
    path = urllib.parse.urlparse(url).path.lower().rstrip("/")
    if path.endswith(".md"):
        path = path[:-3]

    # Only inspect model-specific page patterns (prompting guides, model migration/overview, system-prompts, legacy model blog)
    is_model_scoped_url = any(
        marker in path
        for marker in (
            "/prompting-claude-",
            "/system-prompts/claude-",
            "/models/",
            "-prompting",
        )
    )
    if not is_model_scoped_url:
        return None

    # First check longest-first against Active slugs: if it targets an Active model, always keep
    for slug in sorted(active_slugs, key=len, reverse=True):
        pattern = rf"(?:^|/|prompting-)({re.escape(slug)})(?=$|/|-prompting|-migration)"
        if re.search(pattern, path):
            return None

    # Check longest-first against Inactive (Retired / Deprecated) slugs with strict boundary `(?=$|/|-prompting|-migration)`
    for slug in sorted(inactive_slugs.keys(), key=len, reverse=True):
        pattern = rf"(?:^|/|prompting-)({re.escape(slug)})(?=$|/|-prompting|-migration)"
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

    link_re = re.compile(r"-\s*\[([^\]]+)\]\((https://platform\.claude\.com/docs/en/[^\)\s]+?\.md)\)(?:\s*-\s*(.+))?")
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
            href = (node.get("href") or "").strip()
            if href and inner and not href.startswith("javascript:"):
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
                    for cls in code_el.get("class", []):
                        if cls.startswith("language-"):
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
                rows = []
                for tr in child.find_all("tr"):
                    cells = [
                        re.sub(r"\s+", " ", "".join(render_inline(c) for c in cell.children)).strip().replace("|", "\\|")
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
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def url_to_rel_path(url: str, category: str) -> str:
    """Maps a canonical source URL to a deterministic relative `.md` file path under `docs/<category>/`."""
    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc.lower().replace("www.", "")
    path = parsed.path.strip("/")

    if host == "platform.claude.com" and path.startswith("docs/en/"):
        sub = path[len("docs/en/") :]
        slug = sub.replace("/", "__")
    elif host == "platform.claude.com" and path.startswith("cookbook/"):
        slug = "cookbook__" + path[len("cookbook/") :].replace("/", "__")
    elif host == "github.com":
        slug = "github__" + path.replace("/", "__")
    elif host == "anthropic.com":
        slug = "anthropic__" + path.replace("/", "__")
    elif host == "claude.com":
        slug = "claude__" + path.replace("/", "__")
    else:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "__", f"{host}_{path}")

    slug = re.sub(r"[^a-zA-Z0-9_.-]+", "-", slug).strip("-")
    return f"docs/{category}/{slug}.md"


def fetch_single_target(client: PoliteHttpClient, target: TargetDoc) -> FetchedDoc:
    """Fetches a single target document and normalizes its Markdown body + SHA-256 content digest."""
    if target.sync_mode == "platform_md":
        fetch_url = target.url if target.url.endswith(".md") else f"{target.url}.md"
        status, final_url, raw_text = client.get_text(fetch_url)
        if status != 200:
            raise RuntimeError(f"HTTP {status} fetching {fetch_url}")
        fm, body = parse_markdown_frontmatter(raw_text)
        title = str(fm.get("title") or target.seed_title or Path(target.url).name).strip()
        desc = str(fm.get("description") or "").strip()
        if desc and not body.startswith(f"# {title}"):
            body_md = f"# {title}\n\n> {desc}\n\n{body}"
        elif not body.startswith("# "):
            body_md = f"# {title}\n\n{body}"
        else:
            body_md = body

    elif target.sync_mode == "github_readme":
        # e.g. https://github.com/anthropics/prompt-eng-interactive-tutorial -> raw README.md
        parts = urllib.parse.urlparse(target.url).path.strip("/").split("/")
        if len(parts) < 2:
            raise ValueError(f"Invalid GitHub repo URL: {target.url}")
        owner, repo = parts[0], parts[1]
        fetch_url = f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD/README.md"
        status, final_url, raw_text = client.get_text(fetch_url)
        if status != 200:
            raise RuntimeError(f"HTTP {status} fetching {fetch_url}")
        title = f"{owner}/{repo}"
        body_md = raw_text.replace("\r\n", "\n").strip()

    elif target.sync_mode == "html_article":
        fetch_url = target.url
        status, final_url, html = client.get_text(fetch_url)
        if status != 200:
            raise RuntimeError(f"HTTP {status} fetching {fetch_url}")
        soup = BeautifulSoup(html, "html.parser")
        title_el = soup.find("h1") or soup.find("title")
        title = (
            re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip()
            if title_el
            else (target.seed_title or target.url)
        )
        container = soup.find("article") or soup.find("main") or soup.body
        if container is None:
            raise RuntimeError(f"Empty HTML container on {fetch_url}")
        extracted = html_node_to_markdown(container)
        if len(extracted) < 80:
            raise RuntimeError(f"Extracted article content suspiciously short ({len(extracted)} chars) on {fetch_url}")
        body_md = extracted if extracted.startswith("# ") else f"# {title}\n\n{extracted}"

    else:
        raise ValueError(f"Unsupported sync_mode: {target.sync_mode}")

    normalized_body = body_md.replace("\r\n", "\n").strip() + "\n"
    digest_payload = f"{title}\n{target.url}\n{target.category}\n{normalized_body}".encode("utf-8")
    content_sha256 = hashlib.sha256(digest_payload).hexdigest()
    rel_path = url_to_rel_path(target.url, target.category)

    return FetchedDoc(
        rel_path=rel_path,
        title=title,
        source_url=target.url,
        fetch_url=fetch_url,
        category=target.category,
        sync_mode=target.sync_mode,
        body_markdown=normalized_body,
        content_sha256=content_sha256,
    )


def build_local_markdown_file(doc: FetchedDoc, synced_at_utc: str) -> str:
    """Wraps normalized Markdown content with standardized provenance & sync timestamp frontmatter."""
    safe_title = doc.title.replace('"', '\\"')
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
) -> None:
    """Updates bounded auto-generated summary and index blocks in `README.md`."""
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
    readme_path.write_text(content, encoding="utf-8")


def append_changelog(
    changelog_path: Path,
    synced_at_utc: str,
    added: list[str],
    updated: list[str],
    removed: list[dict[str, str]],
    skipped_inactive: list[dict[str, str]],
) -> None:
    """Appends a structured audit entry to `CHANGELOG.md` whenever repository state changes."""
    if not changelog_path.exists():
        header = "# 文档同步与退役模型清理日志 (`CHANGELOG.md`)\n\n本文件由 `scripts/sync_docs.py` 自动维护，记录每次增量新增、内容更新及已下线/已弃用模型文档的自动清除明细。\n\n"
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
            section.append(f"- `{item['rel_path']}` — 清理原因：`{item['reason']}`（原 URL：{item['source_url']}）")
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

    # Insert latest entry right after top header paragraph
    marker = "自动清除明细。\n\n"
    if marker in header:
        idx = header.index(marker) + len(marker)
        new_text = header[:idx] + section_text + header[idx:]
    else:
        new_text = header + "\n" + section_text

    changelog_path.write_text(new_text, encoding="utf-8")


def run_sync(
    config_path: Path,
    manifest_path: Path,
    changelog_path: Path,
    readme_path: Path,
    dry_run: bool = False,
    min_threshold_override: int | None = None,
) -> int:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    policy = config["sync_policy"]
    idx_cfg = config["index_sources"]

    min_threshold = max(
        3,
        int(min_threshold_override if min_threshold_override is not None else policy.get("min_valid_docs_threshold", 30)),
    )
    max_error_ratio = float(policy.get("max_error_ratio", 0.20))

    client = PoliteHttpClient(
        user_agent=policy["user_agent"],
        request_interval=float(policy.get("request_interval_seconds", 0.15)),
        timeout=int(policy.get("timeout_seconds", 25)),
        max_retries=int(policy.get("max_retries", 4)),
        backoff_base=float(policy.get("backoff_base_seconds", 1.5)),
        respect_robots=bool(policy.get("respect_robots_txt", True)),
    )

    logger.info("Step 1/5: Fetching official llms.txt & model deprecation lifecycle tables...")
    try:
        st_llms, final_llms_url, llms_txt = client.get_text(idx_cfg["llms_txt_url"])
        st_dep, _, deprecations_md = client.get_text(idx_cfg["model_deprecations_url"])
        st_ov, _, models_overview_md = client.get_text(idx_cfg["models_overview_url"])
    except Exception as exc:
        raise CircuitBreakerError(f"Upstream index fetch failed, aborting sync & cleanup: {exc}") from exc

    if st_llms != 200 or st_dep != 200 or st_ov != 200:
        raise CircuitBreakerError(
            f"Upstream index returned non-200 status (llms={st_llms}, deprecations={st_dep}, overview={st_ov}); aborting."
        )

    logger.info("Resolved llms.txt canonical index: %s (%d lines)", final_llms_url, len(llms_txt.splitlines()))

    active_slugs, inactive_slugs, lifecycle_records = parse_model_lifecycle(
        deprecations_md=deprecations_md,
        models_overview_md=models_overview_md,
        exclude_retired=bool(policy.get("exclude_retired_models", True)),
        exclude_deprecated=bool(policy.get("exclude_deprecated_models", True)),
    )
    logger.info(
        "Parsed model lifecycle: %d active model slugs, %d retired/deprecated model slugs",
        len(active_slugs),
        len(inactive_slugs),
    )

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

    # Filter out retired / deprecated model-exclusive pages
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
    fetch_errors: list[tuple[str, str]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        future_map = {executor.submit(fetch_single_target, client, t): t for t in active_targets}
        for future in concurrent.futures.as_completed(future_map):
            target = future_map[future]
            try:
                fdoc = future.result()
                fetched_docs[fdoc.rel_path] = fdoc
            except Exception as exc:
                logger.error("Failed to fetch %s: %s", target.url, exc)
                fetch_errors.append((target.url, str(exc)))

    total_attempted = len(active_targets)
    valid_count = len(fetched_docs)
    error_ratio = (len(fetch_errors) / total_attempted) if total_attempted else 1.0

    logger.info(
        "Step 4/5: Validating circuit-breaker safety thresholds (valid=%d, min_required=%d, errors=%d, error_ratio=%.2f%%)...",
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
            f"[CIRCUIT BREAKER] Upstream fetch error ratio ({error_ratio:.1%}) exceeded max allowed ({max_error_ratio:.1%}). "
            "Aborting cleanup to prevent accidental deletion during partial upstream outage."
        )

    # Load previous manifest if present
    prev_manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            prev_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            prev_manifest = {}
    prev_docs: dict[str, dict[str, Any]] = prev_manifest.get("documents", {})

    synced_at_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    added_paths: list[str] = []
    updated_paths: list[str] = []
    unchanged_paths: list[str] = []
    removed_entries: list[dict[str, str]] = []
    next_manifest_docs: dict[str, dict[str, Any]] = {}

    # Write new or updated docs; preserve unchanged files untouched for git idempotency
    for rel_path in sorted(fetched_docs.keys()):
        doc = fetched_docs[rel_path]
        abs_path = REPO_ROOT / rel_path
        prev_entry = prev_docs.get(rel_path)

        if prev_entry and prev_entry.get("content_sha256") == doc.content_sha256 and abs_path.exists():
            unchanged_paths.append(rel_path)
            next_manifest_docs[rel_path] = prev_entry
        else:
            if prev_entry is None:
                added_paths.append(rel_path)
            else:
                updated_paths.append(rel_path)

            if not dry_run:
                abs_path.parent.mkdir(parents=True, exist_ok=True)
                abs_path.write_text(build_local_markdown_file(doc, synced_at_utc), encoding="utf-8")

            next_manifest_docs[rel_path] = {
                "rel_path": rel_path,
                "title": doc.title,
                "source_url": doc.source_url,
                "fetch_url": doc.fetch_url,
                "category": doc.category,
                "sync_mode": doc.sync_mode,
                "content_sha256": doc.content_sha256,
                "last_synced_utc": synced_at_utc,
            }

    # Identify stale docs from previous manifest OR untracked orphan .md files in docs/
    candidate_stale_paths: dict[str, str] = {
        rp: str(meta.get("source_url", "")) for rp, meta in prev_docs.items() if rp not in fetched_docs
    }
    if DOCS_DIR.exists():
        for existing_md in DOCS_DIR.rglob("*.md"):
            rp = existing_md.relative_to(REPO_ROOT).as_posix()
            if rp not in fetched_docs and rp not in candidate_stale_paths:
                # Extract source_url from frontmatter if available
                fm, _ = parse_markdown_frontmatter(existing_md.read_text(encoding="utf-8", errors="replace"))
                candidate_stale_paths[rp] = str(fm.get("source_url", "local_orphan"))

    for stale_rp, stale_url in sorted(candidate_stale_paths.items()):
        hit = match_inactive_model_target(stale_url or stale_rp, active_slugs, inactive_slugs)
        if hit is not None:
            reason = f"retired_or_deprecated_model:{hit[0]}({hit[1]})"
        else:
            reason = "removed_upstream_or_delisted"

        removed_entries.append({"rel_path": stale_rp, "source_url": stale_url, "reason": reason})
        stale_abs = REPO_ROOT / stale_rp
        logger.info("Purging stale/retired local doc: %s (reason=%s, dry_run=%s)", stale_rp, reason, dry_run)
        if not dry_run and stale_abs.exists():
            stale_abs.unlink()

    has_repo_changes = bool(added_paths or updated_paths or removed_entries or not manifest_path.exists())
    prev_skipped_urls = [x.get("url") for x in prev_manifest.get("skipped_inactive_model_pages", [])]
    curr_skipped_urls = [x.get("url") for x in skipped_inactive]
    if prev_skipped_urls != curr_skipped_urls:
        has_repo_changes = True

    logger.info(
        "Step 5/5: Sync summary -> added=%d, updated=%d, unchanged=%d, purged=%d, dry_run=%s",
        len(added_paths),
        len(updated_paths),
        len(unchanged_paths),
        len(removed_entries),
        dry_run,
    )

    if dry_run:
        logger.info("Dry-run complete. No files were written or deleted.")
        return 0

    if not has_repo_changes:
        logger.info("Repository documentation is already 100%% up-to-date. Leaving manifest/README untouched.")
        return 0

    manifest_payload = {
        "schema_version": "1.0",
        "last_updated_utc": synced_at_utc,
        "canonical_llms_txt": final_llms_url,
        "summary": {
            "total_synced_docs": len(next_manifest_docs),
            "reference_portals_count": len(reference_portals),
            "added_in_last_sync": len(added_paths),
            "updated_in_last_sync": len(updated_paths),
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
    manifest_path.write_text(json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if added_paths or updated_paths or removed_entries:
        append_changelog(
            changelog_path=changelog_path,
            synced_at_utc=synced_at_utc,
            added=added_paths,
            updated=updated_paths,
            removed=removed_entries,
            skipped_inactive=skipped_inactive,
        )

    update_readme_index(
        readme_path=readme_path,
        docs_by_path=next_manifest_docs,
        skipped_inactive=skipped_inactive,
        reference_portals=reference_portals,
        synced_at_utc=synced_at_utc,
    )
    logger.info("Successfully updated manifest.json, CHANGELOG.md, and README.md.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sync official Anthropic Claude prompt engineering docs and prune retired model archives."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to seed_sources.json")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH, help="Path to manifest.json")
    parser.add_argument("--changelog", type=Path, default=DEFAULT_CHANGELOG_PATH, help="Path to CHANGELOG.md")
    parser.add_argument("--readme", type=Path, default=DEFAULT_README_PATH, help="Path to README.md")
    parser.add_argument("--dry-run", action="store_true", help="Verify discovery, fetching, and pruning without modifying disk")
    parser.add_argument(
        "--min-valid-docs",
        type=int,
        default=None,
        help="Override minimum valid document count circuit-breaker threshold (minimum floor: 3)",
    )
    args = parser.parse_args()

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
        return 2
    except Exception as exc:
        logger.exception("Unhandled fatal error during documentation sync: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
