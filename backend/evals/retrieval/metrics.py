"""Retrieval metrics. Pure."""

from collections.abc import Sequence


def recall_at_k(ranked: Sequence[str], expected: Sequence[str], k: int) -> float:
    """Share of the expected sections that appear in the top k."""
    if not expected:
        raise ValueError("expected must not be empty")
    top = set(ranked[:k])
    return sum(1 for e in expected if e in top) / len(expected)


def reciprocal_rank(ranked: Sequence[str], expected: Sequence[str]) -> float:
    """1 / rank of the first expected section, or 0 if none was returned."""
    wanted = set(expected)
    for rank, item in enumerate(ranked, start=1):
        if item in wanted:
            return 1 / rank
    return 0.0
