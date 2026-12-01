from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from autobot_flow.adapters import embeddings as em
from autobot_flow.retrieval.types import RetrievalError
from autobot_flow.spec.knowledge import EmbedderConfig


def install_fake(monkeypatch: pytest.MonkeyPatch, vector: list[float], seen: list[Any]) -> None:
    module = types.ModuleType("fastembed")

    class TextEmbedding:
        def __init__(self, model_name: str | None = None) -> None:
            seen.append(model_name)

        def embed(self, texts: Any) -> Any:
            return iter([list(vector) for _ in texts])

    module.TextEmbedding = TextEmbedding  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastembed", module)


def test_lazy_import_and_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    install_fake(monkeypatch, [3.0, 4.0], seen)
    e = em.create_embedder(EmbedderConfig(provider="fastembed", model="m"))
    assert e.dimensions == 2 and not e.remote and e.name == "fastembed"
    assert e.embed(["a", "b"]) == [[3.0, 4.0], [3.0, 4.0]]
    assert seen == ["m"]


def test_the_library_default_model_is_used_when_none_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []
    install_fake(monkeypatch, [1.0], seen)
    em.create_embedder(EmbedderConfig(provider="fastembed"))
    assert seen == [None]


def test_missing_extra_gives_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "fastembed", None)  # makes `import fastembed` fail
    with pytest.raises(RetrievalError, match="retrieval-local"):
        em.create_embedder(EmbedderConfig(provider="fastembed"))


def test_a_model_that_fails_to_load_is_a_scrubbed_retrieval_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = types.ModuleType("fastembed")

    class TextEmbedding:
        def __init__(self, model_name: str | None = None) -> None:
            raise OSError("no network at /home/someone/.cache")

    module.TextEmbedding = TextEmbedding  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastembed", module)
    with pytest.raises(RetrievalError, match="OSError") as caught:
        em.create_embedder(EmbedderConfig(provider="fastembed", model="m"))
    assert "someone" not in str(caught.value)
