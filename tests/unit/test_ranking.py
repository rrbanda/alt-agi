"""Ranking analytics unit tests."""
import pytest
from decimal import Decimal

from alt_agi.analytics.ranking import (
    min_max_normalize,
    weighted_score,
    feature_contributions,
    rank_candidates,
)


def _d(x) -> Decimal:
    return Decimal(str(x))


def test_min_max_normalize_basic():
    vals = [0, 5, 10]
    result = min_max_normalize(vals)
    assert result[0] == _d(0)
    assert result[1] == _d("0.5")
    assert result[2] == _d(1)


def test_min_max_normalize_all_equal():
    vals = [5, 5, 5]
    result = min_max_normalize(vals)
    # Uniform feature carries no information — zero contribution to avoid wasting weight
    assert all(v == _d("0.0") for v in result)


def test_min_max_normalize_inverted():
    vals = [0, 5, 10]
    result = min_max_normalize(vals, invert=True)
    assert result[0] == _d(1)
    assert result[2] == _d(0)


def test_weighted_score():
    features = {"a": _d("0.8"), "b": _d("0.6")}
    weights = {"a": _d("1.0"), "b": _d("0.5")}
    score = weighted_score(features, weights)
    assert score == _d("1.1")


def test_weighted_score_missing_feature():
    features = {"a": _d("0.8")}
    weights = {"a": _d("1.0"), "b": _d("0.5")}
    score = weighted_score(features, weights)
    assert score == _d("0.8")  # b scores 0


def test_rank_candidates_order():
    candidates = [
        {"symbol": "A", "baseline_rank": 1, "relative_volume": 2.0, "or_volume": 100000, "atr": 2.0},
        {"symbol": "B", "baseline_rank": 2, "relative_volume": 5.0, "or_volume": 300000, "atr": 3.0},
        {"symbol": "C", "baseline_rank": 3, "relative_volume": 1.5, "or_volume": 80000, "atr": 1.5},
    ]
    weights = {"relative_volume": _d("1.0"), "or_volume": _d("0.5")}
    extractors = {
        "relative_volume": lambda c: c["relative_volume"],
        "or_volume": lambda c: c["or_volume"],
    }
    ranked = rank_candidates(candidates, weights, extractors)
    assert len(ranked) == 3
    # B has highest rvol and volume → rank 1
    assert ranked[0]["symbol"] == "B"
    assert ranked[0]["contextual_rank"] == 1
    # All candidates preserved
    symbols = {r["symbol"] for r in ranked}
    assert symbols == {"A", "B", "C"}


def test_rank_candidates_empty():
    ranked = rank_candidates([], {}, {})
    assert ranked == []


def test_rank_candidates_tie_broken_by_baseline():
    # Two candidates with same features → tie broken by baseline_rank
    candidates = [
        {"symbol": "X", "baseline_rank": 2, "v": 1.0},
        {"symbol": "Y", "baseline_rank": 1, "v": 1.0},
    ]
    weights = {"v": _d("1.0")}
    extractors = {"v": lambda c: c["v"]}
    ranked = rank_candidates(candidates, weights, extractors)
    # Tie → lower baseline_rank wins
    assert ranked[0]["symbol"] == "Y"
