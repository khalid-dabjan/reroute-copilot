"""Which policy searches a routine booking gets."""

from typing import Any

from app.agent.prompts import routine_queries

FACTS: dict[str, Any] = {
    "entitlement": {"meals": [], "hotel": False},
    "flight": {"via": None},
    "linked_bookings": [],
    "connection": {"status": "none"},
    "note": [],
    "other_flights": [],
}


def searches_reroute_rule(**changes: Any) -> bool:
    return any("rerouting" in q for q in routine_queries({**FACTS, **changes}))


def test_the_reroute_rule_is_retrieved_whenever_a_reroute_was_possible() -> None:
    assert not searches_reroute_rule()
    assert searches_reroute_rule(flight={"via": "CDG"})
    assert searches_reroute_rule(other_flights=[{"via": "CDG", "has_room": True}])
    assert not searches_reroute_rule(other_flights=[{"via": "CDG", "has_room": False}])
