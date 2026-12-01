from __future__ import annotations

from typing import Any

from autobot_flow.authority.policy import Policy
from autobot_flow.spec.config import WorkflowConfig

REMOTE = {
    "provider": "openai-compatible",
    "model": "m",
    "base_url": "https://e.example/v1",
    "allow_remote": True,
}


def policy(sources: list[dict[str, Any]], rules: Any = (), autonomy: str = "supervised") -> Policy:
    return Policy(
        WorkflowConfig.model_validate(
            {"goal": "g", "autonomy": autonomy, "rules": list(rules), "knowledge": sources}
        )
    )


S = [{"name": "handbook", "path": "kb"}]


def test_declared_source_is_allowed_even_when_supervised() -> None:
    args = {"source": "handbook", "query": "q", "top_k": 5}
    assert policy(S).decide("retrieve", "read", "low", args).outcome == "allow"


def test_other_source_or_tool_still_asks() -> None:
    p = policy(S)
    assert p.decide("retrieve", "read", "low", {"source": "other"}).outcome == "ask"
    assert p.decide("retrieve", "read", "low", {}).outcome == "ask"
    assert p.decide("other_tool", "read", "low", {"source": "handbook"}).outcome == "ask"
    assert p.decide("retrieve", "change", "low", {"source": "handbook"}).outcome == "ask"
    assert p.decide("retrieve*", "read", "low", {"source": "handbook"}).outcome == "ask"


def test_deny_and_ask_rules_win() -> None:
    args = {"source": "handbook"}
    deny = {"action": "retrieve", "effect": "deny"}
    assert policy(S, [deny]).decide("retrieve", "read", "low", args).outcome == "block"
    scoped = {**deny, "when": {"source": "handbook"}}
    assert policy(S, [scoped]).decide("retrieve", "read", "low", args).outcome == "block"
    ask = {"action": "retrieve", "effect": "ask"}
    assert policy(S, [ask]).decide("retrieve", "read", "low", args).outcome == "ask"
    other = {"action": "retrieve", "effect": "deny", "when": {"source": "wiki"}}
    assert policy(S, [other]).decide("retrieve", "read", "low", args).outcome == "allow"


def test_access_ask_and_remote_sources_have_no_implicit_grant() -> None:
    asks = policy([{"name": "handbook", "path": "kb", "access": "ask"}])
    assert asks.decide("retrieve", "read", "low", {"source": "handbook"}).outcome == "ask"
    remote = policy([{"name": "wiki", "path": "kb", "retriever": "dense", "embedder": REMOTE}])
    assert remote.decide("retrieve", "read", "low", {"source": "wiki"}).outcome == "ask"


def test_a_local_embedder_still_gets_the_grant() -> None:
    local = {"provider": "hashing"}
    p = policy([{"name": "notes", "path": "kb", "retriever": "hybrid", "embedder": local}])
    assert p.decide("retrieve", "read", "low", {"source": "notes"}).outcome == "allow"


def test_remote_source_can_be_allowed_by_an_explicit_rule() -> None:
    sources = [{"name": "wiki", "path": "kb", "retriever": "dense", "embedder": REMOTE}]
    p = policy(sources, [{"action": "retrieve", "when": {"source": "wiki"}}])
    assert p.decide("retrieve", "read", "low", {"source": "wiki"}).outcome == "allow"
    assert p.decide("retrieve", "read", "low", {"source": "handbook"}).outcome == "ask"


def test_no_knowledge_means_no_change() -> None:
    p = Policy(WorkflowConfig.model_validate({"goal": "g"}))
    assert p.decide("retrieve", "read", "low", {"source": "x"}).outcome == "ask"
