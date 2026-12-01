from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from flow_helpers import Script, call, final, make_plan
from knowledge_fixtures import Ctx, docs, docs_ctx_remote  # noqa: F401

from autobot_flow import Workflow
from autobot_flow.actions.knowledge import IndexManager
from autobot_flow.adapters import embeddings as em
from autobot_flow.adapters.base import ModelError
from autobot_flow.retrieval.types import RetrievalError
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.knowledge import EmbedderConfig

CFG: dict[str, Any] = {
    "provider": "openai-compatible",
    "model": "m",
    "base_url": "https://e.example/v1/",
    "allow_remote": True,
}


def test_request_shape_and_ordering(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake(
        url: str, headers: Any, payload: Any, *, provider: str, secret: Any, timeout: Any
    ) -> Any:
        seen.update(url=url, headers=headers, payload=payload, secret=secret, timeout=timeout)
        return {"data": [{"index": 1, "embedding": [0.0, 1.0]}, {"index": 0, "embedding": [1, 0]}]}

    monkeypatch.setattr(em, "_post_json", fake)
    e = em.OpenAICompatEmbedder(base_url="https://e.example/v1/", model="m", api_key="K")
    assert e.embed(["a", "b"]) == [[1.0, 0.0], [0.0, 1.0]]
    assert seen["url"] == "https://e.example/v1/embeddings"
    assert seen["headers"]["Authorization"] == "Bearer K"
    assert seen["payload"] == {"model": "m", "input": ["a", "b"]}
    assert seen["secret"] == "K" and seen["timeout"] == 60.0
    assert e.remote and e.dimensions == 2 and e.name == "openai-compatible"


def test_no_key_sends_no_authorization_and_dimensions_are_passed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake(url: str, headers: Any, payload: Any, **kw: Any) -> Any:
        seen.update(headers=headers, payload=payload)
        return {"data": [{"index": 0, "embedding": [1.0, 0.0]}]}

    monkeypatch.setattr(em, "_post_json", fake)
    e = em.OpenAICompatEmbedder(base_url="https://e/v1", model="m", api_key=None, dimensions=2)
    e.embed(["a"])
    assert seen["headers"] == {} and seen["payload"]["dimensions"] == 2
    wrong = em.OpenAICompatEmbedder(base_url="https://e/v1", model="m", api_key=None, dimensions=3)
    with pytest.raises(RetrievalError, match="different lengths"):
        wrong.embed(["a"])


def test_batches_of_64(monkeypatch: pytest.MonkeyPatch) -> None:
    sizes: list[int] = []

    def fake(url: str, headers: Any, payload: Any, **kw: Any) -> Any:
        sizes.append(len(payload["input"]))
        return {"data": [{"index": i, "embedding": [1.0]} for i in range(len(payload["input"]))]}

    monkeypatch.setattr(em, "_post_json", fake)
    out = em.OpenAICompatEmbedder(base_url="https://e/v1", model="m", api_key=None).embed(
        ["t"] * 130
    )
    assert sizes == [64, 64, 2] and len(out) == 130
    assert em.OpenAICompatEmbedder(base_url="https://e/v1", model="m", api_key=None).embed([]) == []


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"data": "x"},
        {"data": [{"index": 0, "embedding": [1.0]}]},
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 1, "embedding": [1.0, 2.0]}]},
        {"data": [{"index": 0, "embedding": [float("nan")]}, {"index": 1, "embedding": [1.0]}]},
        {"data": [{"index": 0, "embedding": "no"}, {"index": 1, "embedding": [1.0]}]},
        {"data": [{"index": 0, "embedding": []}, {"index": 1, "embedding": []}]},
        {"data": [{"index": 0, "embedding": [True]}, {"index": 1, "embedding": [1.0]}]},
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 0, "embedding": [1.0]}]},
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 5, "embedding": [1.0]}]},
        {"data": [{"index": "0", "embedding": [1.0]}, {"index": 1, "embedding": [1.0]}]},
        {"data": ["x", "y"]},
    ],
)
def test_bad_replies_are_errors(monkeypatch: pytest.MonkeyPatch, reply: Any) -> None:
    monkeypatch.setattr(em, "_post_json", lambda *a, **k: reply)
    with pytest.raises(RetrievalError):
        em.OpenAICompatEmbedder(base_url="https://e/v1", model="m", api_key=None).embed(["a", "b"])


