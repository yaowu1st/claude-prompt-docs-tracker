---
title: "Prompting best practices"
description: "Core reference guide for structuring clear, grounded, and reliable Claude prompts."
---

# Prompting best practices

Give Claude clear, direct instructions and explicit success criteria so it can reason accurately without guessing hidden constraints.

## Structure prompts with XML tags

Wrap distinct inputs in semantic XML boundaries such as `<instructions>`, `<documents>`, and `<examples>` to eliminate ambiguity between trusted rules and untrusted user payloads:

```xml
<documents>
  <document index="1">
    <source>annual_report_2026.pdf</source>
    <document_content>Operating margin expanded by 340 bps year-over-year.</document_content>
  </document>
</documents>
<instructions>
  Quote exact figures from <documents> before summarizing key financial drivers.
</instructions>
```
