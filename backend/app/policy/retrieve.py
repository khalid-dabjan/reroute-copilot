"""Hybrid policy search: pgvector similarity and Postgres full-text, fused by reciprocal rank.

Only sections in effect on the disruption date are searched.
"""

import asyncio
from collections.abc import Sequence
from datetime import date
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import TextClause

from app.db.models import EMBEDDING_DIMENSIONS, PolicySection
from app.policy.embedding import Embedder

SearchMode = Literal["vector", "text", "combined"]

# The usual constant from the original RRF paper. Larger values flatten the rank differences.
RRF_K = 60
# How many hits each list contributes before fusion.
CANDIDATES = 20

_IN_EFFECT = "effective_from <= :on_date AND (effective_to IS NULL OR effective_to >= :on_date)"

_VECTOR_SQL = text(
    f"""
    SELECT section_id, 1 - (embedding <=> :query_vector) AS score
    FROM policy_sections
    WHERE {_IN_EFFECT}
    ORDER BY embedding <=> :query_vector, section_id
    LIMIT :limit
    """  # noqa: S608 (constant fragment, every value is a bound parameter)
).bindparams(bindparam("query_vector", type_=PolicySection.embedding.type))

# websearch_to_tsquery would AND every word, so a natural question rarely matches anything.
# Instead, take the query's English lexemes (stemmed, stop words removed) and OR them.
# They are already stemmed, so to_tsquery uses 'simple' to avoid stemming them twice.
_TEXT_SQL = text(
    f"""
    WITH q AS (
        SELECT to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) AS query
        FROM unnest(tsvector_to_array(to_tsvector('english', :query_text))) AS lexeme
    )
    SELECT p.section_id, ts_rank_cd(p.search_vector, q.query) AS score
    FROM policy_sections AS p, q
    WHERE p.search_vector @@ q.query AND {_IN_EFFECT}
    ORDER BY score DESC, p.section_id
    LIMIT :limit
    """  # noqa: S608 (constant fragment, every value is a bound parameter)
)


class RetrievedSection(BaseModel):
    section_id: str
    doc_id: str
    version: int
    section_number: int
    doc_title: str
    section_title: str
    text: str
    vector_rank: int | None = None
    vector_score: float | None = None
    text_rank: int | None = None
    text_score: float | None = None
    fused_score: float | None = None


def reciprocal_rank_fusion(rankings: Sequence[Sequence[str]]) -> list[tuple[str, float]]:
    """Score each id by the sum of 1 / (RRF_K + rank) over the lists it appears in."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1 / (RRF_K + rank)
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))


async def _ranked(
    session: AsyncSession, statement: TextClause, params: dict[str, object]
) -> list[tuple[str, float]]:
    result = await session.execute(statement, params)
    return [(row.section_id, float(row.score)) for row in result]


async def retrieve(
    session: AsyncSession,
    query: str,
    on_date: date,
    embedder: Embedder | None,
    *,
    mode: SearchMode = "combined",
    k: int = 5,
) -> list[RetrievedSection]:
    """The top k sections in effect on on_date, best first. Text mode needs no embedder."""
    common = {"on_date": on_date, "limit": CANDIDATES}
    vector_hits: list[tuple[str, float]] = []
    text_hits: list[tuple[str, float]] = []
    if mode in ("vector", "combined"):
        if embedder is None:
            raise ValueError(f"{mode} search needs an embedder")
        query_vector = await asyncio.to_thread(embedder.embed_query, query)
        if len(query_vector) != EMBEDDING_DIMENSIONS:
            raise ValueError(f"query embedding has {len(query_vector)} dimensions")
        vector_hits = await _ranked(session, _VECTOR_SQL, {**common, "query_vector": query_vector})
    if mode in ("text", "combined"):
        text_hits = await _ranked(session, _TEXT_SQL, {**common, "query_text": query})

    fused = reciprocal_rank_fusion([[s for s, _ in vector_hits], [s for s, _ in text_hits]])[:k]
    if not fused:
        return []
    ids = [section_id for section_id, _ in fused]
    rows = {
        row.section_id: row
        for row in await session.scalars(
            select(PolicySection).where(PolicySection.section_id.in_(ids))
        )
    }
    vector_by_id = {s: (rank, score) for rank, (s, score) in enumerate(vector_hits, start=1)}
    text_by_id = {s: (rank, score) for rank, (s, score) in enumerate(text_hits, start=1)}
    results: list[RetrievedSection] = []
    for section_id, fused_score in fused:
        row = rows[section_id]
        v_rank, v_score = vector_by_id.get(section_id, (None, None))
        t_rank, t_score = text_by_id.get(section_id, (None, None))
        results.append(
            RetrievedSection(
                section_id=section_id,
                doc_id=row.doc_id,
                version=row.version,
                section_number=row.section_number,
                doc_title=row.doc_title,
                section_title=row.section_title,
                text=row.body,
                vector_rank=v_rank,
                vector_score=v_score,
                text_rank=t_rank,
                text_score=t_score,
                fused_score=fused_score,
            )
        )
    return results
