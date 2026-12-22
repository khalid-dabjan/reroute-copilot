"""Write rules for the mock airline systems, against the real Compose Postgres."""

import asyncio
import uuid
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.approvals import create_approval
from app.db.models import (
    Booking,
    Flight,
    Hotel,
    HotelBooking,
    Passenger,
    Rebooking,
    Run,
    SeatInventory,
)
from mcp_server.errors import DomainError
from mcp_server.writes import (
    HotelBookingRequest,
    RebookingRequest,
    create_hotel_booking,
    create_rebooking,
)

pytestmark = pytest.mark.anyio

SM = async_sessionmaker[AsyncSession]


# ---- helpers ---------------------------------------------------------------


async def flight_id(sm: SM, run_id: uuid.UUID, flight_no: str, day_offset: int = 0) -> uuid.UUID:
    async with sm() as session:
        reference = await session.scalar(select(Run.reference_date).where(Run.id == run_id))
        assert reference is not None
        found = await session.scalar(
            select(Flight.id).where(
                Flight.run_id == run_id,
                Flight.flight_no == flight_no,
                Flight.departure_date == reference + timedelta(days=day_offset),
            )
        )
    assert found is not None
    return found


async def hotel_id(sm: SM, run_id: uuid.UUID) -> uuid.UUID:
    async with sm() as session:
        found = await session.scalar(
            select(Hotel.id).where(Hotel.run_id == run_id).order_by(Hotel.code).limit(1)
        )
    assert found is not None
    return found


async def solo_bookings(sm: SM, run_id: uuid.UUID, count: int) -> list[uuid.UUID]:
    """Bookings with one passenger who needs no wheelchair, in a stable order."""
    async with sm() as session:
        rows = await session.scalars(
            select(Booking.id)
            .join(Passenger, Passenger.booking_id == Booking.id)
            .where(Booking.run_id == run_id)
            .group_by(Booking.id, Booking.record_locator)
            .having(func.count() == 1, func.bool_or(Passenger.needs_wheelchair).is_(False))
            .order_by(Booking.record_locator)
            .limit(count)
        )
        found = list(rows)
    assert len(found) == count
    return found


async def wheelchair_booking(sm: SM, run_id: uuid.UUID) -> uuid.UUID:
    async with sm() as session:
        found = await session.scalar(
            select(Passenger.booking_id).where(
                Passenger.run_id == run_id, Passenger.needs_wheelchair.is_(True)
            )
        )
    assert found is not None
    return found


async def approve_flight(
    sm: SM, run_id: uuid.UUID, booking: uuid.UUID, flight: uuid.UUID
) -> uuid.UUID:
    async with sm() as session, session.begin():
        return await create_approval(session, run_id=run_id, booking_id=booking, flight_id=flight)


async def approve_hotel(
    sm: SM, run_id: uuid.UUID, booking: uuid.UUID, hotel: uuid.UUID, rooms: int
) -> uuid.UUID:
    async with sm() as session, session.begin():
        return await create_approval(
            session, run_id=run_id, booking_id=booking, hotel_id=hotel, rooms=rooms
        )


async def seats_free(sm: SM, flight: uuid.UUID) -> int:
    async with sm() as session:
        value = await session.scalar(
            select(SeatInventory.seats_free).where(SeatInventory.flight_id == flight)
        )
    assert value is not None
    return value


async def rooms_free(sm: SM, hotel: uuid.UUID) -> int:
    async with sm() as session:
        value = await session.scalar(select(Hotel.rooms_free).where(Hotel.id == hotel))
    assert value is not None
    return value


async def set_seats(sm: SM, flight: uuid.UUID, seats: int) -> None:
    async with sm() as session, session.begin():
        await session.execute(
            update(SeatInventory).where(SeatInventory.flight_id == flight).values(seats_free=seats)
        )


async def rebooking_count(sm: SM, run_id: uuid.UUID) -> int:
    async with sm() as session:
        return (
            await session.scalar(
                select(func.count()).select_from(Rebooking).where(Rebooking.run_id == run_id)
            )
            or 0
        )


def key() -> str:
    return f"test-{uuid.uuid4()}"


async def rebook(
    sm: SM,
    run_id: uuid.UUID,
    booking: uuid.UUID,
    flight: uuid.UUID,
    approval: uuid.UUID,
    idempotency_key: str | None = None,
) -> DomainError | None:
    """Run create_rebooking and return its domain error, or None on success."""
    try:
        await create_rebooking(
            sm,
            RebookingRequest(
                run_id=run_id,
                booking_id=booking,
                flight_id=flight,
                approval_id=approval,
                idempotency_key=idempotency_key or key(),
            ),
        )
    except DomainError as error:
        return error
    return None


