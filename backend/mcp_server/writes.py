"""Write operations. Approval, inventory and idempotency are enforced here, in code.

Each write runs in one transaction and takes row locks in a fixed order (booking, then
seat inventory or hotel), so concurrent writes serialise per booking and per flight or
hotel without deadlocks, and counters can never go below zero.
"""

import hashlib
import json
import logging
import uuid
from dataclasses import asdict, dataclass

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import (
    Approval,
    Booking,
    Flight,
    Hotel,
    HotelBooking,
    Passenger,
    Rebooking,
    SeatInventory,
)
from mcp_server.errors import DomainError
from mcp_server.schemas import HotelBookingInfo, RebookingInfo

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RebookingRequest:
    run_id: uuid.UUID
    booking_id: uuid.UUID
    flight_id: uuid.UUID
    approval_id: uuid.UUID
    idempotency_key: str


@dataclass(frozen=True)
class HotelBookingRequest:
    run_id: uuid.UUID
    booking_id: uuid.UUID
    hotel_id: uuid.UUID
    rooms: int
    approval_id: uuid.UUID
    idempotency_key: str


@dataclass(frozen=True)
class WriteOutcome[T]:
    record: T
    replayed: bool


def request_hash(operation: str, request: RebookingRequest | HotelBookingRequest) -> str:
    payload = {"operation": operation, **{k: str(v) for k, v in asdict(request).items()}}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


async def _lock_booking(session: AsyncSession, run_id: uuid.UUID, booking_id: uuid.UUID) -> Booking:
    booking = await session.scalar(
        select(Booking).where(Booking.run_id == run_id, Booking.id == booking_id).with_for_update()
    )
    if booking is None:
        raise DomainError("NOT_FOUND", f"No booking {booking_id} in run {run_id}.")
    return booking


async def _approval(session: AsyncSession, run_id: uuid.UUID, approval_id: uuid.UUID) -> Approval:
    approval = await session.scalar(
        select(Approval).where(Approval.run_id == run_id, Approval.id == approval_id)
    )
    if approval is None:
        raise DomainError("NOT_APPROVED", f"No approval {approval_id} in run {run_id}.")
    if approval.status != "approved":
        raise DomainError("NOT_APPROVED", f"Approval {approval_id} is {approval.status}.")
    return approval


def _check_replay(stored_hash: str, new_hash: str, key: str) -> None:
    if stored_hash != new_hash:
        raise DomainError(
            "IDEMPOTENCY_CONFLICT",
            f"Idempotency key {key!r} was already used with different arguments.",
        )


# ---- rebooking ---------------------------------------------------------------


async def _rebooking_info(session: AsyncSession, rebooking: Rebooking) -> RebookingInfo:
    flight = await session.get_one(Flight, rebooking.flight_id)
    return RebookingInfo(
        rebooking_id=rebooking.id,
        run_id=rebooking.run_id,
        booking_id=rebooking.booking_id,
        flight_id=rebooking.flight_id,
        flight_no=flight.flight_no,
        departs_at=flight.departs_at,
        passenger_count=rebooking.passenger_count,
        approval_id=rebooking.approval_id,
        idempotency_key=rebooking.idempotency_key,
        created_at=rebooking.created_at,
    )


async def _rebooking_by_key(session: AsyncSession, run_id: uuid.UUID, key: str) -> Rebooking | None:
    return await session.scalar(
        select(Rebooking).where(Rebooking.run_id == run_id, Rebooking.idempotency_key == key)
    )


