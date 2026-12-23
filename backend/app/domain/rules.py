"""Static rules: facts about one booking on one flight, independent of other bookings."""

from collections.abc import Sequence
from datetime import timedelta
from enum import StrEnum

from app.domain.models import Booking, Disruption, FlightOption


class BlockRule(StrEnum):
    MINOR_NOT_DIRECT = "minor_not_direct"
    MINOR_NOT_SAME_DAY = "minor_not_same_day"
    TOO_FEW_SEATS = "too_few_seats"
    WHEELCHAIR_LIMIT = "wheelchair_limit"
    PINNED_ELSEWHERE = "pinned_elsewhere"


def static_blocks(
    booking: Booking, flight: FlightOption, disruption: Disruption, *, pinned_key: str | None
) -> tuple[BlockRule, ...]:
    """Every hard rule that rules this flight out for this booking, in a fixed order."""
    blocks = []
    if booking.has_unaccompanied_minor and flight.via is not None:
        blocks.append(BlockRule.MINOR_NOT_DIRECT)
    if booking.has_unaccompanied_minor and flight.departure_date != disruption.disruption_date:
        blocks.append(BlockRule.MINOR_NOT_SAME_DAY)
    if booking.party_size > flight.seats_available:
        blocks.append(BlockRule.TOO_FEW_SEATS)
    if booking.wheelchair_count > flight.wheelchair_limit:
        blocks.append(BlockRule.WHEELCHAIR_LIMIT)
    if pinned_key is not None and pinned_key != flight.key:
        blocks.append(BlockRule.PINNED_ELSEWHERE)
    return tuple(blocks)


def delay_minutes(flight: FlightOption, disruption: Disruption) -> int:
    """Minutes later than the original arrival. Never negative."""
    seconds = (flight.arrives_at - disruption.original_arrival).total_seconds()
    return max(0, int(seconds // 60))


def connection_margin(booking: Booking, flight: FlightOption) -> int | None:
    """Minutes between arrival and the onward departure, or None without an onward flight."""
    if booking.onward is None:
        return None
    return int((booking.onward.departs_at - flight.arrives_at).total_seconds() // 60)


def makes_connection(booking: Booking, flight: FlightOption, min_minutes: int) -> bool | None:
    margin = connection_margin(booking, flight)
    return None if margin is None else margin >= min_minutes


def leaves_within_24_hours(flight: FlightOption, disruption: Disruption) -> bool:
    """Of the original departure. Exactly 24 hours counts (decision 0007)."""
    return flight.departs_at - disruption.original_departure <= timedelta(hours=24)


def avoids_a_reroute(
    booking: Booking, allowed: Sequence[FlightOption], disruption: Disruption, min_connection: int
) -> frozenset[str]:
    """Flights this booking should leave to others while a direct one has room: reroutes, and
    direct flights after 24 hours. Rebooking policy section 4 (decision 0007).

    Empty for a medical need, which takes the flight that arrives soonest (special assistance
    section 4), and when no direct flight within 24 hours is possible at all. A reroute that
    keeps a connection no such direct flight can keep is fine too (missed connections 2)."""
    direct = [f for f in allowed if f.via is None and leaves_within_24_hours(f, disruption)]
    if booking.medical_urgent or not direct:
        return frozenset()
    direct_connects = any(makes_connection(booking, f, min_connection) for f in direct)
    return frozenset(
        f.key
        for f in allowed
        if f not in direct and (direct_connects or not makes_connection(booking, f, min_connection))
    )
