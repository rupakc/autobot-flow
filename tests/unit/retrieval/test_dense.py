from __future__ import annotations

import math
import subprocess
import sys
from collections.abc import Sequence

import pytest

from autobot_flow.retrieval.dense import HashingEmbedder, VectorStore, reciprocal_rank_fusion
from autobot_flow.retrieval.types import Hit, RetrievalError


def dot(u: Sequence[float], v: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(u, v, strict=True))


def test_hashing_is_deterministic_normalized_and_shares_words() -> None:
    e = HashingEmbedder(64)
    a, b, c = e.embed(["refund within 30 days", "refund within 30 days", "shipping takes 5 days"])
    assert a == b and len(a) == 64
    assert math.isclose(sum(x * x for x in a), 1.0, rel_tol=1e-9)
    assert e.embed([""])[0] == [0.0] * 64
    query = e.embed(["refund days"])[0]
    assert dot(a, query) > dot(c, query)
    assert not e.remote and e.name == "hashing" and e.dimensions == 64
    assert HashingEmbedder().dimensions == 256


def test_hashing_is_stable_across_processes() -> None:
    code = (
        "from autobot_flow.retrieval.dense import HashingEmbedder as H;"
        "print([round(x, 6) for x in H(16).embed(['alpha beta'])[0]])"
    )
    out = {
        subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            env={"PYTHONHASHSEED": str(seed)},
            check=True,
        ).stdout
        for seed in (1, 2)
    }
    assert len(out) == 1


def test_vector_search_and_round_trip() -> None:
    store = VectorStore.from_vectors([[1, 0], [0, 1], [1, 1], [-1, 0]], 2)
    assert [h.chunk for h in store.search([1, 0], 4)] == [0, 2]
    assert [h.chunk for h in store.search([1, 0], 1)] == [0]
    assert store.search([1, 0], 0) == []
    again = VectorStore.from_bytes(store.to_bytes(), 2)
    assert again.count == 4 and again.search([0, 1], 1)[0].chunk == 1
    assert store.search([0, 0], 3) == []


def test_vector_errors() -> None:
    with pytest.raises(RetrievalError):
        VectorStore.from_vectors([[1, 0, 0]], 2)
    with pytest.raises(RetrievalError):
        VectorStore.from_vectors([[float("nan"), 0]], 2)
    with pytest.raises(RetrievalError):
        VectorStore.from_vectors([[1]], 0)
    with pytest.raises(RetrievalError):
        VectorStore.from_bytes(b"123", 2)
    with pytest.raises(RetrievalError):
        VectorStore.from_bytes(b"", 0)
    store = VectorStore.from_vectors([[1, 0]], 2)
    with pytest.raises(RetrievalError):
        store.search([1], 1)
    with pytest.raises(RetrievalError):
        store.search([float("inf"), 0], 1)


def test_rank_fusion() -> None:
    a = [Hit(0, 3.0), Hit(1, 2.0)]
    b = [Hit(1, 0.9), Hit(2, 0.5)]
    fused = reciprocal_rank_fusion([a, b], 3)
    assert [h.chunk for h in fused] == [1, 0, 2]
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)
    assert reciprocal_rank_fusion([a, b], 1)[0].chunk == 1
    assert reciprocal_rank_fusion([], 3) == []
