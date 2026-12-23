import random

import pytest

from app.domain.allocator import PinConflictError, allocate
from app.domain.facts import (
    BlockRule,
    ConnectionStatus,
    OptionStatus,
    UnassignedCode,
)
from app.domain.models import LoyaltyTier, Pin, PinReason
from app.domain.priority import PriorityWeights
from tests.domain.factories import DISRUPTION, at, booking, flight, onward, pax

EARLY = flight("FCR103", departs=(9, 30), arrives=(17, 0), seats=2)
LATE = flight("FCR105", departs=(14, 0), arrives=(21, 30), seats=10)
VIA = flight("FCR201", departs=(6, 10), arrives=(16, 40), seats=10, via="CDG")
TOMORROW = flight("FCR101", day=1, departs=(4, 0), arrives=(11, 30), seats=10)


def test_higher_priority_booking_gets_the_earlier_flight() -> None:
    result = allocate(
        [booking("PLAIN1", pax(), pax()), booking("CHAIR1", pax(), pax(wheelchair=True))],
        [EARLY, LATE],
        DISRUPTION,
    )
    assert result.solver_status == "OPTIMAL"
    assert result.outcome("CHAIR1").flight_key == EARLY.key
    assert result.outcome("PLAIN1").flight_key == LATE.key
    assert result.outcome("PLAIN1").delay_minutes == 600


def test_booking_is_never_split_even_when_seats_would_allow_part_of_it() -> None:
    family = booking("FAMILY", pax(), pax(), pax())
    result = allocate([family], [EARLY, LATE], DISRUPTION)
    outcome = result.outcome("FAMILY")
    assert outcome.flight_key == LATE.key
    early = outcome.option(EARLY.key)
    assert early.status is OptionStatus.BLOCKED
    assert early.blocked_by == (BlockRule.TOO_FEW_SEATS,)


def test_unaccompanied_minor_only_on_direct_same_day_flight() -> None:
    minor = booking("MINOR1", pax(11, minor=True))
    result = allocate([minor], [VIA, LATE, TOMORROW], DISRUPTION)
    outcome = result.outcome("MINOR1")
    assert outcome.flight_key == LATE.key
    assert outcome.option(VIA.key).blocked_by == (BlockRule.MINOR_NOT_DIRECT,)
    assert outcome.option(TOMORROW.key).blocked_by == (BlockRule.MINOR_NOT_SAME_DAY,)


def test_wheelchair_limit_is_shared_across_bookings() -> None:
    one_space = flight("FCR103", seats=10, wheelchairs=1)
    result = allocate(
        [booking("CHAIR1", pax(wheelchair=True)), booking("CHAIR2", pax(wheelchair=True))],
        [one_space, TOMORROW],
        DISRUPTION,
    )
    on_one_space = [o for o in result.outcomes if o.flight_key == one_space.key]
    assert len(on_one_space) == 1
    other = next(o for o in result.outcomes if o.flight_key == TOMORROW.key)
    option = other.option(one_space.key)
    assert option.status is OptionStatus.WHEELCHAIR_SPACES_TAKEN
    assert option.taken_by == (on_one_space[0].locator,)


def test_flight_without_wheelchair_space_is_blocked_by_rule() -> None:
    no_space = flight("FCR201", seats=10, wheelchairs=0, via="CDG")
    result = allocate([booking("CHAIR1", pax(wheelchair=True))], [no_space], DISRUPTION)
    outcome = result.outcome("CHAIR1")
    assert outcome.flight_key is None
    assert outcome.option(no_space.key).blocked_by == (BlockRule.WHEELCHAIR_LIMIT,)
    assert outcome.unassigned_reason is not None
    assert outcome.unassigned_reason.code is UnassignedCode.NO_ELIGIBLE_FLIGHT


def test_pin_is_respected_even_when_worse_and_counts_against_capacity() -> None:
    result = allocate(
        [booking("PINNED", pax(), pax()), booking("OTHER1", pax(wheelchair=True))],
        [EARLY, LATE],
        DISRUPTION,
        pins=[Pin(locator="PINNED", flight_key=EARLY.key, reason=PinReason.CONFIRMED)],
    )
    pinned = result.outcome("PINNED")
    assert pinned.flight_key == EARLY.key
    assert pinned.pinned is PinReason.CONFIRMED
    other = result.outcome("OTHER1")
    assert other.flight_key == LATE.key
    assert other.option(EARLY.key).status is OptionStatus.SEATS_TAKEN
    assert other.option(EARLY.key).taken_by == ("PINNED",)
    assert pinned.option(LATE.key).blocked_by == (BlockRule.PINNED_ELSEWHERE,)


