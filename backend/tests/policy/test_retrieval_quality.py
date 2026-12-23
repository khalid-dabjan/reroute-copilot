"""Quality gate on the frozen retrieval test set (evals/retrieval/questions.json)."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.policy.embedding import Embedder
from evals.retrieval.run import evaluate, format_report, load_questions

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("ingested_corpus")]

MIN_COMBINED_RECALL_AT_5 = 0.9


def test_question_set_has_20_questions_with_unique_ids() -> None:
    questions = load_questions().questions
    assert len(questions) == 20
    assert len({q.id for q in questions}) == 20


def test_every_expected_section_exists_and_is_in_effect(ingested_corpus: list[object]) -> None:
    from app.policy.documents import PolicyDocument

    questions = load_questions()
    in_effect = {
        d.section_id(s)
        for d in ingested_corpus
        if isinstance(d, PolicyDocument) and d.in_effect(questions.disruption_date)
        for s in d.sections
    }
    missing = {e for q in questions.questions for e in q.expected} - in_effect
    assert not missing


async def test_combined_recall_at_5_is_at_least_0_9(
    sessionmaker: async_sessionmaker[AsyncSession], embedder: Embedder
) -> None:
    async with sessionmaker() as session:
        reports = await evaluate(session, embedder)
    combined = reports["combined"]
    assert combined.recall >= MIN_COMBINED_RECALL_AT_5, format_report(reports)
