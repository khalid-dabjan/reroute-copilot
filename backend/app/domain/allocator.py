"""Seat allocation with OR-Tools CP-SAT. Code decides who flies where; the LLM never does.

Model: one bool per (booking, allowed flight) and one "unassigned" bool per booking, with
exactly one true. A booking is the unit of choice, so it can never be split.

Cost units: priority x passengers x minutes. Delay of a booking that is not flexible counts
`flexible_delay_divisor` times as much as delay of a flexible one.

Three levels, each worth more than everything below it: place everyone, then reroute as few
passengers as possible, then the least weighted delay.
"""

from collections.abc import Iterable, Sequence

from ortools.sat.python import cp_model
from pydantic import BaseModel, ConfigDict, Field

from app.domain.facts import AllocationResult, SolvedInput, build_result
from app.domain.models import Booking, Disruption, FlightOption, Pin
from app.domain.priority import PriorityResult, PriorityWeights, score_booking
from app.domain.rules import (
    avoids_a_reroute,
    delay_minutes,
    makes_connection,
    static_blocks,
)


class PinConflictError(ValueError):
    """The pins alone break a hard rule. A manager has to change them."""


class AllocationError(RuntimeError):
    """The solver found no solution within its limits."""


class AllocatorConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_connection_minutes: int = 90
    flexible_delay_divisor: int = Field(default=4, ge=1)
    connection_lost_minutes: int = 720  # losing a reachable connection is like 12 h of delay
    linked_split_minutes: int = 240
    random_seed: int = 7
    max_time_seconds: float = 10.0
    max_deterministic_time: float = 5.0


def _sorted_bookings(bookings: Iterable[Booking]) -> list[Booking]:
    ordered = sorted(bookings, key=lambda b: b.locator)
    locators = [b.locator for b in ordered]
    if len(set(locators)) != len(locators):
        raise ValueError("duplicate booking locators")
    return ordered


def _sorted_flights(flights: Iterable[FlightOption]) -> list[FlightOption]:
    ordered = sorted(flights, key=lambda f: (f.departs_at, f.flight_no))
    keys = [f.key for f in ordered]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate flights")
    return ordered


def _check_pins(
    pins: Sequence[Pin],
    bookings: Sequence[Booking],
    flights: Sequence[FlightOption],
    disruption: Disruption,
) -> dict[str, Pin]:
    by_locator = {b.locator: b for b in bookings}
    by_key = {f.key: f for f in flights}
    checked: dict[str, Pin] = {}
    seats = dict.fromkeys(by_key, 0)
    chairs = dict.fromkeys(by_key, 0)
    for pin in sorted(pins, key=lambda p: p.locator):
        if pin.locator not in by_locator:
            raise PinConflictError(f"pin for unknown booking {pin.locator}")
        if pin.flight_key not in by_key:
            raise PinConflictError(f"pin for {pin.locator} to unknown flight {pin.flight_key}")
        if pin.locator in checked:
            raise PinConflictError(f"more than one pin for {pin.locator}")
        b, f = by_locator[pin.locator], by_key[pin.flight_key]
        blocks = static_blocks(b, f, disruption, pinned_key=None)
        if blocks:
            rules = ", ".join(blocks)
            raise PinConflictError(f"pin {pin.locator} to {f.key} breaks: {rules}")
        seats[f.key] += b.party_size
        chairs[f.key] += b.wheelchair_count
        checked[pin.locator] = pin
    for f in flights:
        if seats[f.key] > f.seats_available:
            raise PinConflictError(f"pins on {f.key} need more seats than it has")
        if chairs[f.key] > f.wheelchair_limit:
            raise PinConflictError(f"pins on {f.key} need more wheelchair spaces than it has")
    return checked


def _linked_pairs(bookings: Sequence[Booking]) -> list[tuple[str, str]]:
    present = {b.locator for b in bookings}
    pairs = {
        tuple(sorted((b.locator, other)))
        for b in bookings
        for other in b.linked_locators
        if other in present and other != b.locator
    }
    return sorted((a, b) for a, b in pairs)


