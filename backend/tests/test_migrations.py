import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings


async def _installed_extensions(database_url: str) -> set[str]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT extname FROM pg_extension"))
            return {row[0] for row in rows}
    finally:
        await engine.dispose()


@pytest.mark.usefixtures("migrated_db")
def test_migrations_enable_pgvector(settings: Settings) -> None:
    assert "vector" in asyncio.run(_installed_extensions(settings.database_url))


async def _schema_drift(database_url: str) -> list[object]:
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.db.models import Base

    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            diffs: list[object] = await conn.run_sync(
                lambda sync_conn: compare_metadata(
                    MigrationContext.configure(sync_conn), Base.metadata
                )
            )
            return diffs
    finally:
        await engine.dispose()


@pytest.mark.usefixtures("migrated_db")
def test_models_match_migrations(settings: Settings) -> None:
    assert asyncio.run(_schema_drift(settings.database_url)) == []
