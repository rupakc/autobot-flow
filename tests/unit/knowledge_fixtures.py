"""Fixtures for document-search tests: a made-up handbook under ``tmp_path``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from autobot_flow.actions.context import ToolContext
from autobot_flow.spec.knowledge import KnowledgeSource
from autobot_flow.store.runs import RunStore

REFUNDS = (
    "# Refunds\n\nCustomers may request a refund within 30 days of purchase.\n\n"
    "## Late requests\n\nAfter 30 days a refund needs manager approval.\n"
)
SHIPPING = "# Shipping\n\nStandard shipping takes 5 business days.\n"

MakeSource = Callable[..., KnowledgeSource]


@pytest.fixture
def docs(tmp_path: Path) -> tuple[Path, MakeSource]:
    kb = tmp_path / "kb"
    (kb / "sub").mkdir(parents=True)
    (kb / ".hidden").mkdir()
    (kb / "refunds.md").write_text(REFUNDS, encoding="utf-8")
    (kb / "shipping.md").write_text(SHIPPING, encoding="utf-8")
    (kb / "sub" / "notes.txt").write_text("Gift cards never expire.\n", encoding="utf-8")
    (kb / ".hidden" / "secret.md").write_text("# Secret\n\nacme-internal\n", encoding="utf-8")
    (kb / "page.html").write_text("<h1>Returns</h1><p>Send items back.</p>", encoding="utf-8")
    (kb / "data.bin").write_bytes(b"\x00\x01")

    def make(**kw: Any) -> KnowledgeSource:
        return KnowledgeSource.model_validate({"name": "handbook", "path": "kb", **kw})

    return tmp_path, make


Ctx = tuple[Path, KnowledgeSource, ToolContext, list[str]]
REMOTE = {
    "provider": "openai-compatible",
    "model": "m",
    "base_url": "https://e.example/v1",
    "allow_remote": True,
}


def _context(tmp_path: Path, make: MakeSource, monkeypatch: pytest.MonkeyPatch, **kw: Any) -> Ctx:
    """A real run store, a source over the handbook, and a log of record-then-write calls."""
    import autobot_flow.actions.knowledge as knowledge

    store = RunStore(tmp_path / ".autobot-flow" / "runs.db")
    run = store.create("{}", "{}", {}, ["one"])
    calls: list[str] = []
    for name in ("start_index", "finish_index"):
        original = getattr(RunStore, name)

        def wrapper(self: RunStore, *a: Any, _o: Any = original, _n: str = name, **k: Any) -> Any:
            calls.append(_n)
            return _o(self, *a, **k)

        monkeypatch.setattr(RunStore, name, wrapper)
    real_write = knowledge.write_index

    def write(*a: Any, **k: Any) -> Any:
        calls.append("write_index")
        return real_write(*a, **k)

    monkeypatch.setattr(knowledge, "write_index", write)
    context = ToolContext(run, "one", store.workspace(run), store)
    return tmp_path, make(**kw), context, calls


@pytest.fixture
def docs_ctx(docs: tuple[Path, MakeSource], monkeypatch: pytest.MonkeyPatch) -> Ctx:
    return _context(docs[0], docs[1], monkeypatch)


@pytest.fixture
def docs_ctx_dense(docs: tuple[Path, MakeSource], monkeypatch: pytest.MonkeyPatch) -> Ctx:
    embedder = {"provider": "hashing", "dimensions": 32}
    return _context(docs[0], docs[1], monkeypatch, retriever="dense", embedder=embedder)


@pytest.fixture
def docs_ctx_hybrid(docs: tuple[Path, MakeSource], monkeypatch: pytest.MonkeyPatch) -> Ctx:
    embedder = {"provider": "hashing", "dimensions": 32}
    return _context(docs[0], docs[1], monkeypatch, retriever="hybrid", embedder=embedder)


@pytest.fixture
def docs_ctx_remote(docs: tuple[Path, MakeSource], monkeypatch: pytest.MonkeyPatch) -> Ctx:
    return _context(docs[0], docs[1], monkeypatch, retriever="dense", embedder=REMOTE)