def test_pin_that_breaks_a_hard_rule_raises() -> None:
    with pytest.raises(PinConflictError, match="minor_not_direct"):
        allocate(
            [booking("MINOR1", pax(11, minor=True))],
            [VIA],
            DISRUPTION,
            pins=[Pin(locator="MINOR1", flight_key=VIA.key, reason=PinReason.MANAGER)],
        )


def test_pins_that_overfill_a_flight_raise() -> None:
    with pytest.raises(PinConflictError, match="seats"):
        allocate(
            [booking("PINAAA", pax(), pax()), booking("PINBBB")],
            [EARLY],
            DISRUPTION,
            pins=[
                Pin(locator="PINAAA", flight_key=EARLY.key, reason=PinReason.CONFIRMED),
                Pin(locator="PINBBB", flight_key=EARLY.key, reason=PinReason.MANAGER),
            ],
        )


def test_pin_to_unknown_flight_raises() -> None:
    with pytest.raises(PinConflictError, match="unknown flight"):
        allocate(
            [booking("PINAAA")],
            [EARLY],
            DISRUPTION,
            pins=[Pin(locator="PINAAA", flight_key="FCR999@2027-01-15", reason=PinReason.MANAGER)],
        )


def test_linked_bookings_travel_together_when_possible() -> None:
    result = allocate(
        [
            booking("COLLA1", linked=("COLLB1",)),
            booking("COLLB1", linked=("COLLA1",)),
            booking("GOLDXX", pax(tier=LoyaltyTier.GOLD)),
        ],
        [EARLY, LATE],
        DISRUPTION,
    )
    a, b = result.outcome("COLLA1"), result.outcome("COLLB1")
    assert a.flight_key == b.flight_key
    assert a.links[0].locator == "COLLB1"
    assert a.links[0].together is True


def test_link_to_a_booking_outside_the_allocation_is_reported_as_unknown() -> None:
    result = allocate([booking("COLLA1", linked=("ZZZZZZ",))], [LATE], DISRUPTION)
    assert result.outcome("COLLA1").links[0].together is None


def test_connection_is_kept_when_a_flight_makes_it() -> None:
    connecting = booking("CONNEC", onward=onward(at(0, 20, 15), "FCR761", "JFK"))
    result = allocate([connecting], [EARLY, LATE], DISRUPTION)
    outcome = result.outcome("CONNEC")
    assert outcome.flight_key == EARLY.key
    assert outcome.connection.status is ConnectionStatus.KEPT
    assert outcome.connection.margin_minutes == 195
    assert outcome.option(LATE.key).keeps_connection is False


def test_connection_beats_a_little_extra_priority() -> None:
    one_seat = EARLY.model_copy(update={"seats_available": 1})
    result = allocate(
        [
            booking("CONNEC", onward=onward(at(0, 20, 15), "FCR761", "JFK")),
            booking("SILVER", pax(tier=LoyaltyTier.SILVER)),
        ],
        [one_seat, LATE],
        DISRUPTION,
    )
    assert result.outcome("CONNEC").flight_key == EARLY.key
    assert result.outcome("SILVER").flight_key == LATE.key


def test_unreachable_connection_does_not_win_an_early_seat() -> None:
    one_seat = EARLY.model_copy(update={"seats_available": 1})
    result = allocate(
        [
            booking("LOSTCN", onward=onward(at(0, 13, 5))),
            booking("SILVER", pax(tier=LoyaltyTier.SILVER)),
        ],
        [one_seat, LATE],
        DISRUPTION,
    )
    lost = result.outcome("LOSTCN")
    assert lost.priority.score == PriorityWeights().base
    assert result.outcome("SILVER").flight_key == one_seat.key
    assert lost.flight_key == LATE.key


def test_connection_already_unreachable_is_reported_as_such() -> None:
    result = allocate([booking("CONNEC", onward=onward(at(0, 13, 5)))], [EARLY], DISRUPTION)
    connection = result.outcome("CONNEC").connection
    assert connection.status is ConnectionStatus.UNREACHABLE
    assert connection.onward_flight_no == "FCR731"


def test_flexible_booking_moves_even_with_slightly_higher_priority() -> None:
    one_seat = EARLY.model_copy(update={"seats_available": 1})
    result = allocate(
        [
            booking("FLEXGO", pax(tier=LoyaltyTier.GOLD), flexible=True),
            booking("PLAINX"),
        ],
        [one_seat, TOMORROW],
        DISRUPTION,
    )
    assert result.outcome("PLAINX").flight_key == one_seat.key
    assert result.outcome("FLEXGO").flight_key == TOMORROW.key


