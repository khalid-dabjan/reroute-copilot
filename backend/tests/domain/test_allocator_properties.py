"""Property-based checks on random small instances. The invariants must hold for any input."""

from collections import defaultdict

from hypothesis import given, settings
from hypothesis import strategies as st

from app.domain.allocator import PinConflictError, allocate
from app.domain.facts import AllocationResult, OptionStatus
from app.domain.models import Booking, FlightOption, LoyaltyTier, Pin, PinReason
from app.domain.rules import leaves_within_24_hours, makes_connection, static_blocks
from tests.domain.factories import DISRUPTION, at, booking, flight, onward, pax

LOCATORS = [f"BK{i:04d}" for i in range(8)]


@st.composite
def flights(draw: st.DrawFn) -> list[FlightOption]:
    count = draw(st.integers(1, 4))
    result = []
    for i in range(count):
        day = draw(st.integers(0, 1))
        # Hour 4 on day 1 is exactly 24 hours after the cancelled departure.
        depart_hour = draw(st.integers(4, 15))
        result.append(
            flight(
                f"FCR{100 + i}",
                day=day,
                departs=(depart_hour, 0),
                arrives=(depart_hour + 7, draw(st.sampled_from([0, 30]))),
                seats=draw(st.integers(0, 6)),
                wheelchairs=draw(st.integers(0, 2)),
                via=draw(st.sampled_from([None, None, "CDG"])),
            )
        )
    return result


@st.composite
def bookings(draw: st.DrawFn) -> list[Booking]:
    locators = LOCATORS[: draw(st.integers(1, len(LOCATORS)))]
    result = []
    for locator in locators:
        minor = draw(st.booleans()) and draw(st.booleans())
        if minor:
            passengers = [pax(draw(st.integers(5, 15)), minor=True)]
        else:
            passengers = [
                pax(
                    draw(st.integers(0, 80)),
                    tier=draw(st.sampled_from(list(LoyaltyTier))),
                    wheelchair=draw(st.integers(0, 5)) == 0,
                )
                for _ in range(draw(st.integers(1, 4)))
            ]
        onward_hour = draw(st.none() | st.integers(12, 23))
        others = [x for x in locators if x != locator]
        result.append(
            booking(
                locator,
                *passengers,
                onward=None if onward_hour is None else onward(at(0, onward_hour)),
                medical=draw(st.integers(0, 6)) == 0,
                flexible=draw(st.integers(0, 4)) == 0,
                linked=tuple(draw(st.lists(st.sampled_from(others), max_size=1))) if others else (),
            )
        )
    return result


@st.composite
def instances(draw: st.DrawFn) -> tuple[list[Booking], list[FlightOption], list[Pin]]:
    fs = draw(flights())
    bs = draw(bookings())
    pinned = draw(st.lists(st.sampled_from(bs), max_size=3, unique_by=lambda b: b.locator))
    pins = [
        Pin(
            locator=b.locator,
            flight_key=draw(st.sampled_from(fs)).key,
            reason=draw(st.sampled_from(list(PinReason))),
        )
        for b in pinned
    ]
    return bs, fs, pins


def pins_conflict(bs: list[Booking], fs: list[FlightOption], pins: list[Pin]) -> bool:
    """Independent oracle: do the pins alone break a hard rule?"""
    by_locator = {b.locator: b for b in bs}
    by_key = {f.key: f for f in fs}
    seats: dict[str, int] = defaultdict(int)
    chairs: dict[str, int] = defaultdict(int)
    for pin in pins:
        b, f = by_locator[pin.locator], by_key[pin.flight_key]
        if static_blocks(b, f, DISRUPTION, pinned_key=None):
            return True
        seats[f.key] += b.party_size
        chairs[f.key] += b.wheelchair_count
    return any(seats[k] > by_key[k].seats_available for k in seats) or any(
        chairs[k] > by_key[k].wheelchair_limit for k in chairs
    )


def solve(
    instance: tuple[list[Booking], list[FlightOption], list[Pin]],
) -> AllocationResult | None:
    bs, fs, pins = instance
    try:
        result = allocate(bs, fs, DISRUPTION, pins=pins)
    except PinConflictError:
        assert pins_conflict(bs, fs, pins)
        return None
    assert not pins_conflict(bs, fs, pins)
    return result


PROPERTY_SETTINGS = settings(max_examples=60, deadline=None)