def test_transport_error_is_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> None:
        raise ModelError("failed with key SECRET123")

    monkeypatch.setattr(em, "_post_json", boom)
    with pytest.raises(RetrievalError) as e:
        em.OpenAICompatEmbedder(base_url="https://e/v1", model="m", api_key="SECRET123").embed(
            ["a"]
        )
    assert "SECRET123" not in str(e.value) and "[hidden]" in str(e.value)


def test_create_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    h = em.create_embedder(EmbedderConfig(provider="hashing", dimensions=16))
    assert h.dimensions == 16 and not h.remote
    assert em.create_embedder(EmbedderConfig(provider="hashing")).dimensions == 256
    monkeypatch.setenv("EMBED_KEY", "K")
    r = em.create_embedder(EmbedderConfig(**CFG, api_key_env="EMBED_KEY"))
    assert r.remote
    monkeypatch.delenv("EMBED_KEY")
    with pytest.raises(RetrievalError, match="EMBED_KEY"):
        em.create_embedder(EmbedderConfig(**CFG, api_key_env="EMBED_KEY"))
    monkeypatch.setenv("EMBED_KEY", "")
    with pytest.raises(RetrievalError, match="EMBED_KEY"):
        em.create_embedder(EmbedderConfig(**CFG, api_key_env="EMBED_KEY"))
    assert em.create_embedder(EmbedderConfig(**CFG)).remote  # no key configured: none sent
    with pytest.raises(RetrievalError, match="fastembed"):
        em.create_embedder(EmbedderConfig(provider="fastembed"))


def test_remote_index_is_recorded_before_any_text_is_sent(
    docs_ctx_remote: Ctx,  # noqa: F811 - the fixture, imported above
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, source, ctx, calls = docs_ctx_remote
    statuses: list[str] = []
    order: list[str] = []

    def fake(url: str, headers: Any, payload: Any, **kw: Any) -> Any:
        record = ctx.store.index(ctx.run, source.name)
        assert record is not None
        statuses.append(record.status)
        order.append("post")
        return {
            "data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(len(payload["input"]))]
        }

    monkeypatch.setattr(em, "_post_json", fake)
    IndexManager(source, root, em.create_embedder).ensure(ctx)
    assert statuses and set(statuses) == {"building"}
    record = ctx.store.index(ctx.run, source.name)
    assert record is not None and record.remote is True
    assert calls[0] == "start_index"


def test_a_remote_source_is_searched_only_with_an_explicit_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "kb").mkdir()
    (tmp_path / "kb" / "refunds.md").write_text("# Refunds\n\nWithin 30 days.\n", encoding="utf-8")
    posted: list[Any] = []

    def fake(url: str, headers: Any, payload: Any, **kw: Any) -> Any:
        posted.append(payload["input"])
        return {
            "data": [{"index": i, "embedding": [1.0, 0.5]} for i in range(len(payload["input"]))]
        }

    monkeypatch.setattr(em, "_post_json", fake)
    source = {"name": "wiki", "path": "kb", "retriever": "dense", "embedder": CFG}
    base = {"goal": "g", "knowledge": [source]}
    # Without a rule the search asks, and nothing is sent.
    asking = WorkflowConfig.model_validate(base)
    model = Script([call("retrieve", source="wiki", query="refund"), final("ok")])
    wf = Workflow(asking, root=tmp_path, models={"default": model})
    waiting = wf.run(plan=make_plan(asking, ["retrieve"]))
    assert waiting.status == "waiting" and posted == [] and wf.indexes(waiting.run_id) == []
    # With an explicit allow rule, it runs and the index row says remote.
    allowed = WorkflowConfig.model_validate(
        {**base, "rules": [{"action": "retrieve", "when": {"source": "wiki"}}]}
    )
    model = Script([call("retrieve", source="wiki", query="refund"), final("ok")])
    wf = Workflow(allowed, root=tmp_path, models={"default": model})
    done = wf.run(plan=make_plan(allowed, ["retrieve"]))
    assert done.status == "completed" and posted
    (record,) = wf.indexes(done.run_id)
    assert record.remote and record.status == "ready"