class _Costs:
    def __init__(
        self,
        bookings: Sequence[Booking],
        allowed: dict[str, list[FlightOption]],
        priorities: dict[str, PriorityResult],
        disruption: Disruption,
        config: AllocatorConfig,
    ) -> None:
        self.assign: dict[tuple[str, str], int] = {}
        for b in bookings:
            weight = priorities[b.locator].score * b.party_size
            delay_factor = 1 if b.flexible else config.flexible_delay_divisor
            reachable = any(
                makes_connection(b, f, config.min_connection_minutes) for f in allowed[b.locator]
            )
            for f in allowed[b.locator]:
                cost = weight * delay_factor * delay_minutes(f, disruption)
                if reachable and not makes_connection(b, f, config.min_connection_minutes):
                    cost += weight * config.flexible_delay_divisor * config.connection_lost_minutes
                self.assign[b.locator, f.key] = cost
        self.split: dict[tuple[str, str], int] = {}
        by_locator = {b.locator: b for b in bookings}
        for pair in _linked_pairs(bookings):
            people = sum(priorities[loc].score * by_locator[loc].party_size for loc in pair)
            self.split[pair] = people * config.flexible_delay_divisor * config.linked_split_minutes
        # One rerouted passenger costs more than any amount of delay.
        reroute_unit = self._worst_total(bookings) + 1
        for b in bookings:
            for key in avoids_a_reroute(
                b, allowed[b.locator], disruption, config.min_connection_minutes
            ):
                self.assign[b.locator, key] += reroute_unit * b.party_size
        # Larger than every other cost put together, so leaving a booking out is never
        # cheaper than any arrangement that places it. Weighted by priority and party size,
        # so when seats run out the lowest-priority passengers are left out first.
        self.unassigned_unit = self._worst_total(bookings) + 1
        self.unassigned = {
            b.locator: self.unassigned_unit * priorities[b.locator].score * b.party_size
            for b in bookings
        }

    def _worst_total(self, bookings: Sequence[Booking]) -> int:
        return sum(
            max((c for (loc, _), c in self.assign.items() if loc == b.locator), default=0)
            for b in bookings
        ) + sum(self.split.values())


def _allowed(
    bookings: Sequence[Booking],
    flights: Sequence[FlightOption],
    disruption: Disruption,
    pins: dict[str, Pin],
) -> dict[str, list[FlightOption]]:
    allowed: dict[str, list[FlightOption]] = {}
    for b in bookings:
        pin = pins.get(b.locator)
        pinned_key = pin.flight_key if pin else None
        allowed[b.locator] = [
            f for f in flights if not static_blocks(b, f, disruption, pinned_key=pinned_key)
        ]
    return allowed


_Vars = dict[tuple[str, str], cp_model.IntVar]


def _build_model(
    bookings: Sequence[Booking],
    flights: Sequence[FlightOption],
    allowed: dict[str, list[FlightOption]],
    pins: dict[str, Pin],
    costs: _Costs,
) -> tuple[cp_model.CpModel, _Vars]:
    model = cp_model.CpModel()
    x: _Vars = {
        (b.locator, f.key): model.new_bool_var(f"x_{b.locator}_{f.key}")
        for b in bookings
        for f in allowed[b.locator]
    }
    left_out = {b.locator: model.new_bool_var(f"unassigned_{b.locator}") for b in bookings}
    for b in bookings:
        model.add_exactly_one(
            [left_out[b.locator], *(x[b.locator, f.key] for f in allowed[b.locator])]
        )
    for locator, pin in pins.items():
        model.add(x[locator, pin.flight_key] == 1)
    for f in flights:
        on_f = [(b, x[b.locator, f.key]) for b in bookings if (b.locator, f.key) in x]
        model.add(sum(b.party_size * var for b, var in on_f) <= f.seats_available)
        model.add(sum(b.wheelchair_count * var for b, var in on_f) <= f.wheelchair_limit)

    split = {pair: model.new_bool_var(f"split_{pair[0]}_{pair[1]}") for pair in costs.split}
    for (first, second), var in split.items():
        for f in flights:
            xa, xb = x.get((first, f.key)), x.get((second, f.key))
            if xa is None and xb is None:
                continue
            diff = (0 if xa is None else xa) - (0 if xb is None else xb)
            model.add(diff <= var)
            model.add(-diff <= var)

    model.minimize(
        sum(cost * x[key] for key, cost in costs.assign.items())
        + sum(costs.unassigned[loc] * var for loc, var in left_out.items())
        + sum(costs.split[pair] * var for pair, var in split.items())
    )
    return model, x


