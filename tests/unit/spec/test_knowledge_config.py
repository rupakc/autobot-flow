"""The knowledge config section."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import plan_source


def cfg(**extra: Any) -> WorkflowConfig:
    return WorkflowConfig.model_validate({"goal": "g", **extra})


def src(**kw: Any) -> dict[str, Any]:
    return {"name": "handbook", "path": "docs", **kw}


def test_defaults() -> None:
    c = cfg(knowledge=[src()])
    s = c.knowledge[0]
    assert (s.retriever, s.top_k, s.access) == ("lexical", 5, "allow")
    assert (s.chunk.max_chars, s.chunk.overlap_chars) == (1200, 150)
    assert "**/*.md" in s.include and s.embedder is None


def test_custom_patterns_are_kept() -> None:
    s = cfg(knowledge=[src(include=["**/*.md"], exclude=["**/drafts/**"])]).knowledge[0]
    assert (s.include, s.exclude) == (["**/*.md"], ["**/drafts/**"])


def test_no_knowledge_keeps_plan_hash() -> None:
    assert plan_source(cfg()) == plan_source(cfg(knowledge=[]))


def test_source_names_change_plan_hash_but_paths_do_not() -> None:
    a = plan_source(cfg(knowledge=[src(description="x")]))
    assert a != plan_source(cfg())
    assert a == plan_source(cfg(knowledge=[src(description="x", path="other")]))
    assert a != plan_source(cfg(knowledge=[src(description="y")]))


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "bad name"},
        {"name": ""},
        {"name": "x" * 33},
        {"path": "/etc"},
        {"path": "C:\\x"},
        {"path": "C:x"},
        {"path": "../x"},
        {"path": "a/../../x"},
        {"path": "a\\b"},
        {"path": ""},
        {"path": "   "},
        {"path": "a\x00b"},
        {"top_k": 0},
        {"top_k": 11},
        {"max_files": 2001},
        {"max_bytes": 100_000_001},
        {"retriever": "dense"},
        {"retriever": "lexical", "embedder": {"provider": "hashing"}},
        {"chunk": {"max_chars": 100}},
        {"chunk": {"max_chars": 1000, "overlap_chars": 501}},
        {"access": "never"},
        {"surprise": 1},
        {"include": [""]},
        {"exclude": ["a\\b"]},
    ],
)
def test_bad_sources_are_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        cfg(knowledge=[src(**bad)])


def test_duplicate_names_and_too_many_sources_are_rejected() -> None:
    with pytest.raises(ValueError):
        cfg(knowledge=[src(), src()])
    with pytest.raises(ValueError):
        cfg(knowledge=[src(name=f"s{i}") for i in range(9)])
    assert len(cfg(knowledge=[src(name=f"s{i}") for i in range(8)]).knowledge) == 8


def test_remote_embedder_needs_everything() -> None:
    ok = {
        "provider": "openai-compatible",
        "model": "m",
        "base_url": "https://e.example/v1",
        "allow_remote": True,
    }
    s = cfg(knowledge=[src(retriever="dense", embedder=ok)]).knowledge[0]
    assert s.embedder is not None and s.embedder.remote
    for drop in ("model", "base_url", "allow_remote"):
        bad = {k: v for k, v in ok.items() if k != drop}
        with pytest.raises(ValueError):
            cfg(knowledge=[src(retriever="dense", embedder=bad)])
    with pytest.raises(ValueError):
        cfg(knowledge=[src(retriever="dense", embedder={**ok, "base_url": "ftp://x"})])
    with pytest.raises(ValueError):
        cfg(knowledge=[src(retriever="dense", embedder={**ok, "api_key_env": "not a name"})])
    keyed = {**ok, "api_key_env": "EMBED_KEY"}
    assert cfg(knowledge=[src(retriever="dense", embedder=keyed)]).knowledge[0].embedder


def test_local_embedders_reject_remote_settings() -> None:
    for extra in ({"base_url": "https://x"}, {"api_key_env": "K"}, {"allow_remote": True}):
        with pytest.raises(ValueError):
            cfg(knowledge=[src(retriever="dense", embedder={"provider": "hashing", **extra})])
    s = cfg(knowledge=[src(retriever="hybrid", embedder={"provider": "hashing"})]).knowledge[0]
    assert s.embedder is not None and not s.embedder.remote


def test_knowledge_loads_from_a_yaml_file(tmp_path: Path) -> None:
    from autobot_flow.spec.config import load_config

    path = tmp_path / "autobot.yaml"
    path.write_text(
        "goal: Answer questions\n"
        "knowledge:\n"
        "  - name: handbook\n"
        "    path: docs/handbook\n"
        "    chunk: {max_chars: 800, overlap_chars: 100}\n"
        "    top_k: 3\n"
        "  - name: notes\n"
        "    path: notes\n"
        "    retriever: hybrid\n"
        "    embedder: {provider: hashing, dimensions: 64}\n",
        encoding="utf-8",
    )
    config = load_config(path)
    assert [s.name for s in config.knowledge] == ["handbook", "notes"]
    assert config.knowledge[0].chunk.max_chars == 800 and config.knowledge[0].top_k == 3
    embedder = config.knowledge[1].embedder
    assert embedder is not None and embedder.dimensions == 64