def test_unassigned_when_seats_run_out_lowest_priority_first() -> None:
    result = allocate(
        [booking("PLAINX"), booking("MEDICL", medical=True)],
        [EARLY.model_copy(update={"seats_available": 1})],
        DISRUPTION,
    )
    assert result.outcome("MEDICL").flight_key == EARLY.key
    plain = result.outcome("PLAINX")
    assert plain.flight_key is None
    assert plain.unassigned_reason is not None
    assert plain.unassigned_reason.code is UnassignedCode.NO_SEATS_LEFT
    assert plain.option(EARLY.key).status is OptionStatus.SEATS_TAKEN
    assert plain.option(EARLY.key).taken_by == ("MEDICL",)
    assert [o.locator for o in result.unassigned] == ["PLAINX"]


def test_result_is_identical_for_shuffled_input() -> None:
    bookings = [booking(f"BK{i:04d}", *[pax() for _ in range(1 + i % 3)]) for i in range(12)]
    flights = [EARLY, LATE, VIA, TOMORROW]
    first = allocate(bookings, flights, DISRUPTION)
    rng = random.Random(7)  # noqa: S311 - test shuffle, not security
    for _ in range(3):
        shuffled_b, shuffled_f = bookings[:], flights[:]
        rng.shuffle(shuffled_b)
        rng.shuffle(shuffled_f)
        assert allocate(shuffled_b, shuffled_f, DISRUPTION) == first


def test_duplicate_locators_are_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        allocate([booking("SAMEXX"), booking("SAMEXX")], [LATE], DISRUPTION)


def test_a_pin_that_gives_up_the_connection_is_lost_not_unreachable() -> None:
    early = flight("FCR103", departs=(9, 0), arrives=(15, 0))
    late = flight("FCR105", departs=(14, 0), arrives=(21, 0))
    connecting = booking("AAAAAA", onward=onward(at(0, 17)))
    free = allocate([connecting], [early, late], DISRUPTION).outcome("AAAAAA")
    pin = Pin(locator="AAAAAA", flight_key=late.key, reason=PinReason.MANAGER)
    pinned = allocate([connecting], [early, late], DISRUPTION, pins=[pin]).outcome("AAAAAA")
    assert free.connection.status is ConnectionStatus.KEPT
    assert pinned.connection.status is ConnectionStatus.LOST
    # The manager's choice does not make the booking more or less urgent.
    assert pinned.priority == free.priority


DIRECT_24H = flight("FCR101", day=1, departs=(4, 0), arrives=(11, 30), seats=1)
DIRECT_LATER = flight("FCR101", day=1, departs=(4, 1), arrives=(11, 30), seats=1)


def test_a_direct_flight_exactly_24_hours_later_comes_before_a_reroute() -> None:
    assert allocate([booking("PLAIN1")], [VIA, DIRECT_24H], DISRUPTION).outcome(
        "PLAIN1"
    ).flight_key == (DIRECT_24H.key)
    # One minute past 24 hours, the reroute is allowed and arrives much earlier.
    later = allocate([booking("PLAIN1")], [VIA, DIRECT_LATER], DISRUPTION)
    assert later.outcome("PLAIN1").flight_key == VIA.key


def test_only_the_bookings_that_do_not_fit_are_rerouted_most_urgent_first() -> None:
    gold = booking("GOLD01", pax(tier=LoyaltyTier.GOLD))
    result = allocate([gold, booking("PLAIN1")], [VIA, DIRECT_24H], DISRUPTION)
    assert result.outcome("GOLD01").flight_key == VIA.key
    assert result.outcome("PLAIN1").flight_key == DIRECT_24H.key


def test_a_medical_need_may_be_rerouted_to_arrive_sooner() -> None:
    result = allocate([booking("MEDIC1", medical=True)], [VIA, DIRECT_24H], DISRUPTION)
    assert result.outcome("MEDIC1").flight_key == VIA.key


def test_a_reroute_that_alone_keeps_the_connection_is_allowed() -> None:
    connecting = booking("ONWARD", onward=onward(at(0, 20)))
    result = allocate([connecting], [VIA, DIRECT_24H], DISRUPTION)
    assert result.outcome("ONWARD").flight_key == VIA.key
    assert result.outcome("ONWARD").connection.status is ConnectionStatus.KEPT


def test_the_reroute_rule_never_leaves_a_booking_behind() -> None:
    result = allocate([booking("PLAIN1"), booking("PLAIN2")], [VIA, DIRECT_24H], DISRUPTION)
    assert result.unassigned == ()
