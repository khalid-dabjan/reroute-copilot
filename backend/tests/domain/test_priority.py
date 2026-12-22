from datetime import timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from app.domain.models import Booking, LoyaltyTier
from app.domain.priority import PriorityWeights, score_booking
from tests.domain.factories import DISRUPTION, at, booking, onward, pax

WEIGHTS = PriorityWeights()


def codes(b: Booking) -> list[str]:
    return [r.code for r in score_booking(b, DISRUPTION, WEIGHTS).reasons]


def test_plain_booking_gets_base_score_and_no_reasons() -> None:
    result = score_booking(booking("AAAAAA"), DISRUPTION, WEIGHTS)
    assert result.score == WEIGHTS.base
    assert result.reasons == ()


def test_unaccompanied_minor() -> None:
    result = score_booking(booking("AAAAAA", pax(11, minor=True)), DISRUPTION, WEIGHTS)
    assert result.score == WEIGHTS.base + WEIGHTS.unaccompanied_minor
    assert result.reasons[0].text == "Unaccompanied minor, age 11"


def test_medical_urgency() -> None:
    assert codes(booking("AAAAAA", medical=True)) == ["medical_urgent"]


def test_wheelchair_counted_once_per_booking() -> None:
    b = booking("AAAAAA", pax(wheelchair=True), pax(wheelchair=True))
    result = score_booking(b, DISRUPTION, WEIGHTS)
    assert result.score == WEIGHTS.base + WEIGHTS.wheelchair
    assert result.reasons[0].text == "2 wheelchair users"


def test_tight_connection_is_measured_from_the_original_arrival() -> None:
    tight = booking("AAAAAA", onward=onward(at(0, 13, 5)))
    loose = booking("BBBBBB", onward=onward(at(0, 20, 15)))
    assert codes(tight) == ["tight_connection"]
    assert "1 h 35 min after the original arrival" in (
        score_booking(tight, DISRUPTION, WEIGHTS).reasons[0].text
    )
    assert codes(loose) == []


def test_tight_connection_that_no_flight_can_make_adds_no_points() -> None:
    tight = booking("AAAAAA", onward=onward(at(0, 13, 5)))
    result = score_booking(tight, DISRUPTION, WEIGHTS, connection_reachable=False)
    assert result.score == WEIGHTS.base
    assert [(r.code, r.points) for r in result.reasons] == [("connection_unreachable", 0)]
    assert result.reasons[0].text == (
        "Onward flight FCR731 to DUB cannot be reached on any available flight"
    )


def test_young_children_under_six() -> None:
    family = booking("AAAAAA", pax(40), pax(4), pax(2), pax(5), pax(6))
    result = score_booking(family, DISRUPTION, WEIGHTS)
    assert result.score == WEIGHTS.base + WEIGHTS.young_children
    assert result.reasons[0].text == "Travelling with 3 children under 6"


def test_loyalty_uses_the_highest_tier_in_the_booking() -> None:
    b = booking("AAAAAA", pax(tier=LoyaltyTier.SILVER), pax(tier=LoyaltyTier.PLATINUM))
    result = score_booking(b, DISRUPTION, WEIGHTS)
    assert result.score == WEIGHTS.base + WEIGHTS.loyalty_platinum
    assert result.reasons[0].text == "Platinum loyalty member"


def test_flexible_adds_a_reason_but_no_points() -> None:
    result = score_booking(booking("AAAAAA", flexible=True), DISRUPTION, WEIGHTS)
    assert result.score == WEIGHTS.base
    assert [(r.code, r.points) for r in result.reasons] == [("flexible", 0)]


def test_wheelchair_outranks_loyalty() -> None:
    chair = score_booking(booking("AAAAAA", pax(wheelchair=True)), DISRUPTION, WEIGHTS)
    platinum = score_booking(booking("BBBBBB", pax(tier=LoyaltyTier.PLATINUM)), DISRUPTION, WEIGHTS)
    assert chair.score > platinum.score


def test_weights_that_let_normal_factors_reach_the_critical_band_are_rejected() -> None:
    with pytest.raises(ValidationError, match="critical"):
        PriorityWeights(medical_urgent=100, wheelchair=60, tight_connection=40)


bookings_without_critical_flags = st.builds(
    lambda n_adults, child_ages, tier, chair, conn_minutes, flexible: booking(
        "BBBBBB",
        *[pax(40, tier=tier, wheelchair=chair) for _ in range(n_adults)],
        *[pax(age) for age in child_ages],
        onward=None if conn_minutes is None else onward(at(0, 11, 30) + conn_minutes),
        flexible=flexible,
    ),
    st.integers(1, 3),
    st.lists(st.integers(0, 17), max_size=3),
    st.sampled_from(list(LoyaltyTier)),
    st.booleans(),
    st.none() | st.timedeltas(min_value=timedelta(0), max_value=timedelta(days=2)),
    st.booleans(),
)


@given(other=bookings_without_critical_flags, critical=st.sampled_from(["minor", "medical"]))
def test_nothing_outranks_a_medical_or_minor_case(other: Booking, critical: str) -> None:
    urgent = (
        booking("AAAAAA", pax(11, minor=True))
        if critical == "minor"
        else booking("AAAAAA", medical=True)
    )
    assert (
        score_booking(urgent, DISRUPTION, WEIGHTS).score
        > score_booking(other, DISRUPTION, WEIGHTS).score
    )