# ---- rebooking -------------------------------------------------------------


async def test_approved_rebooking_takes_the_whole_booking(
    sessionmaker: SM, run_id: uuid.UUID
) -> None:
    sm = sessionmaker
    fcr105 = await flight_id(sm, run_id, "FCR105")
    async with sm() as session:
        family = await session.scalar(
            select(Booking.id)
            .join(Passenger, Passenger.booking_id == Booking.id)
            .where(Booking.run_id == run_id)
            .group_by(Booking.id)
            .having(func.count() == 4)
        )
    assert family is not None
    approval = await approve_flight(sm, run_id, family, fcr105)

    outcome = await create_rebooking(
        sm,
        RebookingRequest(
            run_id=run_id,
            booking_id=family,
            flight_id=fcr105,
            approval_id=approval,
            idempotency_key=key(),
        ),
    )

    assert outcome.replayed is False
    assert outcome.record.passenger_count == 4
    assert outcome.record.flight_no == "FCR105"
    assert await seats_free(sm, fcr105) == 9 - 4


async def test_two_concurrent_requests_for_the_last_seat_exactly_one_wins(
    sessionmaker: SM,
    run_id: uuid.UUID,
) -> None:
    sm = sessionmaker
    fcr103 = await flight_id(sm, run_id, "FCR103")
    await set_seats(sm, fcr103, 1)
    first, second = await solo_bookings(sm, run_id, 2)
    approval_1 = await approve_flight(sm, run_id, first, fcr103)
    approval_2 = await approve_flight(sm, run_id, second, fcr103)

    results = await asyncio.gather(
        rebook(sm, run_id, first, fcr103, approval_1),
        rebook(sm, run_id, second, fcr103, approval_2),
    )

    assert sum(r is None for r in results) == 1
    assert [r.code for r in results if r is not None] == ["SEAT_UNAVAILABLE"]
    assert await seats_free(sm, fcr103) == 0
    assert await rebooking_count(sm, run_id) == 1


async def test_many_concurrent_requests_never_oversell(sessionmaker: SM, run_id: uuid.UUID) -> None:
    sm = sessionmaker
    fcr103 = await flight_id(sm, run_id, "FCR103")
    await set_seats(sm, fcr103, 3)
    bookings = await solo_bookings(sm, run_id, 8)
    approvals = [await approve_flight(sm, run_id, b, fcr103) for b in bookings]

    results = await asyncio.gather(
        *(rebook(sm, run_id, b, fcr103, a) for b, a in zip(bookings, approvals, strict=True))
    )

    assert sum(r is None for r in results) == 3
    assert await seats_free(sm, fcr103) == 0


async def test_retry_with_same_key_returns_original_and_takes_no_extra_seat(
    sessionmaker: SM,
    run_id: uuid.UUID,
) -> None:
    sm = sessionmaker
    fcr105 = await flight_id(sm, run_id, "FCR105")
    (booking,) = await solo_bookings(sm, run_id, 1)
    approval = await approve_flight(sm, run_id, booking, fcr105)
    request = RebookingRequest(
        run_id=run_id,
        booking_id=booking,
        flight_id=fcr105,
        approval_id=approval,
        idempotency_key=key(),
    )

    original = await create_rebooking(sm, request)
    retried = await create_rebooking(sm, request)

    assert retried.replayed is True
    assert retried.record == original.record
    assert await seats_free(sm, fcr105) == 9 - 1
    assert await rebooking_count(sm, run_id) == 1


async def test_concurrent_retries_with_same_key_book_once(
    sessionmaker: SM, run_id: uuid.UUID
) -> None:
    sm = sessionmaker
    fcr105 = await flight_id(sm, run_id, "FCR105")
    (booking,) = await solo_bookings(sm, run_id, 1)
    approval = await approve_flight(sm, run_id, booking, fcr105)
    request = RebookingRequest(
        run_id=run_id,
        booking_id=booking,
        flight_id=fcr105,
        approval_id=approval,
        idempotency_key=key(),
    )

    outcomes = await asyncio.gather(*(create_rebooking(sm, request) for _ in range(4)))

    assert len({o.record.rebooking_id for o in outcomes}) == 1
    assert sum(not o.replayed for o in outcomes) == 1
    assert await seats_free(sm, fcr105) == 9 - 1


