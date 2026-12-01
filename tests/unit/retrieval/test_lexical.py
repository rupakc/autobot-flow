import math

import pytest

from autobot_flow.retrieval.lexical import LexicalIndex
from autobot_flow.retrieval.types import Chunk, RetrievalError


def mk(i: int, heading: str, text: str) -> Chunk:
    return Chunk(f"d.md#{i}", "d.md", heading, text, 1, 1)


CHUNKS = [
    mk(1, "Refunds", "Customers may request a refund within 30 days of purchase."),
    mk(2, "Shipping", "Standard shipping takes 5 business days."),
    mk(3, "Refunds > Late", "After 30 days a refund needs manager approval."),
]


def test_ranks_by_term_match_and_drops_zero_scores() -> None:
    index = LexicalIndex.build(CHUNKS)
    hits = index.search("refund approval", 5)
    assert [h.chunk for h in hits] == [2, 0]
    assert index.search("zebra", 5) == []
    assert index.search("", 5) == []
    assert index.search("refund", 0) == []


def test_bm25_value_matches_the_formula() -> None:
    index = LexicalIndex.build(CHUNKS)
    (hit,) = index.search("shipping", 1)
    n, df, tf = 3, 1, 2  # the heading and the body both hold the word
    idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
    norm = 1 - 0.75 + 0.75 * index.lengths[1] / index.average_length
    assert hit.score == pytest.approx(idf * tf * 2.2 / (tf + 1.2 * norm))


def test_limit_ties_and_duplicates_in_query() -> None:
    same = [mk(i, "", "alpha beta") for i in range(1, 5)]
    index = LexicalIndex.build(same)
    assert [h.chunk for h in index.search("alpha alpha", 3)] == [0, 1, 2]
    one = index.search("alpha", 1)[0].score
    assert index.search("alpha alpha", 1)[0].score == one  # duplicate terms count once


def test_round_trip_and_bad_data() -> None:
    index = LexicalIndex.build(CHUNKS)
    again = LexicalIndex.from_json(index.to_json())
    assert again.search("refund", 5) == index.search("refund", 5)
    assert again.size == 3
    bad_cases = (
        None,
        [],
        {},
        {"lengths": "x", "postings": {}},
        {"lengths": [True], "postings": {}},
        {"lengths": [-1], "postings": {}},
        {"lengths": [1], "postings": []},
        {"lengths": [1], "postings": {"a": "x"}},
        {"lengths": [1], "postings": {"a": [[5, 1]]}},
        {"lengths": [1], "postings": {"a": [[0, 0]]}},
        {"lengths": [1], "postings": {"a": [[0]]}},
        {"lengths": [1], "postings": {"a": [[0, "1"]]}},
    )
    for bad in bad_cases:
        with pytest.raises(RetrievalError):
            LexicalIndex.from_json(bad)


def test_empty_index() -> None:
    empty = LexicalIndex.build([])
    assert empty.search("a", 3) == [] and empty.size == 0
