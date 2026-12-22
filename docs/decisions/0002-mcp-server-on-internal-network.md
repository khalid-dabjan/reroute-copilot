# 0002: Write rules live in the MCP server, which runs on an internal network

Date: 2026-12-22

**Context.** The agent must never book without approval, oversell a flight or double-book on a retry. Prompts cannot guarantee any of that.

**Decision.** The MCP server checks every write against a stored approval for that exact booking and flight or hotel, inside one transaction that locks the booking row and then the inventory row. Idempotency keys are unique per run and per write tool, stored with a hash of the request. The server is its own Compose service on a network marked `internal`, with no published port. The Inspector joins that network under a dev-only profile.

**Trade-off.** One more container, and the Inspector needs Docker instead of `npx`. Locking per booking serialises writes for one booking, which is fine at demo scale.
