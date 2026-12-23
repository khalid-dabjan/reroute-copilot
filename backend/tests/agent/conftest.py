"""The whole app with a fake model and an in-memory MCP server, on the real database."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.tools import AirlineReads
from app.config import Settings
from app.db.models import Run
from app.db.scenario import build_base_scenario
from app.main import create_app
from app.policy.documents import PolicyDocument
from mcp_server.server import build_server
from tests.agent.fake_llm import FakeLLM
from tests.domain.base_scenario import locator_of

Json = dict[str, Any]
_WAIT_SECONDS = 30


class Api:
    """The HTTP API of one running app."""

    def __init__(self, http: httpx2.AsyncClient) -> None:
        self.http = http

    async def start(self) -> uuid.UUID:
        response = await self.http.post("/api/runs")
        assert response.status_code == 202, response.text
        return uuid.UUID(response.json()["run_id"])

    async def get(self, run_id: uuid.UUID) -> Json:
        response = await self.http.get(f"/api/runs/{run_id}")
        assert response.status_code == 200, response.text
        found: Json = response.json()
        return found

    async def until(self, run_id: uuid.UUID, *statuses: str) -> Json:
        async with asyncio.timeout(_WAIT_SECONDS):
            while (run := await self.get(run_id))["status"] not in statuses:
                assert run["status"] != "failed", run["error"]
                await asyncio.sleep(0.05)
        return run

    async def decide(self, run_id: uuid.UUID, version: int, *decisions: Json) -> httpx2.Response:
        return await self.http.post(
            f"/api/runs/{run_id}/decisions",
            json={"plan_version": version, "decisions": list(decisions)},
        )


type OpenApp = Callable[[FakeLLM], Any]


@pytest.fixture
def open_app(settings: Settings, ingested_corpus: list[PolicyDocument]) -> OpenApp:
    """Start the app; leaving the block is a clean stop, entering again is a restart."""

    @asynccontextmanager
    async def _open(llm: FakeLLM, **changes: Any) -> AsyncIterator[Api]:
        configured = settings.model_copy(update=changes)
        app = create_app(configured, transport=llm, reads=AirlineReads(build_server(settings), ()))
        transport = httpx2.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=transport, base_url="http://test") as http,
        ):
            yield Api(http)

    return _open


@pytest.fixture
async def runs(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[Callable[[Awaitable[uuid.UUID]], Awaitable[uuid.UUID]]]:
    """Remembers the runs a test starts and deletes them, checkpoints included."""
    started: list[uuid.UUID] = []

    async def remember(starting: Awaitable[uuid.UUID]) -> uuid.UUID:
        started.append(await starting)
        return started[-1]

    yield remember
    async with sessionmaker() as session, session.begin():
        await session.execute(delete(Run).where(Run.id.in_(started)))
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            await session.execute(
                text(f"DELETE FROM langgraph.{table} WHERE thread_id = ANY(:ids)"),  # noqa: S608
                {"ids": [str(r) for r in started]},
            )


@pytest.fixture
def llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture(scope="session")
def named() -> Callable[[str], str]:
    """The record locator of a base scenario booking, by its first passenger's last name."""
    scenario = build_base_scenario()
    return lambda last_name: locator_of(scenario, last_name)


def item(run: Json, locator: str) -> Json:
    found: Json = next(b for b in run["plan"]["bookings"] if b["record_locator"] == locator)
    return found
