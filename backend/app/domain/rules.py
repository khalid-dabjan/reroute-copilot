"""Static rules: facts about one booking on one flight, independent of other bookings."""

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
