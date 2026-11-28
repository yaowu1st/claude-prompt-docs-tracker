# Claude Prompt Engineering & Context Optimization Docs Tracker

自动化追踪、归档并清理 **Anthropic (Claude)** 官方「提示词工程（Prompt Engineering）」、「自适应与扩展思考（Adaptive / Extended Thinking）」、「上下文工程（Context Engineering）」与「智能体工具调用（Agent & Tool Use）」全套英文权威文档的 Git 版本库。

---

## 核心特性与工程机制

1. **官方索引优先与无损抓取**：
   - 优先解析官方机器可读总索引 [`https://docs.anthropic.com/llms.txt`](https://docs.anthropic.com/llms.txt)（规范跳转至 `https://platform.claude.com/llms.txt`）与原生 `.md` 端点，辅以官方 Cookbook、Anthropic Engineering/Research 长文及官方 GitHub 教程仓库 `README.md`。
   - 严格遵循各站点 `robots.txt`，内置礼貌请求间隔（Per-host Rate Limiting）与指数退避重试（自动处理 `429` / `5xx`）。
2. **已下线/已弃用模型双重自动清除机制**：
   - **抓取前动态过滤**：每次运行实时解析官方 [`model-deprecations.md`](https://platform.claude.com/docs/en/about-claude/model-deprecations) 与 [`models/overview.md`](https://platform.claude.com/docs/en/models/overview)，自动提取状态为 `Retired`（已退役）或 `Deprecated`（已弃用）的模型代号并归一化跨代命名，自动跳过旧模型专属归档页。
   - **本地残留自动清理**：基于 `manifest.json` 比对上次同步快照，自动删除官方已下架或新晋退役模型的本地残留 `.md` 文件，并将清理原因写入 [`CHANGELOG.md`](CHANGELOG.md)。
3. **防误删熔断保护（Circuit Breaker）**：
   - 在执行任何本地删除操作前，强制校验上游索引状态、抓取错误率上限（`<= 20%`）以及本次成功拉取的有效文档数量阈值（默认 `>= 30` 篇，硬下限 `>= 3` 篇）。一旦遭遇上游故障或超时，立即熔断退出（Exit Code `2`），确保现有归档绝不被误清空。
4. **GitHub Actions 每日定时幂等同步**：
   - 每日北京时间凌晨 **`04:00`（UTC `20:00`，Cron `'0 20 * * *'`）** 自动运行，同时支持 `workflow_dispatch` 手动触发（含 `dry_run` 模式）。
   - 基于文档正文 `content_sha256` 摘要去重：若上游文档无实质增删改，保持工作区零变更并干净退出，绝不产生空提交或纯时间戳噪音提交。

---

## 仓库目录结构

```text
claude-prompt-docs-tracker/
├── .github/workflows/
│   └── daily_sync.yml          # GitHub Actions 每日 04:00 (UTC+8) 定时与手动触发工作流
├── config/
│   └── seed_sources.json       # 初始种子链接配置、增量发现正则规则与熔断阈值参数
├── docs/                       # 自动同步落盘的带元数据头官方文档 (.md)
│   ├── 01-prompt-engineering/  # 提示词工程方法论、结构化输出、系统提示词与生产用例
│   ├── 02-models-and-thinking/ # 最新 Claude 模型专属提示指南、迁移指南、思考控制与安全护栏
│   ├── 03-context-and-agents/  # 上下文工程、Compaction、Prompt Caching、工具调用与 Skills
│   └── 04-tools-and-tutorials/ # 评测构建、Metaprompt 配方、Console 优化指南与开源教程
├── scripts/
│   └── sync_docs.py            # 核心增量发现、礼貌抓取、退役模型过滤与防误删熔断脚本
├── CHANGELOG.md                # 自动维护的增量更新与退役模型文档清理审计日志
├── INITIAL_LINKS.md            # 经全量核验的 171 条官方提示词优化分类导航总表
├── README.md                   # 项目说明与最新同步文档动态索引
├── manifest.json               # 已收录文档状态清单（SHA-256、来源 URL、退役模型快照）
└── requirements.txt            # Python 依赖声明
```

---

## 本地运行与测试指引

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 先执行 Dry-run 演练（仅核验抓取与清理逻辑，不修改磁盘文件）
python scripts/sync_docs.py --dry-run

# 3. 执行正式增量同步与退役模型清理
python scripts/sync_docs.py
```

---

## 最新同步状态概览

<!-- SYNC_STATS_START -->
- **最近同步检验时间（UTC）**：`2026-11-28T10:34:57Z`
- **本地已落盘有效文档总数**：**165** 篇（跨四大核心分类）
- **在线交互门户索引数（免抓取直链）**：**6** 个
- **动态识别并拦截的已下线/已弃用模型专属页数**：**10** 篇
<!-- SYNC_STATS_END -->

完整初始分类导航（含锚点章节与在线交互调试台入口）请查阅 [`INITIAL_LINKS.md`](INITIAL_LINKS.md)。

---

## 已同步本地文档全量索引

<!-- SYNC_INDEX_START -->

### 类别一：Prompt Engineering 核心方法论与系统提示词（29 篇）

| 本地归档文档 | 官方来源 URL |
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
| [Prompting for frontend aesthetics](docs/01-prompt-engineering/cookbook__coding-prompting-for-frontend-aesthetics.md) | [https://platform.claude.com/cookbook/coding-prompting-for-frontend-aesthetics](https://platform.claude.com/cookbook/coding-prompting-for-frontend-aesthetics) |
| [Claude Fable 5.1 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-fable-5-1.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5-1](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5-1) |
| [Claude Fable 5.2 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-fable-5-2.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5-2](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5-2) |
| [Claude Fable 5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-fable-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-fable-5) |
| [Claude Haiku 4.5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-haiku-4-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-haiku-4-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-haiku-4-5) |
| [Claude Haiku 5.5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-haiku-5-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-haiku-5-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-haiku-5-5) |
| [Claude Opus 4.6 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-4-6.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-6](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-6) |
| [Claude Opus 4.7 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-4-7.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-7](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-7) |
| [Claude Opus 4.8 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-4-8.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-8](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-4-8) |
| [Claude Opus 5.5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-5-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-5-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-5-5) |
| [Claude Opus 5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-opus-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-opus-5) |
| [Claude Sonnet 4.6 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-sonnet-4-6.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-4-6](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-4-6) |
| [Claude Sonnet 5.5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-sonnet-5-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-5-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-5-5) |
| [Claude Sonnet 5 system prompts](docs/01-prompt-engineering/release-notes__system-prompts__claude-sonnet-5.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-5](https://platform.claude.com/docs/en/release-notes/system-prompts/claude-sonnet-5) |
| [System prompts](docs/01-prompt-engineering/release-notes__system-prompts__overview.md) | [https://platform.claude.com/docs/en/release-notes/system-prompts/overview](https://platform.claude.com/docs/en/release-notes/system-prompts/overview) |

### 类别二：最新 Claude 模型专属提示指南与扩展/自适应思考（38 篇）

| 本地归档文档 | 官方来源 URL |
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
| [Prompting Claude Opus 5](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-opus-5.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5) |
| [Prompting Claude Sonnet 5.5](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-sonnet-5-5.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5-5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5-5) |
| [Prompting Claude Sonnet 5](docs/02-models-and-thinking/build-with-claude__prompt-engineering__prompting-claude-sonnet-5.md) | [https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5) |
| [Refusals and fallback](docs/02-models-and-thinking/build-with-claude__refusals-and-fallback.md) | [https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback) |
| [Steering thinking](docs/02-models-and-thinking/build-with-claude__thinking-steering-and-cost.md) | [https://platform.claude.com/docs/en/build-with-claude/thinking-steering-and-cost](https://platform.claude.com/docs/en/build-with-claude/thinking-steering-and-cost) |
| [Thinking in tool and multi-turn workflows](docs/02-models-and-thinking/build-with-claude__thinking-tool-workflows.md) | [https://platform.claude.com/docs/en/build-with-claude/thinking-tool-workflows](https://platform.claude.com/docs/en/build-with-claude/thinking-tool-workflows) |
| [Troubleshooting thinking](docs/02-models-and-thinking/build-with-claude__thinking-troubleshooting.md) | [https://platform.claude.com/docs/en/build-with-claude/thinking-troubleshooting](https://platform.claude.com/docs/en/build-with-claude/thinking-troubleshooting) |
| [Thinking](docs/02-models-and-thinking/build-with-claude__thinking.md) | [https://platform.claude.com/docs/en/build-with-claude/thinking](https://platform.claude.com/docs/en/build-with-claude/thinking) |
| [Extended thinking with tool use](docs/02-models-and-thinking/cookbook__extended-thinking-extended-thinking-with-tool-use.md) | [https://platform.claude.com/cookbook/extended-thinking-extended-thinking-with-tool-use](https://platform.claude.com/cookbook/extended-thinking-extended-thinking-with-tool-use) |
| [Extended thinking](docs/02-models-and-thinking/cookbook__extended-thinking-extended-thinking.md) | [https://platform.claude.com/cookbook/extended-thinking-extended-thinking](https://platform.claude.com/cookbook/extended-thinking-extended-thinking) |
| [Claude Fable 5.2 and Claude Mythos 5.2 migration guide](docs/02-models-and-thinking/models__fable-5-2__migration-guide.md) | [https://platform.claude.com/docs/en/models/fable-5-2/migration-guide](https://platform.claude.com/docs/en/models/fable-5-2/migration-guide) |
| [Claude Haiku 5.5 migration guide](docs/02-models-and-thinking/models__haiku-5-5__migration-guide.md) | [https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide](https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide) |
| [Claude Opus 5.5 migration guide](docs/02-models-and-thinking/models__opus-5-5__migration-guide.md) | [https://platform.claude.com/docs/en/models/opus-5-5/migration-guide](https://platform.claude.com/docs/en/models/opus-5-5/migration-guide) |
| [Claude Sonnet 5.5 migration guide](docs/02-models-and-thinking/models__sonnet-5-5__migration-guide.md) | [https://platform.claude.com/docs/en/models/sonnet-5-5/migration-guide](https://platform.claude.com/docs/en/models/sonnet-5-5/migration-guide) |
| [Handle streaming refusals](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__handle-streaming-refusals.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/handle-streaming-refusals](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/handle-streaming-refusals) |
| [Increase output consistency](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__increase-consistency.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/increase-consistency](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/increase-consistency) |
| [Mitigate jailbreaks and prompt injections](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__mitigate-jailbreaks.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/mitigate-jailbreaks](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/mitigate-jailbreaks) |
| [Reduce hallucinations](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__reduce-hallucinations.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-hallucinations](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-hallucinations) |
| [Reducing latency](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__reduce-latency.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-latency](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-latency) |
| [Reduce prompt leak](docs/02-models-and-thinking/test-and-evaluate__strengthen-guardrails__reduce-prompt-leak.md) | [https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-prompt-leak](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-prompt-leak) |

### 类别三：上下文工程、缓存编排、Agent 与工具调用规范（79 篇）

| 本地归档文档 | 官方来源 URL |
| :--- | :--- |
| [Skill authoring best practices](docs/03-context-and-agents/agents-and-tools__agent-skills__best-practices.md) | [https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices) |
| [Claude API skill](docs/03-context-and-agents/agents-and-tools__agent-skills__claude-api-skill.md) | [https://platform.claude.com/docs/en/agents-and-tools/agent-skills/claude-api-skill](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/claude-api-skill) |
| [Skills for enterprise](docs/03-context-and-agents/agents-and-tools__agent-skills__enterprise.md) | [https://platform.claude.com/docs/en/agents-and-tools/agent-skills/enterprise](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/enterprise) |
| [Agent Skills](docs/03-context-and-agents/agents-and-tools__agent-skills__overview.md) | [https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview) |
| [Get started with Agent Skills in the API](docs/03-context-and-agents/agents-and-tools__agent-skills__quickstart.md) | [https://platform.claude.com/docs/en/agents-and-tools/agent-skills/quickstart](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/quickstart) |
| [MCP connector](docs/03-context-and-agents/agents-and-tools__mcp-connector.md) | [https://platform.claude.com/docs/en/agents-and-tools/mcp-connector](https://platform.claude.com/docs/en/agents-and-tools/mcp-connector) |
| [Remote MCP servers](docs/03-context-and-agents/agents-and-tools__remote-mcp-servers.md) | [https://platform.claude.com/docs/en/agents-and-tools/remote-mcp-servers](https://platform.claude.com/docs/en/agents-and-tools/remote-mcp-servers) |
| [Advisor tool](docs/03-context-and-agents/agents-and-tools__tool-use__advisor-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/advisor-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/advisor-tool) |
| [Bash tool](docs/03-context-and-agents/agents-and-tools__tool-use__bash-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/bash-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/bash-tool) |
| [Browser and computer use with the SDK toolsets](docs/03-context-and-agents/agents-and-tools__tool-use__browser-use-sdk.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/browser-use-sdk](https://platform.claude.com/docs/en/agents-and-tools/tool-use/browser-use-sdk) |
| [Browser use tool](docs/03-context-and-agents/agents-and-tools__tool-use__browser-use-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/browser-use-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/browser-use-tool) |
| [Tutorial: Build a tool-using agent](docs/03-context-and-agents/agents-and-tools__tool-use__build-a-tool-using-agent.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/build-a-tool-using-agent](https://platform.claude.com/docs/en/agents-and-tools/tool-use/build-a-tool-using-agent) |
| [Code execution tool](docs/03-context-and-agents/agents-and-tools__tool-use__code-execution-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/code-execution-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/code-execution-tool) |
| [Computer use tool](docs/03-context-and-agents/agents-and-tools__tool-use__computer-use-tool.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool) |
| [Define tools](docs/03-context-and-agents/agents-and-tools__tool-use__define-tools.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools) |
| [Fine-grained tool streaming](docs/03-context-and-agents/agents-and-tools__tool-use__fine-grained-tool-streaming.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/fine-grained-tool-streaming](https://platform.claude.com/docs/en/agents-and-tools/tool-use/fine-grained-tool-streaming) |
| [Handle tool calls](docs/03-context-and-agents/agents-and-tools__tool-use__handle-tool-calls.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls) |
| [How tool use works](docs/03-context-and-agents/agents-and-tools__tool-use__how-tool-use-works.md) | [https://platform.claude.com/docs/en/agents-and-tools/tool-use/how-tool-use-works](https://platform.claude.com/docs/en/agents-and-tools/tool-use/how-tool-use-works) |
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
| [Prompt caching through the Claude API](docs/03-context-and-agents/cookbook__misc-prompt-caching.md) | [https://platform.claude.com/cookbook/misc-prompt-caching](https://platform.claude.com/cookbook/misc-prompt-caching) |
| [Session memory compaction](docs/03-context-and-agents/cookbook__misc-session-memory-compaction.md) | [https://platform.claude.com/cookbook/misc-session-memory-compaction](https://platform.claude.com/cookbook/misc-session-memory-compaction) |
| [Speculative prompt caching](docs/03-context-and-agents/cookbook__misc-speculative-prompt-caching.md) | [https://platform.claude.com/cookbook/misc-speculative-prompt-caching](https://platform.claude.com/cookbook/misc-speculative-prompt-caching) |
| [Automatic context compaction](docs/03-context-and-agents/cookbook__tool-use-automatic-context-compaction.md) | [https://platform.claude.com/cookbook/tool-use-automatic-context-compaction](https://platform.claude.com/cookbook/tool-use-automatic-context-compaction) |
| [Context engineering: memory, compaction, and tool clearing](docs/03-context-and-agents/cookbook__tool-use-context-engineering-context-engineering-tools.md) | [https://platform.claude.com/cookbook/tool-use-context-engineering-context-engineering-tools](https://platform.claude.com/cookbook/tool-use-context-engineering-context-engineering-tools) |
| [Define your agent](docs/03-context-and-agents/managed-agents__agent-setup.md) | [https://platform.claude.com/docs/en/managed-agents/agent-setup](https://platform.claude.com/docs/en/managed-agents/agent-setup) |
| [Define outcomes](docs/03-context-and-agents/managed-agents__define-outcomes.md) | [https://platform.claude.com/docs/en/managed-agents/define-outcomes](https://platform.claude.com/docs/en/managed-agents/define-outcomes) |
| [Dreams](docs/03-context-and-agents/managed-agents__dreams.md) | [https://platform.claude.com/docs/en/managed-agents/dreams](https://platform.claude.com/docs/en/managed-agents/dreams) |
| [Using agent memory](docs/03-context-and-agents/managed-agents__memory.md) | [https://platform.claude.com/docs/en/managed-agents/memory](https://platform.claude.com/docs/en/managed-agents/memory) |
| [Multiagent orchestration](docs/03-context-and-agents/managed-agents__multiagent-orchestration.md) | [https://platform.claude.com/docs/en/managed-agents/multiagent-orchestration](https://platform.claude.com/docs/en/managed-agents/multiagent-orchestration) |
| [Claude Managed Agents overview](docs/03-context-and-agents/managed-agents__overview.md) | [https://platform.claude.com/docs/en/managed-agents/overview](https://platform.claude.com/docs/en/managed-agents/overview) |
| [Skills](docs/03-context-and-agents/managed-agents__skills.md) | [https://platform.claude.com/docs/en/managed-agents/skills](https://platform.claude.com/docs/en/managed-agents/skills) |
| [Tools](docs/03-context-and-agents/managed-agents__tools.md) | [https://platform.claude.com/docs/en/managed-agents/tools](https://platform.claude.com/docs/en/managed-agents/tools) |

### 类别四：提示词评测、自动优化工具与开源交互式教程（19 篇）

| 本地归档文档 | 官方来源 URL |
| :--- | :--- |
| [Additional resources](docs/04-tools-and-tutorials/about-claude__additional-resources.md) | [https://platform.claude.com/docs/en/about-claude/additional-resources](https://platform.claude.com/docs/en/about-claude/additional-resources) |
| [Demystifying evals for AI agents](docs/04-tools-and-tutorials/anthropic__research__demystifying-evals-for-ai-agents.md) | [https://www.anthropic.com/research/demystifying-evals-for-ai-agents](https://www.anthropic.com/research/demystifying-evals-for-ai-agents) |
| [Evaluate prompts in the developer console](docs/04-tools-and-tutorials/claude__resources__articles__evaluate-prompts.md) | [https://claude.com/resources/articles/evaluate-prompts](https://claude.com/resources/articles/evaluate-prompts) |
| [Generate better prompts in the developer console](docs/04-tools-and-tutorials/claude__resources__articles__prompt-generator.md) | [https://claude.com/resources/articles/prompt-generator](https://claude.com/resources/articles/prompt-generator) |
| [Improve your prompts in the developer console](docs/04-tools-and-tutorials/claude__resources__articles__prompt-improver.md) | [https://claude.com/resources/articles/prompt-improver](https://claude.com/resources/articles/prompt-improver) |
| [Get to production faster with the upgraded Anthropic Console](docs/04-tools-and-tutorials/claude__resources__articles__upgraded-anthropic-console.md) | [https://claude.com/resources/articles/upgraded-anthropic-console](https://claude.com/resources/articles/upgraded-anthropic-console) |
| [API usage primer for Claude](docs/04-tools-and-tutorials/claude_api_primer.md) | [https://platform.claude.com/docs/en/claude_api_primer](https://platform.claude.com/docs/en/claude_api_primer) |
| [Managed Agents tutorial: prompt versioning and rollback](docs/04-tools-and-tutorials/cookbook__managed-agents-cma-prompt-versioning-and-rollback.md) | [https://platform.claude.com/cookbook/managed-agents-cma-prompt-versioning-and-rollback](https://platform.claude.com/cookbook/managed-agents-cma-prompt-versioning-and-rollback) |
| [Building evals](docs/04-tools-and-tutorials/cookbook__misc-building-evals.md) | [https://platform.claude.com/cookbook/misc-building-evals](https://platform.claude.com/cookbook/misc-building-evals) |
| [Generate synthetic test data for your prompt template](docs/04-tools-and-tutorials/cookbook__misc-generate-test-cases.md) | [https://platform.claude.com/cookbook/misc-generate-test-cases](https://platform.claude.com/cookbook/misc-generate-test-cases) |
| [Metaprompt](docs/04-tools-and-tutorials/cookbook__misc-metaprompt.md) | [https://platform.claude.com/cookbook/misc-metaprompt](https://platform.claude.com/cookbook/misc-metaprompt) |
| [Tool evaluation](docs/04-tools-and-tutorials/cookbook__tool-evaluation-tool-evaluation.md) | [https://platform.claude.com/cookbook/tool-evaluation-tool-evaluation](https://platform.claude.com/cookbook/tool-evaluation-tool-evaluation) |
| [anthropics/claude-cookbooks（Claude Cookbooks 官方开源主仓库 · GitHub）](docs/04-tools-and-tutorials/github__anthropics__claude-cookbooks.md) | [https://github.com/anthropics/claude-cookbooks](https://github.com/anthropics/claude-cookbooks) |
| [anthropics/claude-quickstarts（Claude Quickstarts 官方全栈参考应用仓库 · GitHub）](docs/04-tools-and-tutorials/github__anthropics__claude-quickstarts.md) | [https://github.com/anthropics/claude-quickstarts](https://github.com/anthropics/claude-quickstarts) |
| [anthropics/courses（Anthropic 官方开发者系列教育课程开源仓库 · GitHub）](docs/04-tools-and-tutorials/github__anthropics__courses.md) | [https://github.com/anthropics/courses](https://github.com/anthropics/courses) |
| [anthropics/evals（Anthropic 官方公开评测基准数据集仓库 · GitHub）](docs/04-tools-and-tutorials/github__anthropics__evals.md) | [https://github.com/anthropics/evals](https://github.com/anthropics/evals) |
| [anthropics/prompt-eng-interactive-tutorial（官方交互式提示词工程开源教程仓库 · GitHub）](docs/04-tools-and-tutorials/github__anthropics__prompt-eng-interactive-tutorial.md) | [https://github.com/anthropics/prompt-eng-interactive-tutorial](https://github.com/anthropics/prompt-eng-interactive-tutorial) |
| [anthropics/skills（Anthropic 官方 Agent Skills 开源指令与技能模板仓库 · GitHub）](docs/04-tools-and-tutorials/github__anthropics__skills.md) | [https://github.com/anthropics/skills](https://github.com/anthropics/skills) |
| [Define success criteria and build evaluations](docs/04-tools-and-tutorials/test-and-evaluate__develop-tests.md) | [https://platform.claude.com/docs/en/test-and-evaluate/develop-tests](https://platform.claude.com/docs/en/test-and-evaluate/develop-tests) |

<!-- SYNC_INDEX_END -->
