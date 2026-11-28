---
title: "Remote MCP servers"
source_url: "https://platform.claude.com/docs/en/agents-and-tools/remote-mcp-servers"
fetched_from: "https://platform.claude.com/docs/en/agents-and-tools/remote-mcp-servers.md"
category: "03-context-and-agents"
sync_mode: "platform_md"
last_synced_utc: "2026-11-28T10:34:57Z"
content_sha256: "4798ce465485ddeedd4e24a04338e3b3959cb0f24dbfe65410289978230aa09a"
---

# Remote MCP servers

> Connect Claude to third-party remote MCP servers through the MCP connector API. Browse example servers and review the steps to connect.

Several companies have deployed remote MCP servers that developers can connect to by using the Anthropic MCP connector API. These servers expand the capabilities available to developers and end users by providing remote access to various services and tools through the MCP protocol.

<Note>
  The remote MCP servers listed later on this page are third-party services designed to work with the Claude API. These servers are not owned, operated, or endorsed by Anthropic. Users should only connect to remote MCP servers they trust and should review each server’s security practices and terms before connecting.
</Note>

## Connecting to remote MCP servers

To connect to a remote MCP server:

1. Review the documentation for the specific server you want to use.
2. Ensure you have the necessary authentication credentials.
3. Follow the server-specific connection instructions provided by each company.

For more information about using remote MCP servers with the Claude API, see [MCP connector](https://platform.claude.com/docs/en/agents-and-tools/mcp-connector).

<Note>
  Once connected, remote MCP tools follow the same triggering behavior as any other tool. See [When Claude uses MCP tools](https://platform.claude.com/docs/en/agents-and-tools/mcp-connector#when-claude-uses-mcp-tools).
</Note>

## Remote MCP server examples

<MCPServersTable />

<Note>
  **Looking for more?** [Find hundreds more MCP servers on GitHub](https://github.com/modelcontextprotocol/servers).
</Note>
