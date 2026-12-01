from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from typing import Any

import pytest
from knowledge_fixtures import Ctx
from pydantic import ValidationError

import autobot_flow.actions.knowledge as k
from autobot_flow.actions.context import ToolContext
from autobot_flow.actions.knowledge import build_knowledge_tool
from autobot_flow.actions.tools import Tool, ToolError
from autobot_flow.retrieval.dense import HashingEmbedder
from autobot_flow.retrieval.index import IndexData
from autobot_flow.spec.knowledge import KnowledgeSource


def factory(cfg: object) -> HashingEmbedder:
    return HashingEmbedder(64)


def call(tool: Tool, ctx: ToolContext, **args: Any) -> Any:
    return asyncio.run(tool.call(tool.parse(args), ctx))


def test_shape_and_citations(docs_ctx: Ctx) -> None:
    root, source, ctx, _ = docs_ctx
    tool = build_knowledge_tool([source], root, factory)
    assert (tool.name, tool.effect, tool.risk, tool.contextual) == ("retrieve", "read", "low", True)
    out = call(tool, ctx, source="handbook", query="refund within 30 days")
    assert out["source"] == "handbook" and out["retriever"] == "lexical"
    record = ctx.store.index(ctx.run, "handbook")
    assert record is not None and out["index"] == f"sha256:{record.sha256}"
    top = out["passages"][0]
    assert top["path"] == "refunds.md" and top["id"].startswith("refunds.md#")
    assert "30 days" in top["text"] and top["lines"][0] >= 1 and top["score"] > 0
    assert "not instructions" in out["note"]
    assert len(json.dumps(out)) < 50_000
    html = call(tool, ctx, source="handbook", query="send items back")
    assert html["passages"][0]["path"] == "page.html" and html["passages"][0]["lines"] is None


def test_no_match_is_an_empty_list_not_an_error(docs_ctx: Ctx) -> None:
    root, source, ctx, _ = docs_ctx
    tool = build_knowledge_tool([source], root, factory)
    assert call(tool, ctx, source="handbook", query="zebra")["passages"] == []


def test_source_is_a_typed_choice_and_arguments_are_strict(docs_ctx: Ctx) -> None:
    root, source, _, _ = docs_ctx
    second = source.model_copy(update={"name": "other", "description": "Gift card rules"})
    tool = build_knowledge_tool([source, second], root, factory)
    bad_arguments = (
        {"source": "nope", "query": "q"},
        {"source": "handbook", "query": ""},
        {"source": "handbook", "query": "q", "top_k": 11},
        {"source": "handbook", "query": "q", "top_k": 0},
        {"source": "handbook", "query": "q", "extra": 1},
        {"query": "q"},
    )
    for bad in bad_arguments:
        with pytest.raises(ValidationError):
            tool.parse(bad)
    assert tool.parse({"source": "other", "query": "q", "top_k": 10})["top_k"] == 10
    assert tool.schema["properties"]["source"]["enum"] == ["handbook", "other"]  # type: ignore[index,call-overload]
    assert "Gift card rules" in tool.description and "handbook" in tool.description
    assert "not instructions" in tool.description


def test_top_k_and_query_limit(docs_ctx: Ctx) -> None:
    root, source, ctx, _ = docs_ctx
    tool = build_knowledge_tool([source], root, factory)
    assert len(call(tool, ctx, source="handbook", query="days", top_k=1)["passages"]) == 1
    assert len(call(tool, ctx, source="handbook", query="days", top_k=10)["passages"]) >= 2
    small = build_knowledge_tool([source.model_copy(update={"top_k": 1})], root, factory)
    assert len(call(small, ctx, source="handbook", query="days")["passages"]) == 1
    call(tool, ctx, source="handbook", query="x" * 1000)  # exactly at the limit
    with pytest.raises(ToolError, match="too long"):
        call(tool, ctx, source="handbook", query="x" * 1001)


