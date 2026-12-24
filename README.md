# Claude Prompt Engineering & Context Optimization Docs Tracker

Automated daily synchronization, archiving, and lifecycle hygiene tracker for official **Anthropic (Claude)** documentation covering **Prompt Engineering**, **Adaptive & Extended Thinking**, **Context Engineering**, and **Agent / Tool-Use Prompting**.

---

## Overview & Key Features

1. **Dual-Index Discovery & Async HTTP/2 Transport**:
   - Discovers and syncs pages concurrently from Anthropic's official [`https://docs.anthropic.com/llms.txt`](https://docs.anthropic.com/llms.txt) (`https://platform.claude.com/llms.txt`) and [`sitemap.xml`](https://platform.claude.com/sitemap.xml), native `.md` endpoints, Claude Cookbook recipes, Anthropic Engineering & Research articles, and official `anthropics/*` GitHub tutorial repositories.
   - Powered by `httpx.AsyncClient(http2=True)` with bounded `asyncio.Semaphore` concurrency, `Accept-Encoding: zstd, br, gzip, deflate`, 4-tier granular timeouts (`connect`, `read`, `write`, `pool`), adaptive EWMA RTT / `429` congestion control, RFC 9110 `Retry-After` compliance, and strict hop-by-hop `robots.txt` + SSRF enforcement.