async def _create_rebooking_tx(
    session: AsyncSession, req: RebookingRequest, req_hash: str
) -> WriteOutcome[RebookingInfo]:
    booking = await _lock_booking(session, req.run_id, req.booking_id)

    existing = await _rebooking_by_key(session, req.run_id, req.idempotency_key)
    if existing is not None:
        _check_replay(existing.request_hash, req_hash, req.idempotency_key)
        return WriteOutcome(await _rebooking_info(session, existing), replayed=True)

    approval = await _approval(session, req.run_id, req.approval_id)
    if approval.booking_id != booking.id or approval.kind != "rebooking":
        raise DomainError(
            "NOT_APPROVED", f"Approval {approval.id} does not cover rebooking {booking.id}."
        )
    if approval.flight_id != req.flight_id:
        raise DomainError(
            "NOT_APPROVED",
            f"Approval {approval.id} is for flight {approval.flight_id}, not {req.flight_id}.",
        )

    if await session.scalar(
        select(Rebooking.id).where(
            Rebooking.run_id == req.run_id, Rebooking.booking_id == booking.id
        )
    ):
        raise DomainError("ALREADY_BOOKED", f"Booking {booking.id} is already rebooked.")

    flight = await session.scalar(
        select(Flight).where(Flight.run_id == req.run_id, Flight.id == req.flight_id)
    )
    if flight is None:
        raise DomainError("NOT_FOUND", f"No flight {req.flight_id} in run {req.run_id}.")
    if flight.status != "scheduled":
        raise DomainError("FLIGHT_CANCELLED", f"Flight {flight.flight_no} is {flight.status}.")

    inventory = await session.scalar(
        select(SeatInventory).where(SeatInventory.flight_id == flight.id).with_for_update()
    )
    if inventory is None:
        raise DomainError("SEAT_UNAVAILABLE", f"Flight {flight.flight_no} has no inventory.")

    passengers, wheelchairs = (
        await session.execute(
            select(func.count(), func.count().filter(Passenger.needs_wheelchair)).where(
                Passenger.booking_id == booking.id
            )
        )
    ).one()
    if inventory.seats_free < passengers:
        raise DomainError(
            "SEAT_UNAVAILABLE",
            f"Flight {flight.flight_no} has {inventory.seats_free} seats; "
            f"booking needs {passengers}.",
        )
    if inventory.wheelchair_used + wheelchairs > inventory.wheelchair_limit:
        raise DomainError(
            "WHEELCHAIR_LIMIT",
            f"Flight {flight.flight_no} can carry {inventory.wheelchair_limit} wheelchair "
            f"users and has {inventory.wheelchair_used}.",
        )

    inventory.seats_free -= passengers
    inventory.wheelchair_used += wheelchairs
    rebooking = Rebooking(
        id=uuid.uuid4(),
        run_id=req.run_id,
        booking_id=booking.id,
        flight_id=flight.id,
        approval_id=approval.id,
        passenger_count=passengers,
        idempotency_key=req.idempotency_key,
        request_hash=req_hash,
    )
    session.add(rebooking)
    await session.flush()
    return WriteOutcome(await _rebooking_info(session, rebooking), replayed=False)


async def create_rebooking(
    sessionmaker: async_sessionmaker[AsyncSession], req: RebookingRequest
) -> WriteOutcome[RebookingInfo]:
    """Move a whole booking to an approved flight. Raises DomainError on refusal."""
    req_hash = request_hash("create_rebooking", req)
    try:
        async with sessionmaker() as session, session.begin():
            outcome = await _create_rebooking_tx(session, req, req_hash)
    except IntegrityError:
        # A concurrent request with the same key on another booking committed first.
        async with sessionmaker() as session:
            existing = await _rebooking_by_key(session, req.run_id, req.idempotency_key)
            if existing is None:
                raise
            _check_replay(existing.request_hash, req_hash, req.idempotency_key)
            outcome = WriteOutcome(await _rebooking_info(session, existing), replayed=True)
    logger.info(
        "rebooking written",
        extra={
            "run_id": str(req.run_id),
            "booking_id": str(req.booking_id),
            "flight_id": str(req.flight_id),
            "replayed": outcome.replayed,
        },
    )
    return outcome


# ---- hotel booking -------------------------------------------------------------


