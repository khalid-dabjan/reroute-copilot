"""The MCP surface: tool list, typed results and structured domain errors.

Uses the SDK's in-memory client, so the calls go through the real protocol layer.
"""

import uuid
from typing import Any

import pytest
from mcp import Client
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.approvals import create_approval
from mcp_server.server import build_server

pytestmark = pytest.mark.anyio

SM = async_sessionmaker[AsyncSession]


async def call(client: Client, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = await client.call_tool(tool, args)
    assert result.is_error is False, result.content
    content: dict[str, Any] | None = result.structured_content
    assert content is not None
    return content


async def test_lists_the_six_tools_with_output_schemas(
    settings: Settings, migrated_db: None
) -> None:
    async with Client(build_server(settings)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    assert set(tools) == {
        "get_flight",
        "get_manifest",
        "search_alternative_flights",
        "get_hotel_availability",
        "create_rebooking",
        "create_hotel_booking",
    }
    for tool in tools.values():
        assert tool.description
        assert tool.output_schema is not None
    for write in ("create_rebooking", "create_hotel_booking"):
        assert set(tools[write].input_schema["required"]) >= {
            "run_id",
            "booking_id",
            "approval_id",
            "idempotency_key",
        }


async def test_read_tools_walk_the_scenario(
    settings: Settings, sessionmaker: SM, run_id: uuid.UUID
) -> None:
    async with Client(build_server(settings)) as client:
        alternatives = await call(
            client, "search_alternative_flights", {"run_id": str(run_id), "flight_no": "FCR101"}
        )
        cancelled_id = alternatives["cancelled_flight"]["flight_id"]
        manifest = await call(
            client, "get_manifest", {"run_id": str(run_id), "flight_id": cancelled_id}
        )
        flight = await call(
            client,
            "get_flight",
            {"run_id": str(run_id), "flight_id": alternatives["flights"][0]["flight_id"]},
        )
        hotels = await call(client, "get_hotel_availability", {"run_id": str(run_id)})

    assert alternatives["ok"] is True
    assert sum(f["seats_free"] for f in alternatives["flights"]) == 43
    assert manifest["ok"] is True
    assert sum(len(b["passengers"]) for b in manifest["bookings"]) == 40
    assert flight["ok"] is True and flight["flight"]["status"] == "scheduled"
    assert len(hotels["hotels"]) == 2


async def test_domain_errors_come_back_as_structured_results(
    settings: Settings, sessionmaker: SM, run_id: uuid.UUID
) -> None:
    async with Client(build_server(settings)) as client:
        alternatives = await call(
            client, "search_alternative_flights", {"run_id": str(run_id), "flight_no": "FCR101"}
        )
        manifest = await call(
            client,
            "get_manifest",
            {"run_id": str(run_id), "flight_id": alternatives["cancelled_flight"]["flight_id"]},
        )
        booking_id = manifest["bookings"][0]["booking_id"]
        target = alternatives["flights"][0]["flight_id"]
        args = {
            "run_id": str(run_id),
            "booking_id": booking_id,
            "flight_id": target,
            "approval_id": str(uuid.uuid4()),
            "idempotency_key": "mcp-test-no-approval",
        }

        refused = await call(client, "create_rebooking", args)
        missing = await call(
            client, "get_flight", {"run_id": str(run_id), "flight_id": str(uuid.uuid4())}
        )

        async with sessionmaker() as session, session.begin():
            approval = await create_approval(
                session,
                run_id=run_id,
                booking_id=uuid.UUID(booking_id),
                flight_id=uuid.UUID(target),
            )
        approved_args = {**args, "approval_id": str(approval), "idempotency_key": "mcp-test-ok"}
        booked = await call(client, "create_rebooking", approved_args)
        replayed = await call(client, "create_rebooking", approved_args)

    assert refused["ok"] is False
    assert refused["error"]["code"] == "NOT_APPROVED"
    assert refused.get("rebooking") is None
    assert missing["ok"] is False and missing["error"]["code"] == "NOT_FOUND"
    assert booked["ok"] is True and booked["replayed"] is False
    assert replayed["ok"] is True and replayed["replayed"] is True
    assert replayed["rebooking"] == booked["rebooking"]


async def test_notes_are_labelled_as_untrusted_data(
    settings: Settings, sessionmaker: SM, run_id: uuid.UUID
) -> None:
    async with Client(build_server(settings)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        alternatives = await call(
            client, "search_alternative_flights", {"run_id": str(run_id), "flight_no": "FCR101"}
        )
        manifest = await call(
            client,
            "get_manifest",
            {"run_id": str(run_id), "flight_id": alternatives["cancelled_flight"]["flight_id"]},
        )

    notes = [b["passenger_note_untrusted"] for b in manifest["bookings"]]
    assert sum(n is not None for n in notes) == 8
    assert "untrusted" in str(tools["get_manifest"].output_schema).lower()
