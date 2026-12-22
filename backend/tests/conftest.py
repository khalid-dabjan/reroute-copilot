import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.db.models import Run
from app.db.seed import create_scenario_run
from app.db.session import create_engine, create_sessionmaker
from app.main import create_app

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.fixture(scope="session")
def settings() -> Settings:
    return get_settings()


@pytest.fixture(scope="session")
def migrated_db(settings: Settings) -> None:
    """Bring the test database to the latest migration once per session."""
    config = Config(str(ALEMBIC_INI))
    config.attributes["configure_logger"] = False
    command.upgrade(config, "head")


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def sessionmaker(
    settings: Settings, migrated_db: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(settings)
    try:
        yield create_sessionmaker(engine)
    finally:
        await engine.dispose()


async def _scenario_run(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[uuid.UUID]:
    """A fresh base-scenario run, deleted (with everything in it) after the test."""
    async with sessionmaker() as session, session.begin():
        new_run_id = await create_scenario_run(session)
    yield new_run_id
    async with sessionmaker() as session, session.begin():
        await session.execute(delete(Run).where(Run.id == new_run_id))


@pytest.fixture
async def run_id(sessionmaker: async_sessionmaker[AsyncSession]) -> AsyncIterator[uuid.UUID]:
    async for value in _scenario_run(sessionmaker):
        yield value


@pytest.fixture
async def second_run_id(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[uuid.UUID]:
    async for value in _scenario_run(sessionmaker):
        yield value
