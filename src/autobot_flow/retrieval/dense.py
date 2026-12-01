"""Vectors: the embedder interface, a built-in hashing embedder, cosine search and rank fusion.

The hashing embedder has no understanding of meaning. It hashes words and word pairs into a fixed
number of buckets, so texts that share words end up close. It exists so the dense and hybrid code
paths work, and can be tested and demonstrated, with no service and no download.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import sys
from array import array
from collections.abc import Sequence
from operator import mul
from typing import Protocol

from autobot_flow.retrieval.text import tokenize
from autobot_flow.retrieval.types import Hit, RetrievalError

__all__ = ["Embedder", "HashingEmbedder", "VectorStore", "reciprocal_rank_fusion"]


class Embedder(Protocol):
    """Turns texts into vectors. ``remote`` is true when the texts leave this machine."""

    name: str
    dimensions: int
    remote: bool

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class HashingEmbedder:
    """Signed feature hashing of words and word pairs. Deterministic; not semantic."""

    name = "hashing"
    remote = False

    def __init__(self, dimensions: int = 256) -> None:
        self.dimensions = dimensions

    def _one(self, text: str) -> list[float]:
        tokens = tokenize(text)
        features = [*tokens, *(f"{a} {b}" for a, b in itertools.pairwise(tokens))]
        vector = [0.0] * self.dimensions
        for feature in features:
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dimensions
            vector[bucket] += 1.0 if digest[4] & 1 else -1.0
        return _unit(vector)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._one(text) for text in texts]


def _unit(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector] if norm else [0.0] * len(vector)


class VectorStore:
    """Unit vectors stored as packed 32-bit floats. Search is a linear cosine scan."""

    def __init__(self, data: array[float], dimensions: int) -> None:
        self._data = data
        self.dimensions = dimensions
        self.count = len(data) // dimensions

    @classmethod
    def from_vectors(cls, vectors: Sequence[Sequence[float]], dimensions: int) -> VectorStore:
        if dimensions < 1:
            raise RetrievalError("vectors need at least one dimension")
        data: array[float] = array("f")
        for vector in vectors:
            if len(vector) != dimensions:
                raise RetrievalError("a vector has the wrong length")
            if not all(math.isfinite(x) for x in vector):
                raise RetrievalError("a vector holds a value that is not a finite number")
            data.extend(_unit(vector))
        return cls(data, dimensions)

    def search(self, vector: Sequence[float], limit: int) -> list[Hit]:
        """Chunks with a cosine score above zero, best first, ties by position."""
        if len(vector) != self.dimensions:
            raise RetrievalError("the query vector has the wrong length")
        if not all(math.isfinite(x) for x in vector):
            raise RetrievalError("the query vector holds a value that is not a finite number")
        query = _unit(vector)
        scores: list[tuple[float, int]] = []
        for position in range(self.count):
            row = self._data[position * self.dimensions : (position + 1) * self.dimensions]
            score = sum(map(mul, row, query))
            if score > 0:
                scores.append((score, position))
        scores.sort(key=lambda item: (-item[0], item[1]))
        return [Hit(position, score) for score, position in scores[: max(limit, 0)]]

    def to_bytes(self) -> bytes:
        data = array("f", self._data)
        if sys.byteorder == "big":  # pragma: no cover - the file is always little-endian
            data.byteswap()
        return data.tobytes()

    @classmethod
    def from_bytes(cls, raw: bytes, dimensions: int) -> VectorStore:
        if dimensions < 1 or len(raw) % (4 * dimensions):
            raise RetrievalError("the vector file has the wrong size")
        data: array[float] = array("f")
        data.frombytes(raw)
        if sys.byteorder == "big":  # pragma: no cover - the file is always little-endian
            data.byteswap()
        return cls(data, dimensions)


def reciprocal_rank_fusion(rankings: Sequence[Sequence[Hit]], limit: int, k: int = 60) -> list[Hit]:
    """Merge rankings by ``sum(1 / (k + rank))``. It needs no score calibration."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, hit in enumerate(ranking, start=1):
            scores[hit.chunk] = scores.get(hit.chunk, 0.0) + 1 / (k + rank)
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    return [Hit(chunk, score) for chunk, score in ranked[: max(limit, 0)]]
