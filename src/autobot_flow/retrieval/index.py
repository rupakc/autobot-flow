"""Index files: plain JSON (never pickle), written inside one folder and checked when read."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from autobot_flow.retrieval.dense import VectorStore
from autobot_flow.retrieval.lexical import LexicalIndex
from autobot_flow.retrieval.types import Chunk, RetrievalError

__all__ = ["INDEX_VERSION", "MAX_INDEX_BYTES", "IndexData", "read_index", "write_index"]

INDEX_VERSION = 1
MAX_INDEX_BYTES = 200 * 1024 * 1024
INDEX_FILE = "index.json"
VECTORS_FILE = "vectors.f32"


@dataclass
class IndexData:
    """What a source's index holds. ``vectors`` is a ``VectorStore`` for dense and hybrid."""

    source: str
    chunks: list[Chunk]
    lexical: LexicalIndex | None
    vectors: VectorStore | None = None
    embedder: str | None = None
    skipped: list[str] = field(default_factory=list)


def _inside(directory: Path, workspace: Path) -> None:
    if not directory.resolve().is_relative_to(workspace.resolve()):
        raise RetrievalError("the index folder is outside the run folder")


def _chunk_json(chunk: Chunk) -> dict[str, JsonValue]:
    return {
        "id": chunk.id,
        "path": chunk.path,
        "heading": chunk.heading,
        "text": chunk.text,
        "start_line": chunk.start_line,
        "end_line": chunk.end_line,
    }


def _write(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def write_index(directory: Path, data: IndexData, *, workspace: Path) -> tuple[str, int]:
    """Write the index and return ``(sha256 of index.json, total bytes)``.

    The folder must be inside ``workspace``. Files are written under temporary names and renamed.
    """
    _inside(directory, workspace)
    document: dict[str, JsonValue] = {
        "version": INDEX_VERSION,
        "source": data.source,
        "chunks": [_chunk_json(chunk) for chunk in data.chunks],
        "lexical": None if data.lexical is None else data.lexical.to_json(),
        "embedder": data.embedder,
        "skipped": list(data.skipped),
        "dimensions": None if data.vectors is None else data.vectors.dimensions,
        "vectors_sha256": None,
    }
    vectors = b"" if data.vectors is None else data.vectors.to_bytes()
    if data.vectors is not None:
        document["vectors_sha256"] = hashlib.sha256(vectors).hexdigest()
    raw = json.dumps(document, ensure_ascii=False, sort_keys=True).encode("utf-8")
    if len(raw) + len(vectors) > MAX_INDEX_BYTES:
        raise RetrievalError("the index is too large")
    directory.mkdir(parents=True, exist_ok=True)
    if data.vectors is not None:
        _write(directory / VECTORS_FILE, vectors)
    _write(directory / INDEX_FILE, raw)
    return hashlib.sha256(raw).hexdigest(), len(raw) + len(vectors)


def _line(value: object) -> bool:
    return value is None or (isinstance(value, int) and not isinstance(value, bool))


def _chunks(value: object) -> list[Chunk]:
    if not isinstance(value, list):
        raise RetrievalError("the index has bad chunks")
    chunks: list[Chunk] = []
    for item in value:
        if not isinstance(item, dict):
            raise RetrievalError("the index has bad chunks")
        id_, path, heading, text = (item.get(k) for k in ("id", "path", "heading", "text"))
        first, last = item.get("start_line"), item.get("end_line")
        if not (
            isinstance(id_, str)
            and isinstance(path, str)
            and isinstance(heading, str)
            and isinstance(text, str)
            and _line(first)
            and _line(last)
        ):
            raise RetrievalError("the index has bad chunks")
        chunks.append(Chunk(id_, path, heading, text, first, last))
    return chunks


def _read_checked(path: Path, expected: str | None) -> bytes:
    if not path.is_file():
        raise RetrievalError(f"an index file is missing: {path.name}")
    if path.stat().st_size > MAX_INDEX_BYTES:
        raise RetrievalError(f"an index file is too large: {path.name}")
    raw = path.read_bytes()
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise RetrievalError(f"an index file changed since it was written: {path.name}")
    return raw


def read_index(directory: Path, expected_sha256: str, *, workspace: Path) -> IndexData:
    """Read an index. Any difference from what was recorded is an error, never a rebuild."""
    _inside(directory, workspace)
    raw = _read_checked(directory / INDEX_FILE, expected_sha256)
    try:
        document = json.loads(raw)
    except ValueError:
        raise RetrievalError("the index file is not valid JSON") from None
    if not isinstance(document, dict) or document.get("version") != INDEX_VERSION:
        raise RetrievalError(f"the index version isn't supported (expected {INDEX_VERSION})")
    source = document.get("source")
    skipped = document.get("skipped")
    embedder = document.get("embedder")
    if (
        not isinstance(source, str)
        or not isinstance(skipped, list)
        or not all(isinstance(s, str) for s in skipped)
        or not (embedder is None or isinstance(embedder, str))
    ):
        raise RetrievalError("the index has bad fields")
    lexical = document.get("lexical")
    chunks = _chunks(document.get("chunks"))
    vectors = _vectors(directory, document, len(chunks))
    return IndexData(
        source,
        chunks,
        None if lexical is None else LexicalIndex.from_json(lexical),
        vectors,
        embedder,
        skipped,
    )


def _vectors(directory: Path, document: dict[str, Any], chunks: int) -> VectorStore | None:
    digest = document.get("vectors_sha256")
    dimensions = document.get("dimensions")
    if digest is None:
        return None
    if (
        not isinstance(digest, str)
        or not isinstance(dimensions, int)
        or isinstance(dimensions, bool)
    ):
        raise RetrievalError("the index has bad vector fields")
    store = VectorStore.from_bytes(_read_checked(directory / VECTORS_FILE, digest), dimensions)
    if store.count != chunks:
        raise RetrievalError("the vector file doesn't match the chunks")
    return store
