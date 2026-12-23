"""The facts behind each allocation, built from the solver's answer.

The LLM later turns these into sentences, so every field here is derived in code and must
be true on its own: no field depends on how the solver weighed its goals.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from app.domain.models import Booking, Disruption, FlightOption, Pin, PinReason
from app.domain.priority import PriorityResult
from app.domain.rules import (
    BlockRule,
    connection_margin,
    delay_minutes,
    makes_connection,
    static_blocks,
)

__all__ = [
    "AllocationResult",
    "BlockRule",
    "BookingOutcome",
    "ConnectionFact",
    "ConnectionStatus",
    "LinkFact",
    "OptionFact",
    "OptionStatus",
    "UnassignedCode",
    "UnassignedReason",
    "build_result",
]


class OptionStatus(StrEnum):
    CHOSEN = "chosen"
    BLOCKED = "blocked"  # a hard rule rules it out; see blocked_by
    SEATS_TAKEN = "seats_taken"  # allowed, but other bookings fill the seats; see taken_by
    WHEELCHAIR_SPACES_TAKEN = "wheelchair_spaces_taken"  # other wheelchair users; see taken_by
    AVAILABLE_NOT_CHOSEN = "available_not_chosen"


class ConnectionStatus(StrEnum):
    NONE = "none"  # no onward flight
    KEPT = "kept"
    LOST = "lost"  # an allowed flight would have made it, the chosen one does not
    UNREACHABLE = "unreachable"  # no allowed flight arrives in time


class UnassignedCode(StrEnum):
    NO_ELIGIBLE_FLIGHT = "no_eligible_flight"
    NO_SEATS_LEFT = "no_seats_left"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class OptionFact(_Frozen):
    flight_key: str
    flight_no: str
    departure_date: date
    delay_minutes: int
    keeps_connection: bool | None
    status: OptionStatus
    has_room: bool  # seats for the whole booking, next to everyone else in the plan
    blocked_by: tuple[BlockRule, ...] = ()
    taken_by: tuple[str, ...] = ()


class ConnectionFact(_Frozen):
    status: ConnectionStatus
    onward_flight_no: str | None = None
    min_minutes: int
    margin_minutes: int | None = None  # on the chosen flight


class LinkFact(_Frozen):
    locator: str
    together: bool | None  # None when the linked booking is not in this allocation


class UnassignedReason(_Frozen):
    code: UnassignedCode
    text: str


class BookingOutcome(_Frozen):
    locator: str
    party_size: int
    priority: PriorityResult
    flight_key: str | None
    pinned: PinReason | None
    delay_minutes: int | None
    connection: ConnectionFact
    links: tuple[LinkFact, ...]
    options: tuple[OptionFact, ...]
    unassigned_reason: UnassignedReason | None

    def option(self, flight_key: str) -> OptionFact:
        return next(o for o in self.options if o.flight_key == flight_key)


class AllocationResult(_Frozen):
    solver_status: str
    objective: int
    outcomes: tuple[BookingOutcome, ...]

    def outcome(self, locator: str) -> BookingOutcome:
        return next(o for o in self.outcomes if o.locator == locator)

    @property
    def unassigned(self) -> tuple[BookingOutcome, ...]:
        """Bookings for the manual handling list."""
        return tuple(o for o in self.outcomes if o.flight_key is None)


@dataclass(frozen=True)
class SolvedInput:
    """Everything the allocator knew, plus its answer. Sorted in the allocator's order."""

    bookings: Sequence[Booking]
    flights: Sequence[FlightOption]
    disruption: Disruption
    pins: Mapping[str, Pin]
    priorities: Mapping[str, PriorityResult]
    assignment: Mapping[str, str | None]
    min_connection_minutes: int


def _occupants(s: SolvedInput) -> dict[str, list[Booking]]:
    on: dict[str, list[Booking]] = {f.key: [] for f in s.flights}
    for b in s.bookings:
        key = s.assignment[b.locator]
        if key is not None:
            on[key].append(b)
    return on


