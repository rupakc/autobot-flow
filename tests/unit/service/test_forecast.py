"""Policy.hold_forecast: what a tool will do, from the config alone."""

from __future__ import annotations

from typing import Any

import pytest

from autobot_flow.authority.policy import Policy
from autobot_flow.spec.config import WorkflowConfig

CASES: list[tuple[list[dict[str, Any]], str, str, str]] = [
    ([], "change", "low", "holds"),
    ([{"action": "send", "effect": "allow"}], "change", "low", "runs"),
    ([{"action": "send", "effect": "allow"}], "change", "high", "holds"),
    ([{"action": "send", "effect": "allow", "approval": "always"}], "change", "low", "holds"),
    ([{"action": "send", "effect": "allow", "approval": "never"}], "change", "high", "runs"),
    ([{"action": "send", "effect": "allow", "when": {"to": "a"}}], "change", "low", "depends"),
    ([{"action": "send", "effect": "deny"}], "change", "low", "blocked"),
    ([{"action": "send", "effect": "deny", "when": {"to": "a"}}], "change", "low", "depends"),
    (
        [{"action": "se*", "effect": "allow"}, {"action": "send", "effect": "ask"}],
        "change",
        "low",
        "holds",
    ),
    ([{"action": "read_*", "effect": "allow"}], "read", "low", "runs"),
]


@pytest.mark.parametrize(("rules", "effect", "risk", "expected"), CASES)
def test_forecast(rules: list[dict[str, Any]], effect: Any, risk: Any, expected: str) -> None:
    policy = Policy(WorkflowConfig.model_validate({"goal": "g", "rules": rules}))
    action = "read_x" if effect == "read" else "send"
    assert policy.hold_forecast(action, effect, risk) == expected


def test_reads_list_counts_for_read_tools() -> None:
    config = WorkflowConfig.model_validate(
        {"goal": "g", "reads": [{"action": "look", "effect": "allow"}]}
    )
    policy = Policy(config)
    assert policy.hold_forecast("look", "read", "low") == "runs"
    assert policy.hold_forecast("look", "change", "low") == "holds"


@pytest.mark.parametrize(("rules", "effect", "risk", "expected"), CASES)
def test_forecast_never_says_runs_when_decide_would_not_allow(
    rules: list[dict[str, Any]], effect: Any, risk: Any, expected: str
) -> None:
    policy = Policy(WorkflowConfig.model_validate({"goal": "g", "rules": rules}))
    action = "read_x" if effect == "read" else "send"
    forecast = policy.hold_forecast(action, effect, risk)
    outcome = policy.decide(action, effect, risk, {}).outcome
    if forecast == "runs":
        assert outcome == "allow"
    if forecast == "holds":
        assert outcome != "allow"
    if forecast == "blocked":
        assert outcome == "block"
