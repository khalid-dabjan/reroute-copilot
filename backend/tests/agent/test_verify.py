"""Verification of one explanation against the facts and the sections it cites."""

from typing import Any

import pytest

from app.agent.schemas import CaseReview, PolicyClaim
from app.agent.verify import check_review
from app.policy.retrieve import RetrievedSection

FACTS: dict[str, Any] = {
    "record_locator": "ABC123",
    "cancelled_flight": {"flight_no": "FCR101", "departs": "Fri 15 Jan 08:00 AUH"},
    "flight": {
        "flight_key": "FCR105@2027-01-15",
        "flight_no": "FCR105",
        "departs": "Fri 15 Jan 18:00 AUH",
        "arrives": "Fri 15 Jan 21:30 LHR",
    },
    "delay_minutes": 600,
    "delay": "600 min (10 h)",
    "connection": {"status": "none"},
    "deadline_in_note": None,
    "linked_bookings": [],
    "other_flights": [
        {"flight_no": "FCR103", "has_room": False},
        {"flight_no": "FCR201", "has_room": False},
        {"flight_no": "FCR101", "has_room": True},
    ],
    "entitlement": {
        "wait": "600 min (10 h)",
        "meal_voucher_total_aed": 150,
        "meal_voucher_total": "AED 150",
        "hotel": False,
        "rooms": 0,
    },
}
SECTION = RetrievedSection(
    section_id="REBOOK-v3#2",
    doc_id="REBOOK",
    version=3,
    section_number=2,
    doc_title="Rebooking",
    section_title="Next available flight",
    text="Each booking is moved to the next available flight. Waits over five hours get "
    "a voucher of AED 75.",
)


def review(**changes: Any) -> CaseReview:
    base: dict[str, Any] = {
        "flight_key": "FCR105@2027-01-15",
        "delay_minutes": 600,
        "connection": "none",
        "hotel": False,
        "rooms": 0,
        "meal_voucher_total_aed": 150,
        "meets_deadline": None,
        "explanation": "FCR105 leaves at 18:00 and arrives 10 hours late. Vouchers: AED 150.",
        "claims": [
            PolicyClaim(
                kind="supports",
                claim="Moved to the next available flight.",
                section_id="REBOOK-v3#2",
                quote="moved to the next  available flight",
            )
        ],
    }
    return CaseReview(**{**base, **changes})


def problems(facts: dict[str, Any] = FACTS, **changes: Any) -> str:
    return " | ".join(check_review(review(**changes), facts, [SECTION]))


def test_a_correct_review_passes() -> None:
    assert problems() == ""


def test_structured_fields_must_match_the_facts() -> None:
    assert "flight_key" in problems(flight_key="FCR103@2027-01-15")
    assert "delay_minutes" in problems(delay_minutes=330)
    assert "connection" in problems(connection="kept")
    assert "hotel" in problems(hotel=True)
    assert "rooms" in problems(rooms=1)
    assert "meal_voucher_total_aed" in problems(meal_voucher_total_aed=300)


def test_flights_times_durations_and_amounts_in_the_text_must_be_known() -> None:
    assert "FCR999" in problems(explanation="Moved to FCR999.")
    assert "19:45" in problems(explanation="Leaves at 19:45.")
    assert "3 h" in problems(explanation="Arrives 3 hours late.")
    assert "45 min" in problems(explanation="A 45 minute wait.")
    assert "AED 900" in problems(explanation="They receive AED 900.")


def test_the_text_may_repeat_numbers_from_retrieved_policy() -> None:
    assert problems(explanation="The wait is over 5 hours, so AED 75 per meal applies.") == ""


def test_citations_are_checked() -> None:
    def claim(section_id: str, quote: str) -> list[PolicyClaim]:
        return [PolicyClaim(kind="concern", claim="x", section_id=section_id, quote=quote)]

    assert "not_retrieved" in problems(claims=claim("HOTEL-v2#3", "a hotel"))
    assert "quote_not_found" in problems(claims=claim("REBOOK-v3#2", "free upgrade"))
    assert "empty_quote" in problems(claims=claim("REBOOK-v3#2", "  "))


@pytest.mark.parametrize(
    "text",
    [
        # The false sentence from the first real run.
        "The manager may choose a later flight, and FCR201 and FCR103 have no seats taken.",
        "FCR103 has free seats.",
        "A seat is available on FCR201.",
        "FCR101 is full.",
        "Seats on the other flights, FCR103 and FCR101, are taken.",
        "FCR105 is used because FCR101 has no free seats.",
    ],
)
def test_a_false_seat_claim_is_rejected(text: str) -> None:
    assert "but the text says otherwise" in problems(explanation=text)


@pytest.mark.parametrize(
    "text",
    [
        "FCR105 is the next flight with free seats, because FCR201 and FCR103 are full.",
        "FCR201 and FCR103 have no free seats for this booking.",
        "FCR105 is the first flight with free seats after FCR103.",
        "FCR101 has room, but arrives later.",
        "FCR103 is full and FCR101 has room.",
        # True sentences from the first real run.
        "FCR103 and FCR201 have their seats taken, and the next available FCR101 is on Sat 16 Jan.",
        "FCR201 and FCR103 show seats taken and FCR101 the next day is available but not chosen.",
        "FCR103 and FCR201 have no seats for the booking, and the next-day FCR101 was not chosen.",
        "The earlier flights, FCR201, and FCR103 have no free seats.",
        # Wrongly rejected in the second real run.
        "Moved because other bookings in this plan have the seats on FCR103 and FCR201.",
        "FCR103 and FCR201 have no room for this booking and FCR101 goes via CDG when a direct "
        "flight has room.",
        "FCR101 was cancelled. A full refund is not needed.",
        "No contracted hotel has enough rooms, so find one by hand.",
    ],
)
def test_a_true_seat_claim_passes(text: str) -> None:
    assert problems(explanation=text) == ""


def test_internal_names_are_rejected() -> None:
    assert "seats_taken" in problems(explanation="FCR103 shows seats_taken.")


def test_a_request_that_is_already_met_is_not_handed_to_the_manager() -> None:
    linked = {"linked_bookings": [{"record_locator": "XYZ789", "same_flight": True}]}
    facts = {**FACTS, **linked}
    asks = "Please check whether XYZ789 can be placed on it too."
    assert "XYZ789 is already on the same flight" in problems(facts, explanation=asks)
    assert problems(facts, explanation="XYZ789 is on the same flight, as asked.") == ""


def test_a_deadline_must_be_mentioned_and_judged_correctly() -> None:
    deadline = {"when": "Sat 16 Jan 07:00 local time at LHR", "met": True}
    facts = {**FACTS, "deadline_in_note": deadline}
    good = "It arrives before the reported 07:00 admission on Sat 16 Jan."
    assert problems(facts, meets_deadline=True, explanation=good) == ""
    assert "must give the deadline" in problems(facts, meets_deadline=True)
    assert "meets_deadline" in problems(facts, meets_deadline=False, explanation=good)
