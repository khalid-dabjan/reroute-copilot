"""Graph state. Plain JSON only, so a checkpoint can be read by any version of the code."""

from typing import Annotated, Any, TypedDict

Json = dict[str, Any]


def _merge(old: dict[str, Json], new: dict[str, Json]) -> dict[str, Json]:
    """Parallel review tasks each add their own booking."""
    return {**old, **new}


class AgentState(TypedDict, total=False):
    run_id: str
    flight_no: str  # the cancelled flight

    # load
    cancelled: Json
    flights: list[Json]
    hotels: list[Json]
    manifest: list[Json]  # as the MCP server returns it, notes included

    # interpret_notes and assess, keyed by record locator
    read_flags: dict[str, list[Json]]
    bookings: dict[str, Json]  # domain bookings after merging the flags
    flags: dict[str, list[Json]]
    ignored_flags: dict[str, list[Json]]
    conflicts: dict[str, list[str]]

    # allocate
    cases: dict[str, Json]  # facts, digest, unusual reasons, hotel, follow-ups

    # review_cases and verify
    reviews: Annotated[dict[str, Json], _merge]
    verified: dict[str, str]  # locator to the digest of the facts its explanation matches
    retry: dict[str, list[str]]  # locator to the problems of its first attempt

    # results
    manual: dict[str, Json]  # locator to code and reason
    plan_version: int

    # human_review and apply_decisions
    submission: Json
    approved: dict[str, Json]  # locator to flight_key and hotel
    pins: dict[str, str]  # locator to the flight the manager picked


class CaseInput(TypedDict):
    """What one parallel review task gets."""

    run_id: str
    on_date: str
    locator: str
    case: Json
    attempt: int
    problems: list[str]
    sections: list[Json]  # retrieved in the first attempt
