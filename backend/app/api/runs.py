"""Starting a run, reading it, deciding on it, and following its events."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.decisions import Decision, InvalidDecisionError, StalePlanError
from app.agent.runtime import (
    AgentRuntime,
    AgentUnavailableError,
    RunNotFoundError,
    RunNotWaitingError,
)
from app.db.models import Approval, LLMCall, ManualHandling, Plan, Run, TraceEvent
from app.db.session import get_session
from app.db.trace import events_after

router = APIRouter(prefix="/runs", tags=["runs"])

FINISHED = ("decided", "failed")
POLL_SECONDS = 0.5


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario: Literal["base"] = "base"


class RunStarted(BaseModel):
    run_id: uuid.UUID
    status: str


class SubmitDecisions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_version: int = Field(ge=1)
    decisions: list[Decision] = Field(min_length=1, max_length=100)


class ApprovalView(BaseModel):
    approval_id: uuid.UUID
    booking_id: uuid.UUID
    kind: str
    plan_version: int
    flight_id: uuid.UUID | None
    hotel_id: uuid.UUID | None
    rooms: int | None


class ManualView(BaseModel):
    booking_id: uuid.UUID
    scope: str
    code: str
    reason: str
    plan_version: int


class UsageView(BaseModel):
    calls: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: Decimal
    budget_usd: Decimal | None


class RunView(BaseModel):
    run_id: uuid.UUID
    status: str
    error: str | None
    created_at: datetime
    seconds_to_first_plan: float | None
    plan: dict[str, Any] | None
    approvals: list[ApprovalView]
    manual_handling: list[ManualView]
    usage: UsageView
    last_event_id: int


def get_runtime(request: Request) -> AgentRuntime:
    runtime: AgentRuntime = request.app.state.agent
    return runtime


def get_sessionmaker(request: Request) -> async_sessionmaker[AsyncSession]:
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    return sessionmaker


Runtime = Annotated[AgentRuntime, Depends(get_runtime)]
Session = Annotated[AsyncSession, Depends(get_session)]


async def existing_run(run_id: uuid.UUID, session: Session) -> Run:
    run = await session.get(Run, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such run.")
    return run


@router.post("", status_code=status.HTTP_202_ACCEPTED)
async def start_run(runtime: Runtime, body: StartRun | None = None) -> RunStarted:
    """Cancel the demo flight in a fresh copy of the scenario and start the agent."""
    try:
        run_id = await runtime.start_run()
    except AgentUnavailableError as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error
    return RunStarted(run_id=run_id, status="running")


async def _usage(session: AsyncSession, run: Run) -> UsageView:
    counted = (
        LLMCall.input_tokens,
        LLMCall.output_tokens,
        LLMCall.cache_read_tokens,
        LLMCall.cache_write_tokens,
        LLMCall.cost_usd,
    )
    row = (
        await session.execute(
            select(func.count(), *(func.coalesce(func.sum(c), 0) for c in counted)).where(
                LLMCall.run_id == run.id
            )
        )
    ).one()
    return UsageView(
        calls=row[0],
        input_tokens=row[1],
        output_tokens=row[2],
        cache_read_tokens=row[3],
        cache_write_tokens=row[4],
        cost_usd=row[5],
        budget_usd=run.budget_usd,
    )


async def _seconds_to_first_plan(session: AsyncSession, run: Run) -> float | None:
    def first(status_: str) -> Any:
        return select(func.min(TraceEvent.created_at)).where(
            TraceEvent.run_id == run.id, TraceEvent.kind == "run", TraceEvent.status == status_
        )

    started = await session.scalar(first("started"))
    waiting = await session.scalar(first("awaiting_approval"))
    return round((waiting - started).total_seconds(), 1) if started and waiting else None


@router.get("/{run_id}")
async def get_run(run: Annotated[Run, Depends(existing_run)], session: Session) -> RunView:
    """The current state. Booking statuses include decisions made since the plan was written."""
    plan = await session.scalar(
        select(Plan.document).where(Plan.run_id == run.id).order_by(Plan.version.desc()).limit(1)
    )
    approvals = list(
        await session.scalars(
            select(Approval)
            .where(Approval.run_id == run.id, Approval.plan_version.is_not(None))
            .order_by(Approval.created_at)
        )
    )
    manual = list(
        await session.scalars(
            select(ManualHandling)
            .where(ManualHandling.run_id == run.id)
            .order_by(ManualHandling.created_at)
        )
    )
    if plan is not None:
        flights = {str(a.booking_id) for a in approvals if a.kind == "rebooking"}
        by_hand = {str(m.booking_id): m for m in manual if m.scope == "booking"}
        for item in plan["bookings"]:
            if item["booking_id"] in by_hand:
                entry = by_hand[item["booking_id"]]
                item["status"] = "manual"
                item["manual"] = {"code": entry.code, "reason": entry.reason}
            elif item["booking_id"] in flights:
                item["status"] = "approved"
        for name in ("pending", "approved", "manual"):
            plan["summary"][name] = sum(i["status"] == name for i in plan["bookings"])
    return RunView(
        run_id=run.id,
        status=run.status,
        error=run.error,
        created_at=run.created_at,
        seconds_to_first_plan=await _seconds_to_first_plan(session, run),
        plan=plan,
        approvals=[
            ApprovalView(
                approval_id=a.id,
                booking_id=a.booking_id,
                kind=a.kind,
                plan_version=a.plan_version or 0,
                flight_id=a.flight_id,
                hotel_id=a.hotel_id,
                rooms=a.rooms,
            )
            for a in approvals
        ],
        manual_handling=[ManualView.model_validate(m, from_attributes=True) for m in manual],
        usage=await _usage(session, run),
        last_event_id=run.last_event_seq,
    )


@router.post("/{run_id}/decisions", status_code=status.HTTP_202_ACCEPTED)
async def submit_decisions(
    run_id: uuid.UUID, body: SubmitDecisions, runtime: Runtime
) -> RunStarted:
    """Decide on some or all waiting bookings. 409: the plan or run has moved on, read it
    again. 422: a decision that cannot work, with the reason."""
    try:
        await runtime.submit(run_id, body.plan_version, body.decisions)
    except RunNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such run.") from error
    except (RunNotWaitingError, StalePlanError) as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except InvalidDecisionError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    except AgentUnavailableError as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error
    return RunStarted(run_id=run_id, status="running")


async def follow_events(
    sessionmaker: async_sessionmaker[AsyncSession], run_id: uuid.UUID, after: int
) -> AsyncIterator[ServerSentEvent]:
    """Every event after a number, then new ones as they commit, until the run is finished."""
    while True:
        async with sessionmaker() as session:
            # Status first: events committed before it finished are then always included.
            state = await session.scalar(select(Run.status).where(Run.id == run_id))
            events = await events_after(session, run_id, after)
        for event in events:
            after = event.seq
            yield ServerSentEvent(
                id=str(event.seq),
                event=event.kind,
                data={
                    "seq": event.seq,
                    "kind": event.kind,
                    "name": event.name,
                    "status": event.status,
                    "subject": event.subject,
                    "summary": event.summary,
                    "data": event.data,
                    "duration_ms": event.duration_ms,
                    "at": event.created_at.isoformat(),
                },
            )
        if state is None or state in FINISHED:
            return
        await asyncio.sleep(POLL_SECONDS)


async def streamable_run(
    run_id: uuid.UUID,
    sessionmaker: Annotated[async_sessionmaker[AsyncSession], Depends(get_sessionmaker)],
) -> uuid.UUID:
    """Like existing_run, but gives its connection back before the long stream starts."""
    async with sessionmaker() as session:
        return (await existing_run(run_id, session)).id


@router.get("/{run_id}/events", response_class=EventSourceResponse)
async def run_events(
    run_id: Annotated[uuid.UUID, Depends(streamable_run)],
    sessionmaker: Annotated[async_sessionmaker[AsyncSession], Depends(get_sessionmaker)],
    last_event_id: Annotated[int | None, Header(ge=0)] = None,
) -> AsyncIterator[ServerSentEvent]:
    """Server-sent events. After a disconnect the browser sends Last-Event-ID by itself and
    gets everything it missed."""
    async for event in follow_events(sessionmaker, run_id, last_event_id or 0):
        yield event