async def _hotel_booking_info(session: AsyncSession, row: HotelBooking) -> HotelBookingInfo:
    hotel = await session.get_one(Hotel, row.hotel_id)
    return HotelBookingInfo(
        hotel_booking_id=row.id,
        run_id=row.run_id,
        booking_id=row.booking_id,
        hotel_id=row.hotel_id,
        hotel_name=hotel.name,
        rooms=row.rooms,
        approval_id=row.approval_id,
        idempotency_key=row.idempotency_key,
        created_at=row.created_at,
    )


async def _hotel_booking_by_key(
    session: AsyncSession, run_id: uuid.UUID, key: str
) -> HotelBooking | None:
    return await session.scalar(
        select(HotelBooking).where(
            HotelBooking.run_id == run_id, HotelBooking.idempotency_key == key
        )
    )


async def _create_hotel_booking_tx(
    session: AsyncSession, req: HotelBookingRequest, req_hash: str
) -> WriteOutcome[HotelBookingInfo]:
    booking = await _lock_booking(session, req.run_id, req.booking_id)

    existing = await _hotel_booking_by_key(session, req.run_id, req.idempotency_key)
    if existing is not None:
        _check_replay(existing.request_hash, req_hash, req.idempotency_key)
        return WriteOutcome(await _hotel_booking_info(session, existing), replayed=True)

    approval = await _approval(session, req.run_id, req.approval_id)
    if approval.booking_id != booking.id or approval.kind != "hotel":
        raise DomainError(
            "NOT_APPROVED", f"Approval {approval.id} does not cover a hotel for {booking.id}."
        )
    if approval.hotel_id != req.hotel_id or approval.rooms != req.rooms:
        raise DomainError(
            "NOT_APPROVED",
            f"Approval {approval.id} is for {approval.rooms} room(s) at hotel "
            f"{approval.hotel_id}, not {req.rooms} at {req.hotel_id}.",
        )

    if await session.scalar(
        select(HotelBooking.id).where(
            HotelBooking.run_id == req.run_id, HotelBooking.booking_id == booking.id
        )
    ):
        raise DomainError("ALREADY_BOOKED", f"Booking {booking.id} already has a hotel.")

    hotel = await session.scalar(
        select(Hotel).where(Hotel.run_id == req.run_id, Hotel.id == req.hotel_id).with_for_update()
    )
    if hotel is None:
        raise DomainError("NOT_FOUND", f"No hotel {req.hotel_id} in run {req.run_id}.")
    if hotel.rooms_free < req.rooms:
        raise DomainError(
            "ROOM_UNAVAILABLE",
            f"{hotel.name} has {hotel.rooms_free} rooms free; {req.rooms} requested.",
        )

    hotel.rooms_free -= req.rooms
    row = HotelBooking(
        id=uuid.uuid4(),
        run_id=req.run_id,
        booking_id=booking.id,
        hotel_id=hotel.id,
        approval_id=approval.id,
        rooms=req.rooms,
        idempotency_key=req.idempotency_key,
        request_hash=req_hash,
    )
    session.add(row)
    await session.flush()
    return WriteOutcome(await _hotel_booking_info(session, row), replayed=False)


async def create_hotel_booking(
    sessionmaker: async_sessionmaker[AsyncSession], req: HotelBookingRequest
) -> WriteOutcome[HotelBookingInfo]:
    """Book approved hotel rooms for a booking. Raises DomainError on refusal."""
    req_hash = request_hash("create_hotel_booking", req)
    try:
        async with sessionmaker() as session, session.begin():
            outcome = await _create_hotel_booking_tx(session, req, req_hash)
    except IntegrityError:
        async with sessionmaker() as session:
            existing = await _hotel_booking_by_key(session, req.run_id, req.idempotency_key)
            if existing is None:
                raise
            _check_replay(existing.request_hash, req_hash, req.idempotency_key)
            outcome = WriteOutcome(await _hotel_booking_info(session, existing), replayed=True)
    logger.info(
        "hotel booking written",
        extra={
            "run_id": str(req.run_id),
            "booking_id": str(req.booking_id),
            "hotel_id": str(req.hotel_id),
            "replayed": outcome.replayed,
        },
    )
    return outcome
