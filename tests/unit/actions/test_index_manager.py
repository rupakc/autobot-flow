from __future__ import annotations

import threading
from collections.abc import Sequence

import pytest
from knowledge_fixtures import Ctx

import autobot_flow.actions.knowledge as k
from autobot_flow.actions.knowledge import IndexManager
from autobot_flow.retrieval.dense import HashingEmbedder
from autobot_flow.retrieval.types import RetrievalError


def small(cfg: object) -> HashingEmbedder:
    return HashingEmbedder(32)


def test_first_call_records_before_writing_then_reuses(docs_ctx: Ctx) -> None:
    root, source, ctx, calls = docs_ctx
    m = IndexManager(source, root, small)
    data = m.ensure(ctx)
    rec = ctx.store.index(ctx.run, source.name)
    assert rec is not None and rec.status == "ready" and rec.chunks == len(data.chunks) > 0
    assert rec.files == 4 and rec.file == "index.json" and rec.bytes and not rec.remote
    assert (ctx.workspace / "knowledge" / source.name / "index.json").is_file()
    assert calls.index("start_index") < calls.index("write_index") < calls.index("finish_index")
    assert m.ensure(ctx).chunks == data.chunks
    assert calls.count("write_index") == 1  # reused, not rebuilt


def test_nothing_is_written_beside_the_documents(docs_ctx: Ctx) -> None:
    root, source, ctx, _ = docs_ctx
    before = sorted(p.name for p in (root / "kb").rglob("*"))
    IndexManager(source, root, small).ensure(ctx)
    assert sorted(p.name for p in (root / "kb").rglob("*")) == before


def test_documents_changing_later_do_not_change_the_run_index(docs_ctx: Ctx) -> None:
    root, source, ctx, _ = docs_ctx
    first = IndexManager(source, root, small).ensure(ctx)
    (root / "kb" / "refunds.md").write_text("# Refunds\n\nNow 60 days.\n")
    again = IndexManager(source, root, small).ensure(ctx)
    assert again.chunks == first.chunks
    assert not any("60 days" in c.text for c in again.chunks)


def test_edited_index_file_is_an_error_not_a_rebuild(docs_ctx: Ctx) -> None:
    root, source, ctx, calls = docs_ctx
    IndexManager(source, root, small).ensure(ctx)
    f = ctx.workspace / "knowledge" / source.name / "index.json"
    f.write_text(f.read_text() + " ")
    with pytest.raises(RetrievalError, match="changed"):
        IndexManager(source, root, small).ensure(ctx)
    assert calls.count("write_index") == 1


def test_building_row_after_a_crash_is_rebuilt(docs_ctx: Ctx) -> None:
    root, source, ctx, _ = docs_ctx
    ctx.store.start_index(ctx.run, source.name, "lexical", False)
    data = IndexManager(source, root, small).ensure(ctx)
    rec = ctx.store.index(ctx.run, source.name)
    assert rec is not None and rec.status == "ready" and data.chunks


def test_limit_errors_happen_before_any_record_or_write(docs_ctx: Ctx) -> None:
    root, source, ctx, _ = docs_ctx
    tiny = source.model_copy(update={"max_files": 1})
    with pytest.raises(RetrievalError):
        IndexManager(tiny, root, small).ensure(ctx)
    assert ctx.store.index(ctx.run, source.name) is None
    assert not (ctx.workspace / "knowledge").exists()


def test_chunk_count_limit(docs_ctx: Ctx, monkeypatch: pytest.MonkeyPatch) -> None:
    root, source, ctx, _ = docs_ctx
    count = len(IndexManager(source, root, small).ensure(ctx).chunks)
    other = ctx.store.create("{}", "{}", {}, ["one"])
    ctx2 = type(ctx)(other, "one", ctx.store.workspace(other), ctx.store)
    monkeypatch.setattr(k, "MAX_CHUNKS", count)
    assert len(IndexManager(source, root, small).ensure(ctx2).chunks) == count  # at the limit
    third = ctx.store.create("{}", "{}", {}, ["one"])
    ctx3 = type(ctx)(third, "one", ctx.store.workspace(third), ctx.store)
    monkeypatch.setattr(k, "MAX_CHUNKS", count - 1)
    with pytest.raises(RetrievalError, match="chunks"):
        IndexManager(source, root, small).ensure(ctx3)
    assert ctx.store.index(ctx3.run, source.name) is None
    assert not ctx3.workspace.exists()


