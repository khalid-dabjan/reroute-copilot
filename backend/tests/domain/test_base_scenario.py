from datetime import timedelta

from app.domain.allocator import allocate
from app.domain.facts import AllocationResult, ConnectionStatus, UnassignedCode
from app.domain.models import Booking
from tests.domain.base_scenario import base_inputs, locator_of
from tests.domain.factories import DISRUPTION, booking, flight, pax


def _base() -> tuple[AllocationResult, dict[str, str]]:
    bookings, flights, disruption, scenario = base_inputs()
    result = allocate(bookings, flights, disruption)
    names = [b.passengers[0].last_name for b in scenario.bookings]
    return result, {name: locator_of(scenario, name) for name in names}


def test_base_scenario_places_everyone_sensibly() -> None:
    result, loc = _base()
    flights = {f.key: f for f in base_inputs()[1]}
    assert result.solver_status == "OPTIMAL"
    assert result.unassigned == ()
    assert sum(o.party_size for o in result.outcomes) == 40

    mila = flights[result.outcome(loc["Novak"]).flight_key or ""]
    assert mila.via is None
    assert mila.departure_date == DISRUPTION.disruption_date

    ellison = flights[result.outcome(loc["Ellison"]).flight_key or ""]
    assert ellison.wheelchair_limit >= 1

    clarke = flights[result.outcome(loc["Clarke"]).flight_key or ""]
    assert clarke.arrives_at.date() == DISRUPTION.disruption_date

    delgado = result.outcome(loc["Delgado"])
    assert delgado.connection.status is ConnectionStatus.KEPT

    berg = flights[result.outcome(loc["Berg"]).flight_key or ""]
    assert berg.departure_date == DISRUPTION.disruption_date + timedelta(days=1)

    # 35 direct seats leave within 24 hours for 40 people, so exactly 5 go via CDG.
    rerouted = [o for o in result.outcomes if flights[o.flight_key or ""].via]
    assert sum(o.party_size for o in rerouted) == 5

    raman, weiss = result.outcome(loc["Raman"]), result.outcome(loc["Weiss"])
    assert raman.flight_key == weiss.flight_key


def test_base_scenario_is_repeatable() -> None:
    assert _base()[0] == _base()[0]


def test_impossible_scenario_lists_everyone_with_a_reason() -> None:
    minor = booking("MINOR1", pax(11, minor=True))
    crowd: list[Booking] = [booking(f"CROWD{i}", pax(), pax()) for i in range(3)]
    only_via = flight("FCR201", seats=3, via="CDG")
    tomorrow = flight("FCR101", day=1, seats=1)
    result = allocate([minor, *crowd], [only_via, tomorrow], DISRUPTION)

    minor_out = result.outcome("MINOR1")
    assert minor_out.unassigned_reason is not None
    assert minor_out.unassigned_reason.code is UnassignedCode.NO_ELIGIBLE_FLIGHT

    placed = [o for o in result.outcomes if o.flight_key is not None]
    left = [o for o in result.outcomes if o.locator.startswith("CROWD") and o.flight_key is None]
    assert len(placed) == 1
    assert len(left) == 2
    for outcome in left:
        assert outcome.unassigned_reason is not None
        assert outcome.unassigned_reason.code is UnassignedCode.NO_SEATS_LEFT
    assert len(result.unassigned) == 3