async def test_reusing_a_key_with_different_arguments_is_an_error(
    sessionmaker: SM,
    run_id: uuid.UUID,
) -> None:
    sm = sessionmaker
    fcr105 = await flight_id(sm, run_id, "FCR105")
    first, second = await solo_bookings(sm, run_id, 2)
    approval_1 = await approve_flight(sm, run_id, first, fcr105)
    approval_2 = await approve_flight(sm, run_id, second, fcr105)
    shared_key = key()

    assert await rebook(sm, run_id, first, fcr105, approval_1, shared_key) is None
    error = await rebook(sm, run_id, second, fcr105, approval_2, shared_key)

    assert error is not None
    assert error.code == "IDEMPOTENCY_CONFLICT"
    assert await seats_free(sm, fcr105) == 9 - 1


async def test_write_without_approval_is_refused(sessionmaker: SM, run_id: uuid.UUID) -> None:
    sm = sessionmaker
    fcr105 = await flight_id(sm, run_id, "FCR105")
    (booking,) = await solo_bookings(sm, run_id, 1)

    error = await rebook(sm, run_id, booking, fcr105, approval=uuid.uuid4())

    assert error is not None
    assert error.code == "NOT_APPROVED"
    assert await seats_free(sm, fcr105) == 9
    assert await rebooking_count(sm, run_id) == 0


async def test_approval_for_another_booking_is_refused(sessionmaker: SM, run_id: uuid.UUID) -> None:
    sm = sessionmaker
    fcr105 = await flight_id(sm, run_id, "FCR105")
    approved, other = await solo_bookings(sm, run_id, 2)
    approval = await approve_flight(sm, run_id, approved, fcr105)

    error = await rebook(sm, run_id, other, fcr105, approval)

    assert error is not None
    assert error.code == "NOT_APPROVED"


async def test_write_to_a_flight_other_than_the_approved_one_is_refused(
    sessionmaker: SM,
    run_id: uuid.UUID,
) -> None:
    sm = sessionmaker
    fcr103 = await flight_id(sm, run_id, "FCR103")
    fcr105 = await flight_id(sm, run_id, "FCR105")
    (booking,) = await solo_bookings(sm, run_id, 1)
    approval = await approve_flight(sm, run_id, booking, fcr103)

    error = await rebook(sm, run_id, booking, fcr105, approval)

    assert error is not None
    assert error.code == "NOT_APPROVED"
    assert await seats_free(sm, fcr103) == 6
    assert await seats_free(sm, fcr105) == 9


async def test_a_rebooked_booking_cannot_be_rebooked_again(
    sessionmaker: SM, run_id: uuid.UUID
) -> None:
    sm = sessionmaker
    fcr103 = await flight_id(sm, run_id, "FCR103")
    fcr105 = await flight_id(sm, run_id, "FCR105")
    (booking,) = await solo_bookings(sm, run_id, 1)
    assert (
        await rebook(sm, run_id, booking, fcr103, await approve_flight(sm, run_id, booking, fcr103))
        is None
    )

    error = await rebook(
        sm, run_id, booking, fcr105, await approve_flight(sm, run_id, booking, fcr105)
    )

    assert error is not None
    assert error.code == "ALREADY_BOOKED"
    assert await seats_free(sm, fcr105) == 9


async def test_wheelchair_limit_is_enforced(sessionmaker: SM, run_id: uuid.UUID) -> None:
    sm = sessionmaker
    fcr201 = await flight_id(sm, run_id, "FCR201")  # limit 0 wheelchair users
    booking = await wheelchair_booking(sm, run_id)
    approval = await approve_flight(sm, run_id, booking, fcr201)

    error = await rebook(sm, run_id, booking, fcr201, approval)

    assert error is not None
    assert error.code == "WHEELCHAIR_LIMIT"
    assert await seats_free(sm, fcr201) == 8


async def test_cancelled_flight_cannot_be_booked(sessionmaker: SM, run_id: uuid.UUID) -> None:
    sm = sessionmaker
    fcr101 = await flight_id(sm, run_id, "FCR101", day_offset=0)
    (booking,) = await solo_bookings(sm, run_id, 1)
    approval = await approve_flight(sm, run_id, booking, fcr101)

    error = await rebook(sm, run_id, booking, fcr101, approval)

    assert error is not None
    assert error.code == "FLIGHT_CANCELLED"


async def test_unknown_booking_is_not_found(sessionmaker: SM, run_id: uuid.UUID) -> None:
    sm = sessionmaker
    fcr105 = await flight_id(sm, run_id, "FCR105")

    error = await rebook(sm, run_id, uuid.uuid4(), fcr105, uuid.uuid4())

    assert error is not None
    assert error.code == "NOT_FOUND"


