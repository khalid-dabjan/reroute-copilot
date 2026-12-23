from app.domain.allocator import allocate
from app.domain.cases import CaseReason, unusual_reasons
from app.domain.notes import Conflict
from tests.domain.base_scenario import base_inputs, locator_of
from tests.domain.factories import DISRUPTION, booking, flight


def test_base_scenario_has_five_unusual_bookings_before_conflicts() -> None:
    bookings, flights, disruption, scenario = base_inputs()
    result = allocate(bookings, flights, disruption)
    found = {
        b.locator: reasons
        for b in bookings
        if (reasons := unusual_reasons(b, result.outcome(b.locator), ()))
    }
    assert found == {
        locator_of(scenario, "Novak"): (CaseReason.MINOR,),
        locator_of(scenario, "Clarke"): (CaseReason.MEDICAL,),
        locator_of(scenario, "Ellison"): (CaseReason.ASSISTANCE,),
        locator_of(scenario, "Keane"): (CaseReason.MISSED_CONNECTION,),
        locator_of(scenario, "Reid"): (CaseReason.MISSED_CONNECTION,),
    }


def test_conflicting_notes_make_a_booking_unusual() -> None:
    plain = booking("AAAAAA")
    outcome = allocate([plain], [flight("FCR103")], DISRUPTION).outcome("AAAAAA")
    assert unusual_reasons(plain, outcome, ()) == ()
    assert unusual_reasons(plain, outcome, (Conflict.ONE_SIDED_LINK,)) == (
        CaseReason.CONFLICTING_NOTES,
    )
