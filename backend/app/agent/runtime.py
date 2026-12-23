"""Runs the graph in the background, one task per run, and continues runs after a restart.

What to do next is always decided from the database and the checkpoint, never from memory:
- no checkpoint yet: start the graph
- waiting at the interrupt with stored decisions: resume with them
- stopped halfway: continue from the last finished step
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateSnapshot
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import func, make_url, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent.decisions import Decision, check_decisions
from app.agent.graph import build_graph
from app.agent.nodes import Deps
from app.agent.state import AgentState
from app.agent.tools import AirlineReads, AirlineUnavailableError
from app.config import Settings
from app.db.models import DecisionBatch, Flight, PolicySection, Run
from app.db.seed import create_scenario_run
from app.db.trace import Event, Tracer, append_event
from app.llm.client import LLMClient
from app.llm.prices import price_for
from app.llm.transport import LLMConfigError, LLMTransport
from app.policy.embedding import get_embedder

logger = logging.getLogger(__name__)

type Graph = CompiledStateGraph[AgentState, None, AgentState, AgentState]

_CHECKPOINT_SCHEMA = "langgraph"
_NOTHING = object()
# Errors whose message is safe and useful to show. Others show only their type.
_SHOWN_ERRORS = (LLMConfigError, AirlineUnavailableError)


class AgentUnavailableError(RuntimeError):
    """A run cannot start: something is missing. The message says what to do."""


class RunNotFoundError(LookupError):
    pass


class RunNotWaitingError(RuntimeError):
    """Decisions arrived while the run was not waiting for any."""


class AgentRuntime:
    def __init__(
        self,
        settings: Settings,
        engine: AsyncEngine,
        sessionmaker: async_sessionmaker[AsyncSession],
        transport: LLMTransport | None,
        reads: AirlineReads,
    ) -> None:
        self._settings = settings
        self._engine = engine
        self._sessionmaker = sessionmaker
        self._transport = transport
        self._reads = reads
        self._tasks: set[asyncio.Task[None]] = set()
        self._setup = asyncio.Lock()
        self._graph: Graph | None = None
        self._llm: LLMClient | None = None
        conninfo = make_url(settings.database_url).set(drivername="postgresql")
        self._pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
            conninfo.render_as_string(hide_password=False),
            min_size=0,
            max_size=5,
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
                "options": f"-c search_path={_CHECKPOINT_SCHEMA}",
            },
        )

    # Life cycle

    async def open(self) -> None:
        """Never waits for the database, so the health check can report that it is down."""
        await self._pool.open(wait=False)
        self._spawn(self._recover())

    async def close(self) -> None:
        """Stop the running graphs. Their runs keep the status running and continue later."""
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._pool.close()

    def _spawn(self, work: Any) -> None:
        task: asyncio.Task[None] = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _ready(self) -> Graph:
        async with self._setup:
            if self._graph is None:
                if self._transport is None:
                    raise AgentUnavailableError(
                        "No Anthropic API key. Set ANTHROPIC_API_KEY in .env and restart."
                    )
                checkpointer = AsyncPostgresSaver(self._pool)
                await checkpointer.setup()
                embedder = await asyncio.to_thread(
                    get_embedder, self._settings.embedding_model, self._settings.embedding_cache_dir
                )
                self._llm = LLMClient(
                    self._transport, self._sessionmaker, self._settings.llm_budget_usd
                )
                self._graph = build_graph(
                    Deps(
                        settings=self._settings,
                        sessionmaker=self._sessionmaker,
                        reads=self._reads,
                        llm=self._llm,
                        embedder=embedder,
                        tracer=Tracer(self._sessionmaker),
                    ),
                    checkpointer,
                )
            return self._graph

    def _config(self, run_id: uuid.UUID) -> Any:
        return {
            "configurable": {"thread_id": str(run_id)},
            "max_concurrency": self._settings.llm_concurrency,
        }

    # What the API calls

    async def start_run(self) -> uuid.UUID:
        """Create a fresh base scenario and start the agent on it."""
        await self._ready()
        for model in (self._settings.llm_model_simple, self._settings.llm_model_unusual):
            try:
                price_for(model)
            except LLMConfigError as error:
                raise AgentUnavailableError(str(error)) from error
        async with self._sessionmaker() as session, session.begin():
            if not await session.scalar(select(func.count()).select_from(PolicySection)):
                raise AgentUnavailableError("No policies are loaded. Run make seed first.")
            run_id = await create_scenario_run(session)
            run = await session.get_one(Run, run_id)
            run.status = "running"
            run.budget_usd = Decimal(self._settings.llm_budget_usd)
            await session.flush()
            await append_event(session, run_id, Event("run", "run", "started", "Run started"))
        self._spawn(self._drive(run_id, wait=True))
        return run_id

    async def submit(
        self, run_id: uuid.UUID, plan_version: int, decisions: Sequence[Decision]
    ) -> None:
        """Check and store the decisions, then resume. The row lock makes a double submit
        fail: the second one finds the run no longer waiting."""
        graph = await self._ready()
        async with self._sessionmaker() as session, session.begin():
            run = await session.scalar(select(Run).where(Run.id == run_id).with_for_update())
            if run is None:
                raise RunNotFoundError(str(run_id))
            if run.status != "awaiting_approval":
                raise RunNotWaitingError(f"the run is {run.status}, not awaiting_approval")
            snapshot = await graph.aget_state(self._config(run_id))
            state: AgentState = snapshot.values  # type: ignore[assignment]
            await asyncio.to_thread(check_decisions, state, plan_version, decisions)
            session.add(
                DecisionBatch(
                    run_id=run_id,
                    plan_version=plan_version,
                    decisions=[d.model_dump(mode="json") for d in decisions],
                )
            )
            run.status = "running"
        self._spawn(self._drive(run_id, wait=True))

    # Driving one run

    @asynccontextmanager
    async def _only_one(self, run_id: uuid.UUID, *, wait: bool) -> AsyncIterator[bool]:
        """A Postgres advisory lock, so two processes never drive the same run."""
        key = {"key": int.from_bytes(run_id.bytes[:8], signed=True)}
        async with self._engine.connect() as plain:
            connection = await plain.execution_options(isolation_level="AUTOCOMMIT")
            if wait:
                await connection.execute(text("SELECT pg_advisory_lock(:key)"), key)
                got = True
            else:
                got = bool(await connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), key))
            try:
                yield got
            finally:
                if got:
                    await connection.execute(text("SELECT pg_advisory_unlock(:key)"), key)

    async def _next_input(self, run_id: uuid.UUID, snapshot: StateSnapshot) -> Any:
        async with self._sessionmaker() as session:
            if snapshot.created_at is None:
                flight_no = await session.scalar(
                    select(Flight.flight_no).where(
                        Flight.run_id == run_id, Flight.status == "cancelled"
                    )
                )
                return {"run_id": str(run_id), "flight_no": flight_no}
            if snapshot.interrupts:
                batch = await session.scalar(
                    select(DecisionBatch)
                    .where(DecisionBatch.run_id == run_id, DecisionBatch.applied_at.is_(None))
                    .order_by(DecisionBatch.created_at)
                    .limit(1)
                )
                if batch is None:
                    return _NOTHING
                return Command(resume={"batch_id": str(batch.id), "decisions": batch.decisions})
        return None if snapshot.next else _NOTHING

    async def _finish(
        self, run_id: uuid.UUID, status: str, event: Event, error: str | None
    ) -> None:
        async with self._sessionmaker() as session, session.begin():
            run = await session.scalar(select(Run).where(Run.id == run_id).with_for_update())
            if run is None:
                return
            run.status, run.error = status, error
            await session.flush()
            await append_event(session, run_id, event)

    async def _drive(self, run_id: uuid.UUID, *, wait: bool) -> None:
        async with self._only_one(run_id, wait=wait) as mine:
            if not mine:
                return
            try:
                graph, config = await self._ready(), self._config(run_id)
                given = await self._next_input(run_id, await graph.aget_state(config))
                if given is not _NOTHING:
                    # sync: a step is stored before the next one starts.
                    await graph.ainvoke(given, config, durability="sync")
                snapshot = await graph.aget_state(config)
                version = snapshot.values.get("plan_version")
                if snapshot.next:
                    summary = f"Plan version {version} is waiting for the duty manager"
                    event = Event("run", "run", "awaiting_approval", summary)
                    await self._finish(run_id, "awaiting_approval", event, None)
                else:
                    event = Event("run", "run", "decided", "Every booking has a decision")
                    await self._finish(run_id, "decided", event, None)
            except Exception as error:
                logger.exception("run failed", extra={"run_id": str(run_id)})
                shown = str(error) if isinstance(error, _SHOWN_ERRORS) else type(error).__name__
                event = Event("run", "run", "failed", f"The run stopped: {shown}")
                await self._finish(run_id, "failed", event, shown)
            finally:
                if self._llm is not None:
                    self._llm.forget(run_id)

    async def _recover(self) -> None:
        """Continue runs that were interrupted by a restart, unless another process has them."""
        try:
            async with self._sessionmaker() as session:
                found = list(await session.scalars(select(Run.id).where(Run.status == "running")))
        except Exception as error:
            logger.warning("could not look for runs", extra={"error": type(error).__name__})
            return
        if found and self._transport is None:
            logger.warning("unfinished runs need an API key", extra={"runs": len(found)})
            return
        for run_id in found:
            logger.info("continuing a run", extra={"run_id": str(run_id)})
            self._spawn(self._drive(run_id, wait=False))