2. **Dual Retired & Deprecated Model Pruning**:
   - **Pre-fetch Lifecycle Filtering**: Dynamically parses [`model-deprecations.md`](https://platform.claude.com/docs/en/about-claude/model-deprecations) and [`models/overview.md`](https://platform.claude.com/docs/en/models/overview) on every run to extract `Retired` and `Deprecated` model identifiers (normalizing slugs across Claude 1/2/3/4/5 naming schemes with pre-compiled token-boundary matching) and skips legacy model-exclusive archive pages.
   - **Manifest-Driven Stale Cleanup**: Compares the active documentation set against [`manifest.json`](manifest.json), automatically deleting local `.md` files belonging to newly retired models or delisted upstream pages while logging every removal in [`CHANGELOG.md`](CHANGELOG.md).

3. **Zero-Trust Guards: Anti-Soft-200, Schema Contracts & Multi-Level Circuit Breakers**:
   - Validates `seed_sources.json` and `manifest.json` via strict **Pydantic v2** contracts (blocking path traversal, symlink escapes, and CRLF header injection in cached `ETag` / `Last-Modified` tokens).
   - Automatically detects and rejects **Soft-200** upstream anomalies (Next.js `id="__next_error__"` pages, SPA fallback shells, WAF/login gates, and truncated stubs), preserving last-known-good local archives instead of overwriting or purging them.
   - Enforces both per-domain consecutive-failure circuit breakers and global deletion-protection circuit breakers (`min_valid_docs_threshold >= 30`, `max_error_ratio <= 20%`).

4. **Idempotent Daily GitHub Actions Workflow & Observability**:
   - Runs automatically at **20:00 UTC daily** (`04:00` UTC+8, `cron: '0 20 * * *'`) with an offline `pytest` gate and manual `workflow_dispatch` support (`dry_run` mode).
   - Persists `ETag` / `Last-Modified` conditional headers (`304 Not Modified`) and SHA-256 content digests so unchanged upstream pages produce zero noisy commits, while emitting P50/P95 latency and throughput telemetry to `$GITHUB_STEP_SUMMARY`.

---

## Repository Structure

```text
claude-prompt-docs-tracker/
├── .github/workflows/
│   └── daily_sync.yml          # Scheduled (0 20 * * *) + manual workflow_dispatch pipeline
├── config/
│   └── seed_sources.json       # Seed URLs, llms.txt/sitemap discovery regexes & safety policy
├── docs/                       # Synchronized Markdown docs with provenance YAML frontmatter
│   ├── 01-prompt-engineering/  # Core prompting principles, structured outputs, system prompts & use cases
│   ├── 02-models-and-thinking/ # Model-specific prompting guides, migrations, thinking & guardrails
│   ├── 03-context-and-agents/  # Context engineering, compaction, prompt caching, tool use & Agent Skills
│   └── 04-tools-and-tutorials/ # Evaluations, metaprompt recipes, Console guides & tutorial repositories
├── scripts/
│   ├── sync_docs.py            # Async orchestration, Soft-200 guard, lifecycle pruner & CLI entrypoint
│   ├── http_client.py          # HTTP/2 client, SSRF/redirect/robots guards, adaptive rate limiter & redaction
│   └── schemas.py              # Strict Pydantic v2 contracts & structured exception hierarchy
├── tests/
│   ├── fixtures/               # Static fixtures (Markdown, UTF-8 HTML, Soft-200 shell, deprecations, malicious manifest)
│   └── test_sync_docs.py       # Offline pytest suite covering AppSec, Soft-200, HTTP/2, 304 cache & idempotency
├── CHANGELOG.md                # Audit log of added, updated, and pruned documentation files
├── INITIAL_LINKS.md            # Curated reference table of verified official links and section anchors
├── README.md                   # Project documentation and live synchronized document index
├── manifest.json               # State manifest tracking SHA-256 digests, ETags, URLs & model snapshots
├── pyproject.toml              # Pytest configuration
└── requirements.txt            # Pinned Python runtime & test dependencies
```

---

## Local Usage

```bash
# 1. Install pinned dependencies
pip install -r requirements.txt

# 2. Run offline security & regression unit tests
pytest -v

# 3. Run a read-only verification dry-run (no files written or deleted)
python scripts/sync_docs.py --dry-run

# 4. Run a full incremental sync and retired-model cleanup
python scripts/sync_docs.py
```

---

## Latest Sync Summary

<!-- SYNC_STATS_START -->
- **Last Synced (UTC)**: `2026-12-24T00:00:46Z`
- **Active Local Markdown Docs**: **176** (across 4 categories)
- **Interactive Reference Portals (Direct Links)**: **6**
- **Skipped Retired / Deprecated Model Pages**: **10**
<!-- SYNC_STATS_END -->

For the complete curated directory (including deep-link methodology anchors and interactive web portals such as Claude Console Playground, Claude Academy, Google Colab, and Google Sheets tutorials), see [`INITIAL_LINKS.md`](INITIAL_LINKS.md).

---

## Synchronized Documentation Index

<!-- SYNC_INDEX_START -->

### Category 1: Prompt Engineering Core Methodology & System Prompts (31 docs)

| Local Archive | Official Source URL |
| :--- | :--- |
| [Commerce agent](docs/01-prompt-engineering/about-claude__use-case-guides__commerce-agents.md) | [https://platform.claude.com/docs/en/about-claude/use-case-guides/commerce-agents](https://platform.claude.com/docs/en/about-claude/use-case-guides/commerce-agents) |
| [Content moderation](docs/01-prompt-engineering/about-claude__use-case-guides__content-moderation.md) | [https://platform.claude.com/docs/en/about-claude/use-case-guides/content-moderation](https://platform.claude.com/docs/en/about-claude/use-case-guides/content-moderation) |
| [Customer support agent](docs/01-prompt-engineering/about-claude__use-case-guides__customer-support-chat.md) | [https://platform.claude.com/docs/en/about-claude/use-case-guides/customer-support-chat](https://platform.claude.com/docs/en/about-claude/use-case-guides/customer-support-chat) |
| [Legal summarization](docs/01-prompt-engineering/about-claude__use-case-guides__legal-summarization.md) | [https://platform.claude.com/docs/en/about-claude/use-case-guides/legal-summarization](https://platform.claude.com/docs/en/about-claude/use-case-guides/legal-summarization) |
| [Guides to common use cases](docs/01-prompt-engineering/about-claude__use-case-guides__overview.md) | [https://platform.claude.com/docs/en/about-claude/use-case-guides/overview](https://platform.claude.com/docs/en/about-claude/use-case-guides/overview) |
| [Ticket routing](docs/01-prompt-engineering/about-claude__use-case-guides__ticket-routing.md) | [https://platform.claude.com/docs/en/about-claude/use-case-guides/ticket-routing](https://platform.claude.com/docs/en/about-claude/use-case-guides/ticket-routing) |
| [Prompt engineering for business performance](docs/01-prompt-engineering/anthropic__news__prompt-engineering-for-business-performance.md) | [https://www.anthropic.com/news/prompt-engineering-for-business-performance](https://www.anthropic.com/news/prompt-engineering-for-business-performance) |
| [Prompt engineering for Claude's long context window](docs/01-prompt-engineering/anthropic__news__prompting-long-context.md) | [https://www.anthropic.com/news/prompting-long-context](https://www.anthropic.com/news/prompting-long-context) |
| [Multilingual support](docs/01-prompt-engineering/build-with-claude__multilingual-support.md) | [https://platform.claude.com/docs/en/build-with-claude/multilingual-support](https://platform.claude.com/docs/en/build-with-claude/multilingual-support) |
| [Prompting best practices](docs/01-prompt-engineering/build-with-claude__prompt-engineering__claude-prompting-best-practices.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices) |
| [Prompt engineering overview](docs/01-prompt-engineering/build-with-claude__prompt-engineering__overview.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview) |
| [Structured outputs](docs/01-prompt-engineering/build-with-claude__structured-outputs.md) | [https://platform.claude.com/docs/en/build-with-claude/structured-outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) |
| [Using the Messages API](docs/01-prompt-engineering/build-with-claude__working-with-messages.md) | [https://platform.claude.com/docs/en/build-with-claude/working-with-messages](https://platform.claude.com/docs/en/build-with-claude/working-with-messages) |
| [Best practices for prompt engineering for 2026](docs/01-prompt-engineering/claude__resources__articles__best-practices-for-prompt-engineering.md) | [https://claude.com/resources/articles/best-practices-for-prompt-engineering](https://claude.com/resources/articles/best-practices-for-prompt-engineering) |
| [Frontend Aesthetics: A Prompting Guide](docs/01-prompt-engineering/cookbook__coding-prompting-for-frontend-aesthetics.md) | [https://platform.claude.com/cookbook/coding-prompting-for-frontend-aesthetics](https://platform.claude.com/cookbook/coding-prompting-for-frontend-aesthetics) |
| [Claude Fable 5.1 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-fable-5-1.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5-1](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5-1) |
| [Claude Fable 5.2 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-fable-5-2.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5-2](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5-2) |
| [Claude Fable 5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-fable-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5) |
| [Claude Haiku 4.5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-haiku-4-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-haiku-4-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-haiku-4-5) |
| [Claude Haiku 5.5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-haiku-5-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-haiku-5-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-haiku-5-5) |
| [Claude Opus 4.6 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-4-6.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-6](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-6) |
| [Claude Opus 4.7 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-4-7.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-7](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-7) |
| [Claude Opus 4.8 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-4-8.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-8](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-8) |
| [Claude Opus 5.5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-5-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-5-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-5-5) |
| [Claude Opus 5.6 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-5-6.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-5-6](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-5-6) |
| [Claude Opus 5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-5) |
| [Claude Sonnet 4.6 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-sonnet-4-6.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-4-6](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-4-6) |
| [Claude Sonnet 5.5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-sonnet-5-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-5-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-5-5) |
| [Claude Sonnet 5.6 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-sonnet-5-6.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-5-6](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-5-6) |
| [Claude Sonnet 5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-sonnet-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-5) |
| [System prompts](docs/01-prompt-engineering/release-notes__system-prompts__overview.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/overview](https://platform.claude.com/docs/en/release-notes/system-prompts/overview) |

### Category 2: Model-Specific Prompting, Adaptive/Extended Thinking & Guardrails (40 docs)

| Local Archive | Official Source URL |
| :--- | :--- |
| [Model deprecations](docs/02-models-and-thinking/about-claude__model-deprecations.md) | [https://platform.claude.com/docs/en/about-claude/model-deprecations](https://platform.claude.com/docs/en/about-claude/model-deprecations) |
| [Migration guides](docs/02-models-and-thinking/about-claude__models__migration-guide.md) | [https://platform.claude.com/docs/en/about-claude/models/migration-guide](https://platform.claude.com/docs/en/about-claude/models/migration-guide) |
| [Claude’s extended thinking](docs/02-models-and-thinking/anthropic__news__visible-extended-thinking.md) | [https://www.anthropic.com/news/visible-extended-thinking](https://www.anthropic.com/news/visible-extended-thinking) |
| [Per-message effort](docs/02-models-and-thinking/build-with-claude__effort-per-message.md) | [https://platform.claude.com/docs/en/build-with-claude/effort-per-message](https://platform.claude.com/docs/en/build-with-claude/effort-per-message) |
| [Effort](docs/02-models-and-thinking/build-with-claude__effort.md) | [https://platform.claude.com/docs/en/build-with-claude/effort](https://platform.claude.com/docs/en/build-with-claude/effort) |
| [Extended thinking](docs/02-models-and-thinking/build-with-claude__extended-thinking.md) | [https://platform.claude.com/docs/en/build-with-claude/extended-thinking](https://platform.claude.com/docs/en/build-with-claude/extended-thinking) |
| [Stop reasons and fallback](docs/02-models-and-thinking/build-with-claude__handling-stop-reasons.md) | [https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons) |
| [Build an orchestration mode](docs/02-models-and-thinking/build-with-claude__mid-conversation-effort-example.md) | [https://platform.claude.com/docs/en/build-with-claude/mid-conversation-effort-example](https://platform.claude.com/docs/en/build-with-claude/mid-conversation-effort-example) |
| [Preserved thinking](docs/02-models-and-thinking/build-with-claude__preserved-thinking.md) | [https://platform.claude.com/docs/en/build-with-claude/preserved-thinking](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking) |
| [Change tools or instructions without failing the prefix check](docs/02-models-and-thinking/build-with-claude__preserved-thinking__change-tools-or-instructions.md) | [https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/change-tools-or-instructions](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/change-tools-or-instructions) |
| [Fix a thinking block bound to a different conversation](docs/02-models-and-thinking/build-with-claude__preserved-thinking__fix-bound-to-a-different-conversation.md) | [https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/fix-bound-to-a-different-conversation](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/fix-bound-to-a-different-conversation) |
| [Prefix checks on thinking blocks](docs/02-models-and-thinking/build-with-claude__preserved-thinking__prefix-checks.md) | [https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/prefix-checks](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/prefix-checks) |
| [Prompting Claude Fable 5.1](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-fable-5-1.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5-1](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5-1) |
| [Prompting Claude Fable 5.2](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-fable-5-2.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5-2](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5-2) |
| [Prompting Claude Fable 5](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-fable-5.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5) |
| [Prompting Claude Haiku 5.5](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-haiku-5-5.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-haiku-5-5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-haiku-5-5) |
| [Prompting Claude Opus 4.8](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-opus-4-8.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-4-8](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-4-8) |
| [Prompting Claude Opus 5.5](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-opus-5-5.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5-5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5-5) |
| [Prompting Claude Opus 5.6](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-opus-5-6.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5-6](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5-6) |
| [Prompting Claude Opus 5](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-opus-5.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5) |
| [Prompting Claude Sonnet 5.5](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-sonnet-5-5.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5-5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5-5) |
| [Prompting Claude Sonnet 5.6](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-sonnet-5-6.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5-6](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5-6) |
| [Prompting Claude Sonnet 5](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-sonnet-5.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5) |
| [Refusals and fallback](docs/02-models-and-thinking/build-with-claude__refusals-and-fallback.md) | [https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback) |
| [Adaptive thinking](docs/02-models-and-thinking/build-with-claude__thinking-steering-and-cost.md) | [https://platform.claude.com/docs/en/build-with-claude/thinking-steering-and-cost](https://platform.claude.com/docs/en/build-with-claude/thinking-steering-and-cost) |
| [Build an agent that thinks across tool calls](docs/02-models-and-thinking/build-with-claude__thinking-tool-workflows.md) | [https://platform.claude.com/docs/en/build-with-claude/thinking-tool-workflows](https://platform.claude.com/docs/en/build-with-claude/thinking-tool-workflows) |
| [Thinking troubleshooting](docs/02-models-and-thinking/build-with-claude__thinking-troubleshooting.md) | [https://platform.claude.com/docs/en/build-with-claude/thinking-troubleshooting](https://platform.claude.com/docs/en/build-with-claude/thinking-troubleshooting) |
| [Thinking](docs/02-models-and-thinking/build-with-claude__thinking.md) | [https://platform.claude.com/docs/en/build-with-claude/thinking](https://platform.claude.com/docs/en/build-with-claude/thinking) |
| [Extended Thinking with Tool Use](docs/02-models-and-thinking/cookbook__extended-thinking-extended-thinking-with-tool-use.md) | [https://platform.claude.com/cookbook/extended-thinking-extended-thinking-with-tool-use](https://platform.claude.com/cookbook/extended-thinking-extended-thinking-with-tool-use) |
| [Extended Thinking](docs/02-models-and-thinking/cookbook__extended-thinking-extended-thinking.md) | [https://platform.claude.com/cookbook/extended-thinking-extended-thinking](https://platform.claude.com/cookbook/extended-thinking-extended-thinking) |
| [Claude Fable 5.2 and Claude Mythos 5.2 migration guide](docs/02-models-and-thinking/models__fable-5-2__migration-guide.md) | [https://platform.claude.com/docs/en/models/fable-5-2/migration-guide](https://platform.claude.com/docs/en/models/fable-5-2/migration-guide) |
| [Claude Haiku 5.5 migration guide](docs/02-models-and-thinking/models__haiku-5-5__migration-guide.md) | [https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide](https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide) |
| [Claude Opus 5.6 migration guide](docs/02-models-and-thinking/models__opus-5-5__migration-guide.md) | [https://platform.claude.com/docs/en/models/opus-5-5/migration-guide](https://platform.claude.com/docs/en/models/opus-5-5/migration-guide) |
| [Claude Sonnet 5.6 migration guide](docs/02-models-and-thinking/models__sonnet-5-5__migration-guide.md) | [https://platform.claude.com/docs/en/models/sonnet-5-5/migration-guide](https://platform.claude.com/docs/en/models/sonnet-5-5/migration-guide) |
| [Streaming refusals](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__handle-streaming-refusals.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/handle-streaming-refusals](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/handle-streaming-refusals) |
| [Increase output consistency](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__increase-consistency.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/increase-consistency](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/increase-consistency) |
| [Mitigate jailbreaks and prompt injections](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__mitigate-jailbreaks.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/mitigate-jailbreaks](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/mitigate-jailbreaks) |
| [Reduce hallucinations](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__reduce-hallucinations.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-hallucinations](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-hallucinations) |
| [Reducing latency](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__reduce-latency.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-latency](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-latency) |
| [Reduce prompt leak](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__reduce-prompt-leak.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-prompt-leak](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-prompt-leak) |

### Category 3: Context Engineering, Prompt Caching, Agents & Tool Use (86 docs)

| Local Archive | Official Source URL |
| :--- | :--- |
| [Skill authoring best practices](docs/03-context-and-agents/agents-and-tools__agent-skills__best-practices.md) | [https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices) |
| [Claude API skill](docs/03-context-and-agents/agents-and-tools__agent-skills__claude-api-skill.md) | [https://platform.claude.com/docs/en/agents-and-tools/agent-skills/claude-api-skill](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/claude-api-skill) |
| [Skills for enterprise](docs/03-context-and-agents/agents-and-tools__agent-skills__enterprise.md) | [https://platform.claude.com/docs/en/agents-and-tools/agent-skills/enterprise](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/enterprise) |
| [Agent Skills](docs/03-context-and-agents/agents-and-tools__agent-skills__overview.md) | [https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview) |
| [Get started with Agent Skills in the API](docs/03-context-and-agents/agents-and-tools__agent-skills__quickstart.md) | [https://platform.claude.com/docs/en/agents-and-tools/agent-skills/quickstart](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/quickstart) |
| [MCP connector](docs/03-context-and-agents/agents-and-tools__mcp-connector.md) | [https://platform.claude.com/docs/en/agents-and-tools/mcp-connector](https://platform.claude.com/docs/en/agents-and-tools/mcp-connector) |
| [Remote MCP servers](docs/03-context-and-agents/agents-and-tools__remote-mcp-servers.md) | [https://platform.claude.com/docs/en/agents-and-tools/remote-mcp-servers](https://platform.claude.com/docs/en/agents-and-tools/remote-mcp-servers) |
| [Advisor tool](docs/03-context-and-agents/agents-and-tools__tool-use__advisor-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/advisor-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/advisor-tool) |
| [Async tool errors](docs/03-context-and-agents/agents-and-tools__tool-use__async-tool-errors.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/async-tool-errors](https://platform.claude.com/docs/en/agents-and-tools/tool-use/async-tool-errors) |
| [Build an async tool loop](docs/03-context-and-agents/agents-and-tools__tool-use__async-tool-loop.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/async-tool-loop](https://platform.claude.com/docs/en/agents-and-tools/tool-use/async-tool-loop) |
| [Async tools with other features](docs/03-context-and-agents/agents-and-tools__tool-use__async-tools-with-other-features.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/async-tools-with-other-features](https://platform.claude.com/docs/en/agents-and-tools/tool-use/async-tools-with-other-features) |
| [Async tools](docs/03-context-and-agents/agents-and-tools__tool-use__async-tools.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/async-tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/async-tools) |
| [Bash tool](docs/03-context-and-agents/agents-and-tools__tool-use__bash-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/bash-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/bash-tool) |
| [Browser and computer use with the SDK toolsets](docs/03-context-and-agents/agents-and-tools__tool-use__browser-use-sdk.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/browser-use-sdk](https://platform.claude.com/docs/en/agents-and-tools/tool-use/browser-use-sdk) |
| [Browser use tool](docs/03-context-and-agents/agents-and-tools__tool-use__browser-use-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/browser-use-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/browser-use-tool) |
| [Tutorial: Build a tool-using agent](docs/03-context-and-agents/agents-and-tools__tool-use__build-a-tool-using-agent.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/build-a-tool-using-agent](https://platform.claude.com/docs/en/agents-and-tools/tool-use/build-a-tool-using-agent) |
| [Code execution tool](docs/03-context-and-agents/agents-and-tools__tool-use__code-execution-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/code-execution-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/code-execution-tool) |
| [Computer use tool](docs/03-context-and-agents/agents-and-tools__tool-use__computer-use-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool) |
| [Define tools](docs/03-context-and-agents/agents-and-tools__tool-use__define-tools.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools) |
| [Fine-grained tool streaming](docs/03-context-and-agents/agents-and-tools__tool-use__fine-grained-tool-streaming.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/fine-grained-tool-streaming](https://platform.claude.com/docs/en/agents-and-tools/tool-use/fine-grained-tool-streaming) |
| [Handle async tool output safely](docs/03-context-and-agents/agents-and-tools__tool-use__handle-async-tool-output-safely.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-async-tool-output-safely](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-async-tool-output-safely) |
| [Handle tool calls](docs/03-context-and-agents/agents-and-tools__tool-use__handle-tool-calls.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls) |
| [How tool use works](docs/03-context-and-agents/agents-and-tools__tool-use__how-tool-use-works.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/how-tool-use-works](https://platform.claude.com/docs/en/agents-and-tools/tool-use/how-tool-use-works) |
| [Make tool calls async](docs/03-context-and-agents/agents-and-tools__tool-use__make-tool-calls-async.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/make-tool-calls-async](https://platform.claude.com/docs/en/agents-and-tools/tool-use/make-tool-calls-async) |
| [Manage async tool calls](docs/03-context-and-agents/agents-and-tools__tool-use__manage-async-tool-calls.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/manage-async-tool-calls](https://platform.claude.com/docs/en/agents-and-tools/tool-use/manage-async-tool-calls) |
| [Manage tool context](docs/03-context-and-agents/agents-and-tools__tool-use__manage-tool-context.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/manage-tool-context](https://platform.claude.com/docs/en/agents-and-tools/tool-use/manage-tool-context) |
| [Memory tool](docs/03-context-and-agents/agents-and-tools__tool-use__memory-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool) |
| [Tool use with Claude](docs/03-context-and-agents/agents-and-tools__tool-use__overview.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview) |
| [Parallel tool use](docs/03-context-and-agents/agents-and-tools__tool-use__parallel-tool-use.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/parallel-tool-use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/parallel-tool-use) |
| [Programmatic tool calling](docs/03-context-and-agents/agents-and-tools__tool-use__programmatic-tool-calling.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/programmatic-tool-calling](https://platform.claude.com/docs/en/agents-and-tools/tool-use/programmatic-tool-calling) |
| [Server tools](docs/03-context-and-agents/agents-and-tools__tool-use__server-tools.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/server-tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/server-tools) |
| [Strict tool use](docs/03-context-and-agents/agents-and-tools__tool-use__strict-tool-use.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/strict-tool-use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/strict-tool-use) |
| [Text editor tool](docs/03-context-and-agents/agents-and-tools__tool-use__text-editor-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/text-editor-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/text-editor-tool) |
| [Tool combinations](docs/03-context-and-agents/agents-and-tools__tool-use__tool-combinations.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-combinations](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-combinations) |
| [Tool reference](docs/03-context-and-agents/agents-and-tools__tool-use__tool-reference.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-reference](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-reference) |
| [Tool runner (SDK)](docs/03-context-and-agents/agents-and-tools__tool-use__tool-runner.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-runner](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-runner) |
| [Tool search tool](docs/03-context-and-agents/agents-and-tools__tool-use__tool-search-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool) |
| [Tool use with prompt caching](docs/03-context-and-agents/agents-and-tools__tool-use__tool-use-with-prompt-caching.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-use-with-prompt-caching](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-use-with-prompt-caching) |
| [Troubleshooting tool use](docs/03-context-and-agents/agents-and-tools__tool-use__troubleshooting-tool-use.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/troubleshooting-tool-use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/troubleshooting-tool-use) |
| [Web fetch tool](docs/03-context-and-agents/agents-and-tools__tool-use__web-fetch-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-fetch-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-fetch-tool) |
| [Web search tool](docs/03-context-and-agents/agents-and-tools__tool-use__web-search-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool) |
| [Introducing advanced tool use on the Claude Developer Platform](docs/03-context-and-agents/anthropic__research__advanced-tool-use.md) | [https://www.anthropic.com/research/advanced-tool-use](https://www.anthropic.com/research/advanced-tool-use) |
| [Building effective agents](docs/03-context-and-agents/anthropic__research__building-effective-agents.md) | [https://www.anthropic.com/research/building-effective-agents](https://www.anthropic.com/research/building-effective-agents) |
| [The "think" tool : Enabling Claude to stop and think in complex tool use situations](docs/03-context-and-agents/anthropic__research__claude-think-tool.md) | [https://www.anthropic.com/research/claude-think-tool](https://www.anthropic.com/research/claude-think-tool) |
| [The components of agent memory](docs/03-context-and-agents/anthropic__research__components-of-agent-memory.md) | [https://www.anthropic.com/research/components-of-agent-memory](https://www.anthropic.com/research/components-of-agent-memory) |
| [Introducing Contextual Retrieval](docs/03-context-and-agents/anthropic__research__contextual-retrieval.md) | [https://www.anthropic.com/research/contextual-retrieval](https://www.anthropic.com/research/contextual-retrieval) |
| [Effective context engineering for AI agents](docs/03-context-and-agents/anthropic__research__effective-context-engineering-for-ai-agents.md) | [https://www.anthropic.com/research/effective-context-engineering-for-ai-agents](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents) |
| [Effective harnesses for long-running agents](docs/03-context-and-agents/anthropic__research__effective-harnesses-for-long-running-agents.md) | [https://www.anthropic.com/research/effective-harnesses-for-long-running-agents](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents) |
| [Equipping agents for the real world with Agent Skills](docs/03-context-and-agents/anthropic__research__equipping-agents-for-the-real-world-with-agent-skills.md) | [https://www.anthropic.com/research/equipping-agents-for-the-real-world-with-agent-skills](https://www.anthropic.com/research/equipping-agents-for-the-real-world-with-agent-skills) |
| [How we built our multi-agent research system](docs/03-context-and-agents/anthropic__research__multi-agent-research-system.md) | [https://www.anthropic.com/research/multi-agent-research-system](https://www.anthropic.com/research/multi-agent-research-system) |
| [Writing effective tools for agents — with agents](docs/03-context-and-agents/anthropic__research__writing-tools-for-agents.md) | [https://www.anthropic.com/research/writing-tools-for-agents](https://www.anthropic.com/research/writing-tools-for-agents) |
| [Cache diagnostics](docs/03-context-and-agents/build-with-claude__cache-diagnostics.md) | [https://platform.claude.com/docs/en/build-with-claude/cache-diagnostics](https://platform.claude.com/docs/en/build-with-claude/cache-diagnostics) |
| [Citations](docs/03-context-and-agents/build-with-claude__citations.md) | [https://platform.claude.com/docs/en/build-with-claude/citations](https://platform.claude.com/docs/en/build-with-claude/citations) |
| [Compaction in the background](docs/03-context-and-agents/build-with-claude__compaction-background.md) | [https://platform.claude.com/docs/en/build-with-claude/compaction-background](https://platform.claude.com/docs/en/build-with-claude/compaction-background) |
| [Compaction that keeps recent turns](docs/03-context-and-agents/build-with-claude__compaction-keep-recent-turns.md) | [https://platform.claude.com/docs/en/build-with-claude/compaction-keep-recent-turns](https://platform.claude.com/docs/en/build-with-claude/compaction-keep-recent-turns) |
| [Compaction on demand](docs/03-context-and-agents/build-with-claude__compaction-on-demand.md) | [https://platform.claude.com/docs/en/build-with-claude/compaction-on-demand](https://platform.claude.com/docs/en/build-with-claude/compaction-on-demand) |
| [Compaction and preserved thinking](docs/03-context-and-agents/build-with-claude__compaction-thinking-blocks.md) | [https://platform.claude.com/docs/en/build-with-claude/compaction-thinking-blocks](https://platform.claude.com/docs/en/build-with-claude/compaction-thinking-blocks) |
| [Compaction at a token threshold](docs/03-context-and-agents/build-with-claude__compaction-threshold.md) | [https://platform.claude.com/docs/en/build-with-claude/compaction-threshold](https://platform.claude.com/docs/en/build-with-claude/compaction-threshold) |
| [Compaction overview](docs/03-context-and-agents/build-with-claude__compaction.md) | [https://platform.claude.com/docs/en/build-with-claude/compaction](https://platform.claude.com/docs/en/build-with-claude/compaction) |
| [Context editing](docs/03-context-and-agents/build-with-claude__context-editing.md) | [https://platform.claude.com/docs/en/build-with-claude/context-editing](https://platform.claude.com/docs/en/build-with-claude/context-editing) |
| [Context windows](docs/03-context-and-agents/build-with-claude__context-windows.md) | [https://platform.claude.com/docs/en/build-with-claude/context-windows](https://platform.claude.com/docs/en/build-with-claude/context-windows) |
| [Mid-conversation system messages and tool changes](docs/03-context-and-agents/build-with-claude__mid-conversation-system-messages.md) | [https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages](https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages) |
| [Prompt caching](docs/03-context-and-agents/build-with-claude__prompt-caching.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) |
| [Search results](docs/03-context-and-agents/build-with-claude__search-results.md) | [https://platform.claude.com/docs/en/build-with-claude/search-results](https://platform.claude.com/docs/en/build-with-claude/search-results) |
| [Using Agent Skills with the API](docs/03-context-and-agents/build-with-claude__skills-guide.md) | [https://platform.claude.com/docs/en/build-with-claude/skills-guide](https://platform.claude.com/docs/en/build-with-claude/skills-guide) |
| [Task budgets](docs/03-context-and-agents/build-with-claude__task-budgets.md) | [https://platform.claude.com/docs/en/build-with-claude/task-budgets](https://platform.claude.com/docs/en/build-with-claude/task-budgets) |
| [Token counting](docs/03-context-and-agents/build-with-claude__token-counting.md) | [https://platform.claude.com/docs/en/build-with-claude/token-counting](https://platform.claude.com/docs/en/build-with-claude/token-counting) |
| [1M context is now generally available for Opus 4.6 and Sonnet 4.6](docs/03-context-and-agents/claude__resources__articles__1m-context-ga.md) | [https://claude.com/resources/articles/1m-context-ga](https://claude.com/resources/articles/1m-context-ga) |
| [Managing context on the Claude Developer Platform](docs/03-context-and-agents/claude__resources__articles__context-management.md) | [https://claude.com/resources/articles/context-management](https://claude.com/resources/articles/context-management) |
| [Improving frontend design through Skills](docs/03-context-and-agents/claude__resources__articles__improving-frontend-design-through-skills.md) | [https://claude.com/resources/articles/improving-frontend-design-through-skills](https://claude.com/resources/articles/improving-frontend-design-through-skills) |
| [Prompt caching with Claude](docs/03-context-and-agents/claude__resources__articles__prompt-caching.md) | [https://claude.com/resources/articles/prompt-caching](https://claude.com/resources/articles/prompt-caching) |
| [Building Effective AI Agents: Architecture Patterns and Implementation Frameworks](docs/03-context-and-agents/claude__resources__guides__building-effective-ai-agents.md) | [https://claude.com/resources/guides/building-effective-ai-agents](https://claude.com/resources/guides/building-effective-ai-agents) |
| [The Complete Guide to Building Skills for Claude](docs/03-context-and-agents/claude__resources__guides__the-complete-guide-to-building-skills-for-claude.md) | [https://claude.com/resources/guides/the-complete-guide-to-building-skills-for-claude](https://claude.com/resources/guides/the-complete-guide-to-building-skills-for-claude) |
| [Prompt caching with the Claude API](docs/03-context-and-agents/cookbook__misc-prompt-caching.md) | [https://platform.claude.com/cookbook/misc-prompt-caching](https://platform.claude.com/cookbook/misc-prompt-caching) |
| [Session Memory Compaction](docs/03-context-and-agents/cookbook__misc-session-memory-compaction.md) | [https://platform.claude.com/cookbook/misc-session-memory-compaction](https://platform.claude.com/cookbook/misc-session-memory-compaction) |
| [Speculative Prompt Caching](docs/03-context-and-agents/cookbook__misc-speculative-prompt-caching.md) | [https://platform.claude.com/cookbook/misc-speculative-prompt-caching](https://platform.claude.com/cookbook/misc-speculative-prompt-caching) |
| [Automatic Context Compaction](docs/03-context-and-agents/cookbook__tool-use-automatic-context-compaction.md) | [https://platform.claude.com/cookbook/tool-use-automatic-context-compaction](https://platform.claude.com/cookbook/tool-use-automatic-context-compaction) |
| [Context Engineering for AI Agents: Memory vs. Compaction vs. Tool Clearing](docs/03-context-and-agents/cookbook__tool-use-context-engineering-context-engineering-tools.md) | [https://platform.claude.com/cookbook/tool-use-context-engineering-context-engineering-tools](https://platform.claude.com/cookbook/tool-use-context-engineering-context-engineering-tools) |
| [Define your agent](docs/03-context-and-agents/managed-agents__agent-setup.md) | [https://platform.claude.com/docs/en/managed-agents/agent-setup](https://platform.claude.com/docs/en/managed-agents/agent-setup) |
| [Define outcomes](docs/03-context-and-agents/managed-agents__define-outcomes.md) | [https://platform.claude.com/docs/en/managed-agents/define-outcomes](https://platform.claude.com/docs/en/managed-agents/define-outcomes) |
| [Dreams](docs/03-context-and-agents/managed-agents__dreams.md) | [https://platform.claude.com/docs/en/managed-agents/dreams](https://platform.claude.com/docs/en/managed-agents/dreams) |
| [Using agent memory](docs/03-context-and-agents/managed-agents__memory.md) | [https://platform.claude.com/docs/en/managed-agents/memory](https://platform.claude.com/docs/en/managed-agents/memory) |
| [Multiagent orchestration](docs/03-context-and-agents/managed-agents__multiagent-orchestration.md) | [https://platform.claude.com/docs/en/managed-agents/multiagent-orchestration](https://platform.claude.com/docs/en/managed-agents/multiagent-orchestration) |
| [Claude Managed Agents overview](docs/03-context-and-agents/managed-agents__overview.md) | [https://platform.claude.com/docs/en/managed-agents/overview](https://platform.claude.com/docs/en/managed-agents/overview) |
| [Skills](docs/03-context-and-agents/managed-agents__skills.md) | [https://platform.claude.com/docs/en/managed-agents/skills](https://platform.claude.com/docs/en/managed-agents/skills) |
| [Tools](docs/03-context-and-agents/managed-agents__tools.md) | [https://platform.claude.com/docs/en/managed-agents/tools](https://platform.claude.com/docs/en/managed-agents/tools) |

### Category 4: Prompt Evaluation, Optimization Tools & Interactive Tutorials (19 docs)

| Local Archive | Official Source URL |
| :--- | :--- |
| [Additional resources](docs/04-tools-and-tutorials/about-claude__additional-resources.md) | [https://platform.claude.com/docs/en/about-claude/additional-resources](https://platform.claude.com/docs/en/about-claude/additional-resources) |
| [Demystifying evals for AI agents](docs/04-tools-and-tutorials/anthropic__research__demystifying-evals-for-ai-agents.md) | [https://www.anthropic.com/research/demystifying-evals-for-ai-agents](https://www.anthropic.com/research/demystifying-evals-for-ai-agents) |
| [Evaluate prompts in the developer console](docs/04-tools-and-tutorials/claude__resources__articles__evaluate-prompts.md) | [https://claude.com/resources/articles/evaluate-prompts](https://claude.com/resources/articles/evaluate-prompts) |
| [Generate better prompts in the developer console](docs/04-tools-and-tutorials/claude__resources__articles__prompt-generator.md) | [https://claude.com/resources/articles/prompt-generator](https://claude.com/resources/articles/prompt-generator) |
| [Improve your prompts in the developer console](docs/04-tools-and-tutorials/claude__resources__articles__prompt-improver.md) | [https://claude.com/resources/articles/prompt-improver](https://claude.com/resources/articles/prompt-improver) |
| [Get to production faster with the upgraded Anthropic Console](docs/04-tools-and-tutorials/claude__resources__articles__upgraded-anthropic-console.md) | [https://claude.com/resources/articles/upgraded-anthropic-console](https://claude.com/resources/articles/upgraded-anthropic-console) |
| [API usage primer for Claude](docs/04-tools-and-tutorials/claude_api_primer.md) | [https://platform.claude.com/docs/en/claude_api_primer](https://platform.claude.com/docs/en/claude_api_primer) |
| [Prompt Versioning and Rollback](docs/04-tools-and-tutorials/cookbook__managed-agents-cma-prompt-versioning-and-rollback.md) | [https://platform.claude.com/cookbook/managed-agents-cma-prompt-versioning-and-rollback](https://platform.claude.com/cookbook/managed-agents-cma-prompt-versioning-and-rollback) |
| [Building Evals](docs/04-tools-and-tutorials/cookbook__misc-building-evals.md) | [https://platform.claude.com/cookbook/misc-building-evals](https://platform.claude.com/cookbook/misc-building-evals) |
| [Generate Synthetic Test Data for Your Prompt Template](docs/04-tools-and-tutorials/cookbook__misc-generate-test-cases.md) | [https://platform.claude.com/cookbook/misc-generate-test-cases](https://platform.claude.com/cookbook/misc-generate-test-cases) |
| [Metaprompt](docs/04-tools-and-tutorials/cookbook__misc-metaprompt.md) | [https://platform.claude.com/cookbook/misc-metaprompt](https://platform.claude.com/cookbook/misc-metaprompt) |
| [Tool Evaluation](docs/04-tools-and-tutorials/cookbook__tool-evaluation-tool-evaluation.md) | [https://platform.claude.com/cookbook/tool-evaluation-tool-evaluation](https://platform.claude.com/cookbook/tool-evaluation-tool-evaluation) |
| [anthropics/claude-cookbooks](docs/04-tools-and-tutorials/github__anthropics__claude-cookbooks.md) | [https://github.com/anthropics/claude-cookbooks](https://github.com/anthropics/claude-cookbooks) |
| [anthropics/claude-quickstarts](docs/04-tools-and-tutorials/github__anthropics__claude-quickstarts.md) | [https://github.com/anthropics/claude-quickstarts](https://github.com/anthropics/claude-quickstarts) |
| [anthropics/courses](docs/04-tools-and-tutorials/github__anthropics__courses.md) | [https://github.com/anthropics/courses](https://github.com/anthropics/courses) |
| [anthropics/evals](docs/04-tools-and-tutorials/github__anthropics__evals.md) | [https://github.com/anthropics/evals](https://github.com/anthropics/evals) |
| [anthropics/prompt-eng-interactive-tutorial](docs/04-tools-and-tutorials/github__anthropics__prompt-eng-interactive-tutorial.md) | [https://github.com/anthropics/prompt-eng-interactive-tutorial](https://github.com/anthropics/prompt-eng-interactive-tutorial) |
| [anthropics/skills](docs/04-tools-and-tutorials/github__anthropics__skills.md) | [https://github.com/anthropics/skills](https://github.com/anthropics/skills) |
| [Define success criteria and build evaluations](docs/04-tools-and-tutorials/test-and-evaluate__develop-tests.md) | [https://platform.claude.com/docs/en/test-and-evaluate/develop-tests](https://platform.claude.com/docs/en/test-and-evaluate/develop-tests) |

<!-- SYNC_INDEX_END -->
