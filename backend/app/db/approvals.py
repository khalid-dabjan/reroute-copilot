"""Storing approvals: from the manager's decisions on a plan, or from the dev command."""

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Approval


async def create_approval(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    booking_id: uuid.UUID,
    flight_id: uuid.UUID | None = None,
    hotel_id: uuid.UUID | None = None,
    rooms: int | None = None,
    approved_by: str = "duty-manager",
) -> uuid.UUID:
    """Approve one booking for exactly one flight, or for one hotel with a room count."""
    if (flight_id is None) == (hotel_id is None):
        raise ValueError("Give exactly one of flight_id or hotel_id.")
    if hotel_id is not None and (rooms is None or rooms < 1):
        raise ValueError("A hotel approval needs rooms >= 1.")
    approval = Approval(
        id=uuid.uuid4(),
        run_id=run_id,
        booking_id=booking_id,
        kind="rebooking" if flight_id is not None else "hotel",
        flight_id=flight_id,
        hotel_id=hotel_id,
        rooms=rooms if hotel_id is not None else None,
        status="approved",
        approved_by=approved_by,
    )
    session.add(approval)
    await session.flush()
    return approval.id


async def save_plan_approval(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    booking_id: uuid.UUID,
    plan_version: int,
    flight_id: uuid.UUID | None = None,
    hotel_id: uuid.UUID | None = None,
    rooms: int | None = None,
) -> None:
    """Approve exactly what one plan version proposed. Saving it again changes nothing."""
    await session.execute(
        insert(Approval)
        .values(
            id=uuid.uuid4(),
            run_id=run_id,
            booking_id=booking_id,
            kind="rebooking" if flight_id is not None else "hotel",
            flight_id=flight_id,
            hotel_id=hotel_id,
            rooms=rooms,
            plan_version=plan_version,
            status="approved",
            approved_by="duty-manager",
        )
        .on_conflict_do_nothing(index_elements=["run_id", "booking_id", "kind", "plan_version"])
    )