def test_dense_chunk_limit_uses_the_lower_cap(
    docs_ctx_dense: Ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, source, ctx, _ = docs_ctx_dense
    monkeypatch.setattr(k, "MAX_DENSE_CHUNKS", 1)
    with pytest.raises(RetrievalError, match="more than 1 chunks"):
        IndexManager(source, root, small).ensure(ctx)
    assert ctx.store.index(ctx.run, source.name) is None


def test_dense_embeds_after_the_record_and_stores_vectors(docs_ctx_dense: Ctx) -> None:
    root, source, ctx, _ = docs_ctx_dense
    seen: list[str] = []

    class Spy(HashingEmbedder):
        def embed(self, texts: Sequence[str]) -> list[list[float]]:
            record = ctx.store.index(ctx.run, source.name)
            assert record is not None
            seen.append(record.status)
            return super().embed(texts)

    data = IndexManager(source, root, lambda cfg: Spy(32)).ensure(ctx)
    assert seen and set(seen) == {"building"}
    assert data.vectors is not None and data.vectors.count == len(data.chunks)
    assert data.embedder == "hashing" and data.lexical is None
    rec = ctx.store.index(ctx.run, source.name)
    assert rec is not None and not rec.remote and rec.retriever == "dense"


def test_hybrid_builds_both_and_batches_embedding_calls(
    docs_ctx_hybrid: Ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, source, ctx, _ = docs_ctx_hybrid
    monkeypatch.setattr(k, "EMBED_BATCH", 2)
    sizes: list[int] = []

    class Spy(HashingEmbedder):
        def embed(self, texts: Sequence[str]) -> list[list[float]]:
            sizes.append(len(texts))
            return super().embed(texts)

    data = IndexManager(source, root, lambda cfg: Spy(32)).ensure(ctx)
    assert data.lexical is not None and data.vectors is not None
    assert sizes and max(sizes) == 2 and sum(sizes) == len(data.chunks)


def test_wrong_number_of_vectors_is_an_error(docs_ctx_dense: Ctx) -> None:
    root, source, ctx, _ = docs_ctx_dense

    class Short(HashingEmbedder):
        def embed(self, texts: Sequence[str]) -> list[list[float]]:
            return super().embed(texts)[:-1]

    with pytest.raises(RetrievalError, match="wrong number"):
        IndexManager(source, root, lambda cfg: Short(32)).ensure(ctx)


def test_embedder_failure_leaves_building_and_raises(docs_ctx_dense: Ctx) -> None:
    root, source, ctx, calls = docs_ctx_dense

    class Boom(HashingEmbedder):
        def embed(self, texts: Sequence[str]) -> list[list[float]]:
            raise RetrievalError("service down")

    with pytest.raises(RetrievalError, match="service down"):
        IndexManager(source, root, lambda cfg: Boom(32)).ensure(ctx)
    rec = ctx.store.index(ctx.run, source.name)
    assert rec is not None and rec.status == "building"
    assert "write_index" not in calls


def test_a_failed_write_is_a_retrieval_error(
    docs_ctx: Ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, source, ctx, _ = docs_ctx

    def broken(*args: object, **kwargs: object) -> None:
        raise PermissionError("secret path")

    monkeypatch.setattr(k, "write_index", broken)
    with pytest.raises(RetrievalError, match="PermissionError") as caught:
        IndexManager(source, root, small).ensure(ctx)
    assert "secret path" not in str(caught.value)
    rec = ctx.store.index(ctx.run, source.name)
    assert rec is not None and rec.status == "building"


def test_an_empty_dense_source_still_builds(docs_ctx_dense: Ctx) -> None:
    root, source, ctx, _ = docs_ctx_dense
    empty = source.model_copy(update={"include": ["**/*.nothing"]})
    data = IndexManager(empty, root, small).ensure(ctx)
    assert data.chunks == [] and data.vectors is not None and data.vectors.count == 0


def test_concurrent_calls_build_once(docs_ctx: Ctx) -> None:
    root, source, ctx, calls = docs_ctx
    m = IndexManager(source, root, small)
    threads = [threading.Thread(target=m.ensure, args=(ctx,)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls.count("write_index") == 1
