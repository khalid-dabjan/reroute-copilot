"""Reciprocal rank fusion. Pure."""

import pytest

from app.policy.retrieve import RRF_K, reciprocal_rank_fusion


def test_item_ranked_well_in_both_lists_wins() -> None:
    fused = reciprocal_rank_fusion([["a", "b", "c"], ["b", "c", "a"]])
    assert fused[0][0] == "b"


def test_score_is_sum_of_reciprocal_ranks() -> None:
    fused = dict(reciprocal_rank_fusion([["a", "b"], ["b"]]))
    assert fused["a"] == pytest.approx(1 / (RRF_K + 1))
    assert fused["b"] == pytest.approx(1 / (RRF_K + 2) + 1 / (RRF_K + 1))


def test_item_in_only_one_list_is_kept() -> None:
    fused = dict(reciprocal_rank_fusion([["a"], ["b"]]))
    assert set(fused) == {"a", "b"}


def test_ties_break_by_id_so_results_are_deterministic() -> None:
    assert [i for i, _ in reciprocal_rank_fusion([["b"], ["a"]])] == ["a", "b"]


def test_empty_lists() -> None:
    assert reciprocal_rank_fusion([[], []]) == []
