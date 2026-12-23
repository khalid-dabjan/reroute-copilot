"""Retrieval evaluation: recall@5 and MRR@10 for vector, text and combined search.

Run with `make eval-retrieval`. Free and local: it uses the local embedding model, no LLM.
"""

import asyncio
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import get_args

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.session import create_engine, create_sessionmaker
from app.policy.documents import load_corpus
from app.policy.embedding import Embedder, get_embedder
from app.policy.ingest import ingest_policies
from app.policy.retrieve import SearchMode, retrieve
from evals.retrieval.metrics import recall_at_k, reciprocal_rank

QUESTIONS_FILE = Path(__file__).with_name("questions.json")
RECALL_K = 5
MRR_K = 10
MODES: tuple[SearchMode, ...] = get_args(SearchMode)


class Question(BaseModel):
    id: str
    question: str
    expected: list[str]


class QuestionSet(BaseModel):
    disruption_date: date
    questions: list[Question]


@dataclass(frozen=True)
class QuestionResult:
    question: Question
    ranked: list[str]

    @property
    def recall(self) -> float:
        return recall_at_k(self.ranked, self.question.expected, RECALL_K)

    @property
    def reciprocal_rank(self) -> float:
        return reciprocal_rank(self.ranked[:MRR_K], self.question.expected)


@dataclass(frozen=True)
class ModeReport:
    mode: SearchMode
    results: list[QuestionResult]

    @property
    def recall(self) -> float:
        return sum(r.recall for r in self.results) / len(self.results)

    @property
    def mrr(self) -> float:
        return sum(r.reciprocal_rank for r in self.results) / len(self.results)

    @property
    def misses(self) -> list[QuestionResult]:
        return [r for r in self.results if r.recall < 1]


def load_questions() -> QuestionSet:
    return QuestionSet.model_validate(json.loads(QUESTIONS_FILE.read_text(encoding="utf-8")))


async def evaluate(session: AsyncSession, embedder: Embedder) -> dict[SearchMode, ModeReport]:
    questions = load_questions()
    reports: dict[SearchMode, ModeReport] = {}
    for mode in MODES:
        results = []
        for q in questions.questions:
            hits = await retrieve(
                session, q.question, questions.disruption_date, embedder, mode=mode, k=MRR_K
            )
            results.append(QuestionResult(q, [h.section_id for h in hits]))
        reports[mode] = ModeReport(mode, results)
    return reports


def format_report(reports: dict[SearchMode, ModeReport]) -> str:
    lines = [
        f"| mode | recall@{RECALL_K} | MRR@{MRR_K} | questions fully found |",
        "|---|---|---|---|",
    ]
    for report in reports.values():
        found = len(report.results) - len(report.misses)
        lines.append(
            f"| {report.mode} | {report.recall:.3f} | {report.mrr:.3f} "
            f"| {found}/{len(report.results)} |"
        )
    for report in reports.values():
        lines.append("")
        lines.append(f"Misses for {report.mode} (expected not all in top {RECALL_K}):")
        if not report.misses:
            lines.append("  none")
        for r in report.misses:
            lines.append(f"  {r.question.id} {r.question.question!r}")
            lines.append(f"      expected {r.question.expected}, got {r.ranked[:RECALL_K]}")
    return "\n".join(lines)


async def _main() -> str:
    settings = get_settings()
    embedder = get_embedder(settings.embedding_model, settings.embedding_cache_dir)
    engine = create_engine(settings)
    try:
        sessionmaker = create_sessionmaker(engine)
        async with sessionmaker() as session, session.begin():
            await ingest_policies(session, load_corpus(settings.policies_dir), embedder)
        async with sessionmaker() as session:
            return format_report(await evaluate(session, embedder))
    finally:
        await engine.dispose()


def main() -> None:
    print(asyncio.run(_main()))


if __name__ == "__main__":
    main()
