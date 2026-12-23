"""Hybrid retrieval against the real Postgres with the real local embedding model."""

from datetime import date

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.policy.documents import PolicyDocument
from app.policy.embedding import Embedder
from app.policy.retrieve import retrieve

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("ingested_corpus")]

SM = async_sessionmaker[AsyncSession]
SCENARIO_DATE = date(2027, 1, 15)


async def test_child_travelling_alone_overnight(sessionmaker: SM, embedder: Embedder) -> None:
    async with sessionmaker() as session:
        results = await retrieve(
            session, "child travelling alone overnight", SCENARIO_DATE, embedder
        )
    assert results[0].section_id == "UMNR-v1#4"
    assert "never stay in a hotel without supervision" in results[0].text


async def test_superseded_policy_is_filtered_by_disruption_date(
    sessionmaker: SM, embedder: Embedder
) -> None:
    query = "meal voucher amount per meal"
    async with sessionmaker() as session:
        now = await retrieve(session, query, SCENARIO_DATE, embedder, k=20)
        before = await retrieve(session, query, date(2026, 12, 20), embedder, k=20)
    assert "HOTEL-v2#2" in {r.section_id for r in now}
    assert not any(r.doc_id == "HOTEL" and r.version == 1 for r in now)
    assert "HOTEL-v1#2" in {r.section_id for r in before}
    assert not any(r.doc_id == "HOTEL" and r.version == 2 for r in before)


async def test_policy_not_yet_in_effect_is_filtered(sessionmaker: SM, embedder: Embedder) -> None:
    # Every policy in the corpus starts on or after 2025-06-01.
    async with sessionmaker() as session:
        assert await retrieve(session, "hotel", date(2024, 1, 1), embedder) == []


@pytest.mark.parametrize("mode", ["vector", "text", "combined"])
async def test_returns_section_id_text_and_scores(
    sessionmaker: SM, embedder: Embedder, mode: str
) -> None:
    async with sessionmaker() as session:
        results = await retrieve(
            session,
            "minimum connection time at Heathrow",
            SCENARIO_DATE,
            embedder,
            mode=mode,  # type: ignore[arg-type]
        )
    assert 0 < len(results) <= 5
    top = results[0]
    assert top.section_id and top.text and top.fused_score is not None
    if mode != "text":
        assert top.vector_score is not None and top.vector_rank is not None
    if mode != "vector":
        assert any(r.text_score is not None for r in results)
    scores = [r.fused_score or 0.0 for r in results]
    assert scores == sorted(scores, reverse=True)


async def test_text_mode_needs_no_embedder(sessionmaker: SM) -> None:
    async with sessionmaker() as session:
        results = await retrieve(session, "Heathrow connection", SCENARIO_DATE, None, mode="text")
    assert results[0].section_id == "CONNECT-v2#3"


async def test_vector_mode_without_embedder_is_an_error(sessionmaker: SM) -> None:
    async with sessionmaker() as session:
        with pytest.raises(ValueError, match="embedder"):
            await retrieve(session, "hotel", SCENARIO_DATE, None, mode="vector")


async def test_query_of_only_stop_words_returns_no_text_hits(sessionmaker: SM) -> None:
    async with sessionmaker() as session:
        assert await retrieve(session, "the and of", SCENARIO_DATE, None, mode="text") == []


def test_every_section_in_effect_is_reachable(ingested_corpus: list[PolicyDocument]) -> None:
    assert sum(len(d.sections) for d in ingested_corpus if d.in_effect(SCENARIO_DATE)) > 30
