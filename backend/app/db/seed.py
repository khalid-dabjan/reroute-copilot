"""Seed entry point for `make seed`: loads the base scenario as a new run and prints its id."""

import asyncio
import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Booking, Flight, Hotel, Passenger, Run, SeatInventory
from app.db.scenario import Scenario, build_base_scenario
from app.db.session import create_engine, create_sessionmaker
from app.logging_config import configure_logging

logger = logging.getLogger(__name__)


async def create_scenario_run(session: AsyncSession, scenario: Scenario | None = None) -> uuid.UUID:
    """Insert a scenario under a new run_id. The caller owns the transaction."""
    scenario = scenario or build_base_scenario()
    run = Run(id=uuid.uuid4(), scenario=scenario.name, reference_date=scenario.reference_date)
    session.add(run)

    # No ORM relationships, so flush parents before children to satisfy foreign keys.
    await session.flush()
    flight_ids: dict[tuple[str, object], uuid.UUID] = {}
    inventories: list[SeatInventory] = []
    for spec in scenario.flights:
        flight = Flight(
            id=uuid.uuid4(),
            run_id=run.id,
            flight_no=spec.flight_no,
            departure_date=spec.departure_date,
            origin=spec.origin,
            via=spec.via,
            destination=spec.destination,
            departs_at=spec.departs_at,
            arrives_at=spec.arrives_at,
            status=spec.status,
        )
        flight_ids[(spec.flight_no, spec.departure_date)] = flight.id
        session.add(flight)
        inventories.append(
            SeatInventory(
                flight_id=flight.id,
                run_id=run.id,
                seats_free=spec.seats_free,
                wheelchair_limit=spec.wheelchair_limit,
                wheelchair_used=0,
            )
        )

    await session.flush()
    session.add_all(inventories)

    cancelled = scenario.cancelled_flight
    passengers: list[Passenger] = []
    cancelled_id = flight_ids[(cancelled.flight_no, cancelled.departure_date)]
    for booking_spec in scenario.bookings:
        onward = booking_spec.onward
        booking = Booking(
            id=uuid.uuid4(),
            run_id=run.id,
            record_locator=booking_spec.record_locator,
            flight_id=cancelled_id,
            note=booking_spec.note,
            onward_flight_no=onward.flight_no if onward else None,
            onward_destination=onward.destination if onward else None,
            onward_departs_at=onward.departs_at if onward else None,
        )
        session.add(booking)
        passengers.extend(
            Passenger(
                run_id=run.id,
                booking_id=booking.id,
                first_name=p.first_name,
                last_name=p.last_name,
                age=p.age,
                loyalty_tier=p.loyalty_tier,
                needs_wheelchair=p.needs_wheelchair,
                unaccompanied_minor=p.unaccompanied_minor,
            )
            for p in booking_spec.passengers
        )

    await session.flush()
    session.add_all(passengers)
    session.add_all(
        Hotel(run_id=run.id, code=h.code, name=h.name, airport=h.airport, rooms_free=h.rooms_free)
        for h in scenario.hotels
    )
    await session.flush()
    return run.id


async def _seed() -> uuid.UUID:
    engine = create_engine(get_settings())
    try:
        async with create_sessionmaker(engine)() as session, session.begin():
            return await create_scenario_run(session)
    finally:
        await engine.dispose()


def main() -> None:
    configure_logging(get_settings().log_level)
    run_id = asyncio.run(_seed())
    logger.info("seeded base scenario", extra={"run_id": str(run_id)})
    print(f"run_id: {run_id}")


if __name__ == "__main__":
    main()
