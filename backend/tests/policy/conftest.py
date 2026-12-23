import hashlib
from collections.abc import Sequence

import pytest

from app.db.models import EMBEDDING_DIMENSIONS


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
