"""Read queries. Every query is scoped to one run_id."""

import uuid
from datetime import date, timedelta

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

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
from mcp_server.schemas import (
    FlightInfo,
    HotelInfo,
    ManifestBooking,
    OnwardConnection,
    PassengerInfo,
)


def _flight_info(flight: Flight, inventory: SeatInventory) -> FlightInfo:
    return FlightInfo(
        flight_id=flight.id,
        flight_no=flight.flight_no,
        departure_date=flight.departure_date,
        origin=flight.origin,
        via=flight.via,
        destination=flight.destination,
        departs_at=flight.departs_at,
        arrives_at=flight.arrives_at,
        status=flight.status,
        seats_free=inventory.seats_free,
        wheelchair_limit=inventory.wheelchair_limit,
        wheelchair_used=inventory.wheelchair_used,
    )


def _flights_query(run_id: uuid.UUID) -> Select[Flight, SeatInventory]:
    return (
        select(Flight, SeatInventory)
        .join(SeatInventory, SeatInventory.flight_id == Flight.id)
        .where(Flight.run_id == run_id)
    )


async def get_flight(session: AsyncSession, run_id: uuid.UUID, flight_id: uuid.UUID) -> FlightInfo:
    row = (await session.execute(_flights_query(run_id).where(Flight.id == flight_id))).first()
    if row is None:
        raise DomainError("NOT_FOUND", f"No flight {flight_id} in run {run_id}.")
    return _flight_info(*row)


async def find_flight(
    session: AsyncSession, run_id: uuid.UUID, flight_no: str, departure_date: date | None
) -> FlightInfo:
    if departure_date is None:
        departure_date = await session.scalar(select(Run.reference_date).where(Run.id == run_id))
        if departure_date is None:
            raise DomainError("NOT_FOUND", f"No run {run_id}.")
    row = (
        await session.execute(
            _flights_query(run_id).where(
                Flight.flight_no == flight_no.upper(), Flight.departure_date == departure_date
            )
        )
    ).first()
    if row is None:
        raise DomainError(
            "NOT_FOUND", f"No flight {flight_no} on {departure_date} in run {run_id}."
        )
    return _flight_info(*row)


async def search_alternative_flights(
    session: AsyncSession, run_id: uuid.UUID, start: FlightInfo, max_days_later: int
) -> list[FlightInfo]:
    rows = await session.execute(
        _flights_query(run_id)
        .where(
            Flight.id != start.flight_id,
            Flight.origin == start.origin,
            Flight.destination == start.destination,
            Flight.status == "scheduled",
            Flight.departure_date >= start.departure_date,
            Flight.departure_date <= start.departure_date + timedelta(days=max_days_later),
        )
        .order_by(Flight.departs_at)
    )
    return [_flight_info(flight, inventory) for flight, inventory in rows]


async def get_manifest(
    session: AsyncSession, run_id: uuid.UUID, flight_id: uuid.UUID
) -> tuple[FlightInfo, list[ManifestBooking]]:
    flight = await get_flight(session, run_id, flight_id)
    bookings = list(
        await session.scalars(
            select(Booking)
            .where(Booking.run_id == run_id, Booking.flight_id == flight_id)
            .order_by(Booking.record_locator)
        )
    )
    booking_ids = [b.id for b in bookings]
    passengers: dict[uuid.UUID, list[PassengerInfo]] = {b: [] for b in booking_ids}
    for p in await session.scalars(
        select(Passenger)
        .where(Passenger.booking_id.in_(booking_ids))
        .order_by(Passenger.age.desc())
    ):
        passengers[p.booking_id].append(
            PassengerInfo(
                passenger_id=p.id,
                first_name=p.first_name,
                last_name=p.last_name,
                age=p.age,
                loyalty_tier=p.loyalty_tier,
                needs_wheelchair=p.needs_wheelchair,
                unaccompanied_minor=p.unaccompanied_minor,
            )
        )
    rebooked: dict[uuid.UUID, uuid.UUID] = {
        booking_id: flight_id
        for booking_id, flight_id in await session.execute(
            select(Rebooking.booking_id, Rebooking.flight_id).where(
                Rebooking.booking_id.in_(booking_ids)
            )
        )
    }
    hotels: dict[uuid.UUID, uuid.UUID] = {
        booking_id: hotel_id
        for booking_id, hotel_id in await session.execute(
            select(HotelBooking.booking_id, HotelBooking.hotel_id).where(
                HotelBooking.booking_id.in_(booking_ids)
            )
        )
    }
    return flight, [
        ManifestBooking(
            booking_id=b.id,
            record_locator=b.record_locator,
            passengers=passengers[b.id],
            passenger_note_untrusted=b.note,
            onward_connection=(
                OnwardConnection(
                    flight_no=b.onward_flight_no,
                    destination=b.onward_destination or "",
                    departs_at=b.onward_departs_at,
                )
                if b.onward_flight_no is not None and b.onward_departs_at is not None
                else None
            ),
            rebooked_flight_id=rebooked.get(b.id),
            hotel_id=hotels.get(b.id),
        )
        for b in bookings
    ]


async def get_hotel_availability(
    session: AsyncSession, run_id: uuid.UUID, airport: str | None
) -> list[HotelInfo]:
    query = select(Hotel).where(Hotel.run_id == run_id).order_by(Hotel.code)
    if airport is not None:
        query = query.where(Hotel.airport == airport.upper())
    return [
        HotelInfo(
            hotel_id=h.id, code=h.code, name=h.name, airport=h.airport, rooms_free=h.rooms_free
        )
        for h in await session.scalars(query)
    ]
