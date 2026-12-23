"""Shared fixtures. Tests use their own database on the Compose Postgres server.

The app continues unfinished runs when it starts, so a test app on the development database
could pick up a real run and finish it with the fake model.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import delete, make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings, get_settings
from app.db.models import Run
from app.db.seed import create_scenario_run
from app.db.session import create_engine, create_sessionmaker
from app.main import create_app
from app.policy.documents import PolicyDocument, load_corpus
from app.policy.embedding import Embedder, get_embedder
from app.policy.ingest import ingest_policies

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"

_DEV_URL = make_url(get_settings().database_url)
# TEST_DB_SUFFIX lets several pytest processes run at once, each on its own database.
_TEST_URL = _DEV_URL.set(database=f"{_DEV_URL.database}_test{os.environ.get('TEST_DB_SUFFIX', '')}")
# Through the environment, so the migrations use it too.
os.environ["DATABASE_URL"] = _TEST_URL.render_as_string(hide_password=False)
get_settings.cache_clear()


async def _create_test_database() -> None:
    engine = create_async_engine(_DEV_URL, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            found = await connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": _TEST_URL.database},
            )
            if not found:
                await connection.execute(text(f'CREATE DATABASE "{_TEST_URL.database}"'))
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def settings() -> Settings:
    """The test database, created on first use, and never the real key: no test may reach
    the real model."""
    asyncio.run(_create_test_database())
    return get_settings().model_copy(update={"anthropic_api_key": None})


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


@pytest.fixture(scope="session")
def corpus(settings: Settings) -> list[PolicyDocument]:
    return load_corpus(settings.policies_dir)


@pytest.fixture(scope="session")
def embedder(settings: Settings) -> Embedder:
    return get_embedder(settings.embedding_model, settings.embedding_cache_dir)


async def _ingest(settings: Settings, docs: list[PolicyDocument], embedder: Embedder) -> None:
    engine = create_engine(settings)
    try:
        async with create_sessionmaker(engine)() as session, session.begin():
            await ingest_policies(session, docs, embedder)
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def ingested_corpus(
    settings: Settings, migrated_db: None, corpus: list[PolicyDocument], embedder: Embedder
) -> list[PolicyDocument]:
    """The real policies with real embeddings, committed. The same state `make seed` leaves."""
    asyncio.run(_ingest(settings, corpus, embedder))
    return corpus
