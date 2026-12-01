"""A BM25 word-matching index, written from scratch. It matches words; it has no synonyms."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

from pydantic import JsonValue

from autobot_flow.retrieval.text import tokenize
from autobot_flow.retrieval.types import Chunk, Hit, RetrievalError

__all__ = ["K1", "B", "LexicalIndex"]

K1 = 1.2
B = 0.75


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class LexicalIndex:
    """Okapi BM25 over chunks. The indexed text of a chunk is its heading plus its text."""

    def __init__(self, lengths: list[int], postings: dict[str, list[tuple[int, int]]]) -> None:
        self.lengths = lengths
        self.postings = postings
        self.size = len(lengths)
        self.average_length = sum(lengths) / len(lengths) if lengths else 0.0

    @classmethod
    def build(cls, chunks: Sequence[Chunk]) -> LexicalIndex:
        lengths: list[int] = []
        postings: dict[str, list[tuple[int, int]]] = {}
        for position, chunk in enumerate(chunks):
            tokens = tokenize(chunk.heading + "\n" + chunk.text)
            lengths.append(len(tokens))
            for term, count in sorted(Counter(tokens).items()):
                postings.setdefault(term, []).append((position, count))
        return cls(lengths, postings)

    def search(self, query: str, limit: int) -> list[Hit]:
        """The best chunks for the query, highest score first, ties by position."""
        scores: dict[int, float] = {}
        for term in dict.fromkeys(tokenize(query)):
            entries = self.postings.get(term)
            if not entries:
                continue
            idf = math.log(1 + (self.size - len(entries) + 0.5) / (len(entries) + 0.5))
            for position, count in entries:
                norm = 1 - B + B * self.lengths[position] / self.average_length
                scores[position] = scores.get(position, 0.0) + (
                    idf * count * (K1 + 1) / (count + K1 * norm)
                )
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return [Hit(position, score) for position, score in ranked[: max(limit, 0)]]

    def to_json(self) -> dict[str, JsonValue]:
        postings: dict[str, JsonValue] = {
            term: [[position, count] for position, count in entries]
            for term, entries in sorted(self.postings.items())
        }
        return {"lengths": list(self.lengths), "postings": postings}

    @classmethod
    def from_json(cls, data: object) -> LexicalIndex:
        if not isinstance(data, dict):
            raise RetrievalError("the lexical index is not an object")
        lengths = data.get("lengths")
        raw = data.get("postings")
        if not isinstance(lengths, list) or not all(_is_int(n) and n >= 0 for n in lengths):
            raise RetrievalError("the lexical index has bad lengths")
        if not isinstance(raw, dict):
            raise RetrievalError("the lexical index has bad postings")
        postings: dict[str, list[tuple[int, int]]] = {}
        for term, entries in raw.items():
            if not isinstance(term, str) or not isinstance(entries, list):
                raise RetrievalError("the lexical index has bad postings")
            parsed: list[tuple[int, int]] = []
            for entry in entries:
                ok = isinstance(entry, list) and len(entry) == 2 and all(_is_int(n) for n in entry)
                if not ok or not 0 <= entry[0] < len(lengths) or entry[1] < 1:
                    raise RetrievalError("the lexical index has bad postings")
                parsed.append((entry[0], entry[1]))
            postings[term] = parsed
        return cls(lengths, postings)
