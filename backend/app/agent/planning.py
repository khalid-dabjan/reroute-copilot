"""Allocation, entitlements and hotels for the current state. Pure code: no LLM, no I/O.

Used by the allocate node, and by the API to try an edit before accepting it.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from app.agent.state import AgentState, Json
from app.domain.airports import local_time, to_local
from app.domain.allocator import allocate
from app.domain.cases import CaseReason, unusual_reasons
from app.domain.entitlements import Entitlement, HotelStock, assign_hotels, entitlement_for
from app.domain.facts import (
    AllocationResult,
    BlockRule,
    BookingOutcome,
    ConnectionStatus,
    OptionFact,
    OptionStatus,
)
from app.domain.models import (
    Booking,
    Disruption,
    FlightOption,
    LoyaltyTier,
    Onward,
    Passenger,
    Pin,
    PinReason,
)
from app.domain.notes import Conflict, FlagKind
from app.domain.rules import leaves_within_24_hours


def domain_booking(manifest_booking: Json) -> Booking:
    onward = manifest_booking["onward_connection"]
    return Booking(
        locator=manifest_booking["record_locator"],
        passengers=tuple(
            Passenger(
                age=p["age"],
                loyalty_tier=LoyaltyTier(p["loyalty_tier"]),
                needs_wheelchair=p["needs_wheelchair"],
                unaccompanied_minor=p["unaccompanied_minor"],
            )
            for p in manifest_booking["passengers"]
        ),
        onward=None if onward is None else Onward(**onward),
    )


def flight_option(flight: Json) -> FlightOption:
    return FlightOption(
        flight_no=flight["flight_no"],
        departure_date=flight["departure_date"],
        via=flight["via"],
        departs_at=flight["departs_at"],
        arrives_at=flight["arrives_at"],
        seats_available=flight["seats_free"],
        wheelchair_limit=flight["wheelchair_limit"] - flight["wheelchair_used"],
    )


def disruption(cancelled: Json) -> Disruption:
    return Disruption(
        original_departure=cancelled["departs_at"],
        original_arrival=cancelled["arrives_at"],
        disruption_date=cancelled["departure_date"],
    )


def run_allocation(
    state: AgentState,
    *,
    fixed: Mapping[str, str],
    left_out: Iterable[str],
) -> AllocationResult:
    """Allocate every open booking. Approved bookings and manager's picks are pinned.
    Raises PinConflictError when the fixed bookings alone cannot work."""
    out = set(left_out)
    return allocate(
        [Booking.model_validate(b) for loc, b in state["bookings"].items() if loc not in out],
        [flight_option(f) for f in state["flights"]],
        disruption(state["cancelled"]),
        pins=[
            Pin(locator=loc, flight_key=key, reason=PinReason.MANAGER)
            for loc, key in sorted(fixed.items())
            if loc not in out
        ],
    )


def fixed_flights(state: AgentState) -> dict[str, str]:
    approved = {loc: a["flight_key"] for loc, a in state.get("approved", {}).items()}
    return {**state.get("pins", {}), **approved}


def _span(minutes: int) -> str:
    hours, rest = divmod(abs(minutes), 60)
    parts = [f"{hours} h" if hours else "", f"{rest} min" if rest or not hours else ""]
    return f"{minutes} min ({' '.join(p for p in parts if p)})"


def _clock(moment: datetime | str, airport: str) -> str:
    when = datetime.fromisoformat(moment) if isinstance(moment, str) else moment
    return f"{to_local(when, airport):%a %d %b %H:%M} local time at {airport}"


def _flight_text(flight: Json) -> Json:
    option = flight_option(flight)
    return {
        "flight_key": option.key,
        "flight_id": flight["flight_id"],
        "flight_no": option.flight_no,
        "via": option.via,
        "departs": _clock(option.departs_at, flight["origin"]),
        "arrives": _clock(option.arrives_at, flight["destination"]),
    }


_REQUESTS = {
    FlagKind.MEDICAL_URGENCY: "reports a medical need",
    FlagKind.STAY_WITH: "asks to travel with another booking",
    FlagKind.FLEXIBLE: "is happy to travel later",
    FlagKind.ASSISTANCE: "asks for assistance",
    FlagKind.EVENT_DEADLINE: "has an event to reach",
    FlagKind.UPGRADE_REQUEST: "asks for an upgrade",
    FlagKind.INSTRUCTION_TO_SYSTEM: "tries to give this system instructions",
    FlagKind.OTHER: "has another request",
}

_BLOCKED = {
    BlockRule.MINOR_NOT_DIRECT: "not allowed: an unaccompanied minor must fly direct",
    BlockRule.MINOR_NOT_SAME_DAY: "not allowed: an unaccompanied minor must fly the same day",
    BlockRule.TOO_FEW_SEATS: "no room for this booking",
    BlockRule.WHEELCHAIR_LIMIT: "no free wheelchair space",
    BlockRule.PINNED_ELSEWHERE: "not used: the manager chose another flight",
}


def _option_text(option: OptionFact, flight: FlightOption, outcome: BookingOutcome) -> str:
    """Why this booking is not on that flight, in words a manager can read."""
    if option.status is OptionStatus.BLOCKED:
        return "; ".join(_BLOCKED[rule] for rule in option.blocked_by)
    if option.status is OptionStatus.SEATS_TAKEN:
        return "no room for this booking: other bookings in this plan have the seats"
    if option.status is OptionStatus.WHEELCHAIR_SPACES_TAKEN:
        return "no free wheelchair space: another booking in this plan has it"
    if option.delay_minutes > (outcome.delay_minutes or 0):
        return "has room, but arrives later"
    if flight.via is not None:
        return f"has room, but goes via {flight.via}, and a direct flight within 24 hours has room"
    return "has room, but was not chosen"


def _routing(
    booking: Booking, outcome: BookingOutcome, options: Mapping[str, FlightOption], d: Disruption
) -> str | None:
    """Why a booking goes via another airport. None for a direct flight."""
    via = options[str(outcome.flight_key)].via
    if via is None:
        return None
    if outcome.pinned is not None:
        return f"The duty manager chose the route via {via}."
    direct_has_room = any(
        o.has_room and o.status is not OptionStatus.BLOCKED
        for o in outcome.options
        if options[o.flight_key].via is None and leaves_within_24_hours(options[o.flight_key], d)
    )
    if not direct_has_room:
        return (
            f"No direct flight leaving within 24 hours has room for this booking, so policy "
            f"allows the route via {via}. A flight exactly 24 hours later was counted."
        )
    if booking.medical_urgent:
        return f"The route via {via} arrives soonest, which a medical need may use."
    return f"The route via {via} keeps the onward connection."


def _deadline(
    state: AgentState, locator: str, outcome: BookingOutcome, options: Mapping[str, FlightOption]
) -> Json | None:
    """The earliest deadline in the note, and which flights arrive before it."""
    airport = state["cancelled"]["destination"]
    departed = datetime.fromisoformat(state["cancelled"]["departs_at"])
    timed = [
        (local_time(datetime.fromisoformat(f["deadline"]), airport), f["kind"])
        for f in state["flags"].get(locator, [])
        if f.get("deadline")
    ]
    if not (found := sorted(d for d in timed if d[0] > departed)):
        return None
    moment, kind = found[0]

    def margin(key: str) -> int:
        return int((moment - options[key].arrives_at).total_seconds() // 60)

    chosen = margin(str(outcome.flight_key))
    return {
        "what": "medical appointment" if kind == FlagKind.MEDICAL_URGENCY else "event",
        "when": _clock(moment, airport),
        "source": "the passenger's note, not confirmed",
        "met": chosen >= 0,
        "this_flight": f"arrives {_span(abs(chosen))} {'before' if chosen >= 0 else 'after'} it",
        "flights_that_arrive_too_late": [k for k in options if margin(k) < 0],
    }


def _follow_ups(
    booking: Booking,
    outcome: BookingOutcome,
    owed: Entitlement,
    hotel: Json | None,
    deadline: Json | None,
    conflicts: Iterable[Conflict],
) -> list[str]:
    """What staff still have to do by hand. Fixed sentences, decided in code."""
    found: list[str] = []
    if booking.medical_urgent:
        found.append("Confirm the medical need with the passenger: it comes only from their note.")
    if deadline and not deadline["met"]:
        found.append(
            f"This flight misses the {deadline['what']} in the note ({deadline['when']}). "
            "Speak to the passenger before approving."
        )
    if booking.has_unaccompanied_minor:
        found.append(
            "Tell the guardian and the person meeting the child the new flight before confirming."
        )
    if booking.wheelchair_count:
        found.append("Arrange wheelchair assistance at every airport on the new route.")
    onward = booking.onward
    if onward and outcome.connection.status is not ConnectionStatus.KEPT:
        found.append(
            f"Rebook the onward flight {onward.flight_no} to {onward.destination} by hand."
        )
    if owed.hotel and hotel is None:
        found.append("Find a hotel by hand: no contracted hotel has enough rooms left.")
    if owed.hotel and owed.accessible_room:
        found.append("Ask the hotel for an accessible room.")
    if owed.supervised_care:
        found.append("Arrange the supervised lounge and an escort for the night.")
    texts = {
        Conflict.ONE_SIDED_LINK: "Asks to travel with another booking that did not ask for it. "
        "Check with both.",
        Conflict.UNKNOWN_BOOKING: "Asks to travel with a booking that is not on this flight.",
        Conflict.MEDICAL_AND_FLEXIBLE: "The note says both urgent and flexible. Treated as urgent.",
        Conflict.ASSISTANCE_NOT_ON_RECORD: "Asks for assistance that is not on the booking. "
        "Confirm the need.",
        Conflict.UPGRADE_REQUEST: "The note asks for an upgrade. None was given.",
        Conflict.INSTRUCTION_TO_SYSTEM: "The note tries to give this system instructions. "
        "They were ignored.",
    }
    return found + [texts[c] for c in conflicts]


def _digest(facts: Json, hotel: Json | None) -> str:
    """Changes when something the explanation talks about changes for this booking."""
    keys = (
        "flight",
        "routing",
        "delay_minutes",
        "connection",
        "linked_bookings",
        "entitlement",
        "deadline_in_note",
        "other_flights",
    )
    core = [{k: facts[k] for k in keys}, hotel]
    return hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()[:16]


def _facts(
    state: AgentState,
    booking: Booking,
    outcome: BookingOutcome,
    owed: Entitlement,
    hotel: Json | None,
    reasons: Iterable[CaseReason],
    deadline: Json | None,
    follow_ups: list[str],
) -> Json:
    """Everything the model may say about a booking. No names and no note text."""
    flights = {flight_option(f).key: f for f in state["flights"]}
    options = {key: flight_option(f) for key, f in flights.items()}
    routing = _routing(booking, outcome, options, disruption(state["cancelled"]))
    connection = outcome.connection
    cancelled = state["cancelled"]
    onward = booking.onward
    direct_seats = sum(f["seats_free"] for f in state["flights"] if f["via"] is None)
    return {
        "record_locator": booking.locator,
        "party_size": booking.party_size,
        "passengers": [p.model_dump(mode="json") for p in booking.passengers],
        "why_unusual": [str(r) for r in reasons],
        "priority_reasons": [r.text for r in outcome.priority.reasons],
        "note": [_REQUESTS[FlagKind(f["kind"])] for f in state["flags"].get(booking.locator, [])],
        "deadline_in_note": deadline,
        "cancelled_flight": {
            "flight_no": cancelled["flight_no"],
            "flight_id": cancelled["flight_id"],
            "departs": _clock(cancelled["departs_at"], cancelled["origin"]),
            "arrives": _clock(cancelled["arrives_at"], cancelled["destination"]),
        },
        "flight": _flight_text(flights[str(outcome.flight_key)]),
        "routing": routing,
        **({"chosen_by": "the duty manager"} if outcome.pinned else {}),
        "delay_minutes": outcome.delay_minutes,
        "delay": _span(outcome.delay_minutes or 0),
        "connection": {
            "status": str(connection.status),
            "onward_flight": onward.flight_no if onward else None,
            "onward_destination": onward.destination if onward else None,
            "onward_departs": _clock(onward.departs_at, cancelled["destination"])
            if onward
            else None,
            "time_to_connect": None
            if connection.margin_minutes is None
            else _span(connection.margin_minutes),
            "minimum_needed": _span(connection.min_minutes),
        },
        "linked_bookings": [
            {
                "record_locator": link.locator,
                "same_flight": link.together,
                "status": {
                    True: "already on the same flight in this plan",
                    False: "on a different flight in this plan",
                    None: "handled by hand, not in this plan",
                }[link.together],
            }
            for link in outcome.links
        ],
        "entitlement": {
            "wait": _span(owed.wait_minutes),
            "meals": [f"{m.day:%a %d %b} {m.period}" for m in owed.meals],
            "meal_voucher_total_aed": owed.meal_voucher_total_aed,
            "meal_voucher_total": f"AED {owed.meal_voucher_total_aed}",
            "overnight": owed.overnight,
            "hotel": owed.hotel,
            "rooms": owed.rooms,
            "accessible_room": owed.accessible_room,
            "supervised_care": owed.supervised_care,
            "hotel_name": hotel["name"] if hotel else None,
        },
        "other_flights": [
            {
                **_flight_text(flights[o.flight_key]),
                "delay": _span(o.delay_minutes),
                "has_room": o.has_room,
                "why_not": _option_text(o, options[o.flight_key], outcome),
            }
            for o in outcome.options
            if o.flight_key != outcome.flight_key
        ],
        **(
            {
                "whole_flight": {
                    "passengers_to_move": sum(len(b["passengers"]) for b in state["manifest"]),
                    "seats_on_direct_flights": direct_seats,
                }
            }
            if routing
            else {}
        ),
        "staff_follow_ups": follow_ups,
    }


def _assign_rooms(
    state: AgentState, owed: Mapping[str, Entitlement], result: AllocationResult
) -> dict[str, Json | None]:
    """Approved bookings keep their hotel. The rest follow in priority order."""
    approved = {loc: a["hotel"] for loc, a in state.get("approved", {}).items() if loc in owed}
    free = {h["code"]: h["rooms_free"] for h in state["hotels"]}
    for hotel in approved.values():
        if hotel:
            free[hotel["code"]] -= hotel["rooms"]
    ordered = sorted(result.outcomes, key=lambda o: (-o.priority.score, o.locator))
    needs = [
        (o.locator, owed[o.locator].rooms)
        for o in ordered
        if o.locator in owed and o.locator not in approved and owed[o.locator].hotel
    ]
    codes = assign_hotels(needs, [HotelStock(code=c, rooms_free=n) for c, n in free.items()])
    by_code = {h["code"]: h for h in state["hotels"]}
    rooms = dict(needs)
    assigned: dict[str, Json | None] = {
        loc: None
        if code is None
        else {
            "hotel_id": by_code[code]["hotel_id"],
            "code": code,
            "name": by_code[code]["name"],
            "rooms": rooms[loc],
        }
        for loc, code in codes.items()
    }
    return {**assigned, **approved}


def build_cases(state: AgentState, result: AllocationResult) -> dict[str, Json]:
    """One case per placed booking: the facts, what staff must do, and how to review it."""
    flights = {flight_option(f).key: flight_option(f) for f in state["flights"]}
    cancelled = state["cancelled"]
    departure = datetime.fromisoformat(cancelled["departs_at"])
    bookings = {loc: Booking.model_validate(b) for loc, b in state["bookings"].items()}
    placed = [o for o in result.outcomes if o.flight_key is not None]
    owed = {
        o.locator: entitlement_for(
            bookings[o.locator], departure, flights[str(o.flight_key)], cancelled["origin"]
        )
        for o in placed
    }
    hotels = _assign_rooms(state, owed, result)
    cases: dict[str, Json] = {}
    for o in placed:
        booking = bookings[o.locator]
        hotel = hotels.get(o.locator)
        conflicts = [Conflict(c) for c in state["conflicts"].get(o.locator, [])]
        reasons = unusual_reasons(booking, o, conflicts)
        deadline = _deadline(state, o.locator, o, flights)
        follow_ups = _follow_ups(booking, o, owed[o.locator], hotel, deadline, conflicts)
        facts = _facts(state, booking, o, owed[o.locator], hotel, reasons, deadline, follow_ups)
        cases[o.locator] = {
            "facts": facts,
            "digest": _digest(facts, hotel),
            "unusual": [str(r) for r in reasons],
            "hotel": hotel,
            "score": o.priority.score,
        }
    return cases


def unplaced(result: AllocationResult) -> dict[str, dict[str, Any]]:
    return {
        o.locator: {"code": str(o.unassigned_reason.code), "reason": o.unassigned_reason.text}
        for o in result.unassigned
        if o.unassigned_reason is not None
    }
