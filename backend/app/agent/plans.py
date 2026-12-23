"""The plan document shown to the manager, and what changed since the last version."""

from typing import Any

from app.agent.state import AgentState, Json

_COMPARED = ("flight", "delay_minutes", "hotel", "connection", "status")


def _comparable(item: Json) -> Json:
    flight, hotel = item["flight"], item["hotel"]
    return {
        "flight": flight and flight["flight_key"],
        "delay_minutes": item["delay_minutes"],
        "hotel": hotel and f"{hotel['name']}, {hotel['rooms']} room(s)",
        "connection": item["connection"] and item["connection"]["status"],
        "status": item["status"],
    }


def changes_between(before: Json | None, after: Json) -> list[Json]:
    """Field by field, per booking. Empty for the first version."""
    if before is None:
        return []
    old = {b["record_locator"]: _comparable(b) for b in before["bookings"]}
    found: list[Json] = []
    for item in after["bookings"]:
        locator = item["record_locator"]
        new = _comparable(item)
        fields = [
            {"field": f, "before": old[locator][f], "after": new[f]}
            for f in _COMPARED
            if old[locator][f] != new[f]
        ]
        if fields:
            found.append({"record_locator": locator, "fields": fields})
    return found


def _item(state: AgentState, booking: Json) -> Json:
    locator = booking["record_locator"]
    case = state["cases"].get(locator)
    manual = state["manual"].get(locator)
    approved = state.get("approved", {}).get(locator)
    review = state.get("reviews", {}).get(locator, {}).get("review") if case else None
    if manual:
        review = None  # an explanation that failed its checks is never shown
    facts: Json = case["facts"] if case else {}
    return {
        "record_locator": locator,
        "booking_id": booking["booking_id"],
        "party_size": len(booking["passengers"]),
        "passengers": [
            {k: v for k, v in p.items() if k != "passenger_id"} for p in booking["passengers"]
        ],
        "status": "manual" if manual else "approved" if approved else "pending",
        "manual": manual,
        "case_type": "unusual" if case and case["unusual"] else "routine",
        "unusual_reasons": case["unusual"] if case else [],
        "priority_score": case["score"] if case else 0,
        "priority_reasons": facts.get("priority_reasons", []),
        "note_flags": state["flags"].get(locator, []),
        "ignored_flags": state["ignored_flags"].get(locator, []),
        "conflicts": state["conflicts"].get(locator, []),
        # For a manual booking this is only what code had picked. No seat is held for it.
        "flight": facts.get("flight"),
        "delay_minutes": facts.get("delay_minutes"),
        "delay": facts.get("delay"),
        "routing": facts.get("routing"),
        "deadline_in_note": facts.get("deadline_in_note"),
        "connection": facts.get("connection"),
        "entitlement": facts.get("entitlement"),
        "hotel": case["hotel"] if case else None,
        "staff_follow_ups": facts.get("staff_follow_ups", []),
        "explanation": review["explanation"] if review else None,
        "policy_claims": review["claims"] if review else [],
    }


def build_plan(state: AgentState, version: int, before: Json | None) -> Json:
    items = [_item(state, b) for b in state["manifest"]]
    items.sort(key=lambda i: (-i["priority_score"], i["record_locator"]))
    counts: dict[str, Any] = {
        status: sum(i["status"] == status for i in items)
        for status in ("pending", "approved", "manual")
    }
    plan: Json = {
        "version": version,
        "cancelled_flight": state["cancelled"]["flight_no"],
        "disruption_date": state["cancelled"]["departure_date"],
        "summary": {
            "bookings": len(items),
            "passengers": sum(i["party_size"] for i in items),
            **counts,
        },
        "bookings": items,
    }
    plan["changes"] = changes_between(before, plan)
    return plan
