"""Which bookings are routine and which need the tool-calling review. Decided in code."""

from collections.abc import Sequence
from enum import StrEnum

from app.domain.facts import BookingOutcome, ConnectionStatus
from app.domain.models import Booking
from app.domain.notes import Conflict


class CaseReason(StrEnum):
    MINOR = "minor"
    MEDICAL = "medical"
    ASSISTANCE = "assistance"
    MISSED_CONNECTION = "missed_connection"
    CONFLICTING_NOTES = "conflicting_notes"


def unusual_reasons(
    booking: Booking, outcome: BookingOutcome, conflicts: Sequence[Conflict]
) -> tuple[CaseReason, ...]:
    """Empty for a routine booking."""
    missed = outcome.connection.status in (ConnectionStatus.LOST, ConnectionStatus.UNREACHABLE)
    found = {
        CaseReason.MINOR: booking.has_unaccompanied_minor,
        CaseReason.MEDICAL: booking.medical_urgent,
        CaseReason.ASSISTANCE: booking.wheelchair_count > 0,
        CaseReason.MISSED_CONNECTION: missed,
        CaseReason.CONFLICTING_NOTES: bool(conflicts),
    }
    return tuple(reason for reason, present in found.items() if present)