# ---- isolation between runs ------------------------------------------------


async def test_runs_are_isolated(
    sessionmaker: SM, run_id: uuid.UUID, second_run_id: uuid.UUID
) -> None:
    sm, run_a, run_b = sessionmaker, run_id, second_run_id
    fcr105_a = await flight_id(sm, run_a, "FCR105")
    fcr105_b = await flight_id(sm, run_b, "FCR105")
    (booking_a,) = await solo_bookings(sm, run_a, 1)
    (booking_b,) = await solo_bookings(sm, run_b, 1)
    approval_a = await approve_flight(sm, run_a, booking_a, fcr105_a)
    shared_key = key()

    # A write in run A changes only run A's inventory.
    assert await rebook(sm, run_a, booking_a, fcr105_a, approval_a, shared_key) is None
    assert await seats_free(sm, fcr105_a) == 8
    assert await seats_free(sm, fcr105_b) == 9

    # Run A's approval, booking or flight cannot be used from run B.
    error = await rebook(sm, run_b, booking_b, fcr105_b, approval_a)
    assert error is not None and error.code == "NOT_APPROVED"
    error = await rebook(sm, run_b, booking_a, fcr105_a, approval_a)
    assert error is not None and error.code == "NOT_FOUND"

    # Idempotency keys are scoped to a run: the same key is a fresh write in run B.
    approval_b = await approve_flight(sm, run_b, booking_b, fcr105_b)
    assert await rebook(sm, run_b, booking_b, fcr105_b, approval_b, shared_key) is None
    assert await seats_free(sm, fcr105_b) == 8
    assert await rebooking_count(sm, run_a) == 1
    assert await rebooking_count(sm, run_b) == 1


# ---- hotels ----------------------------------------------------------------


async def test_hotel_booking_needs_matching_approval_and_is_idempotent(
    sessionmaker: SM,
    run_id: uuid.UUID,
) -> None:
    sm = sessionmaker
    hotel = await hotel_id(sm, run_id)
    first, second = await solo_bookings(sm, run_id, 2)
    approval = await approve_hotel(sm, run_id, first, hotel, rooms=1)
    request = HotelBookingRequest(
        run_id=run_id,
        booking_id=first,
        hotel_id=hotel,
        rooms=1,
        approval_id=approval,
        idempotency_key=key(),
    )

    rooms_before = await rooms_free(sm, hotel)

    with pytest.raises(DomainError) as no_approval:
        await create_hotel_booking(sm, replace(request, booking_id=second, idempotency_key=key()))
    with pytest.raises(DomainError) as wrong_rooms:
        await create_hotel_booking(sm, replace(request, rooms=2, idempotency_key=key()))
    original = await create_hotel_booking(sm, request)
    retried = await create_hotel_booking(sm, request)

    assert no_approval.value.code == "NOT_APPROVED"
    assert wrong_rooms.value.code == "NOT_APPROVED"
    assert retried.replayed is True
    assert retried.record == original.record
    assert await rooms_free(sm, hotel) == rooms_before - 1
    async with sm() as session:
        count = await session.scalar(
            select(func.count()).select_from(HotelBooking).where(HotelBooking.run_id == run_id)
        )
    assert count == 1


async def test_hotel_rooms_cannot_go_below_zero(sessionmaker: SM, run_id: uuid.UUID) -> None:
    sm = sessionmaker
    hotel = await hotel_id(sm, run_id)
    async with sm() as session, session.begin():
        await session.execute(update(Hotel).where(Hotel.id == hotel).values(rooms_free=1))
    first, second = await solo_bookings(sm, run_id, 2)
    approvals = [
        await approve_hotel(sm, run_id, first, hotel, rooms=1),
        await approve_hotel(sm, run_id, second, hotel, rooms=1),
    ]

    async def book(booking: uuid.UUID, approval: uuid.UUID) -> str | None:
        try:
            await create_hotel_booking(
                sm,
                HotelBookingRequest(
                    run_id=run_id,
                    booking_id=booking,
                    hotel_id=hotel,
                    rooms=1,
                    approval_id=approval,
                    idempotency_key=key(),
                ),
            )
        except DomainError as error:
            return error.code
        return None

    results = await asyncio.gather(book(first, approvals[0]), book(second, approvals[1]))

    assert sorted(results, key=lambda code: code or "") == [None, "ROOM_UNAVAILABLE"]
    assert await rooms_free(sm, hotel) == 0