def _option(b: Booking, f: FlightOption, s: SolvedInput, occupants: list[Booking]) -> OptionFact:
    pin = s.pins.get(b.locator)
    blocks = static_blocks(b, f, s.disruption, pinned_key=pin.flight_key if pin else None)
    others = [o for o in occupants if o.locator != b.locator]
    has_room = sum(o.party_size for o in others) + b.party_size <= f.seats_available
    status = OptionStatus.AVAILABLE_NOT_CHOSEN
    taken_by: tuple[str, ...] = ()
    if s.assignment[b.locator] == f.key:
        status = OptionStatus.CHOSEN
    elif blocks:
        status = OptionStatus.BLOCKED
    elif not has_room:
        status = OptionStatus.SEATS_TAKEN
        taken_by = tuple(o.locator for o in others)
    elif sum(o.wheelchair_count for o in others) + b.wheelchair_count > f.wheelchair_limit:
        status = OptionStatus.WHEELCHAIR_SPACES_TAKEN
        taken_by = tuple(o.locator for o in others if o.wheelchair_count)
    return OptionFact(
        flight_key=f.key,
        flight_no=f.flight_no,
        departure_date=f.departure_date,
        delay_minutes=delay_minutes(f, s.disruption),
        keeps_connection=makes_connection(b, f, s.min_connection_minutes),
        status=status,
        has_room=has_room,
        blocked_by=blocks if status is OptionStatus.BLOCKED else (),
        taken_by=taken_by,
    )


def _connection(
    b: Booking, chosen: FlightOption | None, options: Sequence[OptionFact], s: SolvedInput
) -> ConnectionFact:
    if b.onward is None:
        return ConnectionFact(status=ConnectionStatus.NONE, min_minutes=s.min_connection_minutes)
    # A pin is a choice, not a rule: a flight ruled out only by the pin was still possible.
    allowed = [o for o in options if set(o.blocked_by) <= {BlockRule.PINNED_ELSEWHERE}]
    margin = None if chosen is None else connection_margin(b, chosen)
    if chosen is not None and makes_connection(b, chosen, s.min_connection_minutes):
        status = ConnectionStatus.KEPT
    elif any(o.keeps_connection for o in allowed):
        status = ConnectionStatus.LOST
    else:
        status = ConnectionStatus.UNREACHABLE
    return ConnectionFact(
        status=status,
        onward_flight_no=b.onward.flight_no,
        min_minutes=s.min_connection_minutes,
        margin_minutes=margin,
    )


def _links(b: Booking, s: SolvedInput) -> tuple[LinkFact, ...]:
    facts = []
    for other in sorted(set(b.linked_locators) - {b.locator}):
        if other not in s.assignment:
            facts.append(LinkFact(locator=other, together=None))
            continue
        mine, theirs = s.assignment[b.locator], s.assignment[other]
        facts.append(LinkFact(locator=other, together=mine is not None and mine == theirs))
    return tuple(facts)


def _unassigned_reason(options: Sequence[OptionFact]) -> UnassignedReason:
    if all(o.status is OptionStatus.BLOCKED for o in options):
        return UnassignedReason(
            code=UnassignedCode.NO_ELIGIBLE_FLIGHT,
            text="Every flight is ruled out by a hard rule for this booking.",
        )
    return UnassignedReason(
        code=UnassignedCode.NO_SEATS_LEFT,
        text="Every allowed flight is full, or its wheelchair spaces are taken.",
    )


def _outcome(b: Booking, s: SolvedInput, occupants: dict[str, list[Booking]]) -> BookingOutcome:
    key = s.assignment[b.locator]
    chosen = next((f for f in s.flights if f.key == key), None)
    options = tuple(_option(b, f, s, occupants[f.key]) for f in s.flights)
    pin = s.pins.get(b.locator)
    return BookingOutcome(
        locator=b.locator,
        party_size=b.party_size,
        priority=s.priorities[b.locator],
        flight_key=key,
        pinned=pin.reason if pin else None,
        delay_minutes=None if chosen is None else delay_minutes(chosen, s.disruption),
        connection=_connection(b, chosen, options, s),
        links=_links(b, s),
        options=options,
        unassigned_reason=None if chosen is not None else _unassigned_reason(options),
    )


def build_result(s: SolvedInput, solver_status: str, objective: int) -> AllocationResult:
    occupants = _occupants(s)
    return AllocationResult(
        solver_status=solver_status,
        objective=objective,
        outcomes=tuple(_outcome(b, s, occupants) for b in s.bookings),
    )
