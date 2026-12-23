"""The manager's decisions, checked in code before anything is stored or resumed."""

from collections.abc import Sequence
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agent.planning import fixed_flights, flight_option, run_allocation
from app.agent.state import AgentState
from app.domain.allocator import PinConflictError


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_locator: str = Field(pattern=r"^[A-Z0-9]{6}$")
    action: Literal["approve", "reject", "edit"]
    flight_key: str | None = Field(
        default=None,
        pattern=r"^FCR\d{1,4}@\d{4}-\d{2}-\d{2}$",
        description="Only for edit: the flight to use instead, such as FCR105@2027-01-15.",
    )

    @model_validator(mode="after")
    def _flight_only_for_edit(self) -> Self:
        if (self.action == "edit") != (self.flight_key is not None):
            raise ValueError("flight_key is required for edit and not allowed otherwise")
        return self


class StalePlanError(ValueError):
    """The decisions are about a plan version that is no longer current."""


class InvalidDecisionError(ValueError):
    """The decisions cannot be applied. The message says why."""


def pending(state: AgentState) -> list[str]:
    """Bookings that still need a decision, in a stable order."""
    closed = {*state.get("approved", {}), *state.get("manual", {})}
    return sorted(loc for loc in state.get("cases", {}) if loc not in closed)


def check_decisions(state: AgentState, plan_version: int, decisions: Sequence[Decision]) -> None:
    """Raise unless every decision fits the current plan and the edits can really work.

    Edits are tried with the real allocator, together with everything already approved and
    everything approved in this same submission.
    """
    current = state.get("plan_version", 0)
    if plan_version != current:
        raise StalePlanError(f"plan version {plan_version} is not current, version {current} is")
    locators = [d.record_locator for d in decisions]
    if not locators:
        raise InvalidDecisionError("no decisions given")
    if len(set(locators)) != len(locators):
        raise InvalidDecisionError("a booking may appear only once")
    if unknown := sorted(set(locators) - set(pending(state))):
        raise InvalidDecisionError(f"not waiting for a decision: {', '.join(unknown)}")

    keys = {flight_option(f).key for f in state["flights"]}
    fixed = fixed_flights(state)
    rejected = [d.record_locator for d in decisions if d.action == "reject"]
    for d in decisions:
        planned = state["cases"][d.record_locator]["facts"]["flight"]["flight_key"]
        if d.action == "approve":
            fixed[d.record_locator] = planned
        elif d.flight_key is not None:
            if d.flight_key not in keys:
                raise InvalidDecisionError(f"{d.record_locator}: no flight {d.flight_key}")
            if d.flight_key == planned:
                raise InvalidDecisionError(f"{d.record_locator} is already on {d.flight_key}")
            fixed[d.record_locator] = d.flight_key
    if any(d.action == "edit" for d in decisions):
        try:
            run_allocation(state, fixed=fixed, left_out=[*state.get("manual", {}), *rejected])
        except PinConflictError as error:
            raise InvalidDecisionError(f"this edit cannot work: {error}") from error
