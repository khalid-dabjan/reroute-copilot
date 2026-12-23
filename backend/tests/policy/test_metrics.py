"""Retrieval metrics used by the evaluation. Pure."""

import pytest

from evals.retrieval.metrics import recall_at_k, reciprocal_rank


def test_recall_counts_expected_sections_in_top_k() -> None:
    assert recall_at_k(["a", "b", "c"], ["c", "z"], k=3) == 0.5
    assert recall_at_k(["a", "b", "c"], ["c"], k=2) == 0.0
    assert recall_at_k(["a"], ["a"], k=5) == 1.0


def test_reciprocal_rank_uses_first_expected_hit() -> None:
    assert reciprocal_rank(["a", "b", "c"], ["c", "b"]) == pytest.approx(0.5)
    assert reciprocal_rank(["a"], ["z"]) == 0.0


def test_expected_must_not_be_empty() -> None:
    with pytest.raises(ValueError):
        recall_at_k(["a"], [], k=5)
