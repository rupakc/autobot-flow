"""Small shared types for document search."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["Chunk", "Hit", "RetrievalError"]


class RetrievalError(Exception):
    """Document search failed. Messages never hold document text or secrets."""


@dataclass(frozen=True)
class Chunk:
    """One passage. ``id`` is ``<path>#<n>``; lines are 1-based, or None for HTML."""

    id: str
    path: str
    heading: str
    text: str
    start_line: int | None
    end_line: int | None


@dataclass(frozen=True)
class Hit:
    """A ranked result: the position of a chunk in its index, and its score."""

    chunk: int
    score: float
