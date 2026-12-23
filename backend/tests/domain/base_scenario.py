"""Maps the M2 base scenario into domain inputs.

Medical urgency, linked bookings and flexibility come from passenger notes, which the
LLM will read from M5. Here they are set by hand, by passenger name, as the LLM should.
"""

from collections.abc import Mapping

from app.db.scenario import BookingSpec, Scenario, build_base_scenario
from app.domain.models import (
    Booking,
    Disruption,
    FlightOption,
    LoyaltyTier,
    Onward,
    Passenger,
)

MEDICAL = {"Clarke"}
FLEXIBLE = {"Berg"}
LINKED_NAMES = ("Raman", "Weiss")


def locator_of(scenario: Scenario, last_name: str) -> str:
    return next(
        b.record_locator for b in scenario.bookings if b.passengers[0].last_name == last_name
    )


def _booking(spec: BookingSpec, links: Mapping[str, tuple[str, ...]]) -> Booking:
    last_name = spec.passengers[0].last_name
    return Booking(
        locator=spec.record_locator,
        passengers=tuple(
            Passenger(
                age=p.age,
                loyalty_tier=LoyaltyTier(p.loyalty_tier),
                needs_wheelchair=p.needs_wheelchair,
                unaccompanied_minor=p.unaccompanied_minor,
            )
            for p in spec.passengers
        ),
        onward=None
        if spec.onward is None
        else Onward(
            flight_no=spec.onward.flight_no,
            destination=spec.onward.destination,
            departs_at=spec.onward.departs_at,
        ),
        medical_urgent=last_name in MEDICAL,
        flexible=last_name in FLEXIBLE,
        linked_locators=links.get(spec.record_locator, ()),
    )


def base_inputs() -> tuple[list[Booking], list[FlightOption], Disruption, Scenario]:
    scenario = build_base_scenario()
    cancelled = scenario.cancelled_flight
    a, b = (locator_of(scenario, name) for name in LINKED_NAMES)
    links = {a: (b,), b: (a,)}
    bookings = [_booking(spec, links) for spec in scenario.bookings]
    flights = [
        FlightOption(
            flight_no=f.flight_no,
            departure_date=f.departure_date,
            via=f.via,
            departs_at=f.departs_at,
            arrives_at=f.arrives_at,
            seats_available=f.seats_free,
            wheelchair_limit=f.wheelchair_limit,
        )
        for f in scenario.flights
        if f.status == "scheduled"
    ]
    disruption = Disruption(
        original_departure=cancelled.departs_at,
        original_arrival=cancelled.arrives_at,
        disruption_date=cancelled.departure_date,
    )
    return bookings, flights, disruption, scenario
