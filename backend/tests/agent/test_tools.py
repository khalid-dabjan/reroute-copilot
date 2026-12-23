"""The agent's tools: read only, tied to the run, and without passenger notes."""

import json
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.tools import AirlineReads, CaseTools, WriteToolError
from app.config import Settings
from app.db.trace import Tracer
from app.llm.transport import ToolCall
from app.policy.documents import PolicyDocument
from app.policy.embedding import Embedder
from mcp_server.server import build_server

pytestmark = pytest.mark.anyio

SM = async_sessionmaker[AsyncSession]


@pytest.fixture
def reads(settings: Settings) -> AirlineReads:
    return AirlineReads(build_server(settings))


async def _case_tools(
    reads: AirlineReads, sessionmaker: SM, run_id: uuid.UUID, embedder: Embedder
) -> tuple[CaseTools, str, str]:
    found = await reads.call(run_id, "search_alternative_flights", {"flight_no": "FCR101"})
    flight_id = found["cancelled_flight"]["flight_id"]
    manifest = await reads.call(run_id, "get_manifest", {"flight_id": flight_id})
    locator = next(
        b["record_locator"] for b in manifest["bookings"] if b["passenger_note_untrusted"]
    )
    tools = CaseTools(
        reads=reads,
        sessionmaker=sessionmaker,
        embedder=embedder,
        tracer=Tracer(sessionmaker),
        run_id=run_id,
        locator=locator,
        on_date=found["cancelled_flight"]["departure_date"],
    )
    return tools, flight_id, locator


async def test_write_tools_are_refused_before_reaching_the_server(
    reads: AirlineReads, run_id: uuid.UUID
) -> None:
    for name in ("create_rebooking", "create_hotel_booking", "anything_else"):
        with pytest.raises(WriteToolError):
            await reads.call(run_id, name, {})


async def test_only_read_tools_and_policy_search_are_offered(
    reads: AirlineReads, sessionmaker: SM, run_id: uuid.UUID, embedder: Embedder
) -> None:
    tools, _, _ = await _case_tools(reads, sessionmaker, run_id, embedder)
    definitions = await tools.definitions()
    assert {d["name"] for d in definitions} == {
        "get_flight",
        "get_manifest",
        "search_alternative_flights",
        "get_hotel_availability",
        "search_policy",
    }
    assert "run_id" not in json.dumps([d["input_schema"] for d in definitions])


async def test_manifest_shows_only_this_booking_without_note_or_names(
    reads: AirlineReads, sessionmaker: SM, run_id: uuid.UUID, embedder: Embedder
) -> None:
    tools, flight_id, locator = await _case_tools(reads, sessionmaker, run_id, embedder)
    result = await tools.execute(ToolCall("1", "get_manifest", {"flight_id": flight_id}))
    assert result.is_error is False
    (booking,) = json.loads(result.content)["bookings"]
    assert booking["record_locator"] == locator
    assert "note" not in result.content
    assert "last_name" not in result.content


async def test_the_model_cannot_choose_the_run(
    reads: AirlineReads,
    sessionmaker: SM,
    run_id: uuid.UUID,
    second_run_id: uuid.UUID,
    embedder: Embedder,
) -> None:
    tools, flight_id, _ = await _case_tools(reads, sessionmaker, run_id, embedder)
    arguments = {"flight_id": flight_id, "run_id": str(second_run_id)}
    result = await tools.execute(ToolCall("1", "get_flight", arguments))
    assert json.loads(result.content)["ok"] is True  # found in our run, not in the other one


async def test_refused_and_bad_calls_come_back_as_errors(
    reads: AirlineReads, sessionmaker: SM, run_id: uuid.UUID, embedder: Embedder
) -> None:
    tools, _, _ = await _case_tools(reads, sessionmaker, run_id, embedder)
    assert (await tools.execute(ToolCall("1", "create_rebooking", {}))).is_error
    assert (await tools.execute(ToolCall("2", "get_flight", {"flight_id": "nope"}))).is_error
    assert (await tools.execute(ToolCall("3", "search_policy", {}))).is_error


async def test_policy_search_remembers_what_was_retrieved(
    reads: AirlineReads,
    sessionmaker: SM,
    run_id: uuid.UUID,
    embedder: Embedder,
    ingested_corpus: list[PolicyDocument],
) -> None:
    tools, _, _ = await _case_tools(reads, sessionmaker, run_id, embedder)
    query = {"query": "child travelling alone overnight"}
    result = await tools.execute(ToolCall("1", "search_policy", query))
    assert "UMNR-v1#4" in result.content
    assert "UMNR-v1#4" in {s.section_id for s in tools.retrieved}