@PROPERTY_SETTINGS
@given(instances())
def test_capacity_and_wheelchair_limits_never_exceeded(
    instance: tuple[list[Booking], list[FlightOption], list[Pin]],
) -> None:
    result = solve(instance)
    if result is None:
        return
    bs, fs, _ = instance
    by_locator = {b.locator: b for b in bs}
    for f in fs:
        on_flight = [by_locator[o.locator] for o in result.outcomes if o.flight_key == f.key]
        assert sum(b.party_size for b in on_flight) <= f.seats_available
        assert sum(b.wheelchair_count for b in on_flight) <= f.wheelchair_limit


@PROPERTY_SETTINGS
@given(instances())
def test_bookings_never_split_and_never_on_a_blocked_flight(
    instance: tuple[list[Booking], list[FlightOption], list[Pin]],
) -> None:
    result = solve(instance)
    if result is None:
        return
    bs, fs, _ = instance
    by_locator = {b.locator: b for b in bs}
    by_key = {f.key: f for f in fs}
    for outcome in result.outcomes:
        b = by_locator[outcome.locator]
        assert outcome.party_size == len(b.passengers)
        if outcome.flight_key is not None:
            assert not static_blocks(b, by_key[outcome.flight_key], DISRUPTION, pinned_key=None)


@PROPERTY_SETTINGS
@given(instances())
def test_pins_always_respected(
    instance: tuple[list[Booking], list[FlightOption], list[Pin]],
) -> None:
    result = solve(instance)
    if result is None:
        return
    for pin in instance[2]:
        outcome = result.outcome(pin.locator)
        assert outcome.flight_key == pin.flight_key
        assert outcome.pinned is pin.reason


@PROPERTY_SETTINGS
@given(instances())
def test_every_booking_is_either_assigned_or_unassigned_with_a_reason(
    instance: tuple[list[Booking], list[FlightOption], list[Pin]],
) -> None:
    result = solve(instance)
    if result is None:
        return
    assert sorted(o.locator for o in result.outcomes) == sorted(b.locator for b in instance[0])
    for outcome in result.outcomes:
        assert (outcome.flight_key is None) == (outcome.unassigned_reason is not None)
    assert {o.locator for o in result.unassigned} == {
        o.locator for o in result.outcomes if o.flight_key is None
    }


@PROPERTY_SETTINGS
@given(instances())
def test_facts_match_the_assignment(
    instance: tuple[list[Booking], list[FlightOption], list[Pin]],
) -> None:
    result = solve(instance)
    if result is None:
        return
    bs, fs, _ = instance
    by_locator = {b.locator: b for b in bs}
    by_key = {f.key: f for f in fs}
    passengers_on: dict[str, int] = defaultdict(int)
    occupants: dict[str, list[str]] = defaultdict(list)
    for o in result.outcomes:
        if o.flight_key is not None:
            passengers_on[o.flight_key] += o.party_size
            occupants[o.flight_key].append(o.locator)

    for outcome in result.outcomes:
        b = by_locator[outcome.locator]
        assert [opt.flight_key for opt in outcome.options] == [
            f.key for f in sorted(fs, key=lambda f: (f.departs_at, f.flight_no))
        ]
        chosen = [opt for opt in outcome.options if opt.status is OptionStatus.CHOSEN]
        assert [c.flight_key for c in chosen] == (
            [] if outcome.flight_key is None else [outcome.flight_key]
        )
        for opt in outcome.options:
            f = by_key[opt.flight_key]
            assert (opt.status is OptionStatus.BLOCKED) == bool(opt.blocked_by)
            if opt.status is OptionStatus.SEATS_TAKEN:
                assert passengers_on[f.key] + b.party_size > f.seats_available
                assert sorted(opt.taken_by) == sorted(occupants[f.key])
            if outcome.flight_key is None:
                # Leaving a booking out costs more than anything else, so an
                # unassigned booking can have no free option left.
                assert opt.status is not OptionStatus.AVAILABLE_NOT_CHOSEN


@PROPERTY_SETTINGS
@given(instances())
def test_nobody_is_rerouted_while_a_direct_flight_within_24_hours_has_room(
    instance: tuple[list[Booking], list[FlightOption], list[Pin]],
) -> None:
    result = solve(instance)
    if result is None or result.solver_status != "OPTIMAL":
        return
    bs, fs, _ = instance
    by_locator = {b.locator: b for b in bs}
    by_key = {f.key: f for f in fs}
    for o in result.outcomes:
        b = by_locator[o.locator]
        if o.flight_key is None or o.pinned or b.medical_urgent:
            continue
        chosen = by_key[o.flight_key]
        if chosen.via is None or makes_connection(b, chosen, 90):
            continue
        for option in o.options:
            f = by_key[option.flight_key]
            if f.via is None and leaves_within_24_hours(f, DISRUPTION):
                assert option.status is not OptionStatus.AVAILABLE_NOT_CHOSEN
