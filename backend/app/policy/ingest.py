"""Load the policy folder into policy_sections. Safe to run any number of times.

Rows are keyed by section id (DOC-vN#S). A section whose text and model are unchanged keeps
its embedding; changed sections are re-embedded; sections no longer in the folder are deleted.
"""

import asyncio
import hashlib
import logging
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import PolicySection
from app.db.session import create_engine, create_sessionmaker
from app.logging_config import configure_logging
from app.policy.documents import PolicyDocument, Section, load_corpus
from app.policy.embedding import Embedder, get_embedder

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestResult:
    embedded: int
    unchanged: int
    deleted: int


def embedding_text(doc: PolicyDocument, section: Section) -> str:
    """What the model sees: titles give a short section its context."""
    return f"{doc.title}. {section.title}.\n{section.text}"


def content_hash(text: str, model_name: str) -> str:
    return hashlib.sha256(f"{model_name}\n{text}".encode()).hexdigest()


async def ingest_policies(
    session: AsyncSession, docs: list[PolicyDocument], embedder: Embedder
) -> IngestResult:
    """Upsert every section of docs and delete the rest. The caller owns the transaction."""
    current = await session.execute(select(PolicySection.section_id, PolicySection.content_hash))
    existing = {section_id: digest for section_id, digest in current}

    rows: list[dict[str, object]] = []
    to_embed: list[tuple[int, str]] = []
    for doc in docs:
        for section in doc.sections:
            text = embedding_text(doc, section)
            section_id = doc.section_id(section)
            digest = content_hash(text, embedder.model_name)
            if existing.get(section_id) == digest:
                continue
            to_embed.append((len(rows), text))
            rows.append(
                {
                    "section_id": section_id,
                    "doc_id": doc.doc_id,
                    "version": doc.version,
                    "section_number": section.number,
                    "doc_title": doc.title,
                    "section_title": section.title,
                    "body": section.text,
                    "effective_from": doc.effective_from,
                    "effective_to": doc.effective_to,
                    "content_hash": digest,
                }
            )

    if to_embed:
        vectors = await asyncio.to_thread(embedder.embed_passages, [text for _, text in to_embed])
        for (index, _), vector in zip(to_embed, vectors, strict=True):
            rows[index]["embedding"] = vector
        statement = insert(PolicySection).values(rows)
        updated = {c: statement.excluded[c] for c in rows[0] if c != "section_id"}
        await session.execute(
            statement.on_conflict_do_update(index_elements=["section_id"], set_=updated)
        )

    wanted = {doc.section_id(s) for doc in docs for s in doc.sections}
    stale = set(existing) - wanted
    if stale:
        await session.execute(delete(PolicySection).where(PolicySection.section_id.in_(stale)))

    return IngestResult(embedded=len(rows), unchanged=len(wanted) - len(rows), deleted=len(stale))


async def _main() -> IngestResult:
    settings = get_settings()
    docs = load_corpus(settings.policies_dir)
    embedder = get_embedder(settings.embedding_model, settings.embedding_cache_dir)
    engine = create_engine(settings)
    try:
        async with create_sessionmaker(engine)() as session, session.begin():
            return await ingest_policies(session, docs, embedder)
    finally:
        await engine.dispose()


def main() -> None:
    configure_logging(get_settings().log_level)
    result = asyncio.run(_main())
    # Policies are shared reference data, so this log line has no run_id.
    logger.info(
        "ingested policies",
        extra={
            "embedded": result.embedded,
            "unchanged": result.unchanged,
            "deleted": result.deleted,
        },
    )
    print(
        f"policies: {result.embedded} embedded, {result.unchanged} unchanged, "
        f"{result.deleted} deleted"
    )


if __name__ == "__main__":
    main()
