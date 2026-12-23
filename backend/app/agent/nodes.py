"""The graph's nodes. Each returns only the state it changes, as plain JSON."""

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from langgraph.types import interrupt
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import prompts
from app.agent.decisions import Decision, pending
from app.agent.planning import (
    build_cases,
    disruption,
    domain_booking,
    fixed_flights,
    flight_option,
    run_allocation,
    unplaced,
)
from app.agent.plans import build_plan
from app.agent.schemas import CaseReview, NoteReading
from app.agent.state import AgentState, CaseInput, Json
from app.agent.tools import AirlineReads, CaseTools, section_text
from app.agent.verify import check_review
from app.config import Settings
from app.db.approvals import save_plan_approval
from app.db.models import DecisionBatch, ManualHandling, Plan
from app.db.trace import Event, Tracer
from app.domain.allocator import score_all
from app.domain.notes import NoteFlag, merge_flags
from app.llm.budget import BudgetExceededError
from app.llm.client import LLMClient, LLMOutputError, Task
from app.policy.embedding import Embedder
from app.policy.retrieve import RetrievedSection

logger = logging.getLogger(__name__)

MAX_REVIEW_STEPS = 6

MANUAL_REASONS = {
    "budget_reached": "The AI budget for this run was reached before this booking was reviewed.",
    "note_unread": "The passenger's note could not be read automatically. Read it by hand.",
    "no_explanation": "No usable explanation was produced for this booking.",
    "failed_checks": "The explanation failed its automatic checks twice.",
    "rejected": "The duty manager rejected the proposed plan.",
}


@dataclass(frozen=True)
class Deps:
    settings: Settings
    sessionmaker: async_sessionmaker[AsyncSession]
    reads: AirlineReads
    llm: LLMClient
    embedder: Embedder
    tracer: Tracer


def _manual(code: str) -> Json:
    return {"code": code, "reason": MANUAL_REASONS[code]}


def _failure_code(error: Exception, otherwise: str) -> str:
    return "budget_reached" if isinstance(error, BudgetExceededError) else otherwise


# A node does its work and returns the state update and a one-line summary for the trace.
type Work[S] = Callable[[S], Awaitable[tuple[dict[str, Any], str]]]


class Node[S](Protocol):
    async def __call__(self, state: S) -> dict[str, Any]: ...


def traced[S: Any](tracer: Tracer, name: str, work: Work[S]) -> Node[S]:
    async def node(state: S) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        subject = state.get("locator")
        await tracer.emit(run_id, Event("node", name, "started", f"{name} started", subject))
        started = time.monotonic()
        try:
            changes, summary = await work(state)
        except Exception as error:
            summary = f"{name} failed: {type(error).__name__}"
            await tracer.emit(run_id, Event("node", name, "failed", summary, subject))
            raise
        took = int((time.monotonic() - started) * 1000)
        await tracer.emit(
            run_id, Event("node", name, "finished", summary, subject, duration_ms=took)
        )
        logger.info("node finished", extra={"run_id": str(run_id), "node": name, "ms": took})
        return changes

    return node


