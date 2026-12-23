"""Local embeddings with fastembed. No network calls once the model files are cached."""

from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from fastembed import TextEmbedding
from fastembed.common.types import NumpyArray


class Embedder(Protocol):
    model_name: str

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def _as_floats(vector: NumpyArray) -> list[float]:
    return [float(x) for x in vector]


class FastEmbedder:
    def __init__(self, model_name: str, cache_dir: Path) -> None:
        self.model_name = model_name
        self._model = TextEmbedding(model_name=model_name, cache_dir=str(cache_dir))

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [_as_floats(vector) for vector in self._model.passage_embed(list(texts))]

    def embed_query(self, text: str) -> list[float]:
        # fastembed adds no query instruction for bge-small-en-v1.5; v1.5 works without one.
        return _as_floats(next(iter(self._model.query_embed(text))))


@lru_cache
def get_embedder(model_name: str, cache_dir: Path) -> FastEmbedder:
    """One loaded model per process: loading takes about a second."""
    return FastEmbedder(model_name, cache_dir)
