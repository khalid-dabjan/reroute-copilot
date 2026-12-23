# 0005: The agent uses the MCP SDK's own client, not the LangChain adapter

Date: 2026-12-23

**Context.** The plan was to use `langchain-mcp-adapters`. Version 0.3.2 requires `mcp<2`, and our server uses `mcp` 2.4. Both cannot be installed together.

**Decision.** `app/agent/tools.py` calls the server with `mcp.Client`. Tool names and descriptions still come from the server. A thin layer keeps an allowlist of the four read tools, fills in `run_id`, and removes passenger notes and names from what the model sees.

**Trade-off.** We maintain a small tool loop ourselves instead of using LangChain's tool classes. In return the server stays on the current SDK, and the step limit, budget and trace sit in code we can read. Revisit when the adapter supports `mcp` 2.
