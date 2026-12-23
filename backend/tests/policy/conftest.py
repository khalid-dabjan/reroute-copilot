import asyncio
import hashlib
from collections.abc import Sequence

import pytest

from app.config import Settings
from app.db.models import EMBEDDING_DIMENSIONS
from app.db.session import create_engine, create_sessionmaker
from app.policy.documents import PolicyDocument, load_corpus
from app.policy.embedding import Embedder, get_embedder
from app.policy.ingest import ingest_policies


class FakeEmbedder:
    """Deterministic vectors from a hash, so database tests do not load the model."""

    model_name = "fake-embedder"

    def __init__(self) -> None:
        self.passages_embedded = 0

    def _vector(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode()).digest()
        return [digest[i % len(digest)] / 255 + 0.01 for i in range(EMBEDDING_DIMENSIONS)]

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        self.passages_embedded += len(texts)
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


@pytest.fixture
def fake_embedder() -> FakeEmbedder:
    return FakeEmbedder()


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