def _solve(model: cp_model.CpModel, config: AllocatorConfig) -> tuple[cp_model.CpSolver, str]:
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = config.random_seed
    solver.parameters.max_time_in_seconds = config.max_time_seconds
    solver.parameters.max_deterministic_time = config.max_deterministic_time
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise AllocationError(f"solver returned {solver.status_name(status)}")
    return solver, solver.status_name(status)


def _priorities(
    bookings: Sequence[Booking],
    allowed: dict[str, list[FlightOption]],
    disruption: Disruption,
    weights: PriorityWeights,
    config: AllocatorConfig,
) -> dict[str, PriorityResult]:
    return {
        b.locator: score_booking(
            b,
            disruption,
            weights,
            connection_reachable=any(
                makes_connection(b, f, config.min_connection_minutes) for f in allowed[b.locator]
            ),
        )
        for b in bookings
    }


def score_all(
    bookings: Sequence[Booking], flights: Sequence[FlightOption], disruption: Disruption
) -> dict[str, PriorityResult]:
    """Priorities before anything is allocated or pinned, as allocate() would compute them."""
    ordered = _sorted_bookings(bookings)
    allowed = _allowed(ordered, _sorted_flights(flights), disruption, {})
    return _priorities(ordered, allowed, disruption, PriorityWeights(), AllocatorConfig())


def allocate(
    bookings: Sequence[Booking],
    flights: Sequence[FlightOption],
    disruption: Disruption,
    *,
    pins: Sequence[Pin] = (),
    weights: PriorityWeights | None = None,
    config: AllocatorConfig | None = None,
) -> AllocationResult:
    """Place every booking on one flight or list it as unassigned. Same input, same output."""
    weights = weights or PriorityWeights()
    config = config or AllocatorConfig()
    ordered_b = _sorted_bookings(bookings)
    ordered_f = _sorted_flights(flights)
    pin_map = _check_pins(pins, ordered_b, ordered_f, disruption)
    allowed = _allowed(ordered_b, ordered_f, disruption, pin_map)
    # Urgency does not depend on pins, so it is scored on every flight the rules allow.
    unpinned = _allowed(ordered_b, ordered_f, disruption, {})
    priorities = _priorities(ordered_b, unpinned, disruption, weights, config)
    costs = _Costs(ordered_b, allowed, priorities, disruption, config)
    model, x = _build_model(ordered_b, ordered_f, allowed, pin_map, costs)
    solver, status = _solve(model, config)

    assignment: dict[str, str | None] = {}
    for b in ordered_b:
        chosen = [f.key for f in allowed[b.locator] if solver.boolean_value(x[b.locator, f.key])]
        assignment[b.locator] = chosen[0] if chosen else None

    solved = SolvedInput(
        bookings=ordered_b,
        flights=ordered_f,
        disruption=disruption,
        pins=pin_map,
        priorities=priorities,
        assignment=assignment,
        min_connection_minutes=config.min_connection_minutes,
    )
    return build_result(solved, status, int(solver.objective_value))


__all__ = ["AllocationError", "AllocatorConfig", "PinConflictError", "allocate", "score_all"]
