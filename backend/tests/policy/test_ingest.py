"""Ingestion against the real Postgres. Each test runs in a transaction that is rolled back,
because policy_sections is shared reference data."""

from collections.abc import AsyncIterator
from dataclasses import replace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import PolicySection
from app.policy.documents import PolicyDocument
from app.policy.ingest import ingest_policies

from .conftest import FakeEmbedder

pytestmark = pytest.mark.anyio


@pytest.fixture
async def session(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with sessionmaker() as session:
        await session.begin()
        try:
            yield session
        finally:
            await session.rollback()


async def _rows(session: AsyncSession) -> dict[str, PolicySection]:
    return {r.section_id: r for r in await session.scalars(select(PolicySection))}


def _section_count(docs: list[PolicyDocument]) -> int:
    return sum(len(d.sections) for d in docs)


async def test_ingests_one_row_per_section_with_metadata(
    session: AsyncSession, corpus: list[PolicyDocument], fake_embedder: FakeEmbedder
) -> None:
    await ingest_policies(session, corpus, fake_embedder)
    rows = await _rows(session)
    assert len(rows) == _section_count(corpus)
    old_meals = rows["HOTEL-v1#2"]
    assert (old_meals.doc_id, old_meals.version, old_meals.section_number) == ("HOTEL", 1, 2)
    assert old_meals.section_title == "Meal vouchers"
    assert str(old_meals.effective_to) == "2026-12-31"
    assert "AED 60" in old_meals.body
    assert rows["HOTEL-v2#2"].effective_to is None


async def test_running_twice_creates_no_duplicates_and_embeds_nothing_new(
    session: AsyncSession, corpus: list[PolicyDocument], fake_embedder: FakeEmbedder
) -> None:
    await ingest_policies(session, corpus, fake_embedder)
    embedded_before = fake_embedder.passages_embedded
    result = await ingest_policies(session, corpus, fake_embedder)
    count = await session.scalar(select(func.count()).select_from(PolicySection))
    assert count == _section_count(corpus)
    assert result.embedded == 0
    assert result.unchanged == _section_count(corpus)
    assert fake_embedder.passages_embedded == embedded_before


async def test_changed_section_is_re_embedded_and_removed_section_deleted(
    session: AsyncSession, corpus: list[PolicyDocument], fake_embedder: FakeEmbedder
) -> None:
    await ingest_policies(session, corpus, fake_embedder)
    loyalty = next(d for d in corpus if d.doc_id == "LOYALTY")
    edited_first = replace(loyalty.sections[0], text=loyalty.sections[0].text + " Edited.")
    # Drop the last section and edit the first.
    edited = replace(loyalty, sections=(edited_first, *loyalty.sections[1:-1]))
    docs = [edited if d is loyalty else d for d in corpus]

    result = await ingest_policies(session, docs, fake_embedder)

    rows = await _rows(session)
    assert result.embedded == 1
    assert result.deleted == 1
    assert rows["LOYALTY-v1#1"].body.endswith("Edited.")
    assert f"LOYALTY-v1#{loyalty.sections[-1].number}" not in rows


async def test_search_vector_is_generated_from_titles_and_body(
    session: AsyncSession, corpus: list[PolicyDocument], fake_embedder: FakeEmbedder
) -> None:
    await ingest_policies(session, corpus, fake_embedder)
    matches = await session.scalars(
        select(PolicySection.section_id).where(
            PolicySection.search_vector.op("@@")(
                func.plainto_tsquery("english", "supervised lounge")
            )
        )
    )
    assert list(matches) == ["UMNR-v1#4"]
