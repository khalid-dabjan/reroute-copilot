"""What the agent can do: four read tools on the MCP server and policy search. No writes.

The model never picks the run, and never sees passenger notes or names through a tool.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import date
from typing import Any

from mcp import Client
from mcp.server import MCPServer
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.trace import Event, Tracer
from app.llm.client import ToolOutcome
from app.llm.transport import ToolCall
from app.policy.embedding import Embedder
from app.policy.retrieve import RetrievedSection, retrieve

logger = logging.getLogger(__name__)

READ_TOOLS = frozenset(
    {"get_flight", "get_manifest", "search_alternative_flights", "get_hotel_availability"}
)
_HIDDEN_FIELDS = frozenset(
    {"passenger_note_untrusted", "first_name", "last_name", "passenger_id", "run_id"}
)
_READ_TIMEOUT_SECONDS = 15.0
_RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0, 8.0)  # the MCP container may still be starting


class WriteToolError(RuntimeError):
    """The agent asked for a tool outside the read allowlist."""


class AirlineUnavailableError(RuntimeError):
    """The airline systems did not answer."""


class AirlineReadError(RuntimeError):
    """The airline systems refused the arguments."""


class AirlineReads:
    """Read-only access to the MCP server, by URL, or in tests the server object itself."""

    def __init__(
        self, server: "str | MCPServer[Any]", retry_delays: Sequence[float] = _RETRY_DELAYS
    ) -> None:
        self._server = server
        self._retry_delays = tuple(retry_delays)
        self._definitions: list[dict[str, Any]] | None = None

    async def _with_client[R](self, action: Callable[[Client], Awaitable[R]]) -> R:
        for delay in (*self._retry_delays, None):
            try:
                async with Client(
                    self._server, read_timeout_seconds=_READ_TIMEOUT_SECONDS
                ) as client:
                    return await action(client)
            except Exception as error:  # reads are safe to repeat, whatever went wrong
                if delay is None:
                    raise AirlineUnavailableError(type(error).__name__) from error
                logger.warning("airline read failed", extra={"error": type(error).__name__})
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def call(self, run_id: uuid.UUID, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """The structured result. Domain errors come back inside it, with ok false."""
        if tool not in READ_TOOLS:
            raise WriteToolError(f"{tool} is not available to the agent")

        async def action(client: Client) -> Any:
            return await client.call_tool(tool, {**arguments, "run_id": str(run_id)})

        result = await self._with_client(action)
        if result.is_error or result.structured_content is None:
            raise AirlineReadError(" ".join(getattr(b, "text", "") for b in result.content)[:500])
        content: dict[str, Any] = result.structured_content
        return content

    async def definitions(self) -> list[dict[str, Any]]:
        """The read tools as the server describes them, minus run_id, which code fills in."""
        if self._definitions is None:

            async def action(client: Client) -> Any:
                return (await client.list_tools()).tools

            self._definitions = [
                {
                    "name": tool.name,
                    "description": tool.description or "",
                    "input_schema": _without_run_id(tool.input_schema),
                }
                for tool in sorted(await self._with_client(action), key=lambda t: t.name)
                if tool.name in READ_TOOLS
            ]
        return self._definitions


def _without_run_id(schema: dict[str, Any]) -> dict[str, Any]:
    properties = {k: v for k, v in schema.get("properties", {}).items() if k != "run_id"}
    required = [name for name in schema.get("required", []) if name != "run_id"]
    return {**schema, "properties": properties, "required": required}


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items() if k not in _HIDDEN_FIELDS}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


class PolicyQuery(BaseModel):
    query: str = Field(
        min_length=3, max_length=300, description="A question or key words, in plain English."
    )


_SEARCH_POLICY = {
    "name": "search_policy",
    "description": "Search the Falcrest Air policies in effect on the disruption date. Returns "
    "the five best sections with their section_id and full text. Only sections returned here "
    "can be cited.",
    "input_schema": PolicyQuery.model_json_schema(),
}


class CaseTools:
    """The tools for one booking. Remembers every policy section it returned."""

    def __init__(
        self,
        *,
        reads: AirlineReads,
        sessionmaker: async_sessionmaker[AsyncSession],
        embedder: Embedder,
        tracer: Tracer,
        run_id: uuid.UUID,
        locator: str,
        on_date: date | str,
        already_retrieved: Sequence[RetrievedSection] = (),
    ) -> None:
        self._reads = reads
        self._sessionmaker = sessionmaker
        self._embedder = embedder
        self._tracer = tracer
        self._run_id = run_id
        self._locator = locator
        self._on_date = date.fromisoformat(on_date) if isinstance(on_date, str) else on_date
        self._sections = {s.section_id: s for s in already_retrieved}

    @property
    def retrieved(self) -> list[RetrievedSection]:
        return list(self._sections.values())

    async def definitions(self) -> list[dict[str, Any]]:
        return [*await self._reads.definitions(), _SEARCH_POLICY]

    async def search(self, query: str, k: int = 5) -> list[RetrievedSection]:
        async with self._sessionmaker() as session:
            found = await retrieve(session, query, self._on_date, self._embedder, k=k)
        for section in found:
            self._sections.setdefault(section.section_id, section)
        return found

    async def _run(self, call: ToolCall) -> dict[str, Any]:
        if call.name == "search_policy":
            found = await self.search(PolicyQuery.model_validate(call.input).query)
            return {"sections": [section_text(s) for s in found]}
        result: dict[str, Any] = _scrub(await self._reads.call(self._run_id, call.name, call.input))
        if call.name == "get_manifest":
            result["bookings"] = [
                b for b in result["bookings"] if b["record_locator"] == self._locator
            ]
        return result

    async def execute(self, call: ToolCall) -> ToolOutcome:
        status, summary = "ok", f"{call.name} answered"
        try:
            outcome = ToolOutcome(json.dumps(await self._run(call)))
            if call.name == "search_policy":
                summary = f"Searched policy for: {call.input['query']}"
        except WriteToolError as error:
            status, summary = "refused", str(error)
            outcome = ToolOutcome(str(error), is_error=True)
        except (AirlineReadError, AirlineUnavailableError, ValidationError) as error:
            status, summary = "error", f"{call.name} failed: {type(error).__name__}"
            outcome = ToolOutcome(f"The call failed: {error}"[:600], is_error=True)
        await self._tracer.emit(
            self._run_id,
            Event(
                kind="tool",
                name=call.name[:40],
                status=status,
                summary=summary[:300],
                subject=self._locator,
            ),
        )
        return outcome


def section_text(section: RetrievedSection) -> dict[str, str]:
    """How a section is shown to the model."""
    return {
        "section_id": section.section_id,
        "title": f"{section.doc_title}: {section.section_title}",
        "text": section.text,
    }