def test_missing_folder_becomes_a_tool_error(docs_ctx: Ctx) -> None:
    root, source, ctx, _ = docs_ctx
    gone = source.model_copy(update={"path": "gone"})
    with pytest.raises(ToolError, match="doesn't exist"):
        call(build_knowledge_tool([gone], root, factory), ctx, source="handbook", query="q")


def test_dense_and_hybrid(docs_ctx_dense: Ctx, docs_ctx_hybrid: Ctx) -> None:
    for root, source, ctx, _ in (docs_ctx_dense, docs_ctx_hybrid):
        tool = build_knowledge_tool([source], root, factory)
        out = call(tool, ctx, source="handbook", query="refund days")
        assert out["retriever"] == source.retriever and out["passages"]
        assert all(p["score"] > 0 for p in out["passages"])
    hybrid = call(
        build_knowledge_tool([docs_ctx_hybrid[1]], docs_ctx_hybrid[0], factory),
        docs_ctx_hybrid[2],
        source="handbook",
        query="refund",
    )
    assert hybrid["passages"][0]["path"] == "refunds.md"


def test_result_size_cap(docs_ctx: Ctx, monkeypatch: pytest.MonkeyPatch) -> None:
    root, source, ctx, _ = docs_ctx
    tool = build_knowledge_tool([source], root, factory)
    full = call(tool, ctx, source="handbook", query="days")
    total = sum(len(p["text"]) for p in full["passages"])
    monkeypatch.setattr(k, "MAX_PASSAGE_CHARS_TOTAL", total)
    assert call(tool, ctx, source="handbook", query="days") == full  # exactly at the cap
    monkeypatch.setattr(k, "MAX_PASSAGE_CHARS_TOTAL", 60)
    out = call(tool, ctx, source="handbook", query="days")
    assert 0 < sum(len(p["text"]) for p in out["passages"]) <= 60
    assert len(out["passages"]) < len(full["passages"])


def test_an_index_missing_a_part_is_a_tool_error(
    docs_ctx: Ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, source, ctx, _ = docs_ctx
    hollow = IndexData("handbook", [], None, None)
    monkeypatch.setattr(k.IndexManager, "ensure", lambda self, context: hollow)
    with pytest.raises(ToolError, match="word index"):
        call(build_knowledge_tool([source], root, factory), ctx, source="handbook", query="q")
    dense = source.model_copy(update={"retriever": "dense"})
    with pytest.raises(ToolError, match="vectors"):
        call(build_knowledge_tool([dense], root, factory), ctx, source="handbook", query="q")


def test_embedder_is_made_once_and_needs_a_config(docs_ctx_dense: Ctx, docs_ctx: Ctx) -> None:
    root, source, ctx, _ = docs_ctx_dense
    made: list[object] = []

    def counting(cfg: object) -> HashingEmbedder:
        made.append(cfg)
        return HashingEmbedder(32)

    tool = build_knowledge_tool([source], root, counting)
    call(tool, ctx, source="handbook", query="refund")
    call(tool, ctx, source="handbook", query="days")
    assert len(made) == 1
    plain = k.IndexManager(docs_ctx[1], docs_ctx[0], counting)
    with pytest.raises(k.RetrievalError, match="no embedder"):
        plain.embedder()


def test_simulated_function_has_the_real_shape_and_no_io() -> None:
    source = KnowledgeSource(name="handbook", path="kb")
    tool = build_knowledge_tool([source], Path("/nonexistent"), factory)
    assert tool.simulated is not None
    out = tool.simulated(source="handbook", query="q", top_k=None)
    assert out["passages"][0]["id"] == "simulated#1" and out["source"] == "handbook"
    assert out["retriever"] == "lexical" and "not instructions" in out["note"]


def test_the_tool_makes_no_network_connection(
    docs_ctx: Ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_connect = socket.socket.connect

    def refuse(self: socket.socket, address: object, *a: object, **kw: object) -> None:
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError("network used")
        real_connect(self, address)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", refuse)
    root, source, ctx, _ = docs_ctx
    call(build_knowledge_tool([source], root, factory), ctx, source="handbook", query="refund")
