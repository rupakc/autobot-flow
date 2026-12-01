"""The built-in ``retrieve`` tool and the per-run indexes behind it."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from autobot_flow.actions.context import ToolContext
from autobot_flow.retrieval.chunking import chunk_document
from autobot_flow.retrieval.dense import Embedder, VectorStore
from autobot_flow.retrieval.index import IndexData, read_index, write_index
from autobot_flow.retrieval.lexical import LexicalIndex
from autobot_flow.retrieval.sources import load_documents, scan_source
from autobot_flow.retrieval.types import Chunk, RetrievalError
from autobot_flow.spec.knowledge import EmbedderConfig, KnowledgeSource

__all__ = ["EmbedderFactory", "IndexManager"]

EmbedderFactory = Callable[[EmbedderConfig], Embedder]

MAX_CHUNKS = 50_000
MAX_DENSE_CHUNKS = 20_000
EMBED_BATCH = 64
INDEX_FILE = "index.json"


def _embedding_text(chunk: Chunk) -> str:
    return f"{chunk.heading}\n{chunk.text}" if chunk.heading else chunk.text


class IndexManager:
    """Builds one source's index on first use, inside an authorized call, then reuses it.

    The order in ``ensure`` is the contract: read-only checks first, then the ``indexes`` row,
    and only then anything that writes to disk or sends text to an embedder.
    """

    def __init__(self, source: KnowledgeSource, root: Path, make_embedder: EmbedderFactory) -> None:
        self.source = source
        self.root = root
        self._make_embedder = make_embedder
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], IndexData] = {}

    def ensure(self, context: ToolContext) -> IndexData:
        """Return the run's index for this source, building it if it isn't ready. Blocking."""
        source = self.source
        with self._lock:
            record = context.store.index(context.run, source.name)
            if record is not None and record.status == "ready" and record.sha256:
                key = (context.run, record.sha256)
                if key not in self._cache:
                    # A digest mismatch is an error. A ready index is never silently rebuilt.
                    self._cache[key] = read_index(
                        context.workspace / "knowledge" / source.name,
                        record.sha256,
                        workspace=context.workspace,
                    )
                return self._cache[key]
            return self._build(context)

    def _limit(self) -> int:
        if self.source.retriever == "lexical":
            return MAX_CHUNKS
        return min(MAX_CHUNKS, MAX_DENSE_CHUNKS)

    def _build(self, context: ToolContext) -> IndexData:
        source = self.source
        # 1. Read-only: look at the files and cut them into chunks. Nothing is recorded yet.
        scan = scan_source(self.root, source)
        documents, notes = load_documents(self.root, source, scan)
        chunks: list[Chunk] = []
        limit = self._limit()
        for document in documents:
            chunks += chunk_document(
                document.path,
                document.text,
                document.kind,
                max_chars=source.chunk.max_chars,
                overlap_chars=source.chunk.overlap_chars,
            )
            if len(chunks) > limit:
                raise RetrievalError(f"source {source.name!r}: more than {limit} chunks")
        # 2. The record. After this row exists, writing and sending are allowed.
        remote = source.embedder is not None and source.embedder.remote
        context.store.start_index(context.run, source.name, source.retriever, remote)
        data = IndexData(
            source.name,
            chunks,
            LexicalIndex.build(chunks) if source.retriever != "dense" else None,
            skipped=[*scan.skipped, *notes],
        )
        try:
            if source.embedder is not None and source.retriever != "lexical":
                embedder = self._make_embedder(source.embedder)
                data.vectors = self._embed(embedder, chunks)
                data.embedder = embedder.name
            digest, size = write_index(
                context.workspace / "knowledge" / source.name,
                data,
                workspace=context.workspace,
            )
        except OSError as exc:
            raise RetrievalError(
                f"source {source.name!r}: couldn't write the index ({type(exc).__name__})"
            ) from None
        context.store.finish_index(
            context.run,
            source.name,
            sha256=digest,
            file=INDEX_FILE,
            files=len(documents),
            chunks=len(chunks),
            bytes=size,
        )
        self._cache[(context.run, digest)] = data
        return data

    @staticmethod
    def _embed(embedder: Embedder, chunks: list[Chunk]) -> VectorStore:
        vectors: list[list[float]] = []
        for start in range(0, len(chunks), EMBED_BATCH):
            batch = chunks[start : start + EMBED_BATCH]
            reply = embedder.embed([_embedding_text(chunk) for chunk in batch])
            if len(reply) != len(batch):
                raise RetrievalError("the embedder returned the wrong number of vectors")
            vectors += reply
        return VectorStore.from_vectors(vectors, embedder.dimensions or 1)
