"""Trace events: what each step did, in order, numbered per run.

Summaries are short decisions written by our code. The model's reasoning is never stored.
"""

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Run, TraceEvent


@dataclass(frozen=True)
class Event:
    kind: Literal["run", "node", "tool", "llm"]
    name: str
    status: str
    summary: str
    subject: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    duration_ms: int | None = None


async def append_event(session: AsyncSession, run_id: uuid.UUID, event: Event) -> int:
    """Take the run's next number and insert. The row lock on the run is held until commit,
    so a reader never sees number N+1 before N."""
    seq: int | None = await session.scalar(
        update(Run)
        .where(Run.id == run_id)
        .values(last_event_seq=Run.last_event_seq + 1)
        .returning(Run.last_event_seq)
    )
    if seq is None:
        raise LookupError(f"no run {run_id}")
    session.add(
        TraceEvent(
            run_id=run_id,
            seq=seq,
            kind=event.kind,
            name=event.name,
            status=event.status,
            subject=event.subject,
            summary=event.summary,
            data=event.data,
            duration_ms=event.duration_ms,
        )
    )
    await session.flush()
    return seq


async def events_after(session: AsyncSession, run_id: uuid.UUID, seq: int) -> list[TraceEvent]:
    rows = await session.scalars(
        select(TraceEvent)
        .where(TraceEvent.run_id == run_id, TraceEvent.seq > seq)
        .order_by(TraceEvent.seq)
    )
    return list(rows)


class Tracer:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def emit(self, run_id: uuid.UUID, event: Event) -> None:
        async with self._sessionmaker() as session, session.begin():
            await append_event(session, run_id, event)