class AgentNodes:
    def __init__(self, deps: Deps) -> None:
        self._d = deps

    async def load(self, state: AgentState) -> tuple[dict[str, Any], str]:
        run_id = uuid.UUID(state["run_id"])
        found = await self._d.reads.call(
            run_id, "search_alternative_flights", {"flight_no": state["flight_no"]}
        )
        if not found["ok"]:
            raise LookupError(found["error"]["message"])
        cancelled = found["cancelled_flight"]
        manifest = await self._d.reads.call(
            run_id, "get_manifest", {"flight_id": cancelled["flight_id"]}
        )
        hotels = await self._d.reads.call(
            run_id, "get_hotel_availability", {"airport": cancelled["origin"]}
        )
        for result in (manifest, hotels):
            if not result["ok"]:
                raise LookupError(result["error"]["message"])
        people = sum(len(b["passengers"]) for b in manifest["bookings"])
        seats = sum(f["seats_free"] for f in found["flights"])
        return (
            {
                "cancelled": cancelled,
                "flights": found["flights"],
                "hotels": hotels["hotels"],
                "manifest": manifest["bookings"],
                "manual": {},
                "approved": {},
                "pins": {},
                "verified": {},
                "retry": {},
                "plan_version": 0,
            },
            f"{len(manifest['bookings'])} bookings, {people} passengers, {seats} free seats",
        )

    async def _read_note(self, run_id: uuid.UUID, locator: str, note: str, day: str) -> NoteReading:
        return await self._d.llm.complete(
            Task(
                run_id=run_id,
                node="interpret_notes",
                subject=locator,
                model=self._d.settings.llm_model_simple,
                system=prompts.NOTES_SYSTEM,
                prompt=prompts.notes_prompt(locator, note, day),
                output=NoteReading,
                max_tokens=3000,
            )
        )

    async def interpret_notes(self, state: AgentState) -> tuple[dict[str, Any], str]:
        """One call per note, so a hostile note cannot influence how others are read."""
        run_id = uuid.UUID(state["run_id"])
        limit = asyncio.Semaphore(self._d.settings.llm_concurrency)
        flags: dict[str, list[Json]] = {}
        day = state["cancelled"]["departure_date"]
        manual = dict(state["manual"])

        async def read(locator: str, note: str) -> None:
            async with limit:
                try:
                    reading = await self._read_note(run_id, locator, note, day)
                except (LLMOutputError, BudgetExceededError) as error:
                    # An unread note may hide something urgent, so a person has to read it.
                    manual[locator] = _manual(_failure_code(error, "note_unread"))
                    return
                flags[locator] = [f.model_dump(mode="json") for f in reading.flags]

        notes = {
            b["record_locator"]: b["passenger_note_untrusted"]
            for b in state["manifest"]
            if b["passenger_note_untrusted"]
        }
        async with asyncio.TaskGroup() as group:
            for locator, note in notes.items():
                group.create_task(read(locator, note))
        count = sum(len(f) for f in flags.values())
        return (
            {"read_flags": dict(sorted(flags.items())), "manual": manual},
            f"{len(flags)} of {len(notes)} notes read, {count} flags found",
        )

    async def assess(self, state: AgentState) -> tuple[dict[str, Any], str]:
        notes = {
            b["record_locator"]: b["passenger_note_untrusted"] or "" for b in state["manifest"]
        }
        merged = merge_flags(
            [domain_booking(b) for b in state["manifest"]],
            notes,
            {
                loc: [NoteFlag.model_validate(f) for f in found]
                for loc, found in state["read_flags"].items()
            },
        )
        scores = score_all(
            merged.bookings,
            [flight_option(f) for f in state["flights"]],
            disruption(state["cancelled"]),
        )
        top = sorted(scores, key=lambda loc: (-scores[loc].score, loc))[:3]

        def dump(found: Any) -> dict[str, list[Json]]:
            return {loc: [f.model_dump(mode="json") for f in items] for loc, items in found.items()}

        dropped = sum(len(f) for f in merged.dropped.values())
        return (
            {
                "bookings": {b.locator: b.model_dump(mode="json") for b in merged.bookings},
                "flags": dump(merged.accepted),
                "ignored_flags": dump(merged.dropped),
                "conflicts": {loc: [str(c) for c in cs] for loc, cs in merged.conflicts.items()},
            },
            f"Most urgent: {', '.join(top)}. {dropped} note flags ignored as unsupported",
        )

    async def allocate(self, state: AgentState) -> tuple[dict[str, Any], str]:
        result = await asyncio.to_thread(
            run_allocation, state, fixed=fixed_flights(state), left_out=state["manual"]
        )
        missing = unplaced(result)
        # Bookings already in manual handling keep their last case, as a suggestion only.
        # Approved bookings keep the case the manager approved.
        old = state.get("cases", {})
        kept = {loc: old[loc] for loc in state["approved"]}
        cases = {**old, **build_cases(state, result), **kept}
        for locator in missing:
            cases.pop(locator, None)
        placed = len(result.outcomes) - len(missing)
        return (
            {"cases": cases, "manual": {**state["manual"], **missing}, "retry": {}},
            f"{placed} bookings placed, {len(missing)} without a flight ({result.solver_status})",
        )

    async def review_case(self, state: CaseInput) -> tuple[dict[str, Any], str]:
        """Explain one booking. Routine: fixed searches and one call. Unusual: a tool loop."""
        run_id, locator, case = uuid.UUID(state["run_id"]), state["locator"], state["case"]
        facts, unusual = case["facts"], bool(case["unusual"])
        tools = CaseTools(
            reads=self._d.reads,
            sessionmaker=self._d.sessionmaker,
            embedder=self._d.embedder,
            tracer=self._d.tracer,
            run_id=run_id,
            locator=locator,
            on_date=state["on_date"],
            already_retrieved=[RetrievedSection.model_validate(s) for s in state["sections"]],
        )
        if not unusual:
            for query in prompts.routine_queries(facts):
                await tools.search(query, k=3)
        prompt = prompts.review_prompt(
            facts, [section_text(s) for s in tools.retrieved], state["problems"]
        )
        settings = self._d.settings
        record: Json = {
            "digest": case["digest"],
            "attempt": state["attempt"],
            "review": None,
            "failure": None,
        }
        try:
            if unusual:
                review = await self._d.llm.complete(
                    Task(
                        run_id=run_id,
                        node="review_case",
                        subject=locator,
                        model=settings.llm_model_unusual,
                        system=prompts.UNUSUAL_SYSTEM.format(max_steps=MAX_REVIEW_STEPS),
                        prompt=prompt,
                        output=CaseReview,
                        max_tokens=6000,
                        effort="medium",
                        tools=await tools.definitions(),
                        max_steps=MAX_REVIEW_STEPS,
                    ),
                    tools.execute,
                )
            else:
                review = await self._d.llm.complete(
                    Task(
                        run_id=run_id,
                        node="review_case",
                        subject=locator,
                        model=settings.llm_model_simple,
                        system=prompts.ROUTINE_SYSTEM,
                        prompt=prompt,
                        output=CaseReview,
                        max_tokens=4000,
                    )
                )
            record["review"] = review.model_dump(mode="json")
            cited = ", ".join(sorted({c.section_id for c in review.claims}))
            summary = f"{review.flight_key}, cites {cited}"
        except (LLMOutputError, BudgetExceededError) as error:
            record["failure"] = _failure_code(error, "no_explanation")
            summary = MANUAL_REASONS[record["failure"]]
        record["sections"] = [s.model_dump(mode="json") for s in tools.retrieved]
        return {"reviews": {locator: record}}, summary

    async def verify(self, state: AgentState) -> tuple[dict[str, Any], str]:
        verified = dict(state["verified"])
        manual = dict(state["manual"])
        retry: dict[str, list[str]] = {}
        checked = 0
        for locator in to_review(state):
            record = state.get("reviews", {}).get(locator)
            case = state["cases"][locator]
            if record is None or record["digest"] != case["digest"]:
                raise RuntimeError(f"no review for {locator}")
            checked += 1
            if record["failure"]:
                manual[locator] = _manual(record["failure"])
                continue
            problems = check_review(
                CaseReview.model_validate(record["review"]),
                case["facts"],
                [RetrievedSection.model_validate(s) for s in record["sections"]],
            )
            if not problems:
                verified[locator] = case["digest"]
            elif record["attempt"] == 1:
                retry[locator] = problems
            else:
                reason = f"{MANUAL_REASONS['failed_checks']} Last problem: {problems[0]}"
                manual[locator] = {"code": "failed_checks", "reason": reason}
        failed = len(manual) - len(state["manual"])
        return (
            {"verified": verified, "manual": manual, "retry": retry},
            f"{checked} explanations checked, {len(retry)} to retry, {failed} to manual handling",
        )

    async def compose_plan(self, state: AgentState) -> tuple[dict[str, Any], str]:
        """Save the next version. Running this node twice stores it once."""
        run_id, version = uuid.UUID(state["run_id"]), state["plan_version"] + 1
        ids = {b["record_locator"]: uuid.UUID(b["booking_id"]) for b in state["manifest"]}
        async with self._d.sessionmaker() as session, session.begin():
            before = await session.scalar(
                select(Plan.document).where(Plan.run_id == run_id, Plan.version == version - 1)
            )
            plan = build_plan(state, version, before)
            await session.execute(
                insert(Plan)
                .values(id=uuid.uuid4(), run_id=run_id, version=version, document=plan)
                .on_conflict_do_nothing()
            )
            for locator, entry in state["manual"].items():
                await _save_manual(session, run_id, ids[locator], "booking", entry, version)
        summary = plan["summary"]
        return (
            {"plan_version": version, "retry": {}},
            f"Plan version {version}: {summary['pending']} to decide, {summary['approved']} "
            f"approved, {summary['manual']} in manual handling, {len(plan['changes'])} changed",
        )

    async def human_review(self, state: AgentState) -> dict[str, Any]:
        """Only waits. This node runs again from its start on resume, so it has no side
        effects at all: no trace event, no database write."""
        submission = interrupt({"plan_version": state["plan_version"], "pending": pending(state)})
        return {"submission": submission}

    async def apply_decisions(self, state: AgentState) -> tuple[dict[str, Any], str]:
        """Store the manager's decisions. Every write is keyed, so a re-run changes nothing."""
        run_id, version = uuid.UUID(state["run_id"]), state["plan_version"]
        submission = state["submission"]
        decisions = [Decision.model_validate(d) for d in submission["decisions"]]
        ids = {b["record_locator"]: uuid.UUID(b["booking_id"]) for b in state["manifest"]}
        approved, manual = dict(state["approved"]), dict(state["manual"])
        pins = dict(state["pins"])
        async with self._d.sessionmaker() as session, session.begin():
            for d in decisions:
                case = state["cases"][d.record_locator]
                booking_id = ids[d.record_locator]
                if d.action == "approve":
                    flight, hotel = case["facts"]["flight"], case["hotel"]
                    await save_plan_approval(
                        session,
                        run_id=run_id,
                        booking_id=booking_id,
                        plan_version=version,
                        flight_id=uuid.UUID(flight["flight_id"]),
                    )
                    if hotel:
                        await save_plan_approval(
                            session,
                            run_id=run_id,
                            booking_id=booking_id,
                            plan_version=version,
                            hotel_id=uuid.UUID(hotel["hotel_id"]),
                            rooms=hotel["rooms"],
                        )
                    elif case["facts"]["entitlement"]["hotel"]:
                        entry = {
                            "code": "no_hotel_room",
                            "reason": "No contracted hotel has enough rooms left for tonight.",
                        }
                        await _save_manual(session, run_id, booking_id, "hotel", entry, version)
                    approved[d.record_locator] = {
                        "flight_key": flight["flight_key"],
                        "hotel": hotel,
                    }
                elif d.action == "reject":
                    manual[d.record_locator] = _manual("rejected")
                    await _save_manual(
                        session, run_id, booking_id, "booking", _manual("rejected"), version
                    )
                else:
                    pins[d.record_locator] = str(d.flight_key)
            await session.execute(
                update(DecisionBatch)
                .where(DecisionBatch.id == uuid.UUID(submission["batch_id"]))
                .values(applied_at=datetime.now(UTC))
            )
        count = {a: sum(d.action == a for d in decisions) for a in ("approve", "edit", "reject")}
        return (
            {"approved": approved, "manual": manual, "pins": pins},
            f"{count['approve']} approved, {count['edit']} edited, {count['reject']} rejected",
        )


async def _save_manual(
    session: AsyncSession,
    run_id: uuid.UUID,
    booking_id: uuid.UUID,
    scope: str,
    entry: Json,
    plan_version: int,
) -> None:
    await session.execute(
        insert(ManualHandling)
        .values(
            id=uuid.uuid4(),
            run_id=run_id,
            booking_id=booking_id,
            scope=scope,
            code=entry["code"],
            reason=entry["reason"],
            plan_version=plan_version,
        )
        .on_conflict_do_nothing()
    )


def to_review(state: AgentState) -> list[str]:
    """Open bookings whose facts have no verified explanation yet. After an edit these are
    only the bookings that really changed."""
    verified = state["verified"]
    return [loc for loc in pending(state) if verified.get(loc) != state["cases"][loc]["digest"]]
